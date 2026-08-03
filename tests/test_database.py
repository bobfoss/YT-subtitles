from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from yt_subtitles.database import database_status, initialize_database


class DatabaseTests(unittest.TestCase):
    def test_fresh_database_initializes_with_versioned_fts_schema(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "subtitles.sqlite3"

            initialize_database(database)
            status = database_status(database)

            self.assertTrue(status["available"])
            self.assertEqual(status["schemaVersion"], 1)
            self.assertEqual(status["integrationContractVersion"], 1)
            with closing(sqlite3.connect(database)) as conn:
                fts = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subtitle_search_fts'"
                ).fetchone()
            self.assertIsNotNone(fts)


if __name__ == "__main__":
    unittest.main()
