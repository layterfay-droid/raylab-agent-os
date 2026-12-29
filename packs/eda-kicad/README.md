# EDA / KiCad Pack (`packs/eda-kicad`)

Optional Phase 2 headless KiCad PCB automation suite: component indexing, placement staging, netlist-driven placement, Freerouting autoroute pipeline, DRC auditing, visual grid rendering, signoff gating, and Gerber/fabrication export.

## Contents

- **12 Python modules + `__init__.py`:**
  - `kicad_runtime.py` — KiCad Python runtime discovery
  - `kicad_component_hub.py` — Fast SQLite symbol/footprint indexer (`KICAD_COMPONENTS_DB`)
  - `kicad_math_oracle.py` — Electrical/clearance math checks
  - `kicad_board_stager.py` — Headless component stager & collision checker
  - `kicad_stager_batch.py` — Batch placement & `Edge.Cuts` transformer
  - `kicad_netlist_placer.py` — Netlist-guided placement helper
  - `kicad_grid_renderer.py` — Multi-layer grid PNG renderer
  - `kicad_inspector.py` — Board inspection & airwire metrics
  - `kicad_autoroute_pipeline.py` — DSN -> Freerouting -> SES pipeline (`FREEROUTING_HOST`, `FREEROUTING_USER`)
  - `kicad_drc_auditor.py` — KiCad CLI DRC wrapper & parser
  - `kicad_signoff_gate.py` — Fail-closed fabrication signoff gate (waivers require explicit `(approved by owner)`)
  - `kicad_fabrication_exporter.py` — Gerber/drill/BOM export pipeline
- **`bin/kicad_py_launcher.c`** — Minimal C launcher (`dlopen`s `libpython3.12.so.1.0` so `pcbnew` runs cleanly). No precompiled binary is bundled in git.
- **`tests/`** — 6 unit test suites.

## Building `kicad-py`

Compile the launcher locally on Linux (x86_64 with `libpython3.12` installed):

```bash
gcc -O2 -Wall packs/eda-kicad/bin/kicad_py_launcher.c -ldl -o packs/eda-kicad/bin/kicad-py
```

Override the shared library path at runtime with `RAYLAB_LIBPYTHON312=/path/to/libpython3.12.so.1.0`.

## Environment Variables

```bash
export KICAD_COMPONENTS_DB="$HOME/.gemini/scripts/catalyst/data/kicad_components.db"
export KICAD_SYMBOLS_DIR="/usr/share/kicad/symbols"
export KICAD_FOOTPRINTS_DIR="/usr/share/kicad/footprints"
export FREEROUTING_HOST=""   # optional remote host for Freerouting offload
export FREEROUTING_USER="$USER"
```

## Notes on Tests

Unit tests that inspect real `.kicad_pcb`/`.kicad_sch` fixtures reference paths under `~/.gemini/antigravity/scratch/` and will skip or require local fixture boards when run in a clean environment. `test_signoff_gate.py` includes synthetic in-memory PCB tests.
