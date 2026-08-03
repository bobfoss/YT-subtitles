# YT Subtitles

YT Subtitles is a standalone subtitle catalog and the first optional plugin for
YT Library. It owns a separate SQLite database containing source subtitle text,
timed cues, content-addressed revisions, and an FTS5 search index. YT Library
only reads the plugin through a versioned plugin API and joins results by
YouTube video ID.

The base YT Library application does not depend on this package. Installing the
package makes the plugin discoverable; explicitly enabling it in YT Library
configuration activates it.

## Local setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m yt_subtitles.cli init
.\.venv\Scripts\python.exe -m yt_subtitles.cli import-files .\samples --dry-run
.\.venv\Scripts\python.exe -m yt_subtitles.cli import-files .\samples
.\.venv\Scripts\python.exe -m yt_subtitles.cli search "resistance history"
```

`import-files --dry-run` parses every supported file and reports ignored file
types, errors, duplicate observations, content deduplication, and expected
database changes without creating configuration or database files. A real
directory import performs the same preflight before opening a transaction. If
any supported file is invalid, nothing is imported. Repeated observations in
the input and content already present in the database are safely skipped.

`yt_subtitles.config.json`, `yt_subtitles.sqlite3`, and the entire `samples/`
directory are local-only. Copy `yt_subtitles.config.example.json` when a custom
database location is needed.

See [docs/design.md](docs/design.md) for the data and plugin boundaries.
