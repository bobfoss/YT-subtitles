"""Command-line interface for the subtitle sidecar."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .acquisition import retrieve_subtitles
from .config import (
    config_path,
    ensure_config_file,
    load_config,
    optional_config_path,
)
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
    subparsers.add_parser("init", help="Create or upgrade the configured subtitle database")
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
    fetch_parser = subparsers.add_parser(
        "fetch",
        help="Retrieve TTML subtitles from direct YouTube video IDs or URLs",
    )
    fetch_parser.add_argument(
        "targets",
        nargs="*",
        help="Direct YouTube video IDs or video URLs",
    )
    fetch_parser.add_argument(
        "--video-id",
        action="append",
        default=[],
        help="YouTube video ID; use --video-id=-ID for dash-leading IDs",
    )
    fetch_parser.add_argument(
        "--language",
        action="append",
        default=None,
        help=(
            "yt-dlp subtitle language pattern; repeat for multiple patterns "
            "(default: use the configured preferred language and translate only from the confirmed original language)"
        ),
    )
    source_group = fetch_parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--manual-only",
        action="store_true",
        help="Retrieve creator-provided subtitles only",
    )
    source_group.add_argument(
        "--automatic-only",
        action="store_true",
        help="Retrieve automatically generated subtitles only",
    )
    fetch_parser.add_argument(
        "--cookies",
        type=Path,
        default=None,
        help="Netscape YouTube cookie file; yt-dlp receives a disposable copy",
    )
    fetch_parser.add_argument(
        "--proxy",
        default=None,
        help="Proxy URL override, such as socks5h://127.0.0.1:1080",
    )
    fetch_parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Subtitle capture directory override",
    )
    fetch_parser.add_argument(
        "--no-import",
        action="store_true",
        help="Download TTML files without importing them into the subtitle database",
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
    if command == "fetch":
        targets = [*args.targets, *args.video_id]
        if not targets:
            raise SystemExit("fetch requires at least one video ID or direct video URL")
        ensure_config_file(config)
        output_directory = (
            args.output.resolve()
            if args.output is not None
            else config_path(config, "download_directory")
        )
        cookie_file = (
            args.cookies.resolve()
            if args.cookies is not None
            else optional_config_path(config, "youtube_cookies")
        )
        result = retrieve_subtitles(
            database,
            targets,
            output_directory=output_directory,
            cookie_file=cookie_file,
            proxy_url=(
                str(args.proxy)
                if args.proxy is not None
                else str(config.get("proxy") or "")
            ),
            languages=args.language,
            preferred_language=config["preferred_language"],
            include_manual=not args.automatic_only,
            include_automatic=not args.manual_only,
            import_downloads=not args.no_import,
        )
        _print_json({"database": str(database), **result})
        if result["errorCount"]:
            raise SystemExit(2)
        return
    if command == "search":
        _print_json(search_subtitles(database, args.query, limit=args.limit, offset=args.offset))
        return
    if command == "tracks":
        _print_json(list_video_tracks(database, args.video_id, preferred_language=config["preferred_language"]))
        return
    raise SystemExit(f"Unknown command: {command}")


if __name__ == "__main__":
    main()
