#!/usr/bin/env python3
"""
code_impact.py - Reverse Call Graph & Impact Analyzer.
Part of Project Catalyst (Phase 4).

AST-based symbol scanner mapping function/class definitions, imports, and calls across files.
Calculates reverse call graph (who calls or imports a symbol) and impact analysis for files.
"""

import argparse
import ast
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


@dataclass
class CallerReference:
    """Represents a single reference, call site, or import of a symbol."""
    caller_file: str
    caller_scope: str  # e.g., "func_name", "ClassName.method_name", or "<module>"
    line_number: int
    call_type: str  # "call", "import", "attribute", "reference"
    code_snippet: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Converts reference info to a dictionary."""
        return asdict(self)


@dataclass
class SymbolImpact:
    """Encapsulates blast radius metrics and references for a specific symbol."""
    symbol: str
    defined_in: str
    callers: List[CallerReference] = field(default_factory=list)
    imported_by: List[CallerReference] = field(default_factory=list)
    affected_files: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes symbol impact results into a dictionary."""
        return {
            "symbol": self.symbol,
            "defined_in": self.defined_in,
            "total_references": len(self.callers) + len(self.imported_by),
            "affected_files_count": len(self.affected_files),
            "affected_files": self.affected_files,
            "callers": [c.to_dict() for c in self.callers],
            "imported_by": [c.to_dict() for c in self.imported_by],
        }


@dataclass
class FileImpactResult:
    """Encapsulates blast radius analysis for changes to an entire file."""
    target_file: str
    defined_symbols: List[str]
    affected_files: List[str]
    total_external_callers: int
    symbol_impacts: Dict[str, Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        """Serializes file impact analysis to a dictionary."""
        return {
            "target_file": self.target_file,
            "defined_symbols": self.defined_symbols,
            "affected_files_count": len(self.affected_files),
            "affected_files": self.affected_files,
            "total_external_callers": self.total_external_callers,
            "symbol_impacts": self.symbol_impacts,
        }


class ASTSymbolCollector(ast.NodeVisitor):
    """Collects symbol definitions, imports, and calls from a Python AST."""

    def __init__(self, file_path: str, source_lines: List[str]):
        """Initializes the symbol collector for a file."""
        self.file_path = file_path
        self.source_lines = source_lines
        self.scope_stack: List[str] = []
        self.definitions: Dict[str, int] = {}
        self.imports: Dict[str, Tuple[str, str, int]] = {}
        self.references: List[CallerReference] = []

    def current_scope(self) -> str:
        """Returns the current dotted scope name or <module>."""
        return ".".join(self.scope_stack) if self.scope_stack else "<module>"

    def _get_snippet(self, lineno: int) -> str:
        """Extracts source snippet at the specified 1-based line number."""
        if 1 <= lineno <= len(self.source_lines):
            return self.source_lines[lineno - 1].strip()
        return ""

    def visit_FunctionDef(self, node: ast.FunctionDef):
        """Visits function definitions and records their line positions."""
        name = node.name
        qualified_name = f"{self.current_scope()}.{name}" if self.scope_stack else name
        self.definitions[name] = node.lineno
        if self.scope_stack:
            self.definitions[qualified_name] = node.lineno
        self.scope_stack.append(name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
        """Visits async function definitions and records their line positions."""
        name = node.name
        qualified_name = f"{self.current_scope()}.{name}" if self.scope_stack else name
        self.definitions[name] = node.lineno
        if self.scope_stack:
            self.definitions[qualified_name] = node.lineno
        self.scope_stack.append(name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef):
        """Visits class definitions and tracks class-level scope."""
        name = node.name
        qualified_name = f"{self.current_scope()}.{name}" if self.scope_stack else name
        self.definitions[name] = node.lineno
        if self.scope_stack:
            self.definitions[qualified_name] = node.lineno
        self.scope_stack.append(name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_Import(self, node: ast.Import):
        """Records module imports and creates CallerReferences."""
        for alias in node.names:
            name = alias.asname or alias.name
            self.imports[name] = (alias.name, alias.name, node.lineno)
            self.references.append(
                CallerReference(
                    caller_file=self.file_path,
                    caller_scope=self.current_scope(),
                    line_number=node.lineno,
                    call_type="import",
                    code_snippet=self._get_snippet(node.lineno),
                )
            )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        """Records from-imports and creates CallerReferences."""
        mod = node.module or ""
        for alias in node.names:
            name = alias.asname or alias.name
            self.imports[name] = (mod, alias.name, node.lineno)
            self.references.append(
                CallerReference(
                    caller_file=self.file_path,
                    caller_scope=self.current_scope(),
                    line_number=node.lineno,
                    call_type="import",
                    code_snippet=self._get_snippet(node.lineno),
                )
            )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        """Records function and method call sites."""
        func_name = self._resolve_expr_name(node.func)
        if func_name:
            self.references.append(
                CallerReference(
                    caller_file=self.file_path,
                    caller_scope=self.current_scope(),
                    line_number=node.lineno,
                    call_type="call",
                    code_snippet=self._get_snippet(node.lineno),
                )
            )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        """Records attribute access references."""
        full_attr = self._resolve_expr_name(node)
        if full_attr and not isinstance(getattr(node, "ctx", None), ast.Store):
            self.references.append(
                CallerReference(
                    caller_file=self.file_path,
                    caller_scope=self.current_scope(),
                    line_number=node.lineno,
                    call_type="attribute",
                    code_snippet=self._get_snippet(node.lineno),
                )
            )
        self.generic_visit(node)

    def _resolve_expr_name(self, node: ast.AST) -> Optional[str]:
        """Resolves an AST expression node to its string identifier."""
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            val = self._resolve_expr_name(node.value)
            return f"{val}.{node.attr}" if val else node.attr
        return None


class CodeImpactAnalyzer:
    """Analyzes symbol usage, reverse call graphs, and file impact across codebases."""

    EXCLUDED_DIRS = {
        ".git",
        ".checkpoints",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".idea",
        ".vscode",
        ".tox",
        "build",
        "dist",
    }

    def __init__(self, root_dir: str = "."):
        """Initializes analyzer with the project root directory."""
        self.root_dir = os.path.abspath(root_dir)
        self.file_ast_cache: Dict[str, ASTSymbolCollector] = {}

    def scan_directory(self) -> Dict[str, ASTSymbolCollector]:
        """Scans all Python files in the root directory and builds AST collector cache."""
        self.file_ast_cache.clear()
        for root, dirs, files in os.walk(self.root_dir):
            dirs[:] = [d for d in dirs if d not in self.EXCLUDED_DIRS and not d.startswith(".")]
            for f in files:
                if f.endswith(".py"):
                    full_path = os.path.join(root, f)
                    collector = self._parse_file(full_path)
                    if collector:
                        self.file_ast_cache[full_path] = collector
        return self.file_ast_cache

    def _parse_file(self, file_path: str) -> Optional[ASTSymbolCollector]:
        """Parses a single file into an ASTSymbolCollector."""
        if not os.path.isfile(file_path):
            return None
        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            lines = content.splitlines()
            tree = ast.parse(content, filename=file_path)
            collector = ASTSymbolCollector(file_path, lines)
            collector.visit(tree)
            return collector
        except Exception:
            return None

    @staticmethod
    def _is_matching_ref(ref: CallerReference, symbol: str, short_symbol: str) -> bool:
        """Determines if a caller reference matches the target symbol."""
        snippet = ref.code_snippet
        if ref.call_type == "call":
            return f"{symbol}(" in snippet or f"{short_symbol}(" in snippet
        if ref.call_type in ("attribute", "reference"):
            return f".{short_symbol}" in snippet or symbol in snippet
        return False

    @staticmethod
    def _is_matching_import(orig: str, imp_alias: str, symbol: str, short_symbol: str) -> bool:
        """Checks if an import matches the target symbol."""
        return symbol in (orig, imp_alias) or short_symbol in (orig, imp_alias)

    def _process_file_references(
        self,
        file_path: str,
        collector: ASTSymbolCollector,
        symbols: Tuple[str, str],
        callers: List[CallerReference],
        imported_by: List[CallerReference],
    ) -> bool:
        """Extracts callers and imports matching symbol query from a single file collector."""
        symbol, short_symbol = symbols
        matched = False
        for imp_alias, (mod, orig, lineno) in collector.imports.items():
            if self._is_matching_import(orig, imp_alias, symbol, short_symbol):
                ref = CallerReference(
                    caller_file=file_path,
                    caller_scope=collector.current_scope(),
                    line_number=lineno,
                    call_type="import",
                    code_snippet=collector._get_snippet(lineno),
                )
                imported_by.append(ref)
                matched = True

        for ref in collector.references:
            if self._is_matching_ref(ref, symbol, short_symbol) and ref not in callers:
                callers.append(ref)
                matched = True

        return matched

    def find_callers(self, symbol: str, target_dir: Optional[str] = None) -> Dict[str, Any]:
        """
        Finds all callers, references, and imports of a symbol across the codebase.
        Returns a dictionary representing SymbolImpact.
        """
        if target_dir:
            self.root_dir = os.path.abspath(target_dir)

        self.scan_directory()

        callers: List[CallerReference] = []
        imported_by: List[CallerReference] = []
        affected_files_set: Set[str] = set()
        defined_in = ""

        symbol_parts = symbol.split(".")
        symbols = (symbol, symbol_parts[-1])

        for file_path, collector in self.file_ast_cache.items():
            if not defined_in and (symbols[0] in collector.definitions or symbols[1] in collector.definitions):
                defined_in = file_path

            if self._process_file_references(file_path, collector, symbols, callers, imported_by):
                affected_files_set.add(file_path)

        result = SymbolImpact(
            symbol=symbol,
            defined_in=defined_in or "unknown",
            callers=callers,
            imported_by=imported_by,
            affected_files=sorted(list(affected_files_set)),
        )
        return result.to_dict()

    def _find_symbol_references_in_file(
        self,
        sym: str,
        base_name: str,
        other_path: str,
        other_col: ASTSymbolCollector,
    ) -> Tuple[List[CallerReference], List[CallerReference]]:
        """Finds imports and callers for a given symbol in a specific file."""
        imports: List[CallerReference] = []
        callers: List[CallerReference] = []

        for imp_alias, (mod, orig, lineno) in other_col.imports.items():
            if (orig == sym or imp_alias == sym) and (not mod or base_name in mod):
                imports.append(
                    CallerReference(
                        caller_file=other_path,
                        caller_scope=other_col.current_scope(),
                        line_number=lineno,
                        call_type="import",
                        code_snippet=other_col._get_snippet(lineno),
                    )
                )

        for ref in other_col.references:
            if f"{sym}(" in ref.code_snippet or f".{sym}(" in ref.code_snippet:
                callers.append(ref)

        return imports, callers

    def _collect_impact_for_symbol(
        self, sym: str, base_name: str, abs_target: str
    ) -> Tuple[List[CallerReference], List[CallerReference], Set[str]]:
        """Collects all callers and imports across files for a single symbol."""
        callers_for_sym: List[CallerReference] = []
        imported_for_sym: List[CallerReference] = []
        sym_affected: Set[str] = set()

        for other_path, other_col in self.file_ast_cache.items():
            if os.path.abspath(other_path) == abs_target:
                continue

            file_imports, file_callers = self._find_symbol_references_in_file(
                sym, base_name, other_path, other_col
            )
            if file_imports or file_callers:
                imported_for_sym.extend(file_imports)
                callers_for_sym.extend(file_callers)
                sym_affected.add(other_path)

        return callers_for_sym, imported_for_sym, sym_affected

    @staticmethod
    def _extract_defined_symbols(collector: ASTSymbolCollector) -> List[str]:
        """Extracts public and init symbols from a collector."""
        return [
            k for k in collector.definitions.keys()
            if not k.startswith("_") or k.startswith("__init__")
        ]

    @staticmethod
    def _empty_impact_result(file_path: str) -> Dict[str, Any]:
        """Returns default empty result dict when a file cannot be parsed."""
        return {
            "error": f"Could not parse target file: {file_path}",
            "target_file": file_path,
            "affected_files_count": 0,
            "affected_files": [],
            "defined_symbols": [],
            "total_external_callers": 0,
            "symbol_impacts": {},
        }

    def analyze_file_impact(self, file_path: str, target_dir: Optional[str] = None) -> Dict[str, Any]:
        """
        Analyzes the blast radius of changes to a specific file.
        Finds all symbols defined in target_file and determines which other files depend on them.
        """
        abs_target = os.path.abspath(file_path)
        if target_dir:
            self.root_dir = os.path.abspath(target_dir)

        self.scan_directory()

        target_collector = self._parse_file(abs_target) or self.file_ast_cache.get(abs_target)
        if not target_collector:
            return self._empty_impact_result(file_path)

        defined_symbols = self._extract_defined_symbols(target_collector)
        affected_files_all: Set[str] = set()
        total_callers = 0
        symbol_impacts: Dict[str, Dict[str, Any]] = {}
        base_name = Path(abs_target).stem

        for sym in defined_symbols:
            callers_for_sym, imported_for_sym, sym_affected = self._collect_impact_for_symbol(
                sym, base_name, abs_target
            )
            if not callers_for_sym and not imported_for_sym:
                continue

            affected_files_all.update(sym_affected)
            total_callers += len(callers_for_sym)
            symbol_impacts[sym] = {
                "callers_count": len(callers_for_sym),
                "import_count": len(imported_for_sym),
                "affected_files": sorted(list(sym_affected)),
                "callers": [c.to_dict() for c in callers_for_sym[:10]],
            }

        result = FileImpactResult(
            target_file=abs_target,
            defined_symbols=defined_symbols,
            affected_files=sorted(list(affected_files_all)),
            total_external_callers=total_callers,
            symbol_impacts=symbol_impacts,
        )
        return result.to_dict()


def _format_call_sites_section(callers: List[Dict[str, Any]]) -> List[str]:
    """Helper to format call sites list in Markdown."""
    if not callers:
        return []
    lines = ["#### 📞 Call Sites:"]
    for c in callers[:15]:
        caller_file = os.path.basename(c.get("caller_file", ""))
        scope = c.get("caller_scope", "<module>")
        line = c.get("line_number", "?")
        snippet = c.get("code_snippet", "").strip()
        lines.append(f"- `{caller_file}:{line}` in `{scope}`: `{snippet}`")
    if len(callers) > 15:
        lines.append(f"- ... and {len(callers) - 15} more call site(s)")
    lines.append("")
    return lines


def _format_import_refs_section(imported_by: List[Dict[str, Any]]) -> List[str]:
    """Helper to format import references list in Markdown."""
    if not imported_by:
        return []
    lines = ["#### 📦 Import References:"]
    for imp in imported_by[:10]:
        imp_file = os.path.basename(imp.get("caller_file", ""))
        line = imp.get("line_number", "?")
        snippet = imp.get("code_snippet", "").strip()
        lines.append(f"- `{imp_file}:{line}`: `{snippet}`")
    if len(imported_by) > 10:
        lines.append(f"- ... and {len(imported_by) - 10} more import site(s)")
    lines.append("")
    return lines


def format_callers_markdown(data: Dict[str, Any]) -> str:
    """Formats symbol callers output into a compact Markdown report."""
    symbol = data.get("symbol", "")
    defined_in = data.get("defined_in", "unknown")
    affected_files = data.get("affected_files", [])
    callers = data.get("callers", [])
    imported_by = data.get("imported_by", [])

    lines = [
        f"### 📡 Code Impact Radar: `{symbol}`",
        f"- **Defined In**: `{defined_in}`",
        f"- **Blast Radius**: `{len(affected_files)}` affected file(s), `{len(callers)}` call site(s), `{len(imported_by)}` import site(s)",
        "",
    ]

    if affected_files:
        lines.append("#### 📁 Affected Files:")
        for f in affected_files:
            lines.append(f"- `{f}`")
        lines.append("")

    lines.extend(_format_call_sites_section(callers))
    lines.extend(_format_import_refs_section(imported_by))

    if not callers and not imported_by:
        lines.append("ℹ️ No external callers or imports found for this symbol.")

    return "\n".join(lines)


def format_impact_markdown(data: Dict[str, Any]) -> str:
    """Formats file impact blast radius output into a compact Markdown report."""
    target_file = data.get("target_file", "")
    affected_files = data.get("affected_files", [])
    defined_symbols = data.get("defined_symbols", [])
    total_callers = data.get("total_external_callers", 0)
    symbol_impacts = data.get("symbol_impacts", {})

    lines = [
        f"### 💥 File Impact Blast Radius: `{os.path.basename(target_file)}`",
        f"- **Path**: `{target_file}`",
        f"- **Defined Symbols**: `{len(defined_symbols)}`",
        f"- **Affected Files**: `{len(affected_files)}` file(s) across `{total_callers}` external call site(s)",
        "",
    ]

    if affected_files:
        lines.append("#### 🎯 Impacted Dependent Files:")
        for f in affected_files:
            lines.append(f"- `{f}`")
        lines.append("")

    if symbol_impacts:
        lines.append("#### 🔍 Impact by Symbol:")
        for sym, details in symbol_impacts.items():
            aff_count = len(details.get("affected_files", []))
            c_count = details.get("callers_count", 0)
            i_count = details.get("import_count", 0)
            lines.append(f"- **`{sym}`**: {aff_count} file(s), {c_count} call(s), {i_count} import(s)")
        lines.append("")

    if not affected_files:
        lines.append("✅ Low Impact: No external files currently depend on symbols in this file.")

    return "\n".join(lines)


def main() -> int:
    """Main CLI entry point for code impact analyzer."""
    parser = argparse.ArgumentParser(
        description="code_impact.py - Reverse Call Graph & Impact Analyzer (Project Catalyst Phase 4)"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    callers_parser = subparsers.add_parser("find-callers", help="Find all callers and imports of a symbol")
    callers_parser.add_argument("symbol", help="Target symbol name (function, class, or method)")
    callers_parser.add_argument("--dir", default=".", help="Root directory to scan (default: current directory)")
    callers_parser.add_argument("--json", action="store_true", help="Output raw JSON format")

    impact_parser = subparsers.add_parser("impact", help="Analyze blast radius and dependencies of a file")
    impact_parser.add_argument("file", help="Path to Python file to analyze")
    impact_parser.add_argument("--dir", default=".", help="Root directory to scan (default: current directory)")
    impact_parser.add_argument("--json", action="store_true", help="Output raw JSON format")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    analyzer = CodeImpactAnalyzer(root_dir=args.dir)

    if args.command == "find-callers":
        result = analyzer.find_callers(args.symbol, target_dir=args.dir)
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(format_callers_markdown(result))
        return 0

    if args.command == "impact":
        result = analyzer.analyze_file_impact(args.file, target_dir=args.dir)
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(format_impact_markdown(result))
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
