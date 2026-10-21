from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from movie_metadata.metadata import extract_txt_metadata

from .config import LogQualityConfig
from .log_metadata import (
    RecordingMetadata,
    is_multichannel_log,
    log_video_resolution,
    parse_current_log,
)

_MOVIE_INDEX_FORMAT = 2


class ProbeError(RuntimeError):
    """ffprobe failed or returned unusable media metadata."""


@dataclass(frozen=True)
class MediaProbe:
    duration_seconds: float | None
    width: int | None
    height: int | None
    audio_codecs: tuple[str, ...]
    audio_channels: tuple[int, ...]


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
    # Every normalised name key (canonical key and aliases) mapped to the entries
    # that answer to it. Built once so a lookup does not scan the whole library.
    by_name_key: dict[str, tuple[MovieFile, ...]] = field(default_factory=dict)


class MovieIndexCache:
    """Persistent ffprobe/metadata cache invalidated by media or sidecar changes."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS movie_index ("
                "path TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, data TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def __enter__(self) -> MovieIndexCache:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def get(self, path: Path, fingerprint: str) -> MovieFile | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT fingerprint, data FROM movie_index WHERE path = ?",
                (str(path),),
            ).fetchone()
        if row is None or row["fingerprint"] != fingerprint:
            return None
        try:
            return _movie_from_json(json.loads(row["data"]))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None

    def put(self, path: Path, fingerprint: str, movie: MovieFile) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO movie_index(path, fingerprint, data) VALUES (?, ?, ?) "
                "ON CONFLICT(path) DO UPDATE SET fingerprint=excluded.fingerprint, data=excluded.data",
                (str(path), fingerprint, json.dumps(_movie_to_json(movie), ensure_ascii=False)),
            )


def normalize_title(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def probe_file(path: Path, ffprobe: str = "ffprobe", timeout_seconds: int = 30) -> MediaProbe:
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,channels",
        "-of",
        "json",
        str(path),
    ]
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ProbeError(f"ffprobe failed for {path}: {exc}") from exc

    raw_duration = payload.get("format", {}).get("duration")
    try:
        duration = float(raw_duration) if raw_duration is not None else None
    except (TypeError, ValueError):
        duration = None

    video_streams = [
        stream for stream in payload.get("streams", []) if stream.get("codec_type") == "video"
    ]
    # Use the largest video stream when a container has multiple video tracks.
    video = max(
        video_streams,
        key=lambda stream: int(stream.get("width") or 0) * int(stream.get("height") or 0),
        default={},
    )
    audio_streams = [
        stream for stream in payload.get("streams", []) if stream.get("codec_type") == "audio"
    ]
    codecs = tuple(dict.fromkeys(str(stream["codec_name"]) for stream in audio_streams if stream.get("codec_name")))
    channels = tuple(int(stream["channels"]) for stream in audio_streams if stream.get("channels") is not None)
    return MediaProbe(
        duration_seconds=duration,
        width=int(video["width"]) if video.get("width") is not None else None,
        height=int(video["height"]) if video.get("height") is not None else None,
        audio_codecs=codecs,
        audio_channels=channels,
    )


def _read_sidecar_text(path: Path) -> str:
    """Read a DVBMS sidecar.

    DVBMS writes logs in the Windows ANSI code page (cp1252) on some systems and
    in UTF-8 on others. Decoding strictly as UTF-8 aborted the whole library scan
    on a single umlaut, so fall back to cp1252 instead of failing.
    """
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def inspect_movie(
    path: Path,
    ffprobe: str = "ffprobe",
    timeout_seconds: int = 30,
    probe: Callable[[Path], MediaProbe] | None = None,
    log_quality: LogQualityConfig | None = None,
) -> MovieFile:
    # path.stem strips only the final extension. with_suffix() would split at the
    # last dot and mangle names such as "Reisen mit Kreta.de - Hotels".
    stem = path.parent / path.stem
    log_path = path.with_name(path.stem + ".log")
    nfo_path = path.with_name(path.stem + ".nfo")

    current_log: RecordingMetadata | None = None
    log_status = "missing"
    try:
        log_text = _read_sidecar_text(log_path)
    except FileNotFoundError:
        log_text = ""
    except OSError:
        log_text = ""
        log_status = "outdated"
    else:
        current_log = parse_current_log(log_text)
        log_status = "current" if current_log is not None else "outdated"

    extracted = extract_txt_metadata(str(stem)) or {}
    raw_title = extracted.get("title")
    txt_title = raw_title.strip() if isinstance(raw_title, str) else ""
    raw_info_line = extracted.get("info_line") or extracted.get("description_meta_line")
    info_line = raw_info_line.strip() if isinstance(raw_info_line, str) and raw_info_line.strip() else None
    txt_year = _metadata_int(extracted.get("year"))
    txt_duration_minutes = _metadata_int(extracted.get("duration"))
    nfo_title, nfo_original_title, nfo_year = _read_nfo_metadata(nfo_path)
    names = [path.stem]
    yearless_name = re.sub(r"\s+\(((?:19|20)\d{2})\)(?=\s+-\s+)", "", path.stem, count=1)
    if yearless_name != path.stem:
        names.append(yearless_name)
    names.extend([txt_title, nfo_title, nfo_original_title])
    if txt_title and info_line:
        names.append(f"{txt_title} - {info_line}")
    if current_log is not None:
        names.append(current_log.timer_name)
    aliases = tuple(dict.fromkeys(name.strip() for name in names if name and name.strip()))
    canonical_key = normalize_title(txt_title or nfo_title or path.stem)
    year = txt_year or nfo_year

    # The current-format log already names resolution and audio level, so ffprobe
    # only runs for fields the log cannot supply. Files without a current log are
    # forced to a refresh recording before any quality field is consulted.
    settings = log_quality or LogQualityConfig()
    width: int | None = None
    height: int | None = None
    audio_channels: tuple[int, ...] = ()
    duration_seconds: float | None = None
    probe_error: str | None = None
    if current_log is not None:
        resolution = log_video_resolution(current_log.video_log_lines, settings.resolution_pattern)
        if resolution is not None:
            width, height = resolution
        # Same verdict as avior-dedup: the recording start window decides, and
        # multichannel is reported as 6 channels so the existing comparison
        # against EPG [5.1] tags keeps working.
        if log_text.strip():
            audio_channels = (6,) if is_multichannel_log(
                log_text.splitlines(), settings.audio_start_window_seconds
            ) else (2,)

    needs_probe = current_log is None or width is None or not audio_channels
    media_probe = MediaProbe(None, None, None, (), ())
    if needs_probe:
        probe_fn = probe or (lambda item: probe_file(item, ffprobe, timeout_seconds))
        try:
            media_probe = probe_fn(path)
        except ProbeError as exc:
            media_probe = MediaProbe(None, None, None, (), ())
            probe_error = str(exc)
        width = width or media_probe.width
        height = height or media_probe.height
        audio_channels = audio_channels or media_probe.audio_channels
        duration_seconds = media_probe.duration_seconds
    elif current_log.recorded_duration_seconds is not None:
        # Log carries minute precision; exact seconds are not needed for the
        # configured percentage tolerance.
        duration_seconds = float(current_log.recorded_duration_seconds)
    return MovieFile(
        path=path,
        canonical_key=canonical_key,
        aliases=aliases,
        year=year,
        log_status=log_status,
        metadata=current_log,
        duration_seconds=duration_seconds,
        width=width,
        height=height,
        audio_codecs=media_probe.audio_codecs if needs_probe else (),
        audio_channels=audio_channels,
        probe_error=probe_error,
        info_line=info_line,
        txt_duration_minutes=txt_duration_minutes,
    )


def scan_library(
    roots: Sequence[Path],
    cache: MovieIndexCache,
    probe: Callable[[Path], MediaProbe] | None = None,
    log_quality: LogQualityConfig | None = None,
) -> LibraryIndex:
    movies_by_path: dict[str, MovieFile] = {}
    errors: list[str] = []
    scanned_roots: list[str] = []
    for root in roots:
        if not root.is_dir():
            errors.append(f"library root is not accessible: {root}")
            continue
        root_walk_errors: list[str] = []
        def record_walk_error(exc: OSError) -> None:
            message = str(exc)
            errors.append(message)
            root_walk_errors.append(message)

        for directory, dirnames, filenames in os.walk(root, onerror=record_walk_error):
            dirnames.sort(key=str.casefold)
            for filename in filenames:
                path = Path(directory) / filename
                if path.suffix.casefold() != ".mkv":
                    continue
                try:
                    fingerprint = _fingerprint(path)
                    movie = cache.get(path, fingerprint)
                    if movie is None:
                        movie = inspect_movie(path, probe=probe, log_quality=log_quality)
                    if movie.probe_error is None:
                        cache.put(path, fingerprint, movie)
                    if movie.probe_error:
                        errors.append(movie.probe_error)
                    movies_by_path[str(path)] = movie
                except Exception as exc:  # noqa: BLE001 - one bad file must not abort the scan
                    errors.append(f"could not inspect {path}: {type(exc).__name__}: {exc}")
        if not root_walk_errors:
            scanned_roots.append(str(root))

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
        by_name_key=by_name,
    )


def _fingerprint(path: Path) -> str:
    values: list[str] = [f"movie-index-format:{_MOVIE_INDEX_FORMAT}"]
    for file_path in (path, path.with_suffix(".log"), path.with_suffix(".txt"), path.with_suffix(".nfo")):
        try:
            stat = file_path.stat()
            values.append(f"{file_path}:{stat.st_size}:{stat.st_mtime_ns}")
        except FileNotFoundError:
            values.append(f"{file_path}:missing")
    return "\0".join(values)




def _read_nfo_metadata(path: Path) -> tuple[str, str, int | None]:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return "", "", None
    title = _xml_text(root, "title")
    original_title = _xml_text(root, "originaltitle")
    year_text = _xml_text(root, "year")
    try:
        year = int(year_text) if year_text else None
    except ValueError:
        year = None
    return title, original_title, year


def _xml_text(root: ET.Element, name: str) -> str:
    node = root.find(name)
    return node.text.strip() if node is not None and node.text else ""


def _metadata_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None




def _movie_to_json(movie: MovieFile) -> dict[str, object]:
    metadata = None
    if movie.metadata is not None:
        metadata = {
            "event_id": movie.metadata.event_id,
            "pdc": movie.metadata.pdc,
            "timer_name": movie.metadata.timer_name,
            "timer_duration_seconds": movie.metadata.timer_duration_seconds,
            "recorded_duration_seconds": movie.metadata.recorded_duration_seconds,
            "errors": movie.metadata.errors,
            "total_size_bytes": movie.metadata.total_size_bytes,
            "video_log_lines": movie.metadata.video_log_lines,
            "audio_log_lines": movie.metadata.audio_log_lines,
        }
    return {
        "path": str(movie.path),
        "canonical_key": movie.canonical_key,
        "aliases": movie.aliases,
        "year": movie.year,
        "log_status": movie.log_status,
        "metadata": metadata,
        "duration_seconds": movie.duration_seconds,
        "width": movie.width,
        "height": movie.height,
        "audio_codecs": movie.audio_codecs,
        "audio_channels": movie.audio_channels,
        "probe_error": movie.probe_error,
        "info_line": movie.info_line,
        "txt_duration_minutes": movie.txt_duration_minutes,
    }


def _movie_from_json(data: dict[str, object]) -> MovieFile:
    raw_metadata = data["metadata"]
    metadata = None
    if isinstance(raw_metadata, dict):
        metadata = RecordingMetadata(
            event_id=raw_metadata.get("event_id"),
            pdc=raw_metadata.get("pdc"),
            timer_name=str(raw_metadata["timer_name"]),
            timer_duration_seconds=raw_metadata.get("timer_duration_seconds"),
            recorded_duration_seconds=raw_metadata.get("recorded_duration_seconds"),
            errors=int(raw_metadata.get("errors", 0)),
            total_size_bytes=raw_metadata.get("total_size_bytes"),
            video_log_lines=tuple(raw_metadata.get("video_log_lines", ())),
            audio_log_lines=tuple(raw_metadata.get("audio_log_lines", ())),
        )
    return MovieFile(
        path=Path(str(data["path"])),
        canonical_key=str(data["canonical_key"]),
        aliases=tuple(data["aliases"]),
        year=int(data["year"]) if data.get("year") is not None else None,
        log_status=str(data["log_status"]),
        metadata=metadata,
        duration_seconds=float(data["duration_seconds"]) if data.get("duration_seconds") is not None else None,
        width=int(data["width"]) if data.get("width") is not None else None,
        height=int(data["height"]) if data.get("height") is not None else None,
        audio_codecs=tuple(data["audio_codecs"]),
        audio_channels=tuple(int(value) for value in data["audio_channels"]),
        probe_error=str(data["probe_error"]) if data.get("probe_error") else None,
        info_line=str(data["info_line"]) if data.get("info_line") else None,
        txt_duration_minutes=_metadata_int(data.get("txt_duration_minutes")),
    )
