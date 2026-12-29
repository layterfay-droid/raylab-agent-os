#!/usr/bin/env python3
"""
surgical_ast_patcher.py - AST-aware surgical code replacement & manipulation tool.
Part of Project Catalyst (Phase 1).

Provides symbol-level extraction, replacement, insertion, and deletion for Python code
without relying on fragile line numbers, preventing indentation corruption and line-drift bugs.
"""

import ast
import argparse
import json
import os
import shutil
import sys
import textwrap
from dataclasses import dataclass
from typing import List, Optional, Tuple, Dict, Any, Union


@dataclass
class TargetLocation:
    node: Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef]
    name: str
    qualified_name: str
    kind: str
    start_line: int
    def_line: int
    end_line: int
    indent: str
    parent_name: Optional[str] = None


class ASTSymbolFinder:
    """Finds AST symbols with qualified names and line positions."""

    @classmethod
    def find_symbols(cls, tree: ast.AST, lines: List[str]) -> List[TargetLocation]:
        locations: List[TargetLocation] = []

        def get_indent(line_num: int) -> str:
            if 1 <= line_num <= len(lines):
                line = lines[line_num - 1]
                return line[:len(line) - len(line.lstrip())]
            return ""

        def traverse(node: ast.AST, parent_prefix: str = "", parent_name: Optional[str] = None):
            for child in getattr(node, "body", []):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    is_async = isinstance(child, ast.AsyncFunctionDef)
                    kind = ("async_method" if is_async else "method") if parent_name else ("async_function" if is_async else "function")
                    start_line = min([child.lineno] + [d.lineno for d in child.decorator_list]) if child.decorator_list else child.lineno
                    end_line = getattr(child, "end_lineno", child.lineno)
                    qname = f"{parent_prefix}{child.name}"
                    indent = get_indent(start_line)

                    loc = TargetLocation(
                        node=child,
                        name=child.name,
                        qualified_name=qname,
                        kind=kind,
                        start_line=start_line,
                        def_line=child.lineno,
                        end_line=end_line,
                        indent=indent,
                        parent_name=parent_name
                    )
                    locations.append(loc)

                elif isinstance(child, ast.ClassDef):
                    start_line = min([child.lineno] + [d.lineno for d in child.decorator_list]) if child.decorator_list else child.lineno
                    end_line = getattr(child, "end_lineno", child.lineno)
                    qname = f"{parent_prefix}{child.name}"
                    indent = get_indent(start_line)

                    loc = TargetLocation(
                        node=child,
                        name=child.name,
                        qualified_name=qname,
                        kind="class",
                        start_line=start_line,
                        def_line=child.lineno,
                        end_line=end_line,
                        indent=indent,
                        parent_name=parent_name
                    )
                    locations.append(loc)
                    traverse(child, parent_prefix=f"{qname}.", parent_name=child.name)

        traverse(tree)
        return locations

    @classmethod
    def locate_symbol(cls, file_path: str, symbol_query: str) -> Tuple[TargetLocation, List[str]]:
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")

        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()

        lines = content.splitlines(keepends=True)
        try:
            tree = ast.parse(content, filename=file_path)
        except SyntaxError as e:
            raise SyntaxError(f"Target file has syntax error at line {e.lineno}: {e.msg}")

        all_symbols = cls.find_symbols(tree, lines)

        # 1. Exact match on qualified_name
        exact_qname = [s for s in all_symbols if s.qualified_name == symbol_query]
        if len(exact_qname) == 1:
            return exact_qname[0], lines

        # 2. Exact match on name
        exact_name = [s for s in all_symbols if s.name == symbol_query]
        if len(exact_name) == 1:
            return exact_name[0], lines
        elif len(exact_name) > 1:
            candidates = [s.qualified_name for s in exact_name]
            raise ValueError(f"Ambiguous symbol '{symbol_query}'. Multiple matches found: {candidates}. Please use the fully-qualified name (e.g. {candidates[0]}).")

        # 3. Case-insensitive lookup
        ci_matches = [s for s in all_symbols if s.qualified_name.lower() == symbol_query.lower() or s.name.lower() == symbol_query.lower()]
        if len(ci_matches) == 1:
            return ci_matches[0], lines
        elif len(ci_matches) > 1:
            candidates = [s.qualified_name for s in ci_matches]
            raise ValueError(f"Ambiguous symbol '{symbol_query}'. Matches: {candidates}")

        all_names = [s.qualified_name for s in all_symbols]
        raise ValueError(f"Symbol '{symbol_query}' not found in {file_path}. Available symbols: {all_names}")


def read_code_input(code_arg: Optional[str], code_file_arg: Optional[str]) -> str:
    """Reads replacement code from string, file, or stdin."""
    if code_file_arg:
        if code_file_arg == "-":
            return sys.stdin.read()
        if not os.path.exists(code_file_arg):
            raise FileNotFoundError(f"Code file not found: {code_file_arg}")
        with open(code_file_arg, "r", encoding="utf-8") as f:
            return f.read()
    elif code_arg is not None:
        if code_arg == "-":
            return sys.stdin.read()
        return code_arg
    else:
        raise ValueError("Must provide either --code or --code-file")


def format_replacement_code(code_str: str, target_indent: str) -> str:
    """Dedent input code and apply target indentation to all non-empty lines."""
    dedented = textwrap.dedent(code_str.strip("\r\n"))
    lines = dedented.splitlines()
    reindented_lines = []
    for line in lines:
        if line.strip():
            reindented_lines.append(target_indent + line)
        else:
            reindented_lines.append("")
    return "\n".join(reindented_lines) + "\n"


def create_backup(file_path: str):
    """Creates .bak backup of file."""
    bak_path = file_path + ".bak"
    shutil.copy2(file_path, bak_path)


def validate_python_ast(content: str, filename: str = "<patched_content>") -> ast.AST:
    """Validates that python content parses cleanly."""
    return ast.parse(content, filename=filename)


# --- Commands ---

def cmd_extract(file_path: str, symbol: str, json_output: bool = False):
    target, lines = ASTSymbolFinder.locate_symbol(file_path, symbol)
    extracted_lines = lines[target.start_line - 1 : target.end_line]
    extracted_code = "".join(extracted_lines)

    if json_output:
        res = {
            "file": os.path.abspath(file_path),
            "symbol": target.qualified_name,
            "kind": target.kind,
            "start_line": target.start_line,
            "end_line": target.end_line,
            "code": extracted_code
        }
        print(json.dumps(res, indent=2))
    else:
        print(f"# Symbol: {target.qualified_name} ({target.kind}) [L{target.start_line}-L{target.end_line}] in {file_path}")
        print(extracted_code, end="")


def cmd_replace(file_path: str, symbol: str, new_code_raw: str, no_backup: bool = False) -> bool:
    target, lines = ASTSymbolFinder.locate_symbol(file_path, symbol)
    formatted_code = format_replacement_code(new_code_raw, target.indent)

    # Validate replacement syntax
    try:
        ast.parse(textwrap.dedent(new_code_raw.strip("\r\n")), filename="<replacement_code>")
    except SyntaxError as e:
        print(f"Error: Replacement code has invalid syntax (line {e.lineno}): {e.msg}", file=sys.stderr)
        return False

    # Construct new file content
    before_lines = lines[: target.start_line - 1]
    after_lines = lines[target.end_line :]
    new_content = "".join(before_lines) + formatted_code + "".join(after_lines)

    # Validate final file syntax
    try:
        validate_python_ast(new_content, filename=file_path)
    except SyntaxError as e:
        print(f"Error: Patched file syntax verification failed at line {e.lineno}: {e.msg}", file=sys.stderr)
        print("Aborting. Target file was NOT modified.", file=sys.stderr)
        return False

    # Create backup
    if not no_backup:
        create_backup(file_path)

    with open(file_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    new_line_count = len(formatted_code.splitlines())
    print(f"Successfully replaced '{target.qualified_name}' (previously L{target.start_line}-L{target.end_line}) with {new_line_count} lines in {file_path}")
    return True


def cmd_insert(file_path: str, symbol: str, new_code_raw: str, position: str = "after", no_backup: bool = False) -> bool:
    target, lines = ASTSymbolFinder.locate_symbol(file_path, symbol)
    formatted_code = format_replacement_code(new_code_raw, target.indent)

    # Pre-validate insertion code
    try:
        ast.parse(textwrap.dedent(new_code_raw.strip("\r\n")), filename="<insertion_code>")
    except SyntaxError as e:
        print(f"Error: Inserted code has invalid syntax (line {e.lineno}): {e.msg}", file=sys.stderr)
        return False

    if position == "after":
        before_lines = lines[: target.end_line]
        after_lines = lines[target.end_line :]
        new_content = "".join(before_lines) + "\n" + formatted_code + "".join(after_lines)
    else:  # before
        before_lines = lines[: target.start_line - 1]
        after_lines = lines[target.start_line - 1 :]
        new_content = "".join(before_lines) + formatted_code + "\n" + "".join(after_lines)

    try:
        validate_python_ast(new_content, filename=file_path)
    except SyntaxError as e:
        print(f"Error: Patched file syntax verification failed at line {e.lineno}: {e.msg}", file=sys.stderr)
        print("Aborting. Target file was NOT modified.", file=sys.stderr)
        return False

    if not no_backup:
        create_backup(file_path)

    with open(file_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    print(f"Successfully inserted code {position} '{target.qualified_name}' in {file_path}")
    return True


def cmd_delete(file_path: str, symbol: str, no_backup: bool = False) -> bool:
    target, lines = ASTSymbolFinder.locate_symbol(file_path, symbol)

    before_lines = lines[: target.start_line - 1]
    after_lines = lines[target.end_line :]

    new_content = "".join(before_lines) + "".join(after_lines)

    try:
        validate_python_ast(new_content, filename=file_path)
    except SyntaxError as e:
        print(f"Error: Patched file syntax verification failed at line {e.lineno}: {e.msg}", file=sys.stderr)
        print("Aborting. Target file was NOT modified.", file=sys.stderr)
        return False

    if not no_backup:
        create_backup(file_path)

    with open(file_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    print(f"Successfully deleted '{target.qualified_name}' (L{target.start_line}-L{target.end_line}) from {file_path}")
    return True


def cmd_rollback(file_path: str) -> bool:
    bak_path = file_path + ".bak"
    if not os.path.exists(bak_path):
        print(f"Error: Backup file {bak_path} does not exist.", file=sys.stderr)
        return False

    # Check that backup parses
    with open(bak_path, "r", encoding="utf-8") as f:
        bak_content = f.read()

    try:
        ast.parse(bak_content, filename=bak_path)
    except SyntaxError as e:
        print(f"Warning: Backup file has syntax error at line {e.lineno}: {e.msg}", file=sys.stderr)

    shutil.copy2(bak_path, file_path)
    print(f"Successfully restored {file_path} from backup {bak_path}")
    return True


def main():
    parser = argparse.ArgumentParser(description="surgical_ast_patcher: AST-aware symbol replacement & modification tool.")
    subparsers = parser.add_subparsers(dest="command", required=True, help="Command to execute")

    # extract
    p_extract = subparsers.add_parser("extract", help="Extract code for a target symbol")
    p_extract.add_argument("file", help="Path to python source file")
    p_extract.add_argument("--symbol", required=True, help="Symbol name (e.g. func_name or Class.method)")
    p_extract.add_argument("--json", action="store_true", help="Output extraction in JSON format")

    # replace
    p_replace = subparsers.add_parser("replace", help="Replace target symbol with new code")
    p_replace.add_argument("file", help="Path to python source file")
    p_replace.add_argument("--symbol", required=True, help="Symbol name to replace")
    p_replace.add_argument("--code", type=str, default=None, help="New code string (or '-' for stdin)")
    p_replace.add_argument("--code-file", type=str, default=None, help="Path to file containing new code (or '-' for stdin)")
    p_replace.add_argument("--no-backup", action="store_true", help="Do not create .bak backup")

    # insert_after
    p_after = subparsers.add_parser("insert_after", help="Insert code immediately after target symbol")
    p_after.add_argument("file", help="Path to python source file")
    p_after.add_argument("--symbol", required=True, help="Target symbol name")
    p_after.add_argument("--code", type=str, default=None, help="Code to insert (or '-' for stdin)")
    p_after.add_argument("--code-file", type=str, default=None, help="Path to file containing code")
    p_after.add_argument("--no-backup", action="store_true", help="Do not create .bak backup")

    # insert_before
    p_before = subparsers.add_parser("insert_before", help="Insert code immediately before target symbol")
    p_before.add_argument("file", help="Path to python source file")
    p_before.add_argument("--symbol", required=True, help="Target symbol name")
    p_before.add_argument("--code", type=str, default=None, help="Code to insert (or '-' for stdin)")
    p_before.add_argument("--code-file", type=str, default=None, help="Path to file containing code")
    p_before.add_argument("--no-backup", action="store_true", help="Do not create .bak backup")

    # delete
    p_delete = subparsers.add_parser("delete", help="Delete target symbol")
    p_delete.add_argument("file", help="Path to python source file")
    p_delete.add_argument("--symbol", required=True, help="Symbol name to delete")
    p_delete.add_argument("--no-backup", action="store_true", help="Do not create .bak backup")

    # rollback
    p_rollback = subparsers.add_parser("rollback", help="Restore file from .bak backup")
    p_rollback.add_argument("file", help="Path to python source file")

    args = parser.parse_args()

    try:
        if args.command == "extract":
            cmd_extract(args.file, args.symbol, json_output=args.json)
        elif args.command == "replace":
            code = read_code_input(args.code, args.code_file)
            ok = cmd_replace(args.file, args.symbol, code, no_backup=args.no_backup)
            sys.exit(0 if ok else 1)
        elif args.command == "insert_after":
            code = read_code_input(args.code, args.code_file)
            ok = cmd_insert(args.file, args.symbol, code, position="after", no_backup=args.no_backup)
            sys.exit(0 if ok else 1)
        elif args.command == "insert_before":
            code = read_code_input(args.code, args.code_file)
            ok = cmd_insert(args.file, args.symbol, code, position="before", no_backup=args.no_backup)
            sys.exit(0 if ok else 1)
        elif args.command == "delete":
            ok = cmd_delete(args.file, args.symbol, no_backup=args.no_backup)
            sys.exit(0 if ok else 1)
        elif args.command == "rollback":
            ok = cmd_rollback(args.file)
            sys.exit(0 if ok else 1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
