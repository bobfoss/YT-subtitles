from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from yt_subtitles.database import (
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
            self.assertEqual(status["integrationContractVersion"], 1)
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
