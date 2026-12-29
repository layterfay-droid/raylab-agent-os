#!/usr/bin/env python3
"""
test_noise_filter_hook.py - Test suite for command_filter_hook.py and noise_filter_wrapper.py.
Part of Project Catalyst (Antigravity 2.0 Hook System).
"""

import json
import os
import subprocess
import sys
import unittest

HOOK_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "command_filter_hook.py")
WRAPPER_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "noise_filter_wrapper.py")


def run_hook(cmd_line: str) -> dict:
    payload = {
        "toolCall": {
            "name": "run_command",
            "args": {
                "CommandLine": cmd_line
            }
        }
    }
    proc = subprocess.run(
        [sys.executable, HOOK_SCRIPT],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True
    )
    return json.loads(proc.stdout.strip())


class TestCommandFilterHook(unittest.TestCase):
    def test_noisy_command_matching(self):
        # 1. Direct command
        res = run_hook("cat /tmp/test.txt")
        self.assertIn("noise-filter", res.get("overwrite", {}).get("CommandLine", ""))

        # 2. Command after &&
        res = run_hook("echo hello && find /tmp -name '*.log'")
        self.assertIn("noise-filter", res.get("overwrite", {}).get("CommandLine", ""))

        # 3. Command with sudo
        res = run_hook("sudo journalctl -u raylab")
        self.assertIn("noise-filter", res.get("overwrite", {}).get("CommandLine", ""))

        # 4. Command with timeout
        res = run_hook("timeout 30 pip install requests")
        self.assertIn("noise-filter", res.get("overwrite", {}).get("CommandLine", ""))

    def test_non_command_positions_not_matched(self):
        # String inside echo should NOT be matched
        res = run_hook('echo "find something in the woods"')
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

        # String inside grep should NOT be matched
        res = run_hook('grep "cat " /var/log/syslog')
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

        # Mentioning pytest in echo should NOT trigger smart-test
        res = run_hook('echo "running pytest tomorrow"')
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

    def test_test_command_matching(self):
        res = run_hook("pytest tests/")
        self.assertIn("smart-test", res.get("overwrite", {}).get("CommandLine", ""))

        res = run_hook("python3 -m unittest discover")
        self.assertIn("smart-test", res.get("overwrite", {}).get("CommandLine", ""))

    def test_bypass_flags(self):
        res = run_hook("RAW=1 cat /tmp/huge.log")
        self.assertEqual(res.get("overwrite", {}).get("CommandLine"), "cat /tmp/huge.log")

        res = run_hook("NO_FILTER=1 find / -name '*.txt'")
        self.assertEqual(res.get("overwrite", {}).get("CommandLine"), "find / -name '*.txt'")

    def test_recursion_guard(self):
        res = run_hook("/usr/local/bin/noise-filter -c 'cat /tmp/x'")
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

    def test_already_bounded_commands_allowed(self):
        # 1. find piped into head -n 25 should pass through untouched
        res = run_hook("hostname && find /tmp/sample-config -maxdepth 3 | sort -r | head -n 25")
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

        # 2. find piped into wc -l should pass through untouched
        res = run_hook("find /tmp -type f | wc -l")
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

        # 3. bounded git log -n 5 should pass through untouched
        res = run_hook("git log -n 5 --oneline")
        self.assertNotIn("overwrite", res)
        self.assertEqual(res.get("decision"), "allow")

        # 4. unbounded git log or head > 250 should still be wrapped
        res = run_hook("git log")
        self.assertIn("noise-filter", res.get("overwrite", {}).get("CommandLine", ""))

        res = run_hook("find /tmp -type f | head -n 500")
        self.assertIn("noise-filter", res.get("overwrite", {}).get("CommandLine", ""))


class TestNoiseFilterWrapper(unittest.TestCase):
    def test_short_output_unmodified(self):
        cmd = "for i in {1..10}; do echo line $i; done"
        proc = subprocess.run(
            [sys.executable, WRAPPER_SCRIPT, "-c", cmd],
            text=True,
            capture_output=True,
            check=True
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("line 1\n", proc.stdout)
        self.assertIn("line 10\n", proc.stdout)
        self.assertNotIn("filtered by Catalyst Noise Filter", proc.stdout)

    def test_truncation_and_full_log_creation(self):
        # Generate 400 lines
        cmd = "for i in {1..400}; do echo \"Line $i of 400\"; done"
        proc = subprocess.run(
            [sys.executable, WRAPPER_SCRIPT, "-c", cmd],
            text=True,
            capture_output=True,
            check=True
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Line 1 of 400\n", proc.stdout)
        self.assertIn("Line 150 of 400\n", proc.stdout)
        self.assertIn("Line 400 of 400\n", proc.stdout)
        self.assertIn("filtered by Catalyst Noise Filter", proc.stdout)
        self.assertIn("Full output saved to /tmp/catalyst-noise/full_", proc.stdout)

        # Verify the saved log file exists
        for word in proc.stdout.split():
            if word.startswith("/tmp/catalyst-noise/full_") and word.endswith(".log"):
                self.assertTrue(os.path.exists(word))
                with open(word, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("Line 200 of 400", content)
                break

    def test_return_code_propagation(self):
        cmd = "echo failure; exit 42"
        proc = subprocess.run(
            [sys.executable, WRAPPER_SCRIPT, "-c", cmd],
            text=True,
            capture_output=True
        )
        self.assertEqual(proc.returncode, 42)
        self.assertIn("failure", proc.stdout)

    def test_timeout_handling(self):
        # Set NOISE_FILTER_TIMEOUT to 1s for fast test
        env = os.environ.copy()
        env["NOISE_FILTER_TIMEOUT"] = "1"
        cmd = "echo 'started'; sleep 5; echo 'done'"
        proc = subprocess.run(
            [sys.executable, WRAPPER_SCRIPT, "-c", cmd],
            text=True,
            capture_output=True,
            env=env
        )
        self.assertEqual(proc.returncode, 124)
        self.assertIn("Command timed out after 1s", proc.stderr)
        self.assertIn("started", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
