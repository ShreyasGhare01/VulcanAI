"""SQLite Metadata repository implementation for index cataloging, relationships and Life Logs."""

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class SQLiteRepository:
    """A direct standard sqlite3 implementation with lightweight migrations."""

    def __init__(self, db_path: str, timeout_seconds: int = 5):
        self.db_path = db_path
        self.timeout_seconds = timeout_seconds
        self._initialize_db()

    @contextmanager
    def _get_connection(self) -> Iterator[sqlite3.Connection]:
        """Opens a connection, commits on success (rolls back on error), and always closes it.

        sqlite3's own `with conn:` only commits; it never closes. Leaked connections keep the
        file locked on Windows.
        """
        conn = sqlite3.connect(self.db_path, timeout=self.timeout_seconds)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _initialize_db(self) -> None:
        """Initializes tables using light-weight embedded DDL."""
        with self._get_connection() as conn:
            # 1. Metadata catalog mapping Markdown and Vectors
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_catalog (
                    uuid TEXT PRIMARY KEY,
                    memory_type TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    vault_path TEXT NOT NULL,
                    vector_id TEXT,
                    importance TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    version INTEGER DEFAULT 1,
                    source TEXT,
                    correlation_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    metadata TEXT
                )
                """)

            # 2. Relationship Graph
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_relationships (
                    source_uuid TEXT NOT NULL,
                    relationship TEXT NOT NULL,
                    target_uuid TEXT NOT NULL,
                    PRIMARY KEY (source_uuid, relationship, target_uuid),
                    FOREIGN KEY (source_uuid) REFERENCES memory_catalog (uuid) ON DELETE CASCADE
                )
                """)

            # 3. Life Log
            conn.execute("""
                CREATE TABLE IF NOT EXISTS life_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    subsystem TEXT NOT NULL,
                    action TEXT NOT NULL,
                    result TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    correlation_id TEXT,
                    metadata TEXT
                )
                """)

            # 4. Pending Extractions (Offline LLM Queue)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS pending_extractions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    user_input TEXT NOT NULL,
                    assistant_response TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0
                )
                """)
            # Migration: databases created before the attempts column existed.
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(pending_extractions)")}
            if "attempts" not in columns:
                conn.execute(
                    "ALTER TABLE pending_extractions ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
                )

            # 5. Conversations & Turns (Staging areas)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    session_id TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    active_model TEXT NOT NULL
                )
                """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    user_message TEXT NOT NULL,
                    assistant_message TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES conversations (session_id) ON DELETE CASCADE
                )
                """)

            # 6. Rolling summary of past conversations (memory consolidation)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS conversation_summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    upto_turn_id INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    timestamp REAL NOT NULL
                )
                """)
            conn.commit()

    # Catalog Ops
    def delete_catalog(self, uuid: str) -> None:
        """Physically deletes catalog and associated relationships."""
        with self._get_connection() as conn:
            conn.execute("DELETE FROM memory_catalog WHERE uuid = ?", (uuid,))
            conn.execute(
                "DELETE FROM memory_relationships WHERE source_uuid = ? OR target_uuid = ?",
                (uuid, uuid),
            )
            conn.commit()

    def store_catalog(self, record: dict[str, Any]) -> None:
        """Stores or updates a catalog row."""
        now = time.time()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO memory_catalog (
                    uuid, memory_type, category, title, vault_path, vector_id,
                    importance, confidence, version, source, correlation_id,
                    created_at, updated_at, metadata
                ) VALUES (
                    :uuid, :memory_type, :category, :title, :vault_path, :vector_id,
                    :importance, :confidence, :version, :source, :correlation_id,
                    COALESCE((SELECT created_at FROM memory_catalog WHERE uuid = :uuid), :created_at),
                    :updated_at, :metadata
                ) ON CONFLICT(uuid) DO UPDATE SET
                    memory_type=excluded.memory_type,
                    category=excluded.category,
                    title=excluded.title,
                    vault_path=excluded.vault_path,
                    vector_id=excluded.vector_id,
                    importance=excluded.importance,
                    confidence=excluded.confidence,
                    version=excluded.version,
                    source=excluded.source,
                    correlation_id=excluded.correlation_id,
                    updated_at=excluded.updated_at,
                    metadata=excluded.metadata
                """,
                {
                    "uuid": record["uuid"],
                    "memory_type": record["memory_type"],
                    "category": record["category"],
                    "title": record.get("title", ""),
                    "vault_path": record["vault_path"],
                    "vector_id": record.get("vector_id"),
                    "importance": record["importance"],
                    "confidence": record["confidence"],
                    "version": record.get("version", 1),
                    "source": record.get("source"),
                    "correlation_id": record.get("correlation_id"),
                    "created_at": record.get("created_at", now),
                    "updated_at": now,
                    "metadata": record.get("metadata", "{}"),
                },
            )
            conn.commit()

    def get_catalog(self, uuid: str) -> dict[str, Any] | None:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM memory_catalog WHERE uuid = ?", (uuid,)).fetchone()
            return dict(row) if row else None

    def list_catalog(self, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM memory_catalog"
        params: list[Any] = []
        if filters:
            where_clauses = []
            for k, v in filters.items():
                where_clauses.append(f"{k} = ?")
                params.append(v)
            query += " WHERE " + " AND ".join(where_clauses)

        with self._get_connection() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    # Relationships
    def add_relationship(self, source_uuid: str, relationship: str, target_uuid: str) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO memory_relationships (source_uuid, relationship, target_uuid)
                VALUES (?, ?, ?)
                """,
                (source_uuid, relationship, target_uuid),
            )
            conn.commit()

    def get_relationships(self, source_uuid: str) -> list[dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_relationships WHERE source_uuid = ?", (source_uuid,)
            ).fetchall()
            return [dict(r) for r in rows]

    # Life Log
    def write_life_log(
        self,
        subsystem: str,
        action: str,
        result: str,
        summary: str,
        correlation_id: str | None = None,
        metadata: str = "{}",
    ) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO life_log (timestamp, subsystem, action, result, summary, correlation_id, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (time.time(), subsystem, action, result, summary, correlation_id, metadata),
            )
            conn.commit()

    def clear_life_log(self) -> None:
        with self._get_connection() as conn:
            conn.execute("DELETE FROM life_log")

    def get_life_log(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM life_log ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_active_model(self, session_id: str) -> str | None:
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT active_model FROM conversations WHERE session_id = ?", (session_id,)
            ).fetchone()
            return row["active_model"] if row else None

    def get_stats(self) -> dict[str, int]:
        """Row counts for the HUD's memory panel, and the database's size on disk."""
        with self._get_connection() as conn:
            counts = {
                key: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for key, table in (
                    ("memories", "memory_catalog"),
                    ("pending", "pending_extractions"),
                    ("life_log", "life_log"),
                    ("turns", "conversation_turns"),
                )
            }
        db_bytes = 0
        for suffix in ("", "-wal", "-journal"):
            try:
                db_bytes += os.path.getsize(self.db_path + suffix)
            except OSError:
                pass
        return {**counts, "db_bytes": db_bytes}

    # Pending Extractions (Offline LLM Queue)
    def queue_extraction(self, session_id: str, user_input: str, assistant_response: str) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO pending_extractions (session_id, user_input, assistant_response, timestamp)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, user_input, assistant_response, time.time()),
            )
            conn.commit()

    def get_pending_extractions(self) -> list[dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_extractions ORDER BY timestamp ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def record_failed_extraction(self, record_id: int) -> int:
        """Increments a pending record's attempt count and returns the new count."""
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE pending_extractions SET attempts = attempts + 1 WHERE id = ?",
                (record_id,),
            )
            row = conn.execute(
                "SELECT attempts FROM pending_extractions WHERE id = ?", (record_id,)
            ).fetchone()
            return int(row["attempts"]) if row else 0

    def remove_pending_extraction(self, record_id: int) -> None:
        with self._get_connection() as conn:
            conn.execute("DELETE FROM pending_extractions WHERE id = ?", (record_id,))
            conn.commit()

    # Staging Conversation & Turns
    def store_conversation(self, session_id: str, active_model: str) -> None:
        now = time.time()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO conversations (session_id, created_at, updated_at, active_model)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    updated_at = excluded.updated_at,
                    active_model = excluded.active_model
                """,
                (session_id, now, now, active_model),
            )
            conn.commit()

    def add_turn(self, session_id: str, user_msg: str, assistant_msg: str) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO conversation_turns (session_id, user_message, assistant_message, timestamp)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, user_msg, assistant_msg, time.time()),
            )
            # Update updated_at of conversation
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE session_id = ?",
                (time.time(), session_id),
            )
            conn.commit()

    def get_turns(self, session_id: str) -> list[dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM conversation_turns WHERE session_id = ? ORDER BY timestamp ASC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_recent_turns(self, limit: int) -> list[dict[str, Any]]:
        """The latest `limit` turns across all sessions, oldest first."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM conversation_turns ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def list_conversations(self, limit: int = 200, query: str = "") -> list[dict[str, Any]]:
        """Saved conversations (one per session), newest first, with their turn count and
        first question; with query, only those with a message containing it (any case).
        Read-only, for the HUD's conversation archive."""
        match = ""
        params: list[Any] = []
        if query:
            match = (
                "WHERE c.session_id IN (SELECT session_id FROM conversation_turns "
                "WHERE user_message LIKE ? ESCAPE '\\' OR assistant_message LIKE ? ESCAPE '\\')"
            )
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params = [like, like]
        with self._get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT c.session_id, c.created_at, c.updated_at, c.active_model,
                       COUNT(t.id) AS turns,
                       (SELECT user_message FROM conversation_turns f
                        WHERE f.session_id = c.session_id ORDER BY f.id ASC LIMIT 1) AS first_message
                FROM conversations c
                LEFT JOIN conversation_turns t ON t.session_id = c.session_id
                {match}
                GROUP BY c.session_id
                HAVING turns > 0
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_turns_after(self, turn_id: int) -> list[dict[str, Any]]:
        """Saved turns with an id above turn_id, across all sessions, oldest first."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM conversation_turns WHERE id > ? ORDER BY id ASC", (turn_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    # Conversation summaries
    def store_summary(self, upto_turn_id: int, summary: str) -> None:
        with self._get_connection() as conn:
            conn.execute(
                "INSERT INTO conversation_summaries (upto_turn_id, summary, timestamp) "
                "VALUES (?, ?, ?)",
                (upto_turn_id, summary, time.time()),
            )
            conn.commit()

    def get_latest_summary(self) -> dict[str, Any] | None:
        """The newest summary ({upto_turn_id, summary, timestamp, ...}), or None."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_summaries ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def clear_turns(self, session_id: str) -> None:
        with self._get_connection() as conn:
            conn.execute("DELETE FROM conversation_turns WHERE session_id = ?", (session_id,))
            conn.commit()
