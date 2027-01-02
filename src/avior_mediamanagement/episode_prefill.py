"""Automatic episode NFO prefill: selection, Dedup jobs, durable recovery."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import scrape_rescrape
from .library import sidecar_path, sidecar_series_fields
from .rules import episode_in_season_number, season_number
from .series_catalog import (
    EpisodeGuide,
    _title_lookup_keys,
    _without_article,
    episode_title_key,
)

_PREFILL_GENRE_ROOTS = frozenset({"serienhd", "krimihd"})
_EPISODE_FIELDS = ("tmdb_series_id", "imdb_series_id", "season", "episode")
_UNRESOLVED_STATES = frozenset({"submitting", "accepted", "polling", "unknown"})
_PERSIST_LOCK = threading.RLock()
_PRIVATE = re.compile(r"https?://|\bbearer\s+|\bapi[_-]?key\b", re.IGNORECASE)

_SXXEXX = re.compile(r"(?i)(?:^|[^a-z0-9])s(\d{1,2})[\s._/-]*e(\d{1,3})(?:[^a-z0-9]|$)")
_NXN = re.compile(r"(?i)(?:^|[^0-9])(\d{1,2})x(\d{1,3})(?:[^0-9]|$)")
_STAFFEL = re.compile(r"(?i)staffel\s*(\d+)(?:\s*[,;.-]?\s*folge\s*|\s+folge\s*)(\d+)")
_AIRTIME = re.compile(r"\b\d{1,2}:\d{2}\.\.\d{1,2}:\d{2}\b")
_TECHNICAL = re.compile(
    r"^(?:\d{1,2}:\d{2}:\d{2}\s+Start|Total Size|Monitoring Mode:|Timer Name:|"
    r"avior-go\b|VDR-U\b|OriginalPath:|Recorded/Length:|EncodeParams:|"
    r"Module Results:|Encoder Info:|OutputPath:|Duration:|Parameters:|Video:|Audio:)",
    re.IGNORECASE,
)


def default_state() -> dict[str, Any]:
    return {
        "running": False,
        "phase": None,
        "total": 0,
        "done": 0,
        "applied": 0,
        "skipped": 0,
        "failed": 0,
        "current_series": None,
        "current_episode": None,
        "error": None,
        "started_at": None,
        "finished_at": None,
        "cancelled": False,
        "pending_afterworks": [],
        "provider_notices": [],
        "client_job_id": None,
        "results": [],
        "series_jobs": [],
        "timeout_seconds": 60,
        "cancel_requested": False,
        "slot_acquired": False,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _safe_message(service, message: str) -> str:
    token = str((getattr(service, "environment", {}) or {}).get("AVIOR_DEDUP_API_TOKEN", "")).strip()
    if _PRIVATE.search(message) or (token and token in message):
        return "Fehler bei der Abfrage in Avior-Dedup."
    return message


def _genre_root_segment(path: str) -> str:
    parts = [part.casefold() for part in re.split(r"[\\/]+", str(path)) if part]
    if "tv" in parts:
        index = parts.index("tv")
        return parts[index + 1] if index + 1 < len(parts) else ""
    return ""


def episode_prefill_candidates(base) -> list[tuple[str, str]]:
    """Series like the rating prefill, but every member must map to Serien/Krimi."""
    candidates: list[tuple[str, str]] = []
    for row in getattr(base, "rows", ()):
        if int(row.get("episodes") or 0) < 4:
            continue
        key = str(row.get("key") or "")
        name = str(row.get("name") or "")
        records = getattr(base, "members", {}).get(key, ())
        if not key or not name or not records:
            continue
        roots = [_genre_root_segment(str(getattr(record, "path", ""))) for record in records]
        if roots and all(root in _PREFILL_GENRE_ROOTS for root in roots):
            candidates.append((key, name))
    candidates.sort(key=lambda item: (item[1].casefold(), item[0]))
    return candidates


def valid_episode_identity(root: ET.Element) -> bool:
    """The same validity rule as Dedup's manual_identity() for an episode."""
    if root.tag != "episodedetails":
        return False
    identifiers: dict[str, str] = {}
    for node in root.findall("uniqueid"):
        provider = node.get("type")
        if provider not in ("tmdb_episode", "imdb") or provider in identifiers or not node.text:
            return False
        identifiers[provider] = node.text
    identity: dict[str, Any] = {
        "kind": "episode",
        "tmdb_id": identifiers.get("tmdb_episode"),
        "imdb_id": identifiers.get("imdb"),
    }
    for key in _EPISODE_FIELDS:
        if len(root.findall(key)) > 1:
            return False
        identity[key] = root.findtext(key)
    for key in ("tmdb_id", "tmdb_series_id", "season", "episode"):
        if identity[key] is not None:
            try:
                identity[key] = int(identity[key])
            except (TypeError, ValueError):
                return False
    tmdb, imdb = identity["tmdb_id"], identity["imdb_id"]
    if not (tmdb or imdb):
        return False
    for number in (tmdb, identity["tmdb_series_id"]):
        if number is not None and (type(number) is not int or number <= 0):
            return False
    for value in (imdb, identity["imdb_series_id"]):
        if value is not None and (
            not isinstance(value, str) or not re.fullmatch(r"tt[0-9]+", value)
        ):
            return False
    season, episode = identity["season"], identity["episode"]
    if type(season) is not int or season < 0 or type(episode) is not int or episode < 1:
        return False
    if imdb and imdb == identity["imdb_series_id"]:
        return False
    if tmdb and not identity["tmdb_series_id"]:
        return False
    if not tmdb and not identity["imdb_series_id"]:
        return False
    return True


def classify_target(path: Path) -> tuple[str, str | None]:
    """Return ("valid"|"target"|"skip", reason) for one library member."""
    if not path.is_file():
        return "skip", "missing_file"
    nfo = path.with_suffix(".nfo")
    if not nfo.exists():
        return "target", None
    try:
        raw = nfo.read_bytes()
    except OSError:
        return "skip", "nfo_not_preservable"
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return "skip", "nfo_not_preservable"
    if valid_episode_identity(root):
        return "valid", None
    return "target", None


def _marker_pair(text: str, patterns: Sequence[object]) -> tuple[int | None, int | None]:
    season = season_number(text, patterns)
    if season is not None:
        episode = episode_in_season_number(text, patterns)
        return int(season), int(episode) if episode is not None else None
    for pattern in (_SXXEXX, _NXN, _STAFFEL):
        match = pattern.search(text)
        if match is not None:
            return int(match.group(1)), int(match.group(2))
    return None, None


def _merge_hints(pairs: Sequence[tuple[int, int | None]]) -> tuple[int | None, int | None]:
    items = [(season, episode) for season, episode in pairs if season is not None]
    if not items:
        return None, None
    seasons = {season for season, _ in items}
    if len(seasons) != 1:
        return None, None
    episodes = {episode for _, episode in items if episode is not None}
    if len(episodes) > 1:
        return None, None
    season = next(iter(seasons))
    episode = next(iter(episodes)) if episodes else None
    return season, episode


def _txt_marker(path: Path, patterns: Sequence[object]) -> tuple[int | None, int | None] | None:
    txt = sidecar_path(path, "txt")
    if txt is None or not txt.is_file():
        return None
    try:
        with txt.open("r", encoding="utf-8", errors="replace") as handle:
            lines = [handle.readline() for _ in range(200)]
    except OSError:
        return None
    pairs: list[tuple[int, int | None]] = []
    for raw in lines:
        key, separator, value = raw.rstrip("\r\n").partition("=")
        if not separator or key.strip().casefold() not in {"title", "info", "series", "episode"}:
            continue
        pair = _marker_pair(value, patterns)
        if pair[0] is not None:
            pairs.append(pair)
    return _merge_hints(pairs) if pairs else None


def _log_marker(path: Path, patterns: Sequence[object]) -> tuple[int | None, int | None] | None:
    log = sidecar_path(path, "log")
    if log is None or not log.is_file():
        return None
    try:
        with log.open("r", encoding="utf-8", errors="replace") as handle:
            lines = [handle.readline() for _ in range(120)]
    except OSError:
        return None
    pairs: list[tuple[int, int | None]] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        if _AIRTIME.search(line) or _TECHNICAL.match(line):
            break
        pair = _marker_pair(line, patterns)
        if pair[0] is not None:
            pairs.append(pair)
    return _merge_hints(pairs) if pairs else None


def _episode_number(path: Path) -> int | None:
    _title, _series, episode = sidecar_series_fields(path)
    if episode is None:
        return None
    value = episode.strip()
    return int(value) if value.isdigit() else None


def _episode_titles(record: Any, path: Path) -> list[str]:
    values: list[str] = []
    episode = getattr(record, "episode", None)
    if isinstance(episode, str) and episode.strip():
        values.append(episode.strip())
    title, _series, _episode = sidecar_series_fields(path)
    if title and title.strip():
        values.append(title.strip())
    txt = sidecar_path(path, "txt")
    if txt is not None and txt.is_file():
        try:
            with txt.open("r", encoding="utf-8", errors="replace") as handle:
                for raw in [handle.readline() for _ in range(200)]:
                    key, separator, value = raw.rstrip("\r\n").partition("=")
                    if separator and key.strip().casefold() == "info" and value.strip():
                        values.append(value.strip())
                        break
        except OSError:
            pass
    if path.stem.strip():
        values.append(path.stem.strip())
    unique: list[str] = []
    seen: set[str] = set()
    for value in values:
        folded = value.casefold()
        if folded not in seen:
            seen.add(folded)
            unique.append(value)
    return unique


def _guide_pair(guide: Any, title: str | None, number: int | None) -> tuple[int, int] | None:
    if guide is None:
        return None
    if not isinstance(guide, EpisodeGuide):
        lookup = getattr(guide, "lookup", None)
        if lookup is None:
            return None
        try:
            pair = lookup(title=title, number=number)
        except TypeError:
            return None
        if pair is None:
            return None
        try:
            return int(pair[0]), int(pair[1])
        except (TypeError, ValueError, IndexError):
            return None
    running_pair = guide.by_running.get(number) if number is not None else None
    if title:
        pairs: list[tuple[int, int]] = []
        for key in _title_lookup_keys(title):
            for pair in guide.by_title.get(key, ()):
                if pair not in pairs:
                    pairs.append(pair)
            if pairs:
                break
        if not pairs:
            for key in _title_lookup_keys(title):
                article_key = _without_article(key)
                if not article_key:
                    continue
                for entry in guide.entries:
                    raw_title = entry.get("title")
                    if not isinstance(raw_title, str):
                        continue
                    if _without_article(episode_title_key(raw_title)) != article_key:
                        continue
                    try:
                        pair = (int(entry["season"]), int(entry["episode"]))
                    except (KeyError, TypeError, ValueError):
                        continue
                    if pair not in pairs:
                        pairs.append(pair)
                if pairs:
                    break
        if pairs:
            if len(pairs) == 1:
                if running_pair is not None and running_pair != pairs[0]:
                    return None
                return pairs[0]
            if running_pair is not None and running_pair in pairs:
                return running_pair
            return None
        if running_pair is not None:
            return running_pair
        return None
    if running_pair is not None:
        return running_pair
    return None


def _hint_for_path(
    path: Path,
    record: Any,
    patterns: Sequence[object],
    guide: Any,
) -> tuple[int | None, int | None]:
    filename_pair = _marker_pair(path.stem, patterns)
    pairs: list[tuple[int, int | None]] = []
    if filename_pair[0] is not None:
        pairs.append(filename_pair)
    txt = sidecar_path(path, "txt")
    if txt is not None and txt.is_file():
        txt_pair = _txt_marker(path, patterns)
        if txt_pair is not None and txt_pair[0] is not None:
            pairs.append(txt_pair)
    else:
        log_pair = _log_marker(path, patterns)
        if log_pair is not None and log_pair[0] is not None:
            pairs.append(log_pair)
    if pairs:
        season, episode = _merge_hints(pairs)
        if season is None:
            return None, None
        if episode is None and guide is not None:
            number = _episode_number(path)
            for title in _episode_titles(record, path):
                pair = _guide_pair(guide, title, number)
                if pair is not None and pair[0] == season:
                    return season, pair[1]
        return season, episode
    if guide is None:
        return None, None
    number = _episode_number(path)
    for title in _episode_titles(record, path):
        pair = _guide_pair(guide, title, number)
        if pair is not None:
            return pair
    return None, None


def _guide_for(service, key: str) -> Any:
    catalog = getattr(service, "series_catalog", None)
    getter = getattr(catalog, "get", None)
    if getter is None:
        return None
    try:
        return getter(key)
    except Exception:  # noqa: BLE001 - a missing guide only means fewer hints
        return None


def build_plan(service, base, timeout_seconds: int, *, cancelled=None) -> list[dict[str, Any]]:
    def stop_requested() -> bool:
        return bool(cancelled()) if callable(cancelled) else False

    patterns = service.config.series.episode_patterns
    plans: list[dict[str, Any]] = []
    for key, name in episode_prefill_candidates(base):
        if stop_requested():
            return []
        records = sorted(
            list(getattr(base, "members", {}).get(key, ())),
            key=lambda record: str(getattr(record, "path", "")),
        )
        guide_loaded = False
        guide: Any = None
        all_paths: list[str] = []
        local_results: list[dict[str, Any]] = []
        dedup_paths: list[str] = []
        hints: dict[str, dict[str, int | None]] = {}
        for record in records:
            if stop_requested():
                return []
            path_value = str(getattr(record, "path", ""))
            if not path_value:
                continue
            path = Path(path_value)
            verdict, reason = classify_target(path)
            if verdict == "valid":
                continue
            all_paths.append(path_value)
            if verdict == "skip":
                local_results.append(
                    {
                        "path": path_value,
                        "status": "skipped",
                        "reason": reason,
                        "ok": False,
                        "afterworks": [],
                    }
                )
                continue
            if not guide_loaded:
                guide = _guide_for(service, key)
                guide_loaded = True
            season, episode_hint = _hint_for_path(path, record, patterns, guide)
            if season is None:
                local_results.append(
                    {
                        "path": path_value,
                        "status": "skipped",
                        "reason": "season_unknown",
                        "ok": False,
                        "afterworks": [],
                    }
                )
                continue
            dedup_paths.append(path_value)
            hints[path_value] = {
                "season": int(season),
                "episode": int(episode_hint) if episode_hint is not None else None,
            }
        if not all_paths:
            continue
        plans.append(
            {
                "key": key,
                "name": name,
                "client_job_id": str(uuid.uuid4()),
                "series_name": name,
                "timeout_seconds": int(timeout_seconds),
                "paths": dedup_paths,
                "hints": hints,
                "local_results": local_results,
                "state": "planned" if dedup_paths else "done",
                "post_attempted": False,
                "accepted": False,
                "cancel_sent": False,
                "dedup_results": [],
                "refreshed_paths": [],
                "error": None,
                "cancelled": False,
                "provider_notices": [],
            }
        )
    return plans


class EpisodePrefillRunner:
    """Owns the durable state, background worker and Dedup reconnect logic."""

    def __init__(self, service, refresh_metadata):
        self.service = service
        self.refresh_metadata = refresh_metadata
        self.state_path = Path(service.state_dir) / "episode-prefill.json"
        self._lock = threading.RLock()
        self._recovery_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._cancel_event = threading.Event()
        self._stop_event = threading.Event()
        self.state = self._load()

    # --- persistence and derived fields -----------------------------------

    def _load(self) -> dict[str, Any]:
        state = default_state()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return state
        if not isinstance(raw, dict):
            return state
        for key in state:
            if key in raw:
                state[key] = raw[key]
        if not isinstance(state.get("series_jobs"), list):
            state["series_jobs"] = []
        if not isinstance(state.get("pending_afterworks"), list):
            state["pending_afterworks"] = []
        if not isinstance(state.get("provider_notices"), list):
            state["provider_notices"] = []
        if not isinstance(state.get("results"), list):
            state["results"] = []
        self._recount_locked(state)
        return state

    def _save_locked(self) -> None:
        self._recount_locked(self.state)
        with _PERSIST_LOCK:
            try:
                _atomic_write_json(self.state_path, self.state)
            except OSError:
                logging.getLogger(__name__).exception("episode prefill state could not be saved")

    @staticmethod
    def _all_paths(job: Mapping[str, Any]) -> list[str]:
        saved = job.get("all_paths")
        if isinstance(saved, list) and saved:
            return [str(path) for path in saved]
        return [
            str(item.get("path"))
            for item in (job.get("local_results") or [])
            if item.get("path")
        ] + [str(path) for path in (job.get("paths") or [])]

    @staticmethod
    def _recount_locked(state: dict[str, Any]) -> None:
        results: list[dict[str, Any]] = []
        total = done = applied = skipped = failed = 0
        for job in state.get("series_jobs") or []:
            all_paths = EpisodePrefillRunner._all_paths(job)
            expected = set(all_paths)
            result_map: dict[str, dict[str, Any]] = {}
            for item in job.get("local_results") or []:
                if item.get("path") in expected:
                    result_map[item["path"]] = item
            for item in job.get("dedup_results") or []:
                if item.get("path") in expected:
                    result_map[item["path"]] = item
            total += len(all_paths)
            for path in all_paths:
                item = result_map.get(path)
                if item is None:
                    continue
                results.append(item)
                done += 1
                status = item.get("status")
                if status == "applied":
                    applied += 1
                elif status == "skipped":
                    skipped += 1
                elif status == "failed":
                    failed += 1
        state["total"] = total
        state["done"] = done
        state["applied"] = applied
        state["skipped"] = skipped
        state["failed"] = failed
        state["results"] = results

    def _record_log(self, level: str, message: str, *, key: str, detail: str | None = None) -> None:
        logger = getattr(self.service, "log", None)
        if logger is None:
            return
        try:
            logger.record(level, "episode-prefill", message, key=key, detail=detail)
        except Exception:  # noqa: BLE001 - a log failure must not stop the job
            logging.getLogger(__name__).exception("episode prefill log could not be written")

    def _log_episode_result(self, job: Mapping[str, Any], result: Mapping[str, Any]) -> None:
        path = str(result.get("path") or "")
        status = str(result.get("status") or "")
        reason = result.get("reason")
        label = {"applied": "ergänzt", "skipped": "übersprungen", "failed": "fehlgeschlagen"}.get(
            status, status or "Ergebnis"
        )
        if reason:
            label = f"{label} ({reason})"
        series = job.get("name") or job.get("series_name") or "Serie"
        job_id = job.get("client_job_id") or ""
        detail = f"Pfad: {path}" + (f" · Grund: {reason}" if reason else "")
        warnings = [str(item) for item in (result.get("warnings") or []) if str(item).strip()]
        if warnings:
            detail += " · Hinweise: " + "; ".join(warnings[:5])
        level = "warning" if status == "failed" else "info"
        self._record_log(
            level,
            f"NFO zu Episoden ergänzen: {series}: {Path(path).name}: {label}",
            key=f"{job_id}:{path}",
            detail=detail,
        )

    def _log_series_start(self, job: Mapping[str, Any]) -> None:
        series = job.get("name") or job.get("series_name") or "Serie"
        paths = self._all_paths(job)
        self._record_log(
            "info",
            f"NFO zu Episoden ergänzen: {series}: Start ({len(paths)} Folgen)",
            key=f"{job.get('client_job_id') or ''}:start",
        )

    def _job_counts(self, job: Mapping[str, Any]) -> dict[str, int]:
        counts = {"total": len(self._all_paths(job)), "applied": 0, "skipped": 0, "failed": 0}
        seen: set[str] = set()
        for item in [*(job.get("local_results") or []), *(job.get("dedup_results") or [])]:
            path = str(item.get("path") or "")
            if not path or path in seen:
                continue
            seen.add(path)
            status = item.get("status")
            if status in ("applied", "skipped", "failed"):
                counts[status] += 1
        return counts

    def _log_series_summary(self, job: Mapping[str, Any], outcome: str | None = None) -> None:
        series = job.get("name") or job.get("series_name") or "Serie"
        counts = self._job_counts(job)
        suffix = ""
        if outcome == "cancelled":
            suffix = " · abgebrochen"
        elif outcome == "error":
            suffix = " · Fehler"
        elif outcome == "stopped":
            suffix = " · angehalten"
        self._record_log(
            "warning" if counts["failed"] else "info",
            f"NFO zu Episoden ergänzen: {series}: fertig – {counts['applied']} ergänzt, "
            f"{counts['skipped']} übersprungen, {counts['failed']} fehlgeschlagen{suffix}",
            key=f"{job.get('client_job_id') or ''}:summary",
            detail=f"{counts['total']} Folgen gesamt",
        )

    def _public_pending_locked(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for entry in self.state.get("pending_afterworks") or []:
            result.append(
                {
                    "path": entry.get("path"),
                    "kind": entry.get("kind"),
                    "error": entry.get("error"),
                    "attempts": int(entry.get("attempts") or 0),
                }
            )
        return result

    def public_status(self) -> dict[str, Any]:
        with self._lock:
            self._recount_locked(self.state)
            # Keep the polling response small: the worker stores full plans and
            # per-episode results durably, but the status card only needs totals.
            return {
                "running": bool(self.state.get("running")),
                "phase": self.state.get("phase"),
                "total": int(self.state.get("total") or 0),
                "done": int(self.state.get("done") or 0),
                "applied": int(self.state.get("applied") or 0),
                "skipped": int(self.state.get("skipped") or 0),
                "failed": int(self.state.get("failed") or 0),
                "current_series": self.state.get("current_series"),
                "current_episode": self.state.get("current_episode"),
                "error": self.state.get("error"),
                "started_at": self.state.get("started_at"),
                "finished_at": self.state.get("finished_at"),
                "cancelled": bool(self.state.get("cancelled")),
                "pending_afterworks": self._public_pending_locked(),
                "provider_notices": list(self.state.get("provider_notices") or []),
                "client_job_id": self.state.get("client_job_id"),
            }

    # --- query helpers ----------------------------------------------------

    def worker_alive(self) -> bool:
        return self._worker is not None

    def _unresolved_locked(self) -> list[dict[str, Any]]:
        return [
            job
            for job in self.state.get("series_jobs") or []
            if job.get("state") in _UNRESOLVED_STATES
        ]

    def has_unresolved(self) -> bool:
        with self._lock:
            return bool(self._unresolved_locked())

    def has_blocking_work(self) -> bool:
        with self._lock:
            return bool(
                self.worker_alive()
                or self.state.get("running")
                or self._unresolved_locked()
                or self.state.get("pending_afterworks")
            )

    def blocks_scraper(self) -> bool:
        with self._lock:
            return bool(
                self.worker_alive()
                or self.state.get("running")
                or self._unresolved_locked()
            )

    def _cancel_requested(self) -> bool:
        with self._lock:
            return bool(self.state.get("cancel_requested") or self.state.get("cancelled"))

    # --- control ----------------------------------------------------------

    def start_new_run(self, base) -> dict[str, Any]:
        with self._lock:
            if (
                self.worker_alive()
                or self.state.get("running")
                or self._unresolved_locked()
                or self.state.get("pending_afterworks")
            ):
                return self.public_status()
            timeout = int(self.service.config.series.episode_prefill_timeout_seconds)
            self._cancel_event.clear()
            fresh = default_state()
            fresh.update(
                running=True,
                phase="planning",
                started_at=time.time(),
                timeout_seconds=timeout,
                slot_acquired=False,
                finished_at=None,
            )
            self.state.clear()
            self.state.update(fresh)
            self._save_locked()
            status = self.public_status()
            self._start_worker(recovery=False, base=base)
            return status

    def request_cancel(self) -> dict[str, Any]:
        need_recovery = False
        targets: list[dict[str, Any]] = []
        immediate_worker: threading.Thread | None = None
        with self._lock:
            blocker = bool(
                self.worker_alive()
                or self.state.get("running")
                or self._unresolved_locked()
            )
            if not blocker:
                return self.public_status()
            self.state["cancel_requested"] = True
            self.state["cancelled"] = True
            self._cancel_event.set()
            submitted = any(
                job.get("accepted") or job.get("post_attempted")
                for job in self.state.get("series_jobs") or []
            )
            if (
                not self.state.get("slot_acquired")
                and not submitted
                and not self._unresolved_locked()
            ):
                self._finish_cancelled_locked()
                immediate_worker = self._worker
            else:
                targets = [
                    job
                    for job in self.state.get("series_jobs") or []
                    if job.get("accepted")
                    and not job.get("cancel_sent")
                    and job.get("state") in _UNRESOLVED_STATES
                ]
                for job in targets:
                    job["cancel_sent"] = True
                self._save_locked()
                need_recovery = bool(self._unresolved_locked() and not self.worker_alive())
        if immediate_worker is not None:
            if immediate_worker is not threading.current_thread() and immediate_worker.is_alive():
                immediate_worker.join(timeout=0.5)
            return self.public_status()
        for job in targets:
            try:
                scrape_rescrape.cancel_episode_prefill(
                    self.service.environment, str(job.get("client_job_id"))
                )
            except scrape_rescrape.SelectionError as exc:
                if exc.status_code != 404:
                    with self._lock:
                        job["cancel_sent"] = False
                        self._save_locked()
        if need_recovery:
            self._start_worker(recovery=True)
        return self.public_status()

    def stop(self) -> None:
        self._stop_event.set()
        worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=0.3)

    def _finish_cancelled_locked(self) -> None:
        for job in self.state.get("series_jobs") or []:
            if job.get("state") in ("done", "cancelled", "not_started"):
                continue
            if not job.get("accepted") and not job.get("post_attempted"):
                job["state"] = "not_started"
                job["cancelled"] = True
        self._recount_locked(self.state)
        self.state.update(
            running=False,
            phase="cancelled",
            cancelled=True,
            cancel_requested=True,
            current_episode=None,
            finished_at=time.time(),
        )
        self._save_locked()

    def _finish_locked(self) -> None:
        self._recount_locked(self.state)
        self.state["running"] = False
        self.state["current_episode"] = None
        if not self.state.get("finished_at"):
            self.state["finished_at"] = time.time()
        if self.state.get("cancelled") or self.state.get("cancel_requested"):
            self.state["cancelled"] = True
            self.state["phase"] = "cancelled"
        elif self.state.get("error"):
            self.state["phase"] = "error"
        else:
            self.state["phase"] = "complete"
        self._save_locked()

    def _plan_cancelled(self) -> bool:
        with self._lock:
            return bool(
                self._stop_event.is_set()
                or self.state.get("cancel_requested")
                or self.state.get("cancelled")
            )

    def _start_worker(self, *, recovery: bool, base=None) -> None:
        with self._lock:
            if self.worker_alive():
                return
            worker = threading.Thread(
                target=self._run_worker,
                args=(recovery, base),
                daemon=True,
                name="episode-prefill",
            )
            self._worker = worker
            worker.start()

    def _scraper_busy(self) -> bool:
        for name in ("scrape_rescrape_job", "scrape_add_rating_job"):
            state = getattr(self.service, name, None)
            if isinstance(state, Mapping) and state.get("running"):
                return True
        return False

    # --- worker -----------------------------------------------------------

    def _run_worker(self, recovery: bool, base=None) -> None:
        current = threading.current_thread()
        try:
            if not recovery and base is not None:
                with self._lock:
                    timeout = int(self.state.get("timeout_seconds") or 60)
                plans = build_plan(self.service, base, timeout, cancelled=self._plan_cancelled)
                with self._lock:
                    if self._stop_event.is_set():
                        return
                    if self.state.get("cancel_requested") or self.state.get("cancelled"):
                        return
                    active = any(
                        job.get("state") == "planned" and job.get("paths") for job in plans
                    )
                    self.state.update(
                        series_jobs=plans,
                        running=active,
                        phase="waiting" if active else "complete",
                        client_job_id=plans[0]["client_job_id"] if plans else None,
                        slot_acquired=not active,
                        finished_at=None if active else time.time(),
                    )
                    self._recount_locked(self.state)
                    self._save_locked()
                for job in plans:
                    self._log_series_start(job)
                    for item in job.get("local_results") or []:
                        self._log_episode_result(job, item)
                    if not job.get("paths"):
                        self._log_series_summary(job)
                if not active:
                    return
            if not recovery:
                while True:
                    if self._stop_event.is_set():
                        return
                    with self._lock:
                        if self.state.get("cancel_requested") or self.state.get("cancelled"):
                            self._finish_cancelled_locked()
                            return
                    if not self._scraper_busy():
                        break
                    if self._stop_event.wait(0.05):
                        return
                with self._lock:
                    if self._stop_event.is_set():
                        return
                    if self.state.get("cancel_requested") or self.state.get("cancelled"):
                        self._finish_cancelled_locked()
                        return
                    self.state["slot_acquired"] = True
                    self.state["phase"] = "running"
                    self._save_locked()
            else:
                with self._lock:
                    self.state["slot_acquired"] = True
                    if self.state.get("running"):
                        self.state["phase"] = "running"
                        self._save_locked()
            with self._lock:
                jobs = list(self.state.get("series_jobs") or [])
            for job in jobs:
                if self._stop_event.is_set():
                    return
                with self._lock:
                    state = job.get("state")
                    if state in ("done", "cancelled", "not_started"):
                        continue
                    if recovery and state == "planned":
                        job["state"] = "not_started"
                        self._save_locked()
                        continue
                    self.state["current_series"] = job.get("name")
                    self.state["current_episode"] = None
                    self.state["client_job_id"] = job.get("client_job_id")
                    self._save_locked()
                outcome = self._process_series_job(job)
                self._log_series_summary(job, outcome)
                if outcome == "stopped":
                    return
                if outcome in ("cancelled", "error"):
                    break
            with self._lock:
                if self._stop_event.is_set():
                    return
                self._finish_locked()
        except Exception:  # noqa: BLE001 - never leak provider details to clients
            logging.getLogger(__name__).exception("episode prefill worker failed")
            with self._lock:
                self.state["error"] = "Episoden-Vorbefüllung fehlgeschlagen."
                self._finish_locked()
        finally:
            with self._lock:
                if self._worker is current:
                    self._worker = None

    def _payload(self, job: dict[str, Any]) -> dict[str, Any]:
        hints = {
            str(path): {
                "season": int(value["season"]),
                "episode": int(value["episode"]) if value.get("episode") is not None else None,
            }
            for path, value in (job.get("hints") or {}).items()
        }
        return {
            "client_job_id": job["client_job_id"],
            "series_name": job["series_name"],
            "timeout_seconds": int(job["timeout_seconds"]),
            "paths": list(job["paths"]),
            "hints": hints,
        }

    def _mark_unknown(self, job: dict[str, Any], exc: Exception) -> None:
        message = _safe_message(self.service, str(exc) or "Ausgang unbekannt.")
        with self._lock:
            job["state"] = "unknown"
            job["error"] = message
            self.state["error"] = message
            self.state["running"] = False
            self.state["phase"] = "error"
            self.state["finished_at"] = time.time()
            self.state["current_episode"] = None
            self._save_locked()

    def _process_series_job(self, job: dict[str, Any]) -> str:
        env = self.service.environment
        paths = list(job["paths"])
        job_id = job["client_job_id"]
        if not paths:
            with self._lock:
                job["state"] = "done"
                self._save_locked()
            return "done"
        payload = self._payload(job)
        confirmed_missing = False
        while True:
            if self._stop_event.is_set():
                return "stopped"
            with self._lock:
                accepted = bool(job.get("accepted"))
                post_attempted = bool(job.get("post_attempted"))
            if accepted:
                try:
                    status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
                except scrape_rescrape.SelectionError as exc:
                    if exc.status_code == 404:
                        if self._cancel_requested():
                            with self._lock:
                                job["state"] = "done"
                                job["cancelled"] = True
                                self._save_locked()
                            return "cancelled"
                        with self._lock:
                            job["accepted"] = False
                            job["state"] = "submitting"
                            self._save_locked()
                        confirmed_missing = True
                        continue
                    if self._cancel_requested():
                        with self._lock:
                            job["state"] = "done"
                            job["cancelled"] = True
                            self._save_locked()
                        return "cancelled"
                    self._mark_unknown(job, exc)
                    return "error"
                outcome = self._consume_and_poll(job, status)
                if outcome == "reconnect":
                    confirmed_missing = True
                    continue
                return outcome
            if post_attempted and not confirmed_missing:
                try:
                    status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
                except scrape_rescrape.SelectionError as exc:
                    if exc.status_code == 404:
                        if self._cancel_requested():
                            with self._lock:
                                job["state"] = "cancelled"
                                self._save_locked()
                            return "cancelled"
                        # Confirmed missing: the same id and payload may be submitted again.
                    else:
                        if self._cancel_requested():
                            with self._lock:
                                job["state"] = "cancelled"
                                self._save_locked()
                            return "cancelled"
                        self._mark_unknown(job, exc)
                        return "error"
                else:
                    with self._lock:
                        job["accepted"] = True
                        job["state"] = "accepted"
                        self._save_locked()
                    outcome = self._consume_and_poll(job, status)
                    if outcome == "reconnect":
                        confirmed_missing = True
                        continue
                    return outcome
            confirmed_missing = False
            if self._cancel_requested():
                with self._lock:
                    job["state"] = "not_started" if not post_attempted else "cancelled"
                    self._save_locked()
                return "cancelled"
            with self._lock:
                changed = (
                    not job.get("post_attempted")
                    or job.get("state") != "submitting"
                    or self.state.get("client_job_id") != job_id
                )
                job["post_attempted"] = True
                job["state"] = "submitting"
                self.state["client_job_id"] = job_id
                if changed:
                    self._save_locked()
            try:
                scrape_rescrape.submit_episode_prefill(env, payload)
            except scrape_rescrape.SelectionError as exc:
                if exc.status_code == 409:
                    if self._cancel_requested():
                        with self._lock:
                            job["state"] = "cancelled"
                            self._save_locked()
                        return "cancelled"
                    confirmed_missing = True
                    if self._stop_event.wait(0.1):
                        return "stopped"
                    continue
                if exc.status_code == 502:
                    try:
                        status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
                    except scrape_rescrape.SelectionError as second:
                        if second.status_code == 404:
                            if self._cancel_requested():
                                with self._lock:
                                    job["state"] = "cancelled"
                                    self._save_locked()
                                return "cancelled"
                            confirmed_missing = True
                            if self._stop_event.wait(0.1):
                                return "stopped"
                            continue
                        self._mark_unknown(job, second)
                        return "error"
                    with self._lock:
                        job["accepted"] = True
                        job["state"] = "polling"
                        self._save_locked()
                    outcome = self._consume_and_poll(job, status)
                    if outcome == "reconnect":
                        confirmed_missing = True
                        continue
                    return outcome
                self._mark_unknown(job, exc)
                return "error"
            else:
                with self._lock:
                    job["accepted"] = True
                    job["state"] = "accepted"
                    self._save_locked()
                # Continue at the top: fetch the initial status.

    # --- status adoption --------------------------------------------------

    def _mark_refreshed(self, job: dict[str, Any], path: str) -> None:
        error: str | None = None
        try:
            self.refresh_metadata([path])
        except Exception as exc:  # noqa: BLE001 - recorded as durable afterwork
            error = _safe_message(
                self.service, str(exc) or "Metadaten konnten nicht aktualisiert werden."
            )
        with self._lock:
            refreshed = job.setdefault("refreshed_paths", [])
            if path not in refreshed:
                refreshed.append(path)
            if error is None:
                self._remove_pending_locked("metadata", path, "")
            else:
                self._upsert_pending_locked(
                    {
                        "path": path,
                        "kind": "metadata",
                        "error": error,
                        "attempts": 1,
                        "_client_job_id": job.get("client_job_id"),
                        "_result_path": path,
                        "_work_path": "",
                    }
                )
            self._save_locked()

    def _pending_key(self, entry: Mapping[str, Any]) -> tuple[str, str, str]:
        return (
            str(entry.get("kind") or ""),
            str(entry.get("_result_path") or entry.get("path") or ""),
            str(entry.get("_work_path") or ""),
        )

    def _remove_pending_locked(self, kind: str, result_path: str, work_path: str) -> None:
        target = (kind, result_path, work_path)
        self.state["pending_afterworks"] = [
            entry
            for entry in self.state.get("pending_afterworks") or []
            if self._pending_key(entry) != target
        ]

    def _upsert_pending_locked(self, entry: dict[str, Any], *, increment: bool = False) -> None:
        key = self._pending_key(entry)
        entries = self.state.setdefault("pending_afterworks", [])
        for existing in entries:
            if self._pending_key(existing) != key:
                continue
            same_state = (
                existing.get("error") == entry.get("error")
                and existing.get("_work_status") == entry.get("_work_status")
            )
            entry["attempts"] = int(existing.get("attempts") or 0) + (
                1 if increment and not same_state else 0
            )
            entries[entries.index(existing)] = entry
            return
        entry["attempts"] = max(1, int(entry.get("attempts") or 0))
        entries.append(entry)

    def _update_pending_error_locked(self, entry: Mapping[str, Any], error: str) -> None:
        key = self._pending_key(entry)
        for existing in self.state.get("pending_afterworks") or []:
            if self._pending_key(existing) != key:
                continue
            existing["error"] = error
            existing["attempts"] = int(existing.get("attempts") or 0) + 1
            return

    def _sync_dedup_afterworks_locked(
        self, job: dict[str, Any], status: Mapping[str, Any]
    ) -> None:
        for result in status.get("results") or []:
            result_path = str(result.get("path") or "")
            if not result_path:
                continue
            for work in result.get("afterworks") or []:
                kind = str(work.get("kind") or "marker")
                work_path = str(work.get("path") or "")
                state = work.get("status")
                if state == "done":
                    self._remove_pending_locked(kind, result_path, work_path)
                    continue
                if state not in ("pending", "conflict"):
                    continue
                raw_error = work.get("error")
                if raw_error:
                    error = _safe_message(self.service, str(raw_error))
                elif state == "conflict":
                    error = "Konflikt: Markierung wurde zwischenzeitlich verändert."
                else:
                    error = "Nacharbeit ausstehend."
                self._upsert_pending_locked(
                    {
                        "path": result_path,
                        "kind": kind,
                        "error": error,
                        "attempts": 0,
                        "_client_job_id": job.get("client_job_id"),
                        "_result_path": result_path,
                        "_work_path": work_path,
                        "_work_status": state,
                    },
                    increment=True,
                )

    def _adopt_status(self, job: dict[str, Any], status: dict[str, Any]) -> bool:
        new_results = [dict(result) for result in status.get("results") or []]
        changed = False
        with self._lock:
            previous_results = list(job.get("dedup_results") or [])
            if previous_results != new_results:
                job["dedup_results"] = new_results
                changed = True
                previous_paths = {str(item.get("path")) for item in previous_results}
                new_log_results = [
                    item for item in new_results
                    if str(item.get("path")) not in previous_paths
                ]
            else:
                new_log_results = []
            notices = list(job.get("provider_notices") or [])
            state_notices = self.state.setdefault("provider_notices", [])
            for notice in status.get("provider_notices") or []:
                if notice not in notices:
                    notices.append(notice)
                    changed = True
                if notice not in state_notices:
                    state_notices.append(notice)
                    changed = True
            job["provider_notices"] = notices
            current = status.get("current")
            if current and self.state.get("current_episode") != current:
                self.state["current_episode"] = current
                changed = True
            if status.get("error") and job.get("error") != status["error"]:
                job["error"] = status["error"]
                changed = True
            if status.get("cancelled"):
                if not job.get("cancelled"):
                    job["cancelled"] = True
                    changed = True
                if not self.state.get("cancelled"):
                    self.state["cancelled"] = True
                    changed = True
            refreshed = set(job.get("refreshed_paths") or [])
            new_applied = [
                str(result.get("path"))
                for result in status.get("results") or []
                if result.get("status") == "applied"
                and result.get("path")
                and str(result.get("path")) not in refreshed
            ]
            if changed:
                self._recount_locked(self.state)
                self._save_locked()
        for result in new_log_results:
            self._log_episode_result(job, result)
        for path in new_applied:
            self._mark_refreshed(job, path)
        with self._lock:
            pending_before = copy.deepcopy(self.state.get("pending_afterworks") or [])
            self._sync_dedup_afterworks_locked(job, status)
            if self.state.get("pending_afterworks") != pending_before:
                self._recount_locked(self.state)
                self._save_locked()
            return bool(status.get("running"))

    def _consume_and_poll(self, job: dict[str, Any], status: dict[str, Any]) -> str:
        env = self.service.environment
        paths = list(job["paths"])
        job_id = job["client_job_id"]
        while True:
            running = self._adopt_status(job, status)
            if not running:
                if status.get("error"):
                    message = _safe_message(self.service, str(status["error"]))
                    with self._lock:
                        job["error"] = message
                        job["state"] = "unknown"
                        self.state["error"] = message
                        self.state["running"] = False
                        self.state["phase"] = "error"
                        self.state["finished_at"] = time.time()
                        self.state["current_episode"] = None
                        self._save_locked()
                    return "error"
                with self._lock:
                    job["state"] = "done"
                    if status.get("cancelled") or self._cancel_requested():
                        job["cancelled"] = True
                    self._save_locked()
                if status.get("cancelled") or self._cancel_requested():
                    return "cancelled"
                return "done"
            with self._lock:
                changed = (
                    job.get("state") != "polling"
                    or not self.state.get("running")
                    or self.state.get("phase") != "running"
                    or self.state.get("current_series") != job.get("name")
                    or self.state.get("current_episode") != status.get("current")
                )
                job["state"] = "polling"
                self.state["running"] = True
                self.state["phase"] = "running"
                self.state["current_series"] = job.get("name")
                self.state["current_episode"] = status.get("current")
                if changed:
                    self._save_locked()
            if self._cancel_requested() and not job.get("cancel_sent"):
                try:
                    scrape_rescrape.cancel_episode_prefill(env, job_id)
                except scrape_rescrape.SelectionError as exc:
                    if exc.status_code == 404:
                        with self._lock:
                            job["cancel_sent"] = True
                            self._save_locked()
                else:
                    with self._lock:
                        job["cancel_sent"] = True
                        self._save_locked()
            if self._stop_event.wait(0.1):
                return "stopped"
            try:
                status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
            except scrape_rescrape.SelectionError as exc:
                if self._stop_event.is_set():
                    return "stopped"
                if exc.status_code == 404:
                    if self._cancel_requested():
                        with self._lock:
                            job["state"] = "done"
                            job["cancelled"] = True
                            self._save_locked()
                        return "cancelled"
                    with self._lock:
                        job["accepted"] = False
                        job["state"] = "submitting"
                        self._save_locked()
                    return "reconnect"
                self._mark_unknown(job, exc)
                return "error"

    # --- afterworks and restart recovery ---------------------------------

    def _retry_afterworks_once(self) -> None:
        with self._lock:
            pending = copy.deepcopy(self.state.get("pending_afterworks") or [])
        if not pending:
            return
        for entry in pending:
            if entry.get("kind") != "metadata":
                continue
            path = str(entry.get("_result_path") or entry.get("path") or "")
            if not path:
                continue
            error: str | None = None
            try:
                self.refresh_metadata([path])
            except Exception as exc:  # noqa: BLE001 - keep the durable afterwork
                error = _safe_message(
                    self.service, str(exc) or "Metadaten konnten nicht aktualisiert werden."
                )
            with self._lock:
                if error is None:
                    self._remove_pending_locked("metadata", path, "")
                else:
                    self._update_pending_error_locked(entry, error)
                self._save_locked()
        with self._lock:
            markers = [
                entry
                for entry in self.state.get("pending_afterworks") or []
                if entry.get("kind") != "metadata"
            ]
        jobs: dict[str, list[dict[str, Any]]] = {}
        for entry in markers:
            client_job_id = str(entry.get("_client_job_id") or "")
            if client_job_id:
                jobs.setdefault(client_job_id, []).append(entry)
        for client_job_id, entries in jobs.items():
            with self._lock:
                job = next(
                    (
                        item
                        for item in self.state.get("series_jobs") or []
                        if item.get("client_job_id") == client_job_id
                    ),
                    None,
                )
            if job is None:
                continue
            try:
                status = scrape_rescrape.episode_prefill_status(
                    self.service.environment,
                    client_job_id,
                    list(job.get("paths") or []),
                )
            except scrape_rescrape.SelectionError as exc:
                message = _safe_message(self.service, str(exc) or "Nacharbeit nicht bestätigt.")
                with self._lock:
                    for entry in entries:
                        self._update_pending_error_locked(entry, message)
                    self._save_locked()
                continue
            with self._lock:
                results = status.get("results") or []
                if results:
                    job["dedup_results"] = [dict(result) for result in results]
                self._sync_dedup_afterworks_locked(job, status)
                result_map = {
                    str(result.get("path") or ""): result for result in results
                }
                for entry in entries:
                    key = self._pending_key(entry)
                    if key not in {
                        self._pending_key(item)
                        for item in self.state.get("pending_afterworks") or []
                    }:
                        continue
                    result = result_map.get(str(entry.get("_result_path") or ""))
                    if result is None:
                        continue
                    works = result.get("afterworks") or []
                    matching = [
                        work
                        for work in works
                        if str(work.get("kind") or "marker") == entry.get("kind")
                        and str(work.get("path") or "") == str(entry.get("_work_path") or "")
                    ]
                    if not matching and result.get("status") == "applied":
                        self._remove_pending_locked(
                            str(entry.get("kind") or ""),
                            str(entry.get("_result_path") or ""),
                            str(entry.get("_work_path") or ""),
                        )
                self._recount_locked(self.state)
                self._save_locked()

    def _reconnect_series_once(self, job: dict[str, Any]) -> str:
        env = self.service.environment
        paths = list(job["paths"])
        job_id = job["client_job_id"]
        payload = self._payload(job)
        try:
            status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
        except scrape_rescrape.SelectionError as exc:
            if exc.status_code != 404:
                if self._cancel_requested():
                    with self._lock:
                        job["state"] = "done"
                        job["cancelled"] = True
                        self._save_locked()
                    return "done"
                self._mark_unknown(job, exc)
                return "error"
            # Confirmed 404: the same id/payload may be submitted again.
            if self._cancel_requested():
                with self._lock:
                    job["state"] = "done"
                    job["cancelled"] = True
                    self._save_locked()
                return "done"
            try:
                scrape_rescrape.submit_episode_prefill(env, payload)
            except scrape_rescrape.SelectionError as submit_error:
                if submit_error.status_code == 409:
                    with self._lock:
                        job["state"] = "submitting"
                        job["post_attempted"] = True
                        self.state["running"] = True
                        self.state["phase"] = "waiting"
                        self._save_locked()
                    return "poll"
                if submit_error.status_code == 502:
                    try:
                        status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
                    except scrape_rescrape.SelectionError as second:
                        self._mark_unknown(job, second)
                        return "error"
                else:
                    self._mark_unknown(job, submit_error)
                    return "error"
            else:
                try:
                    status = scrape_rescrape.episode_prefill_status(env, job_id, paths)
                except scrape_rescrape.SelectionError as second:
                    self._mark_unknown(job, second)
                    return "error"
        with self._lock:
            job["accepted"] = True
            self._save_locked()
        running = self._adopt_status(job, status)
        with self._lock:
            if running:
                job["state"] = "polling"
                self.state["running"] = True
                self.state["phase"] = "running"
                self.state["current_series"] = job.get("name")
                self.state["current_episode"] = status.get("current")
                self._save_locked()
                return "poll"
            if status.get("error"):
                message = _safe_message(self.service, str(status["error"]))
                job["error"] = message
                job["state"] = "unknown"
                self.state["error"] = message
                self.state["running"] = False
                self.state["phase"] = "error"
                self.state["finished_at"] = time.time()
                self._save_locked()
                return "error"
            job["state"] = "done"
            if status.get("cancelled"):
                job["cancelled"] = True
                self.state["cancelled"] = True
            self._save_locked()
            return "done"

    def recover_once(self) -> dict[str, Any]:
        if self.worker_alive():
            return self.public_status()
        if not self.has_blocking_work():
            return self.public_status()
        with self._recovery_lock:
            if self.worker_alive():
                return self.public_status()
            self._retry_afterworks_once()
            with self._lock:
                unresolved = self._unresolved_locked()
                if not unresolved:
                    if self.state.get("running"):
                        self._finish_locked()
                    self._save_locked()
            for job in unresolved:
                if self._stop_event.is_set():
                    return self.public_status()
                with self._lock:
                    self.state["running"] = True
                    self.state["phase"] = "running"
                    self.state["current_series"] = job.get("name")
                    self.state["client_job_id"] = job.get("client_job_id")
                    self._save_locked()
                outcome = self._reconnect_series_once(job)
                if outcome == "poll":
                    self._start_worker(recovery=True)
                    return self.public_status()
                if outcome == "error":
                    return self.public_status()
            with self._lock:
                if self._unresolved_locked():
                    self._save_locked()
                else:
                    self._finish_locked()
            return self.public_status()
