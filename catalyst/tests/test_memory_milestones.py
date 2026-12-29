#!/usr/bin/env python3
"""
test_memory_milestones.py - Unit tests for RayLab Memory Milestones Architecture.
Tests:
1. Milestone creation with mandatory 📌 prefix.
2. Session idempotency (in-place update for identical session_id).
3. Recall default without namespace returning all namespaces with tags.
4. Grooming protection: milestones are preserved (immortal) even when episodes exceed max_episodes.
"""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
import sys

# Add catalyst root to sys.path
CATALYST_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CATALYST_DIR not in sys.path:
    sys.path.insert(0, CATALYST_DIR)

from agent_memory import AgentMemory


class TestMemoryMilestones(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="raylab_milestone_test_")
        self.db_path = os.path.join(self.test_dir, "test_memory.db")
        self.mem = AgentMemory(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_remember_milestone_creation(self):
        """Test that a milestone is created with 📌 prefix and namespace='milestones'."""
        eid = self.mem.remember_milestone(
            "Launched Outside-In Uptime Sentinel daemon on GCP",
            details="GCP deployment",
            session_id="sess_12345678"
        )
        self.assertGreater(eid, 0)

        events = self.mem.recall(namespace="milestones", limit=10)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["namespace"], "milestones")
        self.assertIn("📌", events[0]["event"])
        self.assertIn("Launched Outside-In Uptime Sentinel", events[0]["event"])

    def test_milestone_session_idempotency(self):
        """Test that updating a milestone with the same session_id updates in-place without duplicate rows."""
        eid1 = self.mem.remember_milestone(
            "Drafted initial architecture plan",
            details="Draft",
            session_id="session_abc12345"
        )
        events1 = self.mem.recall(namespace="milestones", limit=10)
        self.assertEqual(len(events1), 1)
        self.assertIn("Drafted initial architecture plan", events1[0]["event"])

        # Second update with same session ID
        eid2 = self.mem.remember_milestone(
            "Completed and verified architecture plan with 100% tests",
            details="Final",
            session_id="session_abc12345"
        )
        self.assertEqual(eid1, eid2)

        events2 = self.mem.recall(namespace="milestones", limit=10)
        self.assertEqual(len(events2), 1)
        self.assertIn("Completed and verified architecture plan", events2[0]["event"])

    def test_recall_default_across_all_namespaces(self):
        """Test that recall(namespace=None) returns events across all namespaces."""
        self.mem.remember("Task 1 completed", namespace="tasks")
        self.mem.remember("System service restarted", namespace="system")
        self.mem.remember_milestone("RayLab Cluster joined", session_id="sess_cluster")

        all_events = self.mem.recall(namespace=None, limit=10)
        self.assertEqual(len(all_events), 3)
        namespaces = {e["namespace"] for e in all_events}
        self.assertIn("tasks", namespaces)
        self.assertIn("system", namespaces)
        self.assertIn("milestones", namespaces)

    def test_groom_protects_milestones_from_pruning(self):
        """Test that grooming prunes old micro-events but keeps milestones intact."""
        # Add 1 milestone
        self.mem.remember_milestone("Critical Milestone that must survive", session_id="sess_keeper")

        # Add 10 micro-events in 'system'
        for i in range(10):
            self.mem.remember(f"Micro event {i}", namespace="system")

        # Groom with max_episodes=5
        # Total non-milestones is 10, excess is 5.
        res = self.mem.groom(dry_run=False, max_episodes=5)
        self.assertEqual(res["pruned_old_episodes"], 5)

        # Milestone must STILL exist!
        ms_events = self.mem.recall(namespace="milestones", limit=10)
        self.assertEqual(len(ms_events), 1)
        self.assertIn("Critical Milestone that must survive", ms_events[0]["event"])

        # System events should now be exactly 5
        sys_events = self.mem.recall(namespace="system", limit=20)
        self.assertEqual(len(sys_events), 5)

    def test_day_scoped_milestone_key_isolation_and_boundary_matching(self):
        """Day-scoped keys (<id>_YYYYMMDD) stay isolated from plain <id> and from other days in both directions."""
        eid_base = self.mem.remember_milestone(
            "Day 1 base milestone",
            details="Session 876c6e8b | Category: achievement",
            session_id="876c6e8b-1111-2222-3333-444444444444",
        )
        eid_day2 = self.mem.remember_milestone(
            "Day 2 incremental milestone",
            details="Session 876c6e8b | Category: architecture",
            session_id="876c6e8b_20261222",
        )
        eid_day2_upd = self.mem.remember_milestone(
            "Day 2 incremental milestone (updated)",
            details="Session 876c6e8b | Category: architecture",
            session_id="876c6e8b_20261222",
        )
        eid_day3 = self.mem.remember_milestone(
            "Day 3 incremental milestone",
            details="Session 876c6e8b | Category: policy",
            session_id="876c6e8b_20261223",
        )
        # Updating Day 1 plain key MUST NOT match or overwrite Day 2/Day 3 JSON rows
        eid_base_upd = self.mem.remember_milestone(
            "Day 1 base milestone (updated)",
            details="Session 876c6e8b | Category: achievement",
            session_id="876c6e8b-1111-2222-3333-444444444444",
        )

        self.assertEqual(eid_base, eid_base_upd)
        self.assertEqual(eid_day2, eid_day2_upd)
        self.assertEqual(len({eid_base, eid_day2, eid_day3}), 3)

        events = self.mem.recall(namespace="milestones", limit=10)
        self.assertEqual(len(events), 3)
        texts = [e["event"] for e in events]
        self.assertTrue(any("Day 1 base milestone (updated)" in t for t in texts))
        self.assertTrue(any("Day 2 incremental milestone (updated)" in t for t in texts))
        self.assertTrue(any("Day 3 incremental milestone" in t for t in texts))

    def test_remote_backend_preserves_day_scoped_milestone_session_id(self):
        """RemoteMemoryBackend.remember_milestone uses _normalize_milestone_session_id."""
        from agent_memory import RemoteMemoryBackend

        backend = RemoteMemoryBackend.__new__(RemoteMemoryBackend)
        captured = []
        backend.remember = lambda ev, details=None, namespace="default": (captured.append((ev, details, namespace)) or 1)

        backend.remember_milestone("Remote day 2", details={"notes": "ok"}, session_id="876c6e8b_20261222")
        backend.remember_milestone("Remote plain", details="note", session_id="876c6e8b-aaaa-bbbb")

        self.assertEqual(captured[0][1]["session_id"], "876c6e8b_20261222")
        self.assertIn("Session: 876c6e8b", captured[1][1])


if __name__ == "__main__":
    unittest.main()
