"""Evidence for transcript labels, separate from yt-dlp keys and storage identity."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit


def downloaded_caption_identity(info: dict[str, Any], path: Path) -> dict[str, str] | None:
    for key, selected in (info.get("requested_subtitles") or {}).items():
        if not selected or not selected.get("filepath") or Path(selected["filepath"]).resolve() != path:
            continue
        url = selected.get("url")
        if not url:
            return None
        query = parse_qs(urlsplit(url).query)
        label = str(selected.get("name") or "")
        manual = info.get("subtitles") or {}
        for manual_key in (key, key.removeprefix("en-")):
            for fmt in manual.get(manual_key, ()):
                if fmt.get("url") == url:
                    return {"kind": "manual", "label": str(fmt.get("name") or "")}
        if query.get("tlang"):
            source = query.get("lang", [""])[0]
            return {"kind": "translated", "label": f"{label or key} (translated from {source})" if source else label}
        if query.get("kind") == ["asr"] or key == "en-orig":
            # yt-dlp's "(Original)" isn't the name shown by the YouTube player.
            if query.get("lang") == ["en"] or key == "en-orig":
                return {"kind": "automatic", "label": "English (auto-generated)"}
        if key == "en-en":
            return {"kind": "manual", "label": "English"}
    return None


def transcript_presentation(
    track: dict[str, Any], identity: dict[str, str],
) -> tuple[int, str]:
    tag = track["language_tag"]
    name = track["language_name"] or ("English" if tag == "en" else tag) or "Unknown language"
    kind = identity.get("kind") or track["track_kind"]
    label = identity.get("label") or name
    if not identity and kind not in {"unknown", "manual"}:
        label = f"{name} · {kind}"
    key = track["source_track_key"]
    if kind == "unknown" and tag == "en":
        if key == "en-en":
            kind, label = "manual", "English"
        elif key == "en-orig":
            kind, label = "automatic", "English (auto-generated)"
        elif key == "en":
            # An old .en.ttml filename alone doesn't distinguish native from translated.
            label = "English (type unknown)"
    if tag == "en" or tag.startswith("en-"):
        if kind == "manual":
            return (0 if label == "English" else 1), label
        if kind == "automatic":
            return 2, label
        return 3, label
    return 4, label
