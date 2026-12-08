# Repository Guidelines

Read this file at the start of every chat in this repository. This is the
standalone subtitle sidecar and first plugin for YT Library.

## Working Agreement

- Prefer Python implementations and the standard library where practical.
- Inspect `git status` before editing and preserve unrelated work.
- Keep the subtitle database, captured subtitle files, and local configuration
  out of Git. The entire `samples/` directory is private runtime input.
- The project owns its database schema. YT Library must never initialize,
  upgrade, or write this database.
- Provide and test data-preserving migrations from published schemas. Run
  `yt-subtitles init` using the shared venv and the configured sidecar path.
  Do not rebuild a published catalog from staging files.
- Keep the plugin optional. Import, configuration, database, or runtime errors
  must not prevent YT Library from starting.
- Treat YouTube video IDs and filenames as shell-hostile strings, including IDs
  beginning with `-` and filenames containing spaces.
- Store exact timestamps in UTC using ISO 8601 with `Z`.
- Commit each coherent, verified change with a substantive body. Push only when
  explicitly requested.

## Verification

YT Subtitles intentionally reuses the YT Library virtual environment and does
not maintain its own `.venv`. Run Python development and verification commands
with `C:\Users\michael.keenan\personal\YT Library\.venv\Scripts\python.exe`;
do not use bare `python` or look for a YTS-local interpreter.

Run from the repository root:

```powershell
$python = "C:\Users\michael.keenan\personal\YT Library\.venv\Scripts\python.exe"
& $python -m py_compile (Get-ChildItem yt_subtitles,tests -Recurse -Filter *.py | ForEach-Object { $_.FullName })
& $python -m unittest discover -s tests -v
& $python -m ruff check .
git diff --check
```

This project has no `ENVIRONMENT.md`.
