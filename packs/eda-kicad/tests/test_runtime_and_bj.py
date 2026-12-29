#!/usr/bin/env python3
"""
test_runtime_and_bj.py - Verification tests for System Upgrade v2:
1. ABI-safe KiCad Python 3.12 runtime (`eda/bin/kicad-py` + `kicad_runtime.py`).
2. Safe import of all 6 EDA scripts under host Python 3.14 (zero exit-139 segfault).
3. 4-way net classification (HV_Primary, Power incl. PGND/SGND/+33V, GateDrive, Signal).
4. Mode B+J (`B+J` / `BJ` / `FAB_1L_J`) DSN rule injection, via-padstack resize without
   rename, omission of `(autoroute_settings ...)`, and proxy B+J DSN export with keepouts.
5. Fail-closed G4 DRC handling (auditor exception / DRC errors / unconnected / parity).
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SCRIPTS_DIR = os.path.expanduser("~/.gemini/scripts")
CATALYST_DIR = os.path.join(SCRIPTS_DIR, "catalyst")
EDA_DIR = os.path.join(CATALYST_DIR, "eda")
for p in (SCRIPTS_DIR, CATALYST_DIR, EDA_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalyst.eda import kicad_runtime
from catalyst.eda.kicad_autoroute_pipeline import (
    AutoroutePipeline,
    classify_nets,
    classify_nets_4way,
    inject_dsn_rules,
    normalize_fab_mode,
)

STAGED_SMPS_PCB = os.path.expanduser("~/.gemini/antigravity/scratch/kicad_esp32_s3/3525/SMPS_SG3525_diy_compact_staged.kicad_pcb")


class TestKiCadRuntime(unittest.TestCase):
    def test_find_kicad_python_binary(self):
        py = kicad_runtime.find_kicad_python()
        self.assertIsNotNone(py)
        self.assertTrue(os.path.isfile(py))
        self.assertTrue(os.access(py, os.X_OK))

    def test_kicad_py_imports_pcbnew_cleanly(self):
        res = kicad_runtime.run_pcbnew_python(
            code="import sys, pcbnew; print(sys.version_info[:2], pcbnew.Version())",
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("(3, 12)", res.stdout)
        self.assertIn("10.0", res.stdout)

    def test_safe_import_never_segfaults_on_host_python(self):
        mod, ok = kicad_runtime.safe_import_pcbnew()
        if sys.version_info[:2] == (3, 12):
            self.assertTrue(ok)
            self.assertIsNotNone(mod)
        else:
            self.assertFalse(ok)
            self.assertIsNone(mod)

    def test_all_six_eda_scripts_import_cleanly_under_system_python(self):
        modules = [
            "catalyst.eda.kicad_board_stager",
            "catalyst.eda.kicad_grid_renderer",
            "catalyst.eda.kicad_inspector",
            "catalyst.eda.kicad_netlist_placer",
            "catalyst.eda.kicad_stager_batch",
            "catalyst.eda.kicad_autoroute_pipeline",
        ]
        code = (
            f"import sys; sys.path.insert(0, {SCRIPTS_DIR!r}); "
            + "; ".join(f"import {m}" for m in modules)
            + "; print('ALL_IMPORTED_OK')"
        )
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, msg=f"rc={res.returncode} stderr={res.stderr}")
        self.assertIn("ALL_IMPORTED_OK", res.stdout)

    def test_kicad_py_imports_catalyst_eda_package_without_pillow_crash(self):
        code = (
            f"import sys; sys.path.insert(0, {SCRIPTS_DIR!r}); "
            "from catalyst.eda.kicad_board_stager import BoardStager; "
            "from catalyst.eda.kicad_netlist_placer import KiCadNetlistPlacer; "
            "import catalyst.eda.kicad_grid_renderer as gr; "
            "print('PKG_OK', gr.PIL_AVAILABLE)"
        )
        res = kicad_runtime.run_pcbnew_python(code=code, timeout=30)
        self.assertEqual(res.returncode, 0, msg=f"rc={res.returncode} stderr={res.stderr}")
        self.assertIn("PKG_OK", res.stdout)


class TestNetClassesAndModeBJ(unittest.TestCase):
    SAMPLE_DSN = """(pcb /tmp/test.dsn
  (resolution um 10)
  (unit um)
  (structure
    (layer F.Cu (type signal) (property (index 0)))
    (layer B.Cu (type signal) (property (index 1)))
    (boundary (path pcb 0 0 0 10000 10000))
    (via "Via[0-1]_600:300_um")
    (rule
      (width 200)
      (clearance 200)
      (clearance 50 (type smd_smd))
    )
  )
  (library
    (padstack "Via[0-1]_600:300_um"
      (shape (circle F.Cu 600))
      (shape (circle B.Cu 600))
      (attach off)
    )
  )
  (network
    (net /AC1 (pins J1-1 VDS1-1))
    (net /PGND (pins Q2-3 C5-2))
    (net /SGND (pins U5-2 J2-2))
    (net /+33V (pins L1-2 J2-1))
    (net /OUTA (pins IC1-11 C_gdt1-1))
    (net /FB_CTRL (pins IC1-1 U4-3))
    (net "unconnected-(IC1-SYNC-Pad3)" (pins IC1-3))
    (class kicad_default /AC1 /PGND /SGND /+33V /OUTA /FB_CTRL "unconnected-(IC1-SYNC-Pad3)"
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

    def test_fab_mode_aliases(self):
        self.assertEqual(normalize_fab_mode("a"), "A")
        self.assertEqual(normalize_fab_mode("b"), "B")
        for alias in ("B+J", "b+j", "BJ", "FAB_1L_J", "FAB-1L+J"):
            self.assertEqual(normalize_fab_mode(alias), "B+J")
        with self.assertRaises(ValueError):
            normalize_fab_mode("Z9")

    def test_classify_nets_4way_and_backward_compat(self):
        nets = [
            "/AC1", "/DC_BUS", "/VSW", "/T1_PRI1", "/DROP_NODE2", "/HV_NODE", "/MAINS_L",
            "/PGND", "/SGND", "/GND_PWR", "/+33V", "/SEC_AC1", "/RECT_OUT", "/VCC", "/VIN", "/VOUT", "/VBAT",
            "/OUTA", "/GATE_HS", "/GDT_PRI1",
            "/FB_CTRL", "/VREF", "/TL_REF",
            '"unconnected-(IC1-SYNC-Pad3)"',
        ]
        hv, pwr, gt, sig = classify_nets_4way(nets)
        for n in ("/AC1", "/DC_BUS", "/VSW", "/T1_PRI1", "/DROP_NODE2", "/HV_NODE", "/MAINS_L"):
            self.assertIn(n, hv)
        for n in ("/PGND", "/SGND", "/GND_PWR", "/+33V", "/SEC_AC1", "/RECT_OUT", "/VCC", "/VIN", "/VOUT", "/VBAT"):
            self.assertIn(n, pwr)
        for n in ("/OUTA", "/GATE_HS", "/GDT_PRI1"):
            self.assertIn(n, gt)
        for n in ("/FB_CTRL", "/VREF", "/TL_REF"):
            self.assertIn(n, sig)
        self.assertNotIn('\"unconnected-(IC1-SYNC-Pad3)\"', hv + pwr + gt + sig)

        # Legacy 3-tuple signature preserved
        pwr3, gt3, sig3 = classify_nets(nets)
        self.assertIn("/PGND", pwr3)
        self.assertIn("/AC1", pwr3)
        self.assertEqual(gt3, gt)
        self.assertEqual(sig3, sig)

    def test_mode_bj_dsn_rules_and_via_resize_without_rename(self):
        out = inject_dsn_rules(self.SAMPLE_DSN, fab_mode="B+J", hv_clearance_mm=2.5, via_pad_mm=2.2)
        self.assertNotIn("(autoroute_settings", out)
        self.assertIn('(padstack "Via[0-1]_600:300_um"', out)
        self.assertIn("(shape (circle F.Cu 2200))", out)
        self.assertIn("(shape (circle B.Cu 2200))", out)
        self.assertIn("(class HV_Primary /AC1", out)
        self.assertIn("(width 1600)", out)
        self.assertIn("(clearance 2500)", out)
        self.assertIn("(class Power /PGND /SGND /+33V", out)
        self.assertIn("(width 1500)", out)
        self.assertIn("(clearance 1000)", out)
        self.assertIn("(class kicad_default \"unconnected-(IC1-SYNC-Pad3)\"", out)

    def test_mode_bj_proxy_export_adds_keepouts_without_mutating_source(self):
        if not os.path.exists(STAGED_SMPS_PCB):
            self.skipTest(f"Missing {STAGED_SMPS_PCB}")
        before_mtime = os.path.getmtime(STAGED_SMPS_PCB)
        before_size = os.path.getsize(STAGED_SMPS_PCB)
        with tempfile.TemporaryDirectory() as td:
            dsn_path = os.path.join(td, "bj_test.dsn")
            pipe = AutoroutePipeline()
            ok = pipe.export_dsn(
                STAGED_SMPS_PCB,
                dsn_path,
                fab_mode="B+J",
                isolation_trench_x=(129.2, 135.2),
                heatsink_tab_keepouts=[(99.5, 50.0, 128.5, 54.9)],
            )
            self.assertTrue(ok)
            with open(dsn_path, encoding="utf-8") as f:
                text = f.read()
            self.assertIn("(via_keepout", text)
            self.assertIn("(keepout ", text)
            self.assertIn("(shape (circle F.Cu 2200))", text)
            self.assertIn("(class HV_Primary ", text)
            self.assertIn("(clearance 2500)", text)
            self.assertNotIn("(autoroute_settings", text)
        self.assertEqual(os.path.getmtime(STAGED_SMPS_PCB), before_mtime)
        self.assertEqual(os.path.getsize(STAGED_SMPS_PCB), before_size)


class TestFailClosedG4(unittest.TestCase):
    def test_auditor_exception_fails_closed(self):
        pipe = AutoroutePipeline()
        pipe.auditor = MagicMock()
        pipe.auditor.audit_pcb.side_effect = RuntimeError("boom")
        with tempfile.TemporaryDirectory() as td:
            pcb = os.path.join(td, "dummy.kicad_pcb")
            with open(pcb, "w", encoding="utf-8") as f:
                f.write("(kicad_pcb)")
            res = pipe._run_fail_closed_drc(pcb, td, "dummy")
            self.assertEqual(res["status"], "drc_failed")
            self.assertEqual(res["unconnected_nets"], -1)
            self.assertEqual(res["clearance_violations"], -1)
            self.assertEqual(res["schematic_parity_errors"], -1)

    def test_run_pipeline_never_reports_success_on_drc_failure_or_errors(self):
        pipe = AutoroutePipeline()
        with tempfile.TemporaryDirectory() as td:
            pcb = os.path.join(td, "b.kicad_pcb")
            out_pcb = os.path.join(td, "b_out.kicad_pcb")
            with open(pcb, "w", encoding="utf-8") as f:
                f.write("(kicad_pcb)")
            with open(out_pcb, "w", encoding="utf-8") as f:
                f.write("(kicad_pcb)")

            def fake_export(src, dst, **kwargs):
                with open(dst, "w", encoding="utf-8") as f:
                    f.write("(pcb test)")
                return True

            def fake_route(dsn, ses, **kwargs):
                with open(ses, "w", encoding="utf-8") as f:
                    f.write("(session test)")
                return {"ses_size_bytes": 14, "elapsed_seconds": 0.1}

            def fake_import(src, ses, dst, **kwargs):
                with open(dst, "w", encoding="utf-8") as f:
                    f.write("(kicad_pcb)")
                return True

            with patch.object(pipe, "export_dsn", side_effect=fake_export), \
                 patch.object(pipe, "route_locally", side_effect=fake_route), \
                 patch.object(pipe, "import_ses", side_effect=fake_import), \
                 patch.object(pipe, "compute_metrics", return_value={"unrouted_nets": 0, "completion_rate_pct": 0.0}), \
                 patch("catalyst.eda.kicad_autoroute_pipeline.find_local_freerouting", return_value=["/bin/true"]):

                # Case 1: auditor crash -> drc_failed
                with patch.object(pipe, "_run_fail_closed_drc", return_value={
                    "status": "drc_failed", "unconnected_nets": -1, "clearance_violations": -1,
                    "total_errors": -1, "schematic_parity_errors": -1, "summary": "boom",
                }):
                    r1 = pipe.run_pipeline(pcb, out_pcb, fab_mode="A")
                    self.assertEqual(r1["status"], "drc_failed")

                # Case 2: DRC errors > 0 with 0 unconnected -> drc_error
                with patch.object(pipe, "_run_fail_closed_drc", return_value={
                    "status": "drc_error", "unconnected_nets": 0, "clearance_violations": 2,
                    "total_errors": 2, "schematic_parity_errors": 0, "summary": "2 errors",
                }):
                    r2 = pipe.run_pipeline(pcb, out_pcb, fab_mode="A")
                    self.assertEqual(r2["status"], "drc_error")

                # Case 3: parity errors > 0 -> drc_error
                with patch.object(pipe, "_run_fail_closed_drc", return_value={
                    "status": "drc_error", "unconnected_nets": 0, "clearance_violations": 0,
                    "total_errors": 0, "schematic_parity_errors": 4, "summary": "4 parity",
                }):
                    r3 = pipe.run_pipeline(pcb, out_pcb, fab_mode="A")
                    self.assertEqual(r3["status"], "drc_error")

                # Case 4: unconnected > 0 -> routed_with_unconnected_nets
                with patch.object(pipe, "_run_fail_closed_drc", return_value={
                    "status": "unrouted_nets", "unconnected_nets": 3, "clearance_violations": 0,
                    "total_errors": 0, "schematic_parity_errors": 0, "summary": "3 unconn",
                }):
                    r4 = pipe.run_pipeline(pcb, out_pcb, fab_mode="A")
                    self.assertEqual(r4["status"], "routed_with_unconnected_nets")

                # Case 5: status='fail' with total_errors=0 -> drc_failed (never 'success')
                with patch.object(pipe, "_run_fail_closed_drc", return_value={
                    "status": "fail", "unconnected_nets": 0, "clearance_violations": 0,
                    "total_errors": 0, "schematic_parity_errors": 0, "summary": "custom fail",
                }):
                    r5 = pipe.run_pipeline(pcb, out_pcb, fab_mode="A")
                    self.assertEqual(r5["status"], "drc_failed")


if __name__ == "__main__":
    unittest.main()
