"""The keys that name a work: the TMDB id of its `.nfo`, else its Avior name.

The row that stores what a person marked lives in `media_marks.py`; this module
only answers "which work is this file", so a mark set on one copy is found again
by every other copy of the same film or episode.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

from .library import duplicate_key
from .planner import name_without_tier

# "<uniqueid type=\"tmdb\" default=\"true\">852148</uniqueid>" - the scraped id,
# the one identity that survives a remake with the same name.
_TMDB_ID = re.compile(r'<uniqueid[^>]*type="tmdb"[^>]*>(\d+)<', re.IGNORECASE)
_TMDB_TAG = re.compile(r"<tmdbid>(\d+)<", re.IGNORECASE)


def nfo_tmdb_id(recording: Path) -> str | None:
    """The TMDB id stored in the scraped `.nfo` beside a recording, if any."""
    nfo = recording.with_suffix(".nfo")
    try:
        text = nfo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _TMDB_ID.search(text) or _TMDB_TAG.search(text)
    return match.group(1) if match else None


def mark_candidates(recording: Path, strip_patterns: Sequence[str] = ()) -> list[str]:
    """Every key a recording answers to, best first.

    The scraped TMDB id comes first: it survives a remake that shares the name.
    Without one, Avior's comparison key of the name - quality suffix dropped, strip
    patterns removed - is the identity, and the alias table joins the two.
    """
    keys: list[str] = []
    tmdb = nfo_tmdb_id(recording)
    if tmdb:
        keys.append(f"tmdb:{tmdb}")
    name = duplicate_key(name_without_tier(recording.stem), strip_patterns)
    if name:
        keys.append(f"name:{name}")
    return keys
