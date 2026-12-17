from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from datetime import datetime
from typing import Protocol, Sequence

import httpx

from movie_metadata.metadata import extract_txt_meta_year_and_countries

from .config import EpisodePattern, FilmRuleConfig, RuleCondition
from .domain import Decision, EpgEvent
from .library import normalize_title

class ClassificationError(RuntimeError):
    """The optional classification service failed or returned invalid output."""


@dataclass(frozen=True)
class ClassificationResult:
    include: bool | None
    confidence: float
    explanation: str
    source_fields: tuple[str, ...]
    rule_id: str | None = None


class Classifier(Protocol):
    async def classify(
        self, event: EpgEvent, rules: Sequence[FilmRuleConfig]
    ) -> ClassificationResult: ...



class OpenAICompatibleClassifier:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        *,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.model = model
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def classify(
        self, event: EpgEvent, rules: Sequence[FilmRuleConfig]
    ) -> ClassificationResult:
        allowed_fields = {"title", "subtitle", "description", "content_code", "channel_id", "channel_name", "start", "stop", "technical_tags"}
        event_data = {
            "channel_id": event.channel_id,
            "channel_name": event.channel_name,
            "start": event.start.isoformat(),
            "stop": event.stop.isoformat(),
            "title": event.title,
            "subtitle": event.subtitle,
            "description": event.description,
            "content_code": event.content_code,
            "technical_tags": list(event.technical_tags),
        }
        body = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Evaluate the EPG event only against the supplied include/exclude rules. "
                        "Return JSON with include (true, false, or null), confidence (0..1), "
                        "explanation, source_fields, and optional rule_id. Do not infer technical "
                        "quality or propose timer/API operations. Use null when ambiguous."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"event": event_data, "rules": [rule.model_dump(mode="json") for rule in rules]},
                        ensure_ascii=False,
                    ),
                },
            ],
        }
        try:
            response = await self._client.post("/chat/completions", json=body)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            result = json.loads(content) if isinstance(content, str) else content
            include = result.get("include")
            confidence = result.get("confidence")
            explanation = result.get("explanation")
            source_fields = result.get("source_fields", [])
            rule_id = result.get("rule_id")
            if include is not None and type(include) is not bool:
                raise ValueError("include must be true, false, or null")
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
                raise ValueError("confidence must be numeric")
            confidence = float(confidence)
            if not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("confidence must be between 0 and 1")
            if not isinstance(explanation, str) or not isinstance(source_fields, list):
                raise ValueError("explanation and source_fields have invalid types")
            if any(not isinstance(field, str) or field not in allowed_fields for field in source_fields):
                raise ValueError("source_fields contains an unsupported EPG field")
            if rule_id is not None and (not isinstance(rule_id, str) or rule_id not in {rule.id for rule in rules}):
                raise ValueError("rule_id must identify a configured rule")
            return ClassificationResult(include, confidence, explanation, tuple(source_fields), rule_id)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ClassificationError(f"LLM classification failed or returned invalid JSON: {exc}") from exc




def event_info_line_and_year(event: EpgEvent) -> tuple[str | None, int | None]:
    return _info_line_and_year(event.subtitle, event.description)


def txt_info_line_and_year(info_line: str, description: str) -> tuple[str | None, int | None]:
    """The same parse for a DVBViewer `.txt`, which includes both lines verbatim."""
    return _info_line_and_year(info_line, description)


@lru_cache(maxsize=16384)
def _info_line_and_year(subtitle: str, description: str) -> tuple[str | None, int | None]:
    """Parse the Info line and release year, memoised per distinct input.

    An EPG pass covers ~18,000 events but only a few thousand distinct Info
    lines, because an episode repeats across its airings. Parsing is pure and
    the arguments are immutable, so the cache is safe and makes the pass cheap.
    """
    lines = []
    if subtitle.strip():
        lines.append(f"Info={subtitle.strip()}")
    if description.strip():
        lines.append(f"Description={description.strip()}")
    year_value, _countries, _country_keys, info_line, description_meta = (
        extract_txt_meta_year_and_countries(lines, strict=True, unmatched_container=None)
    )
    try:
        year = int(year_value) if year_value else None
    except (TypeError, ValueError):
        year = None
    selected_info = info_line or description_meta
    return (selected_info.strip() or None) if selected_info else None, year


def canonical_movie_key(event: EpgEvent) -> str | None:
    """Normalize the EPG title and append a release year parsed from its Info metadata."""
    title_key = normalize_title(event.title)
    if not title_key:
        return None
    _info_line, year = event_info_line_and_year(event)
    return f"{title_key}:{year}" if year is not None else title_key


def episode_marker(title: str, patterns: Sequence[EpisodePattern]) -> str | None:
    """Return the name of the first configured pattern that marks ``title`` as an episode."""
    for entry in patterns:
        if re.search(entry.pattern, title, flags=re.IGNORECASE):
            return entry.name
    return None


# Avior-Go writes a series episode as "(7_8)" when the configured patterns do
# not name that form. Without this fallback the marker stays part of the name,
# the file becomes a series of its own and the season it sits in (a "Staffel 5"
# folder) never appears in the catalogue.
# A year suffix may follow the marker ("Babylon Berlin (7_8) (2026)").
_EPISODE_OF_TOTAL = re.compile(
    r"\s*\(\s*\d{1,6}\s*_\s*\d{1,6}\s*\)\s*(?:\(\s*(?:19|20)\d{2}\s*\))?\s*$"
)


_YEAR_ONLY = re.compile(r"\s*\(\s*(?:19|20)\d{2}\s*\)\s*$")


def _marker_match(title: str, patterns: Sequence[EpisodePattern]):
    n_of_m = _EPISODE_OF_TOTAL.search(title)
    for entry in patterns:
        match = re.search(entry.pattern, title, flags=re.IGNORECASE)
        if match is None:
            continue
        # "Babylon Berlin (7_8) (2026)": the generic counter pattern would read
        # the year suffix as the episode. The n-of-m marker is the episode.
        if n_of_m is not None and _YEAR_ONLY.fullmatch(match.group(0)):
            continue
        return match
    return n_of_m


_PART_OF_TOTAL = re.compile(r"\(\s*(\d{1,2})\s*/\s*(\d{1,2})\s*\)\s*$")


def part_of_total(title: str, patterns: Sequence[EpisodePattern]) -> tuple[str, int] | None:
    """Multi-part broadcast this airing belongs to, or None.

    Only "(1/2)" style markers group an airing with its siblings: those are the
    parts of one broadcast. A plain episode counter such as "(4402)" or
    "S01E02" names a distinct episode, and grouping a daily series by it would
    turn one matched episode into every airing of the next three weeks.
    """
    match = _marker_match(title, patterns)
    if match is None:
        return None
    parts = _PART_OF_TOTAL.search(match.group(0))
    if parts is None:
        return None
    key = normalize_title(title[: match.start()])
    if not key:
        return None
    return key, int(parts.group(2))


def episode_number(title: str, patterns: Sequence[EpisodePattern]) -> str | None:
    """The counter inside the episode marker, as a string for the rule engine."""
    match = _marker_match(title, patterns)
    if match is None:
        return None
    numbers = re.findall(r"\d+", match.group(0))
    return numbers[0] if numbers else None


_SEASON_IN_MARKER = re.compile(r"[Ss](?:taffel\s*)?(\d{1,3})")


def season_number(title: str, patterns: Sequence[EpisodePattern]) -> str | None:
    """The season an episode marker names, as a string for the rule engine.

    A standardised "S29/E01" marker puts the season first, so the counter
    episode_number() returns is 29 (the season number). "Staffel 3,
    Folge 12" names it in words. A rule that wants "from season 29 on" needs
    this field; a plain "(1042)" counter does not include a season.
    """
    match = _marker_match(title, patterns)
    if match is None:
        return None
    season = _SEASON_IN_MARKER.search(match.group(0))
    return str(int(season.group(1))) if season is not None else None


_EPISODE_IN_SEASON = re.compile(
    r"(?:[Ee]|[Ff]olge\s*|[Ee]pisode\s*)(\d{1,3})"
)


def episode_in_season_number(
    title: str, patterns: Sequence[EpisodePattern]
) -> str | None:
    """The episode within its season from "S01E02" / "Staffel 3, Folge 12".

    A bare counter ("(1042)") has no season and therefore no episode within
    one; only a marker that explicitly names both yields a number here.
    """
    match = _marker_match(title, patterns)
    if match is None:
        return None
    episode = _EPISODE_IN_SEASON.search(match.group(0))
    return str(int(episode.group(1))) if episode is not None else None


_SEASON_FOLDER_WORD = re.compile(r"(?i)\b(?:staffel|season)\s*(\d{1,3})\b")
_SEASON_FOLDER_SHORT = re.compile(r"(?i)^s(\d{1,2})$")


def season_from_path(path: str | Path) -> str | None:
    """The season a folder names, for files whose name carries only a counter.

    Avior-Go writes "Babylon Berlin (29)" and files the copy under
    "Staffel 4"; the episode marker says nothing about the season. The folder
    is then the only witness: "Staffel 4", "Season 2" or a bare "S04". The
    deepest matching folder wins, so a "Staffel 2" inside a "Staffel 1"
    archive still names its own season.
    """
    parents = list(Path(path).parents)[:6]
    for folder in parents:
        name = folder.name
        if not name:
            continue
        match = _SEASON_FOLDER_WORD.search(name)
        if match is not None:
            return str(int(match.group(1)))
        match = _SEASON_FOLDER_SHORT.match(name)
        if match is not None:
            return str(int(match.group(1)))
    return None


def series_key(title: str, patterns: Sequence[EpisodePattern]) -> str:
    """Series identity of a title, ignoring the episode marker.

    "Morden im Norden (118)" -> "mordenimnorden". A title without a marker is its
    own key, so excluding it affects exactly that one recording.
    """
    match = _marker_match(title, patterns)
    if match is not None:
        key = normalize_title(title[: match.start()])
        if key:
            return key
    return normalize_title(title)


def series_label(title: str, patterns: Sequence[EpisodePattern]) -> str:
    """The series name as it should be shown in the exclusion list."""
    match = _marker_match(title, patterns)
    if match is not None:
        label = title[: match.start()].strip(" -:")
        if label:
            return label
    return title.strip()


SERIES_INCLUDE_PREFIX = "series:"
MOVIE_INCLUDE_PREFIX = "movie:"


def include_key(
    title: str,
    movie_key: str | None,
    patterns: Sequence[EpisodePattern],
) -> tuple[str, str]:
    """Identity and label for one operator inclusion.

    A series episode is included as the whole series, because that is what the
    operator means by picking one: every episode of the series. A
    broadcast without an episode marker is a one-off and is included under its
    canonical movie identity.
    """
    if episode_marker(title, patterns) is not None:
        return (
            f"{SERIES_INCLUDE_PREFIX}{series_key(title, patterns)}",
            series_label(title, patterns),
        )
    if movie_key:
        return f"{MOVIE_INCLUDE_PREFIX}{movie_key}", title.strip()
    return (
        f"{SERIES_INCLUDE_PREFIX}{series_key(title, patterns)}",
        series_label(title, patterns),
    )


_TECHNICAL_TAG = re.compile(r"\[[^\]]*\]")


def description_has_prose(description: str) -> bool:
    """An EPG description of "only technical tags" has nothing to match."""
    return bool(_TECHNICAL_TAG.sub(" ", description or "").strip())


async def classify_event(
    event: EpgEvent,
    rules: Sequence[FilmRuleConfig],
    llm: Classifier | None = None,
    llm_min_confidence: float = 0.8,
    episode_patterns: Sequence[EpisodePattern] = (),
    *,
    fallback_description: str | None = None,
) -> Decision:
    """Decide one airing.

    DVBMS omits the description for some slots while an earlier airing of the
    same movie includes the text, which made the same documentary include on one
    date and stay unresolved on another. The fallback is used for matching only:
    the decision keeps the original event, so the movie identity is unchanged.
    """
    matching_event = event
    if fallback_description and not description_has_prose(event.description):
        matching_event = replace(event, description=fallback_description)

    matched: list[tuple[FilmRuleConfig, tuple[str, ...]]] = []
    for rule in rules:
        if not rule.enabled:
            continue
        matched_fields = _matched_fields(rule, matching_event, episode_patterns)
        if matched_fields:
            matched.append((rule, matched_fields))

    excluded = [(rule, fields) for rule, fields in matched if rule.decision == "exclude"]
    if excluded:
        rule, fields = excluded[0]
        return Decision(
            event=event,
            movie_key=canonical_movie_key(event),
            action="exclude",
            reason=f"rule {rule.id} matched fields: {', '.join(fields)}",
            confidence=1.0,
        )

    included = [(rule, fields) for rule, fields in matched if rule.decision == "include"]
    if included:
        rule, fields = included[0]
        return Decision(
            event=event,
            movie_key=canonical_movie_key(event),
            action="include",
            reason=f"rule {rule.id} matched fields: {', '.join(fields)}",
            confidence=1.0,
            all_audio_tracks=rule.all_audio_tracks,
        )

    if llm is None or not any(rule.enabled for rule in rules):
        return Decision(
            event=event,
            movie_key=canonical_movie_key(event),
            action="unresolved",
            reason="no deterministic film rule matched",
            origin="unresolved",
        )

    try:
        result = await llm.classify(matching_event, rules)
    except ClassificationError as exc:
        return Decision(
            event=event,
            movie_key=canonical_movie_key(event),
            action="unresolved",
            reason=str(exc),
            origin="llm",
        )
    if result.include is None or result.confidence < llm_min_confidence:
        return Decision(
            event=event,
            movie_key=canonical_movie_key(event),
            action="unresolved",
            reason=f"LLM uncertain ({result.confidence:.3f}): {result.explanation}",
            confidence=result.confidence,
            origin="llm",
        )
    action = "include" if result.include else "exclude"
    fields = ", ".join(result.source_fields) or "no source fields"
    rule_text = f" rule {result.rule_id}" if result.rule_id else ""
    return Decision(
        event=event,
        movie_key=canonical_movie_key(event),
        action=action,
        reason=f"LLM{rule_text} ({result.confidence:.3f}) using {fields}: {result.explanation}",
        confidence=result.confidence,
        origin="llm",
    )


def _matched_fields(
    rule: FilmRuleConfig, event: EpgEvent, episode_patterns: Sequence[EpisodePattern]
) -> tuple[str, ...]:
    results = [
        (_condition_matches(condition, event, episode_patterns), condition.field)
        for condition in rule.conditions
    ]
    matched = [field for result, field in results if result]
    if rule.mode == "all":
        return tuple(dict.fromkeys(matched)) if len(matched) == len(results) else ()
    return tuple(dict.fromkeys(matched))


def _condition_matches(
    condition: RuleCondition, event: EpgEvent, episode_patterns: Sequence[EpisodePattern]
) -> bool:
    actual = _field_value(event, condition.field, episode_patterns)
    expected = condition.value
    if actual is None:
        return False
    if condition.operator == "equals":
        return actual.casefold() == expected.casefold()
    if condition.operator in {"contains", "not_contains"}:
        # Several terms separated by "|", so a keyword list needs one condition
        # so each keyword does not need its own condition. Lines are accepted as well, so a value
        # written before the separator existed keeps working.
        terms = [
            term.strip().casefold()
            for term in re.split(r"[|\n]", expected)
            if term.strip()
        ]
        present = any(term in actual.casefold() for term in terms)
        return present if condition.operator == "contains" else not present
    if condition.operator == "begins_with":
        return actual.casefold().startswith(expected.casefold())
    if condition.operator == "ends_with":
        return actual.casefold().endswith(expected.casefold())
    if condition.operator == "regex":
        try:
            return re.search(expected, actual, flags=re.IGNORECASE) is not None
        except re.error:
            return False
    if condition.operator in {"at_least", "at_most"}:
        left = _numeric_or_datetime(actual, condition.field)
        right = _numeric_or_datetime(expected, condition.field)
        if left is None or right is None or type(left) is not type(right):
            return False
        return left >= right if condition.operator == "at_least" else left <= right
    return False


def _field_value(
    event: EpgEvent, field: str, episode_patterns: Sequence[EpisodePattern] = ()
) -> str | None:
    if field == "title":
        return event.title
    if field == "subtitle":
        return event.subtitle
    if field == "description":
        return event.description
    if field == "content_code":
        return str(event.content_code) if event.content_code is not None else None
    if field == "channel_id":
        return event.channel_id
    if field == "start":
        return event.start.isoformat()
    if field == "weekday":
        # Three-letter English name, so a rule can say "sat|sun" and a range
        # needs no numeric convention.
        return event.start.strftime("%a").casefold()
    if field == "episode_number":
        # The first number inside the marker: "(1042)" -> 1042, "(1/2)" -> 1.
        # A rule can then say "only from episode 1000 on".
        return episode_number(event.title, episode_patterns)
    if field == "season":
        return season_number(event.title, episode_patterns)
    return None


def _numeric_or_datetime(value: str, field: str) -> float | datetime | None:
    if field == "start":
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


