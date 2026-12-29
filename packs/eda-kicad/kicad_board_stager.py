#!/usr/bin/env python3
"""
kicad_board_stager.py - Safe Headless Component Staging & Grid Layout for KiCad PCB.
Part of the RayLab EDA & KiCad Hardware Tool Suite (Tool #6).

Provides automated, headless component staging:
- Reads or initializes a KiCad board (.kicad_pcb).
- Resolves footprints from standard system libraries, local project libraries, or ComponentHub.
- Parses components directly from KiCad schematic files (.kicad_sch).
- Organizes footprints into clean, non-overlapping shelves/grids outside the board boundary
  (e.g., above board edge at Y < 0) with guaranteed safe clearance.
- Detects bounding box collisions and verifies zero footprint overlap.
"""

import os
import sys
import re
import glob
import json
import argparse
from typing import List, Dict, Any, Optional, Tuple

# Import pcbnew safely via kicad_runtime (prevents Python 3.14 ABI segfault)
try:
    from .kicad_runtime import safe_import_pcbnew, find_kicad_python
except (ImportError, ValueError):
    try:
        from kicad_runtime import safe_import_pcbnew, find_kicad_python
    except ImportError:
        def safe_import_pcbnew(suppress_stderr: bool = True):
            return (None, False)
        def find_kicad_python() -> Optional[str]:
            return None

pcbnew, HAS_PCBNEW = safe_import_pcbnew()

# Import ComponentHub if available
try:
    EDA_DIR = os.path.dirname(os.path.abspath(__file__))
    if EDA_DIR not in sys.path:
        sys.path.insert(0, EDA_DIR)
    from kicad_component_hub import ComponentHub
    HAS_COMPONENT_HUB = True
except Exception:
    HAS_COMPONENT_HUB = False


def natural_sort_key(s: str):
    """Natural sorting key for strings containing numbers (e.g., R1, R2, R10)."""
    return [
        int(text) if text.isdigit() else text.lower()
        for text in re.split(r'(\d+)', str(s))
    ]


def parse_footprint_spec(spec: str) -> Dict[str, str]:
    """
    Parses a footprint specification string.
    Supported formats:
      - "R1:Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
      - "R1:10k:Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
      - "R1=10k:Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
      - "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
      - "R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
    """
    spec = spec.strip()
    parts = spec.split(":")
    ref = ""
    val = ""
    fp_id = ""

    if len(parts) == 1:
        fp_id = parts[0]
    elif len(parts) == 2:
        # Check if first part looks like a library name or a reference
        first = parts[0]
        if first.endswith(".pretty") or os.path.isdir(f"/usr/share/kicad/footprints/{first}.pretty"):
            fp_id = f"{parts[0]}:{parts[1]}"
        else:
            ref = first
            fp_id = parts[1]
    elif len(parts) == 3:
        # Ref:Lib:Footprint
        ref_part = parts[0]
        if "=" in ref_part:
            ref, val = ref_part.split("=", 1)
        else:
            ref = ref_part
        fp_id = f"{parts[1]}:{parts[2]}"
    elif len(parts) >= 4:
        # Ref:Value:Lib:Footprint
        ref = parts[0]
        val = parts[1]
        fp_id = f"{parts[2]}:{parts[3]}"

    return {
        "reference": ref,
        "value": val,
        "footprint": fp_id
    }


def parse_fp_lib_table(table_path: str, prj_dir: str) -> Dict[str, str]:
    """Parses a KiCad fp-lib-table file and returns a mapping from nickname to .pretty path."""
    mapping = {}
    if not os.path.exists(table_path):
        return mapping

    try:
        with open(table_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()

        # Match (lib (name "...") (type "...") (uri "...") ...)
        pattern = re.compile(
            r'\(lib\s+\(name\s+\"([^\"]+)\"\)[\s\S]*?\(uri\s+\"([^\"]+)\"\)',
            re.MULTILINE
        )
        for m in pattern.finditer(content):
            name = m.group(1)
            uri = m.group(2)
            # Expand ${KIPRJMOD}
            uri = uri.replace("${KIPRJMOD}", prj_dir)
            # Expand standard env vars if set
            for env_var in ["KICAD10_FOOTPRINT_DIR", "KICAD9_FOOTPRINT_DIR", "KICAD8_FOOTPRINT_DIR", "KICAD7_FOOTPRINT_DIR", "KICAD6_FOOTPRINT_DIR", "KISYSMOD"]:
                if env_var in os.environ:
                    uri = uri.replace(f"${{{env_var}}}", os.environ[env_var])
            mapping[name] = uri
    except Exception:
        pass

    return mapping


def parse_schematic_file(sch_path: str) -> List[Dict[str, str]]:
    """
    Parses placed symbol components from a KiCad 6+ .kicad_sch file.
    Extracts Reference, Value, Footprint, and LibId for non-power symbols.
    """
    if not os.path.exists(sch_path):
        raise FileNotFoundError(f"Schematic file not found: {sch_path}")

    with open(sch_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()

    components = []
    i = 0
    n = len(text)
    while i < n:
        idx = text.find("(symbol", i)
        if idx == -1:
            break
        # Match balanced parentheses for the symbol block
        depth = 0
        in_str = False
        escape = False
        end = -1
        for j in range(idx, n):
            c = text[j]
            if escape:
                escape = False
                continue
            if c == "\\":
                escape = True
                continue
            if c == '"':
                in_str = not in_str
                continue
            if not in_str:
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
        if end != -1:
            block = text[idx:end + 1]
            if "(lib_id " in block:
                ref_m = re.search(r'\(property\s+\"Reference\"\s+\"([^\"]+)\"', block)
                val_m = re.search(r'\(property\s+\"Value\"\s+\"([^\"]*)\"', block)
                fp_m = re.search(r'\(property\s+\"Footprint\"\s+\"([^\"]*)\"', block)
                lib_m = re.search(r'\(lib_id\s+\"([^\"]+)\"', block)
                if ref_m:
                    ref = ref_m.group(1).strip()
                    # Skip power symbols and sheet title symbols
                    if not ref.startswith("#"):
                        components.append({
                            "reference": ref,
                            "value": val_m.group(1).strip() if val_m else "",
                            "footprint": fp_m.group(1).strip() if fp_m else "",
                            "lib_id": lib_m.group(1).strip() if lib_m else ""
                        })
            i = end + 1
        else:
            i = idx + 7

    # Remove duplicates if any (e.g. multi-unit symbols on same reference)
    seen_refs = set()
    unique_comps = []
    for c in components:
        if c["reference"] not in seen_refs:
            seen_refs.add(c["reference"])
            unique_comps.append(c)

    # Sort naturally by reference
    unique_comps.sort(key=lambda c: natural_sort_key(c["reference"]))
    return unique_comps


class BoardStager:
    """Headless KiCad PCB Component Stager & Collision-Free Layout Manager."""

    def __init__(self, kicad_cli_path: str = "kicad-cli"):
        if not HAS_PCBNEW:
            raise RuntimeError(
                "pcbnew Python library is not available in this interpreter. "
                "Run via $HOME/.gemini/scripts/catalyst/eda/bin/kicad-py (compile from bin/kicad_py_launcher.c)."
            )
        self.kicad_cli = kicad_cli_path
        self._hub = None
        self._custom_mappings: Dict[str, str] = {}
        self._project_dirs: List[str] = []

    def _get_hub(self) -> Optional[Any]:
        if self._hub is None and HAS_COMPONENT_HUB:
            try:
                self._hub = ComponentHub()
            except Exception:
                pass
        return self._hub

    def load_project_libraries(self, base_dir: str):
        """Discovers local project footprint libraries (.pretty folders & fp-lib-table)."""
        base_dir = os.path.abspath(base_dir)
        if base_dir not in self._project_dirs:
            self._project_dirs.append(base_dir)

        fp_table = os.path.join(base_dir, "fp-lib-table")
        if os.path.exists(fp_table):
            self._custom_mappings.update(parse_fp_lib_table(fp_table, base_dir))

        # Check subdirectories for .pretty
        if os.path.exists(base_dir) and os.path.isdir(base_dir):
            for entry in os.listdir(base_dir):
                full = os.path.join(base_dir, entry)
                if entry.endswith(".pretty") and os.path.isdir(full):
                    nick = entry[:-7]
                    self._custom_mappings[nick] = full
                    self._custom_mappings[entry] = full
                    if entry == "footprints.pretty":
                        # If project has footprints.pretty, also map project folder name or default
                        prj_nick = os.path.basename(base_dir)
                        self._custom_mappings[prj_nick] = full
                        if "_" in prj_nick:
                            # e.g. push_pull_12v -> push_pull
                            self._custom_mappings[prj_nick.rsplit("_", 1)[0]] = full

    def load_or_create_board(
        self,
        pcb_path: str,
        width_mm: float = 100.0,
        height_mm: float = 80.0,
        create_if_missing: bool = True
    ) -> Any:
        """Loads an existing .kicad_pcb or initializes a new board with Edge.Cuts."""
        if os.path.exists(pcb_path):
            board = pcbnew.LoadBoard(pcb_path)
            self.load_project_libraries(os.path.dirname(os.path.abspath(pcb_path)))
            return board

        if not create_if_missing:
            raise FileNotFoundError(f"Board file not found: {pcb_path}")

        # Create new board
        board = pcbnew.BOARD()
        self.load_project_libraries(os.path.dirname(os.path.abspath(pcb_path)))

        # Add Edge.Cuts boundary rectangle
        rect = pcbnew.PCB_SHAPE(board)
        rect.SetShape(pcbnew.SHAPE_T_RECT)
        rect.SetLayer(pcbnew.Edge_Cuts)
        rect.SetFilled(False)
        rect.SetWidth(pcbnew.FromMM(0.15))
        rect.SetStart(pcbnew.VECTOR2I(0, 0))
        rect.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(width_mm), pcbnew.FromMM(height_mm)))
        board.Add(rect)

        return board

    def resolve_footprint(self, footprint_id: str, extra_search_dirs: Optional[List[str]] = None) -> Tuple[str, str]:
        """
        Resolves footprint ID into (pretty_path, footprint_name).
        E.g.: "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
        """
        footprint_id = footprint_id.strip()
        if ":" in footprint_id:
            lib_nick, fp_name = footprint_id.split(":", 1)
        else:
            lib_nick, fp_name = "", footprint_id

        # 1. Check custom project mappings
        if lib_nick and lib_nick in self._custom_mappings:
            pretty_dir = self._custom_mappings[lib_nick]
            mod_file = os.path.join(pretty_dir, f"{fp_name}.kicad_mod")
            if os.path.exists(mod_file) or os.path.isdir(pretty_dir):
                return pretty_dir, fp_name

        # 2. Check standard KiCad footprint search paths
        search_dirs = [
            "/usr/share/kicad/footprints",
            os.environ.get("KICAD10_FOOTPRINT_DIR", ""),
            os.environ.get("KICAD9_FOOTPRINT_DIR", ""),
            os.environ.get("KICAD8_FOOTPRINT_DIR", ""),
            os.environ.get("KICAD7_FOOTPRINT_DIR", ""),
            os.environ.get("KICAD6_FOOTPRINT_DIR", "")
        ]
        if extra_search_dirs:
            search_dirs = extra_search_dirs + search_dirs

        if lib_nick:
            for base in search_dirs:
                if not base or not os.path.isdir(base):
                    continue
                pretty_dir = os.path.join(base, f"{lib_nick}.pretty")
                if os.path.isdir(pretty_dir):
                    mod_file = os.path.join(pretty_dir, f"{fp_name}.kicad_mod")
                    if os.path.exists(mod_file):
                        return pretty_dir, fp_name
                    # Return dir even if exact mod file check fails (pcbnew plugin might resolve)
                    return pretty_dir, fp_name

        # 3. Fallback: Search via ComponentHub
        hub = self._get_hub()
        if hub:
            try:
                conn = hub.get_connection()
                cur = conn.cursor()
                if lib_nick:
                    cur.execute("SELECT lib_name, name FROM footprints WHERE lib_name = ? AND name = ?", (lib_nick, fp_name))
                else:
                    cur.execute("SELECT lib_name, name FROM footprints WHERE name = ?", (fp_name,))
                row = cur.fetchone()
                if row:
                    found_lib, found_name = row[0], row[1]
                    for base in search_dirs:
                        if base and os.path.isdir(base):
                            candidate = os.path.join(base, f"{found_lib}.pretty")
                            if os.path.isdir(candidate):
                                return candidate, found_name
            except Exception:
                pass

        # 4. Fallback: Search all .pretty directories in search paths
        for base in search_dirs:
            if not base or not os.path.isdir(base):
                continue
            pattern = os.path.join(base, "*.pretty", f"{fp_name}.kicad_mod")
            matches = glob.glob(pattern)
            if matches:
                pretty_dir = os.path.dirname(matches[0])
                return pretty_dir, fp_name

        # 5. Fallback return default guess
        default_dir = f"/usr/share/kicad/footprints/{lib_nick}.pretty" if lib_nick else "/usr/share/kicad/footprints"
        return default_dir, fp_name

    def load_footprint(
        self,
        footprint_id: str,
        reference: str,
        value: str = "",
        extra_search_dirs: Optional[List[str]] = None
    ) -> Any:
        """Loads a footprint using pcbnew.FootprintLoad and sets reference/value."""
        pretty_dir, fp_name = self.resolve_footprint(footprint_id, extra_search_dirs)
        fp = pcbnew.FootprintLoad(pretty_dir, fp_name)
        if fp is None:
            raise RuntimeError(
                f"Failed to load footprint '{fp_name}' from '{pretty_dir}' (id: '{footprint_id}')"
            )

        if reference:
            fp.SetReference(reference)
        if value:
            fp.SetValue(value)

        return fp

    def get_board_bounds(self, board: Any) -> Tuple[float, float, float, float]:
        """Returns (min_x, min_y, max_x, max_y) in millimeters."""
        edge_bbox = board.GetBoardEdgesBoundingBox()
        if edge_bbox.GetWidth() > 0 and edge_bbox.GetHeight() > 0:
            min_x = pcbnew.ToMM(edge_bbox.GetLeft())
            min_y = pcbnew.ToMM(edge_bbox.GetTop())
            max_x = pcbnew.ToMM(edge_bbox.GetRight())
            max_y = pcbnew.ToMM(edge_bbox.GetBottom())
            return min_x, min_y, max_x, max_y

        # Fallback to general bounding box or default (0, 0, 100, 80)
        bbox = board.GetBoundingBox()
        if bbox.GetWidth() > 0 and bbox.GetHeight() > 0:
            return (
                pcbnew.ToMM(bbox.GetLeft()),
                pcbnew.ToMM(bbox.GetTop()),
                pcbnew.ToMM(bbox.GetRight()),
                pcbnew.ToMM(bbox.GetBottom())
            )
        return 0.0, 0.0, 100.0, 80.0

    def stage_components(
        self,
        board: Any,
        components: Optional[List[Dict[str, str]]] = None,
        clearance_mm: float = 5.0,
        direction: str = "above",
        max_row_width_mm: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Stages components outside the board in a clean, non-overlapping grid/shelf layout.
        Guarantees safe clearance between footprints and from board boundaries.
        """
        direction = direction.lower().strip()
        if direction not in ["above", "below", "left", "right"]:
            direction = "above"

        # Load or locate footprints
        active_fps = []
        auto_ref_idx = 1

        if components:
            for comp in components:
                ref = comp.get("reference", "").strip()
                val = comp.get("value", "").strip()
                fp_id = comp.get("footprint", "").strip()

                if not ref:
                    ref = f"FP{auto_ref_idx}"
                    auto_ref_idx += 1

                # Check if footprint already exists on board
                existing_fp = board.FindFootprintByReference(ref)
                if existing_fp:
                    if val and not existing_fp.GetValue():
                        existing_fp.SetValue(val)
                    active_fps.append(existing_fp)
                else:
                    if not fp_id:
                        continue
                    fp = self.load_footprint(fp_id, ref, val)
                    board.Add(fp)
                    active_fps.append(fp)
        else:
            # Stage all footprints currently on board
            for fp in board.GetFootprints():
                active_fps.append(fp)

        if not active_fps:
            return {
                "status": "warning",
                "message": "No footprints to stage.",
                "staged_count": 0,
                "staged_footprints": []
            }

        # Sort naturally by reference
        active_fps.sort(key=lambda fp: natural_sort_key(fp.GetReference()))

        # Board edge boundaries
        min_x_mm, min_y_mm, max_x_mm, max_y_mm = self.get_board_bounds(board)
        board_w_mm = max_x_mm - min_x_mm
        board_h_mm = max_y_mm - min_y_mm

        clearance_nm = pcbnew.FromMM(clearance_mm)
        board_edge_bbox = board.GetBoardEdgesBoundingBox()

        # Compute dimensions of each footprint
        fp_items = []
        for fp in active_fps:
            bbox = fp.GetBoundingBox()
            fp_items.append({
                "fp": fp,
                "ref": fp.GetReference(),
                "w": bbox.GetWidth(),
                "h": bbox.GetHeight()
            })

        staged_records = []

        if direction == "above":
            row_limit_nm = pcbnew.FromMM(max_row_width_mm) if max_row_width_mm else max(board_edge_bbox.GetWidth(), pcbnew.FromMM(120.0))
            x_start_nm = board_edge_bbox.GetLeft()
            shelf_bottom_nm = board_edge_bbox.GetTop() - clearance_nm

            # Shelf packing
            rows = []
            cur_row = []
            cur_w = 0
            for item in fp_items:
                if cur_row and (cur_w + clearance_nm + item["w"] > row_limit_nm):
                    rows.append(cur_row)
                    cur_row = [item]
                    cur_w = item["w"]
                else:
                    if cur_row:
                        cur_w += clearance_nm
                    cur_row.append(item)
                    cur_w += item["w"]
            if cur_row:
                rows.append(cur_row)

            # Place rows going upwards (negative Y)
            for row in rows:
                row_h = max(it["h"] for it in row)
                shelf_top_nm = shelf_bottom_nm - row_h
                cur_x_nm = x_start_nm
                for it in row:
                    fp = it["fp"]
                    target_box_x = cur_x_nm
                    target_box_y = shelf_bottom_nm - it["h"]

                    cur_pos = fp.GetPosition()
                    cur_bbox = fp.GetBoundingBox()
                    offset_x = cur_pos.x - cur_bbox.GetX()
                    offset_y = cur_pos.y - cur_bbox.GetY()

                    fp.SetPosition(pcbnew.VECTOR2I(target_box_x + offset_x, target_box_y + offset_y))
                    placed_bbox = fp.GetBoundingBox()
                    staged_records.append({
                        "reference": it["ref"],
                        "pos_x_mm": round(pcbnew.ToMM(fp.GetPosition().x), 2),
                        "pos_y_mm": round(pcbnew.ToMM(fp.GetPosition().y), 2),
                        "bbox_x_mm": round(pcbnew.ToMM(placed_bbox.GetX()), 2),
                        "bbox_y_mm": round(pcbnew.ToMM(placed_bbox.GetY()), 2),
                        "bbox_w_mm": round(pcbnew.ToMM(placed_bbox.GetWidth()), 2),
                        "bbox_h_mm": round(pcbnew.ToMM(placed_bbox.GetHeight()), 2)
                    })
                    cur_x_nm += it["w"] + clearance_nm
                shelf_bottom_nm = shelf_top_nm - clearance_nm

        elif direction == "below":
            row_limit_nm = pcbnew.FromMM(max_row_width_mm) if max_row_width_mm else max(board_edge_bbox.GetWidth(), pcbnew.FromMM(120.0))
            x_start_nm = board_edge_bbox.GetLeft()
            shelf_top_nm = board_edge_bbox.GetBottom() + clearance_nm

            rows = []
            cur_row = []
            cur_w = 0
            for item in fp_items:
                if cur_row and (cur_w + clearance_nm + item["w"] > row_limit_nm):
                    rows.append(cur_row)
                    cur_row = [item]
                    cur_w = item["w"]
                else:
                    if cur_row:
                        cur_w += clearance_nm
                    cur_row.append(item)
                    cur_w += item["w"]
            if cur_row:
                rows.append(cur_row)

            for row in rows:
                row_h = max(it["h"] for it in row)
                cur_x_nm = x_start_nm
                for it in row:
                    fp = it["fp"]
                    target_box_x = cur_x_nm
                    target_box_y = shelf_top_nm

                    cur_pos = fp.GetPosition()
                    cur_bbox = fp.GetBoundingBox()
                    offset_x = cur_pos.x - cur_bbox.GetX()
                    offset_y = cur_pos.y - cur_bbox.GetY()

                    fp.SetPosition(pcbnew.VECTOR2I(target_box_x + offset_x, target_box_y + offset_y))
                    placed_bbox = fp.GetBoundingBox()
                    staged_records.append({
                        "reference": it["ref"],
                        "pos_x_mm": round(pcbnew.ToMM(fp.GetPosition().x), 2),
                        "pos_y_mm": round(pcbnew.ToMM(fp.GetPosition().y), 2),
                        "bbox_x_mm": round(pcbnew.ToMM(placed_bbox.GetX()), 2),
                        "bbox_y_mm": round(pcbnew.ToMM(placed_bbox.GetY()), 2),
                        "bbox_w_mm": round(pcbnew.ToMM(placed_bbox.GetWidth()), 2),
                        "bbox_h_mm": round(pcbnew.ToMM(placed_bbox.GetHeight()), 2)
                    })
                    cur_x_nm += it["w"] + clearance_nm
                shelf_top_nm += row_h + clearance_nm

        elif direction == "left":
            col_limit_nm = pcbnew.FromMM(max_row_width_mm) if max_row_width_mm else max(board_edge_bbox.GetHeight(), pcbnew.FromMM(100.0))
            y_start_nm = board_edge_bbox.GetTop()
            shelf_right_nm = board_edge_bbox.GetLeft() - clearance_nm

            cols = []
            cur_col = []
            cur_h = 0
            for item in fp_items:
                if cur_col and (cur_h + clearance_nm + item["h"] > col_limit_nm):
                    cols.append(cur_col)
                    cur_col = [item]
                    cur_h = item["h"]
                else:
                    if cur_col:
                        cur_h += clearance_nm
                    cur_col.append(item)
                    cur_h += item["h"]
            if cur_col:
                cols.append(cur_col)

            for col in cols:
                col_w = max(it["w"] for it in col)
                shelf_left_nm = shelf_right_nm - col_w
                cur_y_nm = y_start_nm
                for it in col:
                    fp = it["fp"]
                    target_box_x = shelf_left_nm
                    target_box_y = cur_y_nm

                    cur_pos = fp.GetPosition()
                    cur_bbox = fp.GetBoundingBox()
                    offset_x = cur_pos.x - cur_bbox.GetX()
                    offset_y = cur_pos.y - cur_bbox.GetY()

                    fp.SetPosition(pcbnew.VECTOR2I(target_box_x + offset_x, target_box_y + offset_y))
                    placed_bbox = fp.GetBoundingBox()
                    staged_records.append({
                        "reference": it["ref"],
                        "pos_x_mm": round(pcbnew.ToMM(fp.GetPosition().x), 2),
                        "pos_y_mm": round(pcbnew.ToMM(fp.GetPosition().y), 2),
                        "bbox_x_mm": round(pcbnew.ToMM(placed_bbox.GetX()), 2),
                        "bbox_y_mm": round(pcbnew.ToMM(placed_bbox.GetY()), 2),
                        "bbox_w_mm": round(pcbnew.ToMM(placed_bbox.GetWidth()), 2),
                        "bbox_h_mm": round(pcbnew.ToMM(placed_bbox.GetHeight()), 2)
                    })
                    cur_y_nm += it["h"] + clearance_nm
                shelf_right_nm = shelf_left_nm - clearance_nm

        elif direction == "right":
            col_limit_nm = pcbnew.FromMM(max_row_width_mm) if max_row_width_mm else max(board_edge_bbox.GetHeight(), pcbnew.FromMM(100.0))
            y_start_nm = board_edge_bbox.GetTop()
            shelf_left_nm = board_edge_bbox.GetRight() + clearance_nm

            cols = []
            cur_col = []
            cur_h = 0
            for item in fp_items:
                if cur_col and (cur_h + clearance_nm + item["h"] > col_limit_nm):
                    cols.append(cur_col)
                    cur_col = [item]
                    cur_h = item["h"]
                else:
                    if cur_col:
                        cur_h += clearance_nm
                    cur_col.append(item)
                    cur_h += item["h"]
            if cur_col:
                cols.append(cur_col)

            for col in cols:
                col_w = max(it["w"] for it in col)
                shelf_left_nm = shelf_right_nm = shelf_left_nm
                cur_y_nm = y_start_nm
                for it in col:
                    fp = it["fp"]
                    target_box_x = shelf_left_nm
                    target_box_y = cur_y_nm

                    cur_pos = fp.GetPosition()
                    cur_bbox = fp.GetBoundingBox()
                    offset_x = cur_pos.x - cur_bbox.GetX()
                    offset_y = cur_pos.y - cur_bbox.GetY()

                    fp.SetPosition(pcbnew.VECTOR2I(target_box_x + offset_x, target_box_y + offset_y))
                    placed_bbox = fp.GetBoundingBox()
                    staged_records.append({
                        "reference": it["ref"],
                        "pos_x_mm": round(pcbnew.ToMM(fp.GetPosition().x), 2),
                        "pos_y_mm": round(pcbnew.ToMM(fp.GetPosition().y), 2),
                        "bbox_x_mm": round(pcbnew.ToMM(placed_bbox.GetX()), 2),
                        "bbox_y_mm": round(pcbnew.ToMM(placed_bbox.GetY()), 2),
                        "bbox_w_mm": round(pcbnew.ToMM(placed_bbox.GetWidth()), 2),
                        "bbox_h_mm": round(pcbnew.ToMM(placed_bbox.GetHeight()), 2)
                    })
                    cur_y_nm += it["h"] + clearance_nm
                shelf_left_nm += col_w + clearance_nm

        # Overall bounds of staged components
        all_x = [r["bbox_x_mm"] for r in staged_records] + [r["bbox_x_mm"] + r["bbox_w_mm"] for r in staged_records]
        all_y = [r["bbox_y_mm"] for r in staged_records] + [r["bbox_y_mm"] + r["bbox_h_mm"] for r in staged_records]

        staging_bounds = {
            "min_x_mm": round(min(all_x), 2) if all_x else 0.0,
            "min_y_mm": round(min(all_y), 2) if all_y else 0.0,
            "max_x_mm": round(max(all_x), 2) if all_x else 0.0,
            "max_y_mm": round(max(all_y), 2) if all_y else 0.0,
            "width_mm": round(max(all_x) - min(all_x), 2) if all_x else 0.0,
            "height_mm": round(max(all_y) - min(all_y), 2) if all_y else 0.0
        }

        return {
            "status": "success",
            "staged_count": len(staged_records),
            "direction": direction,
            "clearance_mm": clearance_mm,
            "board_bounds_mm": {
                "min_x": round(min_x_mm, 2),
                "min_y": round(min_y_mm, 2),
                "max_x": round(max_x_mm, 2),
                "max_y": round(max_y_mm, 2),
                "width": round(board_w_mm, 2),
                "height": round(board_h_mm, 2)
            },
            "staging_bounds_mm": staging_bounds,
            "staged_footprints": staged_records
        }

    def check_overlaps(
        self,
        board: Any,
        include_board_edges: bool = True,
        min_clearance_mm: float = 0.0
    ) -> Dict[str, Any]:
        """
        Detects collisions between footprints and optionally against board boundaries.
        Returns detailed collision report.
        """
        fps = list(board.GetFootprints())
        collisions = []
        clearance_nm = pcbnew.FromMM(min_clearance_mm)

        board_edge_bbox = board.GetBoardEdgesBoundingBox()
        has_board_edge = (board_edge_bbox.GetWidth() > 0 and board_edge_bbox.GetHeight() > 0)

        for i in range(len(fps)):
            fp_a = fps[i]
            ref_a = fp_a.GetReference()
            box_a = fp_a.GetBoundingBox()
            if clearance_nm > 0:
                box_a = box_a.GetInflated(clearance_nm)

            # Check overlap against other footprints
            for j in range(i + 1, len(fps)):
                fp_b = fps[j]
                ref_b = fp_b.GetReference()
                box_b = fp_b.GetBoundingBox()
                if clearance_nm > 0:
                    box_b = box_b.GetInflated(clearance_nm)

                if box_a.Intersects(box_b):
                    collisions.append({
                        "type": "footprint_overlap",
                        "ref_a": ref_a,
                        "ref_b": ref_b,
                        "pos_a_mm": (round(pcbnew.ToMM(fp_a.GetPosition().x), 2), round(pcbnew.ToMM(fp_a.GetPosition().y), 2)),
                        "pos_b_mm": (round(pcbnew.ToMM(fp_b.GetPosition().x), 2), round(pcbnew.ToMM(fp_b.GetPosition().y), 2))
                    })

            # Check overlap against board edge
            if include_board_edges and has_board_edge:
                if box_a.Intersects(board_edge_bbox):
                    collisions.append({
                        "type": "board_edge_overlap",
                        "ref_a": ref_a,
                        "ref_b": "BOARD_EDGE",
                        "pos_a_mm": (round(pcbnew.ToMM(fp_a.GetPosition().x), 2), round(pcbnew.ToMM(fp_a.GetPosition().y), 2)),
                        "pos_b_mm": "Edge_Cuts"
                    })

        return {
            "has_overlaps": len(collisions) > 0,
            "overlap_count": len(collisions),
            "collisions": collisions
        }

    def save_board(self, board: Any, output_path: str) -> bool:
        """Saves KiCad board to disk."""
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        ok = pcbnew.SaveBoard(output_path, board)
        if not ok:
            raise RuntimeError(f"pcbnew.SaveBoard failed for '{output_path}'")
        return True


def main():
    parser = argparse.ArgumentParser(
        description="RayLab EDA Board Stager: Headless KiCad PCB Component Staging & Grid Layout"
    )
    subparsers = parser.add_subparsers(dest="command", help="Subcommand to execute")

    # Command: stage
    p_stage = subparsers.add_parser("stage", help="Stage components on or outside PCB")
    p_stage.add_argument("board", help="Path to .kicad_pcb file")
    p_stage.add_argument("--footprints", nargs="*", default=[], help="Footprints (e.g. 'R1:Resistor_THT:R_Axial...')")
    p_stage.add_argument("--from-sch", dest="from_sch", default="", help="Extract components from .kicad_sch")
    p_stage.add_argument("--clearance", type=float, default=5.0, help="Clearance between components in mm (default: 5.0)")
    p_stage.add_argument("--direction", choices=["above", "below", "left", "right"], default="above", help="Staging direction (default: above)")
    p_stage.add_argument("--max-row-width", type=float, default=None, help="Maximum shelf width in mm")
    p_stage.add_argument("--width", type=float, default=100.0, help="New board width in mm if creating (default: 100.0)")
    p_stage.add_argument("--height", type=float, default=80.0, help="New board height in mm if creating (default: 80.0)")
    p_stage.add_argument("--output", default="", help="Output .kicad_pcb path (defaults to overwriting input board)")
    p_stage.add_argument("--check-overlaps", action="store_true", help="Verify zero overlaps after staging")
    p_stage.add_argument("--json", action="store_true", help="Output results in JSON format")

    # Command: check
    p_check = subparsers.add_parser("check", help="Check collisions on an existing PCB")
    p_check.add_argument("board", help="Path to .kicad_pcb file")
    p_check.add_argument("--min-clearance", type=float, default=0.0, help="Minimum clearance check in mm")
    p_check.add_argument("--json", action="store_true", help="Output results in JSON format")

    # Command: parse-sch
    p_parse = subparsers.add_parser("parse-sch", help="Inspect components in schematic")
    p_parse.add_argument("schematic", help="Path to .kicad_sch file")
    p_parse.add_argument("--json", action="store_true", help="Output results in JSON format")

    # Support shorthand: python3 kicad_board_stager.py <board.kicad_pcb> --footprints ...
    args_list = sys.argv[1:]
    if args_list and not args_list[0].startswith("-") and args_list[0] not in ["stage", "check", "parse-sch", "-h", "--help"]:
        # If first arg is a file ending with .kicad_pcb, insert 'stage'
        if args_list[0].endswith(".kicad_pcb"):
            args_list.insert(0, "stage")
        elif args_list[0].endswith(".kicad_sch"):
            args_list.insert(0, "parse-sch")

    args = parser.parse_args(args_list)

    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "parse-sch":
        comps = parse_schematic_file(args.schematic)
        if args.json:
            print(json.dumps({"count": len(comps), "components": comps}, indent=2))
        else:
            print(f"Components extracted from '{args.schematic}' ({len(comps)} total):")
            for c in comps:
                print(f"  {c['reference']:<8} {c['value']:<12} {c['footprint']}")
        return

    if not HAS_PCBNEW and os.environ.get("RAYLAB_KICAD_REEXEC") != "1":
        kicad_py = find_kicad_python()
        if kicad_py:
            env = os.environ.copy()
            env["RAYLAB_KICAD_REEXEC"] = "1"
            os.execve(kicad_py, [kicad_py, os.path.abspath(__file__), *sys.argv[1:]], env)

    stager = BoardStager()

    if args.command == "check":
        board = stager.load_or_create_board(args.board, create_if_missing=False)
        res = stager.check_overlaps(board, min_clearance_mm=args.min_clearance)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            if res["has_overlaps"]:
                print(f"❌ Collisions detected ({res['overlap_count']} collisions):")
                for col in res["collisions"]:
                    print(f"  - [{col['type']}] {col['ref_a']} <-> {col['ref_b']}")
            else:
                print(f"✅ Zero footprint collisions detected on '{args.board}'.")

    elif args.command == "stage":
        components = []
        if args.from_sch:
            stager.load_project_libraries(os.path.dirname(os.path.abspath(args.from_sch)))
            sch_comps = parse_schematic_file(args.from_sch)
            components.extend(sch_comps)

        if args.footprints:
            for spec in args.footprints:
                parsed = parse_footprint_spec(spec)
                components.append(parsed)

        board = stager.load_or_create_board(
            args.board,
            width_mm=args.width,
            height_mm=args.height,
            create_if_missing=True
        )

        stage_res = stager.stage_components(
            board=board,
            components=components if (args.from_sch or args.footprints) else None,
            clearance_mm=args.clearance,
            direction=args.direction,
            max_row_width_mm=args.max_row_width
        )

        overlap_res = None
        if args.check_overlaps:
            overlap_res = stager.check_overlaps(board, include_board_edges=True)
            stage_res["overlap_check"] = overlap_res

        out_path = args.output if args.output else args.board
        stager.save_board(board, out_path)
        stage_res["saved_to"] = out_path

        if args.json:
            print(json.dumps(stage_res, indent=2))
        else:
            print(f"✅ Successfully staged {stage_res['staged_count']} components on '{out_path}':")
            print(f"   Direction: {stage_res['direction']} | Clearance: {stage_res['clearance_mm']}mm")
            print(f"   Staging Bounding Box: {stage_res['staging_bounds_mm']['width_mm']}mm x {stage_res['staging_bounds_mm']['height_mm']}mm (Y: {stage_res['staging_bounds_mm']['min_y_mm']} to {stage_res['staging_bounds_mm']['max_y_mm']}mm)")
            if overlap_res:
                if overlap_res["has_overlaps"]:
                    print(f"   ⚠️ WARNING: {overlap_res['overlap_count']} collisions detected!")
                else:
                    print("   ✅ Zero footprint collisions verified.")


if __name__ == "__main__":
    main()
