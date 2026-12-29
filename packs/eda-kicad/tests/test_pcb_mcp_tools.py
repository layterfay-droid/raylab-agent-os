#!/usr/bin/env python3
"""
test_pcb_mcp_tools.py - Unit & Integration Tests for RayLab KiCad PCB MCP Tools.
Tests:
1. kicad_grid_renderer.py (render_pcb_with_grid)
2. kicad_inspector.py (inspect_pcb)
3. kicad_stager_batch.py (batch_stage_pcb)
4. catalyst_mcp_server.py (JSON-RPC tool dispatch for all 3 PCB tools)
"""

import os
import sys
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch

# Ensure catalyst and eda modules are importable
SCRIPTS_DIR = os.path.expanduser("~/.gemini/scripts")
CATALYST_DIR = os.path.join(SCRIPTS_DIR, "catalyst")
EDA_DIR = os.path.join(CATALYST_DIR, "eda")
for path in (SCRIPTS_DIR, CATALYST_DIR, EDA_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from catalyst.eda.kicad_grid_renderer import render_pcb_with_grid, KiCadGridRenderer
from catalyst.eda.kicad_inspector import inspect_pcb
from catalyst.eda.kicad_stager_batch import batch_stage_pcb
from catalyst.catalyst_mcp_server import CatalystMCPServer

ADAPTER_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/Adapter_SOP16_DIP16.kicad_pcb")
SMPS_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/SMPS_SG3525.kicad_pcb")
SMPS_ROUTED_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/SMPS_SG3525_routed.kicad_pcb")


class TestKiCadInspector(unittest.TestCase):
    """Tests inspect_pcb on both Adapter and SMPS 44-footprint boards."""

    def test_inspect_adapter_pcb(self):
        self.assertTrue(os.path.exists(ADAPTER_PCB), f"Missing {ADAPTER_PCB}")
        data = inspect_pcb(ADAPTER_PCB, include_drc=False)

        self.assertEqual(data["status"], "success")
        self.assertIn("board_bbox", data)
        self.assertGreater(data["board_bbox"]["width_mm"], 10.0)
        self.assertGreater(data["board_bbox"]["height_mm"], 10.0)
        self.assertEqual(data["total_footprints"], 1)
        self.assertEqual(data["total_pads"], 32)
        self.assertEqual(data["footprints"][0]["reference"], "U16")
        self.assertEqual(data["footprints"][0]["pad_count"], 32)
        self.assertIn("bbox", data["footprints"][0])
        self.assertIn("min_x", data["footprints"][0]["bbox"])

    def test_inspect_smps_44_footprints(self):
        self.assertTrue(os.path.exists(SMPS_PCB), f"Missing {SMPS_PCB}")
        data = inspect_pcb(SMPS_PCB, include_drc=False)

        self.assertEqual(data["status"], "success")
        self.assertEqual(data["total_footprints"], 44, "Expected exactly 44 footprints on SMPS board")
        self.assertGreater(data["total_pads"], 100)
        self.assertGreater(len(data["nets"]), 20)

        # Check footprint fields
        ref_set = {fp["reference"] for fp in data["footprints"]}
        self.assertIn("IC1", ref_set)
        self.assertIn("Q1", ref_set)
        self.assertIn("Q2", ref_set)
        self.assertIn("T1", ref_set)
        self.assertIn("D2", ref_set)

        fp_ic1 = next(fp for fp in data["footprints"] if fp["reference"] == "IC1")
        self.assertIn("bbox", fp_ic1)
        self.assertGreater(fp_ic1["bbox"]["width"], 0)
        self.assertGreater(fp_ic1["bbox"]["height"], 0)

    def test_fallback_parser_kicad10(self):
        with patch.dict(os.environ, {"RAYLAB_NO_KICAD_PY_DELEGATE": "1"}):
            adapter_data = inspect_pcb(ADAPTER_PCB, include_drc=False)
            self.assertEqual(adapter_data["status"], "success")
            self.assertEqual(adapter_data["total_footprints"], 1)
            self.assertEqual(adapter_data["total_pads"], 32)
            self.assertEqual(adapter_data["footprints"][0]["reference"], "U16")

            smps_data = inspect_pcb(SMPS_PCB, include_drc=False)
            self.assertEqual(smps_data["status"], "success")
            self.assertEqual(smps_data["total_footprints"], 44)
            self.assertGreater(len(smps_data["nets"]), 20)
            ref_set = {fp["reference"] for fp in smps_data["footprints"]}
            for expected in ("IC1", "Q1", "T1"):
                self.assertIn(expected, ref_set)
            for fp in smps_data["footprints"]:
                self.assertGreater(fp["bbox"]["width"], 0)
                self.assertGreater(fp["bbox"]["height"], 0)


class TestKiCadBatchStager(unittest.TestCase):
    """Tests batch_stage_pcb with transformations, snapping, Edge.Cuts, and collision checks."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.test_pcb = os.path.join(self.temp_dir, "test_staged.kicad_pcb")
        shutil.copyfile(ADAPTER_PCB, self.test_pcb)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_batch_stage_and_snap(self):
        placements = [
            {"reference": "U16", "x": 12.3, "y": 14.7, "rotation": 90.0}
        ]
        edge_cuts = {"x": 0.0, "y": 0.0, "width": 40.0, "height": 40.0}

        res = batch_stage_pcb(
            pcb_path=self.test_pcb,
            placements=placements,
            edge_cuts=edge_cuts,
            snap_grid=1.0
        )

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["placed_count"], 1)
        self.assertEqual(res["not_found_count"], 0)
        self.assertTrue(res["edge_cuts_updated"])
        self.assertEqual(res["updated_components"][0]["x"], 12.0)
        self.assertEqual(res["updated_components"][0]["y"], 15.0)

        # Inspect back
        insp = inspect_pcb(self.test_pcb, include_drc=False)
        self.assertAlmostEqual(insp["footprints"][0]["x"], 12.0)
        self.assertAlmostEqual(insp["footprints"][0]["y"], 15.0)
        self.assertAlmostEqual(insp["footprints"][0]["rotation"], 90.0)

    def test_collision_detection(self):
        # Test collision detection on SMPS board
        smps_copy = os.path.join(self.temp_dir, "smps_copy.kicad_pcb")
        shutil.copyfile(SMPS_PCB, smps_copy)

        # Force Q1 and Q2 to identical position to trigger collision
        forced_collision = [
            {"reference": "Q1", "x": 100.0, "y": 60.0, "rotation": 0.0},
            {"reference": "Q2", "x": 100.0, "y": 60.0, "rotation": 0.0},
        ]
        res = batch_stage_pcb(smps_copy, placements=forced_collision, snap_grid=1.0)
        self.assertGreaterEqual(res["collision_count"], 1)
        col_pair = [(c["ref1"], c["ref2"]) for c in res["collisions"]]
        self.assertTrue(("Q1", "Q2") in col_pair or ("Q2", "Q1") in col_pair)


class TestKiCadGridRenderer(unittest.TestCase):
    """Tests render_pcb_with_grid."""

    def test_render_with_grid_adapter(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            out_png = tmp.name

        try:
            res = render_pcb_with_grid(
                pcb_path=ADAPTER_PCB,
                output_path=out_png,
                side="top",
                preset="smd",
                width=800,
                height=600
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(os.path.exists(out_png))
            self.assertGreater(os.path.getsize(out_png), 1000)
        finally:
            if os.path.exists(out_png):
                os.remove(out_png)

    def test_render_with_ratsnest_smps(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            out_png = tmp.name

        try:
            res = render_pcb_with_grid(
                pcb_path=SMPS_PCB,
                output_path=out_png,
                side="top",
                preset="smd",
                width=800,
                height=600,
                show_ratsnest=True
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(os.path.exists(out_png))
            self.assertIn("ratsnest", res)
            self.assertTrue(res["ratsnest"]["enabled"])
            self.assertGreaterEqual(res["ratsnest"]["airwires_count"], 70)
            self.assertGreaterEqual(res["ratsnest"]["nets_count"], 30)
            self.assertGreaterEqual(res["ratsnest"]["pads_count"], 100)
        finally:
            if os.path.exists(out_png):
                os.remove(out_png)

    def test_render_with_ratsnest_disabled(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            out_png = tmp.name

        try:
            res = render_pcb_with_grid(
                pcb_path=SMPS_PCB,
                output_path=out_png,
                side="top",
                preset="smd",
                width=800,
                height=600,
                show_ratsnest=False
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(os.path.exists(out_png))
            self.assertIn("ratsnest", res)
            self.assertFalse(res["ratsnest"]["enabled"])
            self.assertEqual(res["ratsnest"]["airwires_count"], 0)
        finally:
            if os.path.exists(out_png):
                os.remove(out_png)

    def test_smart_ratsnest_routed_board_zero_airwires(self):
        """Tests that a 100% routed board produces 0 airwires under auto ratsnest."""
        self.assertTrue(os.path.exists(SMPS_ROUTED_PCB), f"Missing {SMPS_ROUTED_PCB}")
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            out_png = tmp.name

        try:
            res = render_pcb_with_grid(
                pcb_path=SMPS_ROUTED_PCB,
                output_path=out_png,
                side="top",
                preset="smd",
                width=800,
                height=600,
                show_ratsnest="auto"
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(os.path.exists(out_png))
            self.assertIn("ratsnest", res)
            self.assertTrue(res["ratsnest"]["enabled"])
            self.assertEqual(res["ratsnest"]["airwires_count"], 0)
            self.assertEqual(res["ratsnest"]["nets_count"], 0)
            self.assertGreater(res["ratsnest"]["total_tracks"], 100)
        finally:
            if os.path.exists(out_png):
                os.remove(out_png)

    def test_smart_ratsnest_all_mode(self):
        """Tests that ratsnest='all' renders all airwires even on routed board."""
        self.assertTrue(os.path.exists(SMPS_ROUTED_PCB), f"Missing {SMPS_ROUTED_PCB}")
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            out_png = tmp.name

        try:
            res = render_pcb_with_grid(
                pcb_path=SMPS_ROUTED_PCB,
                output_path=out_png,
                side="top",
                preset="smd",
                width=800,
                height=600,
                show_ratsnest="all"
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(os.path.exists(out_png))
            self.assertIn("ratsnest", res)
            self.assertTrue(res["ratsnest"]["enabled"])
            self.assertGreater(res["ratsnest"]["airwires_count"], 50)
        finally:
            if os.path.exists(out_png):
                os.remove(out_png)

    def test_ratsnest_color_palette(self):
        # Ground nets -> Neon Green
        gnd_wire, gnd_dot = KiCadGridRenderer.get_net_color_style("GND")
        self.assertEqual(gnd_wire, (50, 255, 80, 180))
        self.assertEqual(gnd_dot, (60, 255, 90, 240))

        pgnd_wire, pgnd_dot = KiCadGridRenderer.get_net_color_style("PGND")
        self.assertEqual(pgnd_wire, (50, 255, 80, 180))
        self.assertEqual(pgnd_dot, (60, 255, 90, 240))

        # Power nets -> Coral Red
        pwr_wire, pwr_dot = KiCadGridRenderer.get_net_color_style("+12V")
        self.assertEqual(pwr_wire, (255, 80, 80, 180))
        self.assertEqual(pwr_dot, (255, 100, 100, 240))

        vcc_wire, vcc_dot = KiCadGridRenderer.get_net_color_style("VCC")
        self.assertEqual(vcc_wire, (255, 80, 80, 180))
        self.assertEqual(vcc_dot, (255, 100, 100, 240))

        # Signal nets -> Golden Yellow
        sig_wire, sig_dot = KiCadGridRenderer.get_net_color_style("PWM_OUT")
        self.assertEqual(sig_wire, (255, 215, 0, 180))
        self.assertEqual(sig_dot, (255, 225, 50, 240))

    def test_component_courtyard_masking(self):
        """Verifies that component courtyards / bounding boxes are extracted and masked out of grid lines."""
        renderer = KiCadGridRenderer()
        boxes = renderer.extract_component_bounding_boxes(SMPS_PCB, side="top")
        self.assertEqual(len(boxes), 44, "Expected exactly 44 masked component bounding boxes on SMPS board")

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            out_png = tmp.name

        try:
            res = render_pcb_with_grid(
                pcb_path=SMPS_PCB,
                output_path=out_png,
                side="top",
                preset="smd",
                width=800,
                height=600,
                show_ratsnest=True
            )
            self.assertEqual(res["status"], "success")
            self.assertEqual(res.get("components_masked"), 44)
            self.assertTrue(os.path.exists(out_png))
        finally:
            if os.path.exists(out_png):
                os.remove(out_png)

    def test_fallback_unrouted_nets_kicad10_multiline(self):
        with patch.dict(os.environ, {"RAYLAB_NO_KICAD_PY_DELEGATE": "1"}):
            renderer = KiCadGridRenderer()
            unrouted, track_count, unconnected_count = renderer.get_unrouted_nets(SMPS_ROUTED_PCB)
            self.assertGreater(track_count, 100)
            self.assertEqual(len(unrouted), 0)
            self.assertEqual(unconnected_count, 0)




class TestCatalystMCPServerTools(unittest.TestCase):
    """Tests CatalystMCPServer JSON-RPC tool dispatch for the 3 new PCB tools."""

    def setUp(self):
        self.server = CatalystMCPServer(profile="all")

    def test_tools_registered(self):
        self.assertIn("catalyst_pcb_render", self.server.tools)
        self.assertIn("catalyst_pcb_inspect", self.server.tools)
        self.assertIn("catalyst_pcb_stage", self.server.tools)

    def test_mcp_inspect_pcb_rpc(self):
        req = {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {
                "name": "catalyst_pcb_inspect",
                "arguments": {
                    "pcb_path": ADAPTER_PCB,
                    "include_drc": False
                }
            }
        }
        resp = self.server.handle_request(req)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["id"], 101)
        self.assertIn("result", resp)
        text_content = resp["result"]["content"][0]["text"]
        self.assertIn("KiCad PCB Inspection", text_content)
        self.assertIn("U16", text_content)

    def test_mcp_stage_pcb_rpc(self):
        with tempfile.NamedTemporaryFile(suffix=".kicad_pcb", delete=False) as tmp:
            tmp_board = tmp.name
        shutil.copyfile(ADAPTER_PCB, tmp_board)

        try:
            req = {
                "jsonrpc": "2.0",
                "id": 102,
                "method": "tools/call",
                "params": {
                    "name": "catalyst_pcb_stage",
                    "arguments": {
                        "pcb_path": tmp_board,
                        "placements": [{"reference": "U16", "x": 5.0, "y": 5.0, "rotation": 0.0}],
                        "snap_grid": 1.0
                    }
                }
            }
            resp = self.server.handle_request(req)
            self.assertIsNotNone(resp)
            self.assertEqual(resp["id"], 102)
            text_content = resp["result"]["content"][0]["text"]
            self.assertIn("KiCad PCB Batch Stager", text_content)
            self.assertIn("Placed / Transformed", text_content)
        finally:
            if os.path.exists(tmp_board):
                os.remove(tmp_board)

    def test_mcp_render_pcb_rpc(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_png = tmp.name

        try:
            req = {
                "jsonrpc": "2.0",
                "id": 103,
                "method": "tools/call",
                "params": {
                    "name": "catalyst_pcb_render",
                    "arguments": {
                        "pcb_path": ADAPTER_PCB,
                        "output_path": tmp_png,
                        "side": "top",
                        "preset": "smd",
                        "width": 800,
                        "height": 600
                    }
                }
            }
            resp = self.server.handle_request(req)
            self.assertIsNotNone(resp)
            self.assertEqual(resp["id"], 103)
            text_content = resp["result"]["content"][0]["text"]
            self.assertIn("KiCad PCB Grid & Ruler Render", text_content)
            self.assertIn("Dimensions", text_content)
            self.assertTrue(os.path.exists(tmp_png))
        finally:
            if os.path.exists(tmp_png):
                os.remove(tmp_png)

    def test_mcp_render_pcb_ratsnest_rpc(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_png = tmp.name

        try:
            req = {
                "jsonrpc": "2.0",
                "id": 104,
                "method": "tools/call",
                "params": {
                    "name": "catalyst_pcb_render",
                    "arguments": {
                        "pcb_path": SMPS_PCB,
                        "output_path": tmp_png,
                        "side": "top",
                        "preset": "smd",
                        "width": 800,
                        "height": 600,
                        "show_ratsnest": True
                    }
                }
            }
            resp = self.server.handle_request(req)
            self.assertIsNotNone(resp)
            self.assertEqual(resp["id"], 104)
            text_content = resp["result"]["content"][0]["text"]
            self.assertIn("KiCad PCB Grid & Ruler Render", text_content)
            self.assertIn("Ratsnest", text_content)
            self.assertTrue(os.path.exists(tmp_png))
        finally:
            if os.path.exists(tmp_png):
                os.remove(tmp_png)


if __name__ == "__main__":
    unittest.main()
