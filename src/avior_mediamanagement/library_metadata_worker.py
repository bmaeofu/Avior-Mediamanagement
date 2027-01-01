"""Background sidecar enrichment for the persistent library metadata index."""

from __future__ import annotations

import re
import asyncio
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path


from .genres import library_genre
from .marks import nfo_tmdb_id
from .library import (
    LibraryIndex,
    MovieFile,
    log_facts_for,
    log_recorded_at,
    sidecar_fields,
    nfo_details,
    nfo_ratings,
    warm_sidecar_cache,
    mark_sidecar_cache_warmed,
    sidecar_cache_warmed,
    sidecar_recorded_at,
    sidecar_series_fields,
)
from .library_metadata import LibraryMetadataIndex
from .probe import MediaFacts, audio_layout

MetadataRow = Mapping[str, object]
MetadataExtractor = Callable[[MovieFile], MetadataRow]




def read_movie_metadata(
    movie: MovieFile,
    *,
    resolution_pattern: str,
    audio_window_seconds: int,
    probe: Callable[[Path], MediaFacts | None] | None = None,
    probe_allowed: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """Extract the existing sidecar and log facts for one scanned video."""
    sidecar_year, sidecar_info, txt_duration = sidecar_fields(movie.path)
    info_line = sidecar_info or movie.info_line
    title, series_field, _episode_field = sidecar_series_fields(movie.path)
    series_name = title or series_field or ""
    series_name_source = "title" if title else "series" if series_field else ""
    facts = log_facts_for(
        movie.path,
        resolution_pattern=resolution_pattern,
        audio_window_seconds=audio_window_seconds,
    )
    resolution = (
        f"{facts.width}x{facts.height}"
        if facts is not None and facts.width and facts.height
        else None
    )
    duration_minutes = (
        round(facts.duration_seconds / 60)
        if facts is not None and facts.duration_seconds and facts.duration_seconds >= 60
        else None
    )
    multichannel = facts.multichannel if facts is not None else None
    audio = None if multichannel is None else ("5.1" if multichannel else "2.0")
    nfo = nfo_details(movie.path)
    nfo_year, nfo_runtime = nfo.year, nfo.runtime
    if nfo_runtime is not None:
        duration_minutes = nfo_runtime
    elif duration_minutes is None:
        duration_minutes = txt_duration
    probed = False
    media: MediaFacts | None = None
    if (
        probe is not None
        and (probe_allowed is None or probe_allowed())
        and (
            resolution is None
            or audio is None
            or duration_minutes is None
            or nfo_runtime is not None
        )
    ):
        probed = True
        media = probe(movie.path)
        if media is not None:
            if resolution is None and media.width and media.height:
                resolution = f"{media.width}x{media.height}"
            if audio is None:
                audio = audio_layout(media.audio_channels)
            if duration_minutes is None and media.duration_seconds:
                probed_minutes = round(media.duration_seconds / 60)
                if probed_minutes >= 1:
                    duration_minutes = probed_minutes
    video_runtime = None
    if media is not None and media.duration_seconds and media.duration_seconds >= 60:
        video_runtime = round(media.duration_seconds / 60)
    ratings = nfo_ratings(movie.path)
    warm_sidecar_cache(movie.path)
    return {
        "path": movie.path.as_posix(),
        "video_mtime": movie.modified,
        "recorded_at": sidecar_recorded_at(movie.path) or log_recorded_at(movie.path),
        # An .nfo written by the shared scraper is authoritative when present;
        # otherwise the year comes from movie_nfo_lib's extract_txt_metadata()
        # (.txt, falling back to .log) and finally from the file name.
        "year": nfo_year or sidecar_year or movie.year,
        "nfo_year": nfo_year,
        "txt_year": sidecar_year,
        "nfo_runtime": nfo_runtime,
        "txt_runtime": txt_duration,
        "video_runtime": video_runtime,
        "video_runtime_scanned": 1,
        "nfo_score": nfo.score,
        "nfo_status": nfo.status,
        "nfo_mtime": movie.nfo_modified,
        "txt_mtime": movie.txt_modified if movie.sidecars_scanned else None,
        "log_mtime": movie.log_modified if movie.sidecars_scanned else None,
        "sidecar_signature": movie.sidecar_signature if movie.sidecars_scanned else None,
        "sidecar_scanned": 1 if movie.sidecars_scanned else 0,
        "year_diff": nfo.year_diff,
        "plot_sim_score": nfo.plot_sim_score,
        "nfo_score_type": nfo.score_type,
        "manual_work_key": nfo.manual_work_key,
        "nfo_detail_scanned": 1,
        "discrepancy_scanned": 1,
        "genre": library_genre(movie.path, movie.path.stem, info_line=info_line or "") or None,
        "info_line": info_line,
        "series_name": series_name,
        "series_name_source": series_name_source,
        "duration_minutes": duration_minutes,
        "resolution": resolution,
        "audio": audio,
        "errors": facts.errors if facts is not None else None,
        "imdb_rating": ratings["imdb_rating"],
        "imdb_votes": ratings["imdb_votes"],
        "tmdb_rating": ratings["tmdb_rating"],
        "tmdb_votes": ratings["tmdb_votes"],
        "tmdb_id": nfo_tmdb_id(movie.path),
        "tmdb_scanned": 1,
        "txt_title": title,
        "txt_series": series_field,
        "txt_scanned": 1,
        # Set when ffprobe was asked (even if it found nothing) or nothing is
        # missing: a file ffprobe cannot read must not be re-probed - and the
        # media array re-woken - on every following scan.
        "probe_scanned": 1
        if probed or (resolution and audio and duration_minutes)
        else 0,
        # Set even when the file has no NFO: the check happened, re-reading
        # would find nothing new.
        "nfo_scanned": 1,
        "year_checked": 1,
        "log_status": (
            "missing" if facts is None else "current" if facts.current_format else "outdated"
        ),
    }


def _legacy_sidecar_added(row: Mapping[str, object], movie: MovieFile) -> bool:
    """Whether an old cache predates a sidecar that now exists.

    The first scan after the upgrade records the baseline timestamp for every
    existing sidecar without reading it. A newly added text or log sidecar must
    still be read once, otherwise an old row keeps its missing metadata forever.
    """
    if movie.txt_modified is not None and not (
        row.get("series_name_source")
        or row.get("txt_title")
        or row.get("txt_series")
    ):
        return True
    if movie.log_modified is not None and row.get("log_status") in (
        None,
        "",
        "missing",
    ):
        return True
    return False


class LibraryMetadataWorker:
    """Serially enrich snapshots in bounded, restart-safe batches."""

    def __init__(
        self,
        index: LibraryMetadataIndex,
        *,
        batch_size: int = 64,
        extractor: MetadataExtractor | None = None,
        resolution_pattern: str = r"(\d{3,4})x(\d{3,4})",
        audio_window_seconds: int = 25,
        probe: Callable[[Path], MediaFacts | None] | None = None,
        probe_allowed: Callable[[], bool] | None = None,
    ) -> None:
        self.index = index
        self.batch_size = max(1, batch_size)
        self._probe = probe
        self._probe_allowed = probe_allowed
        self.extractor = extractor or (
            lambda movie: read_movie_metadata(
                movie,
                resolution_pattern=resolution_pattern,
                audio_window_seconds=audio_window_seconds,
                probe=probe,
                probe_allowed=probe_allowed,
            )
        )
        self.rows: dict[str, dict[str, object]] = {}
        self.lock = threading.RLock()
        self._snapshot: LibraryIndex | None = None
        self._revision = 0
        self._rows_revision = 0
        self._processed = 0
        self._total = 0
        self._warm_processed = 0
        self._warm_total = 0
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._enrichment_requested = False
        self._ready = False
        self._running = False

    @property
    def progress(self) -> tuple[int, int]:
        return self._processed, self._total

    @property
    def rows_revision(self) -> int:
        return self._rows_revision

    @property
    def warm_progress(self) -> tuple[int, int]:
        return self._warm_processed, self._warm_total

    @property
    def complete(self) -> bool:
        return self._processed == self._total

    @property
    def running(self) -> bool:
        return self._running

    @property
    def pending(self) -> bool:
        return self._ready and not self.complete and not self._running

    def restore_library(self, library: LibraryIndex) -> None:
        """Restore matching rows, re-enriching cached rows missing series names."""
        self._snapshot = library
        self._revision += 1
        self._processed = 0
        self._total = len(library.movies)
        self._enrichment_requested = False
        self._ready = False
        if self._wake is not None:
            self._wake.set()


    def set_library(self, library: LibraryIndex) -> None:
        """Queue the newest snapshot for sidecar enrichment."""
        self._snapshot = library
        self._revision += 1
        self._processed = 0
        self._total = len(library.movies)
        self._enrichment_requested = True
        self._ready = False
        if self._wake is not None:
            self._wake.set()
    def start(self) -> None:
        """Start the background task once the application lifespan is active."""
        if self._task is not None:
            return
        self._stopping = False
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())
        if self._snapshot is not None:
            self._wake.set()

    async def stop(self) -> None:
        """Finish the active batch before shutting down the worker."""
        if self._task is None:
            return
        self._stopping = True
        assert self._wake is not None
        self._wake.set()
        await self._task
        self._task = None

    def _replace_rows(self, rows: dict[str, dict[str, object]]) -> None:
        with self.lock:
            self.rows = rows
            self._rows_revision += 1

    def apply_rows(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Merge externally refreshed rows into the in-memory view."""
        self._merge_rows(rows)

    def apply_genre_rows(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Publish genre results only for rows that are still current.

        The genre prefill reads its input rows once and runs for minutes, so
        the library may be rescanned meanwhile. A row only lands while its
        path is part of the published view and its video mtime still matches;
        a replaced or removed file is neither overwritten with old data nor
        re-created, and an unknown path is never added. When nothing matches,
        the view and its rows_revision stay untouched.
        """
        with self.lock:
            changed = False
            for row in rows:
                current = self.rows.get(str(row["path"]))
                if current is None:
                    continue
                if row.get("video_mtime") != current.get("video_mtime"):
                    continue
                current.update(row)
                changed = True
            if changed:
                self._rows_revision += 1

    def invalidate_paths(self, paths: Sequence[str]) -> None:
        """Queue paths whose .nfo changed or disappeared for a fresh read."""
        with self.lock:
            for path in paths:
                row = self.rows.get(path)
                if row is None:
                    continue
                row["nfo_scanned"] = 0
                row["discrepancy_scanned"] = 0
                row["nfo_detail_scanned"] = 0
                row["nfo_recommendation"] = None
                row["nfo_recommendation_key"] = None
                row["manual_work_key"] = None
                row["video_runtime_scanned"] = 0
                row["year_checked"] = 0
            self._rows_revision += 1
        if self._wake is not None:
            self._wake.set()

    def _merge_rows(self, rows: Sequence[Mapping[str, object]]) -> None:
        with self.lock:
            for row in rows:
                path = str(row["path"])
                current = self.rows.get(path)
                # A replacement must not change the identity of a snapshot
                # already being used by a genre job.
                if current is None or (
                    "video_mtime" in row and row["video_mtime"] != current.get("video_mtime")
                ):
                    self.rows[path] = dict(row)
                else:
                    current.update(row)
            self._rows_revision += 1

    def _read_ratings_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        """Read only the .nfo of a batch and update the rating columns."""
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            rows.append(
                {
                    "path": movie.path.as_posix(),
                    "video_mtime": expected_mtime,
                    **nfo_ratings(movie.path),
                    "nfo_scanned": 1,
                }
            )
        if rows:
            self.index.update_ratings_batch(rows)
        return rows

    def _read_tmdb_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        """Read only the TMDB id of a batch and update its column."""
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            rows.append(
                {
                    "path": movie.path.as_posix(),
                    "video_mtime": expected_mtime,
                    "tmdb_id": nfo_tmdb_id(movie.path),
                }
            )
        if rows:
            self.index.update_tmdb_batch(rows)
        return rows

    def _read_txt_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        """Read only the .txt Title/Series of a batch and update their columns."""
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            title, series, _episode = sidecar_series_fields(movie.path)
            rows.append(
                {
                    "path": movie.path.as_posix(),
                    "video_mtime": expected_mtime,
                    "txt_title": title,
                    "txt_series": series,
                }
            )
        if rows:
            self.index.update_txt_batch(rows)
        return rows

    def _read_discrepancy_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        """Read only the .nfo/.txt comparison values of a batch, once.

        The columns arrived after the first cache, so existing rows whose
        enrichments are current would never get them from a full re-read.
        """
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            nfo = nfo_details(movie.path)
            txt_year, _info, txt_duration = sidecar_fields(movie.path)
            rows.append(
                {
                    "path": movie.path.as_posix(),
                    "video_mtime": expected_mtime,
                    "nfo_year": nfo.year,
                    "txt_year": txt_year,
                    "nfo_runtime": nfo.runtime,
                    "txt_runtime": txt_duration,
                    "nfo_score": nfo.score,
                    "nfo_status": nfo.status,
                    "nfo_mtime": movie.nfo_modified,
                    "year_diff": nfo.year_diff,
                    "plot_sim_score": nfo.plot_sim_score,
                    "nfo_score_type": nfo.score_type,
                    "manual_work_key": nfo.manual_work_key,
                }
            )
        if rows:
            self.index.update_discrepancy_batch(rows)
        return rows

    def _read_nfo_batch(self, movies: Sequence[MovieFile]) -> list[dict[str, object]]:
        """Refresh all NFO-derived fields after an NFO modification time changed."""
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            details = nfo_details(movie.path)
            txt_year, _info, _duration = sidecar_fields(movie.path)
            rows.append(
                {
                    "path": movie.path.as_posix(),
                    "video_mtime": expected_mtime,
                    "nfo_mtime": movie.nfo_modified,
                    "txt_mtime": movie.txt_modified if movie.sidecars_scanned else None,
                    "log_mtime": movie.log_modified if movie.sidecars_scanned else None,
                    "sidecar_signature": movie.sidecar_signature if movie.sidecars_scanned else None,
                    "sidecar_scanned": 1 if movie.sidecars_scanned else 0,
                    "nfo_year": details.year,
                    "nfo_runtime": details.runtime,
                    "nfo_score": details.score,
                    "nfo_status": details.status,
                    "year_diff": details.year_diff,
                    "plot_sim_score": details.plot_sim_score,
                    "nfo_score_type": details.score_type,
                    "manual_work_key": details.manual_work_key,
                    "tmdb_id": nfo_tmdb_id(movie.path),
                    "tmdb_scanned": 1,
                    "year": details.year or txt_year or movie.year,
                    "nfo_recommendation": None,
                    "nfo_recommendation_key": None,
                    "nfo_scanned": 1,
                    "nfo_detail_scanned": 1,
                    "discrepancy_scanned": 1,
                    "year_checked": 1,
                    **nfo_ratings(movie.path),
                }
            )
        if rows:
            self.index.update_nfo_fields(rows)
            sidecar_rows = [row for row in rows if row.get("sidecar_scanned")]
            if sidecar_rows:
                self.index.update_sidecar_batch(sidecar_rows)
        return rows

    def _read_video_runtime_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        """Probe the real video runtime for rows that have an NFO runtime."""
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            nfo_runtime = nfo_details(movie.path).runtime
            video_runtime = None
            if (
                nfo_runtime is not None
                and self._probe is not None
                and (self._probe_allowed is None or self._probe_allowed())
            ):
                media = self._probe(movie.path)
                if media is not None and media.duration_seconds and media.duration_seconds >= 60:
                    video_runtime = round(media.duration_seconds / 60)
            rows.append(
                {
                    "path": movie.path.as_posix(),
                    "video_mtime": expected_mtime,
                    "video_runtime": video_runtime,
                }
            )
        if rows:
            self.index.update_video_runtime_batch(rows)
        return rows

    def _read_warm_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        """Cache the .txt/.log beside a batch of movies (one-time warm pass)."""
        for movie in movies:
            warm_sidecar_cache(movie.path)
        return [{"path": movie.path.as_posix()} for movie in movies]

    def _read_and_store_batch(
        self, movies: Sequence[MovieFile]
    ) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for movie in movies:
            expected_mtime = movie.modified
            if expected_mtime is None:
                continue
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            row = dict(self.extractor(movie))
            row.setdefault("series_name", "")
            row.setdefault("series_name_source", "")
            # An extractor that returned at all checked the NFO; only rows from
            # an older cache (column NULL) must be read once more.
            row.setdefault("nfo_scanned", 1)
            row.setdefault("nfo_detail_scanned", 1)
            row.setdefault("discrepancy_scanned", 1)
            row.setdefault("txt_mtime", movie.txt_modified if movie.sidecars_scanned else None)
            row.setdefault("log_mtime", movie.log_modified if movie.sidecars_scanned else None)
            row.setdefault(
                "sidecar_signature",
                movie.sidecar_signature if movie.sidecars_scanned else None,
            )
            row.setdefault("sidecar_scanned", 1 if movie.sidecars_scanned else 0)
            try:
                if movie.path.stat().st_mtime != expected_mtime:
                    continue
            except OSError:
                continue
            row["path"] = movie.path.as_posix()
            row["video_mtime"] = expected_mtime
            rows.append(row)
        if rows:
            self.index.upsert_batch(rows)
        return rows

    async def _run(self) -> None:
        assert self._wake is not None
        while True:
            await self._wake.wait()
            self._wake.clear()
            if self._stopping:
                return
            while not self._stopping and self._snapshot is not None:
                library = self._snapshot
                revision = self._revision
                movies = library.movies
                paths = [movie.path.as_posix() for movie in movies]
                movies_by_path = {movie.path.as_posix(): movie for movie in movies}
                nfo_modified = {
                    movie.path.as_posix(): movie.nfo_modified for movie in movies
                }
                pairs = [
                    (movie.path.as_posix(), movie.modified)
                    for movie in movies
                    if movie.modified is not None
                ]
                saved = await asyncio.to_thread(self.index.get_many, pairs)
                if self._stopping:
                    return
                if revision != self._revision:
                    continue
                nfo_changed = {
                    path
                    for path, row in saved.items()
                    if row.get("nfo_mtime") != nfo_modified.get(path)
                }
                sidecar_changed: set[str] = set()
                sidecar_baseline: list[dict[str, object]] = []
                for path, row in saved.items():
                    movie = movies_by_path.get(path)
                    if movie is None or not movie.sidecars_scanned:
                        continue
                    baseline = {
                        "path": path,
                        "video_mtime": movie.modified,
                        "txt_mtime": movie.txt_modified,
                        "log_mtime": movie.log_modified,
                        "sidecar_signature": movie.sidecar_signature,
                    }
                    if path in nfo_changed:
                        # The NFO pass also stores the current sidecar values.
                        continue
                    if not row.get("sidecar_scanned"):
                        if _legacy_sidecar_added(row, movie):
                            sidecar_changed.add(path)
                        else:
                            sidecar_baseline.append(baseline)
                    elif (
                        row.get("txt_mtime") != movie.txt_modified
                        or row.get("log_mtime") != movie.log_modified
                    ):
                        sidecar_changed.add(path)
                    elif row.get("sidecar_signature") != movie.sidecar_signature:
                        # Only a plot/artwork/other sidecar changed. Record the
                        # new fingerprint; no log or video needs to be read.
                        sidecar_baseline.append(baseline)
                if sidecar_baseline:
                    await asyncio.to_thread(
                        self.index.update_sidecar_batch, sidecar_baseline
                    )
                    if self._stopping:
                        return
                    if revision != self._revision:
                        continue
                    for item in sidecar_baseline:
                        row = saved.get(str(item["path"]))
                        if row is not None:
                            row.update(
                                txt_mtime=item["txt_mtime"],
                                log_mtime=item["log_mtime"],
                                sidecar_signature=item["sidecar_signature"],
                                sidecar_scanned=1,
                            )
                missing_series = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is None
                }
                # The rating columns and nfo_scanned arrived after the first
                # cache. Rows whose other fields are current need only their
                # .nfo read, not a log parse; the rest are fully re-enriched.
                ratings_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and not row.get("nfo_scanned")
                    and path not in nfo_changed
                }
                # The TMDB id column arrived after the first cache: rows that
                # are otherwise current need only that one `.nfo` read, once.
                tmdb_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and not row.get("tmdb_scanned")
                    and path not in nfo_changed
                }
                txt_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and not row.get("txt_scanned")
                }
                # The .nfo/.txt comparison columns arrived after the first
                # cache: rows that are otherwise current need only those five
                # values, read once, not a log parse.
                discrepancy_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and not row.get("discrepancy_scanned")
                    and path not in nfo_changed
                }
                nfo_detail_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and row.get("discrepancy_scanned")
                    and not row.get("nfo_detail_scanned")
                    and path not in nfo_changed
                }
                nfo_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and path in nfo_changed
                }
                video_runtime_only = {
                    path
                    for path, row in saved.items()
                    if row.get("series_name_source") is not None
                    and not row.get("video_runtime_scanned")
                }
                probe_missing = {
                    path
                    for path, row in saved.items()
                    if row.get("log_status") == "missing"
                    and not row.get("probe_scanned")
                    and (
                        row.get("resolution") is None
                        or row.get("audio") is None
                        or row.get("duration_minutes") is None
                    )
                }
                title_year_suspect = set()
                for path, row in saved.items():
                    if row.get("year_checked"):
                        continue
                    stored_year = row.get("year")
                    if not isinstance(stored_year, int):
                        continue
                    stem = Path(path).stem
                    if f"({stored_year})" in stem:
                        continue
                    if re.search(rf"(?<!\d){stored_year}(?!\d)", stem):
                        title_year_suspect.add(path)
                needs_read = (
                    missing_series
                    | ratings_only
                    | tmdb_only
                    | txt_only
                    | discrepancy_only
                    | nfo_detail_only
                    | nfo_only
                    | video_runtime_only
                    | sidecar_changed
                    | (probe_missing if self._enrichment_requested else set())
                    | (title_year_suspect if self._enrichment_requested else set())
                )
                await asyncio.to_thread(self._replace_rows, saved)
                self._processed = len(saved) - len(needs_read)
                self._ready = True
                if self._enrichment_requested:
                    pending = [
                        movie
                        for movie in movies
                        if movie.modified is not None
                        and (
                            movie.path.as_posix() not in saved
                            or movie.path.as_posix() in missing_series
                            or movie.path.as_posix() in probe_missing
                            or movie.path.as_posix() in title_year_suspect
                        )
                    ]
                elif missing_series:
                    # The cache predates title-first identity; only re-read cached paths.
                    pending = [
                        movie
                        for movie in movies
                        if movie.modified is not None
                        and movie.path.as_posix() in missing_series
                    ]
                else:
                    pending = []
                pending_paths = {movie.path.as_posix() for movie in pending}
                if sidecar_changed - pending_paths:
                    pending.extend(
                        movie
                        for movie in movies
                        if movie.modified is not None
                        and movie.path.as_posix() in sidecar_changed - pending_paths
                    )
                    pending_paths.update(
                        movie.path.as_posix() for movie in pending
                    )
                ratings_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in ratings_only
                    and movie.path.as_posix() not in pending_paths
                ]
                tmdb_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in tmdb_only
                    and movie.path.as_posix() not in pending_paths
                ]
                txt_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in txt_only
                    and movie.path.as_posix() not in pending_paths
                ]
                nfo_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in nfo_only
                    and movie.path.as_posix() not in pending_paths
                ]
                discrepancy_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in discrepancy_only
                    and movie.path.as_posix() not in pending_paths
                ]
                nfo_detail_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in nfo_detail_only
                    and movie.path.as_posix() not in pending_paths
                ]
                video_runtime_pending = [
                    movie
                    for movie in movies
                    if movie.modified is not None
                    and movie.path.as_posix() in video_runtime_only
                    and movie.path.as_posix() not in pending_paths
                ]
                warm_pending: list[MovieFile] = (
                    [] if sidecar_cache_warmed() else list(movies)
                )
                self._warm_total = len(warm_pending)
                self._warm_processed = 0
                if not pending and not nfo_pending and not ratings_pending and not tmdb_pending and not txt_pending and not discrepancy_pending and not nfo_detail_pending and not video_runtime_pending and not warm_pending:
                    break
                progressed = False
                self._running = bool(pending or nfo_pending or ratings_pending or tmdb_pending or txt_pending or discrepancy_pending or nfo_detail_pending or video_runtime_pending or warm_pending)
                try:
                    for start in range(0, len(pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_and_store_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += len(rows)
                            progressed = True
                    for start in range(0, len(nfo_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = nfo_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_nfo_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += sum(
                                1
                                for row in rows
                                if row["path"] not in txt_only
                                and row["path"] not in video_runtime_only
                            )
                            progressed = True
                    for start in range(0, len(ratings_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = ratings_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_ratings_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += len(rows)
                            progressed = True
                    for start in range(0, len(tmdb_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = tmdb_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_tmdb_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += sum(
                                1 for row in rows if row["path"] not in ratings_only
                            )
                            progressed = True
                    for start in range(0, len(txt_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = txt_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_txt_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += sum(
                                1
                                for row in rows
                                if row["path"] not in ratings_only
                                and row["path"] not in tmdb_only
                            )
                            progressed = True
                    for start in range(0, len(discrepancy_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = discrepancy_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_discrepancy_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += sum(
                                1
                                for row in rows
                                if row["path"] not in ratings_only
                                and row["path"] not in tmdb_only
                                and row["path"] not in txt_only
                                and row["path"] not in nfo_only
                            )
                            progressed = True
                    for start in range(0, len(nfo_detail_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = nfo_detail_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_discrepancy_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += sum(
                                1
                                for row in rows
                                if row["path"] not in ratings_only
                                and row["path"] not in tmdb_only
                                and row["path"] not in txt_only
                                and row["path"] not in discrepancy_only
                            )
                            progressed = True
                    for start in range(0, len(video_runtime_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            break
                        batch = video_runtime_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_video_runtime_batch, batch)
                        if revision != self._revision:
                            break
                        if rows:
                            await asyncio.to_thread(self._merge_rows, rows)
                            self._processed += sum(
                                1
                                for row in rows
                                if row["path"] not in ratings_only
                                and row["path"] not in tmdb_only
                                and row["path"] not in txt_only
                                and row["path"] not in discrepancy_only
                                and row["path"] not in nfo_detail_only
                            )
                            progressed = True
                    warm_complete = True
                    for start in range(0, len(warm_pending), self.batch_size):
                        if self._stopping or revision != self._revision:
                            warm_complete = False
                            break
                        batch = warm_pending[start : start + self.batch_size]
                        rows = await asyncio.to_thread(self._read_warm_batch, batch)
                        if revision != self._revision:
                            warm_complete = False
                            break
                        if rows:
                            self._warm_processed += len(rows)
                            progressed = True
                    if (
                        warm_pending
                        and warm_complete
                        and not self._stopping
                        and revision == self._revision
                    ):
                        await asyncio.to_thread(mark_sidecar_cache_warmed)
                finally:
                    self._running = False
                if self._stopping:
                    return
                if revision != self._revision:
                    continue
                if self._processed == self._total:
                    await asyncio.to_thread(self.index.remove_missing, paths)
                    if revision != self._revision:
                        continue
                    break
                elif not progressed:
                    # A file changed or became inaccessible after the snapshot.
                    # Leave it pending until a new full scan supplies its mtime.
                    break
                else:
                    # Every row in this snapshot was attempted; failures remain
                    # visibly incomplete so the worker stops spinning on a bad share path.
                    break


__all__ = ["LibraryMetadataWorker", "read_movie_metadata"]
