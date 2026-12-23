"""SQLite storage. All times are stored as UTC epoch seconds."""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    media TEXT,
    alt_text TEXT,
    campaign TEXT,
    status TEXT NOT NULL DEFAULT 'draft',      -- draft, approved, cancelled
    scheduled_at REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS targets (           -- one row per post per platform
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    platform TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',    -- pending, sending, sent, failed, uncertain
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL DEFAULT 0,
    claimed_at REAL,
    sent_at REAL,
    remote_id TEXT,
    url TEXT,
    error TEXT,
    UNIQUE (post_id, platform)
);
CREATE TABLE IF NOT EXISTS metrics (           -- a snapshot each time analytics runs
    target_id INTEGER NOT NULL REFERENCES targets(id),
    captured_at REAL NOT NULL,
    likes INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    views INTEGER,                             -- NULL when the platform gives none
    PRIMARY KEY (target_id, captured_at)
);
CREATE TABLE IF NOT EXISTS interactions (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    remote_id TEXT NOT NULL,
    author TEXT NOT NULL,
    text TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'new',        -- new, draft, approved, sending, replied,
                                               -- ignored, failed, uncertain
    reply_text TEXT,
    reply_source TEXT,                         -- human, rule, ai
    replied_at REAL,
    error TEXT,
    seen_at REAL NOT NULL,
    UNIQUE (platform, remote_id)
);
CREATE TABLE IF NOT EXISTS opt_outs (
    platform TEXT NOT NULL, author TEXT NOT NULL, PRIMARY KEY (platform, author)
);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path):
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), isolation_level=None, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    return db


def get_state(db, key, default=None):
    row = db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(db, key, value):
    db.execute("INSERT INTO state VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
               (key, str(value)))
