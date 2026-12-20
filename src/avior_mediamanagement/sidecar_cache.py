"""Persistent cache of sidecar file contents, keyed by modification time.

Sidecars beside library recordings (.txt, .log, .nfo, .plot.txt) live on the
media array. Reading one wakes that disk, so its bytes are kept in the SQLite
database on the state volume (the cache disk): a later read is served from
there, and the cached copy is invalidated by the file's mtime. The media
files stay the source of truth; losing this cache only costs one re-read.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path

# Sidecars are text with a few exceptions; anything bigger is not a sidecar
# we want to mirror (a stray binary would only bloat the cache).
MAX_CACHED_BYTES = 2 * 1024 * 1024

def sidecar_cache_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether the persistent sidecar cache is on: SIDECAR_CACHE_ENABLED, default on.

    Turn it off when sidecars already live on a cache pool (host-side global
    caching, e.g. Unraid cache pool plus Folder Caching): the shared extractor
    then reads the files directly. The extracted metadata index is unaffected.
    """
    value = (os.environ if env is None else env).get("SIDECAR_CACHE_ENABLED")
    if value is None:
        return True
    return value.strip().lower() not in {"0", "false", "no", "off", ""}


class SidecarCache:
    """Raw sidecar bytes on the state volume, invalidated by file mtime.

    One held connection (guarded by a lock) serves every caller: opening a
    SQLite connection per sidecar would cost more than the read it saves.
    """

    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        with self._lock:
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sidecar_cache (
                    path TEXT PRIMARY KEY NOT NULL,
                    modified REAL NOT NULL,
                    content BLOB NOT NULL
                )
                """
            )
            self._connection.commit()
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sidecar_cache_meta (
                    key TEXT PRIMARY KEY NOT NULL,
                    value TEXT NOT NULL
                )
                """
            )
            self._connection.execute("PRAGMA synchronous = NORMAL")

    def get_or_read(self, file_path: Path) -> bytes | None:
        """The file's bytes, from the cache when its mtime is unchanged.

        `None` when the file cannot be stated or read; the caller decides
        whether that is an error (the previous behaviour raises).
        """
        try:
            modified = file_path.stat().st_mtime
        except OSError:
            return None
        key = str(file_path)
        with self._lock:
            row = self._connection.execute(
                "SELECT modified, content FROM sidecar_cache WHERE path = ?", (key,)
            ).fetchone()
        if row is not None and row[0] == modified:
            return bytes(row[1])
        try:
            raw = file_path.read_bytes()
        except OSError:
            return None
        if len(raw) <= MAX_CACHED_BYTES:
            self._store(key, modified, raw)
        return raw

    def _store(self, key: str, modified: float, raw: bytes) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT OR REPLACE INTO sidecar_cache (path, modified, content)"
                " VALUES (?, ?, ?)",
                (key, modified, sqlite3.Binary(raw)),
            )
            self._connection.commit()

    def warmed(self) -> bool:
        """Whether the current one-time warm pass over every sidecar is done.

        The v2 key deliberately ignores the first pass (which cached only
        `.txt`/`.log`): the new pass also prefills `.nfo` and `.plot.txt`.
        """
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM sidecar_cache_meta WHERE key = 'warm_pass_done_v2'"
            ).fetchone()
        return row is not None and row[0] == "1"

    def mark_warmed(self) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT OR REPLACE INTO sidecar_cache_meta (key, value)"
                " VALUES ('warm_pass_done_v2', '1')"
            )
            self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

