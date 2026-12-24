# YT Subtitles

Licensed under the GNU General Public License, version 3 or (at your option)
any later version (`GPL-3.0-or-later`). See [LICENSE](LICENSE). Distributed
without any warranty; see the license for details. Third-party dependencies
retain their own licenses.

YT Subtitles is a standalone subtitle catalog and the first optional plugin for
YT Library. It owns a separate SQLite database containing compressed canonical
subtitle payloads, content-addressed revisions, timed search segments, and an
FTS5 index. Exact cues are parsed from the canonical payload only when needed,
so the database does not carry hundreds of cue rows per video. YT Library only
reads the plugin through a versioned plugin API and joins results by YouTube
video ID.

The base YT Library application does not depend on this package. Installing the
package makes the plugin discoverable; explicitly enabling it in YT Library
configuration activates it.

When enabled, the browser exposes Subtitles under **Search in** and as separate
video and clip facets alongside each category's native filters.
**Search in → Subtitles** starts unchecked on both home and scoped searches.
Check it to include transcript matches. Both `no subtitles` and `subtitles`
remain selected by default, so videos and clips are included regardless of
subtitle availability. Search links retain explicit selections on reload;
these choices do not change the defaults for new searches.
Subtitle results link directly to the matching YouTube timestamp. Video and
clip detail pages place transcripts in a bounded scroll viewport, fetch cue
pages only as the viewer approaches the end of the loaded window, and search
the complete selected track through the plugin API. Search terms use indexed
prefix matching, so `burn` also matches `burning`. With YTL's
`search_phrases_v1`, `festival "live stream"` requires both parts in a
single indexed segment. Quoted words match in order without prefix expansion.
Use `festival -"live stream"` in the sidebar to exclude the phrase. Clip
matches are checked against the cues within the clip bounds.
A batch entity-card
extension places subtitle availability beside native video status on every card
surface; a separate structured search-presentation extension supplies only the
matched transcript label and snippet. The plugin owns and serves its
`browser.css` and `browser.js` assets. Its FTS snippets carry exact
`<mark>` delimiters, which the generic YT Library
`host.ui.searchHighlight.snippetHtml` API safely renders and styles alongside
native title and description matches.

Clips reuse the canonical transcript of their source video. Search reparses the
exact stored cues and only returns a clip when the query occurs inside that
clip's start/end interval; source-video text before or after the clip is not a
clip match and no duplicate clip transcript is stored.

Every imported media item must have a recognized YouTube video ID. When that ID
is absent from YT Library, the plugin can supply a read-only title projection so
the host renders a virtual video without creating or hydrating a YT Library row.

## Local setup

```powershell
$python = "C:\Users\michael.keenan\personal\YT Library\.venv\Scripts\python.exe"
& $python -m pip install -e .
& $python -m yt_subtitles.cli init
& $python -m yt_subtitles.cli import-files .\samples --dry-run
& $python -m yt_subtitles.cli import-files .\samples --batch-size 250
& $python -m yt_subtitles.cli fetch LdkPZ8nZBEY
& $python -m yt_subtitles.cli verify --full-payloads
& $python -m yt_subtitles.cli search "resistance history"
```

YT Subtitles deliberately reuses the YT Library virtual environment. It does
not create or use a YTS-local `.venv`.

## Fetch subtitles with yt-dlp

`fetch` accepts only direct YouTube video IDs and direct video URLs; it never
uses search fallback and it disables playlist expansion. It downloads no video
or audio. By default it fetches all available direct English TTML streams,
including named CC tracks, regional English, and English auto-captions. A key
such as `en` alone is not evidence: the timed-text URL must identify an English
source without a translation target. Only when no eligible direct track is
offered can it request one English translation, and only from captions matching
the confirmed original audio language. Within that language it prefers creator-provided
captions over auto-captions. If the original language is unknown, ambiguous, or
lacks a translatable track, it reports `no_track` without a caption download.
It stages downloads under the ignored
`transcripts/` directory sharded by the first two video-ID characters, and
immediately sends each file through the same idempotent importer used by
`import-files`. A normal fetch removes its newly created staging files after
every returned track imports successfully; `--no-import` retains them.

```powershell
& $python -m yt_subtitles.cli fetch LdkPZ8nZBEY
& $python -m yt_subtitles.cli fetch --video-id=-R3PbSzyD9I
& $python -m yt_subtitles.cli fetch https://www.youtube.com/watch?v=LdkPZ8nZBEY --language all
& $python -m yt_subtitles.cli fetch LdkPZ8nZBEY --manual-only
& $python -m yt_subtitles.cli fetch LdkPZ8nZBEY --automatic-only --no-import
& $python -m yt_subtitles.cli fetch LdkPZ8nZBEY --cookies "..\YT Library\YT cookies.txt" --proxy socks5h://127.0.0.1:1080
```

Explicit `--language` patterns override the English selection policy; repeat the option
to request multiple languages. `--output`,
`--cookies`, and `--proxy` override `download_directory`, `youtube_cookies`,
and `proxy` in `yt_subtitles.config.json`. The configured cookie export is
copied to a temporary working file because yt-dlp treats its cookie file as
read/write state. Batch calls are bounded to 500 unique video IDs and return a
per-video status: `found`, `no_track`, `unavailable`,
`authentication_failure`, `transient_failure`, or `permanent_failure`.
The package installs yt-dlp's `curl-cffi` extra so caption requests can use an
available browser-impersonation transport when YouTube asks for one.

The video and clip transcript picker prefers plain **English** over **English
(auto-generated)**, and shows byte-identical captures only once. Older captures
use unambiguous source keys where available; a bare historical `en` does not
establish whether a track was manual, automatic, or translated. The downloader chooses
from the video's advertised tracks before downloading, so a failed direct
download never triggers a translation request. Named direct streams use
YouTube's labels; a fallback is labeled, for example, **English (translated from Japanese)**.
Fetched TTML files are staging artifacts: after every track imports successfully, YTS removes all
files created by that fetch. The database retains track identities but stores
byte-identical text once in its content-addressed payload table. Pre-existing
capture files, failed imports, and explicit download-only runs are never
deleted.

When YT Subtitles is enabled under YT Library plugin API version 2, Advanced
Admin includes a **Fetch subtitles** process. It plans one persistent common-
queue task for each library video that has no stored subtitle track, runs those
tasks through the same yt-dlp acquisition primitive, shares YT Library's global
YouTube in-flight limit, and writes operational runs and logs to YT Library.
The worker reports an HTTP 429 warning or error from yt-dlp as soon as it
arrives so the host can pause the queue and retain the subtitle task for retry.
The subtitle files and catalog remain wholly owned by YT Subtitles. Automatic
planning retries `no_track` after one day within seven days of upload for
ordinary videos. For livestreams, YT Library supplies the same 72-hour window
from broadcast end to Subtitles and Live Chat. Upgrade YTL to a version with
`broadcast_retry_window_v1` before upgrading this plugin. During this window,
Subtitles retries after six hours from the last missing-track check or the
broadcast end, whichever is later. A livestream without a known end does
not use its upload date as a substitute. Beyond the recent window, and for
unavailable or permanent-failure outcomes, automatic planning uses
`acquisition_stale_days`. Explicit manual planning
bypasses these negative-result cooldowns. Set `worker_max_in_flight` to bound
this plugin's own concurrency. `hook_library_update` is false by default;
enabling it adds the same planning step to YT Library's Update process.
Each manual or scheduled **Update** checks for due `no_track` retries on
recently ended streams, even when `hook_library_update` is off. This targeted
check keeps the automatic cooldown and skips ordinary uploads.
Advanced Admin also reports subtitled-video coverage, the number of distinct known YT Library
channels among those videos, stored track count, full-text search segment count,
and the subtitle database's current on-disk size through YTL's generic
plugin-metrics contract.

The fetch process always subscribes to YT Library's targeted `video_scan` and
`clip_scan` lifecycle hooks. Entering an individual video ID or URL in Admin's
shared **Add to queue** control queues both the normal YT Library metadata scan
and an eligible subtitle retrieval. This is the sole individual-video Admin
control; the Plugins panel's **Fetch subtitles** button remains the bulk action.
After clip metadata resolves its source, the clip hook plans that source video
through the same task identity. Playlist and channel targets do not emit these
hooks. A source that already has stored tracks, or has a recent terminal/no-track
outcome, is still skipped by the normal fetch planner.

With no parameters, the process plans every eligible library video. Target one
or more 11-character YouTube video IDs by repeating `video_id` or by supplying
comma-separated `video_ids` values:

```text
POST /api/admin/plugins/subtitles/processes/fetch/enqueue?video_id=abcdefghijk
POST /api/admin/plugins/subtitles/processes/fetch/enqueue?video_ids=abcdefghijk,mnopqrstuvw
```

Targeted IDs are deduplicated and may be absent from YT Library; stored tracks
and recent terminal/no-track outcomes retain the same skip behavior as a bulk
plan. Invalid IDs return HTTP 400. At most 500 unique IDs may be targeted in
one request.

`import-files --dry-run` parses every supported file and reports ignored file
types, errors, duplicate observations, content deduplication, and expected
database changes without creating configuration or database files. A real
directory import performs the same preflight, retains only compact file plans,
and commits bounded batches. If any supported file is invalid, nothing is
imported. An unexpected interruption can leave completed batches in place;
re-running safely resumes because unchanged observations write no rows.
Repeated observations in the input and content already present in the database
are skipped.

`verify` checks SQLite integrity, foreign keys, constant-time catalog counters,
the current video-to-payload search projection, and FTS row counts. Add
`--full-payloads` to decompress and checksum every canonical source payload.

**Advanced Admin → Plugins → YT Subtitles → Preferred subtitle language**
sets one language (English by default) for future fetches and default video and
clip transcripts. Standalone `fetch` and `tracks` use the same setting;
explicit `fetch --language` still accepts yt-dlp patterns as an override.
Direct captions take precedence. If none qualify, a single translation may be
fetched from confirmed original-language captions. Saving does not queue work
or remove stored tracks; search and Subtitled still include every language.
The Fetch subtitles button explicitly fills gaps for the selected language,
and queued tasks keep their original language.

After updating YTS, run `yt-subtitles init` against the existing configuration
to upgrade the catalog in place. Schema 3 migrates published schema 2 without
re-importing captions or rebuilding full-text search. YT Library does not run
sidecar migrations.

`yt_subtitles.config.json`, `yt_subtitles.sqlite3`, and the entire `samples/`
and `transcripts/` directories are local-only. The latter two contain manual
samples or transient/download-only captures, not required database payloads.
Copy `yt_subtitles.config.example.json` when custom database, capture, cookie,
or proxy settings are needed.

See [docs/design.md](docs/design.md) for the data and plugin boundaries and
[docs/scaling.md](docs/scaling.md) for the measured scale envelope and the
end-to-end acquisition, search, integration, and operations design.
