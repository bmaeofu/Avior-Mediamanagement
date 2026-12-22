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
    etree_indent,
    find_insert_index_before_fileinfo,
    find_insert_index_by_template,
    insert_ratings_after_originaltitle,
    persist_nfo_and_refresh,
    set_tag_text,
    update_nfo_updated_date,
    upsert_rating,
)
from movie_metadata.text_utils import add_title_candidate_variants, strip_quality_tags


def _set_text(root: ET.Element, tag: str, value: object, *, at_end: bool = False) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    elem = root.find(tag)
    if elem is None:
        set_tag_text(root, tag, text, prefer_at_end=at_end)
        return True
    if (elem.text or "") != text:
        elem.text = text
        return True
    return False


def _replace_block(root: ET.Element, tag: str, values: list[str]) -> bool:
    existing = list(root.findall(tag))
    old = [(elem.text or "").strip() for elem in existing]
    if old == values:
        return False
    if existing:
        index = list(root).index(existing[0])
        for elem in existing:
            root.remove(elem)
    else:
        index = find_insert_index_by_template(root, tag)
        if index is None:
            index = find_insert_index_before_fileinfo(root)
    for offset, value in enumerate(values):
        elem = ET.Element(tag)
        elem.text = value
        root.insert(index + offset, elem)
    return True


def _replace_actors(root: ET.Element, cast: list[dict[str, Any]]) -> bool:
    existing = list(root.findall("actor"))
    old = [
        (
            (actor.findtext("name") or "").strip(),
            (actor.findtext("role") or "").strip(),
            (actor.findtext("order") or "").strip(),
            (actor.findtext("thumb") or "").strip(),
        )
        for actor in existing
    ]
    desired = []
    for index, member in enumerate(cast[:10]):
        profile = member.get("profile_path") or ""
        desired.append(
            (
                (member.get("name") or "").strip(),
                (member.get("character") or "").strip(),
                str(index),
                f"http://image.tmdb.org/t/p/original{profile}" if profile else "",
            )
        )
    if old == desired:
        return False
    if existing:
        index = list(root).index(existing[0])
        for elem in existing:
            root.remove(elem)
    else:
        index = find_insert_index_by_template(root, "actor")
        if index is None:
            index = len(list(root))
    for offset, (name, role, order, thumb) in enumerate(desired):
        actor = ET.Element("actor")
        ET.SubElement(actor, "name").text = name
        ET.SubElement(actor, "role").text = role
        ET.SubElement(actor, "order").text = order
        ET.SubElement(actor, "thumb").text = thumb
        root.insert(index + offset, actor)
    return True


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


def _title_candidates(root: ET.Element, recording: Path, txt_meta: dict[str, Any]) -> list[str]:
    titles: list[str] = []
    filename = strip_quality_tags(recording.stem)
    for value in (
        filename,
        re.sub(r"\s*\(\d+[_-]\d+\)", "", filename).strip(),
        txt_meta.get("title"),
        root.findtext("originaltitle"),
    ):
        add_title_candidate_variants(titles, value)
    info_line = str(txt_meta.get("info_line") or "")
    match = re.search(r"\(([^)]*)\)", info_line)
    if match:
        add_title_candidate_variants(titles, match.group(1))
    return titles


def rescrape_recording(recording: Path, cfg: RunConfig | None = None) -> dict[str, Any]:
    """Rescrape one recording's existing .nfo and return a small result dict."""
    nfo_path = recording.with_suffix(".nfo")
    if not nfo_path.exists():
        return {"ok": False, "path": str(recording), "error": "no .nfo beside the recording"}
    base_path = str(recording.with_suffix(""))
    txt_meta = extract_txt_metadata(base_path)
    if txt_meta is None:
        return {"ok": False, "path": str(recording), "error": "no .txt/.log metadata"}
    try:
        tree = ET.parse(nfo_path)
    except (OSError, ET.ParseError) as exc:
        return {"ok": False, "path": str(recording), "error": f"cannot read .nfo: {exc}"}
    root = tree.getroot()
    titles = _title_candidates(root, recording, txt_meta)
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
            "log": outfile.getvalue()[-2000:],
        }
    tmdb_id = int(best["id"])
    bundle = fetch_tmdb_movie_bundle(tmdb_id) or {}
    detail = bundle.get("detail") or {}
    imdb_id = bundle.get("imdb_id")
    title = (detail.get("title") or best.get("title") or "").strip()
    original_title = (detail.get("original_title") or best.get("original_title") or "").strip()
    release_date = (detail.get("release_date") or best.get("release_date") or "").strip()
    year = release_date[:4] if len(release_date) >= 4 else None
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
    tmdb_rating = bundle.get("tmdb_rating")
    tmdb_votes = bundle.get("tmdb_votes")
    old_tmdb = next(
        (
            (uid.text or "").strip()
            for uid in root.findall("uniqueid")
            if (uid.get("type") or "").lower() == "tmdb"
        ),
        None,
    )
    changed = False
    changed |= _set_text(root, "title", title or original_title)
    changed |= _set_text(root, "originaltitle", original_title or title)
    changed |= _set_text(root, "year", year)
    changed |= _set_text(root, "premiered", release_date)
    changed |= _set_text(root, "runtime", detail.get("runtime"))
    changed |= _set_text(root, "plot", bundle.get("plot") or detail.get("overview"))
    changed |= _replace_block(
        root,
        "genre",
        [
            (genre.get("name") or "").strip()
            for genre in (detail.get("genres") or [])
            if (genre.get("name") or "").strip()
        ],
    )
    changed |= _replace_block(
        root,
        "country",
        [
            (country.get("name") or country.get("iso_3166_1") or "").strip()
            for country in (detail.get("production_countries") or [])
            if (country.get("name") or country.get("iso_3166_1") or "").strip()
        ],
    )
    credits = detail.get("credits") or {}
    crew = credits.get("crew") or []
    changed |= _replace_block(
        root,
        "director",
        [(member.get("name") or "").strip() for member in crew if member.get("job") == "Director" and (member.get("name") or "").strip()],
    )
    changed |= _replace_block(
        root,
        "credits",
        [(member.get("name") or "").strip() for member in crew if member.get("job") in ("Screenplay", "Writer") and (member.get("name") or "").strip()],
    )
    companies = detail.get("production_companies") or []
    if companies:
        changed |= _set_text(root, "studio", (companies[0].get("name") or "").strip())
    changed |= _replace_actors(root, credits.get("cast") or [])
    changed |= _replace_uniqueids(root, tmdb_id, imdb_id)
    changed |= _replace_ratings(
        root,
        tmdb_rating=tmdb_rating,
        tmdb_votes=tmdb_votes,
        imdb_rating=imdb_rating,
        imdb_votes=imdb_votes,
    )
    for tag in ("plot_sim_score", "plot_sim_score_date", "plot_sim_score_model"):
        for elem in list(root.findall(tag)):
            root.remove(elem)
            changed = True
    changed |= _set_text(
        root,
        "rescrape_status",
        f"rescrape success[manual] (old_tmdb={old_tmdb or '-'}, new_tmdb={tmdb_id})",
        at_end=True,
    )
    changed |= _set_text(root, "rescrape_date", datetime.now().strftime("%Y-%m-%d"), at_end=True)
    if changed:
        update_nfo_updated_date(root)
        etree_indent(root)
        if not persist_nfo_and_refresh(
            tree, str(nfo_path), base_path, root, outfile, log_file, cfg
        ):
            return {"ok": False, "path": str(recording), "error": "could not write .nfo"}
    return {
        "ok": True,
        "path": str(recording),
        "tmdb_id": tmdb_id,
        "title": title,
        "year": year,
        "changed": changed,
    }
