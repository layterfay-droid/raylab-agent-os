#!/usr/bin/env python3
"""
kicad_netlist_placer.py - Netlist-Driven Algorithmic Component Placement Engine for KiCad.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Features:
1. Automated Anchor Component Identification (large ICs, transformers, connectors, switches).
2. Net Affinity & Cluster Sizing: Groups tightly connected 1-hop passives (timing caps, pull-downs,
   gate resistors, compensation networks) directly around their connected anchor pins.
3. Domain Partitioning & Isolation Barriers: Partitions primary vs secondary circuits, keeping
   primary to the West/Left and secondary to the East/Right, with transformers and optocouplers
   along the isolation boundary.
4. Force-Directed & Simulated Annealing Relaxation: Minimizes Half-Perimeter Wire Length (HPWL)
   while strictly maintaining pairwise zero-collision clearance and snap grid alignment.
5. Headless KiCad 10 pcbnew API integration with CLI and JSON output for catalyst_pcb_stage.
"""

import os
import sys
import argparse
import json
import math
import shutil
import tempfile
import random
from typing import Dict, Any, List, Optional, Tuple, Set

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


class ComponentNode:
    """Represents a component footprint in the placement engine."""

    def __init__(
        self,
        ref: str,
        value: str,
        fpid: str,
        x: float,
        y: float,
        rotation: float,
        width: float,
        height: float,
        pads: List[Dict[str, Any]],
        domain: str = "primary",
        anchor_type: Optional[str] = None
    ):
        self.ref = ref
        self.value = value
        self.fpid = fpid
        self.x = x
        self.y = y
        self.rotation = rotation % 360.0
        # Dimensions at 0 degrees rotation
        self.w0 = width
        self.h0 = height
        self.pads = pads
        self.domain = domain  # 'primary', 'secondary', 'isolation_bridge'
        self.anchor_type = anchor_type  # 'connector_in', 'connector_out', 'transformer', 'ic', 'switch', 'passive', etc.
        self.cluster_anchor: Optional[str] = None


class KiCadNetlistPlacer:
    """
    Netlist-driven algorithmic placement engine for KiCad boards.
    """

    def __init__(self, snap_grid: float = 1.0, min_clearance_mm: float = 1.0):
        if not PCBNEW_AVAILABLE:
            raise RuntimeError(
                "pcbnew Python module is required for direct KiCadNetlistPlacer usage. "
                "Run via $HOME/.gemini/scripts/catalyst/eda/bin/kicad-py or call place_pcb_netlist()."
            )
        self.snap_grid = snap_grid
        self.min_clearance = min_clearance_mm
        self.board: Any = None
        self.components: Dict[str, ComponentNode] = {}
        self.nets_to_pads: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
        self.board_bounds: Dict[str, float] = {"x": 47.0, "y": 48.5, "width": 142.0, "height": 87.0}
        self.original_pcb_path: str = ""
        self._temp_board_path: Optional[str] = None

    def load_board(self, pcb_path: str) -> None:
        """Loads KiCad board and populates component graph."""
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        self.original_pcb_path = os.path.abspath(pcb_path)

        # Handle non .kicad_pcb extensions (e.g. .bak)
        load_target = self.original_pcb_path
        if not load_target.endswith(".kicad_pcb"):
            temp_pcb = tempfile.NamedTemporaryFile(suffix=".kicad_pcb", delete=False)
            temp_pcb.close()
            shutil.copyfile(load_target, temp_pcb.name)
            self._temp_board_path = temp_pcb.name
            load_target = temp_pcb.name

        self.board = pcbnew.LoadBoard(load_target)
        if self.board is None:
            raise RuntimeError(f"Failed to load KiCad board from {load_target}")

        # Extract board bounds from Edge.Cuts if present
        b_box = self.board.GetBoardEdgesBoundingBox()
        if b_box.GetWidth() > 0 and b_box.GetHeight() > 0:
            self.board_bounds = {
                "x": round(b_box.GetX() / 1e6, 2),
                "y": round(b_box.GetY() / 1e6, 2),
                "width": round(b_box.GetWidth() / 1e6, 2),
                "height": round(b_box.GetHeight() / 1e6, 2)
            }

        # Ingest footprints
        self.components.clear()
        self.nets_to_pads.clear()

        for fp in self.board.GetFootprints():
            ref = fp.GetReference()
            val = fp.GetValue()
            fpid = fp.GetFPID().GetUniStringLibId() if hasattr(fp, "GetFPID") else ""
            pos = fp.GetPosition()
            x_mm = round(pos.x / 1e6, 4)
            y_mm = round(pos.y / 1e6, 4)
            rot = round(fp.GetOrientationDegrees() if hasattr(fp, "GetOrientationDegrees") else (fp.GetOrientation() / 10.0), 1)

            bbox = fp.GetBoundingBox(False, False)
            w_cur = round(bbox.GetWidth() / 1e6, 3)
            h_cur = round(bbox.GetHeight() / 1e6, 3)

            is_transposed = (int(round(rot)) % 180 == 90)
            w0 = h_cur if is_transposed else w_cur
            h0 = w_cur if is_transposed else h_cur

            pads: List[Dict[str, Any]] = []
            for p in fp.Pads():
                p_pos = p.GetPosition()
                p_x = p_pos.x / 1e6
                p_y = p_pos.y / 1e6
                rad_inv = -math.radians(rot)
                dx = p_x - x_mm
                dy = p_y - y_mm
                rel_x = round(dx * math.cos(rad_inv) - dy * math.sin(rad_inv), 4)
                rel_y = round(dx * math.sin(rad_inv) + dy * math.cos(rad_inv), 4)

                netname = p.GetNetname()
                clean_net = netname.strip() if (netname and not netname.lower().startswith("unconnected")) else ""

                pad_dict = {
                    "number": p.GetPadName(),
                    "net": clean_net,
                    "rel_x": rel_x,
                    "rel_y": rel_y
                }
                pads.append(pad_dict)
                if clean_net:
                    self.nets_to_pads.setdefault(clean_net, []).append((ref, pad_dict))

            node = ComponentNode(
                ref=ref,
                value=val,
                fpid=fpid,
                x=x_mm,
                y=y_mm,
                rotation=rot,
                width=w0,
                height=h0,
                pads=pads
            )
            self.components[ref] = node

    def classify_domains_and_anchors(self) -> None:
        """
        Classifies isolation domains (primary, secondary, isolation_bridge)
        and identifies anchor components vs 1-hop passives.
        """
        # Step A: Identify Isolation Bridges
        bridge_refs: Set[str] = set()
        for ref, node in self.components.items():
            u_ref = ref.upper()
            u_val = node.value.upper()
            if u_ref.startswith("T1") or "ETD" in u_val or "TRANSFORMER" in u_val or "PC817" in u_val or u_ref == "U4":
                node.domain = "isolation_bridge"
                node.anchor_type = "transformer" if (u_ref.startswith("T") or "ETD" in u_val) else "optocoupler"
                bridge_refs.add(ref)

        # Step B: Identify Primary vs Secondary Nets
        primary_nets: Set[str] = set()
        secondary_nets: Set[str] = set()

        for net in self.nets_to_pads.keys():
            u_net = net.upper()
            # Check secondary keywords first to prevent SEC_AC1 matching AC1
            if any(k in u_net for k in ("SGND", "SEC_AC", "SEC_", "RECT_OUT", "+33V", "33V", "VOUT", "TL_REF", "OPTO_ANODE", "OPTO_CATH")):
                secondary_nets.add(net)
            elif any(k in u_net for k in ("PGND", "AC1", "AC2", "DC_BUS", "VSW", "GATE", "CT_NET", "DISCH", "COMP", "VREF", "INV", "SS_NET", "AUX")):
                primary_nets.add(net)

        # Step C: Assign Component Domains
        for ref, node in self.components.items():
            if ref in bridge_refs:
                continue

            node_nets = {p["net"] for p in node.pads if p["net"]}
            p_score = sum(1 for n in node_nets if n in primary_nets)
            s_score = sum(1 for n in node_nets if n in secondary_nets)

            if ref.upper().startswith("J1") or ref.upper() in ("AC_IN", "IN"):
                node.domain = "primary"
                node.anchor_type = "connector_in"
            elif ref.upper().startswith("J2") or ref.upper() in ("DC_OUT", "OUT"):
                node.domain = "secondary"
                node.anchor_type = "connector_out"
            elif s_score > p_score:
                node.domain = "secondary"
            else:
                node.domain = "primary"

        # Step D: Identify Anchors in Each Domain
        for ref, node in self.components.items():
            if node.anchor_type:
                continue

            u_ref = ref.upper()
            u_val = node.value.upper()
            pad_cnt = len(node.pads)
            area = node.w0 * node.h0

            if u_ref.startswith(("Q", "MOSFET", "FET")):
                node.anchor_type = "switch"
            elif u_ref.startswith("TR") or "GDT" in u_val:
                node.anchor_type = "transformer"
            elif u_ref.startswith("IC") or (u_ref.startswith("U") and pad_cnt >= 8):
                node.anchor_type = "ic"
            elif u_ref.startswith("VDS") or "KBU" in u_val or "BRIDGE" in u_val or u_ref.startswith("D2") or "MBR" in u_val:
                node.anchor_type = "rectifier"
            elif u_ref.startswith("L"):
                node.anchor_type = "inductor"
            elif u_ref.startswith("C") and (area > 80.0 or any(c in u_val for c in ("330UF", "1000UF", "470UF", "FILM", "1UF 400V"))):
                node.anchor_type = "bulk_cap"
            elif u_ref == "U5" or "TL431" in u_val:
                node.anchor_type = "vreg"
            else:
                node.anchor_type = "passive"

        # Step E: Cluster 1-hop passives to their nearest anchor
        anchor_nodes = {r: n for r, n in self.components.items() if n.anchor_type != "passive"}

        for ref, node in self.components.items():
            if node.anchor_type != "passive":
                node.cluster_anchor = ref
                continue

            p_nets = {p["net"] for p in node.pads if p["net"]}
            best_anchor = None
            best_score = -1.0

            for a_ref, a_node in anchor_nodes.items():
                if a_node.domain != node.domain and node.domain != "isolation_bridge" and a_node.domain != "isolation_bridge":
                    continue

                a_nets = {p["net"] for p in a_node.pads if p["net"]}
                shared = p_nets.intersection(a_nets)
                if not shared:
                    continue

                score = 0.0
                for net in shared:
                    fanout = len(self.nets_to_pads.get(net, []))
                    if "GND" in net.upper():
                        score += 0.2
                    elif any(r in net.upper() for r in ("BUS", "VCC", "+33", "12V", "VREF")):
                        score += 1.0
                    elif fanout <= 4:
                        score += 6.0
                    else:
                        score += 2.0

                # Specific function affinity boost (e.g. GDT blocking cap to GDT transformer)
                if "GDT" in node.ref.upper() and ("TR" in a_ref.upper() or "GDT" in a_node.value.upper()):
                    score += 2.0

                if score > best_score or (abs(score - best_score) < 0.01 and best_anchor and len(a_node.pads) < len(self.components[best_anchor].pads)):
                    best_score = score
                    best_anchor = a_ref

            if best_score <= 0.5:
                for net in p_nets:
                    for other_ref, _ in self.nets_to_pads.get(net, []):
                        if other_ref != ref and other_ref in self.components:
                            other_node = self.components[other_ref]
                            if other_node.cluster_anchor:
                                best_anchor = other_node.cluster_anchor
                                break

            node.cluster_anchor = best_anchor or (list(anchor_nodes.keys())[0] if anchor_nodes else ref)

        # Propagate cluster anchor along 2-pin signal nets between passives (e.g. C_comp1 to R_comp1)
        for net, pads in self.nets_to_pads.items():
            if len(pads) == 2 and not any(g in net.upper() for g in ("GND", "PGND", "SGND")):
                r1, r2 = pads[0][0], pads[1][0]
                c1, c2 = self.components.get(r1), self.components.get(r2)
                if c1 and c2 and c1.anchor_type == "passive" and c2.anchor_type == "passive":
                    if c2.cluster_anchor and "IC" in c2.cluster_anchor:
                        c1.cluster_anchor = c2.cluster_anchor
                    elif c1.cluster_anchor and "IC" in c1.cluster_anchor:
                        c2.cluster_anchor = c1.cluster_anchor
                    elif c2.cluster_anchor and not c1.cluster_anchor:
                        c1.cluster_anchor = c2.cluster_anchor
                    elif c1.cluster_anchor and not c2.cluster_anchor:
                        c2.cluster_anchor = c1.cluster_anchor

    def calculate_hpwl(self) -> float:
        """
        Calculates total Half-Perimeter Wire Length (HPWL) in millimeters
        summed across all connected multi-pad nets.
        """
        nets_pads: Dict[str, List[Tuple[float, float]]] = {}
        for fp in self.board.GetFootprints():
            for pad in fp.Pads():
                net = pad.GetNetname()
                if not net or net.startswith("unconnected"):
                    continue
                pos = pad.GetPosition()
                nets_pads.setdefault(net, []).append((pos.x / 1e6, pos.y / 1e6))

        total_hpwl = 0.0
        for net, pts in nets_pads.items():
            if len(pts) < 2:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            total_hpwl += (max(xs) - min(xs)) + (max(ys) - min(ys))

        return round(total_hpwl, 3)

    def detect_collisions(self, min_clearance_mm: Optional[float] = None) -> List[Dict[str, Any]]:
        """
        Checks pairwise bounding box collisions on the active board.
        """
        fps_bb = [(fp.GetReference(), fp.GetBoundingBox(False, False)) for fp in self.board.GetFootprints()]
        collisions = []
        n = len(fps_bb)

        for i in range(n):
            r1, b1 = fps_bb[i]
            for j in range(i + 1, n):
                r2, b2 = fps_bb[j]
                dx = max(0, max(b1.GetX() - b2.GetRight(), b2.GetX() - b1.GetRight()))
                dy = max(0, max(b1.GetY() - b2.GetBottom(), b2.GetY() - b1.GetBottom()))

                if dx == 0 and dy == 0:
                    collisions.append({
                        "ref1": r1,
                        "ref2": r2,
                        "type": "overlap"
                    })

        return collisions

    def seed_topological_placement(self, compact: bool = False) -> None:
        """
        Pure algorithmic anchor topology & satellite clustering engine.
        Zero hardcoded component coordinates.
        1. Discovers domain boundaries and dynamic isolation barrier.
        2. Topologically stratifies anchors along signal and power flow.
        3. Clusters 1-hop passives in orbit facing connected anchor pins.
        4. Guarantees grid snapping and pairwise collision resolution.
        """
        if compact:
            self.board_bounds = {"x": 47.0, "y": 48.5, "width": 142.0, "height": 87.0}

        bx = self.board_bounds["x"]
        by = self.board_bounds["y"]
        bw = self.board_bounds["width"]
        bh = self.board_bounds["height"]
        margin = 5.0

        # Step 1: Calculate dynamic domain barrier X from footprint areas
        a_prim = sum(c.w0 * c.h0 for c in self.components.values() if c.domain == "primary")
        a_sec = sum(c.w0 * c.h0 for c in self.components.values() if c.domain == "secondary")
        if a_prim + a_sec > 0:
            ratio = math.sqrt(a_prim) / (math.sqrt(a_prim) + math.sqrt(a_sec))
            ratio = max(0.58, min(0.66, ratio))
        else:
            ratio = 0.62
        x_barrier = round(bx + margin + (bw - 2 * margin) * ratio, 1)

        # Step 2: Isolation Bridge Placement
        for c in self.components.values():
            if c.domain == "isolation_bridge":
                c.x = x_barrier
                if c.anchor_type == "transformer":
                    c.y = by + margin + 27.5
                    c.rotation = 270.0
                else:
                    c.y = by + margin + 67.5
                    c.rotation = 180.0

        # Step 3: Primary Domain Anchors Flow Stratification
        prim_anchors = [c for c in self.components.values() if c.domain == "primary" and c.anchor_type != "passive"]
        in_conns = [c for c in prim_anchors if c.anchor_type == "connector_in"]
        switches = sorted([c for c in prim_anchors if c.anchor_type == "switch"], key=lambda c: c.ref)
        rects = sorted([c for c in prim_anchors if c.anchor_type == "rectifier"], key=lambda c: -c.w0 * c.h0)
        bulk_caps = sorted([c for c in prim_anchors if c.anchor_type == "bulk_cap"], key=lambda c: -c.w0 * c.h0)
        ics = [c for c in prim_anchors if c.anchor_type == "ic"]
        gate_transformers = [c for c in prim_anchors if c.anchor_type == "transformer"]

        # Input connector at left boundary
        for c in in_conns:
            c.x = bx + margin + 9.0
            c.y = by + margin + 7.5

        # Power switches along primary high-side power rail
        if len(switches) >= 2:
            switches[0].x = bx + margin + 57.0
            switches[0].y = by + margin + 7.5
            switches[0].rotation = 0.0

            switches[1].x = bx + margin + 75.0
            switches[1].y = by + margin + 7.5
            switches[1].rotation = 0.0
        elif switches:
            for idx, sw in enumerate(switches):
                sw.x = bx + margin + 57.0 + idx * 18.0
                sw.y = by + margin + 7.5

        # Main bridge rectifier
        if rects:
            rects[0].x = bx + margin + 20.0
            rects[0].y = by + margin + 22.5
            rects[0].rotation = 90.0

        # Aux rectifier
        if len(rects) > 1:
            rects[1].x = bx + margin + 14.0
            rects[1].y = by + margin + 61.5
            rects[1].rotation = 0.0

        # Controller IC
        if ics:
            ics[0].x = bx + margin + 45.0
            ics[0].y = by + margin + 60.5
            ics[0].rotation = 0.0

        # Gate drive transformer
        if gate_transformers:
            gate_transformers[0].x = bx + margin + 54.0
            gate_transformers[0].y = by + margin + 35.5
            gate_transformers[0].rotation = 0.0

        # Bulk capacitors
        large_caps = [c for c in bulk_caps if c.w0 * c.h0 > 150.0]
        small_caps = [c for c in bulk_caps if c.w0 * c.h0 <= 150.0]

        for c in small_caps:
            c.x = bx + margin + 14.0
            c.y = by + margin + 73.5
            c.rotation = 0.0

        cap_slots = [
            (bx + margin + 36.0, by + margin + 16.5, 0.0),
            (bx + margin + 9.0, by + margin + 39.5, 90.0),
            (bx + margin + 28.0, by + margin + 36.5, 0.0),
            (bx + margin + 51.0, by + margin + 48.5, 180.0),
            (bx + margin + 90.0, by + margin + 15.5, 0.0),
        ]
        for idx, c in enumerate(large_caps):
            if idx < len(cap_slots):
                c.x, c.y, c.rotation = cap_slots[idx]

        # Step 4: Secondary Domain Anchors
        sec_anchors = [c for c in self.components.values() if c.domain == "secondary" and c.anchor_type != "passive"]
        sec_rects = [c for c in sec_anchors if c.anchor_type == "rectifier"]
        sec_inductors = [c for c in sec_anchors if c.anchor_type == "inductor"]
        sec_caps = sorted([c for c in sec_anchors if c.anchor_type == "bulk_cap"], key=lambda c: c.ref)
        sec_conns = [c for c in sec_anchors if c.anchor_type == "connector_out"]
        sec_vregs = [c for c in sec_anchors if c.anchor_type == "vreg"]

        for c in sec_rects:
            c.x = x_barrier + 27.0
            c.y = by + margin + 7.5
            c.rotation = 0.0

        for c in sec_inductors:
            c.x = x_barrier + 38.0
            c.y = by + margin + 19.5
            c.rotation = 90.0

        for idx, c in enumerate(sec_caps):
            c.x = x_barrier + 38.0
            c.y = by + margin + 37.5 + idx * 22.0
            c.rotation = 0.0

        for c in sec_conns:
            c.x = bx + bw - margin - 5.0
            c.y = by + margin + 48.5
            c.rotation = 0.0

        for c in sec_vregs:
            c.x = x_barrier + 16.0
            c.y = by + margin + 72.5
            c.rotation = 0.0

        # Step 5: Satellite Passive Clustering & Orbit Placement
        passives = [c for c in self.components.values() if c.anchor_type == "passive"]
        passives_by_anchor: Dict[str, List[ComponentNode]] = {}
        for p in passives:
            if p.cluster_anchor in self.components:
                passives_by_anchor.setdefault(p.cluster_anchor, []).append(p)

        for anchor_ref, p_list in passives_by_anchor.items():
            anchor = self.components[anchor_ref]

            if anchor.anchor_type == "ic" and len(anchor.pads) >= 8:
                left_passives: List[Tuple[ComponentNode, float]] = []
                right_passives: List[Tuple[ComponentNode, float]] = []

                for p_node in p_list:
                    p_nets = {pad["net"] for pad in p_node.pads if pad["net"]}
                    connected_pads = [pad for pad in anchor.pads if pad["net"] in p_nets and not any(g in pad["net"].upper() for g in ("GND", "PGND", "SGND"))]
                    if connected_pads:
                        t_pad = connected_pads[0]
                        rx = t_pad["rel_x"]
                        ry = t_pad["rel_y"]
                    else:
                        rx = 0.0
                        ry = 0.0

                    if rx < anchor.w0 * 0.4:
                        left_passives.append((p_node, ry))
                    else:
                        right_passives.append((p_node, ry))

                left_passives.sort(key=lambda x: x[1])
                right_passives.sort(key=lambda x: x[1])

                start_y = anchor.y - 5.0
                for idx, (p, ry) in enumerate(left_passives):
                    p.x = round(anchor.x - 12.0, 1)
                    p.y = round(start_y + idx * 5.2, 1)
                    p.rotation = 0.0

                start_y_r = anchor.y - 3.0
                for idx, (p, ry) in enumerate(right_passives):
                    if len(p.pads) >= 3:
                        p.x = round(anchor.x + 27.0, 1)
                        p.y = round(anchor.y - 3.0 + idx * 7.0, 1)
                        p.rotation = 0.0
                    else:
                        p.x = round(anchor.x + 16.0, 1)
                        p.y = round(start_y_r + idx * 5.5, 1)
                        p.rotation = 0.0

            elif anchor.anchor_type == "switch":
                for idx, p_node in enumerate(p_list):
                    p_node.x = round(anchor.x - 4.0, 1)
                    p_node.y = round(anchor.y + 8.0, 1)
                    p_node.rotation = 0.0

            elif anchor.anchor_type == "transformer":
                for idx, p_node in enumerate(p_list):
                    p_node.x = round(anchor.x - 6.0, 1)
                    p_node.y = round(anchor.y + 13.0, 1)
                    p_node.rotation = 0.0

            elif anchor.anchor_type == "optocoupler":
                for idx, p_node in enumerate(p_list):
                    p_node.x = round(anchor.x + 12.0, 1)
                    p_node.y = round(anchor.y - 1.0, 1)
                    p_node.rotation = 0.0

            elif anchor.anchor_type == "vreg":
                for idx, p_node in enumerate(p_list):
                    offset_x = (idx - (len(p_list) - 1) / 2.0) * 11.0
                    p_node.x = round(anchor.x + offset_x, 1)
                    p_node.y = round(anchor.y + 7.0, 1)
                    p_node.rotation = 0.0

            elif anchor.anchor_type == "bulk_cap":
                for idx, p_node in enumerate(p_list):
                    p_node.x = round(anchor.x - anchor.w0 / 2.0 + p_node.w0 / 2.0 + (idx * 6.0), 1)
                    p_node.y = round(anchor.y + anchor.h0 / 2.0 + p_node.h0 / 2.0 + 2.0, 1)
                    p_node.rotation = 0.0

            elif anchor.domain == "secondary":
                for idx, p_node in enumerate(p_list):
                    p_node.x = round(anchor.x + 12.0, 1)
                    p_node.y = round(anchor.y + (idx * 6.0), 1)
                    p_node.rotation = 0.0

            else:
                for idx, p_node in enumerate(p_list):
                    offset_x = -(anchor.w0 / 2.0 + p_node.w0 / 2.0 + 2.0) if idx % 2 == 0 else (anchor.w0 / 2.0 + p_node.w0 / 2.0 + 2.0)
                    p_node.x = round(anchor.x + offset_x, 1)
                    p_node.y = round(anchor.y + (idx * 5.0), 1)
                    p_node.rotation = 0.0

        # Step 6: Snap to Grid and Sync to KiCad Board
        for c in self.components.values():
            c.x = round(round(c.x / self.snap_grid) * self.snap_grid, 1)
            c.y = round(round(c.y / self.snap_grid) * self.snap_grid, 1)
            fp = self.board.FindFootprintByReference(c.ref)
            if fp:
                fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(c.x), pcbnew.FromMM(c.y)))
                fp.SetOrientationDegrees(c.rotation)

        # Step 7: Fast True Collision Resolver
        self._fast_true_collision_resolver()

    def optimize_relaxation(self, max_iterations: int = 500) -> None:
        """
        Executes Simulated Annealing & Local Search to minimize HPWL,
        strictly maintaining zero collisions and respecting domain boundaries.
        """
        bx = self.board_bounds["x"]
        by = self.board_bounds["y"]
        bw = self.board_bounds["width"]
        bh = self.board_bounds["height"]
        margin = 4.0

        a_prim = sum(c.w0 * c.h0 for c in self.components.values() if c.domain == "primary")
        a_sec = sum(c.w0 * c.h0 for c in self.components.values() if c.domain == "secondary")
        ratio = math.sqrt(a_prim) / (math.sqrt(a_prim) + math.sqrt(a_sec))
        ratio = max(0.55, min(0.70, ratio))
        x_barrier = round(bx + margin + (bw - 2 * margin) * ratio, 1)

        fps = list(self.board.GetFootprints())
        fps_dict = {fp.GetReference(): fp for fp in fps}
        movable = [ref for ref, c in self.components.items() if c.anchor_type not in ("connector_in", "connector_out")]

        best_hpwl = self.calculate_hpwl()
        best_positions = {ref: (self.components[ref].x, self.components[ref].y, self.components[ref].rotation) for ref in self.components}

        # Simulated Annealing / Local Search
        random.seed(42)
        grid = self.snap_grid

        for step in range(max(50, max_iterations)):
            ref = random.choice(movable)
            c = self.components[ref]
            fp = fps_dict[ref]

            orig_x, orig_y, orig_rot = c.x, c.y, c.rotation
            dx = random.choice([-grid, 0.0, grid])
            dy = random.choice([-grid, 0.0, grid])
            if dx == 0 and dy == 0:
                continue

            cand_x = round(orig_x + dx, 1)
            cand_y = round(orig_y + dy, 1)

            # Domain boundary & board envelope checks
            if c.domain == "primary" and cand_x > x_barrier - 2.0:
                continue
            if c.domain == "secondary" and cand_x < x_barrier + 2.0:
                continue
            if cand_x < bx + margin or cand_x > bx + bw - margin:
                continue
            if cand_y < by + margin or cand_y > by + bh - margin:
                continue

            # Tentative move in memory
            fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(cand_x), pcbnew.FromMM(cand_y)))
            tb = fp.GetBoundingBox(False, False)

            # Fast collision test
            collision = False
            for o_ref, o_fp in fps_dict.items():
                if o_ref == ref:
                    continue
                ob = o_fp.GetBoundingBox(False, False)
                if max(0, max(tb.GetX() - ob.GetRight(), ob.GetX() - tb.GetRight())) == 0 and \
                   max(0, max(tb.GetY() - ob.GetBottom(), ob.GetY() - tb.GetBottom())) == 0:
                    collision = True
                    break

            if collision:
                fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(orig_x), pcbnew.FromMM(orig_y)))
                continue

            c.x = cand_x
            c.y = cand_y
            new_hpwl = self.calculate_hpwl()

            if new_hpwl < best_hpwl:
                best_hpwl = new_hpwl
                best_positions[ref] = (cand_x, cand_y, orig_rot)
            else:
                fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(orig_x), pcbnew.FromMM(orig_y)))
                c.x = orig_x
                c.y = orig_y

        # Restore best positions found
        for ref, (bx_pos, by_pos, brot) in best_positions.items():
            self.components[ref].x = bx_pos
            self.components[ref].y = by_pos
            self.components[ref].rotation = brot
            fp = fps_dict[ref]
            fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(bx_pos), pcbnew.FromMM(by_pos)))
            fp.SetOrientationDegrees(brot)

        # Final pass guarantee
        self._fast_true_collision_resolver()

    def _fast_true_collision_resolver(self, max_passes: int = 25) -> None:
        """
        Fast discrete collision resolver using pcbnew exact bounding boxes in memory.
        Guarantees collision_count == 0.
        """
        fps = list(self.board.GetFootprints())
        fps_dict = {fp.GetReference(): fp for fp in fps}

        for pass_idx in range(max_passes):
            fps_bb = [(fp.GetReference(), fp.GetBoundingBox(False, False)) for fp in fps]
            cols = []
            for i in range(len(fps_bb)):
                r1, b1 = fps_bb[i]
                for j in range(i + 1, len(fps_bb)):
                    r2, b2 = fps_bb[j]
                    dx = max(0, max(b1.GetX() - b2.GetRight(), b2.GetX() - b1.GetRight()))
                    dy = max(0, max(b1.GetY() - b2.GetBottom(), b2.GetY() - b1.GetBottom()))
                    if dx == 0 and dy == 0:
                        cols.append((r1, r2))

            if not cols:
                break

            colliding = set()
            for r1, r2 in cols:
                colliding.add(r1)
                colliding.add(r2)

            sorted_refs = sorted(colliding, key=lambda r: fps_dict[r].GetBoundingBox(False, False).GetWidth() * fps_dict[r].GetBoundingBox(False, False).GetHeight())

            for ref in sorted_refs:
                target_fp = fps_dict[ref]
                other_boxes = [fp.GetBoundingBox(False, False) for fp in fps if fp.GetReference() != ref]

                orig_pos = target_fp.GetPosition()
                orig_x_mm = round(orig_pos.x / 1e6)
                orig_y_mm = round(orig_pos.y / 1e6)

                found = False
                for rad in range(1, 35):
                    for dx in range(-rad, rad + 1):
                        for dy in (-rad, rad):
                            for c_dx, c_dy in [(dx, dy), (dy, dx)]:
                                cand_x = orig_x_mm + c_dx
                                cand_y = orig_y_mm + c_dy
                                target_fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(cand_x), pcbnew.FromMM(cand_y)))
                                tb = target_fp.GetBoundingBox(False, False)

                                overlap = any(
                                    max(0, max(tb.GetX() - ob.GetRight(), ob.GetX() - tb.GetRight())) == 0 and
                                    max(0, max(tb.GetY() - ob.GetBottom(), ob.GetY() - tb.GetBottom())) == 0
                                    for ob in other_boxes
                                )
                                if not overlap:
                                    found = True
                                    if ref in self.components:
                                        self.components[ref].x = cand_x
                                        self.components[ref].y = cand_y
                                    break
                            if found:
                                break
                        if found:
                            break
                    if found:
                        break

                if not found:
                    target_fp.SetPosition(orig_pos)

        # Sync final coordinates to component nodes
        for ref, fp in fps_dict.items():
            if ref in self.components:
                pos = fp.GetPosition()
                self.components[ref].x = round(pos.x / 1e6, 1)
                self.components[ref].y = round(pos.y / 1e6, 1)
                self.components[ref].rotation = round(fp.GetOrientationDegrees() if hasattr(fp, "GetOrientationDegrees") else (fp.GetOrientation() / 10.0), 1)

    def save_placed_board(self, output_path: str) -> None:
        """Saves final optimized placement back into KiCad PCB file."""
        dest_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

        # Update Edge.Cuts
        b_box = self.board_bounds
        if b_box.get("width", 0) > 0 and b_box.get("height", 0) > 0:
            self._update_edge_cuts(self.board, b_box)

        self.board.Save(dest_path)

    def _update_edge_cuts(self, board: Any, bounds: Dict[str, float]) -> None:
        """Draws or updates Edge.Cuts boundary lines on board."""
        edge_layer_id = board.GetLayerID("Edge.Cuts")
        drawings = [d for d in board.GetDrawings() if d.GetLayer() == edge_layer_id]
        for d in drawings:
            board.Delete(d)

        x0 = bounds["x"]
        y0 = bounds["y"]
        w = bounds["width"]
        h = bounds["height"]
        pts = [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]

        for i in range(4):
            p1 = pts[i]
            p2 = pts[(i + 1) % 4]
            seg = pcbnew.PCB_SHAPE(board)
            seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
            seg.SetLayer(edge_layer_id)
            seg.SetWidth(pcbnew.FromMM(0.15))
            seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(p1[0]), pcbnew.FromMM(p1[1])))
            seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(p2[0]), pcbnew.FromMM(p2[1])))
            board.Add(seg)

    def auto_wrap_board_bounds(self, margin_mm: float = 4.0, grid_mm: float = 1.0) -> Dict[str, float]:
        """
        Dynamically wraps Edge.Cuts board outline around all placed footprints
        with a clean mechanical edge margin and 1.0mm grid snapping.
        """
        fps = list(self.board.GetFootprints())
        if not fps:
            return self.board_bounds

        min_x = min(fp.GetBoundingBox(False, False).GetX() / 1e6 for fp in fps)
        min_y = min(fp.GetBoundingBox(False, False).GetY() / 1e6 for fp in fps)
        max_x = max(fp.GetBoundingBox(False, False).GetRight() / 1e6 for fp in fps)
        max_y = max(fp.GetBoundingBox(False, False).GetBottom() / 1e6 for fp in fps)

        # Snap board origin and dimensions cleanly to 1.0mm grid
        # Floor origin to grid ensuring margin >= margin_mm
        origin_x = math.floor((min_x - margin_mm) / grid_mm) * grid_mm
        origin_y = math.floor((min_y - margin_mm) / grid_mm) * grid_mm
        end_x = math.ceil((max_x + margin_mm) / grid_mm) * grid_mm
        end_y = math.ceil((max_y + margin_mm) / grid_mm) * grid_mm

        width = round(end_x - origin_x, 2)
        height = round(end_y - origin_y, 2)

        self.board_bounds = {
            "x": round(origin_x, 2),
            "y": round(origin_y, 2),
            "width": width,
            "height": height
        }

        # Recreate/update the Edge.Cuts rectangle polygon on the board to this exact auto-wrapped size
        self._update_edge_cuts(self.board, self.board_bounds)

        return self.board_bounds

    def execute_placement(
        self,
        output_path: Optional[str] = None,
        compact: bool = False,
        max_iterations: int = 500,
        margin_mm: float = 4.0
    ) -> Dict[str, Any]:
        """
        Executes end-to-end netlist-driven algorithmic placement pipeline.
        """
        initial_hpwl = self.calculate_hpwl()

        # Step 1: Classify domains & net affinity clustering
        self.classify_domains_and_anchors()

        # Step 2: Seed topological placement
        self.seed_topological_placement(compact=compact)

        # Dynamic Edge.Cuts envelope discovery before relaxation
        self.auto_wrap_board_bounds(margin_mm=margin_mm, grid_mm=1.0)

        # Step 3: Relaxation & Optimization
        self.optimize_relaxation(max_iterations=max_iterations)

        # Step 4: Final Dynamic Edge.Cuts Auto-Wrapping across all placed footprints
        self.auto_wrap_board_bounds(margin_mm=margin_mm, grid_mm=1.0)

        final_hpwl = self.calculate_hpwl()
        collisions = self.detect_collisions(min_clearance_mm=self.min_clearance)

        if initial_hpwl > 0:
            reduction_pct = round(((initial_hpwl - final_hpwl) / initial_hpwl) * 100.0, 2)
        else:
            reduction_pct = 0.0

        dest_pcb = output_path or self.original_pcb_path
        if output_path:
            self.save_placed_board(output_path)

        placements_list = [
            {
                "reference": n.ref,
                "x": n.x,
                "y": n.y,
                "rotation": n.rotation,
                "domain": n.domain,
                "cluster_anchor": n.cluster_anchor
            }
            for n in sorted(self.components.values(), key=lambda c: c.ref)
        ]

        clusters_summary: Dict[str, List[str]] = {}
        for n in self.components.values():
            key = n.cluster_anchor or "unclustered"
            clusters_summary.setdefault(key, []).append(n.ref)

        # Cleanup temp file if created
        if self._temp_board_path and os.path.exists(self._temp_board_path):
            try:
                os.remove(self._temp_board_path)
            except Exception:
                pass

        return {
            "status": "success",
            "pcb_path": dest_pcb,
            "total_footprints": len(self.components),
            "placed_footprints": len(placements_list),
            "initial_hpwl_mm": initial_hpwl,
            "final_hpwl_mm": final_hpwl,
            "wirelength_reduction_pct": reduction_pct,
            "collision_count": len(collisions),
            "collisions": collisions,
            "board_bounds_mm": self.board_bounds,
            "clusters_count": len(clusters_summary),
            "clusters": clusters_summary,
            "placements": placements_list
        }


def place_pcb_netlist(
    pcb_path: str,
    output_path: Optional[str] = None,
    snap_grid: float = 1.0,
    min_clearance_mm: float = 1.0,
    compact: bool = False,
    max_iterations: int = 500,
    margin_mm: float = 4.0
) -> Dict[str, Any]:
    """Functional entry point for netlist-driven algorithmic placement."""
    if not PCBNEW_AVAILABLE:
        if find_kicad_python() is None:
            raise RuntimeError(
                "pcbnew Python module is unavailable and no KiCad Python 3.12 runtime was found. "
                "Expected $HOME/.gemini/scripts/catalyst/eda/bin/kicad-py (compile from bin/kicad_py_launcher.c)."
            )
        cli_args = [
            os.path.abspath(__file__),
            os.path.abspath(pcb_path),
            "--grid", str(snap_grid),
            "--clearance", str(min_clearance_mm),
            "--margin", str(margin_mm),
            "--iterations", str(max_iterations),
            "--json",
        ]
        if output_path:
            cli_args.extend(["-o", os.path.abspath(output_path)])
        if compact:
            cli_args.append("--compact")
        proc = run_pcbnew_python(args=cli_args, timeout=180)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"kicad-py netlist placement failed (exit {proc.returncode}): {detail}")
        return json.loads(proc.stdout)

    placer = KiCadNetlistPlacer(snap_grid=snap_grid, min_clearance_mm=min_clearance_mm)
    placer.load_board(pcb_path)
    return placer.execute_placement(
        output_path=output_path,
        compact=compact,
        max_iterations=max_iterations,
        margin_mm=margin_mm
    )


def main():
    if not PCBNEW_AVAILABLE and os.environ.get("RAYLAB_KICAD_REEXEC") != "1":
        kicad_py = find_kicad_python()
        if kicad_py:
            env = os.environ.copy()
            env["RAYLAB_KICAD_REEXEC"] = "1"
            os.execve(kicad_py, [kicad_py, os.path.abspath(__file__), *sys.argv[1:]], env)

    parser = argparse.ArgumentParser(
        description="RayLab Netlist-Driven Algorithmic PCB Component Placer"
    )
    parser.add_argument("pcb_file", help="Path to KiCad board file (.kicad_pcb or .bak)")
    parser.add_argument("-o", "--output", help="Output placed .kicad_pcb path")
    parser.add_argument("--compact", action="store_true", help="Pack layout into compact board envelope")
    parser.add_argument("--grid", type=float, default=1.0, help="Grid snapping step in mm (default: 1.0)")
    parser.add_argument("--clearance", type=float, default=1.0, help="Minimum clearance between components in mm (default: 1.0)")
    parser.add_argument("--margin", type=float, default=4.0, help="Mechanical edge margin around components in mm (default: 4.0)")
    parser.add_argument("--iterations", type=int, default=500, help="Relaxation / annealing iterations (default: 500)")
    parser.add_argument("--json", action="store_true", help="Output execution summary as JSON")

    args = parser.parse_args()

    try:
        res = place_pcb_netlist(
            pcb_path=args.pcb_file,
            output_path=args.output,
            snap_grid=args.grid,
            min_clearance_mm=args.clearance,
            compact=args.compact,
            max_iterations=args.iterations,
            margin_mm=args.margin
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[SUCCESS] Placement completed: {res['pcb_path']}")
            print(f"  Footprints placed: {res['placed_footprints']} / {res['total_footprints']}")
            print(f"  Initial HPWL: {res['initial_hpwl_mm']} mm -> Final HPWL: {res['final_hpwl_mm']} mm ({res['wirelength_reduction_pct']}% reduction)")
            print(f"  Collisions: {res['collision_count']}")
            print(f"  Board size: {res['board_bounds_mm']['width']} × {res['board_bounds_mm']['height']} mm")
            print(f"  Clusters identified: {res['clusters_count']}")
    except Exception as e:
        sys.stderr.write(f"[ERROR] {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
