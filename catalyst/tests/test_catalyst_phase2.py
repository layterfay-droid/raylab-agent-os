#!/usr/bin/env python3
"""
test_catalyst_phase2.py - Comprehensive Unit Tests & Empirical Verification for Project Catalyst Phase 2.
Tests:
- smart_test_runner.py (The Shield)
- agent_memory.py (The Brain)
- auto_checkpoint.py (The Safety Net)
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

# Ensure catalyst directory and parent directory are in path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.smart_test_runner import (
    run_tests,
    detect_and_parse_output,
    strip_ansi,
    TestRunSummary,
    FailureDetail,
    PythonUnittestParser,
    PytestParser,
    JestNpmParser,
    GenericRunnerParser,
    format_compact_markdown
)
from catalyst.agent_memory import AgentMemory
from catalyst.auto_checkpoint import AutoCheckpoint


class TestSmartTestRunner(unittest.TestCase):
    """Unit tests for smart_test_runner.py."""

    def test_strip_ansi(self):
        colored = "\x1b[31mRed Text\x1b[0m and \x1b[1;32mGreen Text\x1b[0m"
        self.assertEqual(strip_ansi(colored), "Red Text and Green Text")
        self.assertEqual(strip_ansi(""), "")

    def test_unittest_parser_success(self):
        output = """test_add (test_math.MathTest) ... ok
test_sub (test_math.MathTest) ... ok

----------------------------------------------------------------------
Ran 2 tests in 0.005s

OK
"""
        summary = PythonUnittestParser.parse(output, exit_code=0, duration=0.005, command="python3 -m unittest")
        self.assertEqual(summary.status, "passed")
        self.assertEqual(summary.passed, 2)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(summary.total, 2)
        self.assertEqual(len(summary.failures), 0)

    def test_unittest_parser_with_skipped(self):
        output = """test_one (test_mod.Test) ... ok
test_two (test_mod.Test) ... skipped 'not supported'

----------------------------------------------------------------------
Ran 2 tests in 0.004s

OK (skipped=1)
"""
        summary = PythonUnittestParser.parse(output, exit_code=0, duration=0.004, command="python3 -m unittest")
        self.assertEqual(summary.status, "passed")
        self.assertEqual(summary.passed, 1)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.total, 2)

    def test_unittest_parser_failure_extraction(self):
        output = """test_fail (test_calc.TestCalc) ... FAIL

======================================================================
FAIL: test_fail (test_calc.TestCalc)
Traceback (most recent call last):
  File "/workspace/test_calc.py", line 15, in test_fail
    self.assertEqual(1 + 1, 3)
AssertionError: 2 != 3

----------------------------------------------------------------------
Ran 1 test in 0.002s

FAILED (failures=1)
"""
        summary = PythonUnittestParser.parse(output, exit_code=1, duration=0.002, command="python3 -m unittest")
        self.assertEqual(summary.status, "failed")
        self.assertEqual(summary.failed, 1)
        self.assertEqual(len(summary.failures), 1)
        
        f = summary.failures[0]
        self.assertIn("test_fail", f.test_name)
        self.assertEqual(f.location, "/workspace/test_calc.py:15")
        self.assertEqual(f.error_type, "AssertionError")
        self.assertIn("2 != 3", f.message)

    def test_pytest_parser(self):
        pytest_out = """============================= test session starts ==============================
rootdir: /workspace
collected 3 items

test_sample.py .F.                                                       [100%]

=================================== FAILURES ===================================
__________________________________ test_error __________________________________

    def test_error():
>       assert 10 == 20
E       AssertionError: assert 10 == 20

test_sample.py:8: AssertionError
=========================== short test summary info ============================
FAILED test_sample.py::test_error - AssertionError: assert 10 == 20
========================= 1 failed, 2 passed in 0.15s ==========================
"""
        summary = PytestParser.parse(pytest_out, exit_code=1, duration=0.15, command="pytest")
        self.assertEqual(summary.status, "failed")
        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.passed, 2)
        self.assertEqual(summary.total, 3)
        self.assertEqual(len(summary.failures), 1)
        self.assertEqual(summary.failures[0].test_name, "test_error")
        self.assertIn("assert 10 == 20", summary.failures[0].message)

    def test_jest_parser(self):
        jest_out = """PASS src/utils.test.js
FAIL src/api.test.js
  ● TestSuite › fetchUser throws 404

    FetchError: Request failed with status code 404
      at Object.<anonymous> (src/api.test.js:25:11)

Tests:       1 failed, 2 passed, 3 total
Time:        1.245 s
"""
        summary = JestNpmParser.parse(jest_out, exit_code=1, duration=1.245, command="npm test")
        self.assertEqual(summary.status, "failed")
        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.passed, 2)
        self.assertEqual(summary.total, 3)
        self.assertEqual(len(summary.failures), 1)

    def test_generic_runner_fallback(self):
        gen_out = "Error: Config file not found!\nFatal error occurred."
        summary = GenericRunnerParser.parse(gen_out, exit_code=2, duration=0.1, command="my_custom_check")
        self.assertEqual(summary.status, "failed")
        self.assertEqual(summary.exit_code, 2)
        self.assertEqual(len(summary.failures), 1)
        self.assertIn("Config file not found", summary.failures[0].message)

    def test_live_execution_passing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = os.path.join(tmpdir, "test_pass.py")
            with open(test_file, "w") as f:
                f.write("""import unittest
class SampleTest(unittest.TestCase):
    def test_true(self):
        self.assertTrue(True)
""")
            summary = run_tests(target=test_file)
            self.assertEqual(summary.status, "passed")
            self.assertEqual(summary.exit_code, 0)
            self.assertGreaterEqual(summary.passed, 1)
            self.assertEqual(summary.failed, 0)

            # Check markdown output formatting
            md = format_compact_markdown(summary)
            self.assertIn("PASSED", md)
            self.assertIn("**Stats**:", md)

    def test_live_execution_failing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = os.path.join(tmpdir, "test_fail.py")
            with open(test_file, "w") as f:
                f.write("""import unittest
class SampleFailTest(unittest.TestCase):
    def test_must_fail(self):
        self.assertEqual(1, 999, "Expected 1 to equal 999")
""")
            summary = run_tests(target=test_file)
            self.assertEqual(summary.status, "failed")
            self.assertEqual(summary.exit_code, 1)
            self.assertEqual(summary.failed, 1)
            self.assertEqual(len(summary.failures), 1)
            self.assertIn("test_must_fail", summary.failures[0].test_name)

    def test_live_timeout_handling(self):
        summary = run_tests(command="python3 -c 'import time; time.sleep(5)'", timeout=1)
        self.assertEqual(summary.status, "timeout")
        self.assertEqual(summary.exit_code, 124)
        self.assertEqual(len(summary.failures), 1)
        self.assertEqual(summary.failures[0].test_name, "TimeoutExpired")


class TestAgentMemory(unittest.TestCase):
    """Unit tests for agent_memory.py."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "test_memory.db")
        self.mem = AgentMemory(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_sqlite_wal_mode_and_init(self):
        conn = sqlite3.connect(self.db_path)
        cur = conn.execute("PRAGMA journal_mode")
        mode = cur.fetchone()[0]
        self.assertEqual(mode.lower(), "wal")
        conn.close()

    def test_set_and_get_types(self):
        # String
        self.mem.set("greeting", "hello world")
        self.assertEqual(self.mem.get("greeting"), "hello world")

        # Integer
        self.mem.set("counter", 42)
        self.assertEqual(self.mem.get("counter"), 42)

        # Float
        self.mem.set("voltage", 3.3)
        self.assertAlmostEqual(self.mem.get("voltage"), 3.3)

        # Boolean
        self.mem.set("is_active", True)
        self.assertEqual(self.mem.get("is_active"), True)

        # Dict / JSON
        config = {"pins": {"tx": 17, "rx": 18}, "baud": 115200}
        self.mem.set("uart_config", config)
        ret_config = self.mem.get("uart_config")
        self.assertEqual(ret_config, config)
        self.assertEqual(ret_config["pins"]["tx"], 17)

        # List
        todos = ["task1", "task2", "task3"]
        self.mem.set("todos", todos)
        self.assertEqual(self.mem.get("todos"), todos)

    def test_update_existing_key(self):
        self.mem.set("status", "pending")
        self.assertEqual(self.mem.get("status"), "pending")
        self.mem.set("status", "completed")
        self.assertEqual(self.mem.get("status"), "completed")

    def test_namespace_isolation(self):
        self.mem.set("pin", 21, namespace="board_a")
        self.mem.set("pin", 33, namespace="board_b")

        self.assertEqual(self.mem.get("pin", namespace="board_a"), 21)
        self.assertEqual(self.mem.get("pin", namespace="board_b"), 33)
        self.assertIsNone(self.mem.get("pin", namespace="default"))

    def test_get_meta(self):
        self.mem.set("device", "ESP32-S3", namespace="hardware")
        meta = self.mem.get_meta("device", namespace="hardware")
        self.assertIsNotNone(meta)
        self.assertEqual(meta["key"], "device")
        self.assertEqual(meta["value"], "ESP32-S3")
        self.assertEqual(meta["namespace"], "hardware")
        self.assertIn("created_at", meta)
        self.assertIn("updated_at", meta)

    def test_list_and_prefix_filter(self):
        self.mem.set("gpio_0", "boot", namespace="hw")
        self.mem.set("gpio_1", "uart_tx", namespace="hw")
        self.mem.set("i2c_sda", 8, namespace="hw")
        self.mem.set("other", 123, namespace="other_ns")

        # List by namespace
        hw_all = self.mem.list(namespace="hw")
        self.assertEqual(len(hw_all), 3)

        # Prefix filter
        hw_gpio = self.mem.list(namespace="hw", prefix="gpio_")
        self.assertEqual(len(hw_gpio), 2)
        self.assertIn("gpio_0", hw_gpio)
        self.assertIn("gpio_1", hw_gpio)
        self.assertNotIn("i2c_sda", hw_gpio)

        # List all namespaces
        all_ns = self.mem.list()
        self.assertIn("hw", all_ns)
        self.assertIn("other_ns", all_ns)

    def test_delete_and_clear(self):
        self.mem.set("temp1", 1, namespace="ns1")
        self.mem.set("temp2", 2, namespace="ns1")
        self.mem.set("temp3", 3, namespace="ns2")

        # Delete single key
        deleted = self.mem.delete("temp1", namespace="ns1")
        self.assertTrue(deleted)
        self.assertIsNone(self.mem.get("temp1", namespace="ns1"))

        # Clear namespace ns1
        cleared_count = self.mem.clear(namespace="ns1")
        self.assertEqual(cleared_count, 1)
        self.assertEqual(len(self.mem.list(namespace="ns1")), 0)
        self.assertEqual(self.mem.get("temp3", namespace="ns2"), 3)

        # Clear all
        all_cleared = self.mem.clear(all_namespaces=True)
        self.assertEqual(all_cleared, 1)
        self.assertEqual(len(self.mem.list()), 0)

    def test_episodic_memory(self):
        id1 = self.mem.remember("Flashing started", details={"board": "esp32s3", "port": "/dev/ttyUSB0"})
        id2 = self.mem.remember("Flashing finished", details={"status": "success"})

        self.assertGreater(id2, id1)

        events = self.mem.recall(limit=5)
        self.assertEqual(len(events), 2)
        self.assertIn("Flashing finished", events[0]["event"])
        self.assertEqual(events[0]["details"]["status"], "success")

    def test_cli_execution(self):
        script = os.path.join(CATALYST_DIR, "agent_memory.py")
        
        # CLI set
        res_set = subprocess.run(
            [sys.executable, script, "--db-path", self.db_path, "set", "baud_rate", "921600", "-n", "serial"],
            capture_output=True, text=True
        )
        self.assertEqual(res_set.returncode, 0)
        self.assertIn("[OK]", res_set.stdout)

        # CLI get
        res_get = subprocess.run(
            [sys.executable, script, "--db-path", self.db_path, "get", "baud_rate", "-n", "serial", "--json"],
            capture_output=True, text=True
        )
        self.assertEqual(res_get.returncode, 0)
        meta = json.loads(res_get.stdout)
        self.assertEqual(meta["value"], 921600)

        # CLI list
        res_list = subprocess.run(
            [sys.executable, script, "--db-path", self.db_path, "list", "-n", "serial", "--json"],
            capture_output=True, text=True
        )
        self.assertEqual(res_list.returncode, 0)
        entries = json.loads(res_list.stdout)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["key"], "baud_rate")


class TestAutoCheckpoint(unittest.TestCase):
    """Unit tests for auto_checkpoint.py."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.chk_dir = os.path.join(self.tmpdir, ".checkpoints")
        self.mgr = AutoCheckpoint(checkpoint_dir=self.chk_dir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_single_file_checkpoint_diff_and_rollback(self):
        # 1. Create a target file
        target_file = os.path.join(self.tmpdir, "config.py")
        with open(target_file, "w") as f:
            f.write("DEBUG = False\nPORT = 8080\n")

        # 2. Create checkpoint
        meta = self.mgr.create(target_file, tag="v1_initial", description="Initial config")
        chk_id = meta["id"]
        self.assertTrue(chk_id.startswith("chk_"))
        self.assertEqual(meta["tag"], "v1_initial")
        self.assertFalse(meta["is_dir"])

        # 3. Modify target file
        with open(target_file, "w") as f:
            f.write("DEBUG = True\nPORT = 9000\nEXTRA = 'yes'\n")

        # 4. Check unified diff
        diff_text = self.mgr.diff(chk_id)
        self.assertIn("-DEBUG = False", diff_text)
        self.assertIn("+DEBUG = True", diff_text)
        self.assertIn("+EXTRA = 'yes'", diff_text)

        # 5. Rollback
        rollback_success = self.mgr.rollback(chk_id)
        self.assertTrue(rollback_success)

        # 6. Verify restored content
        with open(target_file, "r") as f:
            restored = f.read()
        self.assertEqual(restored, "DEBUG = False\nPORT = 8080\n")

        # 7. Verify diff is now empty
        clean_diff = self.mgr.diff(chk_id)
        self.assertEqual(clean_diff.strip(), "")

    def test_directory_checkpoint_diff_and_rollback(self):
        # 1. Create directory structure
        target_dir = os.path.join(self.tmpdir, "project")
        os.makedirs(os.path.join(target_dir, "subpkg"), exist_ok=True)
        
        file1 = os.path.join(target_dir, "main.py")
        file2 = os.path.join(target_dir, "subpkg", "helper.py")
        
        with open(file1, "w") as f: f.write("def main(): return 1\n")
        with open(file2, "w") as f: f.write("def help(): pass\n")

        # 2. Create checkpoint
        meta = self.mgr.create(target_dir, tag="pre_refactor")
        self.assertTrue(meta["is_dir"])
        self.assertEqual(meta["file_count"], 2)

        # 3. Modify directory: modify file1, delete file2, add file3
        with open(file1, "w") as f: f.write("def main(): return 999\n")
        os.remove(file2)
        file3 = os.path.join(target_dir, "new_module.py")
        with open(file3, "w") as f: f.write("# New module\n")

        # 4. Check directory diff
        diff_text = self.mgr.diff("pre_refactor")
        self.assertIn("main.py", diff_text)
        self.assertIn("helper.py", diff_text)
        self.assertIn("new_module.py", diff_text)
        self.assertIn("DELETED", diff_text)
        self.assertIn("NEW FILE", diff_text)

        # 5. Rollback via tag
        self.mgr.rollback("pre_refactor")

        # 6. Verify directory state
        self.assertTrue(os.path.exists(file1))
        self.assertTrue(os.path.exists(file2))
        self.assertFalse(os.path.exists(file3))  # Added file should be deleted on rollback

        with open(file1, "r") as f: self.assertEqual(f.read(), "def main(): return 1\n")
        with open(file2, "r") as f: self.assertEqual(f.read(), "def help(): pass\n")

    def test_list_and_clean_checkpoints(self):
        f_target = os.path.join(self.tmpdir, "f.txt")
        with open(f_target, "w") as f: f.write("123")

        c1 = self.mgr.create(f_target, tag="tag1")
        time.sleep(0.02)
        c2 = self.mgr.create(f_target, tag="tag2")
        time.sleep(0.02)
        c3 = self.mgr.create(f_target, tag="tag3")

        chks = self.mgr.list_checkpoints()
        self.assertEqual(len(chks), 3)
        self.assertEqual(chks[0]["id"], c3["id"])  # Newest first

        # Keep latest 1
        cleaned = self.mgr.clean(keep=1)
        self.assertEqual(cleaned, 2)
        self.assertEqual(len(self.mgr.list_checkpoints()), 1)
        self.assertEqual(self.mgr.list_checkpoints()[0]["id"], c3["id"])

        # Purge all
        purged = self.mgr.clean(all_checkpoints=True)
        self.assertEqual(purged, 1)
        self.assertEqual(len(self.mgr.list_checkpoints()), 0)

    def test_cli_execution(self):
        script = os.path.join(CATALYST_DIR, "auto_checkpoint.py")
        f_target = os.path.join(self.tmpdir, "target.txt")
        with open(f_target, "w") as f: f.write("v1")

        # CLI create
        res_create = subprocess.run(
            [sys.executable, script, "--checkpoint-dir", self.chk_dir, "create", f_target, "--tag", "cli_tag", "--json"],
            capture_output=True, text=True
        )
        self.assertEqual(res_create.returncode, 0)
        meta = json.loads(res_create.stdout)
        self.assertEqual(meta["tag"], "cli_tag")

        # Modify
        with open(f_target, "w") as f: f.write("v2_modified")

        # CLI diff
        res_diff = subprocess.run(
            [sys.executable, script, "--checkpoint-dir", self.chk_dir, "diff", "cli_tag"],
            capture_output=True, text=True
        )
        self.assertEqual(res_diff.returncode, 0)
        self.assertIn("-v1", res_diff.stdout)
        self.assertIn("+v2_modified", res_diff.stdout)

        # CLI rollback
        res_roll = subprocess.run(
            [sys.executable, script, "--checkpoint-dir", self.chk_dir, "rollback", "cli_tag"],
            capture_output=True, text=True
        )
        self.assertEqual(res_roll.returncode, 0)
        self.assertIn("[OK]", res_roll.stdout)

        with open(f_target, "r") as f:
            self.assertEqual(f.read(), "v1")

    def test_create_with_git_clean(self):
        repo_dir = os.path.join(self.tmpdir, "git_clean_repo")
        os.makedirs(repo_dir, exist_ok=True)
        subprocess.run(["git", "init"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, capture_output=True, check=True)

        test_file = os.path.join(repo_dir, "app.py")
        with open(test_file, "w") as f:
            f.write("print('clean')\n")

        subprocess.run(["git", "add", "."], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_dir, capture_output=True, check=True)

        meta = self.mgr.create(repo_dir, tag="clean_check", require_clean=True)
        self.assertIn("git_state", meta)
        git_state = meta["git_state"]
        self.assertTrue(git_state["is_git"])
        self.assertFalse(git_state["is_dirty"])
        self.assertTrue(len(git_state["commit"]) > 0)
        self.assertEqual(len(git_state["dirty_files"]), 0)

    def test_create_with_git_dirty_default(self):
        repo_dir = os.path.join(self.tmpdir, "git_dirty_repo")
        os.makedirs(repo_dir, exist_ok=True)
        subprocess.run(["git", "init"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, capture_output=True, check=True)

        test_file = os.path.join(repo_dir, "app.py")
        with open(test_file, "w") as f:
            f.write("print('v1')\n")

        subprocess.run(["git", "add", "."], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_dir, capture_output=True, check=True)

        # Make dirty change
        with open(test_file, "w") as f:
            f.write("print('v2 dirty')\n")

        # Default require_clean=False should succeed
        meta = self.mgr.create(repo_dir, tag="dirty_allowed")
        self.assertTrue(meta["git_state"]["is_git"])
        self.assertTrue(meta["git_state"]["is_dirty"])
        self.assertGreater(len(meta["git_state"]["dirty_files"]), 0)

    def test_create_with_git_dirty_strict(self):
        repo_dir = os.path.join(self.tmpdir, "git_dirty_strict_repo")
        os.makedirs(repo_dir, exist_ok=True)
        subprocess.run(["git", "init"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, capture_output=True, check=True)

        test_file = os.path.join(repo_dir, "app.py")
        with open(test_file, "w") as f:
            f.write("print('v1')\n")

        subprocess.run(["git", "add", "."], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_dir, capture_output=True, check=True)

        # Make dirty change
        with open(test_file, "w") as f:
            f.write("print('v2 dirty')\n")

        # require_clean=True should raise RuntimeError
        with self.assertRaises(RuntimeError) as ctx:
            self.mgr.create(repo_dir, require_clean=True)
        self.assertIn("Uncommitted changes detected", str(ctx.exception))

    def test_create_outside_git(self):
        non_git_dir = os.path.join(self.tmpdir, "non_git_dir")
        os.makedirs(non_git_dir, exist_ok=True)
        test_file = os.path.join(non_git_dir, "simple.txt")
        with open(test_file, "w") as f:
            f.write("hello outside git")

        meta = self.mgr.create(non_git_dir, require_clean=True)
        self.assertFalse(meta["git_state"]["is_git"])
        self.assertFalse(meta["git_state"]["is_dirty"])

    def test_git_status_command(self):
        script = os.path.join(CATALYST_DIR, "auto_checkpoint.py")
        repo_dir = os.path.join(self.tmpdir, "git_status_test_repo")
        os.makedirs(repo_dir, exist_ok=True)
        subprocess.run(["git", "init"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, capture_output=True, check=True)

        test_file = os.path.join(repo_dir, "file.txt")
        with open(test_file, "w") as f:
            f.write("committed\n")

        subprocess.run(["git", "add", "."], cwd=repo_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "Init"], cwd=repo_dir, capture_output=True, check=True)

        # Modify to make dirty
        with open(test_file, "w") as f:
            f.write("modified dirty\n")

        # JSON status
        res_json = subprocess.run(
            [sys.executable, script, "git-status", repo_dir, "--json"],
            capture_output=True, text=True
        )
        self.assertEqual(res_json.returncode, 0)
        state = json.loads(res_json.stdout)
        self.assertTrue(state["is_git"])
        self.assertTrue(state["is_dirty"])

        # Text status
        res_text = subprocess.run(
            [sys.executable, script, "git-status", repo_dir],
            capture_output=True, text=True
        )
        self.assertEqual(res_text.returncode, 0)
        self.assertIn("DIRTY", res_text.stdout)

        # Non git status
        non_git = os.path.join(self.tmpdir, "outside_git")
        os.makedirs(non_git, exist_ok=True)
        res_nongit = subprocess.run(
            [sys.executable, script, "git-status", non_git],
            capture_output=True, text=True
        )
        self.assertEqual(res_nongit.returncode, 0)
        self.assertIn("NOT inside a Git repository", res_nongit.stdout)


if __name__ == "__main__":
    unittest.main()
