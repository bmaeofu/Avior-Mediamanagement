from __future__ import annotations

from collections.abc import Sequence


def clean_avior_name(name: str, name_excludes: Sequence[str] = ()) -> str:
    """Mirror media.File.trimName's NameExclude and filename sanitization steps."""
    cleaned = name
    for term in _matching_terms(cleaned, name_excludes):
        index = cleaned.find(term)
        if index >= 0:
            cleaned = cleaned[index + len(term) :].strip(" ")
    return _remove_illegal_chars(cleaned).strip(" ")


def clean_avior_subtitle(subtitle: str, subtitle_excludes: Sequence[str] = ()) -> str:
    """Mirror media.File.trimName's SubExclude truncation and sanitization."""
    cleaned = subtitle
    trimmed = False
    for term in _matching_terms(cleaned, subtitle_excludes):
        index = cleaned.find(term)
        if index >= 0:
            trimmed = True
            cleaned = cleaned[:index].strip(" ")
    if trimmed and cleaned.endswith("-"):
        cleaned = cleaned[:-1]
    return _remove_illegal_chars(cleaned).strip(" ")


def build_avior_output_name(
    name: str,
    subtitle: str,
    *,
    name_excludes: Sequence[str] = (),
    subtitle_excludes: Sequence[str] = (),
) -> str:
    cleaned_name = clean_avior_name(name, name_excludes)
    cleaned_subtitle = clean_avior_subtitle(subtitle, subtitle_excludes)
    if not cleaned_subtitle:
        return cleaned_name
    return f"{cleaned_name} - {cleaned_subtitle}"


def _matching_terms(value: str, terms: Sequence[str]) -> list[str]:
    found = [term for term in terms if term and term in value]
    return sorted(found, key=lambda term: len(term.encode("utf-8")), reverse=True)


def _remove_illegal_chars(value: str) -> str:
    for character in "\\<>|":
        value = value.replace(character, " ")
    for character in ':?*"':
        value = value.replace(character, "")
    return value.replace("/", "_")
