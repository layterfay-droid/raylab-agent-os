#!/usr/bin/env python3
"""
command_filter_hook.py - Antigravity PreToolUse hook for run_command.
Part of Project Catalyst (Antigravity 2.0 Hook System).

Inspects run_command CommandLine arguments and dynamically redirects test commands
to smart-test and noisy commands to noise-filter, while respecting bypass flags,
self-bounded pipelines, and recursion guards.
"""

import json
from pathlib import Path
import re
import shlex
import shutil
import sys


def _resolve_wrapper(name: str) -> str:
    """Resolve wrapper binary from PATH or ~/.local/bin without hardcoded user paths."""
    found = shutil.which(name)
    if found:
        return found
    return str(Path.home() / ".local" / "bin" / name)


RECURSION_GUARDS = [
    "noise_filter_wrapper",
    "smart_test_runner",
    "noise-filter",
    "smart-test",
]

# Command position anchor: start of string, after ;, &&, ||, |, &, $(, (,
# optionally preceded by modifiers like sudo, timeout, nice, env, time.
CMD_START = r'(?:^|[;&|&]|\$\(|\()\s*(?:(?:sudo|timeout(?:\s+--preserve-status)?\s+[0-9]+[smhd]?|nice(?:\s+-n\s+-?[0-9]+)?|env(?:\s+[A-Za-z_][A-Za-z0-9_]*=[^\s]+)*|time)\s+)*'

TEST_PATTERNS = [
    CMD_START + r'(?:python[0-9.]*\s+-m\s+)?pytest(?:\s|$|[;&|&)])',
    CMD_START + r'npm\s+test(?:\s|$|[;&|&)])',
    CMD_START + r'(?:npx\s+)?jest(?:\s|$|[;&|&)])',
    CMD_START + r'cargo\s+test(?:\s|$|[;&|&)])',
    CMD_START + r'python[0-9.]*\s+-m\s+unittest(?:\s|$|[;&|&)])',
]

INSTALL_PATTERNS = [
    CMD_START + r'npm\s+install(?:\s+|$|[;&|&)])',
    CMD_START + r'pip[0-9.]*\s+install(?:\s+|$|[;&|&)])',
    CMD_START + r'yarn\s+install(?:\s+|$|[;&|&)])',
]

NOISY_PATTERNS = [
    CMD_START + r'cat(?:\s+|$|[;&|&)])',
    CMD_START + r'tail(?:\s+|$|[;&|&)])',
    CMD_START + r'dmesg(?:\s+|$|[;&|&)])',
    CMD_START + r'journalctl(?:\s+|$|[;&|&)])',
    CMD_START + r'git\s+log(?:\s+|$|[;&|&)])',
    CMD_START + r'git\s+diff(?:\s+|$|[;&|&)])',
    CMD_START + r'find(?:\s+|$|[;&|&)])',
] + INSTALL_PATTERNS

# Matches trailing pipe into head, tail (with optional -n <= 250), or wc
BOUNDED_PIPE_SUFFIX_RE = re.compile(
    r'\|\s*(?:(?:head|tail)(?:\s+(?:-n\s*|-)?(\d+))?|wc(?:\s+-[lwc]+)?)\s*$'
)

# Matches bounded git log e.g. git log -n 5, git log -5, git log --max-count=10 (without -p/--patch)
BOUNDED_GIT_LOG_RE = re.compile(
    r'^\s*git\s+log\b(?=.*(?:\s-n\s*(\d+)|\s-(\d+)\b|\s--max-count=(\d+)))(?!.*\s(?:-p|--patch)\b).*$'
)


def emit_decision(decision_dict):
    sys.stdout.write(json.dumps(decision_dict) + "\n")
    sys.stdout.flush()
    sys.exit(0)


def matches_any(patterns, command):
    return any(re.search(pat, command) for pat in patterns)


def is_already_bounded(command: str) -> bool:
    """
    Returns True if every noisy command segment in the command string is already
    explicitly bounded by the caller (e.g., piped into head/tail/wc with <= 250 lines,
    or a bounded git log -n N without patch output), and contains no install commands.
    """
    if matches_any(INSTALL_PATTERNS, command):
        return False

    # Split top-level sequential chains (&&, ||, ;)
    segments = [seg.strip() for seg in re.split(r'(?:&&|\|\||;)', command) if seg.strip()]
    if not segments:
        return False

    found_noisy = False
    for seg in segments:
        if not matches_any(NOISY_PATTERNS, seg):
            continue
        found_noisy = True

        # Check 1: Segment ends with a bounding pipe (| head -n N, | tail -n N, | wc -l)
        m_pipe = BOUNDED_PIPE_SUFFIX_RE.search(seg)
        if m_pipe:
            num_str = m_pipe.group(1)
            if num_str is None or int(num_str) <= 250:
                continue

        # Check 2: Segment is a bounded git log (e.g., git log -n 5)
        m_git = BOUNDED_GIT_LOG_RE.match(seg)
        if m_git:
            counts = [int(g) for g in m_git.groups() if g is not None]
            if counts and max(counts) <= 100:
                continue

        return False

    return found_noisy


def main():
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            emit_decision({"decision": "allow"})
        data = json.loads(raw)
    except Exception:
        emit_decision({"decision": "allow"})

    if not isinstance(data, dict):
        emit_decision({"decision": "allow"})

    tool_call = data.get("toolCall")
    if not isinstance(tool_call, dict):
        emit_decision({"decision": "allow"})

    args = tool_call.get("args")
    if not isinstance(args, dict):
        emit_decision({"decision": "allow"})

    cmd = args.get("CommandLine", "")
    if not isinstance(cmd, str):
        cmd = str(cmd)
    cmd = cmd.strip()

    if not cmd:
        emit_decision({"decision": "allow"})

    # 1. Bypass Check
    if cmd.startswith("RAW=1 ") or cmd.startswith("NO_FILTER=1 "):
        parts = cmd.split(maxsplit=1)
        stripped_cmd = parts[1] if len(parts) > 1 else ""
        emit_decision({"decision": "allow", "overwrite": {"CommandLine": stripped_cmd}})

    # 2. Recursion Guard
    if any(guard in cmd for guard in RECURSION_GUARDS):
        emit_decision({"decision": "allow"})

    # 3. Test Command Matcher
    if matches_any(TEST_PATTERNS, cmd):
        new_cmd = f"{shlex.quote(_resolve_wrapper('smart-test'))} -c {shlex.quote(cmd)}"
        emit_decision({"decision": "allow", "overwrite": {"CommandLine": new_cmd}})

    # 4. Noisy Command Matcher (skip if caller already bounded the output)
    if matches_any(NOISY_PATTERNS, cmd):
        if is_already_bounded(cmd):
            emit_decision({"decision": "allow"})
        new_cmd = f"{shlex.quote(_resolve_wrapper('noise-filter'))} -c {shlex.quote(cmd)}"
        emit_decision({"decision": "allow", "overwrite": {"CommandLine": new_cmd}})

    # 5. Default Allow
    emit_decision({"decision": "allow"})


if __name__ == "__main__":
    main()
