"""Select native English captions before yt-dlp makes any caption requests."""

from typing import Any

from yt_dlp import YoutubeDL

TrackMap = dict[str, list[dict[str, Any]]]


def _ttml_track(source: TrackMap | None, language: str) -> TrackMap:
    formats = (source or {}).get(language, ())
    matches = [track for track in formats if track.get("ext") == "ttml"]
    return {language: matches} if matches else {}


class EnglishSubtitleDL(YoutubeDL):
    def process_subtitles(
        self, video_id: str, normal_subtitles: TrackMap | None, automatic_captions: TrackMap | None,
    ) -> dict[str, dict[str, Any]] | None:
        manual = {}
        if self.params.get("writesubtitles"):
            for key in sorted(normal_subtitles or {}, key=lambda key: (key != "en", key)):
                if key == "en" or key.startswith("en-"):
                    manual = _ttml_track(normal_subtitles, key)
                    if manual:
                        # When YouTube offers this exact English track under both keys,
                        # reuse the catalog's unambiguous identity, not a second copy.
                        alias = f"en-{key}"
                        aliases = _ttml_track(automatic_captions, alias).get(alias, ())
                        if any(f.get("url") == manual[key][-1]["url"] for f in aliases):
                            manual = {alias: manual[key]}
                        break
        automatic = {}
        if self.params.get("writeautomaticsub"):
            automatic = _ttml_track(automatic_captions, "en-orig")
            if not manual and not automatic:
                # Ordinary automatic "en" can be a translation, not another native track.
                automatic = _ttml_track(automatic_captions, "en")
        if manual and automatic:
            if next(iter(manual.values()))[-1]["url"] == automatic["en-orig"][-1]["url"]:
                automatic = {}
        return super().process_subtitles(video_id, manual, automatic)
