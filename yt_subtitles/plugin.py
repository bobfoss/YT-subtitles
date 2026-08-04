"""YT Library plugin entry point."""

from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

from . import __version__
from .config import config_path, load_config
from .database import INTEGRATION_CONTRACT_VERSION, SCHEMA_VERSION, database_status
from .queries import (
    list_video_availability,
    list_video_projections,
    list_video_search_matches,
    list_video_tracks,
    load_track_cues,
    search_subtitle_video_ids,
    search_subtitles,
    subtitle_catalog_revision,
)


class YTSubtitlesPlugin:
    plugin_id = "subtitles"
    plugin_name = "YT Subtitles"
    plugin_version = __version__
    plugin_api_version = 1
    capabilities = frozenset(
        {
            "subtitle_search",
            "video_projections",
            "video_subtitle_availability",
            "video_subtitle_tracks",
            "video_subtitle_cues",
        }
    )
    browser_assets = (
        {"path": "browser.css", "type": "style"},
        {"path": "browser.js", "type": "script"},
    )

    def __init__(self) -> None:
        self._database_path: Path | None = None
        self._filter_revision = ""
        self._filter_video_ids: frozenset[str] = frozenset()
        self._video_projections: dict[str, dict[str, str]] = {}

    def start(self, context: Any) -> None:
        configured_path = str(context.plugin_config.get("config") or "").strip()
        own_config_path = context.resolve_path(configured_path) if configured_path else None
        own_config = load_config(own_config_path)
        self._database_path = config_path(own_config, "database")

    def status(self) -> dict[str, Any]:
        if self._database_path is None:
            return {
                "state": "stopped",
                "message": "Plugin has not been started",
            }
        status = database_status(self._database_path)
        state = "ready" if status.get("available") and status.get("compatible") else "unavailable"
        if status.get("available") and (
            status.get("schemaVersion") != SCHEMA_VERSION
            or status.get("integrationContractVersion") != INTEGRATION_CONTRACT_VERSION
        ):
            state = "incompatible"
        return {
            "state": state,
            "capabilities": sorted(self.capabilities),
            "database": status,
        }

    def filter_videos(self, query: str) -> dict[str, frozenset[str]]:
        status = self.status()
        if status["state"] != "ready" or self._database_path is None:
            raise RuntimeError("YT Subtitles is not ready")
        revision = subtitle_catalog_revision(self._database_path)
        if revision != self._filter_revision:
            self._filter_revision = revision
            self._video_projections = list_video_projections(self._database_path)
            self._filter_video_ids = frozenset(self._video_projections)
        search_match_ids = (
            search_subtitle_video_ids(self._database_path, query)
            if query.strip()
            else frozenset()
        )
        return {
            "video_ids": self._filter_video_ids,
            "search_match_ids": search_match_ids,
        }

    def project_videos(self, video_ids: frozenset[str]) -> list[dict[str, str]]:
        self.filter_videos("")
        return [
            dict(self._video_projections[video_id])
            for video_id in sorted(video_ids)
            if video_id in self._video_projections
        ]

    def handle_api(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
    ) -> tuple[int, Any] | None:
        if method != "GET":
            return None
        status = self.status()
        if path == "status":
            return 200, status
        if status["state"] != "ready" or self._database_path is None:
            return 503, {
                "error": "YT Subtitles is not ready",
                "plugin": status,
            }
        if path == "videos":
            try:
                return 200, list_video_availability(
                    self._database_path,
                    query.get("id") or [],
                )
            except ValueError as exc:
                return 400, {"error": str(exc)}
        if path == "matches":
            try:
                return 200, list_video_search_matches(
                    self._database_path,
                    (query.get("q") or [""])[0],
                    query.get("id") or [],
                )
            except ValueError as exc:
                return 400, {"error": str(exc)}
        path_parts = path.split("/")
        if (
            len(path_parts) == 5
            and path_parts[0] == "videos"
            and path_parts[2] == "tracks"
            and path_parts[4] == "cues"
        ):
            video_id = urllib.parse.unquote(path_parts[1])
            try:
                track_id = int(path_parts[3])
                limit = int((query.get("limit") or ["500"])[0] or 500)
                offset = int((query.get("offset") or ["0"])[0] or 0)
                return 200, load_track_cues(
                    self._database_path,
                    video_id,
                    track_id,
                    limit=limit,
                    offset=offset,
                )
            except KeyError as exc:
                return 404, {"error": str(exc.args[0])}
            except ValueError as exc:
                return 400, {"error": str(exc)}
        if path.startswith("videos/") and path.endswith("/tracks"):
            video_id = urllib.parse.unquote(path[len("videos/") : -len("/tracks")])
            return 200, list_video_tracks(self._database_path, video_id)
        if path == "search":
            search_query = (query.get("q") or [""])[0]
            try:
                limit = int((query.get("limit") or ["50"])[0] or 50)
                offset = int((query.get("offset") or ["0"])[0] or 0)
                return 200, search_subtitles(
                    self._database_path,
                    search_query,
                    limit=limit,
                    offset=offset,
                )
            except ValueError as exc:
                return 400, {"error": str(exc)}
        return None

    def handle_browser_asset(self, path: str) -> tuple[str, bytes]:
        content_types = {
            "browser.css": "text/css; charset=utf-8",
            "browser.js": "text/javascript; charset=utf-8",
        }
        if path not in content_types:
            raise KeyError(path)
        return content_types[path], Path(__file__).with_name(path).read_bytes()

    def shutdown(self) -> None:
        self._database_path = None
        self._filter_revision = ""
        self._filter_video_ids = frozenset()
        self._video_projections = {}


def create_plugin() -> YTSubtitlesPlugin:
    return YTSubtitlesPlugin()
