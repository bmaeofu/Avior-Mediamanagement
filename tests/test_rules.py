from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime

import httpx

import pytest

from avior_mediamanagement.config import AppConfig, FilmRuleConfig, RuleCondition
from avior_mediamanagement.domain import EpgEvent
from avior_mediamanagement.rules import (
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


def _doku_rule() -> FilmRuleConfig:
    return FilmRuleConfig(
        id="doku-und-kultur-generic",
        decision="include",
        mode="any",
        conditions=(
            RuleCondition(field="content_code", operator="equals", value="96"),
            RuleCondition(field="content_code", operator="equals", value="112"),
            RuleCondition(field="content_code", operator="equals", value="128"),
            RuleCondition(field="content_code", operator="equals", value="144"),
        ),
    )


def test_a_documentary_series_is_included_by_its_content_code() -> None:
    """A documentary series carries an episode marker, so a keyword list misses it.

    The content code is the reliable signal: "Europa. Kontinent im Umbruch (3)"
    is an episode by the marker and a documentary by the code.
    """
    docu = event("Europa. Kontinent im Umbruch (3)", subtitle="Dokumentation")
    docu = EpgEvent(**{**docu.__dict__, "content_code": 112})

    decision = asyncio.run(classify_event(docu, [_doku_rule()]))

    assert decision.action == "include"
    assert "content_code" in decision.reason


def test_music_and_concerts_are_included_by_their_content_code() -> None:
    concert = event("Wiener Philharmoniker: Neujahrskonzert")
    concert = EpgEvent(**{**concert.__dict__, "content_code": 96})

    decision = asyncio.run(classify_event(concert, [_doku_rule()]))

    assert decision.action == "include"


def test_an_exclude_rule_still_outranks_the_content_code() -> None:
    """The exclusion list keeps working, whatever code the broadcast carries."""
    quiz = event("Wer weiß denn sowas?", subtitle="Quiz")
    quiz = EpgEvent(**{**quiz.__dict__, "content_code": 144})
    exclude = FilmRuleConfig(
        id="keine-quiz",
        decision="exclude",
        mode="any",
        conditions=(RuleCondition(field="title", operator="contains", value="Wer weiß denn sowas"),),
    )

    decision = asyncio.run(classify_event(quiz, [_doku_rule(), exclude]))

    assert decision.action == "exclude"


def test_a_slot_without_a_description_uses_the_earlier_airing_text() -> None:
    """DVBMS sends no description for some slots of the same movie.

    Matching falls back to the text of a sibling airing, while the decision keeps
    the original event, so the movie identity does not change.
    """
    rules = [
        FilmRuleConfig(
            id="doku-keywords",
            decision="include",
            mode="any",
            conditions=(RuleCondition(field="description", operator="contains", value="Doku"),),
        )
    ]
    slot = event("Ecuador, Hotspot der Artenvielfalt (1/2)", "[16:9] [SUB]   [PDC 01.11. 05:45]")

    without = asyncio.run(classify_event(slot, rules))
    with_fallback = asyncio.run(
        classify_event(slot, rules, fallback_description="Die zweiteilige Doku stellt die Biotope vor.")
    )

    assert without.action == "unresolved"
    assert with_fallback.action == "include"
    assert with_fallback.event.description == slot.description
    assert with_fallback.movie_key == canonical_movie_key(slot)


def test_the_episode_number_is_exposed_to_the_rule_engine() -> None:
    """A threshold rule needs the counter, not just "is an episode"."""
    from avior_mediamanagement.config import EpisodePattern
    from avior_mediamanagement.rules import episode_number

    patterns = (
        EpisodePattern(name="folge-gesamt", pattern=r"\s*\(\s*\d{1,6}\s*/\s*\d{1,6}\s*\)\s*$"),
        EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),
    )

    assert episode_number("In aller Freundschaft (1042)", patterns) == "1042"
    assert episode_number("Unbekanntes Madagaskar (1/2)", patterns) == "1"
    assert episode_number("Ein Film ohne Zähler", patterns) is None


def test_an_episode_threshold_rule_compares_numbers() -> None:
    from avior_mediamanagement.config import EpisodePattern

    patterns = (EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),)
    rules = [
        FilmRuleConfig(
            id="ab-1000",
            decision="include",
            mode="all",
            conditions=(
                RuleCondition(field="title", operator="regex", value=r"^Serie\s*\("),
                RuleCondition(field="episode_number", operator="at_least", value="1000"),
            ),
        )
    ]

    high = asyncio.run(classify_event(event("Serie (1042)", "Text"), rules, None, 0.0, patterns))
    low = asyncio.run(classify_event(event("Serie (998)", "Text"), rules, None, 0.0, patterns))

    assert high.action == "include"
    assert low.action == "unresolved"


def test_prefix_and_suffix_operators_ignore_case_and_do_not_need_escaping() -> None:
    """A title family is a prefix, not a regex: "Lokalzeit*" without metacharacters."""
    prefix = FilmRuleConfig(
        id="kein-lokalzeit",
        decision="exclude",
        mode="any",
        conditions=(RuleCondition(field="title", operator="begins_with", value="lokalzeit"),),
    )

    excluded = asyncio.run(classify_event(event("LOKALZEIT Bergisches Land"), [prefix]))
    kept = asyncio.run(classify_event(event("Tatort: Der Fall"), [prefix]))

    assert excluded.action == "exclude"
    assert "kein-lokalzeit" in excluded.reason
    assert kept.action == "unresolved"

    suffix = FilmRuleConfig(
        id="nachtprogramm",
        decision="exclude",
        mode="any",
        conditions=(RuleCondition(field="title", operator="ends_with", value="Nachtprogramm"),),
    )

    assert asyncio.run(classify_event(event("Tatort: Nachtprogramm"), [suffix])).action == "exclude"
    assert asyncio.run(classify_event(event("Nachtprogramm: Tatort"), [suffix])).action == "unresolved"


def test_a_trailing_space_prefix_survives_the_round_trip_and_stops_at_the_word() -> None:
    """`begins_with "Lokalzeit "` excludes the regional variants but not "Lokalzeitung".

    YAML drops trailing spaces from an unquoted scalar, so the editor must quote
    the value when it writes the file; otherwise the operator would silently
    widen to a bare prefix.
    """
    import yaml

    rule = FilmRuleConfig(
        id="kein-lokalzeit",
        decision="exclude",
        mode="any",
        conditions=(RuleCondition(field="title", operator="begins_with", value="Lokalzeit "),),
    )

    assert asyncio.run(classify_event(event("Lokalzeit Bergisches Land"), [rule])).action == "exclude"
    assert asyncio.run(classify_event(event("Lokalzeit aus Dortmund"), [rule])).action == "exclude"
    assert asyncio.run(classify_event(event("Lokalzeitung"), [rule])).action == "unresolved"

    written = yaml.safe_dump(rule.model_dump(mode="json"), allow_unicode=True)
    restored = yaml.safe_load(written)
    assert restored["conditions"][0]["value"] == "Lokalzeit "
    assert FilmRuleConfig.model_validate(restored).conditions[0].operator == "begins_with"


def test_not_contains_matches_an_empty_field_but_not_an_absent_one() -> None:
    """An empty text does not contain the term; a field that does not exist never matches."""
    rule = FilmRuleConfig(
        id="keine-wiederholung",
        decision="include",
        mode="all",
        conditions=(
            RuleCondition(field="subtitle", operator="contains", value="Spielfilm"),
            RuleCondition(field="title", operator="not_contains", value="wiederholung"),
        ),
    )

    included = asyncio.run(classify_event(event("Tatort", subtitle="Spielfilm Deutschland 2024"), [rule]))
    repeated = asyncio.run(
        classify_event(event("Tatort: Wiederholung", subtitle="Spielfilm Deutschland 2024"), [rule])
    )

    assert included.action == "include"
    assert "keine-wiederholung" in included.reason
    assert repeated.action == "unresolved"

    # An empty description is a value, so "does not contain" holds there.
    without_text = FilmRuleConfig(
        id="ohne-spielfilm-text",
        decision="include",
        mode="all",
        conditions=(RuleCondition(field="description", operator="not_contains", value="Spielfilm"),),
    )
    assert asyncio.run(classify_event(event("Tatort"), [without_text])).action == "include"

    # episode_number is absent without a marker, and an absent field never matches.
    absent_field = FilmRuleConfig(
        id="ohne-folgennummer",
        decision="include",
        mode="all",
        conditions=(RuleCondition(field="episode_number", operator="not_contains", value="1"),),
    )
    assert asyncio.run(classify_event(event("Tatort"), [absent_field])).action == "unresolved"


def test_the_season_field_reads_the_standardised_marker() -> None:
    """A broadcaster switching from "(1042)" to "(S29/E01)" needs a season rule."""
    from avior_mediamanagement.rules import season_number

    patterns = AppConfig.model_validate(
        {
            "server": {"base_url": "http://dvbms:8089"},
            "media": {"search_paths": ["/media/tv"]},
            "channels": [],
            "film_rules": [],
            "quality": {
                "duration_tolerance_percent": 20,
                "resolution_min_improvement_percent": 20,
                "audio_accuracy": "medium",
            },
            "timer": {
                "max_open_timers_per_movie": 2,
                "pre_minutes": 2,
                "post_minutes": 2,
                "recording_folder": "Auto",
                "recording_format": 2,
                "priority": 50,
                "after_process": None,
                "reconciliation_interval_seconds": 300,
            },
        }
    ).series.episode_patterns

    assert season_number("In aller Freundschaft (S29/E01)", patterns) == "29"
    assert season_number("In aller Freundschaft (S29 E01)", patterns) == "29"
    assert season_number("In aller Freundschaft (Staffel 3, Folge 12)", patterns) == "3"
    assert season_number("In aller Freundschaft (1042)", patterns) is None

    rule = FilmRuleConfig(
        id="iaf-ab-s29",
        decision="include",
        mode="all",
        conditions=(
            RuleCondition(field="title", operator="contains", value="In aller Freundschaft ("),
            RuleCondition(field="season", operator="at_least", value="29"),
        ),
    )

    included = asyncio.run(classify_event(event("In aller Freundschaft (S29/E01)"), [rule], None, 1.0, patterns))
    earlier = asyncio.run(classify_event(event("In aller Freundschaft (S28/E12)"), [rule], None, 1.0, patterns))

    assert included.action == "include"
    assert earlier.action == "unresolved"


def test_a_contains_value_accepts_several_terms() -> None:
    """A keyword list needs one condition, not one per keyword."""
    rule = FilmRuleConfig(
        id="film-words",
        decision="include",
        mode="any",
        conditions=(
            RuleCondition(
                field="description",
                operator="contains",
                value="Spielfilm|Fernsehfilm|  Animationsfilm  ",
            ),
        ),
    )

    assert asyncio.run(classify_event(event("A", description="Spielfilm Deutschland 2024"), [rule])).action == "include"
    assert asyncio.run(classify_event(event("B", description="Ein Fernsehfilm aus Wien"), [rule])).action == "include"
    assert asyncio.run(classify_event(event("C", description="Animationsfilm für Kinder"), [rule])).action == "include"
    assert asyncio.run(classify_event(event("D", description="Ein Krimi"), [rule])).action == "unresolved"

    excluded = FilmRuleConfig(
        id="kein-filmwort",
        decision="include",
        mode="all",
        conditions=(
            RuleCondition(field="title", operator="contains", value="Tatort"),
            RuleCondition(field="description", operator="not_contains", value="Spielfilm|Fernsehfilm"),
        ),
    )
    assert asyncio.run(classify_event(event("Tatort", description="Ein Krimi"), [excluded])).action == "include"
    assert asyncio.run(classify_event(event("Tatort", description="Ein Spielfilm"), [excluded])).action == "unresolved"


def test_the_weekday_field_matches_the_airing_day() -> None:
    """A rule can pick the days: "sat|sun" for a weekly show."""
    rule = FilmRuleConfig(
        id="wochenende",
        decision="include",
        mode="all",
        conditions=(
            RuleCondition(field="title", operator="contains", value="Maus"),
            RuleCondition(field="weekday", operator="regex", value="^(sat|sun)$"),
        ),
    )

    from dataclasses import replace as replace_event

    saturday = replace_event(
        event("Die Sendung mit der Maus"),
        start=datetime(2026, 10, 24, 11, 30),
        stop=datetime(2026, 10, 24, 12, 0),
    )
    sunday = replace_event(
        saturday, start=datetime(2026, 10, 25, 11, 30), stop=datetime(2026, 10, 25, 12, 0)
    )
    monday = replace_event(
        saturday, start=datetime(2026, 10, 26, 11, 30), stop=datetime(2026, 10, 26, 12, 0)
    )

    assert asyncio.run(classify_event(saturday, [rule])).action == "include"
    assert asyncio.run(classify_event(sunday, [rule])).action == "include"
    assert asyncio.run(classify_event(monday, [rule])).action == "unresolved"
