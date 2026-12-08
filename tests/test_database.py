from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from yt_subtitles.database import (
    INTEGRATION_CONTRACT_VERSION,
    SCHEMA_VERSION,
    database_status,
    initialize_database,
    validate_database,
)


class DatabaseTests(unittest.TestCase):
    def test_fresh_database_initializes_with_versioned_fts_schema(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "subtitles.sqlite3"

            initialize_database(database)
            status = database_status(database)

            self.assertTrue(status["available"])
            self.assertTrue(status["compatible"])
            self.assertEqual(status["schemaVersion"], SCHEMA_VERSION)
            self.assertEqual(status["integrationContractVersion"], INTEGRATION_CONTRACT_VERSION)
            self.assertEqual(status["mediaCount"], 0)
            self.assertEqual(status["cueCount"], 0)
            with closing(sqlite3.connect(database)) as conn:
                fts = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subtitle_search_fts'"
                ).fetchone()
                cues = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subtitle_cues'"
                ).fetchone()
                migrations = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
                ).fetchone()
            self.assertIsNotNone(fts)
            self.assertIsNone(cues)
            self.assertIsNone(migrations)
            self.assertTrue(validate_database(database)["ok"])

    def make_v2(self, db: Path) -> None:
        import hashlib
        import zlib

        from tests.test_importers import TTML

        digest = hashlib.sha256(TTML).hexdigest()
        blob = zlib.compress(TTML)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript((Path(__file__).parent / "fixtures/schema_v2.sql").read_text("utf-8"))
            conn.executescript("""
                INSERT INTO sidecar_metadata VALUES ('schema_version','2'),('integration_contract_version','1');
                INSERT INTO media_items VALUES ('youtube','LdkPZ8nZBEY','Example','now');
                INSERT INTO subtitle_tracks(track_id,service,media_id,source,source_track_key,language_tag,
                                            is_original,created_at,updated_at)
                VALUES (7,'youtube','LdkPZ8nZBEY','file','en-en','en',NULL,'now','now'),
                       (9,'youtube','LdkPZ8nZBEY','file','en-orig','en',1,'now','now');
            """)
            conn.execute("INSERT INTO subtitle_payloads VALUES (?,'ttml','binary','zlib',?,?,2,1,'now')",
                         (digest, blob, len(TTML)))
            conn.executemany("INSERT INTO subtitle_revisions VALUES (?,?,?,'now','sample',?)",
                             [(70, 7, digest, '{"caption":{"kind":"manual","label":"English - CC1"}}'),
                              (90, 9, digest, '{}')])
            conn.execute("UPDATE subtitle_tracks SET current_revision_id=track_id*10")
            conn.execute("INSERT INTO current_media_payloads VALUES ('youtube','LdkPZ8nZBEY',?,9)", (digest,))
            conn.execute("INSERT INTO subtitle_search_segments VALUES (20,?,0,1000,6000,'A searchable cue')",
                         (digest,))
            conn.execute("INSERT INTO catalog_stats VALUES (1,1,2,1,2,2,1,?,?,'now')", (len(TTML), len(blob)))

    def test_v2_upgrade_keeps_captions_identity_and_search(self) -> None:
        from yt_subtitles.queries import list_video_tracks, search_subtitles

        with tempfile.TemporaryDirectory() as temp_dir:
            db = Path(temp_dir) / "subs.sqlite3"
            self.make_v2(db)
            initialize_database(db)
            initialize_database(db)
            with closing(sqlite3.connect(db)) as conn:
                for table in ("media_items", "subtitle_tracks", "current_media_payloads"):
                    fields = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    self.assertFalse(fields & {"service", "language_name", "track_kind", "is_original"})
            tracks = list_video_tracks(db, "LdkPZ8nZBEY")["tracks"]
            self.assertEqual([(t["track_id"], t["revision_id"], t["display_label"]) for t in tracks],
                             [(7, 70, "English - CC1"), (9, 90, "English (auto-generated)")])
            self.assertEqual([hit["track_id"] for hit in search_subtitles(db, "searchable")["hits"]], [9])
            self.assertTrue(validate_database(db, verify_payloads=True)["ok"])

    def test_upgrade_refuses_unexpected_v2_values_instead_of_discarding_them(self) -> None:
        for table, field, value in (("media_items", "service", "other"),
                                    ("subtitle_tracks", "language_name", "Named stream"),
                                    ("subtitle_tracks", "track_kind", "manual")):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp_dir:
                db = Path(temp_dir) / "subs.sqlite3"
                self.make_v2(db)
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute(f"UPDATE {table} SET {field}=?", (value,))
                with self.assertRaisesRegex(RuntimeError, "Cannot"):
                    initialize_database(db)
                self.assertEqual(database_status(db)["schemaVersion"], 2)

    def test_failed_v2_upgrade_rolls_back_table_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Path(temp_dir) / "subs.sqlite3"
            self.make_v2(db)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE current_media_payloads SET preferred_track_id=404")
            with self.assertRaisesRegex(RuntimeError, "Foreign key violation"):
                initialize_database(db)
            self.assertEqual(database_status(db)["schemaVersion"], 2)
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT service, is_original FROM subtitle_tracks WHERE track_id=9")
                                 .fetchone(), ("youtube", 1))

    def test_alpha_schema_mismatch_requires_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "subtitles.sqlite3"
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)"
                )
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (1, '2026-08-03T00:00:00Z')"
                )
                conn.commit()

            with self.assertRaisesRegex(RuntimeError, "rebuild it for schema"):
                initialize_database(database)

            status = database_status(database)
            self.assertTrue(status["available"])
            self.assertFalse(status["compatible"])
            self.assertEqual(status["schemaVersion"], 1)


if __name__ == "__main__":
    unittest.main()
