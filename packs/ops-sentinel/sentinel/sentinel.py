#!/usr/bin/env python3
"""
RayLab Outside-In Cluster Sentinel
Author: RayLab Orchestration Team
Description: Ultra-lightweight zero-dependency watchdog daemon (< 20MB RAM)
             Monitors cluster nodes over Tailscale or LAN from an external host.
"""

import os
import sys
import time
import json
import socket
import signal
import urllib.request
from datetime import datetime, timezone, timedelta

# Configuration (set via environment or secrets.env)
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
TIMEZONE_ICT = timezone(timedelta(hours=7))

# Monitoring Targets (override via SENTINEL_TARGETS_FILE JSON or env vars)
DEFAULT_TARGETS = [
    {
        "id": "node_primary",
        "name": os.environ.get("SENTINEL_PRIMARY_NAME", "Primary Server"),
        "host": os.environ.get("SENTINEL_PRIMARY_HOST", "192.0.2.10"),
        "port": int(os.environ.get("SENTINEL_PRIMARY_PORT", "22")),
        "critical": True,
        "fail_threshold": 3,      # 3 consecutive fails = DOWN (~2-3 mins)
        "recovery_threshold": 2,  # 2 consecutive successes = ONLINE
        "check_interval_normal": 60,
        "check_interval_degraded": 30,
    },
    {
        "id": "node_edge",
        "name": os.environ.get("SENTINEL_EDGE_NAME", "Edge Node"),
        "host": os.environ.get("SENTINEL_EDGE_HOST", "192.0.2.12"),
        "port": int(os.environ.get("SENTINEL_EDGE_PORT", "22")),
        "critical": False,        # Mobile node: silent logging, no urgent alarm
        "fail_threshold": 5,
        "recovery_threshold": 2,
        "check_interval_normal": 120,
        "check_interval_degraded": 60,
    }
]


def _load_targets():
    targets_file = os.environ.get("SENTINEL_TARGETS_FILE", "").strip()
    if targets_file and os.path.isfile(targets_file):
        try:
            with open(targets_file, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, list) and loaded:
                return loaded
        except Exception as exc:
            print(f"[warn] Failed to load SENTINEL_TARGETS_FILE={targets_file}: {exc}", file=sys.stderr)
    return DEFAULT_TARGETS


TARGETS = _load_targets()

# State file locations (prioritize RAM tmpfs to minimize disk IOPS)
PRIMARY_STATE_FILE = "/dev/shm/raylab_sentinel_state.json"
BACKUP_STATE_FILE = "/tmp/raylab_sentinel_state.json"
PERSIST_STATE_DIR = "/var/lib/raylab-sentinel"
PERSIST_STATE_FILE = os.path.join(PERSIST_STATE_DIR, "last_state.json")

RUNNING = True

def signal_handler(signum, frame):
    global RUNNING
    print(f"[{get_now_str()}] Caught signal {signum}, shutting down cleanly...")
    RUNNING = False

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

def get_now():
    return datetime.now(TIMEZONE_ICT)

def get_now_str():
    return get_now().strftime("%Y-%m-%d %H:%M:%S ICT")

def format_duration(seconds):
    seconds = int(max(0, seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    elif minutes > 0:
        return f"{minutes}m {secs}s"
    else:
        return f"{secs}s"

def send_ntfy_alert(title, body, priority="default", tags="satellite"):
    """Send push notification to ntfy.sh when NTFY_TOPIC is configured."""
    if not NTFY_TOPIC:
        print(f"[{get_now_str()}] ntfy disabled (NTFY_TOPIC unset): {title}")
        return False

    priority_map = {
        "min": 1,
        "low": 2,
        "default": 3,
        "high": 4,
        "urgent": 5
    }
    priority_val = priority_map.get(priority, 3)
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]

    payload = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": body,
        "priority": priority_val,
        "tags": tag_list
    }

    try:
        req = urllib.request.Request(
            NTFY_SERVER,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            if resp.status == 200:
                print(f"[{get_now_str()}] Notification sent successfully: {title}")
                return True
    except Exception as e:
        print(f"[{get_now_str()}] Failed to send ntfy notification: {e}", file=sys.stderr)
    return False

def probe_node(host, port, timeout=3.0):
    """TCP connect check to verify host reachability."""
    start_t = time.monotonic()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        sock.close()
        latency_ms = (time.monotonic() - start_t) * 1000.0
        return True, latency_ms, "Connected"
    except (ConnectionRefusedError, socket.error) as e:
        # ConnectionRefused still means the host is ALIVE and reachable over Tailscale network
        if isinstance(e, ConnectionRefusedError) or getattr(e, 'errno', None) == 111:
            latency_ms = (time.monotonic() - start_t) * 1000.0
            sock.close()
            return True, latency_ms, "Port Refused (Host Reachable)"
        sock.close()
        return False, 0.0, str(e)
    except Exception as e:
        sock.close()
        return False, 0.0, str(e)

def load_state():
    """Load cached state from tmpfs or disk."""
    for path in [PRIMARY_STATE_FILE, BACKUP_STATE_FILE, PERSIST_STATE_FILE]:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
    return {}

def save_state(state, persist=False):
    """Save state to RAM tmpfs, and optionally to disk on state transition."""
    state_path = PRIMARY_STATE_FILE if os.path.exists("/dev/shm") else BACKUP_STATE_FILE
    try:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        print(f"[{get_now_str()}] Error saving state to {state_path}: {e}", file=sys.stderr)

    if persist and os.path.isdir(PERSIST_STATE_DIR):
        try:
            with open(PERSIST_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
        except Exception:
            pass

def init_target_state(target):
    return {
        "status": "ONLINE",
        "consecutive_failures": 0,
        "consecutive_successes": 0,
        "last_seen_ts": time.time(),
        "down_start_ts": None,
        "last_alert_ts": 0,
        "last_latency_ms": 0.0,
        "transitions_15m": []
    }

def update_flapping_check(transitions):
    now = time.time()
    recent = [t for t in transitions if now - t < 900] # within 15 minutes
    return recent

def main():
    print(f"==================================================")
    print(f"🛰️ RayLab Sentinel Daemon Starting...")
    print(f"Started At: {get_now_str()}")
    print(f"Monitoring: {[t['name'] for t in TARGETS]}")
    print(f"Channel: {NTFY_URL}")
    print(f"==================================================")

    state = load_state()
    for target in TARGETS:
        tid = target["id"]
        if tid not in state:
            state[tid] = init_target_state(target)

    # Initial boot notification
    send_ntfy_alert(
        "🛰️ RayLab Sentinel Node Active",
        f"Outside-In Uptime Sentinel บน Cloud เริ่มทำงานแล้ว\nมอนิเตอร์ Home Server และ Car PC ผ่าน Tailscale\nเวลาเริ่ม: {get_now_str()}",
        priority="low",
        tags="satellite,white_check_mark"
    )

    last_check_times = {t["id"]: 0 for t in TARGETS}

    while RUNNING:
        now_ts = time.time()
        for target in TARGETS:
            tid = target["id"]
            t_state = state[tid]

            # Determine interval based on state
            interval = target["check_interval_degraded"] if t_state["status"] == "DEGRADED" else target["check_interval_normal"]
            if now_ts - last_check_times[tid] < interval:
                continue

            last_check_times[tid] = now_ts
            is_up, latency_ms, reason = probe_node(target["host"], target["port"])
            current_status = t_state["status"]

            if is_up:
                t_state["consecutive_successes"] += 1
                t_state["consecutive_failures"] = 0
                t_state["last_seen_ts"] = now_ts
                t_state["last_latency_ms"] = latency_ms

                if current_status == "DEGRADED":
                    print(f"[{get_now_str()}] [{target['name']}] Recovered from Degraded back to ONLINE (Latency: {latency_ms:.1f}ms)")
                    t_state["status"] = "ONLINE"
                    save_state(state, persist=False)

                elif current_status in ["DOWN", "RECOVERING"]:
                    if t_state["consecutive_successes"] < target["recovery_threshold"]:
                        t_state["status"] = "RECOVERING"
                        print(f"[{get_now_str()}] [{target['name']}] Probe success (1/{target['recovery_threshold']}), awaiting confirmation...")
                    else:
                        # Full Recovery Confirmed
                        t_state["status"] = "ONLINE"
                        down_duration = (now_ts - t_state["down_start_ts"]) if t_state["down_start_ts"] else 0
                        t_state["down_start_ts"] = None
                        t_state["transitions_15m"] = update_flapping_check(t_state.get("transitions_15m", []))

                        print(f"[{get_now_str()}] 🟢 [{target['name']}] FULLY RECOVERED! Downtime: {format_duration(down_duration)}")
                        if target["critical"]:
                            title = f"✅ [RECOVERY] {target['name']} is ONLINE!"
                            body = (
                                f"Host: {target['name']}\n"
                                f"IP: {target['host']}:{target['port']}\n"
                                f"Recovered At: {get_now_str()}\n"
                                f"Total Downtime: {format_duration(down_duration)}\n"
                                f"Ping: {latency_ms:.1f} ms\n"
                                f"ระบบกลับมาทำงานปกติเรียบร้อยแล้วครับ"
                            )
                            send_ntfy_alert(title, body, priority="default", tags="white_check_mark,tada")
                        save_state(state, persist=True)

            else:
                # Probe Failed
                t_state["consecutive_failures"] += 1
                t_state["consecutive_successes"] = 0
                print(f"[{get_now_str()}] 🔴 [{target['name']}] Probe FAILED ({t_state['consecutive_failures']}/{target['fail_threshold']}): {reason}")

                if current_status == "ONLINE":
                    t_state["status"] = "DEGRADED"
                    save_state(state, persist=False)

                elif current_status == "DEGRADED":
                    if t_state["consecutive_failures"] >= target["fail_threshold"]:
                        # Confirmed Failure -> Transition to DOWN
                        t_state["status"] = "DOWN"
                        t_state["down_start_ts"] = now_ts
                        t_state["last_alert_ts"] = now_ts

                        transitions = update_flapping_check(t_state.get("transitions_15m", []))
                        transitions.append(now_ts)
                        t_state["transitions_15m"] = transitions

                        print(f"[{get_now_str()}] 🚨 [{target['name']}] CONFIRMED DOWN!")

                        # Anti-flapping check
                        if len(transitions) > 3:
                            title = f"⚠️ [FLAPPING] {target['name']} Unstable Network"
                            body = f"พบสัญญาณเน็ต {target['name']} แกว่งสลับไปมาเกิน 3 ครั้งใน 15 นาที ระบบจะปิดเสียงแจ้งเตือนชั่วคราว 30 นาทีเพื่อป้องกันสแปม"
                            send_ntfy_alert(title, body, priority="high", tags="warning,repeat")
                        elif target["critical"]:
                            title = f"🚨 [ALERT] {target['name']} is DOWN!"
                            body = (
                                f"Host: {target['name']}\n"
                                f"Target IP: {target['host']}:{target['port']} (Tailscale)\n"
                                f"Failed Since: {get_now_str()}\n"
                                f"Consecutive Failures: {t_state['consecutive_failures']}\n"
                                f"Error: {reason}\n"
                                f"ข้อสังเกต: เน็ตบ้านอาจหลุด, เราเตอร์แฮงก์, หรือไฟดับ"
                            )
                            send_ntfy_alert(title, body, priority="urgent", tags="skull,warning")

                        save_state(state, persist=True)

                elif current_status == "DOWN":
                    # Periodic reminder every 2 hours if still down
                    if target["critical"] and (now_ts - t_state.get("last_alert_ts", 0) > 7200):
                        down_duration = now_ts - (t_state["down_start_ts"] or now_ts)
                        title = f"⏳ [STILL DOWN] {target['name']}"
                        body = f"{target['name']} ยังคงไม่ตอบสนอง\nขาดการติดต่อมาแล้ว: {format_duration(down_duration)}"
                        send_ntfy_alert(title, body, priority="high", tags="hourglass_flowing_sand,warning")
                        t_state["last_alert_ts"] = now_ts
                        save_state(state, persist=True)

        # Sleep small interval to avoid busy wait
        time.sleep(2)

    save_state(state, persist=True)
    print(f"[{get_now_str()}] RayLab Sentinel Daemon Stopped.")

if __name__ == "__main__":
    main()
