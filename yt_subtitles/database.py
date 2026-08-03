"""SQLite bootstrap and status helpers for the subtitle sidecar."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1
INTEGRATION_CONTRACT_VERSION = 1


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def connect(db_path: Path | str, *, read_only: bool = False) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if read_only:
        if not path.is_file():
            raise FileNotFoundError(f"Subtitle database not found: {path}")
        connection_target = f"{path.as_uri()}?mode=ro"
        conn = sqlite3.connect(connection_target, timeout=60, uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 60000")
    conn.execute("PRAGMA foreign_keys = ON")
    if not read_only:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def initialize_database(db_path: Path | str) -> Path:
    path = Path(db_path).resolve()
    conn = connect(path)
    try:
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        with conn:
            conn.executescript(schema)
            applied_at = utc_now()
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, applied_at),
            )
            conn.execute(
                "INSERT OR REPLACE INTO sidecar_metadata(key, value) VALUES (?, ?)",
                ("integration_contract_version", str(INTEGRATION_CONTRACT_VERSION)),
            )
    finally:
        conn.close()
    return path


def database_status(db_path: Path | str) -> dict[str, Any]:
    path = Path(db_path).resolve()
    if not path.is_file():
        return {
            "available": False,
            "path": str(path),
            "message": "Subtitle database has not been initialized",
        }
    conn = connect(path, read_only=True)
    try:
        schema_version = int(
            conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        )
        contract_row = conn.execute(
            "SELECT value FROM sidecar_metadata WHERE key = 'integration_contract_version'"
        ).fetchone()
        return {
            "available": True,
            "path": str(path),
            "schemaVersion": schema_version,
            "integrationContractVersion": int(contract_row[0]) if contract_row else 0,
            "mediaCount": int(conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0]),
            "trackCount": int(conn.execute("SELECT COUNT(*) FROM subtitle_tracks").fetchone()[0]),
            "payloadCount": int(conn.execute("SELECT COUNT(*) FROM subtitle_payloads").fetchone()[0]),
            "revisionCount": int(conn.execute("SELECT COUNT(*) FROM subtitle_revisions").fetchone()[0]),
            "cueCount": int(conn.execute("SELECT COUNT(*) FROM subtitle_cues").fetchone()[0]),
        }
    finally:
        conn.close()
