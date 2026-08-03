PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sidecar_metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_items (
  service TEXT NOT NULL,
  media_id TEXT NOT NULL,
  title_snapshot TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (service, media_id)
);

CREATE TABLE IF NOT EXISTS subtitle_payloads (
  content_sha256 TEXT PRIMARY KEY,
  source_format TEXT NOT NULL,
  raw_text TEXT NOT NULL,
  byte_length INTEGER NOT NULL CHECK (byte_length >= 0),
  created_at TEXT NOT NULL,
  CHECK (length(content_sha256) = 64)
);

CREATE TABLE IF NOT EXISTS subtitle_tracks (
  track_id INTEGER PRIMARY KEY,
  service TEXT NOT NULL,
  media_id TEXT NOT NULL,
  source TEXT NOT NULL,
  source_track_key TEXT NOT NULL DEFAULT '',
  language_tag TEXT NOT NULL DEFAULT '',
  language_name TEXT NOT NULL DEFAULT '',
  track_kind TEXT NOT NULL DEFAULT 'unknown',
  is_original INTEGER CHECK (is_original IN (0, 1) OR is_original IS NULL),
  current_revision_id INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (
    service,
    media_id,
    source,
    source_track_key,
    language_tag,
    track_kind
  ),
  FOREIGN KEY (service, media_id)
    REFERENCES media_items(service, media_id)
    ON DELETE CASCADE,
  FOREIGN KEY (current_revision_id)
    REFERENCES subtitle_revisions(revision_id)
    ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS subtitle_revisions (
  revision_id INTEGER PRIMARY KEY,
  track_id INTEGER NOT NULL,
  content_sha256 TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  source_filename TEXT NOT NULL DEFAULT '',
  provenance_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (track_id, content_sha256),
  FOREIGN KEY (track_id) REFERENCES subtitle_tracks(track_id) ON DELETE CASCADE,
  FOREIGN KEY (content_sha256)
    REFERENCES subtitle_payloads(content_sha256)
    ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS subtitle_cues (
  content_sha256 TEXT NOT NULL,
  cue_index INTEGER NOT NULL CHECK (cue_index >= 0),
  start_ms INTEGER NOT NULL CHECK (start_ms >= 0),
  end_ms INTEGER NOT NULL CHECK (end_ms >= start_ms),
  text TEXT NOT NULL,
  PRIMARY KEY (content_sha256, cue_index),
  FOREIGN KEY (content_sha256)
    REFERENCES subtitle_payloads(content_sha256)
    ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS subtitle_search_segments (
  segment_id INTEGER PRIMARY KEY,
  content_sha256 TEXT NOT NULL,
  segment_index INTEGER NOT NULL CHECK (segment_index >= 0),
  start_ms INTEGER NOT NULL CHECK (start_ms >= 0),
  end_ms INTEGER NOT NULL CHECK (end_ms >= start_ms),
  text TEXT NOT NULL,
  UNIQUE (content_sha256, segment_index),
  FOREIGN KEY (content_sha256)
    REFERENCES subtitle_payloads(content_sha256)
    ON DELETE CASCADE
);

CREATE VIRTUAL TABLE IF NOT EXISTS subtitle_search_fts USING fts5(
  text,
  content='subtitle_search_segments',
  content_rowid='segment_id',
  tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS subtitle_search_segments_ai
AFTER INSERT ON subtitle_search_segments BEGIN
  INSERT INTO subtitle_search_fts(rowid, text) VALUES (new.segment_id, new.text);
END;

CREATE TRIGGER IF NOT EXISTS subtitle_search_segments_ad
AFTER DELETE ON subtitle_search_segments BEGIN
  INSERT INTO subtitle_search_fts(subtitle_search_fts, rowid, text)
  VALUES ('delete', old.segment_id, old.text);
END;

CREATE TRIGGER IF NOT EXISTS subtitle_search_segments_au
AFTER UPDATE ON subtitle_search_segments BEGIN
  INSERT INTO subtitle_search_fts(subtitle_search_fts, rowid, text)
  VALUES ('delete', old.segment_id, old.text);
  INSERT INTO subtitle_search_fts(rowid, text) VALUES (new.segment_id, new.text);
END;

CREATE INDEX IF NOT EXISTS idx_subtitle_tracks_media
  ON subtitle_tracks(service, media_id);
CREATE INDEX IF NOT EXISTS idx_subtitle_revisions_payload
  ON subtitle_revisions(content_sha256);
CREATE INDEX IF NOT EXISTS idx_subtitle_cues_time
  ON subtitle_cues(content_sha256, start_ms);
CREATE INDEX IF NOT EXISTS idx_subtitle_segments_payload_time
  ON subtitle_search_segments(content_sha256, start_ms);
