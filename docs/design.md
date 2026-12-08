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
or clip membership IDs, track metadata, timed search hits, and status data. YT
Library may hydrate source video IDs from its canonical video database.

## Data ownership

- `media_items` contains a required YouTube video ID and an optional title
  snapshot. Imports without a determinable YouTube ID are rejected; titles and
  subtitle content are never treated as identity substitutes.
- `subtitle_tracks` identifies a track by YouTube video ID, source, source track
  key, and language tag. Manual, automatic, or translated caption evidence and
  YouTube's display label belong to the revision's `provenance_json.caption`.
  A yt-dlp `-orig` suffix is not an authorship or original-language flag.
- `subtitle_payloads` stores each exact source payload once by SHA-256 as a
  verified zlib-compressed BLOB, along with logical cue and segment counts.
- `subtitle_revisions` records when a track was observed with a payload.
- `current_media_payloads` materializes one preferred current track for each
  video and payload so search never scans or window-ranks the track catalog.
- `subtitle_search_segments` is a rebuildable timed search projection.
- `subtitle_search_fts` is the FTS5 index over the search projection.
- `catalog_stats` maintains exact status counters without scanning growing
  tables on every plugin or Admin status request.

Source payloads are canonical. Exact cues are parsed on demand and may later be
held in a bounded in-memory cache; they are not persisted as relational rows.
Segments, current-payload mappings, catalog statistics, and FTS data are
derived and can be rebuilt. Source filenames are provenance only; absolute
paths are never required for portability.

Directory imports are preflighted in full before database writes begin. The
preflight retains compact metadata plans rather than source text or parsed
cues. Exact repeated observations within an input are reported and imported
once. Real imports prepare and commit bounded batches, so payload memory and
WAL growth remain bounded and an interrupted run can resume idempotently.
Track labels remain distinct even when they refer to the same
content-addressed payload, preserving source identity without duplicating
subtitle text or search hits. Non-TTML derivatives such as readable text are
reported as ignored inputs rather than stored as additional tracks.
Files created by automatic acquisition are staging artifacts rather than a
second canonical archive. After every fetched track imports successfully, YTS
removes those new files; the portable database retains the exact compressed
payloads and source-track identities. Pre-existing captures, failed imports,
and download-only runs remain untouched.

Search uses the materialized current-payload projection and caps exact total
counting at 10,000 hits. Responses state whether `total` is exact. Result pages
remain bounded to 500 hits, preventing an API request from materializing an
unbounded response.

YTS owns schema upgrades. `yt-subtitles init` upgrades published schema 2 to
schema 3 transactionally without modifying payloads, revisions, or FTS.
Sidecar integration contract 2 omits the obsolete service, language name,
track kind, and original flag from track, cue, and search responses. Use the
track list's `display_label` for presentation and `language_tag` for language.
The YT Library host plugin protocol is unchanged.

The database keeps media IDs as opaque text, while the current YouTube importer
requires the recognized 11-character ID in each source filename. Identifier-less
media is deliberately outside the supported contract.

## Plugin API version 2

The first host contract supports:

- plugin identity and API compatibility validation;
- explicit enabled-plugin configuration;
- lifecycle start and shutdown;
- status and capability reporting;
- namespaced JSON GET routes;
- failure containment around discovery, startup, and requests.
- declared worker processes with Basic or Advanced Admin actions;
- read-only task planning over canonical YT Library video projections;
- common persistent queue dispatch, lifecycle hooks, service capacity, and
  host-owned operational runs and logs.

YT Subtitles initially exposes:

- `GET /api/plugins/subtitles/status`
- `GET /api/plugins/subtitles/videos?id={video_id}` for bounded batch availability
- `GET /api/plugins/subtitles/videos/{video_id}/tracks`
- `GET /api/plugins/subtitles/videos/{video_id}/tracks/{track_id}/cues`
- `GET /api/plugins/subtitles/clip-matches?q=...&clip={id|source|start|end}`
- `GET /api/plugins/subtitles/search?q=...`

The Python plugin contract also exposes read-only video projections containing
the required YouTube ID and the sidecar title snapshot. YT Library may use a
projection only when the ID has no canonical row in its own database; it never
writes projected metadata into YT Library.

The first frontend extension is capability-gated and keeps subtitle text
outside YT Library's database and templates. YT Subtitles owns the browser
JavaScript and CSS served through the host's generic namespaced asset route.
Those assets register a Subtitles field under Search in, independent
subtitle-presence facets for videos and clips, subtitle result-card decoration,
availability badges, and a lazy-loaded transcript panel on video detail pages.
Clip membership is derived from its source video, but exact cues are reparsed
and restricted to the clip's half-open `[start_ms, end_ms)` interval before a
search match or snippet is returned. The source transcript remains stored once;
clips add no sidecar rows or payload copies. Search sends only matching host IDs
and read-only projections into YT Library's generic query model. Disabling or
removing the plugin prevents its assets from loading and leaves normal YT
Library queries and presentation unchanged.
The acquisition primitive uses yt-dlp for bounded, synchronous, direct-video
TTML retrieval and sends successful staging files through the existing
idempotent importer. In the same extraction it selects distinct direct English
TTML streams using the timed-text source and translation target, not the
yt-dlp key alone. With no direct option it selects one translation into
English only from a source matching the explicitly identified original audio
(not the default playback dub). A generic language tag can match a more specific
variant; explicitly conflicting variants cannot. Within eligible sources,
prefer non-ASR captions. Missing or conflicting original-language evidence,
or no matching translatable source, yields no track rather than another language.
Manual-only never requests machine translations. The import saves the caption name and type, not
signed URLs, in the revision provenance. The transcript picker defaults to
plain English and collapses identical payloads after ranking the labels.
A download error is not evidence of an absent track. Explicit CLI
language patterns bypass this default. Once all returned tracks are stored, YTS
removes the new staging files. The `fetch` plugin worker plans that primitive as one task per
video in YT Library's persistent queue. YT Library owns queue state, lifecycle
rows, recent outcomes, and logs; YT Subtitles owns the catalog and any explicit
download-only captures, so no acquisition tables are added to the subtitle
schema. The process subscribes to both `video_scan` and `clip_scan`. A clip hook
resolves its source through the host planning context and queues the same
source-video task identity, so multiple clips share acquisition and queue
deduplication.
