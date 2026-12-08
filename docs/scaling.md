# YT Subtitles Scaling Design

## Target envelope

The design target is a single-user local catalog with tens to hundreds of
thousands of videos and one or more subtitle tracks per video. SQLite remains a
good fit because there is one controlled writer, local readers, bounded API
responses, and no need for cross-machine write coordination.

The Tad corpus provides the current empirical baseline:

| Measurement | Initial design | Scaled design |
|---|---:|---:|
| Videos | 342 | 342 |
| Logical cues | 95,899 rows | 95,899 on demand |
| Search segments | 9,101 | 9,101 |
| Canonical source bytes | 9,278,509 | 9,278,509 |
| Stored payload bytes | 9,278,509 | 2,496,747 |
| SQLite size | 44.65 MiB | 10.45 MiB |

The scaled import used 13.72 MiB peak Python allocation while processing 694
TTML files, verified all 342 payload checksums in under one second, and changed
zero rows on an unchanged re-import. Search over this corpus returned the first
50 ranked hits in under 0.05 seconds for both a common term and a domain term.

Linear storage projections from this corpus are approximately 2.0 GiB for the
current 68,014-video YT Library, 3.0 GiB for 100,000 videos, and 15 GiB for
500,000 videos. These are planning estimates, not promises: subtitle coverage,
duration, languages, and revision frequency will change the result.

## Canonical storage and revisions

Canonical subtitle bytes live in SQLite as zlib-compressed BLOBs addressed by
the SHA-256 of the original bytes. Captions compress to 26.9 percent of source
size in the Tad corpus. This keeps the sidecar portable as one database while
avoiding an unruly external file tree.

Exact cues are not stored as rows. Opening or exporting a track decompresses
and parses one payload, validates its length and checksum, and may cache the
parsed result in a bounded process-local LRU. The canonical payload is enough
to regenerate cues, search segments, and exports.

Track identities and content revisions remain separate. Multiple source labels
may point at one payload, and unchanged observations create neither new
revisions nor timestamp churn. Revision history grows only when content changes.

## Import and rebuild pipeline

File imports use two bounded phases:

1. Preflight every supported file, retaining only path, identity, hashes,
   counts, and byte sizes. Duplicate content analysis is reused.
2. Re-read unique observations in configurable chunks, reuse payload parsing
   within each chunk, and commit each chunk independently.

Preflight errors prevent all writes. Runtime interruption may leave completed
chunks, which is intentional: the catalog is idempotent, so re-running plans
only the remaining changes. JSON output contains aggregate counters and capped
examples rather than one result object per file.

During local alpha development, schema changes rebuild a new ignored database
from captures and verify it before atomic replacement. Migration support starts
only when publication makes upgrade compatibility a real contract.

## Search and read APIs

FTS indexes roughly one 25-second or 500-character segment rather than every
cue. The materialized `current_media_payloads` table maps an FTS hit directly to
its video and preferred current track, avoiding a full track scan and window
function on each query.

Search limits are defensive:

- at most 500 hits per response;
- exact totals counted only through 10,000, with `totalIsExact` describing the
  result;
- no raw payload or full cue list included in search results.

Offset pagination is sufficient for the first UI. If normal use requires deep
pagination beyond the exact-count cap, the API should move to an opaque cursor
over a stable search ordering rather than raising the offset ceiling.

The first UI uses the portable title snapshot returned by YT Subtitles and does
not pass plugin rows through YT Library's core query layer. If canonical YT
Library metadata is added to plugin result cards later, returned video IDs must
be hydrated through a generic batch host API rather than one core-database
query or one plugin request per hit. Video detail requests may ask for tracks
individually because they are user-driven and bounded.

## Acquisition design

The implemented backend primitive accepts at most 500 unique direct YouTube
video IDs or video URLs per synchronous call. It uses yt-dlp to retrieve TTML
without video or audio, keeps network work outside database transactions,
protects configured cookie exports with disposable working copies, classifies
per-video outcomes, and sends successful files through the same idempotent
ingestion boundary as directory imports. It downloads one TTML per distinct
direct English stream, suppressing aliases, or one English translation from the
confirmed original audio language if no direct option exists. Otherwise it makes
no caption request. It needs no second metadata fetch and
supports explicit yt-dlp language patterns, manual-only, automatic-only,
download-only, cookies, and proxy overrides. Normal imported captures are
temporary staging files and are deleted once every fetched track is stored in
the database. Explicit download-only and pre-existing captures are distributed
across two-character video-ID prefix directories so they do not accumulate in
one unbounded directory.

YT Library plugin API version 2 supplies the bulk scheduling layer around this
primitive:

- host-owned per-video worker outcomes distinguishing found, no-track,
  unavailable, authentication failure, transient failure, and permanent
  failure;
- resumable queueing by opaque service and media ID with bounded network
  concurrency;
- no repeated fetching of terminal or recently checked states unless policy
  says they are stale;
- chunked single-writer database commits while network retrieval happens
  outside write transactions.

Authentication and transient failures remain eligible when the process is
planned again. Automated retry backoff and continuous authentication probing
inside long yt-dlp tasks remain future hardening; failures are classified and
visible in the common Admin log rather than retried in a tight loop.

Acquisition logs and status counters must summarize batches. They must not keep
an unbounded in-memory result list or emit full subtitle text.

## Concurrency and service integration

SQLite runs in WAL mode. The importer is the only writer; the YT Library plugin
opens short-lived read-only, query-only connections. Chunk commits bound writer
locks and WAL size, while plugin failures remain contained by YT Library's
optional plugin host.

Plugin status reads `catalog_stats` in constant time. Expensive integrity,
projection, FTS-count, and payload-checksum validation is explicit through the
`verify` command rather than performed during status polling.

The plugin contract stays read-only and joins to YT Library only through opaque
video IDs. YT Library never opens, initializes, upgrades, repairs, or writes the
subtitle database.

## Backup, verification, and recovery

Backups must use SQLite's online backup API or another SQLite-consistent method,
not a blind copy of a live WAL database. A replacement database is accepted
only after:

- `PRAGMA integrity_check` succeeds;
- foreign keys have no violations;
- maintained counters equal actual rows and byte totals;
- current media-to-payload mappings have no missing or stale rows;
- FTS and search-segment row counts agree;
- canonical payload decompression and checksums succeed when full verification
  is requested;
- representative track and search queries succeed.

Search segments, FTS, mappings, and counters are rebuildable projections.
Canonical payloads, track identity, and revisions require backup unless the
original captures remain available.

Reconsider a single database only when measured operation—not row-count fear—
shows a problem, such as backups becoming operationally unwieldy, sustained
write contention, or database size moving well beyond the projected 15 GiB at
500,000 videos. The next step would be separating the immutable payload archive
from the replaceable catalog/search database, not arbitrary video-ID sharding.
