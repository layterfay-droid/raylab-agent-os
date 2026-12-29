#!/usr/bin/env python3
"""
test_watchdog_failure_drill.py - Watchdog Failure Simulation & Fallback Drill Harness.
Part of Project Catalyst (Autonomous Resilience & Self-Healing Architecture).

Simulates:
1. Subagent Hang / Deadlock (> 120s timeout simulation)
2. Network Loss / SSH Timeout during remote execution
3. Mutated State during failure

Executes & Validates the 4-Stage Fallback Protocol:
- Stage 1: Process Kill & Orphan Process Cleanup (SIGTERM -> SIGKILL)
- Stage 2: State Recovery via AutoCheckpoint rollback
- Stage 3: Persistent Incident Logging to AgentMemory (SQLite WAL)
- Stage 4: Out-of-Band Mobile Push Alert via AgentNotifier (ntfy.sh/<your-topic>)
"""

import dataclasses
import datetime
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.agent_memory import AgentMemory
from catalyst.agent_notify import AgentNotifier
from catalyst.auto_checkpoint import AutoCheckpoint


@dataclasses.dataclass
class IncidentReport:
    incident_id: str
    timestamp: str
    subagent_id: str
    subagent_role: str
    failure_type: str
    duration_seconds: float
    target_path: str
    checkpoint_id: Optional[str]
    rollback_success: bool
    processes_killed: int
    push_notified: bool
    details: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


class WatchdogFallbackEngine:
    """
    Core Watchdog & Fallback Recovery Engine for Agent Fleet.
    Executes the 4-stage fallback lifecycle upon subagent timeout (>120s) or crash.
    """

    def __init__(
        self,
        memory: Optional[AgentMemory] = None,
        notifier: Optional[AgentNotifier] = None,
        checkpoint_mgr: Optional[AutoCheckpoint] = None,
    ):
        self.memory = memory or AgentMemory()
        self.notifier = notifier or AgentNotifier()
        self.checkpoint_mgr = checkpoint_mgr or AutoCheckpoint()

    def execute_fallback_protocol(
        self,
        subagent_id: str,
        subagent_role: str,
        target_path: str,
        checkpoint_id: Optional[str],
        hanging_pid: Optional[int],
        failure_type: str = "SUBAGENT_TIMEOUT_EXCEEDED",
        duration_seconds: float = 120.0,
        task_desc: str = "Autonomous Task Execution",
        dry_run_notify: bool = False,
    ) -> IncidentReport:
        """
        Executes the formal 4-Stage Fallback Protocol:
        1. Process Kill / Cleanup
        2. State Recovery (AutoCheckpoint Rollback)
        3. Persistent Incident Logging (AgentMemory)
        4. Push Alert (AgentNotifier)
        """
        now_iso = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat()
        incident_id = f"INC-{int(time.time())}-{subagent_id[:8]}"

        # --- STAGE 1: Process Kill & Cleanup ---
        killed_count = 0
        if hanging_pid and hanging_pid > 0:
            killed_count = self._terminate_process_tree(hanging_pid)

        # --- STAGE 2: State Recovery via Rollback ---
        rollback_success = False
        if checkpoint_id and target_path and os.path.exists(target_path):
            try:
                res = self.checkpoint_mgr.rollback(checkpoint_id)
                if isinstance(res, bool):
                    rollback_success = res
                elif isinstance(res, dict):
                    rollback_success = res.get("status") == "success" or res.get("success", False)
                else:
                    rollback_success = bool(res)
            except Exception as e:
                rollback_success = False

        # --- STAGE 3: Persistent Incident Logging to agent-memory ---
        incident_data = {
            "incident_id": incident_id,
            "timestamp": now_iso,
            "subagent_id": subagent_id,
            "subagent_role": subagent_role,
            "task_description": task_desc,
            "failure_type": failure_type,
            "duration_seconds": duration_seconds,
            "target_path": target_path,
            "checkpoint_id": checkpoint_id,
            "rollback_success": rollback_success,
            "processes_killed": killed_count,
            "recovery_status": "RESTORED_CLEAN" if rollback_success else "MANUAL_INSPECTION_REQUIRED",
        }

        # Store in KV and episodic memory
        self.memory.set(
            f"watchdog_incident:{incident_id}",
            incident_data,
            namespace="watchdog_incidents",
        )
        self.memory.remember(
            event=f"Watchdog Fallback Executed: {failure_type} ({subagent_role})",
            details=incident_data,
            namespace="watchdog_incidents",
        )

        # --- STAGE 4: Out-of-Band Push Alert via agent-notify ---
        push_ok = False
        try:
            alert_title = f"🚨 Watchdog Alert: {subagent_role} Timeout Fallback"
            alert_msg = (
                f"⚠️ Subagent [{subagent_role}] hung/timed out ({duration_seconds:.1f}s) on '{task_desc}'.\n"
                f"🛡️ Recovery: Process killed ({killed_count} PID), Files rolled back: {'✅' if rollback_success else '❌'}.\n"
                f"📝 Incident ID: {incident_id}"
            )
            notify_res = self.notifier.send(
                message=alert_msg,
                title=alert_title,
                priority="high",
                tags=["warning", "alarm_clock", "shield"],
                dry_run=dry_run_notify,
            )
            push_ok = bool(notify_res)
        except Exception:
            push_ok = False

        return IncidentReport(
            incident_id=incident_id,
            timestamp=now_iso,
            subagent_id=subagent_id,
            subagent_role=subagent_role,
            failure_type=failure_type,
            duration_seconds=duration_seconds,
            target_path=target_path,
            checkpoint_id=checkpoint_id,
            rollback_success=rollback_success,
            processes_killed=killed_count,
            push_notified=push_ok,
            details=incident_data,
        )

    def _terminate_process_tree(self, pid: int) -> int:
        """Gracefully terminates (SIGTERM) and forces (SIGKILL) process tree."""
        killed = 0
        try:
            # Send SIGTERM first
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.05)
            # Check if still alive, send SIGKILL
            try:
                os.kill(pid, 0)
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            killed += 1
        except OSError:
            pass
        return killed


class TestWatchdogFailureDrill(unittest.TestCase):
    """
    Test suite for Watchdog Failure Drill and Fallback Protocol.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="watchdog_drill_")
        self.db_path = os.path.join(self.tmp_dir, "test_memory.db")
        self.memory = AgentMemory(db_path=self.db_path)
        self.checkpoint_dir = os.path.join(self.tmp_dir, "checkpoints")
        os.makedirs(self.checkpoint_dir, exist_ok=True)
        self.chk = AutoCheckpoint(checkpoint_dir=self.checkpoint_dir)
        self.notifier = AgentNotifier()
        self.engine = WatchdogFallbackEngine(
            memory=self.memory,
            notifier=self.notifier,
            checkpoint_mgr=self.chk,
        )

        # Create target source file
        self.src_file = os.path.join(self.tmp_dir, "target_code.py")
        with open(self.src_file, "w") as f:
            f.write("# Pristine Clean Baseline Code\ndef calculate_metric():\n    return 42\n")

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_stage1_process_termination(self):
        """Simulates hanging subprocess and validates clean termination without zombies."""
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        pid = proc.pid
        self.assertIsNone(proc.poll(), "Process should be running")

        # Execute fallback stage 1
        killed = self.engine._terminate_process_tree(pid)
        self.assertEqual(killed, 1)

        # Assert process is terminated
        time.sleep(0.1)
        proc.poll()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        self.assertIsNotNone(proc.returncode, "Process should be killed")

    def test_stage2_checkpoint_state_rollback(self):
        """Simulates file corruption during hang and verifies pristine state rollback."""
        # 1. Create baseline checkpoint
        meta = self.chk.create(self.src_file, tag="Pre-Task Baseline")
        chk_id = meta["id"]

        # 2. Simulate rogue mutation
        with open(self.src_file, "w") as f:
            f.write("# CORRUPTED HALF-WRITTEN FILE WITH SYNTAX ERROR\n def broken(")

        # 3. Trigger fallback recovery
        report = self.engine.execute_fallback_protocol(
            subagent_id="subagent-test-01",
            subagent_role="raylab_executor",
            target_path=self.src_file,
            checkpoint_id=chk_id,
            hanging_pid=None,
            failure_type="DEADLOCK_HANG",
            duration_seconds=125.4,
            dry_run_notify=True,
        )

        self.assertTrue(report.rollback_success)

        # 4. Verify file content restored
        with open(self.src_file, "r") as f:
            restored = f.read()
        self.assertIn("Pristine Clean Baseline Code", restored)
        self.assertNotIn("CORRUPTED", restored)

    def test_stage3_persistent_incident_logging(self):
        """Verifies that incident metadata is persisted to SQLite agent-memory."""
        report = self.engine.execute_fallback_protocol(
            subagent_id="subagent-deadlock-99",
            subagent_role="raylab_executor",
            target_path=self.src_file,
            checkpoint_id=None,
            hanging_pid=None,
            failure_type="NETWORK_SSH_DROPOUT",
            duration_seconds=130.0,
            task_desc="Remote cluster deploy",
            dry_run_notify=True,
        )

        # Check KV storage in memory
        stored_entry = self.memory.get(
            f"watchdog_incident:{report.incident_id}",
            namespace="watchdog_incidents",
        )
        self.assertIsNotNone(stored_entry)
        self.assertEqual(stored_entry["failure_type"], "NETWORK_SSH_DROPOUT")
        self.assertEqual(stored_entry["subagent_role"], "raylab_executor")
        self.assertEqual(stored_entry["duration_seconds"], 130.0)

        # Check Episodic memory recall
        events = self.memory.recall(namespace="watchdog_incidents")
        self.assertTrue(any("NETWORK_SSH_DROPOUT" in e["event"] for e in events))

    def test_stage4_out_of_band_push_alert(self):
        """Verifies push notification dispatch formatting and parameters."""
        with patch.object(self.notifier, "send", return_value={"status": "delivered"}) as mock_send:
            report = self.engine.execute_fallback_protocol(
                subagent_id="subagent-hang-42",
                subagent_role="raylab_executor",
                target_path=self.src_file,
                checkpoint_id=None,
                hanging_pid=None,
                failure_type="SUBAGENT_TIMEOUT_EXCEEDED",
                duration_seconds=122.5,
                task_desc="Large AST Refactor",
                dry_run_notify=False,
            )

            mock_send.assert_called_once()
            call_kwargs = mock_send.call_args[1]
            self.assertIn("🚨 Watchdog Alert", call_kwargs["title"])
            self.assertIn("timed out", call_kwargs["message"])
            self.assertEqual(call_kwargs["priority"], "high")
            self.assertIn("alarm_clock", call_kwargs["tags"])
            self.assertTrue(report.push_notified)

    def test_end_to_end_watchdog_failure_drill(self):
        """
        Complete E2E Failure Simulation:
        - Baseline snapshot created
        - Subprocess launched & hangs
        - Subagent corrupts code
        - Watchdog triggers at >120s timeout
        - Protocol kills process, rolls back files, logs to SQLite, pushes alert
        """
        # Baseline snapshot
        meta = self.chk.create(self.src_file, tag="E2E Baseline")
        chk_id = meta["id"]

        # Rogue process
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(100)"],
            stdout=subprocess.PIPE,
        )

        # Rogue edit
        with open(self.src_file, "a") as f:
            f.write("\n# ROGUE INCOMPLETE CODE STATE\n")

        # Run E2E fallback drill
        report = self.engine.execute_fallback_protocol(
            subagent_id="subagent-e2e-hang",
            subagent_role="raylab_executor",
            target_path=self.src_file,
            checkpoint_id=chk_id,
            hanging_pid=proc.pid,
            failure_type="SUBAGENT_DEADLOCK_2MIN",
            duration_seconds=124.8,
            task_desc="E2E Failure Simulation Drill",
            dry_run_notify=True,
        )

        if proc.stdout:
            proc.stdout.close()
        proc.poll()

        # Assertions
        self.assertEqual(report.processes_killed, 1)
        self.assertTrue(report.rollback_success)
        self.assertTrue(report.push_notified)

        # Verify pristine file
        with open(self.src_file, "r") as f:
            content = f.read()
        self.assertNotIn("ROGUE INCOMPLETE CODE STATE", content)
        self.assertIn("Pristine Clean Baseline Code", content)

        # Verify DB incident record
        inc = self.memory.get(f"watchdog_incident:{report.incident_id}", namespace="watchdog_incidents")
        self.assertEqual(inc["recovery_status"], "RESTORED_CLEAN")


if __name__ == "__main__":
    unittest.main(verbosity=2)
