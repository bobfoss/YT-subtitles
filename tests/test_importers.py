from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from yt_subtitles.importers import import_subtitle_file, parse_time_expression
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


if __name__ == "__main__":
    unittest.main()
