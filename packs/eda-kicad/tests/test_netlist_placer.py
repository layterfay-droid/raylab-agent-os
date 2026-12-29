#!/usr/bin/env python3
"""
test_netlist_placer.py - Unit & Integration Tests for KiCadNetlistPlacer.
Tests:
1. Ingestion of raw / unplaced KiCad board files (.kicad_pcb and .bak).
2. Domain partitioning (primary vs secondary vs isolation bridge).
3. Anchor identification and 1-hop passive net affinity clustering.
4. End-to-end algorithmic placement, HPWL minimization, and collision elimination.
5. Snap grid alignment and board boundary enforcement.
6. CLI execution and JSON output for catalyst_pcb_stage.
"""

import os
import sys
import json
import shutil
import tempfile
import unittest
import subprocess

# Ensure catalyst and eda modules are importable
SCRIPTS_DIR = os.path.expanduser("~/.gemini/scripts")
CATALYST_DIR = os.path.join(SCRIPTS_DIR, "catalyst")
EDA_DIR = os.path.join(CATALYST_DIR, "eda")
for path in (SCRIPTS_DIR, CATALYST_DIR, EDA_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from catalyst.eda.kicad_netlist_placer import KiCadNetlistPlacer, PCBNEW_AVAILABLE, place_pcb_netlist

BAK_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/backups/archive_2026_12/3525_experiments/SMPS_SG3525.kicad_pcb.bak")


class TestKiCadNetlistPlacer(unittest.TestCase):
    """Test suite for netlist-driven algorithmic placement engine."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.test_output = os.path.join(self.temp_dir, "placed_test.kicad_pcb")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @unittest.skipUnless(PCBNEW_AVAILABLE, "Direct KiCadNetlistPlacer requires pcbnew (run under eda/bin/kicad-py)")
    def test_load_board_and_extraction(self):
        """Verifies loading unplaced board from .bak file and extracting all 44 components and nets."""
        placer = KiCadNetlistPlacer()
        placer.load_board(BAK_PCB)

        self.assertEqual(len(placer.components), 44)
        self.assertGreater(len(placer.nets_to_pads), 30)

        # Verify key component refs exist
        self.assertIn("IC1", placer.components)
        self.assertIn("T1", placer.components)
        self.assertIn("Q1", placer.components)
        self.assertIn("Q2", placer.components)
        self.assertIn("J1", placer.components)
        self.assertIn("J2", placer.components)

        ic1 = placer.components["IC1"]
        self.assertEqual(ic1.value, "SG3525")
        self.assertEqual(len(ic1.pads), 16)

    @unittest.skipUnless(PCBNEW_AVAILABLE, "Direct KiCadNetlistPlacer requires pcbnew (run under eda/bin/kicad-py)")
    def test_domain_classification_and_anchors(self):
        """Verifies primary vs secondary partitioning and isolation bridge detection."""
        placer = KiCadNetlistPlacer()
        placer.load_board(BAK_PCB)
        placer.classify_domains_and_anchors()

        # Isolation bridges
        self.assertEqual(placer.components["T1"].domain, "isolation_bridge")
        self.assertEqual(placer.components["U4"].domain, "isolation_bridge")

        # Primary side
        self.assertEqual(placer.components["J1"].domain, "primary")
        self.assertEqual(placer.components["IC1"].domain, "primary")
        self.assertEqual(placer.components["Q1"].domain, "primary")
        self.assertEqual(placer.components["Q2"].domain, "primary")
        self.assertEqual(placer.components["VDS1"].domain, "primary")

        # Secondary side
        self.assertEqual(placer.components["J2"].domain, "secondary")
        self.assertEqual(placer.components["D2"].domain, "secondary")
        self.assertEqual(placer.components["L1"].domain, "secondary")
        self.assertEqual(placer.components["C14"].domain, "secondary")
        self.assertEqual(placer.components["C15"].domain, "secondary")

    @unittest.skipUnless(PCBNEW_AVAILABLE, "Direct KiCadNetlistPlacer requires pcbnew (run under eda/bin/kicad-py)")
    def test_net_affinity_clustering(self):
        """Verifies that 1-hop passives are correctly clustered to their respective anchor pins."""
        placer = KiCadNetlistPlacer()
        placer.load_board(BAK_PCB)
        placer.classify_domains_and_anchors()

        # Gate resistors to switches
        self.assertEqual(placer.components["R13"].cluster_anchor, "Q1")
        self.assertEqual(placer.components["R14"].cluster_anchor, "Q2")

        # Gate drive transformer cap to Tr2
        self.assertEqual(placer.components["C_gdt1"].cluster_anchor, "Tr2")

        # Timing passives to PWM IC
        self.assertEqual(placer.components["C_T1"].cluster_anchor, "IC1")
        self.assertEqual(placer.components["R_T1"].cluster_anchor, "IC1")
        self.assertEqual(placer.components["R_D1"].cluster_anchor, "IC1")
        self.assertEqual(placer.components["C_ss1"].cluster_anchor, "IC1")

        # Secondary feedback passives
        self.assertEqual(placer.components["R_op1"].cluster_anchor, "U4")
        self.assertEqual(placer.components["R_loop1"].cluster_anchor, "U5")

    def test_end_to_end_algorithmic_placement(self):
        """Tests full placement workflow from raw .bak to collision-free placed PCB."""
        res = place_pcb_netlist(
            pcb_path=BAK_PCB,
            output_path=self.test_output,
            compact=True,
            snap_grid=1.0,
            min_clearance_mm=1.0,
            max_iterations=400
        )

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["total_footprints"], 44)
        self.assertEqual(res["placed_footprints"], 44)
        self.assertTrue(os.path.exists(self.test_output))

        # Significant HPWL wirelength reduction
        self.assertGreater(res["initial_hpwl_mm"], 3000.0)
        self.assertLess(res["final_hpwl_mm"], 1600.0)
        self.assertGreaterEqual(res["wirelength_reduction_pct"], 50.0)

        # Zero collisions guarantee
        self.assertEqual(res["collision_count"], 0)
        self.assertEqual(len(res["collisions"]), 0)

        # Grid snapping check
        for p in res["placements"]:
            self.assertAlmostEqual(p["x"] % 1.0, 0.0, places=1)
            self.assertAlmostEqual(p["y"] % 1.0, 0.0, places=1)

    def test_cli_execution_json(self):
        """Verifies command line interface execution and valid JSON output."""
        cli_script = os.path.join(EDA_DIR, "kicad_netlist_placer.py")
        cmd = [
            sys.executable, cli_script,
            BAK_PCB,
            "-o", self.test_output,
            "--compact",
            "--grid", "1.0",
            "--iterations", "300",
            "--json"
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"CLI failed: {proc.stderr}")

        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["total_footprints"], 44)
        self.assertEqual(data["collision_count"], 0)
        self.assertGreater(data["wirelength_reduction_pct"], 50.0)


if __name__ == "__main__":
    unittest.main()
