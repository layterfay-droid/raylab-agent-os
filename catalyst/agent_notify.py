#!/usr/bin/env python3
"""
agent_notify.py - Multi-Channel Push Notification Client for RayLab & AI Agents.
Part of Project Catalyst (Phase 6).

Provides mobile telemetry & alert dispatching:
- Primary: ntfy.sh push notifications (pure Python stdlib, UTF-8/Thai native via JSON POST).
- Fallback 1: Telegram Webhook (via TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID).
- Fallback 2: Local desktop notification via notify-send.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Union

try:
    from catalyst.cluster_config import (
        DEFAULT_NTFY_SERVER,
        DEFAULT_NTFY_TOPIC,
        get_ntfy_config,
    )
except ImportError:
    try:
        from cluster_config import (
            DEFAULT_NTFY_SERVER,
            DEFAULT_NTFY_TOPIC,
            get_ntfy_config,
        )
    except ImportError:
        DEFAULT_NTFY_SERVER = "https://ntfy.sh"
        DEFAULT_NTFY_TOPIC = ""

        def get_ntfy_config():
            return (
                os.environ.get("NTFY_SERVER", DEFAULT_NTFY_SERVER).rstrip("/"),
                os.environ.get("NTFY_TOPIC", DEFAULT_NTFY_TOPIC).strip(),
            )

PRIORITY_MAP: Dict[str, int] = {
    "min": 1,
    "low": 2,
    "default": 3,
    "high": 4,
    "urgent": 5,
    "max": 5,
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
}


class AgentNotifier:
    """Dispatches notifications across ntfy.sh, Telegram, and local desktop."""

    def __init__(
        self,
        topic: Optional[str] = None,
        server: Optional[str] = None,
        telegram_token: Optional[str] = None,
        telegram_chat_id: Optional[str] = None,
        timeout: float = 8.0,
    ):
        """Initializes the AgentNotifier instance."""
        cfg_server, cfg_topic = get_ntfy_config()
        self.server = (server or cfg_server or DEFAULT_NTFY_SERVER).rstrip("/")
        self.topic = (topic if topic is not None else cfg_topic).strip()
        self.telegram_token = telegram_token or os.environ.get("TELEGRAM_BOT_TOKEN")
        self.telegram_chat_id = telegram_chat_id or os.environ.get("TELEGRAM_CHAT_ID")
        self.timeout = timeout

    def _normalize_priority(self, priority: Union[str, int]) -> int:
        """Normalizes priority input into an integer between 1 and 5."""
        if isinstance(priority, int):
            return max(1, min(5, priority))
        p_str = str(priority).strip().lower()
        return PRIORITY_MAP.get(p_str, 3)

    def _send_ntfy(
        self,
        message: str,
        title: Optional[str] = None,
        priority: int = 3,
        tags: Optional[List[str]] = None,
        click: Optional[str] = None,
        topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Dispatches push notification via ntfy.sh JSON POST."""
        target_topic = topic or self.topic
        payload: Dict[str, Any] = {
            "topic": target_topic,
            "message": message,
            "priority": priority,
        }
        if title:
            payload["title"] = title
        if tags:
            payload["tags"] = tags
        if click:
            payload["click"] = click

        req_data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.server,
            data=req_data,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "ProjectCatalyst-AgentNotifier/1.0",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw_body = resp.read().decode("utf-8")
            data = json.loads(raw_body) if raw_body else {}
            return {
                "success": True,
                "provider": "ntfy",
                "status_code": resp.status,
                "topic": target_topic,
                "response": data,
            }

    def _send_telegram(
        self,
        message: str,
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Dispatches alert via Telegram Bot webhook."""
        if not self.telegram_token or not self.telegram_chat_id:
            raise ValueError("Telegram token or chat_id not configured")

        tg_url = f"https://api.telegram.org/bot{self.telegram_token}/sendMessage"
        text_content = f"*{title}*\n{message}" if title else message
        payload = {
            "chat_id": self.telegram_chat_id,
            "text": text_content,
            "parse_mode": "Markdown",
        }
        req_data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            tg_url,
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return {
                "success": True,
                "provider": "telegram",
                "status_code": resp.status,
                "response": data,
            }

    def _send_desktop(
        self,
        message: str,
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Dispatches alert via local notify-send."""
        notify_bin = shutil.which("notify-send")
        if not notify_bin:
            raise FileNotFoundError("notify-send binary not found")

        has_display = bool(
            os.environ.get("DISPLAY")
            or os.environ.get("WAYLAND_DISPLAY")
            or os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        )
        if not has_display:
            raise EnvironmentError("No GUI display or DBus session available")

        cmd = [notify_bin, title or "RayLab Alert", message]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3.0)
        if proc.returncode != 0:
            raise RuntimeError(f"notify-send failed (exit {proc.returncode}): {proc.stderr}")

        return {
            "success": True,
            "provider": "desktop_notify_send",
            "status_code": 0,
        }

    def send(
        self,
        message: str,
        title: Optional[str] = None,
        priority: Union[str, int] = "default",
        tags: Optional[List[str]] = None,
        click: Optional[str] = None,
        topic: Optional[str] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Dispatches notification to ntfy.sh with fallback to Telegram and Desktop."""
        norm_priority = self._normalize_priority(priority)
        target_topic = topic or self.topic

        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "provider": "ntfy (simulated)",
                "payload": {
                    "topic": target_topic,
                    "title": title,
                    "message": message,
                    "priority": norm_priority,
                    "tags": tags,
                    "click": click,
                },
            }

        errors: List[Dict[str, str]] = []

        # 1. Primary: ntfy.sh (skip cleanly if no topic configured)
        if target_topic:
            try:
                return self._send_ntfy(
                    message=message,
                    title=title,
                    priority=norm_priority,
                    tags=tags,
                    click=click,
                    topic=target_topic,
                )
            except Exception as e:
                errors.append({"provider": "ntfy", "error": str(e)})
        else:
            errors.append({"provider": "ntfy", "error": "NTFY_TOPIC not configured"})

        # 2. Fallback 1: Telegram
        if self.telegram_token and self.telegram_chat_id:
            try:
                res = self._send_telegram(message=message, title=title)
                res["fallback_from"] = "ntfy"
                res["previous_errors"] = errors
                return res
            except Exception as e:
                errors.append({"provider": "telegram", "error": str(e)})

        # 3. Fallback 2: notify-send
        try:
            res = self._send_desktop(message=message, title=title)
            res["fallback_from"] = "ntfy/telegram"
            res["previous_errors"] = errors
            return res
        except Exception as e:
            errors.append({"provider": "desktop_notify_send", "error": str(e)})

        return {
            "success": False,
            "error": "All notification providers failed",
            "details": errors,
        }

    def test(self, topic: Optional[str] = None, dry_run: bool = False) -> Dict[str, Any]:
        """Sends a verification test notification."""
        test_msg = "🚀 Project Catalyst Mobile Telemetry & Sentinel Link Active!\nSent from RayLab Central Hub."
        return self.send(
            message=test_msg,
            title="⚡ RayLab Sentinel Online",
            priority="high",
            tags=["rocket", "white_check_mark", "satellite"],
            topic=topic,
            dry_run=dry_run,
        )


def _print_cli_result(res: Dict[str, Any], json_output: bool) -> None:
    """Formats and prints the notification response."""
    if json_output:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if res.get("success"):
        prov = res.get("provider", "unknown")
        mode = " [DRY-RUN]" if res.get("dry_run") else ""
        print(f"[OK]{mode} Notification dispatched successfully via {prov}")
    else:
        print(f"[Error] Failed to send notification: {res.get('error')}", file=sys.stderr)
        for err in res.get("details", []):
            print(f"  • {err.get('provider')}: {err.get('error')}", file=sys.stderr)


def main() -> None:
    """Main CLI entrypoint for agent_notify."""
    parser = argparse.ArgumentParser(
        description="Agent Push Notification Client (Project Catalyst Phase 6)"
    )
    parser.add_argument("message", nargs="?", default=None, help="Notification message body")
    parser.add_argument("-t", "--title", default=None, help="Notification title")
    parser.add_argument(
        "-p",
        "--priority",
        default="default",
        help="Priority (min/1, low/2, default/3, high/4, urgent/max/5)",
    )
    parser.add_argument("--tags", default=None, help="Comma-separated emoji tags (e.g. 'warning,skull')")
    parser.add_argument("--click", default=None, help="URL to open when notification is clicked")
    parser.add_argument("--topic", default=None, help=f"Custom ntfy topic (default: {DEFAULT_NTFY_TOPIC})")
    parser.add_argument("--server", default=None, help=f"Custom ntfy server (default: {DEFAULT_NTFY_SERVER})")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without making network requests")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument("--test", action="store_true", help="Send a self-test telemetry notification")

    args = parser.parse_args()
    notifier = AgentNotifier(topic=args.topic, server=args.server)

    if args.test:
        res = notifier.test(topic=args.topic, dry_run=args.dry_run)
    else:
        msg = args.message
        if not msg:
            if not sys.stdin.isatty():
                msg = sys.stdin.read().strip()
            else:
                parser.error("A message or --test is required.")

        parsed_tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
        res = notifier.send(
            message=msg,
            title=args.title,
            priority=args.priority,
            tags=parsed_tags,
            click=args.click,
            topic=args.topic,
            dry_run=args.dry_run,
        )

    _print_cli_result(res, args.json)
    if not res.get("success"):
        sys.exit(1)


if __name__ == "__main__":
    main()
