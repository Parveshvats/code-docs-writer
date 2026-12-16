import json
import sqlite3
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExecutionStore:
    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        self.lock = threading.RLock()
        self.connection = sqlite3.connect(
            self.database_path,
            check_same_thread=False,
            timeout=30,
        )
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA busy_timeout=30000")
        self._create_schema()

    def _create_schema(self) -> None:
        with self.lock:
            self.connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversions (
                    conversion_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversion_files (
                    file_id TEXT PRIMARY KEY,
                    conversion_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    initial_state TEXT,
                    state_summary TEXT,
                    last_checkpoint TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_conversion_files_conversion
                    ON conversion_files(conversion_id);
                CREATE TABLE IF NOT EXISTS node_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id TEXT NOT NULL,
                    conversion_id TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    execution_order INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    duration_ms INTEGER,
                    input_summary TEXT,
                    output_summary TEXT,
                    error TEXT,
                    stack_trace TEXT,
                    retry_attempt INTEGER NOT NULL DEFAULT 0,
                    checkpoint TEXT,
                    event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_node_events_file
                    ON node_events(file_id, execution_order, event_id);
                CREATE TABLE IF NOT EXISTS uploaded_files (
                    identity_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sha256 TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    uploaded_at TEXT NOT NULL,
                    conversion_id TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    completed_at TEXT,
                    UNIQUE(file_id)
                );
                CREATE INDEX IF NOT EXISTS idx_uploaded_files_hash
                    ON uploaded_files(sha256);
                CREATE INDEX IF NOT EXISTS idx_uploaded_files_name
                    ON uploaded_files(filename);
                CREATE INDEX IF NOT EXISTS idx_uploaded_files_status
                    ON uploaded_files(status);
                """
            )
            self._ensure_column("conversions", "completed_at", "TEXT")
            self._ensure_column("node_events", "action_details", "TEXT")
            self._ensure_column("node_events", "dedupe_key", "TEXT")
            self._ensure_column("node_events", "approval_cycle_id", "TEXT")
            self.connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_node_events_dedupe "
                "ON node_events(dedupe_key) WHERE dedupe_key IS NOT NULL"
            )
            # Normalize legacy records whose per-node order counters restarted at 1.
            rows = self.connection.execute(
                "SELECT event_id, file_id FROM node_events ORDER BY file_id, event_id"
            ).fetchall()
            next_order: dict[str, int] = {}
            for event_id, file_id in rows:
                next_order[file_id] = next_order.get(file_id, 0) + 1
                self.connection.execute(
                    "UPDATE node_events SET execution_order = ? WHERE event_id = ?",
                    (next_order[file_id], event_id),
                )
            self.connection.commit()

    def _ensure_column(self, table: str, column: str, column_type: str) -> None:
        existing = {
            row[1]
            for row in self.connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            self.connection.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {column_type}"
            )

    def register_conversion(
        self,
        conversion_id: str,
        filename: str,
        created_at: str,
        file_records: list[dict[str, Any]],
    ) -> None:
        now = utc_now()
        with self.lock:
            self.connection.execute(
                "INSERT OR REPLACE INTO conversions "
                "(conversion_id, filename, created_at, status, updated_at) "
                "VALUES (?, ?, ?, 'Running', ?)",
                (conversion_id, filename, created_at, now),
            )
            for record in file_records:
                initial_state = record.get("initial_state")
                self.connection.execute(
                    "INSERT OR REPLACE INTO conversion_files "
                    "(file_id, conversion_id, filename, created_at, provider, model_name, "
                    "status, initial_state, state_summary, last_checkpoint, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'Queued', ?, '{}', NULL, ?)",
                    (
                        record["id"],
                        conversion_id,
                        record["filename"],
                        record["created_at"],
                        record["provider"],
                        record["model_name"],
                        json.dumps(initial_state, default=str),
                        now,
                    ),
                )
                if record.get("sha256"):
                    self.connection.execute(
                        "INSERT OR REPLACE INTO uploaded_files "
                        "(sha256, filename, file_size, uploaded_at, conversion_id, "
                        "file_id, status, completed_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'Queued', NULL)",
                        (
                            record["sha256"],
                            record["filename"],
                            record["file_size"],
                            now,
                            conversion_id,
                            record["id"],
                        ),
                    )
            self.connection.commit()

    def update_file_status(
        self,
        file_id: str,
        status: str,
        state_summary: dict[str, Any] | None = None,
        last_checkpoint: str | None = None,
    ) -> None:
        now = utc_now()
        allowed_summary_keys = {
            "processing_status", "rewrite_count", "approval_status",
            "source_integrity_status", "guardrail_errors", "review_result",
            "revision_error", "provider", "model_name", "output_paths",
        }
        safe_summary = {
            key: value
            for key, value in (state_summary or {}).items()
            if key in allowed_summary_keys
        }
        with self.lock:
            row = self.connection.execute(
                "SELECT conversion_id FROM conversion_files WHERE file_id = ?",
                (file_id,),
            ).fetchone()
            if row is None:
                return
            conversion_id = row[0]
            self.connection.execute(
                "UPDATE conversion_files SET status = ?, state_summary = ?, "
                "last_checkpoint = COALESCE(?, last_checkpoint), updated_at = ? "
                "WHERE file_id = ?",
                (
                    status,
                    json.dumps(safe_summary, default=str),
                    last_checkpoint,
                    now,
                    file_id,
                ),
            )
            self.connection.execute(
                "UPDATE conversions SET status = ?, updated_at = ? "
                "WHERE conversion_id = ?",
                (status, now, conversion_id),
            )
            terminal = status.lower() in {"completed", "saved", "rejected", "failed", "blocked"}
            self.connection.execute(
                "UPDATE uploaded_files SET status = ?, completed_at = ? "
                "WHERE file_id = ?",
                (status, now if terminal else None, file_id),
            )
            self.connection.commit()

    def mark_conversion_complete(self, conversion_id: str, status: str = "Completed") -> None:
        now = utc_now()
        with self.lock:
            file_statuses = [
                row[0].lower()
                for row in self.connection.execute(
                    "SELECT status FROM conversion_files WHERE conversion_id = ?",
                    (conversion_id,),
                ).fetchall()
            ]
            terminal_file_statuses = {"completed", "rejected", "failed", "blocked"}
            terminal = (
                status.lower() in terminal_file_statuses
                and bool(file_statuses)
                and all(item in terminal_file_statuses for item in file_statuses)
            )
            final_status = status
            if terminal:
                if "failed" in file_statuses:
                    final_status = "Failed"
                elif "rejected" in file_statuses:
                    final_status = "Rejected"
                else:
                    final_status = "Completed"
            else:
                final_status = "Running"
            self.connection.execute(
                "UPDATE conversions SET status = ?, updated_at = ?, "
                "completed_at = CASE WHEN ? THEN ? ELSE NULL END "
                "WHERE conversion_id = ?",
                (final_status, now, int(terminal), now, conversion_id),
            )
            self.connection.commit()

    def add_event(
        self,
        file_id: str,
        conversion_id: str,
        node_name: str,
        execution_order: int,
        status: str,
        started_at: str | None = None,
        completed_at: str | None = None,
        duration_ms: int | None = None,
        input_summary: dict[str, Any] | None = None,
        output_summary: dict[str, Any] | None = None,
        error: str | None = None,
        stack_trace: str | None = None,
        retry_attempt: int = 0,
        checkpoint: str | None = None,
        event_type: str = "node",
        action_details: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
        approval_cycle_id: str | None = None,
    ) -> None:
        with self.lock:
            self.connection.execute("BEGIN IMMEDIATE")
            if dedupe_key:
                existing = self.connection.execute(
                    "SELECT 1 FROM node_events WHERE dedupe_key = ?",
                    (dedupe_key,),
                ).fetchone()
                if existing:
                    self.connection.commit()
                    return
            row = self.connection.execute(
                "SELECT COALESCE(MAX(execution_order), 0) + 1 "
                "FROM node_events WHERE file_id = ?",
                (file_id,),
            ).fetchone()
            execution_order = row[0]
            self.connection.execute(
                "INSERT INTO node_events "
                "(file_id, conversion_id, node_name, execution_order, status, "
                "started_at, completed_at, duration_ms, input_summary, output_summary, "
                "error, stack_trace, retry_attempt, checkpoint, event_type, created_at, "
                "action_details, dedupe_key, approval_cycle_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    file_id,
                    conversion_id,
                    node_name,
                    execution_order,
                    status,
                    started_at,
                    completed_at,
                    duration_ms,
                    json.dumps(input_summary or {}, default=str),
                    json.dumps(output_summary or {}, default=str),
                    error,
                    stack_trace,
                    retry_attempt,
                    checkpoint,
                    event_type,
                    utc_now(),
                    json.dumps(action_details or {}, default=str),
                    dedupe_key,
                    approval_cycle_id,
                ),
            )
            if checkpoint:
                self.connection.execute(
                    "UPDATE conversion_files SET last_checkpoint = ?, updated_at = ? "
                    "WHERE file_id = ?",
                    (checkpoint, utc_now(), file_id),
                )
            self.connection.commit()

    def get_file_trace(self, file_id: str) -> dict[str, Any]:
        with self.lock:
            file_row = self.connection.execute(
                "SELECT conversion_id, status, last_checkpoint, initial_state, state_summary "
                "FROM conversion_files WHERE file_id = ?",
                (file_id,),
            ).fetchone()
            if file_row is None:
                return {"events": [], "status": "Unknown", "last_checkpoint": None}
            events = self.connection.execute(
                "SELECT node_name, execution_order, status, started_at, completed_at, "
                "duration_ms, input_summary, output_summary, error, stack_trace, "
                "retry_attempt, checkpoint, event_type, created_at, action_details, "
                "approval_cycle_id "
                "FROM node_events WHERE file_id = ? ORDER BY execution_order, event_id",
                (file_id,),
            ).fetchall()
            trace = []
            for row in events:
                trace.append({
                    "node": row[0],
                    "execution_order": row[1],
                    "status": row[2],
                    "started_at": row[3],
                    "completed_at": row[4],
                    "duration_ms": row[5],
                    "input": json.loads(row[6] or "{}"),
                    "output": json.loads(row[7] or "{}"),
                    "error": row[8],
                    "stack_trace": row[9],
                    "retry_attempt": row[10],
                    "checkpoint": row[11],
                    "event_type": row[12],
                    "created_at": row[13],
                    "action_details": json.loads(row[14] or "{}"),
                    "approval_cycle_id": row[15],
                })
            return {
                "conversion_id": file_row[0],
                "events": trace,
                "status": file_row[1],
                "last_checkpoint": file_row[2],
                "state_summary": json.loads(file_row[4] or "{}"),
            }

    def pending_approval_cycle(self, file_id: str) -> str | None:
        with self.lock:
            row = self.connection.execute(
                "SELECT approval_cycle_id FROM node_events "
                "WHERE file_id = ? AND event_type = 'lifecycle' "
                "AND status = 'Waiting for Approval' "
                "ORDER BY event_id DESC LIMIT 1",
                (file_id,),
            ).fetchone()
            if row is None or row[0] is None:
                return None
            acted = self.connection.execute(
                "SELECT 1 FROM node_events WHERE file_id = ? "
                "AND approval_cycle_id = ? AND event_type = 'lifecycle' "
                "AND status IN ('User Approved', 'User Rejected', 'Revision Requested')",
                (file_id, row[0]),
            ).fetchone()
            return None if acted else row[0]

    def list_conversions(self) -> list[dict[str, Any]]:
        with self.lock:
            conversions = self.connection.execute(
                "SELECT conversion_id, filename, created_at, status, updated_at, "
                "COALESCE(completed_at, '') "
                "FROM conversions ORDER BY created_at DESC"
            ).fetchall()
            result = []
            for row in conversions:
                files = self.connection.execute(
                    "SELECT file_id, filename, status, last_checkpoint, state_summary "
                    "FROM conversion_files WHERE conversion_id = ?",
                    (row[0],),
                ).fetchall()
                result.append({
                    "id": row[0],
                    "filename": row[1],
                    "created_at": row[2],
                    "status": row[3],
                    "updated_at": row[4],
                    "completed_at": row[5],
                    "files": [
                        {
                            "id": file[0],
                            "filename": file[1],
                            "status": file[2],
                            "last_checkpoint": file[3],
                            "state_summary": json.loads(file[4] or "{}"),
                        }
                        for file in files
                    ],
                })
            return result

    def find_duplicates(self, filename: str, sha256: str, file_size: int) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.connection.execute(
                "SELECT uf.sha256, uf.filename, uf.file_size, uf.uploaded_at, "
                "uf.conversion_id, uf.file_id, uf.status, uf.completed_at, "
                "COALESCE(c.status, uf.status), c.created_at, c.updated_at "
                "FROM uploaded_files uf "
                "LEFT JOIN conversions c ON c.conversion_id = uf.conversion_id "
                "WHERE uf.sha256 = ? OR LOWER(uf.filename) = LOWER(?) "
                "ORDER BY uf.uploaded_at DESC LIMIT 20",
                (sha256, filename),
            ).fetchall()
            matches = []
            for row in rows:
                same_hash = row[0].lower() == sha256.lower()
                same_name = row[1].lower() == filename.lower()
                if same_hash and same_name:
                    reason = "exact_duplicate"
                elif same_hash:
                    reason = "identical_content"
                else:
                    reason = "same_filename"
                matches.append({
                    "reason": reason,
                    "filename": row[1],
                    "sha256": row[0],
                    "file_size": row[2],
                    "uploaded_at": row[3],
                    "conversion_id": row[4],
                    "file_id": row[5],
                    "conversion_status": row[8] or row[6],
                    "completion_timestamp": row[7],
                    "conversion_created_at": row[9],
                    "conversion_updated_at": row[10],
                })
            return matches

    def interrupted_files(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.connection.execute(
                "SELECT cf.file_id, cf.conversion_id, cf.initial_state, cf.status "
                "FROM conversion_files cf "
                "WHERE cf.status IN ('Queued', 'Running', 'Processing', 'Failed', 'Interrupted')"
            ).fetchall()
            return [
                {
                    "file_id": row[0],
                    "conversion_id": row[1],
                    "initial_state": json.loads(row[2] or "{}"),
                    "status": row[3],
                }
                for row in rows
            ]
