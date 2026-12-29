#!/usr/bin/env python3
"""
test_catalyst_phase3.py - Comprehensive Unit Tests & Empirical Verification for Project Catalyst Phase 3.
Tests:
- ollama_pipe.py (The Factory - 0-Quota Code Offload)
- smart_diff.py (The Explainer - AST Diff & Thai Summaries)
- catalyst_mcp_server.py (The Hub - Native MCP JSON-RPC 2.0 Server)
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

# Ensure catalyst directory and parent directory are in path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import types
if "cloud_ai_assistant" not in sys.modules:
    try:
        import cloud_ai_assistant
    except ImportError:
        _dummy = types.ModuleType("cloud_ai_assistant")
        _dummy.query_gemini = lambda *args, **kwargs: {}
        sys.modules["cloud_ai_assistant"] = _dummy

from catalyst.ollama_pipe import (
    OllamaPipe,
    OllamaPipeError,
    query_ollama,
    list_models,
    check_health,
)
from catalyst.smart_diff import (
    SmartDiff,
    ASTDiffExtractor,
    SymbolDelta,
    FileDiffResult,
    DiffSummary,
    format_markdown_thai,
)
from catalyst.catalyst_mcp_server import (
    CatalystMCPServer,
    register_mcp_config,
    sync_mcp_schemas,
    PROFILES,
    DOMAINS,
    TOOL_DOMAINS,
)
from catalyst.agent_memory import AgentMemory
from catalyst.auto_checkpoint import AutoCheckpoint


class TestOllamaPipe(unittest.TestCase):
    """Unit tests for ollama_pipe.py."""

    def test_init_hosts(self):
        # Custom hosts
        client = OllamaPipe(hosts=["http://1.2.3.4:11434/", "http://5.6.7.8:11434"])
        self.assertEqual(client.hosts, ["http://1.2.3.4:11434", "http://5.6.7.8:11434"])

        # Env var override
        with patch.dict(os.environ, {"OLLAMA_HOST": "http://203.0.113.1:11434"}):
            client_env = OllamaPipe()
            self.assertIn("http://203.0.113.1:11434", client_env.hosts)
            self.assertEqual(client_env.hosts[0], "http://203.0.113.1:11434")

    @patch("urllib.request.urlopen")
    def test_mock_query_success(self, mock_urlopen):
        raw_bytes = (
            json.dumps({
                "model": "qwen2.5-coder:7b",
                "response": "def hello(): return 'world'",
                "done": True,
            })
            + "\n"
        ).encode("utf-8")
        mock_response = MagicMock()
        mock_response.read.return_value = raw_bytes
        mock_response.__iter__.return_value = iter([raw_bytes])
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        client = OllamaPipe(hosts=["http://192.0.2.13:11434"])
        result = client.query("Write a hello function")
        self.assertEqual(result, "def hello(): return 'world'")
        self.assertEqual(client._active_host, "http://192.0.2.13:11434")

    @patch("urllib.request.urlopen")
    def test_mock_query_failover(self, mock_urlopen):
        # First host fails with URLError, second host succeeds
        raw_bytes = (
            json.dumps({
                "model": "qwen2.5-coder:7b",
                "response": "fallback success",
                "done": True,
            })
            + "\n"
        ).encode("utf-8")
        mock_response_ok = MagicMock()
        mock_response_ok.read.return_value = raw_bytes
        mock_response_ok.__iter__.return_value = iter([raw_bytes])
        mock_response_ok.__enter__.return_value = mock_response_ok

        mock_urlopen.side_effect = [
            urllib.error.URLError("Connection refused"),
            mock_response_ok
        ]

        client = OllamaPipe(hosts=["http://192.0.2.13:11434", "http://198.51.100.13:11434"])
        result = client.query("test failover")
        self.assertEqual(result, "fallback success")
        self.assertEqual(client._active_host, "http://198.51.100.13:11434")

    @patch("urllib.request.urlopen")
    def test_mock_query_all_fail(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection timed out")

        client = OllamaPipe(hosts=["http://192.0.2.13:11434", "http://198.51.100.13:11434"])
        with self.assertRaises(OllamaPipeError):
            client.query("test error")

    @patch("urllib.request.urlopen")
    def test_mock_query_streaming(self, mock_urlopen):
        chunks = [
            b'{"response": "Hello", "done": false}\n',
            b'{"response": " ", "done": false}\n',
            b'{"response": "World!", "done": true}\n'
        ]
        mock_response = MagicMock()
        mock_response.__iter__.return_value = iter(chunks)
        mock_urlopen.return_value = mock_response

        client = OllamaPipe(hosts=["http://192.0.2.13:11434"])
        gen = client.query("test stream", stream=True)
        tokens = list(gen)
        self.assertEqual(tokens, ["Hello", " ", "World!"])

    @patch("urllib.request.urlopen")
    def test_mock_list_models(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({
            "models": [
                {"name": "qwen2.5-coder:7b", "size": 4700000000, "modified_at": "2026-08-20T10:00:00Z"},
                {"name": "llama3.1:8b", "size": 5200000000, "modified_at": "2026-08-21T12:00:00Z"}
            ]
        }).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        client = OllamaPipe(hosts=["http://192.0.2.13:11434"])
        models = client.list_models()
        self.assertEqual(len(models), 2)
        self.assertEqual(models[0]["name"], "qwen2.5-coder:7b")

    @patch("urllib.request.urlopen")
    def test_mock_check_health(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({"version": "0.5.1"}).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        client = OllamaPipe(hosts=["http://192.0.2.13:11434"])
        health = client.check_health()
        self.assertTrue(health["healthy"])
        self.assertEqual(health["active_host"], "http://192.0.2.13:11434")


class TestSmartDiff(unittest.TestCase):
    """Unit tests for smart_diff.py."""

    def test_ast_diff_added_function(self):
        old_code = "def existing_fn():\n    return 1\n"
        new_code = "def existing_fn():\n    return 1\n\ndef new_fn(x, y=10):\n    return x + y\n"

        diff_res = SmartDiff.diff_strings(old_code, new_code, filename="test_mod.py")
        self.assertEqual(diff_res.status, "modified")
        self.assertIn("new_fn (function)", diff_res.added_symbols)
        self.assertEqual(len(diff_res.removed_symbols), 0)

    def test_ast_diff_removed_function(self):
        old_code = "def fn_to_delete():\n    pass\n\ndef keep_fn():\n    pass\n"
        new_code = "def keep_fn():\n    pass\n"

        diff_res = SmartDiff.diff_strings(old_code, new_code, filename="test_mod.py")
        self.assertIn("fn_to_delete (function)", diff_res.removed_symbols)

    def test_ast_diff_modified_function(self):
        old_code = "def compute(a, b):\n    return a + b\n"
        new_code = "def compute(a, b, c=0):\n    return a + b + c\n"

        diff_res = SmartDiff.diff_strings(old_code, new_code, filename="test_mod.py")
        self.assertIn("compute (function)", diff_res.modified_symbols)

    def test_ast_diff_classes_and_methods(self):
        old_code = """
class Calculator:
    def add(self, a, b):
        return a + b
"""
        new_code = """
class Calculator:
    def add(self, a, b):
        return a + b

    def subtract(self, a, b):
        return a - b

class ScienceCalc(Calculator):
    def sin(self, x):
        import math
        return math.sin(x)
"""
        diff_res = SmartDiff.diff_strings(old_code, new_code, filename="calc.py")
        self.assertIn("ScienceCalc (class)", diff_res.added_symbols)
        self.assertIn("Calculator.subtract (method)", diff_res.added_symbols)

    def test_diff_files_on_disk(self):
        temp_dir = tempfile.mkdtemp(prefix="catalyst_diff_test_")
        try:
            f1 = os.path.join(temp_dir, "v1.py")
            f2 = os.path.join(temp_dir, "v2.py")
            with open(f1, "w") as f:
                f.write("def foo(): return 1\n")
            with open(f2, "w") as f:
                f.write("def foo(): return 2\ndef bar(): return 3\n")

            summary = SmartDiff.diff_files(f1, f2)
            self.assertEqual(summary.total_files, 1)
            self.assertGreater(summary.total_additions, 0)
            self.assertTrue(len(summary.thai_bullets) > 0)
            formatted = format_markdown_thai(summary)
            self.assertIn("🔍 สรุปการเปลี่ยนแปลงของโค้ด (Smart Diff)", formatted)
            self.assertIn("v2.py", formatted)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_thai_bullets_generation(self):
        summary = DiffSummary(
            total_files=2,
            total_additions=25,
            total_deletions=5,
            files=[
                FileDiffResult(
                    path="auth.py",
                    status="modified",
                    additions=20,
                    deletions=5,
                    added_symbols=["AuthManager (class)", "login (function)"],
                    modified_symbols=["verify_token (function)"],
                    deltas=[
                        SymbolDelta(symbol_type="class", name="AuthManager", action="added"),
                        SymbolDelta(symbol_type="function", name="login", action="added"),
                        SymbolDelta(symbol_type="function", name="verify_token", action="modified"),
                    ]
                )
            ]
        )
        bullets = SmartDiff.generate_thai_bullets(summary)
        self.assertTrue(any("เพิ่มสัญลักษณ์ใหม่" in b for b in bullets))
        self.assertTrue(any("ปรับปรุงฟังก์ชัน/โมดูล" in b for b in bullets))
        self.assertTrue(any("ภาพรวมการเปลี่ยนแปลง" in b for b in bullets))


class TestCatalystMCPServer(unittest.TestCase):
    """Unit tests for catalyst_mcp_server.py."""

    def setUp(self):
        self.server = CatalystMCPServer()
        self.temp_dir = tempfile.mkdtemp(prefix="catalyst_mcp_test_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_tool_registration(self):
        expected_tools = [
            "catalyst_ast_outline",
            "catalyst_ast_patch",
            "catalyst_smart_test",
            "catalyst_memory_get",
            "catalyst_memory_set",
            "catalyst_memory_search",
            "catalyst_checkpoint_create",
            "catalyst_checkpoint_rollback",
            "catalyst_smart_diff",
            "catalyst_ollama_query",
            "catalyst_esp32_hid",
            "catalyst_cluster_pulse",
        ]
        for tool in expected_tools:
            self.assertIn(tool, self.server.tools)
            self.assertIn("description", self.server.tools[tool])
            self.assertIn("inputSchema", self.server.tools[tool])
            self.assertIn("domain", self.server.tools[tool])
        self.assertNotIn("catalyst_pro_architect", self.server.tools)

    def test_profiles_counts_and_filtering(self):
        # Verify PROFILES dict counts (catalyst_pro_architect removed from active MCP profiles)
        self.assertEqual(len(PROFILES["all"]), 29)
        self.assertEqual(len(PROFILES["architect"]), 18)
        self.assertEqual(len(PROFILES["executor"]), 21)
        self.assertEqual(len(PROFILES["worker"]), 7)
        self.assertEqual(len(PROFILES["minimal"]), 4)

        # Verify CatalystMCPServer profile filtering
        server_all = CatalystMCPServer(profile="all")
        self.assertEqual(len(server_all.tools), 29)

        server_arch = CatalystMCPServer(profile="architect")
        self.assertEqual(len(server_arch.tools), 18)
        self.assertIn("catalyst_ast_outline", server_arch.tools)
        self.assertNotIn("catalyst_ast_patch", server_arch.tools)
        self.assertNotIn("catalyst_pro_architect", server_arch.tools)

        server_exec = CatalystMCPServer(profile="executor")
        self.assertEqual(len(server_exec.tools), 21)
        self.assertIn("catalyst_ast_patch", server_exec.tools)
        self.assertIn("catalyst_vision_actuator", server_exec.tools)

        server_worker = CatalystMCPServer(profile="worker")
        self.assertEqual(len(server_worker.tools), 7)
        self.assertIn("catalyst_code_impact", server_worker.tools)
        self.assertNotIn("catalyst_node_exec", server_worker.tools)

        server_minimal = CatalystMCPServer(profile="minimal")
        self.assertEqual(len(server_minimal.tools), 4)

    def test_domains_categorization(self):
        expected_domains = {
            "code_surgery": 7,
            "cognition_memory": 9,
            "cluster_ops": 4,
            "hardware_mcu": 6,
            "vision_automation": 1,
            "sentinel_telemetry": 2,
        }
        self.assertEqual(set(DOMAINS.keys()), set(expected_domains.keys()))
        for dom, count in expected_domains.items():
            self.assertEqual(len(DOMAINS[dom]), count, f"Domain {dom} should have {count} tools")

        # Every tool has a valid domain
        server = CatalystMCPServer(profile="all")
        self.assertEqual(len(server.tools), 29)
        for name, tool in server.tools.items():
            self.assertIn("domain", tool)
            self.assertIn(tool["domain"], expected_domains)
            self.assertEqual(TOOL_DOMAINS[name], tool["domain"])

    def test_env_var_profile_selection(self):
        with patch.dict(os.environ, {"CATALYST_PROFILE": "worker"}):
            server = CatalystMCPServer()
            self.assertEqual(server.profile, "worker")
            self.assertEqual(len(server.tools), 7)

    def test_sync_mcp_schemas(self):
        temp_schema_dir = os.path.join(self.temp_dir, "schemas")
        synced = sync_mcp_schemas(schema_dir=temp_schema_dir)
        self.assertEqual(synced, 29)
        self.assertEqual(len(os.listdir(temp_schema_dir)), 29)

    def test_jsonrpc_initialize(self):
        req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        resp = self.server.handle_request(req)
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["serverInfo"]["name"], "catalyst-mcp-server")
        self.assertIn("tools", resp["result"]["capabilities"])

    def test_jsonrpc_ping(self):
        req = {"jsonrpc": "2.0", "id": 42, "method": "ping", "params": {}}
        resp = self.server.handle_request(req)
        self.assertEqual(resp["id"], 42)
        self.assertEqual(resp["result"], {})

    def test_jsonrpc_tools_list(self):
        req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        resp = self.server.handle_request(req)
        self.assertEqual(resp["id"], 2)
        tools = resp["result"]["tools"]
        self.assertEqual(len(tools), 29)
        tool_names = [t["name"] for t in tools]
        self.assertIn("catalyst_ast_outline", tool_names)
        self.assertIn("catalyst_smart_diff", tool_names)
        self.assertNotIn("catalyst_pro_architect", tool_names)
        self.assertIn("catalyst_esp32_hid", tool_names)
        self.assertIn("catalyst_cluster_pulse", tool_names)

    def test_tool_call_ast_outline(self):
        test_file = os.path.join(self.temp_dir, "sample.py")
        with open(test_file, "w") as f:
            f.write("def sample_func(a, b):\n    '''Sample docstring.'''\n    return a * b\n")

        req = {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "catalyst_ast_outline",
                "arguments": {"file_path": test_file, "show_doc": True}
            }
        }
        resp = self.server.handle_request(req)
        self.assertFalse(resp["result"]["isError"])
        content_text = resp["result"]["content"][0]["text"]
        self.assertIn("sample_func(a, b)", content_text)

    def test_tool_call_ast_patch_extract(self):
        test_file = os.path.join(self.temp_dir, "target.py")
        with open(test_file, "w") as f:
            f.write("def target_fn():\n    return 42\n")

        req = {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "catalyst_ast_patch",
                "arguments": {"action": "extract", "file_path": test_file, "symbol": "target_fn"}
            }
        }
        resp = self.server.handle_request(req)
        self.assertFalse(resp["result"]["isError"])
        content_text = resp["result"]["content"][0]["text"]
        self.assertIn("def target_fn():", content_text)

    def test_tool_call_memory_lifecycle(self):
        # Set
        req_set = {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "catalyst_memory_set",
                "arguments": {"key": "test_pin", "value": 18, "namespace": "test_ns"}
            }
        }
        resp_set = self.server.handle_request(req_set)
        self.assertFalse(resp_set["result"]["isError"])

        # Get
        req_get = {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "catalyst_memory_get",
                "arguments": {"key": "test_pin", "namespace": "test_ns"}
            }
        }
        resp_get = self.server.handle_request(req_get)
        self.assertFalse(resp_get["result"]["isError"])
        get_data = json.loads(resp_get["result"]["content"][0]["text"])
        self.assertEqual(get_data["value"], 18)

        # Search
        req_search = {
            "jsonrpc": "2.0",
            "id": 14,
            "method": "tools/call",
            "params": {
                "name": "catalyst_memory_search",
                "arguments": {"query": "test_pin", "namespace": "test_ns"}
            }
        }
        resp_search = self.server.handle_request(req_search)
        self.assertFalse(resp_search["result"]["isError"])
        search_data = json.loads(resp_search["result"]["content"][0]["text"])
        self.assertTrue(len(search_data["kv_matches"]) > 0)

    def test_tool_call_checkpoint_and_rollback(self):
        test_file = os.path.join(self.temp_dir, "important_file.py")
        with open(test_file, "w") as f:
            f.write("# Original Content\ndef important(): return 100\n")

        # Create checkpoint
        req_create = {
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {
                "name": "catalyst_checkpoint_create",
                "arguments": {"target_path": test_file, "tag": "unit test checkpoint"}
            }
        }
        resp_create = self.server.handle_request(req_create)
        self.assertFalse(resp_create["result"]["isError"])
        self.assertIn("Checkpoint created successfully", resp_create["result"]["content"][0]["text"])

        # Modify file
        with open(test_file, "w") as f:
            f.write("# Corrupted Content\ndef important(): return 0\n")

        # Rollback
        req_rollback = {
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {
                "name": "catalyst_checkpoint_rollback",
                "arguments": {"target_path": test_file}
            }
        }
        resp_rollback = self.server.handle_request(req_rollback)
        self.assertFalse(resp_rollback["result"]["isError"])
        self.assertIn("Rollback successful", resp_rollback["result"]["content"][0]["text"])

        # Check restored content
        with open(test_file, "r") as f:
            restored = f.read()
        self.assertIn("Original Content", restored)

    def test_tool_call_smart_diff(self):
        f1 = os.path.join(self.temp_dir, "diff_a.py")
        f2 = os.path.join(self.temp_dir, "diff_b.py")
        with open(f1, "w") as f:
            f.write("def foo(): return 1\n")
        with open(f2, "w") as f:
            f.write("def foo(): return 2\n")

        req = {
            "jsonrpc": "2.0",
            "id": 30,
            "method": "tools/call",
            "params": {
                "name": "catalyst_smart_diff",
                "arguments": {"target": f1, "compare_to": f2}
            }
        }
        resp = self.server.handle_request(req)
        self.assertFalse(resp["result"]["isError"])
        self.assertIn("🔍 สรุปการเปลี่ยนแปลงของโค้ด (Smart Diff)", resp["result"]["content"][0]["text"])

    @patch("catalyst.catalyst_mcp_server.OllamaPipe.query")
    def test_tool_call_ollama_query_mock(self, mock_query):
        mock_query.return_value = "Generated code from mock Ollama"

        req = {
            "jsonrpc": "2.0",
            "id": 40,
            "method": "tools/call",
            "params": {
                "name": "catalyst_ollama_query",
                "arguments": {"prompt": "generate code"}
            }
        }
        resp = self.server.handle_request(req)
        self.assertFalse(resp["result"]["isError"])
        self.assertEqual(resp["result"]["content"][0]["text"], "Generated code from mock Ollama")

    def test_tool_call_paused_pro_architect_not_found(self):
        req = {
            "jsonrpc": "2.0",
            "id": 50,
            "method": "tools/call",
            "params": {
                "name": "catalyst_pro_architect",
                "arguments": {
                    "query": "Analyze code"
                }
            }
        }
        resp = self.server.handle_request(req)
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32601)
        self.assertIn("not found", resp["error"]["message"])

    @patch("urllib.request.urlopen")
    def test_tool_call_esp32_hid_type_and_press(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.getcode.return_value = 200
        mock_response.read.return_value = b'{"status": "ok", "action": "type"}'
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        # Test type
        req_type = {
            "jsonrpc": "2.0",
            "id": 60,
            "method": "tools/call",
            "params": {
                "name": "catalyst_esp32_hid",
                "arguments": {
                    "action": "type",
                    "text": "HelloRey123"
                }
            }
        }
        resp_type = self.server.handle_request(req_type)
        self.assertFalse(resp_type["result"]["isError"])
        self.assertIn("ESP32-S3 HID [type] sent successfully", resp_type["result"]["content"][0]["text"])

        # Test press
        req_press = {
            "jsonrpc": "2.0",
            "id": 61,
            "method": "tools/call",
            "params": {
                "name": "catalyst_esp32_hid",
                "arguments": {
                    "action": "press",
                    "key": "ENTER"
                }
            }
        }
        resp_press = self.server.handle_request(req_press)
        self.assertFalse(resp_press["result"]["isError"])
        self.assertIn("ESP32-S3 HID [press] sent successfully", resp_press["result"]["content"][0]["text"])

    @patch("urllib.request.urlopen")
    def test_tool_call_esp32_hid_move_and_click(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.getcode.return_value = 200
        mock_response.read.return_value = b'{"status": "ok"}'
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        # Test move
        req_move = {
            "jsonrpc": "2.0",
            "id": 62,
            "method": "tools/call",
            "params": {
                "name": "catalyst_esp32_hid",
                "arguments": {
                    "action": "move",
                    "dx": 100,
                    "dy": -50
                }
            }
        }
        resp_move = self.server.handle_request(req_move)
        self.assertFalse(resp_move["result"]["isError"])

        # Test click
        req_click = {
            "jsonrpc": "2.0",
            "id": 63,
            "method": "tools/call",
            "params": {
                "name": "catalyst_esp32_hid",
                "arguments": {
                    "action": "click",
                    "button": "left"
                }
            }
        }
        resp_click = self.server.handle_request(req_click)
        self.assertFalse(resp_click["result"]["isError"])

    @patch.object(CatalystMCPServer, "_pulse_ping")
    @patch.object(CatalystMCPServer, "_pulse_http")
    def test_tool_call_cluster_pulse(self, mock_http, mock_ping):
        mock_ping.return_value = {"online": True, "latency": "1.5 ms"}
        mock_http.return_value = {"active": True, "status": 200}

        req = {
            "jsonrpc": "2.0",
            "id": 70,
            "method": "tools/call",
            "params": {
                "name": "catalyst_cluster_pulse",
                "arguments": {"timeout": 1}
            }
        }
        resp = self.server.handle_request(req)
        self.assertFalse(resp["result"]["isError"])
        content_text = resp["result"]["content"][0]["text"]
        self.assertIn("Cluster Pulse Report", content_text)
        self.assertIn("node-primary", content_text)
        self.assertIn("node-mobile", content_text)
        self.assertIn("node-edge", content_text)
        self.assertIn("node-standby", content_text)
        self.assertIn("ESP32-S3 Controller", content_text)
        self.assertIn("5/5 Healthy", content_text)

    def test_unknown_method_and_invalid_tool(self):
        # Unknown method
        req_unknown_method = {"jsonrpc": "2.0", "id": 90, "method": "invalid/method", "params": {}}
        resp = self.server.handle_request(req_unknown_method)
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32601)

        # Unknown tool name
        req_unknown_tool = {
            "jsonrpc": "2.0",
            "id": 91,
            "method": "tools/call",
            "params": {"name": "non_existent_tool", "arguments": {}}
        }
        resp_tool = self.server.handle_request(req_unknown_tool)
        self.assertIn("error", resp_tool)
        self.assertEqual(resp_tool["error"]["code"], -32601)

    def test_register_mcp_config_file(self):
        tmp_cfg = os.path.join(self.temp_dir, "test_mcp_config.json")
        res = register_mcp_config(config_path=tmp_cfg)
        self.assertTrue(res)
        self.assertTrue(os.path.exists(tmp_cfg))
        with open(tmp_cfg, "r") as f:
            data = json.load(f)
        self.assertIn("catalyst", data["mcpServers"])
        expected_cmd = "python" if os.name == "nt" else "python3"
        self.assertEqual(data["mcpServers"]["catalyst"]["command"], expected_cmd)


if __name__ == "__main__":
    unittest.main(verbosity=2)
