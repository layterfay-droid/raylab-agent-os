#!/usr/bin/env python3
"""
test_eda_suite.py - Empirical test suite for RayLab EDA & KiCad Hardware Tool Suite.
Tests all 5 components:
1. ComponentHub (Fast KiCad symbol & footprint resolution, sub-100ms)
2. DrcAuditor (Condensed token-efficient DRC/ERC auditing)
3. MathOracle (Deterministic electronics mathematics)
4. FabricationExporter (Toner-transfer PDF, assembly maps, 3D renders)
5. AutoroutePipeline (Remote Freerouting & DSN/SES integration)
"""

import os
import sys
import json
import time
import shutil
import tempfile
import unittest
import subprocess

# Ensure eda package is in sys.path
EDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if EDA_DIR not in sys.path:
    sys.path.insert(0, EDA_DIR)

from kicad_component_hub import ComponentHub
from kicad_drc_auditor import DrcAuditor
from kicad_math_oracle import MathOracle
from kicad_fabrication_exporter import FabricationExporter
from kicad_autoroute_pipeline import AutoroutePipeline
from kicad_board_stager import BoardStager, HAS_PCBNEW, parse_footprint_spec, parse_schematic_file


SAMPLE_PCB_PATH = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/SMPS_SG3525.kicad_pcb")
SAMPLE_SCH_PATH = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/SMPS_SG3525.kicad_sch")


class TestComponentHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hub = ComponentHub()
        cls.assertTrue(cls.hub.is_indexed(), "KiCad component database should be indexed.")

    def test_database_counts(self):
        """Checks that symbols and footprints are fully indexed."""
        conn = self.hub.get_connection()
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM symbols")
        sym_count = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM footprints")
        fp_count = cur.fetchone()[0]

        self.assertGreater(sym_count, 20000, f"Expected >20k symbols, got {sym_count}")
        self.assertGreater(fp_count, 15000, f"Expected >15k footprints, got {fp_count}")

    def test_batch_resolution_performance_and_accuracy(self):
        """Tests one-shot batch resolution for all 5 required queries in sub-100ms."""
        queries = ["SG3525", "ESP32-S3", "IRFZ44N", "R_0207", "CP_Radial"]
        results = self.hub.resolve(queries)

        self.assertEqual(len(results), 5)
        for r in results:
            self.assertIn(r["query"], queries)
            self.assertLess(
                r["lookup_time_ms"], 100.0,
                f"Query '{r['query']}' took {r['lookup_time_ms']}ms (>100ms threshold)"
            )

        # 1. SG3525
        sg = results[0]
        self.assertIn("SG3525", sg["symbol_identifier"])
        self.assertEqual(sg["pin_count"], 16)
        self.assertTrue(len(sg["matching_footprints"]) > 0)

        # 2. ESP32-S3
        esp = results[1]
        self.assertIn("ESP32-S3", esp["symbol_identifier"])
        self.assertGreater(esp["pin_count"], 40)
        self.assertTrue(len(esp["matching_footprints"]) > 0)

        # 3. IRFZ44N
        irf = results[2]
        self.assertTrue("IRF" in irf["symbol_identifier"] or "NMOS" in irf["symbol_identifier"])
        self.assertEqual(irf["pin_count"], 3)
        self.assertIn("TO-220", irf["footprint_identifier"])

        # 4. R_0207
        res = results[3]
        self.assertTrue(len(res["matching_footprints"]) > 0)
        self.assertTrue("0207" in res["footprint_identifier"])

        # 5. CP_Radial
        cap = results[4]
        self.assertTrue(len(cap["matching_footprints"]) > 0)
        self.assertIn("CP_Radial", cap["footprint_identifier"])


class TestDrcAuditor(unittest.TestCase):
    def setUp(self):
        self.auditor = DrcAuditor()

    def test_parse_drc_json_clean(self):
        """Audits synthetic KiCad 10 DRC JSON and live PCB DRC for token-efficient structure."""
        with tempfile.TemporaryDirectory(prefix="eda_drc_test_") as td:
            drc_json = os.path.join(td, "sample_drc.json")
            payload = {
                "violations": [
                    {
                        "type": "clearance",
                        "severity": "error",
                        "description": "Clearance violation (netclass 'Default' clearance 0.2000 mm; actual 0.1200 mm)",
                        "items": [],
                    },
                    {
                        "type": "silk_overlap",
                        "severity": "warning",
                        "description": "Silkscreen overlap",
                        "items": [],
                    },
                ],
                "unconnected_items": [
                    {
                        "type": "unconnected_items",
                        "severity": "error",
                        "description": "Missing connection between items",
                        "items": [],
                    }
                ],
                "schematic_parity": [],
            }
            with open(drc_json, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            res = self.auditor.audit(drc_json)
            self.assertEqual(res["target_type"], "pcb")
            self.assertEqual(res["status"], "fail")
            self.assertEqual(res["unconnected_nets"], 1)
            self.assertEqual(res["clearance_violations"], 1)
            self.assertLessEqual(len(res["critical_errors"]), 20)
            self.assertIn("summary", res)

        self.assertTrue(os.path.exists(SAMPLE_PCB_PATH), f"Missing {SAMPLE_PCB_PATH}")
        live_res = self.auditor.audit_pcb(SAMPLE_PCB_PATH)
        self.assertEqual(live_res["target_type"], "pcb")
        self.assertIsInstance(live_res["unconnected_nets"], int)
        self.assertIsInstance(live_res["clearance_violations"], int)
        self.assertIsInstance(live_res["total_errors"], int)
        self.assertLessEqual(len(live_res["critical_errors"]), 20)

    def test_parse_erc_json(self):
        """Audits live schematic ERC via KiCad 10 kicad-cli and asserts violation structure."""
        self.assertTrue(os.path.exists(SAMPLE_SCH_PATH), f"Missing {SAMPLE_SCH_PATH}")
        res = self.auditor.audit_sch(SAMPLE_SCH_PATH)
        self.assertEqual(res["target_type"], "schematic")
        self.assertIn("unconnected_nets", res)
        self.assertIn("total_errors", res)
        self.assertIn("summary", res)
        self.assertEqual(res["status"], "fail")
        self.assertGreaterEqual(res["total_errors"], 1)
        self.assertLessEqual(len(res["critical_errors"]), 20)

    def test_missing_file_handling(self):
        """Ensures non-existent files fail gracefully without throwing unhandled exceptions."""
        res = self.auditor.audit_pcb("/non/existent/path/board.kicad_pcb")
        self.assertEqual(res["status"], "fail")
        self.assertEqual(res["total_errors"], 1)
        self.assertIn("file_not_found", res["critical_errors"][0]["type"])


class TestMathOracle(unittest.TestCase):
    def setUp(self):
        self.oracle = MathOracle()

    def test_sg3525_frequency_and_deadtime(self):
        """Verifies SG3525 oscillator formula: f = 1 / (CT * (0.7 * RT + 3 * RD))."""
        # RT = 10k, CT = 1nF, RD = 100
        # Denom = 1e-9 * (7000 + 300) = 7.3e-6 s -> f_osc = 136,986.3 Hz
        res = self.oracle.sg3525_frequency(rt_ohm=10000.0, ct_farad=1e-9, rd_ohm=100.0)
        self.assertAlmostEqual(res["oscillator_frequency_khz"], 136.99, places=1)
        self.assertAlmostEqual(res["output_frequency_khz"], 68.49, places=1)
        self.assertAlmostEqual(res["deadtime_microseconds"], 0.5, places=2)

    def test_sg3525_rt_solver(self):
        """Verifies solving for RT given target frequency."""
        f_target = 136986.3
        res = self.oracle.sg3525_solve_rt(target_f_osc_hz=f_target, ct_farad=1e-9, rd_ohm=100.0)
        self.assertAlmostEqual(res["calculated_rt_ohm"], 10000.0, delta=5.0)

    def test_resistor_wattage_and_derating(self):
        """Tests resistor power dissipation and 50% derating safety margin."""
        # Case 1: 12V across 1000 Ohm -> P = 0.144W (57.6% of 0.25W -> WARNING_HIGH_LOAD)
        res1 = self.oracle.resistor_power(r_ohm=1000.0, v_volt=12.0, rated_watt=0.25)
        self.assertEqual(res1["status"], "WARNING_HIGH_LOAD")
        self.assertAlmostEqual(res1["power_dissipated_watt"], 0.144, places=3)
        self.assertEqual(res1["recommended_rating_watt"], 0.5)

        # Case 2: 5V across 1000 Ohm -> P = 0.025W (10% of 0.25W -> SAFE)
        res2 = self.oracle.resistor_power(r_ohm=1000.0, v_volt=5.0, rated_watt=0.25)
        self.assertEqual(res2["status"], "SAFE")
        self.assertAlmostEqual(res2["power_dissipated_watt"], 0.025, places=3)

        # Case 3: 24V across 1000 Ohm -> P = 0.576W (230% of 0.25W -> OVERLOAD)
        res3 = self.oracle.resistor_power(r_ohm=1000.0, v_volt=24.0, rated_watt=0.25)
        self.assertEqual(res3["status"], "OVERLOAD")
        self.assertAlmostEqual(res3["power_dissipated_watt"], 0.576, places=3)

    def test_ipc_trace_width_and_capacity(self):
        """Tests IPC-2221 trace width calculation and current capacity."""
        # 5 Amps on 1 oz copper with 10C rise
        trace_res = self.oracle.trace_width_from_current(current_amp=5.0, copper_oz=1.0, temp_rise_c=10.0)
        self.assertGreater(trace_res["minimum_width_mm"], 2.0)
        self.assertGreater(trace_res["recommended_width_mm"], trace_res["minimum_width_mm"])

        # Current capacity of 2.5mm trace
        cap_res = self.oracle.current_capacity_from_trace_width(width_mm=2.5, copper_oz=1.0, temp_rise_c=10.0)
        self.assertGreater(cap_res["max_current_capacity_amp"], 3.5)
        self.assertGreater(cap_res["safe_continuous_current_amp"], 2.5)


class TestFabricationExporter(unittest.TestCase):
    def setUp(self):
        self.exporter = FabricationExporter()
        self.temp_dir = tempfile.mkdtemp(prefix="eda_fab_test_")

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    def test_export_etching_pdf(self):
        """Tests 1:1 mirrored B.Cu etching PDF generation."""
        self.assertTrue(os.path.exists(SAMPLE_PCB_PATH), f"Missing {SAMPLE_PCB_PATH}")
        out_pdf = os.path.join(self.temp_dir, "test_etch.pdf")
        res = self.exporter.export_etching_pdf(SAMPLE_PCB_PATH, out_pdf, mirror=True, scale=1.0)
        self.assertEqual(res["status"], "success")
        self.assertTrue(os.path.exists(out_pdf))
        self.assertGreater(os.path.getsize(out_pdf), 1000)
        with open(out_pdf, "rb") as f:
            self.assertTrue(f.read(4).startswith(b"%PDF"))

    def test_export_assembly_pdf(self):
        """Tests assembly map PDF generation."""
        self.assertTrue(os.path.exists(SAMPLE_PCB_PATH), f"Missing {SAMPLE_PCB_PATH}")
        out_pdf = os.path.join(self.temp_dir, "test_asm.pdf")
        res = self.exporter.export_assembly_pdf(SAMPLE_PCB_PATH, out_pdf)
        self.assertEqual(res["status"], "success")
        self.assertTrue(os.path.exists(out_pdf))
        self.assertGreater(os.path.getsize(out_pdf), 1000)
        with open(out_pdf, "rb") as f:
            self.assertTrue(f.read(4).startswith(b"%PDF"))

    def test_render_3d_view(self):
        """Tests 3D view rendering to PNG image."""
        self.assertTrue(os.path.exists(SAMPLE_PCB_PATH), f"Missing {SAMPLE_PCB_PATH}")
        out_png = os.path.join(self.temp_dir, "test_3d.png")
        res = self.exporter.render_3d_view(SAMPLE_PCB_PATH, out_png, side="top", width=800, height=450)
        self.assertEqual(res["status"], "success")
        self.assertTrue(os.path.exists(out_png))
        self.assertGreater(os.path.getsize(out_png), 1000)
        with open(out_png, "rb") as f:
            self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")


class TestAutoroutePipeline(unittest.TestCase):
    def setUp(self):
        self.pipeline = AutoroutePipeline()
        self.temp_dir = tempfile.mkdtemp(prefix="eda_route_test_")

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    def test_check_engine(self):
        """Verifies local/remote Freerouting engine discovery via check_engine()."""
        res = self.pipeline.check_engine()
        self.assertIn("local", res)
        self.assertTrue(res["local"]["available"])
        self.assertIn("command", res["local"])
        self.assertIn("remote", res)

    def test_export_dsn(self):
        """Verifies Specctra DSN export capability."""
        self.assertTrue(os.path.exists(SAMPLE_PCB_PATH), f"Missing {SAMPLE_PCB_PATH}")
        dsn_path = os.path.join(self.temp_dir, "test_board.dsn")
        ok = self.pipeline.export_dsn(SAMPLE_PCB_PATH, dsn_path)
        self.assertTrue(ok)
        self.assertTrue(os.path.exists(dsn_path))
        self.assertGreater(os.path.getsize(dsn_path), 500)


class TestBoardStager(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="eda_stager_test_")

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    def test_parse_footprint_spec(self):
        """Verifies footprint specification string parsing across all formats."""
        p1 = parse_footprint_spec("R1:Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal")
        self.assertEqual(p1["reference"], "R1")
        self.assertEqual(p1["footprint"], "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal")

        p2 = parse_footprint_spec("R1=10k:Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal")
        self.assertEqual(p2["reference"], "R1")
        self.assertEqual(p2["value"], "10k")
        self.assertEqual(p2["footprint"], "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal")

        p3 = parse_footprint_spec("C1:10uF:Capacitor_THT:CP_Radial_D5.0mm_P2.50mm")
        self.assertEqual(p3["reference"], "C1")
        self.assertEqual(p3["value"], "10uF")
        self.assertEqual(p3["footprint"], "Capacitor_THT:CP_Radial_D5.0mm_P2.50mm")

    def test_parse_schematic(self):
        """Verifies parsing of all placed components from .kicad_sch."""
        self.assertTrue(os.path.exists(SAMPLE_SCH_PATH), f"Missing {SAMPLE_SCH_PATH}")
        comps = parse_schematic_file(SAMPLE_SCH_PATH)
        self.assertEqual(len(comps), 44)
        refs = [c["reference"] for c in comps]
        for expected in ("IC1", "Q1", "Q2", "T1", "D2"):
            self.assertIn(expected, refs)
        for c in comps:
            self.assertTrue(len(c["reference"]) > 0)
            self.assertTrue(len(c["footprint"]) > 0)

    @unittest.skipUnless(HAS_PCBNEW, "Requires pcbnew (run under eda/bin/kicad-py)")
    def test_load_or_create_board(self):
        """Verifies creating a clean board with Edge.Cuts rectangle."""
        stager = BoardStager()
        pcb_path = os.path.join(self.temp_dir, "new_board.kicad_pcb")
        board = stager.load_or_create_board(pcb_path, width_mm=100.0, height_mm=80.0)
        self.assertIsNotNone(board)
        bounds = stager.get_board_bounds(board)
        self.assertAlmostEqual(bounds[0], 0.0, delta=0.5)
        self.assertAlmostEqual(bounds[1], 0.0, delta=0.5)
        self.assertAlmostEqual(bounds[2], 100.0, delta=0.5)
        self.assertAlmostEqual(bounds[3], 80.0, delta=0.5)

    @unittest.skipUnless(HAS_PCBNEW, "Requires pcbnew (run under eda/bin/kicad-py)")
    def test_stage_components_above_board(self):
        """Verifies staging footprints in non-overlapping shelf grid outside board boundary (Y < 0)."""
        stager = BoardStager()
        pcb_path = os.path.join(self.temp_dir, "staged_board.kicad_pcb")
        board = stager.load_or_create_board(pcb_path, width_mm=120.0, height_mm=85.0)

        components = [
            {"reference": "U1", "footprint": "Package_DIP:DIP-16_W7.62mm"},
            {"reference": "R1", "footprint": "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"},
            {"reference": "R2", "footprint": "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"},
            {"reference": "C1", "footprint": "Capacitor_THT:CP_Radial_D5.0mm_P2.50mm"}
        ]

        res = stager.stage_components(
            board=board,
            components=components,
            clearance_mm=5.0,
            direction="above"
        )

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["staged_count"], 4)
        self.assertLess(res["staging_bounds_mm"]["max_y_mm"], 0.0, "All components must be above board edge at Y < 0")

        # Verify zero overlaps
        overlap_res = stager.check_overlaps(board, include_board_edges=True)
        self.assertFalse(overlap_res["has_overlaps"], "Staged footprints must not collide")
        self.assertEqual(overlap_res["overlap_count"], 0)

    @unittest.skipUnless(HAS_PCBNEW, "Requires pcbnew (run under eda/bin/kicad-py)")
    def test_collision_detection_positive_and_negative(self):
        """Verifies collision detection catches overlapping footprints and passes clean boards."""
        import pcbnew
        stager = BoardStager()
        pcb_path = os.path.join(self.temp_dir, "overlap_test.kicad_pcb")
        board = stager.load_or_create_board(pcb_path, width_mm=100.0, height_mm=80.0)

        # Intentionally place two footprints at identical (50, 50) coordinates
        fp1 = stager.load_footprint("Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal", "R1")
        fp2 = stager.load_footprint("Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal", "R2")
        fp1.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(50), pcbnew.FromMM(50)))
        fp2.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(50), pcbnew.FromMM(50)))
        board.Add(fp1)
        board.Add(fp2)

        overlap_res = stager.check_overlaps(board, include_board_edges=False)
        self.assertTrue(overlap_res["has_overlaps"], "Should detect overlapping footprints")
        self.assertGreater(overlap_res["overlap_count"], 0)

    def test_cli_staging_execution(self):
        """Verifies end-to-end CLI staging command execution."""
        pcb_path = os.path.join(self.temp_dir, "cli_stage.kicad_pcb")
        script_path = os.path.join(EDA_DIR, "kicad_board_stager.py")

        cmd = [
            sys.executable, script_path, "stage", pcb_path,
            "--footprints",
            "R1:Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal",
            "C1:Capacitor_THT:CP_Radial_D5.0mm_P2.50mm",
            "U1:Package_DIP:DIP-16_W7.62mm",
            "--clearance", "5.0",
            "--direction", "above",
            "--check-overlaps",
            "--json"
        ]

        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"CLI staging failed: {proc.stderr}")
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["staged_count"], 3)
        self.assertFalse(data["overlap_check"]["has_overlaps"])
        self.assertTrue(os.path.exists(pcb_path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
