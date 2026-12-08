"""Evidence for transcript labels, separate from yt-dlp keys and storage identity."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .languages import DEFAULT_LANGUAGE, language_match, language_name


def caption_parameters(fmt: dict[str, Any]) -> tuple[str, str, str]:
    query = parse_qs(urlsplit(fmt.get("url") or "").query)
    return query.get("lang", [""])[-1], query.get("tlang", [""])[-1], query.get("kind", [""])[-1]


# Names verified against YouTube player metadata for older file-only captures.
# New downloads use the extractor's actual name, not this lookup.
_OBSERVED_NAMES = {
    "uYU-mmqFLq8": "CC1", "JkeT_87f4cc": "DTVCC1", "nP7-2PuUl7o": "en",
    "RTbB2cpHawQ": "transcription_en", "ehkg1hFWq8A": "Default", "j3PyPqV-e1s": "CC (English)",
}


def _language_name(info: dict[str, Any], code: str) -> str:
    for group in ("subtitles", "automatic_captions"):
        for fmt in (info.get(group) or {}).get(code, ()):
            name = (fmt.get("name") or "").partition(" from ")[0].partition(" - ")[0]
            if name:
                return name.removesuffix(" (auto-generated)").removesuffix(" (Original)")
    return language_name(code)


def downloaded_caption_identity(info: dict[str, Any], path: Path) -> dict[str, str] | None:
    for key, selected in (info.get("requested_subtitles") or {}).items():
        if not selected or not selected.get("filepath") or Path(selected["filepath"]).resolve() != path:
            continue
        url = selected.get("url")
        if not url:
            return None
        source, target, kind = caption_parameters(selected)
        label = str(selected.get("name") or "")
        if target:
            dest = label.partition(" from ")[0] or _language_name(info, target)
            origin = _language_name(info, source) if source else "unknown language"
            return {"kind": "translated", "label": f"{dest} (translated from {origin})",
                    "source_language": source, "language_tag": target}
        manual = info.get("subtitles") or {}
        for formats in manual.values():
            for fmt in formats:
                if fmt.get("url") == url:
                    return {"kind": "manual", "label": str(fmt.get("name") or ""), "language_tag": source}
        if kind == "asr" or key == f"{source}-orig":
            # yt-dlp's "(Original)" isn't the name shown by the YouTube player.
            name = label.removesuffix(" (Original)").removesuffix(" (auto-generated)")
            return {"kind": "automatic", "label": f"{name or _language_name(info, source)} (auto-generated)",
                    "language_tag": source}
        if key == "en-en":
            return {"kind": "manual", "label": "English", "language_tag": source}
    return None


def transcript_presentation(
    track: dict[str, Any], identity: dict[str, str], preferred: str = DEFAULT_LANGUAGE,
) -> tuple[tuple[int, int, int], str]:
    tag = identity.get("language_tag") or track["language_tag"]
    name = language_name(tag) or "Unknown language"
    kind = identity.get("kind") or "unknown"
    label = identity.get("label") or name
    key = track["source_track_key"]
    if kind == "unknown" and tag == "en":
        if key == "en-en":
            kind, label = "manual", "English"
        elif key == "en-orig":
            kind, label = "automatic", "English (auto-generated)"
        elif key.startswith("en-") and (suffix := key.removeprefix("en-").removeprefix("en-")) in _OBSERVED_NAMES:
            kind, label = "manual", f"English - {_OBSERVED_NAMES[suffix]}"
        elif key == "en":
            # An old .en.ttml filename alone doesn't distinguish native from translated.
            label = "English (type unknown)"
    match = language_match(tag, preferred)
    english = language_match(tag, DEFAULT_LANGUAGE)
    if kind == "manual":
        kind_rank = 0 if label == name else 1
    else:
        kind_rank = {"automatic": 2, "translated": 3}.get(kind, 3)
    return (0 if match is not None else 1 if english is not None else 2,
            match if match is not None else 0, kind_rank), label
