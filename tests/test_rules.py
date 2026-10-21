from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime

import httpx

import pytest

from dvbviewer_timer.config import FilmRuleConfig, RuleCondition
from dvbviewer_timer.domain import EpgEvent
from dvbviewer_timer.rules import (
    ClassificationError,
    ClassificationResult,
    OpenAICompatibleClassifier,
    canonical_movie_key,
    classify_event,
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
