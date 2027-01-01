"""The prepared procedures: catalogue, library search, lookup, planned window."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from avior_mediamanagement.domain import EpgEvent
from avior_mediamanagement.library import LibraryIndex, MovieFile
from avior_mediamanagement.procedures import (
    catalogue,
    library_search,
    library_series,
    lookup,
    plan_summary,
    planned,
    recommend,
    resolve_include,
    series_episodes,
)

from tests.test_app import FakeAviorDb, FakeDvbms, empty_library, write_config


def event(title: str, subtitle: str, start: datetime) -> EpgEvent:
    return EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id=f"e-{title}-{start:%d%H}",
        pdc=None,
        channel_name="ZDF HD (AC3,deu)",
        title=title,
        subtitle=subtitle,
        description="",
        content_code=None,
        technical_tags=(),
        start=start,
        stop=start + timedelta(minutes=90),
    )


def decision(title: str, subtitle: str, start: datetime, *, rule="include", plan="add", reason=""):
    return {
        "event": event(title, subtitle, start),
        "action": rule,
        "timer_action": plan,
        "timer_reason": reason,
        "is_series": False,
    }


def timer(title: str, subtitle: str, start: datetime, *, reason="new matching movie"):
    return {
        "title": title,
        "subtitle": subtitle,
        "start": start.isoformat(),
        "channel_name": "ZDF HD (AC3,deu)",
        "reason": reason,
        "recording": False,
        "runtime_minutes": 90,
    }


def recording(name: str, width: int = 1280, height: int = 720) -> MovieFile:
    return MovieFile(
        path=Path("/media/tv/FilmeHD1") / f"{name}.mkv",
        canonical_key="".join(character for character in name.casefold() if character.isalnum()),
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=5400.0,
        width=width,
        height=height,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        info_line="Krimireihe, Deutschland 2025",
    )


TODAY = date(2026, 10, 30)


def test_a_planned_airing_is_reported_as_planned() -> None:
    result = lookup(
        "Stralsund",
        decisions=[decision("Stralsund - Dunkle Tiefen", "Krimireihe", datetime(2026, 10, 31, 20, 15))],
        timer_rows=[timer("Stralsund - Dunkle Tiefen", "Krimireihe", datetime(2026, 10, 31, 20, 13))],
        library=[],
        today=TODAY,
    )

    match = result["matches"][0]
    assert match["verdict"] == "planned"
    assert match["timer"]["next_start"] == "2026-10-31T20:13:00"
    assert match["epg"]["airings"] == 1


def test_a_recording_without_a_timer_is_have_it() -> None:
    result = lookup(
        "Stralsund",
        decisions=[decision("Stralsund - Tote Träume", "Krimireihe", datetime(2026, 11, 16, 22, 15), plan="skip")],
        timer_rows=[],
        library=[recording("Stralsund - Tote Träume")],
        today=TODAY,
    )

    match = result["matches"][0]
    assert match["verdict"] == "have_it"
    assert match["library"]["count"] == 1
    assert match["library"]["best"] == "1280x720"


def test_an_airing_without_timer_or_copy_is_unplanned() -> None:
    result = lookup(
        "Terra X",
        decisions=[decision("Terra X", "Dokumentation", datetime(2026, 11, 4, 22, 0), plan="unresolved")],
        timer_rows=[],
        library=[],
        today=TODAY,
    )

    assert result["matches"][0]["verdict"] == "airing_not_planned"


def test_only_missing_drops_planned_and_recorded_works() -> None:
    result = lookup(
        "Stralsund",
        decisions=[
            decision("Stralsund - Dunkle Tiefen", "Krimireihe", datetime(2026, 10, 31, 20, 15)),
            decision("Stralsund - Tote Träume", "Krimireihe", datetime(2026, 11, 16, 22, 15)),
            decision("Stralsund - Neue Folge", "Krimireihe", datetime(2026, 11, 20, 20, 15), plan="unresolved"),
        ],
        timer_rows=[timer("Stralsund - Dunkle Tiefen", "Krimireihe", datetime(2026, 10, 31, 20, 13))],
        library=[recording("Stralsund - Tote Träume")],
        only_missing=True,
        today=TODAY,
    )

    assert [match["title"] for match in result["matches"]] == ["Stralsund - Neue Folge"]


def test_kind_filters_on_the_info_line() -> None:
    result = lookup(
        "Spielfilme",
        decisions=[
            decision("Kleine Spielfilme", "Spielfilm USA 1970", datetime(2026, 11, 3, 21, 0)),
            decision("Kleine Spielfilme", "Dokumentation, Deutschland 2024", datetime(2026, 11, 4, 22, 0)),
        ],
        timer_rows=[],
        library=[],
        kind="spielfilm",
        today=TODAY,
    )

    assert result["matches"][0]["epg"]["airings"] == 1


def test_the_date_window_limits_airings() -> None:
    result = lookup(
        "Terra X",
        decisions=[
            decision("Terra X", "Dokumentation", datetime(2026, 11, 4, 22, 0)),
            decision("Terra X", "Dokumentation", datetime(2026, 11, 20, 22, 0)),
        ],
        timer_rows=[],
        library=[],
        start_from=date(2026, 11, 4),
        start_to=date(2026, 11, 5),
        today=TODAY,
    )

    assert result["matches"][0]["epg"]["airings"] == 1


def test_an_empty_query_returns_nothing() -> None:
    assert lookup("  ", decisions=[], timer_rows=[], library=[])["matches"] == []


def test_the_limit_reports_that_it_cut() -> None:
    decisions = [
        decision(f"Stralsund - Folge {index}", "Krimireihe", datetime(2026, 11, 1, 20, index))
        for index in range(5)
    ]

    result = lookup("Stralsund", decisions=decisions, timer_rows=[], library=[], limit=2, today=TODAY)

    assert len(result["matches"]) == 2
    assert result["truncated"] is True


def test_planned_lists_timers_in_the_window() -> None:
    rows = [
        timer("Krimi A", "Krimireihe", datetime(2026, 11, 2, 20, 15)),
        timer("Spielfilm B", "Spielfilm", datetime(2026, 11, 3, 20, 15)),
        timer("Zu spät", "Krimireihe", datetime(2026, 12, 1, 20, 15)),
    ]

    result = planned(rows, start_from=date(2026, 11, 2), start_to=date(2026, 11, 8), kind="krimi")

    assert [row["title"] for row in result["new"] + result["existing"]] == ["Krimi A"]


def test_the_catalogue_documents_parameters_and_results() -> None:
    names = {procedure["name"] for procedure in catalogue()}

    assert names == {
        "lookup",
        "library_search",
        "mediathek_search",
        "film_db_search",
        "planned_recordings",
        "plan_summary",
        "recommend_films",
        "series_episodes",
        "include_broadcast",
        "service_status",
        "reconcile",
        "query",
    }
    for procedure in catalogue():
        assert procedure["path"].startswith(("/api/", "/movie-db/api/"))
        assert procedure["returns"], procedure["name"]
        if procedure["name"] not in {"service_status", "plan_summary"}:
            # A status or summary question has nothing to ask.
            assert procedure["parameters"], procedure["name"]
    # A title lookup without a query is meaningless. library_search accepts an
    # empty query on purpose: "how many crime titles are there" is a genre
    # question, and the count must not depend on a title fragment.
    procedure = next(entry for entry in catalogue() if entry["name"] == "lookup")
    assert any(parameter["required"] for parameter in procedure["parameters"])
    library_entry = next(entry for entry in catalogue() if entry["name"] == "library_search")
    assert {"q", "kind", "limit"} <= {
        parameter["name"] for parameter in library_entry["parameters"]
    }
    mediathek_entry = next(entry for entry in catalogue() if entry["name"] == "mediathek_search")
    assert {
        "q",
        "channel",
        "topic",
        "min_minutes",
        "max_minutes",
        "min_rating",
        "max_rating",
        "future",
        "sort",
        "offset",
        "limit",
    } <= {parameter["name"] for parameter in mediathek_entry["parameters"]}


def test_the_mediathek_tool_separates_total_page_size_and_incompleteness() -> None:
    """Counts, page size and a capped candidate set need their own fields."""
    entry = next(item for item in catalogue() if item["name"] == "mediathek_search")
    returns = entry["returns"]

    assert "total" in returns
    assert "total_exact" in returns
    assert "returned" in returns
    assert "limit" in returns
    assert "lower bound" in returns["total_exact"]
    assert returns["total_exact"] != returns["total"]
    # `future` widens the set; the wording must not read as future-only.
    future = next(
        parameter for parameter in entry["parameters"] if parameter["name"] == "future"
    )
    assert "never restricts it to future-only" in future["description"]
    # Ausgestrahlt is a calendar day of the service timezone, not a UTC boundary.
    from_date = next(
        parameter
        for parameter in entry["parameters"]
        if parameter["name"] == "from_date"
    )
    assert "service timezone" in from_date["description"]


@pytest.mark.slow
def test_the_api_serves_the_catalogue_and_the_library(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    movie = recording("Stralsund - Tote Träume")
    library = LibraryIndex(
        movies=(movie,),
        by_canonical_key={movie.canonical_key: (movie,)},
        scan_errors=(),
        by_name_key={movie.canonical_key: (movie,)},
        scanned_at=datetime(2026, 10, 29, 22, 30),
    )
    app = create_app_with(tmp_path, FakeDvbms(), lambda roots, **_kwargs: library)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                procedures_response = await web.get("/api/procedures")
                library_response = await web.get("/api/library?q=stralsund")
                lookup_response = await web.get("/api/lookup?q=stralsund")
                planned_response = await web.get("/api/planned")
                return procedures_response, library_response, lookup_response, planned_response

    procedures_response, library_response, lookup_response, planned_response = asyncio.run(run())

    assert procedures_response.status_code == 200
    assert len(procedures_response.json()["procedures"]) == 12
    assert library_response.status_code == 200
    assert library_response.json()["total"] == 1
    assert library_response.json()["returned"] == 1
    assert library_response.json()["recordings"][0]["name"] == "Stralsund - Tote Träume"
    assert lookup_response.status_code == 200
    assert lookup_response.json()["query"] == "stralsund"
    assert planned_response.status_code == 200
    assert planned_response.json()["from"] <= planned_response.json()["to"]


@pytest.mark.slow
def test_an_unknown_scope_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app_with(tmp_path, FakeDvbms(), empty_library)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                return await web.get("/api/lookup?q=x&scope=everything")

    assert asyncio.run(run()).status_code == 422


def create_app_with(tmp_path: Path, dvbms, scanner):

    return create_app(
        tmp_path / "config.yaml",
        tmp_path / "state",
        client=dvbms,
        avior_db=None,
        library_scanner=scanner,
        start_scheduler=False,
    )


def create_app(*args, **kwargs):
    """The app without the login gate: these tests drive the endpoints."""
    from avior_mediamanagement.app import create_app as factory

    kwargs.setdefault("require_auth", False)
    return factory(*args, **kwargs)


def test_the_tool_spec_carries_the_genre_enum() -> None:
    from avior_mediamanagement.chat import _tool_spec

    lookup_spec = next(entry for entry in catalogue() if entry["name"] == "lookup")
    spec = _tool_spec(lookup_spec)

    kind = spec["function"]["parameters"]["properties"]["kind"]
    assert kind["enum"] == ["krimi", "spielfilm", "doku"]


def test_the_chat_runs_a_tool_and_returns_its_reply() -> None:
    import httpx

    from avior_mediamanagement.chat import chat

    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if any(message["role"] == "tool" for message in body["messages"]):
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "Wir haben Stralsund - Tote Träume in 1280x720.",
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup",
                                        "arguments": json.dumps({"q": "Stralsund"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    async def run_tool(name: str, arguments: dict) -> dict:
        calls.append((name, arguments))
        return {"matches": [{"title": "Stralsund - Tote Träume", "verdict": "have_it"}]}

    async def run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[{"base_url": "http://model.test/v1", "model": "test-model"}],
                messages=[{"role": "user", "content": "Haben wir Stralsund?"}],
                run_tool=run_tool,
                client=client,
            )

    result = asyncio.run(run())

    assert calls == [("lookup", {"q": "Stralsund"})]
    assert "1280x720" in result["reply"]
    assert result["tool_calls"][0]["name"] == "lookup"
    assert result["served_by"]["model"] == "test-model"


def test_the_reasoning_setting_maps_to_both_dialects() -> None:
    """none is the off switch: think=false natively, reasoning_effort=none otherwise."""
    import httpx

    from avior_mediamanagement.chat import _turn

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        if str(request.url).endswith("/api/chat"):
            return httpx.Response(200, json={"message": {"content": "ok", "tool_calls": []}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async def run(api: str) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await _turn(
                client,
                {
                    "base_url": "http://model.test",
                    "model": "m",
                    "api": api,
                    "num_ctx": 8192,
                    "reasoning": "none",
                },
                [{"role": "user", "content": "hi"}],
                [],
                30,
            )

    asyncio.run(run("ollama"))
    asyncio.run(run("openai"))

    native, compatible = bodies
    assert native["think"] is False
    assert native["options"]["num_ctx"] == 8192
    assert compatible["reasoning_effort"] == "none"
    assert "think" not in compatible


@pytest.mark.slow
def test_the_library_index_survives_a_restart(tmp_path: Path) -> None:
    """A restart must not answer "we have nothing" until the next cycle."""
    from avior_mediamanagement.library import build_index, library_from_payload, library_payload

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    movie = recording("Stralsund - Tote Träume")
    library = build_index(
        [movie],
        scanned_roots=["/media/tv"],
        root_counts={"/media/tv": 1},
        scanned_at=datetime(2026, 10, 29, 22, 30),
    )

    first = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, **_kwargs: library,
        start_scheduler=False,
    )

    async def cycle() -> None:
        async with first.router.lifespan_context(first):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=first), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")

    asyncio.run(cycle())
    assert (tmp_path / "state" / "library-index.json").is_file()

    restored = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda roots, **_kwargs: library,
        start_scheduler=False,
    )

    assert restored.state.timer_service.last_library_count == 1
    assert restored.state.timer_service.last_library_scanned_at == datetime(2026, 10, 29, 22, 30)
    assert library_from_payload(library_payload(library)) is not None


@pytest.mark.slow
def test_an_unreadable_library_file_is_not_fatal(tmp_path: Path) -> None:
    from avior_mediamanagement.library import library_from_payload

    assert library_from_payload("nonsense") is None
    assert library_from_payload({"movies": "nope"}) is None

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    state = tmp_path / "state"
    state.mkdir()
    (state / "library-index.json").write_text("{ not json", encoding="utf-8")

    app = create_app(
        config_path,
        state,
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    assert app.state.timer_service.last_library is None


@pytest.mark.slow
def test_a_replan_reuses_the_snapshot_and_the_library(tmp_path: Path) -> None:
    """A rule change needs classify, plan and commit - not a fetch and a scan."""

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    scans: list[bool] = []

    def scanner(roots, **_kwargs):
        scans.append(True)
        return LibraryIndex((), {}, ())

    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=scanner,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                before = dvbms.epg_reads
                replan = await web.post("/api/replan")
                return before, replan

    before, replan = asyncio.run(run())

    assert replan.status_code == 200
    assert replan.json()["status"] == "ok"
    # One scan for the first cycle, none for the replan.
    assert len(scans) == 1
    assert dvbms.epg_reads == before, "the replan must not read the EPG again"


@pytest.mark.slow
def test_a_dry_run_plans_without_writing(tmp_path: Path) -> None:
    """After a rule change: the dry run reports, the replan applies."""
    import yaml


    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()

    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, **_kwargs: LibraryIndex((), {}, ()),
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                scheduled = len(dvbms.timers)
                # The rule now excludes what it used to include.
                data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
                data["film_rules"][0]["decision"] = "exclude"
                config_path.write_text(
                    yaml.safe_dump(data, allow_unicode=True), encoding="utf-8"
                )
                dry = await web.post("/api/replan?dry_run=true")
                after_dry = len(dvbms.timers)
                real = await web.post("/api/replan")
                return scheduled, dry, after_dry, real, len(dvbms.timers)

    scheduled, dry, after_dry, real, after_real = asyncio.run(run())

    assert scheduled >= 1
    assert dry.status_code == 200
    assert after_dry == scheduled, "a dry run must not touch DVBMS"
    body = dry.json()
    assert body["timers_deleted"] >= 1, "the preview must report the deletion"
    assert body["timers_edited"] == 0
    assert real.status_code == 200
    assert after_real < scheduled, "the replan applies the new rule"


@pytest.mark.slow
def test_a_run_records_how_many_timers_it_left_managed(tmp_path: Path) -> None:
    """Run history answers "how many timers did this cycle leave behind"."""

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, **_kwargs: LibraryIndex((), {}, ()),
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                return await web.get("/api/runs?limit=1")

    response = asyncio.run(run())

    assert response.status_code == 200
    runs = response.json()
    assert len(runs) == 1
    assert runs[0]["managed_timers"] == 1


def test_only_missing_says_nothing_is_missing_instead_of_empty() -> None:
    """An empty result under the filter is the finding, not a lack of data."""
    result = lookup(
        "Stralsund",
        decisions=[
            decision("Stralsund - Dunkle Tiefen", "Krimireihe", datetime(2026, 10, 31, 20, 15)),
            decision("Stralsund - Tote Träume", "Krimireihe", datetime(2026, 11, 16, 22, 15)),
        ],
        timer_rows=[timer("Stralsund - Dunkle Tiefen", "Krimireihe", datetime(2026, 10, 31, 20, 13))],
        library=[recording("Stralsund - Tote Träume")],
        only_missing=True,
        today=TODAY,
    )

    assert result["matches"] == []
    assert result["filtered_out"] == 2
    assert "Nothing is missing" in result["hint"]


def test_lookup_filters_timers_by_genre_without_crashing() -> None:
    """The timer branch must read the timer, not the airing loop's variable."""
    result = lookup(
        "Van der Valk",
        decisions=[],
        timer_rows=[
            {
                "title": "Kommissar Van der Valk - Freiheit in Amsterdam",
                "subtitle": "Freiheit in Amsterdam",
                "start": "2026-11-24T22:13:00",
                "channel_name": "WDR HD Köln",
                "recording": False,
            }
        ],
        library=[],
        scope="timer",
        kind="krimi",
        today=TODAY,
    )

    assert [match["title"] for match in result["matches"]] == [
        "Kommissar Van der Valk - Freiheit in Amsterdam"
    ]


def test_lookup_uses_the_recorded_series_genre_for_an_airing() -> None:
    result = lookup(
        "Rätsel der Antike",
        decisions=[decision("Rätsel der Antike", "Teil 2", datetime(2026, 11, 4, 22, 0))],
        timer_rows=[],
        library=[],
        scope="epg",
        kind="doku",
        today=TODAY,
        genres_by_series={"rätsel der antike": "doku"},
    )

    assert [match["title"] for match in result["matches"]] == ["Rätsel der Antike"]


def test_only_missing_is_ignored_for_a_library_scope() -> None:
    """It would hide the very rows the caller asked for."""
    result = lookup(
        "Stralsund",
        decisions=[],
        timer_rows=[],
        library=[recording("Stralsund - Tote Träume")],
        scope="library",
        only_missing=True,
        today=TODAY,
    )

    assert [match["title"] for match in result["matches"]] == ["Stralsund - Tote Träume"]
    assert result["filter_ignored"] is True


def test_the_plan_summary_counts_the_skip_reasons() -> None:
    summary = plan_summary(
        [
            {"timer_action": "skip", "timer_reason": "an existing copy already matches at 1280x720"},
            {"timer_action": "skip", "timer_reason": "an existing copy already matches at 1280x720"},
            {"timer_action": "skip", "timer_reason": "acceptable existing movie"},
            {"timer_action": "skip", "timer_reason": "a copy at this quality is already in the library"},
            {
                "timer_action": "skip",
                "timer_reason": (
                    "existing copy is 5.1 at 1920x1080; the airing offers stereo "
                    "at 1280x720; discarded"
                ),
            },
            {"timer_action": "skip", "timer_reason": "max_open_timers_per_movie reached"},
            {
                "timer_action": "skip",
                "timer_reason": "another airing of this movie is the better recording",
            },
            {"timer_action": "add", "timer_reason": "new matching movie"},
            {"timer_action": "keep", "timer_reason": "timer already scheduled"},
        ]
    )

    assert summary["decisions"] == 9
    assert summary["by_action"]["skip"] == 7
    assert summary["prevented_by_acceptable_copy"] == 5
    assert summary["prevented_by_acceptable_copy_detail"] == {
        "an existing copy already matches at 1280x720": 2,
        "acceptable existing movie": 1,
        "a copy at this quality is already in the library": 1,
        "existing copy is 5.1 at 1920x1080; the airing offers stereo at 1280x720; discarded": 1,
    }
    assert summary["skipped_by_reason"]["max_open_timers_per_movie reached"] == 1
    assert (
        summary["skipped_by_reason"]["another airing of this movie is the better recording"] == 1
    )
    assert "add" in summary["by_action"]


@pytest.mark.slow
def test_the_llm_context_defines_every_tool_it_ships_with(tmp_path: Path) -> None:
    """The glossary must not drift away from the catalogue."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app_with(tmp_path, FakeDvbms(), empty_library)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                return await web.get("/api/llm-context")

    response = asyncio.run(run())

    assert response.status_code == 200
    body = response.text
    assert "Media-Library" in body
    assert "/media/transcoded/HD720" in body
    for procedure in catalogue():
        assert f"`{procedure['name']}`" in body, procedure["name"]


def test_a_title_is_resolved_to_its_airing() -> None:
    decisions = [
        {"event": event("Rebecca", "Spielfilm USA 1940", datetime(2026, 11, 1, 20, 15)),
         "action": "include", "movie_key": "rebecca"},
        {"event": event("Rebecca", "Spielfilm USA 1940", datetime(2026, 11, 5, 22, 0)),
         "action": "include", "movie_key": "rebecca"},
    ]

    resolved = resolve_include(decisions, "Rebecca")

    assert resolved["matches"] == 2
    assert resolved["event"].start == datetime(2026, 11, 1, 20, 15), "die früheste zählt"


def test_the_day_narrows_the_choice() -> None:
    decisions = [
        {"event": event("Rebecca", "", datetime(2026, 11, 1, 20, 15)), "action": "include"},
        {"event": event("Rebecca", "", datetime(2026, 11, 5, 22, 0)), "action": "include"},
    ]

    resolved = resolve_include(decisions, "Rebecca", start="2026-11-05")

    assert resolved["matches"] == 1
    assert resolved["event"].start.day == 5


def test_an_unknown_title_resolves_to_nothing() -> None:
    resolved = resolve_include([], "Gibt es nicht")

    assert resolved["matches"] == 0
    assert resolved["event"] is None
    assert "keine Sendung" in str(resolved["reason"])


def test_series_episodes_splits_library_plan_and_airings() -> None:
    """One series, three questions: what we hold, what is planned, what airs."""
    library = [
        recording("Kommissar Van der Valk - Freiheit in Amsterdam"),
        recording("Kommissar Van der Valk - Erlösung in Amsterdam"),
        recording("Ein anderer Film"),
    ]
    timers = [
        {
            "title": "Kommissar Van der Valk - Freiheit in Amsterdam",
            "start": "2026-11-24T22:13:00",
            "channel_name": "WDR HD Köln",
            "recording": False,
        },
        {
            "title": "Ein anderer Film",
            "start": "2026-11-26T20:13:00",
            "channel_name": "ARD",
            "recording": False,
        },
    ]
    decisions = [
        decision(
            "Kommissar Van der Valk - Neues Ufer",
            "Krimireihe",
            datetime(2026, 11, 20, 20, 15),
            plan="skip",
        ),
        decision("Ein anderer Film", "", datetime(2026, 11, 20, 20, 15)),
    ]

    result = series_episodes(
        "Kommissar Van der Valk",
        decisions=decisions,
        timer_rows=timers,
        library=library,
        patterns=(),
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 2
    assert result["planned_count"] == 1
    assert result["airing_count"] == 1
    assert [row["episode"] for row in result["library"]] == [
        "Erlösung in Amsterdam",
        "Freiheit in Amsterdam",
    ]
    assert all(row["nfo_status"] == "missing" for row in result["library"])
    assert result["airing"][0]["title"] == "Kommissar Van der Valk - Neues Ufer"
    assert result["airing"][0]["plan"] == "skip"


def test_series_episodes_reports_simplified_nfo_status() -> None:
    missing = recording("Wilder - Ohne NFO")
    check = replace(recording("Wilder - Prüfen"), nfo_modified=1.0)
    ok = replace(recording("Wilder - Gut"), nfo_modified=1.0)
    metadata = {
        check.path.as_posix(): {
            "nfo_status": "Check nfo file (year_difference=3)",
            "nfo_mtime": 1.0,
        },
        ok.path.as_posix(): {"nfo_status": "nfo file ok", "nfo_mtime": 1.0},
    }
    result = series_episodes(
        "Wilder",
        decisions=[],
        timer_rows=[],
        library=[missing, check, ok],
        patterns=(),
        indexed_metadata=metadata,
        read_sidecars=False,
        today=date(2026, 11, 1),
    )
    statuses = {row["episode"]: row["nfo_status"] for row in result["library"]}
    assert statuses == {"Ohne NFO": "missing", "Prüfen": "check", "Gut": "ok"}


def test_series_episodes_pages_releases_after_filtering_and_matching_the_full_guide() -> None:
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.series_catalog import EpisodeGuide

    guide = EpisodeGuide.from_entries([
        {"running": 8, "season": 2, "episode": 1, "title": "Original", "first_aired": "2026-10-29"},
        {"running": 9, "season": 2, "episode": 2, "title": "Überraschung!", "first_aired": "2026-10-30"},
        {"running": 10, "season": 2, "episode": 3, "title": "Fehlt", "first_aired": "2026-10-30"},
        {"running": 11, "season": 2, "episode": 4, "title": "Morgen", "first_aired": "2026-10-31"},
        {"running": 12, "season": 2, "episode": 5, "title": "Offen", "first_aired": None},
        {"running": 13, "season": 2, "episode": 6, "title": "Unbekannt"},
    ])
    marked = recording("Wilder (S02_E01) - Anderer Titel")
    titled = recording("Wilder (10) - Überraschung")
    options = dict(
        decisions=[], timer_rows=[], library=[marked, titled, recording("Wilder - Morgen")],
        episode_guide=guide, today=TODAY, read_sidecars=False,
        patterns=load_config("config.example.yaml", {}).series.episode_patterns,
    )
    result = series_episodes("Wilder", order="first_aired", limit=2, **options)
    assert result == {
        "series": "Wilder", "key": "wilder", "order": "first_aired",
        "total": 3, "returned": 2, "offset": 0, "limit": 2,
        "undated_count": 2, "guide_episode_count": 6,
        "rows": [
            {"episode": "Fehlt", "number": 10, "season": 2, "episode_in_season": 3,
             "first_aired": "2026-10-30", "in_library": False},
            {"episode": "Überraschung!", "number": 9, "season": 2, "episode_in_season": 2,
             "first_aired": "2026-10-30", "in_library": True, "path": str(titled.path)},
        ],
    }
    page = series_episodes("Wilder", order="first_aired", limit=2, offset=2, **options)
    assert page["total"] == 3 and page["returned"] == 1
    assert page["rows"][0]["path"] == str(marked.path)
    owned = series_episodes("Wilder", order="first_aired_owned", **options)
    assert [row["number"] for row in owned["rows"]] == [9, 8]
    assert owned["total"] == 2


def test_series_episodes_does_not_claim_ambiguous_or_conflicting_titles() -> None:
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.series_catalog import EpisodeGuide

    guide = EpisodeGuide.from_entries([
        {"running": 1, "season": 1, "episode": 1, "title": "Pilot", "first_aired": "2025-01-01"},
        {"running": 2, "season": 2, "episode": 1, "title": "Pilot", "first_aired": "2026-01-01"},
    ])
    result = series_episodes(
        "Wilder", decisions=[], timer_rows=[], order="first_aired_owned", episode_guide=guide,
        patterns=load_config("config.example.yaml", {}).series.episode_patterns,
        library=[recording("Wilder - Pilot"), recording("Wilder (1) - Fremd"),
                 recording("Wilder (2) - Pilot")], read_sidecars=False, today=TODAY,
    )
    assert [row["number"] for row in result["rows"]] == [2]


def test_series_episodes_does_not_substitute_recordings_for_missing_release_dates() -> None:
    from avior_mediamanagement.series_catalog import EpisodeGuide

    movie = recording("Wilder - Pilot")
    guide = EpisodeGuide.from_entries([{"season": 1, "episode": 1, "title": "Pilot"}])
    for source, count in [(None, 0), (guide, 1)]:
        result = series_episodes(
            "Wilder", decisions=[], timer_rows=[], library=[movie], read_sidecars=False,
            indexed_metadata={movie.path.as_posix(): {
                "video_mtime": movie.modified, "recorded_at": "2026-10-28T15:00:00",
            }},
            episode_guide=source, order="first_aired", today=TODAY,
        )
        assert result["rows"] == [] and result["total"] == 0
        assert result["guide_episode_count"] == result["undated_count"] == count


def test_series_episodes_recorded_uses_latest_dated_copy_before_paging() -> None:
    old = recording("Wilder - Pilot")
    recent = replace(old, path=Path("/other") / old.path.name)
    other = recording("Wilder - Zweite")
    metadata = {
        movie.path.as_posix(): {"video_mtime": movie.modified, "recorded_at": stamp}
        for movie, stamp in [
            (old, "2026-09-10T12:00:00"), (other, "2026-10-10T10:00:00"),
            (recent, "2026-10-10T11:00:00"),
        ]
    }
    options = dict(
        decisions=[], timer_rows=[], library=[old, other, recent, recording("Wilder - Ohne Datum")],
        indexed_metadata=metadata, read_sidecars=False, order="recorded", limit=1,
    )
    result = series_episodes("Wilder", **options)
    assert result["total"] == 2 and result["returned"] == 1
    assert result["rows"][0]["path"] == str(recent.path)
    assert result["rows"][0]["recorded_at"] == "2026-10-10T11:00:00"
    assert series_episodes("Wilder", offset=1, **options)["rows"][0]["episode"] == "Zweite"


def test_series_episodes_matches_transcoded_full_title_only_with_guide_evidence():
    from avior_mediamanagement.series_catalog import EpisodeGuide

    movie = recording("Tatort Murot und das Gespenst")
    guide = EpisodeGuide.from_entries([
        {"running": 1350, "season": 0, "episode": 1350, "title": "Murot und das Gespenst", "first_aired": "2026-12-18"},
        {"running": 1351, "season": 0, "episode": 1351, "title": "Die guten Leute", "first_aired": "2026-12-24"},
    ])
    result = series_episodes(
        "Tatort", decisions=[], timer_rows=[], order="first_aired", episode_guide=guide,
        today=date(2026, 12, 29), read_sidecars=False,
        library=[movie, recording("Tatortreiniger Die guten Leute")],
        indexed_metadata={movie.path.as_posix(): {"series_name": "Tatort: Murot und das Gespenst"}},
    )
    assert [row["in_library"] for row in result["rows"]] == [False, True]
    assert result["rows"][1]["path"] == str(movie.path)


def test_series_episodes_number_uses_guide_and_file_numbers_not_positions() -> None:
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.series_catalog import EpisodeGuide

    guide = EpisodeGuide.from_entries([
        {"running": 22, "season": 3, "episode": 1, "title": "Original"},
    ])
    result = series_episodes(
        "Wilder", decisions=[], timer_rows=[], order="number", episode_guide=guide,
        patterns=load_config("config.example.yaml", {}).series.episode_patterns,
        library=[recording("Wilder (S03_E01) - Pilot"), recording("Wilder (15) - Zweite"),
                 recording("Wilder - Ohne Nummer")], read_sidecars=False,
    )
    assert [row["number"] for row in result["rows"]] == [22, 15]
    assert result["total"] == 2


def test_an_unknown_series_returns_empty_lists() -> None:
    result = series_episodes(
        "Gibt es nicht",
        decisions=[],
        timer_rows=[],
        library=[],
        patterns=(),
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 0
    assert result["planned_count"] == 0
    assert result["airing_count"] == 0


def test_a_misspelt_series_name_names_the_series_it_meant() -> None:
    """A typo must not read as an empty library."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft (1000) - Ringtausch"),
        recording("In aller Freundschaft (1001) - Herzensbrecher"),
        recording("Ein anderer Film"),
    ]

    result = series_episodes(
        "In aller Freudnschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 0
    assert result["suggestions"] == ["In aller Freundschaft"]
    assert "In aller Freundschaft" in str(result["hint"])


def test_a_correct_name_suggests_nothing() -> None:
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [recording("In aller Freundschaft (1000) - Ringtausch")]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 1
    assert "suggestions" not in result


def test_a_library_search_without_hits_names_what_it_meant() -> None:
    """The operator types "Freudnschaft"; the answer must not read as empty."""
    movies = [recording("In aller Freundschaft (1000) - Ringtausch")]

    result = library_search(movies, query="In aller Freudnschaft")

    assert result["total"] == 0
    assert result["suggestions"] == ["In aller Freundschaft (1000) - Ringtausch"]
    assert "Freundschaft" in str(result["hint"])


def test_library_imdb_votes_keep_rating_source_and_page_after_filtering() -> None:
    from avior_mediamanagement.procedures import library_query_rows

    movies = [recording(title) for title in ("Alpha", "Beta", "Gamma", "Delta")]
    paths = [movie.path.as_posix() for movie in movies]
    metadata = {
        paths[0]: {"imdb_rating": 9.0},
        paths[1]: {"imdb_rating": 8.0, "imdb_votes": 0},
    }
    ratings = dict.fromkeys(paths, 7.0)
    votes = dict(zip(paths, (80, 90, 2, 10)))
    works = {
        path: {"imdb_rating": ratings[path], "imdb_votes": votes[path]}
        for path in paths
    }

    def search(**kwargs):
        return library_search(movies, indexed_metadata=metadata, ratings=ratings, votes=votes, **kwargs)

    flat = library_query_rows(movies, metadata, works_by_path=works)
    assert [(row["imdb_rating"], row["imdb_votes"]) for row in flat] == [
        (9.0, None), (8.0, 0), (7.0, 2), (7.0, 10),
    ]
    assert [row["imdb_votes"] for row in search(sort="imdb_votes")["recordings"]] == [
        0, 2, 10, None,
    ]
    page = search(min_votes=2, max_votes=10, sort="imdb_votes-desc", limit=1)
    assert (page["total"], page["returned"]) == (2, 1)
    assert page["recordings"][0]["name"] == "Delta"
    assert [row["name"] for row in search(max_votes=0)["recordings"]] == ["Beta"]


def test_library_search_falls_back_to_series_imdb_rating() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    movies = [
        recording("Alpha - Eins"),
        recording("Alpha - Zwei"),
        recording("Beta - Eins"),
        recording("Beta - Zwei"),
    ]
    indexed_metadata = {
        movies[0].path.as_posix(): {"series_name": "Alpha"},
        movies[1].path.as_posix(): {"series_name": "Alpha"},
        movies[2].path.as_posix(): {"series_name": "Beta", "imdb_rating": 7.0},
        movies[3].path.as_posix(): {"series_name": "Beta", "imdb_rating": 7.0},
    }
    series_ratings = {
        procedures_module.series_key("Alpha", patterns): {
            "imdb_rating": 8.4,
            "imdb_votes": 1234,
            "imdb_id": "tt0000001",
        }
    }

    filtered = library_search(
        movies,
        indexed_metadata=indexed_metadata,
        episode_patterns=patterns,
        series_ratings=series_ratings,
        min_rating=8.0,
        min_votes=1234,
    )
    assert filtered["total"] == 2
    assert {row["imdb_rating"] for row in filtered["recordings"]} == {8.4}
    assert {row["imdb_votes"] for row in filtered["recordings"]} == {1234}

    unfiltered = library_search(
        movies,
        indexed_metadata=indexed_metadata,
        episode_patterns=patterns,
        series_ratings=series_ratings,
    )
    by_title = {row["name"]: row for row in unfiltered["recordings"]}
    assert by_title["Beta - Eins"]["imdb_rating"] == 7.0
    assert by_title["Beta - Eins"]["imdb_votes"] is None
    assert by_title["Alpha - Eins"]["imdb_rating"] == 8.4


def test_library_search_filters_by_audio_layout_and_canonical_genre() -> None:
    movies = [recording("Alpha"), recording("Beta"), recording("Gamma")]
    indexed_metadata = {
        movies[0].path.as_posix(): {
            "audio": "5.1",
            "content_genres": '["Krimi", "Drama"]',
        },
        movies[1].path.as_posix(): {
            "audio": "2.0",
            "content_genres": '["Dokumentarfilm"]',
        },
        movies[2].path.as_posix(): {
            "audio": "5.1",
            "content_genres": '["Action"]',
        },
    }

    audio = library_search(
        movies, audio_filter="5.1", indexed_metadata=indexed_metadata
    )
    assert audio["total"] == 2
    assert {row["name"] for row in audio["recordings"]} == {"Alpha", "Gamma"}
    assert {row["audio"] for row in audio["recordings"]} == {"5.1"}

    genre = library_search(
        movies,
        content_genre="Krimi",
        indexed_metadata=indexed_metadata,
    )
    assert genre["total"] == 1
    assert genre["recordings"][0]["name"] == "Alpha"
    assert genre["recordings"][0]["content_genres"] == ["Krimi", "Drama"]


def test_library_search_not_seen_excludes_seen_recordings() -> None:
    movies = [
        recording("Alpha - Eins"),
        recording("Alpha - Zwei"),
        recording("Beta - Eins"),
        recording("Beta - Zwei"),
    ]
    alpha_paths = {movies[0].path.as_posix(), movies[1].path.as_posix()}
    result = library_search(
        movies,
        not_seen=True,
        status_of_path=lambda path: "schauen" if path in alpha_paths else "gesehen",
    )
    assert result["total"] == 2
    assert {row["name"] for row in result["recordings"]} == {"Alpha - Eins", "Alpha - Zwei"}


def test_a_day_window_uses_the_recording_date_before_the_file_mtime() -> None:
    """The stated recording date decides; the file mtime is only the fallback.

    The index keys paths as POSIX strings, so a recording whose metadata row
    exists must be found by that key (not by a platform-native path text).
    """
    import time

    now = time.time()
    reencoded = replace(recording("Wilsberg - Tote Hose"), modified=now - 3600)
    old_copy = replace(recording("Wilsberg - Einfach weg"), modified=now - 90 * 86400)
    metadata = {
        reencoded.path.as_posix(): {
            "video_mtime": now - 3600,
            "recorded_at": "2020-01-01T20:15:00",
        },
        old_copy.path.as_posix(): {
            "video_mtime": now - 90 * 86400,
            "recorded_at": datetime.fromtimestamp(now - 2 * 86400).isoformat(),
        },
    }

    result = library_search(
        [reencoded, old_copy], days=7, indexed_metadata=metadata
    )

    assert result["total"] == 1
    assert result["recordings"][0]["name"] == "Wilsberg - Einfach weg"


def test_days_and_the_new_window_intersect_in_both_orders() -> None:
    """Both windows together keep only recordings inside the stricter one."""
    import time

    now = time.time()
    ten_days_old = replace(recording("Mord mit Aussicht - Alt"), modified=now)
    three_days_old = replace(recording("Mord mit Aussicht - Neu"), modified=now)
    metadata = {
        ten_days_old.path.as_posix(): {
            "video_mtime": now,
            "recorded_at": datetime.fromtimestamp(now - 10 * 86400).isoformat(),
        },
        three_days_old.path.as_posix(): {
            "video_mtime": now,
            "recorded_at": datetime.fromtimestamp(now - 3 * 86400).isoformat(),
        },
    }
    movies = [ten_days_old, three_days_old]

    for result in (
        library_search(movies, days=30, new_days=7, indexed_metadata=metadata),
        library_search(movies, days=7, new_days=30, indexed_metadata=metadata),
    ):
        assert {row["name"] for row in result["recordings"]} == {
            "Mord mit Aussicht - Neu"
        }
    assert library_search(movies, days=30, indexed_metadata=metadata)["total"] == 2


def test_a_disabled_new_window_matches_nothing() -> None:
    """media.new_window_days=0 disables the state: nothing is new."""
    result = library_search(
        [recording("SOKO Potsdam - Kalte Fische")],
        new_days=0,
        indexed_metadata={},
    )

    assert result["total"] == 0


def test_a_positive_status_filter_matches_name_keyed_marks() -> None:
    """A status stated under a name work key matches without a TMDB id."""
    movies = [recording("Alpha - Eins"), recording("Beta - Eins")]
    seen = {movies[1].path.as_posix()}

    result = library_search(
        movies,
        mark_status="gesehen",
        mark_status_ids=frozenset(),
        tmdb_of=lambda path: None,
        status_of_path=lambda path: "gesehen" if path in seen else None,
        indexed_metadata={},
    )

    assert result["total"] == 1
    assert result["recordings"][0]["name"] == "Beta - Eins"


def test_the_own_rating_range_matches_name_keyed_marks() -> None:
    """A rating stated under a name work key matches without a TMDB id."""
    movies = [recording("Alpha - Eins"), recording("Beta - Eins")]
    rated = {movies[0].path.as_posix()}

    result = library_search(
        movies,
        mark_rating_ids=frozenset(),
        tmdb_of=lambda path: None,
        rating_of_path=lambda path: path in rated,
        indexed_metadata={},
    )

    assert result["total"] == 1
    assert result["recordings"][0]["name"] == "Alpha - Eins"


def test_not_seen_combines_with_the_own_rating_range() -> None:
    """not_seen stays the negation of gesehen and cuts the rating set."""
    movies = [
        recording("Alpha - Eins"),
        recording("Beta - Eins"),
        recording("Gamma - Eins"),
    ]
    seen = {movies[0].path.as_posix()}
    rated = {movies[1].path.as_posix()}

    result = library_search(
        movies,
        not_seen=True,
        status_of_path=lambda path: "gesehen" if path in seen else "schauen",
        mark_rating_ids=frozenset({2}),
        tmdb_of=lambda path: 2 if path in rated else None,
        rating_of_path=lambda path: path in rated,
        indexed_metadata={},
    )

    assert {row["name"] for row in result["recordings"]} == {"Beta - Eins"}


def test_a_failed_status_resolution_is_reported_not_answered_as_unseen() -> None:
    """A failed resolution must not silently report every title as unseen."""
    movies = [recording("Alpha - Eins"), recording("Beta - Eins")]

    result = library_search(
        movies, not_seen=True, status_of_path=None, indexed_metadata={}
    )

    assert result["total"] == 2
    assert "mark_status_error" in result


def test_a_library_search_with_hits_carries_no_suggestions() -> None:
    movies = [recording("In aller Freundschaft (1000) - Ringtausch")]

    result = library_search(movies, query="Freundschaft")

    assert result["total"] == 1
    assert "suggestions" not in result


def test_a_library_year_range_keeps_only_the_matching_release_years() -> None:
    """A year question drops undated rows instead of guessing a year for them."""
    movies = [
        replace(recording("Wilsberg - Tote Hose"), year=2011),
        replace(recording("Wilsberg - Einfach weg"), year=2026),
        replace(recording("Wunderschön"), year=2019),
        recording("Ohne Jahr"),
    ]

    assert library_search(movies, year_from=2020)["total"] == 1
    assert library_search(movies, year_to=2015)["total"] == 1
    assert library_search(movies, year_from=2010, year_to=2020)["total"] == 2
    assert library_search(movies)["total"] == 4


def test_a_library_year_sort_puts_undated_rows_last() -> None:
    """The sort orders by release year and never mixes the undated rows in."""
    movies = [
        replace(recording("Wilsberg - Einfach weg"), year=2026),
        recording("Ohne Jahr"),
        replace(recording("Wunderschön"), year=2019),
        replace(recording("Wilsberg - Tote Hose"), year=2011),
    ]

    ascending = [row["year"] for row in library_search(movies, sort="year")["recordings"]]
    descending = [row["year"] for row in library_search(movies, sort="year-desc")["recordings"]]

    assert ascending == [2011, 2019, 2026, None]
    assert descending == [2026, 2019, 2011, None]


def test_lookup_on_a_typo_suggests_the_epg_title() -> None:
    start = datetime(2026, 11, 3, 20, 15)
    decisions = [decision("In aller Freundschaft (1154)", "", start)]

    result = lookup(
        "In aller Freudnschaft",
        decisions=decisions,
        timer_rows=[],
        library=[],
        today=date(2026, 11, 1),
    )

    assert result["matches"] == []
    assert result["suggestions"] == ["In aller Freundschaft (1154)"]


def test_a_planned_window_without_hits_suggests_a_timer() -> None:
    start = datetime(2026, 11, 3, 20, 58)
    timers = [timer("In aller Freundschaft (1154)", "", start)]

    result = planned(
        timers,
        start_from=date(2026, 11, 1),
        start_to=date(2026, 11, 30),
        query="in aller freundchaft",
    )

    assert result["count"] == 0
    assert result["suggestions"] == ["In aller Freundschaft (1154)"]


def test_including_an_unknown_title_suggests_the_broadcast() -> None:
    start = datetime(2026, 11, 3, 20, 15)
    decisions = [decision("Terra X - Rätsel der Welt", "", start)]

    result = resolve_include(decisions, "Terra X - Raetsel der Welt", today=date(2026, 11, 1))

    assert result["matches"] == 0
    assert result["suggestions"] == ["Terra X - Rätsel der Welt"]


def test_the_library_list_carries_the_episode_number_it_is_sorted_by() -> None:
    """"Which episodes do I have" wants numbers, not a position in a list."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft (1001) - Herzensbrecher"),
        recording("In aller Freundschaft (1000) - Ringtausch"),
        recording("In aller Freundschaft (999) - Überhitzt"),
    ]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert [row["number"] for row in result["library"]] == [999, 1000, 1001]
    assert [row["episode"] for row in result["library"]] == [
        "Überhitzt",
        "Ringtausch",
        "Herzensbrecher",
    ]


def test_a_file_without_a_number_reports_none_and_sorts_last() -> None:
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft - Zwei Herzen"),
        recording("In aller Freundschaft (1000) - Ringtausch"),
    ]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert [row["number"] for row in result["library"]] == [1000, None]


def test_a_spin_off_file_inside_a_series_folder_counts_for_its_own_series() -> None:
    """"In aller Freundschaft - Die jungen Ärzte (120) - …" is not an episode of
    In aller Freundschaft: the segment with the number is the series."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft (1000) - Ringtausch"),
        recording("In aller Freundschaft - Die jungen Ärzte (120) - Versteckte Wunden"),
    ]

    parent = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )
    spin_off = series_episodes(
        "Die jungen Ärzte",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert parent["library_count"] == 1
    assert [row["number"] for row in parent["library"]] == [1000]
    assert spin_off["library_count"] == 1
    assert spin_off["library"][0]["number"] == 120
    assert spin_off["library"][0]["episode"] == "Versteckte Wunden"


def test_a_capped_list_says_it_is_capped() -> None:
    """The count and the list disagreed, so the last row read as the newest."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording(f"In aller Freundschaft ({900 + index}) - Folge {index}")
        for index in range(20)
    ]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        limit=10,
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 20
    assert len(result["library"]) == 10
    assert result["truncated"] is True
    assert result["returned"] == 10
    assert "nicht das Ende" in str(result["hint"])


def test_a_complete_list_is_not_marked_as_capped() -> None:
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [recording("In aller Freundschaft (1000) - Ringtausch")]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert "truncated" not in result


def test_a_spin_off_airing_is_not_an_airing_of_the_parent_series() -> None:
    """The EPG writes "In aller Freundschaft - Die jungen Ärzte"; that is the
    spin-off, whose own files the library already names."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft (1000) - Ringtausch"),
        recording("Die jungen Ärzte (73) - Neue Wege"),
    ]
    start = datetime(2026, 11, 3, 20, 15)
    decisions = [
        decision("In aller Freundschaft (1154)", "", start),
        decision("In aller Freundschaft - Die jungen Ärzte", "", start),
    ]

    parent = series_episodes(
        "In aller Freundschaft",
        decisions=decisions,
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )
    spin_off = series_episodes(
        "Die jungen Ärzte",
        decisions=decisions,
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert parent["airing_count"] == 1
    assert spin_off["airing_count"] == 1
    assert spin_off["airing"][0]["title"] == "In aller Freundschaft - Die jungen Ärzte"


def test_an_old_season_marker_still_belongs_to_the_series() -> None:
    """"In aller Freundschaft (S11/E24)" airs without a production number."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    decisions = [
        decision("In aller Freundschaft (S11/E24)", "", datetime(2026, 11, 3, 20, 15))
    ]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=decisions,
        timer_rows=[],
        library=[],
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert result["airing_count"] == 1


def test_a_playback_request_resolves_to_the_series_it_names() -> None:
    """"Bitte In aller Freundschaft episode 334 abspielen" is a request, not a name."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft (334) - Umwege"),
        recording("In aller Freundschaft (335) - Geplatzte Träume"),
    ]

    result = series_episodes(
        "Bitte In aller Freundschaft episode 334 abspielen",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 2
    assert result["matched_from"] == "In aller Freundschaft"
    assert [row["number"] for row in result["library"]] == [334, 335]


def test_a_short_word_is_not_offered_as_a_suggestion_for_a_long_sentence() -> None:
    from avior_mediamanagement.procedures import near_titles

    titles = near_titles(
        "bitte in aller freundschaft episode 334 abspielen",
        ["In aller Freundschaft (334) - Umwege", "Er", "N"],
    )

    assert titles == ["In aller Freundschaft (334) - Umwege"]


def test_each_episode_row_names_number_and_title_in_one_string() -> None:
    """Given 334 and "Schadensbegrenzung" separately, the model paired them."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("In aller Freundschaft (3) - Schadensbegrenzung"),
        recording("In aller Freundschaft (334) - Umwege"),
    ]

    result = series_episodes(
        "In aller Freundschaft",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert [row["title"] for row in result["library"]] == [
        "In aller Freundschaft (3) - Schadensbegrenzung",
        "In aller Freundschaft (334) - Umwege",
    ]


def test_lookup_finds_a_pool_recording_under_its_library_name() -> None:
    """A recording still in the pool is recorded, but marked as not in the library."""
    pool = MovieFile(
        path=Path("/recording_pool/recording/Christophe Dumaux_2026-11-01-21-48-00-arte HD.ts"),
        canonical_key="christophedumauxlesaccents",
        aliases=(),
        year=None,
        log_status="pending",
        metadata=None,
        duration_seconds=5400.0,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        search_name="Christophe Dumaux & Les Accents - Bayreuth Baroque Opera Festival 2026",
    )

    result = lookup("Bayreuth Baroque", decisions=[], timer_rows=[], library=[pool], scope="library")

    assert result["matches"][0]["verdict"] == "have_it"
    assert result["matches"][0]["library"]["pending"] is True
    assert result["matches"][0]["library"]["path"].endswith(".ts")


def test_a_library_copy_is_not_marked_pending() -> None:
    movie = MovieFile(
        path=Path("/media/tv/DokHD/Beispiel.mkv"),
        canonical_key="beispiel",
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2,),
    )

    result = lookup("Beispiel", decisions=[], timer_rows=[], library=[movie], scope="library")

    assert result["matches"][0]["library"]["pending"] is False


def test_series_episodes_keeps_year_suffix_on_known_episode() -> None:
    from avior_mediamanagement.config import load_config
    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    result = series_episodes(
        "Morden im Norden",
        decisions=[],
        timer_rows=[],
        library=[
            recording("Morden im Norden - Am Abgrund (2024)"),
            recording("Morden im Norden - Andere Folge"),
            recording("Morden im Norden - Noch eine Folge"),
        ],
        patterns=patterns,
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 3
    assert "Am Abgrund" in {row["episode"] for row in result["library"]}

def test_series_episodes_skips_guide_lookup_for_complete_marker(
    monkeypatch,
) -> None:
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.series_catalog import EpisodeGuide

    calls: list[tuple[str | None, int | None]] = []

    def lookup(self, *, title=None, number=None):
        calls.append((title, number))
        return (1, 1)

    monkeypatch.setattr(EpisodeGuide, "lookup", lookup)
    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    series_name = "Die Heiland - Wir sind Anwalt"
    library = [
        recording(f"{series_name} (S03_E01) - Ausgeknockt!"),
        recording(f"{series_name} - Ohne Markierung"),
    ]
    metadata = {
        movie.path.as_posix(): {"series_name": series_name}
        for movie in library
    }
    guide = EpisodeGuide.from_entries(
        [{"running": 1, "season": 1, "episode": 1, "title": "Ohne Markierung"}]
    )

    result = series_episodes(
        series_name,
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        indexed_metadata=metadata,
        episode_guide=guide,
        today=date(2026, 12, 17),
    )

    rows = {row["episode"]: row for row in result["library"]}
    assert (
        rows["Ausgeknockt!"]["season"],
        rows["Ausgeknockt!"]["episode_in_season"],
    ) == (3, 1)
    assert calls == [("Ohne Markierung", None)]


def test_series_episodes_marker_carries_season_and_episode() -> None:
    """S03_E01 etc. name both numbers, so no guide lookup is needed."""
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Die Heiland - Wir sind Anwalt (S03_E01) - Ausgeknockt!"),
        recording("Die Heiland - Wir sind Anwalt (S02_E02) - Ausgemustert"),
        recording("Die Heiland - Wir sind Anwalt (S05_E07) - Ausgeschaltet"),
    ]
    result = series_episodes(
        "Die Heiland - Wir sind Anwalt",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 12, 17),
    )

    assert [(row["season"], row["episode_in_season"]) for row in result["library"]] == [
        (3, 1),
        (2, 2),
        (5, 7),
    ]
    assert all(row["number"] is None for row in result["library"])


def test_series_episodes_uses_episode_title_before_running_number() -> None:
    """Episode titles resolve guide rows even when (86_91) is misleading."""
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.series_catalog import EpisodeGuide

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    guide = EpisodeGuide.from_entries(
        [
            {"running": 80, "season": 7, "episode": 2, "title": "Verfolgt"},
            {"running": 83, "season": 7, "episode": 5, "title": "Spurwechsel"},
            {"running": 86, "season": 7, "episode": 8, "title": "Strafstoß"},
        ]
    )
    library = [
        recording("Die Kanzlei (S02_E01) - Schräge Vögel"),
        recording("Die Kanzlei (83_91) - Spurwechsel"),
        recording("Die Kanzlei (S01_E10) - Stolz und Vorurteil"),
        recording("Die Kanzlei (86_91) - Strafstoß"),
        recording("Die Kanzlei (80_91) - Verfolgt"),
    ]
    metadata = {
        movie.path.as_posix(): {
            "series_name": "Die Kanzlei",
            "episode_number": number,
        }
        for movie, number in zip(library, (None, None, None, "12", None))
    }

    result = series_episodes(
        "Die Kanzlei",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        indexed_metadata=metadata,
        episode_guide=guide,
        today=date(2026, 12, 17),
    )

    rows = {row["episode"]: row for row in result["library"]}
    assert (
        rows["Schräge Vögel"]["season"],
        rows["Schräge Vögel"]["episode_in_season"],
    ) == (2, 1)
    assert (
        rows["Stolz und Vorurteil"]["season"],
        rows["Stolz und Vorurteil"]["episode_in_season"],
    ) == (1, 10)
    assert (
        rows["Spurwechsel"]["season"],
        rows["Spurwechsel"]["episode_in_season"],
    ) == (7, 5)
    assert (
        rows["Strafstoß"]["season"],
        rows["Strafstoß"]["episode_in_season"],
    ) == (7, 8)
    assert (
        rows["Verfolgt"]["season"],
        rows["Verfolgt"]["episode_in_season"],
    ) == (7, 2)

    # Without an episode title the cumulative guide order resolves running 83.
    untitled = series_episodes(
        "Die Kanzlei",
        decisions=[],
        timer_rows=[],
        library=[recording("Die Kanzlei (83_91)")],
        patterns=patterns,
        indexed_metadata={
            recording("Die Kanzlei (83_91)").path.as_posix(): {
                "series_name": "Die Kanzlei",
                "episode_number": "83",
            }
        },
        episode_guide=guide,
        today=date(2026, 12, 17),
    )
    assert (
        untitled["library"][0]["season"],
        untitled["library"][0]["episode_in_season"],
    ) == (7, 5)


def test_series_episodes_uses_sidecar_episode_number() -> None:
    """(1/2) and (2/2) are two episodes: the sidecar says Episode=1/2.

    Both real .txt files carry the same Info text, so the episode title
    alone would collapse them; DVBViewer's Episode field is the identity.
    Without a sidecar number a marker stands in when there is no episode
    title at all ("Babylon Berlin (29)" vs "(30)").
    """
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Das Geheimnis der Bibel (1_2) - Auf der Jagd nach verschollenen Papyri"),
        recording("Das Geheimnis der Bibel (2_2) - Auf der Jagd nach verschollenen Papyri"),
    ]
    metadata = {
        movie.path.as_posix(): {"episode_number": number}
        for movie, number in zip(library, ("1", "2"))
    }
    result = series_episodes(
        "Das Geheimnis der Bibel",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        indexed_metadata=metadata,
        today=date(2026, 12, 16),
    )

    assert result["library_count"] == 2
    assert all(row["copies"] == 1 for row in result["library"])

    # No episode title at all: the marker is the only identity available.
    untitled = series_episodes(
        "Babylon Berlin",
        decisions=[],
        timer_rows=[],
        library=[
            recording("Babylon Berlin (29)"),
            recording("Babylon Berlin (30)"),
        ],
        patterns=patterns,
        today=date(2026, 12, 16),
    )
    assert untitled["library_count"] == 2


def test_library_series_deduplicates_year_variants_for_known_episode() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Morden im Norden - Am Abgrund"),
        recording("Morden im Norden - Am Abgrund (2024)"),
        recording("Morden im Norden - Andere Folge"),
        recording("Morden im Norden - Noch eine Folge"),
    ]
    result = procedures_module.library_series(library, episode_patterns=patterns)

    row = next(row for row in result["series"] if row["name"] == "Morden im Norden")
    assert row["episodes"] == 3
    detail = series_episodes(
        "Morden im Norden",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        today=date(2026, 11, 1),
    )
    episode = next(row for row in detail["library"] if row["episode"] == "Am Abgrund")
    assert episode["copies"] == 2

    # The season comes from the file name or its folder; the detail row names it.
    from dataclasses import replace

    in_season_folder = replace(
        recording("Babylon Berlin (29)"),
        path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 4/Babylon Berlin (29).mkv"),
    )
    nested = series_episodes(
        "Babylon Berlin",
        decisions=[],
        timer_rows=[],
        library=[in_season_folder, replace(in_season_folder, path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 4/Babylon Berlin (30).mkv"))],
        patterns=patterns,
        today=date(2026, 11, 1),
    )
    assert {row["season"] for row in nested["library"]} == {4}

def test_series_episodes_reports_per_season_counts_and_guide_counts() -> None:
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.series_catalog import EpisodeGuide

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        replace(
            recording("Babylon Berlin (1)"),
            path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 1/Babylon Berlin (1).mkv"),
        ),
        replace(
            recording("Babylon Berlin (2)"),
            path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 1/Babylon Berlin (2).mkv"),
        ),
        replace(
            recording("Babylon Berlin (3)"),
            path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 2/Babylon Berlin (3).mkv"),
        ),
    ]
    guide = EpisodeGuide.from_entries(
        [
            {"running": 1, "season": 1, "episode": 1, "title": "Ep eins"},
            {"running": 2, "season": 1, "episode": 2, "title": "Ep zwei"},
            {"running": 3, "season": 2, "episode": 1, "title": "Ep drei"},
        ]
    )

    result = series_episodes(
        "Babylon Berlin",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=patterns,
        episode_guide=guide,
        today=date(2026, 12, 27),
    )

    assert result["season_count"] == 2
    assert result["seasons"] == [
        {"season": 1, "episodes": 2},
        {"season": 2, "episodes": 1},
    ]
    assert result["guide_seasons"] == result["seasons"]
    assert result["guide_episode_count"] == 3
    assert result["episodes_without_season"] == 0


def test_library_series_hides_a_work_with_one_recording() -> None:
    """One recording is a film; only two distinct episodes make a series."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Einzeltitel - Der Film"),
        recording("Einzeltitel - Der Film (2024)"),
        recording("Morden im Norden - Am Abgrund"),
        recording("Morden im Norden - Andere Folge"),
    ]

    result = procedures_module.library_series(library, episode_patterns=patterns)

    names = [row["name"] for row in result["series"]]
    assert "Einzeltitel" not in names
    assert "Morden im Norden" in names
    assert result["total"] == len(names)


def test_a_part_marker_names_the_episode_not_the_series() -> None:
    """A film split into "(1/2)"/"(2/2)" is one work called without the marker."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("1864 - Liebe und Verrat in Zeiten des Krieges (1_8)"),
        recording("1864 - Liebe und Verrat in Zeiten des Krieges (2_8)"),
    ]
    metadata = {
        movie.path.as_posix(): {
            "series_name": f"1864 - Liebe und Verrat in Zeiten des Krieges ({index}/8)"
        }
        for index, movie in enumerate(library, 1)
    }

    result = procedures_module.library_series(
        library, episode_patterns=patterns, indexed_metadata=metadata
    )

    assert [row["name"] for row in result["series"]] == [
        "1864 - Liebe und Verrat in Zeiten des Krieges"
    ]
    assert result["series"][0]["episodes"] == 2

def test_part_markers_in_the_series_head_do_not_split_an_episode() -> None:
    """(1_4) and (2_4) under one episode title are parts, not episodes."""
    import avior_mediamanagement.procedures as procedures_module
    from dataclasses import replace

    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        replace(
            recording("Advent in den Höfen (1_4) - Quedlinburg im Weihnachtsfieber"),
            path=Path(
                "/media/tv/SerienHD/Advent in den Höfen/"
                "Advent in den Höfen (1_4) - Quedlinburg im Weihnachtsfieber.mkv"
            ),
        ),
        replace(
            recording("Advent in den Höfen (2_4) - Quedlinburg im Weihnachtsfieber"),
            path=Path(
                "/media/tv/SerienHD/Advent in den Höfen/"
                "Advent in den Höfen (2_4) - Quedlinburg im Weihnachtsfieber.mkv"
            ),
        ),
    ]

    metadata = {
        movie.path.as_posix(): {"episode_number": number}
        for movie, number in zip(library, ("1", "2"))
    }
    result = procedures_module.library_series(
        library, episode_patterns=patterns, indexed_metadata=metadata
    )

    assert [row["name"] for row in result["series"]] == ["Advent in den Höfen"]
    assert result["series"][0]["episodes"] == 2

def test_a_colon_in_the_txt_title_names_the_series() -> None:
    """Flat files: the .txt Title "Series: Episode" carries the series name.

    The colon never reaches the file name, so recognition has to read the
    sidecar title (cached metadata) instead of looking for a marker.
    """
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("besseresser Die Tricks der Gastro-Industrie"),
        recording("besseresser Die Wahrheit über Ferrero"),
    ]
    metadata = {
        movie.path.as_posix(): {"series_name": title}
        for movie, title in zip(
            library,
            [
                "besseresser: Die Tricks der Gastro-Industrie",
                "besseresser: Die Wahrheit über Ferrero",
            ],
        )
    }

    result = procedures_module.library_series(
        library, episode_patterns=patterns, indexed_metadata=metadata
    )

    assert [row["name"] for row in result["series"]] == ["besseresser"]
    assert result["series"][0]["episodes"] == 2


def test_a_bare_number_in_the_sidecar_name_is_an_episode_marker() -> None:
    """The Title of a part carries "(2)"; the catalog shows the work's name."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording(f"Agatha Christies Hjerson ({index})") for index in (1, 2, 3, 4)
    ]
    metadata = {
        movie.path.as_posix(): {
            "series_name": f"Agatha Christies Hjerson ({index})"
        }
        for index, movie in enumerate(library, 1)
    }

    result = procedures_module.library_series(
        library, episode_patterns=patterns, indexed_metadata=metadata
    )
    suggestion = procedures_module.library_suggest(
        library, "hjerson", 5, indexed_metadata=metadata
    )

    assert [row["name"] for row in result["series"]] == ["Agatha Christies Hjerson"]
    assert result["series"][0]["episodes"] == 4
    assert suggestion["series"] == ["Agatha Christies Hjerson"]


def test_the_catalog_reports_the_filtered_and_the_full_count() -> None:
    """With a filter the chip answers "12 of 623", not just one number."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Krimiserie - Folge eins"),
        recording("Krimiserie - Folge zwei"),
        recording("Dokureihe - Teil eins"),
        recording("Dokureihe - Teil zwei"),
    ]
    metadata = {
        library[0].path.as_posix(): {"genre": "krimi"},
        library[1].path.as_posix(): {"genre": "krimi"},
        library[2].path.as_posix(): {"genre": "doku"},
        library[3].path.as_posix(): {"genre": "doku"},
    }

    result = procedures_module.library_series(
        library,
        episode_patterns=patterns,
        indexed_metadata=metadata,
        genre_filter="krimi",
    )

    assert result["total"] == 1
    assert result["total_all"] == 2


def test_the_series_folder_names_the_series() -> None:
    """The Bozen films share a folder: one series "Der Bozen-Krimi", not one per film."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    folder = "Der Bozen-Krimi"
    movies = [
        replace(
            recording("Der Bozen-Krimi Blutrache"),
            path=Path(f"/media/tv/KrimiHD/{folder}/Der Bozen-Krimi Blutrache.mkv"),
        ),
        replace(
            recording("Der Bozen-Krimi Zündstoff"),
            path=Path(f"/media/tv/KrimiHD/{folder}/Der Bozen-Krimi Zündstoff.mkv"),
        ),
    ]
    # The sidecars name the film ("Der Bozen-Krimi - Blutrache"); the folder wins.
    metadata = {
        movie.path.as_posix(): {
            "series_name": f"{folder} - {movie.path.stem.split(' ', 2)[-1]}"
        }
        for movie in movies
    }

    catalog = procedures_module.library_series(
        movies, episode_patterns=patterns, indexed_metadata=metadata
    )
    detail = series_episodes(
        "Der Bozen-Krimi",
        decisions=[],
        timer_rows=[],
        library=movies,
        indexed_metadata=metadata,
        patterns=patterns,
        today=date(2026, 12, 1),
    )

    assert [row["name"] for row in catalog["series"]] == ["Der Bozen-Krimi"]
    assert catalog["series"][0]["episodes"] == 2
    assert catalog["series"][0]["directory"] == "/media/tv/KrimiHD/Der Bozen-Krimi"
    assert catalog["series"][0]["directories"] == ["/media/tv/KrimiHD/Der Bozen-Krimi"]
    assert sorted(row["episode"] for row in detail["library"]) == ["Blutrache", "Zündstoff"]


def test_the_catalog_searches_series_by_name() -> None:
    """A name fragment finds the series; counts stay the catalog's own."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Krimiserie - Folge eins"),
        recording("Krimiserie - Folge zwei"),
        recording("Dokureihe - Teil eins"),
        recording("Dokureihe - Teil zwei"),
    ]

    result = procedures_module.library_series(
        library, episode_patterns=patterns, name_filter="  krimi  "
    )

    assert [row["name"] for row in result["series"]] == ["Krimiserie"]
    assert result["total"] == 1
    assert result["total_all"] == 2


def test_the_catalog_sorts_by_directory() -> None:
    """Clicking the Directory header groups the folders in lexical order."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        replace(
            recording("Serie B - Folge eins"),
            path=Path("/media/tv/DokHD/Serie B/Serie B - Folge eins.mkv"),
        ),
        replace(
            recording("Serie B - Folge zwei"),
            path=Path("/media/tv/DokHD/Serie B/Serie B - Folge zwei.mkv"),
        ),
        replace(
            recording("Serie A - Folge eins"),
            path=Path("/media/tv/KrimiHD/Serie A/Serie A - Folge eins.mkv"),
        ),
        replace(
            recording("Serie A - Folge zwei"),
            path=Path("/media/tv/KrimiHD/Serie A/Serie A - Folge zwei.mkv"),
        ),
    ]

    result = procedures_module.library_series(
        library, episode_patterns=patterns, sort="directory"
    )

    assert [row["name"] for row in result["series"]] == ["Serie B", "Serie A"]


def test_a_series_in_two_genre_folders_lists_both() -> None:
    """The same series can be recorded on channels filed under two genres."""
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        replace(
            recording("GRIPS Englisch - Folge eins"),
            path=Path("/media/tv/KrimiHD/GRIPS Englisch/GRIPS Englisch - Folge eins.mkv"),
        ),
        replace(
            recording("GRIPS Englisch - Folge zwei"),
            path=Path("/media/tv/DokHD/GRIPS Englisch/GRIPS Englisch - Folge zwei.mkv"),
        ),
    ]

    result = procedures_module.library_series(library, episode_patterns=patterns)

    row = result["series"][0]
    assert row["name"] == "GRIPS Englisch"
    assert row["directories"] == [
        "/media/tv/DokHD/GRIPS Englisch",
        "/media/tv/KrimiHD/GRIPS Englisch",
    ]


def test_library_series_prefers_txt_series_name_to_first_title_segment() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    series_name = "42 - Die Antwort auf fast alles"
    library = [
        recording("42 - Die Antwort auf fast alles - Mikrobiom"),
        recording("42 - Die Antwort auf fast alles - Psychopathisch"),
        recording("42 - Die Antwort auf fast alles - Mikroben"),
    ]
    indexed_metadata = {
        movie.path.as_posix(): {"series_name": series_name} for movie in library
    }

    result = procedures_module.library_series(
        library,
        episode_patterns=load_config("config.example.yaml", {}).series.episode_patterns,
        indexed_metadata=indexed_metadata,
    )

    assert result["total"] == 1
    assert result["series"][0]["name"] == series_name
    assert result["series"][0]["episodes"] == 3

def test_series_episodes_uses_txt_series_name_for_hyphenated_titles() -> None:
    from avior_mediamanagement.config import load_config

    series_name = "42 - Die Antwort auf fast alles"
    library = [
        recording("Mikrobiom"),
        recording("Psychopathisch"),
        recording("Mikroben"),
    ]
    indexed_metadata = {
        movie.path.as_posix(): {"series_name": series_name} for movie in library
    }

    result = series_episodes(
        series_name,
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=load_config("config.example.yaml", {}).series.episode_patterns,
        indexed_metadata=indexed_metadata,
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 3
    assert {row["episode"] for row in result["library"]} == {
        "Mikrobiom",
        "Psychopathisch",
        "Mikroben",
    }

def test_library_series_does_not_promote_unrecognized_dashed_title() -> None:
    import avior_mediamanagement.procedures as procedures_module

    result = procedures_module.library_series([recording("Film - Subtitle")])

    assert result["total"] == 0
    assert result["series"] == []


def test_library_series_preserves_marker_based_spinoffs() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    result = procedures_module.library_series(
        [
            recording("In aller Freundschaft - Die jungen Ärzte (120) - Versteckte Wunden"),
            recording("In aller Freundschaft - Die jungen Ärzte (121) - Neue Wege"),
        ],
        episode_patterns=patterns,
    )

    assert result["total"] == 1
    assert result["series"][0]["name"] == "Die jungen Ärzte"
    assert result["series"][0]["episodes"] == 2


def test_a_season_folder_names_the_season_when_the_marker_cannot() -> None:
    """Babylon Berlin's files carry counters; the folder says which season."""
    from dataclasses import replace

    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.rules import season_from_path

    assert season_from_path("/media/tv/SerienHD/Babylon Berlin/Staffel 4/Babylon Berlin (29).mkv") == "4"
    assert season_from_path("/media/tv/SerienHD/Show/Season 2/episode.mkv") == "2"
    assert season_from_path("/media/tv/SerienHD/Show/S03/episode.mkv") == "3"
    assert season_from_path("/media/tv/SerienHD/Babylon Berlin/Babylon Berlin (29).mkv") is None
    assert season_from_path("/media/tv/FilmeHD1/Film.mkv") is None

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        replace(
            recording("Babylon Berlin (29)"),
            path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 4/Babylon Berlin (29).mkv"),
        ),
        replace(
            recording("Babylon Berlin (30)"),
            path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 4/Babylon Berlin (30).mkv"),
        ),
        replace(
            recording("Babylon Berlin (1)"),
            path=Path("/media/tv/SerienHD/Babylon Berlin/Staffel 1/Babylon Berlin (1).mkv"),
        ),
    ]

    result = procedures_module.library_series(library, episode_patterns=patterns)
    [row] = result["series"]

    assert row["seasons"] == 2
    assert row["episodes"] == 3


def test_library_series_counts_known_seasons_and_leaves_unknown_missing() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Morden im Norden S01E01 - Erste Folge"),
        recording("Morden im Norden S01E02 - Zweite Folge"),
        recording("Morden im Norden S02E01 - Dritte Folge"),
        recording("SOKO Wismar - Folge eins"),
        recording("SOKO Wismar - Folge zwei"),
        recording("SOKO Wismar - Folge drei"),
    ]

    result = procedures_module.library_series(library, episode_patterns=patterns)
    rows = {row["name"]: row for row in result["series"]}

    assert rows["Morden im Norden"]["seasons"] == 2
    assert rows["Morden im Norden"]["episodes"] == 3
    assert rows["SOKO Wismar"]["seasons"] is None



def test_series_catalog_base_filters_reused_for_different_queries() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Alpha - Erste Folge"),
        recording("Alpha - Zweite Folge"),
        recording("Beta - Erste Folge"),
        recording("Beta - Zweite Folge"),
    ]
    indexed_metadata = {
        library[0].path.as_posix(): {
            "series_name": "Alpha",
            "genre": "crime",
            "year": 2024,
            "recorded_at": "2026-11-20T20:00:00",
        },
        library[1].path.as_posix(): {
            "series_name": "Alpha",
            "genre": "drama",
            "year": 2020,
            "recorded_at": "2025-01-01T20:00:00",
        },
        library[2].path.as_posix(): {
            "series_name": "Beta",
            "genre": "doku",
            "year": 2019,
            "recorded_at": "2024-05-01T20:00:00",
        },
        library[3].path.as_posix(): {
            "series_name": "Beta",
            "genre": "doku",
            "year": 2019,
            "recorded_at": "2024-05-02T20:00:00",
        },
    }
    ids_by_path = {
        library[0].path.as_posix(): 1,
        library[1].path.as_posix(): 2,
        library[2].path.as_posix(): 3,
        library[3].path.as_posix(): 4,
    }

    base = procedures_module.series_catalog_base(library, patterns, indexed_metadata)
    original_rows = base.rows
    original_names = [row["name"] for row in original_rows]
    assert original_names == ["Alpha", "Beta"]

    filtered = procedures_module.filter_series_catalog(
        base,
        mark_status_ids=frozenset({1}),
        tmdb_of=ids_by_path.get,
        genre_filter="crime",
        year_from=2024,
        year_to=2024,
        from_date="2026-11-20",
        to_date="2026-11-20",
        sort="episodes",
        limit=1,
        offset=0,
    )
    assert [row["name"] for row in filtered["series"]] == ["Alpha"]
    assert filtered["total"] == 1
    assert filtered["total_all"] == 2
    assert filtered["genres"] == ["crime", "doku", "drama"]
    assert filtered["returned"] == 1
    assert filtered["sort"] == "episodes"

    paged = procedures_module.filter_series_catalog(
        base,
        name_filter="a",
        min_episodes=2,
        max_episodes=2,
        sort="name-desc",
        limit=1,
        offset=1,
    )
    assert [row["name"] for row in paged["series"]] == ["Alpha"]
    assert paged["total"] == 2
    assert paged["total_all"] == 2
    assert paged["returned"] == 1
    assert paged["offset"] == 1

    assert base.rows is original_rows
    assert [row["name"] for row in base.rows] == original_names
    assert base.rows[0]["genre"] == "crime"
    assert base.rows[1]["genre"] == "doku"


def test_series_catalog_ratings_enrich_rows_and_sort() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Alpha - Erste Folge"),
        recording("Alpha - Zweite Folge"),
        recording("Beta - Erste Folge"),
        recording("Beta - Zweite Folge"),
    ]
    indexed_metadata = {
        library[0].path.as_posix(): {"series_name": "Alpha"},
        library[1].path.as_posix(): {"series_name": "Alpha"},
        library[2].path.as_posix(): {"series_name": "Beta"},
        library[3].path.as_posix(): {"series_name": "Beta"},
    }
    base = procedures_module.series_catalog_base(library, patterns, indexed_metadata)
    keys = {str(row["name"]): str(row["key"]) for row in base.rows}
    ratings = {
        keys["Beta"]: {"imdb_rating": 9.1, "imdb_votes": 5432, "imdb_id": "tt0000002"},
        keys["Alpha"]: {"imdb_rating": 7.5, "imdb_votes": 1234, "imdb_id": "tt0000001"},
    }

    descending = procedures_module.filter_series_catalog(
        base, sort="rating-desc", series_ratings=ratings
    )
    assert [row["name"] for row in descending["series"]] == ["Beta", "Alpha"]
    assert descending["series"][0]["imdb_rating"] == 9.1
    assert descending["series"][0]["imdb_votes"] == 5432
    assert descending["series"][1]["imdb_id"] == "tt0000001"

    ascending = procedures_module.filter_series_catalog(
        base, sort="rating", series_ratings={keys["Beta"]: ratings[keys["Beta"]]}
    )
    assert [row["name"] for row in ascending["series"]] == ["Beta", "Alpha"]
    assert ascending["series"][1]["imdb_rating"] is None
    # The cached snapshot rows stay untouched: enrichment copies the page.
    assert all("imdb_rating" not in row for row in base.rows)


def test_series_catalog_imdb_votes_bounds_sort_and_projection() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = []
    metadata = {}
    for name in ("Alpha", "Beta", "Gamma", "Delta", "Echo"):
        for episode in ("Erste Folge", "Zweite Folge"):
            movie = recording(f"{name} - {episode}")
            library.append(movie)
            metadata[movie.path.as_posix()] = {"series_name": name}
    base = procedures_module.series_catalog_base(library, patterns, metadata)
    keys = {row["name"]: row["key"] for row in base.rows}
    scores = {
        keys["Alpha"]: {"imdb_rating": 9.0, "imdb_votes": None},
        keys["Beta"]: {"imdb_rating": 7.0, "imdb_votes": 10},
        keys["Gamma"]: {"imdb_rating": 8.0, "imdb_votes": 2},
        keys["Delta"]: {"imdb_rating": 6.0, "imdb_votes": 0},
    }

    rows = procedures_module.series_query_rows(base, series_ratings=scores)
    assert {row["name"]: row["imdb_votes"] for row in rows} == {
        "Alpha": None, "Beta": 10, "Gamma": 2, "Delta": 0, "Echo": None,
    }

    def names(**filters):
        result = procedures_module.filter_series_catalog(base, series_ratings=scores, **filters)
        return [row["name"] for row in result["series"]]

    assert names(sort="imdb_votes") == ["Delta", "Gamma", "Beta", "Alpha", "Echo"]
    assert names(sort="imdb_votes-desc") == ["Beta", "Gamma", "Delta", "Alpha", "Echo"]
    assert names(imdb_votes_to=0) == ["Delta"]
    assert names(imdb_votes_from=0) == ["Beta", "Delta", "Gamma"]
    assert names(imdb_votes_from=2, imdb_votes_to=10, imdb_rating_from=8) == ["Gamma"]
    bounded = procedures_module.library_series(
        library, episode_patterns=patterns, indexed_metadata=metadata,
        series_ratings=scores, imdb_votes_from=2, imdb_votes_to=2,
    )
    assert [row["name"] for row in bounded["series"]] == ["Gamma"]


def test_series_catalog_statuses_enrich_rows_and_sort() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Alpha - Erste Folge"),
        recording("Alpha - Zweite Folge"),
        recording("Beta - Erste Folge"),
        recording("Beta - Zweite Folge"),
        recording("Gamma - Erste Folge"),
        recording("Gamma - Zweite Folge"),
    ]
    indexed_metadata = {
        library[0].path.as_posix(): {"series_name": "Alpha"},
        library[1].path.as_posix(): {"series_name": "Alpha"},
        library[2].path.as_posix(): {"series_name": "Beta"},
        library[3].path.as_posix(): {"series_name": "Beta"},
        library[4].path.as_posix(): {"series_name": "Gamma"},
        library[5].path.as_posix(): {"series_name": "Gamma"},
    }
    base = procedures_module.series_catalog_base(library, patterns, indexed_metadata)
    keys = {str(row["name"]): str(row["key"]) for row in base.rows}
    statuses = {
        keys["Alpha"]: "gesehen",
        keys["Beta"]: "neu",
        keys["Gamma"]: None,
    }

    ascending = procedures_module.filter_series_catalog(
        base, sort="status", series_statuses=statuses
    )
    assert [row["name"] for row in ascending["series"]] == ["Beta", "Alpha", "Gamma"]
    assert ascending["series"][0]["status"] == "neu"
    assert ascending["series"][2]["status"] is None

    descending = procedures_module.filter_series_catalog(
        base, sort="status-desc", series_statuses=statuses
    )
    assert [row["name"] for row in descending["series"]] == ["Alpha", "Beta", "Gamma"]
    assert all("status" not in row for row in base.rows)

    # Episodes marked under a name work key carry no TMDB id, so the status
    # filter must also match through the resolved per-path status.
    beta_paths = {
        record.path
        for record in base.members[keys["Beta"]]
    }
    by_name_key = procedures_module.filter_series_catalog(
        base,
        mark_status_ids=frozenset(),
        mark_status="schauen",
        status_of_path=lambda path: "schauen" if path in beta_paths else None,
    )
    assert [row["name"] for row in by_name_key["series"]] == ["Beta"]

    # "Not seen" negates gesehen at series level (neu and unstatused count).
    not_seen = procedures_module.filter_series_catalog(
        base, mark_status="not_seen", series_statuses=statuses
    )
    assert [row["name"] for row in not_seen["series"]] == ["Beta", "Gamma"]


def test_series_catalog_groups_roman_seasons_by_filename_marker() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Wilder (S01_E01) - Knochen"),
        recording("Wilder (S02_E01) - Blut"),
        recording("Wilder (S04_E06) - Schande"),
    ]
    indexed_metadata = {
        library[0].path.as_posix(): {"series_name": "Wilder"},
        library[1].path.as_posix(): {"series_name": "Wilder II"},
        library[2].path.as_posix(): {"series_name": "Wilder IV"},
    }
    base = procedures_module.series_catalog_base(library, patterns, indexed_metadata)
    assert [row["name"] for row in base.rows] == ["Wilder"]
    assert base.rows[0]["episodes"] == 3


def test_series_catalog_rating_range_filters() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Alpha - Erste Folge"),
        recording("Alpha - Zweite Folge"),
        recording("Beta - Erste Folge"),
        recording("Beta - Zweite Folge"),
        recording("Gamma - Erste Folge"),
        recording("Gamma - Zweite Folge"),
    ]
    indexed_metadata = {
        library[0].path.as_posix(): {"series_name": "Alpha"},
        library[1].path.as_posix(): {"series_name": "Alpha"},
        library[2].path.as_posix(): {"series_name": "Beta"},
        library[3].path.as_posix(): {"series_name": "Beta"},
        library[4].path.as_posix(): {"series_name": "Gamma"},
        library[5].path.as_posix(): {"series_name": "Gamma"},
    }
    base = procedures_module.series_catalog_base(library, patterns, indexed_metadata)
    keys = {str(row["name"]): str(row["key"]) for row in base.rows}
    ratings = {
        keys["Alpha"]: {"imdb_rating": 7.5, "imdb_votes": 10, "imdb_id": "tt0000001"},
        keys["Beta"]: {"imdb_rating": 9.1, "imdb_votes": 10, "imdb_id": "tt0000002"},
    }
    user_ratings = {
        keys["Alpha"]: 8.0,
        keys["Beta"]: 6.0,
        keys["Gamma"]: 9.0,
    }

    from avior_mediamanagement import dataquery

    rows = procedures_module.series_query_rows(base, ratings=user_ratings, series_ratings=ratings)
    result = dataquery.run_query(
        rows, source="series", filters=[{"field": "imdb_rating", "op": ">", "value": 7.5}],
        select="name,imdb_rating,imdb_votes,rating",
    )
    assert result["rows"] == [
        {"name": "Beta", "imdb_rating": 9.1, "imdb_votes": 10, "rating": 6.0}
    ]

    imdb_only = procedures_module.filter_series_catalog(
        base, imdb_rating_from=8.0, series_ratings=ratings, user_ratings=user_ratings
    )
    assert [row["name"] for row in imdb_only["series"]] == ["Beta"]

    user_only = procedures_module.filter_series_catalog(
        base, user_rating_from=8.0, series_ratings=ratings, user_ratings=user_ratings
    )
    assert [row["name"] for row in user_only["series"]] == ["Alpha", "Gamma"]

    combined = procedures_module.filter_series_catalog(
        base,
        imdb_rating_to=8.0,
        user_rating_from=7.0,
        series_ratings=ratings,
        user_ratings=user_ratings,
    )
    assert [row["name"] for row in combined["series"]] == ["Alpha"]
    assert combined["series"][0]["user_rating"] == 8.0

    by_user_asc = procedures_module.filter_series_catalog(
        base, sort="user_rating", series_ratings=ratings, user_ratings=user_ratings
    )
    assert [row["name"] for row in by_user_asc["series"]] == ["Beta", "Alpha", "Gamma"]
    by_user_desc = procedures_module.filter_series_catalog(
        base,
        sort="user_rating-desc",
        series_ratings=ratings,
        user_ratings=user_ratings,
    )
    assert [row["name"] for row in by_user_desc["series"]] == ["Gamma", "Alpha", "Beta"]


def test_library_series_filters_membership_but_keeps_full_counts() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Morden im Norden - Am Abgrund"),
        recording("Morden im Norden - Andere Folge"),
        recording("Morden im Norden - Noch eine Folge"),
    ]
    ids_by_path = {movie.path.as_posix(): index for index, movie in enumerate(library, start=1)}
    indexed_metadata = {
        movie.path.as_posix(): {
            "video_mtime": movie.modified,
            "genre": "crime" if index == 1 else "drama",
            "year": 2024 if index == 1 else 2020,
            "recorded_at": "2026-11-20T20:00:00" if index == 1 else "2025-01-01T20:00:00",
        }
        for index, movie in enumerate(library, start=1)
    }

    result = procedures_module.library_series(
        library,
        episode_patterns=patterns,
        indexed_metadata=indexed_metadata,
        mark_status_ids=frozenset({1}),
        tmdb_of=lambda path: ids_by_path[path],
        genre_filter="crime",
        year_from=2024,
        year_to=2024,
        from_date="2026-11-20",
        to_date="2026-11-20",
    )

    assert result["total"] == 1
    assert result["series"][0]["name"] == "Morden im Norden"
    assert result["series"][0]["episodes"] == 3
    assert result["series"][0]["seasons"] is None


def test_library_series_sorts_before_paging() -> None:
    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    library = [
        recording("Alpha - Erste Folge"),
        recording("Alpha - Zweite Folge"),
        recording("Alpha - Dritte Folge"),
        recording("Beta (120) - Eine Folge"),
    ]

    first = procedures_module.library_series(
        library, episode_patterns=patterns, sort="episodes-desc", limit=1, offset=0
    )
    second = procedures_module.library_series(
        library, episode_patterns=patterns, sort="episodes-desc", limit=1, offset=1
    )

    assert first["total"] == 1
    assert first["series"][0]["name"] == "Alpha"
    assert second["series"] == []


def test_new_arrivals_are_rendered_with_count_and_rows() -> None:
    """The service writes the answer; the model only copies it."""
    import time

    now = time.time()
    movies = [
        replace(recording("SOKO Potsdam - Kalte Fische"), modified=now - 3600),
        replace(recording("Watzmann ermittelt (51) - Schnee von gestern"), modified=now - 7200),
    ]

    result = library_search(movies, days=7, kind="krimi", indexed_metadata={})

    rendered = result["rendered"]
    assert result["total"] == 2
    assert rendered.startswith("In den letzten 7 Tagen kamen 2 Krimis dazu.")
    assert rendered.index("SOKO Potsdam - Kalte Fische") < rendered.index("Watzmann ermittelt (51)")


def test_the_rendered_arrivals_say_when_the_list_is_cut() -> None:
    import time

    now = time.time()
    movies = [
        replace(recording(f"Watzmann ermittelt ({index}) - Folge {index}"), modified=now - index)
        for index in range(1, 46)
    ]

    rendered = library_search(movies, days=7, kind="krimi", indexed_metadata={})["rendered"]

    assert "kamen 45 Krimis dazu." in rendered
    assert rendered.count("\n- ") == 40
    assert "Die vollständige Liste steht in der Oberfläche." in rendered


def test_without_a_day_window_there_is_no_rendered_text() -> None:
    result = library_search([recording("SOKO Potsdam - Kalte Fische")], kind="krimi", indexed_metadata={})

    assert "rendered" not in result


def test_an_empty_window_is_rendered_as_such() -> None:
    rendered = library_search([], days=7, kind="krimi", indexed_metadata={})["rendered"]

    assert rendered == "In den letzten 7 Tagen kam nichts Neues dazu."

def test_recommend_keeps_high_ratings_and_drops_settled_works() -> None:
    """Seen and wanted are the account's own statuses - the only exclusion."""
    entries = [
        {"title": "Gut", "year": 2001, "path": "/gut.mkv", "tmdb_id": 1, "imdb_rating": 8.1, "imdb_votes": 25},
        {"title": "Grenze", "year": 2002, "path": "/grenze.mkv", "tmdb_id": 2, "imdb_rating": 7.0},
        {"title": "Zu schlecht", "year": 2003, "path": "/schlecht.mkv", "tmdb_id": 3, "imdb_rating": 6.9},
        {"title": "Gesehen", "year": 2004, "path": "/gesehen.mkv", "tmdb_id": 4, "imdb_rating": 8.5},
        {"title": "Geplant", "year": 2005, "path": "/geplant.mkv", "tmdb_id": 5, "imdb_rating": 9.0},
        {"title": "Kein Interesse", "year": 2006, "path": "/kein.mkv", "tmdb_id": 6, "imdb_rating": 7.9},
    ]
    marks = {
        "/gesehen.mkv": "gesehen",
        "/geplant.mkv": "schauen",
        "/kein.mkv": "kein_interesse",
    }

    result = recommend(entries, marks, minimum=7.0, limit=5)

    assert [film["title"] for film in result["films"]] == ["Gut", "Grenze"]
    assert [film["imdb_votes"] for film in result["films"]] == [25, None]
    assert result["total"] == 2
    assert result["excluded_seen"] == 1
    assert result["excluded_wanted"] == 2


def test_recommend_excludes_a_work_when_only_the_second_copy_is_marked() -> None:
    entries = [
        {"title": name, "path": name, "tmdb_id": film_id, "imdb_rating": score}
        for name, film_id, score in (("A", 1, 9), ("A HD", 1, 9), ("B", 2, 8), ("C", 3, 7))
    ]
    page = recommend(entries, {"A HD": "gesehen"}, limit=1, offset=1)
    assert (page["excluded_seen"], page["total"], page["returned"]) == (1, 2, 1)
    assert [film["title"] for film in page["films"]] == ["C"]


def test_direct_chat_exact_title_and_timer_windows_before_paging() -> None:
    result = library_search([recording("Alpha II"), recording("Alpha")], exact_title="ALPHA", limit=1)
    assert result["total"] == 1
    assert result["recordings"][0]["name"] == "Alpha"
    now = datetime(2026, 10, 30, 0, 30)
    timers = [
        {**timer("Overnight", "", now - timedelta(hours=1)), "recording": True},
        timer("Past", "", now - timedelta(minutes=5)),
        timer("Later", "", now + timedelta(hours=2)),
        timer("Soon", "", now + timedelta(hours=1)),
    ]
    active = planned(timers, start_from=TODAY, start_to=TODAY, active_only=True)
    assert [row["title"] for row in active["timers"]] == ["Overnight"]
    page = planned(timers, start_from=TODAY, start_to=TODAY, upcoming_after=now, limit=1, offset=1)
    assert (page["total"], page["returned"]) == (2, 1)
    assert [row["title"] for row in page["timers"]] == ["Later"]
    lookup_page = lookup("Alpha", decisions=[], timer_rows=[], library=[recording("Alpha"), recording("Alpha II")], today=TODAY, limit=1, offset=1)
    assert lookup_page["returned"] == 1
    assert lookup_page["total"] == 2


def test_chat_reads_the_pool_once_and_does_not_assume_failed_marks_are_unseen(tmp_path, monkeypatch):
    from avior_mediamanagement import app as app_module
    from tests.test_app import _indexed_movies, _movie_db_app, _run

    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    service = app.state.timer_service
    loads = []
    results = []

    def pool():
        loads.append("pool")
        return ()

    async def fake_chat(**kwargs):
        run = kwargs["run_tool"]
        await run("service_status", {})
        assert not loads
        await run("library_search", {"q": "Alpha"})
        await run("library_search", {"q": "Beta"})
        assert loads == ["pool"]
        results.append(await run("recommend_films", {}))
        return {"reply": "OK", "tool_calls": [], "served_by": {}}

    def unavailable(*_args):
        raise OSError("marks unavailable")

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)
    monkeypatch.setattr(service, "pending_movies", pool)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        _indexed_movies(service, tmp_path, ["Alpha", "Beta"])
        monkeypatch.setattr(service.media_marks, "statuses_by_work_key", unavailable)
        return await web.post("/api/chat", json={"messages": [{"role": "user", "content": "Beratung"}]})

    response = asyncio.run(_run(app, scenario))
    assert response.status_code == 200
    assert results[0]["error"]
    assert not results[0].get("films")


def test_recommend_counts_one_row_per_film_and_names_unrated_copies() -> None:
    """A film with two tiers is still one recommendation."""
    entries = [
        {"title": "Film", "path": "/a/720p.mkv", "tmdb_id": 7, "imdb_rating": 7.8},
        {"title": "Film", "path": "/a/1080p.mkv", "tmdb_id": 7, "imdb_rating": 7.8},
        {"title": "Ohne Wert", "path": "/ohne.mkv", "tmdb_id": 8, "imdb_rating": None},
        {"title": "Ohne Film", "path": "/fremd.mkv", "tmdb_id": None, "imdb_rating": None},
    ]

    result = recommend(entries, {}, minimum=7.0, limit=5)

    assert len(result["films"]) == 1
    assert result["films"][0]["path"] == "/a/720p.mkv"
    assert result["without_rating"] == 2


def test_an_avior_n_of_m_marker_belongs_to_its_series() -> None:
    """A "(7_8)" name is an episode, not a series; the year suffix is not one."""
    from avior_mediamanagement.config import load_config
    from avior_mediamanagement.rules import episode_number, series_key, season_number

    patterns = load_config("config.example.yaml", {}).series.episode_patterns

    assert series_key("Babylon Berlin (7_8) (2026)", patterns) == series_key(
        "Babylon Berlin", patterns
    )
    assert episode_number("Babylon Berlin (7_8) (2026)", patterns) == "7"
    assert season_number("Babylon Berlin (7_8) (2026)", patterns) is None


@pytest.mark.slow
def test_the_chat_runs_a_query_over_the_service_rows(tmp_path: Path, monkeypatch) -> None:
    """The query tool is dispatched by the service, not by the model's data."""
    import yaml

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["playback"] = {
        "targets": [
            {
                "name": "desktop",
                "template": "dvbplay://{{path}}",
                "path_map": {"/media": "server/media"},
            }
        ]
    }
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    movie = recording("Stralsund - Tote Träume")
    library = LibraryIndex(
        movies=(movie,),
        by_canonical_key={movie.canonical_key: (movie,)},
        scan_errors=(),
        by_name_key={movie.canonical_key: (movie,)},
        scanned_at=datetime(2026, 10, 29, 22, 30),
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=None,
        library_scanner=lambda roots, **_kwargs: library,
        start_scheduler=False,
        environment={"LLM_SERVICE_URL": "http://llm-service:8643"},
    )
    from avior_mediamanagement.config import LlmConfig
    monkeypatch.setattr(LlmConfig, "service_config", lambda self: {
        "chat": [{"id": "chat-1", "model": "test", "api": "openai"}],
        "chat_options": {"allow_queries": True},
    })
    seen: dict[str, object] = {}

    async def fake_chat(**kwargs):
        seen["allow_queries"] = kwargs.get("allow_queries")
        result = await kwargs["run_tool"](
            "query",
            {
                "source": "library",
                "filter": '[{"field": "title", "op": "contains", "value": "stralsund"}]',
            },
        )
        return {"reply": json.dumps(result), "tool_calls": [{"name": "query"}], "served_by": {}}

    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                return await web.post(
                    "/api/chat",
                    json={"messages": [{"role": "user", "content": "Welche Stralsund-Aufnahmen gibt es?"}]},
                )

    response = asyncio.run(run())
    assert response.status_code == 200, response.text
    assert seen["allow_queries"] is True
    reply = json.loads(response.json()["reply"])
    assert reply["total"] == 1
    assert reply["rows"][0]["title"] == "Stralsund - Tote Träume"
    assert reply["rows"][0]["path"] == movie.path.as_posix()
    # The UI renders Play from the row; without the link the operator would
    # have to retype the path.
    play = reply["rows"][0]["play"]
    assert play and play[0]["url"].startswith("dvbplay://")


@pytest.mark.slow
def test_the_library_filters_by_rating_from_the_works_copy(tmp_path: Path) -> None:
    """The rating comes from the film database's copy, not from the sidecar."""
    from avior_mediamanagement.app import create_app as factory
    from avior_mediamanagement.works import Works

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    movie = recording("Stralsund - Tote Träume")
    library = LibraryIndex(
        movies=(movie,),
        by_canonical_key={movie.canonical_key: (movie,)},
        scan_errors=(),
        by_name_key={movie.canonical_key: (movie,)},
        scanned_at=datetime(2026, 10, 29, 22, 30),
    )
    works = Works(tmp_path / "state" / "works.sqlite")
    works.replace([(movie.path.as_posix(), 1, "Stralsund - Tote Träume", 8.4, "[]", None)])
    works.close()
    app = factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=None,
        library_scanner=lambda roots, **_kwargs: library,
        environment={},
        start_scheduler=False,
        require_auth=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                return (
                    await web.get("/api/library?min_rating=8"),
                    await web.get("/api/library?min_rating=9"),
                    await web.get("/api/library?min_rating=11"),
                )

    at_eight, at_nine, invalid = asyncio.run(run())
    assert at_eight.status_code == 200
    assert at_eight.json()["total"] == 1
    assert at_nine.json()["total"] == 0
    assert invalid.status_code == 400


def test_series_episodes_flags_guide_for_unresolved_new_episode() -> None:
    from avior_mediamanagement.series_catalog import EpisodeGuide

    movie = replace(recording("SOKO 5113 - Unbekannt"), modified=1_000.0)
    metadata = {
        movie.path.as_posix(): {
            "video_mtime": 1_000.0,
            "recorded_at": "2026-11-02T20:15:00",
        }
    }
    guide = EpisodeGuide.from_entries(
        [{"season": 1, "episode": 1, "title": "Bekannt"}],
        fetched_at=datetime(2026, 11, 1, 20, 15).timestamp(),
    )
    result = series_episodes(
        "SOKO 5113",
        decisions=[],
        timer_rows=[],
        library=[movie],
        patterns=(),
        indexed_metadata=metadata,
        episode_guide=guide,
        today=date(2026, 11, 2),
    )

    assert result["guide_needs_refresh"] is True


def test_the_newest_recordings_follow_the_recording_date() -> None:
    """The episode number is not the recording date; a series is a trap here."""
    newer, older = (
        replace(
            recording("SOKO 5113 - Der Neue"),
            modified=1_000.0,
        ),
        replace(
            recording("SOKO 5113 - Betrogen"),
            modified=2_000.0,
        ),
    )
    metadata = {
        newer.path.as_posix(): {
            "video_mtime": 1_000.0,
            "recorded_at": "2026-11-01T20:15:00",
        },
        older.path.as_posix(): {
            "video_mtime": 2_000.0,
            "recorded_at": "2020-01-01T20:15:00",
        },
    }
    from avior_mediamanagement.series_catalog import EpisodeGuide

    guide = EpisodeGuide.from_entries(
        [
            {"season": 6, "episode": 4, "title": "Der Neue"},
            {"season": 6, "episode": 3, "title": "Betrogen"},
        ]
    )
    result = series_episodes(
        "SOKO 5113",
        decisions=[],
        timer_rows=[],
        library=[newer, older],
        patterns=(),
        indexed_metadata=metadata,
        episode_guide=guide,
        today=date(2026, 11, 1),
    )

    assert [row["recorded_at"] for row in result["newest_recorded"]] == [
        "2026-11-01T20:15:00",
        "2020-01-01T20:15:00",
    ]
    assert result["newest_recorded"][0]["episode"] == "Der Neue"
    assert result["newest_recorded"][0]["season"] == 6
    assert result["newest_recorded"][0]["episode_in_season"] == 4
    assert all("recorded_at" in row for row in result["library"])


def test_a_short_series_name_does_not_pull_in_other_series() -> None:
    """The former substring fallback mixed SOKO Köln and a Sokolov concert in."""
    library = [
        recording("SOKO - Betrogen"),
        recording("SOKO Köln - Wut"),
        recording("SOKO Leipzig - Wir sehen uns gestern"),
        recording("David Fray und Valery Sokolov in Verbier - Beethoven Sonate"),
    ]

    result = series_episodes(
        "SOKO",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=(),
        today=date(2026, 11, 1),
    )

    assert [row["episode"] for row in result["library"]] == ["Betrogen"]


def test_a_multi_word_phrase_still_finds_its_series() -> None:
    """The fallback exists for "in aller", not for partial single words."""
    library = [recording("In aller Freundschaft (1000) - Ringtausch")]

    result = series_episodes(
        "in aller",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=(),
        today=date(2026, 11, 1),
    )

    assert result["library_count"] == 1
    assert [row["episode"] for row in result["library"]] == [
        "Ringtausch"
    ] or result["library"][0]["episode"].startswith("Ringtausch")


def test_a_shared_folder_does_not_merge_distinct_series_from_their_sidecars() -> None:
    """SOKO 5113, SOKO Köln and SOKO Leipzig share one folder on the share."""
    koeln = replace(
        recording("SOKO Köln - Wut"),
        path=Path("/media/tv/KrimiHD/SOKO/SOKO Köln - Wut.mkv"),
    )
    leipzig = replace(
        recording("SOKO Leipzig - Windschatten"),
        path=Path("/media/tv/KrimiHD/SOKO/SOKO Leipzig - Windschatten.mkv"),
    )
    metadata = {
        koeln.path.as_posix(): {"series_name": "SOKO Köln"},
        leipzig.path.as_posix(): {"series_name": "SOKO Leipzig"},
    }

    koeln_result = series_episodes(
        "SOKO Köln",
        decisions=[],
        timer_rows=[],
        library=[koeln, leipzig],
        patterns=(),
        indexed_metadata=metadata,
        today=date(2026, 11, 1),
    )
    assert [row["episode"] for row in koeln_result["library"]] == ["Wut"]

    soko_result = series_episodes(
        "SOKO",
        decisions=[],
        timer_rows=[],
        library=[koeln, leipzig],
        patterns=(),
        indexed_metadata=metadata,
        today=date(2026, 11, 1),
    )
    assert soko_result["library_count"] == 0


def test_series_episodes_pages_through_the_library() -> None:
    """1691 episodes do not fit one page; the offset selects the page."""
    library = [recording(f"SOKO - Folge {number}") for number in range(1, 6)]

    page = series_episodes(
        "SOKO",
        decisions=[],
        timer_rows=[],
        library=library,
        patterns=(),
        limit=2,
        offset=2,
        today=date(2026, 11, 1),
    )

    assert [row["episode"] for row in page["library"]] == ["Folge 3", "Folge 4"]
    assert page["library_count"] == 5
    assert page["returned"] == 2
    assert page["offset"] == 2
    assert page["truncated"] is True
    assert "3–4" in str(page["hint"])


def test_a_phrase_that_matches_several_series_is_not_merged() -> None:
    """Agatha Christie is Poirot, Marple and two documentaries - not one series."""
    poirot = replace(
        recording("Agatha Christies Poirot - Die blaue Geranie"),
        path=Path("/media/tv/KrimiHD/Agatha Christie/Agatha Christies Poirot - Die blaue Geranie.mkv"),
    )
    marple = replace(
        recording("Agatha Christie's Marple - Ruhe unsanft"),
        path=Path("/media/tv/KrimiHD/Agatha Christie/Agatha Christie's Marple - Ruhe unsanft.mkv"),
    )
    metadata = {
        poirot.path.as_posix(): {"series_name": "Agatha Christies Poirot"},
        marple.path.as_posix(): {"series_name": "Agatha Christie's Marple"},
    }

    merged = series_episodes(
        "Agatha Christie",
        decisions=[],
        timer_rows=[],
        library=[poirot, marple],
        patterns=(),
        indexed_metadata=metadata,
        today=date(2026, 11, 1),
    )
    assert merged["library_count"] == 0
    assert set(merged["suggestions"] or []) == {
        "Agatha Christies Poirot",
        "Agatha Christie's Marple",
    }

    exact = series_episodes(
        "Agatha Christies Poirot",
        decisions=[],
        timer_rows=[],
        library=[poirot, marple],
        patterns=(),
        indexed_metadata=metadata,
        today=date(2026, 11, 1),
    )
    assert exact["library_count"] == 1
    assert exact["library"][0]["episode"] == "Die blaue Geranie"


def test_library_facet_alternatives_intersect_with_dates_before_paging() -> None:
    movies = [recording(title) for title in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon")]
    metadata = {
        movie.path.as_posix(): {
            "info_line": f"{form}, Deutschland 2025",
            "content_genres": f'["{genre}"]',
            "recorded_at": f"2026-12-{day}T20:15:00",
        }
        for movie, form, genre, day in zip(
            movies,
            ("Spielfilm", "Fernsehfilm", "Kurzfilm", "Spielfilm", "Fernsehfilm"),
            ("Krimi", "Drama", "Drama", "Action", "Krimi"),
            (20, 21, 21, 21, 22),
            strict=True,
        )
    }
    result = library_search(
        movies, indexed_metadata=metadata,
        content_genre="krimi | Drama", program_type="Spielfilm|Fernsehfilm",
        from_date="2026-12-20", to_date="2026-12-21", offset=1, limit=1,
    )
    assert result["total"] == 2
    assert [row["name"] for row in result["recordings"]] == ["Beta"]


def test_library_search_filters_and_sorts_by_program_type() -> None:
    movies = [recording("Spielfilm Eins"), recording("Doku Zwei"), recording("Serie Drei")]
    paths = [movie.path.as_posix() for movie in movies]
    indexed_metadata = {
        paths[0]: {"info_line": "Spielfilm USA 1998"},
        paths[1]: {"content_genres": '["Dokumentarfilm"]'},
        paths[2]: {"info_line": "Krimiserie Deutschland 2024", "txt_series": "Serie Drei"},
    }

    filtered = library_search(
        movies, indexed_metadata=indexed_metadata, program_type="Spielfilm"
    )
    assert [row["path"] for row in filtered["recordings"]] == [paths[0]]
    assert filtered["recordings"][0]["program_types"] == ["Spielfilm"]

    documentary = library_search(
        movies, indexed_metadata=indexed_metadata, program_type="Dokumentation"
    )
    assert [row["path"] for row in documentary["recordings"]] == [paths[1]]

    ordered = library_search(
        movies, indexed_metadata=indexed_metadata, sort="program_type"
    )
    assert [row["path"] for row in ordered["recordings"]] == [
        paths[1],
        paths[2],
        paths[0],
    ]
    assert ordered["recordings"][0]["program_types"] == ["Dokumentation"]


def test_library_search_filters_and_sorts_by_content_genre() -> None:
    movies = [recording("Drama Film"), recording("Krimi Film"), recording("Ohne Genre")]
    paths = [movie.path.as_posix() for movie in movies]
    indexed_metadata = {
        paths[0]: {"content_genres": '["Drama"]'},
        paths[1]: {"content_genres": '["Krimi","Drama"]'},
        paths[2]: {},
    }

    filtered = library_search(
        movies, indexed_metadata=indexed_metadata, content_genre="Krimi"
    )
    assert [row["path"] for row in filtered["recordings"]] == [paths[1]]

    ascending = library_search(
        movies, indexed_metadata=indexed_metadata, sort="content_genre"
    )
    assert ascending["recordings"][-1]["path"] == paths[2]
    assert ascending["recordings"][0]["content_genres"] == ["Drama"]


def test_library_series_filters_and_sorts_by_content_genre() -> None:
    from avior_mediamanagement.config import load_config

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    movies = [
        recording("Alpha - Eins"),
        recording("Alpha - Zwei"),
        recording("Beta - Eins"),
        recording("Beta - Zwei"),
    ]
    metadata = {}
    for movie in movies[:2]:
        metadata[movie.path.as_posix()] = {
            "series_name": "Alpha",
            "content_genres": '["Drama"]',
        }
    for movie in movies[2:]:
        metadata[movie.path.as_posix()] = {"series_name": "Beta"}

    filtered = library_series(
        movies,
        episode_patterns=patterns,
        indexed_metadata=metadata,
        content_genre="Drama",
    )
    assert [row["name"] for row in filtered["series"]] == ["Alpha"]

    alternatives = library_series(
        movies, episode_patterns=patterns, indexed_metadata=metadata,
        content_genre="Krimi|Drama",
    )
    assert [row["name"] for row in alternatives["series"]] == ["Alpha"]

    ascending = library_series(
        movies,
        episode_patterns=patterns,
        indexed_metadata=metadata,
        sort="content_genre",
    )
    assert [row["name"] for row in ascending["series"]] == ["Alpha", "Beta"]
