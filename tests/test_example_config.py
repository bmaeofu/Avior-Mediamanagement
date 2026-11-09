"""The shipped example config has to classify the genres it claims to cover."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from avior_mediamanagement.config import load_config
from avior_mediamanagement.domain import EpgEvent
from avior_mediamanagement.rules import classify_event

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.yaml"


def event(title: str, subtitle: str = "", description: str = "", content_code=None) -> EpgEvent:
    return EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id="event-1",
        pdc="pdc-1",
        start=datetime(2026, 10, 24, 20, 15),
        stop=datetime(2026, 10, 24, 21, 45),
        title=title,
        subtitle=subtitle,
        description=description,
        content_code=content_code,
        technical_tags=(),
    )


def classify(subject: EpgEvent):
    config = load_config(EXAMPLE, {})
    return asyncio.run(
        classify_event(
            subject,
            config.film_rules,
            None,
            0.0,
            config.series.episode_patterns,
        )
    )


def test_a_documentary_series_is_included_without_a_content_code() -> None:
    """The genre code is often missing; the description header carries it."""
    decision = classify(
        event(
            "Europa. Kontinent im Umbruch (3)",
            description="Dokumentation, Deutschland 2024\nDer Kontinent verändert sich.",
        )
    )

    assert decision.action == "include"


def test_a_concert_is_included_by_its_title() -> None:
    decision = classify(event("Wiener Philharmoniker: Neujahrskonzert"))

    assert decision.action == "include"


def test_a_crime_series_is_included_by_a_keyword() -> None:
    decision = classify(event("SOKO Leipzig (312)"))

    assert decision.action == "include"


def test_a_film_info_line_includes_the_broadcast() -> None:
    decision = classify(event("Ein Sommer in Norwegen", subtitle="Fernsehfilm Deutschland 2025"))

    assert decision.action == "include"


def test_news_stays_unresolved() -> None:
    decision = classify(event("Tagesschau", description="Nachrichten der ARD"))

    assert decision.action == "unresolved"
