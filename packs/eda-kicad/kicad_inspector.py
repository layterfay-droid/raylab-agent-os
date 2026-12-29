#!/usr/bin/env python3
"""
kicad_inspector.py - Headless KiCad PCB Analyzer & Metadata Inspector.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Extracts structured JSON containing:
1. Board bounding box and physical dimensions (from Edge.Cuts or drawing bounds).
2. All footprints with reference, value, position, rotation, bounding box, and pads.
3. Pad nets, unique netlists, and total component/pad counts.
4. DRC violation count and condensed audit summary via kicad-cli.
"""

import os
import sys
import argparse
import json
import math
from typing import Dict, Any, List, Optional, Tuple

# Import pcbnew safely via kicad_runtime (prevents Python 3.14 ABI segfault)
try:
    from .kicad_runtime import safe_import_pcbnew, find_kicad_python, run_pcbnew_python
except (ImportError, ValueError):
    try:
        from kicad_runtime import safe_import_pcbnew, find_kicad_python, run_pcbnew_python
    except ImportError:
        def safe_import_pcbnew(suppress_stderr: bool = True):
            return (None, False)
        def find_kicad_python() -> Optional[str]:
            return None
        def run_pcbnew_python(*args, **kwargs):
            raise RuntimeError("kicad_runtime unavailable")

pcbnew, PCBNEW_AVAILABLE = safe_import_pcbnew()

# Try importing DrcAuditor from catalyst.eda
try:
    from catalyst.eda.kicad_drc_auditor import DrcAuditor
except ImportError:
    try:
        from kicad_drc_auditor import DrcAuditor
    except ImportError:
        DrcAuditor = None


class KiCadInspector:
    """Headless inspector for KiCad board files (.kicad_pcb)."""

    def __init__(self, kicad_cli_path: str = "kicad-cli"):
        self.kicad_cli = kicad_cli_path

    def inspect(self, pcb_path: str, include_drc: bool = True) -> Dict[str, Any]:
        """
        Inspects KiCad PCB file and returns structured engineering data.

        :param pcb_path: Path to .kicad_pcb file.
        :param include_drc: Whether to execute headless DRC check via kicad-cli.
        :return: Structured dictionary with board bounds, footprints, pads, and DRC stats.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        pcb_abs_path = os.path.abspath(pcb_path)

        if PCBNEW_AVAILABLE:
            result = self._inspect_via_pcbnew(pcb_abs_path)
        else:
            delegated = self._inspect_via_kicad_py(pcb_abs_path)
            result = delegated if delegated is not None else self._inspect_fallback(pcb_abs_path)

        # DRC Audit
        if include_drc:
            result["drc"] = self._run_drc_audit(pcb_abs_path)
        else:
            result["drc"] = {
                "status": "skipped",
                "violation_count": None,
                "summary": "DRC check skipped by user flag."
            }

        return result

    def _inspect_via_pcbnew(self, pcb_path: str) -> Dict[str, Any]:
        """Inspects board geometry and footprints using KiCad pcbnew Python API."""
        board = pcbnew.LoadBoard(pcb_path)

        # 1. Board Bounding Box
        bbox = board.GetBoardEdgesBoundingBox()
        if bbox.GetWidth() == 0 or bbox.GetHeight() == 0:
            bbox = board.ComputeBoundingBox()

        min_x = round(bbox.GetX() / 1e6, 4)
        min_y = round(bbox.GetY() / 1e6, 4)
        width_mm = round(bbox.GetWidth() / 1e6, 4)
        height_mm = round(bbox.GetHeight() / 1e6, 4)
        max_x = round(min_x + width_mm, 4)
        max_y = round(min_y + height_mm, 4)

        board_bbox = {
            "origin_x_mm": min_x,
            "origin_y_mm": min_y,
            "min_x_mm": min_x,
            "min_y_mm": min_y,
            "max_x_mm": max_x,
            "max_y_mm": max_y,
            "width_mm": width_mm,
            "height_mm": height_mm,
        }

        # 2. Footprints & Pads Extraction
        footprints_data: List[Dict[str, Any]] = []
        unique_nets = set()
        total_pads = 0

        for fp in board.GetFootprints():
            ref = fp.GetReference()
            val = fp.GetValue()
            pos = fp.GetPosition()
            x_mm = round(pos.x / 1e6, 4)
            y_mm = round(pos.y / 1e6, 4)

            # Orientation
            rot = 0.0
            if hasattr(fp, "GetOrientationDegrees"):
                rot = round(fp.GetOrientationDegrees(), 2)
            elif hasattr(fp, "GetOrientation"):
                rot = round(fp.GetOrientation().AsDegrees(), 2)

            # Footprint bounding box (False, False excludes silk texts for tight envelope)
            fp_bb = fp.GetBoundingBox(False, False)
            fb_min_x = round(fp_bb.GetX() / 1e6, 4)
            fb_min_y = round(fp_bb.GetY() / 1e6, 4)
            fb_w = round(fp_bb.GetWidth() / 1e6, 4)
            fb_h = round(fp_bb.GetHeight() / 1e6, 4)

            # Layer name
            layer = "F.Cu"
            if hasattr(fp, "GetLayerName"):
                layer = fp.GetLayerName()

            # Pads
            pads_list: List[Dict[str, Any]] = []
            for pad in fp.Pads():
                total_pads += 1
                net_name = pad.GetNetname()
                if net_name:
                    unique_nets.add(net_name)

                p_pos = pad.GetPosition()
                p_sz = pad.GetSize() if hasattr(pad, "GetSize") else (0, 0)
                pad_w = round(p_sz[0] / 1e6, 4) if len(p_sz) > 0 else 0.0
                pad_h = round(p_sz[1] / 1e6, 4) if len(p_sz) > 1 else 0.0

                shape_str = pad.GetShapeStr() if hasattr(pad, "GetShapeStr") else str(pad.GetShape())

                pads_list.append({
                    "number": pad.GetNumber(),
                    "name": pad.GetName() if hasattr(pad, "GetName") else pad.GetNumber(),
                    "net": net_name,
                    "x": round(p_pos.x / 1e6, 4),
                    "y": round(p_pos.y / 1e6, 4),
                    "shape": shape_str,
                    "size_mm": [pad_w, pad_h],
                })

            footprints_data.append({
                "reference": ref,
                "value": val,
                "x": x_mm,
                "y": y_mm,
                "rotation": rot,
                "layer": layer,
                "bbox": {
                    "min_x": fb_min_x,
                    "max_x": round(fb_min_x + fb_w, 4),
                    "min_y": fb_min_y,
                    "max_y": round(fb_min_y + fb_h, 4),
                    "width": fb_w,
                    "height": fb_h,
                },
                "pad_count": len(pads_list),
                "pads": pads_list,
            })

        # Sort footprints naturally by reference
        footprints_data.sort(key=lambda item: _natural_sort_key(item["reference"]))

        return {
            "status": "success",
            "pcb_path": pcb_path,
            "board_bbox": board_bbox,
            "total_footprints": len(footprints_data),
            "total_pads": total_pads,
            "nets": sorted(list(unique_nets)),
            "footprints": footprints_data,
        }

    def _inspect_via_kicad_py(self, pcb_path: str) -> Optional[Dict[str, Any]]:
        """Delegates pcbnew inspection to the KiCad Python 3.12 runtime subprocess."""
        if os.environ.get("RAYLAB_NO_KICAD_PY_DELEGATE") == "1":
            return None
        if find_kicad_python() is None:
            return None
        try:
            proc = run_pcbnew_python(
                args=[os.path.abspath(__file__), pcb_path, "--no-drc", "--json"],
                timeout=60,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            data = json.loads(proc.stdout)
            if isinstance(data, dict) and data.get("status") == "success":
                return data
        except Exception:
            return None
        return None

    def _inspect_fallback(self, pcb_path: str) -> Dict[str, Any]:
        """Fallback S-expression parser for KiCad 6-10 when pcbnew is unavailable."""
        import re

        def _extract_balanced_blocks(text: str, prefixes: Tuple[str, ...]) -> List[str]:
            blocks: List[str] = []
            i = 0
            n = len(text)
            while i < n:
                ch = text[i]
                if ch == '"':
                    i += 1
                    while i < n:
                        if text[i] == "\\":
                            i += 2
                            continue
                        if text[i] == '"':
                            i += 1
                            break
                        i += 1
                    continue
                if ch == "(":
                    matched = False
                    for p in prefixes:
                        if text.startswith(p, i):
                            matched = True
                            break
                    if matched:
                        depth = 0
                        j = i
                        in_str = False
                        esc = False
                        while j < n:
                            cj = text[j]
                            if esc:
                                esc = False
                                j += 1
                                continue
                            if in_str:
                                if cj == "\\":
                                    esc = True
                                elif cj == '"':
                                    in_str = False
                            else:
                                if cj == '"':
                                    in_str = True
                                elif cj == "(":
                                    depth += 1
                                elif cj == ")":
                                    depth -= 1
                                    if depth == 0:
                                        blocks.append(text[i:j + 1])
                                        i = j + 1
                                        break
                            j += 1
                        else:
                            i += 1
                        continue
                i += 1
            return blocks

        def _top_level_children(block: str) -> List[str]:
            """Returns direct child S-expression strings at depth 1 inside `block`."""
            children: List[str] = []
            depth = 0
            in_str = False
            esc = False
            start = -1
            for idx, ch in enumerate(block):
                if esc:
                    esc = False
                    continue
                if in_str:
                    if ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == "(":
                    depth += 1
                    if depth == 2:
                        start = idx
                elif ch == ")":
                    if depth == 2 and start != -1:
                        children.append(block[start:idx + 1])
                        start = -1
                    depth -= 1
            return children

        with open(pcb_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        footprints: List[Dict[str, Any]] = []
        unique_nets = set()
        min_x, min_y = float("inf"), float("inf")
        max_x, max_y = float("-inf"), float("-inf")

        num_pair_re = re.compile(r'\((?:start|end|xy)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\)')
        layer_re = re.compile(r'\(layer\s+"?([^"\s)]+)"?\)')
        at_re = re.compile(r'\(at\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)(?:\s+(-?\d+(?:\.\d+)?))?\)')
        size_re = re.compile(r'\(size\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\)')
        prop_ref_re = re.compile(r'\(property\s+"Reference"\s+"([^"]*)"')
        prop_val_re = re.compile(r'\(property\s+"Value"\s+"([^"]*)"')
        fptext_ref_re = re.compile(r'\(fp_text\s+reference\s+(?:"([^"]*)"|([^\s)]+))')
        fptext_val_re = re.compile(r'\(fp_text\s+value\s+(?:"([^"]*)"|([^\s)]+))')
        pad_hdr_re = re.compile(r'^\(pad\s+(?:"([^"]*)"|([^\s)]+))\s+([^\s)]+)\s+([^\s)]+)')
        net_re = re.compile(r'\(net\s+(?:\d+\s+)?(?:"([^"]*)"|([^\s)]+))\)')

        # 1. Extract Edge.Cuts bounding box from top-level graphic blocks
        board_children = _top_level_children(content)
        for blk in board_children:
            if blk.startswith(("(gr_line", "(gr_rect", "(gr_poly")):
                lm = layer_re.search(blk)
                if lm and lm.group(1) == "Edge.Cuts":
                    for pm in num_pair_re.finditer(blk):
                        px, py = float(pm.group(1)), float(pm.group(2))
                        min_x, min_y = min(min_x, px), min(min_y, py)
                        max_x, max_y = max(max_x, px), max(max_y, py)
            elif blk.startswith(("(footprint ", "(module ")):
                fp_children = _top_level_children(blk)
                fp_x, fp_y, fp_rot = 0.0, 0.0, 0.0
                fp_layer = "F.Cu"
                ref = ""
                val = ""
                pads_list: List[Dict[str, Any]] = []

                for child in fp_children:
                    if child.startswith("(at "):
                        am = at_re.match(child)
                        if am:
                            fp_x = float(am.group(1))
                            fp_y = float(am.group(2))
                            fp_rot = float(am.group(3)) if am.group(3) is not None else 0.0
                    elif child.startswith("(layer "):
                        lm = layer_re.match(child)
                        if lm:
                            fp_layer = lm.group(1)
                    elif child.startswith('(property "Reference"'):
                        rm = prop_ref_re.match(child)
                        if rm:
                            ref = rm.group(1)
                    elif child.startswith('(property "Value"'):
                        vm = prop_val_re.match(child)
                        if vm:
                            val = vm.group(1)
                    elif child.startswith("(fp_text reference") and not ref:
                        rm = fptext_ref_re.match(child)
                        if rm:
                            ref = rm.group(1) if rm.group(1) is not None else (rm.group(2) or "")
                    elif child.startswith("(fp_text value") and not val:
                        vm = fptext_val_re.match(child)
                        if vm:
                            val = vm.group(1) if vm.group(1) is not None else (vm.group(2) or "")
                    elif child.startswith("(pad "):
                        hm = pad_hdr_re.match(child)
                        pad_num = (hm.group(1) if hm.group(1) is not None else hm.group(2)) if hm else ""
                        shape_str = hm.group(4) if hm else "unknown"
                        lx, ly = 0.0, 0.0
                        pad_w, pad_h = 0.0, 0.0
                        net_name = ""
                        for pchild in _top_level_children(child):
                            if pchild.startswith("(at "):
                                pam = at_re.match(pchild)
                                if pam:
                                    lx = float(pam.group(1))
                                    ly = float(pam.group(2))
                            elif pchild.startswith("(size "):
                                sm = size_re.match(pchild)
                                if sm:
                                    pad_w = float(sm.group(1))
                                    pad_h = float(sm.group(2))
                            elif pchild.startswith("(net "):
                                nm = net_re.match(pchild)
                                if nm:
                                    net_name = (nm.group(1) if nm.group(1) is not None else (nm.group(2) or "")).strip()
                        if net_name:
                            unique_nets.add(net_name)

                        rad = math.radians(fp_rot)
                        gx = fp_x + lx * math.cos(rad) + ly * math.sin(rad)
                        gy = fp_y - lx * math.sin(rad) + ly * math.cos(rad)

                        pads_list.append({
                            "number": pad_num,
                            "name": pad_num,
                            "net": net_name,
                            "x": round(gx, 4),
                            "y": round(gy, 4),
                            "shape": shape_str,
                            "size_mm": [round(pad_w, 4), round(pad_h, 4)],
                        })

                if pads_list:
                    xs = [p["x"] for p in pads_list]
                    ys = [p["y"] for p in pads_list]
                    fb_min_x = round(min(xs) - 1.0, 4)
                    fb_max_x = round(max(xs) + 1.0, 4)
                    fb_min_y = round(min(ys) - 1.0, 4)
                    fb_max_y = round(max(ys) + 1.0, 4)
                else:
                    fb_min_x = round(fp_x - 1.5, 4)
                    fb_max_x = round(fp_x + 1.5, 4)
                    fb_min_y = round(fp_y - 1.5, 4)
                    fb_max_y = round(fp_y + 1.5, 4)

                footprints.append({
                    "reference": ref,
                    "value": val,
                    "x": round(fp_x, 4),
                    "y": round(fp_y, 4),
                    "rotation": round(fp_rot, 2),
                    "layer": fp_layer,
                    "bbox": {
                        "min_x": fb_min_x,
                        "max_x": fb_max_x,
                        "min_y": fb_min_y,
                        "max_y": fb_max_y,
                        "width": round(fb_max_x - fb_min_x, 4),
                        "height": round(fb_max_y - fb_min_y, 4),
                    },
                    "pad_count": len(pads_list),
                    "pads": pads_list,
                })

        footprints.sort(key=lambda item: _natural_sort_key(item["reference"]))

        if math.isinf(min_x) or math.isinf(max_x) or max_x <= min_x:
            min_x, min_y, max_x, max_y = 0.0, 0.0, 100.0, 100.0

        board_bbox = {
            "origin_x_mm": round(min_x, 4),
            "origin_y_mm": round(min_y, 4),
            "min_x_mm": round(min_x, 4),
            "min_y_mm": round(min_y, 4),
            "max_x_mm": round(max_x, 4),
            "max_y_mm": round(max_y, 4),
            "width_mm": round(max_x - min_x, 4),
            "height_mm": round(max_y - min_y, 4),
        }

        return {
            "status": "success",
            "pcb_path": pcb_path,
            "board_bbox": board_bbox,
            "total_footprints": len(footprints),
            "total_pads": sum(fp["pad_count"] for fp in footprints),
            "nets": sorted(list(unique_nets)),
            "footprints": footprints,
        }

    def _run_drc_audit(self, pcb_path: str) -> Dict[str, Any]:
        """Runs DRC audit via DrcAuditor or direct kicad-cli."""
        if DrcAuditor is not None:
            try:
                auditor = DrcAuditor(kicad_cli_path=self.kicad_cli)
                drc_res = auditor.audit_pcb(pcb_path)
                return {
                    "status": drc_res.get("status", "unknown"),
                    "violation_count": drc_res.get("total_errors", 0) + drc_res.get("total_warnings", 0),
                    "total_errors": drc_res.get("total_errors", 0),
                    "total_warnings": drc_res.get("total_warnings", 0),
                    "unconnected_nets": drc_res.get("unconnected_nets", 0),
                    "clearance_violations": drc_res.get("clearance_violations", 0),
                    "summary": drc_res.get("summary", ""),
                    "critical_errors": drc_res.get("critical_errors", [])[:10],
                }
            except Exception as e:
                return {
                    "status": "error",
                    "violation_count": None,
                    "error": str(e),
                    "summary": f"DRC audit error: {e}"
                }

        return {
            "status": "unavailable",
            "violation_count": None,
            "summary": "DrcAuditor module not available."
        }


def _natural_sort_key(s: str):
    """Sort strings with numbers naturally (e.g. R1, R2, R10)."""
    import re
    return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', str(s))]


def inspect_pcb(pcb_path: str, include_drc: bool = True, kicad_cli_path: str = "kicad-cli") -> Dict[str, Any]:
    """
    Clean functional entry point to inspect a KiCad PCB.

    :param pcb_path: Path to the .kicad_pcb file.
    :param include_drc: Whether to run DRC check and return violation counts (default: True).
    :param kicad_cli_path: Path to kicad-cli binary.
    :return: Structured dictionary with board dimensions, footprints, pads, and DRC.
    """
    inspector = KiCadInspector(kicad_cli_path=kicad_cli_path)
    return inspector.inspect(pcb_path=pcb_path, include_drc=include_drc)


__all__ = ["KiCadInspector", "inspect_pcb"]


def main():
    parser = argparse.ArgumentParser(
        description="RayLab KiCad PCB Headless Analyzer & Metadata Inspector"
    )
    parser.add_argument("pcb_file", help="Path to KiCad board file (.kicad_pcb)")
    parser.add_argument("--no-drc", action="store_true", help="Skip running DRC check")
    parser.add_argument("--json", action="store_true", help="Output raw JSON")

    args = parser.parse_args()

    try:
        data = inspect_pcb(args.pcb_file, include_drc=not args.no_drc)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            bbox = data["board_bbox"]
            drc = data.get("drc", {})
            print(f"=== Board Inspection: {os.path.basename(data['pcb_path'])} ===")
            print(f"Board Dimensions : {bbox['width_mm']} x {bbox['height_mm']} mm")
            print(f"Origin (Top-Left): ({bbox['origin_x_mm']}, {bbox['origin_y_mm']}) mm")
            print(f"Footprints Count : {data['total_footprints']}")
            print(f"Pads Count       : {data['total_pads']}")
            print(f"Unique Nets Count: {len(data['nets'])}")
            print(f"DRC Status       : {drc.get('status', 'N/A')} (Violations: {drc.get('violation_count', 'N/A')})")
            if drc.get("summary"):
                print(f"DRC Summary      : {drc['summary']}")
            print(f"\nFootprints Sample (First 5):")
            for fp in data["footprints"][:5]:
                print(f"  - {fp['reference']} ({fp['value']}): pos=({fp['x']}, {fp['y']}), rot={fp['rotation']}°, pads={fp['pad_count']}")
    except Exception as e:
        sys.stderr.write(f"[ERROR] {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
