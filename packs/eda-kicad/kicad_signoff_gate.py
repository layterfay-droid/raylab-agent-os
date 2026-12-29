#!/usr/bin/env python3
"""
kicad_signoff_gate.py - Fail-closed independent sign-off gate (G1-G4) for KiCad PCBs.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Pure Python 3.12/3.14 compatible, zero pcbnew import, zero MCP dependency.
Verifies:
  G1: Schematic parity (--schematic-parity) + 100% UUID linkage (missing .kicad_sch = FAIL)
  G2: Net semantics & topology sanity (floating 2-pin passives, ref mismatches, TL431 divider)
  G3: Spec-is-law physical & safety rules (HV clearance IPC-2221B B2, isolation trench,
      TO-220 heatsink tab keepouts, Fab-1L+J widths/jumpers/vias)
  G4: Fail-closed execution, structured JSON report, Owner-only logged waivers
"""

import os
import re
import sys
import json
import math
import shutil
import argparse
import tempfile
import subprocess
from collections import defaultdict
from typing import Dict, Any, List, Optional, Tuple


# --- Net classification patterns (case-insensitive against stripped net name) ---
HV_PATTERNS = (
    re.compile(r"^ac\d*$", re.I),
    re.compile(r"^dc_bus$", re.I),
    re.compile(r"^dc_mid$", re.I),
    re.compile(r"^vsw$", re.I),
    re.compile(r"^t1_pri", re.I),
    re.compile(r"^drop_node", re.I),
    re.compile(r"^hv_", re.I),
    re.compile(r"mains", re.I),
)
POWER_PATTERNS = (
    re.compile(r"^pgnd$", re.I),
    re.compile(r"^sgnd$", re.I),
    re.compile(r"^gnd_pwr$", re.I),
    re.compile(r"^sec_ac", re.I),
    re.compile(r"^rect_out$", re.I),
    re.compile(r"^\+\d+(\.\d+)?v$", re.I),
    re.compile(r"^(vcc|vin|vout|vbat)$", re.I),
)
GATE_PATTERNS = (
    re.compile(r"^out[ab]$", re.I),
    re.compile(r"^gdt_", re.I),
    re.compile(r"^gate_", re.I),
)
PASSIVE_REF_RE = re.compile(r"^(?:R|C|L|D|ZD|FB|F)(?:_|\d|$)", re.I)
RESISTOR_REF_RE = re.compile(r"^R(?:_|\d|$)", re.I)
INTRINSIC_PIN_ENTRY_FP_TOKENS = ("TO-92", "DIP-", "TO-220")


def strip_net_prefix(net_name: str) -> str:
    return (net_name or "").lstrip("/")


def classify_net(net_name: str, extra_hv: Optional[set] = None) -> str:
    raw = (net_name or "").strip()
    bare = strip_net_prefix(raw)
    if not bare or raw.lower().startswith("unconnected-"):
        return "UNCONN"
    if extra_hv and (raw in extra_hv or bare in extra_hv):
        return "HV"
    for pat in HV_PATTERNS:
        if pat.search(bare):
            return "HV"
    for pat in POWER_PATTERNS:
        if pat.search(bare):
            return "PWR"
    for pat in GATE_PATTERNS:
        if pat.search(bare):
            return "GATE"
    return "SIG"


# --- Pure-Python structural S-expression parser ---
def parse_sexp(text: str) -> list:
    tokens: List[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c in "()":
            tokens.append(c)
            i += 1
        elif c == '"':
            j = i + 1
            buf: List[str] = []
            while j < n:
                ch = text[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif ch == '"':
                    break
                else:
                    buf.append(ch)
                    j += 1
            tokens.append("".join(buf))
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in ' \t\r\n()"':
                j += 1
            tokens.append(text[i:j])
            i = j
    stack: List[list] = [[]]
    for tok in tokens:
        if tok == "(":
            lst: list = []
            stack[-1].append(lst)
            stack.append(lst)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1].append(tok)
    if not stack[0]:
        raise ValueError("Empty S-expression input")
    return stack[0][0]


def find_all(node: list, key: str) -> List[list]:
    return [c for c in node if isinstance(c, list) and c and c[0] == key]


def find_one(node: list, key: str) -> Optional[list]:
    for c in node:
        if isinstance(c, list) and c and c[0] == key:
            return c
    return None


# --- Geometry helpers ---
def rot_pt(x: float, y: float, deg: float) -> Tuple[float, float]:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return x * c + y * s, -x * s + y * c


def dist_pt_seg(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _on_seg(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> bool:
    return (min(ax, bx) - 1e-9 <= cx <= max(ax, bx) + 1e-9
            and min(ay, by) - 1e-9 <= cy <= max(ay, by) + 1e-9)


def segs_intersect(s1: Tuple[float, float, float, float], s2: Tuple[float, float, float, float]) -> bool:
    x1, y1, x2, y2 = s1
    x3, y3, x4, y4 = s2
    o1 = _orient(x1, y1, x2, y2, x3, y3)
    o2 = _orient(x1, y1, x2, y2, x4, y4)
    o3 = _orient(x3, y3, x4, y4, x1, y1)
    o4 = _orient(x3, y3, x4, y4, x2, y2)
    if ((o1 > 1e-9 and o2 < -1e-9) or (o1 < -1e-9 and o2 > 1e-9)) and \
       ((o3 > 1e-9 and o4 < -1e-9) or (o3 < -1e-9 and o4 > 1e-9)):
        return True
    if abs(o1) <= 1e-9 and _on_seg(x1, y1, x2, y2, x3, y3):
        return True
    if abs(o2) <= 1e-9 and _on_seg(x1, y1, x2, y2, x4, y4):
        return True
    if abs(o3) <= 1e-9 and _on_seg(x3, y3, x4, y4, x1, y1):
        return True
    if abs(o4) <= 1e-9 and _on_seg(x3, y3, x4, y4, x2, y2):
        return True
    return False


def dist_seg_seg(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    if segs_intersect(a, b):
        return 0.0
    x1, y1, x2, y2 = a
    x3, y3, x4, y4 = b
    return min(
        dist_pt_seg(x1, y1, x3, y3, x4, y4),
        dist_pt_seg(x2, y2, x3, y3, x4, y4),
        dist_pt_seg(x3, y3, x1, y1, x2, y2),
        dist_pt_seg(x4, y4, x1, y1, x2, y2),
    )


def dist_pt_rect(px: float, py: float, cx: float, cy: float, hw: float, hh: float) -> float:
    dx = max(0.0, abs(px - cx) - hw)
    dy = max(0.0, abs(py - cy) - hh)
    return math.hypot(dx, dy)


def dist_pt_pad(px: float, py: float, pad: Dict[str, Any]) -> float:
    lx, ly = rot_pt(px - pad["x"], py - pad["y"], -pad["rot"])
    hw, hh = pad["sx"] / 2.0, pad["sy"] / 2.0
    shape = pad["shape"]
    if shape == "circle":
        return max(0.0, math.hypot(lx, ly) - hw)
    if shape == "oval":
        if hw >= hh:
            return max(0.0, dist_pt_seg(lx, ly, -(hw - hh), 0.0, hw - hh, 0.0) - hh)
        return max(0.0, dist_pt_seg(lx, ly, 0.0, -(hh - hw), 0.0, hh - hw) - hw)
    r = min(hw, hh) * 0.25 if shape == "roundrect" else 0.0
    return max(0.0, dist_pt_rect(lx, ly, 0.0, 0.0, max(0.0, hw - r), max(0.0, hh - r)) - r)


def dist_seg_pad(seg: Tuple[float, float, float, float], pad: Dict[str, Any]) -> float:
    x1, y1, x2, y2 = seg
    length = math.hypot(x2 - x1, y2 - y1)
    steps = max(2, int(math.ceil(length / 0.1)))
    best = float("inf")
    for i in range(steps + 1):
        t = i / steps
        d = dist_pt_pad(x1 + t * (x2 - x1), y1 + t * (y2 - y1), pad)
        if d < best:
            best = d
            if best == 0.0:
                return 0.0
    return best


def _layer_bbox(fp: list, fx: float, fy: float, frot: float, target_layer: str) -> Optional[Tuple[float, float, float, float]]:
    xs: List[float] = []
    ys: List[float] = []
    for g in find_all(fp, "fp_line") + find_all(fp, "fp_rect"):
        lay = find_one(g, "layer")
        if lay and len(lay) > 1 and lay[1] == target_layer:
            for k in ("start", "end"):
                p = find_one(g, k)
                if p and len(p) >= 3:
                    rx, ry = rot_pt(float(p[1]), float(p[2]), frot)
                    xs.append(fx + rx)
                    ys.append(fy + ry)
    for g in find_all(fp, "fp_circle"):
        lay = find_one(g, "layer")
        if lay and len(lay) > 1 and lay[1] == target_layer:
            ct = find_one(g, "center")
            en = find_one(g, "end")
            if ct and en and len(ct) >= 3 and len(en) >= 3:
                r = math.hypot(float(en[1]) - float(ct[1]), float(en[2]) - float(ct[2]))
                rx, ry = rot_pt(float(ct[1]), float(ct[2]), frot)
                xs.extend([fx + rx - r, fx + rx + r])
                ys.extend([fy + ry - r, fy + ry + r])
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def parse_pcb(pcb_path: str) -> Dict[str, Any]:
    with open(pcb_path, "r", encoding="utf-8") as f:
        tree = parse_sexp(f.read())

    nets: Dict[str, str] = {}
    for n in find_all(tree, "net"):
        if len(n) >= 3:
            nets[n[1]] = n[2]

    edge_xs: List[float] = []
    edge_ys: List[float] = []
    for g in find_all(tree, "gr_line") + find_all(tree, "gr_rect"):
        lay = find_one(g, "layer")
        if lay and len(lay) > 1 and lay[1] == "Edge.Cuts":
            for k in ("start", "end"):
                p = find_one(g, k)
                if p and len(p) >= 3:
                    edge_xs.append(float(p[1]))
                    edge_ys.append(float(p[2]))
    edge_bbox = (min(edge_xs), min(edge_ys), max(edge_xs), max(edge_ys)) if edge_xs else None

    zones: List[Dict[str, Any]] = []
    for z in find_all(tree, "zone"):
        nm = find_one(z, "name")
        lays = find_one(z, "layers")
        ko = find_one(z, "keepout")
        poly = find_one(z, "polygon")
        bbox = None
        if poly:
            pl = find_one(poly, "pts")
            if pl:
                pts = [(float(p[1]), float(p[2])) for p in find_all(pl, "xy") if len(p) >= 3]
                if pts:
                    bbox = (
                        min(p[0] for p in pts),
                        min(p[1] for p in pts),
                        max(p[0] for p in pts),
                        max(p[1] for p in pts),
                    )
        zones.append({
            "name": nm[1] if nm and len(nm) > 1 else "",
            "layers": lays[1:] if lays else [],
            "is_keepout": ko is not None,
            "bbox": bbox,
        })

    footprints: Dict[str, Dict[str, Any]] = {}
    pads: List[Dict[str, Any]] = []
    for fp in find_all(tree, "footprint"):
        lib = fp[1] if len(fp) > 1 else ""
        at = find_one(fp, "at")
        fx = float(at[1]) if at and len(at) >= 3 else 0.0
        fy = float(at[2]) if at and len(at) >= 3 else 0.0
        frot = float(at[3]) if at and len(at) >= 4 else 0.0

        ref = ""
        val = ""
        for prop in find_all(fp, "property"):
            if len(prop) >= 3 and prop[1] == "Reference":
                ref = prop[2]
            elif len(prop) >= 3 and prop[1] == "Value":
                val = prop[2]
        if not ref:
            for ft in find_all(fp, "fp_text"):
                if len(ft) >= 3 and ft[1] == "reference":
                    ref = ft[2]
                elif len(ft) >= 3 and ft[1] == "value":
                    val = ft[2]

        path_node = find_one(fp, "path")
        path_val = path_node[1] if path_node and len(path_node) > 1 else ""
        if path_val and not path_val.startswith("/"):
            path_val = "/" + path_val

        fab_bbox = _layer_bbox(fp, fx, fy, frot, "F.Fab")
        crtyd_bbox = _layer_bbox(fp, fx, fy, frot, "F.CrtYd")

        fp_pads: List[Dict[str, Any]] = []
        for p in find_all(fp, "pad"):
            pnum = p[1] if len(p) > 1 else ""
            ptype = p[2] if len(p) > 2 else ""
            pshape = p[3] if len(p) > 3 else "rect"
            pat = find_one(p, "at")
            pxl = float(pat[1]) if pat and len(pat) >= 3 else 0.0
            pyl = float(pat[2]) if pat and len(pat) >= 3 else 0.0
            prot = float(pat[3]) if pat and len(pat) >= 4 else frot
            rx, ry = rot_pt(pxl, pyl, frot)
            psz = find_one(p, "size")
            sx = float(psz[1]) if psz and len(psz) >= 3 else 0.0
            sy = float(psz[2]) if psz and len(psz) >= 3 else 0.0
            pnet_node = find_one(p, "net")
            if pnet_node and len(pnet_node) > 2:
                pnet = pnet_node[2]
            elif pnet_node and len(pnet_node) == 2:
                pnet = nets.get(pnet_node[1], pnet_node[1])
            else:
                pnet = ""
            pad_entry = {
                "ref": ref,
                "fp_lib": lib,
                "pin": pnum,
                "type": ptype,
                "shape": pshape,
                "x": fx + rx,
                "y": fy + ry,
                "sx": sx,
                "sy": sy,
                "rot": prot,
                "net": pnet,
            }
            fp_pads.append(pad_entry)
            pads.append(pad_entry)

        # Ensure unique dict key even if malformed PCB has duplicate refs
        key = ref if ref and ref not in footprints else f"{ref}_{len(footprints)}"
        footprints[key] = {
            "ref": ref,
            "val": val,
            "lib": lib,
            "x": fx,
            "y": fy,
            "rot": frot,
            "path": path_val,
            "fab": fab_bbox,
            "crtyd": crtyd_bbox,
            "pads": fp_pads,
        }

    segments: List[Dict[str, Any]] = []
    for s in find_all(tree, "segment"):
        st = find_one(s, "start")
        en = find_one(s, "end")
        wd = find_one(s, "width")
        lay = find_one(s, "layer")
        ntn = find_one(s, "net")
        if not (st and en and wd and lay):
            continue
        raw_nt = ntn[1] if ntn and len(ntn) > 1 else ""
        nt = nets.get(raw_nt, raw_nt)
        if ntn and len(ntn) > 2:
            nt = ntn[2]
        x1, y1, x2, y2 = float(st[1]), float(st[2]), float(en[1]), float(en[2])
        segments.append({
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "w": float(wd[1]), "layer": lay[1], "net": nt,
            "len": math.hypot(x2 - x1, y2 - y1),
        })

    vias: List[Dict[str, Any]] = []
    for v in find_all(tree, "via"):
        at = find_one(v, "at")
        sz = find_one(v, "size")
        dr = find_one(v, "drill")
        ntn = find_one(v, "net")
        if not (at and sz and dr):
            continue
        raw_nt = ntn[1] if ntn and len(ntn) > 1 else ""
        nt = nets.get(raw_nt, raw_nt)
        if ntn and len(ntn) > 2:
            nt = ntn[2]
        vias.append({
            "x": float(at[1]), "y": float(at[2]),
            "size": float(sz[1]), "drill": float(dr[1]), "net": nt,
        })

    return {
        "nets": nets,
        "edge_bbox": edge_bbox,
        "zones": zones,
        "footprints": footprints,
        "pads": pads,
        "segments": segments,
        "vias": vias,
    }


def parse_netlist(net_path: str) -> Dict[str, Any]:
    with open(net_path, "r", encoding="utf-8") as f:
        tree = parse_sexp(f.read())

    comps: Dict[str, Dict[str, Any]] = {}
    comps_node = find_one(tree, "components")
    if comps_node:
        for c in find_all(comps_node, "comp"):
            ref_n = find_one(c, "ref")
            val_n = find_one(c, "value")
            fp_n = find_one(c, "footprint")
            ts_n = find_one(c, "tstamps")
            sp_n = find_one(c, "sheetpath")
            sheet_ts = "/"
            if sp_n:
                spt = find_one(sp_n, "tstamps")
                if spt and len(spt) > 1:
                    sheet_ts = spt[1]
            sym_ts = ts_n[1] if ts_n and len(ts_n) > 1 else ""
            if not sheet_ts.endswith("/"):
                sheet_ts += "/"
            full_path = f"{sheet_ts}{sym_ts}" if sym_ts else ""
            ref = ref_n[1] if ref_n and len(ref_n) > 1 else ""
            comps[ref] = {
                "ref": ref,
                "val": val_n[1] if val_n and len(val_n) > 1 else "",
                "footprint": fp_n[1] if fp_n and len(fp_n) > 1 else "",
                "path": full_path,
                "uuid": sym_ts,
            }

    nets: Dict[str, List[Dict[str, str]]] = {}
    nets_node = find_one(tree, "nets")
    if nets_node:
        for n in find_all(nets_node, "net"):
            nm_n = find_one(n, "name")
            nm = nm_n[1] if nm_n and len(nm_n) > 1 else ""
            nodes: List[Dict[str, str]] = []
            for nd in find_all(n, "node"):
                r_n = find_one(nd, "ref")
                p_n = find_one(nd, "pin")
                pt_n = find_one(nd, "pintype")
                pf_n = find_one(nd, "pinfunction")
                nodes.append({
                    "ref": r_n[1] if r_n and len(r_n) > 1 else "",
                    "pin": p_n[1] if p_n and len(p_n) > 1 else "",
                    "pintype": pt_n[1] if pt_n and len(pt_n) > 1 else "",
                    "pinfunction": pf_n[1] if pf_n and len(pf_n) > 1 else "",
                })
            nets[nm] = nodes

    return {"components": comps, "nets": nets}


def _parse_waivers(raw_waivers: List[str]) -> Tuple[Dict[str, List[str]], List[str]]:
    approved: Dict[str, List[str]] = defaultdict(list)
    rejected: List[str] = []
    for w in raw_waivers or []:
        if ":" not in w:
            rejected.append(f"{w} (missing '<RULE>:<reason> (approved by owner)' format)")
            continue
        code, reason = w.split(":", 1)
        code = code.strip().upper()
        reason = reason.strip()
        if "approved by owner" not in reason.lower():
            rejected.append(f"{w} (missing explicit 'approved by owner' authorization)")
            continue
        approved[code].append(reason)
    return approved, rejected


def _add_issue(
    issues: List[Dict[str, Any]],
    waived_log: List[Dict[str, Any]],
    approved_waivers: Dict[str, List[str]],
    code: str,
    message: str,
    details: Optional[Dict[str, Any]] = None
) -> None:
    entry: Dict[str, Any] = {"code": code, "message": message}
    if details:
        entry["details"] = details
    if code.upper() in approved_waivers:
        entry["waiver_reason"] = approved_waivers[code.upper()][0]
        waived_log.append(entry)
    else:
        issues.append(entry)


def _norm_ref_base(ref: str) -> str:
    return re.sub(r"\d+$", "", ref or "")


def _stage_paired_project(pcb_path: str, sch_path: str, tmpdir: str) -> Tuple[str, str]:
    """Copies PCB (+ sibling .kicad_pro/.kicad_dru) and schematic into tmpdir with matching stems."""
    stem = os.path.splitext(os.path.basename(pcb_path))[0]
    dst_pcb = os.path.join(tmpdir, f"{stem}.kicad_pcb")
    dst_sch = os.path.join(tmpdir, f"{stem}.kicad_sch")
    shutil.copy2(pcb_path, dst_pcb)
    shutil.copy2(sch_path, dst_sch)

    pcb_dir = os.path.dirname(os.path.abspath(pcb_path))
    pcb_base = os.path.splitext(pcb_path)[0]
    for ext in (".kicad_pro", ".kicad_dru"):
        src_sidecar = pcb_base + ext
        if os.path.exists(src_sidecar):
            shutil.copy2(src_sidecar, os.path.join(tmpdir, stem + ext))

    # Copy sibling sub-sheet schematics if hierarchical design exists
    sch_dir = os.path.dirname(os.path.abspath(sch_path))
    if sch_dir != pcb_dir or os.path.abspath(sch_path) != os.path.abspath(os.path.join(pcb_dir, stem + ".kicad_sch")):
        for fname in os.listdir(sch_dir):
            if fname.endswith(".kicad_sch") and os.path.abspath(os.path.join(sch_dir, fname)) != os.path.abspath(sch_path):
                dst_sub = os.path.join(tmpdir, fname)
                if not os.path.exists(dst_sub):
                    shutil.copy2(os.path.join(sch_dir, fname), dst_sub)

    return dst_pcb, dst_sch


def evaluate_g1(
    pcb_path: str,
    sch_path: Optional[str],
    pcb_data: Dict[str, Any],
    kicad_cli: str,
    approved_waivers: Dict[str, List[str]],
    waived_log: List[Dict[str, Any]],
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    issues: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {
        "schematic_path": sch_path,
        "parity_ran": False,
        "drc_errors": None,
        "drc_warnings": None,
        "erc_errors": None,
        "erc_warnings": None,
        "unconnected_items": None,
        "schematic_parity_errors": None,
        "pcb_footprints": len(pcb_data["footprints"]),
        "sch_components": None,
        "uuid_linked_count": 0,
        "pcb_unlinked_refs": [],
        "sch_unlinked_refs": [],
    }

    if not sch_path or not os.path.exists(sch_path):
        _add_issue(
            issues, waived_log, approved_waivers,
            "G1_MISSING_SCHEMATIC",
            f"Missing sibling/explicit schematic for parity verification: {sch_path or '<none>'}",
            {"pcb_path": pcb_path},
        )
        return {"status": "FAIL" if issues else "PASS", "issues": issues, "metrics": meta}, None

    sch_netlist: Optional[Dict[str, Any]] = None
    with tempfile.TemporaryDirectory(prefix="raylab_g1_") as tmpdir:
        staged_pcb, staged_sch = _stage_paired_project(pcb_path, sch_path, tmpdir)
        drc_json = os.path.join(tmpdir, "drc_parity.json")
        net_file = os.path.join(tmpdir, "sch.net")

        drc_cmd = [
            kicad_cli, "pcb", "drc",
            "--schematic-parity", "--all-track-errors", "--severity-all", "--refill-zones",
            "--format", "json", "--output", drc_json, staged_pcb,
        ]
        drc_res = subprocess.run(drc_cmd, capture_output=True, text=True)
        if not os.path.exists(drc_json) or os.path.getsize(drc_json) == 0:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G1_DRC_CLI_ERROR",
                f"kicad-cli pcb drc failed (code {drc_res.returncode})",
                {"stderr": (drc_res.stderr or drc_res.stdout)[:400]},
            )
        else:
            meta["parity_ran"] = True
            with open(drc_json, "r", encoding="utf-8", errors="ignore") as f:
                raw_drc = json.load(f)
            violations = raw_drc.get("violations", [])
            unconnected = raw_drc.get("unconnected_items", [])
            parity = raw_drc.get("schematic_parity", [])
            drc_errs = [v for v in violations if v.get("severity", "error") == "error"]
            drc_warns = [v for v in violations if v.get("severity", "error") != "error"]
            meta["drc_errors"] = len(drc_errs)
            meta["drc_warnings"] = len(drc_warns)
            meta["unconnected_items"] = len(unconnected)
            meta["schematic_parity_errors"] = len(parity)

            if drc_errs:
                _add_issue(
                    issues, waived_log, approved_waivers,
                    "G1_DRC_ERRORS",
                    f"{len(drc_errs)} DRC error(s) detected",
                    {"sample": [v.get("description", "") for v in drc_errs[:10]]},
                )
            if unconnected:
                _add_issue(
                    issues, waived_log, approved_waivers,
                    "G1_UNCONNECTED_ITEMS",
                    f"{len(unconnected)} unconnected item(s) detected",
                    {"sample": [u.get("description", "") for u in unconnected[:10]]},
                )
            if parity:
                _add_issue(
                    issues, waived_log, approved_waivers,
                    "G1_SCHEMATIC_PARITY",
                    f"{len(parity)} schematic parity mismatch(es) detected",
                    {"sample": [f"{p.get('type')}: {p.get('description')}" for p in parity[:15]]},
                )

        # Run Zero-ERC check on staged schematic (per AGENTS.md G1)
        erc_json = os.path.join(tmpdir, "sch_erc.json")
        erc_cmd = [kicad_cli, "sch", "erc", "--severity-all", "--format", "json", "--output", erc_json, staged_sch]
        erc_res = subprocess.run(erc_cmd, capture_output=True, text=True)
        if not os.path.exists(erc_json) or os.path.getsize(erc_json) == 0:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G1_ERC_CLI_ERROR",
                f"kicad-cli sch erc failed (code {erc_res.returncode})",
                {"stderr": (erc_res.stderr or erc_res.stdout)[:400]},
            )
        else:
            with open(erc_json, "r", encoding="utf-8", errors="ignore") as f:
                raw_erc = json.load(f)
            erc_violations = list(raw_erc.get("violations", []))
            for sheet in raw_erc.get("sheets", []):
                erc_violations.extend(sheet.get("violations", []))
            erc_errs = [v for v in erc_violations if v.get("severity", "error") == "error"]
            erc_warns = [v for v in erc_violations if v.get("severity", "error") != "error"]
            meta["erc_errors"] = len(erc_errs)
            meta["erc_warnings"] = len(erc_warns)
            if erc_errs:
                _add_issue(
                    issues, waived_log, approved_waivers,
                    "G1_ERC_ERRORS",
                    f"{len(erc_errs)} schematic ERC error(s) detected",
                    {"sample": [f"{v.get('type')}: {v.get('description')}" for v in erc_errs[:10]]},
                )

        # Export schematic netlist for UUID linkage & G2
        net_cmd = [kicad_cli, "sch", "export", "netlist", "--format", "kicadsexpr", "--output", net_file, staged_sch]
        net_res = subprocess.run(net_cmd, capture_output=True, text=True)
        if not os.path.exists(net_file) or os.path.getsize(net_file) == 0:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G1_NETLIST_CLI_ERROR",
                f"kicad-cli sch export netlist failed (code {net_res.returncode})",
                {"stderr": (net_res.stderr or net_res.stdout)[:400]},
            )
        else:
            sch_netlist = parse_netlist(net_file)
            sch_comps = sch_netlist["components"]
            meta["sch_components"] = len(sch_comps)

            sch_by_path: Dict[str, str] = {}
            for ref, info in sch_comps.items():
                if info["path"]:
                    sch_by_path[info["path"]] = ref

            pcb_unlinked: List[str] = []
            matched_sch_refs: set = set()
            ref_uuid_mismatch: List[str] = []
            for fp in pcb_data["footprints"].values():
                ppath = fp["path"]
                if ppath in sch_by_path:
                    matched_sch_refs.add(sch_by_path[ppath])
                    meta["uuid_linked_count"] += 1
                    if sch_by_path[ppath] != fp["ref"]:
                        ref_uuid_mismatch.append(f"PCB {fp['ref']} <-> SCH {sch_by_path[ppath]} ({ppath})")
                else:
                    pcb_unlinked.append(f"{fp['ref']} ({ppath or 'no-path'})")

            sch_unlinked = sorted(r for r in sch_comps if r not in matched_sch_refs)
            meta["pcb_unlinked_refs"] = pcb_unlinked
            meta["sch_unlinked_refs"] = sch_unlinked

            if pcb_unlinked or sch_unlinked or ref_uuid_mismatch:
                _add_issue(
                    issues, waived_log, approved_waivers,
                    "G1_UUID_UNLINKED",
                    f"UUID linkage incomplete: {meta['uuid_linked_count']}/{len(sch_comps)} linked "
                    f"({len(pcb_unlinked)} PCB unlinked, {len(sch_unlinked)} SCH unlinked, {len(ref_uuid_mismatch)} ref mismatch)",
                    {
                        "pcb_unlinked": pcb_unlinked[:20],
                        "sch_unlinked": sch_unlinked[:20],
                        "ref_uuid_mismatch": ref_uuid_mismatch[:20],
                    },
                )

    return {"status": "FAIL" if issues else "PASS", "issues": issues, "metrics": meta}, sch_netlist


def evaluate_g2(
    pcb_data: Dict[str, Any],
    sch_netlist: Optional[Dict[str, Any]],
    approved_waivers: Dict[str, List[str]],
    waived_log: List[Dict[str, Any]],
) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    pcb_fps = pcb_data["footprints"]

    # Map pads by net on PCB
    pcb_pads_by_net: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in pcb_data["pads"]:
        if p["net"]:
            pcb_pads_by_net[p["net"]].append(p)

    # Identify schematic no_connect pins (ref, pin)
    sch_no_connect_pins: set = set()
    if sch_netlist:
        for nm, nodes in sch_netlist["nets"].items():
            for nd in nodes:
                if "no_connect" in nd.get("pintype", "").lower():
                    sch_no_connect_pins.add((nd["ref"], nd["pin"]))

    # 1. Floating 2-pin passives (incl. completely unassigned net="") & unexpected 1-pad nets on PCB
    floating_passives_pcb: List[str] = []
    unexpected_single_pcb: List[str] = []
    for p in pcb_data["pads"]:
        if not p["net"]:
            ref, pin = p["ref"], p["pin"]
            fp_info = next((f for f in pcb_fps.values() if f["ref"] == ref), None)
            pad_cnt = len(fp_info["pads"]) if fp_info else 0
            if (ref, pin) in sch_no_connect_pins:
                continue
            if bool(PASSIVE_REF_RE.match(ref)) and pad_cnt == 2:
                floating_passives_pcb.append(f"{ref}.{pin} (<unassigned>)")
    for nm, ps in sorted(pcb_pads_by_net.items()):
        if len(ps) == 1 or nm.lower().startswith("unconnected-"):
            for p in ps:
                ref, pin = p["ref"], p["pin"]
                fp_info = next((f for f in pcb_fps.values() if f["ref"] == ref), None)
                pad_cnt = len(fp_info["pads"]) if fp_info else 0
                is_passive_2pin = bool(PASSIVE_REF_RE.match(ref)) and pad_cnt == 2
                if (ref, pin) in sch_no_connect_pins:
                    continue
                if is_passive_2pin:
                    floating_passives_pcb.append(f"{ref}.{pin} ({nm})")
                elif nm.lower().startswith("unconnected-") or len(ps) == 1:
                    unexpected_single_pcb.append(f"{ref}.{pin} ({nm})")

    if floating_passives_pcb:
        _add_issue(
            issues, waived_log, approved_waivers,
            "G2_FLOATING_PASSIVE",
            f"{len(floating_passives_pcb)} floating 2-pin passive pin(s) on PCB",
            {"pins": sorted(set(floating_passives_pcb))},
        )
    if unexpected_single_pcb:
        _add_issue(
            issues, waived_log, approved_waivers,
            "G2_UNEXPECTED_SINGLE_PAD_NET",
            f"{len(unexpected_single_pcb)} single-pad/unconnected pin(s) not marked no_connect in schematic",
            {"pins": sorted(set(unexpected_single_pcb))},
        )

    # Also check schematic netlist for floating 2-pin passives
    floating_passives_sch: List[str] = []
    if sch_netlist:
        sch_comps = sch_netlist["components"]
        for nm, nodes in sorted(sch_netlist["nets"].items()):
            if len(nodes) == 1:
                nd = nodes[0]
                if "no_connect" in nd.get("pintype", "").lower():
                    continue
                if PASSIVE_REF_RE.match(nd["ref"]) and nd["ref"] in sch_comps:
                    floating_passives_sch.append(f"{nd['ref']}.{nd['pin']} ({nm})")
        if floating_passives_sch:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G2_FLOATING_PASSIVE_SCH",
                f"{len(floating_passives_sch)} floating passive pin(s) in schematic",
                {"pins": sorted(set(floating_passives_sch))},
            )

    # 2. Ref mismatch / suffixed ref drift detection
    ref_mismatches: List[str] = []
    if sch_netlist:
        pcb_refs = {fp["ref"] for fp in pcb_fps.values() if fp["ref"]}
        sch_refs = set(sch_netlist["components"].keys())
        only_pcb = sorted(pcb_refs - sch_refs)
        only_sch = sorted(sch_refs - pcb_refs)
        if only_pcb or only_sch:
            # Pair suffixed candidates (e.g. R_loop <-> R_loop1)
            paired_hints: List[str] = []
            for pr in only_pcb:
                pb = _norm_ref_base(pr)
                for sr in only_sch:
                    if _norm_ref_base(sr) == pb:
                        paired_hints.append(f"PCB '{pr}' vs SCH '{sr}'")
            ref_mismatches = paired_hints
            _add_issue(
                issues, waived_log, approved_waivers,
                "G2_REF_MISMATCH",
                f"Reference mismatch between PCB and schematic ({len(only_pcb)} PCB-only, {len(only_sch)} SCH-only)",
                {"pcb_only": only_pcb, "sch_only": only_sch, "suffixed_pairs": paired_hints},
            )

    # 3. TL431 feedback topology sanity check (on PCB and, if present, schematic)
    tl431_checked: List[Dict[str, Any]] = []
    for fp in pcb_fps.values():
        if "TL431" in fp["val"].upper() or "TL431" in fp["lib"].upper():
            # Identify REF pin: use schematic pinfunction when available, else pin '1' (TO-92_Inline TL431LP)
            ref_pin = "1"
            if sch_netlist:
                for nodes in sch_netlist["nets"].values():
                    for nd in nodes:
                        if nd["ref"] == fp["ref"] and "REF" in nd.get("pinfunction", "").upper():
                            ref_pin = nd["pin"]
                            break
            ref_pad = next((p for p in fp["pads"] if p["pin"] == ref_pin), None)
            ref_net = ref_pad["net"] if ref_pad else ""
            res_on_net = sorted({
                p["ref"] for p in pcb_pads_by_net.get(ref_net, [])
                if RESISTOR_REF_RE.match(p["ref"])
            })
            # Check that each divider resistor also has its OTHER pin connected to a real non-floating net
            broken_div_res: List[str] = []
            for rref in res_on_net:
                rfp = next((f for f in pcb_fps.values() if f["ref"] == rref), None)
                if not rfp:
                    continue
                for rp in rfp["pads"]:
                    if rp["net"] != ref_net:
                        if not rp["net"] or rp["net"].lower().startswith("unconnected-") or len(pcb_pads_by_net.get(rp["net"], [])) < 2:
                            broken_div_res.append(f"{rref}.{rp['pin']} ({rp['net'] or 'no-net'})")
            tl431_checked.append({
                "ref": fp["ref"], "ref_pin": ref_pin, "ref_net": ref_net,
                "resistors_on_ref_net": res_on_net, "broken_divider_pins": broken_div_res,
            })
            if len(res_on_net) < 2 or broken_div_res:
                _add_issue(
                    issues, waived_log, approved_waivers,
                    "G2_TL431_TOPOLOGY",
                    f"TL431 {fp['ref']} REF net '{ref_net}' invalid divider "
                    f"(resistors={res_on_net}, broken_pins={broken_div_res})",
                    tl431_checked[-1],
                )

    return {
        "status": "FAIL" if issues else "PASS",
        "issues": issues,
        "metrics": {
            "floating_passives_pcb": sorted(set(floating_passives_pcb)),
            "floating_passives_sch": sorted(set(floating_passives_sch)),
            "unexpected_single_pad_pcb": sorted(set(unexpected_single_pcb)),
            "ref_suffix_hints": ref_mismatches,
            "tl431_checks": tl431_checked,
        },
    }


def _is_intrinsic_fp_pad_pair(ref_a: str, lib_a: str, ref_b: str, lib_b: str) -> bool:
    if ref_a and ref_a == ref_b:
        return True
    return False


def _is_pin_entry_stub(seg: Dict[str, Any], pcb_data: Dict[str, Any]) -> bool:
    if seg["len"] > 3.5:
        return False
    for p in pcb_data["pads"]:
        if p["net"] != seg["net"]:
            continue
        if math.hypot(seg["x1"] - p["x"], seg["y1"] - p["y"]) < 0.25 or math.hypot(seg["x2"] - p["x"], seg["y2"] - p["y"]) < 0.25:
            if any(tok in p["fp_lib"] for tok in INTRINSIC_PIN_ENTRY_FP_TOKENS):
                return True
    return False


def evaluate_g3(
    pcb_data: Dict[str, Any],
    fab_mode: str,
    hv_clearance_mm: float,
    coated: bool,
    min_trench_mm: float,
    trench_override: Optional[Tuple[float, float]],
    extra_hv: set,
    approved_waivers: Dict[str, List[str]],
    waived_log: List[Dict[str, Any]],
) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    segs = pcb_data["segments"]
    vias = pcb_data["vias"]
    pads = pcb_data["pads"]
    fps = pcb_data["footprints"]

    bcu = [s for s in segs if s["layer"] == "B.Cu"]
    fcu = [s for s in segs if s["layer"] == "F.Cu"]
    effective_hv_cl = 0.8 if coated else hv_clearance_mm

    # 1. Exact B.Cu HV clearance (seg-seg and seg-pad)
    hv_seg_breaches: List[Dict[str, Any]] = []
    min_hv_seg_gap = float("inf")
    min_hv_seg_info = None
    min_hv_hv_gap = float("inf")
    min_hv_hv_info = None
    for i in range(len(bcu)):
        a = bcu[i]
        cls_a = classify_net(a["net"], extra_hv)
        for j in range(i + 1, len(bcu)):
            b = bcu[j]
            if a["net"] == b["net"]:
                continue
            cls_b = classify_net(b["net"], extra_hv)
            if cls_a != "HV" and cls_b != "HV":
                continue
            gap = dist_seg_seg((a["x1"], a["y1"], a["x2"], a["y2"]), (b["x1"], b["y1"], b["x2"], b["y2"])) - (a["w"] + b["w"]) / 2.0
            if gap < min_hv_seg_gap:
                min_hv_seg_gap = gap
                min_hv_seg_info = f"{a['net']} <-> {b['net']} near ({(a['x1']+a['x2'])/2:.1f}, {(a['y1']+a['y2'])/2:.1f})"
            if cls_a == "HV" and cls_b == "HV" and gap < min_hv_hv_gap:
                min_hv_hv_gap = gap
                min_hv_hv_info = f"{a['net']} <-> {b['net']} near ({(a['x1']+a['x2'])/2:.1f}, {(a['y1']+a['y2'])/2:.1f})"
            if gap < effective_hv_cl - 1e-3:
                hv_seg_breaches.append({
                    "gap_mm": round(gap, 3),
                    "req_mm": effective_hv_cl,
                    "nets": [a["net"], b["net"]],
                    "at": [round((a["x1"] + a["x2"]) / 2.0, 2), round((a["y1"] + a["y2"]) / 2.0, 2)],
                })

    hv_seg_breaches.sort(key=lambda x: x["gap_mm"])
    if hv_seg_breaches:
        _add_issue(
            issues, waived_log, approved_waivers,
            "G3_HV_CLEARANCE",
            f"{len(hv_seg_breaches)} B.Cu HV segment clearance breach(es) below {effective_hv_cl:.2f} mm "
            f"(min {hv_seg_breaches[0]['gap_mm']:.3f} mm, coated={coated})",
            {"worst": hv_seg_breaches[:10]},
        )

    hv_pad_breaches: List[Dict[str, Any]] = []
    for s in bcu:
        cls_s = classify_net(s["net"], extra_hv)
        s_box = (min(s["x1"], s["x2"]) - 5.0, min(s["y1"], s["y2"]) - 5.0, max(s["x1"], s["x2"]) + 5.0, max(s["y1"], s["y2"]) + 5.0)
        for p in pads:
            if not p["net"] or p["net"] == s["net"] or p["net"].lower().startswith("unconnected-"):
                continue
            cls_p = classify_net(p["net"], extra_hv)
            if cls_s != "HV" and cls_p != "HV":
                continue
            if not (s_box[0] <= p["x"] <= s_box[2] and s_box[1] <= p["y"] <= s_box[3]):
                continue
            # Exclude intrinsic pin exit directly from a sibling pad of the same component (e.g., TO-220 / J1)
            owns_sibling = any(
                sp["ref"] == p["ref"] and sp["net"] == s["net"]
                and (math.hypot(s["x1"] - sp["x"], s["y1"] - sp["y"]) < 0.25 or math.hypot(s["x2"] - sp["x"], s["y2"] - sp["y"]) < 0.25)
                for sp in pads
            )
            if owns_sibling:
                continue
            gap = dist_seg_pad((s["x1"], s["y1"], s["x2"], s["y2"]), p) - s["w"] / 2.0
            if gap < effective_hv_cl - 1e-3:
                hv_pad_breaches.append({
                    "gap_mm": round(gap, 3),
                    "req_mm": effective_hv_cl,
                    "seg_net": s["net"],
                    "pad": f"{p['ref']}.{p['pin']}({p['net']})",
                    "at": [round(p["x"], 2), round(p["y"], 2)],
                })
    hv_pad_breaches.sort(key=lambda x: x["gap_mm"])
    if hv_pad_breaches:
        _add_issue(
            issues, waived_log, approved_waivers,
            "G3_HV_PAD_CLEARANCE",
            f"{len(hv_pad_breaches)} B.Cu HV seg-to-pad clearance breach(es) below {effective_hv_cl:.2f} mm "
            f"(min {hv_pad_breaches[0]['gap_mm']:.3f} mm)",
            {"worst": hv_pad_breaches[:10]},
        )

    # 2. Galvanic Isolation Trench
    trench_range = trench_override
    if trench_range is None:
        for z in pcb_data["zones"]:
            if z["is_keepout"] and z["bbox"] and "ISO_TRENCH" in z["name"].upper():
                trench_range = (z["bbox"][0], z["bbox"][2])
                break

    trench_metrics: Dict[str, Any] = {"detected_range_x": list(trench_range) if trench_range else None, "width_mm": None, "crossings": 0}
    if trench_range is not None:
        tx1, tx2 = trench_range
        twidth = tx2 - tx1
        trench_metrics["width_mm"] = round(twidth, 3)
        if twidth < min_trench_mm - 1e-3:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_ISOLATION_TRENCH_WIDTH",
                f"Isolation trench width {twidth:.2f} mm < required {min_trench_mm:.2f} mm",
                {"range_x": [tx1, tx2]},
            )
        cross_segs = [
            f"{s['layer']} {s['net']} ({s['x1']:.2f},{s['y1']:.2f})->({s['x2']:.2f},{s['y2']:.2f})"
            for s in segs
            if not (max(s["x1"], s["x2"]) + s["w"] / 2.0 <= tx1 or min(s["x1"], s["x2"]) - s["w"] / 2.0 >= tx2)
        ]
        cross_vias = [
            f"VIA {v['net']} ({v['x']:.2f},{v['y']:.2f})"
            for v in vias
            if not (v["x"] + v["size"] / 2.0 <= tx1 or v["x"] - v["size"] / 2.0 >= tx2)
        ]
        trench_metrics["crossings"] = len(cross_segs) + len(cross_vias)
        if cross_segs or cross_vias:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_ISOLATION_TRENCH_BREACH",
                f"{len(cross_segs)} track(s) and {len(cross_vias)} via(s) enter isolation trench X=[{tx1:.2f}, {tx2:.2f}]",
                {"tracks": cross_segs[:10], "vias": cross_vias[:10]},
            )

    # 3. TO-220 heatsink tab keepouts
    tab_breaches: List[str] = []
    for fp in fps.values():
        if "TO-220" not in fp["lib"].upper() or not fp["pads"] or not (fp["fab"] or fp["crtyd"]):
            continue
        bb = fp["crtyd"] or fp["fab"]
        pxs = [p["x"] for p in fp["pads"]]
        pys = [p["y"] for p in fp["pads"]]
        cx_min, cx_max = min(pxs), max(pxs)
        cy_min, cy_max = min(pys), max(pys)
        # Determine tab side along dominant perpendicular extension beyond pin row
        ext_up = cy_min - bb[1]
        ext_dn = bb[3] - cy_max
        ext_lt = cx_min - bb[0]
        ext_rt = bb[2] - cx_max
        best_ext = max(ext_up, ext_dn, ext_lt, ext_rt)
        if best_ext < 1.5:
            continue
        if best_ext == ext_up:
            tz = (bb[0], bb[1], bb[2], cy_min - 1.1)
        elif best_ext == ext_dn:
            tz = (bb[0], cy_max + 1.1, bb[2], bb[3])
        elif best_ext == ext_lt:
            tz = (bb[0], bb[1], cx_min - 1.1, bb[3])
        else:
            tz = (cx_max + 1.1, bb[1], bb[2], bb[3])
        for s in segs:
            sx1, sx2 = min(s["x1"], s["x2"]) - s["w"] / 2.0, max(s["x1"], s["x2"]) + s["w"] / 2.0
            sy1, sy2 = min(s["y1"], s["y2"]) - s["w"] / 2.0, max(s["y1"], s["y2"]) + s["w"] / 2.0
            if not (sx2 <= tz[0] or sx1 >= tz[2] or sy2 <= tz[1] or sy1 >= tz[3]):
                tab_breaches.append(f"{fp['ref']} tab <- {s['layer']} {s['net']} ({s['x1']:.1f},{s['y1']:.1f})->({s['x2']:.1f},{s['y2']:.1f})")
        for v in vias:
            r = v["size"] / 2.0
            if not (v["x"] + r <= tz[0] or v["x"] - r >= tz[2] or v["y"] + r <= tz[1] or v["y"] - r >= tz[3]):
                tab_breaches.append(f"{fp['ref']} tab <- VIA {v['net']} ({v['x']:.1f},{v['y']:.1f})")
    if tab_breaches:
        _add_issue(
            issues, waived_log, approved_waivers,
            "G3_HEATSINK_TAB_KEEPOUT",
            f"{len(tab_breaches)} track/via overlap(s) inside TO-220 heatsink tab zone",
            {"hits": tab_breaches[:15]},
        )

    # 4. Fab-1L+J / B+J specific DIY rules
    norm_mode = fab_mode.upper().replace("_", "-").replace("FAB-", "")
    bj_metrics: Dict[str, Any] = {}
    if norm_mode in ("1L+J", "1L-J", "B+J", "BJ", "FAB-1L-J"):
        # Trace widths on B.Cu
        thin_bcu: List[str] = []
        accepted_stubs: List[str] = []
        for s in bcu:
            cls = classify_net(s["net"], extra_hv)
            req = 1.5 if cls in ("HV", "PWR") else 1.0
            if s["w"] < req - 1e-3:
                if _is_pin_entry_stub(s, pcb_data) and s["w"] >= 0.99:
                    accepted_stubs.append(f"{s['net']} w={s['w']:.2f} len={s['len']:.2f}")
                else:
                    thin_bcu.append(f"{s['net']} w={s['w']:.2f} (req>={req:.1f}) len={s['len']:.2f} ({s['x1']:.1f},{s['y1']:.1f})")
        if thin_bcu:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_TRACE_WIDTH",
                f"{len(thin_bcu)} B.Cu segment(s) below Fab-1L+J width requirement",
                {"segments": thin_bcu[:15]},
            )

        # Cross-net F.Cu crossings
        f_cross: List[str] = []
        for i in range(len(fcu)):
            for j in range(i + 1, len(fcu)):
                if fcu[i]["net"] == fcu[j]["net"]:
                    continue
                if segs_intersect((fcu[i]["x1"], fcu[i]["y1"], fcu[i]["x2"], fcu[i]["y2"]),
                                  (fcu[j]["x1"], fcu[j]["y1"], fcu[j]["x2"], fcu[j]["y2"])):
                    f_cross.append(f"{fcu[i]['net']} <-> {fcu[j]['net']} near ({(fcu[i]['x1']+fcu[i]['x2'])/2:.1f},{(fcu[i]['y1']+fcu[i]['y2'])/2:.1f})")
        if f_cross:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_FCU_CROSSING",
                f"{len(f_cross)} cross-net F.Cu jumper crossing(s)",
                {"crossings": f_cross[:15]},
            )

        # F.Cu direct THT pad landings (must land on jumper vias)
        f_pad_landings: List[str] = []
        for s in fcu:
            for pt in ((s["x1"], s["y1"]), (s["x2"], s["y2"])):
                for p in pads:
                    if math.hypot(pt[0] - p["x"], pt[1] - p["y"]) < 0.25:
                        f_pad_landings.append(f"{s['net']} @ {p['ref']}.{p['pin']} ({pt[0]:.2f},{pt[1]:.2f})")
        if f_pad_landings:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_FCU_PAD_LANDING",
                f"{len(f_pad_landings)} F.Cu jumper endpoint(s) land directly on THT pads instead of jumper vias",
                {"landings": sorted(set(f_pad_landings))[:15]},
            )

        # Via sizes + via under flush component body (F.Fab area >= 60 mm²)
        bad_vias: List[str] = []
        vias_under_body: List[str] = []
        for v in vias:
            if v["size"] < 2.0 - 1e-3 or v["drill"] < 0.8 - 1e-3:
                bad_vias.append(f"{v['net']} ({v['x']:.2f},{v['y']:.2f}) size={v['size']:.2f} drill={v['drill']:.2f}")
            for fp in fps.values():
                fb = fp["fab"]
                if not fb:
                    continue
                area = (fb[2] - fb[0]) * (fb[3] - fb[1])
                if area < 60.0:
                    continue
                if fb[0] <= v["x"] <= fb[2] and fb[1] <= v["y"] <= fb[3]:
                    vias_under_body.append(f"{v['net']} ({v['x']:.2f},{v['y']:.2f}) inside {fp['ref']} F.Fab")
        if bad_vias:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_VIA_SIZE",
                f"{len(bad_vias)} via(s) smaller than DIY Ø2.0/0.8 mm minimum",
                {"vias": bad_vias[:15]},
            )
        if vias_under_body:
            _add_issue(
                issues, waived_log, approved_waivers,
                "G3_VIA_UNDER_BODY",
                f"{len(vias_under_body)} jumper via(s) under flush component F.Fab body",
                {"hits": vias_under_body[:15]},
            )

        bj_metrics = {
            "accepted_pin_entry_stubs": accepted_stubs,
            "bcu_segs": len(bcu),
            "fcu_segs": len(fcu),
            "vias": len(vias),
            "fcu_crossings": len(f_cross),
            "fcu_pad_landings": len(set(f_pad_landings)),
            "vias_under_body": len(vias_under_body),
        }

    return {
        "status": "FAIL" if issues else "PASS",
        "issues": issues,
        "metrics": {
            "fab_mode": fab_mode,
            "hv_clearance_req_mm": effective_hv_cl,
            "coated": coated,
            "min_bcu_hv_seg_gap_mm": round(min_hv_seg_gap, 3) if math.isfinite(min_hv_seg_gap) else None,
            "min_bcu_hv_seg_info": min_hv_seg_info,
            "min_bcu_hv_to_hv_gap_mm": round(min_hv_hv_gap, 3) if math.isfinite(min_hv_hv_gap) else None,
            "min_bcu_hv_to_hv_info": min_hv_hv_info,
            "hv_seg_breaches": len(hv_seg_breaches),
            "hv_pad_breaches": len(hv_pad_breaches),
            "isolation_trench": trench_metrics,
            "heatsink_tab_breaches": len(tab_breaches),
            "bj_metrics": bj_metrics,
        },
    }


def run_signoff_gate(
    pcb_path: str,
    schematic_path: Optional[str] = None,
    fab_mode: str = "B+J",
    hv_clearance_mm: float = 2.5,
    coated: bool = False,
    min_trench_mm: float = 5.0,
    trench_x: Optional[Tuple[float, float]] = None,
    hv_nets: Optional[List[str]] = None,
    waivers: Optional[List[str]] = None,
    kicad_cli: str = "kicad-cli",
) -> Dict[str, Any]:
    approved_waivers, rejected_waivers = _parse_waivers(waivers or [])
    waived_log: List[Dict[str, Any]] = []
    g4_issues: List[Dict[str, Any]] = []

    if not os.path.exists(pcb_path):
        return {
            "overall_status": "FAIL",
            "pcb_path": pcb_path,
            "gates": {
                "G4": {
                    "status": "FAIL",
                    "issues": [{"code": "G4_PCB_NOT_FOUND", "message": f"PCB not found: {pcb_path}"}],
                }
            },
            "waivers_applied": [],
            "waivers_rejected": rejected_waivers,
        }

    # Resolve sibling schematic when not explicitly provided
    resolved_sch = schematic_path
    if not resolved_sch:
        candidate = os.path.splitext(pcb_path)[0] + ".kicad_sch"
        resolved_sch = candidate if os.path.exists(candidate) else None

    try:
        pcb_data = parse_pcb(pcb_path)
        g1, sch_netlist = evaluate_g1(pcb_path, resolved_sch, pcb_data, kicad_cli, approved_waivers, waived_log)
        g2 = evaluate_g2(pcb_data, sch_netlist, approved_waivers, waived_log)
        g3 = evaluate_g3(
            pcb_data, fab_mode, hv_clearance_mm, coated, min_trench_mm,
            trench_x, set(hv_nets or []), approved_waivers, waived_log,
        )
    except Exception as exc:
        g4_issues.append({"code": "G4_EXCEPTION", "message": f"Gate execution error (fail-closed): {type(exc).__name__}: {exc}"})
        return {
            "overall_status": "FAIL",
            "pcb_path": pcb_path,
            "gates": {"G4": {"status": "FAIL", "issues": g4_issues}},
            "waivers_applied": waived_log,
            "waivers_rejected": rejected_waivers,
        }

    g4 = {"status": "FAIL" if g4_issues else "PASS", "issues": g4_issues}
    gates = {"G1": g1, "G2": g2, "G3": g3, "G4": g4}
    overall_pass = all(g["status"] == "PASS" for g in gates.values())

    return {
        "overall_status": "PASS" if overall_pass else "FAIL",
        "pcb_path": pcb_path,
        "schematic_path": resolved_sch,
        "gates": gates,
        "waivers_applied": waived_log,
        "waivers_rejected": rejected_waivers,
    }


def _parse_trench_arg(val: Optional[str]) -> Optional[Tuple[float, float]]:
    if not val:
        return None
    parts = [p.strip() for p in val.split(",")]
    if len(parts) != 2:
        raise ValueError(f"--trench-x expects 'MIN,MAX', got '{val}'")
    lo, hi = float(parts[0]), float(parts[1])
    if hi <= lo:
        raise ValueError(f"--trench-x MAX must exceed MIN, got '{val}'")
    return (lo, hi)


def main() -> None:
    parser = argparse.ArgumentParser(description="RayLab fail-closed KiCad PCB sign-off gate (G1-G4)")
    parser.add_argument("pcb", help="Target .kicad_pcb file")
    parser.add_argument("--schematic", default=None, help="Explicit .kicad_sch path (defaults to sibling <stem>.kicad_sch)")
    parser.add_argument("--fab-mode", default="B+J", help="Fabrication mode: B+J / Fab-1L+J / Fab-2L / Fab-1L")
    parser.add_argument("--hv-clearance-mm", type=float, default=2.5, help="Bare HV clearance requirement in mm (IPC-2221B B2 default 2.5)")
    parser.add_argument("--coated", action="store_true", help="Declare documented conformal coating (relaxes HV clearance to 0.8 mm)")
    parser.add_argument("--min-trench-mm", type=float, default=5.0, help="Minimum galvanic isolation trench width in mm (default 5.0)")
    parser.add_argument("--trench-x", default=None, help="Explicit isolation trench X range 'MIN,MAX' (auto-detects ISO_TRENCH* keepout)")
    parser.add_argument("--hv-net", action="append", default=[], help="Additional HV net name (repeatable)")
    parser.add_argument("--waiver", action="append", default=[], help="Owner-approved waiver '<RULE_CODE>:<reason> (approved by owner)'")
    parser.add_argument("--output", default=None, help="Optional JSON report output path")
    parser.add_argument("--kicad-cli", default="kicad-cli", help="Path to kicad-cli binary")
    args = parser.parse_args()

    try:
        trench_tuple = _parse_trench_arg(args.trench_x)
        result = run_signoff_gate(
            pcb_path=args.pcb,
            schematic_path=args.schematic,
            fab_mode=args.fab_mode,
            hv_clearance_mm=args.hv_clearance_mm,
            coated=args.coated,
            min_trench_mm=args.min_trench_mm,
            trench_x=trench_tuple,
            hv_nets=args.hv_net,
            waivers=args.waiver,
            kicad_cli=args.kicad_cli,
        )
    except Exception as exc:
        result = {
            "overall_status": "FAIL",
            "pcb_path": args.pcb,
            "gates": {"G4": {"status": "FAIL", "issues": [{"code": "G4_CLI_EXCEPTION", "message": str(exc)}]}},
        }

    if args.output:
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)

    print(json.dumps(result, indent=2, ensure_ascii=False))
    sys.exit(0 if result["overall_status"] == "PASS" else 2)


if __name__ == "__main__":
    main()
