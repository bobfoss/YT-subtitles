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


def _fts_query(value: str) -> str:
    tokens = SEARCH_TOKEN.findall(value)
    if not tokens:
        raise ValueError("Search query must contain at least one word or number")
    return " AND ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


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
                   p.segment_count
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


def search_subtitles(
    db_path: Path | str,
    query: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    query = query.strip()
    match_query = _fts_query(query)
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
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
