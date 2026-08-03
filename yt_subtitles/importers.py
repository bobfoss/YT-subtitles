"""Subtitle file importers and derived search-segment construction."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .database import connect, initialize_database, utc_now


SUPPORTED_EXTENSIONS = frozenset({".ttml"})
YOUTUBE_FILENAME = re.compile(
    r"^(?P<title>.+) \[(?P<video_id>[A-Za-z0-9_-]{11})\]\."
    r"(?P<track_key>[^.]+)\.(?P<format>ttml)$",
    re.IGNORECASE,
)
UNIT_TIME = re.compile(r"^(?P<value>\d+(?:\.\d+)?)(?P<unit>h|m|s|ms)$")


@dataclass(frozen=True)
class SubtitleCue:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class SubtitleFileIdentity:
    title: str
    video_id: str
    track_key: str
    source_format: str


@dataclass(frozen=True)
class PreparedSubtitleFile:
    path: Path
    identity: SubtitleFileIdentity
    raw_text: str
    byte_length: int
    content_sha256: str
    language_tag: str
    cues: tuple[SubtitleCue, ...]
    segments: tuple[SubtitleCue, ...]

    @property
    def track_identity(self) -> tuple[str, str, str, str, str, str]:
        return (
            "youtube",
            self.identity.video_id,
            "file",
            self.identity.track_key,
            self.language_tag,
            "unknown",
        )

    @property
    def observation_identity(self) -> tuple[tuple[str, str, str, str, str, str], str]:
        return (self.track_identity, self.content_sha256)


class SubtitleImportPreflightError(ValueError):
    def __init__(self, report: dict[str, object]) -> None:
        self.report = report
        super().__init__(
            f"Subtitle import preflight found {report['errorCount']} invalid file(s)"
        )


def parse_filename(path: Path | str) -> SubtitleFileIdentity:
    file_path = Path(path)
    match = YOUTUBE_FILENAME.match(file_path.name)
    if match is None:
        raise ValueError(
            "Subtitle filename must end with '[VIDEO_ID].TRACK.ttml': "
            f"{file_path.name}"
        )
    return SubtitleFileIdentity(
        title=match.group("title").strip(),
        video_id=match.group("video_id"),
        track_key=match.group("track_key"),
        source_format=match.group("format").lower(),
    )


def parse_time_expression(value: str) -> int:
    value = value.strip()
    unit_match = UNIT_TIME.match(value)
    if unit_match:
        amount = float(unit_match.group("value"))
        multiplier = {"h": 3_600_000, "m": 60_000, "s": 1_000, "ms": 1}[
            unit_match.group("unit")
        ]
        return round(amount * multiplier)
    parts = value.split(":")
    if len(parts) not in {2, 3}:
        raise ValueError(f"Unsupported TTML time expression: {value}")
    try:
        if len(parts) == 2:
            hours = 0
            minutes, seconds = parts
        else:
            hours, minutes, seconds = parts
        total_seconds = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError as exc:
        raise ValueError(f"Unsupported TTML time expression: {value}") from exc
    return round(total_seconds * 1_000)


def parse_ttml(raw_bytes: bytes) -> tuple[str, list[SubtitleCue]]:
    root = ET.fromstring(raw_bytes)
    language_tag = str(root.attrib.get("{http://www.w3.org/XML/1998/namespace}lang") or "")
    cues: list[SubtitleCue] = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "p":
            continue
        begin = element.attrib.get("begin")
        end = element.attrib.get("end")
        duration = element.attrib.get("dur")
        if not begin or (not end and not duration):
            continue
        start_ms = parse_time_expression(begin)
        end_ms = (
            parse_time_expression(end)
            if end
            else start_ms + parse_time_expression(str(duration))
        )
        text = " ".join("".join(element.itertext()).split())
        if text:
            cues.append(SubtitleCue(start_ms=start_ms, end_ms=end_ms, text=text))
    if not cues:
        raise ValueError("TTML document contains no timed text cues")
    return language_tag, cues


def build_search_segments(
    cues: Iterable[SubtitleCue],
    *,
    target_duration_ms: int = 25_000,
    target_characters: int = 500,
) -> list[SubtitleCue]:
    segments: list[SubtitleCue] = []
    pending: list[SubtitleCue] = []
    for cue in cues:
        pending.append(cue)
        start_ms = pending[0].start_ms
        end_ms = max(item.end_ms for item in pending)
        character_count = sum(len(item.text) for item in pending) + len(pending) - 1
        if end_ms - start_ms >= target_duration_ms or character_count >= target_characters:
            segments.append(
                SubtitleCue(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    text=" ".join(item.text for item in pending),
                )
            )
            pending = []
    if pending:
        segments.append(
            SubtitleCue(
                start_ms=pending[0].start_ms,
                end_ms=max(item.end_ms for item in pending),
                text=" ".join(item.text for item in pending),
            )
        )
    return segments


def _prepare_subtitle_file(subtitle_path: Path | str) -> PreparedSubtitleFile:
    file_path = Path(subtitle_path).resolve()
    identity = parse_filename(file_path)
    raw_bytes = file_path.read_bytes()
    raw_text = raw_bytes.decode("utf-8-sig")
    language_tag, cues = parse_ttml(raw_bytes)
    return PreparedSubtitleFile(
        path=file_path,
        identity=identity,
        raw_text=raw_text,
        byte_length=len(raw_bytes),
        content_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        language_tag=language_tag,
        cues=tuple(cues),
        segments=tuple(build_search_segments(cues)),
    )


def _input_files(path: Path | str) -> list[Path]:
    target = Path(path)
    if target.is_file():
        return [target]
    if not target.is_dir():
        raise FileNotFoundError(f"Subtitle input path not found: {target}")
    return sorted(candidate for candidate in target.rglob("*") if candidate.is_file())


def _prepare_subtitle_files(
    path: Path | str,
) -> tuple[list[PreparedSubtitleFile], list[dict[str, str]], list[Path]]:
    input_files = _input_files(path)
    files = [
        candidate
        for candidate in input_files
        if candidate.suffix.casefold() in SUPPORTED_EXTENSIONS
    ]
    if not files:
        raise ValueError(f"No supported subtitle files found: {path}")
    prepared: list[PreparedSubtitleFile] = []
    errors: list[dict[str, str]] = []
    for file_path in files:
        try:
            prepared.append(_prepare_subtitle_file(file_path))
        except Exception as exc:
            errors.append(
                {
                    "path": str(file_path.resolve()),
                    "type": type(exc).__name__,
                    "error": str(exc),
                }
            )
    return prepared, errors, input_files


def _database_inventory(
    db_path: Path | str,
) -> tuple[
    set[tuple[str, str]],
    set[str],
    dict[tuple[str, str, str, str, str, str], int],
    set[tuple[int, str]],
]:
    path = Path(db_path).resolve()
    if not path.is_file():
        return set(), set(), {}, set()
    conn = connect(path, read_only=True)
    try:
        media = {
            (str(row["service"]), str(row["media_id"]))
            for row in conn.execute("SELECT service, media_id FROM media_items")
        }
        payloads = {
            str(row["content_sha256"])
            for row in conn.execute("SELECT content_sha256 FROM subtitle_payloads")
        }
        tracks = {
            (
                str(row["service"]),
                str(row["media_id"]),
                str(row["source"]),
                str(row["source_track_key"]),
                str(row["language_tag"]),
                str(row["track_kind"]),
            ): int(row["track_id"])
            for row in conn.execute(
                """
                SELECT track_id, service, media_id, source, source_track_key,
                       language_tag, track_kind
                FROM subtitle_tracks
                """
            )
        }
        revisions = {
            (int(row["track_id"]), str(row["content_sha256"]))
            for row in conn.execute(
                "SELECT track_id, content_sha256 FROM subtitle_revisions"
            )
        }
        return media, payloads, tracks, revisions
    finally:
        conn.close()


def _build_preflight_report(
    db_path: Path | str,
    path: Path | str,
    prepared: list[PreparedSubtitleFile],
    errors: list[dict[str, str]],
    input_files: list[Path],
) -> dict[str, object]:
    observation_groups: dict[
        tuple[tuple[str, str, str, str, str, str], str],
        list[PreparedSubtitleFile],
    ] = defaultdict(list)
    for item in prepared:
        observation_groups[item.observation_identity].append(item)
    unique_items = [items[0] for items in observation_groups.values()]
    unique_payload_items = {
        item.content_sha256: item for item in unique_items
    }.values()
    media_keys = {("youtube", item.identity.video_id) for item in unique_items}
    track_keys = {item.track_identity for item in unique_items}
    payload_keys = {item.content_sha256 for item in unique_items}
    revision_keys = {item.observation_identity for item in unique_items}
    existing_media, existing_payloads, existing_tracks, existing_revisions = (
        _database_inventory(db_path)
    )
    new_revision_count = sum(
        1
        for track_key, content_sha256 in revision_keys
        if track_key not in existing_tracks
        or (existing_tracks[track_key], content_sha256) not in existing_revisions
    )
    duplicate_groups = []
    for (_, content_sha256), items in observation_groups.items():
        if len(items) < 2:
            continue
        duplicate_groups.append(
            {
                "videoId": items[0].identity.video_id,
                "trackKey": items[0].identity.track_key,
                "languageTag": items[0].language_tag,
                "contentSha256": content_sha256,
                "paths": [str(item.path) for item in items],
            }
        )
    ignored_files = [
        file_path
        for file_path in input_files
        if file_path.suffix.casefold() not in SUPPORTED_EXTENSIONS
    ]
    return {
        "inputPath": str(Path(path).resolve()),
        "databasePath": str(Path(db_path).resolve()),
        "databaseExists": Path(db_path).resolve().is_file(),
        "inputFileCount": len(input_files),
        "supportedFileCount": len(prepared) + len(errors),
        "ignoredFileCount": len(ignored_files),
        "ignoredExtensions": dict(
            sorted(Counter(file_path.suffix.casefold() or "(none)" for file_path in ignored_files).items())
        ),
        "readyFileCount": len(prepared),
        "errorCount": len(errors),
        "errors": errors,
        "uniqueVideoCount": len(media_keys),
        "trackFileCounts": dict(
            sorted(Counter(item.identity.track_key for item in prepared).items())
        ),
        "uniqueTrackCount": len(track_keys),
        "uniquePayloadCount": len(payload_keys),
        "uniqueRevisionCount": len(revision_keys),
        "cueCount": sum(len(item.cues) for item in unique_payload_items),
        "segmentCount": sum(len(item.segments) for item in unique_payload_items),
        "duplicateObservationCount": len(prepared) - len(unique_items),
        "duplicateObservations": duplicate_groups,
        "plannedChanges": {
            "mediaItems": len(media_keys - existing_media),
            "tracks": len(track_keys - set(existing_tracks)),
            "payloads": len(payload_keys - existing_payloads),
            "revisions": new_revision_count,
        },
        "alreadyPresent": {
            "mediaItems": len(media_keys & existing_media),
            "tracks": len(track_keys & set(existing_tracks)),
            "payloads": len(payload_keys & existing_payloads),
            "revisions": len(revision_keys) - new_revision_count,
        },
    }


def preflight_subtitle_files(db_path: Path | str, path: Path | str) -> dict[str, object]:
    prepared, errors, input_files = _prepare_subtitle_files(path)
    return _build_preflight_report(db_path, path, prepared, errors, input_files)


def _write_prepared_subtitle_file(
    conn: sqlite3.Connection,
    prepared: PreparedSubtitleFile,
    *,
    now: str,
) -> dict[str, object]:
    identity = prepared.identity
    is_original = 1 if identity.track_key.casefold().endswith("-orig") else None
    media_inserted = (
        conn.execute(
            """
            INSERT OR IGNORE INTO media_items(service, media_id, title_snapshot, updated_at)
            VALUES ('youtube', ?, ?, ?)
            """,
            (identity.video_id, identity.title, now),
        ).rowcount
        == 1
    )
    media_updated = False
    if not media_inserted and identity.title:
        media_updated = (
            conn.execute(
                """
                UPDATE media_items
                SET title_snapshot = ?, updated_at = ?
                WHERE service = 'youtube' AND media_id = ? AND title_snapshot <> ?
                """,
                (identity.title, now, identity.video_id, identity.title),
            ).rowcount
            == 1
        )
    payload_inserted = (
        conn.execute(
            """
            INSERT OR IGNORE INTO subtitle_payloads(
              content_sha256, source_format, raw_text, byte_length, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                prepared.content_sha256,
                identity.source_format,
                prepared.raw_text,
                prepared.byte_length,
                now,
            ),
        ).rowcount
        == 1
    )
    track_inserted = (
        conn.execute(
            """
            INSERT OR IGNORE INTO subtitle_tracks(
              service, media_id, source, source_track_key, language_tag,
              language_name, track_kind, is_original, created_at, updated_at
            ) VALUES ('youtube', ?, 'file', ?, ?, '', 'unknown', ?, ?, ?)
            """,
            (
                identity.video_id,
                identity.track_key,
                prepared.language_tag,
                is_original,
                now,
                now,
            ),
        ).rowcount
        == 1
    )
    track_row = conn.execute(
        """
        SELECT track_id, current_revision_id, is_original
        FROM subtitle_tracks
        WHERE service = 'youtube'
          AND media_id = ?
          AND source = 'file'
          AND source_track_key = ?
          AND language_tag = ?
          AND track_kind = 'unknown'
        """,
        (identity.video_id, identity.track_key, prepared.language_tag),
    ).fetchone()
    track_id = int(track_row["track_id"])
    track_metadata_updated = False
    if not track_inserted and is_original is not None and track_row["is_original"] != is_original:
        track_metadata_updated = (
            conn.execute(
                "UPDATE subtitle_tracks SET is_original = ?, updated_at = ? WHERE track_id = ?",
                (is_original, now, track_id),
            ).rowcount
            == 1
        )
    provenance = json.dumps(
        {"importer": identity.source_format, "trackKey": identity.track_key},
        sort_keys=True,
        separators=(",", ":"),
    )
    revision_inserted = (
        conn.execute(
            """
            INSERT OR IGNORE INTO subtitle_revisions(
              track_id, content_sha256, captured_at, source_filename, provenance_json
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                track_id,
                prepared.content_sha256,
                now,
                prepared.path.name,
                provenance,
            ),
        ).rowcount
        == 1
    )
    revision_id = int(
        conn.execute(
            """
            SELECT revision_id
            FROM subtitle_revisions
            WHERE track_id = ? AND content_sha256 = ?
            """,
            (track_id, prepared.content_sha256),
        ).fetchone()[0]
    )
    current_revision_updated = (
        conn.execute(
            """
            UPDATE subtitle_tracks
            SET current_revision_id = ?, updated_at = ?
            WHERE track_id = ?
              AND (current_revision_id IS NULL OR current_revision_id <> ?)
            """,
            (revision_id, now, track_id, revision_id),
        ).rowcount
        == 1
    )
    if payload_inserted:
        conn.executemany(
            """
            INSERT INTO subtitle_cues(
              content_sha256, cue_index, start_ms, end_ms, text
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    prepared.content_sha256,
                    index,
                    cue.start_ms,
                    cue.end_ms,
                    cue.text,
                )
                for index, cue in enumerate(prepared.cues)
            ],
        )
        conn.executemany(
            """
            INSERT INTO subtitle_search_segments(
              content_sha256, segment_index, start_ms, end_ms, text
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    prepared.content_sha256,
                    index,
                    segment.start_ms,
                    segment.end_ms,
                    segment.text,
                )
                for index, segment in enumerate(prepared.segments)
            ],
        )
    return {
        "path": str(prepared.path),
        "videoId": identity.video_id,
        "trackKey": identity.track_key,
        "languageTag": prepared.language_tag,
        "contentSha256": prepared.content_sha256,
        "mediaInserted": media_inserted,
        "mediaUpdated": media_updated,
        "trackInserted": track_inserted,
        "trackUpdated": track_metadata_updated or current_revision_updated,
        "payloadInserted": payload_inserted,
        "revisionInserted": revision_inserted,
        "cueCount": len(prepared.cues),
        "segmentCount": len(prepared.segments),
    }


def import_subtitle_file(db_path: Path | str, subtitle_path: Path | str) -> dict[str, object]:
    prepared = _prepare_subtitle_file(subtitle_path)
    initialize_database(db_path)
    conn = connect(db_path)
    try:
        with conn:
            return _write_prepared_subtitle_file(conn, prepared, now=utc_now())
    finally:
        conn.close()


def subtitle_files(path: Path | str) -> list[Path]:
    return [
        candidate
        for candidate in _input_files(path)
        if candidate.suffix.casefold() in SUPPORTED_EXTENSIONS
    ]


def import_subtitle_files(db_path: Path | str, path: Path | str) -> dict[str, object]:
    prepared, errors, input_files = _prepare_subtitle_files(path)
    preflight = _build_preflight_report(db_path, path, prepared, errors, input_files)
    if errors:
        raise SubtitleImportPreflightError(preflight)
    unique_items: list[PreparedSubtitleFile] = []
    skipped_duplicates: list[dict[str, object]] = []
    seen: set[tuple[tuple[str, str, str, str, str, str], str]] = set()
    for item in prepared:
        if item.observation_identity in seen:
            skipped_duplicates.append(
                {
                    "path": str(item.path),
                    "videoId": item.identity.video_id,
                    "trackKey": item.identity.track_key,
                    "contentSha256": item.content_sha256,
                    "reason": "duplicate-observation-in-input",
                }
            )
            continue
        seen.add(item.observation_identity)
        unique_items.append(item)

    initialize_database(db_path)
    conn = connect(db_path)
    try:
        with conn:
            imported = [
                _write_prepared_subtitle_file(conn, item, now=utc_now())
                for item in unique_items
            ]
    finally:
        conn.close()
    return {
        "preflight": preflight,
        "imported": imported,
        "skippedDuplicateObservations": skipped_duplicates,
    }
