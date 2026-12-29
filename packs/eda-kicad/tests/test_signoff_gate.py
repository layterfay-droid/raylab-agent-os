#!/usr/bin/env python3
"""
test_signoff_gate.py - Unit & live regression tests for kicad_signoff_gate.py and DrcAuditor parity.
"""

import os
import sys
import json
import shutil
import tempfile
import unittest
import subprocess

EDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if EDA_DIR not in sys.path:
    sys.path.insert(0, EDA_DIR)

import kicad_signoff_gate as gate
from kicad_drc_auditor import DrcAuditor

SMPS_DIR = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525")
SMPS_PCB = os.path.join(SMPS_DIR, "SMPS_SG3525_diy_compact_routed.kicad_pcb")
SMPS_SCH = os.path.join(SMPS_DIR, "SMPS_SG3525.kicad_sch")


def _issue_codes(gate_res):
    return {it["code"] for it in gate_res.get("issues", [])}


def _make_pad(ref, pin, net, x, y, lib="Resistor_THT:R_Axial", sx=1.6, sy=1.6):
    return {
        "ref": ref, "fp_lib": lib, "pin": pin, "type": "thru_hole", "shape": "circle",
        "x": x, "y": y, "sx": sx, "sy": sy, "rot": 0.0, "net": net,
    }


def _make_synthetic_clean_pcb():
    r1_p1 = _make_pad("R1", "1", "/+33V", 10.0, 20.0)
    r1_p2 = _make_pad("R1", "2", "/TL_REF", 20.0, 20.0)
    r2_p1 = _make_pad("R2", "1", "/TL_REF", 30.0, 20.0)
    r2_p2 = _make_pad("R2", "2", "/SGND", 40.0, 20.0)
    u5_p1 = _make_pad("U5", "1", "/TL_REF", 25.0, 30.0, lib="Package_TO_SOT_THT:TO-92_Inline")
    u5_p2 = _make_pad("U5", "2", "/SGND", 26.27, 30.0, lib="Package_TO_SOT_THT:TO-92_Inline")
    u5_p3 = _make_pad("U5", "3", "/OPTO_CATH", 27.54, 30.0, lib="Package_TO_SOT_THT:TO-92_Inline")
    j2_p1 = _make_pad("J2", "1", "/+33V", 5.0, 12.0, lib="Connector_PinHeader_2.54mm:PinHeader_1x02")
    j2_p2 = _make_pad("J2", "2", "/OPTO_CATH", 5.0, 14.54, lib="Connector_PinHeader_2.54mm:PinHeader_1x02")
    return {
        "nets": {"1": "/+33V", "2": "/TL_REF", "3": "/SGND", "4": "/OPTO_CATH"},
        "edge_bbox": (0.0, 0.0, 80.0, 60.0),
        "zones": [{
            "name": "ISO_TRENCH_6MM", "layers": ["F.Cu", "B.Cu"],
            "is_keepout": True, "bbox": (50.0, 0.0, 56.0, 60.0),
        }],
        "footprints": {
            "R1": {"ref": "R1", "val": "10k", "lib": "Resistor_THT:R_Axial", "x": 15.0, "y": 20.0, "rot": 0.0, "path": "/aaa", "fab": (11.0, 18.0, 19.0, 22.0), "crtyd": (10.5, 17.5, 19.5, 22.5), "pads": [r1_p1, r1_p2]},
            "R2": {"ref": "R2", "val": "1k", "lib": "Resistor_THT:R_Axial", "x": 35.0, "y": 20.0, "rot": 0.0, "path": "/bbb", "fab": (31.0, 18.0, 39.0, 22.0), "crtyd": (30.5, 17.5, 39.5, 22.5), "pads": [r2_p1, r2_p2]},
            "U5": {"ref": "U5", "val": "TL431", "lib": "Package_TO_SOT_THT:TO-92_Inline", "x": 25.0, "y": 30.0, "rot": 0.0, "path": "/ccc", "fab": (24.0, 28.0, 28.5, 31.0), "crtyd": (23.5, 27.5, 29.0, 31.5), "pads": [u5_p1, u5_p2, u5_p3]},
            "J2": {"ref": "J2", "val": "OUT", "lib": "Connector_PinHeader_2.54mm:PinHeader_1x02", "x": 5.0, "y": 13.0, "rot": 0.0, "path": "/eee", "fab": (4.0, 11.0, 6.0, 15.5), "crtyd": (3.8, 10.8, 6.2, 15.7), "pads": [j2_p1, j2_p2]},
        },
        "pads": [r1_p1, r1_p2, r2_p1, r2_p2, u5_p1, u5_p2, u5_p3, j2_p1, j2_p2],
        "segments": [
            {"x1": 10.0, "y1": 20.0, "x2": 10.0, "y2": 12.0, "w": 1.5, "layer": "B.Cu", "net": "/+33V", "len": 8.0},
            {"x1": 20.0, "y1": 20.0, "x2": 30.0, "y2": 20.0, "w": 1.0, "layer": "B.Cu", "net": "/TL_REF", "len": 10.0},
            {"x1": 30.0, "y1": 20.0, "x2": 25.0, "y2": 30.0, "w": 1.0, "layer": "B.Cu", "net": "/TL_REF", "len": 11.18},
            {"x1": 40.0, "y1": 20.0, "x2": 40.0, "y2": 35.0, "w": 1.5, "layer": "B.Cu", "net": "/SGND", "len": 15.0},
            {"x1": 60.0, "y1": 10.0, "x2": 70.0, "y2": 10.0, "w": 1.6, "layer": "B.Cu", "net": "/AC1", "len": 10.0},
            {"x1": 60.0, "y1": 15.0, "x2": 70.0, "y2": 15.0, "w": 1.6, "layer": "B.Cu", "net": "/AC2", "len": 10.0},
        ],
        "vias": [
            {"x": 45.0, "y": 45.0, "size": 2.2, "drill": 1.0, "net": "/SGND"},
        ],
    }


class TestDrcAuditorParity(unittest.TestCase):
    def test_parse_drc_json_counts_parity_when_enabled(self):
        auditor = DrcAuditor()
        raw = {
            "violations": [],
            "unconnected_items": [],
            "schematic_parity": [
                {"type": "net_conflict", "severity": "warning", "description": "mismatch", "items": []}
            ],
        }
        r_off = auditor.parse_drc_json(raw, schematic_parity=False)
        self.assertEqual(r_off["status"], "pass")
        self.assertEqual(r_off["schematic_parity_errors"], 1)

        r_on = auditor.parse_drc_json(raw, schematic_parity=True)
        self.assertEqual(r_on["status"], "fail")
        self.assertEqual(r_on["schematic_parity_errors"], 1)
        self.assertEqual(r_on["total_errors"], 1)
        self.assertTrue(r_on["critical_errors"][0]["type"].startswith("schematic_parity:"))


class TestSignoffGateSynthetic(unittest.TestCase):
    def test_g2_clean_pass(self):
        pcb = _make_synthetic_clean_pcb()
        sch = {
            "components": {
                "R1": {"ref": "R1", "val": "10k", "footprint": "", "path": "/aaa", "uuid": "aaa"},
                "R2": {"ref": "R2", "val": "1k", "footprint": "", "path": "/bbb", "uuid": "bbb"},
                "U5": {"ref": "U5", "val": "TL431", "footprint": "", "path": "/ccc", "uuid": "ccc"},
                "J2": {"ref": "J2", "val": "OUT", "footprint": "", "path": "/eee", "uuid": "eee"},
            },
            "nets": {
                "/+33V": [
                    {"ref": "R1", "pin": "1", "pintype": "passive", "pinfunction": ""},
                    {"ref": "J2", "pin": "1", "pintype": "passive", "pinfunction": ""},
                ],
                "/OPTO_CATH": [
                    {"ref": "U5", "pin": "3", "pintype": "passive", "pinfunction": "K_3"},
                    {"ref": "J2", "pin": "2", "pintype": "passive", "pinfunction": ""},
                ],
                "/TL_REF": [
                    {"ref": "R1", "pin": "2", "pintype": "passive", "pinfunction": ""},
                    {"ref": "R2", "pin": "1", "pintype": "passive", "pinfunction": ""},
                    {"ref": "U5", "pin": "1", "pintype": "passive", "pinfunction": "REF_1"},
                ],
                "/SGND": [
                    {"ref": "R2", "pin": "2", "pintype": "passive", "pinfunction": ""},
                    {"ref": "U5", "pin": "2", "pintype": "passive", "pinfunction": "A_2"},
                ],
            },
        }
        waived = []
        res = gate.evaluate_g2(pcb, sch, {}, waived)
        self.assertEqual(res["status"], "PASS")
        self.assertEqual(res["issues"], [])

    def test_g2_catches_floating_passive_and_bad_tl431(self):
        pcb = _make_synthetic_clean_pcb()
        pcb["footprints"]["R1"]["pads"][0]["net"] = "unconnected-(R1-Pad1)"
        pcb["pads"][0]["net"] = "unconnected-(R1-Pad1)"
        waived = []
        res = gate.evaluate_g2(pcb, None, {}, waived)
        self.assertEqual(res["status"], "FAIL")
        codes = _issue_codes(res)
        self.assertIn("G2_FLOATING_PASSIVE", codes)
        self.assertIn("G2_TL431_TOPOLOGY", codes)

    def test_g2_catches_unassigned_passive_pad(self):
        pcb = _make_synthetic_clean_pcb()
        pcb["footprints"]["R1"]["pads"][0]["net"] = ""
        pcb["pads"][0]["net"] = ""
        res = gate.evaluate_g2(pcb, None, {}, [])
        self.assertEqual(res["status"], "FAIL")
        self.assertIn("G2_FLOATING_PASSIVE", _issue_codes(res))
        self.assertTrue(any("R1.1 (<unassigned>)" in p for p in res["metrics"]["floating_passives_pcb"]))

    def test_g3_fab_mode_alias_parity(self):
        pcb = _make_synthetic_clean_pcb()
        pcb["segments"].append({"x1": 10.0, "y1": 20.0, "x2": 20.0, "y2": 30.0, "w": 1.0, "layer": "F.Cu", "net": "/SIG_A", "len": 14.1})
        for alias in ("FAB-1L-J", "FAB_1L_J", "Fab-1L+J", "B+J", "BJ", "1L+J", "1L-J"):
            res = gate.evaluate_g3(pcb, alias, 2.5, False, 5.0, None, set(), {}, [])
            self.assertEqual(res["status"], "FAIL", f"Alias {alias} did not enforce Fab-1L+J checks")
            self.assertIn("G3_FCU_PAD_LANDING", _issue_codes(res), f"Alias {alias} missed G3_FCU_PAD_LANDING")

    def test_g3_clean_and_waiver_enforcement(self):
        pcb = _make_synthetic_clean_pcb()
        waived = []
        res = gate.evaluate_g3(pcb, "B+J", 2.5, False, 5.0, None, set(), {}, waived)
        self.assertEqual(res["status"], "PASS")

        # Introduce bare HV breach: 15.0 - 10.0 - 1.6 = 3.4 -> move AC2 to y=13.0 => gap = 1.4 mm
        pcb["segments"][-1]["y1"] = 13.0
        pcb["segments"][-1]["y2"] = 13.0
        res_fail = gate.evaluate_g3(pcb, "B+J", 2.5, False, 5.0, None, set(), {}, [])
        self.assertEqual(res_fail["status"], "FAIL")
        self.assertIn("G3_HV_CLEARANCE", _issue_codes(res_fail))

        # Coated relaxes threshold to 0.8 mm -> PASS
        res_coated = gate.evaluate_g3(pcb, "B+J", 2.5, True, 5.0, None, set(), {}, [])
        self.assertEqual(res_coated["status"], "PASS")

        # Unapproved waiver is rejected and stays FAIL
        app, rej = gate._parse_waivers(["G3_HV_CLEARANCE: looks fine"])
        self.assertEqual(len(rej), 1)
        res_rej = gate.evaluate_g3(pcb, "B+J", 2.5, False, 5.0, None, set(), app, [])
        self.assertEqual(res_rej["status"], "FAIL")

        # Approved by owner waiver passes and logs waiver
        app_ok, rej_ok = gate._parse_waivers(["G3_HV_CLEARANCE: bench prototype only (approved by owner)"])
        self.assertEqual(len(rej_ok), 0)
        waived_log = []
        res_waived = gate.evaluate_g3(pcb, "B+J", 2.5, False, 5.0, None, set(), app_ok, waived_log)
        self.assertEqual(res_waived["status"], "PASS")
        self.assertEqual(len(waived_log), 1)
        self.assertEqual(waived_log[0]["code"], "G3_HV_CLEARANCE")

    def test_g3_catches_trench_tab_crossing_pad_landing_and_via_under_body(self):
        pcb = _make_synthetic_clean_pcb()
        # Add trench crossing + F.Cu crossing + F.Cu pad landing + tiny via + via under R1 F.Fab
        pcb["segments"].append({"x1": 48.0, "y1": 40.0, "x2": 58.0, "y2": 40.0, "w": 1.0, "layer": "B.Cu", "net": "/SIG_A", "len": 10.0})
        pcb["segments"].append({"x1": 10.0, "y1": 20.0, "x2": 20.0, "y2": 30.0, "w": 1.0, "layer": "F.Cu", "net": "/SIG_A", "len": 14.1})
        pcb["segments"].append({"x1": 20.0, "y1": 20.0, "x2": 10.0, "y2": 30.0, "w": 1.0, "layer": "F.Cu", "net": "/SIG_B", "len": 14.1})
        pcb["vias"].append({"x": 15.0, "y": 20.0, "size": 1.0, "drill": 0.4, "net": "/SIG_A"})
        # R1 F.Fab expanded to >= 60 mm² to simulate flush body
        pcb["footprints"]["R1"]["fab"] = (5.0, 10.0, 25.0, 30.0)
        # Add TO-220 with track overlapping its tab side
        q1_p = _make_pad("Q1", "1", "/GATE_HS_R", 65.0, 50.0, lib="Package_TO_SOT_THT:TO-220-3_Vertical")
        pcb["footprints"]["Q1"] = {
            "ref": "Q1", "val": "IRF740", "lib": "Package_TO_SOT_THT:TO-220-3_Vertical",
            "x": 65.0, "y": 50.0, "rot": 0.0, "path": "/ddd",
            "fab": (62.0, 46.8, 72.0, 51.2), "crtyd": (61.8, 46.6, 72.2, 51.5), "pads": [q1_p],
        }
        pcb["segments"].append({"x1": 60.0, "y1": 46.5, "x2": 74.0, "y2": 46.5, "w": 1.5, "layer": "B.Cu", "net": "/PGND", "len": 14.0})

        res = gate.evaluate_g3(pcb, "B+J", 2.5, False, 5.0, None, set(), {}, [])
        self.assertEqual(res["status"], "FAIL")
        codes = _issue_codes(res)
        self.assertIn("G3_ISOLATION_TRENCH_BREACH", codes)
        self.assertIn("G3_FCU_CROSSING", codes)
        self.assertIn("G3_FCU_PAD_LANDING", codes)
        self.assertIn("G3_VIA_SIZE", codes)
        self.assertIn("G3_VIA_UNDER_BODY", codes)
        self.assertIn("G3_HEATSINK_TAB_KEEPOUT", codes)

    def test_g4_missing_pcb_fails_closed(self):
        res = gate.run_signoff_gate("/tmp/does_not_exist_12345.kicad_pcb")
        self.assertEqual(res["overall_status"], "FAIL")
        self.assertIn("G4_PCB_NOT_FOUND", _issue_codes(res["gates"]["G4"]))


class TestSignoffGateLiveRegression(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(SMPS_PCB) and os.path.exists(SMPS_SCH), "SMPS regression fixtures missing")
    def test_live_smps_without_schematic_fails_g1_g2_g3(self):
        res = gate.run_signoff_gate(SMPS_PCB)
        self.assertEqual(res["overall_status"], "FAIL")
        self.assertIn("G1_MISSING_SCHEMATIC", _issue_codes(res["gates"]["G1"]))
        self.assertIn("G2_FLOATING_PASSIVE", _issue_codes(res["gates"]["G2"]))
        floating = res["gates"]["G2"]["metrics"]["floating_passives_pcb"]
        for expected in ("R_fb1.2", "R_fb2.2", "R_loop1.1", "C_loop1.1"):
            self.assertTrue(any(p.startswith(expected + " ") for p in floating), f"Missing {expected} in {floating}")
        self.assertIn("G3_HV_CLEARANCE", _issue_codes(res["gates"]["G3"]))
        self.assertLess(res["gates"]["G3"]["metrics"]["min_bcu_hv_seg_gap_mm"], 2.5)

    @unittest.skipUnless(os.path.exists(SMPS_PCB) and os.path.exists(SMPS_SCH), "SMPS regression fixtures missing")
    def test_live_smps_with_schematic_catches_parity_uuid_floating_hv(self):
        res = gate.run_signoff_gate(SMPS_PCB, schematic_path=SMPS_SCH)
        self.assertEqual(res["overall_status"], "FAIL")
        g1_codes = _issue_codes(res["gates"]["G1"])
        self.assertIn("G1_SCHEMATIC_PARITY", g1_codes)
        self.assertIn("G1_UUID_UNLINKED", g1_codes)
        self.assertIn("G1_ERC_ERRORS", g1_codes)
        self.assertEqual(res["gates"]["G1"]["metrics"]["erc_errors"], 3)
        self.assertEqual(res["gates"]["G1"]["metrics"]["uuid_linked_count"], 0)
        self.assertGreater(res["gates"]["G1"]["metrics"]["schematic_parity_errors"], 0)
        g2_codes = _issue_codes(res["gates"]["G2"])
        self.assertIn("G2_FLOATING_PASSIVE", g2_codes)
        self.assertIn("G2_REF_MISMATCH", g2_codes)
        g3_codes = _issue_codes(res["gates"]["G3"])
        self.assertIn("G3_HV_CLEARANCE", g3_codes)
        self.assertAlmostEqual(res["gates"]["G3"]["metrics"]["min_bcu_hv_seg_gap_mm"], 0.752, places=2)
        self.assertAlmostEqual(res["gates"]["G3"]["metrics"]["min_bcu_hv_to_hv_gap_mm"], 0.806, places=2)


if __name__ == "__main__":
    unittest.main()
