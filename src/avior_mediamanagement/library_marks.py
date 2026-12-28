"""Work-key resolution shared by the library, overview, assistants and chat."""

import logging
from collections.abc import Mapping, Sequence

from fastapi import HTTPException


def resolved_marks_by_path(
    service, mark_user: str, items: Sequence[tuple[str, float | None]], *,
    works_by_path: Mapping[str, Mapping[str, object]] | None = None,
) -> tuple[dict[str, str | None], dict[str, float | None]] | None:
    """The account's stated status and own rating per path, one shared batch.

    Library, overview, chat and the series catalog all resolve marks the same
    way: the mark keys of every recording are built in one metadata query (no
    per-file stat) and resolved through the alias table in one read, so a
    work marked under a name key or an alias matches exactly like one marked
    by TMDB id. Each item pairs a path with the file mtime the index holds.

    Returns ``(status_by_path, rating_by_path)``; ``None`` when the marks
    store or the key resolution failed. The caller must not read ``None`` as
    "nothing is marked" - a not-seen filter would then report every title,
    the seen ones included.
    """
    logger = logging.getLogger(__name__)
    try:
        stated = service.media_marks.statuses_by_work_key(mark_user)
        rated = service.media_marks.ratings_by_work_key(mark_user)
    except Exception:  # noqa: BLE001 - a DB hiccup must not 500 the listing
        logger.exception("mark rows could not be read")
        return None
    try:
        candidate_lists = (
            service.mark_keys_many(items) if works_by_path is None
            else service.mark_keys_many(items, works_by_path=works_by_path)
        )
        resolved = service.media_marks.resolve_many(mark_user, candidate_lists)
    except Exception:  # noqa: BLE001 - a DB hiccup must not 500 the listing
        logger.exception("mark keys could not be resolved")
        return None
    paths = [path for path, _modified in items]
    status_by_path = {
        path: stated.get(work_key)
        for path, work_key in zip(paths, resolved, strict=True)
    }
    rating_by_path = {
        path: rated.get(work_key)
        for path, work_key in zip(paths, resolved, strict=True)
    }
    return status_by_path, rating_by_path


def library_mark_filters(service, movies, username, status, minimum, maximum, *, resolved=None):
    """Use the same resolved work as the displayed mark, including aliases."""
    if not username or (not status and minimum is None and maximum is None):
        return {}
    if resolved is None:
        resolved = resolved_marks_by_path(
            service, username, [(movie.path.as_posix(), movie.modified) for movie in movies]
        )
    if resolved is None:
        raise HTTPException(status_code=503, detail="Persönliche Markierungen nicht verfügbar")
    statuses, ratings = resolved
    filters = {"status_of_path": statuses.get, "mark_status": status, "not_seen": status == "not_seen"}
    if status == "neu":
        filters.update(
            mark_status_ids=frozenset(service.works.all_ids()),
            tmdb_of=service.works.tmdb_for,
            new_days=service.config.media.new_window_days,
        )
    if minimum is not None or maximum is not None:
        low = minimum if minimum is not None else 1
        high = maximum if maximum is not None else 5
        filters["rating_of_path"] = lambda path: (
            (rating := ratings.get(path)) is not None and low <= rating <= high
        )
    return filters


def series_status_maps(
    service, username: str, base, tmdb_by_path: Mapping[str, int], *, resolved=None
) -> tuple[dict[str, str | None], dict[str, str | None], dict[str, float | None]]:
    """Per-path statuses, per-series statuses and per-series user ratings.

    Episodes are often marked under a name work key without a TMDB id
    (marking a whole series writes those), so statuses are read by resolved
    work key, not by TMDB id alone. One status per series: the most frequent
    stated status of its episodes (ties by status order), else "neu" when
    the series has film-database works but none is classified yet.

    A recording whose mark keys cannot be built (unreadable sidecar, changed
    file) contributes no status instead of failing the whole catalog listing.
    The user rating of a series is the median of its episodes' own ratings.
    """
    classified_ids = frozenset(service.media_marks.ids_with_any_status(username))
    if resolved is None:
        library = service.last_library
        movies = library.movies if library is not None else ()
        modified_by_path = {movie.path.as_posix(): movie.modified for movie in movies}
        resolved = resolved_marks_by_path(
            service, username, [
                (record.path, modified_by_path.get(record.path))
                for row in base.rows
                for record in base.members.get(str(row["key"]), ())
            ]
        )
        if resolved is None:
            raise RuntimeError("mark resolution failed")
    status_by_path, rating_by_path = resolved
    status_rank = {
        status: rank
        for rank, status in enumerate(("neu", "schauen", "gesehen", "kein_interesse"))
    }
    series_statuses: dict[str, str | None] = {}
    series_user_ratings: dict[str, float | None] = {}
    for row in base.rows:
        records = base.members.get(str(row["key"]), ())
        own_ratings = sorted(
            value
            for record in records
            if (value := rating_by_path.get(record.path)) is not None
        )
        if own_ratings:
            middle = len(own_ratings) // 2
            series_user_ratings[str(row["key"])] = (
                float(own_ratings[middle])
                if len(own_ratings) % 2
                else (own_ratings[middle - 1] + own_ratings[middle]) / 2.0
            )
        else:
            series_user_ratings[str(row["key"])] = None
        explicit = [
            value
            for record in records
            if (value := status_by_path.get(record.path)) is not None
        ]
        if explicit:
            counts: dict[str, int] = {}
            for value in explicit:
                counts[value] = counts.get(value, 0) + 1
            series_statuses[str(row["key"])] = max(
                counts,
                key=lambda value: (
                    counts[value],
                    -status_rank.get(value, len(status_rank)),
                ),
            )
        elif any(
            (tmdb_id := tmdb_by_path.get(record.path)) is not None
            and tmdb_id not in classified_ids
            for record in records
        ):
            series_statuses[str(row["key"])] = "neu"
        else:
            series_statuses[str(row["key"])] = None
    return status_by_path, series_statuses, series_user_ratings
