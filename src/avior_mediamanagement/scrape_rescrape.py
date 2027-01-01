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
from pydantic import BaseModel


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
    except OSError as exc:
        return {"ok": False, "path": str(recording), "error": f"could not write .nfo: {exc}"}
    return {"ok": True, "path": str(recording), "status": "nfo file ok"}
