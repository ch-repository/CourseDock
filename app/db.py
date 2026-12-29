from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import current_app, g

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect_db(path: str | Path) -> sqlite3.Connection:
    path_str = str(path)
    if path_str != ":memory:":
        Path(path_str).expanduser().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path_str, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _ensure_schema_columns(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(daily_plans)").fetchall()}
    if "extra_ids" in columns:
        return
    try:
        conn.execute("ALTER TABLE daily_plans ADD COLUMN extra_ids TEXT NOT NULL DEFAULT '[]'")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise


def init_db_path(path: str | Path) -> None:
    conn = connect_db(path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _ensure_schema_columns(conn)
        conn.execute("PRAGMA user_version = 2")
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect_db(current_app.config["DATABASE_PATH"])
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
