"""Verschiebt Serienordner, die in mehreren Genre-Ordnern liegen, in den Ordner
mit den meisten Folgen - als reine Umbenennung (os.rename), damit nichts kopiert
und nichts geloescht wird.

Ablauf:
  python tools/consolidate_series_dirs.py            # Trockenlauf, schreibt nur den Plan
  python tools/consolidate_series_dirs.py --apply    # fuehrt die Umbenennungen aus
  python tools/consolidate_series_dirs.py --undo DATEI.undo.json   # rueckwaerts

Sicherheiten:
- nur `os.rename` innerhalb derselben Freigabe; kein `copy`, kein `unlink`
- Ziel existiert bereits -> Konflikt, Datei bleibt, wo sie ist
- jede geplante Umbenennung steht vor der Ausfuehrung im Undo-Protokoll
- jede Umbenennung wird nachgeprueft (Ziel da, Quelle weg)
- Sammelordner (1080, failed, Re) werden nicht angefasst
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Sequence

DEFAULT_ROOTS = (Path("/media/tv"), Path(r"\\192.168.178.75\media\tv"))
DEFAULT_REPORTS = (
    Path("/mnt/user/appdata/avior_mediamanagement/state/consolidate"),
    Path(r"\\192.168.178.75\appdata\avior_mediamanagement\state\consolidate"),
    Path(__file__).resolve().parent.parent / ".localbuild" / "consolidate",
)
# Ordner, die keine Serie sind: Sammelordner mit Einzelfilmen.
BATCH_FOLDERS = {"1080", "failed", "Re"}

# Endungen, die zu einer Aufnahme gehoeren (Sidecars von Kodi/Avior).
SIDECAR_SUFFIXES = (".nfo", ".txt", ".log", ".jpg", ".jpeg", ".png", ".tbn", ".srt", ".sub", ".idx")
RECORDING_SUFFIXES = (".mkv", ".ts", ".mp4", ".m4v", ".avi")


def pick_root(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    for candidate in DEFAULT_ROOTS:
        if candidate.is_dir():
            return candidate
    raise SystemExit("Kein Medienwurzelverzeichnis gefunden (--root angeben)")


def pick_report_dir(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    for candidate in DEFAULT_REPORTS:
        # Auf Windows ist "/mnt/user/..." ein gueltiger absoluter Pfad auf C: -
        # nur ein vorhandenes Elternverzeichnis belegt, dass die Freigabe da ist.
        if not candidate.parent.is_dir():
            continue
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except OSError:
            continue
    raise SystemExit("Kein beschreibbares Verzeichnis fuer die Protokolle (--reports angeben)")


def series_groups(
    root: Path, wanted: Sequence[str] | None = None
) -> dict[str, dict[str, Path]]:
    """Serienname -> {Genre: Pfad des Serienordners} fuer Ordner mit >= 2 Genres.

    Aufnahmen zaehlen auch in Unterordnern ("Staffel 1"): eine Serie ist erst
    dann nur in einem Genre-Ordner, wenn dort auch die Staffelordner liegen.
    Mit `wanted` wird nur nach diesen Namen gesucht - ein Scan ueber alle 4 000
    Serienordner dauert ueber SMB Minuten.
    """
    groups: dict[str, dict[str, Path]] = defaultdict(dict)
    for genre_dir in sorted(root.iterdir()):
        if not genre_dir.is_dir():
            continue
        if wanted is None:
            candidates = [child for child in sorted(genre_dir.iterdir()) if child.is_dir()]
        else:
            candidates = [genre_dir / name for name in wanted if (genre_dir / name).is_dir()]
        for series_dir in candidates:
            if not has_recordings(series_dir):
                continue
            groups[series_dir.name][genre_dir.name] = series_dir
    return {name: dirs for name, dirs in groups.items() if len(dirs) >= 2}


def episode_count(directory: Path) -> int:
    return sum(
        1
        for child in directory.rglob("*")
        if child.is_file() and child.suffix.casefold() in RECORDING_SUFFIXES
    )


def has_recordings(directory: Path) -> bool:
    """Schneller Test fuer die Gruppenerkennung: erst die oberste Ebene, erst
    bei reinen Staffelordnern rekursiv - sonst kostet der Scan ueber SMB Minuten."""
    top = [
        child
        for child in directory.iterdir()
        if child.is_file() and child.suffix.casefold() in RECORDING_SUFFIXES
    ]
    if top:
        return True
    return any(child.is_dir() and episode_count(child) > 0 for child in directory.iterdir())


def belongs_to(recording: Path, candidate: Path) -> bool:
    """True fuer `Aufnahme.mkv` und `Aufnahme-*.jpg`/`.nfo`/`.txt` ..., nie fuer `Aufnahme2.mkv`."""
    stem = recording.stem.casefold()
    name = candidate.name.casefold()
    if not name.startswith(stem):
        return False
    rest = candidate.name[len(recording.stem):]
    if rest == "":
        return True
    return rest[0] in ".-_ (" and candidate.suffix.casefold() in (
        *SIDECAR_SUFFIXES,
        *RECORDING_SUFFIXES,
    )


def plan_moves(root: Path, groups: dict[str, dict[str, Path]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    moves: list[dict[str, object]] = []
    skipped: list[dict[str, object]] = []
    for name, dirs in sorted(groups.items()):
        if name in BATCH_FOLDERS:
            skipped.append({"series": name, "reason": "Sammelordner, keine Serie", "genres": sorted(dirs)})
            continue
        counts = {genre: episode_count(directory) for genre, directory in dirs.items()}
        target_genre = sorted(counts, key=lambda genre: (-counts[genre], genre))[0]
        target_dir = dirs[target_genre].parent / name
        for genre, source_dir in sorted(dirs.items()):
            if genre == target_genre:
                continue
            # Je Ordner ein Listing (auch Staffelordner), damit Sidecars mit ihrer
            # Aufnahme wandern und die Unterordnerstruktur im Ziel erhalten bleibt.
            folders: dict[Path, list[Path]] = {}
            for child in source_dir.rglob("*"):
                if child.is_file():
                    folders.setdefault(child.parent, []).append(child)
            for folder, children in sorted(folders.items()):
                relative = folder.relative_to(source_dir)
                for source in sorted(children):
                    if source.suffix.casefold() not in RECORDING_SUFFIXES:
                        continue
                    group = [source]
                    for sibling in children:
                        if sibling != source and belongs_to(source, sibling):
                            group.append(sibling)
                    for item in group:
                        destination = target_dir / relative / item.name
                        if destination.exists():
                            skipped.append(
                                {
                                    "series": name,
                                    "file": str(item),
                                    "reason": "Ziel existiert bereits",
                                }
                            )
                            continue
                        moves.append(
                            {
                                "series": name,
                                "source": str(item),
                                "target": str(destination),
                                "size": item.stat().st_size,
                                "target_genre": target_genre,
                                "counts": counts,
                            }
                        )
    # Doppelte Eintraege ausschliessen (ein Sidecar kann an zwei Aufnahmen haengen).
    seen: set[str] = set()
    unique: list[dict[str, object]] = []
    for move in moves:
        key = str(move["source"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(move)
    return unique, skipped


def write_plan(reports: Path, moves: list[dict[str, object]], skipped: list[dict[str, object]]) -> tuple[Path, Path]:
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    reports.mkdir(parents=True, exist_ok=True)
    plan_json = reports / f"series-consolidate-{stamp}.plan.json"
    plan_md = reports / f"series-consolidate-{stamp}.md"
    plan_json.write_text(
        json.dumps({"moves": moves, "skipped": skipped}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    per_series: Counter[str] = Counter(str(move["series"]) for move in moves)
    lines = [
        f"# Serien in den Ordner mit den meisten Folgen ziehen",
        "",
        f"Stand: {datetime.now().isoformat(timespec='seconds')}",
        f"Geplante Umbenennungen: {len(moves)}",
        f"Uebersprungen: {len(skipped)}",
        "",
        "| Serie | Dateien |",
        "|---|---|",
    ]
    lines += [f"| {name} | {count} |" for name, count in sorted(per_series.items())]
    if skipped:
        lines += ["", "## Uebersprungen", "", "| Serie | Datei | Grund |", "|---|---|---|"]
        lines += [
            f"| {entry.get('series')} | {entry.get('file', '-')} | {entry['reason']} |"
            for entry in skipped
        ]
    plan_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return plan_md, plan_json


def apply(reports: Path, moves: list[dict[str, object]], root: Path) -> int:
    reports.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    undo_path = reports / f"series-consolidate-{stamp}.undo.json"
    journal: list[dict[str, object]] = []
    errors = 0
    moved = 0
    for move in moves:
        source = Path(str(move["source"]))
        target = Path(str(move["target"]))
        entry = {"from": str(source), "to": str(target), "size": move["size"], "status": "planned"}
        journal.append(entry)
        # Vor der Umbenennung schreiben: ein Abbruch laesst sich immer zuruecknehmen.
        undo_path.write_text(json.dumps({"moves": journal}, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            # Nur innerhalb der Medienwurzel: ein Plan-Eintrag ausserhalb ist ein
            # Fehler, keine Umbenennung wert.
            if not (source.is_relative_to(root) and target.is_relative_to(root)):
                entry["status"] = "skipped: outside the media root"
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                entry["status"] = "skipped: target exists"
                continue
            if not source.is_file():
                entry["status"] = "skipped: source missing"
                continue
            size_before = source.stat().st_size
            os.rename(source, target)
            if not target.is_file() or not source.exists():
                entry["status"] = "verified"
                entry["size_after"] = target.stat().st_size if target.is_file() else None
                if entry["size_after"] != size_before:
                    entry["status"] = "verified: size differs"
                    errors += 1
                moved += 1
            else:
                entry["status"] = "error: verification failed"
                errors += 1
        except OSError as exc:
            entry["status"] = f"error: {exc}"
            errors += 1
    undo_path.write_text(json.dumps({"moves": journal}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verschoben: {moved}, Fehler: {errors}")
    print(f"Undo-Datei: {undo_path}")
    return errors


def undo(reports: Path, undo_file: Path) -> int:
    reports.mkdir(parents=True, exist_ok=True)
    payload = json.loads(undo_file.read_text(encoding="utf-8"))
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    journal_path = reports / f"series-undo-{stamp}.json"
    journal: list[dict[str, object]] = []
    errors = 0
    restored = 0
    for move in reversed(payload.get("moves") or []):
        if not str(move.get("status", "")).startswith("verified"):
            continue
        target = Path(str(move["to"]))
        source = Path(str(move["from"]))
        entry = {"from": str(target), "to": str(source), "status": "planned"}
        journal.append(entry)
        journal_path.write_text(json.dumps({"moves": journal}, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            if source.exists():
                entry["status"] = "skipped: target exists"
                continue
            if not target.is_file():
                entry["status"] = "skipped: moved file missing"
                continue
            source.parent.mkdir(parents=True, exist_ok=True)
            size_before = target.stat().st_size
            os.rename(target, source)
            if source.is_file() and not target.exists():
                entry["status"] = "verified"
                if source.stat().st_size != size_before:
                    entry["status"] = "verified: size differs"
                    errors += 1
                restored += 1
            else:
                entry["status"] = "error: verification failed"
                errors += 1
        except OSError as exc:
            entry["status"] = f"error: {exc}"
            errors += 1
    journal_path.write_text(json.dumps({"moves": journal}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"zurueckgelegt: {restored}, Fehler: {errors}")
    print(f"Protokoll: {journal_path}")
    return errors


def prune_empty(reports: Path, undo_files: list[Path], root: Path) -> int:
    """Leere Quellordner der Konsolidierung entfernen - nur Verzeichnisse, nie Dateien.

    Grundlage sind die Undo-Dateien: nur Ordner, aus denen wirklich etwas
    verschoben wurde, kommen in Frage. `rmdir` scheitert an einem nicht leeren
    Ordner, ein rekursives Loeschen gibt es hier nicht.
    """
    reports.mkdir(parents=True, exist_ok=True)
    parents: set[Path] = set()
    for undo_file in undo_files:
        payload = json.loads(undo_file.read_text(encoding="utf-8"))
        for move in payload.get("moves") or []:
            parents.add(Path(str(move["from"])).parent)

    removed: list[str] = []
    kept: list[dict[str, str]] = []
    for folder in sorted(parents, key=lambda path: len(path.parts), reverse=True):
        if not folder.is_dir() or not folder.is_relative_to(root):
            continue
        # Erst die leer gewordenen Unterordner (Staffel 1), dann der Serienordner.
        nested = [child for child in folder.rglob("*") if child.is_dir()]
        for child in sorted(nested, key=lambda path: len(path.parts), reverse=True):
            if not child.is_relative_to(root):
                continue
            try:
                if any(child.iterdir()):
                    continue
                child.rmdir()
                removed.append(str(child))
            except OSError as exc:
                kept.append({"path": str(child), "reason": str(exc)})
        try:
            if any(folder.iterdir()):
                kept.append({"path": str(folder), "reason": "nicht leer"})
                continue
            folder.rmdir()
            removed.append(str(folder))
        except OSError as exc:
            kept.append({"path": str(folder), "reason": str(exc)})

    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log = reports / f"series-prune-{stamp}.json"
    log.write_text(
        json.dumps({"removed": removed, "kept": kept}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"entfernte leere Ordner: {len(removed)}")
    print(f"stehen gelassen: {len(kept)}")
    print(f"Protokoll: {log}")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None, help="/media/tv oder die Freigabe")
    parser.add_argument("--reports", type=Path, default=None, help="Zielordner fuer Protokolle")
    parser.add_argument("--apply", action="store_true", help="Umbenennungen wirklich ausfuehren")
    parser.add_argument(
        "--undo",
        type=Path,
        action="append",
        default=None,
        help="Undo-Datei rueckwaerts abarbeiten (mehrfach bei --prune-empty)",
    )
    parser.add_argument(
        "--series",
        action="append",
        default=None,
        help="nur diese Seriennamen pruefen (mehrfach; ohne = alle)",
    )
    parser.add_argument(
        "--prune-empty",
        action="store_true",
        help="leere Quellordner der angegebenen Undo-Dateien entfernen (nur Verzeichnisse)",
    )
    args = parser.parse_args(argv)

    root = pick_root(args.root)
    reports = pick_report_dir(args.reports)
    if args.prune_empty:
        if not args.undo:
            raise SystemExit("--prune-empty braucht mindestens eine --undo-Datei")
        return prune_empty(reports, list(args.undo), root)
    if args.undo:
        return 1 if undo(reports, args.undo[-1]) else 0

    groups = series_groups(root, args.series)
    moves, skipped = plan_moves(root, groups)
    plan_md, plan_json = write_plan(reports, moves, skipped)
    print(f"Serien in mehreren Genre-Ordnern: {len(groups)}")
    print(f"geplante Umbenennungen: {len(moves)}")
    print(f"uebersprungen: {len(skipped)}")
    print(f"Plan: {plan_md}")
    print(f"Plan (JSON): {plan_json}")
    if not args.apply:
        print("Trockenlauf - nichts veraendert. Mit --apply ausfuehren.")
        return 0
    return 1 if apply(reports, moves, root) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
