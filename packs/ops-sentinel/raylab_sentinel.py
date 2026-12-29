#!/usr/bin/env python3
"""
raylab_sentinel.py - Autonomous Background Cluster Heartbeat & Telemetry Sentinel.
Part of Project Catalyst (Phase 6).

Monitors (configured via CATALYST_CLUSTER_CONFIG or RFC 5737 defaults):
- node_primary (e.g. primary server TCP 22)
- node_standby (e.g. standby workstation TCP 22)
- node_mobile (local hub)
- esp32 (optional HTTP port 80)

Features:
- State Transition Detection (ONLINE -> OFFLINE, OFFLINE -> ONLINE)
- 1800s (30m) Alert Debounce per node to prevent spam
- Sub-millisecond state caching in AgentMemory
- Systemd user service/timer automation
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# Import peer catalyst modules
try:
    from agent_memory import AgentMemory
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from agent_memory import AgentMemory

try:
    from agent_notify import AgentNotifier
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from agent_notify import AgentNotifier

try:
    from catalyst.agent_memory import resolve_local_node_id
except ImportError:
    try:
        from agent_memory import resolve_local_node_id
    except ImportError:
        def resolve_local_node_id() -> str:
            env_id = os.environ.get("CATALYST_NODE_ID", "").strip().lower()
            if env_id:
                return re.sub(r"[^a-z0-9_]", "_", env_id)
            raw = socket.gethostname().lower().strip()
            if "server" in raw:
                return "home_server"
            if any(k in raw for k in ("mobile", "tablet")):
                return "tablet"
            if any(k in raw for k in ("edge", "car")):
                return "car_ipc"
            if any(k in raw for k in ("standby", "win")):
                return "windows_pc"
            return re.sub(r"[^a-z0-9_]", "_", raw)


def _load_nodes_from_config() -> Optional[Dict[str, Dict[str, Any]]]:
    """Load sentinel node definitions from cluster JSON config when present."""
    candidates = [
        os.environ.get("CATALYST_CLUSTER_CONFIG", ""),
        os.path.join(os.path.expanduser("~"), ".config", "raylab-agent-os", "cluster.json"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                nodes = data.get("nodes") if isinstance(data, dict) else None
                if isinstance(nodes, dict) and nodes:
                    return nodes
            except Exception:
                continue
    return None


def get_default_nodes() -> Dict[str, Dict[str, Any]]:
    """Returns dynamic cluster node configurations from cluster config or RFC 5737 defaults."""
    loaded = _load_nodes_from_config()
    if loaded:
        return loaded

    local_id = resolve_local_node_id()
    esp32_ip = os.environ.get("ESP32_HID_IP", "").strip()
    nodes: Dict[str, Dict[str, Any]] = {
        "home_server": {
            "name": "home_server",
            "display_name": "🖥️ Primary Server",
            "type": "local" if local_id == "home_server" else "tcp_port",
            "primary_ip": "127.0.0.1" if local_id == "home_server" else os.environ.get("SENTINEL_PRIMARY_IP", "192.0.2.10"),
            "fallback_ip": os.environ.get("SENTINEL_PRIMARY_FALLBACK_IP"),
            "port": 22,
            "timeout": 2.5,
        },
        "windows_pc": {
            "name": "windows_pc",
            "display_name": "🏭 Standby Workstation",
            "type": "local" if local_id == "windows_pc" else "tcp_port",
            "primary_ip": "127.0.0.1" if local_id == "windows_pc" else os.environ.get("SENTINEL_STANDBY_IP", "192.0.2.11"),
            "fallback_ip": os.environ.get("SENTINEL_STANDBY_FALLBACK_IP"),
            "port": 22,
            "timeout": 2.5,
            "is_standby": True,
            "optional": True,
        },
        "tablet": {
            "name": "tablet",
            "display_name": "📱 Mobile Hub",
            "type": "local" if local_id == "tablet" else "tcp_port",
            "primary_ip": "127.0.0.1" if local_id == "tablet" else os.environ.get("SENTINEL_MOBILE_IP", "192.0.2.12"),
            "fallback_ip": os.environ.get("SENTINEL_MOBILE_FALLBACK_IP"),
            "port": 22,
            "timeout": 2.5,
        },
        "car_ipc": {
            "name": "car_ipc",
            "display_name": "🚗 Edge Node",
            "type": "local" if local_id == "car_ipc" else "tcp_port",
            "primary_ip": "127.0.0.1" if local_id == "car_ipc" else os.environ.get("SENTINEL_EDGE_IP", "192.0.2.13"),
            "fallback_ip": os.environ.get("SENTINEL_EDGE_FALLBACK_IP"),
            "port": 22,
            "timeout": 2.5,
            "optional": True,
        },
    }
    if esp32_ip:
        nodes["esp32"] = {
            "name": "esp32",
            "display_name": "⚡ ESP32 Core",
            "type": "http",
            "primary_ip": esp32_ip,
            "fallback_ip": None,
            "url": f"http://{esp32_ip}/",
            "port": 80,
            "timeout": 2.5,
        }
    return nodes


DEFAULT_NODES: Dict[str, Dict[str, Any]] = get_default_nodes()

ALERT_DEBOUNCE_SECS = 1800.0  # 30 minutes cooldown
SENTINEL_NAMESPACE = "sentinel"


class RayLabSentinel:
    """Monitors RayLab cluster node health, detects state changes, and sends alerts."""

    def __init__(
        self,
        nodes: Optional[Dict[str, Dict[str, Any]]] = None,
        memory: Optional[AgentMemory] = None,
        notifier: Optional[AgentNotifier] = None,
        debounce_seconds: float = ALERT_DEBOUNCE_SECS,
    ):
        """Initializes the RayLabSentinel monitor."""
        self.nodes = nodes or DEFAULT_NODES
        self.memory = memory or AgentMemory()
        self.notifier = notifier or AgentNotifier()
        self.debounce_seconds = debounce_seconds

    def _probe_local(self, node_cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
        """Probes local node."""
        return {
            "name": node_cfg["name"],
            "display_name": node_cfg.get("display_name", node_cfg["name"]),
            "status": "ONLINE",
            "channel": "Localhost",
            "active_ip": "127.0.0.1",
            "port": None,
            "latency_ms": 0.1,
            "timestamp": now,
            "error": None,
        }

    def _probe_http(self, node_cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
        """Probes HTTP endpoint with TCP socket fallback."""
        url = node_cfg.get("url", f"http://{node_cfg.get('primary_ip')}:{node_cfg.get('port', 80)}/")
        ip = node_cfg.get("primary_ip", "127.0.0.1")
        port = node_cfg.get("port", 80)
        timeout = float(node_cfg.get("timeout", 2.5))
        display_name = node_cfg.get("display_name", node_cfg["name"])

        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "RayLab-Sentinel/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                latency = (time.perf_counter() - t0) * 1000.0
                return {
                    "name": node_cfg["name"],
                    "display_name": display_name,
                    "status": "ONLINE",
                    "channel": "HTTP",
                    "active_ip": ip,
                    "port": port,
                    "latency_ms": round(latency, 2),
                    "timestamp": now,
                    "error": None,
                }
        except Exception as http_err:
            try:
                t0_sock = time.perf_counter()
                sock = socket.create_connection((ip, port), timeout=timeout)
                sock.close()
                latency = (time.perf_counter() - t0_sock) * 1000.0
                return {
                    "name": node_cfg["name"],
                    "display_name": display_name,
                    "status": "ONLINE",
                    "channel": "TCP",
                    "active_ip": ip,
                    "port": port,
                    "latency_ms": round(latency, 2),
                    "timestamp": now,
                    "error": None,
                }
            except Exception as sock_err:
                return {
                    "name": node_cfg["name"],
                    "display_name": display_name,
                    "status": "OFFLINE",
                    "channel": None,
                    "active_ip": ip,
                    "port": port,
                    "latency_ms": None,
                    "timestamp": now,
                    "error": str(sock_err or http_err),
                }

    def _probe_tcp(self, node_cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
        """Probes TCP port with primary LAN and fallback Tailscale routes."""
        primary_ip = node_cfg.get("primary_ip")
        fallback_ip = node_cfg.get("fallback_ip")
        port = node_cfg.get("port", 22)
        timeout = float(node_cfg.get("timeout", 2.5))
        display_name = node_cfg.get("display_name", node_cfg["name"])

        if primary_ip:
            t0 = time.perf_counter()
            try:
                sock = socket.create_connection((primary_ip, port), timeout=timeout)
                sock.close()
                latency = (time.perf_counter() - t0) * 1000.0
                return {
                    "name": node_cfg["name"],
                    "display_name": display_name,
                    "status": "ONLINE",
                    "channel": "LAN",
                    "active_ip": primary_ip,
                    "port": port,
                    "latency_ms": round(latency, 2),
                    "timestamp": now,
                    "error": None,
                }
            except Exception:
                pass

        if fallback_ip:
            t0 = time.perf_counter()
            try:
                sock = socket.create_connection((fallback_ip, port), timeout=timeout)
                sock.close()
                latency = (time.perf_counter() - t0) * 1000.0
                return {
                    "name": node_cfg["name"],
                    "display_name": display_name,
                    "status": "ONLINE",
                    "channel": "Tailscale",
                    "active_ip": fallback_ip,
                    "port": port,
                    "latency_ms": round(latency, 2),
                    "timestamp": now,
                    "error": None,
                }
            except Exception as fallback_err:
                return {
                    "name": node_cfg["name"],
                    "display_name": display_name,
                    "status": "OFFLINE",
                    "channel": None,
                    "active_ip": None,
                    "port": port,
                    "latency_ms": None,
                    "timestamp": now,
                    "error": f"LAN & Tailscale failed: {fallback_err}",
                }

        return {
            "name": node_cfg["name"],
            "display_name": display_name,
            "status": "OFFLINE",
            "channel": None,
            "active_ip": None,
            "port": port,
            "latency_ms": None,
            "timestamp": now,
            "error": "Connection unreachable",
        }

    def probe_node(self, node_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Probes a single node and returns its live state."""
        node_type = node_cfg.get("type", "tcp_port")
        now = time.time()

        if node_type == "local":
            return self._probe_local(node_cfg, now)
        elif node_type == "http":
            return self._probe_http(node_cfg, now)
        return self._probe_tcp(node_cfg, now)

    def _get_stored_state(self) -> Dict[str, Any]:
        """Retrieves stored cluster state from AgentMemory."""
        val = self.memory.get("cluster_state", namespace=SENTINEL_NAMESPACE, default={})
        return val if isinstance(val, dict) else {}

    def _save_stored_state(self, state: Dict[str, Any]) -> None:
        """Saves active cluster state into AgentMemory for sub-millisecond lookups."""
        self.memory.set("cluster_state", state, namespace=SENTINEL_NAMESPACE)
        self.memory.set("last_scan_time", time.time(), namespace=SENTINEL_NAMESPACE)
        for node_name, info in state.get("nodes", {}).items():
            self.memory.set(f"node_status_{node_name}", info.get("status", "UNKNOWN"), namespace=SENTINEL_NAMESPACE)

    def _dispatch_alert(
        self,
        node_name: str,
        display_name: str,
        transition_type: str,
        live: Dict[str, Any],
        cfg: Dict[str, Any],
        now: float,
        dry_run: bool,
    ) -> Dict[str, Any]:
        """Builds and dispatches alert message for state transition."""
        if transition_type == "OFFLINE":
            title = f"🚨 [ALERT] Node Offline: {display_name}"
            msg = (
                f"Node '{node_name}' ({display_name}) went OFFLINE!\n"
                f"Target: {cfg.get('primary_ip')}:{cfg.get('port')}\n"
                f"Error: {live.get('error')}\n"
                f"Time: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))}"
            )
            priority = "urgent"
            tags = ["warning", "skull", "satellite"]
        elif transition_type == "ONLINE":
            title = f"✅ [RECOVERY] Node Online: {display_name}"
            msg = (
                f"Node '{node_name}' ({display_name}) is back ONLINE.\n"
                f"Route: {live.get('channel')} ({live.get('active_ip')})\n"
                f"Latency: {live.get('latency_ms', 0):.1f}ms\n"
                f"Time: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))}"
            )
            priority = "default"
            tags = ["white_check_mark", "tada", "satellite"]
        else:
            title = f"ℹ️ [STATUS] {display_name} is {live['status']}"
            msg = f"Status: {live['status']} | Route: {live.get('channel')} | Latency: {live.get('latency_ms')}ms"
            priority = "default"
            tags = ["information_source"]

        res = self.notifier.send(
            message=msg,
            title=title,
            priority=priority,
            tags=tags,
            dry_run=dry_run,
        )

        self.memory.remember(
            event=f"Sentinel Node {node_name} -> {transition_type}",
            details={
                "node": node_name,
                "status": live["status"],
                "latency_ms": live.get("latency_ms"),
                "error": live.get("error"),
            },
            namespace=SENTINEL_NAMESPACE,
        )
        return res

    def scan_and_reconcile(
        self,
        force_notify: bool = False,
        dry_run_notify: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes a scan cycle across all cluster nodes:
        - Detects state transitions (ONLINE -> OFFLINE, OFFLINE -> ONLINE)
        - Debounces alerts
        - Logs memory episodes
        """
        stored = self._get_stored_state()
        stored_nodes = stored.get("nodes", {})
        now = time.time()

        # Flush/replay any pending offline outbox entries
        try:
            if hasattr(self.memory, "replay_outbox"):
                self.memory.replay_outbox()
        except Exception:
            pass

        live_results: Dict[str, Any] = {}
        transitions: List[Dict[str, Any]] = []
        notifications_sent: List[Dict[str, Any]] = []

        for name, cfg in self.nodes.items():
            live = self.probe_node(cfg)
            prev = stored_nodes.get(name, {})
            prev_status = prev.get("status", "UNKNOWN")
            current_status = live["status"]
            last_alert = prev.get("last_alert_time", 0.0)

            live["last_alert_time"] = last_alert
            live["consecutive_failures"] = (prev.get("consecutive_failures", 0) + 1) if current_status == "OFFLINE" else 0

            # State transition detection
            transition_type = None
            if prev_status == "ONLINE" and current_status == "OFFLINE":
                transition_type = "OFFLINE"
            elif prev_status == "OFFLINE" and current_status == "ONLINE":
                transition_type = "ONLINE"
            elif force_notify:
                transition_type = "FORCE_STATUS"

            if transition_type is not None:
                transitions.append({
                    "node": name,
                    "display_name": live["display_name"],
                    "from_status": prev_status,
                    "to_status": current_status,
                    "type": transition_type,
                    "channel": live.get("channel"),
                    "latency_ms": live.get("latency_ms"),
                })

                time_since_last_alert = now - last_alert
                is_optional = cfg.get("optional", False) or cfg.get("is_standby", False)
                should_alert = force_notify or (time_since_last_alert >= self.debounce_seconds) or (transition_type == "ONLINE")
                if transition_type == "OFFLINE" and is_optional and not force_notify:
                    should_alert = False

                if should_alert:
                    live["last_alert_time"] = now
                    notify_res = self._dispatch_alert(
                        name, live["display_name"], transition_type, live, cfg, now, dry_run_notify
                    )
                    notifications_sent.append({
                        "node": name,
                        "type": transition_type,
                        "result": notify_res,
                    })

            live_results[name] = live

        new_cluster_state = {"timestamp": now, "nodes": live_results}
        self._save_stored_state(new_cluster_state)

        online_count = sum(1 for n in live_results.values() if n["status"] == "ONLINE")
        total_count = len(live_results)

        return {
            "timestamp": now,
            "total_nodes": total_count,
            "online_nodes": online_count,
            "offline_nodes": total_count - online_count,
            "nodes": live_results,
            "transitions": transitions,
            "notifications_sent": notifications_sent,
        }

    def get_status(self) -> Dict[str, Any]:
        """Returns cached cluster state or performs live probe if cache is empty."""
        stored = self._get_stored_state()
        if stored and "nodes" in stored:
            return stored
        return self.scan_and_reconcile()


def get_systemd_user_paths() -> Tuple[str, str, str]:
    """Returns (unit_dir, service_path, timer_path)."""
    user_unit_dir = os.path.expanduser("~/.config/systemd/user")
    service_path = os.path.join(user_unit_dir, "raylab-sentinel.service")
    timer_path = os.path.join(user_unit_dir, "raylab-sentinel.timer")
    return user_unit_dir, service_path, timer_path


def install_systemd_service() -> Dict[str, Any]:
    """Installs and enables raylab-sentinel systemd user service & timer."""
    unit_dir, service_path, timer_path = get_systemd_user_paths()
    os.makedirs(unit_dir, exist_ok=True)

    sentinel_bin = shutil.which("raylab-sentinel") or os.path.expanduser("~/.local/bin/raylab-sentinel")

    service_content = f"""[Unit]
Description=RayLab Sentinel Cluster Heartbeat & Alert Watcher
After=network.target

[Service]
Type=oneshot
ExecStart={sentinel_bin} run-once
StandardOutput=journal
StandardError=journal
"""

    timer_content = """[Unit]
Description=Run RayLab Sentinel Heartbeat Watcher every 5 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=5min
Persistent=true

[Install]
WantedBy=timers.target
"""

    with open(service_path, "w", encoding="utf-8") as f:
        f.write(service_content)

    with open(timer_path, "w", encoding="utf-8") as f:
        f.write(timer_content)

    cmds = [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "raylab-sentinel.timer"],
        ["systemctl", "--user", "start", "raylab-sentinel.timer"],
    ]

    for cmd in cmds:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            return {
                "success": False,
                "error": f"Command '{' '.join(cmd)}' failed: {res.stderr.strip()}",
            }

    return {
        "success": True,
        "service_path": service_path,
        "timer_path": timer_path,
        "timer_interval": "5 minutes (OnUnitActiveSec=5min, OnBootSec=1min)",
    }


def uninstall_systemd_service() -> Dict[str, Any]:
    """Stops, disables, and removes raylab-sentinel systemd service & timer."""
    unit_dir, service_path, timer_path = get_systemd_user_paths()

    subprocess.run(["systemctl", "--user", "stop", "raylab-sentinel.timer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["systemctl", "--user", "disable", "raylab-sentinel.timer"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if os.path.exists(service_path):
        os.remove(service_path)
    if os.path.exists(timer_path):
        os.remove(timer_path)

    subprocess.run(["systemctl", "--user", "daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return {
        "success": True,
        "removed": [service_path, timer_path],
    }


def _print_status_table(state: Dict[str, Any]) -> None:
    """Formats and prints the human-readable cluster status table."""
    t_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(state.get("timestamp", time.time())))
    nodes = state.get("nodes", {})
    print(f"🛰️  RayLab Cluster Sentinel Status [{t_str}]")
    print("=" * 60)
    for name, info in nodes.items():
        st = info.get("status", "UNKNOWN")
        icon = "🟢" if st == "ONLINE" else "🔴"
        ch = info.get("channel") or "-"
        lat = f"{info.get('latency_ms', 0):.1f}ms" if info.get("latency_ms") is not None else "-"
        ip = info.get("active_ip") or "-"
        err = f" (Error: {info.get('error')})" if info.get("error") else ""
        print(f" {icon} {info.get('display_name', name):<22} | {st:<7} | Route: {ch:<9} | Lat: {lat:<7} | IP: {ip}{err}")
    print("=" * 60)


def main() -> None:
    """Main CLI entrypoint for raylab-sentinel."""
    parser = argparse.ArgumentParser(
        description="RayLab Sentinel Cluster Heartbeat & Telemetry Monitor (Project Catalyst Phase 6)"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # status
    p_status = subparsers.add_parser("status", help="Get cluster heartbeat status")
    p_status.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    # run-once
    p_run = subparsers.add_parser("run-once", help="Run a single heartbeat probe cycle")
    p_run.add_argument("--notify", action="store_true", help="Force notification dispatch")
    p_run.add_argument("--dry-run", action="store_true", help="Simulate notifications")
    p_run.add_argument("--json", action="store_true", help="Output JSON")

    # install-service
    p_inst = subparsers.add_parser("install-service", help="Install & start systemd timer (every 5 min)")
    p_inst.add_argument("--json", action="store_true", help="Output JSON")

    # uninstall-service
    p_uninst = subparsers.add_parser("uninstall-service", help="Remove systemd timer & service")
    p_uninst.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args()
    sentinel = RayLabSentinel()

    if args.command == "status":
        state = sentinel.get_status()
        if args.json:
            print(json.dumps(state, indent=2, ensure_ascii=False))
        else:
            _print_status_table(state)

    elif args.command == "run-once":
        res = sentinel.scan_and_reconcile(force_notify=args.notify, dry_run_notify=args.dry_run)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(f"Scan complete: {res['online_nodes']}/{res['total_nodes']} nodes online.")

    elif args.command == "install-service":
        res = install_systemd_service()
        if args.json:
            print(json.dumps(res, indent=2))
        elif res.get("success"):
            print(f"[OK] Systemd timer installed ({res.get('timer_interval')}).")
        else:
            print(f"[Error] {res.get('error')}", file=sys.stderr)
            sys.exit(1)

    elif args.command == "uninstall-service":
        res = uninstall_systemd_service()
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print("[OK] RayLab Sentinel systemd user timer & service removed.")


if __name__ == "__main__":
    main()
