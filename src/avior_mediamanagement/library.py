from __future__ import annotations

from functools import lru_cache

from typing import NamedTuple, Sequence

import hashlib
import os
import re
import stat
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
import xml.etree.ElementTree as ET

from movie_metadata.metadata import extract_txt_metadata
import movie_metadata.metadata as _shared_metadata
from movie_metadata.nfo_xml import get_rating, ratings_map
from movie_metadata.avior_naming import avior_name_key as normalize_title
# Re-exported for marks.py and planner.py, which import it from this module.
from movie_metadata.avior_naming import duplicate_key as duplicate_key

# What the index stores. Both are searchable and playable; only .mkv counts as an
# existing acceptable copy when the planner decides whether an airing is recorded
# again - the operator's rule, and Avior-Go re-encodes to .mkv.
LIBRARY_SUFFIXES = (".mkv", ".mp4")


class NfoDetails(NamedTuple):
    """The comparison fields written to a `.nfo` by the shared scraper."""

    year: int | None
    runtime: int | None
    score: float | None
    status: str | None
    year_diff: int | None
    plot_sim_score: float | None
    score_type: str | None
    manual_work_key: str | None = None


# as "erzählt" and every reading with errors="replace" produced "erz�hlt".
_TEXT_ENCODINGS = ("utf-8", "cp1252", "latin-1")


def decode_sidecar(raw: bytes) -> str:
    """Decode a sidecar or log, however the writer encoded it.

    "Charset=" in a DVBViewer .txt names the code page it used, and older
    versions used an ANSI one. The text is needed for display and for parsing,
    so the fallbacks stay.
    """
    for encoding in _TEXT_ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def decode_as_written(raw: bytes) -> str:
    """The same bytes as Avior-Go sees them, which is no decoding at all.

    Go reads a sidecar as bytes and only ever decodes valid UTF-8; every other
    byte becomes RuneError and drops out of the comparison key. Python's
    surrogateescape keeps those bytes addressable in the same way, so a name
    built from this string reduces to the key Avior-Go writes for the file name.
    """
    return raw.decode("utf-8", errors="surrogateescape")


def read_text_file(path: Path) -> str:
    """Read a sidecar or log, however the writer encoded it.

    With the persistent cache configured, a file whose mtime is unchanged is
    served from the state volume instead of waking the media array to re-read.
    """
    if _SIDECAR_CACHE is not None:
        raw = _SIDECAR_CACHE.get_or_read(path)
        if raw is not None:
            return decode_sidecar(raw)
    return decode_sidecar(path.read_bytes())


def read_text_as_written(path: Path) -> str:
    """Read a sidecar the way Avior-Go reads it: bytes, no transcode."""
    return decode_as_written(path.read_bytes())

from .log_metadata import LogFacts, RecordingMetadata, parse_log_facts
from .sidecar_cache import SidecarCache

_SIDECAR_CACHE: SidecarCache | None = None


_SHARED_READ_TEXT = _shared_metadata.read_text


def _read_text_lines(path: str | Path) -> list[str]:
    """The shared library's line reader, served from the sidecar cache."""
    if _SIDECAR_CACHE is not None:
        raw = _SIDECAR_CACHE.get_or_read(Path(path))
        if raw is not None:
            return [line.strip() for line in decode_sidecar(raw).splitlines() if line.strip()]
    return _SHARED_READ_TEXT(path)


def configure_sidecar_cache(cache: SidecarCache | None) -> None:
    """Point every sidecar read at the persistent cache (None disables it).

    The shared extractor reads `.txt`/`.log` through its own `read_text`;
    swapping that one function for a cache-backed drop-in keeps its parsing
    authoritative while unchanged files are served from the state volume.
    """
    global _SIDECAR_CACHE
    _SIDECAR_CACHE = cache
    _shared_metadata.read_text = _read_text_lines if cache is not None else _SHARED_READ_TEXT


def warm_sidecar_cache(recording: Path) -> None:
    """Cache the sidecars beside a recording that has just been enriched."""
    if _SIDECAR_CACHE is None:
        return
    base = str(recording.with_suffix(""))
    for suffix in (".txt", ".log", ".mkv.log", ".log.txt", ".nfo", ".plot.txt"):
        _SIDECAR_CACHE.get_or_read(Path(base + suffix))


def sidecar_cache_warmed() -> bool:
    """Whether the one-time sidecar warm pass is done (or no cache is set)."""
    return _SIDECAR_CACHE is None or _SIDECAR_CACHE.warmed()


def mark_sidecar_cache_warmed() -> None:
    if _SIDECAR_CACHE is not None:
        _SIDECAR_CACHE.mark_warmed()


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
    # Modification time of the .mkv, in epoch seconds. The scan gets it from the
    # directory stat it already performs, so "what arrived this week" costs no
    # extra round trip over the share.
    modified: float | None = None
    # Modification time of the .nfo beside this recording, None when absent.
    nfo_modified: float | None = None
    # Modification times of the text sidecars that feed metadata extraction.
    txt_modified: float | None = None
    log_modified: float | None = None
    # Fingerprint of every sibling sidecar (text, NFO, plot, artwork, subtitles).
    # Unknown sidecars update this fingerprint without forcing a metadata read.
    sidecar_signature: str | None = None
    # False for an old library payload or hand-built entry: no scan comparison.
    sidecars_scanned: bool = False
    # Search matches this name ahead of the file stem. Only a recording
    # still in the pool needs it: its file uses DVBViewer's scheme, while the
    # library name Avior-Go will write is built from the sidecar.
    search_name: str | None = None
    # What the .txt of a pool recording states. The metadata index covers only
    # the library, so the pool scan carries both values itself.
    sidecar_title: str | None = None
    recorded_at: str | None = None


@dataclass(frozen=True)
class LibraryIndex:
    movies: tuple[MovieFile, ...]
    by_canonical_key: dict[str, tuple[MovieFile, ...]]
    scan_errors: tuple[str, ...]
    scanned_roots: tuple[str, ...] = ()
    # Recording count per root, so the GUI can show where a scan is stuck.
    root_counts: dict[str, int] = field(default_factory=dict)
    # Bytes per root, summed from the sizes already in the directory listing.
    # The listing is cached, so this adds no extra filesystem I/O per cycle.
    root_bytes: dict[str, int] = field(default_factory=dict)
    scanned_at: datetime | None = None
    # A short hash over the recordings the index holds: the "Shared Library
    # version". Identical content yields the same value, a changed file a new one.
    version: str | None = None
    # Every normalised name key (canonical key and aliases) mapped to the
    # entries that answer to it. Built once so a lookup does not scan the whole library.
    by_name_key: dict[str, tuple[MovieFile, ...]] = field(default_factory=dict)
    # The library's own path spelling mapped to its entry: the chat's claim
    # check and the sidecar endpoints look recordings up by path, and a scan
    # of 67,000 movies per claim costs more than the map costs once.
    by_path: dict[str, MovieFile] = field(default_factory=dict)
    # Avior-Go's comparison key over the same recordings. It depends on the
    # strip patterns from Avior's database, so the planner fills it per cycle.
    by_duplicate_key: dict[str, tuple[MovieFile, ...]] = field(default_factory=dict)


def library_fingerprint(movies: Sequence[MovieFile]) -> str:
    """A short version of the library content: path plus modification time.

    The header names it as the Shared Library version: a rescan of unchanged
    files produces the same value, any new or changed recording a new one.
    """
    digest = hashlib.sha256()
    for movie in sorted(movies, key=lambda entry: entry.path.as_posix().casefold()):
        digest.update(movie.path.as_posix().casefold().encode())
        digest.update(b"\0")
        digest.update(str(movie.modified or "").encode())
        digest.update(b"\0")
    return digest.hexdigest()[:10]


# Avior-Go naming is owned by movie_metadata.avior_naming; the aliases above
# keep every existing caller in this service on the same symbols.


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
    """Release year, Info line and runtime from the .txt sidecar, or the .log.

    The scan does not open sidecars; this runs for the few files that enter an
    identity or quality decision. ``modified`` invalidates the cache when a
    sidecar is rewritten.

    Parsing is movie_nfo_lib's job: it defines which field of a
    Recording-Service .txt provides country and year. One case it cannot decide on
    its own is the title that ends in a year: "Info=Höllenfahrt - April bis
    August 1939" is a 2018 production, because the production line says
    "Deutschland 2018". The library extracts that line separately, so it decides
    whenever it has the year at its end, and the library's own year is the
    fallback.
    """
    try:
        extracted = extract_txt_metadata(base) or {}
    except Exception:  # noqa: BLE001 - an unreadable sidecar means unknown fields
        return None, None, None
    production_line = str(extracted.get("description_meta_line") or "")
    found = _YEAR_AT_END.search(production_line)
    raw_year = found.group(1) if found is not None else extracted.get("year")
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


# The production line ends with the year ("Deutschland 2018"); a year in the
# middle of that field belongs to the sentence, not to the recording.
_YEAR_AT_END = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:[,\])]|$)")



# The text files that sit beside a recording. "plot" is the scraper's summary,
# which DVBMS writes as "<name>.plot.txt", a second suffix that requires an explicit
# mapping; Path.with_suffix would only strip ".txt".
SIDECAR_KINDS: dict[str, str] = {
    "txt": ".txt",
    "log": ".log",
    "nfo": ".nfo",
    "plot": ".plot.txt",
}

# Older DVBViewer recordings name their log "<stem>.mkv.log"; some exports use
# "<stem>.log.txt". Both stand in when the current "<stem>.log" is missing.
_LOG_SIDECAR_SUFFIXES: tuple[str, ...] = (".log", ".mkv.log", ".log.txt")


def sidecar_path(recording: Path, kind: str) -> Path | None:
    """The sidecar of one kind beside a recording, or None for an unknown kind."""
    suffix = SIDECAR_KINDS.get(kind)
    if suffix is None:
        return None
    base = recording.with_suffix("")
    if kind == "log":
        for candidate_suffix in _LOG_SIDECAR_SUFFIXES:
            candidate = base.parent / (base.name + candidate_suffix)
            if candidate.is_file():
                return candidate
    return base.parent / (base.name + suffix)


_DESCRIPTION_LINE = re.compile(r"^Description=(.*)$", re.MULTILINE)


_START_LINE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}\s+Start", re.MULTILINE)


def _description_from_log(recording: Path) -> str | None:
    """The plot stored in an old-format log header.

    Those logs print the station and date, the title with its time window, the
    country and year, and then the description - all before the first
    "HH:MM:SS Start" line. The longest paragraph of that header is the plot.
    """
    log_path = sidecar_path(recording, "log")
    if log_path is None:
        return None
    try:
        text = read_text_file(log_path)
    except OSError:
        return None
    start = _START_LINE.search(text)
    header = text[: start.start()] if start is not None else ""
    paragraphs = [
        " ".join(block.split())
        for block in re.split(r"\n\s*\n", header)
        if block.strip()
    ]
    if len(paragraphs) < 2:
        return None
    longest = max(paragraphs, key=len)
    return longest if len(longest) >= 40 else None


def _sidecar_description(recording: Path) -> str | None:
    """The plot: from the .txt, or from the .log when there is no sidecar.

    "|" separates the fields inside a DVBMS description, so it becomes a line
    break; an old recording has only its log to tell the story.
    """
    candidate = sidecar_path(recording, "txt")
    if candidate is not None and candidate.is_file():
        try:
            text = read_text_file(candidate)
        except OSError:
            text = ""
        match = _DESCRIPTION_LINE.search(text)
        value = match.group(1).strip() if match is not None else ""
        if value:
            # DVBMS separates the fields with " |", so a bare replace leaves a
            # trailing space on every line. Splitting and stripping yields the
            # paragraphs as they were meant, blank line included.
            return "\n".join(part.strip() for part in value.split("|"))
    return _description_from_log(recording)


def sidecar_kinds(recording: Path) -> list[str]:
    """Which sidecars exist, in the order the interface offers them.

    "description" is not a file: it is the plot inside the .txt, offered as its
    own entry because that is the text an operator wants to read.
    """
    kinds = [
        kind
        for kind in SIDECAR_KINDS
        if (candidate := sidecar_path(recording, kind)) is not None and candidate.is_file()
    ]
    if _sidecar_description(recording) is not None:
        kinds.append("description")
    return kinds


def read_sidecar(recording: Path, kind: str, limit: int = 512_000) -> str:
    """The text of one sidecar, capped so a huge log cannot flood the interface."""
    if kind == "description":
        return (_sidecar_description(recording) or "")[:limit]
    candidate = sidecar_path(recording, kind)
    if candidate is None:
        raise ValueError(f"unknown sidecar kind: {kind}")
    return read_text_file(candidate)[:limit]


_DATE_FIELD = re.compile(r"^Date=(\d{2})\.(\d{2})\.(\d{4})", re.MULTILINE)
_TIME_FIELD = re.compile(r"^Time=(\d{2}):(\d{2})(?::(\d{2}))?", re.MULTILINE)
_CREATED_FIELD = re.compile(
    r"^Created=(\d{2})\.(\d{2})\.(\d{4})(?:[ \t]+(\d{2}):(\d{2})(?::(\d{2}))?)?",
    re.MULTILINE,
)


def _iso_recorded_at(
    day: str,
    month: str,
    year: str,
    hour: str | None = None,
    minute: str | None = None,
    second: str | None = None,
) -> str | None:
    value = f"{year}-{month}-{day}"
    has_time = hour is not None and minute is not None
    if has_time:
        value += f"T{hour}:{minute}:{second or '00'}"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat(timespec="seconds") if has_time else parsed.date().isoformat()



@lru_cache(maxsize=8192)
def _sidecar_recorded_at(base: str, modified: float) -> str | None:
    """The recording timestamp from .txt, as an ISO date or local datetime.

    Date= plus Time= is the broadcast timestamp; Date= remains authoritative over
    Created=. Created= (including its clock time) is the fallback when Date= is absent.
    """
    try:
        text = read_text_file(Path(base + ".txt"))
    except OSError:
        return None
    date = _DATE_FIELD.search(text)
    if date is not None:
        clock = _TIME_FIELD.search(text)
        recorded_at = _iso_recorded_at(
            *date.groups(), *(clock.groups() if clock is not None else (None, None, None))
        )
        if recorded_at is not None:
            return recorded_at
    created = _CREATED_FIELD.search(text)
    if created is not None:
        return _iso_recorded_at(*created.groups())
    return None


def sidecar_recorded_at(recording: Path) -> str | None:
    """The recording date/time from the adjacent .txt, cached per version."""
    base = str(recording.with_suffix(""))
    txt_path = Path(base + ".txt")
    try:
        modified = txt_path.stat().st_mtime
    except OSError:
        return None
    return _sidecar_recorded_at(base, modified)


_LOG_DATE = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{4})\b")


@lru_cache(maxsize=8192)
def _log_recorded_at(path: str, modified: float) -> str | None:
    """The day from the log's header - "arte HD 30.01.2010".

    Recordings without a .txt sidecar (the old ones) carry their date only there.
    The first date in the file is the recording day; everything after "Start" is
    clock time, which this pattern cannot confuse with a date.
    """
    try:
        text = read_text_file(Path(path))
    except OSError:
        return None
    head = text.split("Start", 1)[0]
    match = _LOG_DATE.search(head)
    if match is None:
        return None
    day, month, year = match.groups()
    return f"{year}-{month}-{day}"


def log_recorded_at(recording: Path) -> str | None:
    """The recording date from the .log, when no .txt states it."""
    log_path = sidecar_path(recording, "log")
    if log_path is None:
        return None
    try:
        modified = log_path.stat().st_mtime
    except OSError:
        return None
    return _log_recorded_at(str(log_path), modified)


def sidecar_year(recording: Path) -> int | None:
    """The year a recording's sidecar names, cached per file version.

    An older recording may carry only a .log; the naming library reads that one
    when no .txt exists, so the year is not lost to a missing text file.
    """
    return _sidecar_year(str(recording.with_suffix("")))


def _sidecar_year(base: str) -> int | None:
    """The year of one recording, read by movie_nfo_lib.

    The mtime of whichever sidecar exists keys the cache, so a rewritten .log
    invalidates it the same way a rewritten .txt does.
    """
    for suffix in (".txt", ".log", ".mkv.log", ".log.txt"):
        try:
            modified = Path(base + suffix).stat().st_mtime
        except OSError:
            continue
        return _sidecar_fields(base, modified)[0]
    return None




def sidecar_fields(recording: Path) -> tuple[int | None, str | None, int | None]:
    """The cached release year, Info line and duration from a recording sidecar."""
    base = str(recording.with_suffix(""))
    for suffix in (".txt", ".log", ".mkv.log", ".log.txt"):
        try:
            modified = Path(base + suffix).stat().st_mtime
        except OSError:
            continue
        return _sidecar_fields(base, modified)
    return None, None, None


def nfo_mtime(recording: Path) -> float | None:
    """Modification time of the recording's NFO, or None when it is absent."""
    try:
        return recording.with_suffix(".nfo").stat().st_mtime
    except OSError:
        return None


def nfo_details(recording: Path) -> NfoDetails:
    """Cached `.nfo` comparison values: year/runtime/score/status and checks."""
    nfo_path = recording.with_suffix(".nfo")
    try:
        modified = nfo_path.stat().st_mtime
    except OSError:
        return NfoDetails(None, None, None, None, None, None, None)
    return _nfo_details_cached(str(nfo_path), modified)


def _parse_float(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _parse_int(value: str | None) -> int | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return int(float(text.replace(",", ".")))
    except ValueError:
        return None


@lru_cache(maxsize=8192)
def _nfo_details_cached(path: str, modified: float) -> NfoDetails:
    try:
        if _SIDECAR_CACHE is not None:
            raw = _SIDECAR_CACHE.get_or_read(Path(path))
            if raw is None:
                return NfoDetails(None, None, None, None, None, None, None)
            root = ET.fromstring(raw)
        else:
            root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return NfoDetails(None, None, None, None, None, None, None)
    year = None
    for tag in ("premiered", "releasedate", "year"):
        text = root.findtext(tag)
        if text:
            match = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text)
            if match:
                year = int(match.group(1))
                break
    runtime = None
    runtime_text = root.findtext("runtime")
    if runtime_text:
        try:
            parsed = int(float(runtime_text.strip()))
        except ValueError:
            parsed = 0
        if parsed > 0:
            runtime = parsed
    status = None
    for tag in ("nfostatus", "NFO_status", "nfo_status"):
        value = (root.findtext(tag) or "").strip()
        if value:
            status = value
            break
    manual_work_key = None
    if root.findtext("avior_manual_match") == "true":
        kind = "tmdb_episode" if root.tag == "episodedetails" else "tmdb"
        for provider in (kind, "imdb"):
            identifier = (root.findtext(f"uniqueid[@type='{provider}']") or "").strip()
            if re.fullmatch(r"tt\d+" if provider == "imdb" else r"\d+", identifier):
                manual_work_key = f"{provider}:{identifier}"
                break
    return NfoDetails(
        year,
        runtime,
        _parse_float(root.findtext("nfo_score")),
        status,
        _parse_int(root.findtext("year_diff")),
        _parse_float(root.findtext("plot_sim_score")),
        (root.findtext("nfo_score_type") or "").strip() or None,
        manual_work_key,
    )


def nfo_year_runtime(recording: Path) -> tuple[int | None, int | None]:
    """Release year and runtime minutes from the `.nfo` beside a recording."""
    details = nfo_details(recording)
    return details.year, details.runtime


def nfo_score(recording: Path) -> float | None:
    """Stored `<nfo_score>` written by avior-dedup add_rating from the shared comparison."""
    return nfo_details(recording).score

def nfo_genres(recording: Path) -> tuple[str, ...]:
    """The `<genre>` values of the `.nfo` beside a recording."""
    nfo_path = recording.with_suffix(".nfo")
    try:
        modified = nfo_path.stat().st_mtime
    except OSError:
        return ()
    return _nfo_genres_cached(str(nfo_path), modified)


@lru_cache(maxsize=8192)
def _nfo_genres_cached(path: str, modified: float) -> tuple[str, ...]:
    try:
        if _SIDECAR_CACHE is not None:
            raw = _SIDECAR_CACHE.get_or_read(Path(path))
            if raw is None:
                return ()
            root = ET.fromstring(raw)
        else:
            root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return ()
    return tuple(
        (genre.text or "").strip()
        for genre in root.findall("genre")
        if (genre.text or "").strip()
    )


@lru_cache(maxsize=8192)
def _nfo_ratings(path: str, modified: float) -> dict[str, float | int | None]:
    empty: dict[str, float | int | None] = {
        "imdb_rating": None,
        "imdb_votes": None,
        "tmdb_rating": None,
        "tmdb_votes": None,
    }
    if _SIDECAR_CACHE is None:
        return dict(ratings_map(path))
    raw = _SIDECAR_CACHE.get_or_read(Path(path))
    if raw is None:
        return empty
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return empty
    ratings_node = root.find("ratings")
    if ratings_node is None:
        return empty
    result = dict(empty)
    for key, name in (("imdb", "imdb"), ("tmdb", "themoviedb")):
        _element, value, votes = get_rating(ratings_node, name)
        result[f"{key}_rating"] = value or None
        result[f"{key}_votes"] = votes or None
    return result


def nfo_ratings(recording: Path) -> dict[str, float | int | None]:
    """IMDb/TMDB ratings of the `.nfo`, cached per file version."""
    nfo_path = recording.with_suffix(".nfo")
    try:
        modified = nfo_path.stat().st_mtime
    except OSError:
        return ratings_map(nfo_path)
    return _nfo_ratings(str(nfo_path), modified)


@lru_cache(maxsize=8192)
def _sidecar_series_fields(
    path: str, modified: float
) -> tuple[str | None, str | None, str | None]:
    try:
        text = read_text_file(Path(path))
    except OSError:
        return None, None, None
    title = series = episode = None
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        field = key.strip().casefold()
        value = value.strip() or None
        if field == "title" and title is None:
            title = value
        elif field == "series" and series is None:
            series = value
        elif field == "episode" and episode is None:
            episode = value
    return title, series, episode


def sidecar_series_fields(
    recording: Path,
) -> tuple[str | None, str | None, str | None]:
    """The `.txt` Title, Series and Episode fields, cached per sidecar version.

    Episode is DVBViewer's own episode number ("Episode=2" for "(2/2)"), the
    reliable identity when several parts share the same Info text.
    """
    path = sidecar_path(recording, "txt")
    if path is None:
        return None, None, None
    try:
        modified = path.stat().st_mtime
    except OSError:
        return None, None, None
    return _sidecar_series_fields(str(path), modified)


@lru_cache(maxsize=4096)
def _log_facts_cached(
    path: str,
    modified: float,
    resolution_pattern: str,
    audio_window_seconds: int,
    include_terms: tuple[str, ...],
    exclude_terms: tuple[str, ...],
) -> LogFacts | None:
    try:
        text = read_text_file(Path(path))
    except OSError:
        return None
    return parse_log_facts(
        text,
        resolution_pattern=resolution_pattern,
        audio_window_seconds=audio_window_seconds,
        include_terms=include_terms,
        exclude_terms=exclude_terms,
    )


def log_facts(
    movie: MovieFile,
    *,
    resolution_pattern: str,
    audio_window_seconds: int,
    include_terms: Sequence[str] = (),
    exclude_terms: Sequence[str] = (),
) -> LogFacts | None:
    """Read the recording log beside one movie, cached per file version.

    The scan stays name-only; this is called for the few files that enter a
    quality decision. The modification time is part of the cache key so a
    rewritten log is read again.
    """
    return log_facts_for(
        movie.path,
        resolution_pattern=resolution_pattern,
        audio_window_seconds=audio_window_seconds,
        include_terms=include_terms,
        exclude_terms=exclude_terms,
    )


def log_facts_for(
    recording: Path,
    *,
    resolution_pattern: str,
    audio_window_seconds: int,
    include_terms: Sequence[str] = (),
    exclude_terms: Sequence[str] = (),
) -> LogFacts | None:
    """The same read for a path that never became a MovieFile: a row of the
    library index, which is name-only and stores no quality facts."""
    log_path = sidecar_path(recording, "log")
    if log_path is None:
        return None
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
        tuple(exclude_terms),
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
    for prefix in prefixes:
        # A prefix is a regular expression, so banners that differ in spacing or
        # spelling ("Terra X - ", "Erlebnis Erde - ") need one entry each.
        try:
            match = re.match(prefix, stem, flags=re.IGNORECASE)
        except re.error:
            match = None
        if match is None or match.end() == 0:
            continue
        remainder = stem[match.end() :].lstrip(" -").strip()
        if remainder:
            return remainder
    return None


def strip_series_banner(stem: str, banners: Sequence[str]) -> list[str]:
    """The name without a series title that sits in front of or behind it.

    "42 - Die Antwort auf fast alles - Bist Du psychopathisch" and
    "Bist Du psychopathisch - 42 - Die Antwort auf fast alles" name the same
    episode, so the banner is removed from whichever end contains it.
    """
    results: list[str] = []
    for banner in banners:
        try:
            start = re.match(banner, stem, flags=re.IGNORECASE)
        except re.error:
            start = None
        if start is not None and start.end() > 0:
            remainder = stem[start.end() :].lstrip(" -").strip()
            if remainder:
                results.append(remainder)
            continue
        try:
            end = re.search(rf"(?:{banner})\s*$", stem, flags=re.IGNORECASE)
        except re.error:
            end = None
        if end is not None and end.start() > 0:
            remainder = stem[: end.start()].rstrip(" -").strip()
            if remainder:
                results.append(remainder)
    return results


def index_entry(
    path: Path,
    prefixes: Sequence[str] = (),
    banners: Sequence[str] = (),
    modified: float | None = None,
    *,
    nfo_modified: float | None = None,
    txt_modified: float | None = None,
    log_modified: float | None = None,
    sidecar_signature: str | None = None,
    sidecars_scanned: bool = False,
) -> MovieFile:
    """Library entry from the file name alone.

    The library walk only reads names: no sidecar is opened and no ffprobe call
    is made. Quality facts are not needed to decide whether a recording with
    this name already exists, and reading them for 66,000 files dominated the
    scan on the shfs mount.
    """
    key = normalize_title(path.stem)
    aliases: list[str] = []
    stripped = strip_series_prefix(path.stem, prefixes)
    if stripped:
        aliases.append(stripped)
    for candidate in strip_series_banner(path.stem, banners):
        if candidate and candidate not in aliases:
            aliases.append(candidate)
    year_match = re.search(r"\((?:19|20)\d{2}\)", path.stem)
    return MovieFile(
        path=path,
        canonical_key=key,
        # Filled by scan_library, which alone can tell whether the shortened
        # form is safe. Stores the stripped name, already normalised.
        # The raw stripped name; scan_library decides whether it is safe and
        # normalises it into the lookup table.
        aliases=tuple(aliases),
        year=int(year_match.group(0).strip("()")) if year_match else None,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        modified=modified,
        nfo_modified=nfo_modified,
        txt_modified=txt_modified,
        log_modified=log_modified,
        sidecar_signature=sidecar_signature,
        sidecars_scanned=sidecars_scanned,
    )


def split_episode_message(name: str) -> tuple[str, str] | None:
    """Series part and episode title, ignoring any episode marker.

    "Morden im Norden (46) - Ausgekocht" -> ("Morden im Norden", "Ausgekocht")
    "Morden im Norden - Ausgekocht"      -> ("Morden im Norden", "Ausgekocht")

    Returns None when the name does not contain a " - " separator or has an empty part.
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

    A library may store the same episode under more than one valid name:

      Heiter bis toedlich - Morden im Norden - Ausgekocht
      Morden im Norden (46) - Ausgekocht

    A timer is built from one of them, so both files have to answer to every
    name the episode is known by. A shortened name is accepted when it still
    contains an episode marker, when the library has that exact name without a
    banner, or when it names a known episode of the same series. Without any
    signal it is dropped, because "Der Film - Teil 2" would otherwise collapse
    into a title that matches anything called "Teil 2".
    """
    plain = {movie.canonical_key for movie in movies}
    # Two recordings that reduce to the same banner-free name ("Bist Du
    # psychopathisch" once with the series title in front, once behind it) prove
    # that name is an episode of that series, which no single file can show.
    shared_aliases: dict[str, int] = {}
    for movie in movies:
        for key in {normalize_title(alias) for alias in movie.aliases}:
            shared_aliases[key] = shared_aliases.get(key, 0) + 1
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
            if marked or normalize_title(alias) in plain or shared_aliases.get(normalize_title(alias), 0) > 1:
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
    roots: Sequence[Path],
    *,
    series_prefixes: Sequence[str] = (),
    series_banners: Sequence[str] = (),
    directory_cache: dict[str, dict[str, object]] | None = None,
) -> LibraryIndex:
    """Walk the roots and index every recording.

    `directory_cache` maps a directory to the modification time and the names
    found last time. An unchanged directory is not listed again: on the shfs
    mount one `readdir` takes ~8 ms, and 4,490 of them take 35 s per cycle for a
    library that barely changes. One `stat` per directory decides instead.
    """
    movies_by_path: dict[str, MovieFile] = {}
    errors: list[str] = []
    scanned_roots: list[str] = []
    root_counts: dict[str, int] = {}
    root_bytes: dict[str, int] = {}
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
        # os.walk asks is_dir() for every entry, and on the shfs mount each of
        # those is a stat round trip: 67,000 recordings cost 35 s that way. A
        # recording is recognised by its suffix, so only directories and the
        # few other files are stat'ed (one stat per directory).
        stack = [root]
        while stack:
            directory = stack.pop()
            key = str(directory)
            try:
                modified = directory.stat().st_mtime
            except OSError as exc:
                record_walk_error(exc)
                continue
            cached = (directory_cache or {}).get(key)
            # An entry without sizes predates them; listing the directory again is
            # cheaper than sizes that stay zero forever. The same goes for the
            # modification times: a cache written before they existed would keep
            # every file's date at "unknown", and "dm:" would silently match
            # nothing for that folder.
            # A recording rewritten in place does not bump its directory's
            # mtime on NTFS/SMB, so an unchanged mtime alone would keep the
            # old size and date forever. Every entry is trusted for thirty
            # minutes only; an expired or pre-TTL entry is listed again.
            if (
                isinstance(cached, dict)
                and cached.get("mtime") == modified
                and isinstance(cached.get("sizes"), dict)
                and isinstance(cached.get("modified"), dict)
                and isinstance(cached.get("nfo_modified"), dict)
                and isinstance(cached.get("sidecar_modified"), dict)
                and isinstance(cached.get("listed_at"), (int, float))
                and time.time() - float(cached["listed_at"]) < 1800
            ):
                files = list(cached.get("files") or ())
                subdirectories = list(cached.get("dirs") or ())
                sizes = dict(cached.get("sizes") or {})
                modified_times = dict(cached.get("modified") or {})
                nfo_modified_times = dict(cached.get("nfo_modified") or {})
                sidecar_info = dict(cached.get("sidecar_modified") or {})
            else:
                try:
                    with os.scandir(directory) as entries:
                        collected = list(entries)
                except OSError as exc:
                    record_walk_error(exc)
                    continue
                files = []
                subdirectories = []
                sizes = {}
                modified_times = {}
                nfo_modified_times = {}
                sidecar_entries: list[tuple[str, float]] = []
                for entry in collected:
                    name_folded = entry.name.casefold()
                    if name_folded.endswith(LIBRARY_SUFFIXES):
                        files.append(entry.name)
                        try:
                            # Windows answers this from the directory listing it
                            # already read; size and time cost no extra round trip.
                            stat_result = entry.stat(follow_symlinks=False)
                            sizes[entry.name] = stat_result.st_size
                            modified_times[entry.name] = stat_result.st_mtime
                        except OSError as exc:
                            record_walk_error(exc)
                        continue
                    try:
                        stat_result = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        record_walk_error(exc)
                        continue
                    if stat.S_ISDIR(stat_result.st_mode):
                        subdirectories.append(entry.name)
                        continue
                    # Every non-recording entry was already stat'ed to tell
                    # directories apart. Keep every sibling's mtime in the same
                    # pass: no sidecar content is opened and no extra round trip
                    # is made.
                    sidecar_entries.append((name_folded, stat_result.st_mtime))
                    if name_folded.endswith(".nfo"):
                        nfo_modified_times[name_folded] = stat_result.st_mtime
                base_to_videos: dict[str, list[str]] = {}
                for name in files:
                    base_to_videos.setdefault(Path(name).stem.casefold(), []).append(name)
                sidecar_groups: dict[str, list[tuple[str, float]]] = {
                    base: [] for base in base_to_videos
                }
                for sidecar_name, modified_time in sidecar_entries:
                    for index in range(len(sidecar_name) - 1, 0, -1):
                        if sidecar_name[index] not in ".-":
                            continue
                        base = sidecar_name[:index]
                        if base in sidecar_groups:
                            sidecar_groups[base].append((sidecar_name, modified_time))
                            break
                sidecar_info: dict[str, list[object]] = {}
                for base, video_names in base_to_videos.items():
                    group = sidecar_groups[base]
                    by_name = dict(group)
                    txt_modified = by_name.get(base + ".txt")
                    log_modified = next(
                        (
                            by_name[base + suffix]
                            for suffix in _LOG_SIDECAR_SUFFIXES
                            if base + suffix in by_name
                        ),
                        None,
                    )
                    signature = (
                        hashlib.sha1(
                            "\n".join(
                                f"{name}:{modified!r}"
                                for name, modified in sorted(group)
                            ).encode("utf-8")
                        ).hexdigest()
                        if group
                        else ""
                    )
                    value = [txt_modified, log_modified, signature]
                    for video_name in video_names:
                        sidecar_info[video_name.casefold()] = value
                if directory_cache is not None:
                    directory_cache[key] = {
                        "mtime": modified,
                        "files": files,
                        "dirs": subdirectories,
                        "sizes": sizes,
                        "modified": modified_times,
                        "nfo_modified": nfo_modified_times,
                        "sidecar_modified": sidecar_info,
                        "listed_at": time.time(),
                    }
            root_bytes_total = sum(sizes.get(name, 0) for name in files)
            root_size = root_bytes.setdefault(str(root), 0) + root_bytes_total
            root_bytes[str(root)] = root_size
            for name in files:
                path = Path(directory) / name
                nfo_name = path.with_suffix(".nfo").name.casefold()
                info = sidecar_info.get(name.casefold())
                if isinstance(info, (list, tuple)) and len(info) == 3:
                    txt_modified, log_modified, signature = info
                else:
                    txt_modified = log_modified = None
                    signature = ""
                try:
                    movies_by_path[str(path)] = index_entry(
                        path,
                        series_prefixes,
                        series_banners,
                        modified_times.get(name),
                        nfo_modified=nfo_modified_times.get(nfo_name),
                        txt_modified=txt_modified,
                        log_modified=log_modified,
                        sidecar_signature=signature,
                        sidecars_scanned=True,
                    )
                except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                    errors.append(f"could not index {path}: {type(exc).__name__}: {exc}")
            stack.extend(
                sorted(
                    (Path(directory) / name for name in subdirectories),
                    key=lambda item: item.name.casefold(),
                )
            )
        if not root_walk_errors:
            scanned_roots.append(str(root))
            root_counts[str(root)] = len(movies_by_path) - before

    return build_index(
        tuple(movies_by_path.values()),
        scan_errors=tuple(errors),
        scanned_roots=tuple(scanned_roots),
        root_counts=root_counts,
        root_bytes=root_bytes,
        scanned_at=datetime.now().astimezone(),
    )


def library_payload(index: LibraryIndex) -> dict[str, object]:
    """The index as plain JSON, so a restart can answer from it.

    The scan walks 67,000 files and reads their sidecars; until the next cycle
    runs, every question about the library would answer "nothing there". Only
    what a decision needs is written: identity, resolution, audio layout, log
    status and the metadata the planner ranks by.
    """
    return {
        "version": index.version,
        "scanned_at": index.scanned_at.isoformat() if index.scanned_at else None,
        "scanned_roots": list(index.scanned_roots),
        "root_counts": dict(index.root_counts),
        "root_bytes": dict(index.root_bytes),
        "scan_errors": list(index.scan_errors),
        "movies": [
            {
                "path": str(movie.path),
                "canonical_key": movie.canonical_key,
                "aliases": list(movie.aliases),
                "year": movie.year,
                "log_status": movie.log_status,
                "duration_seconds": movie.duration_seconds,
                "width": movie.width,
                "height": movie.height,
                "audio_codecs": list(movie.audio_codecs),
                "audio_channels": list(movie.audio_channels),
                "probe_error": movie.probe_error,
                "info_line": movie.info_line,
                "txt_duration_minutes": movie.txt_duration_minutes,
                "modified": movie.modified,
                "nfo_modified": movie.nfo_modified,
                "txt_modified": movie.txt_modified,
                "log_modified": movie.log_modified,
                "sidecar_signature": movie.sidecar_signature,
                "sidecars_scanned": movie.sidecars_scanned,
                "metadata": (
                    None
                    if movie.metadata is None
                    else {
                        "event_id": movie.metadata.event_id,
                        "pdc": movie.metadata.pdc,
                        "timer_name": movie.metadata.timer_name,
                        "timer_duration_seconds": movie.metadata.timer_duration_seconds,
                        "recorded_duration_seconds": movie.metadata.recorded_duration_seconds,
                        "errors": movie.metadata.errors,
                        "total_size_bytes": movie.metadata.total_size_bytes,
                        # The raw log lines are not carried over: nothing reads
                        # them after the scan, and they would multiply the file
                        # size - a decision re-reads the log through log_facts().
                    }
                ),
            }
            for movie in index.movies
        ],
    }


def library_from_payload(payload: object) -> LibraryIndex | None:
    """Rebuild the index from `library_payload`, or None when it is unusable."""
    if not isinstance(payload, dict):
        return None
    raw_movies = payload.get("movies")
    if not isinstance(raw_movies, list):
        return None
    movies: list[MovieFile] = []
    for entry in raw_movies:
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        metadata_raw = entry.get("metadata")
        metadata = None
        if isinstance(metadata_raw, dict):
            metadata = RecordingMetadata(
                event_id=metadata_raw.get("event_id"),
                pdc=metadata_raw.get("pdc"),
                timer_name=str(metadata_raw.get("timer_name") or ""),
                timer_duration_seconds=metadata_raw.get("timer_duration_seconds"),
                recorded_duration_seconds=metadata_raw.get("recorded_duration_seconds"),
                errors=int(metadata_raw.get("errors") or 0),
                total_size_bytes=metadata_raw.get("total_size_bytes"),
                video_log_lines=tuple(metadata_raw.get("video_log_lines") or ()),
                audio_log_lines=tuple(metadata_raw.get("audio_log_lines") or ()),
            )
        movies.append(
            MovieFile(
                path=Path(str(entry["path"])),
                canonical_key=str(entry.get("canonical_key") or ""),
                aliases=tuple(entry.get("aliases") or ()),
                year=entry.get("year"),
                log_status=str(entry.get("log_status") or "unknown"),
                metadata=metadata,
                duration_seconds=entry.get("duration_seconds"),
                width=entry.get("width"),
                height=entry.get("height"),
                audio_codecs=tuple(entry.get("audio_codecs") or ()),
                audio_channels=tuple(entry.get("audio_channels") or ()),
                probe_error=entry.get("probe_error"),
                info_line=entry.get("info_line"),
                txt_duration_minutes=entry.get("txt_duration_minutes"),
                modified=entry.get("modified"),
                nfo_modified=entry.get("nfo_modified"),
                txt_modified=entry.get("txt_modified"),
                log_modified=entry.get("log_modified"),
                sidecar_signature=entry.get("sidecar_signature"),
                sidecars_scanned=bool(entry.get("sidecars_scanned")),
            )
        )
    scanned_at = payload.get("scanned_at")
    try:
        parsed = datetime.fromisoformat(str(scanned_at)) if scanned_at else None
    except ValueError:
        parsed = None
    index = build_index(
        movies,
        scan_errors=tuple(payload.get("scan_errors") or ()),
        scanned_roots=tuple(payload.get("scanned_roots") or ()),
        root_counts=dict(payload.get("root_counts") or {}),
        root_bytes={key: int(value) for key, value in (payload.get("root_bytes") or {}).items()},
        scanned_at=parsed,
    )
    stored_version = payload.get("version")
    if isinstance(stored_version, str) and stored_version:
        index = replace(index, version=stored_version)
    return index


def build_index(
    movies: Sequence[MovieFile],
    *,
    scan_errors: Sequence[str] = (),
    scanned_roots: Sequence[str] = (),
    root_counts: dict[str, int] | None = None,
    root_bytes: dict[str, int] | None = None,
    scanned_at: datetime | None = None,
) -> LibraryIndex:
    """Every lookup table the planner needs, built in one pass.

    Used by the scan and by the restored index: a restart must not answer from
    an empty library, so what the scan produced is written to the state
    directory and rebuilt here.
    """
    confirmed = _confirm_aliases(tuple(movies))
    grouped: dict[str, list[MovieFile]] = {}
    for movie in confirmed:
        if movie.canonical_key:
            grouped.setdefault(movie.canonical_key, []).append(movie)
    by_key = {key: tuple(values) for key, values in grouped.items()}

    name_groups: dict[str, list[MovieFile]] = {}
    for movie in confirmed:
        for key in (movie.canonical_key, *movie.aliases):
            if key:
                name_groups.setdefault(normalize_title(key), []).append(movie)
    by_name = {key: tuple(values) for key, values in name_groups.items()}

    return LibraryIndex(
        movies=confirmed,
        by_canonical_key=by_key,
        scan_errors=tuple(scan_errors),
        scanned_roots=tuple(scanned_roots),
        root_counts=root_counts or {},
        root_bytes=root_bytes or {},
        scanned_at=scanned_at,
        version=library_fingerprint(confirmed),
        by_name_key=by_name,
        by_path={movie.path.as_posix(): movie for movie in confirmed},
    )
