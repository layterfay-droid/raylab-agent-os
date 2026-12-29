#!/usr/bin/env python3
"""
code_health.py - Cyclomatic Complexity & Refactor Advisor.
Part of Project Catalyst (Phase 4).

Computes AST Cyclomatic Complexity, line counts, nesting depth, argument counts,
and docstring coverage. Identifies code hotspots with structured refactoring advice.
"""

import argparse
import ast
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class FunctionHealth:
    """Stores complexity and health metrics for a single function or method."""
    name: str
    qualified_name: str
    start_line: int
    end_line: int
    line_count: int
    complexity: int
    nesting_depth: int
    arg_count: int
    has_docstring: bool
    return_count: int
    grade: str
    recommendations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Converts function health info to dictionary."""
        return asdict(self)


@dataclass
class FileHealthReport:
    """Aggregates complexity and maintainability scores for a Python file."""
    file_path: str
    total_functions: int
    avg_complexity: float
    max_complexity: int
    high_complexity_count: int  # > max_complexity threshold
    docstring_coverage_pct: float
    overall_grade: str
    overall_score: int  # 0 to 100
    functions: List[FunctionHealth] = field(default_factory=list)
    file_recommendations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes file health report into a dictionary."""
        return {
            "file_path": self.file_path,
            "total_functions": self.total_functions,
            "avg_complexity": round(self.avg_complexity, 2),
            "max_complexity": self.max_complexity,
            "high_complexity_count": self.high_complexity_count,
            "docstring_coverage_pct": round(self.docstring_coverage_pct, 1),
            "overall_grade": self.overall_grade,
            "overall_score": self.overall_score,
            "functions": [f.to_dict() for f in self.functions],
            "file_recommendations": self.file_recommendations,
        }


class ComplexityVisitor(ast.NodeVisitor):
    """Calculates cyclomatic complexity, nesting depth, returns, and arguments for a function."""

    def __init__(self, func_node: Any, max_complexity: int = 10):
        """Initializes the complexity visitor."""
        self.func_node = func_node
        self.max_complexity = max_complexity
        self.complexity = 1  # Base complexity
        self.current_depth = 0
        self.max_depth = 0
        self.return_count = 0

    def calculate(self) -> Tuple[int, int, int]:
        """Returns (complexity, max_depth, return_count)."""
        for child in self.func_node.body:
            self.visit(child)
        return self.complexity, self.max_depth, self.return_count

    def _enter_nest(self, node: ast.AST):
        """Tracks nesting level as AST is traversed."""
        self.current_depth += 1
        if self.current_depth > self.max_depth:
            self.max_depth = self.current_depth
        self.generic_visit(node)
        self.current_depth -= 1

    def visit_If(self, node: ast.If):
        """Adds complexity for if statement and enters block."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_IfExp(self, node: ast.IfExp):
        """Adds complexity for ternary if expression."""
        self.complexity += 1
        self.generic_visit(node)

    def visit_For(self, node: ast.For):
        """Adds complexity for for loop."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_AsyncFor(self, node: ast.AsyncFor):
        """Adds complexity for async for loop."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_While(self, node: ast.While):
        """Adds complexity for while loop."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_Try(self, node: ast.Try):
        """Enters try block nesting."""
        self._enter_nest(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler):
        """Adds complexity for exception handler block."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_With(self, node: ast.With):
        """Adds complexity for with context block."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_AsyncWith(self, node: ast.AsyncWith):
        """Adds complexity for async with context block."""
        self.complexity += 1
        self._enter_nest(node)

    def visit_BoolOp(self, node: ast.BoolOp):
        """Adds complexity for boolean operations (and / or chains)."""
        self.complexity += max(0, len(node.values) - 1)
        self.generic_visit(node)

    def visit_ListComp(self, node: ast.ListComp):
        """Adds complexity for list comprehension loops and filters."""
        for gen in node.generators:
            self.complexity += 1 + len(gen.ifs)
        self.generic_visit(node)

    def visit_SetComp(self, node: ast.SetComp):
        """Adds complexity for set comprehension loops and filters."""
        for gen in node.generators:
            self.complexity += 1 + len(gen.ifs)
        self.generic_visit(node)

    def visit_DictComp(self, node: ast.DictComp):
        """Adds complexity for dictionary comprehension loops and filters."""
        for gen in node.generators:
            self.complexity += 1 + len(gen.ifs)
        self.generic_visit(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp):
        """Adds complexity for generator expressions."""
        for gen in node.generators:
            self.complexity += 1 + len(gen.ifs)
        self.generic_visit(node)

    def visit_Return(self, node: ast.Return):
        """Tracks return statement count."""
        self.return_count += 1
        self.generic_visit(node)


class FunctionCollector(ast.NodeVisitor):
    """Walks the AST preserving class / module scope hierarchy."""

    def __init__(self, max_complexity: int = 10):
        """Initializes the function collector."""
        self.max_complexity = max_complexity
        self.functions: List[FunctionHealth] = []
        self.scope_stack: List[str] = []

    def current_scope(self) -> str:
        """Returns current dotted scope."""
        return ".".join(self.scope_stack)

    @staticmethod
    def _is_clean_grade(complexity: int, depth: int, lines: int) -> Optional[str]:
        """Checks if function qualifies for grade A or B."""
        if complexity <= 5 and depth <= 3 and lines <= 40:
            return "A (Clean)"
        if complexity <= 10 and depth <= 4 and lines <= 60:
            return "B (Good)"
        return None

    @classmethod
    def _grade_for_function(cls, complexity: int, depth: int, lines: int) -> str:
        """Assigns an individual letter grade to a function."""
        if complexity > 20 or depth > 6:
            return "F (Refactor Needed)"
        if complexity > 15 or depth > 5:
            return "D (Complex)"
        clean_grade = cls._is_clean_grade(complexity, depth, lines)
        if clean_grade is not None:
            return clean_grade
        return "C (Moderate)"

    def _collect_recommendations(
        self,
        complexity: int,
        depth: int,
        line_count: int,
        num_args: int,
        has_doc: bool,
    ) -> List[str]:
        """Generates actionable refactor suggestions for a function."""
        recs: List[str] = []
        if complexity > self.max_complexity:
            recs.append(
                f"High cyclomatic complexity ({complexity} > {self.max_complexity}): "
                "Extract sub-functions or helper methods."
            )
        if depth > 4:
            recs.append(
                f"Deep nesting level ({depth} > 4): "
                "Use guard clauses or early returns to flatten indentation."
            )
        if line_count > 50:
            recs.append(
                f"Long function ({line_count} lines > 50): "
                "Consider breaking down into modular steps."
            )
        if num_args > 5:
            recs.append(
                f"High parameter count ({num_args} > 5): "
                "Bundle related arguments into a dataclass or dict."
            )
        if not has_doc and line_count > 10:
            recs.append("Missing docstring: Add documentation explaining purpose, args, and return types.")
        return recs

    def _inspect_function(self, node: Any):
        """Analyzes complexity and collects health data for a function node."""
        name = node.name
        scope = self.current_scope()
        qual_name = f"{scope}.{name}" if scope else name

        start_line = node.lineno
        end_line = getattr(node, "end_lineno", start_line)
        line_count = end_line - start_line + 1

        doc = ast.get_docstring(node)
        has_doc = doc is not None

        args_obj = node.args
        num_args = len(args_obj.args) + len(args_obj.kwonlyargs)
        if scope and args_obj.args and args_obj.args[0].arg in ("self", "cls"):
            num_args = max(0, num_args - 1)

        visitor = ComplexityVisitor(node, max_complexity=self.max_complexity)
        complexity, depth, return_count = visitor.calculate()

        recs = self._collect_recommendations(complexity, depth, line_count, num_args, has_doc)
        grade = self._grade_for_function(complexity, depth, line_count)

        self.functions.append(
            FunctionHealth(
                name=name,
                qualified_name=qual_name,
                start_line=start_line,
                end_line=end_line,
                line_count=line_count,
                complexity=complexity,
                nesting_depth=depth,
                arg_count=num_args,
                has_docstring=has_doc,
                return_count=return_count,
                grade=grade,
                recommendations=recs,
            )
        )

    def visit_ClassDef(self, node: ast.ClassDef):
        """Pushes class name to scope stack and visits members."""
        self.scope_stack.append(node.name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef):
        """Inspects synchronous function and traverses nested nodes."""
        self._inspect_function(node)
        self.scope_stack.append(node.name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
        """Inspects asynchronous function and traverses nested nodes."""
        self._inspect_function(node)
        self.scope_stack.append(node.name)
        self.generic_visit(node)
        self.scope_stack.pop()


class CodeHealthChecker:
    """Evaluates code complexity, nesting, length, and produces refactor advice."""

    EXCLUDED_DIRS = {
        ".git",
        ".checkpoints",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".tox",
        "build",
        "dist",
        "backups",
        "migration_20261024",
        ".pytest_cache",
    }

    def __init__(self, max_complexity: int = 10):
        """Initializes code health checker with threshold."""
        self.max_complexity = max_complexity

    @staticmethod
    def _calculate_score(high_comp_count: int, avg_comp: float, doc_pct: float) -> Tuple[int, str]:
        """Calculates 0-100 health score and letter grade."""
        score = 100
        score -= min(30, high_comp_count * 10)
        if avg_comp > 8:
            score -= 15
        elif avg_comp > 5:
            score -= 5
        if doc_pct < 50:
            score -= 10
        score = max(10, min(100, score))

        if score >= 90:
            return score, "A (Excellent)"
        if score >= 80:
            return score, "B (Good)"
        if score >= 65:
            return score, "C (Fair)"
        if score >= 50:
            return score, "D (Poor)"
        return score, "F (Refactor Critical)"

    @staticmethod
    def _generate_recommendations(high_comp_count: int, thresh: int, doc_pct: float) -> List[str]:
        """Generates actionable health recommendations."""
        file_recs = []
        if high_comp_count > 0:
            file_recs.append(f"{high_comp_count} function(s) exceed complexity threshold of {thresh}.")
        if doc_pct < 60:
            file_recs.append(f"Docstring coverage is low ({doc_pct:.1f}%). Add docstrings for better maintainability.")
        if not file_recs:
            file_recs.append("Code structure is clean, modular, and healthy.")
        return file_recs

    @staticmethod
    def _parse_source_tree(abs_path: str) -> Tuple[Optional[ast.AST], Optional[str]]:
        """Reads file source and parses AST, returning error message on failure."""
        try:
            with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            return ast.parse(content, filename=abs_path), None
        except Exception as e:
            return None, str(e)

    @staticmethod
    def _empty_report(file_path: str, reason: str, grade: str = "N/A", score: int = 0) -> FileHealthReport:
        """Builds a FileHealthReport for empty, missing, or errored files."""
        return FileHealthReport(
            file_path=file_path,
            total_functions=0,
            avg_complexity=1.0 if score > 0 else 0.0,
            max_complexity=1 if score > 0 else 0,
            high_complexity_count=0,
            docstring_coverage_pct=100.0 if score > 0 else 0.0,
            overall_grade=grade,
            overall_score=score,
            functions=[],
            file_recommendations=[reason],
        )

    @staticmethod
    def _calculate_function_metrics(unique_funcs: List[FunctionHealth], thresh: int) -> Tuple[float, int, int, float]:
        """Calculates average complexity, max complexity, hotspots, and doc coverage."""
        total = len(unique_funcs)
        avg_comp = sum(f.complexity for f in unique_funcs) / total
        max_comp = max(f.complexity for f in unique_funcs)
        high_comp_count = sum(1 for f in unique_funcs if f.complexity > thresh)
        doc_count = sum(1 for f in unique_funcs if f.has_docstring)
        doc_pct = (doc_count / total) * 100.0
        return avg_comp, max_comp, high_comp_count, doc_pct

    def check_file(self, file_path: str, max_complexity: Optional[int] = None) -> FileHealthReport:
        """Analyzes a single Python file for code health and complexity."""
        thresh = max_complexity if max_complexity is not None else self.max_complexity
        abs_path = os.path.abspath(file_path)

        if not os.path.isfile(abs_path):
            return self._empty_report(file_path, f"File not found: {file_path}", grade="N/A", score=0)

        tree, err = self._parse_source_tree(abs_path)
        if tree is None:
            return self._empty_report(abs_path, f"Syntax / Parse error: {err}", grade="Error", score=0)

        collector = FunctionCollector(max_complexity=thresh)
        collector.visit(tree)
        unique_funcs = collector.functions

        if not unique_funcs:
            return self._empty_report(
                abs_path,
                "Module contains no standalone functions or class methods.",
                grade="A (Clean)",
                score=100,
            )

        avg_comp, max_comp, high_comp_count, doc_pct = self._calculate_function_metrics(unique_funcs, thresh)
        score, file_grade = self._calculate_score(high_comp_count, avg_comp, doc_pct)
        file_recs = self._generate_recommendations(high_comp_count, thresh, doc_pct)

        return FileHealthReport(
            file_path=abs_path,
            total_functions=len(unique_funcs),
            avg_complexity=avg_comp,
            max_complexity=max_comp,
            high_complexity_count=high_comp_count,
            docstring_coverage_pct=doc_pct,
            overall_grade=file_grade,
            overall_score=score,
            functions=unique_funcs,
            file_recommendations=file_recs,
        )

    def _collect_py_files(self, abs_dir: str) -> List[str]:
        """Discovers all non-excluded Python files within directory."""
        py_files: List[str] = []
        for root, dirs, files in os.walk(abs_dir):
            dirs[:] = [d for d in dirs if d not in self.EXCLUDED_DIRS and not d.startswith(".")]
            for file in files:
                if file.endswith(".py"):
                    py_files.append(os.path.join(root, file))
        return py_files

    def check_directory(self, dir_path: str, max_complexity: Optional[int] = None) -> Dict[str, Any]:
        """Scans all Python files in a directory."""
        thresh = max_complexity if max_complexity is not None else self.max_complexity
        abs_dir = os.path.abspath(dir_path)
        file_reports: List[Dict[str, Any]] = []

        total_functions = 0
        total_high_comp = 0
        all_complexities: List[int] = []
        py_files = self._collect_py_files(abs_dir)

        for full_path in py_files:
            report = self.check_file(full_path, max_complexity=thresh)
            file_reports.append(report.to_dict())
            total_functions += report.total_functions
            total_high_comp += report.high_complexity_count
            all_complexities.extend(f.complexity for f in report.functions)

        overall_avg_comp = sum(all_complexities) / len(all_complexities) if all_complexities else 1.0
        max_seen = max(all_complexities) if all_complexities else 1

        return {
            "directory": abs_dir,
            "total_files": len(py_files),
            "total_functions": total_functions,
            "total_high_complexity_functions": total_high_comp,
            "overall_avg_complexity": round(overall_avg_comp, 2),
            "max_complexity_seen": max_seen,
            "files": file_reports,
        }


def _format_directory_report(data: Dict[str, Any], summary_only: bool) -> str:
    """Formats directory-level health summary."""
    lines = [
        f"### 🩺 Code Health Report: `{os.path.basename(data['directory'])}`",
        f"- **Directory**: `{data['directory']}`",
        f"- **Files Scanned**: `{data['total_files']}` files | `{data['total_functions']}` functions",
        f"- **Avg Complexity**: `{data['overall_avg_complexity']}` | **Max Complexity**: `{data['max_complexity_seen']}`",
        f"- **High Complexity Hotspots**: `{data['total_high_complexity_functions']}` function(s)",
        "",
    ]
    if not summary_only:
        lines.append("#### 📊 File Breakdown:")
        for f in data.get("files", []):
            rel_name = os.path.basename(f["file_path"])
            lines.append(
                f"- **`{rel_name}`**: Grade `{f['overall_grade']}` "
                f"(Score: {f['overall_score']}/100, Avg CC: {f['avg_complexity']}, Hotspots: {f['high_complexity_count']})"
            )
        lines.append("")
    return "\n".join(lines)


def _format_file_report(data: Dict[str, Any], summary_only: bool) -> str:
    """Formats single file health analysis."""
    fpath = data.get("file_path", "")
    grade = data.get("overall_grade", "N/A")
    score = data.get("overall_score", 0)
    avg_cc = data.get("avg_complexity", 0.0)
    max_cc = data.get("max_complexity", 0)
    hotspots = data.get("high_complexity_count", 0)
    doc_pct = data.get("docstring_coverage_pct", 0.0)
    funcs = data.get("functions", [])
    file_recs = data.get("file_recommendations", [])

    lines = [
        f"### 🩺 Code Health & Complexity Lens: `{os.path.basename(fpath)}`",
        f"- **File**: `{fpath}`",
        f"- **Overall Health**: **Grade `{grade}`** (Score: `{score}/100`)",
        f"- **Functions**: `{len(funcs)}` | **Avg Complexity**: `{avg_cc}` | **Max**: `{max_cc}`",
        f"- **Hotspots (> Threshold)**: `{hotspots}` | **Docstring Coverage**: `{doc_pct}%`",
        "",
    ]

    if file_recs:
        lines.append("#### 💡 General Observations:")
        for r in file_recs:
            lines.append(f"- {r}")
        lines.append("")

    if funcs and not summary_only:
        lines.append("#### 🔍 Function Health Details:")
        for f in funcs:
            qname = f["qualified_name"]
            cc = f["complexity"]
            depth = f["nesting_depth"]
            flen = f["line_count"]
            fgrade = f["grade"]
            recs = f.get("recommendations", [])
            lines.append(f"- **`{qname}`** (L{f['start_line']}-L{f['end_line']}): CC `{cc}` | Depth `{depth}` | `{flen}` lines | Grade `{fgrade}`")
            for rec in recs:
                lines.append(f"  - ⚠️ *Advice*: {rec}")
        lines.append("")

    return "\n".join(lines)


def format_health_report(data: Dict[str, Any], summary_only: bool = False) -> str:
    """Formats file or directory health report into structured Markdown."""
    if "directory" in data:
        return _format_directory_report(data, summary_only)
    return _format_file_report(data, summary_only)


def main() -> int:
    """Main CLI entry point for code health checker."""
    parser = argparse.ArgumentParser(
        description="code_health.py - Cyclomatic Complexity & Refactor Advisor (Project Catalyst Phase 4)"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    check_parser = subparsers.add_parser("check", help="Check complexity and health of a file or directory")
    check_parser.add_argument("target", help="File or directory path to check")
    check_parser.add_argument("--max-complexity", type=int, default=10, help="Complexity threshold (default: 10)")
    check_parser.add_argument("--summary", action="store_true", help="Print summary overview only")
    check_parser.add_argument("--json", action="store_true", help="Output raw JSON format")

    args = parser.parse_args()

    if not args.command or args.command != "check":
        parser.print_help()
        return 1

    checker = CodeHealthChecker(max_complexity=args.max_complexity)

    if os.path.isdir(args.target):
        result = checker.check_directory(args.target, max_complexity=args.max_complexity)
    else:
        report = checker.check_file(args.target, max_complexity=args.max_complexity)
        result = report.to_dict()

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(format_health_report(result, summary_only=args.summary))

    return 0


if __name__ == "__main__":
    sys.exit(main())
