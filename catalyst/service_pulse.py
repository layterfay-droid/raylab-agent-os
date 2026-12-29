#!/usr/bin/env python3
"""
service_pulse.py - Linux Systemd Services & TCP Port Listener Health Dashboard.
Part of Project Catalyst (Phase 5).

Capabilities:
- Monitors core RayLab systemd user/system services (antigravity, command-center, memory-sync, type_server, uxplay, gdrive).
- Scans active TCP listening ports, identifying PID, executable, cmdline, and role.
- Safely frees blocked ports (--free-port <PORT>) by terminating zombie or blocking processes.
- Structured JSON and Markdown dashboard reporting.
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_SERVICES: List[Dict[str, Any]] = [
    {"name": "antigravity.service", "scope": "user", "role": "Antigravity AI Agent Daemon", "expected_port": None},
    {"name": "antigravity-command-center.service", "scope": "user", "role": "Command Center Backend (FastAPI)", "expected_port": 8000},
    {"name": "antigravity-memory-sync.timer", "scope": "user", "role": "Auto-Memory Gemma Sync Timer", "expected_port": None},
    {"name": "antigravity-memory-sync.service", "scope": "user", "role": "Auto-Memory Gemma Sync Runner", "expected_port": None},
    {"name": "type_server.service", "scope": "user", "role": "RayLab Keyboard Type Server", "expected_port": 9999},
    {"name": "uxplay.service", "scope": "system", "role": "AirPlay Screen Mirror Server", "expected_port": 7000},
    {"name": "rclone-gdrive.service", "scope": "user", "role": "Google Drive Cloud Backup", "expected_port": None},
    {"name": "gdrive_backup.service", "scope": "user", "role": "Google Drive Backup Service", "expected_port": None},
]

KNOWN_PORT_ROLES: Dict[int, str] = {
    22: "SSH Remote Access",
    53: "Systemd DNS Resolver",
    631: "CUPS Printing Daemon",
    5000: "Flask Web API / Application",
    7000: "UxPlay AirPlay Mirroring",
    8000: "Antigravity Command Center API (Uvicorn)",
    8080: "RayLab Web Dashboard / Proxy",
    9999: "RayLab Type Server (Socket)",
    11434: "Ollama LLM Server",
    33143: "Antigravity Core Communication",
    35473: "Antigravity Language Client",
    35559: "Antigravity Language Server",
    42057: "Language Server Daemon",
}


def run_systemctl_show(unit: str, scope: str = "user") -> Dict[str, str]:
    """Query systemctl show for unit properties."""
    cmd = ["systemctl"]
    if scope == "user":
        cmd.append("--user")
    cmd.extend(["show", unit, "--no-pager"])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=2.0)
        props: Dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
        return props
    except Exception:
        return {}


def _extract_ip_and_port(local_addr: str) -> Tuple[str, Optional[int]]:
    """Extract IP and integer port from local address string."""
    if ":" not in local_addr:
        return local_addr, None
    idx = local_addr.rfind(":")
    ip = local_addr[:idx]
    try:
        port = int(local_addr[idx + 1:])
        return ip, port
    except ValueError:
        return ip, None


def _extract_pids_and_names(line: str) -> Tuple[List[int], List[str]]:
    """Extract process names and PIDs from ss users string."""
    pids: List[int] = []
    processes: List[str] = []
    users_match = re.findall(r'\("([^"]+)",pid=(\d+)', line)
    for pname, pid_str in users_match:
        if pid_str.isdigit():
            pids.append(int(pid_str))
            processes.append(pname)
    return pids, processes


def _extract_cmdlines_for_pids(pids: List[int]) -> List[str]:
    """Read cmdlines from /proc for each PID."""
    cmdlines: List[str] = []
    for pid in pids:
        cmd_file = f"/proc/{pid}/cmdline"
        if os.path.exists(cmd_file):
            try:
                with open(cmd_file, "r", encoding="utf-8") as f:
                    cmdlines.append(f.read().replace("\x00", " ").strip())
            except Exception:
                pass
    return cmdlines


def parse_ss_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse a single line from 'ss -tlpn'."""
    line = line.strip()
    if not line or line.startswith("State") or line.startswith("Netid"):
        return None

    parts = line.split()
    if len(parts) < 4:
        return None

    state = parts[0]
    local_addr = parts[3]
    ip, port = _extract_ip_and_port(local_addr)

    if port is None:
        return None

    pids, processes = _extract_pids_and_names(line)
    cmdlines = _extract_cmdlines_for_pids(pids)
    role = KNOWN_PORT_ROLES.get(port, "Custom Service / TCP Listener")

    return {
        "port": port,
        "ip": ip,
        "address": local_addr,
        "state": state,
        "pids": pids,
        "processes": processes,
        "cmdlines": cmdlines,
        "role": role,
    }


class ServicePulse:
    """Systemd services and listening ports health supervisor."""

    def __init__(self, services: Optional[List[Dict[str, Any]]] = None):
        self.service_definitions = services or DEFAULT_SERVICES

    def check_service(self, service_spec: Dict[str, Any]) -> Dict[str, Any]:
        """Inspect a single systemd service."""
        name = service_spec["name"]
        scope = service_spec.get("scope", "user")
        role = service_spec.get("role", "Service")
        expected_port = service_spec.get("expected_port")

        props = run_systemctl_show(name, scope=scope)
        if (not props or props.get("LoadState") == "not-found") and scope == "user":
            sys_props = run_systemctl_show(name, scope="system")
            if sys_props and sys_props.get("LoadState") != "not-found":
                props = sys_props
                scope = "system"

        load_state = props.get("LoadState", "not-found")
        active_state = props.get("ActiveState", "inactive")
        sub_state = props.get("SubState", "dead")
        unit_file_state = props.get("UnitFileState", "disabled")
        description = props.get("Description", role)
        main_pid_str = props.get("MainPID", "0")
        main_pid = int(main_pid_str) if main_pid_str.isdigit() else 0

        is_active = (active_state == "active")
        is_healthy = is_active or (name.endswith(".timer") and sub_state == "waiting")

        return {
            "name": name,
            "scope": scope,
            "role": role,
            "description": description,
            "load_state": load_state,
            "active_state": active_state,
            "sub_state": sub_state,
            "unit_file_state": unit_file_state,
            "main_pid": main_pid,
            "is_active": is_active,
            "is_healthy": is_healthy,
            "expected_port": expected_port,
        }

    def check_all_services(self) -> List[Dict[str, Any]]:
        """Check all defined RayLab systemd services."""
        return [self.check_service(spec) for spec in self.service_definitions]

    def scan_ports(self) -> List[Dict[str, Any]]:
        """Scan active TCP listening ports using 'ss -tlpn'."""
        ports_list: List[Dict[str, Any]] = []
        try:
            proc = subprocess.run(["ss", "-tlpn"], capture_output=True, text=True, timeout=2.0)
            for line in proc.stdout.splitlines():
                parsed = parse_ss_line(line)
                if parsed:
                    ports_list.append(parsed)
        except Exception:
            pass

        ports_list.sort(key=lambda x: x["port"])
        return ports_list

    def full_scan(self) -> Dict[str, Any]:
        """Perform comprehensive service and port scan."""
        return {
            "services": self.check_all_services(),
            "ports": self.scan_ports(),
            "timestamp": time.time(),
        }

    def _collect_port_pids(self, port: int) -> List[int]:
        """Find all PIDs listening on port via ss and fuser fallback."""
        ports = self.scan_ports()
        matched = [p for p in ports if p["port"] == port]
        pids: List[int] = []

        if matched:
            pids.extend(matched[0].get("pids", []))

        if not pids:
            try:
                proc = subprocess.run(["fuser", f"{port}/tcp"], capture_output=True, text=True, timeout=1.5)
                fuser_pids = [int(p.strip()) for p in proc.stdout.split() if p.strip().isdigit()]
                pids.extend(fuser_pids)
            except Exception:
                pass

        return list(set(pids))

    def _send_sigterm(self, pid: int, proc_info: Dict[str, Any]) -> bool:
        """Send SIGTERM to PID and return True if process was already gone."""
        try:
            os.kill(pid, signal.SIGTERM)
            proc_info["method"] = "SIGTERM"
        except PermissionError:
            try:
                subprocess.run(
                    ["sudo", "-n", "kill", "-TERM", str(pid)],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                proc_info["method"] = "sudo SIGTERM"
            except Exception as e:
                proc_info["error"] = str(e)
        except ProcessLookupError:
            proc_info["killed"] = True
            return True
        except Exception as e:
            proc_info["error"] = str(e)
        return False

    def _send_sigkill(self, pid: int, proc_info: Dict[str, Any]) -> None:
        """Send SIGKILL to PID if still active."""
        if not os.path.exists(f"/proc/{pid}"):
            return
        try:
            os.kill(pid, signal.SIGKILL)
            proc_info["method"] = "SIGKILL"
        except PermissionError:
            try:
                subprocess.run(
                    ["sudo", "-n", "kill", "-9", str(pid)],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                proc_info["method"] = "sudo SIGKILL"
            except Exception as e:
                proc_info["error"] = str(e)
        except ProcessLookupError:
            pass
        except Exception as e:
            proc_info["error"] = str(e)

    def _kill_pid_with_fallback(self, pid: int, force: bool) -> Dict[str, Any]:
        """Send SIGTERM followed by optional SIGKILL to terminate PID."""
        proc_info: Dict[str, Any] = {"pid": pid, "killed": False, "method": None}
        cmdline = ""
        if os.path.exists(f"/proc/{pid}/cmdline"):
            try:
                with open(f"/proc/{pid}/cmdline", "r", encoding="utf-8") as f:
                    cmdline = f.read().replace("\x00", " ").strip()
            except Exception:
                pass
        proc_info["cmdline"] = cmdline

        gone = self._send_sigterm(pid, proc_info)
        if gone:
            return proc_info

        time.sleep(0.5)
        if force:
            self._send_sigkill(pid, proc_info)

        time.sleep(0.2)
        proc_info["killed"] = not os.path.exists(f"/proc/{pid}")
        return proc_info

    def free_port(self, port: int, force: bool = True) -> Dict[str, Any]:
        """Safely terminate processes holding a specific TCP port."""
        pids = self._collect_port_pids(port)
        if not pids:
            # Check if port is listening at all
            ports = self.scan_ports()
            is_busy = any(p["port"] == port for p in ports)
            if not is_busy:
                return {
                    "success": True,
                    "port": port,
                    "freed": False,
                    "message": f"Port {port} is already free (no listening process found).",
                    "terminated_pids": [],
                }
            return {
                "success": False,
                "port": port,
                "freed": False,
                "message": f"Port {port} is active, but process PID could not be identified.",
                "terminated_pids": [],
            }

        terminated = [self._kill_pid_with_fallback(pid, force) for pid in pids]
        recheck_ports = self.scan_ports()
        still_busy = any(p["port"] == port for p in recheck_ports)

        return {
            "success": not still_busy,
            "port": port,
            "freed": not still_busy,
            "terminated_pids": terminated,
            "message": f"Port {port} successfully freed." if not still_busy else f"Failed to free port {port}; process still active.",
        }


def _format_service_row(s: Dict[str, Any]) -> str:
    """Format single service status into markdown table row."""
    name = f"`{s['name']}`"
    role = s.get("role", "-")
    active_state = s.get("active_state", "inactive")
    sub_state = s.get("sub_state", "dead")
    load_state = s.get("load_state", "loaded")
    scope = s.get("scope", "user")
    pid_str = f"`{s['main_pid']}`" if s.get("main_pid", 0) > 0 else "-"

    if load_state == "not-found":
        status_badge = "⚪ `NOT INSTALLED`"
    elif active_state == "active":
        status_badge = f"🟢 **ACTIVE** (`{sub_state}`)"
    elif active_state == "failed":
        status_badge = "🔴 **FAILED**"
    else:
        status_badge = f"🟡 `{active_state}` (`{sub_state}`)"

    return f"| {name} | {role} | `{active_state}/{sub_state}` | {status_badge} | {pid_str} | `{scope}` |"


def _format_port_row(p: Dict[str, Any]) -> str:
    """Format single port status into markdown table row."""
    port_str = f"**`{p['port']}`**"
    ip_str = f"`{p['ip']}`"
    pids_list = p.get("pids", [])
    procs_list = p.get("processes", [])

    proc_desc = ", ".join([f"`{proc}` (PID {pid})" for proc, pid in zip(procs_list, pids_list)])
    if not proc_desc:
        proc_desc = "*(System / Hidden)*"

    role = p.get("role", "TCP Listener")
    return f"| {port_str} | {ip_str} | {proc_desc} | {role} |"


def format_scan_markdown(data: Dict[str, Any]) -> str:
    """Format full service and port dashboard into Markdown."""
    lines = [
        "### ⚙️ RayLab Services & Port Listeners Dashboard",
        "",
        "#### 📦 Core Systemd Services",
        "| Service | Role | State | Status | PID | Scope |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]

    for s in data.get("services", []):
        lines.append(_format_service_row(s))

    lines.append("")
    lines.append("#### 🌐 Active TCP Listening Ports")
    lines.append("| Port | Bind IP | Process / PID | RayLab Role / Description |")
    lines.append("| :--- | :--- | :--- | :--- |")

    for p in data.get("ports", []):
        lines.append(_format_port_row(p))

    return "\n".join(lines)


def format_free_port_markdown(res: Dict[str, Any]) -> str:
    """Format port free result into Markdown."""
    port = res.get("port")
    success = res.get("success", False)
    icon = "✅" if success else "❌"
    lines = [
        f"### {icon} Free Port {port} Result",
        f"- **Status**: {'Successfully Freed' if success else 'Failed to Free'}",
        f"- **Message**: {res.get('message', '')}",
        "",
    ]
    pids = res.get("terminated_pids", [])
    if pids:
        lines.append("**Terminated Processes**:")
        for p in pids:
            killed_icon = "🟢 Terminated" if p.get("killed") else "🔴 Alive"
            method = p.get("method", "Signal")
            lines.append(f"- PID `{p['pid']}` [{method} -> {killed_icon}]: `{p.get('cmdline', '')}`")
    return "\n".join(lines)


def main() -> int:
    """CLI Entry point for service_pulse."""
    parser = argparse.ArgumentParser(
        description="service_pulse.py - Linux Systemd Services & TCP Port Dashboard for RayLab"
    )
    parser.add_argument("--scan", "-s", action="store_true", help="Scan services and listening TCP ports")
    parser.add_argument("--services", action="store_true", help="Display only systemd services status")
    parser.add_argument("--ports", action="store_true", help="Display only listening TCP ports")
    parser.add_argument("--free-port", type=int, metavar="PORT", help="Safely terminate process holding port")
    parser.add_argument("--json", "-j", action="store_true", help="Output raw JSON format")

    args = parser.parse_args()
    sp = ServicePulse()

    if args.free_port:
        res = sp.free_port(args.free_port)
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else format_free_port_markdown(res))
        return 0 if res.get("success") else 1

    if args.services:
        services = sp.check_all_services()
        print(json.dumps(services, indent=2, ensure_ascii=False) if args.json else format_scan_markdown({"services": services, "ports": []}))
        return 0

    if args.ports:
        ports = sp.scan_ports()
        print(json.dumps(ports, indent=2, ensure_ascii=False) if args.json else format_scan_markdown({"services": [], "ports": ports}))
        return 0

    full = sp.full_scan()
    print(json.dumps(full, indent=2, ensure_ascii=False) if args.json else format_scan_markdown(full))
    return 0


if __name__ == "__main__":
    sys.exit(main())
