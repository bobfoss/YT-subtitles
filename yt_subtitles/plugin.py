"""YT Library plugin entry point."""

from __future__ import annotations

import threading
import time
import urllib.parse
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .acquisition import (
    MAX_ACQUISITION_BATCH_SIZE,
    YOUTUBE_VIDEO_ID,
    retrieve_subtitles,
)
from .config import config_path, load_config, optional_config_path, save_preferred_language
from .database import INTEGRATION_CONTRACT_VERSION, SCHEMA_VERSION, database_status
from .languages import DEFAULT_LANGUAGE, LANGUAGES, language_name, normalize_language
from .queries import (
    channel_search_lines,
    MAX_VIDEO_BATCH_SIZE,
    list_video_availability,
    list_video_ids_with_language,
    list_clip_search_matches,
    list_video_projections,
    list_video_search_matches,
    list_video_tracks,
    load_track_cues,
    search_track_segments,
    search_subtitle_video_ids,
    search_subtitles,
    subtitle_catalog_revision,
)


RECENT_UPLOAD_WINDOW = timedelta(days=7)
RECENT_NO_TRACK_RETRY = timedelta(days=1)
RECENT_LIVESTREAM_NO_TRACK_RETRY = timedelta(hours=6)


def _utc_datetime(value: Any, *, require_timezone: bool = False) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        if require_timezone:
            return None
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _recent_video_reference(video: dict[str, Any]) -> datetime | None:
    if video.get("video_type") == "livestream":
        if video.get("broadcast_status") == "ended":
            return _utc_datetime(video.get("broadcast_ended_at"), require_timezone=True)
        return None
    return _utc_datetime(video.get("upload_date"))


def _targeted_video_ids(params: dict[str, Any]) -> tuple[str, ...] | None:
    targeted = False
    requested: list[str] = []
    for name in ("video_id", "video_ids"):
        if name not in params:
            continue
        targeted = True
        raw_values = params.get(name)
        if isinstance(raw_values, str) or not isinstance(raw_values, Iterable):
            values = (raw_values,)
        else:
            values = raw_values
        for raw_value in values:
            requested.extend(
                video_id
                for part in str(raw_value or "").split(",")
                if (video_id := part.strip())
            )
    if not targeted:
        return None
    video_ids = tuple(dict.fromkeys(requested))
    if not video_ids:
        raise ValueError("At least one video_id is required for targeted fetching")
    if len(video_ids) > MAX_ACQUISITION_BATCH_SIZE:
        raise ValueError(
            f"At most {MAX_ACQUISITION_BATCH_SIZE} video IDs may be targeted"
        )
    invalid = next(
        (video_id for video_id in video_ids if not YOUTUBE_VIDEO_ID.fullmatch(video_id)),
        "",
    )
    if invalid:
        raise ValueError(f"Expected an 11-character YouTube video ID: {invalid}")
    return video_ids


def _targeted_clip_ids(params: dict[str, Any]) -> tuple[str, ...] | None:
    targeted = False
    requested: list[str] = []
    for name in ("clip_id", "clip_ids"):
        if name not in params:
            continue
        targeted = True
        raw_values = params.get(name)
        if isinstance(raw_values, str) or not isinstance(raw_values, Iterable):
            values = (raw_values,)
        else:
            values = raw_values
        for raw_value in values:
            requested.extend(
                clip_id
                for part in str(raw_value or "").split(",")
                if (clip_id := part.strip())
            )
    if not targeted:
        return None
    clip_ids = tuple(dict.fromkeys(requested))
    if not clip_ids:
        raise ValueError("At least one clip_id is required for targeted fetching")
    if len(clip_ids) > MAX_ACQUISITION_BATCH_SIZE:
        raise ValueError(f"At most {MAX_ACQUISITION_BATCH_SIZE} clip IDs may be targeted")
    return clip_ids


class YTSubtitlesPlugin:
    plugin_id = "subtitles"
    plugin_name = "YT Subtitles"
    plugin_version = __version__
    plugin_api_version = 2
    required_host_features = frozenset({
        "library_video_lookup_v1", "admin_select_settings_v1", "worker_outcome_scopes_v1",
        "broadcast_retry_window_v1",
    })
    capabilities = frozenset(
        {
            "subtitle_search",
            "video_projections",
            "video_subtitle_availability",
            "video_subtitle_tracks",
            "video_subtitle_cues",
            "worker_processes",
        }
    )
    browser_assets = (
        {"path": "browser.css", "type": "style"},
        {"path": "browser.js", "type": "script"},
    )

    def __init__(self) -> None:
        self._database_path: Path | None = None
        self._config: dict[str, Any] = {}
        self._config_lock = threading.Lock()
        self._host_context: Any | None = None
        self._channel_metric_catalog_revision = ""
        self._channel_metric_refreshed_at = 0.0
        self._channel_metric_value: int | None = None
        self._filter_revision = ""
        self._filter_video_ids: frozenset[str] = frozenset()
        self._video_projections: dict[str, dict[str, str]] = {}

    def start(self, context: Any) -> None:
        configured_path = str(context.plugin_config.get("config") or "").strip()
        own_config_path = context.resolve_path(configured_path) if configured_path else None
        own_config = load_config(own_config_path)
        self._config = own_config
        self._database_path = config_path(own_config, "database")
        self._host_context = context

    def _subtitled_channel_count(self, catalog_revision: str) -> int | None:
        if self._database_path is None or self._host_context is None:
            return None
        now = time.monotonic()
        if (
            self._channel_metric_value is not None
            and catalog_revision == self._channel_metric_catalog_revision
            and now - self._channel_metric_refreshed_at < 300
        ):
            return self._channel_metric_value
        try:
            video_ids = list_video_projections(self._database_path)
            library_videos = self._host_context.library_videos(video_ids)
            value = len(
                {
                    str(video.get("channel_id") or "").strip()
                    for video in library_videos
                    if str(video.get("channel_id") or "").strip()
                }
            )
        except Exception:
            return self._channel_metric_value
        self._channel_metric_catalog_revision = catalog_revision
        self._channel_metric_refreshed_at = now
        self._channel_metric_value = value
        return value

    def admin_select_settings(self) -> tuple[dict[str, Any], ...]:
        tag = self._config["preferred_language"]
        options = {**LANGUAGES, tag: language_name(tag)}
        return ({
            "id": "preferred-language",
            "label": "Preferred subtitle language",
            "description": "Applies to new fetches and which transcript opens first. Saving does not queue any jobs.",
            "value": tag,
            "options": [
                {"value": code, "label": label}
                for code, label in sorted(options.items(), key=lambda item: item[1].casefold())
            ],
        },)

    def save_admin_select_setting(self, setting_id: str, value: str) -> str:
        if setting_id != "preferred-language":
            raise ValueError("Unknown subtitle setting")
        with self._config_lock:
            tag = save_preferred_language(self._config, value)
            self._config = {**self._config, "preferred_language": tag}
            return tag

    def worker_processes(self) -> tuple[dict[str, Any], ...]:
        try:
            max_in_flight = max(
                1,
                min(20, int(self._config.get("worker_max_in_flight", 4))),
            )
        except (TypeError, ValueError):
            max_in_flight = 4
        language = language_name(self._config.get("preferred_language", DEFAULT_LANGUAGE))
        hooks = ["video_scan", "clip_scan", "recent_broadcast_retry"]
        if self._config.get("hook_library_update") is True:
            hooks.append("library_update")
        return (
            {
                "id": "fetch",
                "name": "Fetch subtitles",
                "description": (
                    f"Queue subtitle retrieval for library videos without {language} subtitles."
                ),
                "service": "youtube",
                "maxInFlight": max_in_flight,
                "adminSurface": "advanced",
                "buttonLabel": "Fetch subtitles",
                "confirm": (
                    f"Queue subtitle retrieval for library videos without {language} subtitles? "
                    "The common worker queue can be stopped and resumed."
                ),
                "hooks": tuple(hooks),
            },
        )

    def plan_worker(
        self,
        worker_id: str,
        context: Any,
        params: dict[str, Any],
    ) -> Iterable[dict[str, Any]]:
        if worker_id != "fetch":
            raise KeyError(worker_id)
        status = self.status()
        if status["state"] != "ready" or self._database_path is None:
            raise RuntimeError("YT Subtitles is not ready")
        language = self._config["preferred_language"]
        try:
            stale_days = max(
                0,
                min(3650, int(self._config.get("acquisition_stale_days", 30))),
            )
        except (TypeError, ValueError):
            stale_days = 30
        now = datetime.now(timezone.utc)
        default_cutoff = now - timedelta(days=stale_days)
        requested_video_ids = _targeted_video_ids(params)
        requested_clip_ids = _targeted_clip_ids(params)
        recent_retry = params.get("hook") == "recent_broadcast_retry"
        manual = params.get("manual") is True and not recent_retry
        if requested_video_ids is not None and requested_clip_ids is not None:
            raise ValueError("Target either video IDs or clip IDs, not both")

        if recent_retry:
            library_videos = list(context.recently_ended_videos(since=now - context.broadcast_retry_window, through=now))
            if not library_videos:
                return ()
            outcome_options = {"subject_ids": [video["video_id"] for video in library_videos]}
        else:
            library_videos = list(context.library_videos())
            outcome_options = {}
        latest_outcomes = context.latest_worker_outcomes(
            "fetch", scope=language, include_unscoped=language == DEFAULT_LANGUAGE, **outcome_options,
        )
        videos_by_id = {
            video_id: video
            for video in library_videos
            if (video_id := str(video.get("video_id") or "").strip())
        }

        def due_without_track(video_id: str) -> bool:
            if manual:
                return True
            outcome = latest_outcomes.get(video_id) or {}
            outcome_name = str(outcome.get("outcome") or "")
            video = videos_by_id.get(video_id, {})
            reference = _recent_video_reference(video)
            livestream = video.get("video_type") == "livestream"
            window = context.broadcast_retry_window if livestream else RECENT_UPLOAD_WINDOW
            fresh = reference is not None and timedelta(0) <= now - reference <= window
            if recent_retry and (outcome_name != "no_track" or not fresh):
                return False
            if outcome_name not in {
                "no_track",
                "unavailable",
                "permanent_failure",
            }:
                return True
            checked_at = _utc_datetime(outcome.get("finished_at"))
            if checked_at is None:
                return not recent_retry
            cutoff = default_cutoff
            if outcome_name == "no_track" and fresh and reference is not None:
                interval = RECENT_NO_TRACK_RETRY
                if livestream:
                    interval = RECENT_LIVESTREAM_NO_TRACK_RETRY
                    # Checks made while live cannot use up the post-broadcast cooldown.
                    checked_at = max(checked_at, reference)
                cutoff = max(default_cutoff, now - interval)
            return checked_at <= cutoff

        if requested_clip_ids is not None:
            requested_set = frozenset(requested_clip_ids)
            clip_sources = {
                str(clip.get("clip_id") or "").strip(): (
                    str(clip.get("source_video_id") or "").strip(),
                    str(clip.get("source_title") or ""),
                )
                for clip in context.library_clips()
                if str(clip.get("clip_id") or "").strip() in requested_set
            }
            missing = next(
                (clip_id for clip_id in requested_clip_ids if clip_id not in clip_sources),
                "",
            )
            if missing:
                raise ValueError(f"Clip is not available in the library: {missing}")
            candidates = (
                (source_video_id, title)
                for clip_id in requested_clip_ids
                for source_video_id, title in (clip_sources[clip_id],)
                if source_video_id
            )
        elif requested_video_ids is None:
            candidates = (
                (video_id, str(video.get("title") or ""))
                for video in library_videos
                if (video_id := str(video.get("video_id") or "").strip())
            )
        else:
            requested_set = frozenset(requested_video_ids)
            titles = {
                video_id: str(video.get("title") or "")
                for video in library_videos
                if (video_id := str(video.get("video_id") or "").strip())
                and video_id in requested_set
            }
            candidates = (
                (video_id, titles.get(video_id, ""))
                for video_id in requested_video_ids
            )

        candidate_titles: dict[str, str] = {}
        for video_id, title in candidates:
            candidate_titles.setdefault(video_id, title)
        existing_video_ids = list_video_ids_with_language(
            self._database_path, language,
            candidate_titles if recent_retry or requested_video_ids is not None or requested_clip_ids is not None else None,
        )
        return (
            {
                "task_id": video_id if language == DEFAULT_LANGUAGE else f"{video_id}:{language}",
                "subject_id": video_id,
                "video_id": video_id,
                "title": title,
                "payload": {"preferred_language": language},
                "outcome_scope": language,
            }
            for video_id, title in candidate_titles.items()
            if video_id not in existing_video_ids
            and due_without_track(video_id)
        )

    def run_worker(
        self,
        worker_id: str,
        task: dict[str, Any],
        runtime: Any,
    ) -> dict[str, Any]:
        if worker_id != "fetch":
            raise KeyError(worker_id)
        if self._database_path is None:
            raise RuntimeError("YT Subtitles is not ready")
        video_id = str(task.get("video_id") or task.get("subject_id") or "").strip()
        if not video_id:
            raise ValueError("Fetch subtitles task requires a video ID")
        if runtime.stop_requested():
            return {
                "outcome": "cancelled",
                "processed": 0,
                "skipped": 1,
                "message": "Cancelled before subtitle retrieval started",
            }
        # Pre-existing unscoped tasks were queued under the English-only policy.
        language = normalize_language((task.get("payload") or {}).get("preferred_language", DEFAULT_LANGUAGE))
        label = language_name(language)
        result = retrieve_subtitles(
            self._database_path,
            [video_id],
            preferred_language=language,
            output_directory=config_path(self._config, "download_directory") / language,
            cookie_file=optional_config_path(self._config, "youtube_cookies"),
            proxy_url=str(self._config.get("proxy") or ""),
            on_rate_limit=lambda: runtime.log("error", "YouTube returned HTTP 429 (Too Many Requests) while fetching subtitles."),
        )
        target = result["targets"][0]
        outcome = str(target["status"])
        for message in target.get("messages") or []:
            runtime.log("debug", str(message))
        if outcome == "found":
            track_count = int(target.get("subtitleFileCount") or 0)
            removed_file_count = int(target.get("removedImportedFileCount") or 0)
            message = f"Fetched {track_count} subtitle track(s) for {video_id} ({label})"
            if removed_file_count:
                message += (
                    f"; removed {removed_file_count} imported staging file(s)"
                )
            level = "info"
        elif outcome == "no_track":
            message = f"No eligible {label} captions for {video_id}"
            level = "warn"
        else:
            message = f"Subtitle retrieval {outcome.replace('_', ' ')} for {video_id} ({label})"
            if outcome == "transient_failure" and target.get("failureDetail"):
                message += f": {target['failureDetail']}"
            level = "error" if outcome != "unavailable" else "warn"
        runtime.log(level, message)
        failed = outcome not in {"found", "no_track"}
        return {
            "outcome": outcome,
            "processed": 1,
            "found": 1 if outcome == "found" else 0,
            "failed": 1 if failed else 0,
            "skipped": 1 if outcome == "no_track" else 0,
            "message": message,
        }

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
        plugin_status = {
            "state": state,
            "capabilities": sorted(self.capabilities),
            "database": status,
        }
        if state == "ready":
            admin_metrics = [
                {
                    "id": "subtitled-videos",
                    "label": "Subtitled videos",
                    "value": int(status["mediaCount"]),
                    "format": "integer",
                    "description": "Videos with at least one stored subtitle track.",
                },
                {
                    "id": "subtitle-tracks",
                    "label": "Subtitle tracks",
                    "value": int(status["trackCount"]),
                    "format": "integer",
                    "description": "Distinct stored language and source track identities.",
                },
                {
                    "id": "search-segments",
                    "label": "Search segments",
                    "value": int(status["segmentCount"]),
                    "format": "integer",
                    "description": "Bounded transcript segments indexed for full-text search.",
                },
                {
                    "id": "database-size",
                    "label": "Database size",
                    "value": int(status["databaseBytes"]),
                    "format": "bytes",
                    "description": "Current on-disk size of the YT Subtitles database file.",
                },
            ]
            channel_count = self._subtitled_channel_count(
                str(status.get("statsUpdatedAt") or "")
            )
            if channel_count is not None:
                admin_metrics.insert(
                    1,
                    {
                        "id": "subtitled-channels",
                        "label": "Unique channels",
                        "value": channel_count,
                        "format": "integer",
                        "description": (
                            "Distinct known YT Library channels among videos with "
                            "stored subtitles."
                        ),
                    },
                )
            plugin_status["adminMetrics"] = admin_metrics
        return plugin_status

    def scoped_search_result_descriptors(self, query: str, *, video_ids: frozenset[str]) -> list[dict[str, Any]]:
        if self._database_path is None or self._host_context is None:
            return []
        ids = search_subtitle_video_ids(self._database_path, query, video_ids=video_ids)
        return [
            {
                "id": video["video_id"], "video_id": video["video_id"],
                "title": video.get("title") or "",
                "newest_at": video.get("upload_date") or "",
                "oldest_at": video.get("upload_date") or "",
            }
            for video in self._host_context.library_videos(sorted(ids))
        ]

    def hydrate_search_results(self, ids: list[str], query: str) -> dict[str, dict[str, Any]]:
        if self._database_path is None:
            return {}
        return {
            hit["video_id"]: hit
            for start in range(0, len(ids), MAX_VIDEO_BATCH_SIZE)
            for hit in list_video_search_matches(
                self._database_path, query, ids[start:start + MAX_VIDEO_BATCH_SIZE],
            )["hits"]
        }

    def channel_search_lines(self, video_ids: list[str], query: str) -> dict[str, list[dict]]:
        return channel_search_lines(self._database_path, video_ids, query) if self._database_path else {}

    def channel_search_video_ids(self, query: str, *, video_ids: frozenset[str]) -> frozenset[str]:
        return search_subtitle_video_ids(self._database_path, query, video_ids=video_ids) if self._database_path else frozenset()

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

    def filter_clips(
        self,
        query: str,
        clips: Iterable[dict[str, Any]],
    ) -> dict[str, frozenset[str]]:
        status = self.status()
        if status["state"] != "ready" or self._database_path is None:
            raise RuntimeError("YT Subtitles is not ready")
        clip_rows = list(clips)
        self.filter_videos("")
        clip_ids = {
            str(clip.get("clip_id") or "").strip()
            for clip in clip_rows
            if str(clip.get("source_video_id") or "").strip()
            in self._filter_video_ids
            and str(clip.get("clip_id") or "").strip()
        }
        search_match_ids: set[str] = set()
        matching_sources = (
            search_subtitle_video_ids(self._database_path, query)
            if query.strip()
            else frozenset()
        )
        candidate_clips = [
            clip
            for clip in clip_rows
            if str(clip.get("source_video_id") or "").strip() in matching_sources
        ]
        for start in range(0, len(candidate_clips), 500):
            result = list_clip_search_matches(
                self._database_path,
                query,
                candidate_clips[start : start + 500],
            )
            search_match_ids.update(hit["clip_id"] for hit in result["hits"])
        return {
            "clip_ids": frozenset(clip_ids),
            "search_match_ids": frozenset(search_match_ids),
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
        if path == "clip-matches":
            clips = []
            try:
                for value in query.get("clip") or []:
                    clip_id, source_video_id, start_ms, end_ms = value.split("|", 3)
                    clips.append(
                        {
                            "clip_id": urllib.parse.unquote(clip_id),
                            "source_video_id": source_video_id,
                            "start_ms": int(start_ms),
                            "end_ms": int(end_ms),
                        }
                    )
                return 200, list_clip_search_matches(
                    self._database_path,
                    (query.get("q") or [""])[0],
                    clips,
                )
            except (TypeError, ValueError) as exc:
                return 400, {"error": str(exc)}
        path_parts = path.split("/")
        if (
            len(path_parts) == 5
            and path_parts[0] == "videos"
            and path_parts[2] == "tracks"
            and path_parts[4] == "search"
        ):
            video_id = urllib.parse.unquote(path_parts[1])
            try:
                track_id = int(path_parts[3])
                limit = int((query.get("limit") or ["100"])[0] or 100)
                offset = int((query.get("offset") or ["0"])[0] or 0)
                start_value = (query.get("start_ms") or [None])[0]
                end_value = (query.get("end_ms") or [None])[0]
                return 200, search_track_segments(
                    self._database_path,
                    video_id,
                    track_id,
                    (query.get("q") or [""])[0],
                    limit=limit,
                    offset=offset,
                    start_ms=None if start_value in (None, "") else int(start_value),
                    end_ms=None if end_value in (None, "") else int(end_value),
                )
            except KeyError as exc:
                return 404, {"error": str(exc.args[0])}
            except ValueError as exc:
                return 400, {"error": str(exc)}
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
                start_value = (query.get("start_ms") or [None])[0]
                end_value = (query.get("end_ms") or [None])[0]
                return 200, load_track_cues(
                    self._database_path,
                    video_id,
                    track_id,
                    limit=limit,
                    offset=offset,
                    start_ms=None if start_value in (None, "") else int(start_value),
                    end_ms=None if end_value in (None, "") else int(end_value),
                )
            except KeyError as exc:
                return 404, {"error": str(exc.args[0])}
            except ValueError as exc:
                return 400, {"error": str(exc)}
        if path.startswith("videos/") and path.endswith("/tracks"):
            video_id = urllib.parse.unquote(path[len("videos/") : -len("/tracks")])
            return 200, list_video_tracks(
                self._database_path, video_id, preferred_language=self._config["preferred_language"],
            )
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
        self._config = {}
        self._host_context = None
        self._channel_metric_catalog_revision = ""
        self._channel_metric_refreshed_at = 0.0
        self._channel_metric_value = None
        self._filter_revision = ""
        self._filter_video_ids = frozenset()
        self._video_projections = {}


def create_plugin() -> YTSubtitlesPlugin:
    return YTSubtitlesPlugin()
