#!/usr/bin/env python3
"""LAN Guard v2.0 - Smart Network Auto-Refresh and Safe Antigravity Watchdog.

Author: RayLab Orchestration Team
Location: $HOME/.gemini/scripts/lan_guard.py
"""

import argparse
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from typing import Dict, List, Optional, Set, Tuple

# Constants
DEFAULT_GATEWAY_IP = os.environ.get("LAN_GATEWAY_IP", "192.0.2.1")
WAN_PING_TARGETS = ["1.1.1.1", "8.8.8.8"]
WEBCHANNEL_HOST = "jetski-webchannel.googleapis.com"
PING_TIMEOUT_SEC = 1
CYCLE_SLEEP_SEC = 5
CONSECUTIVE_FAIL_LIMIT = 3


def detect_interface() -> str:
    """Detect primary ethernet interface for backward compatibility."""
    if os.path.exists("/sys/class/net/enp3s0"):
        return "enp3s0"
    for iface in sorted(os.listdir("/sys/class/net/")):
        if iface.startswith(("en", "eth")):
            return iface
    return "enp3s0"


def detect_wifi_interface() -> Optional[str]:
    """Detect active or present Wi-Fi interface."""
    for iface in sorted(os.listdir("/sys/class/net/")):
        if iface.startswith(("wl", "wlan")):
            return iface
    return None


def get_carrier(iface: str) -> int:
    """Read sysfs carrier (1 = link up, 0 = link down)."""
    try:
        with open(f"/sys/class/net/{iface}/carrier", "r", encoding="utf-8") as file_obj:
            return int(file_obj.read().strip())
    except Exception:
        return 0


def get_nm_state(iface: str) -> str:
    """Query NetworkManager device state."""
    try:
        cmd = ["nmcli", "-t", "-f", "DEVICE,STATE", "dev"]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        for line in out.strip().splitlines():
            parts = line.split(":", 1)
            if len(parts) == 2 and parts[0] == iface:
                return parts[1].strip()
    except Exception:
        pass
    return "unknown"


def get_nm_connection(iface: str) -> str:
    """Query active NetworkManager connection name for interface."""
    try:
        cmd = ["nmcli", "-t", "-f", "DEVICE,CONNECTION", "dev"]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        for line in out.strip().splitlines():
            parts = line.split(":", 1)
            if len(parts) == 2 and parts[0] == iface:
                return parts[1].strip() or "--"
    except Exception:
        pass
    return "--"


def get_ipv4(iface: str) -> str:
    """Get IPv4 address for interface."""
    try:
        cmd = ["ip", "-4", "-o", "addr", "show", "dev", iface]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        match = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+/\d+)", out)
        if match:
            return match.group(1)
    except Exception:
        pass
    return "None"

def get_ipv6(iface: str) -> List[str]:
    """Get global IPv6 addresses for interface."""
    try:
        cmd = ["ip", "-6", "-o", "addr", "show", "dev", iface, "scope", "global"]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        addrs = []
        for line in out.strip().splitlines():
            m = re.search(r"inet6\s+([0-9a-fA-F:]+)/\d+", line)
            if m:
                addrs.append(m.group(1))
        return addrs
    except Exception:
        return []


def get_active_network_ips(eth_iface: str, wifi_iface: Optional[str]) -> Tuple[str, Tuple[str, ...]]:
    """Retrieve active primary IPv4 and IPv6 addresses."""
    active_iface = eth_iface if get_nm_state(eth_iface) == "connected" else (wifi_iface if wifi_iface and get_nm_state(wifi_iface) == "connected" else None)
    if not active_iface:
        return "None", ()
    return get_ipv4(active_iface), tuple(sorted(get_ipv6(active_iface)))


def get_default_gateway(iface: Optional[str] = None) -> str:
    """Retrieve default gateway IP for interface or system default."""
    try:
        cmd = ["ip", "route", "show", "default"]
        if iface:
            cmd.extend(["dev", iface])
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        match = re.search(r"via\s+(\d+\.\d+\.\d+\.\d+)", out)
        if match:
            return match.group(1)
    except Exception:
        pass
    return DEFAULT_GATEWAY_IP


def ping_host(host: str, iface: Optional[str] = None, timeout: int = PING_TIMEOUT_SEC) -> bool:
    """Ping a host via optional interface binding with strict timeout."""
    cmd = ["ping", "-c", "1", "-W", str(timeout)]
    if iface:
        cmd.extend(["-I", iface])
    cmd.append(host)
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout + 2, check=False)
        return res.returncode == 0
    except Exception:
        return False


def check_wan_reachability(timeout: int = PING_TIMEOUT_SEC) -> bool:
    """Check Tier 2 WAN reachability using public DNS endpoints."""
    for target in WAN_PING_TARGETS:
        if ping_host(target, timeout=timeout):
            return True
    return False


def is_service_active() -> bool:
    """Check if lan-guard.service is active."""
    try:
        cmd = ["systemctl", "--user", "is-active", "lan-guard.service"]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        return out.strip() == "active"
    except Exception:
        return False


def send_notification(title: str, message: str, urgency: str = "normal") -> None:
    """Send desktop notification via notify-send."""
    if not shutil.which("notify-send"):
        return
    env = os.environ.copy()
    if "DBUS_SESSION_BUS_ADDRESS" not in env:
        uid = os.getuid()
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
    if "DISPLAY" not in env:
        env["DISPLAY"] = ":0"
    try:
        cmd = ["notify-send", "-u", urgency, "-a", "LAN Guard", "-i", "network-wired", title, message]
        subprocess.run(cmd, env=env, check=False, timeout=5)
    except Exception:
        pass


def get_language_server_pids() -> List[int]:
    """Find all running Antigravity language_server process IDs."""
    pids: List[int] = []
    for pattern in ["language_server.*--standalone", "language_server"]:
        try:
            res = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, timeout=5, check=False)
            for line in res.stdout.strip().splitlines():
                if line.strip():
                    pids.append(int(line.strip()))
            if pids:
                break
        except Exception:
            pass
    return sorted(list(set(pids)))


def get_webchannel_ips() -> Set[str]:
    """Resolve destination IPs for jetski-webchannel."""
    resolved_ips: Set[str] = set()
    try:
        infos = socket.getaddrinfo(WEBCHANNEL_HOST, 443)
        resolved_ips = set(x[4][0] for x in infos)
    except Exception:
        pass
    return resolved_ips


def get_established_sockets() -> List[str]:
    """Retrieve all established TCP sockets to HTTPS ports."""
    try:
        cmd = ["ss", "-tp", "state", "established", "( dport = :443 or dport = :https )"]
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
        return out.splitlines()
    except Exception:
        return []


def is_webchannel_match(line: str, resolved_ips: Set[str]) -> bool:
    """Determine if a socket line relates to the Antigravity webchannel."""
    if "language_server" not in line:
        return False
    for rip in resolved_ips:
        if rip in line:
            return True
    cloud_identifiers = ["google", "1e100.net", "2001:4860:", "34.54."]
    return any(identifier in line for identifier in cloud_identifiers)


def check_webchannel_status() -> Dict:
    """Inspect Antigravity Webchannel state."""
    pids = get_language_server_pids()
    server_running = len(pids) > 0
    resolved_ips = get_webchannel_ips()
    dns_ok = len(resolved_ips) > 0

    sockets: List[str] = []
    if server_running:
        raw_sockets = get_established_sockets()
        sockets = [s.strip() for s in raw_sockets if is_webchannel_match(s, resolved_ips)]

    return {
        "server_running": server_running,
        "pids": pids,
        "dns_ok": dns_ok,
        "resolved_ips": resolved_ips,
        "connected": len(sockets) > 0,
        "sockets": sockets,
    }


def handle_ethernet_reconnect(iface: str) -> None:
    """Attempt reconnection of physical ethernet interface."""
    cmd = ["nmcli", "dev", "connect", iface]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    time.sleep(2)
    if get_nm_state(iface) == "connected":
        print(f"[LAN Guard] Connected {iface} successfully!")
        send_notification("LAN Guard", f"กู้คืนการเชื่อมต่อสายแลน ({iface}) สำเร็จแล้ว")


def handle_ethernet_outage(iface: str, gw_ip: str) -> bool:
    """Perform Soft Refresh and Hard Cycle on failed ethernet interface."""
    print(f"[LAN Guard] Gateway unreachable for 3 consecutive cycles on {iface}.")
    print(f"[LAN Guard] Attempting Soft Refresh: nmcli dev reapply {iface}")
    subprocess.run(["nmcli", "dev", "reapply", iface], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    time.sleep(2)

    if ping_host(gw_ip, iface=iface, timeout=2):
        print(f"[LAN Guard] Soft Refresh succeeded! Gateway {gw_ip} reached on {iface}.")
        send_notification("LAN Guard", f"Soft Refresh สำเร็จ: กู้คืนเกตเวย์ ({iface}) แล้ว")
        return True

    print(f"[LAN Guard] Soft Refresh failed. Performing Hard Cycle on {iface}...")
    subprocess.run(["nmcli", "dev", "disconnect", iface], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    time.sleep(1)
    subprocess.run(["nmcli", "dev", "connect", iface], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    send_notification("LAN Guard", f"Hard Cycle บน {iface} เพื่อกู้คืนสัญญาณเราเตอร์", urgency="critical")
    return False


def process_ethernet_cycle(iface: str, fail_count: int, cooldown_until: float) -> Tuple[int, float]:
    """Execute one watchdog evaluation cycle for ethernet."""
    now = time.time()
    carrier = get_carrier(iface)
    nm_state = get_nm_state(iface)
    gw_ip = get_default_gateway(iface)

    if carrier == 1 and nm_state != "connected":
        if now >= cooldown_until:
            print(f"[LAN Guard] Physical link on {iface} is UP, but state is {nm_state}. Connecting...")
            handle_ethernet_reconnect(iface)
            if get_nm_state(iface) != "connected":
                cooldown_until = now + 10.0
            return 0, cooldown_until

    if carrier == 1 and nm_state == "connected":
        gw_ok = ping_host(gw_ip, iface=iface, timeout=PING_TIMEOUT_SEC) or ping_host(gw_ip, timeout=PING_TIMEOUT_SEC)
        if gw_ok:
            wan_ok = check_wan_reachability(timeout=PING_TIMEOUT_SEC)
            if not wan_ok:
                print(f"[LAN Guard] [SAFEGUARD] Gateway {gw_ip} reachable, but WAN unreachable (ISP outage). LAN untouched.")
            return 0, cooldown_until

        if now >= cooldown_until:
            fail_count += 1
            print(f"[LAN Guard] Gateway {gw_ip} unreachable on {iface} (cycle {fail_count}/{CONSECUTIVE_FAIL_LIMIT})")
            if fail_count >= CONSECUTIVE_FAIL_LIMIT:
                recovered = handle_ethernet_outage(iface, gw_ip)
                cooldown_until = now + (5.0 if recovered else 20.0)
                return 0, cooldown_until

    return fail_count, cooldown_until


def process_wifi_cycle(iface: Optional[str], eth_carrier: int, fail_count: int, cooldown_until: float) -> Tuple[int, float]:
    """Execute one watchdog evaluation cycle for Wi-Fi."""
    if not iface or not os.path.exists(f"/sys/class/net/{iface}"):
        return 0, cooldown_until

    now = time.time()
    wifi_nm = get_nm_state(iface)
    if eth_carrier == 0:
        if wifi_nm != "connected" and now >= cooldown_until:
            print(f"[LAN Guard] Ethernet is unplugged. Ensuring Wi-Fi {iface} is connected...")
            subprocess.run(["nmcli", "dev", "connect", iface], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            return 0, now + 10.0

        if wifi_nm == "connected":
            wifi_gw = get_default_gateway(iface)
            if not ping_host(wifi_gw, iface=iface, timeout=PING_TIMEOUT_SEC):
                fail_count += 1
                if fail_count >= CONSECUTIVE_FAIL_LIMIT:
                    print(f"[LAN Guard] Gateway unreachable on Wi-Fi {iface}. Soft refreshing...")
                    subprocess.run(["nmcli", "dev", "reapply", iface], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                    return 0, now + 15.0
            else:
                return 0, cooldown_until

    return fail_count, cooldown_until


def is_any_network_connected(eth_iface: str, wifi_iface: Optional[str]) -> bool:
    """Check if either ethernet or Wi-Fi is connected."""
    if get_nm_state(eth_iface) == "connected":
        return True
    if wifi_iface and get_nm_state(wifi_iface) == "connected":
        return True
    return False


def check_and_handle_reconnect(
    prev_connected: bool,
    prev_ips: Tuple[str, Tuple[str, ...]],
    curr_connected: bool,
    curr_ips: Tuple[str, Tuple[str, ...]],
    eth_iface: str,
    wifi_iface: Optional[str],
) -> Tuple[str, Tuple[str, ...]]:
    """Detect network reconnect or IP change and trigger webchannel auto-heal."""
    transition_to_connected = (not prev_connected and curr_connected)
    ip_changed = (curr_connected and prev_connected and curr_ips != prev_ips and curr_ips != ("None", ()))

    if transition_to_connected or ip_changed:
        reason = "Network reconnected" if transition_to_connected else "IP address change detected"
        print(f"[LAN Guard] {reason}. Waiting 3 seconds for routes to settle...")
        time.sleep(3)
        auto_heal_webchannel()
        return get_active_network_ips(eth_iface, wifi_iface)
    return curr_ips


def daemon() -> None:
    """Run background network watchdog daemon loop with remote webchannel auto-heal."""
    eth_iface = detect_interface()
    wifi_iface = detect_wifi_interface()
    print(f"[LAN Guard v2.0] Daemon starting (PID: {os.getpid()})")
    print(f"[LAN Guard v2.0] Monitoring Ethernet: {eth_iface} | Wi-Fi: {wifi_iface or 'None'}")

    eth_fail_count = 0
    wifi_fail_count = 0
    eth_cooldown = 0.0
    wifi_cooldown = 0.0

    def sig_handler(signum: int, frame) -> None:
        print("\n[LAN Guard v2.0] Daemon stopping gracefully.")
        sys.exit(0)

    signal.signal(signal.SIGINT, sig_handler)
    signal.signal(signal.SIGTERM, sig_handler)

    prev_connected = is_any_network_connected(eth_iface, wifi_iface)
    prev_ips = get_active_network_ips(eth_iface, wifi_iface)

    while True:
        eth_fail_count, eth_cooldown = process_ethernet_cycle(eth_iface, eth_fail_count, eth_cooldown)
        wifi_fail_count, wifi_cooldown = process_wifi_cycle(
            wifi_iface, get_carrier(eth_iface), wifi_fail_count, wifi_cooldown
        )

        curr_connected = is_any_network_connected(eth_iface, wifi_iface)
        curr_ips = get_active_network_ips(eth_iface, wifi_iface)

        curr_ips = check_and_handle_reconnect(
            prev_connected, prev_ips, curr_connected, curr_ips, eth_iface, wifi_iface
        )

        prev_connected = curr_connected
        prev_ips = curr_ips
        time.sleep(CYCLE_SLEEP_SEC)


def cmd_on() -> None:
    """Start watchdog service and connect network interfaces."""
    eth_iface = detect_interface()
    wifi_iface = detect_wifi_interface()
    subprocess.run(["systemctl", "--user", "start", "lan-guard.service"], check=False)
    subprocess.run(["nmcli", "dev", "connect", eth_iface], check=False)
    if wifi_iface and get_nm_state(wifi_iface) != "connected":
        subprocess.run(["nmcli", "dev", "connect", wifi_iface], check=False)
    print(f"🟢 [LAN Guard v2.0] เปิดระบบ Watchdog และเชื่อมต่อเครือข่าย ({eth_iface}) เรียบร้อยแล้ว")
    send_notification("LAN Guard: เปิดระบบ", f"เปิด Auto-Reconnect และเชื่อมต่อ {eth_iface}")


def cmd_off() -> None:
    """Stop watchdog service and disconnect ethernet interface."""
    eth_iface = detect_interface()
    subprocess.run(["systemctl", "--user", "stop", "lan-guard.service"], check=False)
    subprocess.run(["nmcli", "dev", "disconnect", eth_iface], check=False)
    print(f"🔴 [LAN Guard v2.0] ปิดระบบ Watchdog และตัดการเชื่อมต่อสายแลน ({eth_iface}) เรียบร้อยแล้ว (พักเน็ตได้)")
    send_notification("LAN Guard: ปิดระบบ", f"ปิด Auto-Reconnect และตัดการเชื่อมต่อ {eth_iface}")


def cmd_toggle() -> None:
    """Toggle watchdog service and ethernet connection state."""
    eth_iface = detect_interface()
    if is_service_active() or get_nm_state(eth_iface) == "connected":
        cmd_off()
    else:
        cmd_on()


def format_eth_status(eth_iface: str) -> List[str]:
    """Format Ethernet status lines."""
    eth_carrier = get_carrier(eth_iface)
    eth_nm = get_nm_state(eth_iface)
    eth_con = get_nm_connection(eth_iface)
    eth_ip = get_ipv4(eth_iface)
    eth_ipv6 = get_ipv6(eth_iface)
    v6_str = eth_ipv6[0] if eth_ipv6 else "None"
    eth_gw = get_default_gateway(eth_iface)
    eth_gw_ok = ping_host(eth_gw, iface=eth_iface, timeout=1) if eth_carrier == 1 and eth_nm == "connected" else False

    carrier_str = "🔌 Plugged In (1)" if eth_carrier == 1 else "❌ Unplugged (0)"
    gw_str = f"{eth_gw} (🟢 Reachable)" if eth_gw_ok else f"{eth_gw} (🔴 Unreachable)"

    return [
        f"[Ethernet: {eth_iface}]",
        f"• Physical Link          : {carrier_str}",
        f"• NetworkManager State   : {eth_nm} ({eth_con})",
        f"• IPv4 Address           : {eth_ip}",
        f"• IPv6 Address           : {v6_str}",
        f"• Gateway Reachability   : {gw_str}",
    ]


def format_wifi_status(wifi_iface: Optional[str]) -> List[str]:
    """Format Wi-Fi status lines."""
    if not wifi_iface:
        return ["[Wi-Fi: None Detected]"]

    wifi_carrier = get_carrier(wifi_iface)
    wifi_nm = get_nm_state(wifi_iface)
    wifi_con = get_nm_connection(wifi_iface)
    wifi_ip = get_ipv4(wifi_iface)
    wifi_gw = get_default_gateway(wifi_iface)
    wifi_gw_ok = ping_host(wifi_gw, iface=wifi_iface, timeout=1) if wifi_nm == "connected" else False

    carrier_str = "📶 Link Up (1)" if wifi_carrier == 1 else "❌ Link Down (0)"
    gw_str = f"{wifi_gw} (🟢 Reachable)" if wifi_gw_ok else f"{wifi_gw} (🔴 Unreachable)"

    return [
        f"[Wi-Fi: {wifi_iface}]",
        f"• Physical Link          : {carrier_str}",
        f"• NetworkManager State   : {wifi_nm} ({wifi_con})",
        f"• IPv4 Address           : {wifi_ip}",
        f"• Gateway Reachability   : {gw_str}",
    ]


def format_webchannel_status(wc: Dict) -> List[str]:
    """Format Antigravity webchannel status lines."""
    server_str = f"🟢 Running (PID: {', '.join(map(str, wc['pids']))})" if wc["server_running"] else "🔴 Stopped / Not Detected"
    dns_str = f"🟢 Resolved ({WEBCHANNEL_HOST})" if wc["dns_ok"] else f"🔴 Failed ({WEBCHANNEL_HOST})"
    sockets_str = f"🟢 Connected ({len(wc['sockets'])} active socket(s))" if wc["connected"] else "🔴 Disconnected / Idle"

    return [
        "[Antigravity Remote Webchannel]",
        f"• Language Server        : {server_str}",
        f"• Endpoint DNS           : {dns_str}",
        f"• Webchannel Sockets     : {sockets_str}",
    ]


def cmd_status() -> None:
    """Print full system network and webchannel status."""
    eth_iface = detect_interface()
    wifi_iface = detect_wifi_interface()
    active = is_service_active()
    wan_ok = check_wan_reachability(timeout=1)
    wc = check_webchannel_status()

    lines = [
        "======================================================================",
        "🛡️  LAN Guard v2.0 - Network & Remote Watchdog Status",
        "======================================================================",
        f"• Watchdog Service       : {'🟢 Active (Running)' if active else '⚪ Inactive (Stopped)'}",
        "----------------------------------------------------------------------",
    ]
    lines.extend(format_eth_status(eth_iface))
    lines.append("----------------------------------------------------------------------")
    lines.extend(format_wifi_status(wifi_iface))
    lines.append("----------------------------------------------------------------------")
    lines.extend([
        "[Internet / WAN Health]",
        f"• Public WAN (Internet)  : {'🟢 Online (Reachable)' if wan_ok else '🔴 Offline (Unreachable)'}",
        f"• Tested Endpoints       : {', '.join(WAN_PING_TARGETS)}",
        "----------------------------------------------------------------------",
    ])
    lines.extend(format_webchannel_status(wc))
    lines.append("======================================================================")
    print("\n".join(lines))


def reset_webchannel_sockets(resolved_ips: Set[str]) -> None:
    """Reset stale sockets pointing to webchannel endpoints."""
    for rip in resolved_ips:
        target_str = f"[{rip}]" if ":" in rip else rip
        cmd = ["sudo", "ss", "-K", f"dst {target_str}:443"]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

def collect_language_server_targets(raw_sockets: List[str]) -> Set[str]:
    """Extract destination target endpoints from established language_server sockets."""
    targets: Set[str] = set()
    for line in raw_sockets:
        if "language_server" not in line:
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        peer = parts[4]
        clean_peer = re.sub(r":(https|\d+)$", "", peer)
        if clean_peer.startswith("[") and clean_peer.endswith("]"):
            targets.add(f"{clean_peer}:443")
        elif ":" in clean_peer:
            targets.add(f"[{clean_peer}]:443")
        else:
            targets.add(f"{clean_peer}:443")
    return targets


def auto_heal_webchannel() -> bool:
    """Auto-heal Antigravity Webchannel connection after network recovery or IP change."""
    pids = get_language_server_pids()
    if not pids:
        return False

    print("[LAN Guard] Performing Webchannel Auto-Heal...")
    try:
        subprocess.run(["sudo", "resolvectl", "flush-caches"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except Exception:
        pass

    resolved_ips = get_webchannel_ips()
    targets: Set[str] = set()
    for rip in resolved_ips:
        targets.add(f"[{rip}]:443" if ":" in rip else f"{rip}:443")

    targets.update(collect_language_server_targets(get_established_sockets()))

    for target in targets:
        cmd = ["sudo", "ss", "-K", "-t", "dst", target]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    reconnected = False
    for _ in range(5):
        time.sleep(2)
        wc = check_webchannel_status()
        if wc["connected"]:
            reconnected = True
            break

    if reconnected:
        print("[LAN Guard] Network recovered / IP changed. Auto-healed Antigravity Webchannel.")
        send_notification("LAN Guard", "กู้คืนช่องทางรีโมท Antigravity อัตโนมัติเรียบร้อยแล้ว")
        return True

    print("[LAN Guard] Webchannel auto-heal attempted, socket reconnect is pending.")
    return False


def launch_antigravity_if_needed() -> bool:
    """Ensure Antigravity desktop app or language server is running."""
    pids = get_language_server_pids()
    if pids:
        return True
    gui_res = subprocess.run(["pgrep", "-f", "/opt/antigravity/Antigravity-x64/antigravity"], capture_output=True, text=True, check=False)
    if not gui_res.stdout.strip():
        print("🚀 Launching Antigravity desktop application in background...")
        subprocess.Popen(["/usr/local/bin/antigravity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        print("⏳ Antigravity launched. Please allow 15 seconds to initialize.")
        return False
    print("⏳ Antigravity desktop app is running. Language server may be initializing, waiting 5 seconds...")
    time.sleep(5)
    return len(get_language_server_pids()) > 0


def cmd_fix_remote() -> None:
    """Diagnose and recover Antigravity Webchannel connection."""
    print("==================================================")
    print("🔧 LAN Guard - Antigravity Webchannel Diagnostic & Fix")
    print("==================================================")

    if not check_wan_reachability(timeout=2):
        print("❌ Public WAN is unreachable (Internet is down).")
        print("   Cannot recover remote connection until Internet access is restored.")
        return

    print("🟢 Internet (WAN) is reachable.")
    resolved_ips = get_webchannel_ips()
    if not resolved_ips:
        subprocess.run(["sudo", "resolvectl", "flush-caches"], check=False)
        resolved_ips = get_webchannel_ips()

    if not resolved_ips:
        print("❌ DNS resolution failed for webchannel host.")
        return

    print(f"🟢 DNS resolved successfully ({len(resolved_ips)} IP addresses).")
    if not launch_antigravity_if_needed():
        return

    pids = get_language_server_pids()
    print(f"🟢 Antigravity language_server is running (PID: {pids[0]}).")

    reset_webchannel_sockets(resolved_ips)
    print("⏳ Waiting up to 10 seconds for language_server to re-establish channel...")

    reconnected = False
    for _ in range(5):
        time.sleep(2)
        status = check_webchannel_status()
        if status["connected"]:
            reconnected = True
            print(f"🟢 Recovery successful! Webchannel re-established ({len(status['sockets'])} sockets).")
            send_notification("LAN Guard: Webchannel", "กู้คืนการเชื่อมต่อ Antigravity Webchannel สำเร็จ")
            break

    if not reconnected:
        print("⚠️ Reconnect pending. Please reload the remote browser tab or restart Antigravity.")
    print("==================================================")


def build_gui_summary() -> str:
    """Construct brief summary text for Zenity GUI dialog."""
    eth_iface = detect_interface()
    wifi_iface = detect_wifi_interface()
    active = is_service_active()
    eth_nm = get_nm_state(eth_iface)
    eth_ip = get_ipv4(eth_iface)
    wifi_nm = get_nm_state(wifi_iface) if wifi_iface else "N/A"
    wifi_ip = get_ipv4(wifi_iface) if wifi_iface else "N/A"
    wan_ok = check_wan_reachability(timeout=1)
    wc = check_webchannel_status()

    return (
        f"Service: {'🟢 Active' if active else '⚪ Inactive'}\n"
        f"Ethernet ({eth_iface}): {eth_nm} [{eth_ip}]\n"
        f"Wi-Fi ({wifi_iface or 'N/A'}): {wifi_nm} [{wifi_ip}]\n"
        f"WAN (Internet): {'🟢 Online' if wan_ok else '🔴 Offline'}\n"
        f"Antigravity Webchannel: {'🟢 Connected' if wc['connected'] else '🔴 Disconnected'}"
    )


def cmd_gui() -> None:
    """Open Zenity GUI controller dialog."""
    if not shutil.which("zenity"):
        print("[LAN Guard] zenity not found, falling back to CLI status.")
        cmd_status()
        return

    summary = build_gui_summary()
    cmd = [
        "zenity", "--list", "--radiolist",
        "--title=LAN Guard v2.0 Controller",
        f"--text={summary}\n\nเลือกการทำงาน:",
        "--column=", "--column=Action", "--column=Description",
        "--height=360", "--width=520",
        "FALSE", "ON", "เปิดระบบ Auto-Reconnect & เชื่อมต่อสายแลน",
        "FALSE", "OFF", "ปิดระบบ Auto-Reconnect & พักการเชื่อมต่อสายแลน",
        "TRUE", "TOGGLE", "สลับสถานะ (Toggle ON / OFF)",
        "FALSE", "STATUS", "แสดงรายละเอียดสถานะปัจจุบัน",
        "FALSE", "FIX-REMOTE", "กู้คืนช่องทาง Antigravity Webchannel (Fix Remote)",
    ]
    try:
        res = subprocess.check_output(cmd, text=True).strip()
    except subprocess.CalledProcessError:
        return

    actions = {
        "ON": cmd_on,
        "OFF": cmd_off,
        "TOGGLE": cmd_toggle,
        "STATUS": lambda: (cmd_status(), subprocess.run(["zenity", "--info", "--title=LAN Guard Status", f"--text={summary}"], check=False)),
        "FIX-REMOTE": lambda: (cmd_fix_remote(), subprocess.run(["zenity", "--info", "--title=LAN Guard Fix Remote", "--text=ตรวจสอบและกู้คืนเสร็จสิ้น"], check=False)),
    }
    if res in actions:
        actions[res]()


def main() -> None:
    """Parse CLI arguments and dispatch commands."""
    parser = argparse.ArgumentParser(description="LAN Guard v2.0 - Smart Network Auto-Refresh and Safe Antigravity Watchdog")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("daemon", help="Run background watchdog daemon")
    sub.add_parser("on", help="Start service & connect LAN")
    sub.add_parser("start", help="Alias for on")
    sub.add_parser("off", help="Stop service & disconnect LAN")
    sub.add_parser("stop", help="Alias for off")
    sub.add_parser("toggle", help="Toggle ON / OFF")
    sub.add_parser("status", help="Show current comprehensive status")
    sub.add_parser("gui", help="Open Zenity GUI controller")
    sub.add_parser("fix-remote", help="Diagnose and recover Antigravity Webchannel connection")
    sub.add_parser("fix_remote", help="Alias for fix-remote")

    args = parser.parse_args()
    cmd = args.command or "status"

    dispatch = {
        "daemon": daemon,
        "on": cmd_on,
        "start": cmd_on,
        "off": cmd_off,
        "stop": cmd_off,
        "toggle": cmd_toggle,
        "status": cmd_status,
        "gui": cmd_gui,
        "fix-remote": cmd_fix_remote,
        "fix_remote": cmd_fix_remote,
    }
    dispatch.get(cmd, cmd_status)()


if __name__ == "__main__":
    main()
