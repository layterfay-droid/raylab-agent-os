#!/usr/bin/env python3
"""
ast_mapper.py - Blazing fast AST code structure analyzer for AI Agents.
Part of Project Catalyst (Phase 1).

Analyzes Python (via native ast) and Polyglot (JS/TS, C/C++, Shell via regex/brace parser)
source files, generating compact outline or structured JSON with signatures and exact line ranges.
"""

import ast
import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any, Union, Tuple


@dataclass
class SymbolInfo:
    """Represents a code symbol (class, method, function, or struct) with line ranges."""
    name: str
    kind: str  # 'class', 'function', 'async_function', 'method', 'async_method', 'struct'
    start_line: int
    def_line: int
    end_line: int
    signature: str = ""
    docstring: Optional[str] = None
    decorators: List[str] = field(default_factory=list)
    bases: List[str] = field(default_factory=list)
    parent: Optional[str] = None
    children: List["SymbolInfo"] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes symbol details into a clean dictionary representation."""
        data = {
            "name": self.name,
            "kind": self.kind,
            "start_line": self.start_line,
            "def_line": self.def_line,
            "end_line": self.end_line,
            "signature": self.signature,
            "docstring": self.docstring,
            "decorators": self.decorators,
            "bases": self.bases,
            "parent": self.parent,
            "children": [c.to_dict() for c in self.children]
        }
        return {k: v for k, v in data.items() if v is not None and (v != [] or k == "children")}


class PythonASTParser:
    """Fast native Python AST parser."""

    @staticmethod
    def _format_args(args_node: ast.arguments) -> str:
        """Formats function argument AST nodes into a human-readable string."""
        try:
            return ast.unparse(args_node)
        except Exception:
            return "..."

    @staticmethod
    def _format_return(returns_node: Optional[ast.AST]) -> str:
        """Formats function return annotation AST node."""
        if returns_node is None:
            return ""
        try:
            return f" -> {ast.unparse(returns_node)}"
        except Exception:
            return ""

    @staticmethod
    def _format_decorators(decorator_list: List[ast.AST]) -> List[str]:
        """Formats list of decorator AST nodes."""
        decs = []
        for d in decorator_list:
            try:
                decs.append(ast.unparse(d))
            except Exception:
                decs.append("...")
        return decs

    @staticmethod
    def _get_docstring_summary(node: Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module]) -> Optional[str]:
        """Extracts the first line summary of a node's docstring."""
        doc = ast.get_docstring(node)
        if not doc:
            return None
        lines = [line.strip() for line in doc.strip().splitlines() if line.strip()]
        return lines[0] if lines else None

    @classmethod
    def parse_file(cls, file_path: str, content: Optional[str] = None) -> List[SymbolInfo]:
        """Parses a Python file and returns top-level symbols."""
        if content is None:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()

        try:
            tree = ast.parse(content, filename=file_path)
        except SyntaxError as e:
            return [
                SymbolInfo(
                    name=f"SyntaxError: {e.msg}",
                    kind="error",
                    start_line=e.lineno or 1,
                    def_line=e.lineno or 1,
                    end_line=e.lineno or 1,
                    signature=f"line {e.lineno}:{e.offset}"
                )
            ]

        symbols: List[SymbolInfo] = []
        for node in tree.body:
            sym = cls._parse_node(node, parent_name=None)
            if sym:
                symbols.append(sym)

        return symbols

    @classmethod
    def _parse_function_node(
        cls,
        node: Union[ast.FunctionDef, ast.AsyncFunctionDef],
        parent_name: Optional[str]
    ) -> SymbolInfo:
        """Parses FunctionDef or AsyncFunctionDef AST nodes into SymbolInfo."""
        is_async = isinstance(node, ast.AsyncFunctionDef)
        if parent_name:
            kind = "async_method" if is_async else "method"
        else:
            kind = "async_function" if is_async else "function"

        if node.decorator_list:
            start_line = min([node.lineno] + [d.lineno for d in node.decorator_list])
        else:
            start_line = node.lineno

        end_line = getattr(node, "end_lineno", node.lineno)
        sig_args = cls._format_args(node.args)
        sig_ret = cls._format_return(node.returns)
        signature = f"({sig_args}){sig_ret}"

        return SymbolInfo(
            name=node.name,
            kind=kind,
            start_line=start_line,
            def_line=node.lineno,
            end_line=end_line,
            signature=signature,
            docstring=cls._get_docstring_summary(node),
            decorators=cls._format_decorators(node.decorator_list),
            parent=parent_name
        )

    @classmethod
    def _parse_class_node(cls, node: ast.ClassDef, parent_name: Optional[str]) -> SymbolInfo:
        """Parses ClassDef AST nodes and recursively extracts children."""
        if node.decorator_list:
            start_line = min([node.lineno] + [d.lineno for d in node.decorator_list])
        else:
            start_line = node.lineno

        end_line = getattr(node, "end_lineno", node.lineno)
        bases = []
        for b in node.bases:
            try:
                bases.append(ast.unparse(b))
            except Exception:
                bases.append("...")

        class_sym = SymbolInfo(
            name=node.name,
            kind="class",
            start_line=start_line,
            def_line=node.lineno,
            end_line=end_line,
            signature=f"({', '.join(bases)})" if bases else "",
            docstring=cls._get_docstring_summary(node),
            decorators=cls._format_decorators(node.decorator_list),
            bases=bases,
            parent=parent_name
        )

        for child in node.body:
            child_sym = cls._parse_node(child, parent_name=node.name)
            if child_sym:
                class_sym.children.append(child_sym)

        return class_sym

    @classmethod
    def _parse_node(cls, node: ast.AST, parent_name: Optional[str] = None) -> Optional[SymbolInfo]:
        """Dispatches AST nodes to specific parsers."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return cls._parse_function_node(node, parent_name)
        elif isinstance(node, ast.ClassDef):
            return cls._parse_class_node(node, parent_name)
        return None


class PolyglotParser:
    """Fast regex and brace-tracking structural parser for JS/TS, C/C++, and Shell scripts."""

    @staticmethod
    def _find_matching_brace_end(lines: List[str], start_idx: int) -> int:
        """Tracks open/close curly braces starting from line start_idx to find block end."""
        depth = 0
        found_open = False
        re_clean = re.compile(r'//.*$|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
        for i, line in enumerate(lines[start_idx:], start=start_idx):
            clean_line = re_clean.sub('', line)
            for ch in clean_line:
                if ch == '{':
                    depth += 1
                    found_open = True
                elif ch == '}' and found_open:
                    depth -= 1
                    if depth <= 0:
                        return i + 1
        return len(lines)

    @classmethod
    def _match_js_class(cls, stripped: str, idx: int, lines: List[str], line_num: int) -> Optional[SymbolInfo]:
        """Attempts to match and construct a JS/TS class symbol."""
        class_pat = re.compile(r'^(?:\s*export\s+)?(?:\s*default\s+)?class\s+([A-Za-z0-9_$]+)(?:\s+extends\s+([A-Za-z0-9_$.]+))?')
        m = class_pat.match(stripped)
        if not m:
            return None
        name = m.group(1)
        base = [m.group(2)] if m.group(2) else []
        end_line = cls._find_matching_brace_end(lines, idx)
        return SymbolInfo(name=name, kind="class", start_line=line_num, def_line=line_num, end_line=end_line, bases=base)

    @classmethod
    def _match_js_function(
        cls, stripped: str, idx: int, lines: List[str], line_num: int, current_class: Optional[SymbolInfo]
    ) -> Optional[SymbolInfo]:
        """Attempts to match and construct a JS/TS function symbol."""
        func_pat = re.compile(r'^(?:\s*export\s+)?(?:\s*default\s+)?(?:async\s+)?function(?:\s+([A-Za-z0-9_$]+))?\s*\(([^)]*)\)')
        m = func_pat.match(stripped)
        if not m:
            return None
        name = m.group(1) or "anonymous"
        params = m.group(2).strip()
        is_async = "async " in stripped
        end_line = cls._find_matching_brace_end(lines, idx)
        in_class = current_class and line_num <= current_class.end_line
        kind = ("async_method" if is_async else "method") if in_class else ("async_function" if is_async else "function")
        parent = current_class.name if in_class else None
        return SymbolInfo(name=name, kind=kind, start_line=line_num, def_line=line_num, end_line=end_line, signature=f"({params})", parent=parent)

    @classmethod
    def _match_js_arrow(cls, stripped: str, line: str, idx: int, lines: List[str], line_num: int) -> Optional[SymbolInfo]:
        """Attempts to match and construct a JS/TS arrow function symbol."""
        arrow_pat = re.compile(r'^(?:\s*export\s+)?(?:const|let|var)\s+([A-Za-z0-9_$]+)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*(?::\s*[^=]+)?\s*=>')
        m = arrow_pat.match(stripped)
        if not m:
            return None
        name = m.group(1)
        params = m.group(2).strip()
        is_async = "async" in stripped.split('(')[0]
        end_line = cls._find_matching_brace_end(lines, idx) if '{' in line else line_num
        kind = "async_function" if is_async else "function"
        return SymbolInfo(name=name, kind=kind, start_line=line_num, def_line=line_num, end_line=end_line, signature=f"({params}) =>")

    @classmethod
    def _match_js_method(cls, line: str, idx: int, lines: List[str], line_num: int, current_class: SymbolInfo) -> Optional[SymbolInfo]:
        """Attempts to match a JS/TS class method."""
        method_pat = re.compile(r'^\s+(?:(?:public|private|protected|async|static)\s+)*([A-Za-z0-9_$]+)\s*\(([^)]*)\)(?:\s*:\s*[^{]+)?\s*\{')
        m = method_pat.match(line)
        if not m:
            return None
        m_name = m.group(1)
        if m_name in ("if", "for", "while", "switch", "catch"):
            return None
        m_params = m.group(2).strip()
        is_async = "async " in line
        end_line = cls._find_matching_brace_end(lines, idx)
        kind = "async_method" if is_async else "method"
        return SymbolInfo(name=m_name, kind=kind, start_line=line_num, def_line=line_num, end_line=end_line, signature=f"({m_params})", parent=current_class.name)

    @classmethod
    def _process_js_line(
        cls, line: str, idx: int, lines: List[str], current_class: Optional[SymbolInfo]
    ) -> Tuple[Optional[SymbolInfo], Optional[SymbolInfo]]:
        """Processes a single line for JS/TS symbols, returning (top_level_sym, updated_class)."""
        line_num = idx + 1
        stripped = line.strip()

        sym_class = cls._match_js_class(stripped, idx, lines, line_num)
        if sym_class:
            return sym_class, sym_class

        sym_fn = cls._match_js_function(stripped, idx, lines, line_num, current_class)
        if sym_fn:
            if sym_fn.parent and current_class:
                current_class.children.append(sym_fn)
                return None, current_class
            return sym_fn, current_class

        sym_arrow = cls._match_js_arrow(stripped, line, idx, lines, line_num)
        if sym_arrow:
            return sym_arrow, current_class

        if current_class and '{' in line:
            sym_method = cls._match_js_method(line, idx, lines, line_num, current_class)
            if sym_method:
                current_class.children.append(sym_method)

        return None, current_class

    @classmethod
    def parse_js_ts(cls, file_path: str, content: str) -> List[SymbolInfo]:
        """Parses JavaScript and TypeScript source files."""
        lines = content.splitlines()
        symbols: List[SymbolInfo] = []
        current_class: Optional[SymbolInfo] = None

        for idx, line in enumerate(lines):
            if current_class and (idx + 1) > current_class.end_line:
                current_class = None

            sym, current_class = cls._process_js_line(line, idx, lines, current_class)
            if sym:
                symbols.append(sym)

        return symbols

    @classmethod
    def _match_cpp_class(cls, stripped: str, idx: int, lines: List[str], line_num: int) -> Optional[SymbolInfo]:
        """Matches C/C++ class or struct declarations."""
        class_pat = re.compile(r'^(?:class|struct)\s+([A-Za-z0-9_]+)(?:\s*:\s*(?:public|protected|private)\s+([A-Za-z0-9_:]+))?\s*(?:\{|$)')
        m = class_pat.match(stripped)
        if not m:
            return None
        name = m.group(1)
        kind = "struct" if stripped.startswith("struct") else "class"
        base = [m.group(2)] if m.group(2) else []
        end_line = cls._find_matching_brace_end(lines, idx)
        return SymbolInfo(name=name, kind=kind, start_line=line_num, def_line=line_num, end_line=end_line, bases=base)

    @classmethod
    def _match_cpp_func(
        cls, stripped: str, idx: int, lines: List[str], line_num: int, current_class: Optional[SymbolInfo]
    ) -> Optional[SymbolInfo]:
        """Matches C/C++ functions and methods."""
        func_pat = re.compile(r'^(?:(?:inline|static|virtual|const|constexpr|unsigned|signed|void|int|bool|char|float|double|auto|[\w:]+[*&]?)\s+)+([A-Za-z0-9_:]+)\s*\(([^)]*)\)\s*(?:const)?\s*(?:noexcept)?\s*\{')
        m = func_pat.match(stripped)
        if not m:
            return None
        name = m.group(1)
        params = m.group(2).strip()
        end_line = cls._find_matching_brace_end(lines, idx)
        kind = "method" if current_class else "function"
        parent = current_class.name if current_class else None
        return SymbolInfo(name=name, kind=kind, start_line=line_num, def_line=line_num, end_line=end_line, signature=f"({params})", parent=parent)

    @classmethod
    def parse_cpp(cls, file_path: str, content: str) -> List[SymbolInfo]:
        """Parses C and C++ source files."""
        lines = content.splitlines()
        symbols: List[SymbolInfo] = []
        current_class: Optional[SymbolInfo] = None

        for idx, line in enumerate(lines):
            line_num = idx + 1
            stripped = line.strip()

            if current_class and line_num > current_class.end_line:
                current_class = None

            sym_class = cls._match_cpp_class(stripped, idx, lines, line_num)
            if sym_class:
                symbols.append(sym_class)
                current_class = sym_class
                continue

            sym_func = cls._match_cpp_func(stripped, idx, lines, line_num, current_class)
            if sym_func:
                if current_class:
                    current_class.children.append(sym_func)
                else:
                    symbols.append(sym_func)

        return symbols

    @classmethod
    def parse_shell(cls, file_path: str, content: str) -> List[SymbolInfo]:
        """Parses Shell (bash/sh/zsh) scripts for functions."""
        lines = content.splitlines()
        symbols: List[SymbolInfo] = []
        sh_func_pat = re.compile(r'^(?:function\s+)?([a-zA-Z0-9_-]+)\s*(?:\(\))?\s*\{')

        for idx, line in enumerate(lines):
            line_num = idx + 1
            stripped = line.strip()
            m = sh_func_pat.match(stripped)
            if m:
                name = m.group(1)
                end_line = cls._find_matching_brace_end(lines, idx)
                symbols.append(SymbolInfo(
                    name=name,
                    kind="function",
                    start_line=line_num,
                    def_line=line_num,
                    end_line=end_line,
                    signature="()"
                ))

        return symbols


def parse_source_file(file_path: str) -> List[SymbolInfo]:
    """Determines language and parses symbols from file."""
    ext = os.path.splitext(file_path)[1].lower()

    if ext in (".py", ".pyi"):
        return PythonASTParser.parse_file(file_path)

    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    if ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        return PolyglotParser.parse_js_ts(file_path, content)
    if ext in (".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hh", ".ino"):
        return PolyglotParser.parse_cpp(file_path, content)
    if ext in (".sh", ".bash", ".zsh"):
        return PolyglotParser.parse_shell(file_path, content)

    try:
        return PythonASTParser.parse_file(file_path, content)
    except Exception:
        return PolyglotParser.parse_js_ts(file_path, content)


def filter_symbols(symbols: List[SymbolInfo], query: str) -> List[SymbolInfo]:
    """Finds symbols matching query (by name or Class.name)."""
    matched = []
    q_lower = query.lower()

    def _collect(s: SymbolInfo):
        full_name = f"{s.parent}.{s.name}" if s.parent else s.name
        if query in (s.name, full_name) or q_lower in full_name.lower():
            matched.append(s)
        for child in s.children:
            _collect(child)

    for s in symbols:
        _collect(s)

    seen = set()
    unique_matches = []
    for m in matched:
        key = (m.name, m.start_line, m.end_line, m.parent)
        if key not in seen:
            seen.add(key)
            unique_matches.append(m)

    return unique_matches


def _format_symbol_header(sym: SymbolInfo, indent: str) -> str:
    """Formats single symbol line with correct keyword and line numbers."""
    if sym.kind == "class":
        bases_str = f" (bases: {', '.join(sym.bases)})" if sym.bases else ""
        return f"{indent}class {sym.name}{bases_str} [L{sym.start_line}-L{sym.end_line}]"
    if sym.kind == "struct":
        return f"{indent}struct {sym.name} [L{sym.start_line}-L{sym.end_line}]"

    bullet = "• " if sym.parent else ""
    keyword = "async def" if "async" in sym.kind else "def"
    return f"{indent}{bullet}{keyword} {sym.name}{sym.signature} [L{sym.start_line}-L{sym.end_line}]"


def format_outline(file_path: str, symbols: List[SymbolInfo], show_doc: bool = False, total_lines: int = 0) -> str:
    """Formats symbol tree into a compact, human-readable outline."""
    out = [
        f"File: {file_path} (Lines: 1-{total_lines})",
        "─" * 60
    ]

    def render_symbol(sym: SymbolInfo, indent: str = ""):
        """Renders single symbol with decorators, header, and children."""
        if sym.decorators:
            for d in sym.decorators:
                out.append(f"{indent}@{d}")

        out.append(_format_symbol_header(sym, indent))

        if show_doc and sym.docstring:
            out.append(f"{indent}  \"{sym.docstring}\"")

        for child in sym.children:
            render_symbol(child, indent + "  ")

    for s in symbols:
        render_symbol(s)

    return "\n".join(out)


def main():
    """Main CLI entrypoint for AST code outline and structural inspection."""
    parser = argparse.ArgumentParser(description="ast_mapper: High-speed AST & structural code analyzer for AI Agents.")
    parser.add_argument("file", help="Path to source file")
    parser.add_argument("--json", action="store_true", help="Output results as structured JSON")
    parser.add_argument("--outline", action="store_true", default=True, help="Output compact outline (default)")
    parser.add_argument("--search", "--query", "-q", "-s", type=str, default=None, dest="search", help="Search for a specific function/class name")
    parser.add_argument("--show-doc", "--doc", "-d", action="store_true", dest="show_doc", help="Include docstring summaries in outline")

    args = parser.parse_args()

    if not os.path.exists(args.file):
        print(f"Error: File not found: {args.file}", file=sys.stderr)
        sys.exit(1)

    t0 = time.perf_counter()
    symbols = parse_source_file(args.file)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    try:
        with open(args.file, "r", encoding="utf-8", errors="replace") as f:
            total_lines = sum(1 for _ in f)
    except Exception:
        total_lines = 0

    if args.search:
        symbols = filter_symbols(symbols, args.search)

    if args.json:
        result = {
            "file": os.path.abspath(args.file),
            "total_lines": total_lines,
            "elapsed_ms": round(elapsed_ms, 2),
            "count": len(symbols),
            "symbols": [s.to_dict() for s in symbols]
        }
        print(json.dumps(result, indent=2))
    else:
        outline = format_outline(args.file, symbols, show_doc=args.show_doc, total_lines=total_lines)
        print(outline)
        print(f"\n[Analyzed {total_lines} lines in {elapsed_ms:.2f}ms]")


if __name__ == "__main__":
    main()
