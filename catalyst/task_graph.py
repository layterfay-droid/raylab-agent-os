#!/usr/bin/env python3
"""
task_graph.py - Task State Machine & Milestone Tracker (The Mission HUD).
Part of Project Catalyst (Phase 4).

Persistent SQLite-backed DAG task state machine with strict dependency enforcement,
cycle detection, and visual ASCII/Markdown Mission HUD reports.
"""

import argparse
from contextlib import contextmanager
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

DEFAULT_TASKS_DIR = os.path.expanduser("~/.gemini/scripts/catalyst/data/tasks")
DEFAULT_DB_PATH = os.path.join(DEFAULT_TASKS_DIR, "catalyst_tasks.db")

VALID_STATUSES = {"pending", "in_progress", "done", "blocked", "failed", "cancelled"}

STATUS_BADGES = {
    "done": "✅ DONE",
    "in_progress": "⏳ IN_PROGRESS",
    "pending": "⏸️ PENDING",
    "blocked": "🚫 BLOCKED",
    "failed": "❌ FAILED",
    "cancelled": "⚪ CANCELLED",
}


class TaskGraphError(Exception):
    """Base exception for task graph errors."""
    pass


class DependencyCycleError(TaskGraphError):
    """Raised when a dependency cycle is detected."""
    pass


class DependencyUnmetError(TaskGraphError):
    """Raised when dependencies are not met for a task transition."""
    pass


class TaskGraph:
    """Persistent SQLite-backed DAG Task Graph and State Machine."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.environ.get("CATALYST_TASKS_DB", DEFAULT_DB_PATH)
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._init_db()

    @contextmanager
    def _get_conn(self) -> Iterator[sqlite3.Connection]:
        """Context manager guaranteeing transaction commit/rollback AND connection.close()."""
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 15000;")
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS projects (
                    name TEXT PRIMARY KEY,
                    description TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT NOT NULL,
                    project TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'done', 'blocked', 'failed', 'cancelled')),
                    dependencies TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    meta TEXT DEFAULT '{}',
                    PRIMARY KEY (id, project)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);")

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def create_project(self, name: str, description: str = "") -> bool:
        """Creates a new project record."""
        now = self._now()
        with self._get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO projects (name, description, created_at) VALUES (?, ?, ?)",
                (name, description, now),
            )
        return True

    def list_projects(self) -> List[Dict[str, Any]]:
        """Returns list of registered projects and their stats."""
        with self._get_conn() as conn:
            projects = conn.execute("SELECT * FROM projects ORDER BY name ASC").fetchall()
            result = []
            for p in projects:
                p_name = p["name"]
                counts = conn.execute(
                    "SELECT status, COUNT(*) as count FROM tasks WHERE project = ? GROUP BY status",
                    (p_name,),
                ).fetchall()
                stat_map = {c["status"]: c["count"] for c in counts}
                total = sum(stat_map.values())
                done = stat_map.get("done", 0)
                pct = round((done / total * 100) if total > 0 else 0.0, 1)
                result.append({
                    "name": p_name,
                    "description": p["description"],
                    "created_at": p["created_at"],
                    "total_tasks": total,
                    "done_tasks": done,
                    "completion_pct": pct,
                })
            return result

    def get_task(self, task_id: str, project: str = "default") -> Optional[Dict[str, Any]]:
        """Retrieves a single task by ID."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ? AND project = ?",
                (task_id, project),
            ).fetchone()
            if not row:
                return None
            return {
                "id": row["id"],
                "project": row["project"],
                "title": row["title"],
                "description": row["description"],
                "status": row["status"],
                "dependencies": json.loads(row["dependencies"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "meta": json.loads(row["meta"] or "{}"),
            }

    def list_tasks(self, project: str = "default") -> List[Dict[str, Any]]:
        """Returns all tasks for a project."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE project = ? ORDER BY rowid ASC",
                (project,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "project": r["project"],
                    "title": r["title"],
                    "description": r["description"],
                    "status": r["status"],
                    "dependencies": json.loads(r["dependencies"]),
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                    "meta": json.loads(r["meta"] or "{}"),
                }
                for r in rows
            ]

    def _check_cycle(self, task_id: str, deps: List[str], project: str) -> None:
        """Ensures that adding dependencies does not create a cycle."""
        all_tasks = {t["id"]: t for t in self.list_tasks(project=project)}
        
        # Build adjacency graph
        adj: Dict[str, List[str]] = {t_id: list(t["dependencies"]) for t_id, t in all_tasks.items()}
        adj[task_id] = list(deps)

        visited: Set[str] = set()
        rec_stack: Set[str] = set()

        def dfs(node: str) -> bool:
            visited.add(node)
            rec_stack.add(node)
            for neighbor in adj.get(node, []):
                if neighbor not in visited:
                    if dfs(neighbor):
                        return True
                elif neighbor in rec_stack:
                    return True
            rec_stack.remove(node)
            return False

        for node in adj:
            if node not in visited:
                if dfs(node):
                    raise DependencyCycleError(f"Circular dependency detected involving task '{node}'.")

    def add_task(
        self,
        task_id: str,
        title: str,
        description: str = "",
        depends_on: Optional[List[str]] = None,
        project: str = "default",
        status: str = "pending",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Creates or adds a task to the graph."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: '{status}'. Must be one of {VALID_STATUSES}")

        deps = depends_on or []
        # Ensure project exists
        self.create_project(project)

        # Check for dependency cycle
        self._check_cycle(task_id, deps, project)

        now = self._now()
        meta_json = json.dumps(meta or {})
        deps_json = json.dumps(deps)

        with self._get_conn() as conn:
            conn.execute("""
                INSERT INTO tasks (id, project, title, description, status, dependencies, created_at, updated_at, meta)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id, project) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    status = excluded.status,
                    dependencies = excluded.dependencies,
                    updated_at = excluded.updated_at,
                    meta = excluded.meta
            """, (task_id, project, title, description, status, deps_json, now, now, meta_json))

        return self.get_task(task_id, project=project)  # type: ignore

    def update_task(
        self,
        task_id: str,
        status: Optional[str] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        depends_on: Optional[List[str]] = None,
        project: str = "default",
        force: bool = False,
    ) -> Dict[str, Any]:
        """Updates task status or properties with dependency validation."""
        existing = self.get_task(task_id, project=project)
        if not existing:
            raise TaskGraphError(f"Task '{task_id}' not found in project '{project}'.")

        new_status = status or existing["status"]
        if new_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: '{new_status}'")

        new_deps = depends_on if depends_on is not None else existing["dependencies"]
        if depends_on is not None:
            self._check_cycle(task_id, new_deps, project)

        # Validate dependencies if transitioning to in_progress or done
        if new_status in ("in_progress", "done") and not force:
            unmet = self._get_unmet_dependencies(task_id, new_deps, project)
            if unmet:
                if not force:
                    # Update status to blocked automatically
                    new_status = "blocked"
                    with self._get_conn() as conn:
                        conn.execute(
                            "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ? AND project = ?",
                            ("blocked", self._now(), task_id, project),
                        )
                    raise DependencyUnmetError(
                        f"Cannot set '{task_id}' to '{status}'. Unmet dependencies: {unmet}"
                    )

        now = self._now()
        new_title = title if title is not None else existing["title"]
        new_desc = description if description is not None else existing["description"]

        with self._get_conn() as conn:
            conn.execute("""
                UPDATE tasks
                SET status = ?, title = ?, description = ?, dependencies = ?, updated_at = ?
                WHERE id = ? AND project = ?
            """, (new_status, new_title, new_desc, json.dumps(new_deps), now, task_id, project))

        return self.get_task(task_id, project=project)  # type: ignore

    def _get_unmet_dependencies(self, task_id: str, deps: List[str], project: str) -> List[str]:
        """Returns list of dependency task IDs that are not 'done'."""
        if not deps:
            return []
        all_tasks = {t["id"]: t for t in self.list_tasks(project=project)}
        unmet = []
        for d in deps:
            if d not in all_tasks or all_tasks[d]["status"] != "done":
                d_status = all_tasks[d]["status"] if d in all_tasks else "missing"
                unmet.append(f"{d} ({d_status})")
        return unmet

    def delete_task(self, task_id: str, project: str = "default") -> bool:
        """Deletes a task from the project."""
        with self._get_conn() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ? AND project = ?", (task_id, project))
            return cur.rowcount > 0

    def get_status(self, project: str = "default") -> Dict[str, Any]:
        """Returns project completion statistics and task list."""
        tasks = self.list_tasks(project=project)
        counts = {s: 0 for s in VALID_STATUSES}
        for t in tasks:
            counts[t["status"]] = counts.get(t["status"], 0) + 1

        total = len(tasks)
        done = counts.get("done", 0)
        pct = round((done / total * 100) if total > 0 else 0.0, 1)

        return {
            "project": project,
            "total_tasks": total,
            "done_tasks": done,
            "completion_pct": pct,
            "status_breakdown": counts,
            "tasks": tasks,
        }

    def get_hud(self, project: str = "default") -> str:
        """Generates an ASCII / Markdown Mission HUD display."""
        status_data = self.get_status(project=project)
        total = status_data["total_tasks"]
        done = status_data["done_tasks"]
        pct = status_data["completion_pct"]
        counts = status_data["status_breakdown"]
        tasks = status_data["tasks"]

        # Progress bar (20 chars)
        bar_len = 20
        filled = int((pct / 100.0) * bar_len)
        empty = bar_len - filled
        bar = "█" * filled + "░" * empty

        lines = [
            f"╔══════════════════════════════════════════════════════════════════╗",
            f"║ 🚀 MISSION HUD: {project.upper():<48} ║",
            f"╠══════════════════════════════════════════════════════════════════╣",
            f"║ Progress: [{bar}] {pct:>5.1f}% ({done}/{total} Done)       ║",
            f"║ Status: ✅ {counts.get('done', 0)} | ⏳ {counts.get('in_progress', 0)} | ⏸️ {counts.get('pending', 0)} | 🚫 {counts.get('blocked', 0)} | ❌ {counts.get('failed', 0)} | ⚪ {counts.get('cancelled', 0)} ║",
            f"╚══════════════════════════════════════════════════════════════════╝",
            "",
            "### 📋 Task Graph & DAG Dependencies:",
        ]

        if not tasks:
            lines.append("*(No tasks registered in this project)*")
            return "\n".join(lines)

        for t in tasks:
            t_id = t["id"]
            badge = STATUS_BADGES.get(t["status"], t["status"].upper())
            title = t["title"]
            deps = t.get("dependencies", [])

            dep_str = ""
            if deps:
                dep_str = f" ➔ [depends on: `{', '.join(deps)}`]"

            lines.append(f"- `[{badge}]` **`{t_id}`**: {title}{dep_str}")

        return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="task_graph.py - Task State Machine & Milestone Tracker (Project Catalyst Phase 4)"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # create
    create_parser = subparsers.add_parser("create", help="Create or register a new project")
    create_parser.add_argument("project", help="Project name")
    create_parser.add_argument("--desc", default="", help="Project description")

    # add-task
    add_parser = subparsers.add_parser("add-task", help="Add a task to the project graph")
    add_parser.add_argument("id", help="Unique task ID (e.g. task-1, phase-4-mcp)")
    add_parser.add_argument("--title", required=True, help="Task title")
    add_parser.add_argument("--desc", default="", help="Task description")
    add_parser.add_argument("--depends-on", help="Comma-separated list of dependency task IDs")
    add_parser.add_argument("--project", default="default", help="Project name (default: 'default')")
    add_parser.add_argument(
        "--status",
        choices=["pending", "in_progress", "done", "blocked", "failed", "cancelled"],
        default="pending",
        help="Initial task status (default: pending)",
    )

    # update
    up_parser = subparsers.add_parser("update", help="Update task status or details")
    up_parser.add_argument("id", help="Task ID to update")
    up_parser.add_argument(
        "--status",
        choices=["pending", "in_progress", "done", "blocked", "failed", "cancelled"],
        help="New status for the task",
    )
    up_parser.add_argument("--title", help="New title")
    up_parser.add_argument("--desc", help="New description")
    up_parser.add_argument("--depends-on", help="Updated comma-separated list of dependency IDs")
    up_parser.add_argument("--project", default="default", help="Project name (default: 'default')")
    up_parser.add_argument("--force", action="store_true", help="Force update status ignoring unmet dependencies")

    # status
    status_parser = subparsers.add_parser("status", help="Display project status and HUD")
    status_parser.add_argument("--project", default="default", help="Project name (default: 'default')")
    status_parser.add_argument("--hud", action="store_true", default=True, help="Render visual ASCII HUD (default)")
    status_parser.add_argument("--json", action="store_true", help="Output raw JSON data")

    # list-projects
    subparsers.add_parser("list-projects", help="List all tracked projects")

    # delete
    del_parser = subparsers.add_parser("delete", help="Delete a task from project")
    del_parser.add_argument("id", help="Task ID to delete")
    del_parser.add_argument("--project", default="default", help="Project name (default: 'default')")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    tg = TaskGraph()

    try:
        if args.command == "create":
            tg.create_project(args.project, description=args.desc)
            print(f"✅ Created project: '{args.project}'")
            return 0

        elif args.command == "add-task":
            deps = [d.strip() for d in args.depends_on.split(",")] if args.depends_on else []
            task = tg.add_task(
                task_id=args.id,
                title=args.title,
                description=args.desc,
                depends_on=deps,
                project=args.project,
                status=args.status,
            )
            print(f"✅ Added task '{args.id}' to project '{args.project}' with status [{args.status}]")
            return 0

        elif args.command == "update":
            deps = [d.strip() for d in args.depends_on.split(",")] if args.depends_on else None
            task = tg.update_task(
                task_id=args.id,
                status=args.status,
                title=args.title,
                description=args.desc,
                depends_on=deps,
                project=args.project,
                force=args.force,
            )
            print(f"✅ Updated task '{args.id}' -> Status: [{task['status']}]")
            return 0

        elif args.command == "status":
            if args.json:
                print(json.dumps(tg.get_status(project=args.project), indent=2, ensure_ascii=False))
            else:
                print(tg.get_hud(project=args.project))
            return 0

        elif args.command == "list-projects":
            projects = tg.list_projects()
            print(json.dumps(projects, indent=2, ensure_ascii=False))
            return 0

        elif args.command == "delete":
            ok = tg.delete_task(args.id, project=args.project)
            if ok:
                print(f"✅ Deleted task '{args.id}' from project '{args.project}'")
            else:
                print(f"❌ Task '{args.id}' not found in project '{args.project}'")
            return 0

    except Exception as e:
        print(f"❌ TaskGraph error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
