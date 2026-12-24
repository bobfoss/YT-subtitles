"""Bounded read models exposed by the CLI and YT Library plugin."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from .database import connect
from .importers import parse_ttml
from .languages import DEFAULT_LANGUAGE, language_match
from .payloads import decompress_payload
from .track_labels import transcript_presentation

try:
    from yt_library.search_hits import fts_expression
except ImportError:  # Standalone tools and older YTL installations.
    fts_expression = None


SEARCH_TOKEN = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)
MAX_EXACT_SEARCH_TOTAL = 10_000
MAX_SEARCH_PAGE_SIZE = 500
MAX_VIDEO_BATCH_SIZE = 500
MAX_CLIP_BATCH_SIZE = 500
FTS_MARK_START = "\ufdd0"
FTS_MARK_END = "\ufdd1"


def _cue_hit_fields(marked: str) -> dict[str, str]:
    return {"field": "cue", "markedText": marked,
            "snippet": marked.replace(FTS_MARK_START, "<mark>").replace(FTS_MARK_END, "</mark>")}
MAX_CUE_PAGE_SIZE = 1_000


def _fts_query(value: str) -> str:
    if fts_expression is not None:
        expression = fts_expression(value, SEARCH_TOKEN)
        if not expression:
            raise ValueError("Search query must contain at least one word or number")
        return expression
    tokens = SEARCH_TOKEN.findall(value)
    if not tokens:
        raise ValueError("Search query must contain at least one word or number")
    return " AND ".join(
        f'"{token.replace(chr(34), chr(34) * 2)}"*' for token in tokens
    )


def _query_prefixes(value: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(token.casefold() for token in SEARCH_TOKEN.findall(value))
    )


def _text_matches_prefixes(text: str, prefixes: tuple[str, ...]) -> bool:
    text_tokens = tuple(
        token.casefold() for token in SEARCH_TOKEN.findall(text)
    )
    return bool(text_tokens) and all(
        any(token.startswith(prefix) for token in text_tokens)
        for prefix in prefixes
    )


def list_video_projections(db_path: Path | str) -> dict[str, dict[str, str]]:
    conn = connect(db_path, read_only=True)
    try:
        return {
            str(row["video_id"]): {
                "video_id": str(row["video_id"]),
                "title": str(row["title"] or ""),
            }
            for row in conn.execute(
                """
                SELECT mi.media_id AS video_id,
                       mi.title_snapshot AS title
                FROM media_items mi
                WHERE EXISTS (
                    SELECT 1
                    FROM current_media_payloads current
                    WHERE current.media_id = mi.media_id
                  )
                ORDER BY mi.media_id
                """
            )
        }
    finally:
        conn.close()


def list_video_tracks(
    db_path: Path | str, video_id: str, *, preferred_language: str = DEFAULT_LANGUAGE,
) -> dict[str, Any]:
    conn = connect(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT t.track_id,
                   t.media_id AS video_id,
                   t.source,
                   t.source_track_key,
                   t.language_tag,
                   r.revision_id,
                   r.captured_at,
                   r.source_filename,
                   r.provenance_json,
                   p.content_sha256,
                   p.source_format,
                   p.compression,
                   p.byte_length,
                   length(p.payload_blob) AS stored_byte_length,
                   p.cue_count,
                   p.segment_count,
                   EXISTS (
                     SELECT 1
                     FROM current_media_payloads current
                     WHERE current.media_id = t.media_id
                       AND current.content_sha256 = p.content_sha256
                       AND current.preferred_track_id = t.track_id
                   ) AS is_preferred
            FROM subtitle_tracks t
            JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
            JOIN subtitle_payloads p ON p.content_sha256 = r.content_sha256
            WHERE t.media_id = ?
            ORDER BY t.language_tag, t.source_track_key, t.track_id
            """,
            (video_id,),
        ).fetchall()
        tracks = []
        for row in rows:
            track = dict(row)
            identity = json.loads(track.pop("provenance_json")).get("caption") or {}
            rank, track["display_label"] = transcript_presentation(track, identity, preferred_language)
            tracks.append((rank, track))
        tracks.sort(key=lambda item: item[0])
        return {"videoId": video_id, "tracks": [track for _, track in tracks]}
    finally:
        conn.close()


def list_video_availability(
    db_path: Path | str,
    video_ids: list[str],
) -> dict[str, Any]:
    ordered_ids = list(dict.fromkeys(value.strip() for value in video_ids if value.strip()))
    if len(ordered_ids) > MAX_VIDEO_BATCH_SIZE:
        raise ValueError(f"At most {MAX_VIDEO_BATCH_SIZE} video IDs may be requested")
    availability = {
        video_id: {
            "videoId": video_id,
            "hasSubtitles": False,
            "trackCount": 0,
            "payloadCount": 0,
        }
        for video_id in ordered_ids
    }
    if not ordered_ids:
        return {"videos": availability}
    placeholders = ",".join("?" for _ in ordered_ids)
    conn = connect(db_path, read_only=True)
    try:
        for row in conn.execute(
            f"""
            SELECT media_id, COUNT(*) AS payload_count
            FROM current_media_payloads
            WHERE media_id IN ({placeholders})
            GROUP BY media_id
            """,
            ordered_ids,
        ):
            item = availability[str(row["media_id"])]
            item["hasSubtitles"] = True
            item["payloadCount"] = int(row["payload_count"])
        for row in conn.execute(
            f"""
            SELECT media_id, COUNT(*) AS track_count
            FROM subtitle_tracks
            WHERE current_revision_id IS NOT NULL
              AND media_id IN ({placeholders})
            GROUP BY media_id
            """,
            ordered_ids,
        ):
            availability[str(row["media_id"])]["trackCount"] = int(row["track_count"])
    finally:
        conn.close()
    return {"videos": availability}


def subtitle_catalog_revision(db_path: Path | str) -> str:
    conn = connect(db_path, read_only=True)
    try:
        stats = conn.execute(
            "SELECT updated_at FROM catalog_stats WHERE singleton = 1"
        ).fetchone()
        if stats is None:
            raise RuntimeError("Subtitle catalog statistics are missing")
        return str(stats["updated_at"])
    finally:
        conn.close()


def list_video_ids_with_language(
    db_path: Path | str, preferred_language: str, video_ids: Iterable[str] | None = None,
) -> frozenset[str]:
    conn = connect(db_path, read_only=True)
    try:
        matched: set[str] = set()
        ids = list(dict.fromkeys(video_ids)) if video_ids is not None else None
        batches = [None] if ids is None else [ids[i:i + 500] for i in range(0, len(ids), 500)]
        for batch in batches:
            where = "" if batch is None else "WHERE t.media_id IN (" + ",".join("?" for _ in batch) + ")"
            matched.update(
                str(row["media_id"])
                for row in conn.execute(
                    f"""
                    SELECT DISTINCT t.media_id,
                           COALESCE(NULLIF(json_extract(r.provenance_json, '$.caption.language_tag'), ''),
                                    t.language_tag) AS caption_language
                    FROM subtitle_tracks t
                    JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
                    {where}
                    """,
                    batch or (),
                )
                if language_match(row["caption_language"], preferred_language) is not None
            )
        return frozenset(matched)
    finally:
        conn.close()


def list_subtitle_video_ids(db_path: Path | str) -> frozenset[str]:
    conn = connect(db_path, read_only=True)
    try:
        return frozenset(
            str(row[0])
            for row in conn.execute(
                """
                SELECT DISTINCT media_id
                FROM current_media_payloads
                """
            )
        )
    finally:
        conn.close()


def search_subtitle_video_ids(
    db_path: Path | str,
    query: str,
    *,
    video_ids: frozenset[str] | None = None,
) -> frozenset[str]:
    try:
        match_query = _fts_query(query.strip())
    except ValueError:
        return frozenset()
    scope = "AND m.media_id IN (SELECT value FROM json_each(?))" if video_ids is not None else ""
    params = (match_query, json.dumps(sorted(video_ids))) if video_ids is not None else (match_query,)
    conn = connect(db_path, read_only=True)
    try:
        return frozenset(
            str(row[0])
            for row in conn.execute(
                f"""
                SELECT DISTINCT m.media_id
                FROM subtitle_search_fts
                JOIN subtitle_search_segments s
                  ON s.segment_id = subtitle_search_fts.rowid
                JOIN current_media_payloads m
                  ON m.content_sha256 = s.content_sha256
                WHERE subtitle_search_fts MATCH ?
                {scope}
                """,
                params,
            )
        )
    finally:
        conn.close()


def list_video_search_matches(
    db_path: Path | str,
    query: str,
    video_ids: list[str],
) -> dict[str, Any]:
    ordered_ids = list(dict.fromkeys(value.strip() for value in video_ids if value.strip()))
    if len(ordered_ids) > MAX_VIDEO_BATCH_SIZE:
        raise ValueError(f"At most {MAX_VIDEO_BATCH_SIZE} video IDs may be requested")
    if not ordered_ids:
        return {"query": query.strip(), "hits": []}
    try:
        match_query = _fts_query(query.strip())
    except ValueError:
        return {"query": query.strip(), "hits": []}
    placeholders = ",".join("?" for _ in ordered_ids)
    conn = connect(db_path, read_only=True)
    try:
        selected_segments = conn.execute(
            f"""
            SELECT m.media_id AS video_id,
                   MIN(s.segment_id) AS segment_id
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            JOIN current_media_payloads m
              ON m.content_sha256 = s.content_sha256
            WHERE subtitle_search_fts MATCH ?
              AND m.media_id IN ({placeholders})
            GROUP BY m.media_id
            """,
            (match_query, *ordered_ids),
        ).fetchall()
        if not selected_segments:
            return {"query": query.strip(), "hits": []}
        segment_ids = [int(row["segment_id"]) for row in selected_segments]
        segment_placeholders = ",".join("?" for _ in segment_ids)
        rows = conn.execute(
            f"""
            SELECT m.media_id AS video_id,
                   t.track_id,
                   t.source_track_key,
                   t.language_tag,
                   s.start_ms,
                   s.end_ms,
                   snippet(subtitle_search_fts, 0, char(0xfdd0), char(0xfdd1), '…', 24) AS snippet
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            JOIN current_media_payloads m
              ON m.content_sha256 = s.content_sha256
            JOIN subtitle_tracks t ON t.track_id = m.preferred_track_id
            WHERE subtitle_search_fts MATCH ?
              AND s.segment_id IN ({segment_placeholders})
            ORDER BY m.media_id, s.start_ms, t.track_id
            """,
            (match_query, *segment_ids),
        ).fetchall()
        requested_ids = set(ordered_ids)
        hits_by_video: dict[str, dict[str, Any]] = {}
        for row in rows:
            hit = dict(row)
            hit.update(_cue_hit_fields(hit["snippet"]))
            video_id = str(hit["video_id"])
            if video_id in requested_ids:
                hits_by_video.setdefault(video_id, hit)
        return {
            "query": query.strip(),
            "hits": [hits_by_video[video_id] for video_id in ordered_ids if video_id in hits_by_video],
        }
    finally:
        conn.close()


def _bounded_snippet(text: str, query: str, expression: str) -> str | None:
    if not text:
        return None
    if '"' in query and fts_expression is not None:
        # A matching segment may extend beyond the clip. Recheck just the in-range
        # cues with the catalog tokenizer so order, accents and marks stay identical.
        with closing(sqlite3.connect(":memory:")) as local:
            local.execute("CREATE VIRTUAL TABLE cues USING fts5(text, tokenize='unicode61 remove_diacritics 2')")
            local.execute("INSERT INTO cues(text) VALUES (?)", (text,))
            row = local.execute(
                "SELECT snippet(cues, 0, ?, ?, '…', 36) FROM cues WHERE cues MATCH ?",
                (FTS_MARK_START, FTS_MARK_END, expression),
            ).fetchone()
            return row[0] if row else None
    prefixes = _query_prefixes(query)
    if not _text_matches_prefixes(text, prefixes):
        return None
    matches = list(
        match
        for match in SEARCH_TOKEN.finditer(text)
        if any(
            match.group(0).casefold().startswith(prefix)
            for prefix in prefixes
        )
    )
    if not matches:
        return text
    first = matches[0]
    start = max(0, first.start() - 120)
    end = min(len(text), first.end() + 220)
    if start:
        boundary = text.find(" ", start)
        if boundary >= 0 and boundary < first.start():
            start = boundary + 1
    if end < len(text):
        boundary = text.rfind(" ", first.end(), end)
        if boundary > first.end():
            end = boundary
    parts: list[str] = []
    cursor = start
    for match in matches:
        if match.end() <= start or match.start() >= end:
            continue
        parts.append(text[cursor : match.start()])
        parts.append(f"{FTS_MARK_START}{match.group(0)}{FTS_MARK_END}")
        cursor = match.end()
    parts.append(text[cursor:end])
    highlighted = "".join(parts)
    return f"{'…' if start else ''}{highlighted}{'…' if end < len(text) else ''}"


def channel_search_lines(db_path: Path, video_ids: list[str], query: str) -> dict[str, list[dict]]:
    """Resolve indexed segment hits to the actual cues in each distinct current track."""
    try:
        expression = _fts_query(query)
    except ValueError:
        return {}
    conn = connect(db_path, read_only=True)
    try:
        segments = conn.execute("""
            SELECT m.media_id, m.content_sha256, s.start_ms,
                   highlight(subtitle_search_fts, 0, char(1), char(2))
            FROM subtitle_search_fts JOIN subtitle_search_segments s ON s.segment_id=subtitle_search_fts.rowid
            JOIN current_media_payloads m USING(content_sha256)
            WHERE subtitle_search_fts MATCH ? AND m.media_id IN (SELECT value FROM json_each(?))
            ORDER BY m.media_id, m.content_sha256, s.segment_index
        """, (expression, json.dumps(video_ids))).fetchall()
    finally:
        conn.close()
    tracks: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for video, digest, start, marked in segments:
        tracks.setdefault((video, digest), []).append((start, marked))
    results: dict[str, list[dict]] = {}
    for (video, digest), hits in tracks.items():
        payload = load_payload_cues(db_path, digest)
        cues = payload["cues"]
        index = 0
        for start_ms, marked in hits:
            # Indexing joins normalized cue texts with single spaces. Split the
            # FTS marks at cue boundaries, preserving its exact Unicode matching.
            words = re.sub(r"\x01([^\x02]+)\x02", lambda m: "\x01" + m[1].replace(" ", "\x02 \x01") + "\x02", marked).split(" ")
            while index < len(cues) and cues[index]["startMs"] != start_ms:
                index += 1
            position = 0
            while position < len(words) and index < len(cues):
                cue = cues[index]
                end = position + cue["text"].count(" ") + 1
                line = " ".join(words[position:end])
                if "\x01" in line:
                    results.setdefault(video, []).append({
                        "target": f"{digest}:{index}", "offsetMs": cue["startMs"],
                        "label": payload["languageTag"],
                        **_cue_hit_fields(line.replace("\x01", FTS_MARK_START).replace("\x02", FTS_MARK_END)),
                    })
                position = end
                index += 1
    for rows in results.values():
        rows.sort(key=lambda row: (row["offsetMs"], row["target"]))
    return results


def list_clip_search_matches(
    db_path: Path | str,
    query: str,
    clips: list[dict[str, Any]],
) -> dict[str, Any]:
    ordered_clips: list[dict[str, Any]] = []
    seen_clip_ids: set[str] = set()
    for raw_clip in clips:
        clip_id = str(raw_clip.get("clip_id") or "").strip()
        source_video_id = str(raw_clip.get("source_video_id") or "").strip()
        if not clip_id or not source_video_id or clip_id in seen_clip_ids:
            continue
        try:
            start_ms = max(0, int(raw_clip.get("start_ms") or 0))
            end_ms = int(raw_clip.get("end_ms") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid subtitle bounds for clip {clip_id}") from exc
        if end_ms <= start_ms:
            raise ValueError(f"Clip end must be after its start: {clip_id}")
        seen_clip_ids.add(clip_id)
        ordered_clips.append(
            {
                "clip_id": clip_id,
                "source_video_id": source_video_id,
                "start_ms": start_ms,
                "end_ms": end_ms,
            }
        )
    if len(ordered_clips) > MAX_CLIP_BATCH_SIZE:
        raise ValueError(f"At most {MAX_CLIP_BATCH_SIZE} clips may be requested")
    if not ordered_clips:
        return {"query": query.strip(), "clipIds": [], "hits": []}

    source_ids = list(
        dict.fromkeys(clip["source_video_id"] for clip in ordered_clips)
    )
    placeholders = ",".join("?" for _ in source_ids)
    conn = connect(db_path, read_only=True)
    try:
        available_sources = frozenset(
            str(row[0])
            for row in conn.execute(
                f"""
                SELECT DISTINCT media_id
                FROM current_media_payloads
                WHERE media_id IN ({placeholders})
                """,
                source_ids,
            )
        )
        clip_ids = [
            clip["clip_id"]
            for clip in ordered_clips
            if clip["source_video_id"] in available_sources
        ]
        try:
            match_query = _fts_query(query.strip())
        except ValueError:
            return {"query": query.strip(), "clipIds": clip_ids, "hits": []}
        rows = conn.execute(
            f"""
            SELECT DISTINCT m.media_id AS video_id,
                   m.content_sha256,
                   t.track_id,
                   t.source_track_key,
                   t.language_tag
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            JOIN current_media_payloads m
              ON m.content_sha256 = s.content_sha256
            JOIN subtitle_tracks t ON t.track_id = m.preferred_track_id
            WHERE subtitle_search_fts MATCH ?
              AND m.media_id IN ({placeholders})
            ORDER BY m.media_id, t.track_id
            """,
            (match_query, *source_ids),
        ).fetchall()
    finally:
        conn.close()

    rows_by_source: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_source.setdefault(str(row["video_id"]), []).append(dict(row))
    payload_cache: dict[str, dict[str, Any]] = {}
    hits: list[dict[str, Any]] = []
    for clip in ordered_clips:
        for row in rows_by_source.get(clip["source_video_id"], []):
            content_sha256 = str(row["content_sha256"])
            payload = payload_cache.get(content_sha256)
            if payload is None:
                payload = load_payload_cues(db_path, content_sha256)
                payload_cache[content_sha256] = payload
            bounded_cues = [
                cue
                for cue in payload["cues"]
                if int(cue["startMs"]) < clip["end_ms"]
                and int(cue["endMs"]) > clip["start_ms"]
            ]
            bounded_text = " ".join(str(cue["text"]) for cue in bounded_cues).strip()
            snippet = _bounded_snippet(bounded_text, query, match_query)
            if snippet is None:
                continue
            hit = {
                "clip_id": clip["clip_id"],
                "video_id": clip["source_video_id"],
                "track_id": row["track_id"],
                "source_track_key": row["source_track_key"],
                "language_tag": row["language_tag"],
                "start_ms": max(clip["start_ms"], int(bounded_cues[0]["startMs"])),
                "end_ms": min(clip["end_ms"], int(bounded_cues[-1]["endMs"])),
                **_cue_hit_fields(snippet),
            }
            hits.append(hit)
            break
    return {"query": query.strip(), "clipIds": clip_ids, "hits": hits}


def load_payload_cues(db_path: Path | str, content_sha256: str) -> dict[str, Any]:
    conn = connect(db_path, read_only=True)
    try:
        row = conn.execute(
            """
            SELECT compression, payload_blob, byte_length, cue_count
            FROM subtitle_payloads
            WHERE content_sha256 = ?
            """,
            (content_sha256,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise KeyError(f"Subtitle payload not found: {content_sha256}")
    raw_bytes = decompress_payload(
        bytes(row["payload_blob"]),
        compression=str(row["compression"]),
        byte_length=int(row["byte_length"]),
        content_sha256=content_sha256,
    )
    language_tag, cues = parse_ttml(raw_bytes)
    if len(cues) != int(row["cue_count"]):
        raise ValueError(
            "Stored subtitle cue count does not match canonical payload: "
            f"expected {row['cue_count']}, parsed {len(cues)}"
        )
    return {
        "contentSha256": content_sha256,
        "languageTag": language_tag,
        "cueCount": len(cues),
        "cues": [
            {"startMs": cue.start_ms, "endMs": cue.end_ms, "text": cue.text}
            for cue in cues
        ],
    }


def load_track_cues(
    db_path: Path | str,
    video_id: str,
    track_id: int,
    *,
    limit: int = 500,
    offset: int = 0,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), MAX_CUE_PAGE_SIZE))
    offset = max(0, int(offset))
    if (start_ms is None) != (end_ms is None):
        raise ValueError("Both start_ms and end_ms are required for bounded cues")
    if start_ms is not None and end_ms is not None:
        start_ms = max(0, int(start_ms))
        end_ms = int(end_ms)
        if end_ms <= start_ms:
            raise ValueError("Cue end must be after its start")
    conn = connect(db_path, read_only=True)
    try:
        row = conn.execute(
            """
            SELECT t.track_id,
                   t.source_track_key,
                   t.language_tag,
                   r.captured_at,
                   r.content_sha256
            FROM subtitle_tracks t
            JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
            WHERE t.media_id = ? AND t.track_id = ?
            """,
            (video_id, track_id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise KeyError(f"Subtitle track not found for video {video_id}: {track_id}")
    payload = load_payload_cues(db_path, str(row["content_sha256"]))
    cues = payload["cues"]
    if start_ms is not None and end_ms is not None:
        cues = [
            {
                **cue,
                "startMs": max(start_ms, int(cue["startMs"])),
                "endMs": min(end_ms, int(cue["endMs"])),
            }
            for cue in cues
            if int(cue["startMs"]) < end_ms and int(cue["endMs"]) > start_ms
        ]
    total = len(cues)
    if total and offset >= total:
        offset = ((total - 1) // limit) * limit
    return {
        "videoId": video_id,
        "trackId": int(row["track_id"]),
        "sourceTrackKey": str(row["source_track_key"]),
        "languageTag": str(row["language_tag"]),
        "capturedAt": str(row["captured_at"]),
        "contentSha256": str(row["content_sha256"]),
        "total": total,
        "limit": limit,
        "offset": offset,
        "startMs": start_ms,
        "endMs": end_ms,
        "cues": cues[offset : offset + limit],
    }


def search_track_segments(
    db_path: Path | str,
    video_id: str,
    track_id: int,
    query: str,
    *,
    limit: int = 100,
    offset: int = 0,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), MAX_CUE_PAGE_SIZE))
    offset = max(0, int(offset))
    query = query.strip()
    match_query = _fts_query(query)
    if (start_ms is None) != (end_ms is None):
        raise ValueError("Both start_ms and end_ms are required for bounded search")
    if start_ms is not None and end_ms is not None:
        start_ms = max(0, int(start_ms))
        end_ms = int(end_ms)
        if end_ms <= start_ms:
            raise ValueError("Search end must be after its start")

    conn = connect(db_path, read_only=True)
    try:
        track = conn.execute(
            """
            SELECT t.track_id,
                   t.source_track_key,
                   t.language_tag,
                   r.captured_at,
                   r.content_sha256
            FROM subtitle_tracks t
            JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
            WHERE t.media_id = ? AND t.track_id = ?
            """,
            (video_id, track_id),
        ).fetchone()
        if track is None:
            raise KeyError(f"Subtitle track not found for video {video_id}: {track_id}")

        bounds_sql = ""
        bounds_params: tuple[int, int] = ()
        page_sql = " LIMIT ? OFFSET ?"
        page_params: tuple[int, int] = (limit, offset)
        total = 0
        if start_ms is not None and end_ms is not None:
            bounds_sql = " AND s.start_ms < ? AND s.end_ms > ?"
            bounds_params = (end_ms, start_ms)
            page_sql = ""
            page_params = ()
        else:
            total = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM subtitle_search_fts
                    JOIN subtitle_search_segments s
                      ON s.segment_id = subtitle_search_fts.rowid
                    WHERE subtitle_search_fts MATCH ?
                      AND s.content_sha256 = ?
                    """,
                    (match_query, str(track["content_sha256"])),
                ).fetchone()[0]
            )
        rows = conn.execute(
            f"""
            SELECT s.segment_id,
                   s.start_ms,
                   s.end_ms,
                   snippet(
                     subtitle_search_fts,
                     0,
                     char(0xfdd0),
                     char(0xfdd1),
                     '…',
                     36
                   ) AS snippet
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            WHERE subtitle_search_fts MATCH ?
              AND s.content_sha256 = ?
              {bounds_sql}
            ORDER BY s.start_ms, s.segment_id
            {page_sql}
            """,
            (
                match_query,
                str(track["content_sha256"]),
                *bounds_params,
                *page_params,
            ),
        ).fetchall()
    finally:
        conn.close()

    matches = [
        {
            "startMs": int(row["start_ms"]),
            "endMs": int(row["end_ms"]),
            **_cue_hit_fields(row["snippet"]),
        }
        for row in rows
    ]
    if start_ms is not None and end_ms is not None and matches:
        payload = load_payload_cues(db_path, str(track["content_sha256"]))
        bounded_matches: list[dict[str, Any]] = []
        for match in matches:
            match_start = max(start_ms, int(match["startMs"]))
            match_end = min(end_ms, int(match["endMs"]))
            bounded_cues = [
                cue
                for cue in payload["cues"]
                if int(cue["startMs"]) < match_end
                and int(cue["endMs"]) > match_start
            ]
            bounded_text = " ".join(str(cue["text"]) for cue in bounded_cues).strip()
            snippet = _bounded_snippet(bounded_text, query, match_query)
            if snippet is None:
                continue
            bounded_matches.append(
                {
                    "startMs": max(start_ms, int(bounded_cues[0]["startMs"])),
                    "endMs": min(end_ms, int(bounded_cues[-1]["endMs"])),
                    **_cue_hit_fields(snippet),
                }
            )
        matches = bounded_matches

    if start_ms is not None and end_ms is not None:
        total = len(matches)
        matches = matches[offset : offset + limit]
    return {
        "videoId": video_id,
        "trackId": int(track["track_id"]),
        "sourceTrackKey": str(track["source_track_key"]),
        "languageTag": str(track["language_tag"]),
        "capturedAt": str(track["captured_at"]),
        "contentSha256": str(track["content_sha256"]),
        "query": query,
        "total": total,
        "limit": limit,
        "offset": offset,
        "startMs": start_ms,
        "endMs": end_ms,
        "matches": matches,
    }


def search_subtitles(
    db_path: Path | str,
    query: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    query = query.strip()
    limit = max(1, min(int(limit), MAX_SEARCH_PAGE_SIZE))
    offset = max(0, int(offset))
    if not query:
        conn = connect(db_path, read_only=True)
        try:
            total = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM media_items mi
                    WHERE EXISTS (
                        SELECT 1
                        FROM current_media_payloads current
                        WHERE current.media_id = mi.media_id
                      )
                    """
                ).fetchone()[0]
            )
            rows = conn.execute(
                """
                SELECT mi.media_id AS video_id,
                       mi.title_snapshot AS media_title,
                       1 AS catalog_item
                FROM media_items mi
                WHERE EXISTS (
                    SELECT 1
                    FROM current_media_payloads current
                    WHERE current.media_id = mi.media_id
                  )
                ORDER BY CASE WHEN mi.title_snapshot = '' THEN 1 ELSE 0 END,
                         mi.title_snapshot COLLATE NOCASE,
                         mi.media_id
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
            return {
                "query": query,
                "limit": limit,
                "offset": offset,
                "total": total,
                "totalIsExact": True,
                "hits": [dict(row) for row in rows],
            }
        finally:
            conn.close()
    match_query = _fts_query(query)
    conn = connect(db_path, read_only=True)
    try:
        bounded_total = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM (
                  SELECT 1
                  FROM subtitle_search_fts
                  JOIN subtitle_search_segments s
                    ON s.segment_id = subtitle_search_fts.rowid
                  JOIN current_media_payloads m
                    ON m.content_sha256 = s.content_sha256
                  WHERE subtitle_search_fts MATCH ?
                  LIMIT ?
                )
                """,
                (match_query, MAX_EXACT_SEARCH_TOTAL + 1),
            ).fetchone()[0]
        )
        total_is_exact = bounded_total <= MAX_EXACT_SEARCH_TOTAL
        rows = conn.execute(
            """
            SELECT m.media_id AS video_id,
                   mi.title_snapshot AS media_title,
                   t.track_id,
                   t.source_track_key,
                   t.language_tag,
                   s.start_ms,
                   s.end_ms,
                   snippet(subtitle_search_fts, 0, char(0xfdd0), char(0xfdd1), '…', 24) AS snippet,
                   bm25(subtitle_search_fts) AS rank
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            JOIN current_media_payloads m
              ON m.content_sha256 = s.content_sha256
            JOIN media_items mi
              ON mi.media_id = m.media_id
            JOIN subtitle_tracks t ON t.track_id = m.preferred_track_id
            WHERE subtitle_search_fts MATCH ?
            ORDER BY rank, m.media_id, s.start_ms, t.track_id
            LIMIT ? OFFSET ?
            """,
            (match_query, limit, offset),
        ).fetchall()
        return {
            "query": query,
            "limit": limit,
            "offset": offset,
            "total": min(bounded_total, MAX_EXACT_SEARCH_TOTAL),
            "totalIsExact": total_is_exact,
            "hits": [{**dict(row), **_cue_hit_fields(row["snippet"])} for row in rows],
        }
    finally:
        conn.close()
