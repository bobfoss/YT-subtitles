from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import ANY, Mock, patch

from yt_subtitles.acquisition import MAX_LOG_MESSAGES
from yt_subtitles.database import initialize_database
from yt_subtitles.importers import import_subtitle_file
from yt_subtitles.plugin import create_plugin
from yt_subtitles.queries import fts_expression, list_clip_search_matches, search_track_segments

from tests.test_importers import TTML


class FakeContext:
    def __init__(self, root: Path, config_path: Path) -> None:
        self.root = root
        self.plugin_config = {"config": str(config_path)}
        self.video_channels: dict[str, str] = {}
        self.library_video_lookup_count = 0

    def resolve_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.root / path

    def library_videos(self, video_ids):
        self.library_video_lookup_count += 1
        return tuple(
            {
                "video_id": video_id,
                "channel_id": self.video_channels.get(video_id, ""),
            }
            for video_id in video_ids
        )


class PluginTests(unittest.TestCase):
    @unittest.skipIf(fts_expression is None, "Requires YTL search_phrases_v1")
    def test_quoted_phrases_respect_clip_boundaries_and_word_order(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "yt_subtitles.sqlite3"
            config = root / "config.json"
            config.write_text("{}", encoding="utf-8")
            plugin = create_plugin()
            plugin.start(FakeContext(root, config))
            video = "abcdefghijk"
            path = root / f"Test [{video}].en.ttml"
            path.write_bytes(TTML)
            import_subtitle_file(database, path)
            query = 'begin "Resistance history"'
            self.assertEqual(plugin.filter_videos(query)["search_match_ids"], {video})
            self.assertFalse(plugin.filter_videos('"Resistance begins"')["search_match_ids"])
            self.assertFalse(plugin.filter_videos('"history resistance"')["search_match_ids"])
            self.assertFalse(plugin.filter_videos('"Resistance hist"')["search_match_ids"])
            self.assertEqual([r["offsetMs"] for r in plugin.channel_search_lines([video], query)[video]], [1000])
            clips = [{"clip_id": "inside", "source_video_id": video, "start_ms": 1000, "end_ms": 2500},
                     {"clip_id": "outside", "source_video_id": video, "start_ms": 4000, "end_ms": 6000}]
            self.assertEqual(plugin.filter_clips(query, clips)["search_match_ids"], {"inside"})
            hit, = list_clip_search_matches(database, query, clips)["hits"]
            self.assertIn("<mark>Resistance history</mark>", hit["snippet"])
            track = search_track_segments(database, video, hit["track_id"], query, start_ms=4000, end_ms=6000)
            self.assertEqual(track["total"], 0)

    def test_channel_search_groups_by_video_and_hydrates_only_the_page(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "yt_subtitles.sqlite3"
            config = root / "config.json"
            config.write_text("{}", encoding="utf-8")
            plugin = create_plugin()
            plugin.start(FakeContext(root, config))
            for video_id in ("LdkPZ8nZBEY", "abcdefghijk"):
                path = root / f"Test [{video_id}].en.ttml"
                path.write_bytes(TTML)
                import_subtitle_file(database, path)
            ids = frozenset({"abcdefghijk"})
            descriptors = plugin.scoped_search_result_descriptors("resistance", video_ids=ids)
            self.assertEqual([row["video_id"] for row in descriptors], ["abcdefghijk"])
            hits = plugin.hydrate_search_results(["abcdefghijk"], "resistance")
            self.assertEqual(set(hits), ids)
            self.assertIn("<mark>", hits["abcdefghijk"]["snippet"])
            self.assertIsInstance(hits["abcdefghijk"]["start_ms"], int)
            lines = plugin.channel_search_lines(list(ids), "resistance")["abcdefghijk"]
            digest, index = lines[0]["target"].split(":")
            self.assertEqual(len(digest), 64)
            self.assertTrue(index.isdigit())
            self.assertIn("<mark>", lines[0]["snippet"])
            across = plugin.channel_search_lines(list(ids), "resist searchable")["abcdefghijk"]
            self.assertEqual([row["offsetMs"] for row in across], [1000, 3000])
            self.assertIn("<mark>Resistance</mark>", across[0]["snippet"])
            self.assertIn("<mark>searchable</mark>", across[1]["snippet"])

    def test_worker_reports_rate_limit_during_extraction_even_with_a_full_log(self) -> None:
        class QueueStopped(BaseException):
            pass

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config.json"
            config.write_text("{}", encoding="utf-8")
            plugin = create_plugin()
            plugin.start(FakeContext(root, config))
            runtime = Mock()
            runtime.stop_requested.return_value = False
            runtime.log.side_effect = QueueStopped

            def downloader(options):
                def extract(*args, **kwargs):
                    logger = options["logger"]
                    for _ in range(MAX_LOG_MESSAGES):
                        logger.info("progress")
                    logger.warning("Unable to download subtitles: HTTP Error 429: Too Many Requests")
                    self.fail("yt-dlp continued after the queue stop")

                return nullcontext(Mock(extract_info=extract))

            with patch("yt_subtitles.acquisition._load_youtube_dl_class", return_value=downloader):
                with self.assertRaises(QueueStopped):
                    plugin.run_worker("fetch", {"video_id": "FHq90WNJge0"}, runtime)
            runtime.log.assert_called_once_with("error", "YouTube returned HTTP 429 (Too Many Requests) while fetching subtitles.")

    def test_transient_worker_failure_reports_specific_cause_in_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "yt_subtitles.config.json"
            config.write_text("{}", encoding="utf-8")
            initialize_database(root / "yt_subtitles.sqlite3")
            plugin = create_plugin()
            plugin.start(FakeContext(root, config))
            runtime = Mock()
            runtime.stop_requested.return_value = False

            cases = (
                (
                    "Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests",
                    "could not download the en subtitle track (HTTP 429: Too Many Requests)",
                ),
                ("HTTP Error 503: Service Unavailable", "HTTP 503: Service Unavailable"),
                ("The read operation timed out", "Network request timed out"),
                ("[Errno 104] Connection reset by peer", "Connection reset"),
                ("[Errno 111] Connection refused", "Connection refused"),
                ("Temporary failure in name resolution", "Temporary DNS resolution failure"),
                ("Temporary failure while loading the player", "Temporary network failure"),
                ("ProxyError for https://user:secret@host.invalid", "Proxy request failed"),
            )
            for error, detail in cases:
                with self.subTest(detail=detail):
                    runtime.reset_mock()
                    downloader = Mock()

                    def build_downloader(options):
                        def extract_info(*args, **kwargs):
                            for _ in range(MAX_LOG_MESSAGES):
                                options["logger"].info("Player progress")
                            raise RuntimeError(error)

                        downloader.extract_info.side_effect = extract_info
                        return nullcontext(downloader)

                    with patch(
                        "yt_subtitles.acquisition._load_youtube_dl_class",
                        return_value=build_downloader,
                    ):
                        result = plugin.run_worker("fetch", {"video_id": "FHq90WNJge0"}, runtime)

                    summary = f"Subtitle retrieval transient failure for FHq90WNJge0 (English): {detail}"
                    self.assertEqual(result["outcome"], "transient_failure")
                    self.assertEqual(result["message"], summary)
                    self.assertEqual(result["failed"], 1)
                    runtime.log.assert_called_with("error", summary)

    def test_channel_metric_counts_unique_known_library_channels_and_caches(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            config = root / "yt_subtitles.config.json"
            config.write_text(json.dumps({"database": str(database)}), encoding="utf-8")
            initialize_database(database)
            context = FakeContext(root, config)
            context.video_channels = {
                "abcdefghijk": "UCshared",
                "lmnopqrstuv": "UCshared",
                "zyxwvutsrqp": "UCother",
            }
            plugin = create_plugin()
            plugin.start(context)

            with patch(
                "yt_subtitles.plugin.list_video_projections",
                return_value={
                    "abcdefghijk": {},
                    "lmnopqrstuv": {},
                    "zyxwvutsrqp": {},
                    "missingmeta": {},
                },
            ):
                first = plugin.status()
                second = plugin.status()

            metrics = {metric["id"]: metric for metric in first["adminMetrics"]}
            self.assertEqual(metrics["subtitled-channels"]["value"], 2)
            self.assertEqual(second["adminMetrics"], first["adminMetrics"])
            self.assertEqual(context.library_video_lookup_count, 1)

    def test_plugin_reports_status_and_serves_namespaced_read_routes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            config = root / "yt_subtitles.config.json"
            config.write_text(json.dumps({"database": str(database)}), encoding="utf-8")
            initialize_database(database)
            subtitle = root / "Example [LdkPZ8nZBEY].en.ttml"
            subtitle.write_bytes(TTML)
            import_subtitle_file(database, subtitle)
            plugin = create_plugin()
            context = FakeContext(root, config)
            context.video_channels["LdkPZ8nZBEY"] = "UCexample"

            plugin.start(context)

            plugin_status = plugin.status()
            self.assertEqual(plugin_status["state"], "ready")
            metrics = {
                metric["id"]: metric for metric in plugin_status["adminMetrics"]
            }
            self.assertEqual(
                list(metrics),
                [
                    "subtitled-videos",
                    "subtitled-channels",
                    "subtitle-tracks",
                    "search-segments",
                    "database-size",
                ],
            )
            self.assertEqual(
                metrics["subtitled-videos"]["value"],
                plugin_status["database"]["mediaCount"],
            )
            self.assertEqual(
                metrics["subtitled-channels"]["value"],
                1,
            )
            self.assertEqual(
                metrics["subtitled-channels"]["label"],
                "Unique channels",
            )
            self.assertEqual(
                metrics["subtitle-tracks"]["value"],
                plugin_status["database"]["trackCount"],
            )
            self.assertEqual(
                metrics["search-segments"]["value"],
                plugin_status["database"]["segmentCount"],
            )
            self.assertEqual(metrics["database-size"]["format"], "bytes")
            self.assertEqual(
                metrics["database-size"]["value"],
                plugin_status["database"]["databaseBytes"],
            )
            self.assertEqual(
                plugin.browser_assets,
                (
                    {"path": "browser.css", "type": "style"},
                    {"path": "browser.js", "type": "script"},
                ),
            )
            self.assertEqual(
                plugin_status["capabilities"],
                [
                    "subtitle_search",
                    "video_projections",
                    "video_subtitle_availability",
                    "video_subtitle_cues",
                    "video_subtitle_tracks",
                    "worker_processes",
                ],
            )
            status, availability = plugin.handle_api(
                "GET",
                "videos",
                {"id": ["LdkPZ8nZBEY", "missing"]},
            )
            self.assertEqual(status, 200)
            self.assertTrue(availability["videos"]["LdkPZ8nZBEY"]["hasSubtitles"])
            self.assertEqual(availability["videos"]["LdkPZ8nZBEY"]["trackCount"], 1)
            self.assertFalse(availability["videos"]["missing"]["hasSubtitles"])
            status, tracks = plugin.handle_api("GET", "videos/LdkPZ8nZBEY/tracks", {})
            self.assertEqual(status, 200)
            self.assertEqual(len(tracks["tracks"]), 1)
            self.assertEqual(tracks["tracks"][0]["is_preferred"], 1)
            track_id = tracks["tracks"][0]["track_id"]
            status, cues = plugin.handle_api(
                "GET",
                f"videos/LdkPZ8nZBEY/tracks/{track_id}/cues",
                {"limit": ["1"], "offset": ["0"]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(cues["total"], 2)
            self.assertEqual(cues["limit"], 1)
            self.assertEqual(cues["cues"][0]["text"], "Resistance history begins.")
            status, bounded_cues = plugin.handle_api(
                "GET",
                f"videos/LdkPZ8nZBEY/tracks/{track_id}/cues",
                {"start_ms": ["1500"], "end_ms": ["3200"]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(bounded_cues["total"], 2)
            self.assertEqual(bounded_cues["startMs"], 1500)
            self.assertEqual(bounded_cues["endMs"], 3200)
            self.assertEqual(bounded_cues["cues"][0]["startMs"], 1500)
            self.assertEqual(bounded_cues["cues"][1]["endMs"], 3200)
            status, track_matches = plugin.handle_api(
                "GET",
                f"videos/LdkPZ8nZBEY/tracks/{track_id}/search",
                {"q": ["resist history"], "limit": ["1"], "offset": ["0"]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(track_matches["total"], 1)
            self.assertEqual(track_matches["limit"], 1)
            self.assertIn("<mark>Resistance</mark>", track_matches["matches"][0]["snippet"])
            status, bounded_track_matches = plugin.handle_api(
                "GET",
                f"videos/LdkPZ8nZBEY/tracks/{track_id}/search",
                {
                    "q": ["search"],
                    "start_ms": ["3600"],
                    "end_ms": ["5000"],
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(bounded_track_matches["total"], 1)
            self.assertEqual(bounded_track_matches["matches"][0]["startMs"], 3600)
            self.assertIn(
                "<mark>searchable</mark>",
                bounded_track_matches["matches"][0]["snippet"],
            )
            status, excluded_track_matches = plugin.handle_api(
                "GET",
                f"videos/LdkPZ8nZBEY/tracks/{track_id}/search",
                {
                    "q": ["resistance"],
                    "start_ms": ["3600"],
                    "end_ms": ["5000"],
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(excluded_track_matches["total"], 0)
            status, results = plugin.handle_api("GET", "search", {"q": ["resistance"]})
            self.assertEqual(status, 200)
            self.assertEqual(results["total"], 1)
            self.assertEqual(results["hits"][0]["media_title"], "Example")
            status, catalog = plugin.handle_api("GET", "search", {"q": [""]})
            self.assertEqual(status, 200)
            self.assertEqual(catalog["total"], 1)
            self.assertEqual(catalog["hits"][0]["video_id"], "LdkPZ8nZBEY")
            self.assertEqual(catalog["hits"][0]["catalog_item"], 1)
            video_filter = plugin.filter_videos("")
            self.assertEqual(video_filter["video_ids"], frozenset({"LdkPZ8nZBEY"}))
            self.assertEqual(video_filter["search_match_ids"], frozenset())
            self.assertEqual(
                plugin.project_videos(frozenset({"LdkPZ8nZBEY", "missing"})),
                [{"video_id": "LdkPZ8nZBEY", "title": "Example"}],
            )
            search_filter = plugin.filter_videos("resistance")
            self.assertEqual(
                search_filter["search_match_ids"],
                frozenset({"LdkPZ8nZBEY"}),
            )
            clips = [
                {
                    "clip_id": "UgkxInside",
                    "source_video_id": "LdkPZ8nZBEY",
                    "start_ms": 1_000,
                    "end_ms": 2_500,
                },
                {
                    "clip_id": "UgkxOutside",
                    "source_video_id": "LdkPZ8nZBEY",
                    "start_ms": 4_000,
                    "end_ms": 6_000,
                },
            ]
            clip_filter = plugin.filter_clips("resist", clips)
            self.assertEqual(
                clip_filter["clip_ids"],
                frozenset({"UgkxInside", "UgkxOutside"}),
            )
            self.assertEqual(
                clip_filter["search_match_ids"],
                frozenset({"UgkxInside"}),
            )
            status, clip_matches = plugin.handle_api(
                "GET",
                "clip-matches",
                {
                    "q": ["resist"],
                    "clip": [
                        "UgkxInside|LdkPZ8nZBEY|1000|2500",
                        "UgkxOutside|LdkPZ8nZBEY|4000|6000",
                    ],
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(clip_matches["clipIds"], ["UgkxInside", "UgkxOutside"])
            self.assertEqual(
                [hit["clip_id"] for hit in clip_matches["hits"]],
                ["UgkxInside"],
            )
            self.assertIn("<mark>Resistance</mark>", clip_matches["hits"][0]["snippet"])
            status, matches = plugin.handle_api(
                "GET",
                "matches",
                {"q": ["resistance"], "id": ["LdkPZ8nZBEY"]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(matches["hits"][0]["video_id"], "LdkPZ8nZBEY")
            self.assertIn("<mark>", matches["hits"][0]["snippet"])
            content_type, browser_script = plugin.handle_browser_asset("browser.js")
            browser_script = browser_script.replace(b"\r\n", b"\n")
            self.assertEqual(content_type, "text/javascript; charset=utf-8")
            self.assertIn(b"YTLibraryBrowserPlugins", browser_script)
            self.assertIn(b"browserApi.apiVersion !== 2", browser_script)
            self.assertIn(b"preset: {", browser_script)
            self.assertIn(
                b"preset: {\n        id: 'subtitled',\n        label: 'Subtitled',",
                browser_script,
            )
            self.assertIn(
                b"searchField: {\n        key: 'subtitles',\n        label: 'Subtitles',"
                b"\n        defaultEnabled: false,",
                browser_script,
            )
            self.assertNotIn(b"homeDefaultEnabled", browser_script)
            self.assertIn(b"presentLabel: 'subtitles'", browser_script)
            self.assertIn(b"absentLabel: 'no subtitles'", browser_script)
            self.assertNotIn(b"presentDisabledPreferenceKey", browser_script)
            self.assertNotIn(b"absentDisabledPreferenceKey", browser_script)
            self.assertNotIn(b"forceRelevance", browser_script)
            self.assertIn(b"appliesToKinds: ['videos', 'clips']", browser_script)
            self.assertIn(b"clipFacet: {", browser_script)
            self.assertIn(b"sort: 'newest'", browser_script)
            self.assertIn(b"browserApi.features?.entityCards !== 1", browser_script)
            self.assertIn(b"browserApi.features?.searchResultPresentations !== 1", browser_script)
            self.assertIn(b"entityCards: {", browser_script)
            self.assertIn(b"capability: 'video_subtitle_availability'", browser_script)
            self.assertIn(b"primaryMetadata: [metadata]", browser_script)
            self.assertIn(b"resultPresentation: {", browser_script)
            self.assertIn(b"render: renderSearchResultPresentation", browser_script)
            self.assertNotIn(b"decorateCoreResults", browser_script)
            self.assertNotIn(b"decorateCoreResultCard", browser_script)
            self.assertNotIn(b"videosWithSubtitles", browser_script)
            self.assertIn(b"host.requestJson('videos'", browser_script)
            self.assertIn(b"host.requestJson('matches'", browser_script)
            self.assertIn(b"host.ui.searchHighlight.snippetHtml", browser_script)
            self.assertIn(b"summary.dataset.subtitleSearchMatch", browser_script)
            self.assertIn(b"hit.dataset.subtitleSearchMatch", browser_script)
            self.assertNotIn(b"function snippetHtml", browser_script)
            self.assertIn(b"subtitle-availability-icon", browser_script)
            self.assertIn(b"No videos with subtitles.", browser_script)
            self.assertIn(b"data-subtitle-toggle", browser_script)
            self.assertIn(b"Hide transcript", browser_script)
            self.assertNotIn(b"data-subtitle-more", browser_script)
            self.assertIn(b"data-subtitle-scroll", browser_script)
            self.assertIn(b"data-subtitle-search-input", browser_script)
            self.assertIn(b"data-subtitle-search-clear", browser_script)
            self.assertIn(b"CUE_SCROLL_THRESHOLD", browser_script)
            self.assertIn(b"'search' : 'cues'", browser_script)
            self.assertIn(b"clipDetail: {", browser_script)
            self.assertIn(b"render: renderClipPanel", browser_script)
            self.assertIn(b"params.start_ms = panel.dataset.subtitleStartMs", browser_script)
            content_type, browser_styles = plugin.handle_browser_asset("browser.css")
            self.assertEqual(content_type, "text/css; charset=utf-8")
            self.assertIn(b".subtitle-panel", browser_styles)
            self.assertIn(b".subtitle-hit-snippet", browser_styles)
            self.assertIn(b".layout-compact .body:has([data-subtitle-search-match])", browser_styles)
            self.assertNotIn(b".subtitle-hit-snippet mark", browser_styles)
            self.assertIn(b"max-height: none", browser_styles)
            self.assertIn(b".subtitle-toggle-chevron", browser_styles)
            self.assertIn(b"rotate(90deg)", browser_styles)
            self.assertIn(b".subtitle-availability", browser_styles)
            self.assertIn(b".subtitle-cue-scroll", browser_styles)
            self.assertIn(b"overflow: auto", browser_styles)
            self.assertIn(b".subtitle-transcript-search", browser_styles)
            self.assertNotIn(b".subtitle-load-more", browser_styles)
            self.assertNotIn(b".subtitle-availability-host", browser_styles)

    def test_livestream_retry_uses_broadcast_end_and_only_requeues_due_misses(self) -> None:
        now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = root / "yt_subtitles.config.json"
            database = root / "subtitles.sqlite3"
            config.write_text(json.dumps({"database": str(database)}), encoding="utf-8")
            initialize_database(database)
            existing = root / "Existing [LdkPZ8nZBEY].en.ttml"
            existing.write_bytes(TTML)
            import_subtitle_file(database, existing)
            plugin = create_plugin()
            plugin.start(FakeContext(root, config))
            ids = ("due________", "too_soon___", "old_end____", "unknown_end", "not_checked",
                   "unavailable", "LdkPZ8nZBEY", "live_miss__", "live_due___", "regular____", "regular_new")
            videos = [
                {"video_id": video_id, "video_type": "livestream", "broadcast_status": "ended",
                 "broadcast_ended_at": (now - timedelta(days=2)).isoformat(), "upload_date": "2026-10-01"}
                for video_id in ids
            ]
            videos[2].update(broadcast_ended_at="2026-12-06T11:59:59Z", upload_date="2026-12-08")
            videos[3].update(broadcast_ended_at=None, upload_date="2026-12-08")
            videos[7]["broadcast_ended_at"] = (now - timedelta(hours=5, minutes=59)).isoformat()
            videos[8]["broadcast_ended_at"] = (now - timedelta(hours=6)).isoformat()
            for video in videos[-2:]:
                video.update(video_type="video", upload_date="2026-12-04")
            context = Mock(broadcast_retry_window=timedelta(hours=72))
            videos[0]["broadcast_ended_at"] = (now - context.broadcast_retry_window).isoformat()
            context.library_videos.return_value = videos
            context.recently_ended_videos.return_value = videos[:-2]
            context.latest_worker_outcomes.return_value = {
                video_id: {"outcome": "no_track", "finished_at": (now - timedelta(hours=6)).isoformat()}
                for video_id in ids if video_id != "not_checked"
            }
            outcomes = context.latest_worker_outcomes.return_value
            outcomes["too_soon___"]["finished_at"] = (now - timedelta(hours=5, minutes=59)).isoformat()
            outcomes["unavailable"]["outcome"] = "unavailable"
            for video_id in ("live_miss__", "live_due___", "regular____"):
                outcomes[video_id]["finished_at"] = (now - timedelta(days=1)).isoformat()
            with patch("yt_subtitles.plugin.datetime", wraps=datetime) as clock:
                clock.now.return_value = now
                update = list(plugin.plan_worker("fetch", context, {"hook": "recent_broadcast_retry"}))
                context.recently_ended_videos.assert_called_once_with(
                    since=now - context.broadcast_retry_window, through=now,
                )
                context.latest_worker_outcomes.assert_called_with(
                    "fetch", scope="en", include_unscoped=True, subject_ids=list(ids[:-2]),
                )
                context.library_videos.assert_not_called()
                regular = list(plugin.plan_worker("fetch", context, {"hook": "video_scan"}))
                context.broadcast_retry_window = timedelta(hours=12)
                for hook in ("recent_broadcast_retry", "video_scan"):
                    with self.subTest(hook=hook):
                        tasks = list(plugin.plan_worker("fetch", context, {"hook": hook}))
                        self.assertNotIn("due________", [task["video_id"] for task in tasks])
                context.recently_ended_videos.assert_called_with(
                    since=now - context.broadcast_retry_window, through=now,
                )

            self.assertEqual([task["video_id"] for task in update], ["due________", "live_due___"])
            self.assertEqual([task["video_id"] for task in regular],
                             ["due________", "not_checked", "live_due___", "regular____"])

    def test_fetch_worker_plans_missing_videos_and_runs_acquisition(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "subtitles.sqlite3"
            config = root / "yt_subtitles.config.json"
            config.write_text(
                json.dumps(
                    {
                        "database": str(database),
                        "download_directory": str(root / "transcripts"),
                        "youtube_cookies": str(root / "cookies.txt"),
                        "proxy": "socks5h://127.0.0.1:1080",
                    }
                ),
                encoding="utf-8",
            )
            (root / "cookies.txt").write_text("cookies", encoding="utf-8")
            initialize_database(database)
            subtitle = root / "Existing [LdkPZ8nZBEY].en.ttml"
            subtitle.write_bytes(TTML)
            import_subtitle_file(database, subtitle)
            plugin = create_plugin()
            plugin.start(FakeContext(root, config))

            planning = Mock()
            planning.library_videos.return_value = [
                {"video_id": "LdkPZ8nZBEY", "title": "Existing"},
                {"video_id": "abcdefghijk", "title": "Missing"},
                {
                    "video_id": "mnopqrstuvw",
                    "title": "Recently checked",
                    "upload_date": (
                        datetime.now(timezone.utc) - timedelta(days=1)
                    ).isoformat(),
                },
            ]
            planning.latest_worker_outcomes.return_value = {
                "mnopqrstuvw": {
                    "outcome": "no_track",
                    "finished_at": datetime.now(timezone.utc)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                }
            }
            tasks = list(plugin.plan_worker("fetch", planning, {}))

            self.assertEqual(
                tasks,
                [
                    {
                        "task_id": "abcdefghijk",
                        "subject_id": "abcdefghijk",
                        "video_id": "abcdefghijk",
                        "title": "Missing",
                        "payload": {"preferred_language": "en"},
                        "outcome_scope": "en",
                    }
                ],
            )
            process = plugin.worker_processes()[0]
            self.assertEqual(process["service"], "youtube")
            self.assertEqual(process["adminSurface"], "advanced")
            self.assertEqual(process["hooks"], ("video_scan", "clip_scan", "recent_broadcast_retry"))
            self.assertNotIn("adminActions", process)

            targeted_tasks = list(
                plugin.plan_worker(
                    "fetch",
                    planning,
                    {
                        "video_id": ["LdkPZ8nZBEY", "abcdefghijk"],
                        "video_ids": ["zzzzzzzzzzz,abcdefghijk", "mnopqrstuvw"],
                    },
                )
            )
            self.assertEqual(
                targeted_tasks,
                [
                    {
                        "task_id": "abcdefghijk",
                        "subject_id": "abcdefghijk",
                        "video_id": "abcdefghijk",
                        "title": "Missing",
                        "payload": {"preferred_language": "en"},
                        "outcome_scope": "en",
                    },
                    {
                        "task_id": "zzzzzzzzzzz",
                        "subject_id": "zzzzzzzzzzz",
                        "video_id": "zzzzzzzzzzz",
                        "title": "",
                        "payload": {"preferred_language": "en"},
                        "outcome_scope": "en",
                    },
                ],
            )
            with self.assertRaisesRegex(ValueError, "YouTube video ID"):
                list(
                    plugin.plan_worker(
                        "fetch",
                        planning,
                        {"video_id": ["not-a-video-id"]},
                    )
                )

            hooked_tasks = list(
                plugin.plan_worker(
                    "fetch",
                    planning,
                    {
                        "hook": "video_scan",
                        "video_id": ["abcdefghijk"],
                    },
                )
            )
            self.assertEqual(hooked_tasks, targeted_tasks[:1])

            manual_tasks = list(
                plugin.plan_worker(
                    "fetch",
                    planning,
                    {
                        "hook": "video_scan",
                        "video_id": ["mnopqrstuvw"],
                        "manual": True,
                    },
                )
            )
            self.assertEqual(
                [task["video_id"] for task in manual_tasks],
                ["mnopqrstuvw"],
            )

            planning.latest_worker_outcomes.return_value["mnopqrstuvw"][
                "finished_at"
            ] = (
                datetime.now(timezone.utc) - timedelta(days=2)
            ).isoformat(timespec="seconds").replace("+00:00", "Z")
            recent_video_retry = list(plugin.plan_worker("fetch", planning, {}))
            self.assertEqual(
                [task["video_id"] for task in recent_video_retry],
                ["abcdefghijk", "mnopqrstuvw"],
            )

            planning.library_clips.return_value = [
                {
                    "clip_id": "UgkxWorkerClip",
                    "source_video_id": "abcdefghijk",
                    "source_title": "Missing",
                    "start_ms": 1_000,
                    "end_ms": 2_000,
                }
            ]
            clip_hooked_tasks = list(
                plugin.plan_worker(
                    "fetch",
                    planning,
                    {"hook": "clip_scan", "clip_id": ["UgkxWorkerClip"]},
                )
            )
            self.assertEqual(clip_hooked_tasks, targeted_tasks[:1])

            runtime = Mock()
            runtime.stop_requested.return_value = False
            acquisition = {
                "targets": [
                    {
                        "status": "found",
                        "subtitleFileCount": 2,
                        "messages": ["downloaded"],
                    }
                ]
            }
            with patch(
                "yt_subtitles.plugin.retrieve_subtitles",
                return_value=acquisition,
            ) as retrieve:
                result = plugin.run_worker(
                    "fetch",
                    {"video_id": "abcdefghijk"},
                    runtime,
                )

            self.assertEqual(result["outcome"], "found")
            self.assertEqual(result["found"], 1)
            retrieve.assert_called_once_with(
                database,
                ["abcdefghijk"],
                preferred_language="en",
                output_directory=root / "transcripts" / "en",
                cookie_file=root / "cookies.txt",
                proxy_url="socks5h://127.0.0.1:1080",
                on_rate_limit=ANY,
            )
            runtime.log.assert_any_call("debug", "downloaded")


    def test_language_setting_persists_and_queued_jobs_keep_their_language(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = root / "subs.sqlite3"
            config = root / "settings.json"
            config.write_text('{"database":"subs.sqlite3","unknown_option":"keep"}', encoding="utf-8")
            context = Mock(plugin_config={"config": str(config)})
            context.resolve_path.side_effect = Path
            plugin = create_plugin()
            plugin.start(context)
            source = root / "Example [abcdefghijk].en.ttml"
            source.write_bytes(TTML)
            import_subtitle_file(db, source)
            planner = Mock()
            planner.library_videos.return_value = [{"video_id": "abcdefghijk", "title": "Example"}]
            planner.latest_worker_outcomes.return_value = {}
            self.assertEqual(list(plugin.plan_worker("fetch", planner, {})), [])
            self.assertEqual(plugin.admin_select_settings()[0]["value"], "en")

            with self.assertRaises(ValueError):
                plugin.save_admin_select_setting("preferred-language", ["en", "es"])
            self.assertEqual(plugin.save_admin_select_setting("preferred-language", "es"), "es")
            tasks = list(plugin.plan_worker("fetch", planner, {}))
            planner.latest_worker_outcomes.assert_called_with("fetch", scope="es", include_unscoped=False)
            self.assertEqual([(t["task_id"], t["outcome_scope"]) for t in tasks],
                             [("abcdefghijk:es", "es")])

            restarted = create_plugin()
            restarted.start(context)
            self.assertEqual(restarted.admin_select_settings()[0]["value"], "es")
            self.assertIn('"unknown_option": "keep"', config.read_text(encoding="utf-8"))
            self.assertIn("Spanish", restarted.worker_processes()[0]["confirm"])
            restarted.save_admin_select_setting("preferred-language", "en")
            runtime = Mock()
            runtime.stop_requested.return_value = False
            with patch("yt_subtitles.plugin.retrieve_subtitles", return_value={"targets": [{"status": "no_track"}]}) as retrieve:
                result = restarted.run_worker("fetch", tasks[0], runtime)
            self.assertEqual(retrieve.call_args.kwargs["preferred_language"], "es")
            self.assertIn("No eligible Spanish captions", result["message"])

            spanish = root / "Example [abcdefghijk].es.ttml"
            spanish.write_bytes(TTML.replace(b'xml:lang="en"', b'xml:lang="es"'))
            import_subtitle_file(db, spanish)
            restarted.save_admin_select_setting("preferred-language", "es")
            self.assertEqual(list(restarted.plan_worker("fetch", planner, {})), [])
            status, details = restarted.handle_api("GET", "videos/abcdefghijk/tracks", {})
            self.assertEqual(status, 200)
            self.assertEqual([track["language_tag"] for track in details["tracks"]], ["es", "en"])


if __name__ == "__main__":
    unittest.main()
