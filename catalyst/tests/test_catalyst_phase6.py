#!/usr/bin/env python3
"""
test_catalyst_phase6.py - Unit Tests & Verification for Project Catalyst Phase 6.
Tests:
- agent_memory.py (Groom, Empty KV Purge, Canonical Aliases, Episodic Deduplication, VACUUM)
- agent_notify.py (ntfy.sh, UTF-8/Thai Push, Priority Levels, Telegram/Desktop Fallbacks)
- raylab_sentinel.py (Cluster Heartbeat, State Transition Engine, 30m Debounce, Systemd)
- catalyst_mcp_server.py (catalyst_notify, catalyst_sentinel, catalyst_memory_groom handlers)
"""

import io
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.agent_memory import DEFAULT_CANONICAL_ALIASES, AgentMemory
from catalyst.agent_notify import DEFAULT_NTFY_SERVER, DEFAULT_NTFY_TOPIC, AgentNotifier
try:
    from catalyst.raylab_sentinel import (
        DEFAULT_NODES,
        RayLabSentinel,
        get_systemd_user_paths,
        install_systemd_service,
        uninstall_systemd_service,
    )
    HAS_SENTINEL = True
except ImportError:
    DEFAULT_NODES = {}
    RayLabSentinel = None
    get_systemd_user_paths = None
    install_systemd_service = None
    uninstall_systemd_service = None
    HAS_SENTINEL = False
from catalyst.catalyst_mcp_server import CatalystMCPServer


class TestAgentMemoryGroom(unittest.TestCase):
    """Test suite for AgentMemory groom functionality."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "test_memory.db")
        self.mem = AgentMemory(db_path=self.db_path)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_empty_kv_purge(self):
        """Verify that empty, null, and blank KV pairs are purged."""
        self.mem.set("valid_key", "valid_value")
        self.mem.set("empty_str", "")
        self.mem.set("blank_str", "   ")
        self.mem.set("null_str", "null")
        self.mem.set("empty_list", "[]")
        self.mem.set("empty_dict", "{}")

        # Dry run first
        res_dry = self.mem.groom(dry_run=True)
        self.assertEqual(res_dry["purged_empty_kv"], 5)
        self.assertTrue(res_dry["dry_run"])
        self.assertFalse(res_dry["vacuumed"])
        self.assertIsNotNone(self.mem.get("empty_str"))

        # Actual groom
        res_live = self.mem.groom(dry_run=False)
        self.assertEqual(res_live["purged_empty_kv"], 5)
        self.assertFalse(res_live["dry_run"])
        self.assertTrue(res_live["vacuumed"])

        # Check remaining
        self.assertEqual(self.mem.get("valid_key"), "valid_value")
        self.assertIsNone(self.mem.get("empty_str"))
        self.assertIsNone(self.mem.get("blank_str"))
        self.assertIsNone(self.mem.get("null_str"))
        self.assertIsNone(self.mem.get("empty_list"))
        self.assertIsNone(self.mem.get("empty_dict"))

    def test_canonical_alias_consolidation(self):
        """Verify alias keys are merged into canonical target keys."""
        # 1. Alias where target key does not exist yet
        self.mem.set("active_project", "Project Catalyst")
        self.mem.set("esp32_pinout", {"SDA": 21, "SCL": 22})

        res = self.mem.groom(dry_run=False)
        self.assertEqual(res["consolidated_aliases"], 2)
        self.assertEqual(self.mem.get("current_project"), "Project Catalyst")
        self.assertEqual(self.mem.get("hardware_pinouts"), {"SDA": 21, "SCL": 22})
        self.assertIsNone(self.mem.get("active_project"))
        self.assertIsNone(self.mem.get("esp32_pinout"))

    def test_canonical_alias_newer_wins(self):
        """Verify alias consolidation keeps newer value when target key already exists."""
        self.mem.set("gemini_quota_limit", 100)
        time.sleep(0.01)
        self.mem.set("gemini_daily_limit", 250)  # Newer alias

        self.mem.groom(dry_run=False)
        self.assertEqual(self.mem.get("gemini_quota_limit"), 250)
        self.assertIsNone(self.mem.get("gemini_daily_limit"))

    def test_episodic_deduplication(self):
        """Verify duplicate episodic logs are purged keeping the latest."""
        # Insert duplicate episodes
        self.mem.remember("deploy_step", {"status": "ok"}, namespace="build")
        time.sleep(0.01)
        self.mem.remember("deploy_step", {"status": "ok"}, namespace="build")
        time.sleep(0.01)
        e3 = self.mem.remember("deploy_step", {"status": "ok"}, namespace="build")
        self.mem.remember("unique_step", {"status": "ok"}, namespace="build")

        # Initial recall has 4 records
        episodes_before = self.mem.recall(namespace="build", limit=10)
        self.assertEqual(len(episodes_before), 4)

        # Groom
        res = self.mem.groom(dry_run=False, namespace="build")
        self.assertEqual(res["purged_duplicate_episodes"], 2)

        # After groom: only 2 unique records remain, latest e3 preserved
        episodes_after = self.mem.recall(namespace="build", limit=10)
        self.assertEqual(len(episodes_after), 2)
        ids = [e["id"] for e in episodes_after]
        self.assertIn(e3, ids)


class TestAgentNotifier(unittest.TestCase):
    """Test suite for agent_notify.py."""

    def setUp(self):
        self.notifier = AgentNotifier(topic="test-topic")

    def test_priority_normalization(self):
        self.assertEqual(self.notifier._normalize_priority("min"), 1)
        self.assertEqual(self.notifier._normalize_priority("low"), 2)
        self.assertEqual(self.notifier._normalize_priority("default"), 3)
        self.assertEqual(self.notifier._normalize_priority("high"), 4)
        self.assertEqual(self.notifier._normalize_priority("urgent"), 5)
        self.assertEqual(self.notifier._normalize_priority("max"), 5)
        self.assertEqual(self.notifier._normalize_priority(4), 4)
        self.assertEqual(self.notifier._normalize_priority(99), 5)

    def test_dry_run_dispatch(self):
        res = self.notifier.send(
            message="ระบบทำงานปกติ",
            title="ทดสอบภาษาไทย",
            priority="high",
            tags=["rocket", "satellite"],
            dry_run=True,
        )
        self.assertTrue(res["success"])
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["payload"]["priority"], 4)
        self.assertEqual(res["payload"]["message"], "ระบบทำงานปกติ")
        self.assertEqual(res["payload"]["title"], "ทดสอบภาษาไทย")

    @patch("urllib.request.urlopen")
    def test_send_ntfy_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps({"id": "ntfy123", "event": "message"}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        res = self.notifier.send(
            message="Cluster Node 1 Recovered",
            title="Sentinel Alert",
            priority="default",
            tags=["white_check_mark"],
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["provider"], "ntfy")
        self.assertEqual(res["status_code"], 200)

    @patch("urllib.request.urlopen")
    def test_send_ntfy_fallback_telegram(self, mock_urlopen):
        """When ntfy fails, fallback to Telegram."""
        # 1st call (ntfy) raises error, 2nd call (telegram) succeeds
        mock_tg_resp = MagicMock()
        mock_tg_resp.status = 200
        mock_tg_resp.read.return_value = json.dumps({"ok": True, "result": {}}).encode("utf-8")
        mock_tg_resp.__enter__.return_value = mock_tg_resp

        mock_urlopen.side_effect = [
            urllib.error.URLError("ntfy unreachable"),
            mock_tg_resp,
        ]

        notifier = AgentNotifier(
            topic="test-topic",
            telegram_token="mock_token",
            telegram_chat_id="123456",
        )
        res = notifier.send("Warning message", title="Alert")
        self.assertTrue(res["success"])
        self.assertEqual(res["provider"], "telegram")
        self.assertEqual(res.get("fallback_from"), "ntfy")

    @patch("subprocess.run")
    @patch("shutil.which")
    @patch("urllib.request.urlopen")
    def test_send_fallback_notify_send(self, mock_urlopen, mock_which, mock_subproc):
        """When ntfy & telegram fail, fallback to notify-send."""
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")
        mock_which.return_value = "/usr/bin/notify-send"
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_subproc.return_value = mock_proc

        with patch.dict(os.environ, {"DISPLAY": ":0"}):
            notifier = AgentNotifier(topic="test-topic")
            res = notifier.send("Desktop test alert", title="Local Title")
            self.assertTrue(res["success"])
            self.assertEqual(res["provider"], "desktop_notify_send")

    def test_notifier_test_helper(self):
        res = self.notifier.test(dry_run=True)
        self.assertTrue(res["success"])
        self.assertTrue(res["dry_run"])
        self.assertIn("RayLab", res["payload"]["title"])


@unittest.skipUnless(HAS_SENTINEL, "Optional ops-sentinel pack (raylab_sentinel) not installed")
class TestRayLabSentinel(unittest.TestCase):
    """Test suite for raylab_sentinel.py."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "sentinel_mem.db")
        self.mem = AgentMemory(db_path=self.db_path)
        self.notifier = AgentNotifier(topic="test-topic")
        self.sentinel = RayLabSentinel(
            memory=self.mem,
            notifier=self.notifier,
            debounce_seconds=1800.0,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_probe_local_node(self):
        node_cfg = {"name": "tablet", "type": "local", "primary_ip": "127.0.0.1"}
        res = self.sentinel.probe_node(node_cfg)
        self.assertEqual(res["status"], "ONLINE")
        self.assertEqual(res["channel"], "Localhost")
        self.assertIsNone(res["error"])

    @patch("socket.create_connection")
    def test_probe_tcp_node_primary_success(self, mock_conn):
        mock_sock = MagicMock()
        mock_conn.return_value = mock_sock

        node_cfg = {
            "name": "node-primary",
            "type": "tcp_port",
            "primary_ip": "192.0.2.10",
            "fallback_ip": "198.51.100.10",
            "port": 22,
        }
        res = self.sentinel.probe_node(node_cfg)
        self.assertEqual(res["status"], "ONLINE")
        self.assertEqual(res["channel"], "LAN")
        self.assertEqual(res["active_ip"], "192.0.2.10")

    @patch("socket.create_connection")
    def test_probe_tcp_node_fallback_success(self, mock_conn):
        mock_sock = MagicMock()
        # Primary fails, fallback succeeds
        mock_conn.side_effect = [socket.timeout("LAN timeout"), mock_sock]

        node_cfg = {
            "name": "node-standby",
            "type": "tcp_port",
            "primary_ip": "192.0.2.13",
            "fallback_ip": "198.51.100.13",
            "port": 22,
        }
        res = self.sentinel.probe_node(node_cfg)
        self.assertEqual(res["status"], "ONLINE")
        self.assertEqual(res["channel"], "Tailscale")
        self.assertEqual(res["active_ip"], "198.51.100.13")

    @patch("urllib.request.urlopen")
    def test_probe_http_node_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        node_cfg = {
            "name": "esp32",
            "type": "http",
            "primary_ip": "192.0.2.20",
            "url": "http://192.0.2.20/",
            "port": 80,
        }
        res = self.sentinel.probe_node(node_cfg)
        self.assertEqual(res["status"], "ONLINE")
        self.assertEqual(res["channel"], "HTTP")

    def test_state_transition_and_debounce(self):
        """Test ONLINE -> OFFLINE transition, debounce suppression, and OFFLINE -> ONLINE recovery."""
        test_nodes = {
            "srv": {
                "name": "srv",
                "display_name": "Test Server",
                "type": "tcp_port",
                "primary_ip": "203.0.113.1",
                "port": 22,
            }
        }
        sentinel = RayLabSentinel(
            nodes=test_nodes,
            memory=self.mem,
            notifier=self.notifier,
            debounce_seconds=1800.0,
        )

        # 1. Initial State: srv is ONLINE
        with patch.object(sentinel, "probe_node", return_value={"name": "srv", "display_name": "Test Server", "status": "ONLINE", "channel": "LAN", "latency_ms": 5.0, "timestamp": time.time(), "error": None}):
            res1 = sentinel.scan_and_reconcile(dry_run_notify=True)
            self.assertEqual(res1["online_nodes"], 1)
            self.assertEqual(len(res1["transitions"]), 0)

        # 2. Transition: srv goes OFFLINE (should fire alert)
        with patch.object(sentinel, "probe_node", return_value={"name": "srv", "display_name": "Test Server", "status": "OFFLINE", "channel": None, "latency_ms": None, "timestamp": time.time(), "error": "Connection refused"}):
            res2 = sentinel.scan_and_reconcile(dry_run_notify=True)
            self.assertEqual(res2["offline_nodes"], 1)
            self.assertEqual(len(res2["transitions"]), 1)
            self.assertEqual(res2["transitions"][0]["type"], "OFFLINE")
            self.assertEqual(len(res2["notifications_sent"]), 1)

        # 3. Second scan within debounce window: srv still OFFLINE (should NOT fire alert again)
        with patch.object(sentinel, "probe_node", return_value={"name": "srv", "display_name": "Test Server", "status": "OFFLINE", "channel": None, "latency_ms": None, "timestamp": time.time(), "error": "Connection refused"}):
            res3 = sentinel.scan_and_reconcile(dry_run_notify=True)
            self.assertEqual(len(res3["transitions"]), 0)
            self.assertEqual(len(res3["notifications_sent"]), 0)

        # 4. Transition: srv recovers to ONLINE (should fire recovery alert)
        with patch.object(sentinel, "probe_node", return_value={"name": "srv", "display_name": "Test Server", "status": "ONLINE", "channel": "LAN", "latency_ms": 3.2, "timestamp": time.time(), "error": None}):
            res4 = sentinel.scan_and_reconcile(dry_run_notify=True)
            self.assertEqual(res4["online_nodes"], 1)
            self.assertEqual(len(res4["transitions"]), 1)
            self.assertEqual(res4["transitions"][0]["type"], "ONLINE")
            self.assertEqual(len(res4["notifications_sent"]), 1)

    def test_systemd_paths(self):
        unit_dir, s_path, t_path = get_systemd_user_paths()
        self.assertTrue(s_path.endswith("raylab-sentinel.service"))
        self.assertTrue(t_path.endswith("raylab-sentinel.timer"))


class TestCatalystMCPPhase6(unittest.TestCase):
    """Test suite for Phase 6 tools in CatalystMCPServer."""

    def setUp(self):
        self.server = CatalystMCPServer()

    def test_tools_registered(self):
        self.assertIn("catalyst_notify", self.server.tools)
        self.assertIn("catalyst_sentinel", self.server.tools)
        self.assertIn("catalyst_memory_groom", self.server.tools)

    def test_handle_notify_dry_run(self):
        res = self.server._handle_notify({
            "message": "Phase 6 Build Verified",
            "title": "Catalyst Telemetry",
            "priority": "high",
            "dry_run": True,
            "json": True,
        })
        data = json.loads(res)
        self.assertTrue(data["success"])
        self.assertTrue(data["dry_run"])

    @unittest.skipUnless(HAS_SENTINEL, "Optional ops-sentinel pack (raylab_sentinel) not installed")
    def test_handle_sentinel_status_json(self):
        res = self.server._handle_sentinel({"action": "status", "json": True})
        data = json.loads(res)
        self.assertIn("nodes", data)

    @unittest.skipUnless(HAS_SENTINEL, "Optional ops-sentinel pack (raylab_sentinel) not installed")
    def test_handle_sentinel_markdown(self):
        res = self.server._handle_sentinel({"action": "status", "json": False})
        self.assertIn("RayLab Cluster Sentinel Status", res)
        self.assertIn("Home Server", res)

    def test_handle_memory_groom_dry_run(self):
        res = self.server._handle_memory_groom({"dry_run": True, "json": True})
        data = json.loads(res)
        self.assertTrue(data["dry_run"])
        self.assertIn("purged_empty_kv", data)
        self.assertIn("consolidated_aliases", data)


if __name__ == "__main__":
    unittest.main()
