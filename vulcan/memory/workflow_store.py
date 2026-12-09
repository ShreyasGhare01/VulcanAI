"""SQLite storage for workflows (ROADMAP Phase 5): each plan, its steps, their outputs and the
workflow's log, so a workflow survives a restart.

Works with plain dicts so this layer doesn't depend on the cognition models that use it.
"""

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

STEP_FIELDS = (
    "step_id",
    "title",
    "capability",
    "arguments",
    "depends_on",
    "agent",
    "status",
    "output",
    "error",
    "hint",
    "attempts",
    "started_at",
    "finished_at",
    "repair_to",
    "repairs_left",
    "feedback",
)

# Step columns added after the first release, with their SQL types (added to older databases).
ADDED_COLUMNS = {
    "agent": "TEXT",
    "repair_to": "TEXT",
    "repairs_left": "INTEGER NOT NULL DEFAULT 0",
    "feedback": "TEXT",
}


class WorkflowStore:
    """Saves whole workflows (they're small) and loads them back, newest first."""

    def __init__(self, db_path: str, timeout_seconds: int = 5) -> None:
        self.db_path = db_path
        self.timeout_seconds = timeout_seconds
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    log TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS workflow_steps (
                    workflow_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    arguments TEXT NOT NULL,
                    depends_on TEXT NOT NULL,
                    agent TEXT,
                    repair_to TEXT,
                    repairs_left INTEGER NOT NULL DEFAULT 0,
                    feedback TEXT,
                    status TEXT NOT NULL,
                    output TEXT,
                    error TEXT,
                    hint TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    started_at REAL,
                    finished_at REAL,
                    PRIMARY KEY (workflow_id, step_id),
                    FOREIGN KEY (workflow_id) REFERENCES workflows (id) ON DELETE CASCADE
                );
                """)
            # Migration: older databases lack the columns added since (agents in Phase 6,
            # self-repair in Phase 7).
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(workflow_steps)")}
            for name, sql_type in ADDED_COLUMNS.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE workflow_steps ADD COLUMN {name} {sql_type}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """A connection that commits on success, rolls back on error and is always closed
        (an open one keeps the file locked on Windows)."""
        conn = sqlite3.connect(self.db_path, timeout=self.timeout_seconds)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def save(self, workflow: dict[str, Any]) -> None:
        """Writes a workflow and all its steps, replacing what was saved before."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO workflows (id, goal, status, created_at, updated_at, log) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "status = excluded.status, updated_at = excluded.updated_at, log = excluded.log",
                (
                    workflow["id"],
                    workflow["goal"],
                    workflow["status"],
                    workflow["created_at"],
                    time.time(),
                    json.dumps(workflow["log"]),
                ),
            )
            conn.execute("DELETE FROM workflow_steps WHERE workflow_id = ?", (workflow["id"],))
            conn.executemany(
                "INSERT INTO workflow_steps (workflow_id, position, "
                + ", ".join(STEP_FIELDS)
                + ") VALUES (?, ?, "
                + ", ".join("?" for _ in STEP_FIELDS)
                + ")",
                [
                    (workflow["id"], i)
                    + tuple(
                        json.dumps(step[f]) if f in ("arguments", "depends_on") else step[f]
                        for f in STEP_FIELDS
                    )
                    for i, step in enumerate(workflow["steps"])
                ],
            )

    def load_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """The latest workflows, newest first, each with its steps in plan order."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            workflows = []
            for row in rows:
                steps = conn.execute(
                    "SELECT * FROM workflow_steps WHERE workflow_id = ? ORDER BY position",
                    (row["id"],),
                ).fetchall()
                workflows.append(
                    {
                        "id": row["id"],
                        "goal": row["goal"],
                        "status": row["status"],
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                        "log": json.loads(row["log"]),
                        "steps": [
                            {
                                f: (json.loads(s[f]) if f in ("arguments", "depends_on") else s[f])
                                for f in STEP_FIELDS
                            }
                            for s in steps
                        ],
                    }
                )
        return workflows
