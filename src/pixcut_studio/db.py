"""SQLite persistence for assets, folders, drafts and print jobs."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    folder TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,              -- raster | svg
    ext TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    width_px INTEGER NOT NULL,
    height_px INTEGER NOT NULL,
    natural_width_mm REAL,
    has_cutfile INTEGER NOT NULL DEFAULT 0,
    settings TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS assets_folder ON assets(folder);
CREATE INDEX IF NOT EXISTS assets_sha ON assets(sha256);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    sheet TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    draft_id TEXT,
    name TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL DEFAULT '',
    sheet TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    report TEXT,
    printer_job_id INTEGER,
    progress REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    approved_at REAL,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS printers (
    id TEXT PRIMARY KEY,
    serial TEXT NOT NULL,            -- USB serial number, '' if it has none
    port TEXT NOT NULL,              -- USB port it was last seen on
    name TEXT NOT NULL,
    material TEXT NOT NULL DEFAULT 'auto',  -- auto | any | media key
    priority INTEGER NOT NULL DEFAULT 1,    -- higher takes jobs first
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    last_job_at REAL NOT NULL DEFAULT 0
);
"""

JSON_COLUMNS = {"settings", "sheet", "report"}


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """Bring an existing database up to the current schema."""
        row = self._conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        version = int(row[0]) if row else 1
        if version < 2:
            # Ownership: a browser's hidden key owns private assets, drafts,
            # jobs and folders; assets are public or private. Everything that
            # existed before was made at the kiosk, so it stays public / the
            # kiosk's.
            self._add_columns([
                ("assets", "owner_key", "TEXT NOT NULL DEFAULT ''"),
                ("assets", "public", "INTEGER NOT NULL DEFAULT 1"),
                ("drafts", "owner_key", "TEXT NOT NULL DEFAULT ''"),
                ("jobs", "owner_key", "TEXT NOT NULL DEFAULT ''"),
                ("folders", "owner_key", "TEXT NOT NULL DEFAULT ''"),
            ])
        if version < 3:
            # Several printers: which one printed a job. The name is kept with
            # the job, so it still shows after the printer is gone.
            self._add_columns([("jobs", "printer_id", "TEXT"), ("jobs", "printer_name", "TEXT NOT NULL DEFAULT ''")])
        if version < 4:
            # Knife pressure: which preset (config.CutPreset) a printer uses
            self._add_columns([("printers", "preset", "TEXT NOT NULL DEFAULT 'standard'")])
            self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema', '4')")

    def _add_columns(self, columns: List[Tuple[str, str, str]]) -> None:
        for table, col, decl in columns:
            if col not in {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def query(self, sql: str, args: tuple = ()) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [_row(r) for r in rows]

    def one(self, sql: str, args: tuple = ()) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._conn.execute(sql, args).fetchone()
        return _row(r) if r else None

    def execute(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, args)
            return cur.rowcount

    def insert(self, table: str, values: Dict[str, Any]) -> None:
        cols = ",".join(values)
        marks = ",".join("?" for _ in values)
        self.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(_enc(k, v) for k, v in values.items()))

    def update(self, table: str, key: str, values: Dict[str, Any], where_extra: str = "", extra_args: tuple = ()) -> int:
        sets = ",".join(f"{k}=?" for k in values)
        args = tuple(_enc(k, v) for k, v in values.items()) + (key,) + extra_args
        return self.execute(f"UPDATE {table} SET {sets} WHERE id=? {where_extra}", args)


def _enc(col: str, v: Any) -> Any:
    if col in JSON_COLUMNS and v is not None and not isinstance(v, str):
        return json.dumps(v)
    return v


def _row(r: sqlite3.Row) -> Dict[str, Any]:
    d = dict(r)
    for k in JSON_COLUMNS & d.keys():
        if d[k] is not None:
            d[k] = json.loads(d[k])
    return d


def now() -> float:
    return time.time()
