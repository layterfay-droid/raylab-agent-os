#!/usr/bin/env python3
"""
node_exec.py - Fast Multi-Node Remote Command Runner for RayLab Cluster.
Part of Project Catalyst (Phase 5).

Supports:
- Dynamic cluster nodes loaded from cluster_config (CATALYST_CLUSTER_CONFIG / cluster.json / RFC 5737 defaults).
- Auto primary-IP check with seamless fallback-IP (mesh/VPN) failover.
- Parallel multi-node execution (--all).
- Structured JSON and Markdown reporting.
"""

import argparse
import concurrent.futures
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    from catalyst.cluster_config import (
        get_cluster_nodes as _cfg_get_nodes,
        get_node_aliases as _cfg_get_aliases,
        get_primary_node_id as _cfg_get_primary,
        resolve_local_node_id,
    )
except ImportError:
    try:
        from cluster_config import (
            get_cluster_nodes as _cfg_get_nodes,
            get_node_aliases as _cfg_get_aliases,
            get_primary_node_id as _cfg_get_primary,
            resolve_local_node_id,
        )
    except ImportError:
        def resolve_local_node_id() -> str:
            raw = socket.gethostname().lower().strip()
            return re.sub(r"[^a-z0-9_-]", "_", raw) or "local-node"

        def _cfg_get_nodes() -> Dict[str, Dict[str, Any]]:
            local_id = resolve_local_node_id()
            return {
                "node-primary": {
                    "name": "node-primary",
                    "display_name": "Primary Server",
                    "role": "Primary Compute & AI Server",
                    "primary_ip": "127.0.0.1" if local_id == "node-primary" else "192.0.2.10",
                    "fallback_ip": "198.51.100.10",
                    "user": "user",
                    "port": 22,
                    "is_local": (local_id == "node-primary"),
                }
            }

        def _cfg_get_aliases() -> Dict[str, str]:
            local_id = resolve_local_node_id()
            return {"local": local_id, "localhost": local_id, "primary": "node-primary"}

        def _cfg_get_primary() -> str:
            return "node-primary"


def get_default_nodes() -> Dict[str, Dict[str, Any]]:
    """Returns dynamic cluster node configurations based on cluster_config and host identity."""
    return _cfg_get_nodes()


DEFAULT_NODES: Dict[str, Dict[str, Any]] = get_default_nodes()

NODE_ALIASES: Dict[str, str] = _cfg_get_aliases()


def normalize_node_name(name: str) -> str:
    """Normalize node name and aliases."""
    cleaned = (name or "").strip().lower()
    return NODE_ALIASES.get(cleaned, cleaned)


def check_tcp_port(ip: str, port: int = 22, timeout: float = 1.0) -> Tuple[bool, float]:
    """Test TCP socket reachability and return (is_online, latency_ms)."""
    t0 = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return True, latency_ms
    except (socket.timeout, OSError, ConnectionRefusedError):
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return False, latency_ms


def probe_remote_candidate(ip: Optional[str], port: int, timeout: float) -> Optional[float]:
    """Probe a candidate remote IP port and return latency if online, else None."""
    if not ip:
        return None
    ok, lat = check_tcp_port(ip, port=port, timeout=timeout)
    return lat if ok else None


class NodeExecutor:
    """Multi-Node SSH & Local Command Runner for RayLab."""

    def __init__(self, nodes: Optional[Dict[str, Dict[str, Any]]] = None):
        self.nodes = nodes or DEFAULT_NODES

    def get_node_config(self, node_name: str) -> Optional[Dict[str, Any]]:
        """Get configuration dictionary for a node name or alias."""
        normalized = normalize_node_name(node_name)
        return self.nodes.get(normalized)

    def resolve_best_connection(self, node_name: str, check_timeout: float = 1.2) -> Dict[str, Any]:
        """
        Probe node reachability: LAN first -> Tailscale fallback.
        Returns dict with status, target IP, connection mode ('local', 'lan', 'tailscale', 'offline'), latency.
        """
        cfg = self.get_node_config(node_name)
        if not cfg:
            return {
                "node": node_name,
                "reachable": False,
                "ip": None,
                "mode": "unknown",
                "latency_ms": -1.0,
                "error": f"Unknown node: '{node_name}'",
            }

        if cfg.get("is_local"):
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "reachable": True,
                "ip": "127.0.0.1",
                "mode": "local",
                "latency_ms": 0.0,
                "user": cfg.get("user", "user"),
                "port": cfg.get("port", 22),
            }

        return self._resolve_remote_connection(cfg, check_timeout)

    def _resolve_remote_connection(self, cfg: Dict[str, Any], check_timeout: float) -> Dict[str, Any]:
        """Internal helper to probe LAN primary followed by Tailscale fallback."""
        primary_ip = cfg.get("primary_ip")
        fallback_ip = cfg.get("fallback_ip")
        port = cfg.get("port", 22)

        # 1. Probe primary candidate
        primary_lat = probe_remote_candidate(primary_ip, port, check_timeout)
        if primary_lat is not None:
            primary_mode = "tailscale" if primary_ip and primary_ip.startswith("100.") else "lan"
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "reachable": True,
                "ip": primary_ip,
                "mode": primary_mode,
                "latency_ms": primary_lat,
                "user": cfg.get("user", "user"),
                "port": port,
            }

        # 2. Probe fallback candidate
        fallback_lat = probe_remote_candidate(fallback_ip, port, check_timeout)
        if fallback_lat is not None:
            fallback_mode = "tailscale" if fallback_ip and fallback_ip.startswith("100.") else "lan"
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "reachable": True,
                "ip": fallback_ip,
                "mode": fallback_mode,
                "latency_ms": fallback_lat,
                "user": cfg.get("user", "user"),
                "port": port,
            }

        return {
            "node": cfg["name"],
            "display_name": cfg["display_name"],
            "reachable": False,
            "ip": primary_ip or fallback_ip,
            "mode": "offline",
            "latency_ms": -1.0,
            "user": cfg.get("user", "user"),
            "port": port,
            "error": "Node unreachable on both LAN and Tailscale",
        }

    def list_nodes_status(self, check_timeout: float = 1.2) -> List[Dict[str, Any]]:
        """Probe all configured nodes concurrently."""
        results: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(self.nodes)) as executor:
            future_to_node = {
                executor.submit(self.resolve_best_connection, name, check_timeout): name
                for name in self.nodes.keys()
            }
            for future in concurrent.futures.as_completed(future_to_node):
                try:
                    res = future.result()
                    results.append(res)
                except Exception as e:
                    node = future_to_node[future]
                    results.append({
                        "node": node,
                        "reachable": False,
                        "ip": None,
                        "mode": "error",
                        "latency_ms": -1.0,
                        "error": str(e),
                    })
        node_order = list(self.nodes.keys())
        results.sort(key=lambda x: node_order.index(x["node"]) if x["node"] in node_order else 999)
        return results

    def _execute_local(self, cfg: Dict[str, Any], cmd_str: str, timeout: int, t_start: float) -> Dict[str, Any]:
        """Execute command locally via subprocess."""
        try:
            proc = subprocess.run(
                cmd_str,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                executable="/bin/bash",
            )
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "ip": "127.0.0.1",
                "mode": "local",
                "duration_ms": duration_ms,
                "command": cmd_str,
            }
        except subprocess.TimeoutExpired:
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": False,
                "returncode": 124,
                "stdout": "",
                "stderr": f"Command timed out after {timeout}s",
                "ip": "127.0.0.1",
                "mode": "local",
                "duration_ms": duration_ms,
                "command": cmd_str,
            }
        except Exception as e:
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": str(e),
                "ip": "127.0.0.1",
                "mode": "local",
                "duration_ms": duration_ms,
                "command": cmd_str,
            }

    def _execute_remote_ssh(
        self,
        cfg: Dict[str, Any],
        probe: Dict[str, Any],
        cmd_str: str,
        timeout: int,
        check_timeout: float,
        t_start: float,
    ) -> Dict[str, Any]:
        """Execute remote command over SSH."""
        target_ip = probe["ip"]
        target_user = probe.get("user", "user")
        target_port = str(probe.get("port", 22))

        ssh_cmd = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectionAttempts=1",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"ConnectTimeout={max(2, int(check_timeout * 2))}",
            "-p", target_port,
            f"{target_user}@{target_ip}",
            cmd_str,
        ]

        try:
            proc = subprocess.run(
                ssh_cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "ip": target_ip,
                "mode": probe.get("mode", "remote"),
                "duration_ms": duration_ms,
                "command": cmd_str,
            }
        except subprocess.TimeoutExpired:
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": False,
                "returncode": 124,
                "stdout": "",
                "stderr": f"Remote execution timed out after {timeout}s",
                "ip": target_ip,
                "mode": probe.get("mode", "remote"),
                "duration_ms": duration_ms,
                "command": cmd_str,
            }
        except Exception as e:
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": str(e),
                "ip": target_ip,
                "mode": probe.get("mode", "remote"),
                "duration_ms": duration_ms,
                "command": cmd_str,
            }

    def execute_on_node(
        self,
        node_name: str,
        command: Union[str, List[str]],
        timeout: int = 15,
        check_timeout: float = 1.2,
    ) -> Dict[str, Any]:
        """Execute command on target node with reachability check."""
        normalized = normalize_node_name(node_name)
        cfg = self.get_node_config(normalized)
        cmd_str = command if isinstance(command, str) else " ".join(command)
        t_start = time.perf_counter()

        if not cfg:
            return {
                "node": node_name,
                "success": False,
                "returncode": -1,
                "stdout": "",
                "stderr": f"Unknown target node '{node_name}'. Available: {list(self.nodes.keys())}",
                "ip": None,
                "mode": "unknown",
                "duration_ms": 0.0,
                "command": cmd_str,
            }

        if cfg.get("is_local"):
            return self._execute_local(cfg, cmd_str, timeout, t_start)

        probe = self.resolve_best_connection(normalized, check_timeout=check_timeout)
        if not probe.get("reachable"):
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "node": cfg["name"],
                "display_name": cfg["display_name"],
                "success": False,
                "returncode": 255,
                "stdout": "",
                "stderr": f"Node '{cfg['name']}' is unreachable ({probe.get('error', 'offline')})",
                "ip": probe.get("ip"),
                "mode": probe.get("mode", "offline"),
                "duration_ms": duration_ms,
                "command": cmd_str,
            }

        return self._execute_remote_ssh(cfg, probe, cmd_str, timeout, check_timeout, t_start)

    def execute_all(
        self,
        command: Union[str, List[str]],
        timeout: int = 15,
        check_timeout: float = 1.2,
    ) -> Dict[str, Dict[str, Any]]:
        """Run command concurrently across all defined cluster nodes."""
        results: Dict[str, Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(self.nodes)) as executor:
            future_to_node = {
                executor.submit(
                    self.execute_on_node,
                    node_name,
                    command,
                    timeout,
                    check_timeout,
                ): node_name
                for node_name in self.nodes.keys()
            }
            for future in concurrent.futures.as_completed(future_to_node):
                node = future_to_node[future]
                try:
                    res = future.result()
                    results[node] = res
                except Exception as e:
                    results[node] = {
                        "node": node,
                        "success": False,
                        "returncode": -1,
                        "stdout": "",
                        "stderr": str(e),
                        "ip": None,
                        "mode": "error",
                        "duration_ms": 0.0,
                        "command": command if isinstance(command, str) else " ".join(command),
                    }
        return results


def format_list_nodes_markdown(nodes: List[Dict[str, Any]]) -> str:
    """Format node reachability list into Markdown table."""
    lines = [
        "### 🌐 RayLab Cluster Nodes Status",
        "| Node | Display Name | Target IP | Route / Mode | Latency | Status |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for n in nodes:
        node_id = n.get("node", "unknown")
        disp = n.get("display_name", node_id)
        ip = n.get("ip") or "N/A"
        mode = n.get("mode", "offline").upper()
        lat = f"{n['latency_ms']:.1f} ms" if n.get("latency_ms", -1) >= 0 else "-"
        status = "🟢 ONLINE" if n.get("reachable") else "🔴 OFFLINE"
        lines.append(f"| `{node_id}` | {disp} | `{ip}` | `{mode}` | {lat} | **{status}** |")

    return "\n".join(lines)


def format_execution_markdown(result: Dict[str, Any]) -> str:
    """Format single execution result into structured Markdown."""
    node = result.get("node", "unknown")
    disp = result.get("display_name", node)
    success = result.get("success", False)
    code = result.get("returncode", -1)
    ip = result.get("ip") or "N/A"
    mode = result.get("mode", "unknown")
    duration = result.get("duration_ms", 0.0)
    cmd = result.get("command", "")
    status_icon = "✅" if success else "❌"

    lines = [
        f"### {status_icon} Node Execution: {disp} (`{node}`)",
        f"- **Command**: `{cmd}`",
        f"- **Target IP**: `{ip}` (Route: `{mode}`)",
        f"- **Exit Code**: `{code}` | **Duration**: `{duration:.1f} ms`",
        "",
    ]

    stdout = (result.get("stdout") or "").strip()
    stderr = (result.get("stderr") or "").strip()

    if stdout:
        lines.append("**Stdout**:")
        lines.append("```text")
        lines.append(stdout)
        lines.append("```")

    if stderr:
        lines.append("**Stderr**:")
        lines.append("```text")
        lines.append(stderr)
        lines.append("```")

    if not stdout and not stderr:
        lines.append("*(No output returned)*")

    return "\n".join(lines)


def format_multi_execution_markdown(results: Dict[str, Dict[str, Any]]) -> str:
    """Format multi-node execution results."""
    lines = ["### 🚀 RayLab Multi-Node Cluster Execution Results", ""]
    for node_name, res in results.items():
        lines.append(format_execution_markdown(res))
        lines.append("\n---\n")
    return "\n".join(lines)


def _parse_cli_target_and_cmd(args: argparse.Namespace) -> Tuple[str, str, bool]:
    """Extract target node, command string, and all-flag from parsed args."""
    target_node = args.node
    cmd_parts: List[str] = []
    is_all = args.all

    pos = args.target_or_cmd
    if pos:
        first_token = pos[0].lower()
        if target_node is None and (first_token in DEFAULT_NODES or first_token in NODE_ALIASES or first_token == "all"):
            if first_token == "all":
                is_all = True
            else:
                target_node = pos[0]
            cmd_parts = pos[1:]
        else:
            cmd_parts = pos

    if not is_all and not target_node:
        target_node = _cfg_get_primary()

    return target_node, " ".join(cmd_parts), is_all


def main() -> int:
    """CLI Entry point for node_exec."""
    parser = argparse.ArgumentParser(
        description="node_exec.py - Fast Multi-Node Remote Command Runner for RayLab Cluster"
    )
    parser.add_argument("target_or_cmd", nargs="*", help="Target node followed by command")
    parser.add_argument("--node", "-n", type=str, default=None, help="Target node name")
    parser.add_argument("--all", "-a", action="store_true", help="Execute across all cluster nodes")
    parser.add_argument("--list-nodes", "-l", action="store_true", help="List all cluster nodes status")
    parser.add_argument("--timeout", "-t", type=int, default=15, help="Execution timeout in seconds")
    parser.add_argument("--json", "-j", action="store_true", help="Output JSON format")

    args = parser.parse_args()
    executor = NodeExecutor()

    if args.list_nodes:
        statuses = executor.list_nodes_status()
        print(json.dumps(statuses, indent=2, ensure_ascii=False) if args.json else format_list_nodes_markdown(statuses))
        return 0

    target_node, full_command, is_all = _parse_cli_target_and_cmd(args)

    if not full_command:
        statuses = executor.list_nodes_status()
        print(json.dumps(statuses, indent=2, ensure_ascii=False) if args.json else format_list_nodes_markdown(statuses))
        return 0

    if is_all:
        multi_res = executor.execute_all(full_command, timeout=args.timeout)
        print(json.dumps(multi_res, indent=2, ensure_ascii=False) if args.json else format_multi_execution_markdown(multi_res))
        return 0 if all(r.get("success", False) for r in multi_res.values()) else 1

    res = executor.execute_on_node(target_node, full_command, timeout=args.timeout)
    print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else format_execution_markdown(res))
    return 0 if res.get("success") else (res.get("returncode") or 1)


if __name__ == "__main__":
    sys.exit(main())
