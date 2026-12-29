"""
RayLab EDA & KiCad Hardware Tool Suite.
Provides decoupled, high-performance tools for electronics engineering:
- ComponentHub: Fast indexer and sub-100ms resolver for KiCad symbols & footprints.
- DrcAuditor: Condensed, token-efficient DRC/ERC auditor.
- MathOracle: Deterministic calculations for SG3525, power dissipation, and IPC trace capacity.
- FabricationExporter: Automated 1:1 toner-transfer etch PDF, assembly maps, and 3D renders.
- AutoroutePipeline: Specctra DSN export -> Remote Freerouting -> SES import -> DRC verification.
- BoardStager: Safe headless component staging and collision-free grid placement on PCB.
- KiCadGridRenderer: High-contrast metric/imperial grid and coordinate ruler overlay renderer for multimodal inspection.
"""

from .kicad_component_hub import ComponentHub
from .kicad_drc_auditor import DrcAuditor
from .kicad_math_oracle import MathOracle
from .kicad_fabrication_exporter import FabricationExporter
from .kicad_autoroute_pipeline import AutoroutePipeline
from .kicad_board_stager import BoardStager
from .kicad_grid_renderer import KiCadGridRenderer, render_pcb_with_grid
from .kicad_inspector import KiCadInspector, inspect_pcb
from .kicad_stager_batch import KiCadBatchStager, batch_stage_pcb
from .kicad_netlist_placer import KiCadNetlistPlacer, place_pcb_netlist

__version__ = "1.0.0"
__all__ = [
    "ComponentHub",
    "DrcAuditor",
    "MathOracle",
    "FabricationExporter",
    "AutoroutePipeline",
    "BoardStager",
    "KiCadGridRenderer",
    "render_pcb_with_grid",
    "KiCadInspector",
    "inspect_pcb",
    "KiCadBatchStager",
    "batch_stage_pcb",
    "KiCadNetlistPlacer",
    "place_pcb_netlist",
]


