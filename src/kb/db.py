"""SQLite metadata store (single source of truth)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

STATUS_BUILDING = "building"
STATUS_PENDING_SUMMARY = "pending_summary"
STATUS_READY = "ready"
STATUS_FAILED = "failed"
DEDUP_STATUSES = (STATUS_BUILDING, STATUS_PENDING_SUMMARY, STATUS_READY)

SCHEMA = """
CREATE TABLE IF NOT EXISTS kb (
  kb_id          TEXT PRIMARY KEY,
  name           TEXT NOT NULL,
  summary        TEXT NOT NULL DEFAULT '',
  status         TEXT NOT NULL CHECK(status IN ('building','pending_summary','ready','failed')),
  error          TEXT,
  source_type    TEXT NOT NULL,
  source_ref     TEXT NOT NULL,
  source_name    TEXT,
  doc_version    TEXT,
  file_type      TEXT NOT NULL,
  file_md5       TEXT NOT NULL,
  file_size      INTEGER,
  keep_source    INTEGER NOT NULL DEFAULT 0,
  chunk_count    INTEGER,
  chunk_strategy TEXT NOT NULL DEFAULT 'two-step-overlap-v2',
  embedding_model TEXT,
  embedding_dim  INTEGER,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  completed_at   TEXT,
  trashed_at     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS kb_dedupe ON kb(file_type, file_md5)
  WHERE trashed_at IS NULL AND status IN ('building','pending_summary','ready');
CREATE INDEX IF NOT EXISTS kb_status_idx ON kb(status);
CREATE INDEX IF NOT EXISTS kb_trashed_idx ON kb(trashed_at);
"""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class MetadataDB:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "meta.db"
        self._init_schema()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            # Lightweight migration: databases created before doc_version was added.
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(kb)")}
            if "doc_version" not in columns:
                conn.execute("ALTER TABLE kb ADD COLUMN doc_version TEXT")

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict | None:
        return dict(row) if row is not None else None

    # ---------- import / dedupe ----------
    def insert_import(
        self,
        *,
        kb_id: str,
        name: str,
        summary: str,
        source_type: str,
        source_ref: str,
        source_name: str | None,
        file_type: str,
        file_md5: str,
        file_size: int,
        keep_source: bool,
        doc_version: str | None = None,
        chunk_strategy: str = "two-step-overlap-v2",
    ) -> tuple[dict, bool]:
        """Insert a building record, or return an existing duplicate.

        Returns ``(row, created)``. A duplicate is a non-trashed row in
        building/pending_summary/ready with the same (file_type, file_md5).
        """
        now = now_iso()
        with self.connect() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    """SELECT * FROM kb
                       WHERE file_type = ? AND file_md5 = ? AND trashed_at IS NULL
                         AND status IN ('building','pending_summary','ready')
                       LIMIT 1""",
                    (file_type, file_md5),
                ).fetchone()
                if existing is not None:
                    conn.execute("COMMIT")
                    return dict(existing), False
                conn.execute(
                    """INSERT INTO kb (kb_id, name, summary, status, error,
                         source_type, source_ref, source_name, doc_version, file_type, file_md5,
                         file_size, keep_source, chunk_strategy, created_at, updated_at)
                       VALUES (?, ?, ?, 'building', NULL,
                         ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        kb_id,
                        name,
                        summary,
                        source_type,
                        source_ref,
                        source_name,
                        doc_version,
                        file_type,
                        file_md5,
                        file_size,
                        int(bool(keep_source)),
                        chunk_strategy,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM kb WHERE kb_id = ?", (kb_id,)).fetchone()
                conn.execute("COMMIT")
                return dict(row), True
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK")
                existing = conn.execute(
                    """SELECT * FROM kb
                       WHERE file_type = ? AND file_md5 = ? AND trashed_at IS NULL
                         AND status IN ('building','pending_summary','ready')
                       LIMIT 1""",
                    (file_type, file_md5),
                ).fetchone()
                if existing is None:
                    raise
                return dict(existing), False

    def find_duplicate(self, file_type: str, file_md5: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT * FROM kb
                   WHERE file_type = ? AND file_md5 = ? AND trashed_at IS NULL
                     AND status IN ('building','pending_summary','ready')
                   LIMIT 1""",
                (file_type, file_md5),
            ).fetchone()
            return self._row(row)

    def kb_id_exists(self, kb_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM kb WHERE kb_id = ? LIMIT 1", (kb_id,)).fetchone()
            return row is not None

    # ---------- reads ----------
    def get_kb(self, kb_id: str, include_trashed: bool = False) -> dict | None:
        sql = "SELECT * FROM kb WHERE kb_id = ?"
        if not include_trashed:
            sql += " AND trashed_at IS NULL"
        with self.connect() as conn:
            row = conn.execute(sql, (kb_id,)).fetchone()
            return self._row(row)

    def list_kbs(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kb WHERE trashed_at IS NULL ORDER BY created_at DESC, kb_id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def list_trash(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kb WHERE trashed_at IS NOT NULL ORDER BY trashed_at DESC, kb_id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def list_ready(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT * FROM kb WHERE status = 'ready' AND trashed_at IS NULL
                   ORDER BY created_at ASC, kb_id ASC"""
            ).fetchall()
            return [dict(r) for r in rows]

    def next_building(self) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT * FROM kb WHERE status = 'building' AND trashed_at IS NULL
                   ORDER BY created_at ASC, kb_id ASC LIMIT 1"""
            ).fetchone()
            return self._row(row)

    # ---------- state transitions ----------
    def finish_build(
        self,
        kb_id: str,
        *,
        status: str,
        chunk_count: int,
        embedding_model: str,
        embedding_dim: int,
        completed_at: str | None,
        updated_at: str | None = None,
    ) -> bool:
        if status not in (STATUS_READY, STATUS_PENDING_SUMMARY):
            raise ValueError("invalid finish status")
        now = updated_at or now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """UPDATE kb SET status = ?, error = NULL, chunk_count = ?,
                       embedding_model = ?, embedding_dim = ?, updated_at = ?,
                       completed_at = ?
                   WHERE kb_id = ? AND status = 'building' AND trashed_at IS NULL""",
                (status, chunk_count, embedding_model, embedding_dim, now, completed_at, kb_id),
            )
            ok = cur.rowcount == 1
            conn.execute("COMMIT")
            return ok

    def fail_build(self, kb_id: str, error: str, updated_at: str | None = None) -> bool:
        now = updated_at or now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """UPDATE kb SET status = 'failed', error = ?, updated_at = ?,
                       completed_at = NULL
                   WHERE kb_id = ? AND status = 'building'""",
                (error[:4000], now, kb_id),
            )
            return cur.rowcount == 1

    def update_metadata(
        self,
        kb_id: str,
        *,
        name: str,
        summary: str,
        status: str,
        error: str | None,
        updated_at: str,
        completed_at: str | None,
        doc_version: str | None = None,
    ) -> bool:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """UPDATE kb SET name = ?, summary = ?, doc_version = ?, status = ?, error = ?,
                       updated_at = ?, completed_at = ?
                   WHERE kb_id = ? AND trashed_at IS NULL""",
                (name, summary, doc_version, status, error, updated_at, completed_at, kb_id),
            )
            ok = cur.rowcount == 1
            conn.execute("COMMIT")
            return ok

    def mark_trashed(
        self,
        kb_id: str,
        *,
        trashed_at: str,
        new_status: str | None = None,
        error: str | None = None,
    ) -> bool:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if new_status is not None:
                cur = conn.execute(
                    """UPDATE kb SET trashed_at = ?, status = ?, error = ?, updated_at = ?,
                           completed_at = CASE WHEN ? = 'ready' THEN completed_at ELSE NULL END
                       WHERE kb_id = ? AND trashed_at IS NULL""",
                    (trashed_at, new_status, error, trashed_at, new_status, kb_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE kb SET trashed_at = ?, updated_at = ? WHERE kb_id = ? AND trashed_at IS NULL",
                    (trashed_at, trashed_at, kb_id),
                )
            ok = cur.rowcount == 1
            conn.execute("COMMIT")
            return ok

    def restore_trashed(self, kb_id: str, *, updated_at: str | None = None) -> bool:
        now = updated_at or now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE kb SET trashed_at = NULL, updated_at = ? WHERE kb_id = ? AND trashed_at IS NOT NULL",
                (now, kb_id),
            )
            return cur.rowcount == 1

    def delete_row(self, kb_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM kb WHERE kb_id = ? AND trashed_at IS NOT NULL", (kb_id,))
            return cur.rowcount == 1

    def fail_interrupted_builds(self, error: str) -> list[dict]:
        now = now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT * FROM kb WHERE status = 'building'").fetchall()
            conn.execute(
                "UPDATE kb SET status = 'failed', error = ?, updated_at = ?, completed_at = NULL WHERE status = 'building'",
                (error, now),
            )
            conn.execute("COMMIT")
            return [dict(r) for r in rows]
