"""Read-only chat procedures over a lazy, per-turn snapshot."""

from __future__ import annotations

import asyncio
import json
import re
from collections import ChainMap, Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from . import dataquery, mediathek_taxonomy
from . import procedures as procedures_module
from .auth import ROLE_RO, User
from .domain import EpgEvent
from .library import MovieFile
from .library_marks import library_mark_filters, resolved_marks_by_path, series_status_maps
from .media_marks import STATUSES as MOVIE_STATUSES
from .mediathek import MediathekError
from .rules import canonical_movie_key, include_key, series_key


def recommend_films_entries(
    movies: Iterable[MovieFile], works_by_path: Mapping[str, Mapping[str, object]]
) -> list[dict[str, object]]:
    """The chat's film rows: identity and rating from one works scan.

    `works_by_path` is the Works.path_ratings() map, so the caller reads the
    works table once for every movie instead of twice per movie.
    """
    return [
        {
            "title": movie.aliases[0] if movie.aliases else movie.path.stem,
            "year": movie.year,
            "path": movie.path.as_posix(),
            "tmdb_id": work.get("tmdb_id"),
            "imdb_rating": work.get("imdb_rating"),
            "imdb_votes": work.get("imdb_votes"),
        }
        for movie in movies
        for work in (works_by_path.get(movie.path.as_posix(), {}),)
    ]


_FILM_DB_TEXT_FILTERS = (
    "q",
    "text",
    "genre",
    "land",
    "regisseur",
    "schauspieler",
    "jahr",
    "jahr_min",
    "jahr_max",
    "tmdb_min",
    "tmdb_max",
    "imdb_min",
    "imdb_max",
    "imdb_stimmen_min",
    "imdb_stimmen_max",
    "rating_min",
    "rating_max",
    "status",
    "medientyp",
    "runtime_min",
    "runtime_max",
    "fehlt",
    "sort",
)
_FILM_DB_SORTS = frozenset(
    {
        "zuletzt_hinzugefuegt",
        "titel",
        "jahr",
        "bewertung",
        "tmdb_bewertung",
        "imdb_bewertung",
        "imdb_stimmen_aufsteigend",
        "imdb_stimmen_absteigend",
        "laufzeit_aufsteigend",
        "laufzeit_absteigend",
    }
)


def _film_db_query_params(arguments: Mapping[str, object]) -> list[tuple[str, str]]:
    """Map the film-database tool arguments to its collection query parameters."""
    params: list[tuple[str, str]] = []
    for key in _FILM_DB_TEXT_FILTERS:
        value = arguments.get(key)
        if value is None:
            continue
        if (
            key in {"jahr", "jahr_min", "jahr_max", "rating_min", "rating_max", "runtime_min", "runtime_max",
                    "tmdb_min", "tmdb_max", "imdb_min", "imdb_max", "imdb_stimmen_min", "imdb_stimmen_max"}
            and isinstance(value, float)
            and value.is_integer()
        ):
            text = str(int(value))
        else:
            text = str(value).strip()
        if not text:
            continue
        params.append((key, text))
    return params


def _film_db_rows(
    raw_rows: Sequence[object],
    marks: Mapping[int, Mapping[str, object]],
) -> list[dict[str, object]]:
    """Compact film-database rows for the chat, with the account's marks."""
    rows: list[dict[str, object]] = []
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        tmdb_id = raw.get("tmdb_id")
        mark = marks.get(tmdb_id) if isinstance(tmdb_id, int) else None
        cast: list[str] = []
        raw_cast = raw.get("cast")
        if isinstance(raw_cast, Sequence):
            for member in raw_cast:
                if isinstance(member, Mapping) and member.get("name"):
                    cast.append(str(member["name"]))
        rows.append(
            {
                "tmdb_id": tmdb_id,
                "title": raw.get("titel"),
                "year": raw.get("jahr"),
                "media_type": raw.get("medientyp"),
                "genres": raw.get("genres") or [],
                "countries": raw.get("land") or [],
                "directors": raw.get("regisseure") or [],
                "cast": cast[:12],
                "runtime_minutes": raw.get("laufzeit_minuten"),
                "tmdb_rating": raw.get("tmdb_bewertung"),
                "imdb_rating": raw.get("imdb_bewertung"),
                "imdb_votes": raw.get("imdb_stimmen"),
                "my_rating": (mark or {}).get("rating"),
                "my_status": (mark or {}).get("status"),
            }
        )
    return rows


def make_dispatch(service, auth, *, all_timer_rows, run_mediathek_search, movie_db_client, movie_db_marks_filter,
                  pending_library_matches):
    async def run_chat_tool(
        name: str,
        arguments: dict[str, object],
        username: str | None = None,
        user: User | None = None,
        *,
        turn_cache: dict | None = None,
    ) -> dict[str, object]:
        """Run one procedure for the chat, with the service's own data."""
        now = datetime.now(ZoneInfo(service.config.timer.timezone))
        today = now.date()
        cache = turn_cache if turn_cache is not None else {}

        async def once(key, load, *args):
            # Store the task before awaiting it: concurrent tools share one
            # snapshot, and personal data never leaves this account's turn.
            scoped = ("chat-data", username, key)
            if scoped not in cache:
                cache[scoped] = asyncio.create_task(load(*args))
            return await cache[scoped]

        def load_movies():
            library = service.last_library
            indexed = library.movies if library is not None else ()
            pool = service.pending_movies()
            return tuple(indexed) + tuple(pool) if pool else indexed

        async def recordings():
            return await once("movies", asyncio.to_thread, load_movies)

        async def recording_metadata(*, quality: bool = False):
            """The metadata index plus rows for the recording drive.

            The index covers only the library. Without rows of their own, pool
            recordings dropped out of every date, genre, audio and resolution
            filter. Logs are read only for a question about audio or resolution.
            """
            pool = [movie for movie in await recordings() if movie.log_status == "pending"]
            return await once(("pool-metadata", quality), asyncio.to_thread, load_pool_rows, pool, quality)

        def load_pool_rows(pool: Sequence[MovieFile], quality: bool):
            worker_rows = service.library_metadata_worker.rows
            if not pool:
                return worker_rows
            library = service.last_library
            heads = {movie.path: series_head(movie) for movie in pool}
            wanted = {head for head in heads.values() if head}
            series_genres: dict[str, Counter] = {}
            for movie in indexed_movies():
                head = movie.path.stem.partition(" - ")[0].strip().casefold()
                if head in wanted and (row := worker_rows.get(movie.path.as_posix())):
                    if row.get("content_genres"):
                        series_genres.setdefault(head, Counter())[row["content_genres"]] += 1
            buckets = service.series_genres()
            rows = {}
            for movie in pool:
                head = heads[movie.path]
                copies = pending_library_matches(movie, library)
                genres = next(
                    (value for path in sorted(copies)
                     if (value := (worker_rows.get(path) or {}).get("content_genres"))),
                    None,
                )
                if genres is None and head in series_genres:
                    genres = series_genres[head].most_common(1)[0][0]
                rows[movie.path.as_posix()] = {
                    "video_mtime": movie.modified,
                    "recorded_at": movie.recorded_at,
                    "info_line": movie.info_line,
                    "series_name": movie.sidecar_title if ": " in (movie.sidecar_title or "") else None,
                    "genre": buckets.get(head),
                    "content_genres": genres,
                    **(pool_quality(movie.path) if quality else {}),
                }
            return ChainMap(rows, worker_rows)

        def series_head(movie) -> str:
            title = movie.sidecar_title or ""
            if ": " not in title:
                title = (movie.search_name or movie.path.stem).replace(" - ", ": ", 1)
            return title.partition(": ")[0].strip().casefold() if ": " in title else ""

        def pool_quality(path) -> dict[str, object]:
            facts = service.log_facts(path)
            if facts is None:
                return {}
            return {
                "resolution": f"{facts.width}x{facts.height}" if facts.width and facts.height else None,
                "audio": None if facts.multichannel is None else ("5.1" if facts.multichannel else "2.0"),
            }

        def title_query(value: object) -> str:
            # "Tatort: Titel" - no file name holds that colon. Search prefixes
            # such as path: carry their value without a space and stay as they are.
            return re.sub(r":\s+", " ", str(value or ""))

        def indexed_movies():
            library = service.last_library
            return library.movies if library is not None else ()

        async def works():
            return await once("works", asyncio.to_thread, service.works.path_ratings)

        async def personal(movies):
            if not username:
                return {}, {}

            works_by_path = await works()

            def resolve():
                return resolved_marks_by_path(
                    service, username, [(movie.path.as_posix(), movie.modified) for movie in movies],
                    works_by_path=works_by_path,
                )

            return await once("marks", asyncio.to_thread, resolve)

        def catalog(movies):
            worker = service.library_metadata_worker
            with worker.lock:
                return procedures_module.series_catalog_base(
                    movies, service.config.series.episode_patterns, worker.rows, read_sidecars=False
                )

        marks_error = "Persönliche Markierungen nicht verfügbar"
        # Reject undocumented procedure arguments explicitly so an unknown
        # filter (for example a title filter the procedure does not support)
        # does not silently vanish and return an empty timer list.
        known = {
            parameter["name"]
            for entry in procedures_module.PROCEDURES
            if entry["name"] == name
            for parameter in entry["parameters"]
        }
        if name == "library_search":
            known.update(("exact_title", "count_movies"))
        elif name == "planned_recordings":
            known.update(("active_only", "upcoming_only"))
        ignored = sorted(str(key) for key in arguments if known and key not in known)

        def number(value: object, default: int) -> int:
            """A number the model sent, or the default - "abc" must not raise."""
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return default

        def decimal(value: object, default: float) -> float:
            """A decimal the model sent; "7" and "7,5" both arrive as text."""
            try:
                return float(str(value).strip().replace(",", "."))
            except (TypeError, ValueError):
                return default

        def optional_text(key: str) -> str | None:
            value = arguments.get(key)
            if value is None:
                return None
            text = str(value).strip()
            return text or None

        def optional_int(key: str) -> int | None:
            value = arguments.get(key)
            if value is None or str(value).strip() == "":
                return None
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return None

        def optional_float(key: str) -> float | None:
            value = arguments.get(key)
            if value is None or str(value).strip() == "":
                return None
            try:
                return float(str(value).strip().replace(",", "."))
            except (TypeError, ValueError):
                return None

        def service_status():
            state = service.status()
            estimate = service.cycle_estimate()
            delay = service.next_run_delay()
            return {
                "last_cycle": {
                    "at": state["last_run_at"],
                    "status": state["status"],
                    "seconds": estimate["seconds"],
                    "timers_added": state["timers_added"],
                    "timers_deleted": state["timers_deleted"],
                    "timers_skipped": state["timers_skipped"],
                },
                "epg": {
                    "refreshed_at": state["epg_refreshed_at"],
                    "events": state["epg_stored_events"],
                    "refresh_interval_hours": round(
                        service.config.epg.refresh_interval_seconds / 3600, 1
                    ),
                },
                "library": {
                    "scanned_at": state["library_scanned_at"],
                    "movies": state["library_movies"],
                },
                "timers": {"managed": len(service.registry.load_managed_timers())},
                "next_run": {
                    "at": (
                        datetime.now(ZoneInfo(service.config.timer.timezone))
                        + timedelta(seconds=delay)
                    ).isoformat(timespec="minutes"),
                    "schedule_at": (
                        service.config.timer.schedule_at.isoformat(timespec="minutes")
                        if service.config.timer.schedule_at
                        else None
                    ),
                },
                "freshness": state["freshness"],
                "last_error": state["last_error"],
            }

        if name == "service_status":
            return await asyncio.to_thread(service_status)
        if name == "offer_reconcile":
            return await asyncio.to_thread(lambda: {
                "estimate": service.cycle_estimate(),
                "freshness": service.freshness(),
                "note": "Nothing was started. The interface shows a button for the operator.",
            })
        if name == "series_episodes":
            metadata_worker = service.library_metadata_worker
            order = optional_text("order") or "inventory"
            if order not in {"inventory", "first_aired", "first_aired_owned", "recorded", "number"}:
                return {"error": "Unbekannte Sortierung der Serienfolgen."}
            timer_rows = await once("timers", all_timer_rows) if order == "inventory" else []
            movies = indexed_movies() if order.startswith("first_aired") else await recordings()
            metadata = metadata_worker.rows if order.startswith("first_aired") else await recording_metadata()
            series_name = str(arguments.get("name") or "").strip()
            patterns = service.config.series.episode_patterns
            catalog_key = series_key(series_name, patterns)

            def load_guide():
                catalog = service.series_catalog
                current = catalog.get(catalog_key)
                if order in {"first_aired", "first_aired_owned", "number"} and (
                    current is None or current.needs_refresh
                ):
                    catalog.ensure(catalog_key, series_name)
                    current = catalog.get(catalog_key)
                return current

            guide = await once(("guide", catalog_key, order), asyncio.to_thread, load_guide)
            if order.startswith("first_aired") and (guide is None or guide.needs_refresh):
                if service.series_catalog.is_pending(catalog_key):
                    return {"error": "Der Episodenguide wird gerade aktualisiert. Bitte erneut versuchen."}
                return {"error": "Die Erstausstrahlungsdaten konnten nicht aktualisiert werden."}

            def series_detail():
                with metadata_worker.lock:
                    return procedures_module.series_episodes(
                        series_name,
                        decisions=service.last_decisions,
                        timer_rows=timer_rows,
                        library=movies,
                        patterns=patterns,
                        indexed_metadata=metadata,
                        episode_guide=guide,
                        read_sidecars=False,
                        order=order,
                        offset=max(0, number(arguments.get("offset"), 0)),
                        # 500 is the procedure's own cap: a chat answer about "the newest"
                        # needs the end of the list, and a default of 100 hid it.
                        limit=number(arguments.get("limit"), 500),
                        # The container runs in UTC; "ahead" has to mean ahead of the
                        # operator's day, not ahead of Greenwich.
                        today=today,
                    )

            result = await asyncio.to_thread(series_detail)
            result["freshness"] = service.freshness()
            if order != "inventory":
                return await asyncio.to_thread(service.with_play_links, result)
            if (
                guide is None
                or guide.needs_refresh
                or bool(result.pop("guide_needs_refresh", False))
            ):
                result["guide_pending"] = True
            return await asyncio.to_thread(service.with_play_links, result)
        if name == "include_broadcast":
            resolved = procedures_module.resolve_include(
                service.last_decisions,
                str(arguments.get("title") or ""),
                start=(str(arguments["start"]) if arguments.get("start") else None),
                channel=(str(arguments["channel"]) if arguments.get("channel") else None),
                today=today,
            )
            event = resolved.get("event")
            if not isinstance(event, EpgEvent):
                return {
                    "included": False,
                    "matches": resolved.get("matches", 0),
                    "note": resolved.get("reason") or "keine passende Sendung gefunden",
                }
            patterns = service.config.series.episode_patterns
            key, label = include_key(
                event.title, canonical_movie_key(event), patterns
            )
            return {
                "included": False,
                "proposal": {"key": key, "label": label},
                "matches": resolved.get("matches", 1),
                "start": resolved.get("start"),
                "channel": resolved.get("channel"),
                "note": "Noch nicht gespeichert. Bitte den Vorschlag im Chat bestätigen.",
            }
        if name == "plan_summary":
            result = await asyncio.to_thread(procedures_module.plan_summary, service.last_decisions)
            result["freshness"] = service.freshness()
            return result
        if name == "library_search":
            mark_status = optional_text("mark_status")
            if mark_status is not None and mark_status not in (*MOVIE_STATUSES, "not_seen"):
                return {
                    "error": f"Unbekannter Status '{mark_status}'",
                    "hint": f"Erlaubt: {', '.join((*MOVIE_STATUSES, 'not_seen'))}",
                }
            movies = await recordings()
            works_by_path = await works()
            if arguments.get("count_movies") is True:
                base = await once("catalog", asyncio.to_thread, catalog, movies)
                count = await asyncio.to_thread(
                    procedures_module.count_films, movies, base, works_by_path,
                    service.config.series.episode_patterns,
                )
                return {"movie_count": count, "total": len(movies), "freshness": service.freshness()}
            min_mark_rating = optional_float("min_mark_rating")
            max_mark_rating = optional_float("max_mark_rating")
            mark_filters = {}
            if mark_status or min_mark_rating is not None or max_mark_rating is not None:
                resolved = await personal(movies)
                if resolved is None or not username:
                    return {"error": marks_error, "recordings": []}
                mark_filters = await asyncio.to_thread(
                    library_mark_filters, service, movies, username, mark_status, min_mark_rating,
                    max_mark_rating, resolved=resolved,
                )
                if mark_status == "neu":
                    mark_filters["tmdb_of"] = lambda path: (
                        work.get("tmdb_id") if (work := works_by_path.get(path)) else None
                    )
            series_ratings = await once("series-ratings", asyncio.to_thread, service.series_ratings.all)
            ratings = await once(
                "imdb", asyncio.to_thread,
                lambda: {path: work["imdb_rating"] for path, work in works_by_path.items()
                         if work.get("imdb_rating") is not None},
            )
            votes = await once(
                "imdb-votes", asyncio.to_thread,
                lambda: {path: work["imdb_votes"] for path, work in works_by_path.items()
                         if work.get("imdb_votes") is not None},
            )
            metadata_worker = service.library_metadata_worker
            limit = max(1, min(500, number(arguments.get("limit"), 50)))
            offset = max(0, number(arguments.get("offset"), 0))
            library = service.last_library
            resolution = optional_text("resolution")
            audio = optional_text("audio")
            metadata = await recording_metadata(quality=bool(resolution or audio))
            days = optional_int("days")
            sort = optional_text("sort") or "name"
            min_rating = optional_float("min_rating")
            max_rating = optional_float("max_rating")
            min_tmdb_rating = optional_float("min_tmdb_rating")
            max_tmdb_rating = optional_float("max_tmdb_rating")

            def search() -> dict[str, object]:
                with metadata_worker.lock:
                    return procedures_module.library_search(
                        movies,
                        query=title_query(arguments.get("q")),
                        exact_title=optional_text("exact_title"),
                        kind=optional_text("kind"),
                        limit=limit,
                        offset=offset,
                        log_status=optional_text("log_status"),
                        sort=sort,
                        roots=service.config.media.search_paths,
                        days=days,
                        year_from=optional_int("year_from"),
                        year_to=optional_int("year_to"),
                        episode_patterns=service.config.series.episode_patterns,
                        **mark_filters,
                        indexed_metadata=metadata,
                        matching_copies=lambda movie: (
                            pending_library_matches(movie, library)
                            if movie.log_status == "pending" else {}
                        ),
                        content_genre=optional_text("content_genre"),
                        program_type=optional_text("program_type"),
                        resolution_filter=resolution,
                        audio_filter=audio,
                        from_date=optional_text("from_date"),
                        to_date=optional_text("to_date"),
                        min_minutes=optional_int("min_minutes"),
                        max_minutes=optional_int("max_minutes"),
                        ratings=ratings,
                        series_ratings=series_ratings,
                        votes=votes,
                        min_votes=optional_int("min_votes"),
                        max_votes=optional_int("max_votes"),
                        min_rating=min_rating,
                        max_rating=max_rating,
                        min_tmdb_rating=min_tmdb_rating,
                        max_tmdb_rating=max_tmdb_rating,
                    )

            result = await asyncio.to_thread(search)
            for row in result["recordings"]:
                if row["log_status"] == "pending":
                    row.update(await asyncio.to_thread(pool_quality, Path(row["path"])))
            # Use scanned fields, not per-file probes or sidecar reads.
            result = await asyncio.to_thread(
                service.with_quality, result, username, read_metadata=False
            )
            result["freshness"] = service.freshness()
            result["scanned_at"] = (
                service.last_library_scanned_at.isoformat()
                if service.last_library_scanned_at
                else None
            )
            if ignored:
                result["ignored_arguments"] = ignored
            return await asyncio.to_thread(service.with_play_links, result)
        if name == "film_db_search":
            if user is None:
                return {
                    "error": "Anmeldung erforderlich",
                    "hint": "Die Filmdatenbank ist nur für angemeldete Benutzer verfügbar.",
                    "total": 0,
                    "returned": 0,
                    "rows": [],
                }
            if user.role == ROLE_RO:
                return {
                    "error": "Kein Zugriff auf die Filmdatenbank",
                    "total": 0,
                    "returned": 0,
                    "rows": [],
                }
            query = _film_db_query_params(arguments)
            for key, value in query:
                if key == "status" and value not in MOVIE_STATUSES:
                    return {
                        "error": f"Unbekannter Status '{value}'",
                        "hint": f"Erlaubt: {', '.join(MOVIE_STATUSES)}",
                    }
                if key == "medientyp" and value not in {"film", "serie"}:
                    return {
                        "error": f"Unbekannter Medientyp '{value}'",
                        "hint": "Erlaubt: film, serie",
                    }
                if key == "sort" and value not in _FILM_DB_SORTS:
                    return {
                        "error": f"Unbekannte Sortierung '{value}'",
                        "hint": f"Erlaubt: {', '.join(sorted(_FILM_DB_SORTS))}",
                    }
            limit = max(1, min(500, number(arguments.get("limit"), 30)))
            offset = max(0, number(arguments.get("offset"), 0))
            marked_query = await asyncio.to_thread(movie_db_marks_filter, user, query)
            rows_query = [
                *marked_query,
                ("limit", str(limit)),
                ("offset", str(offset)),
            ]
            headers = auth.movie_db_user_headers(user)
            try:
                count_response, rows_response = await asyncio.gather(
                    movie_db_client().get(
                        "/api/collection/count", params=marked_query, headers=headers
                    ),
                    movie_db_client().get(
                        "/api/collection", params=rows_query, headers=headers
                    ),
                )
                count_response.raise_for_status()
                rows_response.raise_for_status()
                count_payload = count_response.json()
                raw_rows = rows_response.json()
                total = (
                    int(count_payload.get("count", 0))
                    if isinstance(count_payload, Mapping)
                    else 0
                )
                if not isinstance(raw_rows, list):
                    raw_rows = []
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                return {
                    "error": f"Filmdatenbank nicht erreichbar: {exc}",
                    "hint": "Die Abfrage wurde nicht ausgeführt; versuche es später erneut.",
                    "total": 0,
                    "returned": 0,
                    "rows": [],
                }
            marks = await once(("film-marks", user.username), asyncio.to_thread, service.media_marks.mine, user.username)
            rows = await asyncio.to_thread(_film_db_rows, raw_rows, marks)
            result = {
                "total": total,
                "returned": len(rows),
                "limit": limit,
                "offset": offset,
                "rows": rows,
            }
            if ignored:
                result["ignored_arguments"] = ignored
            result["freshness"] = service.freshness()
            return result
        if name == "mediathek_search":
            limit = max(1, min(100, number(arguments.get("limit"), 20)))
            offset = max(0, number(arguments.get("offset"), 0))
            sort = str(arguments.get("sort") or "recorded-desc").strip() or "recorded-desc"
            genre_raw = str(arguments.get("genre") or "").strip()
            genre_value = mediathek_taxonomy.canonical_genre(genre_raw) if genre_raw else None
            if genre_raw and genre_value is None:
                return {
                    "error": f"Unbekanntes Genre '{genre_raw}'",
                    "hint": "Erlaubt: " + ", ".join(mediathek_taxonomy.GENRES),
                    "rows": [],
                    "total": 0,
                }
            type_raw = str(arguments.get("type") or "").strip()
            type_value = mediathek_taxonomy.canonical_type(type_raw) if type_raw else None
            if type_raw and type_value is None:
                return {
                    "error": f"Unbekannter Typ '{type_raw}'",
                    "hint": "Erlaubt: " + ", ".join(mediathek_taxonomy.TYPES),
                    "rows": [],
                    "total": 0,
                }
            optional_numbers = {
                key: (
                    decimal(arguments[key], 0.0)
                    if arguments.get(key) not in (None, "")
                    else None
                )
                for key in ("min_minutes", "max_minutes", "min_rating", "max_rating")
            }
            future_value = arguments.get("future")
            if isinstance(future_value, str):
                future = future_value.strip().lower() in {"1", "true", "yes", "ja"}
            else:
                future = bool(future_value)
            try:
                result = await run_mediathek_search(
                    query=str(arguments.get("q") or ""),
                    sort=sort,
                    limit=limit,
                    offset=offset,
                    min_minutes=optional_numbers["min_minutes"],
                    max_minutes=optional_numbers["max_minutes"],
                    future=future,
                    min_rating=optional_numbers["min_rating"],
                    max_rating=optional_numbers["max_rating"],
                    from_date=(
                        str(arguments["from_date"]).strip()
                        if arguments.get("from_date")
                        else None
                    ),
                    to_date=(
                        str(arguments["to_date"]).strip()
                        if arguments.get("to_date")
                        else None
                    ),
                    channel=(
                        str(arguments["channel"]).strip()
                        if arguments.get("channel")
                        else None
                    ),
                    topic=(
                        str(arguments["topic"]).strip()
                        if arguments.get("topic")
                        else None
                    ),
                    genre=genre_value,
                    program_type=type_value,
                )
            except HTTPException as exc:
                return {"error": exc.detail, "rows": []}
            except (MediathekError, httpx.HTTPError) as exc:
                return {"error": f"Mediathek nicht erreichbar: {exc}", "rows": [], "total": 0}
            rows = result["rows"]
            return {
                "total": result["total"],
                "total_exact": result.get("total_exact", True),
                "returned": len(rows),
                "limit": limit,
                "offset": offset,
                "sort": sort,
                "warnings": result.get("warnings", []),
                "rows": [
                    {
                        "title": row["title"],
                        "channel": row["channel"],
                        "topic": row["topic"],
                        "recorded_at": row["recorded_at"],
                        "duration_minutes": row["duration_minutes"],
                        "imdb_rating": row["imdb_rating"],
                        "imdb_votes": row["imdb_votes"],
                        "url_website": row["url_website"],
                        "url_hd": row.get("url_hd"),
                        "url_sd": row.get("url_sd"),
                        "url_lq": row.get("url_lq"),
                        "genres": row.get("genres", []),
                        "types": row.get("types", []),
                    }
                    for row in rows
                ],
                "freshness": service.freshness(),
            }
        if name == "planned_recordings":
            first = procedures_module.iso_date(str(arguments.get("from") or "")) or today
            # A title question ("which episodes of X are planned") is not a date
            # question: the seven-day default hid a series whose broadcast is
            # three weeks away, and the answer said nothing was planned.
            default_span = 365 if str(arguments.get("q") or "").strip() else 6
            last = procedures_module.iso_date(str(arguments.get("to") or "")) or first.fromordinal(
                first.toordinal() + default_span
            )
            result = await asyncio.to_thread(
                procedures_module.planned,
                await once("timers", all_timer_rows),
                limit=number(arguments.get("limit"), 100),
                offset=number(arguments.get("offset"), 0),
                active_only=arguments.get("active_only") is True,
                upcoming_after=now if arguments.get("upcoming_only") is True else None,
                start_from=first,
                start_to=last,
                kind=(str(arguments["kind"]) if arguments.get("kind") else None),
                channel=(
                    str(arguments["channel"]).strip()
                    if arguments.get("channel")
                    else None
                ),
                query=str(arguments.get("q") or ""),
                genres_by_series=await asyncio.to_thread(service.series_genres) if arguments.get("kind") else None,
                library=indexed_movies(),
                tier_pattern=service.config.media.quality_tier_pattern,
            )
            result["freshness"] = service.freshness()
            if user and user.role == ROLE_RO:
                result.pop("rendered", None)
                for row in result["timers"]:
                    row.pop("existing", None)
            else:
                await asyncio.to_thread(service.with_play_links, result)
            if ignored:
                result["ignored_arguments"] = ignored
            return result
        if name == "recommend_films":
            movies = await recordings()
            resolved = await personal(movies)
            if resolved is None:
                return {"error": marks_error, "films": []}
            works_by_path = await works()

            def recommendations():
                return procedures_module.recommend(
                    recommend_films_entries(movies, works_by_path), resolved[0],
                    minimum=decimal(arguments.get("min_rating"), 7.0),
                    limit=number(arguments.get("limit"), 5),
                    offset=number(arguments.get("offset"), 0),
                )

            result = await asyncio.to_thread(recommendations)
            await asyncio.to_thread(service.with_play_links, result)
            result["freshness"] = service.freshness()
            if not username:
                result["hint"] = (
                    "No signed-in account: seen and wanted marks cannot be applied."
                )
            if ignored:
                result["ignored_arguments"] = ignored
            return result
        if name == "query":
            # A capable model may filter and group the service's own rows; a
            # small one writes worse filters than the fixed procedures, so the
            # operator switches this per instance.
            chat_config = await asyncio.to_thread(lambda: service.config.llm.chat)
            if not chat_config.allow_queries:
                return {
                    "error": (
                        "Die freie Abfrage ist für diese Instanz abgeschaltet. "
                        "Nutze die festen Werkzeuge."
                    )
                }
            source = str(arguments.get("source") or "").strip()
            if source not in dataquery.FIELDS:
                return {"error": f"unknown source '{source}'; valid: library, epg, timer, series"}

            asked = json.dumps(arguments, default=str)
            quality = any(field in asked for field in ("audio", "resolution", "width", "height"))

            async def query_rows():
                if source == "epg":
                    return await asyncio.to_thread(procedures_module.epg_query_rows, service.last_decisions)
                if source == "timer":
                    return await asyncio.to_thread(
                        procedures_module.timer_query_rows, await once("timers", all_timer_rows),
                        indexed_movies(), service.config.media.quality_tier_pattern,
                    )
                movies = indexed_movies() if source == "series" else await recordings()
                resolved = await personal(movies)
                if resolved is None:
                    return None
                works_by_path = await works()
                if source == "series":
                    base = await once("catalog", asyncio.to_thread, catalog, movies)
                    scores = await once("series-ratings", asyncio.to_thread, service.series_ratings.all)

                    def series_rows():
                        if not username:
                            return procedures_module.series_query_rows(base, series_ratings=scores)
                        ids = {path: int(work["tmdb_id"]) for path, work in works_by_path.items()}
                        _, statuses, ratings = series_status_maps(
                            service, username, base, ids, resolved=resolved
                        )
                        return procedures_module.series_query_rows(
                            base, statuses=statuses, ratings=ratings, series_ratings=scores
                        )

                    return await asyncio.to_thread(series_rows)

                metadata = await recording_metadata(quality=quality)

                def library_rows():
                    worker = service.library_metadata_worker
                    with worker.lock:
                        return procedures_module.library_query_rows(
                            movies, metadata, works_by_path=works_by_path,
                            statuses_by_path=resolved[0], ratings_by_path=resolved[1],
                            new_days=service.config.media.new_window_days if username else 0,
                        )

                return await asyncio.to_thread(library_rows)

            rows = await once(("query", source, quality), query_rows)
            if rows is None:
                return {"error": marks_error, "rows": []}
            try:
                result = await asyncio.to_thread(
                    dataquery.run_query, rows,
                    source=source,
                    filters=arguments.get("filter"),
                    select=arguments.get("select"),
                    group_by=arguments.get("group_by"),
                    aggregate=arguments.get("aggregate"),
                    sort=arguments.get("sort"),
                    limit=arguments.get("limit"),
                    offset=arguments.get("offset"),
                )
            except dataquery.QueryError as exc:
                # The message names the valid fields; the model corrects the
                # query in the same turn instead of guessing an answer.
                return {"error": str(exc)}
            result = await asyncio.to_thread(service.with_play_links, result)
            result["freshness"] = service.freshness()
            if ignored:
                result["ignored_arguments"] = ignored
            return result
        if name == "lookup":
            scope = str(arguments.get("scope") or "all")
            result = await asyncio.to_thread(
                procedures_module.lookup,
                title_query(arguments.get("q")),
                decisions=service.last_decisions if scope in {"all", "epg"} else (),
                timer_rows=await once("timers", all_timer_rows) if scope in {"all", "timer"} else (),
                library=await recordings() if scope in {"all", "library"} else (),
                tier_pattern=service.config.media.quality_tier_pattern,
                scope=scope,
                kind=(str(arguments["kind"]) if arguments.get("kind") else None),
                start_from=procedures_module.iso_date(str(arguments.get("from") or "")),
                start_to=procedures_module.iso_date(str(arguments.get("to") or "")),
                only_missing=bool(arguments.get("only_missing")),
                limit=number(arguments.get("limit"), 20),
                offset=number(arguments.get("offset"), 0),
                today=today,
                genres_by_series=await asyncio.to_thread(service.series_genres) if arguments.get("kind") else None,
            )
            result["freshness"] = service.freshness()
            return result
        return {"error": f"unknown procedure: {name}"}

    return run_chat_tool
