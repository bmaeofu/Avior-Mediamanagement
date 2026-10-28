"""TMDB genres: lookup mapping, cache behaviour, and the rule field."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from dvbviewer_timer.config import FilmRuleConfig, RuleCondition
from dvbviewer_timer.domain import EpgEvent
from dvbviewer_timer.genres import GENRE_NAMES, GenreCache, genre_names
from dvbviewer_timer.rules import canonical_movie_key, classify_event


def event(title: str, subtitle: str = "Frankreich 2026") -> EpgEvent:
    return EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id="event-1",
        pdc="pdc-1",
        start=datetime(2026, 11, 7, 20, 15),
        stop=datetime(2026, 11, 7, 21, 45),
        title=title,
        subtitle=subtitle,
        description="",
        content_code=None,
        technical_tags=(),
    )


def test_the_documentary_id_maps_to_its_name() -> None:
    assert GENRE_NAMES[99] == "documentary"
    assert genre_names([99, 18]) == ("documentary", "drama")
    assert genre_names([999_999]) == ()


def test_a_title_is_looked_up_once_and_the_answer_survives_a_restart(tmp_path: Path) -> None:
    calls: list[str] = []

    def fetch(title: str, year: int | None):
        calls.append(title)
        return (99,)

    cache = GenreCache(tmp_path / "genres.sqlite", api_key="key", fetch=fetch)
    first = asyncio.run(cache.genres_for("schatz", "Der Schatz von Assisi", None))
    second = asyncio.run(cache.genres_for("schatz", "Der Schatz von Assisi", None))

    assert first == ("documentary",) and second == ("documentary",)
    assert calls == ["Der Schatz von Assisi"]

    reopened = GenreCache(tmp_path / "genres.sqlite", api_key="key", fetch=fetch)
    assert reopened.cached("schatz") == ("documentary",)


def test_an_unknown_title_is_remembered_as_empty(tmp_path: Path) -> None:
    calls: list[str] = []

    def fetch(title: str, year: int | None):
        calls.append(title)
        return ()

    cache = GenreCache(tmp_path / "genres.sqlite", api_key="key", fetch=fetch)
    asyncio.run(cache.genres_for("hunsrueck", "Der Hunsrück", None))
    asyncio.run(cache.genres_for("hunsrueck", "Der Hunsrück", None))

    assert calls == ["Der Hunsrück"]
    assert cache.cached("hunsrueck") == ()


def test_without_an_api_key_nothing_is_fetched(tmp_path: Path) -> None:
    calls: list[str] = []

    def fetch(title: str, year: int | None):
        calls.append(title)
        return (99,)

    cache = GenreCache(tmp_path / "genres.sqlite", api_key=None, fetch=fetch)

    assert asyncio.run(cache.genres_for("x", "Ein Film", None)) == ()
    assert calls == []


def test_many_titles_are_read_in_one_connection(tmp_path: Path) -> None:
    cache = GenreCache(tmp_path / "genres.sqlite", api_key="key", fetch=lambda t, y: (99,))
    cache.store("eins", ("documentary",))
    cache.store("zwei", ())
    cache.store("drei", ("drama",))

    found = cache.cached_many(["eins", "zwei", "drei", "vier"])

    assert found == {"eins": ("documentary",), "zwei": (), "drei": ("drama",)}


def test_a_rule_can_test_the_genre_field() -> None:
    rule = FilmRuleConfig(
        id="doku-per-genre",
        decision="include",
        mode="all",
        conditions=(RuleCondition(field="genre", operator="contains", value="documentary"),),
    )
    documentary = event("Der Schatz von Assisi")
    feature = event("Töte Amigo")
    genres = {
        canonical_movie_key(documentary) or "": ("documentary",),
        canonical_movie_key(feature) or "": ("western",),
    }

    included = asyncio.run(
        classify_event(documentary, [rule], None, 0.0, (), genres=genres)
    )
    skipped = asyncio.run(classify_event(feature, [rule], None, 0.0, (), genres=genres))

    assert included.action == "include"
    assert skipped.action == "unresolved"


def test_without_genres_the_field_is_absent_not_empty() -> None:
    """A missing lookup must not match a rule that excludes documentaries."""
    rule = FilmRuleConfig(
        id="keine-dokus",
        decision="exclude",
        mode="all",
        conditions=(RuleCondition(field="genre", operator="contains", value="documentary"),),
    )

    decision = asyncio.run(classify_event(event("Ein Film"), [rule], None, 0.0, ()))

    assert decision.action == "unresolved"
