#!/usr/bin/env python3
"""
noise_filter_wrapper.py - Command output & pipe noise filter wrapper.
Part of Project Catalyst (Antigravity 2.0 Hook System).

Truncates excessively verbose command stdout while preserving critical head and tail context.
"""

import argparse
import os
import subprocess
import sys
import time


def _save_full_log(text: str) -> str:
    """
    Saves full truncated output to /tmp/catalyst-noise/ capped at 5MB,
    and cleans up logs older than 6 hours.
    """
    try:
        log_dir = "/tmp/catalyst-noise"
        os.makedirs(log_dir, exist_ok=True)

        # Cleanup old files (> 6 hours = 21600 seconds)
        now = time.time()
        for f in os.listdir(log_dir):
            f_path = os.path.join(log_dir, f)
            try:
                if os.path.isfile(f_path) and now - os.path.getmtime(f_path) > 21600:
                    os.remove(f_path)
            except OSError:
                pass

        ts_str = time.strftime("%Y%m%d_%H%M%S")
        log_file = os.path.join(log_dir, f"full_{ts_str}_{os.getpid()}.log")

        # Cap written content to 5MB (protect Tablet RAM/tmpfs)
        max_bytes = 5 * 1024 * 1024
        raw_bytes = text.encode("utf-8", errors="replace")
        if len(raw_bytes) > max_bytes:
            content_to_write = raw_bytes[:max_bytes].decode("utf-8", errors="replace") + "\n\n[... Capped at 5MB by Catalyst Noise Filter ...]"
        else:
            content_to_write = text

        with open(log_file, "w", encoding="utf-8") as f:
            f.write(content_to_write)
        return log_file
    except Exception:
        return ""


def filter_output(text) -> str:
    """
    Truncates output if it exceeds 300 lines or 20,000 bytes.
    Preserves first 150 lines and last 150 lines with omission banner.
    """
    if not text:
        return ""

    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")

    lines = text.splitlines(keepends=True)
    total_lines = len(lines)
    total_bytes = len(text.encode("utf-8", errors="replace"))

    if total_lines <= 300 and total_bytes <= 20000:
        return text

    if total_lines > 300:
        head = lines[:150]
        tail = lines[-150:]
        omitted_lines = lines[150:-150]
        omitted_count = len(omitted_lines)
        omitted_bytes = len("".join(omitted_lines).encode("utf-8", errors="replace"))
    else:
        # total_lines <= 300 but total_bytes > 20000
        head_lines = []
        head_bytes = 0
        i = 0
        while i < total_lines and head_bytes + len(lines[i].encode("utf-8", errors="replace")) <= 10000:
            head_lines.append(lines[i])
            head_bytes += len(lines[i].encode("utf-8", errors="replace"))
            i += 1

        tail_lines = []
        tail_bytes = 0
        j = total_lines - 1
        while j >= i and tail_bytes + len(lines[j].encode("utf-8", errors="replace")) <= 10000:
            tail_lines.insert(0, lines[j])
            tail_bytes += len(lines[j].encode("utf-8", errors="replace"))
            j -= 1

        head = head_lines
        tail = tail_lines
        omitted_lines = lines[i:j + 1]
        omitted_count = len(omitted_lines)
        omitted_bytes = len("".join(omitted_lines).encode("utf-8", errors="replace"))

        # Fallback for a single massive line (>20KB)
        if omitted_count == 0 and omitted_bytes == 0 and total_bytes > 20000:
            head = [text[:10000]]
            tail = [text[-10000:]]
            omitted_count = 0
            omitted_bytes = total_bytes - len(head[0].encode("utf-8", errors="replace")) - len(tail[0].encode("utf-8", errors="replace"))

    head_str = "".join(head)
    tail_str = "".join(tail)
    log_file = _save_full_log(text)
    if log_file:
        marker = f"\n[... {omitted_count} lines / {omitted_bytes} bytes filtered by Catalyst Noise Filter. Full output saved to {log_file} (use RAW=1 to view in terminal) ...]\n"
    else:
        marker = f"\n[... {omitted_count} lines / {omitted_bytes} bytes filtered by Catalyst Noise Filter. Use RAW=1 or NO_FILTER=1 prefix to view full output ...] \n"
    return f"{head_str}{marker}{tail_str}"


def main():
    parser = argparse.ArgumentParser(description="Catalyst Noise Filter Wrapper")
    parser.add_argument("-c", "--command", type=str, help="Command to execute")
    args, remainder = parser.parse_known_args()

    cmd = args.command
    if cmd and remainder:
        cmd = f"{cmd} {' '.join(remainder)}"
    elif not cmd and remainder:
        cmd = " ".join(remainder)

    if cmd:
        # Mode 1: Command Wrapper
        timeout = int(os.environ.get("NOISE_FILTER_TIMEOUT", "1800"))
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                executable="/bin/bash",
                text=True,
                capture_output=True,
                timeout=timeout,
            )
            filtered_stdout = filter_output(proc.stdout)
            if filtered_stdout:
                sys.stdout.write(filtered_stdout)
                sys.stdout.flush()
            if proc.stderr:
                filtered_stderr = filter_output(proc.stderr)
                sys.stderr.write(filtered_stderr)
                sys.stderr.flush()
            sys.exit(proc.returncode)
        except subprocess.TimeoutExpired as e:
            out = e.stdout or ""
            err = e.stderr or ""
            if isinstance(out, bytes):
                out = out.decode("utf-8", errors="replace")
            if isinstance(err, bytes):
                err = err.decode("utf-8", errors="replace")
            if out:
                sys.stdout.write(filter_output(out))
                sys.stdout.flush()
            if err:
                sys.stderr.write(filter_output(err))
                sys.stderr.flush()
            sys.stderr.write(f"\n[Catalyst Noise Filter: Command timed out after {timeout}s]\n")
            sys.stderr.flush()
            sys.exit(124)
    elif not sys.stdin.isatty():
        # Mode 2: Pipe / Stdin
        raw_text = sys.stdin.read()
        filtered_stdout = filter_output(raw_text)
        if filtered_stdout:
            sys.stdout.write(filtered_stdout)
            sys.stdout.flush()
        sys.exit(0)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
