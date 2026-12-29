#!/usr/bin/env python3
"""
pre_push_gate.py — Zero-dependency open-source safety gate for RayLab Agent OS.

Wire into .git/hooks/pre-push or CI to fail non-zero on any privacy, secret,
size, repo-boundary, or isolated functional smoke-test violation.

Checks:
  1. Repo Boundary Guard: abort if repo root resolves inside ~/.gemini
  2. Forbidden Files & Size Cap (>500 KB)
  3. Zero-Tolerance Privacy & Secret Regex Scan (excludes self)
  4. Isolated HOME=$(mktemp -d) Functional Smoke Checks:
       - python3 -c "import catalyst.catalyst_mcp_server"
       - pytest catalyst/tests -q
       - bash -n install.sh && ./install.sh --dry-run
       - command_filter_hook.py stdin/stdout JSON contract test
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable

MAX_FILE_BYTES = 500 * 1024  # 500 KB
SELF_REL_PATH = "tools/pre_push_gate.py"

FORBIDDEN_NAME_GLOBS = (
    "*.db",
    "*.db-*",
    "*.db.*",
    "*.sqlite*",
    "secrets.env",
    "*.bak*",
    "*.tmp",
    "*.jsonl",
    ".stignore",
)

FORBIDDEN_EXACT_NAMES = {
    ".env",
    "cluster.json",
    "config.json",
}

ALLOWED_EXACT_NAMES = {
    ".env.example",
    "cluster.example.json",
}

SKIP_WALK_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".venv",
}

PRIVACY_AND_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "RFC1918 private LAN IP",
        re.compile(
            r"\b(?:192\.168\.\d{1,3}\.\d{1,3}"
            r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
            r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
        ),
    ),
    (
        "Tailscale CGNAT IP",
        re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "Personal home/user path",
        re.compile(r"(?i)(?:/home/rey\b|/Users/rey\b|C:\\Users\\raylab)"),
    ),
    (
        "Personal hostname",
        re.compile(
            r"(?i)\b(?:rey-farq18001|farq18001|desktop-3d0k0aj|raylab-car-ipc)\b"
        ),
    ),
    (
        "Personal Wi-Fi MAC interface",
        re.compile(r"(?i)\bwlxe894f61a91c2\b"),
    ),
    (
        "Personal ntfy topic",
        re.compile(
            r"(?i)(?:ntfy\.sh/(?!<your-topic>|your-topic|example)[a-z0-9_-]+|\braylab-rey\b)"
        ),
    ),
    ("Google API key", re.compile(r"AIza[0-9A-Za-z\-_]{35}")),
    ("GitHub classic token", re.compile(r"ghp_[0-9A-Za-z]{36}")),
    ("GitHub fine-grained token", re.compile(r"github_pat_[0-9A-Za-z_]{22,}")),
    ("Generic sk- API key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Telegram bot token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
]


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        text=True,
        capture_output=True,
    )


def detect_repo_root() -> tuple[Path, bool]:
    script_repo = Path(__file__).resolve().parent.parent
    proc = _run(["git", "rev-parse", "--show-toplevel"], cwd=script_repo)
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip()).resolve(), True
    return script_repo, False


def check_repo_boundary(repo_root: Path) -> list[str]:
    errors: list[str] = []
    gemini_dir = (Path.home() / ".gemini").resolve()
    try:
        if repo_root == gemini_dir or gemini_dir in repo_root.parents:
            errors.append(
                f"Repo root {repo_root} resolves inside forbidden live directory {gemini_dir}."
            )
    except OSError as exc:
        errors.append(f"Unable to verify repo boundary: {exc}")
    return errors


def collect_repo_files(repo_root: Path, is_git: bool) -> list[Path]:
    if is_git:
        seen: set[str] = set()
        files: list[Path] = []
        for args in (
            ["git", "ls-files", "-z", "--cached"],
            ["git", "ls-files", "-z", "--others", "--exclude-standard"],
        ):
            proc = _run(args, cwd=repo_root)
            if proc.returncode != 0:
                continue
            for rel in proc.stdout.split("\0"):
                if not rel or rel in seen:
                    continue
                seen.add(rel)
                p = repo_root / rel
                if p.is_file() or p.is_symlink():
                    files.append(p)
        return sorted(files)

    print("[info] Not a git repository yet; scanning filesystem entries directly.")
    files = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_WALK_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_file() or p.is_symlink():
                files.append(p)
    return files


def check_forbidden_and_size(repo_root: Path, files: Iterable[Path]) -> list[str]:
    errors: list[str] = []
    for path in files:
        rel = path.relative_to(repo_root)
        rel_posix = rel.as_posix()
        parts = set(rel.parts)
        name = path.name

        if ".stfolder" in parts:
            errors.append(f"Forbidden Syncthing directory entry: {rel_posix}")
            continue

        if name not in ALLOWED_EXACT_NAMES:
            if name in FORBIDDEN_EXACT_NAMES:
                errors.append(f"Forbidden file name: {rel_posix}")
            else:
                for pat in FORBIDDEN_NAME_GLOBS:
                    if fnmatch.fnmatch(name, pat):
                        errors.append(f"Forbidden file pattern ({pat}): {rel_posix}")
                        break

        if path.is_file() and not path.is_symlink():
            try:
                size = path.stat().st_size
            except OSError as exc:
                errors.append(f"Unable to stat {rel_posix}: {exc}")
                continue
            if size > MAX_FILE_BYTES:
                errors.append(
                    f"File exceeds {MAX_FILE_BYTES // 1024} KB cap ({size} bytes): {rel_posix}"
                )
    return errors


def is_probably_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def check_regex_scan(repo_root: Path, files: Iterable[Path]) -> list[str]:
    errors: list[str] = []
    for path in files:
        if not path.is_file() or path.is_symlink():
            continue
        rel_posix = path.relative_to(repo_root).as_posix()
        if rel_posix == SELF_REL_PATH:
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            errors.append(f"Unable to read {rel_posix}: {exc}")
            continue
        if is_probably_binary(raw):
            continue
        text = raw.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in PRIVACY_AND_SECRET_PATTERNS:
                match = pattern.search(line)
                if match:
                    snippet = match.group(0)
                    if len(snippet) > 12 and ("key" in label.lower() or "token" in label.lower()):
                        redacted = f"{snippet[:4]}...{snippet[-2:]}"
                    else:
                        redacted = snippet
                    errors.append(f"[{label}] {rel_posix}:{lineno}: {redacted}")
    return errors


def _check_no_privacy_leak(label: str, text: str) -> list[str]:
    errs: list[str] = []
    for pat_label, pattern in PRIVACY_AND_SECRET_PATTERNS:
        if pattern.search(text):
            errs.append(f"{label} leaked forbidden pattern ({pat_label}).")
    return errs


def check_isolated_smoke(repo_root: Path) -> list[str]:
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="raylab_gate_home_") as tmp_home:
        env = os.environ.copy()
        env["HOME"] = tmp_home
        env["XDG_CONFIG_HOME"] = os.path.join(tmp_home, ".config")
        env["PATH"] = f"{tmp_home}/.local/bin:/usr/local/bin:/usr/bin:/bin"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(repo_root)
        env["CATALYST_CLUSTER_CONFIG"] = str(repo_root / "config" / "cluster.example.json")

        # 4a. Core MCP server import
        mcp_file = repo_root / "catalyst" / "catalyst_mcp_server.py"
        if mcp_file.is_file():
            proc = _run(
                [sys.executable, "-c", "import catalyst.catalyst_mcp_server"],
                cwd=repo_root,
                env=env,
            )
            if proc.returncode != 0:
                errors.append(
                    f"Smoke check failed: import catalyst.catalyst_mcp_server "
                    f"(rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
                )
        else:
            errors.append("Smoke check missing file: catalyst/catalyst_mcp_server.py")

        # 4b. Core unit tests (pytest when installed, stdlib unittest fallback)
        tests_dir = repo_root / "catalyst" / "tests"
        if tests_dir.is_dir():
            if importlib.util.find_spec("pytest") is not None:
                test_cmd = [sys.executable, "-m", "pytest", "catalyst/tests", "-q"]
                test_label = "pytest catalyst/tests -q"
            else:
                test_cmd = [
                    sys.executable,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    "catalyst/tests",
                    "-p",
                    "test_*.py",
                ]
                test_label = "unittest discover -s catalyst/tests -p test_*.py"
            proc = _run(test_cmd, cwd=repo_root, env=env)
            if proc.returncode != 0:
                errors.append(
                    f"Smoke check failed: {test_label} "
                    f"(rc={proc.returncode}): {(proc.stdout + proc.stderr).strip()}"
                )
        else:
            errors.append("Smoke check missing directory: catalyst/tests")

        # 4c. Installer syntax & dry-run
        install_sh = repo_root / "install.sh"
        if install_sh.is_file():
            proc = _run(["bash", "-n", str(install_sh)], cwd=repo_root, env=env)
            if proc.returncode != 0:
                errors.append(
                    f"Smoke check failed: bash -n install.sh: {(proc.stderr or proc.stdout).strip()}"
                )
            else:
                proc2 = _run([str(install_sh), "--dry-run"], cwd=repo_root, env=env)
                if proc2.returncode != 0:
                    errors.append(
                        f"Smoke check failed: ./install.sh --dry-run "
                        f"(rc={proc2.returncode}): {(proc2.stderr or proc2.stdout).strip()}"
                    )
        else:
            errors.append("Smoke check missing file: install.sh")

        # 4d. command_filter_hook.py stdin/stdout JSON contract test
        hook_py = repo_root / "catalyst" / "command_filter_hook.py"
        if hook_py.is_file():
            cases = [
                ("rewrite pytest", "pytest -q", "rewrite_pytest"),
                ("bypass RAW=1", "RAW=1 pytest -q", "bypass_raw"),
                ("bounded git log", "git log -n 5", "allow_bounded"),
            ]
            for name, cmd_line, mode in cases:
                payload = json.dumps({"toolCall": {"args": {"CommandLine": cmd_line}}})
                proc = subprocess.run(
                    [sys.executable, str(hook_py)],
                    cwd=str(repo_root),
                    env=env,
                    input=payload,
                    text=True,
                    capture_output=True,
                )
                if proc.returncode != 0:
                    errors.append(
                        f"Hook smoke check ({name}) failed rc={proc.returncode}: "
                        f"{(proc.stderr or proc.stdout).strip()}"
                    )
                    continue
                errors.extend(_check_no_privacy_leak(f"Hook output ({name})", proc.stdout))
                try:
                    out = json.loads(proc.stdout.strip())
                except json.JSONDecodeError as exc:
                    errors.append(f"Hook smoke check ({name}) invalid JSON: {exc}: {proc.stdout!r}")
                    continue

                if out.get("decision") != "allow":
                    errors.append(f"Hook smoke check ({name}) unexpected decision: {out!r}")
                    continue

                overwrite_cmd = (out.get("overwrite") or {}).get("CommandLine")
                if mode == "rewrite_pytest":
                    if not isinstance(overwrite_cmd, str) or "smart-test" not in overwrite_cmd:
                        errors.append(
                            f"Hook smoke check ({name}) expected smart-test rewrite, got: {out!r}"
                        )
                    elif tmp_home not in overwrite_cmd and overwrite_cmd.startswith("/"):
                        errors.append(
                            f"Hook smoke check ({name}) absolute rewrite path does not use temp HOME "
                            f"({tmp_home}): {overwrite_cmd!r}"
                        )
                elif mode == "bypass_raw":
                    if overwrite_cmd != "pytest -q":
                        errors.append(
                            f"Hook smoke check ({name}) expected RAW=1 strip to 'pytest -q', got: {out!r}"
                        )
                elif mode == "allow_bounded":
                    if "overwrite" in out:
                        errors.append(
                            f"Hook smoke check ({name}) expected unmodified allow, got: {out!r}"
                        )
        else:
            errors.append("Smoke check missing file: catalyst/command_filter_hook.py")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="RayLab Agent OS pre-push safety gate.")
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip isolated HOME smoke tests (run checks 1-3 only).",
    )
    args = parser.parse_args()

    repo_root, is_git = detect_repo_root()
    print(f"=== RayLab Agent OS Pre-Push Gate ===")
    print(f"Repo root: {repo_root} (git={is_git})")

    all_errors: list[str] = []

    # 1. Repo boundary guard
    boundary_errors = check_repo_boundary(repo_root)
    print(f"[1/4] Repo boundary guard        : {'PASS' if not boundary_errors else 'FAIL'}")
    if boundary_errors:
        for err in boundary_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    files = collect_repo_files(repo_root, is_git)
    print(f"Scanning {len(files)} file(s)...")

    # 2. Forbidden files & >500KB size cap
    file_errors = check_forbidden_and_size(repo_root, files)
    print(f"[2/4] Forbidden files & size cap : {'PASS' if not file_errors else f'FAIL ({len(file_errors)})'}")
    all_errors.extend(file_errors)

    # 3. Zero-tolerance regex scan
    scan_errors = check_regex_scan(repo_root, files)
    print(f"[3/4] Privacy & secret scan      : {'PASS' if not scan_errors else f'FAIL ({len(scan_errors)})'}")
    all_errors.extend(scan_errors)

    # 4. Isolated HOME smoke checks
    if args.skip_smoke:
        print("[4/4] Isolated HOME smoke checks : SKIPPED (--skip-smoke)")
    else:
        smoke_errors = check_isolated_smoke(repo_root)
        print(f"[4/4] Isolated HOME smoke checks : {'PASS' if not smoke_errors else f'FAIL ({len(smoke_errors)})'}")
        all_errors.extend(smoke_errors)

    if all_errors:
        print("\nGATE FAILED:", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("\nGATE PASSED: All checks succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
