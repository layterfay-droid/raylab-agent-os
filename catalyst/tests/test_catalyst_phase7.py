#!/usr/bin/env python3
"""
test_catalyst_phase7.py - Unit Tests & Verification for Project Catalyst Phase 7.
Tests:
- vision_actuator.py (Multi-Node Capture, Gemma Vision Coordinates, ESP32 HID, Verification)
- skill_forge.py (SKILL.md Compilation, Frontmatter Linter, Validator, Memory Catalog, Export)
- cluster_pipeline.py (Cross-Cluster Multi-Stage Orchestrator, Interpolation, When Conditions, Retries)
- catalyst_mcp_server.py (Phase 7 Native MCP Tools: vision_actuator, skill_forge, cluster_pipeline)
"""

import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CATALYST_DIR = os.path.dirname(CURRENT_DIR)
PARENT_DIR = os.path.dirname(CATALYST_DIR)
for p in (PARENT_DIR, CATALYST_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.agent_memory import AgentMemory
from catalyst.agent_notify import AgentNotifier
from catalyst.catalyst_mcp_server import CatalystMCPServer
from catalyst.cluster_pipeline import (
    ClusterPipeline,
    PipelineResult,
    StageResult,
    format_pipeline_markdown,
)
from catalyst.skill_forge import (
    SkillForge,
    SkillSpec,
    ValidationReport,
    format_skills_list_markdown,
    format_validation_markdown,
)
try:
    from catalyst.vision_actuator import (
        ActionResult,
        UIElementLocation,
        VisionActuator,
        format_actuation_markdown,
        normalize_node_name,
    )
    HAS_VISION_ACTUATOR = True
except ImportError:
    ActionResult = None
    UIElementLocation = None
    VisionActuator = None
    format_actuation_markdown = None
    normalize_node_name = None
    HAS_VISION_ACTUATOR = False


@unittest.skipUnless(HAS_VISION_ACTUATOR, "Optional ops-sentinel pack (vision_actuator) not installed")
class TestVisionActuator(unittest.TestCase):
    """Test suite for VisionActuator (Vision-Action Autonomy)."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.actuator = VisionActuator(
            esp32_endpoint="http://192.0.2.20/api/hid",
            timeout=2.0,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_normalize_node_name(self):
        """Verify node name aliases are resolved to canonical keys."""
        self.assertEqual(normalize_node_name("local"), "node-mobile")
        self.assertEqual(normalize_node_name("localhost"), "node-mobile")
        self.assertEqual(normalize_node_name("standby"), "node-standby")
        self.assertEqual(normalize_node_name("primary"), "node-primary")
        self.assertEqual(normalize_node_name(None), "node-mobile")

    @patch("shutil.which")
    @patch("subprocess.run")
    def test_capture_local_grim(self, mock_run, mock_which):
        """Verify local screen capture using grim."""
        mock_which.side_effect = lambda cmd: "/usr/bin/grim" if cmd == "grim" else None
        mock_run.return_value = MagicMock(returncode=0)

        out_file = os.path.join(self.tmp_dir, "test_cap.png")
        with open(out_file, "wb") as f:
            f.write(b"PNG_DATA_DUMMY")

        res = self.actuator.capture_screen(node="tablet", output_path=out_file)
        self.assertTrue(res["success"])
        self.assertEqual(res["tool"], "grim")
        self.assertEqual(res["node"], "tablet")

    @patch("subprocess.run")
    def test_capture_windows_powershell(self, mock_run):
        """Verify Windows PC capture via remote PowerShell and Base64 decoding."""
        import base64
        fake_png = b"FAKE_WINDOWS_SCREENSHOT_DATA"
        b64_str = base64.b64encode(fake_png).decode("utf-8")
        mock_run.return_value = MagicMock(returncode=0, stdout=b64_str, stderr="")

        out_file = os.path.join(self.tmp_dir, "win_cap.png")
        res = self.actuator.capture_screen(node="node-standby", output_path=out_file, custom_ip="192.0.2.13")
        self.assertTrue(res["success"])
        self.assertEqual(res["node"], "node-standby")
        self.assertTrue(os.path.exists(out_file))
        with open(out_file, "rb") as f:
            self.assertEqual(f.read(), fake_png)

    def test_parse_vision_json_normalized(self):
        """Verify parsing of 0.0..1.0 normalized coordinates to screen pixels."""
        sample_json = json.dumps({
            "target_found": True,
            "element_name": "Submit Button",
            "box_2d": [0.4, 0.6, 0.45, 0.7],
            "center_x": 0.65,
            "center_y": 0.425,
            "confidence": 0.98,
            "reasoning": "Found button in right center",
        })
        loc = self.actuator._parse_vision_json(sample_json, "Submit Button", 1920, 1080)
        self.assertTrue(loc.target_found)
        self.assertEqual(loc.element_name, "Submit Button")
        self.assertEqual(loc.pixel_x, int(round(0.65 * 1920)))
        self.assertEqual(loc.pixel_y, int(round(0.425 * 1080)))
        self.assertEqual(loc.confidence, 0.98)

    def test_parse_vision_json_1000_scale(self):
        """Verify parsing of 0..1000 integer scale coordinates to screen pixels."""
        sample_json = json.dumps({
            "target_found": True,
            "element_name": "Search Box",
            "box_2d": [100, 200, 150, 400],
            "center_x": 300,
            "center_y": 125,
            "confidence": 0.92,
            "reasoning": "Top search bar",
        })
        loc = self.actuator._parse_vision_json(sample_json, "Search Box", 1920, 1080)
        self.assertTrue(loc.target_found)
        self.assertEqual(loc.pixel_x, int(round(0.3 * 1920)))
        self.assertEqual(loc.pixel_y, int(round(0.125 * 1080)))

    @patch("urllib.request.urlopen")
    def test_dispatch_esp32_hid_success(self, mock_urlopen):
        """Verify ESP32-S3 HID action dispatching."""
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"status": "ok", "action": "click_abs"}'
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        res = self.actuator.dispatch_action(
            action="click_abs",
            node="tablet",
            x=500,
            y=300,
            button="left",
            prefer_esp32=True,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["executor"], "esp32_hid")

    @patch("urllib.request.urlopen")
    @patch("subprocess.run")
    def test_dispatch_os_fallback_on_esp32_failure(self, mock_run, mock_urlopen):
        """Verify automatic fallback to OS automation when ESP32 is offline."""
        mock_urlopen.side_effect = ConnectionRefusedError("ESP32 offline")
        mock_run.return_value = MagicMock(returncode=0, stderr="")

        res = self.actuator.dispatch_action(
            action="type",
            node="tablet",
            text="Hello RayLab",
            prefer_esp32=True,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["executor"], "local_xdotool")

    def test_dry_run_actuate(self):
        """Verify dry-run actuation without hardware/network calls."""
        res = self.actuator.actuate(
            goal="Click Search",
            node="tablet",
            action="click_abs",
            x=100,
            y=200,
            dry_run=True,
        )
        self.assertTrue(res.success)
        self.assertEqual(res.executor, "dry_run_simulator")
        md = format_actuation_markdown(res)
        self.assertIn("Vision-Action Actuator Report", md)

    def test_vision_rest_api_uses_standard_tier_and_flash_lite_fallbacks(self):
        """Verify VisionActuator keeps Standard tier (no serviceTier=flex) and uses 3.5->3.1 flash-lite fallbacks."""
        import io
        import urllib.error

        img_path = os.path.join(self.tmp_dir, "screen.png")
        with open(img_path, "wb") as f:
            f.write(b"FAKEPNG")

        seen_models = []
        seen_payloads = []

        def mock_urlopen(req, timeout=30):
            model = req.full_url.split("/models/")[1].split(":")[0]
            seen_models.append(model)
            payload = json.loads(req.data.decode("utf-8"))
            seen_payloads.append(payload)
            if model == "gemini-3.5-flash-lite":
                raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", {}, io.BytesIO(b"busy"))

            class MockResp:
                def read(self):
                    return json.dumps({
                        "modelVersion": "gemini-3.1-flash-lite",
                        "candidates": [{"content": {"role": "model", "parts": [{"text": '{"target_found": true}'}]}}],
                        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10},
                    }).encode("utf-8")
                def __enter__(self): return self
                def __exit__(self, *args): pass
            return MockResp()

        with patch("urllib.request.urlopen", side_effect=mock_urlopen), \
             patch("pro_architect.GeminiBudgetLedger.record_usage") as mock_ledger:
            res = self.actuator._call_gemini_rest_api("fake_key", "find button", img_path)

        self.assertIn("target_found", res)
        self.assertEqual(seen_models, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
        for p in seen_payloads:
            self.assertNotIn("serviceTier", p)
        mock_ledger.assert_called_once()
        self.assertEqual(mock_ledger.call_args.kwargs["service_tier"], "standard")


class TestSkillForge(unittest.TestCase):
    """Test suite for SkillForge (Dynamic Skill Evolution)."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.skills_dir = os.path.join(self.tmp_dir, "skills")
        self.db_path = os.path.join(self.tmp_dir, "test_mem.db")
        self.memory = AgentMemory(db_path=self.db_path)
        self.forge_engine = SkillForge(skills_dir=self.skills_dir, agent_memory=self.memory)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_normalize_skill_name(self):
        """Verify skill name sanitization."""
        self.assertEqual(self.forge_engine.normalize_skill_name("My Skill V2!"), "my-skill-v2")
        self.assertEqual(self.forge_engine.normalize_skill_name("  ESP32_Test_Run  "), "esp32-test-run")

    def test_compile_skill_markdown(self):
        """Verify generation of valid Antigravity SKILL.md with frontmatter."""
        spec = SkillSpec(
            name="cloud-ai-helper",
            description="Delegate AI analysis tasks to Gemma 4 31B cloud model.",
            title="Cloud AI Helper",
            overview="Autonomous helper for cloud tasks.",
            commands="python3 helper.py --prompt 'test'",
            workflow="Step 1 -> Step 2",
            troubleshooting="Check API key",
        )
        md = self.forge_engine.compile_skill_markdown(spec)
        self.assertTrue(md.startswith("---\nname: cloud-ai-helper\n"))
        self.assertIn("description: >\n  Delegate AI analysis tasks", md)
        self.assertIn("# Cloud AI Helper", md)
        self.assertIn("## 🚀 Quick Reference & CLI Commands", md)

    def test_forge_and_validate_skill(self):
        """Verify end-to-end skill compilation, writing, and linting."""
        spec = SkillSpec(
            name="web-scraper-skill",
            description="Autonomous web scraping skill with BeautifulSoup and urllib.",
            scripts={"scraper.py": "import sys\nprint('scraping...')\n"},
            references={"readme.txt": "Scraper documentation\n"},
        )
        res = self.forge_engine.forge(spec)
        self.assertTrue(res["success"])
        self.assertEqual(res["skill_name"], "web-scraper-skill")
        self.assertTrue(os.path.exists(res["skill_file"]))

        # Validate skill
        val = self.forge_engine.validate("web-scraper-skill")
        self.assertTrue(val.valid)
        self.assertEqual(val.script_count, 1)
        self.assertTrue(val.has_frontmatter)
        self.assertEqual(len(val.errors), 0)

        # Check memory catalog registration
        stored = self.memory.get("skill:web-scraper-skill", namespace="skills")
        self.assertIsNotNone(stored)
        self.assertEqual(stored["name"], "web-scraper-skill")

    def test_validate_invalid_skill_syntax(self):
        """Verify linter catches Python syntax errors in companion scripts."""
        spec = SkillSpec(
            name="broken-script-skill",
            description="Skill containing a broken python script.",
            scripts={"broken.py": "def invalid_syntax(\n"},
        )
        res = self.forge_engine.forge(spec)
        self.assertTrue(res["success"])

        val = self.forge_engine.validate("broken-script-skill")
        self.assertFalse(val.valid)
        self.assertTrue(any("Python syntax error" in err for err in val.errors))

    def test_export_skill_bundle_and_tar(self):
        """Verify exporting skill package as JSON bundle and tar.gz."""
        spec = SkillSpec(
            name="exportable-skill",
            description="Test skill for export bundling.",
            scripts={"helper.py": "print('ok')\n"},
        )
        self.forge_engine.forge(spec)

        # JSON Bundle Export
        b_res = self.forge_engine.export_skill("exportable-skill", export_format="bundle", output_dir=self.tmp_dir)
        self.assertTrue(b_res["success"])
        self.assertTrue(os.path.exists(b_res["path"]))

        # Tar.gz Export
        t_res = self.forge_engine.export_skill("exportable-skill", export_format="tar", output_dir=self.tmp_dir)
        self.assertTrue(t_res["success"])
        self.assertTrue(os.path.exists(t_res["path"]))


class TestClusterPipeline(unittest.TestCase):
    """Test suite for ClusterPipeline (Cross-Cluster Workflow Orchestrator)."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "test_mem.db")
        self.memory = AgentMemory(db_path=self.db_path)
        self.notifier = AgentNotifier()
        self.orchestrator = ClusterPipeline(memory=self.memory, notifier=self.notifier)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_variable_interpolation(self):
        """Verify dynamic variable and stage output interpolation."""
        context = {
            "vars": {"TARGET_NODE": "node-primary", "PORT": 8080},
            "stages": {
                "step1": {"stdout": "BUILD_SUCCESS_V2", "exit_code": 0, "status": "completed"}
            },
        }

        # String template
        res_str = self.orchestrator.interpolate(
            "Deploy to ${vars.TARGET_NODE}:${vars.PORT} with artifact ${stages.step1.stdout}",
            context,
        )
        self.assertEqual(res_str, "Deploy to node-primary:8080 with artifact BUILD_SUCCESS_V2")

        # Nested dict template
        res_dict = self.orchestrator.interpolate(
            {"node": "${vars.TARGET_NODE}", "code": "${stages.step1.exit_code}"},
            context,
        )
        self.assertEqual(res_dict["node"], "node-primary")
        self.assertEqual(res_dict["code"], 0)

    def test_evaluate_condition(self):
        """Verify safe evaluation of conditional 'when' expressions."""
        context = {
            "vars": {"ENV": "prod", "RUN_TESTS": True},
            "stages": {
                "build": {"exit_code": 0, "success": True},
                "lint": {"exit_code": 1, "success": False},
            },
        }

        self.assertTrue(self.orchestrator.evaluate_condition("${stages.build.exit_code} == 0", context))
        self.assertFalse(self.orchestrator.evaluate_condition("${stages.lint.exit_code} == 0", context))
        self.assertTrue(self.orchestrator.evaluate_condition("${vars.ENV} == prod", context))
        self.assertFalse(self.orchestrator.evaluate_condition("${vars.ENV} == staging", context))
        self.assertTrue(self.orchestrator.evaluate_condition("${vars.RUN_TESTS} == true", context))

    def test_pipeline_execution_dry_run(self):
        """Verify pipeline execution simulation in dry-run mode."""
        pipeline_spec = {
            "name": "full_ci_cd",
            "vars": {"SERVICE": "api-gateway", "NODE": "tablet"},
            "stages": [
                {
                    "id": "build",
                    "type": "command",
                    "node": "${vars.NODE}",
                    "command": "echo building ${vars.SERVICE}",
                },
                {
                    "id": "deploy",
                    "type": "command",
                    "node": "${vars.NODE}",
                    "command": "echo deploying",
                    "when": "${stages.build.exit_code} == 0",
                },
                {
                    "id": "notify",
                    "type": "notify",
                    "message": "Deployment of ${vars.SERVICE} complete",
                },
            ],
        }

        res = self.orchestrator.run(pipeline_spec, dry_run=True)
        self.assertTrue(res.success)
        self.assertEqual(res.total_stages, 3)
        self.assertEqual(res.stages_executed, 3)
        self.assertEqual(res.stages_failed, 0)
        self.assertEqual(res.status, "completed")

    def test_pipeline_memory_stages(self):
        """Verify memory_set and memory_get pipeline stage types."""
        pipeline_spec = {
            "name": "memory_test_pipe",
            "stages": [
                {
                    "id": "set_task",
                    "type": "memory_set",
                    "key": "active_pipeline_id",
                    "value": "pipe-12345",
                    "namespace": "ci",
                },
                {
                    "id": "get_task",
                    "type": "memory_get",
                    "key": "active_pipeline_id",
                    "namespace": "ci",
                },
            ],
        }

        res = self.orchestrator.run(pipeline_spec)
        self.assertTrue(res.success)
        self.assertEqual(self.memory.get("active_pipeline_id", namespace="ci"), "pipe-12345")


class TestCatalystMCPServerPhase7(unittest.TestCase):
    """Test suite for Phase 7 MCP tools in catalyst_mcp_server.py."""

    def setUp(self):
        self.server = CatalystMCPServer()

    def test_phase7_tool_registration(self):
        """Verify all 26 tools are registered including Phase 7 tools."""
        self.assertGreaterEqual(len(self.server.tools), 26)
        self.assertIn("catalyst_vision_actuator", self.server.tools)
        self.assertIn("catalyst_skill_forge", self.server.tools)
        self.assertIn("catalyst_cluster_pipeline", self.server.tools)

    @unittest.skipUnless(HAS_VISION_ACTUATOR, "Optional ops-sentinel pack (vision_actuator) not installed")
    def test_handle_vision_actuator_dry_run(self):
        """Verify catalyst_vision_actuator handler in dry-run mode."""
        req = {
            "jsonrpc": "2.0",
            "id": "test_va_1",
            "method": "tools/call",
            "params": {
                "name": "catalyst_vision_actuator",
                "arguments": {
                    "goal": "Click settings icon",
                    "node": "tablet",
                    "action": "click_abs",
                    "x": 120,
                    "y": 450,
                    "dry_run": True,
                    "json": True,
                },
            },
        }
        resp = self.server.handle_request(req)
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        res_text = resp["result"]["content"][0]["text"]
        data = json.loads(res_text)
        self.assertTrue(data.get("success"))
        self.assertEqual(data.get("executor"), "dry_run_simulator")

    def test_handle_skill_forge_list(self):
        """Verify catalyst_skill_forge list action."""
        req = {
            "jsonrpc": "2.0",
            "id": "test_sf_1",
            "method": "tools/call",
            "params": {
                "name": "catalyst_skill_forge",
                "arguments": {"action": "list", "json": True},
            },
        }
        resp = self.server.handle_request(req)
        self.assertIsNotNone(resp)
        res_text = resp["result"]["content"][0]["text"]
        skills = json.loads(res_text)
        self.assertIsInstance(skills, list)

    def test_handle_cluster_pipeline_validate(self):
        """Verify catalyst_cluster_pipeline validate action."""
        req = {
            "jsonrpc": "2.0",
            "id": "test_cp_1",
            "method": "tools/call",
            "params": {
                "name": "catalyst_cluster_pipeline",
                "arguments": {
                    "action": "validate",
                    "pipeline_json": json.dumps({
                        "name": "sample",
                        "stages": [{"id": "s1", "type": "command", "command": "echo ok"}],
                    }),
                    "json": True,
                },
            },
        }
        resp = self.server.handle_request(req)
        self.assertIsNotNone(resp)
        res_text = resp["result"]["content"][0]["text"]
        val = json.loads(res_text)
        self.assertTrue(val.get("valid"))
        self.assertEqual(val.get("stage_count"), 1)


if __name__ == "__main__":
    unittest.main()
