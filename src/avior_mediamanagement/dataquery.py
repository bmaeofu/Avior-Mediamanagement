"""The chat's small query language over the service's own rows.

The model sends a JSON description - which source, which conditions, which
columns - and this module answers it. There is no SQL and no code execution:
every source, field, operator and aggregate is allow-listed, so a query can
never reach a file, the network or an attribute the catalogue does not publish.

The schema travels in the tool description, and every error names the valid
choices. A model that guessed a field therefore corrects itself in the same
turn instead of producing an answer from nothing.
"""

from __future__ import annotations

import json
import math
from typing import Iterable, Mapping, Sequence

# name -> kind. "text" compares case-insensitively, "number" numerically,
# "date" as ISO text (equality on the day), "bool" as true/false.
FIELDS: dict[str, dict[str, str]] = {
    "library": {
        "title": "text",
        "path": "text",
        "year": "number",
        "genre": "text",
        "content_genres": "text",
        "log_status": "text",
        "width": "number",
        "height": "number",
        "resolution": "text",
        "audio": "text",
        "audio_channels": "number",
        "errors": "number",
        "duration_minutes": "number",
        "recorded_at": "date",
        # The recording year as a number: "Krimis mit Aufnahmejahr 2026" is an
        # equality on this, not on `year` (the work's release year). Measured:
        # the model read "Aufnahmejahr" as `year` and answered 222 instead of
        # the 1,753 recordings that actually carry a 2026 date.
        "recorded_year": "number",
        "modified": "date",
        "imdb_rating": "number",
        "imdb_votes": "number",
        "tmdb_rating": "number",
        "rating": "number",
        "mark_status": "text",
        "film_db_tmdb_id": "number",
    },
    "epg": {
        "title": "text",
        "subtitle": "text",
        "channel": "text",
        "start": "date",
        "stop": "date",
        "action": "text",
        "reason": "text",
        "timer_action": "text",
        "timer_reason": "text",
        "is_series": "bool",
    },
    "timer": {
        "title": "text",
        "subtitle": "text",
        "channel": "text",
        "start": "date",
        "stop": "date",
        "runtime_minutes": "number",
        "reason": "text",
        "status": "text",
        "in_library": "bool",
    },
    "series": {
        "name": "text",
        "episodes": "number",
        "seasons": "number",
        "genre": "text",
        "first_year": "number",
        "last_year": "number",
        "recorded_from": "date",
        "recorded_to": "date",
        "imdb_rating": "number",
        "imdb_votes": "number",
        "rating": "number",
        "mark_status": "text",
    },
}

DEFAULT_SELECT: dict[str, tuple[str, ...]] = {
    "library": (
        "title",
        "year",
        "genre",
        "content_genres",
        "resolution",
        "audio",
        "duration_minutes",
        "recorded_at",
        "log_status",
        "imdb_rating",
        "imdb_votes",
        "rating",
        "mark_status",
        "path",
    ),
    "epg": ("title", "subtitle", "channel", "start", "action", "timer_action", "timer_reason"),
    "timer": ("title", "subtitle", "channel", "start", "runtime_minutes", "in_library", "reason"),
    "series": (
        "name",
        "episodes",
        "seasons",
        "genre",
        "first_year",
        "last_year",
        "recorded_from",
        "recorded_to",
        "imdb_rating",
        "imdb_votes",
        "rating",
        "mark_status",
    ),
}

OPS = ("=", "!=", ">", ">=", "<", "<=", "contains", "in", "exists")
AGGREGATES = ("count", "sum", "avg", "min", "max")
MAX_LIMIT = 200
DEFAULT_LIMIT = 50


class QueryError(ValueError):
    """A query the model can fix: the message names the valid choices."""


# One meaning per queryable field, shared by tool schemas and validation errors.
HINTS: dict[str, dict[str, str]] = {
    "library": {
        "title": "recording name, including episode title when present",
        "path": "full recording path, not a series or work ID",
        "width": "video width in pixels",
        "height": "video height in pixels",
        "duration_minutes": "recording runtime in minutes, not scheduled duration",
        "film_db_tmdb_id": "numeric TMDb ID linked by the film database, not an IMDb ID",
        "year": "release year of the work, not when it was recorded",
        "recorded_at": "date it was recorded (broadcast)",
        "recorded_year": "year of recorded_at - use this for 'Aufnahmejahr'",
        "modified": "file modification time, not the recording date",
        "genre": "media-path bucket (Mediapfad): krimi, doku, spielfilm, serie, musik, unterhaltung",
        "content_genres": "canonical genres comma-separated; use contains for one genre such as Krimi",
        "log_status": "recording log format: current, outdated, missing or unknown, not error count",
        "resolution": "picture size string such as 1920x1080",
        "audio": "audio layout string: 5.1, 2.0 or 1.0 - use this for '5.1 Audio'",
        "audio_channels": "highest track count (6 for 5.1, 2 for 2.0)",
        "errors": "error count from the recording log",
        "imdb_rating": "IMDb score 0-10 from the recording's .nfo or the film database",
        "imdb_votes": "integer IMDb vote count from the same source as imdb_rating; null means unknown, not zero",
        "tmdb_rating": "TheMovieDB rating 0-10 from the .nfo",
        "rating": "the account's own 1-5 star rating",
        "mark_status": "account status: neu, schauen, gesehen or kein_interesse",
    },
    "epg": {
        "title": "programme title", "subtitle": "EPG subtitle or episode",
        "channel": "broadcast channel name", "start": "broadcast start", "stop": "broadcast end",
        "reason": "reason for the classification, not the timer plan",
        "is_series": "classified as an episode rather than a standalone work",
        "action": "decision of the rules: include, exclude, unresolved",
        "timer_action": "what the plan does: add, keep, skip, not-applicable",
        "timer_reason": "the plan's reason, verbatim",
    },
    "timer": {
        "title": "timer title", "subtitle": "programme subtitle or episode",
        "channel": "recording channel name", "start": "scheduled start", "stop": "scheduled end",
        "reason": "why this recording was scheduled",
        "in_library": "a library copy of the work already exists",
        "runtime_minutes": "planned length, not measured",
        "status": "managed (created here) or external (never modified)",
    },
    "series": {
        "name": "series title, not the individual episode name",
        "episodes": "distinct episodes in the library (a work counts as a series from two)",
        "seasons": "season numbers seen; null when no rule could name one",
        "genre": "predominant genre of its episodes",
        "first_year": "earliest production year among its episodes",
        "last_year": "latest production year among its episodes",
        "recorded_from": "earliest recording date among its episodes",
        "recorded_to": "latest recording date among its episodes",
        "imdb_rating": "IMDb score of the series, 0-10, null when unknown",
        "imdb_votes": "number of IMDb votes for this series, integer; null means unavailable, not zero",
        "rating": "median of the account's own episode ratings, 1-5 stars, never IMDb",
        "mark_status": "series status from the account's episode marks: neu, schauen, gesehen or kein_interesse",
    },
}


def _fields_text(source: str) -> str:
    hints = HINTS.get(source, {})
    return ", ".join(
        f"{name}:{kind}" + (f" ({hints[name]})" if name in hints else "")
        for name, kind in FIELDS[source].items()
    )


def describe() -> str:
    """The schema as one paragraph for the tool description."""
    sources = "; ".join(
        f"{source} - {_fields_text(source)}" for source in FIELDS
    )
    return (
        f"Sources and fields (name:type): {sources}. "
        f"Operators: {' '.join(OPS)}. "
        'filter is a JSON array of {"field": "...", "op": "=", "value": ...} '
        "entries, combined with AND. select is a comma list of fields "
        "(default: a compact set per source). group_by takes one field and "
        'aggregate a JSON array of {"fn": "count|sum|avg|min|max", "field": "..."} '
        "(count alone needs no field). sort is a comma list such as "
        "'year desc' or '-year, title'; without sort the library is ordered by "
        "title and EPG/timers by start. limit is 1-200 (default 50); total "
        "counts every match before the limit. Dates are ISO text and compare on "
        "the day ('2026-11-01'). Text is case-insensitive; contains tests a substring, "
        "in takes alternative exact values. exists=true tests presence, exists=false absence. "
        "Missing values do not satisfy comparisons. Filter source fields before group_by; "
        "sort groups by their key or aggregate alias (sum_episodes). The series source is "
        "already one row per series: grouping by name is never needed to count "
        "its episodes. A wrong field or operator is answered with the valid "
        "list - correct the query and call again."
    )


def _json_arg(value: object, label: str) -> object:
    """A JSON value the model sent, whether as text or already parsed."""
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise QueryError(
            f"{label} is not valid JSON ({exc.msg} at position {exc.pos}); "
            "send a JSON value, for example [] or {\"field\": \"year\", \"op\": \">=\", \"value\": 2015}"
        ) from exc


def _as_list(value: object, label: str, *, split_commas: bool) -> list[object] | None:
    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    text = str(value).strip()
    if not text:
        return None
    # JSON only when the text is bracketed: "title, year" is a column list,
    # not a broken document, and the error belongs to the caller's first word.
    if text[0] in "[{":
        parsed = _json_arg(text, label)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            return [parsed]
        return None
    if split_commas:
        return [part.strip() for part in text.split(",") if part.strip()]
    raise QueryError(
        f'{label} must be a JSON array, not "{text}" - '
        'for example [{"field": "year", "op": ">=", "value": 2015}]'
    )


def _number(value: object, label: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise QueryError(f'{label} must be a number, not "{value}"') from exc
    if not math.isfinite(number):
        raise QueryError(f"{label} must be finite")
    return number


def _equal(left: object, right: object, kind: str) -> bool:
    if kind == "number":
        left_number = _number(left, "value")
        right_number = _number(right, "value")
        return left_number is not None and right_number is not None and left_number == right_number
    if kind == "bool":
        return _bool(left) == _bool(right)
    if kind == "date":
        return str(left)[:10] == str(right)[:10]
    return str(left).casefold() == str(right).casefold()


def _bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"true", "1", "yes", "ja"}


def _check_condition(condition: Mapping[str, object], source: str) -> None:
    """Refuse a wrong field or operator before any row is looked at.

    A source can be empty (no timers, no EPG snapshot). Validating per row made
    an unknown field pass silently there and return "0 results" - the model
    would report that as the answer instead of correcting the query.
    """
    name = condition.get("field")
    if not isinstance(name, str) or name not in FIELDS[source]:
        raise QueryError(
            f"unknown field '{name}' for source '{source}'; valid: {_fields_text(source)}"
        )
    op = str(condition.get("op") or "=").strip()
    if op not in OPS:
        raise QueryError(f"unknown operator '{op}'; valid: {' '.join(OPS)}")


def _matches(row: Mapping[str, object], condition: Mapping[str, object], source: str) -> bool:
    name = condition.get("field")
    kind = FIELDS[source][str(name)]
    op = str(condition.get("op") or "=").strip()
    value = condition.get("value")
    current = row.get(name)
    if op == "exists":
        present = current is not None and current != "" and current != ()
        return present == _bool(value) if value not in (None, "") else present
    if op == "contains":
        return current is not None and str(value or "").casefold() in str(current).casefold()
    if op == "in":
        entries = value if isinstance(value, (list, tuple)) else [value]
        return any(_equal(current, entry, kind) for entry in entries)
    if current is None or current == "":
        return False
    if kind == "number":
        left = _number(current, name)
        right = _number(value, name)
        if left is None or right is None:
            return False
    elif kind == "bool":
        left, right = _bool(current), _bool(value)  # type: ignore[assignment]
    elif kind == "date":
        left, right = str(current)[:10], str(value)[:10]  # type: ignore[assignment]
    else:
        left, right = str(current).casefold(), str(value or "").casefold()  # type: ignore[assignment]
    if op == "=":
        return left == right
    if op == "!=":
        return left != right
    try:
        return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]  # type: ignore[operator]
    except TypeError:
        return False


def _select(value: object, source: str) -> list[str]:
    parsed = _as_list(value, "select", split_commas=True)
    if not parsed:
        return list(DEFAULT_SELECT[source])
    columns: list[str] = []
    for entry in parsed:
        name = str(entry).strip()
        if name not in FIELDS[source]:
            raise QueryError(
                f"unknown column '{name}' for source '{source}'; valid: {_fields_text(source)}"
            )
        columns.append(name)
    return columns


def with_imdb_votes(arguments: dict, *, requested: bool = False) -> None:
    """Keep the query's projection and add votes beside the IMDb score."""
    source = arguments.get("source")
    if source not in ("library", "series") or arguments.get("group_by"):
        return
    if not arguments.get("select"):
        return  # Both fields already belong to the default projection.
    try:
        columns = _select(arguments["select"], source)
    except QueryError:
        return  # The normal query validator reports invalid fields.
    if requested and "imdb_rating" not in columns:
        columns.append("imdb_rating")
    if "imdb_rating" in columns and "imdb_votes" not in columns:
        columns.insert(columns.index("imdb_rating") + 1, "imdb_votes")
    arguments["select"] = ",".join(columns)


def _sort(value: object, source: str, *, allowed: Sequence[str]) -> list[tuple[str, bool]]:
    parsed = _as_list(value, "sort", split_commas=True)
    if not parsed:
        return []
    entries: list[tuple[str, bool]] = []
    for entry in parsed:
        if isinstance(entry, Mapping):
            name = str(entry.get("field") or "").strip()
            descending = _bool(entry.get("desc")) if "desc" in entry else False
        else:
            text = str(entry).strip()
            descending = False
            if text.startswith("-"):
                descending, text = True, text[1:].strip()
            parts = text.split()
            if len(parts) == 2 and parts[1].casefold() in {"desc", "asc"}:
                descending, text = parts[1].casefold() == "desc", parts[0]
            name = text
        if name not in allowed:
            raise QueryError(
                f"cannot sort by '{name}'; valid: {', '.join(allowed)}"
            )
        entries.append((name, descending))
    return entries


def _label(value: object) -> object:
    # null is honest: the group row then reads "no year" instead of an empty
    # string the model would have to explain.
    return None if value == "" else value


def _group_key(value: object, kind: str) -> object:
    if kind in {"text", "date"}:
        return "" if value is None else str(value).casefold()
    if kind == "number":
        return _number(value, "group_by") if value not in (None, "") else None
    if kind == "bool":
        return _bool(value) if value not in (None, "") else None
    return value


def _sorted(
    rows: list[Mapping[str, object]],
    order: Sequence[tuple[str, bool]],
    kinds: Mapping[str, str],
) -> list[Mapping[str, object]]:
    # Both callers supply a private list of references, not the cached source.
    result = rows
    # Applied from the last key to the first so the first key wins, which is
    # how a reader of "year desc, title" expects it.
    for name, descending in reversed(order):
        kind = kinds.get(name, "text")

        def key(
            row: Mapping[str, object], field: str = name, field_kind: str = kind
        ) -> tuple[int, object]:
            value = row.get(field)
            # Missing values last in ascending order, first in descending -
            # the same rule the tables use.
            if value is None or value == "":
                return (1 if not descending else -1, "")
            if field_kind == "number":
                return (0, _number(value, field) or 0.0)
            return (0, str(value).casefold())

        result.sort(key=key, reverse=descending)
    return result


def run_query(
    rows: Iterable[Mapping[str, object]],
    *,
    source: str,
    filters: object = None,
    select: object = None,
    group_by: object = None,
    aggregate: object = None,
    sort: object = None,
    limit: object = None,
    offset: object = None,
) -> dict[str, object]:
    """Answer one query; raises QueryError with the valid choices."""
    if source not in FIELDS:
        raise QueryError(f"unknown source '{source}'; valid: {', '.join(FIELDS)}")
    conditions = _as_list(filters, "filter", split_commas=False) or []
    for condition in conditions:
        if not isinstance(condition, Mapping):
            raise QueryError(
                'each filter entry must be an object like {"field": "year", "op": ">=", "value": 2015}'
            )
        _check_condition(condition, source)
    matched = (
        [row for row in rows if all(_matches(row, condition, source) for condition in conditions)]
        if conditions else list(rows)
    )
    start = max(0, int(_number(offset, "offset") or 0)) if offset not in (None, "") else 0
    bounded = DEFAULT_LIMIT
    if limit not in (None, ""):
        number = _number(limit, "limit")
        bounded = DEFAULT_LIMIT if number is None else max(1, min(MAX_LIMIT, int(number)))
    if group_by not in (None, ""):
        name = str(group_by).strip()
        if name not in FIELDS[source]:
            raise QueryError(
                f"unknown group_by field '{name}' for source '{source}'; valid: {_fields_text(source)}"
            )
        kind = FIELDS[source][name]
        specs = _as_list(aggregate, "aggregate", split_commas=False) or [{"fn": "count"}]
        prepared: list[tuple[str, str, str]] = []
        for spec in specs:
            if not isinstance(spec, Mapping):
                raise QueryError(
                    'each aggregate must be an object like {"fn": "count"} or {"fn": "avg", "field": "year"}'
                )
            fn = str(spec.get("fn") or "").strip()
            if fn not in AGGREGATES:
                raise QueryError(f"unknown aggregate '{fn}'; valid: {' '.join(AGGREGATES)}")
            field = str(spec.get("field") or "").strip()
            if fn != "count" or field:
                if field not in FIELDS[source]:
                    raise QueryError(
                        f"unknown aggregate field '{field}' for source '{source}'; valid: {_fields_text(source)}"
                    )
                if fn != "count" and FIELDS[source][field] not in {"number"}:
                    raise QueryError(f"aggregate '{fn}' needs a number field, '{field}' is {FIELDS[source][field]}")
            alias = "count" if fn == "count" and not field else f"{fn}_{field}"
            prepared.append((alias, fn, field))
        buckets: dict[object, list[Mapping[str, object]]] = {}
        for row in matched:
            buckets.setdefault(_group_key(row.get(name), kind), []).append(row)
        groups: list[Mapping[str, object]] = []
        for rows_in_group in buckets.values():
            first = rows_in_group[0].get(name)
            entry: dict[str, object] = {name: _label(first)}
            for alias, fn, field in prepared:
                if fn == "count":
                    entry[alias] = len(rows_in_group) if not field else sum(
                        row.get(field) not in (None, "") for row in rows_in_group
                    )
                    continue
                numbers = [
                    value for row in rows_in_group
                    if row.get(field) not in (None, "")
                    and (value := _number(row.get(field), alias)) is not None
                ]
                if not numbers:
                    entry[alias] = None
                elif fn == "sum":
                    entry[alias] = round(sum(numbers), 3)
                elif fn == "avg":
                    entry[alias] = round(sum(numbers) / len(numbers), 2)
                elif fn == "min":
                    entry[alias] = min(numbers)
                else:
                    entry[alias] = max(numbers)
            groups.append(entry)
        columns = [name] + [alias for alias, _fn, _field in prepared]
        kinds = {name: kind, **{alias: "number" for alias, _fn, _field in prepared}}
        order = _sort(sort, source, allowed=columns)
        if not order:
            order = [("count", True)] if "count" in columns else [(columns[1], False)]
        ordered = _sorted(groups, order, kinds)
        page = ordered[start : start + bounded]
    else:
        columns = _select(select, source)
        default_key = {"epg": "start", "timer": "start", "series": "name"}.get(source, "title")
        order = _sort(sort, source, allowed=list(FIELDS[source])) or [(default_key, False)]
        ordered = _sorted(matched, order, FIELDS[source])
        page = [
            {column: row.get(column) for column in columns}
            for row in ordered[start : start + bounded]
        ]
    return {
        "source": source,
        **({"group_by": name} if group_by not in (None, "") else {}),
        "total": len(ordered),
        "returned": len(page),
        "limit": bounded,
        "offset": start,
        "truncated": len(ordered) > start + bounded,
        "rows": page,
    }
