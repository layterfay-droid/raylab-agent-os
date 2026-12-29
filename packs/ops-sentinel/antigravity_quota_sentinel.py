#!/usr/bin/env python3
"""
Antigravity Connect-RPC Quota Sentinel daemon.

This daemon periodically queries the Antigravity language server for the Gemini
quota usage, tracks milestones, persists state, and sends notifications via
ntfy.sh.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import pathlib
import re
import subprocess
import sys
import time
import typing
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

STATE_FILE_PATH = pathlib.Path(
    os.environ.get(
        'QUOTA_STATE_FILE',
        str(pathlib.Path.home() / '.gemini' / 'scripts' / 'catalyst' / 'data' / 'quota_state.json'),
    )
)
NTFY_URL = os.environ.get('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')
NTFY_TOPIC = os.environ.get('NTFY_TOPIC', '').strip()
RPC_PATH = '/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary'

# --------------------------------------------------------------------------- #
# Helper Functions
# --------------------------------------------------------------------------- #


def _run_subprocess(command: List[str]) -> None:
    """
    Execute a subprocess command, ignoring any errors.

    Args:
        command: List of command arguments.
    """
    try:
        subprocess.run(command, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        logging.debug("Subprocess %s failed: %s", command, exc)


# --------------------------------------------------------------------------- #
# QuotaState
# --------------------------------------------------------------------------- #


class QuotaState:
    """
    Persistent state for quota tracking.

    The state is stored as JSON on disk and includes the last notified milestone,
    the last observed reset time, the last observed percentage, and a timestamp.
    """

    def __init__(self, state_file: Optional[pathlib.Path] = None) -> None:
        """
        Initialise the QuotaState.

        Args:
            state_file: Path to the JSON state file. If ``None`` the default
                ``STATE_FILE_PATH`` is used.
        """
        self.state_file = state_file or STATE_FILE_PATH
        self._data: Dict[str, Any] = self.load()

    def load(self) -> Dict[str, Any]:
        """
        Load the state from ``self.state_file``.

        Returns:
            A dictionary with keys ``last_notified``, ``reset_time``,
            ``last_pct`` and ``updated_at``. Missing or malformed files result
            in default values.
        """
        if not self.state_file.is_file():
            logging.debug("State file %s does not exist; using defaults.", self.state_file)
            return {
                'last_notified': 100,
                'reset_time': '',
                'last_pct': 100.0,
                'updated_at': '',
            }
        try:
            with self.state_file.open('r', encoding='utf-8') as f:
                data = json.load(f)
                logging.debug("Loaded state: %s", data)
                return data
        except Exception as exc:
            logging.warning("Failed to read state file %s: %s. Using defaults.", self.state_file, exc)
            return {
                'last_notified': 100,
                'reset_time': '',
                'last_pct': 100.0,
                'updated_at': '',
            }

    def save(
        self,
        last_notified: int,
        reset_time: str,
        last_pct: float,
        sync_memory: bool = False,
    ) -> None:
        """
        Persist the current state atomically and update the external agent.

        Args:
            last_notified: The most recent milestone that was notified.
            reset_time: The quota reset timestamp string.
            last_pct: The latest observed quota percentage.
            sync_memory: Whether to sync the milestone to central agent-memory.
        """
        self._data.update({
            'last_notified': last_notified,
            'reset_time': reset_time,
            'last_pct': last_pct,
            'updated_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        })
        tmp_path = self.state_file.with_suffix('.tmp')
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            with tmp_path.open('w', encoding='utf-8') as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            tmp_path.replace(self.state_file)
            logging.info("Quota state saved to %s", self.state_file)
        except Exception as exc:
            logging.error("Failed to write state file %s: %s", self.state_file, exc)

        if sync_memory:
            cmd = [
                'agent-memory',
                'set',
                'antigravity_quota',
                f'{last_notified}%',
                '-n',
                'project_status',
            ]
            _run_subprocess(cmd)

    def check_milestone(self, current_pct: float, reset_time: str) -> Optional[int]:
        """
        Determine whether a new milestone has been crossed.

        If the reset time has changed since the last observation, the milestone
        counter is reset to 100%.

        Args:
            current_pct: Current quota remaining percentage.
            reset_time: Current reset timestamp.

        Returns:
            The crossed milestone percentage (rounded up to the nearest 5%) if
            a milestone was crossed, otherwise ``None``.
        """
        last_reset = self._data.get('reset_time', '')
        last_notified = int(self._data.get('last_notified', 100))

        # Reset milestone tracking if the reset time changed.
        if last_reset and reset_time and last_reset != reset_time:
            logging.info("Reset time changed from %s to %s; resetting milestone.", last_reset, reset_time)
            last_notified = 100

        # Determine if we crossed a 5% boundary.
        if current_pct <= last_notified - 5:
            crossed = int(math.ceil(current_pct / 5.0) * 5)
            crossed = max(crossed, 0)  # Guard against negative values.
            logging.info(
                "Milestone crossed: %d%% (previous notified %d%%, current %.2f%%)",
                crossed,
                last_notified,
                current_pct,
            )
            self.save(crossed, reset_time, current_pct, sync_memory=True)
            return crossed

        # No milestone crossed; still update the latest percentage without spamming central memory.
        self.save(last_notified, reset_time, current_pct, sync_memory=False)
        return None


# --------------------------------------------------------------------------- #
# NotificationClient
# --------------------------------------------------------------------------- #


class NotificationClient:
    """
    Client for sending notifications via ntfy.sh.
    """

    def __init__(self, endpoint: str = NTFY_URL, topic: str = NTFY_TOPIC, timeout: float = 8.0) -> None:
        """
        Initialise the client.

        Args:
            endpoint: Base URL of the ntfy service.
            topic: Topic name to publish to.
            timeout: HTTP request timeout in seconds.
        """
        self.endpoint = endpoint.rstrip('/')
        self.topic = topic
        self.timeout = timeout

    def send_ntfy(self, message: str, title: str, tags: List[str], priority: int = 3) -> bool:
        """
        Send a notification to ntfy.

        Args:
            message: Body of the notification.
            title: Title of the notification.
            tags: List of emoji tags.
            priority: Priority level (1‑5).

        Returns:
            ``True`` if the request succeeded (HTTP 200), ``False`` otherwise.
        """
        if not self.topic:
            logging.info("ntfy disabled (NTFY_TOPIC unset); skipping notification: %s", title)
            return False
        url = self.endpoint
        payload = {
            "topic": self.topic,
            "title": title,
            "message": message,
            "tags": tags,
            "priority": priority,
        }
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(url, data=data, method='POST')
        req.add_header('Content-Type', 'application/json; charset=utf-8')
        req.add_header('User-Agent', 'ProjectCatalyst-AgentNotifier/1.0')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status == 200:
                    logging.debug("Notification sent successfully to %s", url)
                    return True
                else:
                    logging.warning("Unexpected status %s from ntfy", resp.status)
        except urllib.error.URLError as exc:
            logging.error("Failed to send notification: %s", exc)
        return False

    def notify_milestone(self, milestone: int) -> bool:
        """
        Notify about a quota milestone.

        Args:
            milestone: Milestone percentage (integer).

        Returns:
            ``True`` if the notification was sent successfully.
        """
        title = '📊 Antigravity Quota Milestone'
        message = f'โควตา Gemini คงเหลือ: {milestone}%'
        tags = ['chart_with_upwards_trend'] if milestone >= 20 else ['warning']
        priority = 3 if milestone >= 20 else 4
        return self.send_ntfy(message=message, title=title, tags=tags, priority=priority)


# --------------------------------------------------------------------------- #
# ConnectRpcClient
# --------------------------------------------------------------------------- #


class ConnectRpcClient:
    """
    Minimal HTTP Connect‑RPC client for the Antigravity language server.
    """

    def __init__(self, timeout: float = 3.0) -> None:
        """
        Initialise the client.

        Args:
            timeout: HTTP request timeout in seconds.
        """
        self.timeout = timeout
        self.port: Optional[int] = None
        self.csrf_token: Optional[str] = None

    # ------------------------------------------------------------------- #
    # Discovery helpers
    # ------------------------------------------------------------------- #

    def find_language_server_info(self) -> Optional[Tuple[str, str]]:
        """
        Locate the language server process and extract its PID and CSRF token.

        Returns:
            Tuple of (pid, csrf_token) if found, otherwise ``None``.
        """
        try:
            ps_output = subprocess.check_output(['ps', 'aux'], text=True)
        except Exception as exc:
            logging.error("Failed to run ps: %s", exc)
            return None

        for line in ps_output.splitlines():
            if 'language_server' in line and '--csrf_token' in line:
                match = re.search(r'--csrf_token[=\s]+([^\s]+)', line)
                if not match:
                    continue
                token = match.group(1)
                parts = line.split()
                pid = parts[1] if len(parts) > 1 else ''
                if pid and token:
                    logging.debug("Found language server PID=%s token=%s", pid, token)
                    return pid, token
        logging.debug("Language server process not found.")
        return None

    def find_candidate_ports(self, pid: Optional[str] = None) -> List[int]:
        """
        Identify candidate listening ports for the language server.

        Args:
            pid: Optional PID to narrow the search.

        Returns:
            List of integer ports.
        """
        try:
            ss_output = subprocess.check_output(['ss', '-tlpn'], text=True)
        except Exception as exc:
            logging.error("Failed to run ss: %s", exc)
            return []

        ports: List[int] = []
        for line in ss_output.splitlines():
            if '127.0.0.1:' not in line:
                continue
            if not (('language_server' in line) or (pid and pid in line)):
                continue
            match = re.search(r'127\.0\.0\.1:(\d+)', line)
            if match:
                port = int(match.group(1))
                if port not in ports:
                    ports.append(port)
        logging.debug("Candidate ports discovered: %s", ports)
        return ports

    def probe_port(self, port: int, csrf_token: str) -> Optional[Dict[str, Any]]:
        """
        Probe a specific port for the quota RPC endpoint.

        Args:
            port: Port number to probe.
            csrf_token: CSRF token for authentication.

        Returns:
            Parsed JSON response on success, otherwise ``None``.
        """
        url = f'http://127.0.0.1:{port}{RPC_PATH}'
        headers = {
            'X-Codeium-Csrf-Token': csrf_token,
            'Content-Type': 'application/json',
        }
        req = urllib.request.Request(url, data=b'{}', headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status == 200:
                    body = resp.read().decode('utf-8')
                    data = json.loads(body)
                    logging.debug("Successful RPC response from port %d", port)
                    return data
                else:
                    logging.debug("Non‑200 status %s from port %d", resp.status, port)
        except urllib.error.URLError as exc:
            logging.debug("Port %d probe failed: %s", port, exc)
        return None

    # ------------------------------------------------------------------- #
    # Public API
    # ------------------------------------------------------------------- #

    def discover(self) -> Optional[Tuple[int, str]]:
        """
        Discover the language server's RPC port and CSRF token.

        Returns:
            Tuple of (port, csrf_token) if discovery succeeds, otherwise ``None``.
        """
        info = self.find_language_server_info()
        if not info:
            logging.warning("Could not locate language server process.")
            return None
        pid, token = info
        ports = self.find_candidate_ports(pid)
        for port in ports:
            if self.probe_port(port, token):
                self.port = port
                self.csrf_token = token
                logging.info("Discovered language server on port %d", port)
                return port, token
        logging.warning("Failed to probe any candidate ports.")
        return None

    def fetch_quota_summary(self) -> Optional[Dict[str, Any]]:
        """
        Retrieve the quota summary via RPC.

        Returns:
            Parsed JSON dictionary if successful, otherwise ``None``.
        """
        if self.port is None or self.csrf_token is None:
            logging.debug("No cached RPC info; attempting discovery.")
            if not self.discover():
                return None

        data = self.probe_port(self.port, self.csrf_token)  # type: ignore[arg-type]
        if data:
            return data

        # If probing failed, attempt rediscovery once.
        logging.debug("Initial probe failed; re‑discovering.")
        if self.discover():
            return self.probe_port(self.port, self.csrf_token)  # type: ignore[arg-type]
        return None

    @staticmethod
    def extract_gemini_quota(data: Dict[str, Any]) -> Optional[Tuple[float, str]]:
        """
        Extract Gemini quota information from the RPC response.

        Args:
            data: Full RPC response JSON.

        Returns:
            Tuple of (current_pct, reset_time) if found, otherwise ``None``.
        """
        groups = data.get('response', {}).get('groups', [])
        for group in groups:
            if group.get('displayName') != 'Gemini Models':
                continue
            buckets = group.get('buckets', [])
            for bucket in buckets:
                if bucket.get('bucketId') == 'gemini-weekly':
                    remaining = bucket.get('remainingFraction')
                    reset_time = bucket.get('resetTime', '')
                    if isinstance(remaining, (int, float)):
                        current_pct = float(remaining) * 100.0
                        logging.debug(
                            "Extracted Gemini quota: %.2f%%, reset_time=%s",
                            current_pct,
                            reset_time,
                        )
                        return current_pct, reset_time
        logging.debug("Gemini quota not found in RPC response.")
        return None


# --------------------------------------------------------------------------- #
# QuotaSentinelDaemon
# --------------------------------------------------------------------------- #


class QuotaSentinelDaemon:
    """
    Daemon that periodically checks quota usage and sends notifications.
    """

    def __init__(
        self,
        rpc_client: Optional[ConnectRpcClient] = None,
        state: Optional[QuotaState] = None,
        notifier: Optional[NotificationClient] = None,
        interval: float = 60.0,
    ) -> None:
        """
        Initialise the daemon.

        Args:
            rpc_client: Optional pre‑configured RPC client.
            state: Optional pre‑configured state manager.
            notifier: Optional pre‑configured notification client.
            interval: Polling interval in seconds.
        """
        self.rpc_client = rpc_client or ConnectRpcClient()
        self.state = state or QuotaState()
        self.notifier = notifier or NotificationClient()
        self.interval = interval

    def poll_once(self) -> Optional[Tuple[float, Optional[int]]]:
        """
        Perform a single poll of the quota service.

        Returns:
            Tuple of (current_pct, crossed_milestone) where ``crossed_milestone``
            may be ``None`` if no milestone was crossed.
        """
        try:
            raw = self.rpc_client.fetch_quota_summary()
            if not raw:
                logging.error("Failed to retrieve quota summary.")
                return None

            extracted = self.rpc_client.extract_gemini_quota(raw)
            if not extracted:
                logging.error("Gemini quota extraction failed.")
                return None

            current_pct, reset_time = extracted
            milestone = self.state.check_milestone(current_pct, reset_time)
            if milestone is not None:
                self.notifier.notify_milestone(milestone)
            return current_pct, milestone
        except Exception as exc:
            logging.exception("Unexpected error during poll: %s", exc)
            return None

    def run(self) -> None:
        """
        Run the daemon indefinitely, sleeping ``self.interval`` between polls.
        """
        logging.info("Starting Antigravity Quota Sentinel daemon (interval=%s seconds).", self.interval)
        while True:
            self.poll_once()
            time.sleep(self.interval)


# --------------------------------------------------------------------------- #
# CLI utilities
# --------------------------------------------------------------------------- #


def parse_args() -> argparse.Namespace:
    """
    Parse command‑line arguments.

    Returns:
        Parsed ``argparse.Namespace``.
    """
    parser = argparse.ArgumentParser(description='Antigravity Quota Sentinel')
    parser.add_argument('--test', action='store_true', help='Query live quota once and exit.')
    parser.add_argument('--test-notify', action='store_true', help='Send a sample notification and exit.')
    parser.add_argument('-v', '--verbose', action='store_true', help='Enable verbose logging.')
    return parser.parse_args()


def run_test(sentinel: QuotaSentinelDaemon) -> int:
    """
    Execute a single live quota query and print the result.

    Args:
        sentinel: Configured ``QuotaSentinelDaemon`` instance.

    Returns:
        Exit code (0 on success, 1 on failure).
    """
    raw = sentinel.rpc_client.fetch_quota_summary()
    if not raw:
        print("Failed to retrieve quota summary.", file=sys.stderr)
        return 1
    extracted = sentinel.rpc_client.extract_gemini_quota(raw)
    if not extracted:
        print("Gemini quota extraction failed.", file=sys.stderr)
        return 1
    current_pct, reset_time = extracted
    print(f"Current Gemini quota: {current_pct:.2f}%")
    print(f"Weekly reset time: {reset_time}")
    return 0


def run_test_notify(notifier: NotificationClient) -> int:
    """
    Send a test notification with a 45% milestone.

    Args:
        notifier: Configured ``NotificationClient`` instance.

    Returns:
        Exit code (0 on success, 1 on failure).
    """
    success = notifier.notify_milestone(45)
    if success:
        print("Test notification sent successfully.")
        return 0
    else:
        print("Failed to send test notification.", file=sys.stderr)
        return 1


def main() -> None:
    """
    Entry point for the script.
    """
    args = parse_args()
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s %(levelname)s %(name)s %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    rpc_client = ConnectRpcClient()
    state = QuotaState()
    notifier = NotificationClient()

    daemon = QuotaSentinelDaemon(rpc_client=rpc_client, state=state, notifier=notifier)

    if args.test:
        sys.exit(run_test(daemon))
    if args.test_notify:
        sys.exit(run_test_notify(notifier))

    # Default: run daemon
    daemon.run()


if __name__ == '__main__':
    main()
