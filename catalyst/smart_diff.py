#!/usr/bin/env python3
"""
smart_diff.py - AST and Syntax-Aware Git & File Diff Summarizer.
Part of Project Catalyst (Phase 3).

Produces crystal-clear, concise 3-to-5 bullet point Thai summaries explaining
exactly which functions/classes/symbols were added, modified, or removed, and the essence of changes.
"""

import argparse
import ast
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union


@dataclass
class SymbolDelta:
    symbol_type: str  # 'class', 'function', 'async_function', 'method', 'import', 'variable'
    name: str
    action: str  # 'added', 'removed', 'modified'
    details: str = ""
    parent: Optional[str] = None


@dataclass
class FileDiffResult:
    path: str
    status: str  # 'modified', 'added', 'deleted', 'renamed'
    additions: int = 0
    deletions: int = 0
    added_symbols: List[str] = field(default_factory=list)
    removed_symbols: List[str] = field(default_factory=list)
    modified_symbols: List[str] = field(default_factory=list)
    deltas: List[SymbolDelta] = field(default_factory=list)
    hunk_count: int = 0
    raw_diff: str = ""


@dataclass
class DiffSummary:
    files: List[FileDiffResult] = field(default_factory=list)
    total_files: int = 0
    total_additions: int = 0
    total_deletions: int = 0
    thai_bullets: List[str] = field(default_factory=list)


def _hash_node(node: ast.AST) -> str:
    """Compute structural hash of an AST node ignoring docstrings/whitespace."""
    try:
        dump = ast.dump(node, annotate_fields=True, include_attributes=False)
        return hashlib.md5(dump.encode("utf-8")).hexdigest()
    except Exception:
        return ""


def _format_args(args_node: ast.arguments) -> str:
    """Format AST arguments into a clean string signature."""
    args_list = []
    for arg in args_node.posonlyargs:
        args_list.append(arg.arg)
    if args_node.posonlyargs:
        args_list.append("/")
    for arg in args_node.args:
        args_list.append(arg.arg)
    if args_node.vararg:
        args_list.append(f"*{args_node.vararg.arg}")
    elif args_node.kwonlyargs:
        args_list.append("*")
    for arg in args_node.kwonlyargs:
        args_list.append(arg.arg)
    if args_node.kwarg:
        args_list.append(f"**{args_node.kwarg.arg}")
    return ", ".join(args_list)


class ASTDiffExtractor:
    """Extracts semantic structural deltas between two Python source strings."""

    @classmethod
    def extract_symbols(cls, source_code: str) -> Dict[str, Any]:
        """Extract classes, methods, functions, and imports from Python code."""
        result: Dict[str, Any] = {
            "classes": {},
            "functions": {},
            "imports": set(),
            "globals": set(),
        }
        try:
            tree = ast.parse(source_code)
        except Exception:
            return result

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_async = isinstance(node, ast.AsyncFunctionDef)
                sig = _format_args(node.args)
                result["functions"][node.name] = {
                    "type": "async_function" if is_async else "function",
                    "args": sig,
                    "hash": _hash_node(node),
                    "lineno": getattr(node, "lineno", 0),
                }
            elif isinstance(node, ast.ClassDef):
                methods = {}
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        methods[item.name] = {
                            "type": "async_method" if isinstance(item, ast.AsyncFunctionDef) else "method",
                            "args": _format_args(item.args),
                            "hash": _hash_node(item),
                        }
                bases = [ast.unparse(b) if hasattr(ast, "unparse") else getattr(b, "id", "") for b in node.bases]
                result["classes"][node.name] = {
                    "bases": bases,
                    "methods": methods,
                    "hash": _hash_node(node),
                    "lineno": getattr(node, "lineno", 0),
                }
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    result["imports"].add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for alias in node.names:
                    result["imports"].add(f"{mod}.{alias.name}" if mod else alias.name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        result["globals"].add(target.id)

        return result

    @classmethod
    def compare_ast(cls, old_code: str, new_code: str) -> List[SymbolDelta]:
        """Compare old and new Python source codes to find symbol deltas."""
        old_sym = cls.extract_symbols(old_code)
        new_sym = cls.extract_symbols(new_code)
        deltas: List[SymbolDelta] = []

        # Classes
        old_classes = set(old_sym["classes"].keys())
        new_classes = set(new_sym["classes"].keys())

        for name in new_classes - old_classes:
            deltas.append(SymbolDelta(symbol_type="class", name=name, action="added", details="คลาสใหม่"))

        for name in old_classes - new_classes:
            deltas.append(SymbolDelta(symbol_type="class", name=name, action="removed", details="ลบคลาสนี้ออก"))

        for name in old_classes & new_classes:
            old_c = old_sym["classes"][name]
            new_c = new_sym["classes"][name]
            if old_c["hash"] != new_c["hash"]:
                # Compare methods
                old_m = set(old_c["methods"].keys())
                new_m = set(new_c["methods"].keys())
                sub_changes = []
                for mname in new_m - old_m:
                    sub_changes.append(f"+method {mname}()")
                    deltas.append(SymbolDelta(symbol_type="method", name=mname, action="added", parent=name, details=f"เพิ่มเมธอด {mname}() ใน {name}"))
                for mname in old_m - new_m:
                    sub_changes.append(f"-method {mname}()")
                    deltas.append(SymbolDelta(symbol_type="method", name=mname, action="removed", parent=name, details=f"ลบเมธอด {mname}() ใน {name}"))
                for mname in old_m & new_m:
                    if old_c["methods"][mname]["hash"] != new_c["methods"][mname]["hash"]:
                        sig_diff = ""
                        if old_c["methods"][mname]["args"] != new_c["methods"][mname]["args"]:
                            sig_diff = f" (เปลี่ยน signature: {new_c['methods'][mname]['args']})"
                        sub_changes.append(f"~method {mname}(){sig_diff}")
                        deltas.append(SymbolDelta(symbol_type="method", name=mname, action="modified", parent=name, details=f"แก้ไขเมธอด {mname}(){sig_diff}"))

                detail_str = f"แก้ไขภายใน ({', '.join(sub_changes)})" if sub_changes else "แก้ไขโครงสร้างคลาส"
                deltas.append(SymbolDelta(symbol_type="class", name=name, action="modified", details=detail_str))

        # Top-level Functions
        old_funcs = set(old_sym["functions"].keys())
        new_funcs = set(new_sym["functions"].keys())

        for name in new_funcs - old_funcs:
            fn_type = new_sym["functions"][name]["type"]
            sig = new_sym["functions"][name]["args"]
            deltas.append(SymbolDelta(symbol_type=fn_type, name=name, action="added", details=f"({sig})"))

        for name in old_funcs - new_funcs:
            fn_type = old_sym["functions"][name]["type"]
            deltas.append(SymbolDelta(symbol_type=fn_type, name=name, action="removed", details="ลบฟังก์ชันนี้ออก"))

        for name in old_funcs & new_funcs:
            old_f = old_sym["functions"][name]
            new_f = new_sym["functions"][name]
            if old_f["hash"] != new_f["hash"]:
                fn_type = new_f["type"]
                sig_note = ""
                if old_f["args"] != new_f["args"]:
                    sig_note = f" [signature: ({old_f['args']}) ➔ ({new_f['args']})]"
                deltas.append(SymbolDelta(symbol_type=fn_type, name=name, action="modified", details=f"ปรับปรุงโค้ดภายใน{sig_note}"))

        # Imports
        added_imp = new_sym["imports"] - old_sym["imports"]
        removed_imp = old_sym["imports"] - new_sym["imports"]
        for imp in added_imp:
            deltas.append(SymbolDelta(symbol_type="import", name=imp, action="added", details=f"import {imp}"))
        for imp in removed_imp:
            deltas.append(SymbolDelta(symbol_type="import", name=imp, action="removed", details=f"unimport {imp}"))

        return deltas


class SmartDiff:
    """AST & Syntax-Aware Diff Analyzer."""

    @classmethod
    def parse_patch_hunks(cls, raw_diff: str) -> Tuple[int, int, List[str]]:
        """Parse additions, deletions, and hunk symbol hints from unified diff."""
        additions = 0
        deletions = 0
        hunk_symbols = []
        for line in raw_diff.splitlines():
            if line.startswith("@@"):
                # Extract symbol hint after @@ ... @@ symbol
                match = re.search(r"@@\s+[^@]+\s+@@\s*(.*)", line)
                if match and match.group(1).strip():
                    sym_hint = match.group(1).strip()
                    if sym_hint not in hunk_symbols:
                        hunk_symbols.append(sym_hint)
            elif line.startswith("+") and not line.startswith("+++"):
                additions += 1
            elif line.startswith("-") and not line.startswith("---"):
                deletions += 1
        return additions, deletions, hunk_symbols

    @classmethod
    def diff_strings(
        cls,
        old_content: str,
        new_content: str,
        filename: str = "file.py"
    ) -> FileDiffResult:
        """Compare two string contents with AST awareness."""
        old_lines = old_content.splitlines(keepends=True)
        new_lines = new_content.splitlines(keepends=True)
        raw_diff_lines = list(difflib.unified_diff(
            old_lines, new_lines, fromfile=f"a/{filename}", tofile=f"b/{filename}"
        ))
        raw_diff = "".join(raw_diff_lines)

        additions, deletions, hunk_symbols = cls.parse_patch_hunks(raw_diff)

        status = "modified"
        if not old_content and new_content:
            status = "added"
        elif old_content and not new_content:
            status = "deleted"

        res = FileDiffResult(
            path=filename,
            status=status,
            additions=additions,
            deletions=deletions,
            raw_diff=raw_diff,
            hunk_count=len([l for l in raw_diff_lines if l.startswith("@@")]),
        )

        if filename.endswith(".py") or not ("." in os.path.basename(filename)):
            deltas = ASTDiffExtractor.compare_ast(old_content, new_content)
            res.deltas = deltas
            for d in deltas:
                sym_str = f"{d.name} ({d.symbol_type})"
                if d.parent:
                    sym_str = f"{d.parent}.{d.name} ({d.symbol_type})"
                if d.action == "added":
                    res.added_symbols.append(sym_str)
                elif d.action == "removed":
                    res.removed_symbols.append(sym_str)
                elif d.action == "modified":
                    if sym_str not in res.modified_symbols:
                        res.modified_symbols.append(sym_str)
        else:
            # Non-python fallback: use hunk symbols
            for sym in hunk_symbols:
                res.modified_symbols.append(sym)

        return res

    @classmethod
    def diff_files(cls, file1: str, file2: str) -> DiffSummary:
        """Compare two files on disk."""
        if not os.path.exists(file1) and not os.path.exists(file2):
            raise FileNotFoundError(f"Neither file exists: {file1}, {file2}")

        content1 = ""
        if os.path.exists(file1):
            with open(file1, "r", encoding="utf-8", errors="replace") as f:
                content1 = f.read()

        content2 = ""
        if os.path.exists(file2):
            with open(file2, "r", encoding="utf-8", errors="replace") as f:
                content2 = f.read()

        fname = os.path.basename(file2 if os.path.exists(file2) else file1)
        file_res = cls.diff_strings(content1, content2, filename=fname)

        summary = DiffSummary(
            files=[file_res],
            total_files=1,
            total_additions=file_res.additions,
            total_deletions=file_res.deletions,
        )
        summary.thai_bullets = cls.generate_thai_bullets(summary)
        return summary

    @classmethod
    def diff_git(
        cls,
        repo_dir: str = ".",
        staged: bool = False,
        commit: Optional[str] = None,
        paths: Optional[List[str]] = None,
    ) -> DiffSummary:
        """Analyze git diff in the repository with AST and symbol analysis."""
        cmd = ["git", "-C", repo_dir, "diff"]
        if staged:
            cmd.append("--staged")
        elif commit:
            cmd.append(commit)
        cmd.append("--")
        if paths:
            cmd.extend(paths)

        try:
            diff_proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
            raw_git_diff = diff_proc.stdout
        except Exception as e:
            # If not git repo or git fails
            return DiffSummary(thai_bullets=[f"⚠️ ไม่สามารถเรียก git diff ได้ ({e})"])

        if not raw_git_diff.strip():
            return DiffSummary(thai_bullets=["✨ ไม่มีรายการเปลี่ยนแปลง (Working Tree สะอาดหมดจด)"])

        # Split multi-file git diff
        file_diff_chunks = re.split(r"(?=diff --git )", raw_git_diff)
        file_results = []
        tot_add = 0
        tot_del = 0

        for chunk in file_diff_chunks:
            if not chunk.strip():
                continue
            # Header: diff --git a/path b/path
            header_match = re.search(r"diff --git a/(.+?) b/(.+)", chunk)
            if not header_match:
                continue
            path_a = header_match.group(1).strip()
            path_b = header_match.group(2).strip()
            target_path = path_b

            status = "modified"
            if "new file mode" in chunk:
                status = "added"
            elif "deleted file mode" in chunk:
                status = "deleted"
            elif "rename from" in chunk:
                status = "renamed"

            # Retrieve old content and new content if possible for full AST analysis
            old_code = ""
            new_code = ""
            abs_path = os.path.join(repo_dir, target_path)

            if status != "deleted" and os.path.exists(abs_path):
                try:
                    with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                        new_code = f.read()
                except Exception:
                    pass

            # Old content via git show
            git_ref = f":{path_a}" if staged else f"HEAD:{path_a}"
            if commit:
                git_ref = f"{commit}~1:{path_a}"
            if status != "added":
                try:
                    show_proc = subprocess.run(
                        ["git", "-C", repo_dir, "show", git_ref],
                        capture_output=True,
                        text=True,
                    )
                    if show_proc.returncode == 0:
                        old_code = show_proc.stdout
                except Exception:
                    pass

            if old_code or new_code:
                f_res = cls.diff_strings(old_code, new_code, filename=target_path)
                f_res.status = status
            else:
                add_c, del_c, hunks = cls.parse_patch_hunks(chunk)
                f_res = FileDiffResult(
                    path=target_path,
                    status=status,
                    additions=add_c,
                    deletions=del_c,
                    raw_diff=chunk,
                    modified_symbols=hunks,
                )

            tot_add += f_res.additions
            tot_del += f_res.deletions
            file_results.append(f_res)

        summary = DiffSummary(
            files=file_results,
            total_files=len(file_results),
            total_additions=tot_add,
            total_deletions=tot_del,
        )
        summary.thai_bullets = cls.generate_thai_bullets(summary)
        return summary

    @classmethod
    def generate_thai_bullets(cls, summary: DiffSummary) -> List[str]:
        """Generate crystal-clear 3-to-5 bullet points in Thai."""
        bullets = []

        if not summary.files:
            return ["✨ ไม่พบรายการเปลี่ยนแปลงในไฟล์ที่ตรวจสอบ"]

        # Collect all deltas
        added_classes = []
        added_funcs = []
        added_methods = []
        modified_classes = []
        modified_funcs = []
        removed_items = []
        added_files = []
        deleted_files = []
        other_files = []

        for f in summary.files:
            if f.status == "added":
                added_files.append(f.path)
            elif f.status == "deleted":
                deleted_files.append(f.path)
            else:
                other_files.append(f.path)

            for d in f.deltas:
                if d.action == "added":
                    if d.symbol_type == "class":
                        added_classes.append(f"`{d.name}` ({f.path})")
                    elif d.symbol_type in ("function", "async_function"):
                        added_funcs.append(f"`{d.name}()`")
                    elif d.symbol_type in ("method", "async_method"):
                        added_methods.append(f"`{d.parent}.{d.name}()`")
                elif d.action == "removed":
                    removed_items.append(f"`{d.name}` ({d.symbol_type} ใน {f.path})")
                elif d.action == "modified":
                    if d.symbol_type == "class":
                        modified_classes.append(f"`{d.name}`")
                    elif d.symbol_type in ("function", "async_function"):
                        modified_funcs.append(f"`{d.name}()`")

        # 1. New Additions Bullet
        if added_files:
            files_str = ", ".join(f"`{os.path.basename(p)}`" for p in added_files[:3])
            if len(added_files) > 3:
                files_str += f" (+อีก {len(added_files)-3} ไฟล์)"
            bullets.append(f"📁 **สร้างไฟล์ใหม่**: เพิ่ม {files_str} เข้าสู่โปรเจกต์")

        if added_classes or added_funcs or added_methods:
            new_syms = []
            if added_classes:
                new_syms.append(f"คลาส {', '.join(added_classes[:2])}")
            if added_funcs:
                new_syms.append(f"ฟังก์ชัน {', '.join(added_funcs[:3])}")
            if added_methods:
                new_syms.append(f"เมธอด {', '.join(added_methods[:2])}")
            bullets.append(f"✨ **เพิ่มสัญลักษณ์ใหม่**: เพิ่ม {' และ '.join(new_syms)}")

        # 2. Modifications Bullet
        if modified_classes or modified_funcs:
            mod_syms = []
            if modified_classes:
                mod_syms.append(f"คลาส {', '.join(modified_classes[:2])}")
            if modified_funcs:
                mod_syms.append(f"ฟังก์ชัน {', '.join(modified_funcs[:3])}")
            bullets.append(f"🔧 **ปรับปรุงฟังก์ชัน/โมดูล**: แก้ไขตรรกะภายในของ {' และ '.join(mod_syms)}")
        elif other_files and not (added_classes or added_funcs or added_methods):
            files_str = ", ".join(f"`{os.path.basename(p)}`" for p in other_files[:3])
            bullets.append(f"🔧 **อัปเดตไฟล์แก้ไข**: มีการปรับปรุงเนื้อหาใน {files_str}")

        # 3. Removals / Cleanup Bullet
        if removed_items or deleted_files:
            rem_list = []
            if deleted_files:
                rem_list.append(f"ไฟล์ {', '.join(deleted_files[:2])}")
            if removed_items:
                rem_list.append(f"สัญลักษณ์ {', '.join(removed_items[:2])}")
            bullets.append(f"🗑️ **เก็บกวาดโค้ด**: ลบ {' และ '.join(rem_list)} ที่ไม่จำเป็นออก")

        # 4. Overall Metric & Summary Bullet
        bullets.append(
            f"📊 **ภาพรวมการเปลี่ยนแปลง**: รวม {summary.total_files} ไฟล์ (+{summary.total_additions} บรรทัด / -{summary.total_deletions} บรรทัด)"
        )

        return bullets[:5]


def format_markdown_thai(summary: DiffSummary) -> str:
    """Format DiffSummary into a beautiful Thai markdown output."""
    lines = []
    lines.append("### 🔍 สรุปการเปลี่ยนแปลงของโค้ด (Smart Diff)")
    lines.append(f"- **สถานะ**: เปลี่ยนแปลง {summary.total_files} ไฟล์ (`+{summary.total_additions}` / `-{summary.total_deletions}` บรรทัด)")
    lines.append("")
    lines.append("#### 📌 สาระสำคัญของการแก้ไข:")
    for b in summary.thai_bullets:
        lines.append(f"- {b}")

    if summary.files:
        lines.append("")
        lines.append("#### 📂 รายละเอียดรายไฟล์:")
        for f in summary.files:
            sym_info = []
            if f.added_symbols:
                sym_info.append(f"เพิ่ม: {', '.join(f.added_symbols[:3])}")
            if f.modified_symbols:
                sym_info.append(f"แก้ไข: {', '.join(f.modified_symbols[:3])}")
            if f.removed_symbols:
                sym_info.append(f"ลบ: {', '.join(f.removed_symbols[:3])}")
            sym_str = f" ➔ *({'; '.join(sym_info)})*" if sym_info else ""
            status_icon = "➕" if f.status == "added" else ("➖" if f.status == "deleted" else "📝")
            lines.append(f"- {status_icon} `{f.path}` (+{f.additions}/-{f.deletions}){sym_str}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="smart_diff.py - AST and Syntax-Aware Git & File Diff Summarizer (Project Catalyst Phase 3)"
    )
    parser.add_argument("files", nargs="*", help="File path(s) to compare: [file1 file2] or [file1]")
    parser.add_argument("--git", action="store_true", help="Analyze git repository diff (default if no files given)")
    parser.add_argument("--staged", "--cached", action="store_true", help="Analyze git staged/cached changes")
    parser.add_argument("--commit", "-c", type=str, help="Analyze specific git commit or range (e.g. HEAD~1, main..feature)")
    parser.add_argument("--repo", type=str, default=".", help="Git repository root directory (default: .)")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON format")
    parser.add_argument("--diff", "-d", action="store_true", help="Include raw unified diff in output")

    args = parser.parse_args()

    try:
        if len(args.files) >= 2:
            summary = SmartDiff.diff_files(args.files[0], args.files[1])
        elif len(args.files) == 1:
            # Single file compared against git HEAD
            summary = SmartDiff.diff_git(repo_dir=args.repo, staged=args.staged, commit=args.commit, paths=[args.files[0]])
        else:
            # Full git repo diff
            summary = SmartDiff.diff_git(repo_dir=args.repo, staged=args.staged, commit=args.commit)

        if args.json:
            out_data = {
                "total_files": summary.total_files,
                "total_additions": summary.total_additions,
                "total_deletions": summary.total_deletions,
                "thai_bullets": summary.thai_bullets,
                "files": [
                    {
                        "path": f.path,
                        "status": f.status,
                        "additions": f.additions,
                        "deletions": f.deletions,
                        "added_symbols": f.added_symbols,
                        "modified_symbols": f.modified_symbols,
                        "removed_symbols": f.removed_symbols,
                        "hunk_count": f.hunk_count,
                    }
                    for f in summary.files
                ]
            }
            print(json.dumps(out_data, indent=2, ensure_ascii=False))
            return 0

        print(format_markdown_thai(summary))

        if args.diff:
            print("\n--- Unified Diff ---")
            for f in summary.files:
                if f.raw_diff:
                    print(f.raw_diff)
            print("--------------------")

        return 0

    except Exception as e:
        print(f"[!] SmartDiff error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
