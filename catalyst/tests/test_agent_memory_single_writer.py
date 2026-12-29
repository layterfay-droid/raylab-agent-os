#!/usr/bin/env python3
"""Comprehensive unit tests for AgentMemory Per-Node Local Store & On-Demand Sync."""

import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agent_memory as am
from agent_memory import AgentMemory, resolve_local_node_id


class TestAgentMemoryPerNodeStore(unittest.TestCase):
    """Test suite for 100% local SQLite storage, host tagging, and on-demand sync."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="agent_mem_test_")
        self.db_path = os.path.join(self.tmp_dir, "test_local_memory.db")
        self.mem = AgentMemory(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @patch("socket.gethostname")
    def test_resolve_local_node_id(self, mock_hostname):
        """Verify hostname mapping across configured cluster nodes."""
        mock_hostname.return_value = "node-primary"
        self.assertEqual(resolve_local_node_id(), "node-primary")

        mock_hostname.return_value = "node-primary.local"
        self.assertEqual(resolve_local_node_id(), "node-primary")

        mock_hostname.return_value = "node-mobile"
        self.assertEqual(resolve_local_node_id(), "node-mobile")

        mock_hostname.return_value = "node-mobile.local"
        self.assertEqual(resolve_local_node_id(), "node-mobile")

        mock_hostname.return_value = "node-edge"
        self.assertEqual(resolve_local_node_id(), "node-edge")

        mock_hostname.return_value = "node-edge.local"
        self.assertEqual(resolve_local_node_id(), "node-edge")

        mock_hostname.return_value = "node-standby"
        self.assertEqual(resolve_local_node_id(), "node-standby")

        mock_hostname.return_value = "node-standby.local"
        self.assertEqual(resolve_local_node_id(), "node-standby")

        mock_hostname.return_value = "custom-node-99"
        self.assertEqual(resolve_local_node_id(), "custom-node-99")

    @patch("socket.gethostname")
    def test_default_local_sqlite_mode(self, mock_hostname):
        """Verify AgentMemory defaults to 100% local SQLite mode without network redirect."""
        mock_hostname.return_value = "node-mobile"
        mem_mobile = AgentMemory(db_path=os.path.join(self.tmp_dir, "mobile_mem.db"))
        self.assertIsNone(mem_mobile.remote_host)
        self.assertIsNone(mem_mobile._backend)
        self.assertTrue(os.path.exists(mem_mobile.db_path))

        # Explicit force remote via env
        with patch.dict(os.environ, {"CATALYST_FORCE_REMOTE": "1", "CATALYST_MEMORY_REMOTE": "test-server"}):
            mem_remote = AgentMemory(remote_host=None)
            self.assertEqual(mem_remote.remote_host, "test-server")
            self.assertIsNotNone(mem_remote._backend)

    def test_host_tagging_in_remember(self):
        """Verify automatic [Host: <node_id>] prefixing on event and details tagging."""
        node_id = self.mem.local_node_id
        raw_host = socket.gethostname()

        # 1. Plain event string without host tag
        eid1 = self.mem.remember("Completed kernel patch", details="Applied dirtycow patch", namespace="tasks")
        self.assertGreater(eid1, 0)
        eps = self.mem.recall(namespace="tasks", limit=1)
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0]["event"], f"[Host: {node_id}] Completed kernel patch")
        self.assertIn(f"source_host={node_id}/{raw_host}", eps[0]["details"])

        # 2. Already tagged event should not be double-prefixed
        eid2 = self.mem.remember("[Host: tablet] Calibrated touchscreen", details={"action": "reboot"}, namespace="tasks")
        eps2 = self.mem.recall(namespace="tasks", limit=1)
        self.assertEqual(eps2[0]["event"], "[Host: tablet] Calibrated touchscreen")
        det = eps2[0]["details"]
        self.assertEqual(det["source_host"], node_id)
        self.assertEqual(det["raw_host"], raw_host)

        # 3. None details gets source_host string
        self.mem.remember("Logged in", details=None, namespace="auth")
        eps3 = self.mem.recall(namespace="auth", limit=1)
        self.assertEqual(eps3[0]["details"], f"source_host={node_id} ({raw_host})")

    def test_export_all_payload(self):
        """Verify export_all_payload exports all KV and episodic records."""
        self.mem.set("ip", "192.0.2.100", namespace="network")
        self.mem.set("baud", 115200, namespace="hardware")
        self.mem.remember("Flashed firmware", details="v1.0.0", namespace="firmware")

        payload = self.mem.export_all_payload()
        self.assertEqual(payload["node_id"], self.mem.local_node_id)
        self.assertEqual(payload["hostname"], socket.gethostname())
        self.assertIn("exported_at", payload)
        self.assertEqual(len(payload["kv"]), 2)
        self.assertEqual(len(payload["episodes"]), 1)

        kv_map = {r["key"]: r["value"] for r in payload["kv"]}
        self.assertEqual(kv_map["ip"], "192.0.2.100")
        self.assertEqual(kv_map["baud"], "115200")

    def test_merge_payload_kv_and_episodes(self):
        """Verify on-demand merge logic for KV (timestamp priority) and episodes (dedup)."""
        now = time.time()
        # Seed local DB
        self.mem.set("theme", "dark", namespace="user_prefs")
        self.mem.set("wifi_ssid", "HomeWiFi", namespace="network")
        self.mem.remember("Initial boot", details="ok", namespace="system")
        existing_ep = self.mem.recall(namespace="system", limit=1)[0]

        # Remote payload with newer theme, older wifi_ssid, and a new key
        remote_payload = {
            "node_id": "node-mobile",
            "hostname": "node-mobile-01",
            "exported_at": now,
            "kv": [
                {
                    "namespace": "user_prefs",
                    "key": "theme",
                    "value": "amoled_black",
                    "value_type": "string",
                    "created_at": now + 10,
                    "updated_at": now + 10,  # Newer -> should overwrite
                },
                {
                    "namespace": "network",
                    "key": "wifi_ssid",
                    "value": "OldWiFi",
                    "value_type": "string",
                    "created_at": now - 100,
                    "updated_at": now - 100,  # Older -> should skip
                },
                {
                    "namespace": "hardware",
                    "key": "screen_brightness",
                    "value": "80",
                    "value_type": "int",
                    "created_at": now,
                    "updated_at": now,  # New -> should insert
                }
            ],
            "episodes": [
                {
                    "namespace": "system",
                    "event": existing_ep["event"],  # Duplicate record -> should skip
                    "details": existing_ep["details"],
                    "created_at": existing_ep["created_at"],
                },
                {
                    "namespace": "hardware",
                    "event": "Attached USB GPS receiver",  # Untagged -> should tag with [Host: tablet]
                    "details": "Port /dev/ttyUSB0",
                    "created_at": now + 5,
                }
            ]
        }

        stats = self.mem.merge_payload(remote_payload, source_label="node-mobile")
        self.assertEqual(stats["source"], "node-mobile")
        self.assertEqual(stats["kv_inserted"], 1)  # screen_brightness
        self.assertEqual(stats["kv_updated"], 1)   # theme
        self.assertEqual(stats["kv_skipped"], 1)   # wifi_ssid
        self.assertEqual(stats["episodes_inserted"], 1)  # Attached USB GPS receiver
        self.assertEqual(stats["episodes_skipped"], 1)   # Initial boot

        # Verify values in local DB
        self.assertEqual(self.mem.get("theme", namespace="user_prefs"), "amoled_black")
        self.assertEqual(self.mem.get("wifi_ssid", namespace="network"), "HomeWiFi")
        self.assertEqual(self.mem.get("screen_brightness", namespace="hardware"), 80)

        eps = self.mem.recall(namespace="hardware", limit=5)
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0]["event"], "[Host: node-mobile] Attached USB GPS receiver")

    def test_pull_and_push_local_test(self):
        """Verify pull_from_remote and push_to_remote in local/direct mock mode."""
        self.mem.set("test_sync", "active", namespace="system")
        pull_res = self.mem.pull_from_remote("local_test")
        self.assertTrue(pull_res["success"])
        self.assertEqual(pull_res["remote_host"], "local_test")

        push_res = self.mem.push_to_remote("local_test")
        self.assertTrue(push_res["success"])
        self.assertEqual(push_res["remote_host"], "local_test")

    def test_tri_store_merge_in_memory_optimization(self):
        """Verify merge_core_db works atomically and respects master priority."""
        manual_p = os.path.join(self.tmp_dir, "mem_manual.db")
        auto_p = os.path.join(self.tmp_dir, "mem_auto.db")
        core_p = os.path.join(self.tmp_dir, "mem_core.db")

        m = AgentMemory(db_path=manual_p)
        a = AgentMemory(db_path=auto_p)

        m.set("theme", "dracula", namespace="ui")
        a.set("theme", "light", namespace="ui")  # Should be protected by manual
        a.set("screen_saver", "matrix", namespace="ui")  # Should be added

        m.remember("Manual boot step", details="step 1", namespace="system")
        a.remember("Manual boot step", details="step 1", namespace="system")  # Duplicate
        a.remember("Auto discovery step", details="step 2", namespace="system")

        stats = AgentMemory.merge_core_db(manual_db_path=manual_p, auto_db_path=auto_p, core_db_path=core_p)
        self.assertEqual(stats["manual_kv_synced"], 1)
        self.assertEqual(stats["auto_kv_added"], 1)
        self.assertEqual(stats["manual_kv_protected"], 1)
        self.assertEqual(stats["episodes_added"], 2)

        core = AgentMemory(db_path=core_p)
        self.assertEqual(core.get("theme", namespace="ui"), "dracula")
        self.assertEqual(core.get("screen_saver", namespace="ui"), "matrix")

    def test_tri_store_anti_ghost_resurrection(self):
        """Verify delete on Core DB mirrors to Manual and Auto stores preventing ghost resurrection."""
        manual_p = os.path.join(self.tmp_dir, "memory_manual.db")
        auto_p = os.path.join(self.tmp_dir, "memory_auto.db")
        core_p = os.path.join(self.tmp_dir, "memory.db")

        m = AgentMemory(db_path=manual_p)
        a = AgentMemory(db_path=auto_p)
        c = AgentMemory(db_path=core_p)

        # Mark core as default core and point paths
        c._is_default_core = True
        with patch("agent_memory.DEFAULT_MANUAL_DB_PATH", manual_p), \
             patch("agent_memory.DEFAULT_AUTO_DB_PATH", auto_p):
            # Seed key in all three databases
            m.set("ghost_key", "manual_val", namespace="system")
            a.set("ghost_key", "auto_val", namespace="system")
            c.set("ghost_key", "core_val", namespace="system")

            # Delete on core
            self.assertTrue(c.delete("ghost_key", namespace="system"))

            # Key must be dead in all 3 stores
            self.assertIsNone(c.get("ghost_key", namespace="system"))
            self.assertIsNone(m.get("ghost_key", namespace="system"))
            self.assertIsNone(a.get("ghost_key", namespace="system"))

            # Run merge: key must NOT resurrect
            AgentMemory.merge_core_db(manual_db_path=manual_p, auto_db_path=auto_p, core_db_path=core_p)
            self.assertIsNone(c.get("ghost_key", namespace="system"))

    def test_groom_pruning_and_chunked_dedup(self):
        """Verify groom() caps total episodes at max_episodes and chunks deletions."""
        # Insert 600 duplicate episodes to verify > 500 chunking
        with self.mem._get_connection(write=True) as conn:
            for i in range(600):
                conn.execute(
                    "INSERT INTO memory_episodes (namespace, event, details, created_at) VALUES ('test', 'duplicate event', 'details', ?)",
                    (1000.0 + i,)
                )
            conn.commit()

        res = self.mem.groom(max_episodes=50)
        self.assertEqual(res["purged_duplicate_episodes"], 599)  # 599 duplicates purged, 1 kept
        self.assertTrue(res["vacuumed"])

        # Insert 100 unique episodes
        with self.mem._get_connection(write=True) as conn:
            for i in range(100):
                conn.execute(
                    "INSERT INTO memory_episodes (namespace, event, details, created_at) VALUES ('test', ?, 'details', ?)",
                    (f"unique event {i}", 2000.0 + i)
                )
            conn.commit()

        # Groom with max_episodes=30 -> should prune oldest
        res2 = self.mem.groom(max_episodes=30)
        self.assertGreater(res2["pruned_old_episodes"], 0)
        eps = self.mem.recall(namespace="test", limit=100)
        self.assertLessEqual(len(eps), 30)

    def test_replay_outbox_timestamp_preservation(self):
        """Verify replay_outbox preserves original offline timestamps."""
        outbox_p = os.path.join(self.tmp_dir, "test_outbox.jsonl")
        offline_ts = 1600000000.5

        with open(outbox_p, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "action": "set",
                "key": "offline_status",
                "value": "ok",
                "namespace": "network",
                "timestamp": offline_ts,
            }) + "\n")

        with patch("agent_memory.DEFAULT_OUTBOX_PATH", outbox_p):
            rep = self.mem.replay_outbox()
            self.assertTrue(rep["success"])
            self.assertEqual(rep["replayed"], 1)

            entry = self.mem.get_meta("offline_status", namespace="network")
            self.assertIsNotNone(entry)
            self.assertEqual(entry["value"], "ok")
            self.assertEqual(entry["updated_at"], offline_ts)


if __name__ == "__main__":
    unittest.main()
