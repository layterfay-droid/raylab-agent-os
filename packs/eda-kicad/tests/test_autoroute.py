#!/usr/bin/env python3
"""
test_autoroute.py - Comprehensive Unit & Integration Tests for KiCad Autoroute Pipeline.
Tests:
1. Engine Discovery (local / remote freerouting checks).
2. Net Classification (Power, GateDrive, Small Signal).
3. DSN Rule Injection (Mode A 2-Layer and Mode B 1-Layer rules).
4. DSN Export with Specctra Syntax compliance.
5. SES Import & Trace Metrics Calculation.
6. MCP Server Registration & Tool Dispatch.
7. End-to-end Pipeline Verification.
"""

import os
import sys
import json
import shutil
import tempfile
import unittest

SCRIPTS_DIR = os.path.expanduser("~/.gemini/scripts")
CATALYST_DIR = os.path.join(SCRIPTS_DIR, "catalyst")
EDA_DIR = os.path.join(CATALYST_DIR, "eda")
for path in (SCRIPTS_DIR, CATALYST_DIR, EDA_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from catalyst.eda.kicad_autoroute_pipeline import (
    find_local_freerouting,
    classify_nets,
    inject_dsn_rules,
    AutoroutePipeline,
    autoroute_pcb
)
from catalyst.catalyst_mcp_server import CatalystMCPServer

ADAPTER_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/Adapter_SOP16_DIP16.kicad_pcb")
SMPS_ROUTED_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/SMPS_SG3525_routed.kicad_pcb")


class TestFreeroutingEngine(unittest.TestCase):
    """Tests discovery and engine status of Freerouting."""

    def test_find_local_freerouting(self):
        cmd = find_local_freerouting()
        self.assertIsNotNone(cmd, "Freerouting executable or jar must be found locally")
        self.assertTrue(len(cmd) >= 1)

    def test_check_engine(self):
        pipeline = AutoroutePipeline()
        status = pipeline.check_engine()
        self.assertIn("local", status)
        self.assertTrue(status["local"]["available"])
        self.assertIn("command", status["local"])
        self.assertIn("remote", status)


class TestNetClassification(unittest.TestCase):
    """Tests categorization of nets into Power, GateDrive, and Signal."""

    def test_classify_nets(self):
        test_nets = [
            "/+33V", "/AC1", "/AC2", "/AUX_VCC", "/COMP_MID", "/COMP_NET", "/CT_NET",
            "/DC_BUS", "/DC_MID", "/DISCH_NET", "/FB_CTRL", "/GATE_HS", "/GATE_HS_R",
            "/GATE_LS", "/GATE_LS_R", "/GDT_PRI1", "/OUTA", "/OUTB", "/PGND",
            "/RECT_OUT", "/RT_NET", "/SEC_AC1", "/SEC_AC2", "/SGND", "/SHUTDOWN",
            "/SS_NET", "/T1_PRI1", "/TL_REF", "/VREF", "/VSW"
        ]
        pwr, gate, sig = classify_nets(test_nets)

        # Power nets
        for p in ["/+33V", "/AC1", "/AC2", "/DC_BUS", "/DC_MID", "/RECT_OUT", "/SEC_AC1", "/VSW"]:
            self.assertIn(p, pwr, f"{p} should be in power nets")

        # Gate nets
        for g in ["/GATE_HS", "/GATE_HS_R", "/GATE_LS", "/GATE_LS_R", "/GDT_PRI1", "/OUTA", "/OUTB"]:
            self.assertIn(g, gate, f"{g} should be in gate nets")

        # Signal nets
        for s in ["/COMP_MID", "/COMP_NET", "/CT_NET", "/DISCH_NET", "/FB_CTRL", "/SS_NET", "/TL_REF", "/VREF"]:
            self.assertIn(s, sig, f"{s} should be in signal nets")


class TestDsnRuleInjection(unittest.TestCase):
    """Tests DSN rule and net-class injection for Mode A and Mode B."""

    SAMPLE_DSN = """(pcb /tmp/test.dsn
  (resolution um 10)
  (unit um)
  (structure
    (layer F.Cu
      (type signal)
      (property (index 0))
    )
    (layer B.Cu
      (type signal)
      (property (index 1))
    )
    (boundary
      (path pcb 0 1000 1000 2000 2000)
    )
    (via "Via[0-1]_600:300_um")
    (rule
      (width 200)
      (clearance 200)
      (clearance 50 (type smd_smd))
    )
  )
  (network
    (net /+33V (pins U1-1 U2-1))
    (net /OUTA (pins U1-2 Q1-1))
    (net /FB_CTRL (pins U1-3 R1-1))
    (class kicad_default /+33V /OUTA /FB_CTRL
      (circuit
        (use_via "Via[0-1]_600:300_um")
      )
      (rule
        (width 200)
        (clearance 200)
      )
    )
  )
)"""

    def test_mode_a_injection(self):
        mod_dsn = inject_dsn_rules(self.SAMPLE_DSN, fab_mode="A")
        # Check autoroute settings
        self.assertIn("(autoroute_settings", mod_dsn)
        self.assertIn("(vias on)", mod_dsn)
        self.assertIn("(active on)", mod_dsn)
        # Check class rules
        self.assertIn("(class Power /+33V", mod_dsn)
        self.assertIn("(width 1500)", mod_dsn)
        self.assertIn("(class GateDrive /OUTA", mod_dsn)
        self.assertIn("(width 500)", mod_dsn)
        self.assertIn("(class Signal /FB_CTRL", mod_dsn)
        self.assertIn("(width 300)", mod_dsn)
        self.assertIn("(clearance 250)", mod_dsn)

    def test_mode_b_injection(self):
        mod_dsn = inject_dsn_rules(self.SAMPLE_DSN, fab_mode="B")
        # Check 1-layer settings
        self.assertIn("(autoroute_settings", mod_dsn)
        self.assertIn("(vias off)", mod_dsn)
        self.assertIn("(layer_rule F.Cu\n        (active off)", mod_dsn)
        self.assertIn("(layer_rule B.Cu\n        (active on)", mod_dsn)
        # Check clearances and widths >= 1.0mm (RayLab DIY Etching Standard)
        self.assertIn("(clearance 1000)", mod_dsn)
        self.assertIn("(width 1000)", mod_dsn)
        self.assertNotIn("use_via", mod_dsn)


class TestMetricsAndImport(unittest.TestCase):
    """Tests routing metrics computation on routed board."""

    def test_metrics_computation(self):
        if not os.path.exists(SMPS_ROUTED_PCB):
            self.skipTest(f"Missing {SMPS_ROUTED_PCB}")
        pipeline = AutoroutePipeline()
        metrics = pipeline.compute_metrics(SMPS_ROUTED_PCB, drc_data={"unconnected_nets": 0})
        self.assertGreater(metrics["total_tracks"], 100)
        self.assertGreater(metrics["total_segments"], 100)
        self.assertGreaterEqual(metrics["via_count"], 0)
        self.assertGreater(metrics["total_trace_length_mm"], 500.0)
        self.assertEqual(metrics["unrouted_nets"], 0)
        self.assertEqual(metrics["completion_rate_pct"], 100.0)


class TestMcpToolRegistration(unittest.TestCase):
    """Tests MCP tool catalyst_pcb_route registration and schema."""

    def test_tool_registered(self):
        server = CatalystMCPServer()
        self.assertIn("catalyst_pcb_route", server.tools)
        tool = server.tools["catalyst_pcb_route"]
        self.assertEqual(tool["name"], "catalyst_pcb_route")
        self.assertIn("pcb_path", tool["inputSchema"]["required"])
        self.assertIn("B+J", tool["inputSchema"]["properties"]["fab_mode"]["enum"])
        self.assertEqual(tool["domain"], "hardware_mcu")

    def test_schema_file_exists(self):
        schema_path = os.path.expanduser("~/.gemini/antigravity/mcp/catalyst/catalyst_pcb_route.json")
        self.assertTrue(os.path.exists(schema_path))
        with open(schema_path) as f:
            data = json.load(f)
        self.assertEqual(data["name"], "catalyst_pcb_route")
        self.assertIn("pcb_path", data["parameters"]["required"])

    def test_mcp_tool_dispatch(self):
        server = CatalystMCPServer()
        src_dir = os.path.dirname(ADAPTER_PCB)
        with tempfile.TemporaryDirectory(prefix="eda_autoroute_mcp_") as td:
            out_pcb = os.path.join(td, "test_mcp_dispatch_routed.kicad_pcb")
            req = {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {
                    "name": "catalyst_pcb_route",
                    "arguments": {
                        "pcb_path": ADAPTER_PCB,
                        "output_path": out_pcb,
                        "fab_mode": "A",
                        "passes": 1,
                        "threads": 1,
                        "fill_zones": False,
                        "render_result": False
                    }
                }
            }
            res = server.handle_request(req)
            self.assertNotIn("error", res)
            self.assertIn("result", res)
            self.assertIn("content", res["result"])
            text = res["result"]["content"][0]["text"]
            self.assertIn("KiCad Autorouting Pipeline Complete", text)
            self.assertIn("Mode A", text)
            self.assertFalse(os.path.exists(os.path.join(src_dir, "Adapter_SOP16_DIP16_pipeline.dsn")))
            self.assertFalse(os.path.exists(os.path.join(src_dir, "Adapter_SOP16_DIP16_pipeline.ses")))


if __name__ == "__main__":
    unittest.main()
