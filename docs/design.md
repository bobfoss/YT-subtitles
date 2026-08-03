# YT Subtitles Design

## Boundary

YT Subtitles is a standalone Python project and SQLite database. It imports,
fetches, parses, indexes, searches, and exports subtitles. It is also an
optional YT Library plugin discovered through the `yt_library.plugins` Python
entry-point group.

The dependency direction is one-way: YT Subtitles implements the YT Library
plugin API; YT Library has no import or package dependency on YT Subtitles.
Installing does not activate the plugin. Activation must be explicit in YT
Library configuration.

YT Library never opens the sidecar for writing, migrates its schema, or creates
cross-database foreign keys. The plugin opens its own database and returns video
IDs, track metadata, timed search hits, and status data. YT Library may hydrate
those video IDs from its canonical video database.

## Data ownership

- `media_items` contains portable media identity and an optional title snapshot.
- `subtitle_tracks` distinguishes source tracks by service, media ID, language,
  source key, and track kind. A video can have any number of tracks.
- `subtitle_payloads` stores each exact source payload once by SHA-256.
- `subtitle_revisions` records when a track was observed with a payload.
- `subtitle_cues` preserves parsed timing and text.
- `subtitle_search_segments` is a rebuildable timed search projection.
- `subtitle_search_fts` is the FTS5 index over the search projection.

Source payloads are canonical. Cues, segments, and FTS data are derived and can
be rebuilt. Source filenames are provenance only; absolute paths are never
required for portability.

Directory imports are preflighted in full before database writes begin. Exact
repeated observations within an input are reported and imported once. Track
labels remain distinct even when they refer to the same content-addressed
payload, so source identity is preserved without duplicating subtitle text or
search hits. Re-importing unchanged content does not create revisions or change
stored timestamps. Non-TTML derivatives such as readable text are reported as
ignored inputs rather than stored as additional tracks.

The sidecar deliberately does not enforce YouTube's current 11-character ID
shape in the database. Importers can recognize known filename conventions, but
stored IDs remain opaque text.

## Plugin API version 1

The first host contract supports:

- plugin identity and API compatibility validation;
- explicit enabled-plugin configuration;
- lifecycle start and shutdown;
- status and capability reporting;
- namespaced JSON GET routes;
- failure containment around discovery, startup, and requests.

YT Subtitles initially exposes:

- `GET /api/plugins/subtitles/status`
- `GET /api/plugins/subtitles/videos/{video_id}/tracks`
- `GET /api/plugins/subtitles/search?q=...`

Frontend extension points and subtitle acquisition are intentionally deferred
until the read-only data and API boundary has been exercised.
