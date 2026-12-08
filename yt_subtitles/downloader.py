"""yt-dlp adapter for the default one-track English acquisition policy."""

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
        for language in ("en-orig", "en"):
            manual = _ttml_track(normal_subtitles, language) if self.params.get("writesubtitles") else {}
            automatic = _ttml_track(automatic_captions, language) if self.params.get("writeautomaticsub") else {}
            if manual or automatic:
                return super().process_subtitles(video_id, manual, automatic)
        return None
