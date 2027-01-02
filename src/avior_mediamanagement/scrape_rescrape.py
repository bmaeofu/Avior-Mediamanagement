"""Run selected maintenance actions in Avior-Dedup; mark reviewed NFOs locally."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from movie_metadata.nfo_xml import set_tag_text, update_nfo_updated_date, write_xml_tree
from pydantic import BaseModel, ConfigDict, Field

from .nfo_lock import NfoLockError, recording_lock


class _SelectionStatus(BaseModel, strict=True):
    job_id: str | None = None
    running: bool
    total: int
    done: int
    ok: int
    failed: int
    current: str | None
    error: str | None
    results: list[dict[str, Any]]


class SelectionError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class _Candidate(BaseModel, strict=True):
    id: str
    kind: Literal["movie", "series", "episode"]
    title: str
    original_title: str | None
    year: int | None
    runtime: int | None
    plot: str | None
    countries: list[str]
    cast: list[str]
    tmdb_id: int | None
    imdb_id: str | None
    series_title: str | None
    season: int | None
    episode: int | None
    seasons: list[int]
    score: float | None
    plot_sim_score: float | None
    fit: int | None
    reason: str | None


class _Preview(BaseModel, strict=True):
    session: str
    path: str
    running: bool
    stage: Literal["search", "details", "score", "chat", "done", "error"]
    error: str | None
    warnings: list[str]
    source: Literal["txt", "log", "none"]
    source_year: int | None
    recording_title: str | None
    recording_info: str | None
    recording_plot: str | None
    view: Literal["titles", "episodes"]
    suggested_id: str | None = None
    ambiguous: list[dict[str, Any]] = Field(default_factory=list)
    has_more: bool
    has_unassessed: bool
    candidates: list[_Candidate]


@contextmanager
def _dedup(environment: Mapping[str, str]) -> Iterator[httpx.Client]:
    url = environment.get("AVIOR_DEDUP_URL", "").strip().rstrip("/")
    token = environment.get("AVIOR_DEDUP_API_TOKEN", "").strip()
    if not url:
        raise SelectionError(503, "Avior-Dedup ist nicht konfiguriert.")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with httpx.Client(
            base_url=f"{url}/api/selection/", headers=headers,
            timeout=15, trust_env=False, follow_redirects=False,
        ) as client:
            yield client
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        messages = {
            409: "Auftrag läuft bereits oder die Aufnahme hat sich geändert. Auswahl erneut prüfen.",
            410: "Auswahl abgelaufen. Bitte erneut suchen.",
            422: "Ungültige Auswahl für diese Aufnahme.",
        }
        raise SelectionError(
            code if code in messages else 502,
            messages.get(code, f"Avior-Dedup: Anfrage fehlgeschlagen (HTTP {code})."),
        ) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise SelectionError(
            502, "Avior-Dedup nicht erreichbar. Auftragsstatus in Avior-Dedup prüfen."
        ) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise SelectionError(502, "Ungültige Antwort von Avior-Dedup.") from exc


_PRIVATE = re.compile(r"https?://|\bbearer\s+|\bapi[_-]?key\b", re.IGNORECASE)


def _public_message(message: str, environment: Mapping[str, str]) -> str:
    token = environment.get("AVIOR_DEDUP_API_TOKEN", "").strip()
    if _PRIVATE.search(message) or (token and token in message):
        return "Fehler bei der Abfrage in Avior-Dedup."
    return message


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("identifier")
    return value


def candidate_request(
    environment: Mapping[str, str], method: str, *, payload: dict | None = None,
    session: str | None = None, path: str | None = None,
) -> dict:
    with _dedup(environment) as client:
        if method == "POST":
            response = client.post("candidates", json=payload).raise_for_status()
            data = response.json()
            key = _identifier(data["session"])
            if (session is not None and session != key) or data.get("path", path) != path:
                raise ValueError("session")
            return {"session": key}
        response = client.request(method, f"candidates/{_identifier(session)}").raise_for_status()
        if method == "DELETE":
            return {}
        preview = _Preview.model_validate_json(response.content)
        if preview.session != session or preview.path != path:
            raise ValueError("session")
        if preview.error:
            preview.error = _public_message(preview.error, environment)
        preview.warnings = [_public_message(warning, environment) for warning in preview.warnings]
        return preview.model_dump()


def _submit(client: httpx.Client, payload: dict) -> str:
    response = client.post("jobs", json=payload).raise_for_status()
    return _identifier(response.json()["job_id"])


def submit_manual(environment: Mapping[str, str], path: str, session: str, candidate_id: str) -> str:
    """Wait for acceptance so stale selections are reported directly to the caller."""
    with _dedup(environment) as client:
        return _submit(client, {
            "action": "manual", "paths": [path], "session": session, "candidate_id": candidate_id,
        })


class _EpisodeAfterwork(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    kind: str
    path: str | None = None
    status: Literal["done", "pending", "conflict"]
    error: str | None = None


class _EpisodeResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    path: str
    status: Literal["applied", "skipped", "failed"]
    reason: str | None = None
    ok: bool | None = None
    afterworks: list[_EpisodeAfterwork] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class _EpisodeStatus(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    client_job_id: str
    running: bool
    cancelled: bool
    total: int
    done: int
    ok: int
    skipped: int
    failed: int
    current: str | None
    error: str | None
    results: list[_EpisodeResult]
    provider_notices: list[str] = Field(default_factory=list)
    pending_afterworks: list[dict[str, Any]] = Field(default_factory=list)


def _validate_episode_status(
    status: _EpisodeStatus, client_job_id: str, paths: list[str], environment: Mapping[str, str]
) -> dict:
    if status.client_job_id != client_job_id:
        raise ValueError("episode job id")
    if status.total != len(paths):
        raise ValueError("episode total")
    if status.done != status.ok + status.skipped + status.failed:
        raise ValueError("episode counters")
    if len(status.results) != status.done:
        raise ValueError("episode result count")
    expected = set(paths)
    seen: set[str] = set()
    counts = {"applied": 0, "skipped": 0, "failed": 0}
    for result in status.results:
        if result.path not in expected or result.path in seen:
            raise ValueError("episode result path")
        if result.ok is not None and result.ok != (result.status == "applied"):
            raise ValueError("episode result ok")
        seen.add(result.path)
        counts[result.status] += 1
        if result.reason is not None:
            result.reason = _public_message(result.reason, environment)
        result.warnings = [
            _public_message(warning, environment) for warning in result.warnings
        ]
        for work in result.afterworks:
            if work.error:
                work.error = _public_message(work.error, environment)
    if (status.ok, status.skipped, status.failed) != (
        counts["applied"], counts["skipped"], counts["failed"]
    ):
        raise ValueError("episode status counts")
    if status.current is not None and status.current not in expected:
        raise ValueError("episode current")
    if not status.running and not status.cancelled and not status.error and seen != expected:
        raise ValueError("episode incomplete")
    if status.error:
        status.error = _public_message(status.error, environment)
    status.provider_notices = [
        _public_message(notice, environment) for notice in status.provider_notices
    ]
    return status.model_dump()


def submit_episode_prefill(environment: Mapping[str, str], payload: dict) -> None:
    """Persist the caller's id in Dedup; 409 means busy or a changed payload."""
    client_job_id = _identifier(payload.get("client_job_id"))
    with _dedup(environment) as client:
        response = client.post("episode-prefill/jobs", json=payload)
        if response.status_code == 404:
            raise SelectionError(404, "Auftrag nicht gefunden.")
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("client_job_id") != client_job_id:
            raise SelectionError(502, "Ungültige Antwort von Avior-Dedup.")


def episode_prefill_status(
    environment: Mapping[str, str], client_job_id: str, paths: list[str]
) -> dict:
    """Fetch and strictly validate one durable episode-prefill job status."""
    identifier = _identifier(client_job_id)
    with _dedup(environment) as client:
        disconnects = 0
        while True:
            try:
                response = client.get(f"episode-prefill/jobs/{identifier}")
                if response.status_code == 404:
                    raise SelectionError(404, "Auftrag nicht gefunden.")
                response.raise_for_status()
                break
            except httpx.TransportError:
                if disconnects >= 2:
                    raise
                disconnects += 1
                time.sleep(1)
        status = _EpisodeStatus.model_validate_json(response.content)
        return _validate_episode_status(status, client_job_id, paths, environment)


def cancel_episode_prefill(environment: Mapping[str, str], client_job_id: str) -> None:
    identifier = _identifier(client_job_id)
    with _dedup(environment) as client:
        response = client.delete(f"episode-prefill/jobs/{identifier}")
        if response.status_code == 404:
            raise SelectionError(404, "Auftrag nicht gefunden.")
        response.raise_for_status()
        if not response.content:
            return
        try:
            data = response.json()
        except ValueError:
            return
        if isinstance(data, dict) and "client_job_id" in data and data["client_job_id"] != identifier:
            raise SelectionError(502, "Ungültige Antwort von Avior-Dedup.")


def selection_updates(
    environment: Mapping[str, str], action: str, paths: list[str], *, job_id: str | None = None
) -> Iterator[_SelectionStatus]:
    """Manual jobs are already submitted. Only a read may be repeated."""
    selected = set(paths)
    with _dedup(environment) as client:
        if action == "manual":
            job_id = _identifier(job_id)
        else:
            job_id = _submit(client, {"action": action, "paths": paths})
        disconnects = 0
        while True:
            try:
                response = client.get(f"jobs/{job_id}").raise_for_status()
            except httpx.TransportError:
                if disconnects >= 2:
                    raise
                disconnects += 1
                time.sleep(1)
                continue
            disconnects = 0
            status = _SelectionStatus.model_validate_json(response.content)
            completed = {result["path"] for result in status.results}
            if (
                (status.job_id is not None and status.job_id != job_id)
                or status.total != len(paths)
                or not completed <= selected
                or len(completed) != len(status.results)
                or status.done != len(completed)
                or status.ok + status.failed != status.done
                or (status.current is not None and status.current not in selected)
                or (not status.running and not status.error and completed != selected)
            ):
                raise ValueError("selection")
            if status.error:
                status.error = _public_message(status.error, environment)
            for result in status.results:
                if isinstance(result.get("error"), str):
                    result["error"] = _public_message(result["error"], environment)
            yield status
            if not status.running:
                return
            time.sleep(1)


def mark_nfo_ok(recording: Path) -> dict[str, Any]:
    """Mark an existing NFO as checked: `nfostatus = nfo file ok`."""
    nfo_path = recording.with_suffix(".nfo")
    try:
        with recording_lock(recording):
            if not nfo_path.exists():
                return {"ok": False, "path": str(recording), "error": "no .nfo beside the recording"}
            try:
                tree = ET.parse(nfo_path)
            except (OSError, ET.ParseError) as exc:
                return {"ok": False, "path": str(recording), "error": f"cannot read .nfo: {exc}"}
            root = tree.getroot()
            set_tag_text(root, "nfostatus", "nfo file ok", prefer_at_end=True)
            update_nfo_updated_date(root)
            try:
                write_xml_tree(tree, str(nfo_path))
                if not nfo_path.exists():
                    raise OSError("nfo disappeared")
                saved = ET.parse(nfo_path).getroot()
                if saved.findtext("nfostatus") != "nfo file ok":
                    raise OSError("nfo content check failed")
            except (OSError, ET.ParseError) as exc:
                return {"ok": False, "path": str(recording), "error": f"could not write .nfo: {exc}"}
    except NfoLockError as exc:
        return {"ok": False, "path": str(recording), "error": str(exc)}
    return {"ok": True, "path": str(recording), "status": "nfo file ok"}
