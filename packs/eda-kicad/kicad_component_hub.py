#!/usr/bin/env python3
"""
kicad_component_hub.py - Fast indexer & resolver for KiCad symbols & footprints.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Indexes /usr/share/kicad/symbols/*.kicad_sym and /usr/share/kicad/footprints/*.pretty
into a high-performance SQLite database for sub-100ms batch resolution.
"""

import os
import sys
import re
import json
import time
import sqlite3
import glob
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Any, Optional, Tuple

DEFAULT_DB_PATH = os.environ.get(
    "KICAD_COMPONENTS_DB",
    os.path.join(os.path.expanduser("~"), ".gemini", "scripts", "catalyst", "data", "kicad_components.db")
)
DEFAULT_SYMBOLS_DIR = os.environ.get("KICAD_SYMBOLS_DIR", "/usr/share/kicad/symbols")
DEFAULT_FOOTPRINTS_DIR = os.environ.get("KICAD_FOOTPRINTS_DIR", "/usr/share/kicad/footprints")

COMMON_ALIASES = {
    "irfz44n": {
        "symbol": "Transistor_FET:IRF540N",
        "alt_symbol": "Device:Q_NMOS_GDS",
        "category": "MOSFET",
        "footprint": "Package_TO_SOT_THT:TO-220-3_Vertical",
        "description": "N-Channel Power MOSFET 55V 49A TO-220AB",
        "pins": [
            {"num": "1", "name": "G", "type": "input"},
            {"num": "2", "name": "D", "type": "passive"},
            {"num": "3", "name": "S", "type": "passive"}
        ]
    },
    "irfz44": {
        "symbol": "Transistor_FET:IRF540N",
        "alt_symbol": "Device:Q_NMOS_GDS",
        "category": "MOSFET",
        "footprint": "Package_TO_SOT_THT:TO-220-3_Vertical",
        "description": "N-Channel Power MOSFET 55V 49A TO-220AB",
        "pins": [
            {"num": "1", "name": "G", "type": "input"},
            {"num": "2", "name": "D", "type": "passive"},
            {"num": "3", "name": "S", "type": "passive"}
        ]
    },
    "irf3205": {
        "symbol": "Transistor_FET:IRF3205",
        "alt_symbol": "Device:Q_NMOS_GDS",
        "category": "MOSFET",
        "footprint": "Package_TO_SOT_THT:TO-220-3_Vertical",
        "description": "N-Channel Power MOSFET 55V 110A TO-220AB",
        "pins": [
            {"num": "1", "name": "G", "type": "input"},
            {"num": "2", "name": "D", "type": "passive"},
            {"num": "3", "name": "S", "type": "passive"}
        ]
    },
    "1n4148": {
        "symbol": "Diode:1N4148",
        "category": "Diode",
        "footprint": "Diode_THT:D_DO-35_SOD27_P7.62mm_Horizontal",
        "pins": [
            {"num": "1", "name": "K", "type": "passive"},
            {"num": "2", "name": "A", "type": "passive"}
        ]
    },
    "1n4007": {
        "symbol": "Diode:1N4007",
        "category": "Diode",
        "footprint": "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal",
        "pins": [
            {"num": "1", "name": "K", "type": "passive"},
            {"num": "2", "name": "A", "type": "passive"}
        ]
    }
}


def _parse_single_footprint(file_path: str) -> Optional[Tuple[str, str, str, str, str, int]]:
    """Helper to parse a single .kicad_mod file."""
    descr_re = re.compile(r'\(descr\s+\"([^\"]*)\"')
    tags_re = re.compile(r'\(tags\s+\"([^\"]*)\"')
    name_re = re.compile(r'\(footprint\s+\"([^\"]+)\"')

    lib = os.path.basename(os.path.dirname(file_path)).replace(".pretty", "")
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as fp:
            c = fp.read()
    except Exception:
        return None
    nm = name_re.search(c)
    name = nm.group(1) if nm else os.path.basename(file_path).replace(".kicad_mod", "")
    desc = descr_re.search(c)
    tags = tags_re.search(c)
    pads = c.count("(pad ")
    return (
        name,
        lib,
        f"{lib}:{name}",
        desc.group(1) if desc else "",
        tags.group(1) if tags else "",
        pads
    )


class ComponentHub:
    """High-performance KiCad symbol and footprint indexer and resolver."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        """Initializes ComponentHub with SQLite database path."""
        self.db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None

    def get_connection(self) -> sqlite3.Connection:
        """Returns or creates a SQLite connection with WAL mode."""
        if self._conn is None:
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        return self._conn

    def is_indexed(self) -> bool:
        """Verifies if the database is already populated with symbols and footprints."""
        if not os.path.exists(self.db_path):
            return False
        try:
            conn = self.get_connection()
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('symbols', 'footprints')")
            if cur.fetchone()[0] < 2:
                return False
            cur.execute("SELECT count(*) FROM symbols")
            return cur.fetchone()[0] > 1000
        except Exception:
            return False

    def init_schema(self, conn: sqlite3.Connection):
        """Initializes the database schema with necessary tables and indexes."""
        cur = conn.cursor()
        cur.executescript("""
            DROP TABLE IF EXISTS symbols;
            DROP TABLE IF EXISTS footprints;

            CREATE TABLE symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                lib_name TEXT NOT NULL,
                full_id TEXT NOT NULL UNIQUE,
                extends TEXT,
                description TEXT,
                keywords TEXT,
                default_footprint TEXT,
                fp_filters TEXT,
                pin_count INTEGER,
                pins_json TEXT
            );

            CREATE TABLE footprints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                lib_name TEXT NOT NULL,
                full_id TEXT NOT NULL UNIQUE,
                description TEXT,
                tags TEXT,
                pad_count INTEGER
            );

            CREATE INDEX idx_sym_name ON symbols(name COLLATE NOCASE);
            CREATE INDEX idx_sym_full_id ON symbols(full_id COLLATE NOCASE);
            CREATE INDEX idx_sym_lib ON symbols(lib_name COLLATE NOCASE);

            CREATE INDEX idx_fp_name ON footprints(name COLLATE NOCASE);
            CREATE INDEX idx_fp_full_id ON footprints(full_id COLLATE NOCASE);
            CREATE INDEX idx_fp_lib ON footprints(lib_name COLLATE NOCASE);
        """)
        conn.commit()

    def _index_symbols(self, conn: sqlite3.Connection, symbols_dir: str) -> int:
        """Parses all .kicad_sym files and inserts into symbols table."""
        sym_files = glob.glob(os.path.join(symbols_dir, "*.kicad_sym"))
        all_symbols = []
        sym_top_pattern = re.compile(
            r'^\s*\(symbol\s+\"([^\"]+)\"(?:\s+\(extends\s+\"([^\"]+)\")?',
            re.MULTILINE
        )
        prop_pattern = re.compile(r'\(property\s+\"([^\"]+)\"\s+\"([^\"]*)\"')
        pin_pattern = re.compile(
            r'\(pin\s+(\w+)\s+\w+.*?\(name\s+\"([^\"]*)\".*?\(number\s+\"([^\"]*)\"',
            re.DOTALL
        )

        for sf in sym_files:
            lib_name = os.path.basename(sf).replace(".kicad_sym", "")
            try:
                with open(sf, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception:
                continue

            all_matches = list(sym_top_pattern.finditer(content))
            top_matches = [m for m in all_matches if not re.search(r'_\d+_\d+$', m.group(1))]

            for i, m in enumerate(top_matches):
                sym_name = m.group(1)
                extends = m.group(2) or ""
                start_pos = m.start()
                end_pos = top_matches[i + 1].start() if i + 1 < len(top_matches) else len(content)
                block = content[start_pos:end_pos]

                props = dict(prop_pattern.findall(block))
                pins = [
                    {"type": pm[0], "name": pm[1], "num": pm[2]}
                    for pm in pin_pattern.findall(block)
                ]

                all_symbols.append((
                    sym_name,
                    lib_name,
                    f"{lib_name}:{sym_name}",
                    extends,
                    props.get("Description", ""),
                    props.get("ki_keywords", ""),
                    props.get("Footprint", ""),
                    props.get("ki_fp_filters", ""),
                    len(pins),
                    json.dumps(pins, ensure_ascii=False)
                ))

        cur = conn.cursor()
        cur.executemany("""
            INSERT OR REPLACE INTO symbols
            (name, lib_name, full_id, extends, description, keywords, default_footprint, fp_filters, pin_count, pins_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, all_symbols)
        conn.commit()
        return len(all_symbols)

    def _index_footprints(self, conn: sqlite3.Connection, footprints_dir: str) -> int:
        """Parses all .kicad_mod files and inserts into footprints table."""
        fp_files = glob.glob(os.path.join(footprints_dir, "*", "*.kicad_mod"))
        with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            fp_records = [r for r in pool.map(_parse_single_footprint, fp_files) if r is not None]

        cur = conn.cursor()
        cur.executemany("""
            INSERT OR REPLACE INTO footprints
            (name, lib_name, full_id, description, tags, pad_count)
            VALUES (?, ?, ?, ?, ?, ?)
        """, fp_records)
        conn.commit()
        return len(fp_records)

    def index(
        self,
        symbols_dir: str = DEFAULT_SYMBOLS_DIR,
        footprints_dir: str = DEFAULT_FOOTPRINTS_DIR,
        force: bool = False
    ) -> Dict[str, Any]:
        """Indexes symbols and footprints into SQLite database."""
        if not force and self.is_indexed():
            conn = self.get_connection()
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM symbols")
            sym_cnt = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM footprints")
            fp_cnt = cur.fetchone()[0]
            return {
                "status": "already_indexed",
                "symbols_count": sym_cnt,
                "footprints_count": fp_cnt,
                "db_path": self.db_path
            }

        start_time = time.time()
        conn = self.get_connection()
        self.init_schema(conn)

        symbols_indexed = self._index_symbols(conn, symbols_dir)
        fps_indexed = self._index_footprints(conn, footprints_dir)

        elapsed = time.time() - start_time
        return {
            "status": "success",
            "symbols_count": symbols_indexed,
            "footprints_count": fps_indexed,
            "elapsed_seconds": round(elapsed, 2),
            "db_path": self.db_path
        }

    def _resolve_symbol_pins(self, conn: sqlite3.Connection, sym_row: sqlite3.Row) -> List[Dict[str, str]]:
        """Resolves pins, looking up parent symbol if this symbol extends another."""
        pins = json.loads(sym_row["pins_json"]) if sym_row["pins_json"] else []
        if pins:
            return pins
        extends = sym_row["extends"]
        visited = {sym_row["name"]}
        while extends and not pins and extends not in visited:
            visited.add(extends)
            cur = conn.cursor()
            cur.execute("SELECT extends, pins_json FROM symbols WHERE name = ? COLLATE NOCASE LIMIT 1", (extends,))
            parent = cur.fetchone()
            if not parent:
                break
            if parent["pins_json"]:
                pins = json.loads(parent["pins_json"])
            extends = parent["extends"]
        return pins

    def _search_fps(self, cur: sqlite3.Cursor, pattern: str, op: str, limit: int) -> List[Dict[str, Any]]:
        """Helper to run a pattern match on footprints."""
        cur.execute(f"""
            SELECT name, lib_name, full_id, description, pad_count
            FROM footprints
            WHERE name {op} ? OR full_id {op} ?
            LIMIT ?
        """, (pattern, pattern, limit))
        return [dict(r) for r in cur.fetchall()]

    def _match_patterns(self, cur: sqlite3.Cursor, patterns: List[str], op: str, limit: int) -> List[Dict[str, Any]]:
        """Matches a list of patterns using the given SQL operator."""
        results = []
        for pat in patterns:
            for d in self._search_fps(cur, pat.strip(), op, limit):
                if d not in results:
                    results.append(d)
            if len(results) >= limit:
                break
        return results

    def find_matching_footprints(
        self,
        fp_query_or_filter: str,
        limit: int = 5
    ) -> List[Dict[str, Any]]:
        """Finds footprints matching a pattern, filter, or query term."""
        conn = self.get_connection()
        cur = conn.cursor()

        # 1. Exact match
        exact = self._search_fps(cur, fp_query_or_filter, "=", 1)
        if exact:
            return exact

        # 2. Glob filters
        results = self._match_patterns(cur, fp_query_or_filter.split(), "GLOB", limit)
        if len(results) >= limit:
            return results[:limit]

        # 3. Substring search
        clean_q = f"%{fp_query_or_filter.replace('*', '%')}%"
        for d in self._search_fps(cur, clean_q, "LIKE", limit):
            if d not in results:
                results.append(d)

        # 4. Tokenized search fallback
        if not results:
            tokens = [t for t in re.split(r'[^a-zA-Z0-9]+', fp_query_or_filter) if t]
            if tokens:
                pattern = '%' + '%'.join(tokens) + '%'
                for d in self._search_fps(cur, pattern, "LIKE", limit):
                    if d not in results:
                        results.append(d)

        return results[:limit]

    def _resolve_alias(self, query: str, t0: float) -> Optional[Dict[str, Any]]:
        """Resolves common discrete hardware alias if matching."""
        q_lower = query.strip().lower()
        if q_lower not in COMMON_ALIASES:
            return None
        alias = COMMON_ALIASES[q_lower]
        sym_id = alias["symbol"]
        fp_id = alias["footprint"]
        pins = alias.get("pins", [])
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "query": query,
            "type": "discrete_alias",
            "symbol_identifier": sym_id,
            "symbol_name": sym_id.split(":")[-1],
            "library": sym_id.split(":")[0],
            "description": alias.get("description", ""),
            "pin_count": len(pins),
            "pins": pins,
            "footprint_identifier": fp_id,
            "footprint_name": fp_id.split(":")[-1] if ":" in fp_id else fp_id,
            "matching_footprints": [fp_id],
            "lookup_time_ms": round(elapsed_ms, 2)
        }

    def _resolve_footprint_query(self, query: str, conn: sqlite3.Connection, t0: float) -> Optional[Dict[str, Any]]:
        """Resolves query that is primarily a footprint name."""
        q_clean = query.strip()
        q_lower = q_clean.lower()
        is_fp_hint = any(q_lower.startswith(p) for p in ["r_", "c_", "cp_", "soic", "dip", "qfp", "qfn", "to-", "sot"]) or "0207" in q_lower
        if not is_fp_hint:
            return None

        fps = self.find_matching_footprints(q_clean, limit=5)
        if not fps:
            return None

        best_fp = fps[0]
        sym_guess = "Device:C_Polarized" if ("cp_" in q_lower or "cap" in q_lower) else "Device:R"
        cur = conn.cursor()
        cur.execute("SELECT * FROM symbols WHERE full_id = ? LIMIT 1", (sym_guess,))
        sym_row = cur.fetchone()
        pins = self._resolve_symbol_pins(conn, sym_row) if sym_row else []

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "query": query,
            "type": "footprint_primary",
            "symbol_identifier": sym_guess,
            "symbol_name": sym_guess.split(":")[-1],
            "library": sym_guess.split(":")[0],
            "description": best_fp.get("description", ""),
            "pin_count": len(pins) or best_fp.get("pad_count", 0),
            "pins": pins,
            "footprint_identifier": best_fp["full_id"],
            "footprint_name": best_fp["name"],
            "matching_footprints": [f["full_id"] for f in fps],
            "lookup_time_ms": round(elapsed_ms, 2)
        }

    def _find_symbol_row(self, cur: sqlite3.Cursor, q_clean: str) -> Optional[sqlite3.Row]:
        """Looks up a symbol row by exact, prefix, or contains match."""
        cur.execute("""
            SELECT * FROM symbols
            WHERE name = ? COLLATE NOCASE OR full_id = ? COLLATE NOCASE
            ORDER BY CASE WHEN full_id LIKE 'MCU_%' OR full_id LIKE 'Regulator_%' OR full_id LIKE 'Transistor_%' THEN 0 ELSE 1 END,
                     length(name) ASC
            LIMIT 1
        """, (q_clean, q_clean))
        sym = cur.fetchone()
        if not sym:
            cur.execute("""
                SELECT * FROM symbols
                WHERE name LIKE ? OR full_id LIKE ?
                ORDER BY CASE WHEN full_id LIKE 'MCU_%' OR full_id LIKE 'Regulator_%' OR full_id LIKE 'Transistor_%' THEN 0 ELSE 1 END,
                         length(name) ASC
                LIMIT 1
            """, (f"{q_clean}%", f"%:{q_clean}%"))
            sym = cur.fetchone()
        return sym

    def _get_symbol_footprints(self, sym: sqlite3.Row) -> List[str]:
        """Resolves candidate footprints for a given symbol row."""
        default_fp = sym["default_footprint"] or ""
        fp_filters = sym["fp_filters"] or ""
        matching_fps = [default_fp] if default_fp else []
        if fp_filters:
            for f in self.find_matching_footprints(fp_filters, limit=3):
                if f["full_id"] not in matching_fps:
                    matching_fps.append(f["full_id"])
        if not matching_fps and sym["lib_name"] == "MCU_Espressif":
            matching_fps.append("RF_Module:ESP32-S3-WROOM-1")
        return matching_fps

    def _build_symbol_response(
        self,
        conn: sqlite3.Connection,
        sym: sqlite3.Row,
        query: str,
        t0: float
    ) -> Dict[str, Any]:
        """Constructs resolution response from a matched symbol row."""
        pins = self._resolve_symbol_pins(conn, sym)
        matching_fps = self._get_symbol_footprints(sym)
        chosen_fp = matching_fps[0] if matching_fps else ""
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "query": query,
            "type": "symbol_resolved",
            "symbol_identifier": sym["full_id"],
            "symbol_name": sym["name"],
            "library": sym["lib_name"],
            "description": sym["description"],
            "pin_count": len(pins),
            "pins": pins,
            "footprint_identifier": chosen_fp,
            "footprint_name": chosen_fp.split(":")[-1] if ":" in chosen_fp else chosen_fp,
            "matching_footprints": matching_fps,
            "lookup_time_ms": round(elapsed_ms, 2)
        }

    def resolve_one(self, query: str) -> Dict[str, Any]:
        """Resolves a single component query to exact Symbol and Footprint."""
        if not self.is_indexed():
            self.index()

        t0 = time.perf_counter()
        conn = self.get_connection()
        cur = conn.cursor()

        alias_res = self._resolve_alias(query, t0)
        if alias_res:
            return alias_res

        fp_res = self._resolve_footprint_query(query, conn, t0)
        if fp_res:
            return fp_res

        sym = self._find_symbol_row(cur, query.strip())
        if sym:
            return self._build_symbol_response(conn, sym, query, t0)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "query": query,
            "type": "unresolved",
            "symbol_identifier": "",
            "symbol_name": "",
            "library": "",
            "description": "Component not found in KiCad library index",
            "pin_count": 0,
            "pins": [],
            "footprint_identifier": "",
            "footprint_name": "",
            "matching_footprints": [],
            "lookup_time_ms": round(elapsed_ms, 2)
        }

    def resolve(self, queries: List[str]) -> List[Dict[str, Any]]:
        """Batch resolves multiple component queries."""
        return [self.resolve_one(q) for q in queries]


def main():
    """CLI entry point for ComponentHub."""
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python3 kicad_component_hub.py index [--force]")
        print("  python3 kicad_component_hub.py resolve <query1> <query2> ... [--json]")
        sys.exit(1)

    cmd = sys.argv[1].lower()
    hub = ComponentHub()

    if cmd == "index":
        res = hub.index(force="--force" in sys.argv)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "resolve":
        is_json = "--json" in sys.argv
        queries = [a for a in sys.argv[2:] if a != "--json"]
        t_start = time.perf_counter()
        results = hub.resolve(queries)
        total_time_ms = (time.perf_counter() - t_start) * 1000.0
        if is_json:
            print(json.dumps({"batch_total_time_ms": round(total_time_ms, 2), "results": results}, indent=2, ensure_ascii=False))
        else:
            print(f"\n[+] Resolved {len(results)} queries in {total_time_ms:.2f}ms:")
            for r in results:
                print(f"  [{r['query']}]: {r['symbol_identifier']} -> {r['footprint_identifier']} ({r['lookup_time_ms']}ms)")
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)


if __name__ == "__main__":
    main()
