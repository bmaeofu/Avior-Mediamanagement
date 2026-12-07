"""The keys that name a work: the TMDB id of its `.nfo`, else its Avior name.

The row that stores what a person marked lives in `media_marks.py`; this module
only answers "which work is this file", so a mark set on one copy is found again
by every other copy of the same film or episode.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

from .library import duplicate_key, sidecar_fields, sidecar_series_fields
from movie_metadata.avior_naming import name_without_tier

# "<uniqueid type=\"tmdb\" default=\"true\">852148</uniqueid>" - the scraped id,
# the one identity that survives a remake with the same name.
_RECORDING_SUFFIX = re.compile(
    r"_(?:\d{4}-)?\d{2}-\d{2}-\d{2}-\d{2}-\d{2}(?:-.+)?$"
)


def nfo_tmdb_id(recording: Path) -> str | None:
    """The TMDB id stored in the scraped `.nfo` beside a recording, if any."""
    nfo = recording.with_suffix(".nfo")
    try:
        text = nfo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _TMDB_ID.search(text) or _TMDB_TAG.search(text)
    return match.group(1) if match else None


def _name_key(value: str, strip_patterns: Sequence[str]) -> str:
    return duplicate_key(name_without_tier(value), strip_patterns)


def mark_candidates(
    recording: Path,
    strip_patterns: Sequence[str] = (),
    *,
    sidecar_title: str | None = None,
    info_line: str | None = None,
) -> list[str]:
    """Every key this file answers to, best first.

    The scraped TMDB id wins: it survives a remake that shares the name. Next
    comes the sidecar's Title/Info - the name the recorder wrote, independent
    of what the operator later called the file. Then the Avior name of the
    current stem (recording stamp removed), and finally the stem as it is, so
    marks written by older versions are still found. The alias table joins
    all of them to one work.
    """
    keys: list[str] = []
    tmdb = nfo_tmdb_id(recording)
    if tmdb:
        keys.append(f"tmdb:{tmdb}")

    if sidecar_title is None:
        sidecar_title, _series = sidecar_series_fields(recording)
    if info_line is None:
        _year, sidecar_info, _duration = sidecar_fields(recording)
        info_line = sidecar_info
    if sidecar_title:
        source = f"{sidecar_title} {info_line or ''}".strip()
        if key := _name_key(source, strip_patterns):
            keys.append(f"name:{key}")

    stem = recording.stem
    if key := _name_key(_RECORDING_SUFFIX.sub("", stem), strip_patterns):
        keys.append(f"name:{key}")
    if key := _name_key(stem, strip_patterns):
        candidate = f"name:{key}"
        if candidate not in keys:
            keys.append(candidate)
    return list(dict.fromkeys(keys))
