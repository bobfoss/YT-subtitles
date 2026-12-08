"""Runtime configuration owned by YT Subtitles."""

from __future__ import annotations

import json
import os
from tempfile import NamedTemporaryFile
from pathlib import Path
from typing import Any

from .languages import DEFAULT_LANGUAGE, normalize_language


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "yt_subtitles.config.json"
DEFAULT_CONFIG: dict[str, Any] = {
    "preferred_language": DEFAULT_LANGUAGE,
    "database": "yt_subtitles.sqlite3",
    "download_directory": "transcripts",
    "youtube_cookies": "",
    "proxy": "",
    "worker_max_in_flight": 4,
    "acquisition_stale_days": 30,
    "hook_library_update": False,
}


def load_config(config_path: Path | str | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    config = dict(DEFAULT_CONFIG)
    if path.exists():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Config file must contain a JSON object: {path}")
        config.update(
            {
                key: value
                for key, value in loaded.items()
                if key in DEFAULT_CONFIG and value is not None
            }
        )
    config["preferred_language"] = normalize_language(config["preferred_language"])
    config["_config_path"] = str(path.resolve())
    return config


def ensure_config_file(config: dict[str, Any]) -> Path:
    path = Path(str(config.get("_config_path") or DEFAULT_CONFIG_PATH))
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {key: config.get(key, value) for key, value in DEFAULT_CONFIG.items()}
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def config_path(config: dict[str, Any], key: str) -> Path:
    value = Path(str(config[key]))
    if value.is_absolute():
        return value
    config_file = Path(str(config.get("_config_path") or DEFAULT_CONFIG_PATH)).resolve()
    return config_file.parent / value


def optional_config_path(config: dict[str, Any], key: str) -> Path | None:
    value = str(config.get(key) or "").strip()
    return config_path(config, key) if value else None


def save_preferred_language(config: dict[str, Any], value: object) -> str:
    tag = normalize_language(value)
    path = Path(config["_config_path"])
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(raw, dict):
        raise ValueError("Config file must contain a JSON object")
    raw["preferred_language"] = tag
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".yts-config-",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(raw, temporary, indent=2, ensure_ascii=False)
            temporary.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return tag
