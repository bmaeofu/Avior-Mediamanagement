"""Grounded genre fill for the Media Library, in source order."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from .content_genres import (
    BUCKET_TO_CANONICAL,
    canonical_from_raw,
    values_from_stored,
)
from .library import nfo_genres
from .procedures import series_catalog_base


def grounded_genres(
    movies: Iterable[object],
    metadata_rows: Mapping[str, Mapping[str, object]],
    works_genres: Mapping[str, str],
    series_tv_genres: Mapping[str, Sequence[str]],
    *,
    episode_patterns: Sequence[object] = (),
) -> dict[str, tuple[list[str], str]]:
    """Canonical genres per path, with the source that decided them.

    Order per recording: film DB, then a clear EPG bucket, then a high-score
    `.nfo` (nfo_score >= 12). Order per series: TMDB's series genres, then one
    grounded episode (film DB/TMDB/NFO) for its siblings. Existing
    filmdb/tmdb verdicts are never replaced by a weaker source.
    """
    verdicts: dict[str, tuple[list[str], str]] = {}
    for movie in movies:
        path = movie.path.as_posix()
        raw = works_genres.get(path)
        if raw:
            values = canonical_from_raw(values_from_stored(raw))
            if values:
                verdicts[path] = (values, "filmdb")
        row = metadata_rows.get(path) or {}
        score = row.get("nfo_score")
        if path not in verdicts and isinstance(score, (int, float)) and score >= 12:
            values = canonical_from_raw(nfo_genres(movie.path))
            if values:
                verdicts[path] = (values, "nfo")
        bucket = str(row.get("genre") or "").casefold()
        if path not in verdicts and bucket in BUCKET_TO_CANONICAL:
            verdicts[path] = ([BUCKET_TO_CANONICAL[bucket]], "epg")

    catalog = series_catalog_base(movies, episode_patterns, metadata_rows)
    for key, records in catalog.members.items():
        paths = [record.path for record in records]
        values = canonical_from_raw(series_tv_genres.get(key) or ())
        if values:
            for path in paths:
                if path not in verdicts:
                    verdicts[path] = (list(values), "tmdb")
        grounded = next(
            (
                verdicts[path]
                for path in paths
                if verdicts.get(path, (None, None))[1] in {"filmdb", "tmdb"}
            ),
            None,
        )
        if grounded is None:
            grounded = next(
                (
                    verdicts[path]
                    for path in paths
                    if verdicts.get(path, (None, None))[1] == "nfo"
                ),
                None,
            )
        if grounded is not None:
            series_values, _source = grounded
            for path in paths:
                # A grounded episode of the series beats a coarse EPG bucket;
                # it never replaces another filmdb/tmdb verdict.
                if path not in verdicts or verdicts[path][1] == "epg":
                    verdicts[path] = (list(series_values), "sibling")
    return verdicts
