"""Rescrape one library recording's .nfo from its sidecars and TMDB.

The heavy lifting (sidecar extraction, candidate search, plot comparison,
TMDB/OMDb access and NFO persistence) stays in the shared ``movie_nfo_lib``.
This module only wires the existing helpers together for the Maintenance tab.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

from movie_metadata.apis import fetch_omdb_imdb_data_with_fallback, fetch_tmdb_movie_bundle
from movie_metadata.candidates import find_matching_candidate_single_query
from movie_metadata.config import RunConfig
from movie_metadata.metadata import extract_txt_metadata
from movie_metadata.nfo_xml import (
    find_insert_index_by_template,
    insert_ratings_after_originaltitle,
    load_and_populate_nfo_from_template,
    persist_nfo_and_refresh,
    set_default_to_highest_votes,
    set_tag_text,
    update_nfo_updated_date,
    upsert_rating,
    write_xml_tree,
)
from movie_metadata.text_utils import add_title_candidate_variants, strip_quality_tags


def _replace_uniqueids(root: ET.Element, tmdb_id: int, imdb_id: str | None) -> bool:
    existing = list(root.findall("uniqueid"))
    old_id = root.find("id")
    old = [
        ((uid.get("type") or "").lower(), (uid.text or "").strip())
        for uid in existing
    ]
    desired = [("tmdb", str(tmdb_id))]
    if imdb_id:
        desired.append(("imdb", str(imdb_id)))
    if old == desired and old_id is None:
        return False
    if existing:
        index = list(root).index(existing[0])
        for elem in existing:
            root.remove(elem)
    elif old_id is not None:
        index = list(root).index(old_id)
    else:
        index = find_insert_index_by_template(root, "uniqueid")
        if index is None:
            index = len(list(root))
    if old_id is not None:
        root.remove(old_id)
    for offset, (kind, value) in enumerate(desired):
        attrib = {"type": kind}
        if kind == "tmdb":
            attrib["default"] = "true"
        uid = ET.Element("uniqueid", attrib)
        uid.text = value
        root.insert(index + offset, uid)
    return True


def _replace_ratings(
    root: ET.Element,
    *,
    tmdb_rating: float | None,
    tmdb_votes: int | None,
    imdb_rating: float | None,
    imdb_votes: int | None,
) -> bool:
    ratings_node = root.find("ratings")
    old = ET.tostring(ratings_node, encoding="unicode") if ratings_node is not None else ""
    if ratings_node is None:
        ratings_node = insert_ratings_after_originaltitle(root)
    for child in list(ratings_node):
        ratings_node.remove(child)
    if tmdb_rating and tmdb_votes:
        upsert_rating(
            ratings_node,
            name="themoviedb",
            max_value=10,
            value=float(tmdb_rating),
            votes=int(tmdb_votes),
            is_default=False,
        )
    if imdb_rating and imdb_votes:
        upsert_rating(
            ratings_node,
            name="imdb",
            max_value=10,
            value=float(imdb_rating),
            votes=int(imdb_votes),
            is_default=True,
        )
    return ET.tostring(ratings_node, encoding="unicode") != old


def _title_candidates(recording: Path, txt_meta: dict[str, Any]) -> list[str]:
    titles: list[str] = []
    filename = strip_quality_tags(recording.stem)
    for value in (
        filename,
        re.sub(r"\s*\(\d+[_-]\d+\)", "", filename).strip(),
        txt_meta.get("title"),
    ):
        add_title_candidate_variants(titles, value)
    info_line = str(txt_meta.get("info_line") or "")
    match = re.search(r"\(([^)]*)\)", info_line)
    if match:
        add_title_candidate_variants(titles, match.group(1))
    return titles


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


def _write_fresh_nfo(
    base_path: str,
    nfo_path: Path,
    detail: dict[str, Any],
    *,
    tmdb_id: int,
    imdb_id: str | None,
    tmdb_rating: float | None,
    tmdb_votes: int | None,
    imdb_rating: float | None,
    imdb_votes: int | None,
    old_tmdb: str | None,
    outfile: io.StringIO,
    log_file: io.StringIO,
    cfg: RunConfig,
) -> ET.Element | None:
    """Build a new NFO from the shared template, independent of the old file."""
    root = load_and_populate_nfo_from_template(detail, imdb_id=imdb_id)
    if root is None:
        return None
    _replace_uniqueids(root, tmdb_id, imdb_id)
    _replace_ratings(
        root,
        tmdb_rating=tmdb_rating,
        tmdb_votes=tmdb_votes,
        imdb_rating=imdb_rating,
        imdb_votes=imdb_votes,
    )
    ratings = root.find("ratings")
    if ratings is not None:
        set_default_to_highest_votes(ratings)
    set_tag_text(root, "nfostatus", "created", prefer_at_end=True)
    set_tag_text(
        root,
        "rescrape_status",
        f"rescrape success[manual] (old_tmdb={old_tmdb or '-'}, new_tmdb={tmdb_id})",
        prefer_at_end=True,
    )
    set_tag_text(root, "rescrape_date", datetime.now().strftime("%Y-%m-%d"), prefer_at_end=True)
    update_nfo_updated_date(root)
    tree = ET.ElementTree(root)
    if not persist_nfo_and_refresh(tree, str(nfo_path), base_path, root, outfile, log_file, cfg):
        return None
    return root


def rescrape_recording(recording: Path, cfg: RunConfig | None = None) -> dict[str, Any]:
    """Replace one recording's `.nfo` with a freshly built shared-library NFO.

    The old NFO is read only for the before/after comparison; the new file is
    generated from the recording's `.txt/.log` and TMDb/OMDb, not by mutating
    the old XML.
    """
    nfo_path = recording.with_suffix(".nfo")
    if not nfo_path.exists():
        return {"ok": False, "path": str(recording), "error": "no .nfo beside the recording"}
    base_path = str(recording.with_suffix(""))
    txt_meta = extract_txt_metadata(base_path)
    if txt_meta is None:
        return {"ok": False, "path": str(recording), "error": "no .txt/.log metadata"}
    try:
        old_tree = ET.parse(nfo_path)
    except (OSError, ET.ParseError) as exc:
        return {"ok": False, "path": str(recording), "error": f"cannot read .nfo: {exc}"}
    old_root = old_tree.getroot()
    before = _snapshot_nfo(old_root)
    old_tmdb = str(before.get("tmdb_id") or "") or None
    titles = _title_candidates(recording, txt_meta)
    if not titles:
        return {"ok": False, "path": str(recording), "error": "no search title"}
    cfg = cfg or RunConfig(
        use_plot_similarity=True,
        write_plot_comparison_data=True,
        print_score=False,
    )
    outfile = io.StringIO()
    log_file = io.StringIO()
    best, _score = find_matching_candidate_single_query(
        titles,
        txt_meta.get("year"),
        str(txt_meta.get("description") or ""),
        outfile,
        log_file,
        cfg.plot_min_words,
        base_path=base_path,
        cfg=cfg,
    )
    if best is None:
        return {
            "ok": False,
            "path": str(recording),
            "error": "no matching TMDB candidate",
            "before": before,
            "log": outfile.getvalue()[-2000:],
        }
    tmdb_id = int(best["id"])
    bundle = fetch_tmdb_movie_bundle(tmdb_id) or {}
    detail = dict(bundle.get("detail") or {})
    if not detail:
        return {
            "ok": False,
            "path": str(recording),
            "error": "no TMDB detail for the matching candidate",
            "before": before,
        }
    imdb_id = bundle.get("imdb_id")
    title = (detail.get("title") or best.get("title") or "").strip()
    original_title = (detail.get("original_title") or best.get("original_title") or "").strip()
    if title:
        detail["title"] = title
    if original_title:
        detail["original_title"] = original_title
    release_date = (detail.get("release_date") or best.get("release_date") or "").strip()
    year = release_date[:4] if len(release_date) >= 4 else None
    preferred_plot = (bundle.get("plot") or detail.get("overview") or "").strip()
    if not preferred_plot:
        preferred_plot = " ".join(str(txt_meta.get("description") or "").split())
    if preferred_plot:
        detail["overview"] = preferred_plot
    omdb = fetch_omdb_imdb_data_with_fallback(
        imdb_id,
        title or None,
        year or None,
    )
    if omdb:
        if not imdb_id and omdb.get("imdb_id"):
            imdb_id = omdb["imdb_id"]
        imdb_rating = omdb.get("imdb_rating")
        imdb_votes = omdb.get("imdb_votes")
    else:
        imdb_rating = None
        imdb_votes = None
    old_bytes = nfo_path.read_bytes()
    try:
        nfo_path.unlink()
    except OSError as exc:
        return {"ok": False, "path": str(recording), "error": f"cannot remove old .nfo: {exc}"}
    new_root = _write_fresh_nfo(
        base_path,
        nfo_path,
        detail,
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        tmdb_rating=bundle.get("tmdb_rating"),
        tmdb_votes=bundle.get("tmdb_votes"),
        imdb_rating=imdb_rating,
        imdb_votes=imdb_votes,
        old_tmdb=old_tmdb,
        outfile=outfile,
        log_file=log_file,
        cfg=cfg,
    )
    if new_root is None:
        nfo_path.write_bytes(old_bytes)
        return {"ok": False, "path": str(recording), "error": "could not write fresh .nfo"}
    after = _snapshot_nfo(new_root)
    return {
        "ok": True,
        "path": str(recording),
        "tmdb_id": tmdb_id,
        "title": title,
        "year": year,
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
