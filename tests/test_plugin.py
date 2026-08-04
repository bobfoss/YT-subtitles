from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from yt_subtitles.database import initialize_database
from yt_subtitles.importers import import_subtitle_file
from yt_subtitles.plugin import create_plugin

from tests.test_importers import TTML


class FakeContext:
    def __init__(self, root: Path, config_path: Path) -> None:
        self.root = root
        self.plugin_config = {"config": str(config_path)}

    def resolve_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.root / path


class PluginTests(unittest.TestCase):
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

            plugin.start(FakeContext(root, config))

            self.assertEqual(plugin.status()["state"], "ready")
            self.assertEqual(
                plugin.browser_assets,
                (
                    {"path": "browser.css", "type": "style"},
                    {"path": "browser.js", "type": "script"},
                ),
            )
            self.assertEqual(
                plugin.status()["capabilities"],
                [
                    "subtitle_search",
                    "video_projections",
                    "video_subtitle_availability",
                    "video_subtitle_cues",
                    "video_subtitle_tracks",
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
            status, matches = plugin.handle_api(
                "GET",
                "matches",
                {"q": ["resistance"], "id": ["LdkPZ8nZBEY"]},
            )
            self.assertEqual(status, 200)
            self.assertEqual(matches["hits"][0]["video_id"], "LdkPZ8nZBEY")
            self.assertIn("<mark>", matches["hits"][0]["snippet"])
            content_type, browser_script = plugin.handle_browser_asset("browser.js")
            self.assertEqual(content_type, "text/javascript; charset=utf-8")
            self.assertIn(b"YTLibraryBrowserPlugins", browser_script)
            self.assertIn(b"preset: {", browser_script)
            self.assertIn(b"presentLabel: 'subtitles'", browser_script)
            self.assertIn(b"absentLabel: 'no subtitles'", browser_script)
            self.assertNotIn(b"presentDisabledPreferenceKey", browser_script)
            self.assertNotIn(b"absentDisabledPreferenceKey", browser_script)
            self.assertIn(b"forceRelevance: 'query'", browser_script)
            self.assertIn(b"sort: 'newest'", browser_script)
            self.assertIn(b"decorateCoreResultCard", browser_script)
            self.assertIn(b"host.requestJson('matches'", browser_script)
            self.assertIn(b"subtitle-availability-icon", browser_script)
            self.assertIn(b"No videos with subtitles.", browser_script)
            self.assertIn(b"data-subtitle-toggle", browser_script)
            self.assertIn(b"Hide transcript", browser_script)
            self.assertIn(b"data-subtitle-more", browser_script)
            content_type, browser_styles = plugin.handle_browser_asset("browser.css")
            self.assertEqual(content_type, "text/css; charset=utf-8")
            self.assertIn(b".subtitle-panel", browser_styles)
            self.assertIn(b".subtitle-toggle-chevron", browser_styles)
            self.assertIn(b"rotate(90deg)", browser_styles)
            self.assertIn(b".subtitle-availability", browser_styles)


if __name__ == "__main__":
    unittest.main()
