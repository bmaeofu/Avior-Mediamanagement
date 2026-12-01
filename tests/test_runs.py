"""Run history: a cycle is recorded, kept, and readable afterwards."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from avior_mediamanagement.app import create_app as _app_factory


def create_app(*args, **kwargs):
    """The app without the login gate: these tests drive the endpoints."""
    kwargs.setdefault("require_auth", False)
    return _app_factory(*args, **kwargs)
from avior_mediamanagement.runs import MAX_RUNS, RunHistory


def test_a_run_is_recorded_with_its_counts_and_operations(tmp_path: Path) -> None:
    history = RunHistory(tmp_path / "runs.sqlite")
    history.start("run-1", "schedule")
    history.finish(
        "run-1",
        status="ok",
        error=None,
        error_detail=None,
        added=3,
        edited=1,
        deleted=2,
        skipped=40,
        sections={"epg": 1.5, "scan": 12.0},
        conflicts=["timer 7 changed by hand"],
        epg_events=16000,
        library_movies=67043,
        managed_timers=3089,
        operations=[
            {
                "operation_id": "op-1",
                "event_key": "channel|event",
                "movie_key": "allesgelogen",
                "action": "add",
                "status": "confirmed",
                "error": None,
                "updated_at": "2026-10-28T20:30:00+00:00",
            }
        ],
    )

    run = history.get("run-1")

    assert run is not None
    assert (run.status, run.added, run.deleted) == ("ok", 3, 2)
    assert run.sections == {"epg": 1.5, "scan": 12.0}
    assert run.conflicts == ("timer 7 changed by hand",)
    assert run.managed_timers == 3089
    operations = history.operations("run-1")
    assert [(op.operation_id, op.action) for op in operations] == [("op-1", "add")]


def test_a_run_database_from_before_the_managed_column_is_migrated(tmp_path: Path) -> None:
    """runs.sqlite survives a release; the column is added, not demanded."""
    import sqlite3

    path = tmp_path / "runs.sqlite"
    old = sqlite3.connect(path)
    with old:
        old.executescript(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                trigger TEXT NOT NULL,
                error TEXT,
                error_detail TEXT,
                timers_added INTEGER NOT NULL DEFAULT 0,
                timers_edited INTEGER NOT NULL DEFAULT 0,
                timers_deleted INTEGER NOT NULL DEFAULT 0,
                timers_skipped INTEGER NOT NULL DEFAULT 0,
                sections TEXT NOT NULL DEFAULT '{}',
                conflicts TEXT NOT NULL DEFAULT '[]',
                epg_events INTEGER,
                library_movies INTEGER
            );
            INSERT INTO runs(run_id, started_at, status, trigger)
            VALUES ('old-run', '2026-10-29T21:30:00+00:00', 'ok', 'schedule');
            """
        )
    old.close()

    history = RunHistory(path)
    run = history.get("old-run")

    assert run is not None
    assert run.managed_timers is None, "a row written before the column stays unknown"
    assert [record.run_id for record in history.recent()] == ["old-run"]


def test_a_restart_marks_a_leftover_run_as_interrupted(tmp_path: Path) -> None:
    history = RunHistory(tmp_path / "runs.sqlite")
    history.start("run-1", "schedule")

    changed = RunHistory(tmp_path / "runs.sqlite").close_running()

    assert changed == 1
    assert history.get("run-1").status == "interrupted"


@pytest.mark.slow
def test_only_the_newest_runs_are_kept(tmp_path: Path) -> None:
    history = RunHistory(tmp_path / "runs.sqlite")
    for index in range(MAX_RUNS + 5):
        history.start(f"run-{index}", "schedule")
        history.finish(
            f"run-{index}",
            status="ok",
            error=None,
            error_detail=None,
            added=0,
            edited=0,
            deleted=0,
            skipped=0,
            sections={},
            conflicts=[],
            epg_events=0,
            library_movies=0,
            managed_timers=0,
            operations=[],
        )

    kept = history.recent(MAX_RUNS)

    assert len(kept) == MAX_RUNS
    assert "run-0" not in {run.run_id for run in kept}


@pytest.mark.slow
def test_the_api_lists_and_opens_a_run(tmp_path: Path) -> None:
    from tests.test_app import FakeDvbms, empty_library, write_config

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                cycle = await web.post("/api/reconcile")
                runs = await web.get("/api/runs")
                run_id = runs.json()[0]["run_id"]
                detail = await web.get(f"/api/runs/{run_id}")
                missing = await web.get("/api/runs/unknown")
                return cycle, runs, detail, missing

    cycle, runs, detail, missing = asyncio.run(run())

    assert cycle.status_code == 200
    assert runs.status_code == 200
    assert runs.json()[0]["trigger"] == "manual"
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["status"] in {"ok", "configuration-required"}
    assert "operations" in payload and "sections" in payload
    assert missing.status_code == 404


@pytest.mark.slow
def test_a_failed_cycle_keeps_its_traceback(tmp_path: Path) -> None:
    from tests.test_app import FakeDvbms, empty_library, write_config

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()

    async def broken(_channel):
        raise RuntimeError("DVBMS dropped the connection")

    dvbms.get_epg = broken  # type: ignore[method-assign]
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                runs = await web.get("/api/runs")
                return await web.get(f"/api/runs/{runs.json()[0]['run_id']}")

    detail = asyncio.run(run()).json()

    assert detail["status"] == "error"
    assert "DVBMS dropped the connection" in (detail["error"] or "")
    assert "Traceback" in (detail["error_detail"] or "")
