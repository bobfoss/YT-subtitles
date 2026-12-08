"""Preferred caption language tags, independent of yt-dlp track keys."""

import re

DEFAULT_LANGUAGE = "en"
LANGUAGES = {
    "ar": "Arabic", "bn": "Bengali", "yue": "Cantonese", "zh": "Chinese",
    "zh-hans": "Chinese (Simplified)", "zh-hant": "Chinese (Traditional)",
    "cs": "Czech", "da": "Danish", "nl": "Dutch", "en": "English",
    "en-au": "English (Australia)", "en-gb": "English (United Kingdom)",
    "en-us": "English (United States)", "fi": "Finnish",
    "fr": "French", "fr-ca": "French (Canada)", "de": "German", "el": "Greek",
    "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian", "id": "Indonesian",
    "it": "Italian", "ja": "Japanese", "ko": "Korean", "ms": "Malay",
    "no": "Norwegian", "fa": "Persian", "pl": "Polish", "pt": "Portuguese",
    "pt-br": "Portuguese (Brazil)", "pt-pt": "Portuguese (Portugal)",
    "ro": "Romanian", "ru": "Russian", "es": "Spanish",
    "es-419": "Spanish (Latin America)", "es-es": "Spanish (Spain)",
    "sv": "Swedish", "ta": "Tamil", "th": "Thai", "tr": "Turkish",
    "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese",
}
LANGUAGE_TAG = re.compile(r"[a-z]{2,3}(?:-[a-z]{4})?(?:-(?:[a-z]{2}|[0-9]{3}))?")


def normalize_language(value: object) -> str:
    tag = value.strip().lower() if isinstance(value, str) else ""
    if not LANGUAGE_TAG.fullmatch(tag) or tag.split("-")[0] in {"und", "mul", "zxx"}:
        raise ValueError("Choose a single subtitle language (for example, en or pt-BR)")
    return tag


def language_name(tag: str) -> str:
    return LANGUAGES.get(tag.lower(), tag)


def language_match(tag: str, preferred: str) -> int | None:
    """Rank an exact match before compatible generic/qualified tags."""
    try:
        tag = normalize_language(tag)
        preferred = normalize_language(preferred)
    except ValueError:
        return None
    if tag == preferred:
        return 0
    if tag.startswith(preferred + "-") or preferred.startswith(tag + "-"):
        return 1
    return None
