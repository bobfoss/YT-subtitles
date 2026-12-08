from __future__ import annotations

import sqlite3
import tempfile
import unittest
import urllib.parse
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from yt_subtitles.acquisition import (
    normalize_youtube_target,
    retrieve_subtitles,
)
from yt_subtitles.cli import build_parser
from yt_subtitles.queries import list_video_tracks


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
            self.assertNotIn("subtitleslangs", instance.options)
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

    def test_explicit_multitrack_import_removes_new_staging_files(self) -> None:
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
                    languages=["en.*"],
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

    def test_track_selection_in_real_downloader_before_any_caption_request(self) -> None:
        def track(label, ext="ttml", *, lang="en", target="", asr=False, name="", stream_name=""):
            params = {"lang": lang}
            if stream_name:
                params["name"] = stream_name
            if target:
                params["tlang"] = target
            if asr:
                params["kind"] = "asr"
            return [{"ext": ext, "url": f"https://example.invalid/{label}?{urllib.parse.urlencode(params)}",
                     "name": name}]

        manual = {"en": track("manual-en")}
        auto = {"en": track("auto-en", lang="uk", target="en", asr=True),
                "en-orig": track("original", asr=True)}
        cc = track("cc1", name="English - CC1")
        dtv = track("dtv", name="English - DTVCC1")
        foreign = {"ja": track("native-ja", lang="ja", name="Japanese"),
                   "fr": track("native-fr", lang="fr", name="French")}
        translated = {
            "en": track("dub", lang="uk", target="en", asr=True) + track("ja-asr", lang="ja", target="en", asr=True),
            "en-fr": track("fr-manual", lang="fr", target="en-fr", name="English from French"),
            "en-ja": track("ja-manual", lang="ja", target="en-ja", name="English from Japanese"),
        }
        cases = (
            ("both", manual, auto, {}, ["manual-en", "original"]),
            ("Spanish direct", {**manual, "es": track("manual-es", lang="es", name="Spanish")},
             {**auto, "es-orig": track("auto-es", lang="es", asr=True)},
             {"preferred_language": "es"}, ["manual-es", "auto-es"]),
            ("Spanish translation", foreign,
             {"es": track("dub-es", lang="uk", target="es", asr=True),
              "es-ja": track("ja-to-es", lang="ja", target="es-ja", name="Spanish from Japanese")},
             {"preferred_language": "es"}, ["ja-to-es"]),
            ("regional target", foreign, {
                "es": track("generic-es", lang="ja", target="es", asr=True),
                "es-419-ja": track("latam-es", lang="ja", target="es-419-ja")
             }, {"preferred_language": "es-419"}, ["latam-es"]),
            ("regional direct fallback", {"pt": track("generic-pt", lang="pt"),
                                          "pt-PT": track("portugal-pt", lang="pt-PT")},
             {}, {"preferred_language": "pt-br"}, ["generic-pt"]),
            ("conflicting preferred variant", {"pt-PT": track("portugal-pt", lang="pt-PT")},
             {}, {"preferred_language": "pt-br"}, []),
            ("same-language alias", manual, {**auto, "en-en": track("manual-en")}, {}, ["manual-en", "original"]),
            ("same URL for both", manual, {"en-orig": track("manual-en")}, {}, ["manual-en"]),
            ("manual and translated fallback", manual, {"en": auto["en"]}, {}, ["manual-en"]),
            ("regional manual", {"en-GB": track("regional")}, auto, {}, ["regional", "original"]),
            ("only original", {}, {"en-orig": track("original", asr=True)}, {}, ["original"]),
            ("ordinary English only", {}, {"en": track("auto-en", asr=True)}, {}, ["auto-en"]),
            ("manual only", manual, auto, {"include_automatic": False}, ["manual-en"]),
            ("automatic only", manual, auto, {"include_manual": False}, ["original"]),
            ("regional ASR", {}, {"en-GB-orig": track("uk-asr", lang="en-GB", asr=True)}, {}, ["uk-asr"]),
            ("no eligible language", {}, {"en": track("wrong-target", lang="fr", target="es")}, {}, []),
            ("all direct streams", {"en-cc": cc, "en-dtv": dtv}, {**translated, **auto, "en-en-cc": cc}, {},
             ["cc1", "dtv", "original"]),
            ("English subs on Japanese audio", {**foreign, "en": manual["en"]}, translated, {}, ["manual-en"]),
            ("original manual translation", foreign, translated, {}, ["ja-manual"]),
            ("original ASR over dubbed manual", foreign, {k: v for k, v in translated.items() if k != "en-ja"},
             {}, ["ja-asr"]),
            ("unknown original", foreign, translated, {}, []),
            ("conflicting originals", foreign, translated, {}, []),
            ("no original captions", foreign, {"en-fr": translated["en-fr"]}, {}, []),
            ("direct English without original evidence", manual, {**translated, **auto}, {}, ["manual-en", "original"]),
            ("regional original with generic captions", foreign, translated, {}, ["ja-manual"]),
            ("conflicting regional tags", {}, {"en-pt-PT": track("pt-pt", lang="pt-PT", target="en")}, {}, []),
            ("manual only does not translate", foreign, translated, {"include_automatic": False}, []),
            ("source evidence missing", {}, {"en": [{"ext": "ttml", "url": "https://example.invalid/unknown"}]}, {}, []),
            ("direct ASR in mixed key", {}, {"en": track("direct", asr=True) + translated["en"]}, {}, ["direct"]),
            ("ASR stream aliases", {}, {
                "en-orig": track("original", asr=True),
                "en": track("another-client", asr=True) + track("other-stream", asr=True, stream_name="second"),
            }, {}, ["original", "other-stream"]),
            ("original not in TTML", manual, {"en-orig": track("original", "vtt")}, {}, ["manual-en"]),
            ("explicit languages", manual, auto, {"languages": ["en", "en-orig"]}, ["manual-en", "original"]),
            ("rate limited", manual, auto, {}, ["manual-en"]),
        )
        for label, subtitles, automatic, options, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as folder:
                requested = []
                def extract(ydl, url, *, download):
                    formats = [{"url": "https://example.invalid/audio.m4a", "ext": "m4a", "acodec": "aac",
                                "vcodec": "none", "language": "ja", "language_preference": 10}]
                    if label in {"unknown original", "direct English without original evidence"}:
                        formats[0].update(language="uk", language_preference=5)
                    elif label == "conflicting originals":
                        formats.append({**formats[0], "language": "fr"})
                    elif label == "regional original with generic captions":
                        formats[0].update(language="ja-JP")
                    elif label == "conflicting regional tags":
                        formats[0].update(language="pt-BR")
                    return ydl.process_ie_result({
                        "id": "abcdefghijk", "title": "Local fixture", "extractor": "fixture",
                        "extractor_key": "Fixture", "webpage_url": url,
                        "url": "https://example.invalid/video.mp4",
                        "formats": formats,
                        "subtitles": subtitles, "automatic_captions": automatic,
                    }, download=download)

                def download_caption(ydl, filename, info, *, subtitle=False):
                    self.assertTrue(subtitle)
                    requested.append(urllib.parse.urlsplit(info["url"]).path.lstrip("/"))
                    target = urllib.parse.parse_qs(urllib.parse.urlsplit(info["url"]).query).get("tlang")
                    if target:
                        self.assertEqual(target, [options.get("preferred_language", "en")])
                    if label == "rate limited":
                        raise DownloadError("HTTP Error 429: Too Many Requests")
                    Path(filename).write_bytes(TTML.replace(b"Fetched cue", requested[-1].encode()))
                    return True, True

                with (
                    patch.object(YoutubeDL, "extract_info", autospec=True, side_effect=extract) as extract_info,
                    patch.object(YoutubeDL, "dl", autospec=True, side_effect=download_caption),
                ):
                    database = Path(folder) / "captions.sqlite3"
                    result = retrieve_subtitles(database, ["abcdefghijk"], output_directory=folder, **options)
                extract_info.assert_called_once()
                self.assertEqual(requested, expected)
                target = result["targets"][0]
                if label == "rate limited":
                    self.assertEqual(target["status"], "transient_failure")
                    self.assertIn("the en subtitle track", target["failureDetail"])
                    self.assertEqual(target["subtitleFileCount"], 0)
                else:
                    self.assertEqual(target["status"], "found" if expected else "no_track")
                    self.assertEqual(target["subtitleFileCount"], len(expected))
                    if label == "Spanish translation":
                        tracks = list_video_tracks(database, "abcdefghijk", preferred_language="es")["tracks"]
                        self.assertEqual(tracks[0]["display_label"], "Spanish (translated from Japanese)")
                    if label == "same-language alias":
                        self.assertEqual(target["subtitleLanguages"], ["en-en", "en-orig"])
                    if label in {"both", "same-language alias"}:
                        tracks = list_video_tracks(database, "abcdefghijk")["tracks"]
                        self.assertEqual([t["display_label"] for t in tracks], ["English", "English (auto-generated)"])
                        self.assertNotEqual(tracks[0]["content_sha256"], tracks[1]["content_sha256"])
                    if label in {"original manual translation", "original ASR over dubbed manual"}:
                        tracks = list_video_tracks(database, "abcdefghijk")["tracks"]
                        self.assertEqual(tracks[0]["display_label"], "English (translated from Japanese)")
                    if label == "all direct streams":
                        self.assertEqual({t["display_label"] for t in list_video_tracks(database, "abcdefghijk")["tracks"]},
                                         {"English - CC1", "English - DTVCC1", "English (auto-generated)"})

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
