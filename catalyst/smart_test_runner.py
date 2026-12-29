#!/usr/bin/env python3
"""
smart_test_runner.py - Universal Smart Test Runner & Noise Filter for AI Agents.
Part of Project Catalyst (Phase 2).

Runs test commands (Python unittest, pytest, npm test/jest, or custom commands),
strips ANSI escape codes and bloat, isolates exact failure tracebacks and assertion diffs,
and formats output into a concise markdown summary or structured JSON for Agent self-healing loops.
"""

import argparse
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional, Any, Tuple, Union


# Regex to strip ANSI escape codes
ANSI_ESCAPE_RE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')


def strip_ansi(text: str) -> str:
    """Strips ANSI escape sequences from text."""
    if not text:
        return ""
    return ANSI_ESCAPE_RE.sub('', text)


@dataclasses.dataclass
class FailureDetail:
    """Captures granular details of an individual test failure or error."""
    test_name: str
    location: Optional[str] = None
    error_type: Optional[str] = None
    message: Optional[str] = None
    traceback: Optional[str] = None
    diff: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Converts failure details to dictionary, excluding None values."""
        return {k: v for k, v in dataclasses.asdict(self).items() if v is not None}


@dataclasses.dataclass
class TestRunSummary:
    """Consolidated summary of a complete test suite execution."""
    status: str  # 'passed', 'failed', 'error', 'timeout'
    runner_type: str  # 'unittest', 'pytest', 'jest', 'generic'
    command: str
    exit_code: int
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    total: int = 0
    duration: float = 0.0
    failures: List[FailureDetail] = dataclasses.field(default_factory=list)
    raw_output: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Converts test run summary to dictionary."""
        return {
            "status": self.status,
            "runner_type": self.runner_type,
            "command": self.command,
            "exit_code": self.exit_code,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "total": self.total,
            "duration": round(self.duration, 3),
            "failures": [f.to_dict() for f in self.failures],
            "raw_output": self.raw_output
        }


class PythonUnittestParser:
    """Parses standard Python unittest output."""

    @staticmethod
    def is_match(output: str) -> bool:
        """Determines if output belongs to Python unittest runner."""
        return bool(re.search(r'(Ran \d+ tests? in [\d\.]+s|FAILED \((?:failures|errors|skipped)=\d+)', output) or
                    re.search(r'test_\w+ \([^\)]+\) \.\.\. (ok|FAIL|ERROR)', output))

    @staticmethod
    def _extract_counts(clean_text: str, duration: float) -> Tuple[int, int, int, int, int, float]:
        """Extracts passed, failed, errors, skipped, total, and duration from unittest output."""
        passed, failed, errors, skipped, total = 0, 0, 0, 0, 0
        ran_match = re.search(r'Ran (\d+) tests? in ([\d\.]+)s', clean_text)
        if ran_match:
            total = int(ran_match.group(1))
            if duration <= 0.0:
                duration = float(ran_match.group(2))

        ok_match = re.search(r'\nOK(?: \(skipped=(\d+)\))?', clean_text)
        fail_match = re.search(r'\nFAILED \((.*?)\)', clean_text)

        if ok_match:
            if ok_match.group(1):
                skipped = int(ok_match.group(1))
            passed = total - skipped
        elif fail_match:
            details = fail_match.group(1)
            f_m = re.search(r'failures=(\d+)', details)
            e_m = re.search(r'errors=(\d+)', details)
            s_m = re.search(r'skipped=(\d+)', details)
            if f_m: failed = int(f_m.group(1))
            if e_m: errors = int(e_m.group(1))
            if s_m: skipped = int(s_m.group(1))
            passed = max(0, total - failed - errors - skipped)
        else:
            passed = len(re.findall(r' \.\.\. ok', clean_text))
            failed = len(re.findall(r' \.\.\. FAIL', clean_text))
            errors = len(re.findall(r' \.\.\. ERROR', clean_text))
            skipped = len(re.findall(r' \.\.\. skipped', clean_text))
            if total == 0:
                total = passed + failed + errors + skipped

        return passed, failed, errors, skipped, total, duration

    @staticmethod
    def _parse_single_block(block: str) -> Optional[FailureDetail]:
        """Parses a single unittest failure/error block."""
        block = block.strip()
        if not block:
            return None

        header_match = re.match(r'(FAIL|ERROR):\s+([^\n]+)', block)
        if not header_match:
            return None

        err_kind = header_match.group(1)
        test_target = header_match.group(2).strip()

        tb_match = re.search(r'(Traceback \(most recent call last\):[\s\S]*)$', block)
        tb_text = tb_match.group(1).strip() if tb_match else block
        tb_text = re.sub(r'\n-{20,}[\s\S]*$', '', tb_text).strip()

        loc = None
        loc_match = re.findall(r'File "([^"]+)", line (\d+)', tb_text)
        if loc_match:
            last_loc = loc_match[-1]
            loc = f"{last_loc[0]}:{last_loc[1]}"

        lines = [l.strip() for l in tb_text.splitlines() if l.strip() and not re.match(r'^-{20,}$', l.strip())]
        last_line = lines[-1] if lines else ""
        if ":" in last_line:
            parts = last_line.split(":", 1)
            err_type = parts[0].strip()
            msg = parts[1].strip()
        else:
            err_type = err_kind
            msg = last_line

        return FailureDetail(
            test_name=test_target,
            location=loc,
            error_type=err_type,
            message=msg,
            traceback=tb_text
        )

    @classmethod
    def _extract_failures(cls, clean_text: str) -> List[FailureDetail]:
        """Extracts all failure details from unittest output."""
        failures: List[FailureDetail] = []
        footer_match = re.search(r'\n-{20,}\nRan \d+ tests? in [\d\.]+s[\s\S]*$', clean_text)
        failures_body = clean_text[:footer_match.start()] if footer_match else clean_text

        blocks = re.split(r'={20,}', failures_body)
        for block in blocks[1:]:
            parsed = cls._parse_single_block(block)
            if parsed:
                failures.append(parsed)

        return failures

    @classmethod
    def parse(cls, output: str, exit_code: int, duration: float, command: str) -> TestRunSummary:
        """Parses full unittest output into TestRunSummary."""
        clean_text = strip_ansi(output)
        passed, failed, errors, skipped, total, duration = cls._extract_counts(clean_text, duration)
        failures = cls._extract_failures(clean_text)
        status = "passed" if (exit_code == 0 and failed == 0 and errors == 0) else "failed"

        return TestRunSummary(
            status=status,
            runner_type="unittest",
            command=command,
            exit_code=exit_code,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            duration=duration,
            failures=failures,
            raw_output=clean_text
        )


class PytestParser:
    """Parses Pytest output."""

    @staticmethod
    def is_match(output: str) -> bool:
        """Determines if output belongs to pytest."""
        return bool(re.search(r'(=+ FAILURES =+|=+ \d+ passed.*in [\d\.]+s =+|pytest)', output))

    @staticmethod
    def _extract_counts(clean_text: str, duration: float) -> Tuple[int, int, int, int, int, float]:
        """Extracts passed, failed, errors, skipped, total, and duration from pytest output."""
        passed, failed, errors, skipped, total = 0, 0, 0, 0, 0
        summary_line_match = re.search(r'=+\s*([\d\w\s,]+)\s+in\s+([\d\.]+)s\s*=+.*$', clean_text, re.MULTILINE)
        if summary_line_match:
            parts = summary_line_match.group(1)
            if duration <= 0.0:
                duration = float(summary_line_match.group(2))

            p_m = re.search(r'(\d+)\s+passed', parts)
            f_m = re.search(r'(\d+)\s+failed', parts)
            e_m = re.search(r'(\d+)\s+error', parts)
            s_m = re.search(r'(\d+)\s+skipped', parts)

            if p_m: passed = int(p_m.group(1))
            if f_m: failed = int(f_m.group(1))
            if e_m: errors = int(e_m.group(1))
            if s_m: skipped = int(s_m.group(1))
            total = passed + failed + errors + skipped

        return passed, failed, errors, skipped, total, duration

    @staticmethod
    def _extract_pytest_err_info(block_body: str, e_lines: List[str]) -> Tuple[Optional[str], Optional[str]]:
        """Extracts location and error type from pytest failure block."""
        loc_match = re.search(r'([\w\/\.-]+:\d+):\s*(\w+Error|\w+Exception|assert\w*|AssertionError)(?:.*)', block_body)
        loc = loc_match.group(1) if loc_match else None
        err_type = loc_match.group(2) if loc_match else None
        if not err_type and e_lines:
            first_line = e_lines[0]
            if ":" in first_line:
                err_type = first_line.split(":")[0].strip()
        return loc, err_type

    @classmethod
    def _parse_single_pytest_block(cls, test_name: str, block_body: str) -> FailureDetail:
        """Parses a single pytest failure block body into FailureDetail."""
        e_lines = [
            line[2:].strip()
            for line in block_body.splitlines()
            if line.startswith(("E   ", "E "))
        ]
        msg = "\n".join(e_lines) if e_lines else block_body[:200]
        loc, err_type = cls._extract_pytest_err_info(block_body, e_lines)

        return FailureDetail(
            test_name=test_name,
            location=loc,
            error_type=err_type or "AssertionError",
            message=msg,
            traceback=block_body
        )

    @classmethod
    def _extract_failures(cls, clean_text: str) -> List[FailureDetail]:
        """Extracts failure details from pytest FAILURES section."""
        failures: List[FailureDetail] = []
        fail_section = re.search(
            r'=+\s*FAILURES\s*=+\n([\s\S]*?)(?:\n=+\s*short test summary info\s*=+|\n=+\s*[\d\w\s,]+ in [\d\.]+s\s*=+|$)',
            clean_text
        )
        if not fail_section:
            return failures

        fail_content = fail_section.group(1)
        blocks = re.split(r'\n?_{3,}\s*(.*?)\s*_{3,}\n?', fail_content)
        for i in range(1, len(blocks), 2):
            test_name = blocks[i].strip()
            block_body = blocks[i+1].strip() if i+1 < len(blocks) else ""
            failures.append(cls._parse_single_pytest_block(test_name, block_body))

        return failures

    @classmethod
    def parse(cls, output: str, exit_code: int, duration: float, command: str) -> TestRunSummary:
        """Parses full pytest output into TestRunSummary."""
        clean_text = strip_ansi(output)
        passed, failed, errors, skipped, total, duration = cls._extract_counts(clean_text, duration)
        failures = cls._extract_failures(clean_text)
        status = "passed" if (exit_code == 0 and failed == 0 and errors == 0) else "failed"

        return TestRunSummary(
            status=status,
            runner_type="pytest",
            command=command,
            exit_code=exit_code,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            duration=duration,
            failures=failures,
            raw_output=clean_text
        )


class JestNpmParser:
    """Parses Jest / Vitest / NPM test output."""

    @staticmethod
    def is_match(output: str) -> bool:
        """Determines if output belongs to Jest or NPM test runners."""
        return bool(re.search(r'(Tests:\s+.*total|PASS\s+.*\.test\.|FAIL\s+.*\.test\.)', output))

    @staticmethod
    def _extract_counts(clean_text: str, duration: float) -> Tuple[int, int, int, int, int, float]:
        """Extracts test counts and duration from Jest output."""
        passed, failed, errors, skipped, total = 0, 0, 0, 0, 0
        tests_line = re.search(r'Tests:\s+(.*?)(?:\n|$)', clean_text)
        if tests_line:
            summary_str = tests_line.group(1)
            f_m = re.search(r'(\d+)\s+failed', summary_str)
            p_m = re.search(r'(\d+)\s+passed', summary_str)
            s_m = re.search(r'(\d+)\s+skipped', summary_str)
            t_m = re.search(r'(\d+)\s+total', summary_str)
            if f_m: failed = int(f_m.group(1))
            if p_m: passed = int(p_m.group(1))
            if s_m: skipped = int(s_m.group(1))
            if t_m: total = int(t_m.group(1))

        time_line = re.search(r'Time:\s+([\d\.]+)\s*s', clean_text)
        if time_line and duration <= 0.0:
            duration = float(time_line.group(1))

        return passed, failed, errors, skipped, total, duration

    @staticmethod
    def _extract_failures(clean_text: str) -> List[FailureDetail]:
        """Extracts failure details from Jest blocks."""
        failures: List[FailureDetail] = []
        jest_failures = re.split(r'\n\s*●\s+', clean_text)
        for block in jest_failures[1:]:
            lines = block.strip().splitlines()
            if not lines:
                continue
            test_name = lines[0].strip()
            tb = "\n".join(lines[1:])
            loc_match = re.search(r'at\s+.*?\(([\w\/\.-]+:\d+:\d+)\)', tb)
            loc = loc_match.group(1) if loc_match else None

            failures.append(FailureDetail(
                test_name=test_name,
                location=loc,
                error_type="JestError",
                message=lines[1].strip() if len(lines) > 1 else "",
                traceback=tb
            ))
        return failures

    @classmethod
    def parse(cls, output: str, exit_code: int, duration: float, command: str) -> TestRunSummary:
        """Parses Jest/NPM test runner output into TestRunSummary."""
        clean_text = strip_ansi(output)
        passed, failed, errors, skipped, total, duration = cls._extract_counts(clean_text, duration)
        failures = cls._extract_failures(clean_text)
        status = "passed" if (exit_code == 0 and failed == 0) else "failed"

        return TestRunSummary(
            status=status,
            runner_type="jest",
            command=command,
            exit_code=exit_code,
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            total=total,
            duration=duration,
            failures=failures,
            raw_output=clean_text
        )


class GenericRunnerParser:
    """Fallback parser for arbitrary test or check commands."""

    @classmethod
    def parse(cls, output: str, exit_code: int, duration: float, command: str) -> TestRunSummary:
        """Parses generic shell command output into a fallback summary."""
        clean_text = strip_ansi(output)
        status = "passed" if exit_code == 0 else "failed"
        failures: List[FailureDetail] = []

        if exit_code != 0:
            error_lines = [
                line.strip() for line in clean_text.splitlines()
                if any(kw in line.lower() for kw in ("error", "fail", "fatal", "exception", "traceback", "assert"))
            ]
            msg = "\n".join(error_lines[:10]) if error_lines else clean_text[-500:]
            failures.append(FailureDetail(
                test_name="CommandExecution",
                error_type="NonZeroExitCode",
                message=msg or f"Command exited with code {exit_code}",
                traceback=clean_text
            ))

        return TestRunSummary(
            status=status,
            runner_type="generic",
            command=command,
            exit_code=exit_code,
            passed=1 if exit_code == 0 else 0,
            failed=1 if exit_code != 0 else 0,
            errors=0,
            skipped=0,
            total=1,
            duration=duration,
            failures=failures,
            raw_output=clean_text
        )


def detect_and_parse_output(
    output: str, exit_code: int, duration: float, command: str, runner_hint: Optional[str] = None
) -> TestRunSummary:
    """Auto-detects runner output format and parses structured summary."""
    if runner_hint == "unittest":
        return PythonUnittestParser.parse(output, exit_code, duration, command)
    if runner_hint == "pytest":
        return PytestParser.parse(output, exit_code, duration, command)
    if runner_hint in ("jest", "npm"):
        return JestNpmParser.parse(output, exit_code, duration, command)
    if runner_hint == "generic":
        return GenericRunnerParser.parse(output, exit_code, duration, command)

    if PythonUnittestParser.is_match(output):
        return PythonUnittestParser.parse(output, exit_code, duration, command)
    if PytestParser.is_match(output):
        return PytestParser.parse(output, exit_code, duration, command)
    if JestNpmParser.is_match(output):
        return JestNpmParser.parse(output, exit_code, duration, command)

    return GenericRunnerParser.parse(output, exit_code, duration, command)


def _resolve_test_command(target: Optional[str], command: Optional[str]) -> str:
    """Resolves shell execution command from target or custom command string."""
    if command:
        return command
    if not target:
        return "python3 -m unittest discover -v"

    if target.endswith(".py"):
        abs_t = os.path.abspath(target)
        t_dir = os.path.dirname(abs_t)
        t_file = os.path.basename(abs_t)
        return f"python3 -m unittest discover -v -s '{t_dir}' -p '{t_file}'"
    if os.path.isdir(target):
        return f"python3 -m unittest discover -v -s '{target}'"
    if os.path.exists("package.json"):
        return "npm test"

    return f"python3 -m unittest discover -v -s '{target}'"


def _build_test_env(target: Optional[str], cwd: Optional[str], base_env: Optional[Dict[str, str]]) -> Dict[str, str]:
    """Constructs process environment with enriched PYTHONPATH for reliable test imports."""
    exec_env = os.environ.copy()
    if base_env:
        exec_env.update(base_env)

    pythonpath_parts = [p for p in exec_env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if cwd:
        pythonpath_parts.insert(0, os.path.abspath(cwd))
    if target:
        abs_t = os.path.abspath(target)
        t_dir = os.path.dirname(abs_t)
        p1 = os.path.dirname(t_dir)
        p2 = os.path.dirname(p1)
        for d in [t_dir, p1, p2]:
            if d and d not in pythonpath_parts and os.path.isdir(d):
                pythonpath_parts.append(d)

    exec_env["PYTHONPATH"] = os.pathsep.join(pythonpath_parts)
    return exec_env


def run_tests(
    target: Optional[str] = None,
    command: Optional[str] = None,
    runner_hint: Optional[str] = None,
    timeout: int = 300,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None
) -> TestRunSummary:
    """Executes tests and returns a parsed TestRunSummary."""
    cmd_str = _resolve_test_command(target, command)
    exec_env = _build_test_env(target, cwd, env)
    start_time = time.time()

    try:
        proc = subprocess.run(
            cmd_str,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=exec_env
        )
        duration = time.time() - start_time
        full_output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return detect_and_parse_output(full_output, proc.returncode, duration, cmd_str, runner_hint)
    except subprocess.TimeoutExpired as te:
        duration = time.time() - start_time
        out = (te.stdout or "") + ("\n" + te.stderr if te.stderr else "")
        return TestRunSummary(
            status="timeout",
            runner_type=runner_hint or "generic",
            command=cmd_str,
            exit_code=124,
            duration=duration,
            failures=[FailureDetail(
                test_name="TimeoutExpired",
                error_type="TimeoutError",
                message=f"Command timed out after {timeout} seconds",
                traceback=strip_ansi(out)
            )],
            raw_output=strip_ansi(out)
        )
    except Exception as e:
        duration = time.time() - start_time
        return TestRunSummary(
            status="error",
            runner_type="generic",
            command=cmd_str,
            exit_code=1,
            duration=duration,
            failures=[FailureDetail(
                test_name="ExecutionError",
                error_type=type(e).__name__,
                message=str(e)
            )],
            raw_output=str(e)
        )


def _format_single_failure_markdown(idx: int, f: FailureDetail) -> List[str]:
    """Renders markdown block for a single test failure."""
    loc_str = f" (`{f.location}`)" if f.location else ""
    lines = [f"\n{idx}. **{f.test_name}**{loc_str}"]
    if f.error_type or f.message:
        err_header = f"{f.error_type}: {f.message}" if f.error_type and f.message else (f.error_type or f.message)
        lines.append(f"   > **Error**: `{err_header}`")
    if f.traceback:
        tb_lines = f.traceback.strip().splitlines()
        if len(tb_lines) > 15:
            tb_short = "\n".join(tb_lines[:4] + ["   ... [truncated] ..."] + tb_lines[-8:])
        else:
            tb_short = f.traceback.strip()
        lines.append("   ```")
        lines.append(f"   {tb_short}")
        lines.append("   ```")
    return lines


def format_compact_markdown(summary: TestRunSummary) -> str:
    """Formats summary into a clean, concise markdown report for AI agents."""
    icon = "✅" if summary.status == "passed" else "❌"
    lines = [
        f"### {icon} Test Run: {summary.status.upper()} ({summary.runner_type})",
        f"- **Command**: `{summary.command}`",
        f"- **Stats**: {summary.passed} passed, {summary.failed} failed, {summary.errors} errors, {summary.skipped} skipped (Total: {summary.total})",
        f"- **Duration**: {summary.duration:.2f}s | **Exit Code**: {summary.exit_code}"
    ]

    if summary.failures:
        lines.append("\n#### 🔍 Isolated Failures & Errors:")
        for idx, f in enumerate(summary.failures, 1):
            lines.extend(_format_single_failure_markdown(idx, f))

    return "\n".join(lines)


def main():
    """Main CLI entrypoint for Smart Test Runner and failure isolation."""
    parser = argparse.ArgumentParser(
        description="Smart Test Runner & Noise Filter for AI Agents (Project Catalyst)"
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target test file, directory, or module (optional)"
    )
    parser.add_argument(
        "-c", "--command",
        dest="command",
        default=None,
        help="Arbitrary test command to execute (e.g., 'pytest tests/ -v')"
    )
    parser.add_argument(
        "-r", "--runner",
        dest="runner",
        choices=["unittest", "pytest", "jest", "npm", "generic", "auto"],
        default="auto",
        help="Test runner hint"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="output_json",
        help="Output machine-readable JSON"
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        dest="output_compact",
        help="Output concise markdown summary (default)"
    )
    parser.add_argument(
        "-t", "--timeout",
        type=int,
        default=300,
        help="Execution timeout in seconds (default: 300)"
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Include full raw output in markdown"
    )

    args = parser.parse_args()

    runner_hint = None if args.runner == "auto" else args.runner
    summary = run_tests(
        target=args.target,
        command=args.command,
        runner_hint=runner_hint,
        timeout=args.timeout
    )

    if args.output_json:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        print(format_compact_markdown(summary))
        if args.raw and summary.raw_output:
            print("\n<details><summary>Raw Output</summary>\n\n```\n" + summary.raw_output + "\n```\n</details>")

    sys.exit(0 if summary.status == "passed" else (summary.exit_code or 1))


if __name__ == "__main__":
    main()
