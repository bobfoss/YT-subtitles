"""Bounded read models exposed by the CLI and YT Library plugin."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .database import connect
from .importers import parse_ttml
from .payloads import decompress_payload


SEARCH_TOKEN = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)
MAX_EXACT_SEARCH_TOTAL = 10_000
MAX_SEARCH_PAGE_SIZE = 500
MAX_VIDEO_BATCH_SIZE = 500
MAX_CUE_PAGE_SIZE = 1_000


def _fts_query(value: str) -> str:
    tokens = SEARCH_TOKEN.findall(value)
    if not tokens:
        raise ValueError("Search query must contain at least one word or number")
    return " AND ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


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
                WHERE mi.service = 'youtube'
                  AND EXISTS (
                    SELECT 1
                    FROM current_media_payloads current
                    WHERE current.service = mi.service
                      AND current.media_id = mi.media_id
                  )
                ORDER BY mi.media_id
                """
            )
        }
    finally:
        conn.close()


def list_video_tracks(db_path: Path | str, video_id: str) -> dict[str, Any]:
    conn = connect(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT t.track_id,
                   t.service,
                   t.media_id AS video_id,
                   t.source,
                   t.source_track_key,
                   t.language_tag,
                   t.language_name,
                   t.track_kind,
                   t.is_original,
                   r.revision_id,
                   r.captured_at,
                   r.source_filename,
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
                     WHERE current.service = t.service
                       AND current.media_id = t.media_id
                       AND current.content_sha256 = p.content_sha256
                       AND current.preferred_track_id = t.track_id
                   ) AS is_preferred
            FROM subtitle_tracks t
            JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
            JOIN subtitle_payloads p ON p.content_sha256 = r.content_sha256
            WHERE t.service = 'youtube' AND t.media_id = ?
            ORDER BY t.language_tag, t.source_track_key, t.track_id
            """,
            (video_id,),
        ).fetchall()
        return {"videoId": video_id, "tracks": [dict(row) for row in rows]}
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
            WHERE service = 'youtube' AND media_id IN ({placeholders})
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
            WHERE service = 'youtube'
              AND current_revision_id IS NOT NULL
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


def list_subtitle_video_ids(db_path: Path | str) -> frozenset[str]:
    conn = connect(db_path, read_only=True)
    try:
        return frozenset(
            str(row[0])
            for row in conn.execute(
                """
                SELECT DISTINCT media_id
                FROM current_media_payloads
                WHERE service = 'youtube'
                """
            )
        )
    finally:
        conn.close()


def search_subtitle_video_ids(
    db_path: Path | str,
    query: str,
) -> frozenset[str]:
    try:
        match_query = _fts_query(query.strip())
    except ValueError:
        return frozenset()
    conn = connect(db_path, read_only=True)
    try:
        return frozenset(
            str(row[0])
            for row in conn.execute(
                """
                SELECT DISTINCT m.media_id
                FROM subtitle_search_fts
                JOIN subtitle_search_segments s
                  ON s.segment_id = subtitle_search_fts.rowid
                JOIN current_media_payloads m
                  ON m.content_sha256 = s.content_sha256
                WHERE subtitle_search_fts MATCH ?
                  AND m.service = 'youtube'
                """,
                (match_query,),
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
              AND m.service = 'youtube'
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
                   t.track_kind,
                   t.is_original,
                   s.start_ms,
                   s.end_ms,
                   snippet(subtitle_search_fts, 0, '<mark>', '</mark>', '…', 24) AS snippet
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            JOIN current_media_payloads m
              ON m.content_sha256 = s.content_sha256
            JOIN subtitle_tracks t ON t.track_id = m.preferred_track_id
            WHERE subtitle_search_fts MATCH ?
              AND m.service = 'youtube'
              AND s.segment_id IN ({segment_placeholders})
            ORDER BY m.media_id, s.start_ms, t.track_id
            """,
            (match_query, *segment_ids),
        ).fetchall()
        requested_ids = set(ordered_ids)
        hits_by_video: dict[str, dict[str, Any]] = {}
        for row in rows:
            hit = dict(row)
            video_id = str(hit["video_id"])
            if video_id in requested_ids:
                hits_by_video.setdefault(video_id, hit)
        return {
            "query": query.strip(),
            "hits": [hits_by_video[video_id] for video_id in ordered_ids if video_id in hits_by_video],
        }
    finally:
        conn.close()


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
) -> dict[str, Any]:
    limit = max(1, min(int(limit), MAX_CUE_PAGE_SIZE))
    offset = max(0, int(offset))
    conn = connect(db_path, read_only=True)
    try:
        row = conn.execute(
            """
            SELECT t.track_id,
                   t.source_track_key,
                   t.language_tag,
                   t.language_name,
                   t.track_kind,
                   t.is_original,
                   r.captured_at,
                   r.content_sha256
            FROM subtitle_tracks t
            JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
            WHERE t.service = 'youtube' AND t.media_id = ? AND t.track_id = ?
            """,
            (video_id, track_id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise KeyError(f"Subtitle track not found for video {video_id}: {track_id}")
    payload = load_payload_cues(db_path, str(row["content_sha256"]))
    cues = payload["cues"]
    total = len(cues)
    if total and offset >= total:
        offset = ((total - 1) // limit) * limit
    return {
        "videoId": video_id,
        "trackId": int(row["track_id"]),
        "sourceTrackKey": str(row["source_track_key"]),
        "languageTag": str(row["language_tag"]),
        "languageName": str(row["language_name"]),
        "trackKind": str(row["track_kind"]),
        "isOriginal": bool(row["is_original"]),
        "capturedAt": str(row["captured_at"]),
        "contentSha256": str(row["content_sha256"]),
        "total": total,
        "limit": limit,
        "offset": offset,
        "cues": cues[offset : offset + limit],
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
                    WHERE mi.service = 'youtube'
                      AND EXISTS (
                        SELECT 1
                        FROM current_media_payloads current
                        WHERE current.service = mi.service
                          AND current.media_id = mi.media_id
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
                WHERE mi.service = 'youtube'
                  AND EXISTS (
                    SELECT 1
                    FROM current_media_payloads current
                    WHERE current.service = mi.service
                      AND current.media_id = mi.media_id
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
                   t.track_kind,
                   t.is_original,
                   s.start_ms,
                   s.end_ms,
                   snippet(subtitle_search_fts, 0, '<mark>', '</mark>', '…', 24) AS snippet,
                   bm25(subtitle_search_fts) AS rank
            FROM subtitle_search_fts
            JOIN subtitle_search_segments s
              ON s.segment_id = subtitle_search_fts.rowid
            JOIN current_media_payloads m
              ON m.content_sha256 = s.content_sha256
            JOIN media_items mi
              ON mi.service = m.service AND mi.media_id = m.media_id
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
            "hits": [dict(row) for row in rows],
        }
    finally:
        conn.close()
