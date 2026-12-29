#!/usr/bin/env python3
"""
kicad_drc_auditor.py - Condensed, token-efficient DRC & ERC auditor for KiCad.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Wraps `kicad-cli pcb drc` and `kicad-cli sch erc` and condenses verbose reports
into high-density, token-efficient JSON for AI agents and automated verification.
"""

import os
import sys
import json
import subprocess
import tempfile
from typing import Dict, Any, List, Optional, Callable, Tuple


class DrcAuditor:
    """Audits KiCad PCB (DRC) and Schematic (ERC) files with condensed JSON outputs."""

    def __init__(self, kicad_cli_path: str = "kicad-cli"):
        """Initializes DrcAuditor with path to kicad-cli binary."""
        self.kicad_cli = kicad_cli_path

    @staticmethod
    def _extract_unconnected_items(unconnected_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Extracts and condenses unconnected net items."""
        critical_errors = []
        for item in unconnected_items:
            descriptions = [
                itm.get("description", "")
                for itm in item.get("items", [])
                if itm.get("description")
            ]
            critical_errors.append({
                "type": "unconnected_net",
                "description": item.get("description", "Missing connection"),
                "details": descriptions[:3]
            })
        return critical_errors

    @staticmethod
    def _extract_violations(violations: List[Dict[str, Any]]) -> Tuple[int, List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Separates violations into errors and warnings, and counts clearance issues."""
        clearance_count = 0
        critical_errors = []
        warnings = []

        for v in violations:
            v_type = v.get("type", "violation")
            severity = v.get("severity", "error")
            desc = v.get("description", "")

            if "clearance" in v_type.lower() or "clearance" in desc.lower():
                clearance_count += 1

            entry = {
                "type": v_type,
                "description": desc,
                "items": [itm.get("description", "") for itm in v.get("items", [])[:2]]
            }

            if severity == "error":
                critical_errors.append(entry)
            else:
                warnings.append(entry)

        return clearance_count, critical_errors, warnings

    def parse_drc_json(
        self,
        raw: Dict[str, Any],
        target_file: str = "",
        schematic_parity: bool = False
    ) -> Dict[str, Any]:
        """Parses raw KiCad DRC JSON output into a token-efficient summary."""
        unconnected_items = raw.get("unconnected_items", [])
        violations = raw.get("violations", [])
        raw_parity = raw.get("schematic_parity", [])

        unconnected_nets_count = len(unconnected_items)
        parity_errors_count = len(raw_parity)
        critical_errors = self._extract_unconnected_items(unconnected_items)
        clearance_count, violation_errors, warnings = self._extract_violations(violations)
        critical_errors.extend(violation_errors)

        parity_errors = []
        for item in raw_parity:
            entry = {
                "type": f"schematic_parity:{item.get('type', 'mismatch')}",
                "description": item.get("description", "Schematic parity mismatch"),
                "items": [itm.get("description", "") for itm in item.get("items", [])[:2]]
            }
            parity_errors.append(entry)

        if schematic_parity and parity_errors:
            critical_errors.extend(parity_errors)

        is_pass = (
            (unconnected_nets_count == 0)
            and (len(critical_errors) == 0)
            and ((not schematic_parity) or (parity_errors_count == 0))
        )
        status = "pass" if is_pass else "fail"

        if is_pass:
            parity_note = f", {parity_errors_count} parity" if schematic_parity else ""
            summary = f"DRC PASS: 0 errors, 0 unconnected{parity_note}, {len(warnings)} warnings."
        else:
            parity_note = f", {parity_errors_count} parity" if schematic_parity else ""
            summary = (
                f"DRC FAIL: {len(critical_errors)} critical errors "
                f"({unconnected_nets_count} unconnected, {clearance_count} clearance{parity_note}), "
                f"{len(warnings)} warnings."
            )

        return {
            "status": status,
            "target_file": target_file or raw.get("source", ""),
            "target_type": "pcb",
            "unconnected_nets": unconnected_nets_count,
            "clearance_violations": clearance_count,
            "schematic_parity_errors": parity_errors_count,
            "schematic_parity_checked": schematic_parity,
            "total_errors": len(critical_errors),
            "total_warnings": len(warnings),
            "critical_errors": critical_errors[:20],
            "warnings": warnings[:10],
            "summary": summary
        }

    def parse_erc_json(self, raw: Dict[str, Any], target_file: str = "") -> Dict[str, Any]:
        """Parses raw KiCad ERC JSON output into a token-efficient summary."""
        violations = list(raw.get("violations", []))
        for sheet in raw.get("sheets", []):
            violations.extend(sheet.get("violations", []))

        critical_errors = []
        warnings = []
        unconnected_pins_count = 0

        for v in violations:
            v_type = v.get("type", "violation")
            severity = v.get("severity", "error")
            desc = v.get("description", "")

            if "unconnected" in v_type.lower() or "unconnected" in desc.lower():
                unconnected_pins_count += 1

            entry = {
                "type": v_type,
                "description": desc,
                "items": [itm.get("description", "") for itm in v.get("items", [])[:2]]
            }

            if severity == "error":
                critical_errors.append(entry)
            else:
                warnings.append(entry)

        is_pass = len(critical_errors) == 0
        status = "pass" if is_pass else "fail"

        if is_pass:
            summary = f"ERC PASS: 0 errors, {len(warnings)} warnings."
        else:
            summary = f"ERC FAIL: {len(critical_errors)} errors ({unconnected_pins_count} unconnected), {len(warnings)} warnings."

        return {
            "status": status,
            "target_file": target_file or raw.get("source", ""),
            "target_type": "schematic",
            "unconnected_nets": unconnected_pins_count,
            "clearance_violations": 0,
            "total_errors": len(critical_errors),
            "total_warnings": len(warnings),
            "critical_errors": critical_errors[:20],
            "warnings": warnings[:10],
            "summary": summary
        }

    def _run_cli_audit(
        self,
        subcmd: str,
        action: str,
        file_path: str,
        parse_func: Callable[..., Dict[str, Any]],
        output_json: Optional[str] = None,
        extra_args: Optional[List[str]] = None,
        parse_kwargs: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Executes kicad-cli with temporary report file and parses results."""
        if not os.path.exists(file_path):
            target_type = "pcb" if subcmd == "pcb" else "schematic"
            return {
                "status": "fail",
                "target_file": file_path,
                "target_type": target_type,
                "unconnected_nets": 0,
                "clearance_violations": 0,
                "schematic_parity_errors": 0,
                "total_errors": 1,
                "total_warnings": 0,
                "critical_errors": [{"type": "file_not_found", "description": f"File not found: {file_path}"}],
                "warnings": [],
                "summary": f"{action.upper()} FAIL: File not found ({file_path})"
            }

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_report = tmp.name

        try:
            cmd = [self.kicad_cli, subcmd, action]
            if extra_args:
                cmd.extend(extra_args)
            cmd.extend(["--format", "json", "--output", tmp_report, file_path])
            res = subprocess.run(cmd, capture_output=True, text=True)

            if os.path.exists(tmp_report) and os.path.getsize(tmp_report) > 0:
                with open(tmp_report, "r", encoding="utf-8", errors="ignore") as f:
                    raw_data = json.load(f)
                result = parse_func(raw_data, file_path, **(parse_kwargs or {}))
            else:
                target_type = "pcb" if subcmd == "pcb" else "schematic"
                result = {
                    "status": "fail",
                    "target_file": file_path,
                    "target_type": target_type,
                    "unconnected_nets": 0,
                    "clearance_violations": 0,
                    "schematic_parity_errors": 0,
                    "total_errors": 1,
                    "total_warnings": 0,
                    "critical_errors": [{
                        "type": "cli_error",
                        "description": res.stderr or res.stdout or f"Failed to generate {action.upper()} JSON"
                    }],
                    "warnings": [],
                    "summary": f"{action.upper()} FAIL: kicad-cli error (code {res.returncode})"
                }
        finally:
            if os.path.exists(tmp_report):
                os.unlink(tmp_report)

        if output_json:
            os.makedirs(os.path.dirname(os.path.abspath(output_json)), exist_ok=True)
            with open(output_json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2, ensure_ascii=False)

        return result

    def audit_pcb(
        self,
        pcb_path: str,
        output_json: Optional[str] = None,
        schematic_parity: bool = False,
        all_track_errors: bool = True,
        severity_all: bool = True,
        refill_zones: bool = True
    ) -> Dict[str, Any]:
        """Runs `kicad-cli pcb drc` on a PCB file and returns parsed results."""
        extra_args: List[str] = []
        if schematic_parity:
            extra_args.append("--schematic-parity")
        if all_track_errors:
            extra_args.append("--all-track-errors")
        if severity_all:
            extra_args.append("--severity-all")
        if refill_zones:
            extra_args.append("--refill-zones")
        return self._run_cli_audit(
            "pcb", "drc", pcb_path, self.parse_drc_json, output_json,
            extra_args=extra_args,
            parse_kwargs={"schematic_parity": schematic_parity}
        )

    def audit_sch(self, sch_path: str, output_json: Optional[str] = None) -> Dict[str, Any]:
        """Runs `kicad-cli sch erc` on a schematic file and returns parsed results."""
        return self._run_cli_audit("sch", "erc", sch_path, self.parse_erc_json, output_json)

    def audit(
        self,
        file_path: str,
        output_json: Optional[str] = None,
        schematic_parity: bool = False
    ) -> Dict[str, Any]:
        """Automatically determines file type and runs appropriate audit."""
        if file_path.endswith(".json"):
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            schema = str(data.get("$schema", ""))
            if "erc" in schema.lower() or "sheets" in data or "erc" in os.path.basename(file_path).lower():
                return self.parse_erc_json(data, target_file=file_path)
            else:
                return self.parse_drc_json(data, target_file=file_path, schematic_parity=schematic_parity)

        if file_path.endswith(".kicad_pcb"):
            return self.audit_pcb(file_path, output_json=output_json, schematic_parity=schematic_parity)
        elif file_path.endswith(".kicad_sch"):
            return self.audit_sch(file_path, output_json=output_json)
        else:
            raise ValueError(f"Unsupported file format: {file_path}. Expected .kicad_pcb, .kicad_sch, or .json")


def main():
    """CLI entry point for DrcAuditor."""
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python3 kicad_drc_auditor.py <board.kicad_pcb | schematic.kicad_sch | report.json> [--output out.json] [--schematic-parity]")
        sys.exit(1)

    target = sys.argv[1]
    out_file = None
    if "--output" in sys.argv:
        idx = sys.argv.index("--output")
        if idx + 1 < len(sys.argv):
            out_file = sys.argv[idx + 1]
    schematic_parity = "--schematic-parity" in sys.argv

    auditor = DrcAuditor()
    result = auditor.audit(target, output_json=out_file, schematic_parity=schematic_parity)

    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
