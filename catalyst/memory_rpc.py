#!/usr/bin/env python3
"""
memory_rpc.py - Lightweight JSON-over-stdin/stdout RPC Server for Catalyst Central Memory.
Enables Single-Writer Architecture: remote nodes (Tablet, Windows PC) invoke memory
operations securely over SSH without concurrent SQLite database corruption.
"""

import json
import os
import sys
import time
from typing import Any, Dict

# Ensure local script directory is in sys.path
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from agent_memory import AgentMemory


def handle_request(req: Dict[str, Any], mem: AgentMemory) -> Dict[str, Any]:
    action = req.get("action")
    if not action:
        raise ValueError("Missing 'action' in RPC request payload")

    if action == "ping":
        return {
            "pong": True,
            "timestamp": time.time(),
            "host": os.uname().nodename,
            "db_path": mem.db_path,
        }

    elif action == "get":
        key = req.get("key")
        if not key:
            raise ValueError("Missing 'key' for action 'get'")
        namespace = req.get("namespace", "default")
        default_val = req.get("default", None)
        meta = req.get("meta", False)
        if meta:
            return mem.get_meta(key, namespace=namespace)
        else:
            return mem.get(key, namespace=namespace, default=default_val)

    elif action == "set":
        key = req.get("key")
        if not key:
            raise ValueError("Missing 'key' for action 'set'")
        value = req.get("value")
        namespace = req.get("namespace", "default")
        success = mem.set(key, value, namespace=namespace)
        return {
            "success": success,
            "key": key,
            "namespace": namespace,
        }

    elif action == "delete":
        key = req.get("key")
        if not key:
            raise ValueError("Missing 'key' for action 'delete'")
        namespace = req.get("namespace", "default")
        deleted = mem.delete(key, namespace=namespace)
        return {
            "deleted": deleted,
            "key": key,
            "namespace": namespace,
        }

    elif action == "search":
        query = req.get("query", "")
        namespace = req.get("namespace", None)
        entries = mem.list_entries(namespace=namespace)
        if query:
            q = query.lower()
            kv_matches = [
                e for e in entries
                if q in e["key"].lower() or q in str(e["value"]).lower()
            ]
            episodes = mem.recall(namespace=namespace, limit=req.get("limit", 50))
            ep_matches = [
                ep for ep in episodes
                if q in ep["event"].lower() or q in str(ep.get("details", "")).lower()
            ]
            ep_matches.sort(key=lambda x: 0 if x.get("namespace") == "milestones" else 1)
            return {
                "kv": kv_matches,
                "episodes": ep_matches,
            }
        return {
            "kv": entries,
            "episodes": mem.recall(namespace=namespace, limit=req.get("limit", 50)),
        }

    elif action == "list_namespaces":
        with mem._get_connection() as conn:
            cur = conn.execute(
                "SELECT DISTINCT namespace FROM memory_kv UNION SELECT DISTINCT namespace FROM memory_episodes ORDER BY namespace"
            )
            return [row[0] for row in cur.fetchall()]

    elif action == "list":
        namespace = req.get("namespace", None)
        prefix = req.get("prefix", None)
        return mem.list(namespace=namespace, prefix=prefix)

    elif action == "list_entries":
        namespace = req.get("namespace", None)
        prefix = req.get("prefix", None)
        return mem.list_entries(namespace=namespace, prefix=prefix)

    elif action == "clear":
        namespace = req.get("namespace", None)
        all_ns = req.get("all", False)
        count = mem.clear(namespace=namespace, all_namespaces=all_ns)
        return {"cleared": count, "namespace": namespace, "all": all_ns}

    elif action == "add_episode":
        event = req.get("event")
        if not event:
            raise ValueError("Missing 'event' for action 'add_episode'")
        details = req.get("details", None)
        namespace = req.get("namespace", "default")
        eid = mem.remember(event, details=details, namespace=namespace)
        return {
            "id": eid,
            "event": event,
            "namespace": namespace,
        }

    elif action == "add_milestone":
        event = req.get("event")
        if not event:
            raise ValueError("Missing 'event' for action 'add_milestone'")
        details = req.get("details", None)
        session_id = req.get("session_id", None)
        eid = mem.remember_milestone(event, details=details, session_id=session_id)
        return {
            "id": eid,
            "event": event,
            "namespace": "milestones",
        }

    elif action == "get_recent_episodes":
        namespace = req.get("namespace", None)
        limit = req.get("limit", 10)
        return mem.recall(namespace=namespace, limit=limit)

    elif action == "search_episodes":
        query = req.get("query", "")
        namespace = req.get("namespace", None)
        limit = req.get("limit", 50)
        episodes = mem.recall(namespace=namespace, limit=limit)
        if query:
            q = query.lower()
            res = [
                ep for ep in episodes
                if q in ep["event"].lower() or q in str(ep.get("details", "")).lower()
            ]
            res.sort(key=lambda x: 0 if x.get("namespace") == "milestones" else 1)
            return res
        return episodes

    elif action == "groom":
        dry_run = req.get("dry_run", False)
        namespace = req.get("namespace", None)
        return mem.groom(dry_run=dry_run, namespace=namespace)

    else:
        raise ValueError(f"Unsupported action: '{action}'")


def main():
    try:
        raw_in = sys.stdin.read().strip()
        if not raw_in:
            response = {"ok": False, "error": "Empty request on stdin"}
            print(json.dumps(response, ensure_ascii=False))
            return

        req = json.loads(raw_in)
        db_path = req.get("db_path", None)
        mem = AgentMemory(db_path=db_path)

        result = handle_request(req, mem)
        response = {"ok": True, "result": result}
    except Exception as e:
        response = {
            "ok": False,
            "error": str(e),
            "error_type": type(e).__name__,
        }

    print(json.dumps(response, ensure_ascii=False))


if __name__ == "__main__":
    main()
