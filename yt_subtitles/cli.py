"""Command-line interface for the subtitle sidecar."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import config_path, ensure_config_file, load_config
from .database import database_status, initialize_database, validate_database
from .importers import (
    SubtitleImportPreflightError,
    import_subtitle_files,
    preflight_subtitle_files,
)
from .queries import list_video_tracks, search_subtitles


def _print_json(value: Any) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(value, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage the standalone YT Subtitles catalog")
    parser.add_argument("--config", default=None, help="Path to yt_subtitles.config.json")
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("init", help="Create the configured alpha subtitle database")
    subparsers.add_parser("status", help="Show configured database status")
    verify_parser = subparsers.add_parser("verify", help="Verify database projections and integrity")
    verify_parser.add_argument(
        "--full-payloads",
        action="store_true",
        help="Decompress and checksum every canonical payload",
    )
    import_parser = subparsers.add_parser("import-files", help="Import TTML files")
    import_parser.add_argument("path", type=Path)
    import_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and report planned changes without writing files or the database",
    )
    import_parser.add_argument(
        "--batch-size",
        type=int,
        default=250,
        help="Commit this many unique observations per resumable transaction",
    )
    search_parser = subparsers.add_parser("search", help="Search indexed subtitle text")
    search_parser.add_argument("query")
    search_parser.add_argument("--limit", type=int, default=50)
    search_parser.add_argument("--offset", type=int, default=0)
    tracks_parser = subparsers.add_parser("tracks", help="List current tracks for a video ID")
    tracks_parser.add_argument("video_id")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    config = load_config(args.config)
    database = config_path(config, "database")
    command = args.command or "status"
    if command == "init":
        ensure_config_file(config)
        _print_json({"database": str(initialize_database(database)), "status": database_status(database)})
        return
    if command == "status":
        _print_json(database_status(database))
        return
    if command == "verify":
        result = validate_database(database, verify_payloads=args.full_payloads)
        _print_json(result)
        if not result["ok"]:
            raise SystemExit(2)
        return
    if command == "import-files":
        if args.dry_run:
            preflight = preflight_subtitle_files(database, args.path)
            _print_json(
                {
                    "database": str(database),
                    "dryRun": True,
                    "preflight": preflight,
                    "status": database_status(database),
                }
            )
            if preflight["errorCount"]:
                raise SystemExit(2)
            return
        ensure_config_file(config)
        try:
            result = import_subtitle_files(database, args.path, batch_size=args.batch_size)
        except SubtitleImportPreflightError as exc:
            _print_json(
                {
                    "database": str(database),
                    "imported": [],
                    "preflight": exc.report,
                    "status": database_status(database),
                }
            )
            raise SystemExit(2) from None
        _print_json({"database": str(database), **result, "status": database_status(database)})
        return
    if command == "search":
        _print_json(search_subtitles(database, args.query, limit=args.limit, offset=args.offset))
        return
    if command == "tracks":
        _print_json(list_video_tracks(database, args.video_id))
        return
    raise SystemExit(f"Unknown command: {command}")


if __name__ == "__main__":
    main()
