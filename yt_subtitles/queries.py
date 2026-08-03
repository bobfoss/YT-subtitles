"""Read models exposed by the standalone CLI and YT Library plugin."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .database import connect


SEARCH_TOKEN = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)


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
                   p.byte_length,
                   (SELECT COUNT(*)
                    FROM subtitle_cues c
                    WHERE c.content_sha256 = p.content_sha256) AS cue_count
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
        total = int(
            conn.execute(
                """
                WITH current_payloads AS MATERIALIZED (
                  SELECT t.track_id,
                         t.media_id,
                         t.source_track_key,
                         t.language_tag,
                         t.track_kind,
                         t.is_original,
                         r.content_sha256,
                         ROW_NUMBER() OVER (
                           PARTITION BY t.service, t.media_id, r.content_sha256
                           ORDER BY COALESCE(t.is_original, 0) DESC, t.track_id
                         ) AS content_rank
                  FROM subtitle_tracks t
                  JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
                  WHERE t.service = 'youtube'
                )
                SELECT COUNT(*)
                FROM subtitle_search_fts
                JOIN subtitle_search_segments s
                  ON s.segment_id = subtitle_search_fts.rowid
                JOIN current_payloads t
                  ON t.content_sha256 = s.content_sha256 AND t.content_rank = 1
                WHERE subtitle_search_fts MATCH ?
                """,
                (match_query,),
            ).fetchone()[0]
        )
        rows = conn.execute(
            """
            WITH current_payloads AS MATERIALIZED (
              SELECT t.track_id,
                     t.media_id,
                     t.source_track_key,
                     t.language_tag,
                     t.track_kind,
                     t.is_original,
                     r.content_sha256,
                     ROW_NUMBER() OVER (
                       PARTITION BY t.service, t.media_id, r.content_sha256
                       ORDER BY COALESCE(t.is_original, 0) DESC, t.track_id
                     ) AS content_rank
              FROM subtitle_tracks t
              JOIN subtitle_revisions r ON r.revision_id = t.current_revision_id
              WHERE t.service = 'youtube'
            )
            SELECT t.media_id AS video_id,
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
            JOIN current_payloads t
              ON t.content_sha256 = s.content_sha256 AND t.content_rank = 1
            WHERE subtitle_search_fts MATCH ?
            ORDER BY rank, t.media_id, s.start_ms, t.track_id
            LIMIT ? OFFSET ?
            """,
            (match_query, limit, offset),
        ).fetchall()
        return {
            "query": query,
            "limit": limit,
            "offset": offset,
            "total": total,
            "hits": [dict(row) for row in rows],
        }
    finally:
        conn.close()
