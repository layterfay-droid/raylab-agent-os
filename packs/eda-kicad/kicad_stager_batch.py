#!/usr/bin/env python3
"""
kicad_stager_batch.py - High-Performance Batch Component Stager & Collision Checker for KiCad.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Accepts structured placement instructions (JSON array or dictionary) and optional board outline,
applies translations & rotations via pcbnew Python API with grid snapping, and performs
instant pairwise bounding box clearance checks and boundary enforcement.
"""

import os
import sys
import argparse
import json
import math
import tempfile
from typing import Dict, Any, List, Optional, Tuple, Union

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


class KiCadBatchStager:
    """Batch component mover, Edge.Cuts transformer, and collision auditor."""

    def __init__(self):
        if not PCBNEW_AVAILABLE and find_kicad_python() is None:
            raise RuntimeError(
                "pcbnew Python module is unavailable and no KiCad Python 3.12 runtime was found. "
                "Expected $HOME/.gemini/scripts/catalyst/eda/bin/kicad-py (compile from bin/kicad_py_launcher.c)."
            )

    def stage_batch(
        self,
        pcb_path: str,
        placements: Union[List[Dict[str, Any]], Dict[str, Any]],
        edge_cuts: Optional[Dict[str, Any]] = None,
        snap_grid: float = 1.0,
        output_path: Optional[str] = None,
        min_clearance_mm: float = 1.0
    ) -> Dict[str, Any]:
        """
        Applies batch component placements and Edge.Cuts definitions to KiCad PCB.

        :param pcb_path: Path to target .kicad_pcb file.
        :param placements: List of {reference, x, y, rotation} or Dict mapping ref to [x, y, rot].
        :param edge_cuts: Optional board boundary definition {x, y, width, height}.
        :param snap_grid: Grid snapping step in mm (e.g. 1.0, 2.54, 0.5, 0 to disable).
        :param output_path: Optional destination file path. If None, overwrites pcb_path.
        :param min_clearance_mm: Threshold for reporting near-miss clearances between footprints.
        :return: Execution summary dictionary with collision audit.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        if not PCBNEW_AVAILABLE:
            return self._delegate_stage_batch(
                pcb_path=pcb_path,
                placements=placements,
                edge_cuts=edge_cuts,
                snap_grid=snap_grid,
                output_path=output_path,
                min_clearance_mm=min_clearance_mm,
            )

        board = pcbnew.LoadBoard(os.path.abspath(pcb_path))

        if isinstance(placements, dict) and "placements" in placements:
            if edge_cuts is None and "edge_cuts" in placements:
                edge_cuts = placements["edge_cuts"]
            placements = placements["placements"]

        # Step 1: Update Edge.Cuts boundary if provided
        edge_cuts_applied = False
        if edge_cuts:
            self._update_edge_cuts(board, edge_cuts)
            edge_cuts_applied = True

        # Step 2: Normalize and apply placements
        normalized_placements = self._normalize_placements(placements)
        updated_components: List[Dict[str, Any]] = []
        not_found_components: List[str] = []

        for item in normalized_placements:
            ref = item["reference"]
            raw_x = float(item["x"])
            raw_y = float(item["y"])
            rot = item.get("rotation")

            # Apply grid snapping
            if snap_grid and snap_grid > 0:
                snapped_x = round(round(raw_x / snap_grid) * snap_grid, 4)
                snapped_y = round(round(raw_y / snap_grid) * snap_grid, 4)
            else:
                snapped_x = round(raw_x, 4)
                snapped_y = round(raw_y, 4)

            fp = board.FindFootprintByReference(ref)
            if not fp:
                not_found_components.append(ref)
                continue

            # Set position
            fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(snapped_x), pcbnew.FromMM(snapped_y)))

            # Set orientation if provided
            if rot is not None:
                deg = float(rot) % 360.0
                if hasattr(fp, "SetOrientationDegrees"):
                    fp.SetOrientationDegrees(deg)
                elif hasattr(fp, "SetOrientation"):
                    fp.SetOrientation(pcbnew.EDA_ANGLE(deg, pcbnew.DEGREES_T))

            # Set reference text position if specified
            text_pos = item.get("text_pos") or item.get("text_position")
            text_offset = item.get("text_offset")
            if text_pos and len(text_pos) >= 2:
                fp.Reference().SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(float(text_pos[0])), pcbnew.FromMM(float(text_pos[1]))))
            elif text_offset and len(text_offset) >= 2:
                fp.Reference().SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(snapped_x + float(text_offset[0])), pcbnew.FromMM(snapped_y + float(text_offset[1]))))

            updated_components.append({
                "reference": ref,
                "x": snapped_x,
                "y": snapped_y,
                "rotation": rot,
                "status": "staged"
            })

        # Step 3: Save board
        dest_path = os.path.abspath(output_path if output_path else pcb_path)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        board.Save(dest_path)

        # Step 4: Perform pairwise clearance collision & boundary checks
        audit_results = self._audit_clearances(board, min_clearance_mm=min_clearance_mm)

        return {
            "status": "success",
            "pcb_path": dest_path,
            "total_footprints_on_board": audit_results["total_footprints"],
            "placed_count": len(updated_components),
            "not_found_count": len(not_found_components),
            "collision_count": len(audit_results["collisions"]),
            "collisions": audit_results["collisions"],
            "near_miss_count": len(audit_results["near_misses"]),
            "near_misses": audit_results["near_misses"][:20],
            "boundary_violation_count": len(audit_results["boundary_violations"]),
            "boundary_violations": audit_results["boundary_violations"],
            "updated_components": updated_components,
            "not_found_components": not_found_components,
            "edge_cuts_updated": edge_cuts_applied,
            "snap_grid_mm": snap_grid
        }

    def _delegate_stage_batch(
        self,
        pcb_path: str,
        placements: Any,
        edge_cuts: Optional[Dict[str, Any]],
        snap_grid: float,
        output_path: Optional[str],
        min_clearance_mm: float,
    ) -> Dict[str, Any]:
        """Delegates batch staging to the KiCad Python 3.12 runtime subprocess."""
        pl_obj = json.loads(placements) if isinstance(placements, str) else placements
        with tempfile.TemporaryDirectory(prefix="kicad_batch_stage_") as td:
            pl_path = os.path.join(td, "placements.json")
            with open(pl_path, "w", encoding="utf-8") as f:
                json.dump(pl_obj, f)

            cli_args = [
                os.path.abspath(__file__),
                os.path.abspath(pcb_path),
                "--placements", pl_path,
                "--grid", str(snap_grid),
                "--min-clearance", str(min_clearance_mm),
                "--json",
            ]
            if edge_cuts is not None:
                ec_path = os.path.join(td, "edge_cuts.json")
                with open(ec_path, "w", encoding="utf-8") as f:
                    json.dump(edge_cuts, f)
                cli_args.extend(["--edge-cuts", ec_path])
            if output_path:
                cli_args.extend(["-o", os.path.abspath(output_path)])

            proc = run_pcbnew_python(args=cli_args, timeout=120)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(f"kicad-py batch stage failed (exit {proc.returncode}): {detail}")
            return json.loads(proc.stdout)

    def _normalize_placements(self, placements: Any) -> List[Dict[str, Any]]:
        """Normalizes multiple input placement formats into standard list of dicts."""
        norm: List[Dict[str, Any]] = []

        if isinstance(placements, str):
            placements = json.loads(placements)

        if isinstance(placements, list):
            for item in placements:
                if isinstance(item, dict):
                    ref = item.get("reference") or item.get("ref")
                    if ref:
                        entry = {
                            "reference": str(ref),
                            "x": item.get("x", 0.0),
                            "y": item.get("y", 0.0),
                            "rotation": item.get("rotation", item.get("rot"))
                        }
                        if "text_offset" in item:
                            entry["text_offset"] = item["text_offset"]
                        if "text_pos" in item:
                            entry["text_pos"] = item["text_pos"]
                        norm.append(entry)
        elif isinstance(placements, dict):
            for ref, val in placements.items():
                if isinstance(val, dict):
                    entry = {
                        "reference": str(ref),
                        "x": val.get("x", 0.0),
                        "y": val.get("y", 0.0),
                        "rotation": val.get("rotation", val.get("rot"))
                    }
                    if "text_offset" in val:
                        entry["text_offset"] = val["text_offset"]
                    if "text_pos" in val:
                        entry["text_pos"] = val["text_pos"]
                    norm.append(entry)
                elif isinstance(val, (list, tuple)):
                    x = val[0]
                    y = val[1]
                    rot = val[2] if len(val) > 2 else None
                    entry = {
                        "reference": str(ref),
                        "x": x,
                        "y": y,
                        "rotation": rot
                    }
                    if len(val) > 3 and isinstance(val[3], (list, tuple)):
                        entry["text_offset"] = val[3]
                    norm.append(entry)

        return norm

    def _update_edge_cuts(self, board: Any, edge_cuts: Dict[str, Any]):
        """Replaces board Edge.Cuts drawings with specified rectangle envelope."""
        # Determine origin and dimensions
        if "width" in edge_cuts and "height" in edge_cuts:
            w = float(edge_cuts["width"])
            h = float(edge_cuts["height"])
            x0 = float(edge_cuts.get("x", edge_cuts.get("origin_x", edge_cuts.get("min_x", 0.0))))
            y0 = float(edge_cuts.get("y", edge_cuts.get("origin_y", edge_cuts.get("min_y", 0.0))))
        elif "min_x" in edge_cuts and "max_x" in edge_cuts:
            x0 = float(edge_cuts["min_x"])
            y0 = float(edge_cuts["min_y"])
            w = float(edge_cuts["max_x"]) - x0
            h = float(edge_cuts["max_y"]) - y0
        else:
            raise ValueError(f"Invalid edge_cuts specification: {edge_cuts}")

        x1 = x0 + w
        y1 = y0 + h

        # Remove existing Edge.Cuts drawings
        drawings = [d for d in board.GetDrawings() if d.GetLayerName() == "Edge.Cuts"]
        for d in drawings:
            board.Remove(d)

        # Create 4 bounding lines
        corners = [
            (pcbnew.VECTOR2I(pcbnew.FromMM(x0), pcbnew.FromMM(y0)), pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y0))),
            (pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y0)), pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1))),
            (pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)), pcbnew.VECTOR2I(pcbnew.FromMM(x0), pcbnew.FromMM(y1))),
            (pcbnew.VECTOR2I(pcbnew.FromMM(x0), pcbnew.FromMM(y1)), pcbnew.VECTOR2I(pcbnew.FromMM(x0), pcbnew.FromMM(y0))),
        ]

        for p_start, p_end in corners:
            seg = pcbnew.PCB_SHAPE(board)
            seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
            seg.SetLayer(pcbnew.Edge_Cuts)
            seg.SetStart(p_start)
            seg.SetEnd(p_end)
            seg.SetWidth(pcbnew.FromMM(0.15))
            board.Add(seg)

    def _audit_clearances(self, board: Any, min_clearance_mm: float = 1.0) -> Dict[str, Any]:
        """Calculates pairwise footprint clearances and board boundary checks."""
        fps = list(board.GetFootprints())
        fps_bb = []
        for fp in fps:
            # False, False excludes silkscreen text for true component body bounding box
            bb = fp.GetBoundingBox(False, False)
            fps_bb.append((fp.GetReference(), fp, bb))

        collisions: List[Dict[str, Any]] = []
        near_misses: List[Dict[str, Any]] = []

        # Pairwise footprint clearance
        for i in range(len(fps_bb)):
            for j in range(i + 1, len(fps_bb)):
                r1, fp1, b1 = fps_bb[i]
                r2, fp2, b2 = fps_bb[j]

                dx = max(0, max(b1.GetX() - b2.GetRight(), b2.GetX() - b1.GetRight()))
                dy = max(0, max(b1.GetY() - b2.GetBottom(), b2.GetY() - b1.GetBottom()))

                if dx == 0 and dy == 0:
                    collisions.append({
                        "ref1": r1,
                        "ref2": r2,
                        "type": "overlap"
                    })
                else:
                    dist_mm = math.sqrt(dx * dx + dy * dy) / 1e6
                    if dist_mm < min_clearance_mm:
                        near_misses.append({
                            "ref1": r1,
                            "ref2": r2,
                            "clearance_mm": round(dist_mm, 3)
                        })

        near_misses.sort(key=lambda x: x["clearance_mm"])

        # Boundary checks
        boundary_violations: List[Dict[str, Any]] = []
        board_bbox = board.GetBoardEdgesBoundingBox()
        if board_bbox.GetWidth() == 0 or board_bbox.GetHeight() == 0:
            board_bbox = board.ComputeBoundingBox()

        if board_bbox.GetWidth() > 0 and board_bbox.GetHeight() > 0:
            bx0 = board_bbox.GetX() / 1e6
            by0 = board_bbox.GetY() / 1e6
            bx1 = (board_bbox.GetX() + board_bbox.GetWidth()) / 1e6
            by1 = (board_bbox.GetY() + board_bbox.GetHeight()) / 1e6

            for ref, fp, bb in fps_bb:
                fx0 = bb.GetX() / 1e6
                fy0 = bb.GetY() / 1e6
                fx1 = (bb.GetX() + bb.GetWidth()) / 1e6
                fy1 = (bb.GetY() + bb.GetHeight()) / 1e6

                margin_left = fx0 - bx0
                margin_top = fy0 - by0
                margin_right = bx1 - fx1
                margin_bottom = by1 - fy1
                min_edge = min(margin_left, margin_top, margin_right, margin_bottom)

                if min_edge < 0:
                    boundary_violations.append({
                        "reference": ref,
                        "type": "out_of_bounds",
                        "margin_mm": round(min_edge, 3)
                    })
                elif min_edge < 0.5:
                    boundary_violations.append({
                        "reference": ref,
                        "type": "near_edge",
                        "margin_mm": round(min_edge, 3)
                    })

        return {
            "total_footprints": len(fps),
            "collisions": collisions,
            "near_misses": near_misses,
            "boundary_violations": boundary_violations
        }


def batch_stage_pcb(
    pcb_path: str,
    placements: Union[List[Dict[str, Any]], Dict[str, Any]],
    edge_cuts: Optional[Dict[str, Any]] = None,
    snap_grid: float = 1.0,
    output_path: Optional[str] = None,
    min_clearance_mm: float = 1.0
) -> Dict[str, Any]:
    """
    Clean functional entry point to batch stage footprints and update outline on KiCad PCB.

    :param pcb_path: Path to target KiCad board file.
    :param placements: List of placements [{reference, x, y, rotation}] or dict.
    :param edge_cuts: Optional outline rectangle {x, y, width, height}.
    :param snap_grid: Snap grid increment in mm (default: 1.0mm).
    :param output_path: Destination path (default: in-place overwrite).
    :param min_clearance_mm: Near-miss clearance threshold in mm (default: 1.0mm).
    :return: Audit report dictionary.
    """
    stager = KiCadBatchStager()
    return stager.stage_batch(
        pcb_path=pcb_path,
        placements=placements,
        edge_cuts=edge_cuts,
        snap_grid=snap_grid,
        output_path=output_path,
        min_clearance_mm=min_clearance_mm
    )


__all__ = ["KiCadBatchStager", "batch_stage_pcb"]


def main():
    parser = argparse.ArgumentParser(
        description="RayLab KiCad PCB Batch Component Stager & Collision Auditor"
    )
    parser.add_argument("pcb_file", help="Path to KiCad board file (.kicad_pcb)")
    parser.add_argument("--placements", required=True, help="JSON string or path to JSON file with placements")
    parser.add_argument("--edge-cuts", help="JSON string or file with edge_cuts rectangle {x, y, width, height}")
    parser.add_argument("--grid", type=float, default=1.0, help="Grid snapping in mm (default: 1.0)")
    parser.add_argument("-o", "--output", help="Output board file (default: in-place overwrite)")
    parser.add_argument("--min-clearance", type=float, default=1.0, help="Near-miss clearance reporting threshold in mm")
    parser.add_argument("--json", action="store_true", help="Output raw JSON result")

    args = parser.parse_args()

    # Load placements
    placements_data = None
    if os.path.exists(args.placements):
        with open(args.placements, "r", encoding="utf-8") as f:
            placements_data = json.load(f)
    else:
        placements_data = json.loads(args.placements)

    # Load edge_cuts
    edge_cuts_data = None
    if args.edge_cuts:
        if os.path.exists(args.edge_cuts):
            with open(args.edge_cuts, "r", encoding="utf-8") as f:
                edge_cuts_data = json.load(f)
        else:
            edge_cuts_data = json.loads(args.edge_cuts)

    try:
        res = batch_stage_pcb(
            pcb_path=args.pcb_file,
            placements=placements_data,
            edge_cuts=edge_cuts_data,
            snap_grid=args.grid,
            output_path=args.output,
            min_clearance_mm=args.min_clearance
        )

        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"=== PCB Batch Staging Summary ===")
            print(f"Target PCB      : {res['pcb_path']}")
            print(f"Placed Count    : {res['placed_count']}")
            print(f"Not Found Count : {res['not_found_count']}")
            print(f"Collisions      : {res['collision_count']}")
            print(f"Near-Misses     : {res['near_miss_count']}")
            print(f"Edge Violations : {res['boundary_violation_count']}")
            if res['collisions']:
                print("\nCollisions Detected:")
                for c in res['collisions']:
                    print(f"  ❌ {c['ref1']} <-> {c['ref2']} ({c['type']})")
            if res['near_misses']:
                print("\nClosest Clearances (< min_clearance):")
                for nm in res['near_misses'][:5]:
                    print(f"  ⚠️ {nm['ref1']} <-> {nm['ref2']}: {nm['clearance_mm']} mm")
    except Exception as e:
        sys.stderr.write(f"[ERROR] {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
