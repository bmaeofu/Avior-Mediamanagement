from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime

import httpx

import pytest

from dvbviewer_timer.config import AppConfig, FilmRuleConfig, RuleCondition
from dvbviewer_timer.domain import EpgEvent
from dvbviewer_timer.rules import (
    ClassificationError,
    ClassificationResult,
    OpenAICompatibleClassifier,
    canonical_movie_key,
    classify_event,
    episode_marker,
)


def event(title: str, description: str = "", subtitle: str = "") -> EpgEvent:
    return EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id="event-1",
        pdc="pdc-1",
        start=datetime(2026, 10, 21, 20, 15),
        stop=datetime(2026, 10, 21, 21, 45),
        title=title,
        subtitle=subtitle,
        description=description,
        content_code=16,
        technical_tags=("[16:9]",),
    )


def test_canonical_movie_key_uses_info_line_release_year() -> None:
    assert canonical_movie_key(event("Ach Egon", subtitle="Spielfilm Deutschland 1961")) == "achegon:1961"


def test_canonical_movie_key_ignores_year_in_title_when_info_line_has_none() -> None:
    assert canonical_movie_key(event("Film 1983", subtitle="Spielfilm Deutschland")) == "film1983"


@dataclass
class StaticClassifier:
    result: ClassificationResult
    calls: int = 0
    seen_rule_ids: tuple[str, ...] = ()

    async def classify(self, _event: EpgEvent, rules) -> ClassificationResult:
        self.calls += 1
        self.seen_rule_ids = tuple(rule.id for rule in rules)
        return self.result


def test_includes_film_match_from_description_and_returns_reason() -> None:
    rules = [
        FilmRuleConfig(
            id="feature-film",
            decision="include",
            mode="any",
            conditions=(RuleCondition(field="description", operator="contains", value="Spielfilm"),),
        )
    ]

    result = asyncio.run(classify_event(event("Alles gelogen", "Spielfilm Deutschland 2024"), rules))

    assert result.action == "include"
    assert result.origin == "rules"
    assert "feature-film" in result.reason
    assert result.movie_key == "allesgelogen"


def test_exclusion_rule_takes_precedence_over_include() -> None:
    rules = [
        FilmRuleConfig(
            id="all-feature-films",
            decision="include",
            mode="any",
            conditions=(RuleCondition(field="description", operator="contains", value="Spielfilm"),),
        ),
        FilmRuleConfig(
            id="exclude-kids",
            decision="exclude",
            mode="any",
            conditions=(RuleCondition(field="title", operator="contains", value="Kinder"),),
        ),
    ]

    result = asyncio.run(
        classify_event(event("Kinderfilm", "Spielfilm Deutschland 2024"), rules)
    )

    assert result.action == "exclude"
    assert "exclude-kids" in result.reason


def test_unmatched_event_uses_llm_only_above_configured_confidence() -> None:
    rules = [
        FilmRuleConfig(
            id="wanted-film",
            decision="include",
            mode="any",
            conditions=(RuleCondition(field="title", operator="contains", value="Wanted title"),),
        )
    ]
    low_confidence = StaticClassifier(
        ClassificationResult(False, 0.62, "ambiguous description", ("description",))
    )
    high_confidence = StaticClassifier(
        ClassificationResult(True, 0.94, "explicit film description", ("description",))
    )

    low = asyncio.run(classify_event(event("Unklar", "Fernsehbeitrag"), rules, low_confidence, 0.8))
    high = asyncio.run(classify_event(event("Klar", "Fernsehfilm"), rules, high_confidence, 0.8))

    assert low.action == "unresolved"
    assert low_confidence.calls == 1
    assert low_confidence.seen_rule_ids == ("wanted-film",)
    assert high.action == "include"
    assert high.origin == "llm"
    assert "LLM" in high.reason


def test_openai_compatible_classifier_sends_epg_fields_and_rules() -> None:
    requests: list[httpx.Request] = []
    content = json.dumps({
        "include": True,
        "confidence": 0.94,
        "explanation": "EPG identifies a feature film",
        "source_fields": ["description"],
    })

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    classifier = OpenAICompatibleClassifier(
        base_url="http://llm/v1",
        model="test-model",
        api_key="secret",
        transport=transport,
    )
    rules = [
        FilmRuleConfig(
            id="wanted-film",
            decision="include",
            mode="any",
            conditions=(RuleCondition(field="description", operator="contains", value="Spielfilm"),),
        )
    ]

    async def run():
        try:
            return await classifier.classify(event("Klar", "Spielfilm Deutschland 2024"), rules)
        finally:
            await classifier.close()

    result = asyncio.run(run())

    assert result.include is True
    assert result.confidence == 0.94
    assert requests[0].url.path == "/v1/chat/completions"
    assert requests[0].headers["authorization"] == "Bearer secret"
    body = json.loads(requests[0].content)
    prompt = body["messages"][1]["content"]
    assert "Spielfilm Deutschland 2024" in prompt
    assert "wanted-film" in prompt


def test_openai_classifier_rejects_invalid_structured_output() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not-json"}}]},
            request=request,
        )

    classifier = OpenAICompatibleClassifier(
        base_url="http://llm/v1",
        model="test-model",
        transport=httpx.MockTransport(handler),
    )
    rules = [
        FilmRuleConfig(
            id="wanted-film",
            decision="include",
            mode="any",
            conditions=(RuleCondition(field="title", operator="contains", value="Wanted title"),),
        )
    ]

    async def run():
        try:
            await classifier.classify(event("Unklar"), rules)
        finally:
            await classifier.close()

    with pytest.raises(ClassificationError):
        asyncio.run(run())


def test_episode_marker_uses_configured_patterns() -> None:
    patterns = AppConfig.model_fields["series"].default.episode_patterns

    assert episode_marker("Morden im Norden (74)", patterns) == "folge"
    assert episode_marker("Blood Cruise - Vampire an Bord (3/6)", patterns) == "folge-gesamt"
    assert episode_marker("Rote Rosen (4402)", patterns) == "folge"
    assert episode_marker("Hubert ohne Staller (184/18)", patterns) == "folge-gesamt"
    assert episode_marker("Serie S02E07", patterns) == "sxxexx"
    assert episode_marker("Krimi 2x07", patterns) == "nxn"
    assert episode_marker("Staffel 3, Folge 12", patterns) == "staffel-folge"
    assert episode_marker("Doku Folge 5", patterns) == "folge-textlich"


def test_episode_marker_ignores_non_episode_titles() -> None:
    patterns = AppConfig.model_fields["series"].default.episode_patterns

    # A word in parentheses must never read as an episode counter.
    assert episode_marker("Tierische (R)Evolution", patterns) is None
    # A release year inside the summary is not the title suffix.
    assert episode_marker("Interstellar", patterns) is None
    assert episode_marker("Der Graf von Monte Christo", patterns) is None
    # Year in a title fragment is not at the end of the title.
    assert episode_marker("Zurück in die Zukunft 2", patterns) is None


def test_episode_condition_matches_only_when_pattern_hits() -> None:
    rule = FilmRuleConfig(
        id="serie",
        decision="include",
        mode="all",
        conditions=(
            RuleCondition(field="title", operator="contains", value="Morden im Norden"),
            RuleCondition(field="episode", operator="equals", value="true"),
        ),
    )

    async def run(title: str):
        config = AppConfig.model_fields["series"].default
        return await classify_event(
            event(title), [rule], None, 0.0, config.episode_patterns
        )

    assert asyncio.run(run("Morden im Norden (74)")).action == "include"
    assert asyncio.run(run("Morden im Norden")).action == "unresolved"


def test_episode_condition_false_when_no_pattern_matches() -> None:
    rule = FilmRuleConfig(
        id="zdf-krimi",
        decision="include",
        mode="all",
        conditions=(
            RuleCondition(field="title", operator="contains", value="SOKO"),
            RuleCondition(field="episode", operator="equals", value="false"),
        ),
    )

    async def run(title: str):
        config = AppConfig.model_fields["series"].default
        return await classify_event(
            event(title), [rule], None, 0.0, config.episode_patterns
        )

    # ZDF crime series air without an episode counter in the title.
    assert asyncio.run(run("SOKO Stuttgart")).action == "include"
    assert asyncio.run(run("SOKO Wismar (12)")).action == "unresolved"


def test_generic_crime_rule_matches_genre_header_not_body_text() -> None:
    rules = [
        FilmRuleConfig(
            id="krimi-generic",
            decision="include",
            mode="any",
            conditions=(
                RuleCondition(field="description", operator="regex", value=r"^Krimi\w*,\s"),
                RuleCondition(field="title", operator="regex", value=r"\bkrimi|\bkripo|detektiv|tatort"),
            ),
        )
    ]

    async def run(title: str, description: str) -> str:
        return (await classify_event(event(title, description), rules)).action

    # Genre header in the first description line, unknown series name.
    assert asyncio.run(run("Ein Fall für zwei", "Krimireihe, Deutschland 2018\nPilot")) == "include"
    assert asyncio.run(run("Jenseits der Spree", "Krimiserie, Deutschland 2026\nText")) == "include"
    # The word inside body text must not match.
    assert asyncio.run(
        run("Report Mainz", "Themen u.a.:\n* Milliarden an Kriminelle?\n[PDC 20.10.]")
    ) == "unresolved"
    assert asyncio.run(
        run("hallo deutschland", "Magazin, Deutschland 2026\nTrue Crime gehört ebenso dazu")
    ) == "unresolved"
    # Crime word in the title still matches without a header.
    assert asyncio.run(run("Der Usedom-Krimi", "")) == "include"
