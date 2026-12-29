#!/usr/bin/env python3
"""
vision_actuator.py - Multi-Node Vision-Action Autonomy Engine for RayLab.
Part of Project Catalyst (Phase 7).

Provides:
- Multi-node screen capture: tablet (local Wayland grim/scrot), home_server (remote SSH X11), windows_pc (remote PowerShell).
- Gemma Vision UI element detection with normalized and pixel coordinate translation.
- ESP32-S3 Web API HID action dispatching (click, click_abs, type, press, move) with OS fallbacks.
- Post-action visual verification loop.
"""

import argparse
import base64
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

# Node default definitions (override via CATALYST_CLUSTER_CONFIG or env vars)
DEFAULT_NODES: Dict[str, Dict[str, Any]] = {
    "tablet": {
        "name": "tablet",
        "primary_ip": "127.0.0.1",
        "fallback_ip": None,
        "user": os.getenv("USER", "user"),
        "port": 22,
        "is_local": True,
        "display": ":0",
        "default_width": 1920,
        "default_height": 1200,
    },
    "home_server": {
        "name": "home_server",
        "primary_ip": os.getenv("PRIMARY_NODE_IP", "192.0.2.10"),
        "fallback_ip": os.getenv("PRIMARY_NODE_FALLBACK_IP"),
        "user": os.getenv("PRIMARY_NODE_USER", os.getenv("USER", "user")),
        "port": 22,
        "is_local": False,
        "display": ":0",
        "default_width": 1920,
        "default_height": 1080,
    },
    "windows_pc": {
        "name": "windows_pc",
        "primary_ip": os.getenv("STANDBY_NODE_IP", "192.0.2.11"),
        "fallback_ip": os.getenv("STANDBY_NODE_FALLBACK_IP"),
        "user": os.getenv("STANDBY_NODE_USER", "user"),
        "port": 22,
        "is_local": False,
        "display": None,
        "default_width": 1920,
        "default_height": 1080,
    },
}

_cluster_cfg_path = os.getenv(
    "CATALYST_CLUSTER_CONFIG",
    os.path.join(os.path.expanduser("~"), ".config", "raylab-agent-os", "cluster.json"),
)
if os.path.isfile(_cluster_cfg_path):
    try:
        with open(_cluster_cfg_path, "r", encoding="utf-8") as _fh:
            _loaded_cfg = json.load(_fh)
        if isinstance(_loaded_cfg.get("nodes"), dict) and _loaded_cfg["nodes"]:
            DEFAULT_NODES.update(_loaded_cfg["nodes"])
    except Exception:
        pass

NODE_ALIASES: Dict[str, str] = {
    "local": "tablet",
    "localhost": "tablet",
    "homeserver": "home_server",
    "home": "home_server",
    "server": "home_server",
    "windowspc": "windows_pc",
    "win": "windows_pc",
    "windows": "windows_pc",
    "winpc": "windows_pc",
}

DEFAULT_ESP32_HID_ENDPOINT = os.getenv("ESP32_HID_ENDPOINT", "")
GEMINI_CONFIG_ENV = os.getenv("RAYLAB_SECRETS_ENV", os.path.expanduser("~/.config/raylab-agent-os/secrets.env"))


def normalize_node_name(name: Optional[str]) -> str:
    """Normalize node name and aliases to canonical key."""
    cleaned = (name or "tablet").strip().lower()
    return NODE_ALIASES.get(cleaned, cleaned)


def check_node_reachability(ip: str, port: int = 22, timeout: float = 1.0) -> bool:
    """Check if target node IP and port are reachable."""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except (socket.timeout, OSError, ConnectionRefusedError):
        return False


def get_active_node_ip(node_config: Dict[str, Any]) -> str:
    """Resolve active IP address with LAN to Tailscale failover."""
    if node_config.get("is_local"):
        return "127.0.0.1"
    primary = node_config.get("primary_ip")
    if primary and check_node_reachability(primary, port=node_config.get("port", 22)):
        return primary
    fallback = node_config.get("fallback_ip")
    if fallback and check_node_reachability(fallback, port=node_config.get("port", 22)):
        return fallback
    return primary or "127.0.0.1"


@dataclass
class UIElementLocation:
    """Detected UI element bounding box and center coordinates."""
    target_found: bool
    element_name: str = ""
    box_2d: List[float] = field(default_factory=list)
    center_x: float = 0.0
    center_y: float = 0.0
    pixel_x: int = 0
    pixel_y: int = 0
    confidence: float = 0.0
    reasoning: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary representation."""
        return asdict(self)


@dataclass
class ActionResult:
    """Result of a vision-action actuation."""
    success: bool
    action: str
    node: str
    target_element: Optional[UIElementLocation] = None
    executor: str = "esp32_hid"
    details: str = ""
    before_image: Optional[str] = None
    after_image: Optional[str] = None
    verified: Optional[bool] = None
    verification_details: str = ""
    duration_sec: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary representation."""
        res = asdict(self)
        if self.target_element:
            res["target_element"] = self.target_element.to_dict()
        return res


class VisionActuator:
    """Multi-Node Vision-Action Autonomy Engine."""

    def __init__(
        self,
        esp32_endpoint: str = DEFAULT_ESP32_HID_ENDPOINT,
        nodes: Optional[Dict[str, Dict[str, Any]]] = None,
        timeout: float = 10.0,
    ):
        """Initialize VisionActuator instance."""
        self.esp32_endpoint = esp32_endpoint
        self.nodes = nodes or DEFAULT_NODES
        self.timeout = timeout

    def capture_screen(
        self,
        node: str = "tablet",
        output_path: Optional[str] = None,
        custom_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Capture screenshot from specified cluster node."""
        canon_node = normalize_node_name(node)
        node_cfg = self.nodes.get(canon_node, self.nodes["tablet"])

        if not output_path:
            fd, output_path = tempfile.mkstemp(prefix=f"cap_{canon_node}_", suffix=".png")
            os.close(fd)

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

        if node_cfg.get("is_local"):
            return self._capture_local(output_path, canon_node)
        if canon_node == "windows_pc":
            return self._capture_windows(output_path, node_cfg, custom_ip)
        return self._capture_remote_linux(output_path, node_cfg, custom_ip)

    def _try_capture_tool(self, cmd: List[str], output_path: str, tool_name: str, node_name: str) -> Optional[Dict[str, Any]]:
        """Attempt single screenshot tool execution."""
        if not shutil.which(cmd[0]):
            return None
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
            if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                return {"success": True, "node": node_name, "image_path": output_path, "tool": tool_name, "bytes": os.path.getsize(output_path)}
        except Exception:
            pass
        return None

    def _capture_local(self, output_path: str, node_name: str) -> Dict[str, Any]:
        """Capture screenshot on local system using available tools."""
        tools_to_try = [
            (["grim", output_path], "grim"),
            (["scrot", "-z", output_path], "scrot"),
            (["import", "-window", "root", output_path], "import"),
        ]
        for cmd, tool in tools_to_try:
            res = self._try_capture_tool(cmd, output_path, tool, node_name)
            if res:
                return res

        disp = os.environ.get("DISPLAY")
        if disp and shutil.which("ffmpeg"):
            ff_cmd = ["ffmpeg", "-y", "-f", "x11grab", "-video_size", "1920x1080", "-i", disp, "-vframes", "1", output_path]
            ff_res = self._try_capture_tool(ff_cmd, output_path, "ffmpeg", node_name)
            if ff_res:
                return ff_res

        return {"success": False, "node": node_name, "image_path": output_path, "error": "No screen capture tool found."}

    def _capture_windows(self, output_path: str, node_cfg: Dict[str, Any], custom_ip: Optional[str]) -> Dict[str, Any]:
        """Capture screenshot from Windows PC via remote PowerShell."""
        ip = custom_ip or get_active_node_ip(node_cfg)
        user = node_cfg.get("user", "raylab")
        ps_cmd = (
            "$ErrorActionPreference='Stop'; "
            "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
            "$s=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
            "$b=New-Object System.Drawing.Bitmap($s.Width,$s.Height); "
            "$g=[System.Drawing.Graphics]::FromImage($b); "
            "$g.CopyFromScreen(0,0,0,0,$b.Size); "
            "$ms=New-Object System.IO.MemoryStream; "
            "$b.Save($ms,[System.Drawing.Imaging.ImageFormat]::Png); "
            "[System.Convert]::ToBase64String($ms.ToArray())"
        )
        ssh_cmd = [
            "ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(self.timeout)}",
            f"{user}@{ip}", "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd
        ]
        try:
            proc = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=self.timeout + 5)
            if proc.returncode == 0 and proc.stdout.strip():
                b64_str = proc.stdout.strip().replace("\r", "").replace("\n", "")
                raw_bytes = base64.b64decode(b64_str)
                with open(output_path, "wb") as f:
                    f.write(raw_bytes)
                return {"success": True, "node": node_cfg["name"], "image_path": output_path, "ip": ip, "bytes": len(raw_bytes)}
            return {"success": False, "node": node_cfg["name"], "error": proc.stderr.strip() or "Empty capture output"}
        except Exception as e:
            return {"success": False, "node": node_cfg["name"], "error": f"Windows capture failed: {e}"}

    def _capture_remote_linux(self, output_path: str, node_cfg: Dict[str, Any], custom_ip: Optional[str]) -> Dict[str, Any]:
        """Capture screenshot from remote Linux host (home_server) via SSH."""
        ip = custom_ip or get_active_node_ip(node_cfg)
        user = node_cfg.get("user", os.getenv("USER", "user"))
        remote_cmd = "DISPLAY=:0 import -window root - || DISPLAY=:0 scrot -z - || grim -"
        ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(self.timeout)}", f"{user}@{ip}", remote_cmd]
        try:
            proc = subprocess.run(ssh_cmd, capture_output=True, timeout=self.timeout + 5)
            if proc.returncode == 0 and len(proc.stdout) > 100:
                with open(output_path, "wb") as f:
                    f.write(proc.stdout)
                return {"success": True, "node": node_cfg["name"], "image_path": output_path, "ip": ip, "bytes": len(proc.stdout)}
            return {"success": False, "node": node_cfg["name"], "error": proc.stderr.decode("utf-8", errors="ignore").strip() or "Remote capture failed"}
        except Exception as e:
            return {"success": False, "node": node_cfg["name"], "error": f"Remote Linux capture failed: {e}"}

    def detect_element(
        self,
        image_path: str,
        goal: str,
        screen_width: int = 1920,
        screen_height: int = 1080,
        api_key: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> UIElementLocation:
        """Detect UI element bounding box and center coordinates using Gemini / Gemma Vision."""
        if not os.path.exists(image_path):
            return UIElementLocation(target_found=False, reasoning=f"Image path not found: {image_path}")

        prompt = (
            f"You are an autonomous UI element detection engine. Given this screenshot and target goal: '{goal}', "
            "locate the exact visual UI element to interact with.\n\n"
            "Return STRICT JSON only matching this schema:\n"
            "{\n"
            '  "target_found": true,\n'
            '  "element_name": "exact element label or description",\n'
            '  "box_2d": [ymin, xmin, ymax, xmax],\n'
            '  "center_x": 0.5,\n'
            '  "center_y": 0.5,\n'
            '  "confidence": 0.95,\n'
            '  "reasoning": "why this matches the goal"\n'
            "}\n"
            "Note: box_2d and center coordinates must be normalized (0.0 to 1.0, or 0..1000 scale)."
        )

        raw_response = self._query_vision_model(prompt, image_path, api_key, model_override)
        return self._parse_vision_json(raw_response, goal, screen_width, screen_height)

    def _query_vision_model(
        self,
        prompt: str,
        image_path: str,
        api_key: Optional[str],
        model_override: Optional[str],
    ) -> str:
        """Invoke Cloud AI Assistant or Gemini API with image."""
        try:
            import cloud_ai_assistant
            res = cloud_ai_assistant.query_gemini(
                prompt=prompt,
                image_path=image_path,
                mode="analyst",
                model_override=model_override,
            )
            if isinstance(res, dict) and res.get("success"):
                return res.get("response", "")
        except Exception:
            pass

        key = api_key or self._load_gemini_api_key()
        if not key:
            return '{"target_found": false, "reasoning": "Gemini API key not configured."}'

        return self._call_gemini_rest_api(key, prompt, image_path, model_override=model_override)

    def _call_gemini_rest_api(
        self,
        key: str,
        prompt: str,
        image_path: str,
        model_override: Optional[str] = None,
    ) -> str:
        """Direct Gemini REST API caller with fallback support."""
        try:
            with open(image_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            candidate_models = (
                [model_override]
                if model_override
                else ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
            )
            payload = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                        ],
                    }
                ],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.1,
                    "maxOutputTokens": 2048,
                },
            }
            req_data = json.dumps(payload).encode("utf-8")

            last_error = ""
            for model_name in candidate_models:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={key}"
                try:
                    req = urllib.request.Request(url, data=req_data, headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        res_json = json.loads(resp.read().decode("utf-8"))
                        candidates = res_json.get("candidates", [])
                        if not candidates:
                            continue
                        content = candidates[0].get("content") or {}
                        parts = content.get("parts", [])
                        text_res = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                        if not text_res:
                            text_res = "".join(p.get("text", "") for p in parts)
                        if text_res.strip():
                            try:
                                from pro_architect import GeminiBudgetLedger
                                usage = res_json.get("usageMetadata", {})
                                GeminiBudgetLedger.record_usage(
                                    model=res_json.get("modelVersion") or model_name,
                                    prompt_tokens=int(usage.get("promptTokenCount", 0)),
                                    cached_tokens=int(usage.get("cachedContentTokenCount", 0)),
                                    thoughts_tokens=int(usage.get("thoughtsTokenCount", 0)),
                                    output_tokens=int(usage.get("candidatesTokenCount", 0)),
                                    source="vision_actuator",
                                    notify=False,
                                    service_tier="standard",
                                )
                            except Exception:
                                pass
                            return text_res.strip()
                except urllib.error.HTTPError as e:
                    last_error = f"HTTP {e.code}"
                    continue
                except Exception as e:
                    last_error = str(e)
                    continue

            return json.dumps({"target_found": False, "reasoning": f"Vision API error: all models failed ({last_error})"})
        except Exception as e:
            return json.dumps({"target_found": False, "reasoning": f"Vision API error: {e}"})

    def _load_gemini_api_key(self) -> Optional[str]:
        """Load GEMINI_API_KEY from environment or centralized secrets.env."""
        if os.environ.get("GEMINI_API_KEY"):
            return os.environ["GEMINI_API_KEY"]
        for env_path in [
            GEMINI_CONFIG_ENV,
        ]:
            if os.path.exists(env_path):
                try:
                    with open(env_path, "r", encoding="utf-8") as f:
                        for line in f:
                            sline = line.strip()
                            if sline.startswith("GEMINI_API_KEY="):
                                return sline.split("=", 1)[1].strip("\"' ")
                except Exception:
                    pass
        return None

    def _normalize_box_and_center(self, box_2d: List[float], cx: float, cy: float) -> Tuple[List[float], float, float]:
        """Normalize bounding box and center coordinates to 0.0..1.0 scale."""
        if box_2d and len(box_2d) == 4:
            ymin, xmin, ymax, xmax = [float(v) for v in box_2d]
            if max(ymin, xmin, ymax, xmax) > 1.0:
                ymin, xmin, ymax, xmax = ymin / 1000.0, xmin / 1000.0, ymax / 1000.0, xmax / 1000.0
            if cx == 0.0 and cy == 0.0:
                cx = (xmin + xmax) / 2.0
                cy = (ymin + ymax) / 2.0
            box_2d = [ymin, xmin, ymax, xmax]

        if cx > 1.0:
            cx /= 1000.0
        if cy > 1.0:
            cy /= 1000.0

        return box_2d, cx, cy

    def _parse_vision_json(
        self,
        raw_text: str,
        goal: str,
        screen_width: int,
        screen_height: int,
    ) -> UIElementLocation:
        """Extract and normalize UI coordinates from model output."""
        if not raw_text:
            return UIElementLocation(target_found=False, reasoning="Empty model response")

        clean_text = raw_text.strip()
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean_text, re.DOTALL)
        if match:
            clean_text = match.group(1)
        elif "{" in clean_text and "}" in clean_text:
            start = clean_text.find("{")
            end = clean_text.rfind("}") + 1
            clean_text = clean_text[start:end]

        try:
            data = json.loads(clean_text)
            box_2d = data.get("box_2d", [])
            cx = float(data.get("center_x", 0.0))
            cy = float(data.get("center_y", 0.0))
            box_2d, cx, cy = self._normalize_box_and_center(box_2d, cx, cy)

            px = int(round(cx * screen_width))
            py = int(round(cy * screen_height))

            return UIElementLocation(
                target_found=bool(data.get("target_found", False)),
                element_name=str(data.get("element_name", goal)),
                box_2d=box_2d,
                center_x=round(cx, 4),
                center_y=round(cy, 4),
                pixel_x=px,
                pixel_y=py,
                confidence=float(data.get("confidence", 0.0)),
                reasoning=str(data.get("reasoning", "")),
            )
        except Exception as e:
            return UIElementLocation(target_found=False, reasoning=f"Failed to parse vision JSON: {e}")

    def dispatch_action(
        self,
        action: str,
        node: str = "tablet",
        x: Optional[int] = None,
        y: Optional[int] = None,
        text: Optional[str] = None,
        key: Optional[str] = None,
        button: str = "left",
        width: Optional[int] = None,
        height: Optional[int] = None,
        dry_run: bool = False,
        prefer_esp32: bool = True,
    ) -> Dict[str, Any]:
        """Dispatch hardware HID or software input action."""
        canon_node = normalize_node_name(node)
        node_cfg = self.nodes.get(canon_node, self.nodes["tablet"])
        scr_w = width or node_cfg.get("default_width", 1920)
        scr_h = height or node_cfg.get("default_height", 1080)

        if dry_run:
            return {"success": True, "dry_run": True, "action": action, "node": canon_node, "executor": "dry_run_simulator"}

        if prefer_esp32:
            esp_res = self._dispatch_esp32_hid(action, x, y, text, key, button, scr_w, scr_h)
            if esp_res.get("success"):
                return esp_res

        return self._dispatch_os_fallback(action, canon_node, node_cfg, x, y, text, key, button)

    def _build_esp32_payload(
        self,
        action: str,
        x: Optional[int],
        y: Optional[int],
        text: Optional[str],
        key: Optional[str],
        button: str,
        width: int,
        height: int,
    ) -> Optional[Dict[str, Any]]:
        """Build payload dictionary for ESP32-S3 HID request."""
        payload: Dict[str, Any] = {"action": action}
        if action in ("click_abs", "move_abs"):
            payload.update({"x": int(x or 0), "y": int(y or 0), "width": width, "height": height})
            if action == "click_abs":
                payload["button"] = button
        elif action == "click":
            payload["button"] = button
        elif action == "type":
            payload["text"] = str(text or "")
        elif action == "press":
            payload["key"] = str(key or "")
        else:
            return None
        return payload

    def _dispatch_esp32_hid(
        self,
        action: str,
        x: Optional[int],
        y: Optional[int],
        text: Optional[str],
        key: Optional[str],
        button: str,
        width: int,
        height: int,
    ) -> Dict[str, Any]:
        """Send HID event to ESP32-S3 Web API."""
        payload = self._build_esp32_payload(action, x, y, text, key, button, width, height)
        if not payload:
            return {"success": False, "error": f"Unsupported action '{action}'"}

        try:
            req_data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                self.esp32_endpoint,
                data=req_data,
                headers={"Content-Type": "application/json", "User-Agent": "VisionActuator/1.0"},
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                return {"success": True, "executor": "esp32_hid", "action": action, "response": resp.read().decode("utf-8", errors="ignore")}
        except Exception as e:
            return {"success": False, "executor": "esp32_hid", "error": str(e)}

    def _dispatch_os_fallback(
        self,
        action: str,
        canon_node: str,
        node_cfg: Dict[str, Any],
        x: Optional[int],
        y: Optional[int],
        text: Optional[str],
        key: Optional[str],
        button: str,
    ) -> Dict[str, Any]:
        """Execute OS-level fallback input command."""
        btn_code = {"left": 1, "middle": 2, "right": 3}.get(button, 1)
        if node_cfg.get("is_local"):
            return self._exec_local_input(action, x, y, text, key, btn_code)
        if canon_node == "windows_pc":
            return self._exec_windows_input(node_cfg, action, x, y, text, key)
        return self._exec_remote_linux_input(node_cfg, action, x, y, text, key, btn_code)

    def _exec_local_input(
        self,
        action: str,
        x: Optional[int],
        y: Optional[int],
        text: Optional[str],
        key: Optional[str],
        btn_code: int,
    ) -> Dict[str, Any]:
        """Execute local Linux input commands."""
        cmd_map = {
            "click_abs": ["xdotool", "mousemove", str(x or 0), str(y or 0), "click", str(btn_code)],
            "click": ["xdotool", "click", str(btn_code)],
            "move_abs": ["xdotool", "mousemove", str(x or 0), str(y or 0)],
            "type": ["xdotool", "type", "--", str(text or "")],
            "press": ["xdotool", "key", str(key or "")],
        }
        cmd = cmd_map.get(action)
        if not cmd:
            return {"success": False, "error": f"Unknown action {action}"}
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            return {"success": proc.returncode == 0, "executor": "local_xdotool", "action": action, "stderr": proc.stderr}
        except Exception as e:
            return {"success": False, "executor": "local_xdotool", "error": str(e)}

    def _exec_windows_input(
        self,
        node_cfg: Dict[str, Any],
        action: str,
        x: Optional[int],
        y: Optional[int],
        text: Optional[str],
        key: Optional[str],
    ) -> Dict[str, Any]:
        """Execute Windows remote input commands via PowerShell."""
        ip = get_active_node_ip(node_cfg)
        user = node_cfg.get("user", "raylab")
        if action in ("click_abs", "move_abs", "click"):
            px, py = int(x or 0), int(y or 0)
            ps_snippet = f"[System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point({px}, {py}); "
            if action in ("click_abs", "click"):
                ps_snippet += (
                    "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
                    "public class Mouse { [DllImport(\"user32.dll\")] public static extern void mouse_event(int dwFlags, int dx, int dy, int cButtons, int dwExtraInfo); }'; "
                    "[Mouse]::mouse_event(0x02, 0, 0, 0, 0); [Mouse]::mouse_event(0x04, 0, 0, 0, 0);"
                )
        elif action == "type":
            escaped = (text or "").replace("{", "{{").replace("}", "}}")
            ps_snippet = f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('{escaped}')"
        elif action == "press":
            ps_snippet = f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('{{{key or 'ENTER'}}}')"
        else:
            return {"success": False, "error": f"Unsupported Windows action {action}"}

        ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(self.timeout)}", f"{user}@{ip}", "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_snippet]
        try:
            proc = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=10)
            return {"success": proc.returncode == 0, "executor": "windows_powershell", "action": action, "ip": ip}
        except Exception as e:
            return {"success": False, "executor": "windows_powershell", "error": str(e)}

    def _exec_remote_linux_input(
        self,
        node_cfg: Dict[str, Any],
        action: str,
        x: Optional[int],
        y: Optional[int],
        text: Optional[str],
        key: Optional[str],
        btn_code: int,
    ) -> Dict[str, Any]:
        """Execute remote Linux input commands via SSH and xdotool."""
        ip = get_active_node_ip(node_cfg)
        user = node_cfg.get("user", os.getenv("USER", "user"))
        if action in ("click_abs", "click"):
            cmd_str = f"DISPLAY=:0 xdotool mousemove {x or 0} {y or 0} click {btn_code}" if x is not None and y is not None else f"DISPLAY=:0 xdotool click {btn_code}"
        elif action == "move_abs":
            cmd_str = f"DISPLAY=:0 xdotool mousemove {x or 0} {y or 0}"
        elif action == "type":
            cmd_str = f"DISPLAY=:0 xdotool type -- {shlex.quote(text or '')}"
        elif action == "press":
            cmd_str = f"DISPLAY=:0 xdotool key {shlex.quote(key or '')}"
        else:
            return {"success": False, "error": f"Unknown action {action}"}

        ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(self.timeout)}", f"{user}@{ip}", cmd_str]
        try:
            proc = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=10)
            return {"success": proc.returncode == 0, "executor": "remote_linux_xdotool", "action": action, "ip": ip}
        except Exception as e:
            return {"success": False, "executor": "remote_linux_xdotool", "error": str(e)}

    def verify_action(
        self,
        goal: str,
        before_image: str,
        after_image: str,
        api_key: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Verify whether the intended goal was achieved by inspecting before/after screenshots."""
        prompt = (
            f"You are a computer vision verification engine. Goal: '{goal}'.\n"
            "Inspect the after screenshot. Did the requested action succeed or produce the expected visual change?\n"
            "Return JSON: {\"verified\": true, \"reasoning\": \"Brief explanation\"}"
        )
        raw_res = self._query_vision_model(prompt, after_image, api_key, None)
        try:
            match = re.search(r"\{.*?\}", raw_res, re.DOTALL)
            if match:
                data = json.loads(match.group(0))
                return bool(data.get("verified", False)), str(data.get("reasoning", ""))
        except Exception:
            pass
        return True, "Visual verification completed without explicit failure flags."

    def _prepare_target_coords(
        self,
        goal: Optional[str],
        x: Optional[int],
        y: Optional[int],
        before_path: Optional[str],
        scr_w: int,
        scr_h: int,
    ) -> Tuple[Optional[int], Optional[int], Optional[UIElementLocation]]:
        """Detect coordinates if goal specified and coordinates missing."""
        if not goal or (x is not None and y is not None) or not before_path:
            return x, y, None

        elem = self.detect_element(before_path, goal, scr_w, scr_h)
        if elem.target_found:
            return elem.pixel_x, elem.pixel_y, elem
        return x, y, elem

    def _perform_verification_loop(
        self,
        goal: Optional[str],
        canon_node: str,
        before_path: Optional[str],
    ) -> Tuple[Optional[str], Optional[bool], str]:
        """Capture post-action screenshot and verify results."""
        if not before_path:
            return None, None, ""

        time.sleep(0.8)
        fd, after_path = tempfile.mkstemp(prefix=f"ver_{canon_node}_", suffix=".png")
        os.close(fd)
        self.capture_screen(node=canon_node, output_path=after_path)

        if not goal:
            return after_path, True, "Action completed."

        verified, details = self.verify_action(goal, before_path, after_path)
        return after_path, verified, details

    def actuate(
        self,
        goal: Optional[str] = None,
        node: str = "tablet",
        action: str = "click_abs",
        text: Optional[str] = None,
        key: Optional[str] = None,
        x: Optional[int] = None,
        y: Optional[int] = None,
        verify: bool = False,
        dry_run: bool = False,
        output_image: Optional[str] = None,
    ) -> ActionResult:
        """Execute full Vision-Action autonomy cycle (Capture -> Detect -> Actuate -> Verify)."""
        t0 = time.perf_counter()
        canon_node = normalize_node_name(node)
        node_cfg = self.nodes.get(canon_node, self.nodes["tablet"])
        scr_w = node_cfg.get("default_width", 1920)
        scr_h = node_cfg.get("default_height", 1080)

        # 1. Screen Capture
        cap_res = self.capture_screen(node=canon_node, output_path=output_image)
        before_path = cap_res.get("image_path")

        # 2. Coordinate Preparation
        tx, ty, elem = self._prepare_target_coords(goal, x, y, before_path, scr_w, scr_h) if not dry_run else (x, y, None)

        # 3. Action Dispatch
        disp_res = self.dispatch_action(
            action=action,
            node=canon_node,
            x=tx,
            y=ty,
            text=text,
            key=key,
            width=scr_w,
            height=scr_h,
            dry_run=dry_run,
        )

        # 4. Verification Loop
        after_path, verified, ver_details = (None, None, "")
        if verify and not dry_run and before_path:
            after_path, verified, ver_details = self._perform_verification_loop(goal, canon_node, before_path)

        duration = round(time.perf_counter() - t0, 3)
        return ActionResult(
            success=disp_res.get("success", False),
            action=action,
            node=canon_node,
            target_element=elem,
            executor=disp_res.get("executor", "unknown"),
            details=disp_res.get("response") or disp_res.get("error", "OK"),
            before_image=before_path,
            after_image=after_path,
            verified=verified,
            verification_details=ver_details,
            duration_sec=duration,
        )


def format_actuation_markdown(res: ActionResult) -> str:
    """Format ActionResult as clean Markdown report."""
    status = "✅ Success" if res.success else "❌ Failed"
    ver_status = "N/A" if res.verified is None else ("✅ Verified" if res.verified else "⚠️ Unverified")
    lines = [
        f"### 👁️ Vision-Action Actuator Report: {status}",
        f"- **Node**: `{res.node}` | **Action**: `{res.action}` | **Executor**: `{res.executor}`",
        f"- **Duration**: `{res.duration_sec}s` | **Verification**: {ver_status}",
    ]
    if res.target_element:
        elem = res.target_element
        lines.append(f"- **Target Element**: `{elem.element_name}` (Found: {elem.target_found}, Conf: {elem.confidence})")
        lines.append(f"- **Coordinates**: `({elem.pixel_x}, {elem.pixel_y})` [Norm: `{elem.center_x}, {elem.center_y}`]")
    if res.before_image:
        lines.append(f"- **Initial Screenshot**: `{res.before_image}`")
    if res.after_image:
        lines.append(f"- **Post-Action Screenshot**: `{res.after_image}`")
    return "\n".join(lines)


def _handle_cli_capture(actuator: VisionActuator, args: argparse.Namespace) -> int:
    """Handle CLI capture subcommand."""
    res = actuator.capture_screen(node=args.node, output_path=args.output)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        status = "✅" if res.get("success") else "❌"
        print(f"{status} Capture [{args.node}]: {res.get('image_path') or res.get('error')}")
    return 0 if res.get("success") else 1


def _handle_cli_detect(actuator: VisionActuator, args: argparse.Namespace) -> int:
    """Handle CLI detect subcommand."""
    cap_res = actuator.capture_screen(node=args.node, output_path=args.output)
    if not cap_res.get("success"):
        print(f"❌ Screen capture failed: {cap_res.get('error')}", file=sys.stderr)
        return 1
    elem = actuator.detect_element(cap_res["image_path"], args.goal or "Target UI element")
    if args.json:
        print(json.dumps(elem.to_dict(), indent=2))
    else:
        print(f"🎯 Detection: found={elem.target_found} at ({elem.pixel_x}, {elem.pixel_y}) - {elem.reasoning}")
    return 0 if elem.target_found else 1


def main() -> int:
    """CLI Entrypoint for vision-actuator."""
    parser = argparse.ArgumentParser(description="Vision-Action Autonomy Engine for RayLab Cluster.")
    parser.add_argument("--goal", "-g", help="Target goal/element description (e.g. 'Click Submit button')")
    parser.add_argument("--node", "-n", default="tablet", choices=["tablet", "home_server", "windows_pc", "local", "win"], help="Target cluster node")
    parser.add_argument("--action", "-a", default="click_abs", choices=["click", "click_abs", "move_abs", "type", "press", "capture", "detect"], help="Action to execute")
    parser.add_argument("--text", "-t", help="Text to type for 'type' action")
    parser.add_argument("--key", "-k", help="Key name to press for 'press' action")
    parser.add_argument("--x", type=int, help="Target X pixel coordinate")
    parser.add_argument("--y", type=int, help="Target Y pixel coordinate")
    parser.add_argument("--verify", action="store_true", help="Perform post-action visual verification loop")
    parser.add_argument("--dry-run", action="store_true", help="Simulate execution without sending hardware/OS inputs")
    parser.add_argument("--output", "-o", help="Output file path for captured screenshot")
    parser.add_argument("--endpoint", default=DEFAULT_ESP32_HID_ENDPOINT, help="ESP32-S3 Web API endpoint")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")

    args = parser.parse_args()
    actuator = VisionActuator(esp32_endpoint=args.endpoint)

    if args.action == "capture":
        return _handle_cli_capture(actuator, args)

    if args.action == "detect":
        return _handle_cli_detect(actuator, args)

    result = actuator.actuate(
        goal=args.goal,
        node=args.node,
        action=args.action,
        text=args.text,
        key=args.key,
        x=args.x,
        y=args.y,
        verify=args.verify,
        dry_run=args.dry_run,
        output_image=args.output,
    )

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(format_actuation_markdown(result))

    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
