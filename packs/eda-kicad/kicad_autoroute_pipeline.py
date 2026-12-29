#!/usr/bin/env python3
"""
kicad_autoroute_pipeline.py - Production Automated Autorouting Pipeline for KiCad.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Orchestrates:
1. Specctra DSN Export via ABI-safe KiCad Python 3.12 runtime (`kicad_runtime` / `eda/bin/kicad-py`).
2. DSN Net-Class Rule Injection with per-class widths & clearances:
   - Mode A (`A` / `FAB-2L`, Commercial 2-Layer): F.Cu + B.Cu, Vias enabled.
   - Mode B (`B` / `FAB-1L`, DIY 1-Layer Pure): B.Cu only, F.Cu disabled, Vias disabled.
   - Mode B+J (`B+J` / `BJ` / `FAB_1L_J` / `FAB-1L+J`, DIY Single-Sided + Top Jumpers):
     Primary B.Cu etched copper + insulated top-side F.Cu wire jumpers on drillable
     Ø2.2 mm / 1.0 mm vias. Proxy DSN sets THT pads to B.Cu-only SMD, inserts F.Cu pad
     keepouts, courtyard via-keepouts, optional heatsink-tab & isolation-trench keepouts,
     keeps the `"Via[0-1]_600:300_um"` padstack name resized to 2200 um (Freerouting v2.4.1
     quirk), and omits `(autoroute_settings ...)` to avoid the v2.4.1 0-unrouted bug.
   - Separate classes: `HV_Primary` (default 1.6 mm, 2.5 mm bare IPC-2221B B2 clearance),
     `Power` (incl. PGND, SGND, GND_PWR, +33V, SEC_AC*, RECT_OUT, VCC, VIN, VOUT, VBAT),
     `GateDrive`, and `Signal`.
3. Headless Freerouting Engine (local subprocess or remote SSH fallback).
4. Specctra SES Import back into KiCad PCB via `pcbnew.ImportSpecctraSES()` (+ via resize for B+J).
5. Copper zone refill (`--fill-zones`).
6. Fail-closed DRC verification (G4: never fakes `unconnected_nets: 0` on error; checks
   violations, unconnected items, and schematic parity when sibling `.kicad_sch` exists).
7. Optional multimodal grid render overlay via `kicad_grid_renderer.py`.
"""

import argparse
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

try:
    from .kicad_runtime import find_kicad_python, run_pcbnew_python, safe_import_pcbnew
except (ImportError, ValueError):
    try:
        from kicad_runtime import find_kicad_python, run_pcbnew_python, safe_import_pcbnew
    except ImportError:
        def find_kicad_python() -> Optional[str]:
            return None

        def run_pcbnew_python(*args, **kwargs):
            raise RuntimeError("kicad_runtime module is unavailable.")

        def safe_import_pcbnew(suppress_stderr: bool = True):
            return (None, False)

pcbnew, HAS_PCBNEW = safe_import_pcbnew()

try:
    from .kicad_drc_auditor import DrcAuditor
except (ImportError, ValueError):
    try:
        from kicad_drc_auditor import DrcAuditor
    except ImportError:
        DrcAuditor = None

try:
    from .kicad_grid_renderer import render_pcb_with_grid
except (ImportError, ValueError):
    try:
        from kicad_grid_renderer import render_pcb_with_grid
    except ImportError:
        render_pcb_with_grid = None

DEFAULT_REMOTE_HOST = os.environ.get("FREEROUTING_HOST", "")
DEFAULT_REMOTE_USER = os.environ.get("FREEROUTING_USER", os.environ.get("USER", "user"))

DEFAULT_HV_CLEARANCE_MM = 2.5   # IPC-2221B B2 bare external copper, 301-500V
DEFAULT_HV_WIDTH_MM = 1.6
DEFAULT_BJ_VIA_PAD_MM = 2.2
DEFAULT_BJ_VIA_DRILL_MM = 1.0
DEFAULT_BJ_PAD_KO_MARGIN_MM = 0.55
DEFAULT_BJ_CRTYD_MARGIN_SMALL_MM = 0.85
DEFAULT_BJ_CRTYD_MARGIN_LARGE_MM = 1.05
DEFAULT_BJ_EDGE_VIA_MARGIN_MM = 1.70

# Net classification regexes (4-way: HV_Primary, Power, GateDrive, Signal)
RE_UNCONNECTED_NET = re.compile(r'^unconnected-\(', re.IGNORECASE)
RE_HV_NET = re.compile(
    r'^(?:/?(?:AC[12]|DC_BUS|DC_MID|VSW|T1_PRI\d*|DROP_NODE\d*|HV_.*|MAINS.*))$',
    re.IGNORECASE,
)
RE_POWER_NET = re.compile(
    r'^(?:/?\+?\d+(?:\.\d+)?V[A-Z0-9_]*|/?(?:PGND|SGND|GND_PWR|SEC_AC[12]|RECT_OUT|VCC|AUX_VCC|VDD|VSS|VIN|VOUT|VBAT))$',
    re.IGNORECASE,
)
RE_GATE_NET = re.compile(
    r'^(?:/?GATE.*|/?GDT.*|/?OUT[AB]|/?DRV.*)$',
    re.IGNORECASE,
)


def normalize_fab_mode(fab_mode: str) -> str:
    """Normalizes fabrication mode aliases into 'A', 'B', or 'B+J'."""
    raw = (fab_mode or "A").strip().upper().replace("_", "-")
    if raw in ("B+J", "BJ", "FAB-1L-J", "FAB-1L+J", "1L+J", "1L-J"):
        return "B+J"
    if raw in ("B", "FAB-1L", "1L"):
        return "B"
    if raw in ("A", "FAB-2L", "2L"):
        return "A"
    raise ValueError(f"Unsupported fab_mode: {fab_mode!r} (expected 'A', 'B', or 'B+J')")


def find_local_freerouting() -> Optional[List[str]]:
    """Detects available local Freerouting CLI or JAR binary."""
    which_bin = shutil.which("freerouting")
    if which_bin and os.path.exists(which_bin):
        return [which_bin]

    if os.path.exists("/usr/local/bin/freerouting"):
        return ["/usr/local/bin/freerouting"]

    jar_candidates = [
        "/opt/freerouting/freerouting.jar",
        os.path.expanduser("~/.local/share/kicad/10.0/3rdparty/plugins/app.freerouting.kicad-plugin/plugins/jar/freerouting-2.4.1.jar"),
        os.path.expanduser("~/.local/share/kicad/plugins/jar/freerouting.jar"),
    ]
    for jar in jar_candidates:
        if os.path.exists(jar):
            java_bin = shutil.which("java") or "/usr/bin/java"
            if os.path.exists(java_bin):
                return [java_bin, "-Xmx768m", "-jar", jar]

    return None


def classify_nets_4way(
    net_names: List[str],
) -> Tuple[List[str], List[str], List[str], List[str]]:
    """
    Classifies nets into (hv_nets, power_nets, gate_nets, signal_nets).
    Unconnected schematic placeholder nets (`unconnected-(...)`) are excluded here
    so callers can route them into `kicad_default` without forcing HV clearances.
    """
    hv_nets: List[str] = []
    power_nets: List[str] = []
    gate_nets: List[str] = []
    signal_nets: List[str] = []

    for net in net_names:
        clean = net.strip('"')
        if RE_UNCONNECTED_NET.match(clean):
            continue
        if RE_HV_NET.match(clean):
            hv_nets.append(net)
        elif RE_GATE_NET.match(clean):
            gate_nets.append(net)
        elif RE_POWER_NET.match(clean):
            power_nets.append(net)
        else:
            signal_nets.append(net)

    return hv_nets, power_nets, gate_nets, signal_nets


def classify_nets(net_names: List[str]) -> Tuple[List[str], List[str], List[str]]:
    """
    Backward-compatible 3-tuple classifier: (power_nets, gate_nets, signal_nets).
    `power_nets` combines HV_Primary + Power (including PGND, SGND, GND_PWR, +33V, SEC_AC*, etc.).
    """
    hv_nets, pwr_nets, gate_nets, signal_nets = classify_nets_4way(net_names)
    return hv_nets + pwr_nets, gate_nets, signal_nets


def _resize_via_padstack_in_dsn(dsn_content: str, via_pad_um: int) -> str:
    """
    Resizes `"Via[0-1]_600:300_um"` circle diameters WITHOUT renaming the padstack.
    Freerouting v2.4.1 emits 0-byte SES files if the via padstack name is changed.
    Uses balanced-parenthesis scanning so indentation differences cannot corrupt DSN.
    """
    marker = '(padstack "Via[0-1]_600:300_um"'
    start = dsn_content.find(marker)
    if start == -1:
        return dsn_content
    depth = 0
    end = -1
    for i in range(start, len(dsn_content)):
        ch = dsn_content[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end == -1:
        return dsn_content
    block = dsn_content[start:end]
    block_new = re.sub(
        r'(\(circle\s+(?:F\.Cu|B\.Cu)\s+)\d+(\))',
        rf'\g<1>{via_pad_um}\2',
        block,
    )
    return dsn_content[:start] + block_new + dsn_content[end:]


def inject_dsn_rules(
    dsn_content: str,
    fab_mode: str = "A",
    power_width_mm: float = 1.5,
    gate_width_mm: float = 0.5,
    signal_width_mm: Optional[float] = None,
    clearance_mm: Optional[float] = None,
    vias_allowed: Optional[bool] = None,
    hv_width_mm: Optional[float] = None,
    hv_clearance_mm: Optional[float] = None,
    via_pad_mm: float = DEFAULT_BJ_VIA_PAD_MM,
) -> str:
    """
    Injects Specctra DSN rules and per-class net rules according to fabrication mode:
      - A (`FAB-2L`): F.Cu + B.Cu, vias on, PWR 1.5 / Gate 0.5 / Sig 0.3 / cl 0.25 mm;
        HV_Primary 1.6 / cl 2.5 mm (bare IPC-2221B B2 default).
      - B (`FAB-1L`): B.Cu only, F.Cu off, vias off, PWR >=1.5 / Gate >=1.0 / Sig >=1.0 / cl >=1.0 mm;
        HV_Primary >=1.6 / cl 2.5 mm default.
      - B+J (`FAB-1L+J`): Primary B.Cu + top-side F.Cu wire jumpers on Ø2.2/1.0 mm vias.
        Omits `(autoroute_settings ...)` (Freerouting v2.4.1 quirk) and resizes the existing
        `"Via[0-1]_600:300_um"` padstack circles without renaming it.
    """
    mode = normalize_fab_mode(fab_mode)
    if mode == "B+J":
        cl_mm = clearance_mm if clearance_mm is not None else 1.0
        sig_w_mm = signal_width_mm if signal_width_mm is not None else 1.0
        gt_w_mm = max(gate_width_mm, 1.0)
        pwr_w_mm = max(power_width_mm, 1.5)
        hv_w_mm = max(hv_width_mm if hv_width_mm is not None else DEFAULT_HV_WIDTH_MM, 1.6)
        hv_cl_mm = hv_clearance_mm if hv_clearance_mm is not None else DEFAULT_HV_CLEARANCE_MM
        allow_vias = True if vias_allowed is None else bool(vias_allowed)
        f_cu_active = True
        b_cu_active = True
        emit_autoroute_settings = False
    elif mode == "B":
        cl_mm = clearance_mm if clearance_mm is not None else 1.0
        sig_w_mm = signal_width_mm if signal_width_mm is not None else 1.0
        gt_w_mm = max(gate_width_mm, 1.0)
        pwr_w_mm = max(power_width_mm, 1.5)
        hv_w_mm = max(hv_width_mm if hv_width_mm is not None else DEFAULT_HV_WIDTH_MM, 1.6)
        hv_cl_mm = hv_clearance_mm if hv_clearance_mm is not None else DEFAULT_HV_CLEARANCE_MM
        allow_vias = vias_allowed if vias_allowed is not None else False
        f_cu_active = False
        b_cu_active = True
        emit_autoroute_settings = True
    else:  # Mode A
        cl_mm = clearance_mm if clearance_mm is not None else 0.25
        sig_w_mm = signal_width_mm if signal_width_mm is not None else 0.3
        gt_w_mm = gate_width_mm if gate_width_mm is not None else 0.5
        pwr_w_mm = power_width_mm if power_width_mm is not None else 1.5
        hv_w_mm = hv_width_mm if hv_width_mm is not None else DEFAULT_HV_WIDTH_MM
        hv_cl_mm = hv_clearance_mm if hv_clearance_mm is not None else DEFAULT_HV_CLEARANCE_MM
        allow_vias = vias_allowed if vias_allowed is not None else True
        f_cu_active = True
        b_cu_active = True
        emit_autoroute_settings = True

    cl_um = int(round(cl_mm * 1000))
    hv_cl_um = int(round(hv_cl_mm * 1000))
    sig_w_um = int(round(sig_w_mm * 1000))
    gt_w_um = int(round(gt_w_mm * 1000))
    pwr_w_um = int(round(pwr_w_mm * 1000))
    hv_w_um = int(round(hv_w_mm * 1000))
    via_pad_um = int(round(via_pad_mm * 1000))

    # 1. Mode A/B autoroute_settings (explicitly omitted in Mode B+J for Freerouting v2.4.1 compatibility)
    if emit_autoroute_settings:
        via_str = "on" if allow_vias else "off"
        via_costs = 50 if allow_vias else 10000
        f_cu_str = "on" if f_cu_active else "off"
        b_cu_str = "on" if b_cu_active else "off"
        fanout_str = "on" if (mode == "A" and allow_vias) else "off"

        autoroute_settings = f"""
    (autoroute_settings
      (fanout {fanout_str})
      (autoroute on)
      (postroute on)
      (vias {via_str})
      (via_costs {via_costs})
      (plane_via_costs {via_costs})
      (start_ripup_costs 100)
      (layer_rule F.Cu
        (active {f_cu_str})
        (preferred_direction horizontal)
      )
      (layer_rule B.Cu
        (active {b_cu_str})
        (preferred_direction vertical)
      )
    )"""
        if '(via "' in dsn_content:
            dsn_content = re.sub(
                r'(\(via\s+"[^"]+"\))',
                r'\1' + autoroute_settings,
                dsn_content,
                count=1,
            )
        elif '(boundary' in dsn_content:
            dsn_content = re.sub(
                r'(\(boundary[\s\S]*?\n\s*\))',
                r'\1' + autoroute_settings,
                dsn_content,
                count=1,
            )

    # 2. Update global default rule inside (structure ...)
    smd_cl_um = cl_um if mode == "B+J" else min(cl_um, 200)
    structure_rule = f"""    (rule
      (width {sig_w_um})
      (clearance {cl_um})
      (clearance {smd_cl_um} (type smd_smd))
    )"""
    dsn_content = re.sub(
        r'\(rule\s+\(width\s+\d+\)\s+\(clearance\s+\d+\)(?:\s+\(clearance\s+\d+\s+\(type\s+smd_smd\)\))?\s*\)',
        structure_rule.strip(),
        dsn_content,
        count=1,
    )

    # 3. For Mode B+J, resize via padstack circles in-place (DO NOT rename padstack!)
    if mode == "B+J" and allow_vias:
        dsn_content = _resize_via_padstack_in_dsn(dsn_content, via_pad_um)

    # 4. Parse existing class nets under (network ...) and inject 4-way classes + unconnected bucket
    m_class = re.search(r'\(class\s+kicad_default\s+([\s\S]*?)\(circuit', dsn_content)
    if not m_class:
        m_class = re.search(r'\(class\s+\w+\s+([\s\S]*?)\(circuit', dsn_content)

    if m_class:
        all_nets = m_class.group(1).strip().split()
        unconnected_nets = [n for n in all_nets if RE_UNCONNECTED_NET.match(n.strip('"'))]
        hv_nets, power_nets, gate_nets, signal_nets = classify_nets_4way(all_nets)

        via_snippet = (
            '      (circuit\n        (use_via "Via[0-1]_600:300_um")\n      )'
            if allow_vias
            else '      (circuit)'
        )

        new_classes_parts: List[str] = []
        if unconnected_nets:
            new_classes_parts.append(f"""    (class kicad_default {' '.join(unconnected_nets)}
{via_snippet}
      (rule
        (width {sig_w_um})
        (clearance 200)
      )
    )""")

        if hv_nets:
            new_classes_parts.append(f"""    (class HV_Primary {' '.join(hv_nets)}
{via_snippet}
      (rule
        (width {hv_w_um})
        (clearance {hv_cl_um})
      )
    )""")

        if power_nets:
            new_classes_parts.append(f"""    (class Power {' '.join(power_nets)}
{via_snippet}
      (rule
        (width {pwr_w_um})
        (clearance {cl_um})
      )
    )""")

        if gate_nets:
            new_classes_parts.append(f"""    (class GateDrive {' '.join(gate_nets)}
{via_snippet}
      (rule
        (width {gt_w_um})
        (clearance {cl_um})
      )
    )""")

        if signal_nets:
            new_classes_parts.append(f"""    (class Signal {' '.join(signal_nets)}
{via_snippet}
      (rule
        (width {sig_w_um})
        (clearance {cl_um})
      )
    )""")

        new_classes_text = "\n".join(new_classes_parts)
        class_full = re.search(r'\(class\s+\w+[\s\S]*?\n\s*\)\n\s*\)', dsn_content)
        if class_full:
            dsn_content = (
                dsn_content[:class_full.start()]
                + new_classes_text
                + '\n  )'
                + dsn_content[class_full.end():]
            )

    return dsn_content


def _run_pcbnew_export_raw_dsn(
    pcb_path: str,
    raw_dsn_path: str,
    bj_proxy: bool = False,
    via_pad_mm: float = DEFAULT_BJ_VIA_PAD_MM,
    pad_ko_margin_mm: float = DEFAULT_BJ_PAD_KO_MARGIN_MM,
    isolation_trench_x: Optional[Tuple[float, float]] = None,
    heatsink_tab_keepouts: Optional[List[Tuple[float, float, float, float]]] = None,
) -> Dict[str, Any]:
    """
    Exports a raw Specctra DSN using an ABI-safe KiCad Python 3.12 runtime.
    When `bj_proxy=True`, modifies an in-memory copy ONLY (never touches `pcb_path`):
      - Optional heatsink-tab & isolation-trench keepouts (F.Cu + B.Cu)
      - Board-edge via keepout strips (`via_pad_mm/2 + 0.60 mm`)
      - Courtyard via keepouts for every footprint (+0.85 mm small / +1.05 mm large)
      - F.Cu track/via keepout over every real pad (+0.55 mm)
      - Converts pads to B.Cu-only SMD so Freerouting places explicit jumper vias
    """
    cfg = {
        "pcb_path": pcb_path,
        "raw_dsn_path": raw_dsn_path,
        "bj_proxy": bool(bj_proxy),
        "via_pad_mm": float(via_pad_mm),
        "pad_ko_margin_mm": float(pad_ko_margin_mm),
        "isolation_trench_x": list(isolation_trench_x) if isolation_trench_x else None,
        "heatsink_tab_keepouts": [list(b) for b in heatsink_tab_keepouts] if heatsink_tab_keepouts else [],
        "edge_via_margin_mm": max(DEFAULT_BJ_EDGE_VIA_MARGIN_MM, float(via_pad_mm) / 2.0 + 0.60),
        "crtyd_small": DEFAULT_BJ_CRTYD_MARGIN_SMALL_MM,
        "crtyd_large": DEFAULT_BJ_CRTYD_MARGIN_LARGE_MM,
    }

    worker_code = r"""
import json, sys, pcbnew
cfg = json.loads(sys.argv[1])
board = pcbnew.LoadBoard(cfg["pcb_path"])
stats = {"fko_pads": 0, "vko_footprints": 0, "custom_keepouts": 0}

def add_ko(name, x0, y0, x1, y1, no_tracks, no_vias, layers):
    z = pcbnew.ZONE(board)
    z.SetZoneName(name)
    z.SetIsRuleArea(True)
    z.SetDoNotAllowTracks(no_tracks)
    z.SetDoNotAllowVias(no_vias)
    z.SetDoNotAllowZoneFills(no_tracks)
    z.SetDoNotAllowPads(False)
    ls = pcbnew.LSET()
    for lyr in layers:
        ls.AddLayer(lyr)
    z.SetLayerSet(ls)
    ol = z.Outline()
    ol.NewOutline()
    for px, py in [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]:
        ol.Append(pcbnew.FromMM(px), pcbnew.FromMM(py))
    board.Add(z)

if cfg["bj_proxy"]:
    eb = board.GetBoardEdgesBoundingBox()
    bx0, by0 = eb.GetLeft() / 1e6, eb.GetTop() / 1e6
    bx1, by1 = eb.GetRight() / 1e6, eb.GetBottom() / 1e6
    em = cfg["edge_via_margin_mm"]
    if bx1 > bx0 and by1 > by0:
        add_ko("VKO_EDGE_T", bx0, by0, bx1, by0 + em, False, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        add_ko("VKO_EDGE_B", bx0, by1 - em, bx1, by1, False, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        add_ko("VKO_EDGE_L", bx0, by0, bx0 + em, by1, False, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        add_ko("VKO_EDGE_R", bx1 - em, by0, bx1, by1, False, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        stats["custom_keepouts"] += 4

    if cfg["isolation_trench_x"]:
        tx0, tx1 = cfg["isolation_trench_x"]
        add_ko("KO_ISO_TRENCH", tx0, by0, tx1, by1, True, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        stats["custom_keepouts"] += 1

    for i, hb in enumerate(cfg["heatsink_tab_keepouts"]):
        add_ko(f"KO_HEATSINK_{i}", hb[0], hb[1], hb[2], hb[3], True, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        stats["custom_keepouts"] += 1

    fko_idx = 0
    pm = cfg["pad_ko_margin_mm"]
    for fp in board.GetFootprints():
        ref = fp.GetReference() or f"FP_{stats['vko_footprints']}"
        # Prefer F.CrtYd bounding box; fall back to footprint body bbox
        cb = None
        for item in fp.GraphicalItems():
            if item.GetLayerName() == "F.CrtYd":
                ib = item.GetBoundingBox()
                cb = ib if cb is None else (cb.Merge(ib) or cb)
        if cb is None:
            cb = fp.GetBoundingBox(False, False)
        x0, y0 = cb.GetLeft() / 1e6, cb.GetTop() / 1e6
        x1, y1 = cb.GetRight() / 1e6, cb.GetBottom() / 1e6
        span = max(x1 - x0, y1 - y0)
        cm = cfg["crtyd_large"] if span >= 12.0 else cfg["crtyd_small"]
        add_ko(f"VKO_{ref}", x0 - cm, y0 - cm, x1 + cm, y1 + cm, False, True, (pcbnew.F_Cu, pcbnew.B_Cu))
        stats["vko_footprints"] += 1

        for pad in fp.Pads():
            pb = pad.GetBoundingBox()
            add_ko(
                f"FKO_{fko_idx}",
                pb.GetLeft() / 1e6 - pm, pb.GetTop() / 1e6 - pm,
                pb.GetRight() / 1e6 + pm, pb.GetBottom() / 1e6 + pm,
                True, True, (pcbnew.F_Cu,),
            )
            fko_idx += 1
            # Convert to B.Cu-only SMD in proxy board so F.Cu jumpers never land on THT pads
            pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
            pad.SetDrillSize(pcbnew.VECTOR2I(0, 0))
            ls = pcbnew.LSET()
            ls.AddLayer(pcbnew.B_Cu)
            pad.SetLayerSet(ls)
    stats["fko_pads"] = fko_idx

ok = pcbnew.ExportSpecctraDSN(board, cfg["raw_dsn_path"])
if not ok:
    raise RuntimeError("pcbnew.ExportSpecctraDSN returned False")
print("RESULT_JSON:" + json.dumps(stats))
"""

    if HAS_PCBNEW and not bj_proxy:
        board = pcbnew.LoadBoard(pcb_path)
        ok = pcbnew.ExportSpecctraDSN(board, raw_dsn_path)
        if not ok or not os.path.exists(raw_dsn_path):
            raise RuntimeError(f"pcbnew.ExportSpecctraDSN failed for {pcb_path}")
        return {"fko_pads": 0, "vko_footprints": 0, "custom_keepouts": 0}

    res = run_pcbnew_python(code=worker_code, args=[json.dumps(cfg)], timeout=120)
    if res.returncode != 0 or not os.path.exists(raw_dsn_path):
        raise RuntimeError(
            f"ExportSpecctraDSN via kicad-py failed (rc={res.returncode}): {res.stderr or res.stdout}"
        )
    for line in res.stdout.splitlines():
        if line.startswith("RESULT_JSON:"):
            return json.loads(line[len("RESULT_JSON:"):])
    return {}


class AutoroutePipeline:
    """
    Automated KiCad Autorouting Pipeline executing Specctra DSN export,
    per-class rule injection (Modes A, B, B+J), headless Freerouting (local or
    remote SSH fallback), SES import, copper zone refilling, and fail-closed DRC.
    """

    def __init__(
        self,
        remote_host: str = DEFAULT_REMOTE_HOST,
        remote_user: str = DEFAULT_REMOTE_USER,
        ssh_timeout: int = 10,
        kicad_cli_path: str = "kicad-cli",
    ):
        self.remote_host = remote_host
        self.remote_user = remote_user
        self.ssh_timeout = ssh_timeout
        self.kicad_cli = kicad_cli_path
        self.auditor = DrcAuditor(kicad_cli_path=kicad_cli_path) if DrcAuditor else None

    def check_engine(self) -> Dict[str, Any]:
        """Checks local/remote Freerouting and KiCad Python 3.12 runtime availability."""
        local_cmd = find_local_freerouting()
        kicad_py = find_kicad_python()
        res: Dict[str, Any] = {
            "kicad_python": {
                "available": kicad_py is not None,
                "path": kicad_py,
                "in_process_pcbnew": HAS_PCBNEW,
            },
            "local": {
                "available": local_cmd is not None,
                "command": " ".join(local_cmd) if local_cmd else None,
            },
            "remote": {
                "host": self.remote_host,
                "user": self.remote_user,
                "available": False,
            },
        }
        if local_cmd:
            try:
                out = subprocess.run(local_cmd + ["-h"], capture_output=True, text=True, timeout=5)
                first_line = (out.stdout or out.stderr or "").strip().split("\n")[0]
                res["local"]["version"] = first_line
            except Exception as e:
                res["local"]["version_error"] = str(e)

        res["remote"].update(self.check_remote_server())
        return res

    def check_remote_server(self) -> Dict[str, Any]:
        """Tests SSH connectivity and Freerouting version on remote server."""
        cmd = [
            "ssh",
            "-o", f"ConnectTimeout={self.ssh_timeout}",
            "-o", "BatchMode=yes",
            f"{self.remote_user}@{self.remote_host}",
            "which freerouting && freerouting -h | head -n 3",
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=self.ssh_timeout + 2)
            if res.returncode == 0:
                lines = res.stdout.strip().split("\n")
                return {
                    "available": True,
                    "status": "online",
                    "freerouting_path": lines[0] if lines else "unknown",
                    "version_info": lines[1] if len(lines) > 1 else "",
                }
            return {
                "available": False,
                "status": "error",
                "error": res.stderr or res.stdout or "Command failed",
            }
        except subprocess.TimeoutExpired:
            return {
                "available": False,
                "status": "timeout",
                "error": f"SSH connection timed out after {self.ssh_timeout}s",
            }
        except Exception as e:
            return {"available": False, "status": "offline", "error": str(e)}

    def export_dsn(
        self,
        pcb_path: str,
        dsn_path: str,
        fab_mode: str = "A",
        power_width_mm: float = 1.5,
        gate_width_mm: float = 0.5,
        signal_width_mm: Optional[float] = None,
        clearance_mm: Optional[float] = None,
        vias_allowed: Optional[bool] = None,
        hv_width_mm: Optional[float] = None,
        hv_clearance_mm: Optional[float] = None,
        via_pad_mm: float = DEFAULT_BJ_VIA_PAD_MM,
        isolation_trench_x: Optional[Tuple[float, float]] = None,
        heatsink_tab_keepouts: Optional[List[Tuple[float, float, float, float]]] = None,
    ) -> bool:
        """Exports Specctra DSN from `.kicad_pcb` and injects fab-mode rules & net classes."""
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        mode = normalize_fab_mode(fab_mode)
        os.makedirs(os.path.dirname(os.path.abspath(dsn_path)), exist_ok=True)
        raw_dsn_path = dsn_path + ".raw"

        _run_pcbnew_export_raw_dsn(
            pcb_path=os.path.abspath(pcb_path),
            raw_dsn_path=os.path.abspath(raw_dsn_path),
            bj_proxy=(mode == "B+J"),
            via_pad_mm=via_pad_mm,
            isolation_trench_x=isolation_trench_x,
            heatsink_tab_keepouts=heatsink_tab_keepouts,
        )

        with open(raw_dsn_path, "r", encoding="utf-8") as f:
            raw_content = f.read()

        injected_content = inject_dsn_rules(
            raw_content,
            fab_mode=mode,
            power_width_mm=power_width_mm,
            gate_width_mm=gate_width_mm,
            signal_width_mm=signal_width_mm,
            clearance_mm=clearance_mm,
            vias_allowed=vias_allowed,
            hv_width_mm=hv_width_mm,
            hv_clearance_mm=hv_clearance_mm,
            via_pad_mm=via_pad_mm,
        )

        with open(dsn_path, "w", encoding="utf-8") as f:
            f.write(injected_content)

        try:
            os.remove(raw_dsn_path)
        except OSError:
            pass

        return True

    def route_locally(
        self,
        dsn_path: str,
        ses_path: str,
        passes: int = 50,
        threads: int = 1,
        extra_args: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Runs local Freerouting headlessly via subprocess."""
        local_cmd = find_local_freerouting()
        if not local_cmd:
            raise RuntimeError("Local Freerouting executable not found.")

        os.makedirs(os.path.dirname(os.path.abspath(ses_path)), exist_ok=True)

        cmd = list(local_cmd) + [
            "-de", dsn_path,
            "-do", ses_path,
            "-mp", str(passes),
            "-mt", str(threads),
        ]
        if extra_args:
            cmd.extend(extra_args)

        t0 = time.time()
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
            env={"_JAVA_OPTIONS": "-Xmx768m", **os.environ},
        )
        elapsed = time.time() - t0

        if not os.path.exists(ses_path) or os.path.getsize(ses_path) == 0:
            err_msg = res.stderr or res.stdout or f"Returncode {res.returncode}"
            raise RuntimeError(f"Local Freerouting failed to produce SES: {err_msg}")

        full_log = (res.stdout or "") + "\n" + (res.stderr or "")
        return {
            "status": "success",
            "engine": "local",
            "command": " ".join(cmd),
            "passes": passes,
            "threads": threads,
            "elapsed_seconds": round(elapsed, 2),
            "ses_file": ses_path,
            "ses_size_bytes": os.path.getsize(ses_path),
            "log_snippet": full_log[-600:].strip() if len(full_log) > 600 else full_log.strip(),
        }

    def route_remotely(
        self,
        dsn_path: str,
        ses_path: str,
        passes: int = 50,
        threads: Optional[int] = 1,
        extra_args: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Transfers DSN to Home Server, runs Freerouting CLI, and pulls SES back."""
        if not os.path.exists(dsn_path):
            raise FileNotFoundError(f"DSN file not found: {dsn_path}")

        session_id = f"freeroute_{uuid.uuid4().hex[:8]}"
        remote_dsn = f"/tmp/{session_id}.dsn"
        remote_ses = f"/tmp/{session_id}.ses"
        remote_target = f"{self.remote_user}@{self.remote_host}"

        t0 = time.time()
        scp_up = subprocess.run(
            ["scp", "-o", f"ConnectTimeout={self.ssh_timeout}", "-o", "BatchMode=yes",
             dsn_path, f"{remote_target}:{remote_dsn}"],
            capture_output=True, text=True,
        )
        if scp_up.returncode != 0:
            raise RuntimeError(f"Failed to upload DSN to {remote_target}: {scp_up.stderr}")

        cmd_freeroute = f"freerouting -de {remote_dsn} -do {remote_ses} -mp {passes}"
        if threads:
            cmd_freeroute += f" -mt {threads}"
        if extra_args:
            cmd_freeroute += " " + " ".join(extra_args)

        ssh_run = subprocess.run(
            ["ssh", "-o", f"ConnectTimeout={self.ssh_timeout}", "-o", "BatchMode=yes",
             remote_target, cmd_freeroute],
            capture_output=True, text=True,
        )
        freeroute_log = (ssh_run.stdout or "") + "\n" + (ssh_run.stderr or "")

        os.makedirs(os.path.dirname(os.path.abspath(ses_path)), exist_ok=True)
        scp_down = subprocess.run(
            ["scp", "-o", f"ConnectTimeout={self.ssh_timeout}", "-o", "BatchMode=yes",
             f"{remote_target}:{remote_ses}", ses_path],
            capture_output=True, text=True,
        )
        subprocess.run(
            ["ssh", "-o", "BatchMode=yes", remote_target, f"rm -f {remote_dsn} {remote_ses}"],
            capture_output=True,
        )
        elapsed = time.time() - t0

        if scp_down.returncode != 0 or not os.path.exists(ses_path) or os.path.getsize(ses_path) == 0:
            raise RuntimeError(f"Freerouting failed on remote host. Output:\n{freeroute_log}")

        return {
            "status": "success",
            "engine": "remote",
            "remote_host": self.remote_host,
            "session_id": session_id,
            "passes": passes,
            "elapsed_seconds": round(elapsed, 2),
            "ses_file": ses_path,
            "ses_size_bytes": os.path.getsize(ses_path),
            "log_snippet": freeroute_log[-600:].strip() if len(freeroute_log) > 600 else freeroute_log.strip(),
        }

    def import_ses(
        self,
        pcb_path: str,
        ses_path: str,
        output_pcb_path: str,
        fill_zones: bool = True,
        resize_vias: bool = False,
        via_pad_mm: float = DEFAULT_BJ_VIA_PAD_MM,
        via_drill_mm: float = DEFAULT_BJ_VIA_DRILL_MM,
    ) -> bool:
        """
        Imports Specctra SES into KiCad PCB via ABI-safe Python 3.12 runtime,
        optionally upgrades vias to DIY-drillable size (`2.2/1.0 mm`), refills zones,
        and saves the routed board.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"Source PCB not found: {pcb_path}")
        if not os.path.exists(ses_path):
            raise FileNotFoundError(f"SES file not found: {ses_path}")

        os.makedirs(os.path.dirname(os.path.abspath(output_pcb_path)), exist_ok=True)
        with open(ses_path, "r", encoding="utf-8") as f:
            has_routes = "(net " in f.read()

        cfg = {
            "pcb_path": os.path.abspath(pcb_path),
            "ses_path": os.path.abspath(ses_path),
            "output_pcb_path": os.path.abspath(output_pcb_path),
            "has_routes": has_routes,
            "fill_zones": bool(fill_zones),
            "resize_vias": bool(resize_vias),
            "via_pad_mm": float(via_pad_mm),
            "via_drill_mm": float(via_drill_mm),
        }

        worker_code = r"""
import json, sys, pcbnew
cfg = json.loads(sys.argv[1])
board = pcbnew.LoadBoard(cfg["pcb_path"])
if cfg["has_routes"]:
    ok = pcbnew.ImportSpecctraSES(board, cfg["ses_path"])
    if not ok:
        raise RuntimeError(f"ImportSpecctraSES failed for {cfg['ses_path']}")
if cfg["resize_vias"]:
    for t in board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            t.SetWidth(pcbnew.FromMM(cfg["via_pad_mm"]))
            t.SetDrill(pcbnew.FromMM(cfg["via_drill_mm"]))
if cfg["fill_zones"]:
    zones = list(board.Zones())
    if zones:
        pcbnew.ZONE_FILLER(board).Fill(zones)
ok_save = pcbnew.SaveBoard(cfg["output_pcb_path"], board)
if not ok_save:
    raise RuntimeError(f"SaveBoard failed for {cfg['output_pcb_path']}")
"""
        if HAS_PCBNEW:
            board = pcbnew.LoadBoard(cfg["pcb_path"])
            if cfg["has_routes"]:
                if not pcbnew.ImportSpecctraSES(board, cfg["ses_path"]):
                    raise RuntimeError(f"pcbnew.ImportSpecctraSES failed with {ses_path}")
            if cfg["resize_vias"]:
                for t in board.GetTracks():
                    if t.GetClass() == "PCB_VIA":
                        t.SetWidth(pcbnew.FromMM(cfg["via_pad_mm"]))
                        t.SetDrill(pcbnew.FromMM(cfg["via_drill_mm"]))
            if cfg["fill_zones"]:
                zones = list(board.Zones())
                if zones:
                    pcbnew.ZONE_FILLER(board).Fill(zones)
            if not pcbnew.SaveBoard(cfg["output_pcb_path"], board) or not os.path.exists(output_pcb_path):
                raise RuntimeError(f"pcbnew.SaveBoard failed for {output_pcb_path}")
            return True

        res = run_pcbnew_python(code=worker_code, args=[json.dumps(cfg)], timeout=120)
        if res.returncode != 0 or not os.path.exists(output_pcb_path):
            raise RuntimeError(
                f"ImportSpecctraSES via kicad-py failed (rc={res.returncode}): {res.stderr or res.stdout}"
            )
        return True

    def compute_metrics(self, pcb_path: str, drc_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Computes routing metrics using in-process pcbnew (3.12) or `eda/bin/kicad-py` (3.14)."""
        metrics: Dict[str, Any] = {
            "total_tracks": 0,
            "total_segments": 0,
            "via_count": 0,
            "total_trace_length_mm": 0.0,
            "b_cu_length_mm": 0.0,
            "f_cu_length_mm": 0.0,
            "b_cu_pct": 0.0,
            "widths_by_net": {},
            "unrouted_nets": 0,
            "completion_rate_pct": 0.0,
        }

        if HAS_PCBNEW:
            board = pcbnew.LoadBoard(pcb_path)
            tracks = list(board.GetTracks())
            vias = [t for t in tracks if t.GetClass() == "PCB_VIA"]
            segments = [t for t in tracks if t.GetClass() != "PCB_VIA"]
            b_len = sum(t.GetLength() / 1e6 for t in segments if t.GetLayerName() == "B.Cu")
            f_len = sum(t.GetLength() / 1e6 for t in segments if t.GetLayerName() == "F.Cu")
            total_len = sum(t.GetLength() / 1e6 for t in segments)
            widths_by_net: Dict[str, List[float]] = {}
            for t in segments:
                net_name = t.GetNetname()
                w_mm = round(t.GetWidth() / 1e6, 3)
                widths_by_net.setdefault(net_name, [])
                if w_mm not in widths_by_net[net_name]:
                    widths_by_net[net_name].append(w_mm)
            metrics.update({
                "total_tracks": len(tracks),
                "total_segments": len(segments),
                "via_count": len(vias),
                "total_trace_length_mm": round(total_len, 2),
                "b_cu_length_mm": round(b_len, 2),
                "f_cu_length_mm": round(f_len, 2),
                "b_cu_pct": round((100.0 * b_len / total_len), 1) if total_len > 0 else 0.0,
                "widths_by_net": widths_by_net,
            })
        elif os.path.exists(pcb_path) and find_kicad_python():
            worker_code = r"""
import json, sys, pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
tracks = list(board.GetTracks())
vias = [t for t in tracks if t.GetClass() == "PCB_VIA"]
segments = [t for t in tracks if t.GetClass() != "PCB_VIA"]
b_len = sum(t.GetLength() / 1e6 for t in segments if t.GetLayerName() == "B.Cu")
f_len = sum(t.GetLength() / 1e6 for t in segments if t.GetLayerName() == "F.Cu")
total_len = sum(t.GetLength() / 1e6 for t in segments)
widths_by_net = {}
for t in segments:
    net_name = t.GetNetname()
    w_mm = round(t.GetWidth() / 1e6, 3)
    widths_by_net.setdefault(net_name, [])
    if w_mm not in widths_by_net[net_name]:
        widths_by_net[net_name].append(w_mm)
print("METRICS_JSON:" + json.dumps({
    "total_tracks": len(tracks),
    "total_segments": len(segments),
    "via_count": len(vias),
    "total_trace_length_mm": round(total_len, 2),
    "b_cu_length_mm": round(b_len, 2),
    "f_cu_length_mm": round(f_len, 2),
    "b_cu_pct": round((100.0 * b_len / total_len), 1) if total_len > 0 else 0.0,
    "widths_by_net": widths_by_net,
}))
"""
            res = run_pcbnew_python(code=worker_code, args=[os.path.abspath(pcb_path)], timeout=60)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if line.startswith("METRICS_JSON:"):
                        metrics.update(json.loads(line[len("METRICS_JSON:"):]))

        if drc_data:
            unconnected = drc_data.get("unconnected_nets", -1)
            metrics["unrouted_nets"] = unconnected
            if unconnected == 0 and drc_data.get("status") not in ("drc_failed", "error", "fail", "unknown"):
                metrics["completion_rate_pct"] = 100.0
            elif unconnected > 0:
                total_routable = len(metrics.get("widths_by_net", {})) + unconnected
                metrics["completion_rate_pct"] = (
                    round((len(metrics.get("widths_by_net", {})) / total_routable) * 100.0, 1)
                    if total_routable > 0
                    else 0.0
                )
            else:
                metrics["completion_rate_pct"] = 0.0

        return metrics

    def _run_fail_closed_drc(self, output_pcb_path: str, base_dir: str, base_name: str) -> Dict[str, Any]:
        """
        Fail-closed DRC stage (G4): never fabricates 0 counts on error or parse failure.
        Checks unconnected items, violations, and schematic parity when sibling .kicad_sch exists.
        """
        sibling_sch = os.path.splitext(output_pcb_path)[0] + ".kicad_sch"
        has_sibling_sch = os.path.exists(sibling_sch)

        if self.auditor:
            try:
                sig = inspect.signature(self.auditor.audit_pcb)
                kwargs: Dict[str, Any] = {}
                if "schematic_parity" in sig.parameters and has_sibling_sch:
                    kwargs["schematic_parity"] = True
                if "all_track_errors" in sig.parameters:
                    kwargs["all_track_errors"] = True
                if "severity_all" in sig.parameters:
                    kwargs["severity_all"] = True
                if "refill_zones" in sig.parameters:
                    kwargs["refill_zones"] = True
                raw = self.auditor.audit_pcb(output_pcb_path, **kwargs)
                if not isinstance(raw, dict):
                    raise ValueError(f"Unexpected auditor return type: {type(raw).__name__}")
                return {
                    "status": raw.get("status", "unknown"),
                    "unconnected_nets": int(raw.get("unconnected_nets", -1)),
                    "clearance_violations": int(raw.get("clearance_violations", -1)),
                    "total_errors": int(raw.get("total_errors", raw.get("critical_errors", -1))),
                    "schematic_parity_errors": int(raw.get("schematic_parity_errors", 0)),
                    "summary": raw.get("summary", ""),
                    "error": raw.get("error"),
                }
            except Exception as e:
                return {
                    "status": "drc_failed",
                    "error": str(e),
                    "unconnected_nets": -1,
                    "clearance_violations": -1,
                    "total_errors": -1,
                    "schematic_parity_errors": -1,
                    "summary": f"DRC auditor failed: {e}",
                }

        # Direct kicad-cli fallback (fail-closed!)
        drc_json_path = os.path.join(base_dir, f"{base_name}_drc.json")
        cmd = [
            self.kicad_cli, "pcb", "drc",
            "--all-track-errors", "--severity-all", "--refill-zones",
            "--format", "json", "-o", drc_json_path,
        ]
        if has_sibling_sch:
            cmd.append("--schematic-parity")
        cmd.append(output_pcb_path)

        try:
            res_drc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except Exception as e:
            return {
                "status": "drc_failed",
                "error": str(e),
                "unconnected_nets": -1,
                "clearance_violations": -1,
                "total_errors": -1,
                "schematic_parity_errors": -1,
                "summary": f"kicad-cli DRC invocation failed: {e}",
            }

        if not os.path.exists(drc_json_path):
            err_detail = (res_drc.stderr or res_drc.stdout or f"rc={res_drc.returncode}").strip()
            return {
                "status": "drc_failed",
                "error": f"Missing DRC JSON report: {err_detail}",
                "unconnected_nets": -1,
                "clearance_violations": -1,
                "total_errors": -1,
                "schematic_parity_errors": -1,
                "summary": f"DRC failed: no report produced (rc={res_drc.returncode})",
            }

        try:
            with open(drc_json_path, "r", encoding="utf-8") as f:
                raw_json = json.load(f)
        except Exception as e:
            return {
                "status": "drc_failed",
                "error": f"Corrupt DRC JSON report: {e}",
                "unconnected_nets": -1,
                "clearance_violations": -1,
                "total_errors": -1,
                "schematic_parity_errors": -1,
                "summary": f"DRC failed: corrupt JSON ({e})",
            }

        unconnected = len(raw_json.get("unconnected_items", []))
        violations = raw_json.get("violations", [])
        error_violations = [v for v in violations if v.get("severity") == "error"]
        parity_errors = len(raw_json.get("schematic_parity", [])) if has_sibling_sch else 0

        if unconnected > 0:
            st = "unrouted_nets"
        elif len(error_violations) > 0 or parity_errors > 0:
            st = "drc_error"
        else:
            st = "pass"

        return {
            "status": st,
            "unconnected_nets": unconnected,
            "clearance_violations": len(error_violations),
            "total_errors": len(error_violations),
            "schematic_parity_errors": parity_errors,
            "summary": (
                f"{len(error_violations)} errors, {len(violations)} total violations, "
                f"{unconnected} unconnected, {parity_errors} parity errors"
            ),
        }

    def run_pipeline(
        self,
        pcb_path: str,
        output_pcb_path: Optional[str] = None,
        fab_mode: str = "A",
        passes: int = 50,
        threads: int = 1,
        fill_zones: bool = True,
        power_width_mm: float = 1.5,
        gate_width_mm: float = 0.5,
        signal_width_mm: Optional[float] = None,
        clearance_mm: Optional[float] = None,
        vias_allowed: Optional[bool] = None,
        hv_width_mm: Optional[float] = None,
        hv_clearance_mm: Optional[float] = None,
        via_pad_mm: float = DEFAULT_BJ_VIA_PAD_MM,
        via_drill_mm: float = DEFAULT_BJ_VIA_DRILL_MM,
        isolation_trench_x: Optional[Tuple[float, float]] = None,
        heatsink_tab_keepouts: Optional[List[Tuple[float, float, float, float]]] = None,
        prefer_local: bool = True,
        render_result: bool = False,
        render_output_path: Optional[str] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Complete 5-stage fail-closed automated autoroute pipeline."""
        start_time = time.time()
        mode = normalize_fab_mode(fab_mode)
        base_dir = os.path.dirname(os.path.abspath(pcb_path))
        base_name = os.path.splitext(os.path.basename(pcb_path))[0]

        if output_pcb_path is None:
            output_pcb_path = os.path.join(base_dir, f"{base_name}_routed.kicad_pcb")

        work_dir = os.path.dirname(os.path.abspath(output_pcb_path))
        work_base = os.path.splitext(os.path.basename(output_pcb_path))[0]
        os.makedirs(work_dir, exist_ok=True)
        dsn_path = os.path.join(work_dir, f"{work_base}_pipeline.dsn")
        ses_path = os.path.join(work_dir, f"{work_base}_pipeline.ses")

        pipeline_summary: Dict[str, Any] = {
            "source_pcb": pcb_path,
            "target_pcb": output_pcb_path,
            "fab_mode": mode,
            "passes": passes,
            "stages": {},
        }

        # Stage 1: Export DSN & Inject Rules
        t_stage = time.time()
        self.export_dsn(
            pcb_path,
            dsn_path,
            fab_mode=mode,
            power_width_mm=power_width_mm,
            gate_width_mm=gate_width_mm,
            signal_width_mm=signal_width_mm,
            clearance_mm=clearance_mm,
            vias_allowed=vias_allowed,
            hv_width_mm=hv_width_mm,
            hv_clearance_mm=hv_clearance_mm,
            via_pad_mm=via_pad_mm,
            isolation_trench_x=isolation_trench_x,
            heatsink_tab_keepouts=heatsink_tab_keepouts,
        )
        pipeline_summary["stages"]["stage_1_export_dsn"] = {
            "status": "pass",
            "dsn_path": dsn_path,
            "dsn_size_bytes": os.path.getsize(dsn_path),
            "fab_mode": mode,
            "time_sec": round(time.time() - t_stage, 2),
        }

        if dry_run:
            pipeline_summary["status"] = "dry_run_complete"
            pipeline_summary["total_time_sec"] = round(time.time() - start_time, 2)
            return pipeline_summary

        # Stage 2: Freerouting Execution
        extra_args: Optional[List[str]] = None
        if mode == "B+J":
            extra_args = ["--router.fanout.enabled=false", "--router.layers.routable=true,true"]
        elif mode == "B":
            extra_args = ["--router.fanout.enabled=false", "--router.layers.routable=false,true"]

        t_stage = time.time()
        local_available = find_local_freerouting() is not None
        if prefer_local and local_available:
            try:
                route_res = self.route_locally(dsn_path, ses_path, passes=passes, threads=threads, extra_args=extra_args)
                engine_used = "local"
            except Exception as e_local:
                if self.check_remote_server().get("available", False):
                    route_res = self.route_remotely(dsn_path, ses_path, passes=passes, threads=threads, extra_args=extra_args)
                    engine_used = "remote_fallback"
                else:
                    raise e_local
        else:
            route_res = self.route_remotely(dsn_path, ses_path, passes=passes, threads=threads, extra_args=extra_args)
            engine_used = "remote"

        pipeline_summary["stages"]["stage_2_freerouting"] = {
            "status": "pass",
            "engine": engine_used,
            "ses_path": ses_path,
            "ses_size_bytes": route_res["ses_size_bytes"],
            "elapsed_seconds": route_res["elapsed_seconds"],
            "time_sec": round(time.time() - t_stage, 2),
        }

        # Stage 3: SES Import, Via Upgrade (B+J), & Zone Fill
        t_stage = time.time()
        self.import_ses(
            pcb_path,
            ses_path,
            output_pcb_path,
            fill_zones=fill_zones,
            resize_vias=(mode == "B+J"),
            via_pad_mm=via_pad_mm,
            via_drill_mm=via_drill_mm,
        )
        pipeline_summary["stages"]["stage_3_import_ses"] = {
            "status": "pass",
            "routed_pcb": output_pcb_path,
            "routed_size_bytes": os.path.getsize(output_pcb_path),
            "zones_filled": fill_zones,
            "vias_resized_mm": [via_pad_mm, via_drill_mm] if mode == "B+J" else None,
            "time_sec": round(time.time() - t_stage, 2),
        }

        # Stage 4: Fail-Closed DRC Verification & Metrics Audit (G4)
        t_stage = time.time()
        drc_data = self._run_fail_closed_drc(output_pcb_path, work_dir, work_base)
        metrics = self.compute_metrics(output_pcb_path, drc_data)
        pipeline_summary["metrics"] = metrics
        pipeline_summary["stages"]["stage_4_drc_audit"] = {
            "status": drc_data.get("status", "drc_failed"),
            "unconnected_nets": drc_data.get("unconnected_nets", -1),
            "clearance_violations": drc_data.get("clearance_violations", -1),
            "total_errors": drc_data.get("total_errors", -1),
            "schematic_parity_errors": drc_data.get("schematic_parity_errors", -1),
            "summary": drc_data.get("summary", ""),
            "error": drc_data.get("error"),
            "time_sec": round(time.time() - t_stage, 2),
        }

        # Stage 5: Optional Multimodal Grid Render
        if render_result and render_pcb_with_grid is not None:
            t_stage = time.time()
            if not render_output_path:
                render_output_path = os.path.join(work_dir, f"{work_base}_render.png")
            try:
                render_res = render_pcb_with_grid(
                    pcb_path=output_pcb_path,
                    output_path=render_output_path,
                    side="top",
                    preset="smd",
                )
                pipeline_summary["stages"]["stage_5_render"] = {
                    "status": "pass",
                    "image_path": render_res.get("output_path") or render_res.get("image_path") or render_output_path,
                    "resolution": render_res.get("dimensions_px") or render_res.get("resolution"),
                    "time_sec": round(time.time() - t_stage, 2),
                }
            except Exception as e_render:
                pipeline_summary["stages"]["stage_5_render"] = {
                    "status": "warning",
                    "error": str(e_render),
                }

        # Overall Status (P0 Fail-Closed G4)
        drc_st = drc_data.get("status", "drc_failed")
        unconn = drc_data.get("unconnected_nets", -1)
        clr_viol = drc_data.get("clearance_violations", -1)
        tot_err = drc_data.get("total_errors", -1)
        par_err = drc_data.get("schematic_parity_errors", 0)

        if drc_st in ("drc_failed", "error", "unknown", "fail") or unconn < 0 or clr_viol < 0 or tot_err < 0 or par_err < 0:
            pipeline_summary["status"] = "drc_failed"
        elif unconn > 0:
            pipeline_summary["status"] = "routed_with_unconnected_nets"
        elif tot_err > 0 or clr_viol > 0 or par_err > 0:
            pipeline_summary["status"] = "drc_error"
        else:
            pipeline_summary["status"] = "success"

        pipeline_summary["completion_rate_pct"] = metrics.get("completion_rate_pct", 0.0)
        pipeline_summary["total_time_sec"] = round(time.time() - start_time, 2)
        return pipeline_summary


def autoroute_pcb(
    pcb_path: str,
    output_path: Optional[str] = None,
    fab_mode: str = "A",
    passes: int = 50,
    threads: int = 1,
    fill_zones: bool = True,
    power_width_mm: float = 1.5,
    gate_width_mm: float = 0.5,
    signal_width_mm: Optional[float] = None,
    clearance_mm: Optional[float] = None,
    vias_allowed: Optional[bool] = None,
    hv_width_mm: Optional[float] = None,
    hv_clearance_mm: Optional[float] = None,
    via_pad_mm: float = DEFAULT_BJ_VIA_PAD_MM,
    via_drill_mm: float = DEFAULT_BJ_VIA_DRILL_MM,
    isolation_trench_x: Optional[Tuple[float, float]] = None,
    heatsink_tab_keepouts: Optional[List[Tuple[float, float, float, float]]] = None,
    render_result: bool = True,
    render_output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Top-level standalone API function for autorouting."""
    pipeline = AutoroutePipeline()
    return pipeline.run_pipeline(
        pcb_path=pcb_path,
        output_pcb_path=output_path,
        fab_mode=fab_mode,
        passes=passes,
        threads=threads,
        fill_zones=fill_zones,
        power_width_mm=power_width_mm,
        gate_width_mm=gate_width_mm,
        signal_width_mm=signal_width_mm,
        clearance_mm=clearance_mm,
        vias_allowed=vias_allowed,
        hv_width_mm=hv_width_mm,
        hv_clearance_mm=hv_clearance_mm,
        via_pad_mm=via_pad_mm,
        via_drill_mm=via_drill_mm,
        isolation_trench_x=isolation_trench_x,
        heatsink_tab_keepouts=heatsink_tab_keepouts,
        render_result=render_result,
        render_output_path=render_output_path,
    )


def _parse_trench_x(raw: Optional[str]) -> Optional[Tuple[float, float]]:
    if not raw:
        return None
    parts = [float(p.strip()) for p in raw.split(",")]
    if len(parts) != 2:
        raise ValueError(f"--trench-x expects MIN,MAX, got {raw!r}")
    return (min(parts), max(parts))


def _parse_heatsink_kos(items: Optional[List[str]]) -> Optional[List[Tuple[float, float, float, float]]]:
    if not items:
        return None
    out = []
    for raw in items:
        parts = [float(p.strip()) for p in raw.split(",")]
        if len(parts) != 4:
            raise ValueError(f"--heatsink-ko expects X0,Y0,X1,Y1, got {raw!r}")
        out.append((parts[0], parts[1], parts[2], parts[3]))
    return out


def main():
    parser = argparse.ArgumentParser(
        description="RayLab KiCad Automated Autoroute Pipeline (Freerouting Headless Engine)"
    )

    if len(sys.argv) > 1 and sys.argv[1] == "check-server":
        parser.add_argument("command", choices=["check-server"])
        parser.add_argument("--host", default=DEFAULT_REMOTE_HOST, help="Remote host")
        parser.add_argument("--user", default=DEFAULT_REMOTE_USER, help="Remote user")
        args = parser.parse_args()
        pipeline = AutoroutePipeline(remote_host=args.host, remote_user=args.user)
        print(json.dumps(pipeline.check_engine(), indent=2, ensure_ascii=False))
        return

    if len(sys.argv) > 1 and sys.argv[1] == "route":
        sys.argv.pop(1)

    parser.add_argument("pcb", help="Path to input .kicad_pcb file")
    parser.add_argument("-o", "--out", default=None, help="Path to output .kicad_pcb file")
    parser.add_argument(
        "--fab-mode",
        default="A",
        help="Fab Mode: A (2-Layer), B (1-Layer zero-via), or B+J (BJ / FAB_1L_J: B.Cu + F.Cu wire jumpers)",
    )
    parser.add_argument("--passes", type=int, default=50, help="Max autorouting passes (default: 50)")
    parser.add_argument("--threads", type=int, default=1, help="Freerouting threads (default: 1)")
    parser.add_argument("--clearance-mm", type=float, default=None, help="Base clearance in mm")
    parser.add_argument("--hv-clearance-mm", type=float, default=None, help="HV_Primary clearance in mm (default: 2.5 bare)")
    parser.add_argument("--via-pad-mm", type=float, default=DEFAULT_BJ_VIA_PAD_MM, help="B+J jumper via pad diameter mm (default: 2.2)")
    parser.add_argument("--via-drill-mm", type=float, default=DEFAULT_BJ_VIA_DRILL_MM, help="B+J jumper via drill mm (default: 1.0)")
    parser.add_argument("--trench-x", default=None, help="Isolation trench keepout X range MIN,MAX in mm")
    parser.add_argument("--heatsink-ko", action="append", default=None, help="Heatsink tab keepout X0,Y0,X1,Y1 in mm (repeatable)")
    parser.add_argument("--fill-zones", dest="fill_zones", action="store_true", default=True, help="Refill copper zones")
    parser.add_argument("--no-fill-zones", dest="fill_zones", action="store_false", help="Do not refill copper zones")
    parser.add_argument("--render", action="store_true", help="Render routed board overlay to PNG")
    parser.add_argument("--render-out", default=None, help="Rendered PNG destination path")
    parser.add_argument("--dry-run", action="store_true", help="Stop after DSN export and rule injection")
    parser.add_argument("--json", action="store_true", help="Output summary in JSON format")

    args = parser.parse_args()
    mode = normalize_fab_mode(args.fab_mode)

    pipeline = AutoroutePipeline()
    res = pipeline.run_pipeline(
        pcb_path=args.pcb,
        output_pcb_path=args.out,
        fab_mode=mode,
        passes=args.passes,
        threads=args.threads,
        fill_zones=args.fill_zones,
        clearance_mm=args.clearance_mm,
        hv_clearance_mm=args.hv_clearance_mm,
        via_pad_mm=args.via_pad_mm,
        via_drill_mm=args.via_drill_mm,
        isolation_trench_x=_parse_trench_x(args.trench_x),
        heatsink_tab_keepouts=_parse_heatsink_kos(args.heatsink_ko),
        render_result=args.render,
        render_output_path=args.render_out,
        dry_run=args.dry_run,
    )

    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        status_icon = "✅" if res.get("status") in ("success", "dry_run_complete") else "❌"
        print(f"{status_icon} Autoroute Pipeline Result: {res.get('status')}")
        print(f"  Source PCB: {res.get('source_pcb')}")
        print(f"  Target PCB: {res.get('target_pcb')}")
        print(f"  Fab Mode:   {res.get('fab_mode')}")
        print(f"  Time:       {res.get('total_time_sec')}s")
        if "metrics" in res:
            m = res["metrics"]
            print(f"  Completion: {m.get('completion_rate_pct')}%")
            print(f"  Unrouted:   {m.get('unrouted_nets')}")
            print(f"  Vias:       {m.get('via_count')}")
            print(f"  Trace Len:  {m.get('total_trace_length_mm')} mm (B.Cu {m.get('b_cu_pct')}%)")
            print(f"  Segments:   {m.get('total_segments')}")
        if "stage_5_render" in res.get("stages", {}):
            print(f"  Render:     {res['stages']['stage_5_render'].get('image_path')}")

    if res.get("status") not in ("success", "dry_run_complete"):
        sys.exit(2)


if __name__ == "__main__":
    main()
