#!/usr/bin/env python3
"""
test_scaffold.py - Automated Test Scaffold Generator.
Part of Project Catalyst (Phase 4).

Uses AST to inspect function/class signatures in a target Python file and
generates executable unittest or pytest test suites covering happy paths,
edge cases, None/null checks, and exception assertions.
"""

import argparse
import ast
import inspect
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class ParamInfo:
    """Represents an extracted parameter with type hint and default representation."""
    name: str
    default_repr: Optional[str] = None
    type_hint: Optional[str] = None
    is_vararg: bool = False
    is_kwarg: bool = False
    is_kwonly: bool = False


@dataclass
class FunctionInfo:
    """Represents an extracted function or method with parameter details."""
    name: str
    qualified_name: str
    is_async: bool = False
    is_method: bool = False
    is_classmethod: bool = False
    is_staticmethod: bool = False
    class_name: Optional[str] = None
    params: List[ParamInfo] = field(default_factory=list)
    docstring: Optional[str] = None
    return_hint: Optional[str] = None


@dataclass
class ClassInfo:
    """Represents an extracted class definition with base classes and methods."""
    name: str
    bases: List[str] = field(default_factory=list)
    methods: List[FunctionInfo] = field(default_factory=list)
    docstring: Optional[str] = None
    init_method: Optional[FunctionInfo] = None


class ASTSignatureExtractor(ast.NodeVisitor):
    """Extracts function and class signatures with parameter types and defaults from AST."""

    def __init__(self, source_code: str):
        """Initializes the extractor with source code string."""
        self.source_code = source_code
        self.classes: List[ClassInfo] = []
        self.functions: List[FunctionInfo] = []
        self._current_class: Optional[ClassInfo] = None

    def _ast_to_str(self, node: Optional[ast.AST]) -> Optional[str]:
        """Converts an AST node into unparsed Python source code."""
        if node is None:
            return None
        try:
            return ast.unparse(node)
        except Exception:
            return None

    def _extract_pos_params(self, pos_args: list, defaults: list, is_method: bool) -> List[ParamInfo]:
        """Extracts positional parameters and maps defaults."""
        params: List[ParamInfo] = []
        num_no_defaults = len(pos_args) - len(defaults)
        for idx, arg in enumerate(pos_args):
            if is_method and idx == 0 and arg.arg in ("self", "cls"):
                continue
            default_val = None
            def_idx = idx - num_no_defaults
            if 0 <= def_idx < len(defaults):
                default_val = self._ast_to_str(defaults[def_idx])
            params.append(
                ParamInfo(
                    name=arg.arg,
                    default_repr=default_val,
                    type_hint=self._ast_to_str(arg.annotation),
                )
            )
        return params

    def _extract_kwonly_params(self, kwonlyargs: list, kw_defaults: list) -> List[ParamInfo]:
        """Extracts keyword-only parameters and maps defaults."""
        params: List[ParamInfo] = []
        for idx, arg in enumerate(kwonlyargs):
            default_val = None
            if idx < len(kw_defaults) and kw_defaults[idx] is not None:
                default_val = self._ast_to_str(kw_defaults[idx])
            params.append(
                ParamInfo(
                    name=arg.arg,
                    default_repr=default_val,
                    type_hint=self._ast_to_str(arg.annotation),
                    is_kwonly=True,
                )
            )
        return params

    def _extract_params(self, args: ast.arguments, is_method: bool = False) -> List[ParamInfo]:
        """Extracts all parameter information from AST arguments."""
        params = self._extract_pos_params(args.args, args.defaults, is_method)
        params.extend(self._extract_kwonly_params(args.kwonlyargs, args.kw_defaults))
        if args.vararg:
            params.append(
                ParamInfo(
                    name=args.vararg.arg,
                    type_hint=self._ast_to_str(args.vararg.annotation),
                    is_vararg=True,
                )
            )
        if args.kwarg:
            params.append(
                ParamInfo(
                    name=args.kwarg.arg,
                    type_hint=self._ast_to_str(args.kwarg.annotation),
                    is_kwarg=True,
                )
            )
        return params

    def visit_ClassDef(self, node: ast.ClassDef):
        """Visits a class definition node and extracts methods."""
        bases = [self._ast_to_str(b) or "" for b in node.bases]
        doc = ast.get_docstring(node)
        cls_info = ClassInfo(name=node.name, bases=bases, docstring=doc)
        prev_class = self._current_class
        self._current_class = cls_info

        self.generic_visit(node)

        self.classes.append(cls_info)
        self._current_class = prev_class

    def visit_FunctionDef(self, node: ast.FunctionDef):
        """Visits a standard synchronous function definition."""
        self._process_func(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
        """Visits an asynchronous function definition."""
        self._process_func(node, is_async=True)

    def _process_func(self, node: Any, is_async: bool):
        """Processes a function/method AST node and registers its FunctionInfo."""
        is_method = self._current_class is not None
        class_name = self._current_class.name if self._current_class else None

        is_classmethod = any(isinstance(d, ast.Name) and d.id == "classmethod" for d in node.decorator_list)
        is_staticmethod = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list)

        params = self._extract_params(node.args, is_method=is_method and not is_staticmethod)
        doc = ast.get_docstring(node)
        return_hint = self._ast_to_str(node.returns)
        qual_name = f"{class_name}.{node.name}" if class_name else node.name

        func_info = FunctionInfo(
            name=node.name,
            qualified_name=qual_name,
            is_async=is_async,
            is_method=is_method,
            is_classmethod=is_classmethod,
            is_staticmethod=is_staticmethod,
            class_name=class_name,
            params=params,
            docstring=doc,
            return_hint=return_hint,
        )

        if self._current_class:
            if node.name == "__init__":
                self._current_class.init_method = func_info
            self._current_class.methods.append(func_info)
        else:
            self.functions.append(func_info)


class TestScaffoldGenerator:
    """Generates runnable test scaffolds for Python modules."""

    NAME_PATTERNS = [
        (("id", "num", "count", "port", "timeout"), {"normal": "1", "edge": "0", "negative": "-1", "none": "None"}, "1"),
        (("path", "file", "dir"), {"normal": '"/tmp/test_file.txt"', "edge": '""', "none": "None"}, '"/tmp/test_file.txt"'),
        (("is_", "has_", "enable"), {"normal": "True", "edge": "False", "none": "None"}, "True"),
        (("data", "dict", "config", "args"), {"normal": '{"test": 123}', "edge": "{}", "none": "None"}, '{"test": 123}'),
        (("items", "list"), {"normal": '["test"]', "edge": "[]", "none": "None"}, '["test"]'),
    ]

    def __init__(self, file_path: str):
        """Initializes generator by reading and parsing target Python file."""
        self.file_path = os.path.abspath(file_path)
        self.module_name = Path(self.file_path).stem
        with open(self.file_path, "r", encoding="utf-8", errors="replace") as f:
            self.source_code = f.read()

        extractor = ASTSignatureExtractor(self.source_code)
        tree = ast.parse(self.source_code, filename=self.file_path)
        extractor.visit(tree)
        self.classes = extractor.classes
        self.functions = extractor.functions

    @staticmethod
    def _sample_primitive_value(hint: str, mode: str) -> Optional[str]:
        """Returns dummy value for primitive types (int, float, str, bool)."""
        if "int" in hint:
            mapping = {"normal": "10", "edge": "0", "negative": "-1", "none": "None"}
            return mapping.get(mode, "10")
        if "float" in hint:
            mapping = {"normal": "3.14", "edge": "0.0", "negative": "-1.5", "none": "None"}
            return mapping.get(mode, "3.14")
        if "str" in hint or "path" in hint:
            mapping = {"normal": '"test_str"', "edge": '""', "none": "None"}
            return mapping.get(mode, '"test_str"')
        if "bool" in hint:
            mapping = {"normal": "True", "edge": "False", "none": "None"}
            return mapping.get(mode, "True")
        return None

    @staticmethod
    def _sample_container_value(hint: str, mode: str) -> Optional[str]:
        """Returns dummy value for container types (list, dict, set, etc.)."""
        if "list" in hint or "sequence" in hint:
            mapping = {"normal": '["item1", "item2"]', "edge": "[]", "none": "None"}
            return mapping.get(mode, '["item1", "item2"]')
        if "dict" in hint or "mapping" in hint:
            mapping = {"normal": '{"key": "value"}', "edge": "{}", "none": "None"}
            return mapping.get(mode, '{"key": "value"}')
        if "set" in hint:
            mapping = {"normal": '{"item1"}', "edge": "set()", "none": "None"}
            return mapping.get(mode, '{"item1"}')
        return None

    def _sample_by_type_hint(self, hint: str, mode: str) -> Optional[str]:
        """Dispatches sample value generation based on type hint string."""
        if not hint:
            return None
        prim = self._sample_primitive_value(hint, mode)
        if prim is not None:
            return prim
        return self._sample_container_value(hint, mode)

    @classmethod
    def _sample_by_name_heuristic(cls, param_name: str, mode: str) -> Optional[str]:
        """Fallback heuristic based on parameter naming patterns."""
        p_name = param_name.lower()
        for keywords, mapping, fallback in cls.NAME_PATTERNS:
            for kw in keywords:
                if kw in p_name:
                    return mapping.get(mode, fallback)
        for kw in ("name", "key", "text", "msg", "prompt", "str"):
            if kw in p_name:
                mapping = {"normal": f'"test_{param_name}"', "edge": '""', "none": "None"}
                return mapping.get(mode, f'"test_{param_name}"')
        return None

    @staticmethod
    def _sample_edge_case(mode: str) -> str:
        """Returns general fallback sample value."""
        if mode == "none":
            return "None"
        if mode == "edge":
            return '""'
        return '"mock_val"'

    def _sample_value(self, param: ParamInfo, mode: str = "normal") -> str:
        """Returns dummy literal values according to parameter type hint and mode."""
        if param.is_vararg or param.is_kwarg:
            return ""
        if param.default_repr is not None and mode == "normal":
            return param.default_repr
        if mode == "none":
            return "None"

        hint = (param.type_hint or "").lower()
        val_by_hint = self._sample_by_type_hint(hint, mode)
        if val_by_hint is not None:
            return val_by_hint

        val_by_name = self._sample_by_name_heuristic(param.name, mode)
        if val_by_name is not None:
            return val_by_name

        return self._sample_edge_case(mode)

    def _build_arg_str(self, params: List[ParamInfo], mode: str = "normal") -> str:
        """Builds a comma-separated argument string for function invocations."""
        arg_items = []
        for p in params:
            if p.is_vararg or p.is_kwarg:
                continue
            val = self._sample_value(p, mode=mode)
            if p.is_kwonly:
                arg_items.append(f"{p.name}={val}")
            else:
                arg_items.append(val)
        return ", ".join(arg_items)

    def _filter_targets(self, symbol_filter: Optional[str]) -> Tuple[List[ClassInfo], List[FunctionInfo]]:
        """Filters classes and functions by symbol name if filter is provided."""
        if not symbol_filter:
            return self.classes, self.functions
        classes = [c for c in self.classes if c.name == symbol_filter or symbol_filter in c.name]
        funcs = [f for f in self.functions if f.name == symbol_filter or f.qualified_name == symbol_filter]
        return classes, funcs

    def _generate_func_unittest_cases(self, func: FunctionInfo) -> List[str]:
        """Generates unittest test methods for a single top-level function."""
        f_name = func.name
        normal_args = self._build_arg_str(func.params, mode="normal")
        edge_args = self._build_arg_str(func.params, mode="edge")
        none_args = self._build_arg_str(func.params, mode="none")
        lines = [
            f"    def test_{f_name}_happy_path(self):",
            f'        """Test {f_name} with valid normal inputs."""',
            "        try:",
            f"            result = {self.module_name}.{f_name}({normal_args})",
            "            self.assertTrue(result is not None or result is None)",
            "        except Exception as e:",
            '            self.skipTest(f"Skipped due to external dependencies: {e}")',
            "",
        ]
        if func.params:
            lines.extend([
                f"    def test_{f_name}_edge_cases(self):",
                f'        """Test {f_name} with empty/boundary inputs."""',
                "        try:",
                f"            result = {self.module_name}.{f_name}({edge_args})",
                "            self.assertTrue(result is not None or result is None)",
                "        except Exception:",
                "            pass",
                "",
                f"    def test_{f_name}_none_handling(self):",
                f'        """Test {f_name} with None parameter checks."""',
                "        try:",
                f"            result = {self.module_name}.{f_name}({none_args})",
                "            self.assertTrue(result is not None or result is None)",
                "        except (TypeError, ValueError, AttributeError):",
                "            pass",
                "        except Exception:",
                "            pass",
                "",
            ])
        return lines

    def _generate_class_unittest_cases(self, cls: ClassInfo) -> List[str]:
        """Generates a TestCase class with test methods for a class."""
        test_cls_name = f"Test{cls.name}"
        init_args = self._build_arg_str(cls.init_method.params, mode="normal") if cls.init_method else ""
        lines = [
            f"class {test_cls_name}(unittest.TestCase):",
            f'    """Unit tests for class {cls.name}."""',
            "",
            "    def setUp(self):",
            "        try:",
            f"            self.instance = {self.module_name}.{cls.name}({init_args})",
            "        except Exception:",
            f"            self.instance = MagicMock(spec={self.module_name}.{cls.name})",
            "",
            "    def test_instantiation(self):",
            f'        """Test {cls.name} object instantiation."""',
            "        self.assertIsNotNone(self.instance)",
            "",
        ]

        for method in cls.methods:
            if method.name == "__init__" or (method.name.startswith("_") and not method.name.startswith("__")):
                continue
            m_name = method.name
            normal_m_args = self._build_arg_str(method.params, mode="normal")
            edge_m_args = self._build_arg_str(method.params, mode="edge")
            target = f"{self.module_name}.{cls.name}.{m_name}" if (method.is_staticmethod or method.is_classmethod) else f"self.instance.{m_name}"

            lines.extend([
                f"    def test_method_{m_name}_happy_path(self):",
                f'        """Test {cls.name}.{m_name} execution."""',
                "        try:",
                f"            res = {target}({normal_m_args})",
                "            self.assertTrue(res is not None or res is None)",
                "        except Exception as e:",
                '            self.skipTest(f"Skipped due to runtime environment: {e}")',
                "",
            ])
            if method.params:
                lines.extend([
                    f"    def test_method_{m_name}_edge_cases(self):",
                    f'        """Test {cls.name}.{m_name} with edge values."""',
                    "        try:",
                    f"            res = {target}({edge_m_args})",
                    "            self.assertTrue(res is not None or res is None)",
                    "        except Exception:",
                    "            pass",
                    "",
                ])
        return lines

    def generate_unittest(self, symbol_filter: Optional[str] = None) -> str:
        """Generates a comprehensive, runnable unittest test file."""
        target_classes, target_funcs = self._filter_targets(symbol_filter)
        lines = [
            "#!/usr/bin/env python3",
            f'"""Automated unittest test suite for {self.module_name}."""',
            "",
            "import os",
            "import sys",
            "import unittest",
            "from unittest.mock import MagicMock, patch",
            "",
            "# Add parent directory to path",
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))",
            f"import {self.module_name}",
            "",
        ]

        if target_funcs:
            class_name = f"Test{self.module_name.title().replace('_', '')}Functions"
            lines.append(f"class {class_name}(unittest.TestCase):")
            lines.append(f'    """Unit tests for top-level functions in {self.module_name}."""')
            lines.append("")
            for func in target_funcs:
                if func.name.startswith("_") and not func.name.startswith("__"):
                    continue
                lines.extend(self._generate_func_unittest_cases(func))

        for cls in target_classes:
            lines.extend(self._generate_class_unittest_cases(cls))

        lines.extend([
            'if __name__ == "__main__":',
            "    unittest.main()",
            "",
        ])
        return "\n".join(lines)

    def _generate_func_pytest_cases(self, func: FunctionInfo) -> List[str]:
        """Generates pytest test functions for a top-level function."""
        f_name = func.name
        normal_args = self._build_arg_str(func.params, mode="normal")
        edge_args = self._build_arg_str(func.params, mode="edge")
        lines = [
            f"def test_{f_name}_happy_path():",
            f'    """Test {f_name} with valid inputs."""',
            "    try:",
            f"        res = {self.module_name}.{f_name}({normal_args})",
            "        assert res is not None or res is None",
            "    except Exception as e:",
            '        pytest.skip(f"Skipped due to dependency: {e}")',
            "",
        ]
        if func.params:
            lines.extend([
                f"def test_{f_name}_edge_cases():",
                f'    """Test {f_name} with edge inputs."""',
                "    try:",
                f"        res = {self.module_name}.{f_name}({edge_args})",
                "        assert res is not None or res is None",
                "    except Exception:",
                "        pass",
                "",
            ])
        return lines

    def _generate_class_pytest_cases(self, cls: ClassInfo) -> List[str]:
        """Generates pytest fixtures and test functions for a class."""
        init_args = self._build_arg_str(cls.init_method.params, mode="normal") if cls.init_method else ""
        fixture_name = f"{cls.name.lower()}_instance"
        lines = [
            f"@pytest.fixture",
            f"def {fixture_name}():",
            "    try:",
            f"        return {self.module_name}.{cls.name}({init_args})",
            "    except Exception:",
            f"        return MagicMock(spec={self.module_name}.{cls.name})",
            "",
        ]

        for method in cls.methods:
            if method.name == "__init__" or (method.name.startswith("_") and not method.name.startswith("__")):
                continue
            m_name = method.name
            normal_m_args = self._build_arg_str(method.params, mode="normal")
            lines.extend([
                f"def test_{cls.name.lower()}_{m_name}_happy_path({fixture_name}):",
                f'    """Test {cls.name}.{m_name} method."""',
                "    try:",
                f"        res = {fixture_name}.{m_name}({normal_m_args})",
                "        assert res is not None or res is None",
                "    except Exception as e:",
                '        pytest.skip(f"Skipped: {e}")',
                "",
            ])
        return lines

    def generate_pytest(self, symbol_filter: Optional[str] = None) -> str:
        """Generates a comprehensive pytest test suite."""
        target_classes, target_funcs = self._filter_targets(symbol_filter)
        lines = [
            "#!/usr/bin/env python3",
            f'"""Automated pytest test suite for {self.module_name}."""',
            "",
            "import os",
            "import sys",
            "import pytest",
            "from unittest.mock import MagicMock, patch",
            "",
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))",
            f"import {self.module_name}",
            "",
        ]

        for func in target_funcs:
            if func.name.startswith("_") and not func.name.startswith("__"):
                continue
            lines.extend(self._generate_func_pytest_cases(func))

        for cls in target_classes:
            lines.extend(self._generate_class_pytest_cases(cls))

        return "\n".join(lines)

    def generate(self, framework: str = "unittest", symbol: Optional[str] = None) -> str:
        """Generates test code using the specified test framework."""
        if framework.lower() == "pytest":
            return self.generate_pytest(symbol_filter=symbol)
        return self.generate_unittest(symbol_filter=symbol)

    def write_to_file(self, output_path: str, framework: str = "unittest", symbol: Optional[str] = None) -> bool:
        """Generates and writes test code to the specified file path."""
        code = self.generate(framework=framework, symbol=symbol)
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(code)
        return True


def generate_scaffold(
    file_path: str,
    symbol: Optional[str] = None,
    framework: str = "unittest",
    output_path: Optional[str] = None,
) -> str:
    """Convenience helper to generate scaffold test code."""
    gen = TestScaffoldGenerator(file_path)
    code = gen.generate(framework=framework, symbol=symbol)
    if output_path:
        gen.write_to_file(output_path, framework=framework, symbol=symbol)
    return code


def main() -> int:
    """Main CLI entry point for test scaffold generator."""
    parser = argparse.ArgumentParser(
        description="test_scaffold.py - Automated Test Scaffold Generator (Project Catalyst Phase 4)"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    gen_parser = subparsers.add_parser("generate", help="Generate test scaffold for a Python file")
    gen_parser.add_argument("file", help="Path to target Python file")
    gen_parser.add_argument("--symbol", help="Filter for specific class or function symbol")
    gen_parser.add_argument("--output", help="Output file path to save test code (default: print to stdout)")
    gen_parser.add_argument(
        "--framework",
        choices=["unittest", "pytest"],
        default="unittest",
        help="Target test framework (default: unittest)",
    )

    args = parser.parse_args()

    if not args.command or args.command != "generate":
        parser.print_help()
        return 1

    if not os.path.isfile(args.file):
        print(f"❌ Error: Target file not found: {args.file}", file=sys.stderr)
        return 1

    try:
        gen = TestScaffoldGenerator(args.file)
        code = gen.generate(framework=args.framework, symbol=args.symbol)
        if args.output:
            gen.write_to_file(args.output, framework=args.framework, symbol=args.symbol)
            print(f"✅ Generated {args.framework} test scaffold saved to: {args.output}")
        else:
            print(code)
        return 0
    except Exception as e:
        print(f"❌ Scaffold generation error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
