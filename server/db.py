"""Acceso a la base de datos SQLite."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any

from .config import settings

_lock = threading.Lock()
_conn = sqlite3.connect(settings.data_path / "crossos.db", check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id          TEXT PRIMARY KEY,
    machine_id  TEXT UNIQUE NOT NULL,
    hostname    TEXT NOT NULL,
    os_family   TEXT,
    os_name     TEXT,
    token_hash  TEXT NOT NULL,
    info_json   TEXT,
    enrolled_at REAL NOT NULL,
    last_seen   REAL,
    last_ip     TEXT
);
CREATE TABLE IF NOT EXISTS metrics (
    agent_id  TEXT NOT NULL,
    ts        REAL NOT NULL,
    cpu       REAL,
    ram_pct   REAL,
    disk_pct  REAL,
    net_up    REAL,
    net_down  REAL
);
CREATE INDEX IF NOT EXISTS ix_metrics_agent_ts ON metrics(agent_id, ts);
CREATE TABLE IF NOT EXISTS transfers (
    id             TEXT PRIMARY KEY,
    src_agent      TEXT,            -- NULL = subido desde el navegador
    dst_agent      TEXT NOT NULL,
    filename       TEXT NOT NULL,
    size           INTEGER,
    sha256         TEXT,
    status         TEXT NOT NULL,
    error          TEXT,
    saved_as       TEXT,
    upload_token   TEXT,
    download_token TEXT,
    created_by     TEXT,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    ts       REAL NOT NULL,
    level    TEXT NOT NULL,
    agent_id TEXT,
    message  TEXT NOT NULL
);
"""

with _lock:
    _conn.executescript(SCHEMA)
    _conn.commit()


def execute(sql: str, params: tuple | dict = ()) -> int:
    with _lock:
        cur = _conn.execute(sql, params)
        _conn.commit()
        return cur.rowcount


def query(sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, params).fetchall()]


def query_one(sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def log_event(level: str, message: str, agent_id: str | None = None) -> None:
    execute("INSERT INTO events(ts, level, agent_id, message) VALUES (?,?,?,?)",
            (time.time(), level, agent_id, message))


def agent_public(row: dict[str, Any]) -> dict[str, Any]:
    """Versión de un agente apta para enviar a la interfaz (sin token)."""
    info = json.loads(row["info_json"]) if row.get("info_json") else {}
    return {
        "id": row["id"],
        "hostname": row["hostname"],
        "os_family": row["os_family"],
        "os_name": row["os_name"],
        "enrolled_at": row["enrolled_at"],
        "last_seen": row["last_seen"],
        "last_ip": row["last_ip"],
        "info": info,
    }
