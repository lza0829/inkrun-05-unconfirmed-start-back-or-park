from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS heads (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  media TEXT NOT NULL,
  state TEXT NOT NULL,
  pages_done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  head_id TEXT NOT NULL,
  pages INTEGER NOT NULL,
  status TEXT NOT NULL,
  queue_pos INTEGER NOT NULL DEFAULT 0,
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS locks (
  head_id TEXT PRIMARY KEY,
  job_id INTEGER,
  held INTEGER NOT NULL DEFAULT 0,
  since TEXT
);
CREATE TABLE IF NOT EXISTS paper_path (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  jammed INTEGER NOT NULL DEFAULT 0,
  sheet_in_path INTEGER NOT NULL DEFAULT 0,
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS policy (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  exclusive_mode TEXT NOT NULL,
  jam_fate TEXT NOT NULL,
  cancel_releases INTEGER NOT NULL,
  requeue_front INTEGER NOT NULL,
  half_leave_mode TEXT NOT NULL DEFAULT 'rollback'
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL DEFAULT (datetime('now')),
  kind TEXT NOT NULL,
  detail TEXT NOT NULL
);
-- 半开确认席：点“开打”先弹席，确认成功才落真正的开打闩。
-- mode 为开席时拍下的“未决打断口档”快照（rollback=退回排队 / hold=未决占机），
-- 事后拨口档不回改旧席，保证两档语义不串。
CREATE TABLE IF NOT EXISTS half_seats (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token TEXT NOT NULL UNIQUE,
  job_id INTEGER NOT NULL,
  head_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  session_id TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_half_seats_job ON half_seats(job_id);
CREATE INDEX IF NOT EXISTS idx_half_seats_head_state ON half_seats(head_id, state);
-- 占机档的未决占用台账：一条活动未决对应一个确认席、一笔作业、一个机头。
-- 它不是开打独占闩（locks），只表示“确认席未决仍占机”。
CREATE TABLE IF NOT EXISTS half_holds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  seat_id INTEGER NOT NULL UNIQUE,
  job_id INTEGER NOT NULL,
  head_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT '未决',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  released_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_half_holds_head ON half_holds(head_id, state);
CREATE INDEX IF NOT EXISTS idx_half_holds_job ON half_holds(job_id, state);
"""


def _migrate(con: sqlite3.Connection) -> None:
    """对旧库补列；全新库的 SCHEMA 已含新列，这里幂等。"""
    cols = {r["name"] for r in con.execute("PRAGMA table_info(policy)").fetchall()}
    if "half_leave_mode" not in cols:
        con.execute(
            "ALTER TABLE policy ADD COLUMN half_leave_mode TEXT NOT NULL DEFAULT 'rollback'"
        )


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    con.executescript(SCHEMA)
    _migrate(con)
    return con


@contextmanager
def db():
    con = connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()


def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def one(con, sql, args=()):
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None


def log(con, kind: str, detail: str) -> None:
    con.execute("INSERT INTO events(kind, detail) VALUES (?, ?)", (kind, detail))
