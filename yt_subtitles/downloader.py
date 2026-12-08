"""Select TTML from YouTube's advertised caption URLs before any download."""

from __future__ import annotations

from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.utils import update_url_query

from .languages import DEFAULT_LANGUAGE, language_match
from .track_labels import caption_parameters

TrackMap = dict[str, list[dict[str, Any]]]


def _original_audio(info: dict[str, Any]) -> str:
    # A default playback language may be a dub. Only trust an original audio marker.
    formats = info.get("formats") or []
    langs = {
        f["language"].casefold() for f in formats
        if f.get("language") and f.get("acodec") != "none"
        and (f.get("language_preference") == 10 or "(original)" in (f.get("format_note") or "").lower())
    }
    return langs.pop() if len(langs) == 1 else ""


def _matches_original(source: str, original: str) -> bool:
    return language_match(source, original) is not None


def _shortlist(info: dict[str, Any], *, preferred: str, manual: bool, automatic: bool) -> tuple[TrackMap, TrackMap]:
    native: TrackMap = {}
    auto: TrackMap = {}
    normal = info.get("subtitles") or {}
    captions = info.get("automatic_captions") or {}
    seen: set[str] = set()
    for key in sorted(normal if manual else (), key=lambda k: (k.casefold() != preferred, k)):
        for fmt in reversed(normal[key]):
            if fmt.get("ext") != "ttml":
                continue
            source, target, _ = caption_parameters(fmt)
            if target or language_match(source, preferred) is None:
                continue
            url = fmt["url"]
            if url not in seen:
                alias = f"{source.casefold()}-{key}"
                same = any(f.get("url") == url for f in captions.get(alias, ()))
                native[alias if same and alias not in normal else key] = [fmt]
                seen.add(url)
            break  # other clients/formats for this same YouTube stream
    if not automatic:
        return native, auto

    original = _original_audio(info)
    fallback: tuple[tuple, str, str, dict[str, Any]] | None = None
    manual_keys_by_source: dict[str, list[str]] = {}
    for key in sorted(normal, key=len, reverse=True):
        for source in {caption_parameters(fmt)[0].casefold() for fmt in normal[key]}:
            manual_keys_by_source.setdefault(source, []).append(key)
    asr_streams: set[tuple[str, str]] = set()
    # Aggregate names like "en" can contain several source tracks and clients.
    # Keep the last eligible TTML (yt-dlp's format precedence), not the last URL blindly.
    for key in sorted(captions, key=lambda k: (not k.endswith("-orig"), k)):
        for fmt in reversed(captions[key]):
            if fmt.get("ext") != "ttml":
                continue
            source, target, kind = caption_parameters(fmt)
            if not source:
                continue
            if not target:
                if language_match(source, preferred) is None or kind != "asr":
                    continue  # manual tracks are selected from the authoritative manual map
                # -orig and ordinary en may reference the same stream through
                # different clients. A different timed-text name is a distinct stream.
                name = parse_qs(urlsplit(fmt["url"]).query).get("name", [""])[0]
                stream = (source, name)
                if fmt["url"] in seen or stream in asr_streams:
                    continue
                if name:
                    suffix = sha256(name.encode()).hexdigest()[:16]
                    auto_key = f"{source}-asr-{suffix}"
                else:
                    auto_key = f"{source}-orig" if f"{source}-orig" in captions else source
                auto[auto_key if auto_key not in native else f"{auto_key}-asr"] = [fmt]
                seen.add(fmt["url"])
                asr_streams.add(stream)
            elif not native and _matches_original(source, original):
                # yt-dlp appends the manual source key to the advertised
                # destination (e.g. es-419-ja).
                destination = target
                if kind != "asr" and key == target:
                    for manual_key in manual_keys_by_source.get(source.casefold(), ()):
                        if target.endswith("-" + manual_key):
                            destination = target[: -len(manual_key) - 1]
                            break
                match = language_match(destination, preferred)
                if match is None or language_match(source, destination) is not None:
                    continue
                rank = (match, kind == "asr", source.casefold() != original, source, key)
                if fallback is None or rank < fallback[0]:
                    fallback = (rank, key, destination, fmt)
    if not native and not auto and fallback:
        _, key, destination, fmt = fallback
        # yt-dlp can put its synthetic key (e.g. en-ja) in tlang for a
        # translation of manual captions. Ask for the language, not that key.
        if caption_parameters(fmt)[1] != destination:
            fmt = {**fmt, "url": update_url_query(fmt["url"], {"tlang": destination})}
        auto[key] = [fmt]
    return native, auto


class PreferredSubtitleDL(YoutubeDL):
    def process_video_result(self, info_dict: dict[str, Any], download: bool = True) -> dict[str, Any]:
        manual, automatic = _shortlist(
            info_dict, preferred=self.params.get("yts_preferred_language", DEFAULT_LANGUAGE),
            manual=bool(self.params.get("writesubtitles")),
            automatic=bool(self.params.get("writeautomaticsub")),
        )
        # Preserve the full extractor evidence for resolving YouTube's display labels at import.
        narrowed = {**info_dict, "subtitles": manual, "automatic_captions": automatic}
        result = super().process_video_result(narrowed, download=download)
        result["subtitles"] = info_dict.get("subtitles")
        result["automatic_captions"] = info_dict.get("automatic_captions")
        return result
