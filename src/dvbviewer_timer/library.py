from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from typing import Sequence

from movie_metadata.metadata import extract_txt_metadata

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


_YEAR_SUFFIX = re.compile(r"\(((?:19|20)\d{2})\)")


# An episode marker as Avior-Go writes it: "(74)", "(2/4)", "(31_52)".
_EPISODE_MARKER = re.compile(r"\s*\(\s*\d{1,6}\s*(?:[/_]\s*\d{1,6}\s*)?\)")


def series_episode_title_only(name: str) -> str | None:
    """The series name with the episode title but without the episode marker.

    "Morden im Norden (80) - Filmriss" -> "Morden im Norden - Filmriss"

    Recordings made when the EPG supplied an episode title but no marker carry
    this shape. A name without a marker and a following title returns None, so
    films and one-offs such as "Interstellar - Spielfilm USA 2014" are never
    reduced. The marker-only artefact "Morden im Norden (80)" is deliberately
    not offered: avior-go no longer writes that shape.
    """
    match = _EPISODE_MARKER.search(name)
    if match is None:
        return None
    before = name[: match.start()].rstrip()
    after = name[match.end() :].strip()
    if after and after[0] in "-:":
        after = after[1:].strip()
    if not before or not after:
        return None
    return f"{before} - {after}"


def name_keys(stem: str) -> tuple[str, ...]:
    """The single match key for a recording name.

    Avior-Go and the EPG both produce the same name through the same rules, so
    the comparison is a plain string equality after normalisation. Deliberately
    no variants: stripping an episode marker here would make a name match a
    recording it does not describe.
    """
    key = normalize_title(stem)
    return (key,) if key else ()


def movie_year(movie: MovieFile) -> int | None:
    """Release year of one recording, as avior-go resolves it.

    First the year suffix in the file name ("Name (2014)"), then the .txt
    metadata. The scan does not read sidecars, so the metadata is read here, for
    the entries a collision check actually asks about, and cached per path
    because the planner may ask about the same recording more than once.
    """
    suffix = _YEAR_SUFFIX.search(movie.path.stem)
    if suffix is not None:
        try:
            return int(suffix.group(1))
        except ValueError:
            pass
    sidecar = _sidecar_year(str(movie.path.parent / movie.path.stem))
    return sidecar if sidecar is not None else movie.year


@lru_cache(maxsize=8192)
def _sidecar_year(base: str) -> int | None:
    try:
        extracted = extract_txt_metadata(base) or {}
    except Exception:  # noqa: BLE001 - unreadable sidecar means unknown year
        return None
    raw = extracted.get("year")
    try:
        return int(str(raw).strip()) if raw else None
    except ValueError:
        return None


def series_prefix_alias(stem: str, prefixes: Sequence[str] = ()) -> str | None:
    """The name with a configured series banner removed, as a second match key.

    "Heiter bis toedlich - Morden im Norden (3) - Mann am Spiess" with the
    configured prefix "Heiter bis toedlich"
      -> "Morden im Norden (3) - Mann am Spiess"

    Broadcasters air a series under an umbrella brand and Avior-Go keeps that
    brand in the file name while the EPG omits it, so the plain keys can never
    meet. Only banners from the configuration are removed, and only when the
    remainder still carries an episode marker: guessing at arbitrary dash parts
    would strip a real title part ("Der Film - Teil 2") and could make two
    unrelated recordings collide.
    """
    folded = stem.casefold()
    for prefix in prefixes:
        banner = prefix.casefold()
        if not folded.startswith(banner):
            continue
        remainder = stem[len(prefix) :].lstrip(" -")
        if not remainder or _EPISODE_MARKER.search(remainder) is None:
            continue
        alias = normalize_title(remainder)
        if alias:
            return alias
    return None


def index_entry(path: Path, prefixes: Sequence[str] = ()) -> MovieFile:
    """Library entry from the file name alone.

    The library walk only reads names: no sidecar is opened and no ffprobe call
    is made. Quality facts are not needed to decide whether a recording with
    this name already exists, and reading them for 66,000 files dominated the
    scan on the shfs mount.
    """
    key = normalize_title(path.stem)
    alias = series_prefix_alias(path.stem, prefixes)
    year_match = re.search(r"\((?:19|20)\d{2}\)", path.stem)
    return MovieFile(
        path=path,
        canonical_key=key,
        aliases=(alias,) if alias and alias != key else (),
        year=int(year_match.group(0).strip("()")) if year_match else None,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
    )


def scan_library(
    roots: Sequence[Path], *, series_prefixes: Sequence[str] = ()
) -> LibraryIndex:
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
                    movies_by_path[str(path)] = index_entry(path, series_prefixes)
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
