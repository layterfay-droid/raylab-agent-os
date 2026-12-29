#!/usr/bin/env python3
"""
kicad_grid_renderer.py - Multimodal PCB Grid & Ruler Overlay Renderer for KiCad.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Renders a KiCad PCB using `kicad-cli pcb render` (orthographic 3D/2D top or bottom view)
and overlays a high-contrast metric/imperial grid (1.0mm/5.0mm for SMD, 2.54mm for THT)
with precise coordinate ruler axes and dimensional metadata using Pillow.
"""

from __future__ import annotations

import os
import sys
import argparse
import subprocess
import json
import math
from typing import Dict, Any, Optional, Tuple, List, Union, Set

# Guard Pillow import: system Pillow ships CPython 3.14 `_imaging.so`, which fails
# under `eda/bin/kicad-py` (Python 3.12) and must not poison `catalyst.eda.*` imports.
try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None
    PIL_AVAILABLE = False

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


class KiCadGridRenderer:
    """
    Renders KiCad PCBs with high-precision metric / imperial grid overlays
    and engineering ruler axes for multimodal AI visual inspection and human QA.
    """

    def __init__(self, kicad_cli_path: str = "kicad-cli"):
        self.kicad_cli = kicad_cli_path
        self._meta_cache: Dict[Tuple[str, int, int, str], Dict[str, Any]] = {}

    def _query_via_kicad_py(self, pcb_path: str, side: str = "top") -> Optional[Dict[str, Any]]:
        """Queries board dims, pads, component boxes, and exact connectivity via kicad-py once per board/side."""
        if os.environ.get("RAYLAB_NO_KICAD_PY_DELEGATE") == "1":
            return None
        if find_kicad_python() is None:
            return None
        abs_path = os.path.abspath(pcb_path)
        try:
            st = os.stat(abs_path)
            cache_key = (abs_path, st.st_mtime_ns, st.st_size, side)
        except OSError:
            return None
        if cache_key in self._meta_cache:
            return self._meta_cache[cache_key]

        eda_dir = os.path.dirname(os.path.abspath(__file__))
        helper_code = (
            "import json, sys\n"
            f"sys.path.insert(0, {eda_dir!r})\n"
            "from kicad_runtime import safe_import_pcbnew\n"
            "pcbnew, ok = safe_import_pcbnew(suppress_stderr=True)\n"
            "if not ok:\n"
            "    sys.exit(3)\n"
            "pcb_path, side = sys.argv[1], sys.argv[2]\n"
            "board = pcbnew.LoadBoard(pcb_path)\n"
            "bbox = board.GetBoardEdgesBoundingBox()\n"
            "if bbox.GetWidth() == 0 or bbox.GetHeight() == 0:\n"
            "    bbox = board.ComputeBoundingBox()\n"
            "dims = {\n"
            "    'width_mm': bbox.GetWidth() / 1e6,\n"
            "    'height_mm': bbox.GetHeight() / 1e6,\n"
            "    'origin_x_mm': bbox.GetX() / 1e6,\n"
            "    'origin_y_mm': bbox.GetY() / 1e6,\n"
            "    'method': 'pcbnew_subprocess',\n"
            "}\n"
            "pads_by_net = {}\n"
            "pad_objs_by_net = {}\n"
            "boxes = []\n"
            "for fp in board.GetFootprints():\n"
            "    is_bottom = fp.IsFlipped()\n"
            "    has_tht = fp.HasThroughHolePads()\n"
            "    if not ((side == 'top' and is_bottom and not has_tht) or (side == 'bottom' and not is_bottom and not has_tht)):\n"
            "        fb = fp.GetBoundingBox(True, False)\n"
            "        boxes.append([round(fb.GetX()/1e6, 4), round(fb.GetY()/1e6, 4), round(fb.GetRight()/1e6, 4), round(fb.GetBottom()/1e6, 4)])\n"
            "    for pad in fp.Pads():\n"
            "        netname = pad.GetNetname()\n"
            "        if not netname or not netname.strip():\n"
            "            continue\n"
            "        clean_net = netname.strip()\n"
            "        if clean_net.lower().startswith('unconnected-') or clean_net.lower() == 'unconnected':\n"
            "            continue\n"
            "        pos = pad.GetPosition()\n"
            "        pads_by_net.setdefault(clean_net, []).append([round(pos.x/1e6, 4), round(pos.y/1e6, 4)])\n"
            "        pad_objs_by_net.setdefault(clean_net, []).append(pad)\n"
            "track_count = len(board.GetTracks())\n"
            "multi_nets = {k: v for k, v in pad_objs_by_net.items() if len(v) >= 2}\n"
            "if track_count == 0:\n"
            "    unrouted_nets = sorted(multi_nets.keys())\n"
            "    unconnected_count = len(unrouted_nets)\n"
            "else:\n"
            "    conn = board.GetConnectivity()\n"
            "    conn.Build(board)\n"
            "    conn.RecalculateRatsnest()\n"
            "    unconnected_count = conn.GetUnconnectedCount(False)\n"
            "    if unconnected_count == 0:\n"
            "        unrouted_nets = []\n"
            "    else:\n"
            "        unrouted_nets = []\n"
            "        for nn, plist in multi_nets.items():\n"
            "            citems = conn.GetConnectedItems(plist[0])\n"
            "            cptrs = {int(it.this) for it in citems if it.GetClass() == 'PAD'}\n"
            "            if not all(int(p.this) in cptrs for p in plist):\n"
            "                unrouted_nets.append(nn)\n"
            "        unrouted_nets.sort()\n"
            "print(json.dumps({\n"
            "    'dimensions': dims,\n"
            "    'pads_by_net': pads_by_net,\n"
            "    'component_boxes': boxes,\n"
            "    'track_count': track_count,\n"
            "    'unconnected_count': unconnected_count,\n"
            "    'unrouted_nets': unrouted_nets,\n"
            "}))\n"
        )
        try:
            proc = run_pcbnew_python(code=helper_code, args=[abs_path, side], timeout=60)
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            data = json.loads(proc.stdout)
            if isinstance(data, dict) and "dimensions" in data:
                self._meta_cache[cache_key] = data
                return data
        except Exception:
            return None
        return None

    def get_board_dimensions(self, pcb_path: str) -> Dict[str, float]:
        """
        Extracts board dimensions and bounding box in millimeters using pcbnew.
        Falls back to parsing .kicad_pcb text if pcbnew is unavailable.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        if PCBNEW_AVAILABLE:
            try:
                board = pcbnew.LoadBoard(pcb_path)
                bbox = board.GetBoardEdgesBoundingBox()
                # If Edge.Cuts is absent or zero-sized, compute full board element bbox
                if bbox.GetWidth() == 0 or bbox.GetHeight() == 0:
                    bbox = board.ComputeBoundingBox()

                w_mm = bbox.GetWidth() / 1e6
                h_mm = bbox.GetHeight() / 1e6
                x0_mm = bbox.GetX() / 1e6
                y0_mm = bbox.GetY() / 1e6

                if w_mm > 0 and h_mm > 0:
                    return {
                        "width_mm": w_mm,
                        "height_mm": h_mm,
                        "origin_x_mm": x0_mm,
                        "origin_y_mm": y0_mm,
                        "method": "pcbnew"
                    }
            except Exception as e:
                sys.stderr.write(f"[WARN] pcbnew bounding box extraction failed: {e}\n")

        if not PCBNEW_AVAILABLE:
            meta = self._query_via_kicad_py(pcb_path)
            if meta is not None:
                dims = meta["dimensions"]
                if dims["width_mm"] > 0 and dims["height_mm"] > 0:
                    return dict(dims)

        # Fallback text parsing for gr_rect / gr_line on Edge.Cuts or general size
        w_mm, h_mm, x0_mm, y0_mm = self._fallback_parse_dimensions(pcb_path)
        return {
            "width_mm": w_mm,
            "height_mm": h_mm,
            "origin_x_mm": x0_mm,
            "origin_y_mm": y0_mm,
            "method": "fallback_text"
        }

    def _fallback_parse_dimensions(self, pcb_path: str) -> Tuple[float, float, float, float]:
        """Block-aware text bounding box extraction for KiCad 6-10 Edge.Cuts elements."""
        import re
        min_x, min_y = float("inf"), float("inf")
        max_x, max_y = float("-inf"), float("-inf")
        num_pair_re = re.compile(r'\((?:start|end|xy)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\)')

        with open(pcb_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()

        i = 0
        n = len(text)
        while i < n:
            if text[i] == "(" and text.startswith(("(gr_line", "(gr_rect", "(gr_poly"), i):
                depth = 0
                in_str = False
                esc = False
                j = i
                while j < n:
                    ch = text[j]
                    if esc:
                        esc = False
                    elif in_str:
                        if ch == "\\":
                            esc = True
                        elif ch == '"':
                            in_str = False
                    else:
                        if ch == '"':
                            in_str = True
                        elif ch == "(":
                            depth += 1
                        elif ch == ")":
                            depth -= 1
                            if depth == 0:
                                blk = text[i:j + 1]
                                if '"Edge.Cuts"' in blk or "(layer Edge.Cuts)" in blk:
                                    for pm in num_pair_re.finditer(blk):
                                        px, py = float(pm.group(1)), float(pm.group(2))
                                        min_x, min_y = min(min_x, px), min(min_y, py)
                                        max_x, max_y = max(max_x, px), max(max_y, py)
                                i = j
                                break
                    j += 1
            i += 1

        if math.isinf(min_x) or math.isinf(max_x) or max_x <= min_x:
            # Default fallback: 100 x 80 mm
            return 100.0, 80.0, 0.0, 0.0

        return max_x - min_x, max_y - min_y, min_x, min_y

    def render_base_image(
        self,
        pcb_path: str,
        temp_png: str,
        side: str = "top",
        width: int = 1600,
        height: int = 1200,
        quality: str = "basic"
    ) -> str:
        """Invokes kicad-cli pcb render to produce an orthographic 3D top/bottom view."""
        os.makedirs(os.path.dirname(os.path.abspath(temp_png)), exist_ok=True)

        cmd = [
            self.kicad_cli, "pcb", "render",
            "--side", side,
            "--quality", quality,
            "--width", str(width),
            "--height", str(height),
            "--background", "transparent",
            "--output", temp_png,
            pcb_path
        ]

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not os.path.exists(temp_png):
            raise RuntimeError(f"kicad-cli pcb render failed (exit {res.returncode}): {res.stderr or res.stdout}")

        return temp_png

    def extract_net_pads(self, pcb_path: str) -> Dict[str, List[Tuple[float, float]]]:
        """
        Extracts pad center coordinates in millimeters grouped by net name.
        Filters out unconnected, empty, or single-pad nets.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        pads_by_net: Dict[str, List[Tuple[float, float]]] = {}

        if PCBNEW_AVAILABLE:
            try:
                board = pcbnew.LoadBoard(pcb_path)
                for fp in board.GetFootprints():
                    for pad in fp.Pads():
                        netname = pad.GetNetname()
                        if not netname or not netname.strip():
                            continue
                        clean_net = netname.strip()
                        if clean_net.lower().startswith("unconnected-") or clean_net.lower() == "unconnected":
                            continue
                        pos = pad.GetPosition()
                        pos_mm = (round(pos.x / 1e6, 4), round(pos.y / 1e6, 4))
                        pads_by_net.setdefault(clean_net, []).append(pos_mm)
                return pads_by_net
            except Exception as e:
                sys.stderr.write(f"[WARN] pcbnew net pad extraction failed: {e}\n")

        if not PCBNEW_AVAILABLE:
            meta = self._query_via_kicad_py(pcb_path)
            if meta is not None:
                return {
                    k: [(pt[0], pt[1]) for pt in pts]
                    for k, pts in meta["pads_by_net"].items()
                }

        # Fallback text parsing for pad coordinates and nets
        return self._fallback_extract_net_pads(pcb_path)

    def _fallback_extract_net_pads(self, pcb_path: str) -> Dict[str, List[Tuple[float, float]]]:
        """
        Simple text parsing fallback to extract pad positions and net assignments
        from .kicad_pcb when pcbnew is unavailable.
        """
        pads_by_net: Dict[str, List[Tuple[float, float]]] = {}
        curr_fp_x, curr_fp_y, curr_fp_rot = 0.0, 0.0, 0.0
        in_footprint = False
        in_pad = False
        curr_pad_x, curr_pad_y = 0.0, 0.0
        curr_pad_net = ""

        try:
            with open(pcb_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    sline = line.strip()
                    if sline.startswith("(footprint ") or sline.startswith("(module "):
                        in_footprint = True
                        in_pad = False
                        curr_fp_x, curr_fp_y, curr_fp_rot = 0.0, 0.0, 0.0
                    elif in_footprint and sline.startswith("(at ") and not in_pad:
                        tokens = sline.replace("(", "").replace(")", "").split()
                        if len(tokens) >= 3:
                            try:
                                curr_fp_x = float(tokens[1])
                                curr_fp_y = float(tokens[2])
                                if len(tokens) >= 4:
                                    curr_fp_rot = float(tokens[3])
                            except ValueError:
                                pass
                    elif in_footprint and sline.startswith("(pad "):
                        in_pad = True
                        curr_pad_x, curr_pad_y = 0.0, 0.0
                        curr_pad_net = ""
                    elif in_pad:
                        if sline.startswith("(at "):
                            tokens = sline.replace("(", "").replace(")", "").split()
                            if len(tokens) >= 3:
                                try:
                                    curr_pad_x = float(tokens[1])
                                    curr_pad_y = float(tokens[2])
                                except ValueError:
                                    pass
                        elif "(net " in sline:
                            tokens = sline.replace("(", " ").replace(")", " ").replace('"', ' ').split()
                            if "net" in tokens:
                                idx = tokens.index("net")
                                if idx + 2 < len(tokens):
                                    curr_pad_net = tokens[idx + 2] if not tokens[idx + 1].startswith("/") and tokens[idx + 1].isdigit() else tokens[idx + 1]
                                elif idx + 1 < len(tokens):
                                    curr_pad_net = tokens[idx + 1]
                        if sline.endswith(")") and curr_pad_net:
                            if not curr_pad_net.lower().startswith("unconnected-") and curr_pad_net.lower() != "unconnected":
                                rad = math.radians(curr_fp_rot)
                                px = curr_fp_x + curr_pad_x * math.cos(rad) - curr_pad_y * math.sin(rad)
                                py = curr_fp_y + curr_pad_x * math.sin(rad) + curr_pad_y * math.cos(rad)
                                pads_by_net.setdefault(curr_pad_net, []).append((round(px, 4), round(py, 4)))
                            in_pad = False
                            curr_pad_net = ""
        except Exception:
            pass

        return pads_by_net

    def extract_component_bounding_boxes(
        self,
        pcb_path: str,
        side: str = "top"
    ) -> List[Tuple[float, float, float, float]]:
        """
        Extracts component bounding boxes (in millimeters: x0, y0, x1, y1)
        for footprints visible on the specified side ('top' or 'bottom').
        Uses pcbnew if available, with a text-parsing fallback.
        Includes silkscreen text and courtyard pads to prevent grid lines cutting through.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        boxes: List[Tuple[float, float, float, float]] = []

        if PCBNEW_AVAILABLE:
            try:
                board = pcbnew.LoadBoard(pcb_path)
                if board:
                    for fp in board.GetFootprints():
                        is_bottom = fp.IsFlipped()
                        has_tht = fp.HasThroughHolePads()
                        if side == "top" and is_bottom and not has_tht:
                            continue
                        if side == "bottom" and not is_bottom and not has_tht:
                            continue

                        # Bounding box including silkscreen text / reference
                        bbox = fp.GetBoundingBox(True, False)
                        x0 = bbox.GetX() / 1e6
                        y0 = bbox.GetY() / 1e6
                        x1 = bbox.GetRight() / 1e6
                        y1 = bbox.GetBottom() / 1e6
                        boxes.append((round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)))
                    return boxes
            except Exception as e:
                sys.stderr.write(f"[WARN] pcbnew component bounding box extraction failed: {e}\n")

        if not PCBNEW_AVAILABLE:
            meta = self._query_via_kicad_py(pcb_path, side=side)
            if meta is not None:
                return [(b[0], b[1], b[2], b[3]) for b in meta["component_boxes"]]

        return self._fallback_extract_component_bounding_boxes(pcb_path, side)

    def _fallback_extract_component_bounding_boxes(
        self,
        pcb_path: str,
        side: str = "top"
    ) -> List[Tuple[float, float, float, float]]:
        """
        Fallback text parser to extract approximate component bounding boxes.
        """
        boxes: List[Tuple[float, float, float, float]] = []
        curr_fp_x, curr_fp_y = 0.0, 0.0
        in_footprint = False
        fp_layer = "F.Cu"
        pad_coords: List[Tuple[float, float]] = []

        try:
            with open(pcb_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    sline = line.strip()
                    if sline.startswith("(footprint ") or sline.startswith("(module "):
                        if in_footprint and pad_coords:
                            xs = [p[0] for p in pad_coords]
                            ys = [p[1] for p in pad_coords]
                            if (side == "top" and "B." not in fp_layer) or (side == "bottom" and "F." not in fp_layer):
                                boxes.append((round(min(xs) - 1.5, 4), round(min(ys) - 1.5, 4), round(max(xs) + 1.5, 4), round(max(ys) + 1.5, 4)))
                        in_footprint = True
                        fp_layer = "F.Cu"
                        pad_coords = []
                        curr_fp_x, curr_fp_y = 0.0, 0.0
                    elif in_footprint and sline.startswith("(layer "):
                        tokens = sline.replace("(", "").replace(")", "").replace('"', '').split()
                        if len(tokens) >= 2:
                            fp_layer = tokens[1]
                    elif in_footprint and sline.startswith("(at ") and not pad_coords:
                        tokens = sline.replace("(", "").replace(")", "").split()
                        if len(tokens) >= 3:
                            try:
                                curr_fp_x = float(tokens[1])
                                curr_fp_y = float(tokens[2])
                                pad_coords.append((curr_fp_x, curr_fp_y))
                            except ValueError:
                                pass
                    elif in_footprint and sline.startswith("(pad "):
                        tokens = sline.replace("(", " ").replace(")", " ").split()
                        if "at" in tokens:
                            idx = tokens.index("at")
                            if idx + 2 < len(tokens):
                                try:
                                    px = curr_fp_x + float(tokens[idx + 1])
                                    py = curr_fp_y + float(tokens[idx + 2])
                                    pad_coords.append((px, py))
                                except ValueError:
                                    pass

                if in_footprint and pad_coords:
                    xs = [p[0] for p in pad_coords]
                    ys = [p[1] for p in pad_coords]
                    if (side == "top" and "B." not in fp_layer) or (side == "bottom" and "F." not in fp_layer):
                        boxes.append((round(min(xs) - 1.5, 4), round(min(ys) - 1.5, 4), round(max(xs) + 1.5, 4), round(max(ys) + 1.5, 4)))
        except Exception:
            pass

        return boxes

    @staticmethod
    def compute_mst_edges(points: List[Tuple[float, float]]) -> List[Tuple[int, int]]:
        """
        Computes the Euclidean Minimum Spanning Tree (MST) edges connecting
        a list of 2D pad points with the minimum total airwire length.
        Returns a list of 0-based index tuples (u, v).
        """
        n = len(points)
        if n < 2:
            return []
        if n == 2:
            return [(0, 1)]

        edges: List[Tuple[int, int]] = []
        visited = [False] * n
        visited[0] = True
        min_dist = [float("inf")] * n
        parent = [-1] * n

        p0_x, p0_y = points[0]
        for j in range(1, n):
            min_dist[j] = math.hypot(p0_x - points[j][0], p0_y - points[j][1])
            parent[j] = 0

        for _ in range(n - 1):
            best_d = float("inf")
            u = -1
            for i in range(1, n):
                if not visited[i] and min_dist[i] < best_d:
                    best_d = min_dist[i]
                    u = i

            if u == -1:
                break

            visited[u] = True
            edges.append((parent[u], u))

            ux, uy = points[u]
            for v in range(1, n):
                if not visited[v]:
                    d = math.hypot(ux - points[v][0], uy - points[v][1])
                    if d < min_dist[v]:
                        min_dist[v] = d
                        parent[v] = u

        return edges

    @staticmethod
    def get_net_color_style(netname: str) -> Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]:
        """
        Returns (wire_rgba, dot_rgba) for a given net name.
        - GND / PGND / Ground: vibrant neon green (50, 255, 80, 180) with dot (60, 255, 90, 240)
        - Power nets (VCC, VDD, +12V, DC_BUS, etc.): coral red (255, 80, 80, 180) with dot (255, 100, 100, 240)
        - Signal nets: golden yellow (255, 215, 0, 180) with dot (255, 225, 50, 240)
        """
        upper = netname.upper().strip()
        # Ground classification
        if any(g in upper for g in ("GND", "0V", "VSS", "GROUND", "EARTH", "AGND", "DGND", "PGND", "SGND", "EGND")):
            return (50, 255, 80, 180), (60, 255, 90, 240)
        # Power classification
        pwr_keywords = (
            "VCC", "VDD", "VEE", "VIN", "VBAT", "BUS", "PWR", "POWER",
            "+", "12V", "5V", "3V3", "3.3V", "24V", "48V", "VREF", "VREG", "AUX"
        )
        if any(p in upper for p in pwr_keywords):
            return (255, 80, 80, 180), (255, 100, 100, 240)
        # Default signal
        return (255, 215, 0, 180), (255, 225, 50, 240)

    @staticmethod
    def _normalize_ratsnest_mode(show_ratsnest: Any) -> str:
        """Normalizes ratsnest option into 'auto', 'all', or 'none'."""
        if isinstance(show_ratsnest, str):
            s = show_ratsnest.strip().lower()
            if s in ("none", "false", "0", "off", "no"):
                return "none"
            elif s == "all":
                return "all"
            else:
                return "auto"
        elif isinstance(show_ratsnest, bool):
            return "auto" if show_ratsnest else "none"
        elif show_ratsnest is None:
            return "none"
        return "auto"

    def get_unrouted_nets(self, pcb_path: str) -> Tuple[Set[str], int, int]:
        """
        Determines which nets are unrouted using KiCad connectivity.
        Returns:
            (unrouted_netnames, total_tracks_count, unconnected_count)
        """
        if not os.path.exists(pcb_path):
            return set(), 0, 0

        if PCBNEW_AVAILABLE:
            try:
                board = pcbnew.LoadBoard(pcb_path)
                tracks = board.GetTracks()
                track_count = len(tracks)

                # If board has 0 tracks, all multi-pad nets are unrouted visual guides
                if track_count == 0:
                    pads_by_net = self.extract_net_pads(pcb_path)
                    all_nets = {k for k, v in pads_by_net.items() if len(v) >= 2}
                    return all_nets, 0, len(all_nets)

                # Board has copper tracks -> query KiCad connectivity
                conn = board.GetConnectivity()
                conn.Build(board)
                conn.RecalculateRatsnest()
                unconnected_count = conn.GetUnconnectedCount(False)

                if unconnected_count == 0:
                    # 100% fully routed! Zero unrouted nets
                    return set(), track_count, 0

                # Partially routed board: query which nets still have disconnected pads
                pads_by_net = {}
                for fp in board.GetFootprints():
                    for pad in fp.Pads():
                        netname = pad.GetNetname()
                        if not netname or not netname.strip():
                            continue
                        clean_net = netname.strip()
                        if clean_net.lower().startswith("unconnected-") or clean_net.lower() == "unconnected":
                            continue
                        pads_by_net.setdefault(clean_net, []).append(pad)

                unrouted_nets = set()
                for netname, pads in pads_by_net.items():
                    if len(pads) < 2:
                        continue
                    # Check if all pads belong to the same connected cluster
                    connected_items = conn.GetConnectedItems(pads[0])
                    connected_pad_ptrs = {int(it.this) for it in connected_items if it.GetClass() == "PAD"}
                    if not all(int(p.this) in connected_pad_ptrs for p in pads):
                        unrouted_nets.add(netname)

                return unrouted_nets, track_count, unconnected_count
            except Exception as e:
                sys.stderr.write(f"[WARN] pcbnew connectivity check failed: {e}\n")

        if not PCBNEW_AVAILABLE:
            meta = self._query_via_kicad_py(pcb_path)
            if meta is not None:
                return set(meta["unrouted_nets"]), int(meta["track_count"]), int(meta["unconnected_count"])

        # Fallback text check
        return self._fallback_get_unrouted_nets(pcb_path)

    def _fallback_get_unrouted_nets(self, pcb_path: str) -> Tuple[Set[str], int, int]:
        """Simple text fallback to estimate track count and unrouted nets."""
        track_count = 0
        pads_by_net = self._fallback_extract_net_pads(pcb_path)
        all_nets = {k for k, v in pads_by_net.items() if len(v) >= 2}
        try:
            with open(pcb_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    sline = line.strip()
                    if sline in ("(segment", "(via", "(arc") or sline.startswith(("(segment ", "(via ", "(arc ")):
                        track_count += 1
        except Exception:
            pass

        if track_count == 0:
            return all_nets, 0, len(all_nets)
        return set(), track_count, 0

    def draw_ratsnest(
        self,
        canvas: Image.Image,
        pcb_path: str,
        board_dims: Dict[str, float],
        bx_offset: float,
        by_offset: float,
        scale_x: float,
        scale_y: float,
        side: str = "top",
        line_width: int = 2,
        ratsnest_mode: Union[bool, str] = "auto"
    ) -> Dict[str, Any]:
        """
        Draws semi-transparent Ratsnest airwire lines (connecting pads of the same net
        via Euclidean Minimum Spanning Tree) and pad indicator dots onto the canvas.

        Under 'auto' mode:
        - If the board has copper tracks, only draws airwires for genuinely unrouted nets.
        - If all nets are 100% routed, 0 airwires are drawn, revealing clean copper traces!
        - If 0 copper tracks exist (staging unrouted boards), all airwires display as visual guides.
        """
        mode = self._normalize_ratsnest_mode(ratsnest_mode)
        if mode == "none":
            return {
                "enabled": False,
                "mode": "none",
                "nets_count": 0,
                "airwires_count": 0,
                "pads_count": 0,
                "unrouted_nets_count": 0,
                "total_tracks": 0
            }

        pads_by_net = self.extract_net_pads(pcb_path)
        multi_pad_nets = {k: v for k, v in pads_by_net.items() if len(v) >= 2}

        if not multi_pad_nets:
            return {
                "enabled": True,
                "mode": mode,
                "nets_count": 0,
                "airwires_count": 0,
                "pads_count": sum(len(v) for v in pads_by_net.values()),
                "unrouted_nets_count": 0,
                "total_tracks": 0
            }

        if mode == "auto":
            unrouted_nets, track_count, unconnected_count = self.get_unrouted_nets(pcb_path)
            nets_to_draw = {k: v for k, v in multi_pad_nets.items() if k in unrouted_nets}
            unrouted_count = len(unrouted_nets)
        else:  # mode == "all"
            unrouted_nets, track_count, unconnected_count = self.get_unrouted_nets(pcb_path)
            nets_to_draw = multi_pad_nets
            unrouted_count = len(multi_pad_nets)

        if not nets_to_draw:
            return {
                "enabled": True,
                "mode": mode,
                "nets_count": 0,
                "airwires_count": 0,
                "pads_count": 0,
                "unrouted_nets_count": unrouted_count,
                "total_tracks": track_count
            }

        w_mm = board_dims["width_mm"]
        orig_x0 = board_dims["origin_x_mm"]
        orig_y0 = board_dims["origin_y_mm"]

        overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw_overlay = ImageDraw.Draw(overlay, "RGBA")

        total_airwires = 0
        total_pads = 0
        dot_r = max(3, min(5, int(round(min(scale_x, scale_y) * 0.3))))

        for netname, pts in nets_to_draw.items():
            total_pads += len(pts)
            edges = self.compute_mst_edges(pts)
            total_airwires += len(edges)

            wire_rgba, dot_rgba = self.get_net_color_style(netname)

            # Draw MST airwire lines
            for u_idx, v_idx in edges:
                p1, p2 = pts[u_idx], pts[v_idx]
                if side == "bottom":
                    x1 = bx_offset + (orig_x0 + w_mm - p1[0]) * scale_x
                    x2 = bx_offset + (orig_x0 + w_mm - p2[0]) * scale_x
                else:
                    x1 = bx_offset + (p1[0] - orig_x0) * scale_x
                    x2 = bx_offset + (p2[0] - orig_x0) * scale_x
                y1 = by_offset + (p1[1] - orig_y0) * scale_y
                y2 = by_offset + (p2[1] - orig_y0) * scale_y

                draw_overlay.line([(x1, y1), (x2, y2)], fill=wire_rgba, width=line_width)

            # Draw pad indicator dots on pad centers
            for pt in pts:
                if side == "bottom":
                    px = bx_offset + (orig_x0 + w_mm - pt[0]) * scale_x
                else:
                    px = bx_offset + (pt[0] - orig_x0) * scale_x
                py = by_offset + (pt[1] - orig_y0) * scale_y

                draw_overlay.ellipse(
                    [(px - dot_r, py - dot_r), (px + dot_r, py + dot_r)],
                    fill=dot_rgba
                )

        canvas.alpha_composite(overlay)

        return {
            "enabled": True,
            "mode": mode,
            "nets_count": len(nets_to_draw),
            "airwires_count": total_airwires,
            "pads_count": total_pads,
            "unrouted_nets_count": unrouted_count,
            "total_tracks": track_count
        }

    def overlay_grid_and_rulers(
        self,
        base_png_path: str,
        output_png_path: str,
        board_dims: Dict[str, float],
        grid_minor_mm: float = 1.0,
        grid_major_mm: float = 5.0,
        side: str = "top",
        crop_padding: int = 20,
        do_crop: bool = True,
        origin_mode: str = "relative",
        pcb_path: Optional[str] = None,
        show_ratsnest: Union[bool, str] = "auto"
    ) -> Dict[str, Any]:
        """
        Overlays high-contrast grid lines, top/left rulers, coordinate numbers,
        Ratsnest airwires, and design metadata onto the rendered PCB image using Pillow.
        """
        if not PIL_AVAILABLE:
            raise RuntimeError(
                "Pillow (PIL) is required for PCB grid rendering and is unavailable in this Python "
                "interpreter (system Pillow targets Python 3.14). Run rendering via /usr/bin/python3."
            )
        w_mm = board_dims["width_mm"]
        h_mm = board_dims["height_mm"]
        orig_x0 = board_dims["origin_x_mm"]
        orig_y0 = board_dims["origin_y_mm"]

        im_raw = Image.open(base_png_path).convert("RGBA")
        raw_w, raw_h = im_raw.size

        # Find non-transparent bounding box of the rendered board
        alpha_bbox = im_raw.getbbox()
        if not alpha_bbox:
            alpha_bbox = (0, 0, raw_w, raw_h)

        bx0, by0, bx1, by1 = alpha_bbox
        bw_px = bx1 - bx0
        bh_px = by1 - by0

        if bw_px <= 0 or bh_px <= 0:
            bw_px, bh_px = raw_w, raw_h
            bx0, by0, bx1, by1 = 0, 0, raw_w, raw_h

        # Calculate scale (pixels per millimeter)
        scale_x = bw_px / w_mm if w_mm > 0 else 1.0
        scale_y = bh_px / h_mm if h_mm > 0 else 1.0

        if do_crop:
            crop_x0 = max(0, bx0 - crop_padding)
            crop_y0 = max(0, by0 - crop_padding)
            crop_x1 = min(raw_w, bx1 + crop_padding)
            crop_y1 = min(raw_h, by1 + crop_padding)

            board_crop = im_raw.crop((crop_x0, crop_y0, crop_x1, crop_y1))
            cw, ch = board_crop.size

            board_px_x0 = bx0 - crop_x0
            board_px_y0 = by0 - crop_y0
        else:
            board_crop = im_raw
            cw, ch = raw_w, raw_h
            board_px_x0 = bx0
            board_px_y0 = by0

        # Define UI layout constants
        header_height = 34
        gutter_top = 42
        gutter_left = 64
        gutter_right = 24
        gutter_bottom = 28

        canvas_w = gutter_left + cw + gutter_right
        canvas_h = header_height + gutter_top + ch + gutter_bottom

        # Create canvas with modern dark engineering palette
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (24, 26, 31, 255))

        # Absolute pixel positions of board within canvas
        bx_offset = gutter_left + board_px_x0
        by_offset = header_height + gutter_top + board_px_y0

        # Paste board rendering
        canvas.paste(board_crop, (gutter_left, header_height + gutter_top), board_crop)

        # Create transparent grid overlay layer
        grid_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw_grid = ImageDraw.Draw(grid_layer, "RGBA")

        draw = ImageDraw.Draw(canvas, "RGBA")

        # Fonts
        font_regular = self._load_font(11, bold=False)
        font_bold = self._load_font(12, bold=True)
        font_header = self._load_font(13, bold=True)
        font_micro = self._load_font(10, bold=False)

        # 1. Ruler Gutters Background
        ruler_y_base = header_height + gutter_top
        ruler_x_base = gutter_left
        draw.rectangle([(gutter_left, header_height), (gutter_left + cw, ruler_y_base)], fill=(32, 35, 42, 255))
        draw.rectangle([(0, ruler_y_base), (gutter_left, ruler_y_base + ch)], fill=(32, 35, 42, 255))
        # Top-left corner box
        draw.rectangle([(0, header_height), (gutter_left, ruler_y_base)], fill=(28, 30, 36, 255))
        draw.text((12, header_height + 14), "mm (0,0)", fill=(0, 230, 255, 255), font=font_micro)

        # 2. Grid Lines & Ticks (X Axis / Top Ruler)
        curr_mm = 0.0
        while curr_mm <= w_mm + 0.001:
            px = bx_offset + curr_mm * scale_x
            is_major = (round(curr_mm * 100) % round(grid_major_mm * 100) == 0) or abs(curr_mm - w_mm) < 0.01

            if is_major:
                # Major grid line over board (drawn onto grid_layer)
                draw_grid.line([(px, by_offset), (px, by_offset + bh_px)], fill=(0, 225, 255, 140), width=1)
                # Major tick in top ruler
                draw.line([(px, ruler_y_base - 14), (px, ruler_y_base)], fill=(255, 255, 255, 255), width=2)
                # Coordinate label
                coord_val = curr_mm if origin_mode == "relative" else (orig_x0 + curr_mm)
                lbl = f"{int(coord_val)}" if float(coord_val).is_integer() else f"{coord_val:.1f}"
                draw.text((px - 8, ruler_y_base - 30), lbl, fill=(245, 245, 250, 255), font=font_bold)
            else:
                # Minor grid line over board (drawn onto grid_layer)
                draw_grid.line([(px, by_offset), (px, by_offset + bh_px)], fill=(90, 105, 125, 30), width=1)
                # Minor tick in top ruler
                draw.line([(px, ruler_y_base - 7), (px, ruler_y_base)], fill=(160, 165, 175, 200), width=1)

            curr_mm += grid_minor_mm

        # 3. Grid Lines & Ticks (Y Axis / Left Ruler)
        curr_mm = 0.0
        while curr_mm <= h_mm + 0.001:
            py = by_offset + curr_mm * scale_y
            is_major = (round(curr_mm * 100) % round(grid_major_mm * 100) == 0) or abs(curr_mm - h_mm) < 0.01

            if is_major:
                # Major grid line over board (drawn onto grid_layer)
                draw_grid.line([(bx_offset, py), (bx_offset + bw_px, py)], fill=(0, 225, 255, 140), width=1)
                # Major tick in left ruler
                draw.line([(ruler_x_base - 14, py), (ruler_x_base, py)], fill=(255, 255, 255, 255), width=2)
                # Coordinate label
                coord_val = curr_mm if origin_mode == "relative" else (orig_y0 + curr_mm)
                lbl = f"{int(coord_val)}" if float(coord_val).is_integer() else f"{coord_val:.1f}"
                draw.text((ruler_x_base - 40, py - 7), lbl, fill=(245, 245, 250, 255), font=font_bold)
            else:
                # Minor grid line over board (drawn onto grid_layer)
                draw_grid.line([(bx_offset, py), (bx_offset + bw_px, py)], fill=(90, 105, 125, 30), width=1)
                # Minor tick in left ruler
                draw.line([(ruler_x_base - 7, py), (ruler_x_base, py)], fill=(160, 165, 175, 200), width=1)

            curr_mm += grid_minor_mm

        # 4. Mask out / clear grid lines within component bounding boxes (with 1-2px padding)
        # Components, pads, and silkscreen text float cleanly ABOVE the grid lines!
        masked_components_count = 0
        if pcb_path and os.path.exists(pcb_path):
            comp_boxes = self.extract_component_bounding_boxes(pcb_path, side=side)
            masked_components_count = len(comp_boxes)
            padding_px = 2
            for x0, y0, x1, y1 in comp_boxes:
                if side == "bottom":
                    px0 = bx_offset + (orig_x0 + w_mm - x1) * scale_x
                    px1 = bx_offset + (orig_x0 + w_mm - x0) * scale_x
                else:
                    px0 = bx_offset + (x0 - orig_x0) * scale_x
                    px1 = bx_offset + (x1 - orig_x0) * scale_x
                py0 = by_offset + (y0 - orig_y0) * scale_y
                py1 = by_offset + (y1 - orig_y0) * scale_y

                min_px = min(px0, px1) - padding_px
                max_px = max(px0, px1) + padding_px
                min_py = min(py0, py1) - padding_px
                max_py = max(py0, py1) + padding_px

                draw_grid.rectangle([(min_px, min_py), (max_px, max_py)], fill=(0, 0, 0, 0))

        # 5. Composite masked grid layer onto canvas
        canvas.alpha_composite(grid_layer)

        # 6. Overlay Ratsnest / Airwires (floats cleanly on top of grid lines and components)
        rats_mode = self._normalize_ratsnest_mode(show_ratsnest)
        ratsnest_stats = {
            "enabled": (rats_mode != "none"),
            "mode": rats_mode,
            "nets_count": 0,
            "airwires_count": 0,
            "pads_count": 0,
            "unrouted_nets_count": 0,
            "total_tracks": 0
        }
        if rats_mode != "none" and pcb_path:
            ratsnest_stats = self.draw_ratsnest(
                canvas=canvas,
                pcb_path=pcb_path,
                board_dims=board_dims,
                bx_offset=bx_offset,
                by_offset=by_offset,
                scale_x=scale_x,
                scale_y=scale_y,
                side=side,
                ratsnest_mode=rats_mode
            )

        # 7. Header Banner
        draw.rectangle([(0, 0), (canvas_w, header_height)], fill=(18, 20, 24, 255))
        ratsnest_tag = ""
        if ratsnest_stats.get("enabled", False) and ratsnest_stats.get("airwires_count", 0) > 0:
            ratsnest_tag = f" | Ratsnest: {ratsnest_stats['airwires_count']} wires"
        header_text = (
            f"RayLab Multimodal PCB Grid | Size: {w_mm:.2f} × {h_mm:.2f} mm | "
            f"Grid: Minor {grid_minor_mm}mm, Major {grid_major_mm}mm | "
            f"Side: {side.upper()} | KiCad Origin: ({orig_x0:.2f}, {orig_y0:.2f}) mm{ratsnest_tag}"
        )
        draw.text((16, 8), header_text, fill=(235, 235, 240, 255), font=font_header)

        # 8. Highlight Board Outline Perimeter
        draw.rectangle(
            [(bx_offset, by_offset), (bx_offset + bw_px, by_offset + bh_px)],
            outline=(0, 255, 255, 220),
            width=2
        )

        # 9. Save final composite image
        os.makedirs(os.path.dirname(os.path.abspath(output_png_path)), exist_ok=True)
        canvas.save(output_png_path, "PNG")

        return {
            "status": "success",
            "output_path": output_png_path,
            "dimensions_px": f"{canvas_w}x{canvas_h}",
            "board_size_mm": f"{w_mm:.2f}x{h_mm:.2f}",
            "scale_px_per_mm": round(scale_x, 3),
            "grid_minor_mm": grid_minor_mm,
            "grid_major_mm": grid_major_mm,
            "side": side,
            "components_masked": masked_components_count,
            "ratsnest": ratsnest_stats
        }

    def _load_font(self, size: int, bold: bool = False) -> ImageFont.ImageFont:
        """Loads system TrueType font with fallbacks."""
        if not PIL_AVAILABLE:
            raise RuntimeError("Pillow (PIL) is required for font loading.")
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/ubuntu/UbuntuSansMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/ubuntu/UbuntuSansMono-Regular.ttf",
        ]
        for p in candidates:
            if os.path.exists(p):
                try:
                    return ImageFont.truetype(p, size)
                except Exception:
                    pass
        return ImageFont.load_default()

    def render(
        self,
        pcb_path: str,
        output_path: Optional[str] = None,
        side: str = "top",
        preset: str = "smd",
        grid_minor: Optional[float] = None,
        grid_major: Optional[float] = None,
        width: int = 1600,
        height: int = 1200,
        quality: str = "basic",
        crop_padding: int = 20,
        do_crop: bool = True,
        origin_mode: str = "relative",
        show_ratsnest: Union[bool, str] = "auto"
    ) -> Dict[str, Any]:
        """
        Executes end-to-end grid rendering workflow.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        # Resolve grid spacings from preset or overrides
        if preset == "tht":
            # DIY Through-hole (100 mil minor, 500 mil major)
            def_minor = 2.54
            def_major = 12.7
        else:
            # SMD / Standard / Mixed (1.0 mm minor, 5.0 mm major)
            def_minor = 1.0
            def_major = 5.0

        minor_mm = grid_minor if grid_minor is not None else def_minor
        major_mm = grid_major if grid_major is not None else def_major

        if output_path is None:
            base_dir = os.path.dirname(os.path.abspath(pcb_path))
            base_name = os.path.splitext(os.path.basename(pcb_path))[0]
            output_path = os.path.join(base_dir, f"{base_name}_{side}_grid.png")

        # Step A: Extract Board Dimensions
        board_dims = self.get_board_dimensions(pcb_path)

        # Step B: Render 3D Orthographic View via kicad-cli
        temp_render_png = f"/tmp/{os.path.basename(pcb_path)}_{side}_raw.png"
        self.render_base_image(
            pcb_path=pcb_path,
            temp_png=temp_render_png,
            side=side,
            width=width,
            height=height,
            quality=quality
        )

        # Step C: Overlay Grid and Rulers
        result = self.overlay_grid_and_rulers(
            base_png_path=temp_render_png,
            output_png_path=output_path,
            board_dims=board_dims,
            grid_minor_mm=minor_mm,
            grid_major_mm=major_mm,
            side=side,
            crop_padding=crop_padding,
            do_crop=do_crop,
            origin_mode=origin_mode,
            pcb_path=pcb_path,
            show_ratsnest=show_ratsnest
        )

        # Cleanup temp raw render
        if os.path.exists(temp_render_png):
            try:
                os.remove(temp_render_png)
            except Exception:
                pass

        return result


def render_pcb_with_grid(
    pcb_path: str,
    output_path: Optional[str] = None,
    side: str = "top",
    preset: str = "smd",
    grid_minor: Optional[float] = None,
    grid_major: Optional[float] = None,
    origin_mode: str = "relative",
    quality: str = "basic",
    width: int = 1600,
    height: int = 1200,
    crop_padding: int = 40,
    do_crop: bool = True,
    kicad_cli_path: str = "kicad-cli",
    show_ratsnest: Union[bool, str] = "auto"
) -> Dict[str, Any]:
    """
    Clean functional entry point to render a KiCad board with grid & ruler overlay.

    :param pcb_path: Path to the .kicad_pcb file
    :param output_path: Destination PNG path (default: <pcb_name>_<side>_grid.png)
    :param side: 'top' or 'bottom'
    :param preset: 'smd' (1.0/5.0mm) or 'tht' (2.54/12.7mm)
    :param grid_minor: Override minor grid spacing in mm
    :param grid_major: Override major grid spacing in mm
    :param origin_mode: 'relative' (top-left board origin) or 'absolute' (KiCad coordinates)
    :param quality: 'basic' or 'high'
    :param width: Render viewport width
    :param height: Render viewport height
    :param crop_padding: Padding around board edge in pixels
    :param do_crop: Whether to crop viewport to board bounds
    :param kicad_cli_path: Path to kicad-cli binary
    :param show_ratsnest: 'auto' (unrouted-only if tracks exist, all if 0 tracks), 'all', or 'none'/False (default: 'auto')
    :return: Dict containing rendering results and metadata
    """
    renderer = KiCadGridRenderer(kicad_cli_path=kicad_cli_path)
    return renderer.render(
        pcb_path=pcb_path,
        output_path=output_path,
        side=side,
        preset=preset,
        grid_minor=grid_minor,
        grid_major=grid_major,
        origin_mode=origin_mode,
        quality=quality,
        width=width,
        height=height,
        crop_padding=crop_padding,
        do_crop=do_crop,
        show_ratsnest=show_ratsnest
    )


__all__ = ["KiCadGridRenderer", "render_pcb_with_grid"]


def main():
    parser = argparse.ArgumentParser(
        description="RayLab KiCad PCB Multimodal Grid & Ruler Overlay Renderer"
    )
    parser.add_argument("pcb_file", help="Path to KiCad board file (.kicad_pcb)")
    parser.add_argument("-o", "--output", help="Output PNG path (default: <pcb_name>_<side>_grid.png)")
    parser.add_argument("--side", choices=["top", "bottom"], default="top", help="Side to render (top or bottom)")
    parser.add_argument("--preset", choices=["smd", "tht", "mixed"], default="smd",
                        help="Grid preset: 'smd'/'mixed' (1.0mm/5.0mm) or 'tht' (2.54mm/12.7mm)")
    parser.add_argument("--grid-minor", type=float, help="Override minor grid spacing in mm")
    parser.add_argument("--grid-major", type=float, help="Override major grid spacing in mm")
    parser.add_argument("--origin", choices=["relative", "absolute"], default="relative",
                        help="Ruler coordinate origin ('relative' from top-left, or 'absolute' KiCad origin)")
    parser.add_argument("--ratsnest", dest="show_ratsnest", nargs="?", const="auto", default="auto",
                        choices=["auto", "all", "none"],
                        help="Ratsnest mode: 'auto' (unrouted-only if tracks exist, all if unrouted board), 'all', or 'none'. Default: auto")
    parser.add_argument("--no-ratsnest", dest="show_ratsnest", action="store_const", const="none",
                        help="Disable Ratsnest / Airwires overlay")
    parser.add_argument("--quality", choices=["basic", "high"], default="basic", help="Render quality")
    parser.add_argument("--width", type=int, default=1600, help="Render viewport width")
    parser.add_argument("--height", type=int, default=1200, help="Render viewport height")
    parser.add_argument("--no-crop", action="store_true", help="Do not crop viewport around board outline")
    parser.add_argument("--json", action="store_true", help="Print result summary as JSON")

    args = parser.parse_args()

    renderer = KiCadGridRenderer()
    try:
        res = renderer.render(
            pcb_path=args.pcb_file,
            output_path=args.output,
            side=args.side,
            preset=args.preset,
            grid_minor=args.grid_minor,
            grid_major=args.grid_major,
            width=args.width,
            height=args.height,
            quality=args.quality,
            do_crop=not args.no_crop,
            origin_mode=args.origin,
            show_ratsnest=args.show_ratsnest
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[SUCCESS] Grid rendered: {res['output_path']}")
            print(f"  Board size: {res['board_size_mm']} mm | Scale: {res['scale_px_per_mm']} px/mm")
            print(f"  Grid: Minor {res['grid_minor_mm']} mm | Major {res['grid_major_mm']} mm")
            print(f"  Resolution: {res['dimensions_px']} px")
            if res.get("ratsnest", {}).get("enabled"):
                r_stat = res["ratsnest"]
                if r_stat.get("airwires_count", 0) > 0:
                    print(f"  Ratsnest ({r_stat.get('mode', 'auto')}): {r_stat['airwires_count']} airwires across {r_stat['nets_count']} unrouted nets")
                else:
                    print(f"  Ratsnest ({r_stat.get('mode', 'auto')}): 0 airwires (all nets 100% routed! Clean copper)")
    except Exception as e:
        sys.stderr.write(f"[ERROR] {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
