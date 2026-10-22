from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from typing import Sequence

from movie_metadata.metadata import extract_txt_metadata

from .log_metadata import LogFacts, RecordingMetadata, parse_log_facts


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
def _sidecar_fields(base: str, modified: float) -> tuple[int | None, str | None, int | None]:
    """Release year, Info line and runtime from the .txt sidecar.

    The scan does not open sidecars; this runs for the few files that reach an
    identity or quality decision. ``modified`` keeps the cache honest when a
    sidecar is rewritten.
    """
    try:
        extracted = extract_txt_metadata(base) or {}
    except Exception:  # noqa: BLE001 - an unreadable sidecar means unknown fields
        return None, None, None
    raw_year = extracted.get("year")
    try:
        year = int(str(raw_year).strip()) if raw_year else None
    except ValueError:
        year = None
    info_line = extracted.get("info_line") or None
    raw_duration = extracted.get("duration")
    try:
        duration = int(str(raw_duration)) if raw_duration else None
    except ValueError:
        duration = None
    return year, info_line, duration


def _sidecar_year(base: str) -> int | None:
    txt_path = Path(base + ".txt")
    try:
        modified = txt_path.stat().st_mtime
    except OSError:
        modified = 0.0
    return _sidecar_fields(base, modified)[0]


def with_sidecar_identity(movie: MovieFile) -> MovieFile:
    """Fill the identity fields the planner checks from the .txt sidecar.

    index_entry reads names only, so a matched recording has no Info line and
    no runtime. Without them every match fails the identity gate and never
    reaches a quality decision.
    """
    if movie.info_line and movie.txt_duration_minutes:
        return movie
    base = str(movie.path.with_suffix(""))
    txt_path = Path(base + ".txt")
    try:
        modified = txt_path.stat().st_mtime
    except OSError:
        modified = 0.0
    year, info_line, duration = _sidecar_fields(base, modified)
    return replace(
        movie,
        year=movie.year if movie.year is not None else year,
        info_line=movie.info_line or info_line,
        txt_duration_minutes=movie.txt_duration_minutes or duration,
    )


@lru_cache(maxsize=4096)
def _log_facts_cached(
    path: str,
    modified: float,
    resolution_pattern: str,
    audio_window_seconds: int,
    include_terms: tuple[str, ...],
) -> LogFacts | None:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return parse_log_facts(
        text,
        resolution_pattern=resolution_pattern,
        audio_window_seconds=audio_window_seconds,
        include_terms=include_terms,
    )


def log_facts(
    movie: MovieFile,
    *,
    resolution_pattern: str,
    audio_window_seconds: int,
    include_terms: Sequence[str] = (),
) -> LogFacts | None:
    """Read the recording log beside one movie, cached per file version.

    The scan stays name-only; this is called for the few files that actually
    reach a quality decision. The modification time is part of the cache key so
    a rewritten log is read again.
    """
    log_path = movie.path.with_suffix(".log")
    try:
        modified = log_path.stat().st_mtime
    except OSError:
        return None
    return _log_facts_cached(
        str(log_path),
        modified,
        resolution_pattern,
        audio_window_seconds,
        tuple(include_terms),
    )


def strip_series_prefix(stem: str, prefixes: Sequence[str]) -> str | None:
    """The name with a configured series banner removed.

    "Heiter bis toedlich - Morden im Norden (3) - Mann am Spiess" with the
    configured banner "Heiter bis toedlich"
      -> "Morden im Norden (3) - Mann am Spiess"

    Only banners from the configuration are removed, so the split never has to
    guess where a title ends. Whether the result becomes a match key is decided
    by scan_library, which can see the rest of the library.
    """
    folded = stem.casefold()
    for prefix in prefixes:
        if not folded.startswith(prefix.casefold()):
            continue
        remainder = stem[len(prefix) :].lstrip(" -").strip()
        if remainder:
            return remainder
    return None


def index_entry(path: Path, prefixes: Sequence[str] = ()) -> MovieFile:
    """Library entry from the file name alone.

    The library walk only reads names: no sidecar is opened and no ffprobe call
    is made. Quality facts are not needed to decide whether a recording with
    this name already exists, and reading them for 66,000 files dominated the
    scan on the shfs mount.
    """
    key = normalize_title(path.stem)
    stripped = strip_series_prefix(path.stem, prefixes)
    year_match = re.search(r"\((?:19|20)\d{2}\)", path.stem)
    return MovieFile(
        path=path,
        canonical_key=key,
        # Filled by scan_library, which alone can tell whether the shortened
        # form is safe. Holds the stripped name, already normalised.
        # The raw stripped name; scan_library decides whether it is safe and
        # normalises it into the lookup table.
        aliases=(stripped,) if stripped else (),
        year=int(year_match.group(0).strip("()")) if year_match else None,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
    )


def split_episode_message(name: str) -> tuple[str, str] | None:
    """Series part and episode title, ignoring any episode marker.

    "Morden im Norden (46) - Ausgekocht" -> ("Morden im Norden", "Ausgekocht")
    "Morden im Norden - Ausgekocht"      -> ("Morden im Norden", "Ausgekocht")

    Returns None when the name carries no " - " separator or an empty part.
    """
    parts = [part.strip() for part in name.split(" - ")]
    if len(parts) < 2:
        return None
    series = _EPISODE_MARKER.sub("", parts[0]).strip()
    message = parts[-1]
    if not series or not message:
        return None
    return series, message


def _confirm_aliases(movies: Sequence[MovieFile]) -> tuple[MovieFile, ...]:
    """Expand shortened names into every name the library uses for an episode.

    A library may hold the same episode under more than one valid name:

      Heiter bis toedlich - Morden im Norden - Ausgekocht
      Morden im Norden (46) - Ausgekocht

    A timer is built from one of them, so both files have to answer to every
    name the episode is known by. A shortened name is accepted when it still
    carries an episode marker, when the library holds that exact name without a
    banner, or when it names a known episode of the same series. Without any
    signal it is dropped, because "Der Film - Teil 2" would otherwise collapse
    into a title that matches anything called "Teil 2".
    """
    plain = {movie.canonical_key for movie in movies}
    episode_names: dict[tuple[str, str], set[str]] = {}
    for movie in movies:
        parsed = split_episode_message(movie.path.stem)
        if parsed is None or not movie.canonical_key:
            continue
        episode_names.setdefault((parsed[0].casefold(), parsed[1].casefold()), set()).add(
            movie.canonical_key
        )

    confirmed: list[MovieFile] = []
    for movie in movies:
        if not movie.aliases:
            confirmed.append(movie)
            continue
        kept: list[str] = []
        own = {movie.canonical_key, *(normalize_title(alias) for alias in movie.aliases)}
        for alias in movie.aliases:
            marked = _EPISODE_MARKER.search(alias) is not None
            if marked or normalize_title(alias) in plain:
                kept.append(alias)
                continue
            parsed = split_episode_message(alias)
            if parsed is None:
                continue
            siblings = episode_names.get((parsed[0].casefold(), parsed[1].casefold()))
            if not siblings:
                continue
            kept.append(alias)
            kept.extend(sorted(siblings - own))
        confirmed.append(replace(movie, aliases=tuple(dict.fromkeys(kept))))
    return tuple(confirmed)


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

    movies = _confirm_aliases(tuple(movies_by_path.values()))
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
