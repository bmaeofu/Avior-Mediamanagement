from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .log_metadata import RecordingMetadata


@dataclass(frozen=True)
class MovieFile:
    path: Path
    canonical_key: str
    aliases: tuple[str, ...]
    year: int | None
    log_status: str
    metadata: RecordingMetadata | None
    duration_seconds: float | None
    width: int | None
    height: int | None
    audio_codecs: tuple[str, ...]
    audio_channels: tuple[int, ...]
    probe_error: str | None = None
    info_line: str | None = None
    txt_duration_minutes: int | None = None


@dataclass(frozen=True)
class LibraryIndex:
    movies: tuple[MovieFile, ...]
    by_canonical_key: dict[str, tuple[MovieFile, ...]]
    scan_errors: tuple[str, ...]
    scanned_roots: tuple[str, ...] = ()
    # Recording count per root, so the GUI can show where a scan is stuck.
    root_counts: dict[str, int] = field(default_factory=dict)
    scanned_at: datetime | None = None
    # Every normalised name key (canonical key and aliases) mapped to the entries
    # that answer to it. Built once so a lookup does not scan the whole library.
    by_name_key: dict[str, tuple[MovieFile, ...]] = field(default_factory=dict)


def normalize_title(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


# The episode marker sits anywhere in an Avior-Go name: "Serie (74)" when the
# EPG had no subtitle, "Serie (74) - Untertitel" when it had one.
_EPISODE_RE = re.compile(r"\s*\(\s*\d{1,6}\s*(?:[/_]\s*\d{1,6}\s*)?\)\s*")
_YEAR_SUFFIX_RE = re.compile(r"\s*\((?:19|20)\d{2}\)\s*$|\s*\((?:19|20)\d{2}\)\s*-\s*")


def name_keys(stem: str) -> tuple[str, ...]:
    """Match keys for one recording file name.

    Avior-Go writes the episode marker differently per recording ("(74)",
    "(2/4)", "(31_52)"), and the EPG may omit it entirely. The keys cover the
    full name, the name without the episode marker (wherever it sits) and the
    name without a release year, so both sides of the comparison agree.
    """
    keys = [normalize_title(stem)]
    without_episode = _EPISODE_RE.sub(" ", stem).strip(" -")
    if without_episode != stem:
        keys.append(normalize_title(without_episode))
    without_year = _YEAR_SUFFIX_RE.sub(" ", stem).strip(" -")
    if without_year != stem:
        keys.append(normalize_title(without_year))
    both = _EPISODE_RE.sub(" ", _YEAR_SUFFIX_RE.sub(" ", stem)).strip(" -")
    if both not in (stem, without_episode, without_year):
        keys.append(normalize_title(both))
    return tuple(dict.fromkeys(key for key in keys if key))


def index_entry(path: Path) -> MovieFile:
    """Library entry from the file name alone.

    The library walk only reads names: no sidecar is opened and no ffprobe call
    is made. Quality facts are not needed to decide whether a recording with
    this name already exists, and reading them for 66,000 files dominated the
    scan on the shfs mount.
    """
    keys = name_keys(path.stem)
    year_match = _YEAR_SUFFIX_RE.search(path.stem)
    return MovieFile(
        path=path,
        canonical_key=keys[0],
        aliases=keys[1:],
        year=int(re.search(r"\((?:19|20)\d{2}\)", year_match.group(0)).group(0).strip("()")) if year_match else None,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
    )


def scan_library(roots: Sequence[Path]) -> LibraryIndex:
    movies_by_path: dict[str, MovieFile] = {}
    errors: list[str] = []
    scanned_roots: list[str] = []
    root_counts: dict[str, int] = {}
    for root in roots:
        if not root.is_dir():
            errors.append(f"library root is not accessible: {root}")
            continue
        root_walk_errors: list[str] = []
        def record_walk_error(exc: OSError) -> None:
            message = str(exc)
            errors.append(message)
            root_walk_errors.append(message)

        before = len(movies_by_path)
        for directory, dirnames, filenames in os.walk(root, onerror=record_walk_error):
            dirnames.sort(key=str.casefold)
            for filename in filenames:
                path = Path(directory) / filename
                if path.suffix.casefold() != ".mkv":
                    continue
                try:
                    movies_by_path[str(path)] = index_entry(path)
                except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                    errors.append(f"could not index {path}: {type(exc).__name__}: {exc}")
        if not root_walk_errors:
            scanned_roots.append(str(root))
            root_counts[str(root)] = len(movies_by_path) - before

    movies = tuple(movies_by_path.values())
    grouped: dict[str, list[MovieFile]] = {}
    for movie in movies:
        if movie.canonical_key:
            grouped.setdefault(movie.canonical_key, []).append(movie)
    by_key = {key: tuple(values) for key, values in grouped.items()}

    # One pass over the library builds every lookup table the planner needs.
    name_groups: dict[str, list[MovieFile]] = {}
    for movie in movies:
        for key in (movie.canonical_key, *movie.aliases):
            if key:
                name_groups.setdefault(normalize_title(key), []).append(movie)
    by_name = {key: tuple(values) for key, values in name_groups.items()}

    return LibraryIndex(
        movies=movies,
        by_canonical_key=by_key,
        scan_errors=tuple(errors),
        scanned_roots=tuple(scanned_roots),
        root_counts=root_counts,
        scanned_at=datetime.now().astimezone(),
        by_name_key=by_name,
    )
