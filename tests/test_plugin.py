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
            status, tracks = plugin.handle_api("GET", "videos/LdkPZ8nZBEY/tracks", {})
            self.assertEqual(status, 200)
            self.assertEqual(len(tracks["tracks"]), 1)
            status, results = plugin.handle_api("GET", "search", {"q": ["resistance"]})
            self.assertEqual(status, 200)
            self.assertEqual(results["total"], 1)


if __name__ == "__main__":
    unittest.main()
