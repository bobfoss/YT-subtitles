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
.\.venv\Scripts\python.exe -m yt_subtitles.cli import-files .\samples
.\.venv\Scripts\python.exe -m yt_subtitles.cli search "resistance history"
```

`yt_subtitles.config.json`, `yt_subtitles.sqlite3`, and the entire `samples/`
directory are local-only. Copy `yt_subtitles.config.example.json` when a custom
database location is needed.

See [docs/design.md](docs/design.md) for the data and plugin boundaries.
