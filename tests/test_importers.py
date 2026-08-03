from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from yt_subtitles.importers import (
    SubtitleImportPreflightError,
    import_subtitle_file,
    import_subtitle_files,
    parse_time_expression,
    preflight_subtitle_files,
)
from yt_subtitles.queries import list_video_tracks, search_subtitles


TTML = b"""<?xml version="1.0" encoding="utf-8"?>
<tt xml:lang="en" xmlns="http://www.w3.org/ns/ttml">
  <body><div>
    <p begin="00:00:01.000" end="00:00:03.500">Resistance history begins.</p>
    <p begin="00:00:03.000" end="00:00:06.000">A searchable second cue.</p>
  </div></body>
</tt>
"""


class ImporterTests(unittest.TestCase):
    def test_time_parser_supports_clock_and_unit_expressions(self) -> None:
        self.assertEqual(parse_time_expression("00:01:02.500"), 62_500)
        self.assertEqual(parse_time_expression("2.5s"), 2_500)
        self.assertEqual(parse_time_expression("250ms"), 250)

    def test_import_deduplicates_payload_and_preserves_track_identities(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            first = root / "Example [LdkPZ8nZBEY].en.ttml"
            second = root / "Example [LdkPZ8nZBEY].en-orig.ttml"
            first.write_bytes(TTML)
            second.write_bytes(TTML)

            first_result = import_subtitle_file(database, first)
            second_result = import_subtitle_file(database, second)
            repeated_result = import_subtitle_file(database, first)

            self.assertTrue(first_result["payloadInserted"])
            self.assertFalse(second_result["payloadInserted"])
            self.assertFalse(repeated_result["payloadInserted"])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_payloads").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_tracks").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_revisions").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_cues").fetchone()[0], 2)

            tracks = list_video_tracks(database, "LdkPZ8nZBEY")
            self.assertEqual(len(tracks["tracks"]), 2)
            self.assertEqual({track["source_track_key"] for track in tracks["tracks"]}, {"en", "en-orig"})
            results = search_subtitles(database, "searchable cue")
            self.assertEqual(results["total"], 1)
            self.assertEqual({hit["video_id"] for hit in results["hits"]}, {"LdkPZ8nZBEY"})

    def test_preflight_reports_deduplication_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            first_dir = root / "first"
            second_dir = root / "second"
            first_dir.mkdir()
            second_dir.mkdir()
            (first_dir / "Example [LdkPZ8nZBEY].en.ttml").write_bytes(TTML)
            (second_dir / "Example [LdkPZ8nZBEY].en.ttml").write_bytes(TTML)
            (first_dir / "Example [LdkPZ8nZBEY].en-orig.ttml").write_bytes(TTML)
            (first_dir / "Example [LdkPZ8nZBEY].readable.txt").write_text(
                "Readable derivative", encoding="utf-8"
            )

            report = preflight_subtitle_files(database, root)

            self.assertFalse(database.exists())
            self.assertEqual(report["inputFileCount"], 4)
            self.assertEqual(report["supportedFileCount"], 3)
            self.assertEqual(report["ignoredFileCount"], 1)
            self.assertEqual(report["ignoredExtensions"], {".txt": 1})
            self.assertEqual(report["uniqueVideoCount"], 1)
            self.assertEqual(report["uniqueTrackCount"], 2)
            self.assertEqual(report["uniquePayloadCount"], 1)
            self.assertEqual(report["uniqueRevisionCount"], 2)
            self.assertEqual(report["cueCount"], 2)
            self.assertEqual(report["segmentCount"], 1)
            self.assertEqual(report["duplicateObservationCount"], 1)
            self.assertEqual(
                report["plannedChanges"],
                {"mediaItems": 1, "tracks": 2, "payloads": 1, "revisions": 2},
            )

            result = import_subtitle_files(database, root)

            self.assertEqual(len(result["imported"]), 2)
            self.assertEqual(len(result["skippedDuplicateObservations"]), 1)
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_tracks").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_payloads").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_revisions").fetchone()[0], 2)

    def test_batch_preflight_failure_prevents_partial_import(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            (root / "Example [LdkPZ8nZBEY].en.ttml").write_bytes(TTML)
            (root / "Broken [abcdefghijk].en.ttml").write_text(
                "not XML", encoding="utf-8"
            )

            with self.assertRaises(SubtitleImportPreflightError) as raised:
                import_subtitle_files(database, root)

            self.assertEqual(raised.exception.report["errorCount"], 1)
            self.assertFalse(database.exists())

    def test_reimport_does_not_change_stored_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            subtitle = root / "Example [LdkPZ8nZBEY].en.ttml"
            subtitle.write_bytes(TTML)

            with patch(
                "yt_subtitles.importers.utc_now",
                side_effect=["2026-08-03T10:00:00Z", "2026-08-03T11:00:00Z"],
            ):
                first = import_subtitle_file(database, subtitle)
                repeated = import_subtitle_file(database, subtitle)

            self.assertTrue(first["mediaInserted"])
            self.assertTrue(first["trackInserted"])
            self.assertTrue(first["revisionInserted"])
            self.assertFalse(repeated["mediaInserted"])
            self.assertFalse(repeated["mediaUpdated"])
            self.assertFalse(repeated["trackInserted"])
            self.assertFalse(repeated["trackUpdated"])
            self.assertFalse(repeated["revisionInserted"])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT updated_at FROM media_items WHERE media_id = 'LdkPZ8nZBEY'"
                    ).fetchone()[0],
                    "2026-08-03T10:00:00Z",
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT updated_at FROM subtitle_tracks WHERE media_id = 'LdkPZ8nZBEY'"
                    ).fetchone()[0],
                    "2026-08-03T10:00:00Z",
                )


if __name__ == "__main__":
    unittest.main()
