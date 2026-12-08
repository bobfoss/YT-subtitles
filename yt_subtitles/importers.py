"""Scalable subtitle file inspection, import, and search projection building."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence, TypeVar

from .database import connect, database_status, initialize_database, utc_now
from .payloads import PAYLOAD_COMPRESSION, compress_payload


SUPPORTED_EXTENSIONS = frozenset({".ttml"})
DEFAULT_IMPORT_BATCH_SIZE = 250
MAX_REPORT_EXAMPLES = 100
YOUTUBE_FILENAME = re.compile(
    r"^(?P<title>.+) \[(?P<video_id>[A-Za-z0-9_-]{11})\]\."
    r"(?P<track_key>[^.]+)\.(?P<format>ttml)$",
    re.IGNORECASE,
)
UNIT_TIME = re.compile(r"^(?P<value>\d+(?:\.\d+)?)(?P<unit>h|m|s|ms)$")
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class SubtitleCue:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class SubtitleFileIdentity:
    title: str
    video_id: str
    track_key: str
    source_format: str


@dataclass(frozen=True, slots=True)
class SubtitlePayloadAnalysis:
    language_tag: str
    cue_count: int
    segment_count: int
    stored_byte_length: int


@dataclass(frozen=True, slots=True)
class SubtitleFilePlan:
    path: Path
    identity: SubtitleFileIdentity
    byte_length: int
    stored_byte_length: int
    content_sha256: str
    language_tag: str
    cue_count: int
    segment_count: int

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


@dataclass(frozen=True, slots=True)
class PreparedSubtitleFile:
    plan: SubtitleFilePlan
    payload_blob: bytes
    segments: tuple[SubtitleCue, ...]


@dataclass(slots=True)
class ImportDelta:
    media_count: int = 0
    track_count: int = 0
    payload_count: int = 0
    revision_count: int = 0
    cue_count: int = 0
    segment_count: int = 0
    source_byte_count: int = 0
    stored_byte_count: int = 0

    def add_result(self, result: dict[str, object]) -> None:
        self.media_count += int(bool(result["mediaInserted"]))
        self.track_count += int(bool(result["trackInserted"]))
        self.revision_count += int(bool(result["revisionInserted"]))
        if result["payloadInserted"]:
            self.payload_count += 1
            self.cue_count += int(result["cueCount"])
            self.segment_count += int(result["segmentCount"])
            self.source_byte_count += int(result["byteLength"])
            self.stored_byte_count += int(result["storedByteLength"])

    def merge(self, other: ImportDelta) -> None:
        for field_name in self.__dataclass_fields__:
            setattr(self, field_name, getattr(self, field_name) + getattr(other, field_name))

    def has_changes(self) -> bool:
        return any(getattr(self, field_name) for field_name in self.__dataclass_fields__)

    def row_counts(self) -> dict[str, int]:
        return {
            "mediaItems": self.media_count,
            "tracks": self.track_count,
            "payloads": self.payload_count,
            "revisions": self.revision_count,
        }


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


def _analyze_payload(
    raw_bytes: bytes,
) -> tuple[SubtitlePayloadAnalysis, tuple[SubtitleCue, ...], bytes]:
    language_tag, cues = parse_ttml(raw_bytes)
    segments = tuple(build_search_segments(cues))
    payload_blob = compress_payload(raw_bytes)
    return (
        SubtitlePayloadAnalysis(
            language_tag=language_tag,
            cue_count=len(cues),
            segment_count=len(segments),
            stored_byte_length=len(payload_blob),
        ),
        segments,
        payload_blob,
    )


def _inspect_subtitle_file(
    subtitle_path: Path | str,
    payload_cache: dict[str, SubtitlePayloadAnalysis] | None = None,
) -> SubtitleFilePlan:
    file_path = Path(subtitle_path).resolve()
    identity = parse_filename(file_path)
    raw_bytes = file_path.read_bytes()
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    analysis = payload_cache.get(content_sha256) if payload_cache is not None else None
    if analysis is None:
        analysis, _, _ = _analyze_payload(raw_bytes)
        if payload_cache is not None:
            payload_cache[content_sha256] = analysis
    return SubtitleFilePlan(
        path=file_path,
        identity=identity,
        byte_length=len(raw_bytes),
        stored_byte_length=analysis.stored_byte_length,
        content_sha256=content_sha256,
        language_tag=analysis.language_tag,
        cue_count=analysis.cue_count,
        segment_count=analysis.segment_count,
    )


def _prepare_subtitle_plan(
    plan: SubtitleFilePlan,
    payload_cache: dict[str, tuple[bytes, tuple[SubtitleCue, ...]]] | None = None,
) -> PreparedSubtitleFile:
    identity = parse_filename(plan.path)
    raw_bytes = plan.path.read_bytes()
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if identity != plan.identity or len(raw_bytes) != plan.byte_length or content_sha256 != plan.content_sha256:
        raise RuntimeError(f"Subtitle file changed after preflight: {plan.path}")
    cached = payload_cache.get(content_sha256) if payload_cache is not None else None
    if cached is None:
        language_tag, cues = parse_ttml(raw_bytes)
        segments = tuple(build_search_segments(cues))
        payload_blob = compress_payload(raw_bytes)
        if (
            language_tag != plan.language_tag
            or len(cues) != plan.cue_count
            or len(segments) != plan.segment_count
            or len(payload_blob) != plan.stored_byte_length
        ):
            raise RuntimeError(f"Subtitle analysis changed after preflight: {plan.path}")
        cached = (payload_blob, segments)
        if payload_cache is not None:
            payload_cache[content_sha256] = cached
    return PreparedSubtitleFile(plan=plan, payload_blob=cached[0], segments=cached[1])


def _prepare_subtitle_file(subtitle_path: Path | str) -> PreparedSubtitleFile:
    file_path = Path(subtitle_path).resolve()
    identity = parse_filename(file_path)
    raw_bytes = file_path.read_bytes()
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    analysis, segments, payload_blob = _analyze_payload(raw_bytes)
    plan = SubtitleFilePlan(
        path=file_path,
        identity=identity,
        byte_length=len(raw_bytes),
        stored_byte_length=analysis.stored_byte_length,
        content_sha256=content_sha256,
        language_tag=analysis.language_tag,
        cue_count=analysis.cue_count,
        segment_count=analysis.segment_count,
    )
    return PreparedSubtitleFile(plan=plan, payload_blob=payload_blob, segments=segments)


def _input_files(path: Path | str) -> list[Path]:
    target = Path(path)
    if target.is_file():
        return [target]
    if not target.is_dir():
        raise FileNotFoundError(f"Subtitle input path not found: {target}")
    return sorted(candidate for candidate in target.rglob("*") if candidate.is_file())


def _inspect_subtitle_files(
    path: Path | str,
) -> tuple[list[SubtitleFilePlan], list[dict[str, str]], list[Path]]:
    input_files = _input_files(path)
    files = [
        candidate
        for candidate in input_files
        if candidate.suffix.casefold() in SUPPORTED_EXTENSIONS
    ]
    if not files:
        raise ValueError(f"No supported subtitle files found: {path}")
    plans: list[SubtitleFilePlan] = []
    errors: list[dict[str, str]] = []
    payload_cache: dict[str, SubtitlePayloadAnalysis] = {}
    for file_path in files:
        try:
            plans.append(_inspect_subtitle_file(file_path, payload_cache))
        except Exception as exc:
            errors.append(
                {
                    "path": str(file_path.resolve()),
                    "type": type(exc).__name__,
                    "error": str(exc),
                }
            )
    return plans, errors, input_files


def _chunks(values: Sequence[T], size: int = 800) -> Iterator[Sequence[T]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _database_inventory(
    db_path: Path | str,
    plans: Sequence[SubtitleFilePlan],
) -> tuple[
    set[tuple[str, str]],
    set[str],
    dict[tuple[str, str, str, str, str, str], int],
    set[tuple[int, str]],
]:
    path = Path(db_path).resolve()
    if not path.is_file():
        return set(), set(), {}, set()
    status = database_status(path)
    if not status.get("available") or not status.get("compatible"):
        raise RuntimeError(str(status.get("message") or "Subtitle database is incompatible"))
    media_ids = sorted({plan.identity.video_id for plan in plans})
    content_hashes = sorted({plan.content_sha256 for plan in plans})
    conn = connect(path, read_only=True)
    try:
        media: set[tuple[str, str]] = set()
        tracks: dict[tuple[str, str, str, str, str, str], int] = {}
        payloads: set[str] = set()
        revisions: set[tuple[int, str]] = set()
        for batch in _chunks(media_ids):
            placeholders = ",".join("?" for _ in batch)
            media.update(
                (str(row["service"]), str(row["media_id"]))
                for row in conn.execute(
                    f"""
                    SELECT service, media_id
                    FROM media_items
                    WHERE service = 'youtube' AND media_id IN ({placeholders})
                    """,
                    list(batch),
                )
            )
            for row in conn.execute(
                f"""
                SELECT track_id, service, media_id, source, source_track_key,
                       language_tag, track_kind
                FROM subtitle_tracks
                WHERE service = 'youtube' AND media_id IN ({placeholders})
                """,
                list(batch),
            ):
                tracks[
                    (
                        str(row["service"]),
                        str(row["media_id"]),
                        str(row["source"]),
                        str(row["source_track_key"]),
                        str(row["language_tag"]),
                        str(row["track_kind"]),
                    )
                ] = int(row["track_id"])
        for batch in _chunks(content_hashes):
            placeholders = ",".join("?" for _ in batch)
            payloads.update(
                str(row["content_sha256"])
                for row in conn.execute(
                    f"""
                    SELECT content_sha256
                    FROM subtitle_payloads
                    WHERE content_sha256 IN ({placeholders})
                    """,
                    list(batch),
                )
            )
        track_ids = sorted(tracks.values())
        for batch in _chunks(track_ids):
            placeholders = ",".join("?" for _ in batch)
            revisions.update(
                (int(row["track_id"]), str(row["content_sha256"]))
                for row in conn.execute(
                    f"""
                    SELECT track_id, content_sha256
                    FROM subtitle_revisions
                    WHERE track_id IN ({placeholders})
                    """,
                    list(batch),
                )
            )
        return media, payloads, tracks, revisions
    finally:
        conn.close()


def _build_preflight_report(
    db_path: Path | str,
    path: Path | str,
    plans: list[SubtitleFilePlan],
    errors: list[dict[str, str]],
    input_files: list[Path],
) -> dict[str, object]:
    observation_groups: dict[
        tuple[tuple[str, str, str, str, str, str], str],
        list[SubtitleFilePlan],
    ] = defaultdict(list)
    for plan in plans:
        observation_groups[plan.observation_identity].append(plan)
    unique_plans = [group[0] for group in observation_groups.values()]
    unique_payload_plans = {
        plan.content_sha256: plan for plan in unique_plans
    }
    media_keys = {("youtube", plan.identity.video_id) for plan in unique_plans}
    track_keys = {plan.track_identity for plan in unique_plans}
    payload_keys = set(unique_payload_plans)
    revision_keys = {plan.observation_identity for plan in unique_plans}
    existing_media, existing_payloads, existing_tracks, existing_revisions = (
        _database_inventory(db_path, unique_plans)
    )
    new_revision_count = sum(
        1
        for track_key, content_sha256 in revision_keys
        if track_key not in existing_tracks
        or (existing_tracks[track_key], content_sha256) not in existing_revisions
    )
    duplicate_groups: list[dict[str, object]] = []
    for (_, content_sha256), group in observation_groups.items():
        if len(group) < 2:
            continue
        if len(duplicate_groups) < MAX_REPORT_EXAMPLES:
            duplicate_groups.append(
                {
                    "videoId": group[0].identity.video_id,
                    "trackKey": group[0].identity.track_key,
                    "languageTag": group[0].language_tag,
                    "contentSha256": content_sha256,
                    "paths": [str(plan.path) for plan in group],
                }
            )
    ignored_files = [
        file_path
        for file_path in input_files
        if file_path.suffix.casefold() not in SUPPORTED_EXTENSIONS
    ]
    source_byte_count = sum(plan.byte_length for plan in unique_payload_plans.values())
    stored_byte_count = sum(
        plan.stored_byte_length for plan in unique_payload_plans.values()
    )
    duplicate_observation_count = len(plans) - len(unique_plans)
    return {
        "inputPath": str(Path(path).resolve()),
        "databasePath": str(Path(db_path).resolve()),
        "databaseExists": Path(db_path).resolve().is_file(),
        "inputFileCount": len(input_files),
        "supportedFileCount": len(plans) + len(errors),
        "ignoredFileCount": len(ignored_files),
        "ignoredExtensions": dict(
            sorted(
                Counter(
                    file_path.suffix.casefold() or "(none)"
                    for file_path in ignored_files
                ).items()
            )
        ),
        "readyFileCount": len(plans),
        "errorCount": len(errors),
        "errors": errors,
        "uniqueVideoCount": len(media_keys),
        "trackFileCounts": dict(
            sorted(Counter(plan.identity.track_key for plan in plans).items())
        ),
        "uniqueTrackCount": len(track_keys),
        "uniquePayloadCount": len(payload_keys),
        "uniqueRevisionCount": len(revision_keys),
        "cueCount": sum(plan.cue_count for plan in unique_payload_plans.values()),
        "segmentCount": sum(
            plan.segment_count for plan in unique_payload_plans.values()
        ),
        "sourceByteCount": source_byte_count,
        "storedByteCount": stored_byte_count,
        "compressionRatio": (
            round(stored_byte_count / source_byte_count, 4)
            if source_byte_count
            else 0.0
        ),
        "duplicateObservationCount": duplicate_observation_count,
        "duplicateObservations": duplicate_groups,
        "duplicateObservationsTruncated": (
            duplicate_observation_count > len(duplicate_groups)
        ),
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
    plans, errors, input_files = _inspect_subtitle_files(path)
    return _build_preflight_report(db_path, path, plans, errors, input_files)


def _write_prepared_subtitle_file(
    conn: sqlite3.Connection,
    prepared: PreparedSubtitleFile,
    *,
    now: str,
    caption_identity: dict[str, str] | None = None,
) -> dict[str, object]:
    plan = prepared.plan
    identity = plan.identity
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
              content_sha256, source_format, payload_encoding, compression,
              payload_blob, byte_length, cue_count, segment_count, created_at
            ) VALUES (?, ?, 'binary', ?, ?, ?, ?, ?, ?)
            """,
            (
                plan.content_sha256,
                identity.source_format,
                PAYLOAD_COMPRESSION,
                sqlite3.Binary(prepared.payload_blob),
                plan.byte_length,
                plan.cue_count,
                plan.segment_count,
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
                plan.language_tag,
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
        (identity.video_id, identity.track_key, plan.language_tag),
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
        {
            "importer": identity.source_format,
            "trackKey": identity.track_key,
            **({"caption": caption_identity} if caption_identity else {}),
        },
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
                plan.content_sha256,
                now,
                plan.path.name,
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
            (track_id, plan.content_sha256),
        ).fetchone()[0]
    )
    if caption_identity and not revision_inserted:
        # A fetch can identify a previous file-only capture; a file import cannot erase it.
        caption_json = json.dumps(caption_identity, sort_keys=True)
        track_metadata_updated |= conn.execute(
            "UPDATE subtitle_revisions SET provenance_json = json_set(provenance_json, '$.caption', json(?)) "
            "WHERE revision_id = ? AND json_extract(provenance_json, '$.caption') IS NOT json(?)",
            (caption_json, revision_id, caption_json),
        ).rowcount == 1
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
            INSERT INTO subtitle_search_segments(
              content_sha256, segment_index, start_ms, end_ms, text
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    plan.content_sha256,
                    index,
                    segment.start_ms,
                    segment.end_ms,
                    segment.text,
                )
                for index, segment in enumerate(prepared.segments)
            ],
        )
    return {
        "path": str(plan.path),
        "videoId": identity.video_id,
        "trackKey": identity.track_key,
        "languageTag": plan.language_tag,
        "contentSha256": plan.content_sha256,
        "mediaInserted": media_inserted,
        "mediaUpdated": media_updated,
        "trackInserted": track_inserted,
        "trackUpdated": track_metadata_updated or current_revision_updated,
        "payloadInserted": payload_inserted,
        "revisionInserted": revision_inserted,
        "byteLength": plan.byte_length,
        "storedByteLength": plan.stored_byte_length,
        "cueCount": plan.cue_count,
        "segmentCount": plan.segment_count,
    }


def _refresh_current_media_payloads(
    conn: sqlite3.Connection,
    video_ids: Iterable[str],
) -> None:
    for video_id in sorted(set(video_ids)):
        conn.execute(
            "DELETE FROM current_media_payloads WHERE service = 'youtube' AND media_id = ?",
            (video_id,),
        )
        conn.execute(
            """
            INSERT INTO current_media_payloads(
              service, media_id, content_sha256, preferred_track_id
            )
            SELECT t.service,
                   t.media_id,
                   r.content_sha256,
                   COALESCE(
                     MIN(CASE WHEN t.is_original = 1 THEN t.track_id END),
                     MIN(t.track_id)
                   ) AS preferred_track_id
            FROM subtitle_tracks t
            JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
            WHERE t.service = 'youtube' AND t.media_id = ?
            GROUP BY t.service, t.media_id, r.content_sha256
            """,
            (video_id,),
        )


def _update_catalog_stats(
    conn: sqlite3.Connection,
    delta: ImportDelta,
    *,
    now: str,
) -> None:
    if not delta.has_changes():
        return
    updated = conn.execute(
        """
        UPDATE catalog_stats
        SET media_count = media_count + ?,
            track_count = track_count + ?,
            payload_count = payload_count + ?,
            revision_count = revision_count + ?,
            cue_count = cue_count + ?,
            segment_count = segment_count + ?,
            source_byte_count = source_byte_count + ?,
            stored_byte_count = stored_byte_count + ?,
            updated_at = ?
        WHERE singleton = 1
        """,
        (
            delta.media_count,
            delta.track_count,
            delta.payload_count,
            delta.revision_count,
            delta.cue_count,
            delta.segment_count,
            delta.source_byte_count,
            delta.stored_byte_count,
            now,
        ),
    ).rowcount
    if updated != 1:
        raise RuntimeError("Subtitle catalog statistics row is missing")


def _result_changed(result: dict[str, object]) -> bool:
    return any(
        bool(result[key])
        for key in (
            "mediaInserted",
            "mediaUpdated",
            "trackInserted",
            "trackUpdated",
            "payloadInserted",
            "revisionInserted",
        )
    )


def import_subtitle_file(
    db_path: Path | str, subtitle_path: Path | str, *, caption_identity: dict[str, str] | None = None,
) -> dict[str, object]:
    prepared = _prepare_subtitle_file(subtitle_path)
    initialize_database(db_path)
    conn = connect(db_path)
    try:
        now = utc_now()
        with conn:
            result = _write_prepared_subtitle_file(conn, prepared, now=now, caption_identity=caption_identity)
            if _result_changed(result):
                _refresh_current_media_payloads(conn, [prepared.plan.identity.video_id])
            delta = ImportDelta()
            delta.add_result(result)
            _update_catalog_stats(conn, delta, now=now)
            return result
    finally:
        conn.close()


def subtitle_files(path: Path | str) -> list[Path]:
    return [
        candidate
        for candidate in _input_files(path)
        if candidate.suffix.casefold() in SUPPORTED_EXTENSIONS
    ]


def import_subtitle_files(
    db_path: Path | str,
    path: Path | str,
    *,
    batch_size: int = DEFAULT_IMPORT_BATCH_SIZE,
) -> dict[str, object]:
    batch_size = int(batch_size)
    if batch_size < 1 or batch_size > 5_000:
        raise ValueError("Import batch size must be between 1 and 5000")
    plans, errors, input_files = _inspect_subtitle_files(path)
    preflight = _build_preflight_report(db_path, path, plans, errors, input_files)
    if errors:
        raise SubtitleImportPreflightError(preflight)
    unique_plans: list[SubtitleFilePlan] = []
    skipped_duplicates: list[dict[str, object]] = []
    seen: set[tuple[tuple[str, str, str, str, str, str], str]] = set()
    for plan in plans:
        if plan.observation_identity in seen:
            if len(skipped_duplicates) < MAX_REPORT_EXAMPLES:
                skipped_duplicates.append(
                    {
                        "path": str(plan.path),
                        "videoId": plan.identity.video_id,
                        "trackKey": plan.identity.track_key,
                        "contentSha256": plan.content_sha256,
                        "reason": "duplicate-observation-in-input",
                    }
                )
            continue
        seen.add(plan.observation_identity)
        unique_plans.append(plan)

    initialize_database(db_path)
    conn = connect(db_path)
    total_delta = ImportDelta()
    files_changed = 0
    files_unchanged = 0
    chunks_committed = 0
    try:
        for plan_chunk in _chunks(unique_plans, batch_size):
            payload_cache: dict[str, tuple[bytes, tuple[SubtitleCue, ...]]] = {}
            prepared_chunk = [
                _prepare_subtitle_plan(plan, payload_cache) for plan in plan_chunk
            ]
            now = utc_now()
            chunk_delta = ImportDelta()
            affected_video_ids: set[str] = set()
            with conn:
                for prepared in prepared_chunk:
                    result = _write_prepared_subtitle_file(conn, prepared, now=now)
                    changed = _result_changed(result)
                    files_changed += int(changed)
                    files_unchanged += int(not changed)
                    if changed:
                        affected_video_ids.add(prepared.plan.identity.video_id)
                    chunk_delta.add_result(result)
                _refresh_current_media_payloads(conn, affected_video_ids)
                _update_catalog_stats(conn, chunk_delta, now=now)
            total_delta.merge(chunk_delta)
            chunks_committed += 1
    finally:
        conn.close()
    return {
        "preflight": preflight,
        "imported": {
            "filesProcessed": len(unique_plans),
            "filesChanged": files_changed,
            "filesUnchanged": files_unchanged,
            "chunksCommitted": chunks_committed,
            "rowsInserted": total_delta.row_counts(),
            "logicalCuesAdded": total_delta.cue_count,
            "searchSegmentsAdded": total_delta.segment_count,
            "sourceBytesAdded": total_delta.source_byte_count,
            "storedBytesAdded": total_delta.stored_byte_count,
        },
        "skippedDuplicateObservationCount": len(plans) - len(unique_plans),
        "skippedDuplicateObservations": skipped_duplicates,
        "skippedDuplicateObservationsTruncated": (
            len(plans) - len(unique_plans) > len(skipped_duplicates)
        ),
    }
