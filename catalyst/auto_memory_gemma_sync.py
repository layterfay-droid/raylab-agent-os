#!/usr/bin/env python3
"""
auto_memory_gemma_sync.py - Incremental Gemini 3.5 Flash-Lite Auto-Memory Synchronizer.
Part of Project Catalyst (RayLab Agent Suite).

Scans recently modified Antigravity brain sessions incrementally, extracts
high-value user requests, planner responses, and walkthrough artifacts,
distills strictly curated key-value parameters and episodic memories using Gemini 3.5 Flash-Lite,
and synchronizes them into the AgentMemory SQLite Tri-Store.
"""

import argparse
from collections import deque
import glob
import json
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

# Import AgentMemory
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)
try:
    from agent_memory import AgentMemory, DEFAULT_DB_PATH, DEFAULT_AUTO_DB_PATH
except ImportError:
    AgentMemory = None
    DEFAULT_DB_PATH = os.path.expanduser("~/.gemini/scripts/catalyst/data/memory.db")
    DEFAULT_AUTO_DB_PATH = os.path.expanduser("~/.gemini/scripts/catalyst/data/memory_auto.db")


def resolve_node_id() -> str:
    """Resolve canonical cluster node ID from cluster_config."""
    try:
        from catalyst.cluster_config import resolve_local_node_id as _cfg_resolve
        return _cfg_resolve()
    except ImportError:
        try:
            from cluster_config import resolve_local_node_id as _cfg_resolve
            return _cfg_resolve()
        except ImportError:
            raw = socket.gethostname().lower().strip()
            cleaned = re.sub(r"[^a-z0-9_-]", "_", raw)
            return cleaned or "unknown_node"


def get_node_mtime_file(node_id: Optional[str] = None) -> str:
    """Return path to node-specific last_synced_mtime file."""
    nid = node_id or resolve_node_id()
    return os.path.expanduser(f"~/.gemini/scripts/catalyst/data/.last_synced_mtime_{nid}")


def get_node_session_state_file(node_id: Optional[str] = None) -> str:
    """Return path to node-specific per-session sync state JSON file."""
    nid = node_id or resolve_node_id()
    return os.path.expanduser(f"~/.gemini/scripts/catalyst/data/.session_sync_state_{nid}.json")


DEFAULT_BRAIN_DIR = os.path.expanduser("~/.gemini/antigravity/brain")
DEFAULT_CLI_BRAIN_DIR = os.path.expanduser("~/.gemini/antigravity-cli/brain")
DEFAULT_IDE_BRAIN_DIR = os.path.expanduser("~/.gemini/antigravity-ide/brain")
DEFAULT_MTIME_FILE = get_node_mtime_file()
DEFAULT_ENV_FILE = os.path.expanduser(
    os.environ.get("CATALYST_SECRETS_FILE", "~/.config/raylab-agent-os/secrets.env")
)
DEFAULT_COOLDOWN_MINUTES = 45.0
ALERT_COOLDOWN_SECONDS = 6 * 3600.0

PRIMARY_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS: List[Tuple[str, Optional[str]]] = [
    ("gemini-3.5-flash-lite", "flex"),
    ("gemini-3.1-flash-lite", "flex"),
    ("gemma-4-31b-it", None),
]


@dataclass
class SyncConfig:
    """Configuration options for auto-memory sync execution."""
    brain_dir: str = DEFAULT_BRAIN_DIR
    mtime_file: Optional[str] = None
    state_file: Optional[str] = None
    env_file: str = DEFAULT_ENV_FILE
    db_path: Optional[str] = None
    full_scan: bool = False
    since_hours: Optional[float] = None
    session_id: Optional[str] = None
    node_id: Optional[str] = None
    cooldown_minutes: float = DEFAULT_COOLDOWN_MINUTES
    force: bool = False
    dry_run: bool = False
    verbose: bool = False
    seed_offsets: bool = False
    exclude_sessions: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.node_id is None:
            self.node_id = resolve_node_id()
        if self.mtime_file is None:
            self.mtime_file = get_node_mtime_file(self.node_id)
        if self.state_file is None:
            self.state_file = get_node_session_state_file(self.node_id)


@dataclass
class SyncStats:
    """Statistics and metrics for memory sync run."""
    sessions_inspected: int = 0
    sessions_processed: int = 0
    sessions_cooling_down: int = 0
    sessions_queued_retry: int = 0
    keys_stored: int = 0
    episodes_recorded: int = 0
    milestones_recorded: int = 0
    api_calls: int = 0
    api_failures: int = 0
    elapsed_seconds: float = 0.0
    errors: List[str] = field(default_factory=list)


def load_api_key(env_path: str = DEFAULT_ENV_FILE) -> Optional[str]:
    """Load Gemini API Key from environment variable or config file."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if api_key and api_key.strip():
        return api_key.strip()

    expanded = os.path.expanduser(env_path)
    if not os.path.exists(expanded):
        return None

    try:
        with open(expanded, "r", encoding="utf-8") as f:
            text = f.read()
        match = re.search(r"^GEMINI_API_KEY=(.+)$", text, re.MULTILINE)
        if match:
            return match.group(1).strip().strip('"\'')
    except Exception as e:
        sys.stderr.write(f"[!] Error reading env file {env_path}: {e}\n")
    return None


def get_last_sync_time(mtime_file: Optional[str] = None, default_hours: float = 24.0) -> float:
    """Retrieve last sync timestamp or fallback to default hours in the past."""
    target_file = mtime_file or get_node_mtime_file()
    if os.path.exists(target_file):
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    return float(content)
        except Exception as e:
            sys.stderr.write(f"[!] Warning reading mtime file {target_file}: {e}\n")

    return time.time() - (default_hours * 3600.0)


def save_last_sync_time(mtime_file: Optional[str] = None, sync_time: Optional[float] = None) -> None:
    """Save the latest sync timestamp to disk."""
    if sync_time is None and isinstance(mtime_file, (int, float)):
        sync_time = float(mtime_file)
        mtime_file = None

    target_file = mtime_file or get_node_mtime_file()
    actual_sync_time = sync_time if sync_time is not None else time.time()

    os.makedirs(os.path.dirname(os.path.abspath(target_file)), exist_ok=True)
    try:
        with open(target_file, "w", encoding="utf-8") as f:
            f.write(f"{actual_sync_time:.6f}\n")
    except Exception as e:
        sys.stderr.write(f"[!] Warning writing mtime file {target_file}: {e}\n")


update_last_sync_time = save_last_sync_time


def load_session_state(state_file: Optional[str] = None) -> Dict[str, Any]:
    """Load per-session sync state JSON (tracks synced_mtime and pending_cloud_sync queue)."""
    target = state_file or get_node_session_state_file()
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("sessions", {})
                    return data
        except Exception:
            pass
    return {"sessions": {}, "_last_alert_ts": 0.0}


def save_session_state(state_file: Optional[str], state: Dict[str, Any]) -> None:
    """Save per-session sync state JSON to disk."""
    target = state_file or get_node_session_state_file()
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    try:
        with open(target, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
    except Exception as e:
        sys.stderr.write(f"[!] Warning writing session state file {target}: {e}\n")


def _notify_api_failure_if_needed(state_file: Optional[str], state: Dict[str, Any], pending_count: int) -> None:
    """Send rate-limited notification (max once per 6h) when Cloud Gemini API is unreachable."""
    now = time.time()
    last_alert = float(state.get("_last_alert_ts", 0.0))
    if (now - last_alert) < ALERT_COOLDOWN_SECONDS:
        return
    state["_last_alert_ts"] = now
    save_session_state(state_file, state)
    try:
        from agent_notify import AgentNotifier
        notifier = AgentNotifier(timeout=4.0)
        title = "⚠️ แจ้งเตือนระบบสรุปความจำออโต้ (Cloud API ขัดข้อง)"
        msg = (
            f"ติดต่อ Cloud Gemini API ไม่ได้ชั่วคราว | ใช้ Local Ollama ขัดตาทัพแล้ว "
            f"และเก็บ {pending_count} แชตเข้าคิว pending_cloud_sync รอสรุปซ่อมอัตโนมัติเมื่อพร้อม"
        )
        try:
            notifier._send_desktop(message=msg, title=title)
        except Exception:
            pass
        notifier.send(message=msg, title=title, priority="default", tags=["warning", "brain"])
    except Exception:
        pass


def get_session_mtime(session_dir: str) -> float:
    """Get the maximum modification time across key files in a session directory."""
    latest_mtime = os.path.getmtime(session_dir)
    check_paths = [
        os.path.join(session_dir, "walkthrough.md"),
        os.path.join(session_dir, "implementation_plan.md"),
        os.path.join(session_dir, ".system_generated", "logs", "transcript.jsonl"),
        os.path.join(session_dir, ".system_generated", "logs", "transcript_full.jsonl")
    ]
    for p in check_paths:
        if os.path.exists(p):
            try:
                latest_mtime = max(latest_mtime, os.path.getmtime(p))
            except OSError:
                pass
    return latest_mtime


def find_candidate_sessions(
    brain_dir: str,
    since_mtime: float,
    target_session: Optional[str] = None,
    session_state: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, float]]:
    """Find session directories modified since since_mtime or queued as pending_cloud_sync."""
    search_dirs = [brain_dir]
    if os.path.abspath(brain_dir) == os.path.abspath(DEFAULT_BRAIN_DIR):
        for extra_dir in (DEFAULT_CLI_BRAIN_DIR, DEFAULT_IDE_BRAIN_DIR):
            if os.path.isdir(extra_dir) and os.path.abspath(extra_dir) not in [
                os.path.abspath(d) for d in search_dirs
            ]:
                search_dirs.append(extra_dir)

    if target_session:
        for d in search_dirs:
            target_path = os.path.join(d, target_session)
            if os.path.isdir(target_path):
                return [(target_path, get_session_mtime(target_path))]
        return []

    sessions_map = (session_state or {}).get("sessions", {})
    results: List[Tuple[str, float]] = []
    seen_ids = set()
    for d in search_dirs:
        pattern = os.path.join(d, "*")
        for s_path in glob.glob(pattern):
            if not os.path.isdir(s_path):
                continue
            try:
                s_id = os.path.basename(s_path)
                if s_id in seen_ids:
                    continue
                seen_ids.add(s_id)
                # Skip autonomous subagent sessions unless explicitly targeted
                if not target_session and is_subagent_session(s_path):
                    continue
                mtime = get_session_mtime(s_path)
                s_meta = sessions_map.get(s_id)
                if s_meta:
                    if s_meta.get("status") == "pending_cloud_sync":
                        results.append((s_path, mtime))
                    elif mtime > float(s_meta.get("synced_mtime", 0.0)) + 1.0:
                        results.append((s_path, mtime))
                elif mtime >= since_mtime:
                    results.append((s_path, mtime))
            except OSError:
                continue

    results.sort(key=lambda x: x[1])
    return results


def is_subagent_session(session_dir: str) -> bool:
    """Detect if a session directory belongs to an autonomous subagent to prevent duplicate ingestion."""
    for fname in ("transcript.jsonl", "transcript_full.jsonl"):
        t_path = os.path.join(session_dir, ".system_generated", "logs", fname)
        if os.path.exists(t_path):
            try:
                with open(t_path, "r", encoding="utf-8", errors="ignore") as f:
                    for i, line in enumerate(f):
                        if i >= 10:
                            break
                        line_str = line.strip()
                        if not line_str:
                            continue
                        try:
                            entry = json.loads(line_str)
                            if entry.get("type") == "USER_INPUT":
                                return False
                            if i == 0 and entry.get("type") == "SYSTEM_MESSAGE" and "[Message]" in entry.get("content", ""):
                                return True
                        except Exception:
                            continue
            except Exception:
                pass
            break
    return False


def clean_user_input(text: str) -> str:
    """Extract actual user request and discard UI envelope/metadata tags."""
    if not text:
        return ""
    idx_start = text.find("<USER_REQUEST>")
    idx_end = text.find("</USER_REQUEST>")
    if idx_start != -1 and idx_end != -1 and idx_end > idx_start:
        return text[idx_start + len("<USER_REQUEST>"):idx_end].strip()

    cleaned = re.sub(
        r'<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|CONTEXT_SUMMARY)>[\s\S]*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|CONTEXT_SUMMARY)>',
        '',
        text
    )
    cleaned = re.sub(r'</?(?:USER_REQUEST|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|CONTEXT_SUMMARY)>', '', cleaned)
    return cleaned.strip()


def parse_system_message(content: str) -> Optional[str]:
    """Extract Subagent Handover Reports while strictly dropping Task Outputs & Terminal dumps."""
    if not content or "[Message]" not in content:
        return None

    m_sender = re.search(r'sender=([^\s]+)', content)
    if not m_sender:
        return None
    sender = m_sender.group(1)

    # Discard background tasks
    if "/task-" in sender:
        return None

    idx = content.find("content=")
    if idx == -1:
        return None
    payload = content[idx + len("content="):]

    if payload.endswith("</SYSTEM_MESSAGE>"):
        payload = payload[:-len("</SYSTEM_MESSAGE>")].rstrip()
    elif "</SYSTEM_MESSAGE>" in payload:
        payload = payload.split("</SYSTEM_MESSAGE>")[0].rstrip()

    return payload.strip() if payload.strip() else None


def truncate_large_code_blocks(text: str, max_lines: int = 30, max_chars: int = 1500) -> str:
    """Truncate overly large code blocks while preserving key head and tail lines."""
    if "```" not in text:
        return text

    parts = text.split("```")
    for i in range(1, len(parts), 2):
        block = parts[i]
        lines = block.splitlines()
        if len(lines) > max_lines or len(block) > max_chars:
            header = lines[0] if lines else ""
            head_lines = lines[1:11]
            tail_lines = lines[-5:]
            truncated_count = len(lines) - (1 + len(head_lines) + len(tail_lines))
            if truncated_count > 0:
                parts[i] = "\n".join([header] + head_lines + [f"# ... [truncated {truncated_count} lines of code/logs] ..."] + tail_lines)
    return "```".join(parts)


TRACKED_ARTIFACTS = ("walkthrough.md", "implementation_plan.md", "research_notes.md", "analysis_results.md")


def get_artifact_mtimes(session_dir: str) -> Dict[str, float]:
    """Return current modification times for tracked markdown artifacts in a session dir."""
    mtimes: Dict[str, float] = {}
    for art_name in TRACKED_ARTIFACTS:
        art_path = os.path.join(session_dir, art_name)
        if os.path.exists(art_path):
            try:
                mtimes[art_name] = os.path.getmtime(art_path)
            except OSError:
                pass
    return mtimes


def resolve_transcript_path(session_dir: str) -> str:
    """Prefer transcript_full.jsonl when present and non-empty, otherwise fall back to transcript.jsonl."""
    full_path = os.path.join(session_dir, ".system_generated", "logs", "transcript_full.jsonl")
    std_path = os.path.join(session_dir, ".system_generated", "logs", "transcript.jsonl")
    if os.path.exists(full_path) and os.path.getsize(full_path) > 0:
        return full_path
    return std_path


def _count_file_lines(path: str) -> int:
    """Count total lines in a text file without JSON parsing overhead."""
    if not path or not os.path.exists(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _resolve_search_dirs(brain_dir: str) -> List[str]:
    """Return brain directories to search, including CLI/IDE dirs when using DEFAULT_BRAIN_DIR."""
    search_dirs = [brain_dir]
    if os.path.abspath(brain_dir) == os.path.abspath(DEFAULT_BRAIN_DIR):
        for extra_dir in (DEFAULT_CLI_BRAIN_DIR, DEFAULT_IDE_BRAIN_DIR):
            if os.path.isdir(extra_dir) and os.path.abspath(extra_dir) not in [
                os.path.abspath(d) for d in search_dirs
            ]:
                search_dirs.append(extra_dir)
    return search_dirs


def extract_artifact_content(
    session_dir: str,
    prev_artifact_mtimes: Optional[Dict[str, float]] = None,
) -> str:
    """Extract and aggregate content from markdown artifacts, optionally filtering by mtime delta."""
    pieces: List[str] = []
    for art_name in TRACKED_ARTIFACTS:
        art_path = os.path.join(session_dir, art_name)
        if not os.path.exists(art_path):
            continue
        try:
            if prev_artifact_mtimes is not None:
                art_mtime = os.path.getmtime(art_path)
                prev_mtime = float(prev_artifact_mtimes.get(art_name, 0.0) or 0.0)
                if art_mtime <= prev_mtime + 1.0:
                    continue
            with open(art_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read().strip()
            if content:
                cleaned_art = truncate_large_code_blocks(content)
                pieces.append(f"=== Artifact: {art_name} ===\n{cleaned_art}")
        except Exception:
            pass
    return "\n\n".join(pieces)


def _process_transcript_entry(
    entry: Dict[str, Any],
    turns_or_users: Any,
    planners: Optional[List[str]] = None,
) -> None:
    """Extract content from a single transcript entry into clean chronological turns."""
    entry_type = entry.get("type")
    content = entry.get("content", "")
    has_text = isinstance(content, str) and bool(content.strip())

    # Mode 1: Legacy compatibility if planners list is explicitly provided
    if planners is not None and isinstance(turns_or_users, list):
        if entry_type == "USER_INPUT" and has_text:
            cleaned = clean_user_input(content)
            if cleaned:
                turns_or_users.append(cleaned)
            return
        if entry_type == "PLANNER_RESPONSE":
            if has_text:
                planners.append(truncate_large_code_blocks(content.strip()))
            return
        if entry_type == "SYSTEM_MESSAGE" and has_text:
            subagent_report = parse_system_message(content)
            if subagent_report:
                planners.append(f"[Subagent Report]:\n{truncate_large_code_blocks(subagent_report)}")
            return
        return

    # Mode 2: Modern unified chronological stream
    turns = turns_or_users
    if not isinstance(turns, list):
        return

    # Drop checkpoints, task output, generic logs
    if entry_type in ("CHECKPOINT", "GENERIC", "ERROR_MESSAGE"):
        return

    if entry_type == "USER_INPUT" and has_text:
        cleaned_user = clean_user_input(content)
        if cleaned_user:
            turns.append(f"[User]:\n{truncate_large_code_blocks(cleaned_user)}")
        return

    if entry_type == "PLANNER_RESPONSE":
        if has_text:
            cleaned_agent = truncate_large_code_blocks(content.strip())
            if cleaned_agent:
                turns.append(f"[Agent]:\n{cleaned_agent}")
        # Note: 'thinking' is intentionally dropped to eliminate internal monologue bloat
        return

    if entry_type == "SYSTEM_MESSAGE" and has_text:
        subagent_report = parse_system_message(content)
        if subagent_report:
            turns.append(f"[Subagent Report]:\n{truncate_large_code_blocks(subagent_report)}")
        return


def _read_transcript_incremental(
    transcript_path: str,
    start_line: int = 0,
    overlap_turns: int = 3,
) -> Dict[str, Any]:
    """Read transcript incrementally with overlap context turns and shrink/reset fallback."""
    actual_path = transcript_path
    if transcript_path.endswith("transcript.jsonl"):
        full_candidate = transcript_path[:-len("transcript.jsonl")] + "transcript_full.jsonl"
        if os.path.exists(full_candidate) and os.path.getsize(full_candidate) > 0:
            actual_path = full_candidate

    transcript_file = os.path.basename(actual_path) if actual_path and os.path.exists(actual_path) else ""
    result: Dict[str, Any] = {
        "actual_path": actual_path,
        "transcript_file": transcript_file,
        "total_lines": 0,
        "effective_start_line": 0,
        "context_turns": [],
        "new_turns": [],
        "was_reset": False,
    }
    if not actual_path or not os.path.exists(actual_path):
        return result

    req_start = max(0, int(start_line or 0))
    req_overlap = max(0, int(overlap_turns or 0))

    prior_window: deque = deque(maxlen=req_overlap if req_overlap > 0 else None)
    new_turns: List[str] = []
    total_lines = 0

    try:
        with open(actual_path, "r", encoding="utf-8", errors="ignore") as f:
            for idx, line in enumerate(f):
                total_lines = idx + 1
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    entry = json.loads(line_str)
                except Exception:
                    continue
                if req_start > 0 and idx < req_start:
                    if req_overlap > 0:
                        tmp: List[str] = []
                        _process_transcript_entry(entry, tmp)
                        for turn in tmp:
                            prior_window.append(turn)
                else:
                    _process_transcript_entry(entry, new_turns)
    except Exception:
        pass

    if req_start > 0 and total_lines < req_start:
        # File shrunk / rewritten -> safely fall back to full read from line 0
        fallback = _read_transcript_incremental(actual_path, start_line=0, overlap_turns=0)
        fallback["was_reset"] = True
        return fallback

    result["total_lines"] = total_lines
    result["effective_start_line"] = req_start
    result["context_turns"] = list(prior_window) if req_start > 0 and req_overlap > 0 else []
    result["new_turns"] = new_turns
    return result


def _read_transcript_lines(
    transcript_path: str,
    start_line: int = 0,
    overlap_turns: int = 3,
) -> List[str]:
    """Read transcript chronologically into cleaned turn strings (supports incremental offset + overlap)."""
    res = _read_transcript_incremental(transcript_path, start_line=start_line, overlap_turns=overlap_turns)
    return res["context_turns"] + res["new_turns"]


def _format_incremental_sections(context_turns: List[str], new_turns: List[str]) -> str:
    """Format incremental transcript turns with explicit context vs new-content labels."""
    if not new_turns:
        return ""
    sections: List[str] = []
    if context_turns:
        sections.append(
            "[RECENT CONTEXT ONLY — ALREADY SUMMARIZED, DO NOT RE-EXTRACT]\n\n"
            + "\n\n".join(context_turns)
        )
    sections.append(
        "[NEW CONVERSATION SINCE LAST SYNC]\n\n"
        + "\n\n".join(new_turns)
    )
    return "\n\n".join(sections)


def extract_transcript_messages(
    transcript_path: str,
    max_chars: Optional[int] = None,
    start_line: int = 0,
    overlap_turns: int = 3,
) -> str:
    """Extract clean conversational turns chronologically from transcript (supports incremental mode)."""
    res = _read_transcript_incremental(transcript_path, start_line=start_line, overlap_turns=overlap_turns)
    if res["effective_start_line"] > 0:
        full_text = _format_incremental_sections(res["context_turns"], res["new_turns"])
    else:
        full_text = "\n\n".join(res["new_turns"])
    if max_chars is not None and len(full_text) > max_chars:
        return full_text[:max_chars]
    return full_text


def extract_session_data(
    session_dir: str,
    max_chars: Optional[int] = None,
    start_line: int = 0,
    overlap_turns: int = 3,
    prev_transcript_file: Optional[str] = None,
    prev_artifact_mtimes: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Extract session metadata, artifacts, and conversation text (supports incremental delta reads)."""
    session_id = os.path.basename(session_dir)
    mtime = get_session_mtime(session_dir)
    date_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")

    artifact_mtimes = get_artifact_mtimes(session_dir)
    artifacts_text = extract_artifact_content(session_dir, prev_artifact_mtimes=prev_artifact_mtimes)

    transcript_path = resolve_transcript_path(session_dir)
    current_transcript_file = os.path.basename(transcript_path) if os.path.exists(transcript_path) else ""
    file_changed = bool(
        prev_transcript_file
        and current_transcript_file
        and prev_transcript_file != current_transcript_file
    )
    req_start_line = 0 if file_changed else max(0, int(start_line or 0))
    tx = _read_transcript_incremental(
        transcript_path,
        start_line=req_start_line,
        overlap_turns=overlap_turns,
    )

    is_incremental = tx["effective_start_line"] > 0
    has_new_turns = bool(tx["new_turns"])
    has_new_artifacts = bool(artifacts_text)

    if is_incremental:
        transcript_text = _format_incremental_sections(tx["context_turns"], tx["new_turns"])
    else:
        transcript_text = "\n\n".join(tx["new_turns"])

    combined = f"Session ID: {session_id}\nLast Modified: {date_str}\n\n"
    if artifacts_text:
        combined += f"{artifacts_text}\n\n"
    if transcript_text:
        combined += f"{transcript_text}\n"

    if max_chars is not None and len(combined) > max_chars:
        combined = combined[:max_chars] + "\n...(truncated)..."

    return {
        "session_id": session_id,
        "session_dir": session_dir,
        "mtime": mtime,
        "date_str": date_str,
        "text": combined.strip(),
        "has_content": bool(artifacts_text or transcript_text),
        "has_new_turns": has_new_turns,
        "has_new_artifacts": has_new_artifacts,
        "is_incremental": is_incremental,
        "was_reset": bool(file_changed or tx["was_reset"]),
        "line_count": tx["total_lines"],
        "start_line": tx["effective_start_line"],
        "transcript_file": tx["transcript_file"],
        "artifact_mtimes": artifact_mtimes,
    }


def build_distillation_prompt(session_data: Dict[str, Any], node_id: Optional[str] = None) -> str:
    """Build the structured knowledge distillation prompt for Gemini 3.5 Flash-Lite."""
    local_node_id = node_id or resolve_node_id()
    incremental_note = ""
    if session_data.get("is_incremental"):
        incremental_note = (
            "\nINCREMENTAL SYNC RULE:\n"
            '- The section labeled "[RECENT CONTEXT ONLY — ALREADY SUMMARIZED, DO NOT RE-EXTRACT]" is context only. '
            "DO NOT extract key_values, episodes, or milestones from it.\n"
            '- Extract knowledge ONLY from "[NEW CONVERSATION SINCE LAST SYNC]" and any updated artifact sections shown below.\n'
        )
    return f"""You are the RayLab Autonomous Memory Distillation Engine.
Analyze the following Antigravity Agent session transcript and artifacts.
Extract ONLY high-signal durable infrastructure constants, episodic summaries, and major milestones.

Session Information:
Session ID: {session_data['session_id']}
Host Node: {local_node_id}
Date: {session_data['date_str']}
{incremental_note}
Content:
\"\"\"
{session_data['text']}
\"\"\"

INSTRUCTIONS:
1. Distill into three structured categories:
   - "key_values": Array of STRICTLY 0 to 3 permanent architectural constants changed or established in this session.
     CRITICAL ANTI-BLOAT RULES FOR KEY_VALUES:
     - MAXIMUM 3 items per session. For routine chats, status reviews, debugging, or minor edits, MUST return "key_values": [].
     - NEVER invent micro-keys for temporary states, individual service names, file paths already in AGENTS.md, or one-off task details (put those in "episodes" instead).
     - ONLY store truly permanent canonical constants (e.g., new cluster IP/port, hardware pin assignment, or permanent system policy).
     - Each object MUST have:
       - "namespace": One of ["hardware", "network", "system", "user_preferences", "project_status"]
       - "key": Concise canonical snake_case identifier. Node-specific specs MUST be prefixed with "{local_node_id}_" (e.g. "{local_node_id}_display_server"), while shared cluster facts remain unprefixed.
       - "value": String, number, boolean, or compact object.
   - "episodes": Array of 0 to 3 notable technical task completions, fixes, or component changes.
     Each object MUST have:
       - "namespace": Category namespace (e.g. "tasks", "troubleshooting", "hardware", "system")
       - "event": Concise 1-sentence summary starting with "[Host: {local_node_id}] "
       - "details": String containing session reference and key technical specifics. Append " | Node: {local_node_id}" (e.g. "Session {session_data['session_id'][:8]} | Node: {local_node_id}").
   - "milestones": Array of 0 to 2 high-watermark session milestones (RayLab Diary Highlights).
     CRITICAL RULES FOR MILESTONES:
     - DO NOT create milestones for routine status checks, trivial chats, minor test runs, or temporary plan files. If nothing of lasting significance occurred, return "milestones": [].
     - ONLY create 1 to 2 concise Thai entries (starting with "[Host: {local_node_id}] 📌 ") when this session achieves a major architectural decision, user policy agreement, new production system capability, major root-cause fix, or hardware milestone.
     - Each object MUST have:
       - "event": "[Host: {local_node_id}] 📌 <Clear, human-readable Thai summary in diary style>"
       - "details": "Session {session_data['session_id'][:8]} | Category: <policy|architecture|achievement|troubleshooting> | Node: {local_node_id}"

2. If no new knowledge or meaningful facts exist in the content, return empty arrays.
3. OUTPUT FORMAT: Respond ONLY with a valid JSON object. Do not include markdown preamble, commentary, or backticks outside the JSON.

Expected JSON schema:
{{
  "key_values": [
    {{"namespace": "hardware", "key": "esp32_s3_sda_pin", "value": "GPIO8"}},
    {{"namespace": "system", "key": "{local_node_id}_display_server", "value": "<actual_value_only_if_explicitly_stated>"}},
    {{"namespace": "system", "key": "audio_station_port", "value": 8000}}
  ],
  "episodes": [
    {{"namespace": "system", "event": "[Host: {local_node_id}] Configured user systemd timer for memory sync", "details": "Session {session_data['session_id'][:8]} | Node: {local_node_id}"}}
  ],
  "milestones": [
    {{"event": "[Host: {local_node_id}] 📌 วางระบบคัดกรองความจำหมุดหมายสำคัญ (Milestones) สำเร็จ", "details": "Session {session_data['session_id'][:8]} | Category: architecture | Node: {local_node_id}"}}
  ]
}}
"""


def clean_json_response(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extract and parse valid JSON from LLM response text."""
    if not raw_text or not raw_text.strip():
        return None

    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    brace_match = re.search(r"\{[\s\S]*\}", cleaned)
    if brace_match:
        try:
            parsed = json.loads(brace_match.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    return None


def _attempt_model_call(
    url: str,
    payload_bytes: bytes,
    model_name: str = PRIMARY_MODEL,
) -> Tuple[Optional[str], Optional[str], bool]:
    """Execute a single HTTP request to Gemini REST API. Returns (text, error, should_retry)."""
    req = urllib.request.Request(
        url,
        data=payload_bytes,
        headers={"Content-Type": "application/json", "User-Agent": "RayLabAutoMemorySync/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = resp.read().decode("utf-8")
            res_json = json.loads(body)
            candidates = res_json.get("candidates", [])
            if not candidates:
                return None, "Empty candidates returned", True
            content = candidates[0].get("content") or {}
            parts = content.get("parts", [])
            non_thought = [p.get("text", "") for p in parts if not p.get("thought")]
            text_res = "".join(non_thought) if non_thought else "".join([p.get("text", "") for p in parts])
            if text_res:
                try:
                    from pro_architect import GeminiBudgetLedger
                    usage = res_json.get("usageMetadata", {})
                    actual_model = res_json.get("modelVersion") or model_name
                    actual_tier = str(usage.get("serviceTier") or "standard").strip().lower() or "standard"
                    GeminiBudgetLedger.record_usage(
                        model=actual_model,
                        prompt_tokens=int(usage.get("promptTokenCount", 0)),
                        cached_tokens=int(usage.get("cachedContentTokenCount", 0)),
                        thoughts_tokens=int(usage.get("thoughtsTokenCount", 0)),
                        output_tokens=int(usage.get("candidatesTokenCount", 0)),
                        source="memory_sync",
                        notify=False,
                        service_tier=actual_tier,
                    )
                except Exception:
                    pass
            return text_res.strip() if text_res else None, None, False
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        is_permanent = e.code in (400, 401, 403, 404)
        return None, f"HTTP {e.code}: {err_body[:200]}", not is_permanent
    except Exception as e:
        return None, f"Exception: {e}", True


def call_gemma_api(prompt: str, api_key: str, models: Optional[List[Any]] = None) -> Tuple[Optional[str], Optional[str]]:
    """Call Google Gemini REST API across candidate models. Returns (text_response, error_msg)."""
    candidate_models = models or FALLBACK_MODELS
    last_error = ""
    retry_backoffs = [5, 15]

    for item in candidate_models:
        if isinstance(item, tuple):
            model_name, tier = item
        else:
            model_name = str(item)
            tier = None if "gemma" in model_name.lower() else "flex"

        payload: Dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
                "maxOutputTokens": 16384,
            },
        }
        if tier is not None:
            payload["serviceTier"] = tier
        payload_bytes = json.dumps(payload).encode("utf-8")

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        for attempt in range(1, 4):
            text_res, err, should_retry = _attempt_model_call(url, payload_bytes, model_name=model_name)
            if text_res:
                return text_res, None
            last_error = err or "Unknown model failure"
            if not should_retry or attempt >= 3:
                break
            time.sleep(retry_backoffs[attempt - 1])

    return None, last_error


def call_local_ollama_api(prompt: str, model: str = "qwen2.5-coder:7b") -> Tuple[Optional[str], Optional[str]]:
    """Fallback to local Ollama daemon on Home Server if Gemini cloud API fails."""
    url = "http://127.0.0.1:11434/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1}
    }
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("response"), None
    except Exception as e:
        return None, f"Ollama local fallback error: {e}"


RE_SENSITIVE_KEY = re.compile(
    r"(password|passwd|secret|api_key|private_key|credentials_sudo|auth_token)",
    re.IGNORECASE
)


def _is_sensitive_kv(key: str, value: Any) -> bool:
    """Reject sensitive credential keys."""
    if RE_SENSITIVE_KEY.search(str(key)):
        return True
    return False


def _sanitize_text(text: Any) -> Any:
    """Redact sudo password pipe patterns from text fields."""
    if isinstance(text, str):
        # Redact echo <pw> | sudo -S patterns
        cleaned = re.sub(r"(echo\s+['\"]?)[^'\"\s|]+(['\"]?\s*\|\s*sudo\s+-S)", r"\1<REDACTED_SUDO>\2", text)
        return cleaned
    return text


def fallback_regex_distill(text: str, session_id: str, node_id: Optional[str] = None) -> Dict[str, Any]:
    """Basic regex fallback if LLM distillation fails or is unavailable."""
    local_node_id = node_id or resolve_node_id()
    kvs: List[Dict[str, Any]] = []
    episodes: List[Dict[str, Any]] = []

    # Map discovered IPs using cluster_config (zero hardcoded private IPs)
    ip_to_key: Dict[str, Tuple[str, str]] = {}
    try:
        from catalyst.cluster_config import get_raw_nodes_map, get_esp32_hid_ip
    except ImportError:
        try:
            from cluster_config import get_raw_nodes_map, get_esp32_hid_ip
        except ImportError:
            get_raw_nodes_map = None
            get_esp32_hid_ip = None
    if get_raw_nodes_map:
        for nid, info in get_raw_nodes_map().items():
            safe_nid = re.sub(r"[^a-z0-9_]", "_", nid.lower())
            if info.get("primary_ip"):
                ip_to_key[info["primary_ip"]] = ("network", f"{safe_nid}_ip")
            if info.get("fallback_ip"):
                ip_to_key[info["fallback_ip"]] = ("network", f"{safe_nid}_ip_mesh")
    if get_esp32_hid_ip:
        esp_ip = get_esp32_hid_ip()
        if esp_ip:
            ip_to_key[esp_ip] = ("network", "esp32_hid_ip")

    ips = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text)
    for ip in set(ips):
        if ip in ip_to_key:
            ns, key = ip_to_key[ip]
            kvs.append({"namespace": ns, "key": key, "value": ip})

    # Record basic episode (Note: noisy wildcard *.service KV scraping intentionally removed to prevent KV bloat)
    title_m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    if title_m:
        episodes.append({
            "namespace": "artifacts",
            "event": f"[Host: {local_node_id}] Completed: {title_m.group(1).strip()[:100]}",
            "details": f"Session {session_id[:8]} | Node: {local_node_id}"
        })

    return {"key_values": kvs, "episodes": episodes}


def _execute_db_write_with_retry(
    action,
    max_retries: int = 3,
    backoff_delays: Tuple[float, ...] = (0.5, 1.0, 2.0)
) -> Any:
    """Execute database write action with retry on sqlite3.OperationalError (database locked)."""
    for attempt in range(max_retries):
        try:
            return action()
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower():
                delay = backoff_delays[attempt] if attempt < len(backoff_delays) else backoff_delays[-1]
                time.sleep(delay)
            else:
                raise
    return action()


SHARED_CLUSTER_PREFIXES = (
    "esp32_",
    "esp_",
    "cluster_",
    "shared_",
    "secrets_",
    "cloud_gpu_",
    "ntfy_",
    "copilot_",
)


MAX_KV_PER_SESSION = 5


def _ingest_key_values(items: List[Any], memory: AgentMemory, dry_run: bool) -> int:
    """Store key-value list into AgentMemory with SQLite write-lock retry guard, secret sanitization & anti-bloat cap."""
    node_id = getattr(memory, "local_node_id", resolve_node_id())
    known_nodes = ("node-primary", "node-mobile", "node-edge", "node-standby", "node_primary", "node_mobile", "node_edge", "node_standby", node_id)
    count = 0
    for item in items:
        if count >= MAX_KV_PER_SESSION:
            break
        if not isinstance(item, dict):
            continue
        k, v, ns = item.get("key"), item.get("value"), item.get("namespace", "default")
        if k is None or v is None:
            continue
        clean_k = re.sub(r"[^a-zA-Z0-9_:-]", "_", str(k).strip().lower())
        if clean_k:
            if _is_sensitive_kv(clean_k, v):
                continue
            # Prefix host-specific keys in hardware, system, network if not already prefixed and not shared cluster resource
            if ns in ("hardware", "system", "network"):
                has_node_prefix = any(clean_k.startswith(f"{nid}_") for nid in known_nodes)
                has_shared_prefix = any(clean_k.startswith(pfx) for pfx in SHARED_CLUSTER_PREFIXES)
                if not has_node_prefix and not has_shared_prefix:
                    clean_k = f"{node_id}_{clean_k}"
            clean_v = _sanitize_text(v)
            if not dry_run:
                _execute_db_write_with_retry(lambda: memory.set(clean_k, clean_v, namespace=ns))
            count += 1
    return count


def _ingest_episodes(items: List[Any], memory: AgentMemory, dry_run: bool) -> int:
    """Store episode list into AgentMemory with SQLite write-lock retry guard & secret sanitization."""
    node_id = getattr(memory, "local_node_id", resolve_node_id())
    count = 0
    for ep in items:
        if not isinstance(ep, dict):
            continue
        ev, det, ns = ep.get("event"), ep.get("details"), ep.get("namespace", "default")
        if ev and isinstance(ev, str) and ev.strip():
            clean_ev = _sanitize_text(ev.strip())
            if not (clean_ev.startswith("[Host:") or clean_ev.startswith("[Node:")):
                clean_ev = f"[Host: {node_id}] {clean_ev}"
            clean_det = _sanitize_text(det) if det else det
            if not dry_run:
                _execute_db_write_with_retry(lambda: memory.remember(clean_ev, details=clean_det, namespace=ns))
            count += 1
    return count


def _ingest_milestones(items: List[Any], memory: AgentMemory, session_id: str, dry_run: bool) -> int:
    """Store high-watermark milestones with session idempotency into AgentMemory."""
    count = 0
    # Strictly cap at 2 milestones per session
    for ms in items[:2]:
        if not isinstance(ms, dict):
            continue
        ev = ms.get("event")
        det = ms.get("details")
        if ev and isinstance(ev, str) and ev.strip():
            clean_ev = _sanitize_text(ev.strip())
            clean_det = _sanitize_text(det) if det else det
            if not dry_run:
                _execute_db_write_with_retry(
                    lambda: memory.remember_milestone(clean_ev, details=clean_det, session_id=session_id)
                )
            count += 1
    return count


def ingest_to_memory(
    distilled_data: Dict[str, Any],
    memory: AgentMemory,
    session_id: Optional[str] = None,
    dry_run: bool = False
) -> Tuple[int, int]:
    """Ingest distilled key-values, episodes, and milestones into AgentMemory SQLite."""
    k_items = distilled_data.get("key_values", [])
    ep_items = distilled_data.get("episodes", [])
    ms_items = distilled_data.get("milestones", [])

    k_count = _ingest_key_values(k_items, memory, dry_run) if isinstance(k_items, list) else 0
    ep_count = _ingest_episodes(ep_items, memory, dry_run) if isinstance(ep_items, list) else 0
    if isinstance(ms_items, list) and session_id:
        _ingest_milestones(ms_items, memory, session_id, dry_run)

    return k_count, ep_count


def _process_single_session(
    s_path: str,
    api_key: Optional[str],
    memory: AgentMemory,
    cfg: SyncConfig,
    stats: SyncStats,
    session_state: Optional[Dict[str, Any]] = None,
    s_mtime: Optional[float] = None,
) -> None:
    """Distill and ingest knowledge from a single session folder (incrementally when prior offsets exist)."""
    s_id = os.path.basename(s_path)
    sessions_map = session_state.setdefault("sessions", {}) if session_state is not None else {}
    prev_meta = sessions_map.get(s_id, {}) if isinstance(sessions_map.get(s_id), dict) else {}

    use_offsets = (not cfg.full_scan) and bool(prev_meta)
    start_line = 0
    prev_transcript_file: Optional[str] = None
    prev_artifact_mtimes: Optional[Dict[str, float]] = None
    if use_offsets:
        if "synced_line_count" in prev_meta and prev_meta.get("synced_line_count") is not None:
            try:
                start_line = max(0, int(prev_meta["synced_line_count"]))
            except (TypeError, ValueError):
                start_line = 0
        if prev_meta.get("synced_transcript_file"):
            prev_transcript_file = str(prev_meta["synced_transcript_file"])
        if isinstance(prev_meta.get("artifact_mtimes"), dict):
            prev_artifact_mtimes = prev_meta["artifact_mtimes"]

    s_data = extract_session_data(
        s_path,
        start_line=start_line,
        overlap_turns=3,
        prev_transcript_file=prev_transcript_file,
        prev_artifact_mtimes=prev_artifact_mtimes,
    )
    actual_mtime = s_mtime if s_mtime is not None else s_data["mtime"]

    if not s_data["has_content"] or (not s_data["has_new_turns"] and not s_data["has_new_artifacts"]):
        # No-op guard: advance state without wasting an LLM API call (unless pending retry)
        if not cfg.dry_run and session_state is not None and prev_meta.get("status") != "pending_cloud_sync":
            sessions_map[s_id] = {
                "synced_mtime": actual_mtime,
                "synced_line_count": s_data["line_count"],
                "synced_transcript_file": s_data["transcript_file"],
                "artifact_mtimes": s_data["artifact_mtimes"],
                "status": "ok",
                "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            }
        if cfg.verbose:
            print(f"    [Skip/No-op] Session {s_id[:8]} has no new turns or updated artifacts.")
        return

    if len(s_data["text"]) < 50:
        if cfg.verbose:
            print(f"    [Skip] Session {s_id[:8]} extracted text too short ({len(s_data['text'])} chars).")
        return

    if cfg.verbose:
        mode_tag = (
            f"incremental lines {s_data['start_line']}->{s_data['line_count']}"
            if s_data.get("is_incremental")
            else ("reset->full" if s_data.get("was_reset") else "full")
        )
        print(
            f"[*] Processing Session {s_id[:8]} ({s_data['date_str']}) "
            f"[{len(s_data['text'])} chars | {mode_tag}]..."
        )

    distilled: Optional[Dict[str, Any]] = None
    cloud_ok = False
    api_err = ""

    if api_key:
        stats.api_calls += 1
        prompt = build_distillation_prompt(s_data, node_id=cfg.node_id)
        raw_res, err = call_gemma_api(prompt, api_key)
        if raw_res:
            distilled = clean_json_response(raw_res)
            if distilled is not None:
                cloud_ok = True
            else:
                api_err = "Invalid JSON response from Cloud API"
                stats.api_failures += 1
        else:
            api_err = err or "Unknown Cloud API failure"
            stats.api_failures += 1
            if cfg.verbose:
                print(f"    [!] Gemini API failed for {s_id[:8]}: {err}")
    else:
        api_err = "Missing GEMINI_API_KEY"

    # Local Ollama Fallback (Home Server port 11434) before falling back to regex
    if not distilled:
        ollama_s_data = {**s_data, "text": s_data["text"][:12000]}
        prompt = build_distillation_prompt(ollama_s_data, node_id=cfg.node_id)
        ollama_res, o_err = call_local_ollama_api(prompt)
        if ollama_res:
            distilled = clean_json_response(ollama_res)
            if distilled and cfg.verbose:
                print(f"    [+] Successfully distilled using local Ollama fallback for {s_id[:8]}.")

    if not distilled:
        distilled = fallback_regex_distill(s_data["text"], s_id, node_id=cfg.node_id)

    milestone_session_id = s_id
    if s_data.get("is_incremental"):
        day_tag = datetime.fromtimestamp(actual_mtime).strftime("%Y%m%d")
        milestone_session_id = f"{s_id[:8]}_{day_tag}"

    k_cnt, ep_cnt = ingest_to_memory(
        distilled,
        memory,
        session_id=milestone_session_id,
        dry_run=cfg.dry_run,
    )
    stats.keys_stored += k_cnt
    stats.episodes_recorded += ep_cnt
    stats.sessions_processed += 1

    if not cfg.dry_run and session_state is not None:
        now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        if cloud_ok:
            sessions_map[s_id] = {
                "synced_mtime": actual_mtime,
                "synced_line_count": s_data["line_count"],
                "synced_transcript_file": s_data["transcript_file"],
                "artifact_mtimes": s_data["artifact_mtimes"],
                "status": "ok",
                "updated_at": now_iso,
            }
        else:
            retry_entry: Dict[str, Any] = {
                "synced_mtime": float(prev_meta.get("synced_mtime", 0.0)),
                "failed_mtime": actual_mtime,
                "status": "pending_cloud_sync",
                "last_error": str(api_err)[:200],
                "updated_at": now_iso,
            }
            if "synced_line_count" in prev_meta:
                retry_entry["synced_line_count"] = prev_meta["synced_line_count"]
            if "synced_transcript_file" in prev_meta:
                retry_entry["synced_transcript_file"] = prev_meta["synced_transcript_file"]
            if isinstance(prev_meta.get("artifact_mtimes"), dict):
                retry_entry["artifact_mtimes"] = dict(prev_meta["artifact_mtimes"])
            sessions_map[s_id] = retry_entry
            stats.sessions_queued_retry += 1

    if cfg.verbose:
        status_tag = "Cloud OK" if cloud_ok else "Queued pending_cloud_sync"
        print(f"    -> Extracted: {k_cnt} keys, {ep_cnt} episodes [{status_tag}].")


def seed_session_offsets(config: Optional[SyncConfig] = None) -> Dict[str, int]:
    """Seed synced_line_count, synced_transcript_file, and artifact_mtimes for already-ok sessions (0 API calls)."""
    cfg = config or SyncConfig()
    session_state = load_session_state(cfg.state_file)
    sessions_map = session_state.setdefault("sessions", {})
    search_dirs = _resolve_search_dirs(cfg.brain_dir)
    excludes = [e.strip() for e in (cfg.exclude_sessions or []) if e and e.strip()]

    counts = {
        "seeded": 0,
        "skipped_already_seeded": 0,
        "skipped_excluded": 0,
        "skipped_not_ok": 0,
        "missing_dir": 0,
    }

    for s_id, meta in list(sessions_map.items()):
        if not isinstance(meta, dict):
            continue
        if cfg.session_id and s_id != cfg.session_id and not s_id.startswith(cfg.session_id):
            continue
        if any(s_id == ex or s_id.startswith(ex) for ex in excludes):
            counts["skipped_excluded"] += 1
            if cfg.verbose:
                print(f"    [Exclude] {s_id[:8]} skipped by --exclude-session.")
            continue
        if meta.get("status") != "ok":
            counts["skipped_not_ok"] += 1
            continue
        if "synced_line_count" in meta and meta.get("synced_line_count") is not None:
            counts["skipped_already_seeded"] += 1
            continue

        s_path: Optional[str] = None
        for d in search_dirs:
            cand = os.path.join(d, s_id)
            if os.path.isdir(cand):
                s_path = cand
                break
        if not s_path:
            counts["missing_dir"] += 1
            if cfg.verbose:
                print(f"    [Missing] {s_id[:8]} directory not found.")
            continue

        transcript_path = resolve_transcript_path(s_path)
        has_tx = os.path.exists(transcript_path)
        line_count = _count_file_lines(transcript_path) if has_tx else 0
        tx_file = os.path.basename(transcript_path) if has_tx else ""
        art_mtimes = get_artifact_mtimes(s_path)

        meta["synced_line_count"] = line_count
        meta["synced_transcript_file"] = tx_file
        meta["artifact_mtimes"] = art_mtimes
        counts["seeded"] += 1

        if cfg.verbose:
            tag = "DRY-RUN" if cfg.dry_run else "SEEDED"
            print(f"    [{tag}] {s_id[:8]} -> lines={line_count}, file={tx_file or '-'}, artifacts={len(art_mtimes)}")

    if not cfg.dry_run and counts["seeded"] > 0:
        save_session_state(cfg.state_file, session_state)

    return counts


def determine_since_mtime(cfg: SyncConfig, start_time: float) -> float:
    """Determine cutoff timestamp based on config."""
    if cfg.full_scan or cfg.session_id:
        return 0.0
    if cfg.since_hours is not None:
        return start_time - (cfg.since_hours * 3600.0)
    return get_last_sync_time(cfg.mtime_file, default_hours=24.0)


def run_sync(config: Optional[SyncConfig] = None) -> SyncStats:
    """Execute complete incremental or full auto-memory synchronization."""
    cfg = config or SyncConfig()
    start_time = time.time()
    stats = SyncStats()

    if AgentMemory is None:
        stats.errors.append("AgentMemory module could not be imported.")
        return stats

    target_db = cfg.db_path or DEFAULT_AUTO_DB_PATH
    mem = AgentMemory(db_path=target_db)
    api_key = load_api_key(cfg.env_file)

    if not api_key:
        stats.errors.append(f"Missing GEMINI_API_KEY. Configure in {cfg.env_file} or environment.")
        print(f"[!] Warning: No GEMINI_API_KEY found. Falling back to local Ollama/regex and queuing for Cloud retry.")

    session_state = load_session_state(cfg.state_file)
    since_mtime = determine_since_mtime(cfg, start_time)
    candidates = find_candidate_sessions(
        cfg.brain_dir,
        since_mtime,
        target_session=cfg.session_id,
        session_state=None if (cfg.full_scan or cfg.session_id) else session_state,
    )
    stats.sessions_inspected = len(candidates)

    if cfg.verbose:
        print(f"[*] Found {len(candidates)} candidate sessions (since {datetime.fromtimestamp(since_mtime).strftime('%Y-%m-%d %H:%M:%S')})")

    enforce_cooldown = (
        not cfg.full_scan
        and not cfg.session_id
        and not cfg.force
        and cfg.cooldown_minutes > 0.0
    )
    cooldown_sec = cfg.cooldown_minutes * 60.0

    for s_path, s_mtime in candidates:
        if enforce_cooldown and (start_time - s_mtime) < cooldown_sec:
            stats.sessions_cooling_down += 1
            if cfg.verbose:
                s_id = os.path.basename(s_path)
                idle_min = (start_time - s_mtime) / 60.0
                print(
                    f"    [Cooldown] Session {s_id[:8]} active {idle_min:.1f}m ago "
                    f"(< {cfg.cooldown_minutes:.0f}m idle threshold) — waiting to settle."
                )
            continue
        _process_single_session(
            s_path,
            api_key,
            mem,
            cfg,
            stats,
            session_state=session_state,
            s_mtime=s_mtime,
        )

    if not cfg.dry_run:
        save_session_state(cfg.state_file, session_state)
        if stats.sessions_queued_retry > 0:
            _notify_api_failure_if_needed(cfg.state_file, session_state, stats.sessions_queued_retry)
        if not cfg.session_id and stats.sessions_cooling_down == 0 and stats.sessions_queued_retry == 0:
            update_last_sync_time(cfg.mtime_file, start_time)
        if cfg.db_path is None or os.path.abspath(target_db) == os.path.abspath(DEFAULT_AUTO_DB_PATH):
            try:
                AgentMemory.merge_core_db(auto_db_path=target_db)
            except Exception as e:
                sys.stderr.write(f"[!] Warning merging into Core memory.db: {e}\n")

    stats.elapsed_seconds = time.time() - start_time
    return stats


def main() -> None:
    """Main CLI entrypoint for Auto-Memory Synchronizer."""
    parser = argparse.ArgumentParser(
        description="Auto-Memory Synchronizer for RayLab (Gemini 3.5 Flash-Lite Knowledge Distillation)"
    )
    parser.add_argument("--full", action="store_true", help="Perform full scan of all past sessions")
    parser.add_argument("--since-hours", type=float, default=None, help="Scan sessions modified in last N hours")
    parser.add_argument("--session", type=str, default=None, help="Process specific session ID only")
    parser.add_argument("--cooldown-minutes", type=float, default=DEFAULT_COOLDOWN_MINUTES, help="Idle cooldown in minutes before summarizing a session (default: 45)")
    parser.add_argument("--force", action="store_true", help="Bypass idle cooldown and summarize immediately")
    parser.add_argument("--brain-dir", type=str, default=DEFAULT_BRAIN_DIR, help="Path to Antigravity brain directory")
    parser.add_argument("--db-path", type=str, default=None, help="Path to SQLite memory database (default: memory_auto.db)")
    parser.add_argument("--node-id", type=str, default=None, help="Override cluster node ID (e.g. node-primary, node-mobile, node-edge)")
    parser.add_argument("--mtime-file", type=str, default=None, help="Custom path to last_synced_mtime file")
    parser.add_argument("--state-file", type=str, default=None, help="Custom path to per-session sync state file")
    parser.add_argument("--dry-run", action="store_true", help="Extract facts without writing to database")
    parser.add_argument("--seed-offsets", action="store_true", help="Seed line offsets and artifact mtimes for already-ok sessions (0 API calls)")
    parser.add_argument("--exclude-session", action="append", default=[], help="Exclude session ID (or prefix) during --seed-offsets (repeatable)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose log output")

    args = parser.parse_args()

    cfg = SyncConfig(
        brain_dir=args.brain_dir,
        mtime_file=args.mtime_file,
        state_file=args.state_file,
        db_path=args.db_path,
        full_scan=args.full,
        since_hours=args.since_hours,
        session_id=args.session,
        node_id=args.node_id,
        cooldown_minutes=args.cooldown_minutes,
        force=args.force,
        dry_run=args.dry_run,
        verbose=args.verbose,
        seed_offsets=args.seed_offsets,
        exclude_sessions=args.exclude_session or [],
    )

    if cfg.seed_offsets:
        print("==========================================================")
        print("🌱 RayLab Auto-Memory Offset Seeder (0 LLM API calls)")
        print("==========================================================")
        res = seed_session_offsets(cfg)
        print("==========================================================")
        mode = "DRY-RUN" if cfg.dry_run else "SAVED"
        print(f"✅ Seed Offsets Finished ({mode})")
        print(f"   - Seeded                : {res['seeded']}")
        print(f"   - Already Seeded (Skip) : {res['skipped_already_seeded']}")
        print(f"   - Excluded (Skip)       : {res['skipped_excluded']}")
        print(f"   - Non-OK Status (Skip)  : {res['skipped_not_ok']}")
        print(f"   - Missing Dir           : {res['missing_dir']}")
        print("==========================================================")
        return

    print("==========================================================")
    print("🧠 RayLab Auto-Memory Synchronizer (Gemini 3.5 Flash-Lite)")
    print("==========================================================")

    stats = run_sync(cfg)

    print("==========================================================")
    print(f"✅ Sync Finished in {stats.elapsed_seconds:.2f}s")
    print(f"   - Sessions Inspected: {stats.sessions_inspected}")
    print(f"   - Sessions Processed: {stats.sessions_processed}")
    if stats.sessions_cooling_down:
        print(f"   - Cooling Down (Idle): {stats.sessions_cooling_down}")
    if stats.sessions_queued_retry:
        print(f"   - Queued Cloud Retry: {stats.sessions_queued_retry}")
    print(f"   - Memory Keys Saved : {stats.keys_stored}")
    print(f"   - Episodes Recorded : {stats.episodes_recorded}")
    print(f"   - LLM Calls / Fails : {stats.api_calls} / {stats.api_failures}")
    if stats.errors:
        print(f"   - Errors Encountered: {len(stats.errors)}")
        for e in stats.errors:
            print(f"     * {e}")
    print("==========================================================")


if __name__ == "__main__":
    main()
