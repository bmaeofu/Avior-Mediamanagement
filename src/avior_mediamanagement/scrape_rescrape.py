"""Run selected maintenance actions in Avior-Dedup; mark reviewed NFOs locally."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import httpx
from movie_metadata.nfo_xml import set_tag_text, update_nfo_updated_date, write_xml_tree
from pydantic import BaseModel


class _SelectionStatus(BaseModel, strict=True):
    running: bool
    total: int
    done: int
    ok: int
    failed: int
    current: str | None
    error: str | None
    results: list[dict[str, Any]]


def selection_updates(
    environment: Mapping[str, str], action: str, paths: list[str]
) -> Iterator[_SelectionStatus]:
    """Submit once. A failed poll does not mean the remote job stopped."""
    url = environment.get("AVIOR_DEDUP_URL", "").strip().rstrip("/")
    token = environment.get("AVIOR_DEDUP_API_TOKEN", "").strip()
    if not url or not token:
        raise RuntimeError("Avior-Dedup: AVIOR_DEDUP_URL und AVIOR_DEDUP_API_TOKEN konfigurieren.")
    jobs = f"{url}/api/selection/jobs"
    selected = set(paths)
    try:
        with httpx.Client(
            headers={"Authorization": f"Bearer {token}"}, timeout=15, trust_env=False
        ) as client:
            response = client.post(jobs, json={"action": action, "paths": paths})
            response.raise_for_status()
            job_id = response.json()["job_id"]
            if not isinstance(job_id, str) or not job_id.replace("-", "").isalnum():
                raise ValueError("job_id")
            while True:
                response = client.get(f"{jobs}/{job_id}")
                response.raise_for_status()
                status = _SelectionStatus.model_validate_json(response.content)
                completed = {result["path"] for result in status.results}
                if (
                    status.total != len(paths)
                    or not completed <= selected
                    or len(completed) != len(status.results)
                    or status.done != len(completed)
                    or status.ok + status.failed != status.done
                    or (status.current is not None and status.current not in selected)
                    or (not status.running and not status.error and completed != selected)
                ):
                    raise ValueError("selection")
                yield status
                if not status.running:
                    return
                time.sleep(1)
    except httpx.HTTPStatusError as exc:
        response = exc.response
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        message = detail if isinstance(detail, str) else response.reason_phrase
        raise RuntimeError(f"Avior-Dedup (HTTP {response.status_code}): {message}") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise RuntimeError("Avior-Dedup nicht erreichbar. Auftragsstatus in Avior-Dedup prüfen.") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Ungültige Auftragsantwort von Avior-Dedup.") from exc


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
