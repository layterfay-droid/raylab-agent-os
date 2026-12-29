#!/usr/bin/env python3
"""
mcu_pulse.py - Hardware Serial & Microcontroller (MCU) Detection and Diagnostics Tool.
Part of Project Catalyst (Phase 5).

Capabilities:
- Scans /dev/ttyUSB*, /dev/ttyACM*, and /dev/ttyS* (including COM1 /dev/ttyS0).
- Identifies chipsets: CH340/CH341, CP210x, FTDI, PL2303, STM32 ST-LINK/CDC, ESP32 USB-JTAG/CDC, RP2040, etc.
- Inspects access permissions (dialout group) and port lock state (fuser/lsof).
- STC8H / STC MCU soft-reset trigger (--stc-trigger <port>).
- ESP32-S3 HID Network Status check (--esp-status).
"""

import argparse
import glob
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    import grp
except ImportError:
    grp = None

try:
    import termios
except ImportError:
    termios = None

KNOWN_VID_PID: Dict[str, str] = {
    # WCH
    "1a86:7523": "WCH CH340 USB-to-UART Bridge",
    "1a86:5523": "WCH CH341 USB-to-UART Bridge",
    "1a86:7522": "WCH CH340N/CH340K USB-to-UART",
    "1a86:5512": "WCH CH341A USB-to-UART / SPI / I2C",
    "1a86:fe07": "WCH CH55x / CH32x USB CDC",
    # Silicon Labs
    "10c4:ea60": "Silicon Labs CP2102/CP2104 USB-to-UART Bridge",
    "10c4:ea70": "Silicon Labs CP2105 Dual USB-to-UART Bridge",
    "10c4:ea71": "Silicon Labs CP2108 Quad USB-to-UART Bridge",
    # FTDI
    "0403:6001": "FTDI FT232R USB-to-UART",
    "0403:6010": "FTDI FT2232D/H Dual USB-to-UART/FIFO",
    "0403:6011": "FTDI FT4232H Quad USB-to-UART",
    "0403:6014": "FTDI FT232H Single High Speed USB-to-UART/FIFO",
    "0403:6015": "FTDI FT-X Series USB-to-UART",
    # Prolific
    "067b:2303": "Prolific PL2303 USB-to-Serial Bridge",
    "067b:23a3": "Prolific PL2303GC USB-to-Serial Bridge",
    # STMicroelectronics
    "0483:3748": "STMicroelectronics ST-LINK/V2 Debugger",
    "0483:374b": "STMicroelectronics ST-LINK/V2-1 Debugger (CDC VCP)",
    "0483:374e": "STMicroelectronics STLINK-V3",
    "0483:374f": "STMicroelectronics STLINK-V3 Bridge",
    "0483:3752": "STMicroelectronics STLINK-V3E",
    "0483:5740": "STMicroelectronics STM32 Virtual COM Port (CDC)",
    # Espressif
    "303a:1001": "Espressif ESP32-S3 / ESP32-C3 USB-Serial / JTAG Controller",
    "303a:0002": "Espressif ESP32 USB CDC",
    "303a:1002": "Espressif ESP32-C6 USB-Serial / JTAG Controller",
    # Raspberry Pi / RP2040
    "2e8a:0005": "Raspberry Pi Pico / RP2040 USB CDC UART",
    "2e8a:000a": "Raspberry Pi Pico Probe (CMSIS-DAP / CDC)",
    # Segger & ARM CMSIS-DAP
    "1366:0101": "SEGGER J-Link ARM Debugger",
    "1366:1015": "SEGGER J-Link OB / EDU Mini",
    "0d28:0204": "ARM DAPLink / CMSIS-DAP VCP",
    # PJRC Teensy
    "16c0:0483": "PJRC Teensy USB Serial CDC",
    # QinHeng / WinChipHead
    "4348:5523": "WinChipHead CH340 / CH341 USB to Serial",
}

DEFAULT_ESP32_HID_IP = os.environ.get("ESP32_HID_IP", "")


def get_user_dialout_status() -> Dict[str, Any]:
    """Check if current process user has dialout/tty group membership."""
    current_user = os.getenv("USERNAME" if os.name == "nt" else "USER", "unknown")
    is_root = False
    if hasattr(os, "geteuid"):
        is_root = (os.geteuid() == 0)

    user_groups: List[str] = []
    if grp is not None and hasattr(os, "getgroups"):
        try:
            user_groups = [grp.getgrgid(g).gr_name for g in os.getgroups()]
        except Exception:
            user_groups = []

    has_dialout = (
        os.name == "nt"
        or "dialout" in user_groups
        or "uucp" in user_groups
        or "tty" in user_groups
        or is_root
    )
    return {
        "user": current_user,
        "is_root": is_root,
        "has_dialout_group": has_dialout,
        "user_groups": user_groups,
    }


def _read_sysfs_attr(base_dir: str, attr_name: str) -> Optional[str]:
    """Safely read single sysfs text attribute."""
    target = os.path.join(base_dir, attr_name)
    if not os.path.exists(target):
        return None
    try:
        with open(target, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return None


def _find_usb_device_dir(sysfs_tty: str) -> Optional[str]:
    """Ascend sysfs hierarchy to locate directory containing idVendor and idProduct."""
    current = os.path.realpath(sysfs_tty)
    for _ in range(6):
        if not current or current in ("/", "/sys"):
            return None
        if os.path.exists(os.path.join(current, "idVendor")) and os.path.exists(os.path.join(current, "idProduct")):
            return current
        current = os.path.dirname(current)
    return None


def find_usb_sysfs_info(device_name: str) -> Dict[str, Any]:
    """Inspect /sys/class/tty/<dev>/device sysfs hierarchy for USB attributes."""
    sysfs_tty = f"/sys/class/tty/{device_name}/device"
    info: Dict[str, Any] = {
        "vid": None,
        "pid": None,
        "vid_pid": None,
        "manufacturer": None,
        "product": None,
        "serial": None,
        "driver": None,
    }

    if not os.path.exists(sysfs_tty):
        return info

    driver_path = os.path.join(sysfs_tty, "driver")
    if os.path.islink(driver_path):
        try:
            info["driver"] = os.path.basename(os.readlink(driver_path))
        except Exception:
            pass

    usb_dir = _find_usb_device_dir(sysfs_tty)
    if usb_dir:
        vid = _read_sysfs_attr(usb_dir, "idVendor")
        pid = _read_sysfs_attr(usb_dir, "idProduct")
        if vid and pid:
            info["vid"] = vid.lower()
            info["pid"] = pid.lower()
            info["vid_pid"] = f"{info['vid']}:{info['pid']}"
        info["manufacturer"] = _read_sysfs_attr(usb_dir, "manufacturer")
        info["product"] = _read_sysfs_attr(usb_dir, "product")
        info["serial"] = _read_sysfs_attr(usb_dir, "serial")

    return info


def _parse_pids_from_cmd(cmd: List[str]) -> List[int]:
    """Run command and parse space/newline separated integer PIDs."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1.5)
        raw = proc.stdout.strip().split()
        return [int(p) for p in raw if p.isdigit()]
    except Exception:
        return []


def _extract_proc_info(pid: int) -> Dict[str, Any]:
    """Read process comm and cmdline from /proc/<pid>."""
    pname = ""
    cmdline = ""
    comm_file = f"/proc/{pid}/comm"
    cmd_file = f"/proc/{pid}/cmdline"

    if os.path.exists(comm_file):
        try:
            with open(comm_file, "r", encoding="utf-8") as f:
                pname = f.read().strip()
        except Exception:
            pass

    if os.path.exists(cmd_file):
        try:
            with open(cmd_file, "r", encoding="utf-8") as f:
                cmdline = f.read().replace("\x00", " ").strip()
        except Exception:
            pass

    return {"pid": pid, "name": pname, "cmdline": cmdline}


def check_port_lock_state(device_path: str) -> Dict[str, Any]:
    """Check if device port is locked/opened by any process using fuser/lsof."""
    pids = _parse_pids_from_cmd(["fuser", device_path])
    if not pids:
        pids = _parse_pids_from_cmd(["lsof", "-t", device_path])

    if not pids:
        return {"locked": False, "holders": []}

    holders = [_extract_proc_info(pid) for pid in pids]
    return {"locked": True, "holders": holders}


def _classify_by_vid_pid(vid_pid: str) -> Tuple[str, str]:
    """Map known VID:PID to chipset and device type."""
    chipset = KNOWN_VID_PID[vid_pid]
    if any(k in chipset for k in ("ST-LINK", "CMSIS-DAP", "J-Link")):
        return chipset, "SWD/JTAG Debugger"
    if "ESP32" in chipset:
        return chipset, "ESP32 MCU (Native USB)"
    if "STM32" in chipset:
        return chipset, "STM32 MCU (USB CDC)"
    if any(k in chipset for k in ("RP2040", "Pico")):
        return chipset, "RP2040 MCU"
    return chipset, "USB-Serial"


def _classify_chipset_and_type(dev_name: str, vid_pid: Optional[str], sysfs: Dict[str, Any]) -> Tuple[str, str]:
    """Determine human-readable chipset and device type."""
    if vid_pid and vid_pid in KNOWN_VID_PID:
        return _classify_by_vid_pid(vid_pid)

    if dev_name == "ttyS0":
        return "Standard PC 16550A UART (COM1)", "Motherboard UART"

    if dev_name.startswith("ttyS"):
        return f"Native PC Serial Port ({dev_name})", "Motherboard UART"

    if sysfs.get("product"):
        desc = f"{sysfs.get('manufacturer', '')} {sysfs.get('product', '')}".strip()
        return desc, "USB-Serial"

    if sysfs.get("driver"):
        return f"Generic ({sysfs.get('driver')})", "USB-Serial"

    return "Unknown Serial Device", "USB-Serial"


class MCUPulse:
    """Hardware Serial & MCU diagnostic suite."""

    def __init__(self):
        self.dialout_info = get_user_dialout_status()

    def _collect_candidate_ports(self, include_all_ttys: bool) -> List[str]:
        """Gather candidate /dev/tty* device nodes."""
        candidates = sorted(glob.glob("/dev/ttyUSB*")) + sorted(glob.glob("/dev/ttyACM*"))

        for p in sorted(glob.glob("/dev/ttyS*")):
            dev_name = os.path.basename(p)
            if dev_name == "ttyS0" or include_all_ttys:
                candidates.append(p)
            elif os.path.exists(f"/sys/class/tty/{dev_name}/device/resources"):
                candidates.append(p)

        return candidates

    def scan_ports(self, include_all_ttys: bool = False) -> List[Dict[str, Any]]:
        """Discover connected serial ports and MCUs."""
        candidates = self._collect_candidate_ports(include_all_ttys)
        found_devices: List[Dict[str, Any]] = []

        for dev_path in candidates:
            dev_name = os.path.basename(dev_path)
            sysfs = find_usb_sysfs_info(dev_name)

            can_read = os.access(dev_path, os.R_OK)
            can_write = os.access(dev_path, os.W_OK)
            rw_status = "RW" if (can_read and can_write) else ("R" if can_read else ("W" if can_write else "NONE"))

            vid_pid = sysfs.get("vid_pid")
            chipset, device_type = _classify_chipset_and_type(dev_name, vid_pid, sysfs)
            lock_info = check_port_lock_state(dev_path)

            found_devices.append({
                "port": dev_path,
                "name": dev_name,
                "type": device_type,
                "chipset": chipset,
                "vid_pid": vid_pid,
                "manufacturer": sysfs.get("manufacturer"),
                "product": sysfs.get("product"),
                "serial_number": sysfs.get("serial"),
                "driver": sysfs.get("driver"),
                "accessible_rw": can_read and can_write,
                "permissions": rw_status,
                "locked": lock_info["locked"],
                "holders": lock_info["holders"],
            })

        return found_devices

    def _normalize_trigger_byte(self, trigger_byte: Union[int, bytes, str]) -> bytes:
        """Convert input trigger argument into single raw bytes object."""
        if isinstance(trigger_byte, int):
            return bytes([trigger_byte & 0xFF])
        if isinstance(trigger_byte, str):
            if trigger_byte.lower().startswith("0x"):
                return bytes([int(trigger_byte, 16) & 0xFF])
            return trigger_byte.encode("utf-8")
        if isinstance(trigger_byte, bytes):
            return trigger_byte
        return b"\xfe"

    def _send_termios_pulse(self, port_path: str, baud: int, byte_data: bytes) -> Dict[str, Any]:
        """Open raw serial port and transmit trigger byte pulse."""
        if termios is None:
            return {
                "success": False,
                "error": "termios module is not available on Windows",
                "port": port_path
            }
        t_start = time.perf_counter()
        try:
            fd = os.open(port_path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            try:
                baud_const = getattr(termios, f"B{baud}", termios.B115200)
                attrs = termios.tcgetattr(fd)
                attrs[0] = 0  # iflag
                attrs[1] = 0  # oflag
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # cflag
                attrs[3] = 0  # lflag
                attrs[4] = baud_const
                attrs[5] = baud_const
                termios.tcsetattr(fd, termios.TCSANOW, attrs)

                os.write(fd, byte_data)
                time.sleep(0.05)
                os.write(fd, b"\xfe\xfe\xfe")
                time.sleep(0.05)

                duration_ms = (time.perf_counter() - t_start) * 1000.0
                return {
                    "success": True,
                    "port": port_path,
                    "baud": baud,
                    "trigger_bytes": byte_data.hex(),
                    "duration_ms": duration_ms,
                    "message": f"Successfully sent STC soft-reset trigger ({byte_data.hex().upper()}) to {port_path} @ {baud} baud.",
                }
            finally:
                os.close(fd)
        except Exception as e:
            return {
                "success": False,
                "port": port_path,
                "baud": baud,
                "error": f"Failed to send serial trigger: {e}",
            }

    def trigger_stc_reset(
        self,
        port_path: str,
        baud: int = 115200,
        trigger_byte: Union[int, bytes, str] = 0xFE,
    ) -> Dict[str, Any]:
        """Send STC8H / STC microcontroller soft-reset / ISP handshake sequence."""
        if not os.path.exists(port_path):
            return {
                "success": False,
                "port": port_path,
                "error": f"Device path '{port_path}' does not exist",
            }

        byte_data = self._normalize_trigger_byte(trigger_byte)
        lock_info = check_port_lock_state(port_path)
        if lock_info["locked"]:
            holders = ", ".join([f"{h['name']}(PID {h['pid']})" for h in lock_info["holders"]])
            return {
                "success": False,
                "port": port_path,
                "error": f"Port is currently locked by: {holders}. Terminate holder process first.",
                "lock_holders": lock_info["holders"],
            }

        return self._send_termios_pulse(port_path, baud, byte_data)

    def check_esp32_hid_status(
        self,
        ip: str = DEFAULT_ESP32_HID_IP,
        timeout: float = 2.0,
    ) -> Dict[str, Any]:
        """Check ESP32-S3 HID web server status at target IP."""
        target_url = f"http://{ip}/"
        t_start = time.perf_counter()
        try:
            req = urllib.request.Request(
                target_url,
                headers={"User-Agent": "Catalyst-MCU-Pulse/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as response:
                code = response.getcode()
                raw_body = response.read(1024).decode("utf-8", errors="ignore")
                duration_ms = (time.perf_counter() - t_start) * 1000.0
                return {
                    "online": True,
                    "ip": ip,
                    "url": target_url,
                    "status_code": code,
                    "latency_ms": duration_ms,
                    "role": "ESP32-S3 USB HID Controller",
                    "preview": raw_body[:120].strip(),
                }
        except Exception as e:
            duration_ms = (time.perf_counter() - t_start) * 1000.0
            return {
                "online": False,
                "ip": ip,
                "url": target_url,
                "latency_ms": duration_ms,
                "role": "ESP32-S3 USB HID Controller",
                "error": str(e),
            }


def _format_device_table_row(d: Dict[str, Any]) -> str:
    """Format single device info into markdown table row."""
    port = f"`{d['port']}`"
    chip = d.get("chipset", "Unknown")
    dev_type = d.get("type", "Serial")
    vid_pid = f"`{d['vid_pid']}`" if d.get("vid_pid") else "-"
    perm = f"🟢 `{d.get('permissions', 'RW')}`" if d.get("accessible_rw") else f"🔴 `{d.get('permissions', 'NONE')}`"

    if d.get("locked"):
        holders = ", ".join([f"{h['name']}({h['pid']})" for h in d.get("holders", [])])
        lock_str = f"🔒 **LOCKED** ({holders})"
    else:
        lock_str = "🟢 **FREE**"

    return f"| {port} | {chip} | `{dev_type}` | {vid_pid} | {perm} | {lock_str} |"


def format_scan_markdown(devices: List[Dict[str, Any]], esp_status: Optional[Dict[str, Any]] = None) -> str:
    """Format MCU scan results into structured Markdown."""
    lines = [
        "### 🔌 RayLab MCU & Hardware Serial Diagnostics",
        "",
    ]

    user_status = get_user_dialout_status()
    perm_icon = "✅" if user_status["has_dialout_group"] else "⚠️"
    perm_text = "Permitted" if user_status["has_dialout_group"] else "Missing dialout group"
    lines.append(f"- **User**: `{user_status['user']}` | **Dialout Access**: {perm_icon} `{perm_text}`")
    lines.append("")

    if not devices:
        lines.append("> ℹ️ No active USB Serial / Microcontroller UART ports detected.")
    else:
        lines.append("| Port | Chipset / Description | Type | VID:PID | Permissions | Lock State |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for d in devices:
            lines.append(_format_device_table_row(d))

    lines.append("")

    if esp_status:
        lines.append("### 🎮 ESP32-S3 Network HID Bridge")
        esp_icon = "🟢 ONLINE" if esp_status.get("online") else "🔴 OFFLINE"
        lat = f"{esp_status.get('latency_ms', 0):.1f} ms" if esp_status.get("online") else "-"
        lines.append(f"- **Target**: `http://{esp_status.get('ip')}/` ({esp_status.get('role', 'ESP32-S3')})")
        lines.append(f"- **Status**: **{esp_icon}** | **Latency**: `{lat}`")
        if not esp_status.get("online") and esp_status.get("error"):
            lines.append(f"- **Error**: `{esp_status['error']}`")

    return "\n".join(lines)


def main() -> int:
    """CLI Entry point for mcu_pulse."""
    parser = argparse.ArgumentParser(
        description="mcu_pulse.py - Hardware Serial & Microcontroller Diagnostics for RayLab"
    )
    parser.add_argument("--scan", "-s", action="store_true", help="Scan detected MCUs and serial ports")
    parser.add_argument("--all-serial", action="store_true", help="Include all raw motherboard serial ports")
    parser.add_argument("--stc-trigger", type=str, metavar="PORT", help="Send soft-reset byte to STC MCU port")
    parser.add_argument("--trigger-byte", type=str, default="0xFE", help="Custom byte/char for STC trigger")
    parser.add_argument("--baud", "-b", type=int, default=115200, help="Baud rate for serial operations")
    parser.add_argument("--esp-status", action="store_true", help="Check ESP32-S3 HID bridge status")
    parser.add_argument("--esp-ip", type=str, default=DEFAULT_ESP32_HID_IP, help="Target ESP32-S3 IP")
    parser.add_argument("--json", "-j", action="store_true", help="Output raw JSON format")

    args = parser.parse_args()
    mcu = MCUPulse()

    if args.stc_trigger:
        res = mcu.trigger_stc_reset(args.stc_trigger, baud=args.baud, trigger_byte=args.trigger_byte)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(f"✅ {res['message']}" if res.get("success") else f"❌ STC Trigger Failed: {res.get('error')}")
        return 0 if res.get("success") else 1

    if args.esp_status and not args.scan:
        res = mcu.check_esp32_hid_status(ip=args.esp_ip)
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else format_scan_markdown([], esp_status=res))
        return 0 if res.get("online") else 1

    devices = mcu.scan_ports(include_all_ttys=args.all_serial)
    esp_res = mcu.check_esp32_hid_status(ip=args.esp_ip)

    if args.json:
        print(json.dumps({"devices": devices, "esp32_hid": esp_res, "user_permissions": mcu.dialout_info}, indent=2, ensure_ascii=False))
    else:
        print(format_scan_markdown(devices, esp_status=esp_res))

    return 0


if __name__ == "__main__":
    sys.exit(main())
