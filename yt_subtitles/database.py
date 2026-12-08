"""SQLite bootstrap and constant-time status helpers for the subtitle sidecar."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 3
INTEGRATION_CONTRACT_VERSION = 2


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
    if read_only:
        conn.execute("PRAGMA query_only = ON")
    else:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _schema_version(conn: sqlite3.Connection) -> int:
    if _table_exists(conn, "sidecar_metadata"):
        row = conn.execute(
            "SELECT value FROM sidecar_metadata WHERE key = 'schema_version'"
        ).fetchone()
        if row is not None:
            return int(row[0])
    if _table_exists(conn, "schema_migrations"):
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
        ).fetchone()
        return int(row[0]) if row else 0
    return 0


def _has_application_tables(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
            LIMIT 1
            """
        ).fetchone()
        is not None
    )


def _apply_schema(conn: sqlite3.Connection) -> None:
    # executescript commits an open transaction; keep DDL and data copies atomic.
    statement = ""
    for line in SCHEMA_PATH.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete subtitle schema statement")


def _upgrade_v2(conn: sqlite3.Connection) -> None:
    # Only these three small identity tables change. Keep all blob, revision,
    # segment and FTS pages in place, including their existing row IDs.
    columns = {
        "media_items": "media_id, title_snapshot, updated_at",
        "subtitle_tracks": (
            "track_id, media_id, source, source_track_key, language_tag, "
            "current_revision_id, created_at, updated_at"
        ),
        "current_media_payloads": "media_id, content_sha256, preferred_track_id",
    }
    for table in columns:
        if conn.execute(f"SELECT 1 FROM {table} WHERE service <> 'youtube' LIMIT 1").fetchone():
            raise RuntimeError(f"Cannot upgrade non-YouTube records in {table}")
    if conn.execute(
        "SELECT 1 FROM subtitle_tracks WHERE language_name <> '' OR track_kind <> 'unknown' LIMIT 1"
    ).fetchone():
        raise RuntimeError("Cannot discard non-placeholder track metadata in a customized v2 database")
    for table, fields in columns.items():
        conn.execute(f"CREATE TEMP TABLE saved_{table} AS SELECT {fields} FROM main.{table}")
        conn.execute(f"DROP TABLE main.{table}")
    _apply_schema(conn)
    for table, fields in columns.items():
        conn.execute(f"INSERT INTO main.{table}({fields}) SELECT {fields} FROM temp.saved_{table}")
    for table in (*columns, "subtitle_revisions"):
        if conn.execute(f"PRAGMA foreign_key_check({table})").fetchone():
            raise RuntimeError(f"Foreign key violation upgrading {table}")


def _schema_message(version: int) -> str:
    if version == 2:
        return "Run yt-subtitles init to upgrade this database in place"
    if version > SCHEMA_VERSION:
        return f"Subtitle schema {version} is newer than this plugin supports; update YT Subtitles"
    return f"Subtitle database uses alpha schema {version}; rebuild it for schema {SCHEMA_VERSION}"


def initialize_database(db_path: Path | str) -> Path:
    path = Path(db_path).resolve()
    conn = connect(path)
    try:
        if _schema_version(conn) == SCHEMA_VERSION:
            return path
        # The tracks/revisions foreign keys form a cycle. Disable delete actions
        # on this connection only; validate the rebuilt links before committing.
        conn.execute("PRAGMA foreign_keys = OFF")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            version = _schema_version(conn)
            if version == SCHEMA_VERSION:  # Another initializer finished first.
                return path
            if version == 2:
                _upgrade_v2(conn)
            elif version:
                raise RuntimeError(_schema_message(version))
            elif _has_application_tables(conn):
                raise RuntimeError("Subtitle database contains an unversioned schema; rebuild it before use")
            else:
                _apply_schema(conn)
                conn.execute(
                    "INSERT INTO catalog_stats(singleton, updated_at) VALUES (1, ?)", (utc_now(),)
                )
            conn.executemany(
                "INSERT OR REPLACE INTO sidecar_metadata(key, value) VALUES (?, ?)",
                (("schema_version", str(SCHEMA_VERSION)),
                 ("integration_contract_version", str(INTEGRATION_CONTRACT_VERSION))),
            )
    finally:
        conn.close()
    return path


def database_status(db_path: Path | str) -> dict[str, Any]:
    path = Path(db_path).resolve()
    if not path.is_file():
        return {
            "available": False,
            "compatible": False,
            "path": str(path),
            "message": "Subtitle database has not been initialized",
        }
    conn: sqlite3.Connection | None = None
    try:
        conn = connect(path, read_only=True)
        schema_version = _schema_version(conn)
        contract_row = (
            conn.execute(
                "SELECT value FROM sidecar_metadata WHERE key = 'integration_contract_version'"
            ).fetchone()
            if _table_exists(conn, "sidecar_metadata")
            else None
        )
        contract_version = int(contract_row[0]) if contract_row else 0
        compatible = schema_version == SCHEMA_VERSION
        status: dict[str, Any] = {
            "available": True,
            "compatible": compatible,
            "path": str(path),
            "databaseBytes": path.stat().st_size,
            "schemaVersion": schema_version,
            "integrationContractVersion": contract_version,
        }
        if not compatible:
            status["message"] = _schema_message(schema_version)
            return status
        stats = conn.execute("SELECT * FROM catalog_stats WHERE singleton = 1").fetchone()
        if stats is None:
            raise RuntimeError("Subtitle catalog statistics are missing")
        status.update(
            {
                "mediaCount": int(stats["media_count"]),
                "trackCount": int(stats["track_count"]),
                "payloadCount": int(stats["payload_count"]),
                "revisionCount": int(stats["revision_count"]),
                "cueCount": int(stats["cue_count"]),
                "segmentCount": int(stats["segment_count"]),
                "sourcePayloadBytes": int(stats["source_byte_count"]),
                "storedPayloadBytes": int(stats["stored_byte_count"]),
                "statsUpdatedAt": str(stats["updated_at"]),
            }
        )
        return status
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError) as exc:
        return {
            "available": False,
            "compatible": False,
            "path": str(path),
            "message": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if conn is not None:
            conn.close()


def validate_database(
    db_path: Path | str,
    *,
    verify_payloads: bool = False,
) -> dict[str, Any]:
    path = Path(db_path).resolve()
    status = database_status(path)
    if not status.get("available") or not status.get("compatible"):
        return {
            "ok": False,
            "path": str(path),
            "status": status,
            "errors": [str(status.get("message") or "Subtitle database is unavailable")],
        }
    conn = connect(path, read_only=True)
    try:
        integrity_rows = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
        foreign_key_errors = [list(row) for row in conn.execute("PRAGMA foreign_key_check")]
        stats = conn.execute("SELECT * FROM catalog_stats WHERE singleton = 1").fetchone()
        actual = {
            "media_count": int(conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0]),
            "track_count": int(
                conn.execute("SELECT COUNT(*) FROM subtitle_tracks").fetchone()[0]
            ),
            "payload_count": int(
                conn.execute("SELECT COUNT(*) FROM subtitle_payloads").fetchone()[0]
            ),
            "revision_count": int(
                conn.execute("SELECT COUNT(*) FROM subtitle_revisions").fetchone()[0]
            ),
            "cue_count": int(
                conn.execute(
                    "SELECT COALESCE(SUM(cue_count), 0) FROM subtitle_payloads"
                ).fetchone()[0]
            ),
            "segment_count": int(
                conn.execute("SELECT COUNT(*) FROM subtitle_search_segments").fetchone()[0]
            ),
            "source_byte_count": int(
                conn.execute(
                    "SELECT COALESCE(SUM(byte_length), 0) FROM subtitle_payloads"
                ).fetchone()[0]
            ),
            "stored_byte_count": int(
                conn.execute(
                    "SELECT COALESCE(SUM(length(payload_blob)), 0) FROM subtitle_payloads"
                ).fetchone()[0]
            ),
        }
        stored = {key: int(stats[key]) for key in actual}
        missing_mappings = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM (
                  SELECT DISTINCT t.media_id, r.content_sha256
                  FROM subtitle_tracks t
                  JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
                  EXCEPT
                  SELECT media_id, content_sha256
                  FROM current_media_payloads
                )
                """
            ).fetchone()[0]
        )
        stale_mappings = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM (
                  SELECT media_id, content_sha256
                  FROM current_media_payloads
                  EXCEPT
                  SELECT DISTINCT t.media_id, r.content_sha256
                  FROM subtitle_tracks t
                  JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
                )
                """
            ).fetchone()[0]
        )
        invalid_preferred_tracks = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM current_media_payloads m
                JOIN subtitle_tracks t ON t.track_id = m.preferred_track_id
                JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
                WHERE t.media_id <> m.media_id
                   OR r.content_sha256 <> m.content_sha256
                """
            ).fetchone()[0]
        )
        fts_row_count = int(
            conn.execute("SELECT COUNT(*) FROM subtitle_search_fts").fetchone()[0]
        )
        payload_errors: list[dict[str, str]] = []
        payloads_verified = 0
        if verify_payloads:
            from .payloads import decompress_payload

            for row in conn.execute(
                """
                SELECT content_sha256, compression, payload_blob, byte_length
                FROM subtitle_payloads
                """
            ):
                try:
                    decompress_payload(
                        bytes(row["payload_blob"]),
                        compression=str(row["compression"]),
                        byte_length=int(row["byte_length"]),
                        content_sha256=str(row["content_sha256"]),
                    )
                    payloads_verified += 1
                except Exception as exc:
                    payload_errors.append(
                        {
                            "contentSha256": str(row["content_sha256"]),
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
        errors: list[str] = []
        if integrity_rows != ["ok"]:
            errors.append("SQLite integrity_check failed")
        if foreign_key_errors:
            errors.append("Foreign key violations found")
        if stored != actual:
            errors.append("Catalog statistics do not match stored rows")
        if missing_mappings or stale_mappings or invalid_preferred_tracks:
            errors.append("Current media payload projection is inconsistent")
        if fts_row_count != actual["segment_count"]:
            errors.append("FTS row count does not match search segments")
        if payload_errors:
            errors.append("Canonical payload verification failed")
        return {
            "ok": not errors,
            "path": str(path),
            "errors": errors,
            "integrity": integrity_rows,
            "foreignKeyErrors": foreign_key_errors,
            "storedStats": stored,
            "actualStats": actual,
            "ftsRowCount": fts_row_count,
            "missingCurrentMappings": missing_mappings,
            "staleCurrentMappings": stale_mappings,
            "invalidPreferredTracks": invalid_preferred_tracks,
            "payloadsVerified": payloads_verified,
            "payloadErrors": payload_errors,
        }
    finally:
        conn.close()
