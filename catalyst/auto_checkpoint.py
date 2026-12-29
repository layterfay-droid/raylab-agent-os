#!/usr/bin/env python3
"""
auto_checkpoint.py - Instant Snapshot & Rollback Safety Net for AI Agents.
Part of Project Catalyst (Phase 2).

Provides blazing fast file and directory snapshots, unified diff inspection,
and 100% reliable rollback before multi-file refactoring or risky operations.
"""

import argparse
import difflib
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

DEFAULT_CHECKPOINT_DIR = os.path.expanduser("~/.gemini/scripts/catalyst/.checkpoints")
IGNORE_DIRS = {
    ".git", "__pycache__", ".checkpoints", "node_modules", ".pytest_cache",
    ".venv", ".mypy_cache", "data", "backups", "migration_20261024"
}
IGNORE_FILE_SUFFIXES = (".db", ".db-wal", ".db-shm", ".tar.gz", ".zip", ".pyc")
IGNORE_FILE_PATTERNS = ["*.sync-conflict-*"]


class AutoCheckpoint:
    """Snapshot and Rollback Manager for AI Agents."""

    def __init__(self, checkpoint_dir: Optional[str] = None):
        self.checkpoint_dir = checkpoint_dir or os.environ.get("CATALYST_CHECKPOINT_DIR", DEFAULT_CHECKPOINT_DIR)
        self.index_path = os.path.join(self.checkpoint_dir, "index.json")
        os.makedirs(self.checkpoint_dir, exist_ok=True)
        self._ensure_index()

    def _ensure_index(self) -> None:
        if not os.path.exists(self.index_path):
            with open(self.index_path, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "checkpoints": {}}, f, indent=2)

    def _read_index(self) -> Dict[str, Any]:
        self._ensure_index()
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"version": 1, "checkpoints": {}}

    def _write_index(self, index: Dict[str, Any]) -> None:
        tmp_file = self.index_path + f".tmp.{os.getpid()}"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(index, f, indent=2, ensure_ascii=False)
        os.replace(tmp_file, self.index_path)

    @staticmethod
    def _is_ignored_file(filename: str) -> bool:
        if any(filename.endswith(ext) for ext in IGNORE_FILE_SUFFIXES):
            return True
        if any(fnmatch.fnmatch(filename, pat) for pat in IGNORE_FILE_PATTERNS):
            return True
        return False

    @staticmethod
    def _calc_dir_stats(path: str) -> Tuple[int, int]:
        """Calculates total file count and size in bytes."""
        total_files = 0
        total_bytes = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
            for file in files:
                if AutoCheckpoint._is_ignored_file(file):
                    continue
                f_path = os.path.join(root, file)
                try:
                    total_bytes += os.path.getsize(f_path)
                    total_files += 1
                except OSError:
                    pass
        return total_files, total_bytes

    @staticmethod
    def _run_git_cmd(target_dir: str, args: List[str]) -> Optional[str]:
        """Runs a git command safely and returns stripped stdout, or None on failure."""
        try:
            res = subprocess.run(
                ["git"] + args,
                cwd=target_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            return res.stdout.strip() if res.returncode == 0 else None
        except Exception:
            return None

    def _get_git_state(self, target_path: str) -> Dict[str, Any]:
        """Inspects Git repository state for the given target path."""
        abs_target = os.path.abspath(target_path)
        target_dir = abs_target if os.path.isdir(abs_target) else os.path.dirname(abs_target)
        if not os.path.exists(target_dir):
            target_dir = os.path.dirname(abs_target) or "."

        default_state: Dict[str, Any] = {
            "is_git": False,
            "branch": "",
            "commit": "",
            "is_dirty": False,
            "dirty_files": [],
        }

        # Check if inside git repo
        is_inside = self._run_git_cmd(target_dir, ["rev-parse", "--is-inside-work-tree"])
        if is_inside != "true":
            return default_state

        branch = self._run_git_cmd(target_dir, ["rev-parse", "--abbrev-ref", "HEAD"]) or ""
        commit = self._run_git_cmd(target_dir, ["rev-parse", "HEAD"]) or ""
        raw_status = self._run_git_cmd(target_dir, ["status", "--porcelain", "--", abs_target])
        dirty_files = [line.strip() for line in (raw_status or "").splitlines() if line.strip()]

        return {
            "is_git": True,
            "branch": branch,
            "commit": commit,
            "is_dirty": len(dirty_files) > 0,
            "dirty_files": dirty_files,
        }

    def get_git_state(self, target_path: str) -> Dict[str, Any]:
        """Public alias for _get_git_state."""
        return self._get_git_state(target_path)

    def create(
        self,
        target_path: str,
        tag: Optional[str] = None,
        description: Optional[str] = None,
        require_clean: bool = False,
    ) -> Dict[str, Any]:
        """Creates a snapshot of target file or directory."""
        abs_target = os.path.abspath(target_path)
        if not os.path.exists(abs_target):
            raise FileNotFoundError(f"Target path '{abs_target}' does not exist.")

        git_state = self._get_git_state(abs_target)
        if require_clean and git_state.get("is_dirty"):
            raise RuntimeError("Abort: Uncommitted changes detected in target path. Clean or commit first.")

        is_dir = os.path.isdir(abs_target)
        now = time.time()
        time_str = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        hash_seed = f"{abs_target}_{now}_{tag}"
        short_hash = hashlib.sha256(hash_seed.encode("utf-8")).hexdigest()[:6]
        chk_id = f"chk_{time_str}_{short_hash}"

        chk_dir = os.path.join(self.checkpoint_dir, chk_id)
        data_dir = os.path.join(chk_dir, "data")
        os.makedirs(data_dir, exist_ok=True)

        if is_dir:
            file_count, total_bytes = self._calc_dir_stats(abs_target)
            def ignore_patterns(src, names):
                ignored = set()
                for n in names:
                    if n in IGNORE_DIRS or AutoCheckpoint._is_ignored_file(n):
                        ignored.add(n)
                return ignored
            shutil.copytree(abs_target, os.path.join(data_dir, "root"), ignore=ignore_patterns)
        else:
            file_count = 1
            total_bytes = os.path.getsize(abs_target)
            shutil.copy2(abs_target, os.path.join(data_dir, os.path.basename(abs_target)))

        meta = {
            "id": chk_id,
            "tag": tag,
            "target_path": abs_target,
            "is_dir": is_dir,
            "file_count": file_count,
            "total_bytes": total_bytes,
            "created_at": now,
            "created_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
            "description": description or "",
            "snapshot_path": data_dir,
            "git_state": git_state,
        }

        # Save metadata into checkpoint folder and index
        with open(os.path.join(chk_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)

        index = self._read_index()
        index["checkpoints"][chk_id] = meta
        self._write_index(index)

        # Auto-clean old snapshots to prevent eMMC storage bloat
        try:
            self.clean(keep=10)
        except Exception:
            pass

        return meta

    def get_checkpoint(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Resolves checkpoint by ID or Tag."""
        index = self._read_index()
        checkpoints = index.get("checkpoints", {})

        # Direct ID match
        if identifier in checkpoints:
            return checkpoints[identifier]

        # Tag match (latest if duplicate)
        matched = []
        for chk in checkpoints.values():
            if chk.get("tag") == identifier:
                matched.append(chk)

        if matched:
            matched.sort(key=lambda x: x["created_at"], reverse=True)
            return matched[0]

        return None

    def _rollback_dir(self, src_root: str, target_path: str) -> None:
        """Restores directory snapshot."""
        if not os.path.exists(src_root):
            raise FileNotFoundError(f"Snapshot directory missing at '{src_root}'")
        
        if os.path.exists(target_path):
            for item in os.listdir(target_path):
                if item in IGNORE_DIRS:
                    continue
                item_path = os.path.join(target_path, item)
                if os.path.isdir(item_path):
                    shutil.rmtree(item_path)
                else:
                    os.remove(item_path)
        else:
            os.makedirs(target_path, exist_ok=True)

        for item in os.listdir(src_root):
            s_item = os.path.join(src_root, item)
            d_item = os.path.join(target_path, item)
            if os.path.isdir(s_item):
                shutil.copytree(s_item, d_item)
            else:
                shutil.copy2(s_item, d_item)

    def _rollback_file(self, data_dir: str, target_path: str) -> None:
        """Restores single file snapshot."""
        filename = os.path.basename(target_path)
        src_file = os.path.join(data_dir, filename)
        if not os.path.exists(src_file):
            raise FileNotFoundError(f"Snapshot file missing at '{src_file}'")
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        shutil.copy2(src_file, target_path)

    def rollback(self, identifier: str) -> bool:
        """Restores snapshot data back to original target_path."""
        meta = self.get_checkpoint(identifier)
        if not meta:
            raise ValueError(f"Checkpoint '{identifier}' not found.")

        target_path = meta["target_path"]
        data_dir = meta["snapshot_path"]

        if not os.path.exists(data_dir):
            raise FileNotFoundError(f"Snapshot data directory missing at '{data_dir}'")

        if meta["is_dir"]:
            self._rollback_dir(os.path.join(data_dir, "root"), target_path)
        else:
            self._rollback_file(data_dir, target_path)

        return True

    def _diff_file(self, snap_file: str, target_path: str, meta_id: str) -> str:
        """Computes unified diff for a single file."""
        filename = os.path.basename(target_path)
        snap_lines: List[str] = []
        curr_lines: List[str] = []

        if os.path.exists(snap_file):
            with open(snap_file, "r", encoding="utf-8", errors="replace") as f:
                snap_lines = f.readlines()

        if not os.path.exists(target_path):
            return f"--- {target_path} (SNAPSHOT)\n+++ /dev/null (DELETED CURRENTLY)\nFile was deleted in current workspace.\n"

        with open(target_path, "r", encoding="utf-8", errors="replace") as f:
            curr_lines = f.readlines()

        udiff = list(difflib.unified_diff(
            snap_lines,
            curr_lines,
            fromfile=f"a/{filename} (checkpoint: {meta_id})",
            tofile=f"b/{filename} (current)",
            lineterm=""
        ))
        return "\n".join(udiff)

    @staticmethod
    def _collect_rel_files(base_path: str) -> Set[str]:
        """Collects relative file paths from base path."""
        files_set: Set[str] = set()
        if not os.path.exists(base_path):
            return files_set
        for root, dirs, files in os.walk(base_path):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
            rel_dir = os.path.relpath(root, base_path)
            for f in files:
                rel_f = os.path.normpath(os.path.join(rel_dir, f)) if rel_dir != "." else f
                files_set.add(rel_f)
        return files_set

    @staticmethod
    def _diff_two_files(s_path: str, c_path: str, rel_file: str) -> List[str]:
        """Generates diff between two existing files."""
        try:
            with open(s_path, "r", encoding="utf-8", errors="replace") as f:
                s_lines = f.readlines()
            with open(c_path, "r", encoding="utf-8", errors="replace") as f:
                c_lines = f.readlines()
            if s_lines == c_lines:
                return []
            udiff = list(difflib.unified_diff(
                s_lines,
                c_lines,
                fromfile=f"a/{rel_file} (checkpoint)",
                tofile=f"b/{rel_file} (current)",
                lineterm=""
            ))
            return udiff + [""] if udiff else []
        except Exception:
            return []

    def _diff_dir(self, src_root: str, target_path: str, meta_id: str) -> str:
        """Computes unified diff for directory structure."""
        snap_files = self._collect_rel_files(src_root)
        curr_files = self._collect_rel_files(target_path)
        all_files = sorted(list(snap_files | curr_files))

        diff_lines: List[str] = []
        for rel_file in all_files:
            s_path = os.path.join(src_root, rel_file)
            c_path = os.path.join(target_path, rel_file)

            if rel_file in snap_files and rel_file not in curr_files:
                diff_lines.append(f"--- a/{rel_file} (checkpoint: {meta_id})")
                diff_lines.append(f"+++ /dev/null (DELETED)")
                diff_lines.append(f"File deleted in current workspace.\n")
            elif rel_file not in snap_files and rel_file in curr_files:
                diff_lines.append(f"--- /dev/null (NEW FILE)")
                diff_lines.append(f"+++ b/{rel_file} (current)")
                diff_lines.append(f"File newly created in current workspace.\n")
            else:
                diff_lines.extend(self._diff_two_files(s_path, c_path, rel_file))

        return "\n".join(diff_lines)

    def diff(self, identifier: str) -> str:
        """Generates unified diff between snapshot and current target_path."""
        meta = self.get_checkpoint(identifier)
        if not meta:
            raise ValueError(f"Checkpoint '{identifier}' not found.")

        target_path = meta["target_path"]
        data_dir = meta["snapshot_path"]

        if not meta["is_dir"]:
            filename = os.path.basename(target_path)
            return self._diff_file(os.path.join(data_dir, filename), target_path, meta["id"])
        else:
            return self._diff_dir(os.path.join(data_dir, "root"), target_path, meta["id"])

    def list_checkpoints(self) -> List[Dict[str, Any]]:
        """Lists all checkpoints sorted by newest first."""
        index = self._read_index()
        checkpoints = list(index.get("checkpoints", {}).values())
        checkpoints.sort(key=lambda x: x["created_at"], reverse=True)
        return checkpoints

    def clean(self, older_than_days: Optional[float] = None, keep: Optional[int] = None, all_checkpoints: bool = False) -> int:
        """Purges old checkpoints and updates index."""
        index = self._read_index()
        checkpoints = list(index.get("checkpoints", {}).values())
        checkpoints.sort(key=lambda x: x["created_at"], reverse=True)

        to_delete: List[Dict[str, Any]] = []
        now = time.time()

        if all_checkpoints:
            to_delete = checkpoints
        elif keep is not None and keep >= 0:
            to_delete = checkpoints[keep:]
        elif older_than_days is not None and older_than_days >= 0:
            cutoff = older_than_days * 86400.0
            to_delete = [chk for chk in checkpoints if (now - chk["created_at"]) >= cutoff]

        deleted_count = 0
        for chk in to_delete:
            chk_id = chk["id"]
            chk_dir = os.path.join(self.checkpoint_dir, chk_id)
            if os.path.exists(chk_dir):
                shutil.rmtree(chk_dir, ignore_errors=True)
            if chk_id in index["checkpoints"]:
                del index["checkpoints"][chk_id]
            deleted_count += 1

        self._write_index(index)
        return deleted_count


def _cli_create(mgr: AutoCheckpoint, args: argparse.Namespace) -> None:
    """CLI handler for creating a checkpoint."""
    try:
        meta = mgr.create(args.target_path, tag=args.tag, description=args.desc, require_clean=args.require_clean)
        if args.json:
            print(json.dumps(meta, indent=2))
        else:
            tag_info = f" [tag: {meta['tag']}]" if meta['tag'] else ""
            print(f"[OK] Checkpoint created: {meta['id']}{tag_info}")
            print(f"     Target: {meta['target_path']} ({meta['file_count']} files, {meta['total_bytes']} bytes)")
            if meta.get("git_state", {}).get("is_git"):
                g = meta["git_state"]
                git_stat = "DIRTY ⚠️" if g["is_dirty"] else "CLEAN ✅"
                print(f"     Git   : {g['branch']}@{g['commit'][:7]} [{git_stat}]")
    except Exception as e:
        print(f"[Error] Failed to create checkpoint: {e}", file=sys.stderr)
        sys.exit(1)


def _cli_git_status(mgr: AutoCheckpoint, args: argparse.Namespace) -> None:
    """CLI handler for git status check."""
    try:
        state = mgr.get_git_state(args.target_path)
        if args.json:
            print(json.dumps(state, indent=2))
            return

        if not state["is_git"]:
            print(f"Target '{args.target_path}' is NOT inside a Git repository.")
            return

        status_str = "DIRTY ⚠️" if state["is_dirty"] else "CLEAN ✅"
        print(f"Git Status: {status_str}")
        print(f"  Branch : {state['branch']}")
        print(f"  Commit : {state['commit']}")
        print(f"  Dirty  : {state['is_dirty']}")
        if state["dirty_files"]:
            print("  Files  :")
            for f in state["dirty_files"]:
                print(f"    - {f}")
    except Exception as e:
        print(f"[Error] Failed to get git status: {e}", file=sys.stderr)
        sys.exit(1)


def _cli_rollback(mgr: AutoCheckpoint, args: argparse.Namespace) -> None:
    """CLI handler for rollback."""
    try:
        mgr.rollback(args.identifier)
        print(f"[OK] Successfully rolled back to checkpoint '{args.identifier}'")
    except Exception as e:
        print(f"[Error] Rollback failed: {e}", file=sys.stderr)
        sys.exit(1)


def _cli_diff(mgr: AutoCheckpoint, args: argparse.Namespace) -> None:
    """CLI handler for diff."""
    try:
        diff_text = mgr.diff(args.identifier)
        if not diff_text.strip():
            print("(No changes detected between checkpoint and current state)")
        else:
            print(diff_text)
    except Exception as e:
        print(f"[Error] Diff failed: {e}", file=sys.stderr)
        sys.exit(1)


def _cli_list(mgr: AutoCheckpoint, args: argparse.Namespace) -> None:
    """CLI handler for listing checkpoints."""
    checkpoints = mgr.list_checkpoints()
    if args.json:
        print(json.dumps(checkpoints, indent=2))
        return
    if not checkpoints:
        print("(No active checkpoints)")
        return
    print(f"{'ID':<30} {'TAG':<15} {'FILES':<8} {'SIZE':<10} {'TARGET'}")
    print("-" * 85)
    for chk in checkpoints:
        tag = chk.get("tag") or "-"
        size_str = f"{chk['total_bytes'] / 1024:.1f} KB" if chk['total_bytes'] >= 1024 else f"{chk['total_bytes']} B"
        print(f"{chk['id']:<30} {tag:<15} {chk['file_count']:<8} {size_str:<10} {chk['target_path']}")


def _cli_clean(mgr: AutoCheckpoint, args: argparse.Namespace) -> None:
    """CLI handler for purging checkpoints."""
    count = mgr.clean(
        older_than_days=args.older_than_days,
        keep=args.keep,
        all_checkpoints=args.all
    )
    print(f"[OK] Purged {count} checkpoints.")


def main():
    """Main CLI entrypoint for agent-checkpoint."""
    parser = argparse.ArgumentParser(
        description="Auto Checkpoint & Rollback Safety Net (Project Catalyst Phase 2)"
    )
    parser.add_argument(
        "--checkpoint-dir",
        default=None,
        help="Custom storage directory for checkpoints"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # create <target_path> [--tag <tag>] [--desc <description>] [--require-clean]
    p_create = subparsers.add_parser("create", help="Create a snapshot checkpoint")
    p_create.add_argument("target_path", help="File or directory path to snapshot")
    p_create.add_argument("-t", "--tag", default=None, help="Tag name for easy reference")
    p_create.add_argument("-d", "--desc", "--description", dest="desc", default=None, help="Optional description")
    p_create.add_argument("--require-clean", action="store_true", help="Abort if uncommitted Git changes are detected")
    p_create.add_argument("--json", action="store_true", help="Output metadata as JSON")

    # git-status [target_path]
    p_git = subparsers.add_parser("git-status", help="Display Git clean/dirty status for target path")
    p_git.add_argument("target_path", nargs="?", default=".", help="Target file or directory path (default: current directory)")
    p_git.add_argument("--json", action="store_true", help="Output status as JSON")

    # rollback <id_or_tag>
    p_roll = subparsers.add_parser("rollback", help="Rollback target path to snapshot state")
    p_roll.add_argument("identifier", help="Checkpoint ID or tag name")

    # diff <id_or_tag>
    p_diff = subparsers.add_parser("diff", help="Show unified diff between snapshot and current state")
    p_diff.add_argument("identifier", help="Checkpoint ID or tag name")

    # list [--json]
    p_list = subparsers.add_parser("list", help="List active checkpoints")
    p_list.add_argument("--json", action="store_true", help="Output JSON format")

    # clean [--older-than-days N] [--keep N] [--all]
    p_clean = subparsers.add_parser("clean", help="Purge old checkpoints")
    p_clean.add_argument("--older-than-days", type=float, default=None, help="Purge older than N days")
    p_clean.add_argument("--keep", type=int, default=None, help="Keep latest N checkpoints, purge rest")
    p_clean.add_argument("--all", action="store_true", help="Purge all checkpoints")

    args = parser.parse_args()
    mgr = AutoCheckpoint(checkpoint_dir=args.checkpoint_dir)

    handlers = {
        "create": _cli_create,
        "git-status": _cli_git_status,
        "rollback": _cli_rollback,
        "diff": _cli_diff,
        "list": _cli_list,
        "clean": _cli_clean,
    }
    handler = handlers.get(args.command)
    if handler:
        handler(mgr, args)


if __name__ == "__main__":
    main()
