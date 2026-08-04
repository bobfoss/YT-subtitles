from __future__ import annotations

import sqlite3
import tempfile
import unittest
import urllib.parse
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from yt_subtitles.acquisition import (
    normalize_youtube_target,
    retrieve_subtitles,
)
from yt_subtitles.cli import build_parser


TTML = b"""<?xml version="1.0" encoding="utf-8"?>
<tt xmlns="http://www.w3.org/ns/ttml" xml:lang="en">
  <body><div><p begin="00:00:01.000" end="00:00:03.000">Fetched cue.</p></div></body>
</tt>
"""


class FakeYoutubeDL:
    instances: list["FakeYoutubeDL"] = []

    def __init__(self, options) -> None:
        self.options = options
        self.calls: list[tuple[str, bool]] = []
        self.__class__.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def extract_info(self, url: str, *, download: bool):
        self.calls.append((url, download))
        video_id = (urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("v") or [""])[0]
        cookie_file = self.options.get("cookiefile")
        if cookie_file:
            Path(cookie_file).write_text("yt-dlp working state", encoding="utf-8")
        if video_id == "abcdefghijk":
            return {
                "id": video_id,
                "title": "No subtitle video",
                "requested_subtitles": None,
            }
        output_directory = Path(self.options["outtmpl"]).parents[1]
        output_directory = output_directory / video_id[:2]
        output_directory.mkdir(parents=True, exist_ok=True)
        subtitle = output_directory / f"Fetched Example [{video_id}].en.ttml"
        subtitle.write_bytes(TTML)
        return {
            "id": video_id,
            "title": "Fetched Example",
            "requested_subtitles": {
                "en": {"ext": "ttml", "filepath": str(subtitle)}
            },
        }


class FailingYoutubeDL(FakeYoutubeDL):
    def extract_info(self, url: str, *, download: bool):
        self.options["logger"].warning(
            "The provided YouTube account cookies are no longer valid"
        )
        raise RuntimeError("LOGIN_REQUIRED")


class DuplicateSubtitleYoutubeDL(FakeYoutubeDL):
    def extract_info(self, url: str, *, download: bool):
        self.calls.append((url, download))
        video_id = (
            urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("v") or [""]
        )[0]
        output_directory = Path(self.options["outtmpl"]).parents[1] / video_id[:2]
        output_directory.mkdir(parents=True, exist_ok=True)
        english = output_directory / f"Fetched Example [{video_id}].en.ttml"
        original = output_directory / f"Fetched Example [{video_id}].en-orig.ttml"
        english.write_bytes(TTML)
        original.write_bytes(TTML)
        return {
            "id": video_id,
            "title": "Fetched Example",
            "requested_subtitles": {
                "en": {"ext": "ttml", "filepath": str(english)},
                "en-orig": {"ext": "ttml", "filepath": str(original)},
            },
        }


class AcquisitionTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeYoutubeDL.instances.clear()
        FailingYoutubeDL.instances.clear()

    def test_normalize_youtube_target_accepts_only_direct_video_identity(self) -> None:
        self.assertEqual(
            normalize_youtube_target("-R3PbSzyD9I"),
            ("-R3PbSzyD9I", "https://www.youtube.com/watch?v=-R3PbSzyD9I"),
        )
        self.assertEqual(
            normalize_youtube_target(
                "https://www.youtube.com/shorts/LdkPZ8nZBEY?feature=share"
            ),
            ("LdkPZ8nZBEY", "https://www.youtube.com/watch?v=LdkPZ8nZBEY"),
        )
        with self.assertRaisesRegex(ValueError, "direct"):
            normalize_youtube_target("https://www.youtube.com/results?search_query=test")
        with self.assertRaisesRegex(ValueError, "YouTube"):
            normalize_youtube_target("https://example.com/watch?v=LdkPZ8nZBEY")

    def test_retrieve_downloads_ttml_with_disposable_cookies_and_imports(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            output = root / "captures"
            cookies = root / "cookies.txt"
            cookies.write_text("original cookie export", encoding="utf-8")

            with patch(
                "yt_subtitles.acquisition._load_youtube_dl_class",
                return_value=FakeYoutubeDL,
            ):
                result = retrieve_subtitles(
                    database,
                    ["LdkPZ8nZBEY", "https://youtu.be/abcdefghijk"],
                    output_directory=output,
                    cookie_file=cookies,
                    proxy_url="socks5h://127.0.0.1:1080",
                )

            instance = FakeYoutubeDL.instances[0]
            self.assertEqual(cookies.read_text(encoding="utf-8"), "original cookie export")
            self.assertNotEqual(Path(instance.options["cookiefile"]), cookies)
            self.assertFalse(Path(instance.options["cookiefile"]).exists())
            self.assertTrue(instance.options["skip_download"])
            self.assertTrue(instance.options["writesubtitles"])
            self.assertTrue(instance.options["writeautomaticsub"])
            self.assertEqual(instance.options["subtitlesformat"], "ttml")
            self.assertEqual(instance.options["subtitleslangs"], ["en.*"])
            self.assertEqual(instance.options["proxy"], "socks5h://127.0.0.1:1080")
            self.assertTrue(all(download for _, download in instance.calls))
            self.assertEqual(result["requestedCount"], 2)
            self.assertEqual(result["subtitleFileCount"], 1)
            self.assertEqual(result["newFileCount"], 1)
            self.assertEqual(result["retainedFileCount"], 0)
            self.assertEqual(result["removedImportedFileCount"], 1)
            self.assertEqual(result["importedFileCount"], 1)
            self.assertEqual(result["importedChangedCount"], 1)
            self.assertEqual(result["statusCounts"]["found"], 1)
            self.assertEqual(result["statusCounts"]["no_track"], 1)
            self.assertEqual(result["errorCount"], 0)
            self.assertFalse(
                (output / "Ld" / "Fetched Example [LdkPZ8nZBEY].en.ttml").exists()
            )
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM media_items").fetchone()[0],
                    1,
                )

    def test_retrieve_classifies_authentication_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with patch(
                "yt_subtitles.acquisition._load_youtube_dl_class",
                return_value=FailingYoutubeDL,
            ):
                result = retrieve_subtitles(
                    root / "subtitles.sqlite3",
                    ["LdkPZ8nZBEY"],
                    output_directory=root / "captures",
                    import_downloads=False,
                )

        self.assertEqual(result["statusCounts"]["authentication_failure"], 1)
        self.assertEqual(result["errorCount"], 1)
        self.assertEqual(result["targets"][0]["status"], "authentication_failure")

    def test_retrieve_removes_new_staging_files_after_database_import(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            output = root / "captures"
            with patch(
                "yt_subtitles.acquisition._load_youtube_dl_class",
                return_value=DuplicateSubtitleYoutubeDL,
            ):
                result = retrieve_subtitles(
                    database,
                    ["LdkPZ8nZBEY"],
                    output_directory=output,
                )

            target = result["targets"][0]
            self.assertEqual(target["subtitleFileCount"], 2)
            self.assertEqual(target["retainedFileCount"], 0)
            self.assertEqual(target["removedImportedFileCount"], 2)
            self.assertEqual(target["subtitleLanguages"], ["en", "en-orig"])
            self.assertEqual(result["subtitleFileCount"], 2)
            self.assertEqual(result["retainedFileCount"], 0)
            self.assertEqual(result["removedImportedFileCount"], 2)
            self.assertFalse(
                (output / "Ld" / "Fetched Example [LdkPZ8nZBEY].en.ttml").exists()
            )
            self.assertFalse(
                (output / "Ld" / "Fetched Example [LdkPZ8nZBEY].en-orig.ttml").exists()
            )
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM subtitle_tracks").fetchone()[0],
                    2,
                )
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM subtitle_payloads").fetchone()[0],
                    1,
                )

    def test_retrieve_download_only_keeps_capture_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output = root / "captures"
            with patch(
                "yt_subtitles.acquisition._load_youtube_dl_class",
                return_value=FakeYoutubeDL,
            ):
                result = retrieve_subtitles(
                    root / "subtitles.sqlite3",
                    ["LdkPZ8nZBEY"],
                    output_directory=output,
                    import_downloads=False,
                )

            capture = output / "Ld" / "Fetched Example [LdkPZ8nZBEY].en.ttml"
            self.assertTrue(capture.is_file())
            self.assertEqual(result["retainedFileCount"], 1)
            self.assertEqual(result["removedImportedFileCount"], 0)
            self.assertEqual(result["targets"][0]["files"], [str(capture.resolve())])
            self.assertFalse((root / "subtitles.sqlite3").exists())

    def test_retrieve_never_removes_a_preexisting_capture(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output = root / "captures"
            capture = output / "Ld" / "Fetched Example [LdkPZ8nZBEY].en.ttml"
            capture.parent.mkdir(parents=True)
            capture.write_bytes(TTML)
            with patch(
                "yt_subtitles.acquisition._load_youtube_dl_class",
                return_value=FakeYoutubeDL,
            ):
                result = retrieve_subtitles(
                    root / "subtitles.sqlite3",
                    ["LdkPZ8nZBEY"],
                    output_directory=output,
                )

            self.assertTrue(capture.is_file())
            self.assertEqual(result["retainedFileCount"], 1)
            self.assertEqual(result["removedImportedFileCount"], 0)
            self.assertEqual(result["targets"][0]["files"], [str(capture.resolve())])

    def test_retrieve_keeps_staging_file_when_import_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output = root / "captures"
            with (
                patch(
                    "yt_subtitles.acquisition._load_youtube_dl_class",
                    return_value=FakeYoutubeDL,
                ),
                patch(
                    "yt_subtitles.acquisition.import_subtitle_file",
                    side_effect=RuntimeError("database write failed"),
                ),
            ):
                result = retrieve_subtitles(
                    root / "subtitles.sqlite3",
                    ["LdkPZ8nZBEY"],
                    output_directory=output,
                )

            capture = output / "Ld" / "Fetched Example [LdkPZ8nZBEY].en.ttml"
            self.assertTrue(capture.is_file())
            self.assertEqual(result["targets"][0]["status"], "permanent_failure")
            self.assertEqual(result["retainedFileCount"], 1)
            self.assertEqual(result["removedImportedFileCount"], 0)
            self.assertEqual(result["targets"][0]["files"], [str(capture.resolve())])

    def test_retrieve_rejects_duplicate_ids_before_network_access(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("yt_subtitles.acquisition._load_youtube_dl_class") as loader:
                with self.assertRaisesRegex(ValueError, "unique"):
                    retrieve_subtitles(
                        Path(temp_dir) / "subtitles.sqlite3",
                        ["LdkPZ8nZBEY", "https://youtu.be/LdkPZ8nZBEY"],
                        output_directory=Path(temp_dir) / "captures",
                    )
            loader.assert_not_called()

    def test_fetch_cli_accepts_dash_leading_ids_without_ambiguity(self) -> None:
        args = build_parser().parse_args(
            ["fetch", "--video-id=-R3PbSzyD9I", "--automatic-only"]
        )

        self.assertEqual(args.video_id, ["-R3PbSzyD9I"])
        self.assertTrue(args.automatic_only)
        self.assertFalse(args.manual_only)


if __name__ == "__main__":
    unittest.main()
