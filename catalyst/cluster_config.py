#!/usr/bin/env python3
"""
cluster_config.py - Single source of truth for cluster topology, endpoints, and defaults.

Loads configuration in order:
  1. $CATALYST_CLUSTER_CONFIG (explicit file path)
  2. ${XDG_CONFIG_HOME:-~/.config}/raylab-agent-os/cluster.json
  3. <repo_root>/config/cluster.example.json
  4. Built-in RFC 5737 documentation defaults (192.0.2.x / 198.51.100.x)

Zero private IPs, personal hostnames, or secrets are hardcoded here.
"""

from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CONFIG_APP_NAME = "raylab-agent-os"

DEFAULT_NTFY_SERVER = "https://ntfy.sh"
DEFAULT_NTFY_TOPIC = ""
DEFAULT_ESP32_HID_IP = "192.0.2.20"

# RFC 5737 documentation-only placeholder nodes (TEST-NET-1 / TEST-NET-2)
BUILTIN_DEFAULT_NODES: Dict[str, Dict[str, Any]] = {
    "node-primary": {
        "name": "node-primary",
        "display_name": "Primary Server",
        "role": "Primary Compute & AI Server",
        "primary_ip": "192.0.2.10",
        "fallback_ip": "198.51.100.10",
        "user": "user",
        "port": 22,
        "ram_gb": 16,
        "standby": False,
        "ollama_url": "http://192.0.2.10:11434",
        "match_hostnames": ["node-primary", "primary", "server"],
    },
    "node-mobile": {
        "name": "node-mobile",
        "display_name": "Mobile Hub",
        "role": "Portable Workstation / Tablet",
        "primary_ip": "192.0.2.11",
        "fallback_ip": "198.51.100.11",
        "user": "user",
        "port": 22,
        "ram_gb": 4,
        "standby": False,
        "ollama_url": "",
        "match_hostnames": ["node-mobile", "mobile", "tablet"],
    },
    "node-edge": {
        "name": "node-edge",
        "display_name": "Edge Node",
        "role": "Edge / Embedded Linux Node",
        "primary_ip": "192.0.2.12",
        "fallback_ip": "198.51.100.12",
        "user": "user",
        "port": 22,
        "ram_gb": 8,
        "standby": True,
        "ollama_url": "",
        "match_hostnames": ["node-edge", "edge"],
    },
    "node-standby": {
        "name": "node-standby",
        "display_name": "Standby Workstation",
        "role": "Secondary / Standby Compute Node",
        "primary_ip": "192.0.2.13",
        "fallback_ip": "198.51.100.13",
        "user": "user",
        "port": 22,
        "ram_gb": 16,
        "standby": True,
        "ollama_url": "http://192.0.2.13:11434",
        "match_hostnames": ["node-standby", "standby", "workstation"],
    },
}


def get_xdg_config_home() -> Path:
    """Return XDG_CONFIG_HOME or ~/.config."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg)
    return Path.home() / ".config"


def get_secrets_env_path() -> Path:
    """Return default secrets.env path outside any synced/repo directory."""
    env_override = os.environ.get("CATALYST_SECRETS_FILE", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override))
    return get_xdg_config_home() / CONFIG_APP_NAME / "secrets.env"


def get_repo_root() -> Path:
    """Return repository root directory (parent of catalyst/)."""
    return Path(__file__).resolve().parent.parent


def get_config_search_paths() -> List[Path]:
    """Return ordered list of cluster config file candidates."""
    candidates: List[Path] = []
    env_cfg = os.environ.get("CATALYST_CLUSTER_CONFIG", "").strip()
    if env_cfg:
        candidates.append(Path(os.path.expanduser(env_cfg)))
    candidates.append(get_xdg_config_home() / CONFIG_APP_NAME / "cluster.json")
    candidates.append(get_repo_root() / "config" / "cluster.example.json")
    return candidates


def load_cluster_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Load cluster configuration JSON from explicit path, env, user config, or example."""
    paths: List[Path] = []
    if config_path:
        paths.append(Path(os.path.expanduser(config_path)))
    paths.extend(get_config_search_paths())

    for path in paths:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                continue

    return {"nodes": dict(BUILTIN_DEFAULT_NODES)}


def _normalize_node_entry(node_id: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize flexible node dict keys into Catalyst's canonical node schema."""
    primary_ip = (
        raw.get("primary_ip")
        or raw.get("lan_ip")
        or raw.get("ip")
        or ""
    )
    fallback_ip = (
        raw.get("fallback_ip")
        or raw.get("tailscale_ip")
        or raw.get("mesh_ip")
        or ""
    )
    user = raw.get("user") or raw.get("ssh_user") or os.environ.get("USER", "user")
    match_hostnames = raw.get("match_hostnames") or raw.get("hostnames") or []
    if isinstance(match_hostnames, str):
        match_hostnames = [match_hostnames]
    match_list = [str(h).lower().strip() for h in match_hostnames if str(h).strip()]
    single_host = str(raw.get("hostname") or "").lower().strip()
    if single_host:
        if single_host not in match_list:
            match_list.append(single_host)
        short_host = single_host.split(".", 1)[0]
        if short_host and short_host not in match_list:
            match_list.append(short_host)
    if node_id.lower() not in match_list:
        match_list.append(node_id.lower())

    ollama_url = raw.get("ollama_url") or ""
    if not ollama_url and raw.get("ollama_port") and primary_ip:
        ollama_url = f"http://{primary_ip}:{raw['ollama_port']}"

    return {
        "name": node_id,
        "display_name": raw.get("display_name") or raw.get("label") or node_id,
        "role": raw.get("role") or "Cluster Node",
        "primary_ip": str(primary_ip),
        "fallback_ip": str(fallback_ip),
        "user": str(user),
        "port": int(raw.get("port", raw.get("ssh_port", 22))),
        "ram_gb": raw.get("ram_gb"),
        "standby": bool(raw.get("standby", False)),
        "ollama_url": str(ollama_url).rstrip("/"),
        "match_hostnames": match_list,
        "aliases": [str(a).lower().strip() for a in raw.get("aliases", []) if str(a).strip()],
    }


def get_raw_nodes_map(config: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """Return normalized node configs keyed by canonical node ID."""
    cfg = config if config is not None else load_cluster_config()
    raw_nodes = cfg.get("nodes")
    result: Dict[str, Dict[str, Any]] = {}

    if isinstance(raw_nodes, dict) and raw_nodes:
        for nid, info in raw_nodes.items():
            if isinstance(info, dict):
                result[str(nid)] = _normalize_node_entry(str(nid), info)
    elif isinstance(raw_nodes, list) and raw_nodes:
        for info in raw_nodes:
            if isinstance(info, dict) and info.get("id") or (isinstance(info, dict) and info.get("name")):
                nid = str(info.get("id") or info.get("name"))
                result[nid] = _normalize_node_entry(nid, info)

    if not result:
        for nid, info in BUILTIN_DEFAULT_NODES.items():
            result[nid] = _normalize_node_entry(nid, info)

    return result


def resolve_local_node_id(config: Optional[Dict[str, Any]] = None) -> str:
    """Resolve the canonical node identifier for the current machine."""
    env_override = os.environ.get("CATALYST_NODE_ID", "").strip()
    if env_override:
        return re.sub(r"[^a-z0-9_-]", "_", env_override.lower())

    hostname = socket.gethostname().lower().strip()
    nodes = get_raw_nodes_map(config)

    # Exact match first
    for nid, info in nodes.items():
        if hostname == nid.lower() or hostname in info.get("match_hostnames", []):
            return nid

    # Substring match fallback
    for nid, info in nodes.items():
        for pattern in info.get("match_hostnames", []):
            if pattern and len(pattern) >= 4 and pattern in hostname:
                return nid

    cleaned = re.sub(r"[^a-z0-9_-]", "_", hostname)
    return cleaned or "local-node"


def get_cluster_nodes(config: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """Return cluster nodes with dynamic localhost / is_local resolution."""
    local_id = resolve_local_node_id(config)
    nodes = get_raw_nodes_map(config)
    resolved: Dict[str, Dict[str, Any]] = {}
    for nid, info in nodes.items():
        entry = dict(info)
        is_local = nid == local_id
        entry["is_local"] = is_local
        if is_local:
            entry["remote_primary_ip"] = entry["primary_ip"]
            entry["primary_ip"] = "127.0.0.1"
        resolved[nid] = entry
    return resolved


def get_node_aliases(config: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Return alias -> canonical node ID lookup map."""
    local_id = resolve_local_node_id(config)
    nodes = get_raw_nodes_map(config)
    aliases: Dict[str, str] = {
        "local": local_id,
        "localhost": local_id,
    }
    for nid, info in nodes.items():
        low = nid.lower()
        aliases[low] = nid
        aliases[low.replace("-", "_")] = nid
        aliases[low.replace("_", "-")] = nid
        if low.startswith("node-"):
            short = low[5:]
            aliases.setdefault(short, nid)
        for alias in info.get("aliases", []):
            aliases.setdefault(alias, nid)
    return aliases


def get_primary_node_id(config: Optional[Dict[str, Any]] = None) -> str:
    """Return configured primary node ID or first non-standby node."""
    cfg = config if config is not None else load_cluster_config()
    explicit = cfg.get("primary_node") or cfg.get("default_primary")
    nodes = get_raw_nodes_map(cfg)
    if explicit and str(explicit) in nodes:
        return str(explicit)
    for nid, info in nodes.items():
        if not info.get("standby", False):
            return nid
    return next(iter(nodes.keys()), "node-primary")


def get_ollama_hosts(config: Optional[Dict[str, Any]] = None) -> List[str]:
    """Return ordered list of Ollama HTTP base URLs."""
    hosts: List[str] = []

    def _add(url: str) -> None:
        cleaned = (url or "").strip().rstrip("/")
        if cleaned and cleaned not in hosts:
            if not cleaned.startswith(("http://", "https://")):
                cleaned = f"http://{cleaned}"
            hosts.append(cleaned)

    env_host = os.environ.get("OLLAMA_HOST", "")
    for part in env_host.split(","):
        if part.strip():
            _add(part)

    cfg = config if config is not None else load_cluster_config()
    if isinstance(cfg.get("ollama_host"), str) and cfg.get("ollama_host").strip():
        _add(cfg["ollama_host"])
    for url in cfg.get("ollama_hosts", []) if isinstance(cfg.get("ollama_hosts"), list) else []:
        _add(str(url))

    for info in get_raw_nodes_map(cfg).values():
        if info.get("ollama_url"):
            _add(info["ollama_url"])

    _add("http://127.0.0.1:11434")
    return hosts


def get_ntfy_config(config: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """Return (ntfy_server, ntfy_topic). Topic defaults to empty (disabled) unless configured."""
    cfg = config if config is not None else load_cluster_config()
    notif = cfg.get("notifications", {}) if isinstance(cfg.get("notifications"), dict) else {}

    server = (
        os.environ.get("NTFY_SERVER")
        or notif.get("ntfy_server")
        or cfg.get("ntfy_server")
        or DEFAULT_NTFY_SERVER
    ).rstrip("/")

    topic = (
        os.environ.get("NTFY_TOPIC")
        or notif.get("ntfy_topic")
        or cfg.get("ntfy_topic")
        or DEFAULT_NTFY_TOPIC
    ).strip()

    return server, topic


def get_esp32_hid_ip(config: Optional[Dict[str, Any]] = None) -> str:
    """Return configured ESP32-S3 HID endpoint IP or RFC 5737 placeholder."""
    env_ip = os.environ.get("ESP32_HID_IP", "").strip()
    if env_ip:
        return env_ip
    cfg = config if config is not None else load_cluster_config()
    devices = cfg.get("devices", {}) if isinstance(cfg.get("devices"), dict) else {}
    esp = devices.get("esp32_hid", {}) if isinstance(devices.get("esp32_hid"), dict) else {}
    return str(esp.get("ip") or cfg.get("esp32_hid_ip") or DEFAULT_ESP32_HID_IP)
