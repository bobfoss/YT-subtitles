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
    parse_filename,
    parse_time_expression,
    preflight_subtitle_files,
)
from yt_subtitles.database import database_status, validate_database
from yt_subtitles.payloads import decompress_payload
from yt_subtitles.queries import list_video_tracks, load_payload_cues, search_subtitles


TTML = b"""<?xml version="1.0" encoding="utf-8"?>
<tt xml:lang="en" xmlns="http://www.w3.org/ns/ttml">
  <body><div>
    <p begin="00:00:01.000" end="00:00:03.500">Resistance history begins.</p>
    <p begin="00:00:03.000" end="00:00:06.000">A searchable second cue.</p>
  </div></body>
</tt>
"""


class ImporterTests(unittest.TestCase):
    def test_import_identity_requires_a_youtube_video_id(self) -> None:
        identity = parse_filename("Example [LdkPZ8nZBEY].en.ttml")
        self.assertEqual(identity.video_id, "LdkPZ8nZBEY")
        with self.assertRaisesRegex(ValueError, r"\[VIDEO_ID\]"):
            parse_filename("Example.en.ttml")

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
                conn.row_factory = sqlite3.Row
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_payloads").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_tracks").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM subtitle_revisions").fetchone()[0], 2)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM current_media_payloads").fetchone()[0], 1
                )
                payload = conn.execute(
                    """
                    SELECT content_sha256, compression, payload_blob, byte_length,
                           cue_count, segment_count
                    FROM subtitle_payloads
                    """
                ).fetchone()
                self.assertEqual(payload["cue_count"], 2)
                self.assertEqual(payload["segment_count"], 1)
                self.assertLess(len(payload["payload_blob"]), payload["byte_length"])
                self.assertEqual(
                    decompress_payload(
                        payload["payload_blob"],
                        compression=payload["compression"],
                        byte_length=payload["byte_length"],
                        content_sha256=payload["content_sha256"],
                    ),
                    TTML,
                )

            tracks = list_video_tracks(database, "LdkPZ8nZBEY")
            self.assertEqual(len(tracks["tracks"]), 2)
            self.assertEqual({track["source_track_key"] for track in tracks["tracks"]}, {"en", "en-orig"})
            cues = load_payload_cues(database, first_result["contentSha256"])
            self.assertEqual(cues["cueCount"], 2)
            self.assertEqual(cues["cues"][1]["text"], "A searchable second cue.")
            results = search_subtitles(database, "searchable cue")
            self.assertEqual(results["total"], 1)
            self.assertEqual(results["hits"][0]["source_track_key"], "en-orig")
            self.assertTrue(results["totalIsExact"])
            self.assertEqual({hit["video_id"] for hit in results["hits"]}, {"LdkPZ8nZBEY"})
            prefix_results = search_subtitles(database, "search")
            self.assertEqual(prefix_results["total"], 1)
            self.assertIn("<mark>searchable</mark>", prefix_results["hits"][0]["snippet"])
            status = database_status(database)
            self.assertEqual(status["mediaCount"], 1)
            self.assertEqual(status["trackCount"], 2)
            self.assertEqual(status["payloadCount"], 1)
            self.assertEqual(status["revisionCount"], 2)
            self.assertEqual(status["cueCount"], 2)
            self.assertEqual(status["segmentCount"], 1)
            self.assertLess(status["storedPayloadBytes"], status["sourcePayloadBytes"])
            verification = validate_database(database, verify_payloads=True)
            self.assertTrue(verification["ok"])
            self.assertEqual(verification["payloadsVerified"], 1)

    def test_transcript_order_and_labels_for_file_imports_and_refetch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            def capture(key, text):
                path = root / f"Example [LdkPZ8nZBEY].{key}.ttml"
                path.write_bytes(TTML.replace(b"Resistance", text))
                import_subtitle_file(database, path)
                return path
            capture("en-orig", b"Same")
            capture("en-en", b"Same")
            fallback = capture("en", b"Different")
            def tracks():
                return list_video_tracks(database, "LdkPZ8nZBEY")["tracks"]
            rows = tracks()
            self.assertEqual([r["display_label"] for r in rows],
                             ["English", "English (auto-generated)", "English (type unknown)"])
            self.assertEqual(rows[0]["content_sha256"], rows[1]["content_sha256"])
            evidence = {"kind": "translated", "label": "English (translated from uk)"}
            self.assertTrue(import_subtitle_file(database, fallback, caption_identity=evidence)["trackUpdated"])
            self.assertFalse(import_subtitle_file(database, fallback, caption_identity=evidence)["trackUpdated"])
            import_subtitle_file(database, fallback)
            self.assertEqual(tracks()[-1]["display_label"], evidence["label"])

    def test_verified_names_for_file_only_streams_and_same_language_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "subs.sqlite3"
            for key in ("en-uYU-mmqFLq8", "en-en-uYU-mmqFLq8", "en-JkeT_87f4cc", "en-ehkg1hFWq8A"):
                path = Path(folder) / f"Example [LdkPZ8nZBEY].{key}.ttml"
                path.write_bytes(TTML)
                import_subtitle_file(db, path)
            tracks = list_video_tracks(db, "LdkPZ8nZBEY")["tracks"]
            self.assertCountEqual([t["display_label"] for t in tracks],
                                  ["English - CC1", "English - CC1", "English - DTVCC1", "English - Default"])
            import_subtitle_file(db, path, caption_identity={"kind": "manual", "label": "Name from player"})
            self.assertIn("Name from player", [t["display_label"] for t in list_video_tracks(db, "LdkPZ8nZBEY")["tracks"]])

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
            self.assertLess(report["compressionRatio"], 1.0)
            self.assertEqual(report["duplicateObservationCount"], 1)
            self.assertEqual(
                report["plannedChanges"],
                {"mediaItems": 1, "tracks": 2, "payloads": 1, "revisions": 2},
            )

            result = import_subtitle_files(database, root, batch_size=1)

            self.assertEqual(result["imported"]["filesProcessed"], 2)
            self.assertEqual(result["imported"]["filesChanged"], 2)
            self.assertEqual(result["imported"]["chunksCommitted"], 2)
            self.assertEqual(result["imported"]["rowsInserted"]["payloads"], 1)
            self.assertEqual(result["skippedDuplicateObservationCount"], 1)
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

    def test_search_maps_shared_payloads_without_unbounded_total_count(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            first = root / "First [LdkPZ8nZBEY].en.ttml"
            second = root / "Second [abcdefghijk].en.ttml"
            first.write_bytes(TTML)
            second.write_bytes(TTML)
            import_subtitle_file(database, first)
            import_subtitle_file(database, second)

            with patch("yt_subtitles.queries.MAX_EXACT_SEARCH_TOTAL", 1):
                results = search_subtitles(database, "resistance")

            self.assertEqual(results["total"], 1)
            self.assertFalse(results["totalIsExact"])
            self.assertEqual(len(results["hits"]), 2)
            self.assertEqual(
                {hit["video_id"] for hit in results["hits"]},
                {"LdkPZ8nZBEY", "abcdefghijk"},
            )
            catalog = search_subtitles(database, "", limit=1, offset=1)
            self.assertEqual(catalog["total"], 2)
            self.assertTrue(catalog["totalIsExact"])
            self.assertEqual(len(catalog["hits"]), 1)
            self.assertEqual(catalog["hits"][0]["video_id"], "abcdefghijk")
            self.assertEqual(catalog["hits"][0]["catalog_item"], 1)
            status = database_status(database)
            self.assertEqual(status["mediaCount"], 2)
            self.assertEqual(status["payloadCount"], 1)
            self.assertEqual(status["cueCount"], 2)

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
