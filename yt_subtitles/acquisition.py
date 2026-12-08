"""Direct YouTube subtitle retrieval through yt-dlp."""

from __future__ import annotations

import re
import shutil
import tempfile
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any

from .importers import import_subtitle_file
from .languages import DEFAULT_LANGUAGE, normalize_language
from .track_labels import downloaded_caption_identity


YOUTUBE_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
        "youtu.be",
    }
)
MAX_ACQUISITION_BATCH_SIZE = 500
MAX_LANGUAGE_PATTERNS = 25
MAX_LOG_MESSAGES = 20
MAX_REPORTED_FILES = 100
TRANSIENT_HTTP_ERROR = re.compile(r"\bhttp error (429|500|502|503|504)\b", re.I)
SUBTITLE_DOWNLOAD_LANGUAGE = re.compile(
    r"unable to download video subtitles for '([A-Za-z0-9_-]{1,35})':",
    re.I,
)
TRANSIENT_NETWORK_ERRORS = (
    (("timed out", "timeout"), "Network request timed out"),
    (("connection reset",), "Connection reset"),
    (("connection refused",), "Connection refused"),
    (("temporary failure in name resolution",), "Temporary DNS resolution failure"),
    (("proxy",), "Proxy request failed"),
    (("temporary failure",), "Temporary network failure"),
)


def normalize_youtube_target(value: str) -> tuple[str, str]:
    target = str(value).strip()
    if YOUTUBE_VIDEO_ID.fullmatch(target):
        return target, f"https://www.youtube.com/watch?v={target}"
    parsed = urllib.parse.urlparse(target)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme not in {"http", "https"} or host not in YOUTUBE_HOSTS:
        raise ValueError(f"Expected a YouTube video ID or direct video URL: {target}")
    video_id = ""
    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/", 1)[0]
    elif parsed.path.rstrip("/") == "/watch":
        video_id = (urllib.parse.parse_qs(parsed.query).get("v") or [""])[0]
    else:
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] in {"embed", "live", "shorts"}:
            video_id = parts[1]
    if not YOUTUBE_VIDEO_ID.fullmatch(video_id):
        raise ValueError(f"Expected a direct YouTube video URL: {target}")
    return video_id, f"https://www.youtube.com/watch?v={video_id}"


def _normalized_languages(values: Sequence[str]) -> tuple[str, ...]:
    languages = tuple(
        dict.fromkeys(
            value
            for item in values
            if (value := str(item).strip())
        )
    )
    if not languages:
        raise ValueError("At least one subtitle language pattern is required")
    if len(languages) > MAX_LANGUAGE_PATTERNS:
        raise ValueError(
            f"At most {MAX_LANGUAGE_PATTERNS} subtitle language patterns are allowed"
        )
    if any(len(value) > 100 for value in languages):
        raise ValueError("Subtitle language patterns must be at most 100 characters")
    return languages


@contextmanager
def temporary_ytdlp_cookie_file(
    cookie_file: Path | str | None,
) -> Iterator[Path | None]:
    if cookie_file is None:
        yield None
        return
    source = Path(cookie_file).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"YouTube cookie file not found: {source}")
    with tempfile.TemporaryDirectory(prefix="yt-subtitles-ytdlp-") as temp_dir:
        working = Path(temp_dir) / "cookies.txt"
        shutil.copy2(source, working)
        yield working


class _YtdlpLogger:
    def __init__(self, on_rate_limit: Callable[[], None] | None = None) -> None:
        self.messages: list[str] = []
        self.on_rate_limit = on_rate_limit

    def reset(self) -> None:
        self.messages.clear()

    def _append(self, value: Any) -> None:
        if len(self.messages) < MAX_LOG_MESSAGES:
            self.messages.append(str(value)[:2_000])

    def debug(self, message: str) -> None:
        if not str(message).startswith("[debug]"):
            self._append(message)

    def info(self, message: str) -> None:
        self._append(message)

    def warning(self, message: str) -> None:
        self._append(message)
        if self.on_rate_limit is not None:
            status = TRANSIENT_HTTP_ERROR.search(str(message))
            if status and status.group(1) == "429":
                self.on_rate_limit()

    def error(self, message: str) -> None:
        self.warning(message)


def _load_youtube_dl_class(*, preferred_selection: bool) -> type[Any]:
    try:
        if preferred_selection:
            from .downloader import PreferredSubtitleDL

            return PreferredSubtitleDL
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise RuntimeError(
            "yt-dlp is not installed in the YT Library virtual environment"
        ) from exc
    return YoutubeDL


def _acquisition_failure(messages: Sequence[str]) -> tuple[str, str]:
    value = "\n".join(messages).casefold()
    if any(
        marker in value
        for marker in (
            "cookies are no longer valid",
            "likely been rotated",
            "login_required",
            "login details are needed",
            "sign in to confirm",
            "authentication",
        )
    ):
        return "authentication_failure", ""
    if any(
        marker in value
        for marker in (
            "private video",
            "video unavailable",
            "this video is unavailable",
            "has been removed",
            "not available in your country",
        )
    ):
        return "unavailable", ""

    for message in reversed(messages):
        http_error = TRANSIENT_HTTP_ERROR.search(message)
        if http_error:
            status = HTTPStatus(int(http_error.group(1)))
            detail = f"HTTP {status.value}: {status.phrase}"
        else:
            normalized = message.casefold()
            detail = next(
                (
                    label
                    for markers, label in TRANSIENT_NETWORK_ERRORS
                    if any(marker in normalized for marker in markers)
                ),
                "",
            )
        if detail:
            language = SUBTITLE_DOWNLOAD_LANGUAGE.search(message)
            if language:
                detail = f"could not download the {language.group(1)} subtitle track ({detail})"
            return "transient_failure", detail
    return "permanent_failure", ""


def _subtitle_files_from_info(
    info: dict[str, Any],
    output_directory: Path,
) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    languages: list[str] = []
    requested = info.get("requested_subtitles")
    if not isinstance(requested, dict):
        return files, languages
    for language, subtitle in requested.items():
        if not isinstance(subtitle, dict):
            continue
        filepath = str(subtitle.get("filepath") or "").strip()
        if not filepath:
            continue
        path = Path(filepath).resolve()
        if not path.is_relative_to(output_directory):
            raise RuntimeError("yt-dlp returned a subtitle outside the output directory")
        files.append(path)
        languages.append(str(language))
    return list(dict.fromkeys(files)), list(dict.fromkeys(languages))


def retrieve_subtitles(
    db_path: Path | str,
    targets: Sequence[str],
    *,
    output_directory: Path | str,
    cookie_file: Path | str | None = None,
    proxy_url: str = "",
    languages: Sequence[str] | None = None,
    preferred_language: str = DEFAULT_LANGUAGE,
    include_manual: bool = True,
    include_automatic: bool = True,
    import_downloads: bool = True,
    on_rate_limit: Callable[[], None] | None = None,
) -> dict[str, Any]:
    if not include_manual and not include_automatic:
        raise ValueError("Manual or automatic subtitle retrieval must be enabled")
    if not 1 <= len(targets) <= MAX_ACQUISITION_BATCH_SIZE:
        raise ValueError(
            f"Subtitle retrieval accepts 1 to {MAX_ACQUISITION_BATCH_SIZE} targets"
        )
    normalized_languages = _normalized_languages(languages) if languages else None
    preferred = normalize_language(preferred_language) if normalized_languages is None else ""
    normalized_targets = [
        (str(target), *normalize_youtube_target(str(target))) for target in targets
    ]
    video_ids = [video_id for _, video_id, _ in normalized_targets]
    if len(video_ids) != len(set(video_ids)):
        raise ValueError("Subtitle retrieval targets must have unique video IDs")

    output_path = Path(output_directory).resolve()
    output_path.mkdir(parents=True, exist_ok=True)
    existing_files = {
        path.resolve() for path in output_path.rglob("*.ttml") if path.is_file()
    }
    logger = _YtdlpLogger(on_rate_limit)
    YoutubeDL = _load_youtube_dl_class(preferred_selection=normalized_languages is None)
    target_results: list[dict[str, Any]] = []
    all_subtitle_files: list[Path] = []
    imported_file_count = 0
    imported_changed_count = 0

    with temporary_ytdlp_cookie_file(cookie_file) as working_cookie_file:
        options: dict[str, Any] = {
            "cookiefile": str(working_cookie_file) if working_cookie_file else None,
            "ignoreerrors": False,
            "logger": logger,
            "noplaylist": True,
            "noprogress": True,
            "outtmpl": str(
                output_path / "%(id).2s" / "%(title)s [%(id)s].%(ext)s"
            ),
            "quiet": True,
            "retries": 3,
            "skip_download": True,
            "socket_timeout": 30,
            "subtitlesformat": "ttml",
            "writeautomaticsub": include_automatic,
            "writesubtitles": include_manual,
        }
        if normalized_languages:
            options["subtitleslangs"] = list(normalized_languages)
        else:
            options["yts_preferred_language"] = preferred
            # PreferredSubtitleDL narrows the available maps; request all of that shortlist.
            options["allsubtitles"] = True
        if proxy_url.strip():
            options["proxy"] = proxy_url.strip()
        with YoutubeDL(options) as ydl:
            for original_target, expected_video_id, url in normalized_targets:
                logger.reset()
                try:
                    info = ydl.extract_info(url, download=True)
                    if not isinstance(info, dict):
                        raise RuntimeError("yt-dlp returned no video information")
                    actual_video_id = str(info.get("id") or "").strip()
                    if actual_video_id != expected_video_id:
                        raise RuntimeError(
                            "yt-dlp returned a different video ID than requested"
                        )
                    subtitle_files, subtitle_languages = _subtitle_files_from_info(
                        info,
                        output_path,
                    )
                    ttml_files = [
                        path
                        for path in subtitle_files
                        if path.suffix.casefold() == ".ttml" and path.is_file()
                    ]
                    if ttml_files:
                        status = "found"
                    elif subtitle_files:
                        status = "permanent_failure"
                        logger.warning("yt-dlp did not provide TTML subtitle files")
                    else:
                        status = "no_track"
                    retained_files = ttml_files
                    removed_imported_file_count = 0
                    if status == "found" and import_downloads:
                        try:
                            for path in ttml_files:
                                import_result = import_subtitle_file(
                                    db_path, path, caption_identity=downloaded_caption_identity(info, path)
                                )
                                imported_file_count += 1
                                if any(
                                    bool(import_result.get(key))
                                    for key in (
                                        "mediaInserted",
                                        "mediaUpdated",
                                        "trackInserted",
                                        "trackUpdated",
                                        "payloadInserted",
                                        "revisionInserted",
                                    )
                                ):
                                    imported_changed_count += 1
                            retained_files = []
                            for path in ttml_files:
                                if path.resolve() in existing_files:
                                    retained_files.append(path)
                                    continue
                                try:
                                    path.unlink()
                                    removed_imported_file_count += 1
                                    try:
                                        path.parent.rmdir()
                                    except OSError:
                                        pass
                                except OSError as exc:
                                    retained_files.append(path)
                                    logger.warning(
                                        "Could not remove imported subtitle staging file "
                                        f"{path.name}: {exc}"
                                    )
                        except Exception as exc:
                            status = "permanent_failure"
                            retained_files = ttml_files
                            logger.error(f"Import failed: {type(exc).__name__}: {exc}")
                    all_subtitle_files.extend(ttml_files)
                    target_result: dict[str, Any] = {
                        "target": original_target,
                        "videoId": expected_video_id,
                        "url": url,
                        "title": str(info.get("title") or ""),
                        "status": status,
                        "subtitleFileCount": len(ttml_files),
                        "retainedFileCount": len(retained_files),
                        "removedImportedFileCount": removed_imported_file_count,
                        "subtitleLanguages": subtitle_languages,
                        "files": [
                            str(path)
                            for path in retained_files[:MAX_REPORTED_FILES]
                        ],
                        "filesTruncated": len(retained_files) > MAX_REPORTED_FILES,
                        "messages": list(logger.messages),
                    }
                    target_results.append(target_result)
                except Exception as exc:
                    messages = [*logger.messages, f"{type(exc).__name__}: {exc}"]
                    status, failure_detail = _acquisition_failure(messages)
                    target_results.append(
                        {
                            "target": original_target,
                            "videoId": expected_video_id,
                            "url": url,
                            "title": "",
                            "status": status,
                            "failureDetail": failure_detail,
                            "subtitleFileCount": 0,
                            "retainedFileCount": 0,
                            "removedImportedFileCount": 0,
                            "subtitleLanguages": [],
                            "files": [],
                            "filesTruncated": False,
                            "messages": messages[:MAX_LOG_MESSAGES],
                        }
                    )

    unique_files = list(dict.fromkeys(all_subtitle_files))
    status_counts = {
        status: sum(result["status"] == status for result in target_results)
        for status in (
            "found",
            "no_track",
            "unavailable",
            "authentication_failure",
            "transient_failure",
            "permanent_failure",
        )
    }
    return {
        "outputDirectory": str(output_path),
        "requestedCount": len(normalized_targets),
        "subtitleFileCount": len(unique_files),
        "retainedFileCount": sum(
            int(result.get("retainedFileCount") or 0)
            for result in target_results
        ),
        "removedImportedFileCount": sum(
            int(result.get("removedImportedFileCount") or 0)
            for result in target_results
        ),
        "newFileCount": sum(path not in existing_files for path in unique_files),
        "importEnabled": import_downloads,
        "importedFileCount": imported_file_count,
        "importedChangedCount": imported_changed_count,
        "statusCounts": status_counts,
        "errorCount": sum(
            status_counts[status]
            for status in (
                "unavailable",
                "authentication_failure",
                "transient_failure",
                "permanent_failure",
            )
        ),
        "targets": target_results,
    }
