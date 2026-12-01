"""Safe moves of movie files and dedicated series directories."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class MoveResult:
    moved: tuple[dict[str, object], ...] = ()
    skipped: tuple[dict[str, str], ...] = ()
    errors: tuple[dict[str, str], ...] = ()


def list_directories(root: Path) -> list[str]:
    """The first level beneath root: the genre folders a recording moves to.

    Only direct children. A nested archive folder is reachable through its genre
    folder, and walking the whole tree took long enough over the share that the
    move dialog stayed empty.
    """
    try:
        base = root.resolve(strict=True)
    except OSError:
        return []
    if not base.is_dir():
        return []
    try:
        children = sorted(base.iterdir())
    except OSError:
        return []
    return [
        entry.as_posix()
        for entry in children
        if entry.is_dir() and not entry.is_symlink()
    ]


def _inside(path: Path, root: Path) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
        return resolved
    except (OSError, ValueError):
        return None


def _siblings(video: Path) -> tuple[Path, ...]:
    prefix = f"{video.stem}."
    try:
        return tuple(sorted(
            item for item in video.parent.iterdir()
            if (item == video or item.name.startswith(prefix))
            and item.is_file() and not item.is_symlink()
        ))
    except OSError:
        return ()


def move_recordings(sources: Iterable[Path], target: Path, *, root: Path) -> MoveResult:
    """Move selected movie files (with sidecars) or dedicated series dirs.

    Genre folders are not move units: callers pass a movie recording or a
    dedicated series directory. All sources and the existing destination must
    resolve beneath root. Name conflicts are rejected; nothing is overwritten.
    """
    try:
        base = root.resolve(strict=True)
    except OSError:
        return MoveResult(errors=(( {"path": str(root), "error": "media root is unavailable"}, )))
    destination = _inside(target, base)
    if destination is None or not destination.is_dir():
        return MoveResult(errors=({"path": str(target), "error": "target is outside the media root or unavailable"},))

    moved: list[dict[str, object]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    seen: set[Path] = set()
    for supplied in sources:
        source = _inside(supplied, base)
        if source is None or source == base:
            skipped.append({"path": str(supplied), "reason": "source is outside the media root or is the root"})
            continue
        if source in seen:
            continue
        seen.add(source)
        is_directory = source.is_dir()
        if is_directory:
            # Refuse moving a top-level genre root; moving one series must not
            # move every title in a genre bucket.
            if source.parent == base:
                skipped.append({"path": str(source), "reason": "genre root cannot be moved"})
                continue
            entries = [source]
            destination_path = destination / source.name
        elif source.is_file():
            entries = list(_siblings(source))
            if source not in entries:
                skipped.append({"path": str(source), "reason": "recording or sidecars are unavailable"})
                continue
            destination_path = destination / source.name
        else:
            skipped.append({"path": str(source), "reason": "source is not a file or directory"})
            continue
        if source.parent == destination:
            skipped.append({"path": str(source), "reason": "already in the target directory"})
            continue
        if is_directory:
            try:
                destination.relative_to(source)
            except ValueError:
                pass
            else:
                skipped.append({"path": str(source), "reason": "target is inside the source directory"})
                continue
        if is_directory and destination_path.exists():
            skipped.append({"path": str(source), "reason": f"target already contains {destination_path.name}"})
            continue
        if not is_directory and any((destination / item.name).exists() for item in entries):
            skipped.append({"path": str(source), "reason": "target already contains a recording sidecar"})
            continue
        moved_paths: list[Path] = []
        try:
            if is_directory:
                shutil.move(str(source), str(destination_path))
            else:
                for item in entries:
                    destination_file = destination / item.name
                    shutil.move(str(item), str(destination_file))
                    moved_paths.append(destination_file)
            moved.append({"path": str(source), "target": str(destination_path), "files": [p.name for p in entries], "kind": "directory" if is_directory else "recording"})
        except OSError as exc:
            rollback_errors: list[str] = []
            for item in reversed(moved_paths):
                try:
                    shutil.move(str(item), str(source.parent / item.name))
                except OSError as rollback_exc:
                    rollback_errors.append(f"{item.name}: {rollback_exc}")
            detail = str(exc)
            if rollback_errors:
                detail += f"; rollback failed: {'; '.join(rollback_errors)}"
            errors.append({"path": str(source), "error": detail})
    return MoveResult(tuple(moved), tuple(skipped), tuple(errors))


def save_last_move(path: Path, result: MoveResult) -> None:
    """Persist the latest successful move so it remains undoable after restart."""
    if not result.moved:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps({"moves": list(result.moved)}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def undo_last_move(path: Path, *, root: Path) -> MoveResult:
    """Restore the last move only when every destination and source is safe."""
    try:
        base = root.resolve(strict=True)
        manifest = json.loads(path.read_text(encoding="utf-8"))
        moves = manifest["moves"]
        if not isinstance(moves, list) or not moves:
            raise ValueError("undo manifest is empty")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return MoveResult(errors=({"path": str(path), "error": f"undo information unavailable: {exc}"},))

    planned: list[tuple[str, Path, Path, list[str]]] = []
    for item in moves:
        if not isinstance(item, dict):
            return MoveResult(errors=({"path": str(path), "error": "malformed undo entry"},))
        try:
            source = Path(item["path"]).resolve()
            target = Path(item["target"]).resolve(strict=True)
            source.relative_to(base)
            target.relative_to(base)
            names = [str(name) for name in item["files"]]
            if any(name in {"", ".", ".."} or "/" in name or "\\" in name for name in names):
                raise ValueError("undo manifest contains an invalid file name")
            kind = str(item["kind"])
            if kind == "directory":
                if not target.is_dir() or source.exists():
                    raise ValueError(f"cannot restore directory {source}")
            elif kind == "recording":
                if not target.is_file() or source.exists():
                    raise ValueError(f"cannot restore recording {source}")
                destination_dir = target.parent
                if any(not (destination_dir / name).is_file() or (source.parent / name).exists() for name in names):
                    raise ValueError(f"recording sidecars changed since move: {source}")
            else:
                raise ValueError(f"unknown undo kind: {kind}")
            planned.append((kind, source, target, names))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return MoveResult(errors=({"path": str(item.get("path", path)), "error": str(exc)},))

    completed: list[tuple[str, Path, Path, list[str]]] = []
    try:
        for kind, source, target, names in planned:
            if kind == "directory":
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target), str(source))
                completed.append((kind, source, target, names))
                continue
            restored: list[str] = []
            try:
                for name in names:
                    source_file = target.parent / name
                    original_file = source.parent / name
                    original_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(source_file), str(original_file))
                    restored.append(name)
            except OSError as exc:
                rollback_errors: list[str] = []
                for name in reversed(restored):
                    try:
                        shutil.move(str(source.parent / name), str(target.parent / name))
                    except OSError as rollback_exc:
                        rollback_errors.append(f"{name}: {rollback_exc}")
                detail = str(exc)
                if rollback_errors:
                    detail += f"; rollback failed: {'; '.join(rollback_errors)}"
                raise OSError(detail) from exc
            completed.append((kind, source, target, restored))
    except OSError as exc:
        rollback_errors: list[str] = []
        for kind, source, target, names in reversed(completed):
            if kind == "directory":
                try:
                    shutil.move(str(source), str(target))
                except OSError as rollback_exc:
                    rollback_errors.append(str(rollback_exc))
            else:
                for name in reversed(names):
                    try:
                        shutil.move(str(source.parent / name), str(target.parent / name))
                    except OSError as rollback_exc:
                        rollback_errors.append(f"{name}: {rollback_exc}")
        message = str(exc)
        if rollback_errors:
            message += f"; rollback failed: {'; '.join(rollback_errors)}"
        return MoveResult(errors=({"path": str(path), "error": message},))
    path.unlink(missing_ok=True)
    return MoveResult(moved=tuple({"path": str(source), "target": str(target)} for _kind, source, target, _names in planned))
