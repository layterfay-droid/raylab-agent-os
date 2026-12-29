#!/usr/bin/env python3
"""
agent_memory.py - Blazing Fast SQLite-Backed Key-Value & Episodic Memory Store for AI Agents.
Part of Project Catalyst (Phase 2 & Phase 4 Single-Writer Architecture).

Persists task state, hardware pinouts, active TODOs, and decisions across turns and subagent boundaries
without context loss. Supports:
1. Local SQLite mode with WAL mode for ultra-low latency on Single-Writer server.
2. Remote SSH-RPC mode via RemoteMemoryBackend when CATALYST_MEMORY_REMOTE is set,
   with graceful offline outbox queuing.
"""

import argparse
import json
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shlex
import socket
import sqlite3
import subprocess
import sys
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

DEFAULT_DB_PATH = os.path.expanduser("~/.gemini/scripts/catalyst/data/memory.db")
DEFAULT_MANUAL_DB_PATH = os.path.expanduser("~/.gemini/scripts/catalyst/data/memory_manual.db")
DEFAULT_AUTO_DB_PATH = os.path.expanduser("~/.gemini/scripts/catalyst/data/memory_auto.db")
DEFAULT_OUTBOX_PATH = os.path.expanduser("~/.gemini/scripts/catalyst/data/memory_outbox.jsonl")
DEFAULT_REMOTE_RPC_SCRIPT = os.path.expanduser("~/.gemini/scripts/catalyst/memory_rpc.py")

_DAY_SCOPED_SESSION_RE = re.compile(r"^[A-Za-z0-9-]+_\d{8}$")


def _normalize_milestone_session_id(session_id: Optional[str]) -> Optional[str]:
    """Preserve day-scoped milestone keys (<id>_YYYYMMDD); truncate plain IDs to 8 chars."""
    if not session_id:
        return None
    raw = str(session_id).strip()
    if not raw:
        return None
    if _DAY_SCOPED_SESSION_RE.fullmatch(raw):
        return raw
    return raw[:8] if len(raw) >= 8 else raw

DEFAULT_CANONICAL_ALIASES: Dict[str, str] = {
    "gemma_4_api_limit": "gemma_4_daily_quota",
    "gemma4_quota": "gemma_4_daily_quota",
    "gemma_api_limit": "gemma_4_daily_quota",
    "gemini_daily_limit": "gemini_quota_limit",
    "gemini_quota": "gemini_quota_limit",
    "active_project": "current_project",
    "project_name": "current_project",
    "active_subagent": "current_subagent",
    "subagent_active": "current_subagent",
    "hardware_pinout": "hardware_pinouts",
    "esp32_pinout": "hardware_pinouts",
    "pinouts": "hardware_pinouts",
}


def resolve_local_node_id() -> str:
    """Resolves the canonical cluster node identifier from cluster_config."""
    try:
        from catalyst.cluster_config import resolve_local_node_id as _cfg_resolve
        return _cfg_resolve()
    except ImportError:
        try:
            from cluster_config import resolve_local_node_id as _cfg_resolve
            return _cfg_resolve()
        except ImportError:
            raw = socket.gethostname().lower().strip()
            return re.sub(r"[^a-z0-9_-]", "_", raw) or "local-node"


class RemoteMemoryBackend:
    """Dispatches memory operations over SSH-RPC to a centralized Catalyst Server.
    Includes graceful offline outbox queuing on connection or write failures.
    """

    def __init__(
        self,
        remote_host: str,
        rpc_script: Optional[str] = None,
        outbox_path: Optional[str] = None,
        timeout: int = 10,
    ):
        self.remote_host = remote_host
        self.rpc_script = rpc_script or os.environ.get("CATALYST_MEMORY_RPC_SCRIPT", DEFAULT_REMOTE_RPC_SCRIPT)
        self.outbox_path = outbox_path or os.environ.get("CATALYST_MEMORY_OUTBOX", DEFAULT_OUTBOX_PATH)
        self.timeout = timeout

    def _call_rpc(self, payload: Dict[str, Any]) -> Tuple[bool, Any]:
        """Calls remote RPC over SSH (or direct subprocess for local/pipe testing)."""
        if self.remote_host in ("pipe", "direct", "local_pipe"):
            cmd = [sys.executable, self.rpc_script]
        else:
            cmd = [
                "ssh",
                "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=5",
                "-o", "StrictHostKeyChecking=accept-new",
                self.remote_host,
                f"python3 {self.rpc_script}",
            ]

        try:
            req_data = json.dumps(payload, ensure_ascii=False)
            res = subprocess.run(
                cmd,
                input=req_data,
                text=True,
                capture_output=True,
                timeout=self.timeout,
            )
            if res.returncode != 0:
                err_msg = res.stderr.strip() or f"Process exited with code {res.returncode}"
                return False, f"SSH/RPC failed: {err_msg}"

            stdout_str = res.stdout.strip()
            if not stdout_str:
                return False, "Empty response from remote RPC"

            data = json.loads(stdout_str)
            if data.get("ok"):
                return True, data.get("result")
            else:
                return False, data.get("error", "Unknown remote error")
        except subprocess.TimeoutExpired:
            return False, f"Remote RPC timed out after {self.timeout}s"
        except Exception as e:
            return False, f"Remote RPC error: {str(e)}"

    def _append_outbox(self, entry: Dict[str, Any]) -> None:
        """Appends unwritten records to offline outbox."""
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.outbox_path)), exist_ok=True)
            with open(self.outbox_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as e:
            sys.stderr.write(f"[ERROR] Failed to write to memory outbox: {e}\n")

    def ping(self) -> Dict[str, Any]:
        ok, res = self._call_rpc({"action": "ping"})
        if ok:
            return res
        raise ConnectionError(f"Remote ping failed: {res}")

    def set(self, key: str, value: Any, namespace: str = "default") -> bool:
        ok, res = self._call_rpc({"action": "set", "key": key, "value": value, "namespace": namespace})
        if ok:
            return True
        sys.stderr.write(f"[WARNING] Remote memory unreachable ({res}). Queued write to outbox: {key}\n")
        self._append_outbox({
            "action": "set",
            "key": key,
            "value": value,
            "namespace": namespace,
            "timestamp": time.time(),
        })
        return False

    def get(self, key: str, namespace: str = "default", default: Any = None) -> Any:
        ok, res = self._call_rpc({"action": "get", "key": key, "namespace": namespace, "default": default, "meta": False})
        if ok:
            return res
        sys.stderr.write(f"[WARNING] Remote memory unreachable for get({key}): {res}\n")
        return default

    def get_meta(self, key: str, namespace: str = "default") -> Optional[Dict[str, Any]]:
        ok, res = self._call_rpc({"action": "get", "key": key, "namespace": namespace, "meta": True})
        if ok:
            return res
        sys.stderr.write(f"[WARNING] Remote memory unreachable for get_meta({key}): {res}\n")
        return None

    def list(self, namespace: Optional[str] = None, prefix: Optional[str] = None) -> Dict[str, Any]:
        ok, res = self._call_rpc({"action": "list", "namespace": namespace, "prefix": prefix})
        if ok:
            return res
        sys.stderr.write(f"[WARNING] Remote memory unreachable for list: {res}\n")
        return {}

    def list_entries(self, namespace: Optional[str] = None, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        ok, res = self._call_rpc({"action": "list_entries", "namespace": namespace, "prefix": prefix})
        if ok:
            return res
        sys.stderr.write(f"[WARNING] Remote memory unreachable for list_entries: {res}\n")
        return []

    def delete(self, key: str, namespace: str = "default") -> bool:
        ok, res = self._call_rpc({"action": "delete", "key": key, "namespace": namespace})
        if ok:
            return bool(res.get("deleted", False)) if isinstance(res, dict) else bool(res)
        sys.stderr.write(f"[WARNING] Remote memory unreachable for delete({key}): {res}\n")
        return False

    def clear(self, namespace: Optional[str] = None, all_namespaces: bool = False) -> int:
        ok, res = self._call_rpc({"action": "clear", "namespace": namespace, "all": all_namespaces})
        if ok:
            return int(res.get("cleared", 0)) if isinstance(res, dict) else int(res)
        sys.stderr.write(f"[WARNING] Remote memory unreachable for clear: {res}\n")
        return 0

    def remember(self, event: str, details: Any = None, namespace: str = "default") -> int:
        ok, res = self._call_rpc({"action": "add_episode", "event": event, "details": details, "namespace": namespace})
        if ok:
            return int(res.get("id", -1)) if isinstance(res, dict) else int(res)
        sys.stderr.write(f"[WARNING] Remote memory unreachable ({res}). Queued episode to outbox: {event}\n")
        self._append_outbox({
            "action": "add_episode",
            "event": event,
            "details": details,
            "namespace": namespace,
            "timestamp": time.time(),
        })
        return -1

    def remember_milestone(
        self,
        event: str,
        details: Any = None,
        session_id: Optional[str] = None,
        created_at: Optional[float] = None,
    ) -> int:
        clean_ev = event.strip() if isinstance(event, str) else str(event)
        if not clean_ev.startswith("📌") and " 📌 " not in clean_ev:
            clean_ev = f"📌 {clean_ev}"
        det: Any = details
        s_short = _normalize_milestone_session_id(session_id)
        if isinstance(details, dict) and s_short:
            det = dict(details)
            det["session_id"] = s_short
        elif isinstance(details, str) and s_short:
            det = f"{details} | Session: {s_short}"
        elif details is None and s_short:
            det = f"Session: {s_short}"
        return self.remember(clean_ev, details=det, namespace="milestones")

    def recall(self, namespace: Optional[str] = None, limit: int = 10) -> List[Dict[str, Any]]:
        ok, res = self._call_rpc({"action": "get_recent_episodes", "namespace": namespace, "limit": limit})
        if ok:
            return res
        sys.stderr.write(f"[WARNING] Remote memory unreachable for recall: {res}\n")
        return []

    def groom(
        self,
        dry_run: bool = False,
        namespace: Optional[str] = None,
        aliases: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        ok, res = self._call_rpc({"action": "groom", "dry_run": dry_run, "namespace": namespace})
        if ok:
            return res
        sys.stderr.write(f"[WARNING] Remote memory unreachable for groom: {res}\n")
        return {"dry_run": dry_run, "error": str(res)}

    def replay_outbox(self, max_entries: Optional[int] = None) -> Dict[str, Any]:
        """Replays queued offline outbox entries over SSH-RPC to central memory."""
        outbox_file = self.outbox_path
        if not os.path.exists(outbox_file) or os.path.getsize(outbox_file) == 0:
            return {"success": True, "replayed": 0, "remaining": 0, "message": "Outbox is empty"}

        try:
            self.ping()
        except Exception as e:
            return {"success": False, "replayed": 0, "error": f"Remote memory unreachable: {e}"}

        try:
            with open(outbox_file, "r", encoding="utf-8") as f:
                lines = [line.strip() for line in f if line.strip()]
        except Exception as e:
            return {"success": False, "replayed": 0, "error": f"Failed to read outbox: {e}"}

        if not lines:
            return {"success": True, "replayed": 0, "remaining": 0, "message": "Outbox is empty"}

        replayed = 0
        failed_idx = None
        limit = max_entries or len(lines)

        for i, line in enumerate(lines[:limit]):
            try:
                entry = json.loads(line)
                action = entry.get("action")
                if action == "set":
                    ok, res = self._call_rpc({
                        "action": "set",
                        "key": entry["key"],
                        "value": entry["value"],
                        "namespace": entry.get("namespace", "default")
                    })
                    if not ok:
                        failed_idx = i
                        break
                elif action == "add_episode":
                    ok, res = self._call_rpc({
                        "action": "add_episode",
                        "event": entry["event"],
                        "details": entry.get("details"),
                        "namespace": entry.get("namespace", "default")
                    })
                    if not ok:
                        failed_idx = i
                        break
                replayed += 1
            except Exception:
                failed_idx = i
                break

        remaining_lines = lines[replayed:]
        try:
            with open(outbox_file, "w", encoding="utf-8") as f:
                if remaining_lines:
                    f.write("\n".join(remaining_lines) + "\n")
        except Exception as e:
            sys.stderr.write(f"[WARNING] Failed to update outbox file: {e}\n")

        return {
            "success": failed_idx is None,
            "replayed": replayed,
            "remaining": len(remaining_lines),
        }


class AgentMemory:
    """SQLite-backed Memory Store with Key-Value and Episodic capabilities.
    Transparently supports local SQLite or remote SSH-RPC backend.
    """

    def __init__(self, db_path: Optional[str] = None, remote_host: Optional[str] = None):
        if remote_host is not None:
            self.remote_host = remote_host
        elif os.environ.get("CATALYST_FORCE_REMOTE") == "1":
            self.remote_host = os.environ.get("CATALYST_MEMORY_REMOTE", "raylab-server")
        else:
            self.remote_host = None

        self.local_node_id = resolve_local_node_id()

        if self.remote_host and not db_path:
            self._backend: Optional[RemoteMemoryBackend] = RemoteMemoryBackend(self.remote_host)
            self.db_path = f"remote://{self.remote_host}"
            self._is_default_core = False
        else:
            self._backend = None
            self.db_path = db_path or os.environ.get("CATALYST_MEMORY_DB", DEFAULT_DB_PATH)
            self._is_default_core = (
                os.path.abspath(self.db_path) == os.path.abspath(DEFAULT_DB_PATH)
                and os.path.exists(DEFAULT_MANUAL_DB_PATH)
            )
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
            self._init_db()

    def _mirror_manual(self, fn) -> None:
        """Mirror direct Core DB manual writes into memory_manual.db so manual store stays authoritative."""
        if not getattr(self, "_is_default_core", False):
            return
        try:
            if not hasattr(self, "_cached_manual_mem"):
                self._cached_manual_mem = AgentMemory(db_path=DEFAULT_MANUAL_DB_PATH)
            fn(self._cached_manual_mem)
        except Exception:
            pass

    def _mirror_tri_store_delete(self, fn) -> None:
        """Mirror key and episode deletions across Core, Manual, and Auto stores to eliminate ghost resurrection."""
        if not getattr(self, "_is_default_core", False):
            return
        for db_p in (DEFAULT_MANUAL_DB_PATH, DEFAULT_AUTO_DB_PATH):
            if os.path.exists(db_p):
                try:
                    m = AgentMemory(db_path=db_p)
                    fn(m)
                except Exception:
                    pass

    @contextmanager
    def _get_connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Context manager that guarantees transaction commit/rollback AND connection.close() on Python 3.14+."""
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 15000;")
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            if write:
                conn.execute("BEGIN IMMEDIATE;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._get_connection(write=True) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_kv (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    namespace TEXT NOT NULL DEFAULT 'default',
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    value_type TEXT NOT NULL DEFAULT 'string',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(namespace, key)
                );
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_memory_kv_ns_key ON memory_kv(namespace, key);
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    namespace TEXT NOT NULL DEFAULT 'default',
                    event TEXT NOT NULL,
                    details TEXT,
                    created_at REAL NOT NULL
                );
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_episodes_ns ON memory_episodes(namespace, created_at);
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_episodes_ns_event ON memory_episodes(namespace, event);
            """)
            conn.commit()

    @staticmethod
    def _serialize_value(val: Any) -> Tuple[str, str]:
        """Serializes Python objects to (value_str, value_type)."""
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False), "json"
        elif isinstance(val, bool):
            return ("true" if val else "false"), "bool"
        elif isinstance(val, int):
            return str(val), "int"
        elif isinstance(val, float):
            return str(val), "float"
        elif isinstance(val, str):
            v_stripped = val.strip()
            if (v_stripped.startswith("{") and v_stripped.endswith("}")) or \
               (v_stripped.startswith("[") and v_stripped.endswith("]")):
                try:
                    json.loads(v_stripped)
                    return v_stripped, "json"
                except Exception:
                    pass
            if v_stripped.lower() in ("true", "false"):
                return v_stripped.lower(), "bool"
            if re.match(r'^-?\d+$', v_stripped):
                return v_stripped, "int"
            if re.match(r'^-?\d+\.\d+$', v_stripped):
                return v_stripped, "float"
            return val, "string"
        else:
            return str(val), "string"

    @staticmethod
    def _deserialize_value(val_str: str, val_type: str) -> Any:
        """Deserializes (value_str, value_type) back to Python object."""
        if val_type == "json":
            try:
                return json.loads(val_str)
            except Exception:
                return val_str
        elif val_type == "bool":
            return val_str.lower() in ("true", "1", "yes", "t")
        elif val_type == "int":
            try:
                return int(val_str)
            except Exception:
                return val_str
        elif val_type == "float":
            try:
                return float(val_str)
            except Exception:
                return val_str
        return val_str

    def set(
        self,
        key: str,
        value: Any,
        namespace: str = "default",
        updated_at: Optional[float] = None,
    ) -> bool:
        """Sets a key-value pair in specified namespace with optional deterministic timestamp."""
        if self._backend:
            return self._backend.set(key, value, namespace=namespace)

        now = float(updated_at) if updated_at is not None else time.time()
        val_str, val_type = self._serialize_value(value)
        with self._get_connection(write=True) as conn:
            conn.execute("""
                INSERT INTO memory_kv (namespace, key, value, value_type, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(namespace, key) DO UPDATE SET
                    value=excluded.value,
                    value_type=excluded.value_type,
                    updated_at=excluded.updated_at
            """, (namespace, key, val_str, val_type, now, now))
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
        self._mirror_manual(lambda m: m.set(key, value, namespace=namespace, updated_at=updated_at))
        return True

    def get(self, key: str, namespace: str = "default", default: Any = None) -> Any:
        """Gets a value by key in specified namespace."""
        if self._backend:
            return self._backend.get(key, namespace=namespace, default=default)

        with self._get_connection(write=False) as conn:
            cur = conn.execute(
                "SELECT value, value_type FROM memory_kv WHERE namespace = ? AND key = ?",
                (namespace, key)
            )
            row = cur.fetchone()
            if row is None:
                return default
            return self._deserialize_value(row["value"], row["value_type"])

    def get_meta(self, key: str, namespace: str = "default") -> Optional[Dict[str, Any]]:
        """Gets metadata and parsed value for a key."""
        if self._backend:
            return self._backend.get_meta(key, namespace=namespace)

        with self._get_connection(write=False) as conn:
            cur = conn.execute(
                "SELECT * FROM memory_kv WHERE namespace = ? AND key = ?",
                (namespace, key)
            )
            row = cur.fetchone()
            if row is None:
                return None
            return {
                "namespace": row["namespace"],
                "key": row["key"],
                "value": self._deserialize_value(row["value"], row["value_type"]),
                "value_type": row["value_type"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"]
            }

    def list(self, namespace: Optional[str] = None, prefix: Optional[str] = None) -> Dict[str, Any]:
        """Lists key-value pairs matching namespace and prefix."""
        if self._backend:
            return self._backend.list(namespace=namespace, prefix=prefix)

        query = "SELECT namespace, key, value, value_type, updated_at FROM memory_kv WHERE 1=1"
        params: List[Any] = []
        if namespace:
            query += " AND namespace = ?"
            params.append(namespace)
        if prefix:
            query += " AND key LIKE ?"
            params.append(f"{prefix}%")
        query += " ORDER BY namespace ASC, key ASC"

        results: Dict[str, Any] = {}
        with self._get_connection(write=False) as conn:
            cur = conn.execute(query, params)
            for row in cur.fetchall():
                ns = row["namespace"]
                k = row["key"]
                val = self._deserialize_value(row["value"], row["value_type"])
                if namespace:
                    results[k] = val
                else:
                    if ns not in results:
                        results[ns] = {}
                    results[ns][k] = val
        return results

    def list_entries(self, namespace: Optional[str] = None, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """Lists full entry records."""
        if self._backend:
            return self._backend.list_entries(namespace=namespace, prefix=prefix)

        query = "SELECT * FROM memory_kv WHERE 1=1"
        params: List[Any] = []
        if namespace:
            query += " AND namespace = ?"
            params.append(namespace)
        if prefix:
            query += " AND key LIKE ?"
            params.append(f"{prefix}%")
        query += " ORDER BY namespace ASC, key ASC"

        entries: List[Dict[str, Any]] = []
        with self._get_connection(write=False) as conn:
            cur = conn.execute(query, params)
            for row in cur.fetchall():
                entries.append({
                    "namespace": row["namespace"],
                    "key": row["key"],
                    "value": self._deserialize_value(row["value"], row["value_type"]),
                    "value_type": row["value_type"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"]
                })
        return entries

    def delete(self, key: str, namespace: str = "default") -> bool:
        """Deletes a key from specified namespace."""
        if self._backend:
            return self._backend.delete(key, namespace=namespace)

        with self._get_connection(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM memory_kv WHERE namespace = ? AND key = ?",
                (namespace, key)
            )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            deleted = cur.rowcount > 0
        self._mirror_tri_store_delete(lambda m: m.delete(key, namespace=namespace))
        return deleted

    def clear(self, namespace: Optional[str] = None, all_namespaces: bool = False) -> int:
        """Clears entries from namespace or all namespaces."""
        if self._backend:
            return self._backend.clear(namespace=namespace, all_namespaces=all_namespaces)

        with self._get_connection(write=True) as conn:
            if all_namespaces or namespace is None:
                cur = conn.execute("DELETE FROM memory_kv")
            else:
                cur = conn.execute("DELETE FROM memory_kv WHERE namespace = ?", (namespace,))
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            cnt = cur.rowcount
        self._mirror_tri_store_delete(lambda m: m.clear(namespace=namespace, all_namespaces=all_namespaces))
        return cnt

    def remember(
        self,
        event: str,
        details: Any = None,
        namespace: str = "default",
        created_at: Optional[float] = None,
    ) -> int:
        """Appends an episodic memory event with mandatory host tagging."""
        node_id = getattr(self, "local_node_id", resolve_local_node_id())
        raw_host = socket.gethostname()
        clean_ev = event.strip() if isinstance(event, str) else str(event)
        if not (clean_ev.startswith("[Host:") or clean_ev.startswith("[Node:")):
            clean_ev = f"[Host: {node_id}] {clean_ev}"

        if isinstance(details, dict):
            det = dict(details)
            if "source_host" not in det:
                det["source_host"] = node_id
            if "raw_host" not in det:
                det["raw_host"] = raw_host
            clean_det = det
        elif isinstance(details, str):
            if "source_host=" not in details and "source_host:" not in details and "| Node:" not in details:
                clean_det = f"{details} (source_host={node_id}/{raw_host})"
            else:
                clean_det = details
        elif details is None:
            clean_det = f"source_host={node_id} ({raw_host})"
        else:
            clean_det = details

        if self._backend:
            return self._backend.remember(clean_ev, details=clean_det, namespace=namespace)

        now = float(created_at) if created_at is not None else time.time()
        det_str = json.dumps(clean_det, ensure_ascii=False) if isinstance(clean_det, (dict, list)) else (str(clean_det) if clean_det is not None else None)
        with self._get_connection(write=True) as conn:
            cur = conn.execute(
                "INSERT INTO memory_episodes (namespace, event, details, created_at) VALUES (?, ?, ?, ?)",
                (namespace, clean_ev, det_str, now)
            )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            rowid = cur.lastrowid
        self._mirror_manual(lambda m: m.remember(clean_ev, details=clean_det, namespace=namespace, created_at=created_at))
        return rowid

    def remember_milestone(
        self,
        event: str,
        details: Any = None,
        session_id: Optional[str] = None,
        created_at: Optional[float] = None,
    ) -> int:
        """Records or updates a high-watermark milestone in 'milestones' namespace with session idempotency."""
        if self._backend:
            return self._backend.remember_milestone(
                event=event, details=details, session_id=session_id, created_at=created_at
            )

        clean_ev = event.strip() if isinstance(event, str) else str(event)
        if not clean_ev.startswith("📌") and " 📌 " not in clean_ev:
            clean_ev = f"📌 {clean_ev}"

        det_dict: Dict[str, Any] = {}
        if isinstance(details, dict):
            det_dict = dict(details)
        elif isinstance(details, str) and details:
            det_dict = {"notes": details}

        s_short = _normalize_milestone_session_id(session_id)
        if s_short:
            det_dict["session_id"] = s_short

        node_id = getattr(self, "local_node_id", resolve_local_node_id())
        if not (clean_ev.startswith("[Host:") or clean_ev.startswith("[Node:")):
            clean_ev = f"[Host: {node_id}] {clean_ev}"

        det_dict.setdefault("source_host", node_id)
        now = float(created_at) if created_at is not None else time.time()
        det_str = json.dumps(det_dict, ensure_ascii=False) if det_dict else (str(details) if details is not None else None)

        if s_short:
            escaped = s_short.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            p_json_sp = f'%"session_id": "{escaped}"%'
            p_json_nosp = f'%"session_id":"{escaped}"%'
            p_leg_sp = f"%Session {escaped} %"
            p_leg_pipe = f"%Session {escaped}|%"
            p_leg_end = f"%Session {escaped}"
            with self._get_connection(write=True) as conn:
                row = conn.execute(
                    """
                    SELECT id FROM memory_episodes
                    WHERE namespace = 'milestones'
                      AND (
                          details LIKE ? ESCAPE '\\'
                          OR details LIKE ? ESCAPE '\\'
                          OR (
                              details NOT LIKE '%"session_id"%'
                              AND (
                                  details LIKE ? ESCAPE '\\'
                                  OR details LIKE ? ESCAPE '\\'
                                  OR details LIKE ? ESCAPE '\\'
                              )
                          )
                      )
                    """,
                    (p_json_sp, p_json_nosp, p_leg_sp, p_leg_pipe, p_leg_end),
                ).fetchone()
                if row:
                    ep_id = row["id"]
                    conn.execute(
                        "UPDATE memory_episodes SET event = ?, details = ?, created_at = ? WHERE id = ?",
                        (clean_ev, det_str, now, ep_id)
                    )
                    conn.commit()
                    conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                    self._mirror_manual(lambda m: m.remember_milestone(clean_ev, details=det_dict, session_id=session_id, created_at=created_at))
                    return ep_id

        with self._get_connection(write=True) as conn:
            cur = conn.execute(
                "INSERT INTO memory_episodes (namespace, event, details, created_at) VALUES (?, ?, ?, ?)",
                ("milestones", clean_ev, det_str, now)
            )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            rowid = cur.lastrowid
        self._mirror_manual(lambda m: m.remember_milestone(clean_ev, details=det_dict, session_id=session_id, created_at=created_at))
        return rowid

    @classmethod
    def merge_core_db(
        cls,
        manual_db_path: str = DEFAULT_MANUAL_DB_PATH,
        auto_db_path: str = DEFAULT_AUTO_DB_PATH,
        core_db_path: str = DEFAULT_DB_PATH,
    ) -> Dict[str, int]:
        """
        Tri-Store Master-First Merger (Lock-Optimized In-Memory Batching):
        Combines `memory_manual.db` (Authoritative Master Priority) + `memory_auto.db` (Auto-Distilled)
        into `memory.db` (Core DB).
        - Reads source databases into memory BEFORE taking core write lock, holding write lock < 5ms.
        - Keys in `memory_manual.db` always take priority and are never overwritten by `memory_auto.db`.
        - New keys in `memory_auto.db` (not in `memory_manual.db`) are added/updated in `memory.db`.
        - Episodes from both stores are merged without duplicates.
        """
        manual_mem = cls(db_path=manual_db_path)
        auto_mem = cls(db_path=auto_db_path)
        core_mem = cls(db_path=core_db_path)

        stats = {
            "manual_kv_synced": 0,
            "auto_kv_added": 0,
            "manual_kv_protected": 0,
            "episodes_added": 0,
        }

        # Step 1: Read source databases outside of core write lock
        manual_rows = []
        manual_eps = []
        if os.path.exists(manual_db_path):
            with manual_mem._get_connection(write=False) as m_conn:
                manual_rows = m_conn.execute(
                    "SELECT namespace, key, value, value_type, created_at, updated_at FROM memory_kv"
                ).fetchall()
                manual_eps = m_conn.execute(
                    "SELECT namespace, event, details, created_at FROM memory_episodes ORDER BY created_at ASC"
                ).fetchall()

        auto_rows = []
        auto_eps = []
        if os.path.exists(auto_db_path):
            with auto_mem._get_connection(write=False) as a_conn:
                auto_rows = a_conn.execute(
                    "SELECT namespace, key, value, value_type, created_at, updated_at FROM memory_kv"
                ).fetchall()
                auto_eps = a_conn.execute(
                    "SELECT namespace, event, details, created_at FROM memory_episodes ORDER BY created_at ASC"
                ).fetchall()

        # Step 2: Atomic batch write into Core DB with minimal lock hold time
        with core_mem._get_connection(write=True) as c_conn:
            manual_keys = set()
            for r in manual_rows:
                manual_keys.add((r["namespace"], r["key"]))
                c_conn.execute(
                    """
                    INSERT INTO memory_kv (namespace, key, value, value_type, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(namespace, key) DO UPDATE SET
                        value=excluded.value,
                        value_type=excluded.value_type,
                        updated_at=excluded.updated_at
                    """,
                    (r["namespace"], r["key"], r["value"], r["value_type"], r["created_at"], r["updated_at"]),
                )
                stats["manual_kv_synced"] += 1

            for r in auto_rows:
                if (r["namespace"], r["key"]) in manual_keys:
                    stats["manual_kv_protected"] += 1
                    continue
                c_conn.execute(
                    """
                    INSERT INTO memory_kv (namespace, key, value, value_type, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(namespace, key) DO UPDATE SET
                        value=excluded.value,
                        value_type=excluded.value_type,
                        updated_at=excluded.updated_at
                    """,
                    (r["namespace"], r["key"], r["value"], r["value_type"], r["created_at"], r["updated_at"]),
                )
                stats["auto_kv_added"] += 1

            existing_eps = {
                (r["namespace"], r["event"])
                for r in c_conn.execute("SELECT namespace, event FROM memory_episodes")
            }

            for r in manual_eps + auto_eps:
                ep_key = (r["namespace"], r["event"])
                if ep_key not in existing_eps:
                    c_conn.execute(
                        "INSERT INTO memory_episodes (namespace, event, details, created_at) VALUES (?, ?, ?, ?)",
                        (r["namespace"], r["event"], r["details"], r["created_at"]),
                    )
                    existing_eps.add(ep_key)
                    stats["episodes_added"] += 1

            c_conn.commit()
            c_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")

        return stats

    def recall(self, namespace: Optional[str] = None, limit: int = 10) -> List[Dict[str, Any]]:
        """Recalls recent episodic events."""
        if self._backend:
            return self._backend.recall(namespace=namespace, limit=limit)

        query = "SELECT * FROM memory_episodes"
        params: List[Any] = []
        if namespace:
            query += " WHERE namespace = ?"
            params.append(namespace)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        episodes: List[Dict[str, Any]] = []
        with self._get_connection(write=False) as conn:
            cur = conn.execute(query, params)
            for row in cur.fetchall():
                det = row["details"]
                if det:
                    try:
                        det = json.loads(det)
                    except Exception:
                        pass
                episodes.append({
                    "id": row["id"],
                    "namespace": row["namespace"],
                    "event": row["event"],
                    "details": det,
                    "created_at": row["created_at"]
                })
        return episodes

    def _purge_empty_kv(self, conn: sqlite3.Connection, namespace: Optional[str], dry_run: bool) -> List[int]:
        """Identifies and purges empty or invalid KV rows."""
        where_clause = "(TRIM(value) = '' OR value IN ('null', '[]', '{}'))"
        params: List[Any] = []
        if namespace:
            where_clause += " AND namespace = ?"
            params.append(namespace)

        cur = conn.execute(f"SELECT id FROM memory_kv WHERE {where_clause}", params)
        empty_ids = [row["id"] for row in cur.fetchall()]
        if not dry_run and empty_ids:
            placeholders = ",".join("?" * len(empty_ids))
            conn.execute(f"DELETE FROM memory_kv WHERE id IN ({placeholders})", empty_ids)
        return empty_ids

    def _merge_alias_pair(
        self,
        conn: sqlite3.Connection,
        old_row: sqlite3.Row,
        target_row: Optional[sqlite3.Row],
        target_key: str,
        dry_run: bool,
    ) -> Optional[sqlite3.Row]:
        """Merges a single alias row into its canonical target key."""
        if dry_run:
            return old_row
        if target_row is None:
            conn.execute("UPDATE memory_kv SET key = ? WHERE id = ?", (target_key, old_row["id"]))
            cur = conn.execute("SELECT id, namespace, key, value, value_type, updated_at FROM memory_kv WHERE id = ?", (old_row["id"],))
            return cur.fetchone()

        if old_row["updated_at"] > target_row["updated_at"]:
            conn.execute(
                "UPDATE memory_kv SET value = ?, value_type = ?, updated_at = ? WHERE id = ?",
                (old_row["value"], old_row["value_type"], old_row["updated_at"], target_row["id"])
            )
            target_row = old_row
        conn.execute("DELETE FROM memory_kv WHERE id = ?", (old_row["id"],))
        return target_row

    def _consolidate_canonical_aliases(
        self,
        conn: sqlite3.Connection,
        namespace: Optional[str],
        alias_map: Dict[str, str],
        dry_run: bool,
        empty_ids: List[int],
    ) -> int:
        """Consolidates alias keys into canonical target keys."""
        ns_filter = "WHERE namespace = ?" if namespace else ""
        ns_params = [namespace] if namespace else []
        cur = conn.execute(f"SELECT id, namespace, key, value, value_type, updated_at FROM memory_kv {ns_filter}", ns_params)
        all_kv = cur.fetchall()

        by_ns: Dict[str, Dict[str, sqlite3.Row]] = {}
        for row in all_kv:
            if row["id"] not in empty_ids:
                by_ns.setdefault(row["namespace"], {})[row["key"]] = row

        consolidated = 0
        for ns, keys_map in by_ns.items():
            for old_key, target_key in alias_map.items():
                if old_key in keys_map and old_key != target_key:
                    consolidated += 1
                    old_row = keys_map[old_key]
                    target_row = keys_map.get(target_key)
                    updated_target = self._merge_alias_pair(conn, old_row, target_row, target_key, dry_run)
                    keys_map[target_key] = updated_target
                    keys_map.pop(old_key, None)
        return consolidated

    def _deduplicate_episodes(self, conn: sqlite3.Connection, namespace: Optional[str], dry_run: bool) -> int:
        """Deduplicates repetitive episodic memory rows keeping the latest, chunked to prevent SQL variable limits."""
        ep_where = "WHERE namespace = ?" if namespace else ""
        ep_params = [namespace] if namespace else []
        dup_query = f"""
            SELECT id FROM memory_episodes
            {ep_where}
            {"AND" if namespace else "WHERE"} id NOT IN (
                SELECT MAX(id)
                FROM memory_episodes
                {ep_where}
                GROUP BY namespace, event, COALESCE(details, '')
            )
        """
        cur = conn.execute(dup_query, ep_params + ep_params)
        dup_ids = [row["id"] for row in cur.fetchall()]
        if not dry_run and dup_ids:
            # Chunk deletions in batches of 500 to stay well under SQLite parameter limits
            for i in range(0, len(dup_ids), 500):
                chunk = dup_ids[i:i + 500]
                placeholders = ",".join("?" * len(chunk))
                conn.execute(f"DELETE FROM memory_episodes WHERE id IN ({placeholders})", chunk)
        return len(dup_ids)

    def _vacuum_and_optimize(self) -> bool:
        """Executes VACUUM and PRAGMA optimize on SQLite database."""
        vac_conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        try:
            vac_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            vac_conn.execute("PRAGMA optimize;")
            vac_conn.execute("VACUUM;")
            return True
        finally:
            vac_conn.close()

    def groom(
        self,
        dry_run: bool = False,
        namespace: Optional[str] = None,
        aliases: Optional[Dict[str, str]] = None,
        max_episodes: int = 2000,
    ) -> Dict[str, Any]:
        """Grooms and optimizes memory store:
        1. Purge empty, "null", "[]", "{}" or whitespace values in memory_kv.
        2. Canonical alias key consolidation via DEFAULT_CANONICAL_ALIASES.
        3. Episodic memory deduplication (keeps latest record).
        4. Prune oldest episodes beyond max_episodes limit.
        5. PRAGMA optimize & VACUUM (if dry_run is False).
        """
        if self._backend:
            return self._backend.groom(dry_run=dry_run, namespace=namespace, aliases=aliases)

        alias_map = aliases if aliases is not None else DEFAULT_CANONICAL_ALIASES
        res: Dict[str, Any] = {
            "dry_run": dry_run,
            "namespace": namespace,
            "purged_empty_kv": 0,
            "consolidated_aliases": 0,
            "purged_duplicate_episodes": 0,
            "pruned_old_episodes": 0,
            "vacuumed": False
        }

        with self._get_connection(write=True) as conn:
            empty_ids = self._purge_empty_kv(conn, namespace, dry_run)
            res["purged_empty_kv"] = len(empty_ids)
            res["consolidated_aliases"] = self._consolidate_canonical_aliases(conn, namespace, alias_map, dry_run, empty_ids)
            res["purged_duplicate_episodes"] = self._deduplicate_episodes(conn, namespace, dry_run)

            # Prune oldest episodes beyond max_episodes limit (protect milestones and architecture)
            if not dry_run and max_episodes > 0:
                cur_cnt = conn.execute(
                    "SELECT COUNT(*) as cnt FROM memory_episodes WHERE namespace NOT IN ('milestones', 'architecture')"
                ).fetchone()["cnt"]
                if cur_cnt > max_episodes:
                    excess = cur_cnt - max_episodes
                    conn.execute(
                        "DELETE FROM memory_episodes WHERE id IN ("
                        "SELECT id FROM memory_episodes WHERE namespace NOT IN ('milestones', 'architecture') "
                        "ORDER BY id ASC LIMIT ?)",
                        (excess,)
                    )
                    res["pruned_old_episodes"] = excess

            if not dry_run:
                conn.commit()

        if not dry_run:
            res["vacuumed"] = self._vacuum_and_optimize()

        return res

    def replay_outbox(self, max_entries: Optional[int] = None) -> Dict[str, Any]:
        """Replays queued offline outbox entries to central memory.
        If CATALYST_MEMORY_REMOTE is active, delegates to RemoteMemoryBackend.
        In local mode, replays local outbox entries directly into SQLite preserving original timestamps.
        """
        if self._backend:
            return self._backend.replay_outbox(max_entries=max_entries)

        outbox_file = DEFAULT_OUTBOX_PATH
        if not os.path.exists(outbox_file) or os.path.getsize(outbox_file) == 0:
            return {"success": True, "replayed": 0, "remaining": 0, "message": "Outbox is empty"}

        try:
            with open(outbox_file, "r", encoding="utf-8") as f:
                lines = [line.strip() for line in f if line.strip()]
        except Exception as e:
            return {"success": False, "replayed": 0, "error": f"Failed to read outbox: {e}"}

        if not lines:
            return {"success": True, "replayed": 0, "remaining": 0, "message": "Outbox is empty"}

        replayed = 0
        failed_idx = None
        limit = max_entries or len(lines)

        for i, line in enumerate(lines[:limit]):
            try:
                entry = json.loads(line)
                action = entry.get("action")
                ts = entry.get("timestamp")
                if action == "set":
                    ok = self.set(entry["key"], entry["value"], namespace=entry.get("namespace", "default"), updated_at=ts)
                    if not ok:
                        failed_idx = i
                        break
                elif action == "add_episode":
                    eid = self.remember(entry["event"], details=entry.get("details"), namespace=entry.get("namespace", "default"), created_at=ts)
                    if eid < 0:
                        failed_idx = i
                        break
                replayed += 1
            except Exception:
                failed_idx = i
                break

        remaining_lines = lines[replayed:]
        try:
            with open(outbox_file, "w", encoding="utf-8") as f:
                if remaining_lines:
                    f.write("\n".join(remaining_lines) + "\n")
        except Exception as e:
            sys.stderr.write(f"[WARNING] Failed to update outbox file: {e}\n")

        return {
            "success": failed_idx is None,
            "replayed": replayed,
            "remaining": len(remaining_lines),
        }

    def export_all_payload(self) -> Dict[str, Any]:
        """Exports all local KV and episodic records as a portable dictionary."""
        if self._backend:
            raise RuntimeError("export_all_payload is only supported in local SQLite mode")

        node_id = getattr(self, "local_node_id", resolve_local_node_id())
        with self._get_connection(write=False) as conn:
            kv_rows = conn.execute(
                "SELECT namespace, key, value, value_type, created_at, updated_at FROM memory_kv ORDER BY namespace, key"
            ).fetchall()
            ep_rows = conn.execute(
                "SELECT namespace, event, details, created_at FROM memory_episodes ORDER BY id ASC"
            ).fetchall()

        return {
            "node_id": node_id,
            "hostname": socket.gethostname(),
            "exported_at": time.time(),
            "kv": [
                {
                    "namespace": r["namespace"],
                    "key": r["key"],
                    "value": r["value"],
                    "value_type": r["value_type"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in kv_rows
            ],
            "episodes": [
                {
                    "namespace": r["namespace"],
                    "event": r["event"],
                    "details": r["details"],
                    "created_at": r["created_at"],
                }
                for r in ep_rows
            ],
        }

    def merge_payload(self, payload: Dict[str, Any], source_label: str = "") -> Dict[str, Any]:
        """Merges remote KV and episodic records into the local database."""
        if self._backend:
            raise RuntimeError("merge_payload is only supported in local SQLite mode")

        source_node = payload.get("node_id") or source_label or "remote"
        raw_kv = payload.get("kv", [])
        raw_episodes = payload.get("episodes", [])

        kv_inserted = 0
        kv_updated = 0
        kv_skipped = 0
        ep_inserted = 0
        ep_skipped = 0

        with self._get_connection(write=True) as conn:
            # 1. Merge KV items
            for item in raw_kv:
                ns = item.get("namespace", "default")
                k = item.get("key")
                if not k:
                    continue
                v_raw = item.get("value")
                v_type = item.get("value_type")
                if v_type is None:
                    v_str, v_type = self._serialize_value(v_raw)
                else:
                    v_str = str(v_raw) if v_raw is not None else ""
                c_at = float(item.get("created_at", time.time()))
                u_at = float(item.get("updated_at", c_at))

                row = conn.execute(
                    "SELECT updated_at FROM memory_kv WHERE namespace = ? AND key = ?",
                    (ns, k)
                ).fetchone()

                if row is None:
                    conn.execute(
                        "INSERT INTO memory_kv (namespace, key, value, value_type, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (ns, k, v_str, v_type, c_at, u_at)
                    )
                    kv_inserted += 1
                elif u_at > float(row["updated_at"]):
                    conn.execute(
                        "UPDATE memory_kv SET value = ?, value_type = ?, updated_at = ? WHERE namespace = ? AND key = ?",
                        (v_str, v_type, u_at, ns, k)
                    )
                    kv_updated += 1
                else:
                    kv_skipped += 1

            # 2. Merge Episodes
            for ep in raw_episodes:
                ns = ep.get("namespace", "default")
                ev = ep.get("event", "").strip()
                if not ev:
                    continue
                det = ep.get("details")
                det_str = json.dumps(det, ensure_ascii=False) if isinstance(det, (dict, list)) else (str(det) if det is not None else None)
                c_at = float(ep.get("created_at", time.time()))

                # Ensure host tag
                if not (ev.startswith("[Host:") or ev.startswith("[Node:")):
                    ev = f"[Host: {source_node}] {ev}"

                # Dedup check
                existing = conn.execute(
                    "SELECT id FROM memory_episodes WHERE (namespace = ? AND event = ? AND (details = ? OR (details IS NULL AND ? IS NULL))) OR (created_at = ? AND event = ?)",
                    (ns, ev, det_str, det_str, c_at, ev)
                ).fetchone()

                if existing is not None:
                    ep_skipped += 1
                else:
                    conn.execute(
                        "INSERT INTO memory_episodes (namespace, event, details, created_at) VALUES (?, ?, ?, ?)",
                        (ns, ev, det_str, c_at)
                    )
                    ep_inserted += 1

            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")

        return {
            "source": source_node,
            "kv_inserted": kv_inserted,
            "kv_updated": kv_updated,
            "kv_skipped": kv_skipped,
            "episodes_inserted": ep_inserted,
            "episodes_skipped": ep_skipped,
        }

    def pull_from_remote(self, remote_host: str) -> Dict[str, Any]:
        """Pulls all memory records from remote host via SSH and merges into local DB."""
        if remote_host in ("direct", "local_test"):
            payload = self.export_all_payload()
            stats = self.merge_payload(payload, source_label=remote_host)
            return {"success": True, "remote_host": remote_host, "stats": stats}

        script_path = os.path.expanduser("~/.gemini/scripts/catalyst/agent_memory.py")
        cmd = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=accept-new",
            remote_host,
            f"python3 {script_path} export-json"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise RuntimeError(f"Failed to pull from {remote_host}: {res.stderr.strip() or res.returncode}")

        try:
            payload = json.loads(res.stdout)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"Invalid JSON response from {remote_host}: {e} (output: {res.stdout[:200]})")

        stats = self.merge_payload(payload, source_label=remote_host)
        return {"success": True, "remote_host": remote_host, "stats": stats}

    def push_to_remote(self, remote_host: str) -> Dict[str, Any]:
        """Pushes local memory records to remote host via SSH and merges there."""
        payload = self.export_all_payload()
        if remote_host in ("direct", "local_test"):
            stats = self.merge_payload(payload, source_label="push_test")
            return {"success": True, "remote_host": remote_host, "stats": stats}

        script_path = os.path.expanduser("~/.gemini/scripts/catalyst/agent_memory.py")
        cmd = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=accept-new",
            remote_host,
            f"python3 {script_path} import-json"
        ]
        req_data = json.dumps(payload, ensure_ascii=False)
        res = subprocess.run(cmd, input=req_data, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise RuntimeError(f"Failed to push to {remote_host}: {res.stderr.strip() or res.returncode}")

        try:
            stats = json.loads(res.stdout.strip())
        except json.JSONDecodeError as e:
            raise RuntimeError(f"Invalid response from {remote_host}: {e} (output: {res.stdout[:200]})")

        return {"success": True, "remote_host": remote_host, "stats": stats}


def main():
    parser = argparse.ArgumentParser(
        description="Agent Memory Store (Project Catalyst Phase 2 & Phase 4 Single-Writer)"
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Custom path to memory SQLite database (forces local SQLite mode)"
    )
    parser.add_argument(
        "--remote",
        default=None,
        help="Remote SSH host alias for single-writer RPC (e.g. 'raylab-server' or 'localhost')"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # set <key> <value> [--namespace <ns>]
    p_set = subparsers.add_parser("set", help="Set key-value pair")
    p_set.add_argument("key", help="Key name")
    p_set.add_argument("value", help="Value (string or JSON string)")
    p_set.add_argument("-n", "--namespace", default="default", help="Namespace (default: 'default')")

    # get <key> [--namespace <ns>] [--json] [--default <val>]
    p_get = subparsers.add_parser("get", help="Get value by key")
    p_get.add_argument("key", help="Key name")
    p_get.add_argument("-n", "--namespace", default="default", help="Namespace (default: 'default')")
    p_get.add_argument("--json", action="store_true", help="Output full metadata as JSON")
    p_get.add_argument("--default", default=None, help="Default value if key not found")

    # list [--namespace <ns>] [--prefix <prefix>] [--json]
    p_list = subparsers.add_parser("list", help="List keys and values")
    p_list.add_argument("-n", "--namespace", default=None, help="Optional namespace filter")
    p_list.add_argument("-p", "--prefix", default=None, help="Filter keys starting with prefix")
    p_list.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    # delete <key> [--namespace <ns>]
    p_del = subparsers.add_parser("delete", help="Delete key")
    p_del.add_argument("key", help="Key name")
    p_del.add_argument("-n", "--namespace", default="default", help="Namespace (default: 'default')")

    # clear [--namespace <ns>] [--all]
    p_clear = subparsers.add_parser("clear", help="Clear keys")
    p_clear.add_argument("-n", "--namespace", default=None, help="Namespace to clear")
    p_clear.add_argument("--all", action="store_true", help="Clear all namespaces")

    # remember <event> [--details <details>] [--namespace <ns>]
    p_rem = subparsers.add_parser("remember", help="Record episodic event")
    p_rem.add_argument("event", help="Event description")
    p_rem.add_argument("-d", "--details", default=None, help="Event details (string or JSON)")
    p_rem.add_argument("-n", "--namespace", default="default", help="Namespace")

    # recall [--namespace <ns>] [--limit <limit>] [--json]
    p_rec = subparsers.add_parser("recall", help="Recall episodic events")
    p_rec.add_argument("-n", "--namespace", default=None, help="Namespace (default: all)")
    p_rec.add_argument("-l", "--limit", type=int, default=10, help="Number of records to recall")
    p_rec.add_argument("--json", action="store_true", help="Output JSON")

    # milestone <event> [-d/--details <details>] [-s/--session-id <session_id>]
    p_ms = subparsers.add_parser("milestone", help="Record a high-watermark milestone in 'milestones' namespace")
    p_ms.add_argument("event", help="Milestone description (diary-style highlight)")
    p_ms.add_argument("-d", "--details", default=None, help="Milestone details or notes")
    p_ms.add_argument("-s", "--session-id", default=None, help="Session ID for idempotency")

    # milestones [-l/--limit <limit>] [--json]
    p_mss = subparsers.add_parser("milestones", help="View RayLab milestone history (high-watermark diary)")
    p_mss.add_argument("-l", "--limit", type=int, default=20, help="Number of milestones to recall (default: 20)")
    p_mss.add_argument("--json", action="store_true", help="Output JSON")

    # groom [-n/--namespace <ns>] [--dry-run] [--json]
    p_groom = subparsers.add_parser("groom", help="Groom and optimize memory database")
    p_groom.add_argument("-n", "--namespace", default=None, help="Namespace to groom (default: all)")
    p_groom.add_argument("--dry-run", action="store_true", help="Report without making changes")
    p_groom.add_argument("--json", action="store_true", help="Output JSON")

    # replay-outbox [--json]
    p_replay = subparsers.add_parser("replay-outbox", help="Replay queued offline outbox entries to remote central memory")
    p_replay.add_argument("--json", action="store_true", help="Output JSON")

    # export-json [-o/--output <file>]
    p_exp = subparsers.add_parser("export-json", help="Export all KV and episodic records as JSON")
    p_exp.add_argument("-o", "--output", default=None, help="Output file path (default: stdout)")

    # import-json [-f/--file <file>]
    p_imp = subparsers.add_parser("import-json", help="Import and merge JSON memory payload")
    p_imp.add_argument("-f", "--file", default=None, help="Input JSON file (default: stdin)")

    # pull <remote_host>
    p_pull = subparsers.add_parser("pull", help="Pull memory records from remote host via SSH")
    p_pull.add_argument("remote_host", help="Remote SSH host alias (e.g. 'raylab-server', 'raylab-tablet')")

    # push <remote_host>
    p_push = subparsers.add_parser("push", help="Push local memory records to remote host via SSH")
    p_push.add_argument("remote_host", help="Remote SSH host alias (e.g. 'raylab-server', 'raylab-tablet')")

    # node-id
    p_nid = subparsers.add_parser("node-id", help="Print canonical RayLab node identifier")

    # merge-core [--json]
    p_mcore = subparsers.add_parser("merge-core", help="Merge memory_manual.db (Master) + memory_auto.db (Auto) into memory.db (Core)")
    p_mcore.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args()
    mem = AgentMemory(db_path=args.db_path, remote_host=args.remote)

    if args.command == "set":
        ok = mem.set(args.key, args.value, namespace=args.namespace)
        if ok:
            print(f"[OK] Set '{args.key}' in namespace '{args.namespace}'")
        else:
            print(f"[Queued] Offline outbox queued '{args.key}' for namespace '{args.namespace}'")

    elif args.command == "get":
        if args.json:
            meta = mem.get_meta(args.key, namespace=args.namespace)
            if meta is None:
                if args.default is not None:
                    print(json.dumps({"key": args.key, "namespace": args.namespace, "value": args.default}))
                    sys.exit(0)
                print(json.dumps({"error": "KeyNotFound", "key": args.key, "namespace": args.namespace}))
                sys.exit(1)
            print(json.dumps(meta, indent=2))
        else:
            val = mem.get(args.key, namespace=args.namespace, default=args.default)
            if val is None and args.default is None:
                print(f"[Error] Key '{args.key}' not found in namespace '{args.namespace}'", file=sys.stderr)
                sys.exit(1)
            if isinstance(val, (dict, list)):
                print(json.dumps(val, indent=2, ensure_ascii=False))
            else:
                print(val)

    elif args.command == "list":
        if args.json:
            entries = mem.list_entries(namespace=args.namespace, prefix=args.prefix)
            print(json.dumps(entries, indent=2, ensure_ascii=False))
        else:
            res = mem.list(namespace=args.namespace, prefix=args.prefix)
            if not res:
                print("(empty)")
            else:
                if args.namespace:
                    for k, v in res.items():
                        print(f"{k} = {json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}")
                else:
                    for ns, kvs in res.items():
                        print(f"[{ns}]")
                        for k, v in kvs.items():
                            print(f"  {k} = {json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}")

    elif args.command == "delete":
        deleted = mem.delete(args.key, namespace=args.namespace)
        if deleted:
            print(f"[OK] Deleted '{args.key}' from namespace '{args.namespace}'")
        else:
            print(f"[Warning] Key '{args.key}' did not exist in namespace '{args.namespace}'", file=sys.stderr)

    elif args.command == "clear":
        count = mem.clear(namespace=args.namespace, all_namespaces=args.all)
        target_str = "all namespaces" if args.all or args.namespace is None else f"namespace '{args.namespace}'"
        print(f"[OK] Cleared {count} entries from {target_str}")

    elif args.command == "remember":
        eid = mem.remember(args.event, details=args.details, namespace=args.namespace)
        if eid >= 0:
            print(f"[OK] Event #{eid} recorded in namespace '{args.namespace}'")
        else:
            print(f"[Queued] Event queued to offline outbox in namespace '{args.namespace}'")

    elif args.command == "recall":
        events = mem.recall(namespace=args.namespace, limit=args.limit)
        if args.json:
            print(json.dumps(events, indent=2, ensure_ascii=False))
        else:
            if not events:
                print("(no events)")
            else:
                for ev in events:
                    t_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev["created_at"]))
                    det_str = f" | Details: {json.dumps(ev['details'], ensure_ascii=False)}" if ev.get("details") else ""
                    ns_tag = f"({ev.get('namespace', 'default')}) " if not args.namespace else ""
                    print(f"[{t_str}] (id:{ev['id']}) {ns_tag}{ev['event']}{det_str}")

    elif args.command == "milestone":
        eid = mem.remember_milestone(args.event, details=args.details, session_id=args.session_id)
        if eid >= 0:
            print(f"[OK] Milestone #{eid} recorded in 'milestones' namespace")
        else:
            print("[Queued] Milestone queued to offline outbox")

    elif args.command == "milestones":
        events = mem.recall(namespace="milestones", limit=args.limit)
        if args.json:
            print(json.dumps(events, indent=2, ensure_ascii=False))
        else:
            if not events:
                print("📖 (no milestones recorded yet)")
            else:
                print(f"📖 === RayLab Milestones History (Latest {len(events)}) ===")
                for ev in events:
                    t_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev["created_at"]))
                    det_str = f" | Details: {json.dumps(ev['details'], ensure_ascii=False)}" if ev.get("details") else ""
                    print(f"[{t_str}] (id:{ev['id']}) {ev['event']}{det_str}")

    elif args.command == "groom":
        res = mem.groom(dry_run=args.dry_run, namespace=args.namespace)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            mode_str = "[DRY-RUN] " if res.get("dry_run") else ""
            ns_str = f" in namespace '{res.get('namespace')}'" if res.get("namespace") else " across all namespaces"
            print(f"{mode_str}Memory groom complete{ns_str}:")
            print(f"  • Empty KV records purged: {res.get('purged_empty_kv', 0)}")
            print(f"  • Alias keys consolidated: {res.get('consolidated_aliases', 0)}")
            print(f"  • Duplicate episodic events purged: {res.get('purged_duplicate_episodes', 0)}")
            print(f"  • SQLite VACUUM & Optimize: {'Yes' if res.get('vacuumed') else 'Skipped'}")

    elif args.command == "replay-outbox":
        res = mem.replay_outbox()
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            if res.get("success"):
                print(f"[OK] Replay outbox complete: {res.get('replayed', 0)} entries replayed, {res.get('remaining', 0)} remaining.")
            else:
                print(f"[Warning] Replay outbox incomplete: {res.get('replayed', 0)} replayed, {res.get('remaining', 0)} remaining. Error: {res.get('error')}", file=sys.stderr)

    elif args.command == "export-json":
        data = mem.export_all_payload()
        out_str = json.dumps(data, indent=2, ensure_ascii=False)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(out_str + "\n")
        else:
            print(out_str)

    elif args.command == "import-json":
        if args.file:
            with open(args.file, "r", encoding="utf-8") as f:
                payload = json.load(f)
        else:
            payload = json.loads(sys.stdin.read().strip())
        stats = mem.merge_payload(payload)
        print(json.dumps(stats, indent=2, ensure_ascii=False))

    elif args.command == "pull":
        try:
            res = mem.pull_from_remote(args.remote_host)
            print(json.dumps(res, indent=2, ensure_ascii=False))
        except Exception as e:
            print(f"[Error] Failed to pull from {args.remote_host}: {e}", file=sys.stderr)
            sys.exit(1)

    elif args.command == "push":
        try:
            res = mem.push_to_remote(args.remote_host)
            print(json.dumps(res, indent=2, ensure_ascii=False))
        except Exception as e:
            print(f"[Error] Failed to push to {args.remote_host}: {e}", file=sys.stderr)
            sys.exit(1)

    elif args.command == "node-id":
        print(resolve_local_node_id())

    elif args.command == "merge-core":
        stats = AgentMemory.merge_core_db()
        if args.json:
            print(json.dumps(stats, indent=2, ensure_ascii=False))
        else:
            print("[OK] Merged memory_manual.db + memory_auto.db -> memory.db (Core):")
            print(f"  • Manual keys synced    : {stats['manual_kv_synced']}")
            print(f"  • Auto keys added       : {stats['auto_kv_added']}")
            print(f"  • Manual keys protected : {stats['manual_kv_protected']}")
            print(f"  • New episodes added    : {stats['episodes_added']}")


if __name__ == "__main__":
    main()
