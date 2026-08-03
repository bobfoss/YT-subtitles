"""Subtitle file importers and derived search-segment construction."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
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


def import_subtitle_file(db_path: Path | str, subtitle_path: Path | str) -> dict[str, object]:
    file_path = Path(subtitle_path).resolve()
    identity = parse_filename(file_path)
    raw_bytes = file_path.read_bytes()
    raw_text = raw_bytes.decode("utf-8-sig")
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    language_tag, cues = parse_ttml(raw_bytes)
    segments = build_search_segments(cues)
    is_original = 1 if identity.track_key.casefold().endswith("-orig") else None
    now = utc_now()

    initialize_database(db_path)
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO media_items(service, media_id, title_snapshot, updated_at)
                VALUES ('youtube', ?, ?, ?)
                ON CONFLICT(service, media_id) DO UPDATE SET
                  title_snapshot = CASE
                    WHEN excluded.title_snapshot <> '' THEN excluded.title_snapshot
                    ELSE media_items.title_snapshot
                  END,
                  updated_at = excluded.updated_at
                """,
                (identity.video_id, identity.title, now),
            )
            payload_inserted = conn.execute(
                """
                INSERT OR IGNORE INTO subtitle_payloads(
                  content_sha256, source_format, raw_text, byte_length, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    content_sha256,
                    identity.source_format,
                    raw_text,
                    len(raw_bytes),
                    now,
                ),
            ).rowcount == 1
            conn.execute(
                """
                INSERT INTO subtitle_tracks(
                  service, media_id, source, source_track_key, language_tag,
                  language_name, track_kind, is_original, created_at, updated_at
                ) VALUES ('youtube', ?, 'file', ?, ?, '', 'unknown', ?, ?, ?)
                ON CONFLICT(
                  service, media_id, source, source_track_key, language_tag, track_kind
                ) DO UPDATE SET
                  is_original = COALESCE(excluded.is_original, subtitle_tracks.is_original),
                  updated_at = excluded.updated_at
                """,
                (
                    identity.video_id,
                    identity.track_key,
                    language_tag,
                    is_original,
                    now,
                    now,
                ),
            )
            track_id = int(
                conn.execute(
                    """
                    SELECT track_id
                    FROM subtitle_tracks
                    WHERE service = 'youtube'
                      AND media_id = ?
                      AND source = 'file'
                      AND source_track_key = ?
                      AND language_tag = ?
                      AND track_kind = 'unknown'
                    """,
                    (identity.video_id, identity.track_key, language_tag),
                ).fetchone()[0]
            )
            provenance = json.dumps(
                {"importer": identity.source_format, "trackKey": identity.track_key},
                sort_keys=True,
                separators=(",", ":"),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO subtitle_revisions(
                  track_id, content_sha256, captured_at, source_filename, provenance_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (track_id, content_sha256, now, file_path.name, provenance),
            )
            revision_id = int(
                conn.execute(
                    """
                    SELECT revision_id
                    FROM subtitle_revisions
                    WHERE track_id = ? AND content_sha256 = ?
                    """,
                    (track_id, content_sha256),
                ).fetchone()[0]
            )
            conn.execute(
                "UPDATE subtitle_tracks SET current_revision_id = ?, updated_at = ? WHERE track_id = ?",
                (revision_id, now, track_id),
            )
            if payload_inserted:
                conn.executemany(
                    """
                    INSERT INTO subtitle_cues(
                      content_sha256, cue_index, start_ms, end_ms, text
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (content_sha256, index, cue.start_ms, cue.end_ms, cue.text)
                        for index, cue in enumerate(cues)
                    ],
                )
                conn.executemany(
                    """
                    INSERT INTO subtitle_search_segments(
                      content_sha256, segment_index, start_ms, end_ms, text
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (content_sha256, index, segment.start_ms, segment.end_ms, segment.text)
                        for index, segment in enumerate(segments)
                    ],
                )
    finally:
        conn.close()
    return {
        "path": str(file_path),
        "videoId": identity.video_id,
        "trackKey": identity.track_key,
        "languageTag": language_tag,
        "contentSha256": content_sha256,
        "payloadInserted": payload_inserted,
        "cueCount": len(cues),
        "segmentCount": len(segments),
    }


def subtitle_files(path: Path | str) -> list[Path]:
    target = Path(path)
    if target.is_file():
        return [target] if target.suffix.casefold() in SUPPORTED_EXTENSIONS else []
    if not target.is_dir():
        raise FileNotFoundError(f"Subtitle input path not found: {target}")
    return sorted(
        candidate
        for candidate in target.rglob("*")
        if candidate.is_file() and candidate.suffix.casefold() in SUPPORTED_EXTENSIONS
    )


def import_subtitle_files(db_path: Path | str, path: Path | str) -> list[dict[str, object]]:
    files = subtitle_files(path)
    if not files:
        raise ValueError(f"No supported subtitle files found: {path}")
    return [import_subtitle_file(db_path, file_path) for file_path in files]
