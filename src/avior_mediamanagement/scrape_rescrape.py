"""Rescrape one library recording with the avior-dedup scraper and add_rating.

The scraper creates the missing `.nfo` from the recording's `.txt/.log` and
TMDb/OMDb; `add_rating` then runs only for that generated `.nfo`. Both use the
shared plot-comparison option. The target `.scrapefail` marker is cleared
first, matching the scraper's `--delete-scrapefail-marker` option.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from avior_dedup.add_rating.processing import addrating2xmlfile
from avior_dedup.scraper import FileStatus, create_missing_nfo_from_mkv
from avior_dedup.scraper.filters import load_movie_genres
from avior_dedup.scraper.markers import clear_marker
from movie_metadata import llm
from movie_metadata.config import RunConfig
from movie_metadata.nfo_xml import set_tag_text, update_nfo_updated_date, write_xml_tree


def _decision_preflight() -> None:
    """Restrict the shared plot runtime to the configured Decision chain."""
    primary = llm.CLIENTS[llm.PREFERRED].get("endpoint")
    if primary is None:
        raise RuntimeError("Für den Plotvergleich ist LLM_DECISION_MODEL nicht konfiguriert.")
    # Both Avior tools use this process-wide registry, including on request
    # failure after preflight. Legacy OLLAMA_* hosts are not Decision hosts.
    for key in (llm.LOCAL_PREFERRED, llm.LOCAL_FALLBACK):
        if key in llm.CLIENTS:
            llm.CLIENTS[key]["disabled"] = True
    llm.ensure_llm_preflight(primary.model, timeout=primary.timeout)


def _nfo_number(root: ET.Element, tag: str) -> float | None:
    text = (root.findtext(tag) or "").strip()
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _nfo_int(root: ET.Element, tag: str) -> int | None:
    value = _nfo_number(root, tag)
    return int(value) if value is not None else None


def _snapshot_nfo(root: ET.Element) -> dict[str, Any]:
    """The comparable fields of one NFO before/after a manual rescrape."""
    tmdb_id = next(
        (
            (uid.text or "").strip()
            for uid in root.findall("uniqueid")
            if (uid.get("type") or "").lower() == "tmdb"
        ),
        None,
    )
    return {
        "tmdb_id": tmdb_id or None,
        "title": (root.findtext("title") or "").strip() or None,
        "year": (root.findtext("year") or "").strip() or None,
        "runtime": _nfo_int(root, "runtime"),
        "nfo_score": _nfo_number(root, "nfo_score"),
        "plot_sim_score": _nfo_number(root, "plot_sim_score"),
        "year_diff": _nfo_int(root, "year_diff"),
        "nfo_score_type": (root.findtext("nfo_score_type") or "").strip() or None,
        "nfo_status": (
            root.findtext("nfostatus")
            or root.findtext("NFO_status")
            or root.findtext("nfo_status")
            or ""
        ).strip()
        or None,
    }


def _int_tmdb_id(snapshot: dict[str, Any]) -> int | None:
    try:
        value = str(snapshot.get("tmdb_id") or "").strip()
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def _restore_nfo(nfo_path: Path, old_bytes: bytes) -> None:
    try:
        nfo_path.write_bytes(old_bytes)
    except OSError:
        pass


def _error(path: Path, before: dict[str, Any] | None, message: str) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": False, "path": str(path), "error": message}
    if before is not None:
        result["before"] = before
    return result


def rescrape_recording(
    recording: Path,
    cfg: RunConfig | None = None,
    *,
    low_score_threshold: float | None = None,
) -> dict[str, Any]:
    """Delete the old `.nfo`, scrape it again, then run add_rating for it.

    A preflight failure leaves the old NFO untouched. Once the old NFO has been
    removed, any scraper or add_rating failure restores its original bytes.
    """
    nfo_path = recording.with_suffix(".nfo")
    if not nfo_path.exists():
        return _error(recording, None, "no .nfo beside the recording")
    try:
        old_root = ET.parse(nfo_path).getroot()
        old_bytes = nfo_path.read_bytes()
    except (OSError, ET.ParseError) as exc:
        return _error(recording, None, f"cannot read .nfo: {exc}")
    before = _snapshot_nfo(old_root)

    run_cfg = cfg or RunConfig(
        use_plot_similarity=True,
        write_plot_comparison_data=True,
        print_score=False,
    )
    if low_score_threshold is not None:
        run_cfg.low_score_threshold = float(low_score_threshold)
    run_cfg.use_plot_similarity = True
    run_cfg.delete_scrapefail_marker = True
    run_cfg.write_plot_comparison_data = True
    run_cfg.print_score = False

    # Otherwise add_rating skips the very "Check nfo file" rows selected here.
    run_cfg.nfostatus_reset = True
    try:
        _decision_preflight()
    except Exception as exc:  # noqa: BLE001 - leave the NFO untouched on preflight failure
        return _error(recording, before, str(exc))

    base_path = str(recording.with_suffix(""))
    movie_genres = load_movie_genres(str(recording.parent))
    out = io.StringIO()
    log = io.StringIO()
    clear_marker(base_path)
    try:
        nfo_path.unlink()
    except OSError as exc:
        return _error(recording, before, f"cannot remove old .nfo: {exc}")
    try:
        status = create_missing_nfo_from_mkv(
            str(recording),
            out,
            log,
            run_cfg,
            movie_genres=movie_genres,
        )
        if status != FileStatus.CREATED or not nfo_path.exists():
            _restore_nfo(nfo_path, old_bytes)
            return _error(recording, before, f"scraping failed: {status.value}")
        addrating2xmlfile(str(nfo_path), out, log, run_cfg)
        new_root = ET.parse(nfo_path).getroot()
        after = _snapshot_nfo(new_root)
    except Exception as exc:  # noqa: BLE001 - restore the old NFO on any failure
        _restore_nfo(nfo_path, old_bytes)
        return _error(recording, before, str(exc))

    return {
        "ok": True,
        "path": str(recording),
        "tmdb_id": _int_tmdb_id(after),
        "title": after.get("title"),
        "year": after.get("year"),
        "changed": before != after,
        "before": before,
        "after": after,
    }


def add_rating_recording(
    recording: Path,
    cfg: RunConfig | None = None,
    *,
    low_score_threshold: float | None = None,
) -> dict[str, Any]:
    """Run avior-dedup add_rating for one existing `.nfo` without scraping.

    The original NFO bytes are restored if add_rating or parsing its result
    fails. The low-score threshold is passed to the add_rating configuration.
    """
    nfo_path = recording.with_suffix(".nfo")
    if not nfo_path.exists():
        return _error(recording, None, "no .nfo beside the recording")
    try:
        old_bytes = nfo_path.read_bytes()
        old_root = ET.fromstring(old_bytes)
    except (OSError, ET.ParseError) as exc:
        return _error(recording, None, f"cannot read .nfo: {exc}")
    before = _snapshot_nfo(old_root)

    run_cfg = cfg or RunConfig(
        use_plot_similarity=True,
        write_plot_comparison_data=True,
        print_score=False,
    )
    if low_score_threshold is not None:
        run_cfg.low_score_threshold = float(low_score_threshold)
    run_cfg.use_plot_similarity = True
    run_cfg.write_plot_comparison_data = True
    run_cfg.print_score = False

    # Otherwise add_rating skips the very "Check nfo file" rows selected here.
    run_cfg.nfostatus_reset = True
    try:
        _decision_preflight()
    except Exception as exc:  # noqa: BLE001 - leave the NFO untouched on preflight failure
        return _error(recording, before, str(exc))

    out = io.StringIO()
    log = io.StringIO()
    try:
        addrating2xmlfile(str(nfo_path), out, log, run_cfg)
        new_root = ET.parse(nfo_path).getroot()
        after = _snapshot_nfo(new_root)
    except Exception as exc:  # noqa: BLE001 - restore the old NFO on any failure
        _restore_nfo(nfo_path, old_bytes)
        return _error(recording, before, str(exc))

    return {
        "ok": True,
        "path": str(recording),
        "tmdb_id": _int_tmdb_id(after),
        "title": after.get("title"),
        "year": after.get("year"),
        "changed": before != after,
        "before": before,
        "after": after,
    }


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
