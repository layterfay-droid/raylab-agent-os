#!/usr/bin/env python3
"""
test_catalyst_phase5.py - Comprehensive Unit Tests & Empirical Verification for Project Catalyst Phase 5.
Tests:
- node_exec.py (Fast Multi-Node SSH Remote Command Runner)
- mcu_pulse.py (Hardware Serial & Microcontroller Diagnostics)
- service_pulse.py (Systemd Services & Port Listener Dashboard)
- catalyst_mcp_server.py (Phase 5 MCP Tool Handlers)
"""

import json
import os
import signal
import sys
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.node_exec import (
    DEFAULT_NODES,
    NODE_ALIASES,
    NodeExecutor,
    check_tcp_port,
    format_execution_markdown,
    format_list_nodes_markdown,
    format_multi_execution_markdown,
    normalize_node_name,
)
try:
    from catalyst.mcu_pulse import (
        KNOWN_VID_PID,
        MCUPulse,
        check_port_lock_state,
        find_usb_sysfs_info,
        format_scan_markdown as format_mcu_markdown,
        get_user_dialout_status,
    )
    HAS_MCU_PULSE = True
except ImportError:
    KNOWN_VID_PID = {}
    MCUPulse = None
    check_port_lock_state = None
    find_usb_sysfs_info = None
    format_mcu_markdown = None
    get_user_dialout_status = None
    HAS_MCU_PULSE = False
from catalyst.service_pulse import (
    DEFAULT_SERVICES,
    KNOWN_PORT_ROLES,
    ServicePulse,
    format_free_port_markdown,
    format_scan_markdown as format_service_markdown,
    parse_ss_line,
    run_systemctl_show,
)
from catalyst.catalyst_mcp_server import CatalystMCPServer


class TestNodeExecutor(unittest.TestCase):
    """Test suite for node_exec.py."""

    def setUp(self):
        self.patcher = patch("catalyst.cluster_config.resolve_local_node_id", return_value="node-mobile")
        self.patcher.start()
        from catalyst.node_exec import get_default_nodes
        self.executor = NodeExecutor(nodes=get_default_nodes())

    def tearDown(self):
        self.patcher.stop()

    def test_normalize_node_name(self):
        with patch.dict("catalyst.node_exec.NODE_ALIASES", {"local": "node-mobile", "localhost": "node-mobile"}):
            self.assertEqual(normalize_node_name("local"), "node-mobile")
            self.assertEqual(normalize_node_name("localhost"), "node-mobile")
        self.assertEqual(normalize_node_name("primary"), "node-primary")
        self.assertEqual(normalize_node_name("standby"), "node-standby")
        self.assertEqual(normalize_node_name("node-standby"), "node-standby")
        self.assertEqual(normalize_node_name("unknown_node"), "unknown_node")

    def test_resolve_tablet_local(self):
        res = self.executor.resolve_best_connection("node-mobile")
        self.assertTrue(res["reachable"])
        self.assertEqual(res["ip"], "127.0.0.1")
        self.assertEqual(res["mode"], "local")
        self.assertEqual(res["latency_ms"], 0.0)

    def test_resolve_remote_lan_success(self):
        with patch("catalyst.node_exec.check_tcp_port", return_value=(True, 25.5)):
            res = self.executor.resolve_best_connection("node-primary")
            self.assertTrue(res["reachable"])
            self.assertEqual(res["ip"], "192.0.2.10")
            self.assertEqual(res["mode"], "lan")
            self.assertEqual(res["latency_ms"], 25.5)

    def test_resolve_remote_tailscale_fallback(self):
        def mock_check(ip, port=22, timeout=1.0):
            if ip == "192.0.2.13":
                return False, 100.0
            if ip == "198.51.100.13":
                return True, 45.0
            return False, 100.0

        with patch("catalyst.node_exec.check_tcp_port", side_effect=mock_check):
            res = self.executor.resolve_best_connection("node-standby")
            self.assertTrue(res["reachable"])
            self.assertEqual(res["ip"], "198.51.100.13")
            self.assertEqual(res["latency_ms"], 45.0)

    def test_resolve_unreachable(self):
        with patch("catalyst.node_exec.check_tcp_port", return_value=(False, 100.0)):
            res = self.executor.resolve_best_connection("node-primary")
            self.assertFalse(res["reachable"])
            self.assertEqual(res["mode"], "offline")

    def test_execute_on_tablet_local(self):
        res = self.executor.execute_on_node("node-mobile", "echo 'catalyst_test_ok'")
        self.assertTrue(res["success"])
        self.assertEqual(res["returncode"], 0)
        self.assertIn("catalyst_test_ok", res["stdout"])
        self.assertEqual(res["ip"], "127.0.0.1")

    def test_execute_unknown_node(self):
        res = self.executor.execute_on_node("non_existent_node", "uptime")
        self.assertFalse(res["success"])
        self.assertEqual(res["returncode"], -1)
        self.assertIn("Unknown target node", res["stderr"])

    def test_format_list_nodes_markdown(self):
        nodes = [
            {"node": "node-primary", "display_name": "Primary Server", "ip": "192.0.2.10", "mode": "lan", "latency_ms": 12.3, "reachable": True},
            {"node": "node-mobile", "display_name": "Mobile Hub", "ip": "127.0.0.1", "mode": "local", "latency_ms": 0.0, "reachable": True},
        ]
        md = format_list_nodes_markdown(nodes)
        self.assertIn("Cluster Nodes Status", md)
        self.assertIn("192.0.2.10", md)
        self.assertIn("ONLINE", md)


@unittest.skipUnless(HAS_MCU_PULSE, "Optional ops-sentinel pack (mcu_pulse) not installed")
class TestMCUPulse(unittest.TestCase):
    """Test suite for mcu_pulse.py."""

    def setUp(self):
        self.mcu = MCUPulse()

    def test_get_user_dialout_status(self):
        status = get_user_dialout_status()
        self.assertIn("user", status)
        self.assertIn("has_dialout_group", status)
        self.assertIsInstance(status["has_dialout_group"], bool)

    def test_known_vid_pid_mappings(self):
        self.assertIn("1a86:7523", KNOWN_VID_PID)
        self.assertIn("CH340", KNOWN_VID_PID["1a86:7523"])
        self.assertIn("10c4:ea60", KNOWN_VID_PID)
        self.assertIn("CP2102", KNOWN_VID_PID["10c4:ea60"])
        self.assertIn("303a:1001", KNOWN_VID_PID)
        self.assertIn("ESP32", KNOWN_VID_PID["303a:1001"])

    def test_scan_ports_structure(self):
        devices = self.mcu.scan_ports(include_all_ttys=False)
        self.assertIsInstance(devices, list)
        for dev in devices:
            self.assertIn("port", dev)
            self.assertIn("chipset", dev)
            self.assertIn("type", dev)
            self.assertIn("permissions", dev)
            self.assertIn("locked", dev)

    def test_check_esp32_hid_status_mock_online(self):
        mock_resp = MagicMock()
        mock_resp.getcode.return_value = 200
        mock_resp.read.return_value = b'{"status":"ok","mode":"usb_hid"}'
        mock_resp.__enter__.return_value = mock_resp

        with patch("urllib.request.urlopen", return_value=mock_resp):
            res = self.mcu.check_esp32_hid_status("192.0.2.20", timeout=1.0)
            self.assertTrue(res["online"])
            self.assertEqual(res["status_code"], 200)
            self.assertIn("usb_hid", res["preview"])

    def test_check_esp32_hid_status_mock_offline(self):
        with patch("urllib.request.urlopen", side_effect=Exception("Connection timed out")):
            res = self.mcu.check_esp32_hid_status("192.0.2.20", timeout=1.0)
            self.assertFalse(res["online"])
            self.assertIn("timed out", res["error"])

    def test_stc_trigger_nonexistent_port(self):
        res = self.mcu.trigger_stc_reset("/dev/ttyNonExistent999")
        self.assertFalse(res["success"])
        self.assertIn("does not exist", res["error"])

    def test_format_scan_markdown(self):
        devices = [
            {
                "port": "/dev/ttyUSB0",
                "chipset": "WCH CH340 USB-to-UART Bridge",
                "type": "USB-Serial",
                "vid_pid": "1a86:7523",
                "accessible_rw": True,
                "permissions": "RW",
                "locked": False,
                "holders": [],
            }
        ]
        esp_status = {"online": True, "ip": "192.0.2.20", "latency_ms": 15.0, "role": "ESP32-S3"}
        md = format_mcu_markdown(devices, esp_status=esp_status)
        self.assertIn("RayLab MCU & Hardware Serial Diagnostics", md)
        self.assertIn("CH340", md)
        self.assertIn("192.0.2.20", md)


class TestServicePulse(unittest.TestCase):
    """Test suite for service_pulse.py."""

    def setUp(self):
        self.sp = ServicePulse()

    def test_parse_ss_line(self):
        raw_line = 'LISTEN 0 5 0.0.0.0:8080 0.0.0.0:* users:(("python3",pid=1988,fd=3))'
        parsed = parse_ss_line(raw_line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["port"], 8080)
        self.assertEqual(parsed["ip"], "0.0.0.0")
        self.assertIn(1988, parsed["pids"])
        self.assertIn("python3", parsed["processes"])
        self.assertIn("RayLab Web Dashboard", parsed["role"])

    def test_parse_ss_line_ipv6(self):
        raw_line = 'LISTEN 0 4096 [::1]:631 [::]:* users:(("cupsd",pid=800,fd=7))'
        parsed = parse_ss_line(raw_line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["port"], 631)
        self.assertEqual(parsed["ip"], "[::1]")
        self.assertIn(800, parsed["pids"])
        self.assertIn("CUPS", parsed["role"])

    def test_check_service_structure(self):
        res = self.sp.check_service({"name": "antigravity.service", "scope": "user", "role": "AI Agent"})
        self.assertEqual(res["name"], "antigravity.service")
        self.assertIn("active_state", res)
        self.assertIn("sub_state", res)
        self.assertIn("load_state", res)

    def test_scan_ports_returns_list(self):
        ports = self.sp.scan_ports()
        self.assertIsInstance(ports, list)
        if ports:
            first = ports[0]
            self.assertIn("port", first)
            self.assertIn("ip", first)
            self.assertIn("role", first)

    def test_free_port_when_already_free(self):
        # Port 59999 should be free
        with patch.object(self.sp, "scan_ports", return_value=[]):
            res = self.sp.free_port(59999)
            self.assertTrue(res["success"])
            self.assertFalse(res["freed"])
            self.assertIn("already free", res["message"])

    def test_format_scan_markdown(self):
        data = {
            "services": [
                {
                    "name": "antigravity.service",
                    "role": "Agent",
                    "active_state": "active",
                    "sub_state": "running",
                    "load_state": "loaded",
                    "main_pid": 5582,
                    "scope": "user",
                }
            ],
            "ports": [
                {
                    "port": 8000,
                    "ip": "0.0.0.0",
                    "pids": [2016],
                    "processes": ["uvicorn"],
                    "role": "Command Center",
                }
            ],
        }
        md = format_service_markdown(data)
        self.assertIn("RayLab Services & Port Listeners Dashboard", md)
        self.assertIn("antigravity.service", md)
        self.assertIn("8000", md)


class TestMCPPhase5Integration(unittest.TestCase):
    """Test suite for Phase 5 MCP Server handlers."""

    def setUp(self):
        self.server = CatalystMCPServer()

    def test_phase5_tools_registered(self):
        self.assertIn("catalyst_node_exec", self.server.tools)
        self.assertIn("catalyst_mcu_pulse", self.server.tools)
        self.assertIn("catalyst_service_pulse", self.server.tools)

    def test_mcp_node_exec_list_nodes(self):
        req = {
            "jsonrpc": "2.0",
            "id": "req-1",
            "method": "tools/call",
            "params": {
                "name": "catalyst_node_exec",
                "arguments": {"list_nodes": True, "json": True},
            },
        }
        res = self.server.handle_request(req)
        self.assertEqual(res["id"], "req-1")
        content_text = res["result"]["content"][0]["text"]
        parsed = json.loads(content_text)
        self.assertIsInstance(parsed, list)
        node_names = [n["node"] for n in parsed]
        self.assertIn("node-mobile", node_names)

    @unittest.skipUnless(HAS_MCU_PULSE, "Optional ops-sentinel pack (mcu_pulse) not installed")
    def test_mcp_mcu_pulse_scan(self):
        req = {
            "jsonrpc": "2.0",
            "id": "req-2",
            "method": "tools/call",
            "params": {
                "name": "catalyst_mcu_pulse",
                "arguments": {"action": "scan", "json": True},
            },
        }
        res = self.server.handle_request(req)
        self.assertEqual(res["id"], "req-2")
        content_text = res["result"]["content"][0]["text"]
        parsed = json.loads(content_text)
        self.assertIn("devices", parsed)
        self.assertIn("esp32_hid", parsed)

    def test_mcp_service_pulse_services(self):
        req = {
            "jsonrpc": "2.0",
            "id": "req-3",
            "method": "tools/call",
            "params": {
                "name": "catalyst_service_pulse",
                "arguments": {"action": "services", "json": True},
            },
        }
        res = self.server.handle_request(req)
        self.assertEqual(res["id"], "req-3")
        content_text = res["result"]["content"][0]["text"]
        parsed = json.loads(content_text)
        self.assertIsInstance(parsed, list)
        service_names = [s["name"] for s in parsed]
        self.assertIn("antigravity.service", service_names)


if __name__ == "__main__":
    unittest.main()
