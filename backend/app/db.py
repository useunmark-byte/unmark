"""SQLite storage (local dev). Swap for Postgres at deploy time."""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("UNMARK_DB", Path(__file__).resolve().parent.parent / "unmark.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS balances (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    plan TEXT NOT NULL DEFAULT 'free',
    plan_credits INTEGER NOT NULL DEFAULT 0,   -- monthly credits, reset each period
    pack_credits INTEGER NOT NULL DEFAULT 0,   -- bought packs, do not reset
    free_img INTEGER NOT NULL DEFAULT 0,       -- free-tier images used this period
    free_vid INTEGER NOT NULL DEFAULT 0,       -- free-tier videos used this period
    period TEXT NOT NULL                       -- 'YYYY-MM' (UTC) the counters belong to
);
CREATE TABLE IF NOT EXISTS credit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    prefix TEXT NOT NULL,                 -- first characters, safe to display
    key_hash TEXT NOT NULL UNIQUE,        -- sha256 of the full key; the key itself is never stored
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS scan_log (
    who TEXT NOT NULL,                    -- 'u:<user id>' or 'g:<guest hash>'
    day TEXT NOT NULL,                    -- UTC date
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (who, day)
);
CREATE TABLE IF NOT EXISTS guests (
    guest_hash TEXT PRIMARY KEY,
    used_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def init_db() -> None:
    with connect() as con:
        con.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()
