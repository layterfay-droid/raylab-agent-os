#!/usr/bin/env python3
"""
kicad_fabrication_exporter.py - Automated fabrication artifact exporter for KiCad.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Automates the generation of:
1. Mirrored 1:1 B.Cu etching PDF for DIY toner transfer (with drill center marks).
2. Assembly map PDF (F.SilkS + F.Fab + Edge.Cuts).
3. Photorealistic 3D PNG renderings (Top and Bottom views).
"""

import os
import sys
import argparse
import subprocess
import json
from typing import Dict, Any, Optional


class FabricationExporter:
    def __init__(self, kicad_cli_path: str = "kicad-cli"):
        self.kicad_cli = kicad_cli_path

    def export_etching_pdf(
        self,
        pcb_path: str,
        output_pdf: str,
        mirror: bool = True,
        scale: float = 1.0,
        drill_shape_opt: int = 1
    ) -> Dict[str, Any]:
        """
        Exports a 1:1 scale, mirrored B.Cu etching PDF for DIY toner transfer.
        drill_shape_opt: 0 = none, 1 = small center mark (ideal for center punch), 2 = actual size.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        os.makedirs(os.path.dirname(os.path.abspath(output_pdf)), exist_ok=True)

        cmd = [
            self.kicad_cli, "pcb", "export", "pdf",
            "--layers", "B.Cu,Edge.Cuts",
            "--black-and-white",
            "--scale", str(scale),
            "--drill-shape-opt", str(drill_shape_opt),
            "--mode-single",
            "--output", output_pdf
        ]
        if mirror:
            cmd.append("--mirror")
        cmd.append(pcb_path)

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not os.path.exists(output_pdf):
            raise RuntimeError(f"Failed to export etching PDF: {res.stderr or res.stdout}")

        return {
            "status": "success",
            "type": "etching_pdf",
            "file_path": output_pdf,
            "size_bytes": os.path.getsize(output_pdf),
            "layers": ["B.Cu", "Edge.Cuts"],
            "mirrored": mirror,
            "scale": scale
        }

    def export_assembly_pdf(
        self,
        pcb_path: str,
        output_pdf: str,
        layers: str = "F.SilkS,F.Fab,Edge.Cuts",
        scale: float = 1.0
    ) -> Dict[str, Any]:
        """
        Exports an assembly map PDF showing silkscreen, component fabrication outlines, and board edge.
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        os.makedirs(os.path.dirname(os.path.abspath(output_pdf)), exist_ok=True)

        cmd = [
            self.kicad_cli, "pcb", "export", "pdf",
            "--layers", layers,
            "--scale", str(scale),
            "--mode-single",
            "--output", output_pdf,
            pcb_path
        ]

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not os.path.exists(output_pdf):
            raise RuntimeError(f"Failed to export assembly PDF: {res.stderr or res.stdout}")

        return {
            "status": "success",
            "type": "assembly_pdf",
            "file_path": output_pdf,
            "size_bytes": os.path.getsize(output_pdf),
            "layers": layers.split(","),
            "scale": scale
        }

    def render_3d_view(
        self,
        pcb_path: str,
        output_png: str,
        side: str = "top",
        width: int = 1600,
        height: int = 900,
        quality: str = "basic"
    ) -> Dict[str, Any]:
        """
        Renders a 3D PNG view of the PCB (top, bottom, etc.).
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        os.makedirs(os.path.dirname(os.path.abspath(output_png)), exist_ok=True)

        cmd = [
            self.kicad_cli, "pcb", "render",
            "--side", side,
            "--quality", quality,
            "--width", str(width),
            "--height", str(height),
            "--output", output_png,
            pcb_path
        ]

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not os.path.exists(output_png):
            raise RuntimeError(f"Failed to render 3D view ({side}): {res.stderr or res.stdout}")

        return {
            "status": "success",
            "type": f"3d_render_{side}",
            "file_path": output_png,
            "size_bytes": os.path.getsize(output_png),
            "side": side,
            "dimensions": f"{width}x{height}"
        }

    def export_all(
        self,
        pcb_path: str,
        output_dir: Optional[str] = None,
        prefix: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Exports full fabrication suite:
        - 1:1 Mirrored B.Cu Etch PDF
        - Assembly Map PDF
        - Top 3D PNG Render
        - Bottom 3D PNG Render
        """
        if not os.path.exists(pcb_path):
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        base_name = os.path.splitext(os.path.basename(pcb_path))[0]
        if prefix is None:
            prefix = base_name

        if output_dir is None:
            output_dir = os.path.join(os.path.dirname(os.path.abspath(pcb_path)), "fab_export")

        os.makedirs(output_dir, exist_ok=True)

        etch_pdf = os.path.join(output_dir, f"{prefix}_bottom_etch_1to1.pdf")
        assembly_pdf = os.path.join(output_dir, f"{prefix}_assembly_map.pdf")
        top_png = os.path.join(output_dir, f"{prefix}_3d_top.png")
        bottom_png = os.path.join(output_dir, f"{prefix}_3d_bottom.png")

        results = {}

        # 1. Etching PDF
        results["etching_pdf"] = self.export_etching_pdf(pcb_path, etch_pdf)

        # 2. Assembly PDF
        results["assembly_pdf"] = self.export_assembly_pdf(pcb_path, assembly_pdf)

        # 3. Top 3D Render
        results["3d_top"] = self.render_3d_view(pcb_path, top_png, side="top")

        # 4. Bottom 3D Render
        results["3d_bottom"] = self.render_3d_view(pcb_path, bottom_png, side="bottom")

        return {
            "status": "success",
            "pcb_source": pcb_path,
            "output_directory": output_dir,
            "artifacts": results
        }


def main():
    parser = argparse.ArgumentParser(description="RayLab KiCad Fabrication Exporter")
    subparsers = parser.add_subparsers(dest="subcommand", help="Export subcommand")

    # all
    all_parser = subparsers.add_parser("all", help="Export full fabrication suite (etch, assembly, 3D renders)")
    all_parser.add_argument("pcb", help="Path to .kicad_pcb file")
    all_parser.add_argument("--out-dir", default=None, help="Output directory")

    # etch
    etch_parser = subparsers.add_parser("etch", help="Export 1:1 mirrored etching PDF")
    etch_parser.add_argument("pcb", help="Path to .kicad_pcb file")
    etch_parser.add_argument("--out", required=True, help="Output PDF path")
    etch_parser.add_argument("--no-mirror", action="store_true", help="Do not mirror")

    # assembly
    asm_parser = subparsers.add_parser("assembly", help="Export assembly map PDF")
    asm_parser.add_argument("pcb", help="Path to .kicad_pcb file")
    asm_parser.add_argument("--out", required=True, help="Output PDF path")

    # render
    render_parser = subparsers.add_parser("render", help="Render 3D PNG view")
    render_parser.add_argument("pcb", help="Path to .kicad_pcb file")
    render_parser.add_argument("--side", choices=["top", "bottom", "both"], default="top")
    render_parser.add_argument("--out", default=None, help="Output PNG file or directory if both")

    args = parser.parse_args()
    if not args.subcommand:
        parser.print_help()
        sys.exit(1)

    exporter = FabricationExporter()

    if args.subcommand == "all":
        res = exporter.export_all(args.pcb, output_dir=args.out_dir)
    elif args.subcommand == "etch":
        res = exporter.export_etching_pdf(args.pcb, args.out, mirror=not args.no_mirror)
    elif args.subcommand == "assembly":
        res = exporter.export_assembly_pdf(args.pcb, args.out)
    elif args.subcommand == "render":
        if args.side == "both":
            out_dir = args.out or os.path.dirname(os.path.abspath(args.pcb))
            top_out = os.path.join(out_dir, "render_top.png")
            bot_out = os.path.join(out_dir, "render_bottom.png")
            res = {
                "top": exporter.render_3d_view(args.pcb, top_out, side="top"),
                "bottom": exporter.render_3d_view(args.pcb, bot_out, side="bottom")
            }
        else:
            out_file = args.out or f"render_{args.side}.png"
            res = exporter.render_3d_view(args.pcb, out_file, side=args.side)
    else:
        res = {"error": f"Unknown subcommand: {args.subcommand}"}

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
