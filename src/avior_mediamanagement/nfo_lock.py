"""Cooperative cross-process lock for one recording's NFO rewrite.

The lock file lives in a shared directory so Avior-Dedup and
Avior-Mediamanagement coordinate even though they are separate containers.
A lock file is never removed or replaced: another process may wait on the
same inode. If the lock directory or the lock operation is unavailable, the
caller must not write the NFO.
"""

from __future__ import annotations

import hashlib
import os
import stat
import time
from contextlib import contextmanager
from pathlib import Path


class NfoLockError(RuntimeError):
    """The shared NFO lock could not be acquired or is not available."""


def lock_directory() -> Path:
    configured = os.environ.get("AVIOR_NFO_LOCK_DIR", "").strip()
    return Path(configured) if configured else Path("/media/tv/.avior-nfo-locks")


def lock_file_for(video: Path) -> Path:
    canonical = Path(video).resolve()
    digest = hashlib.sha256(str(canonical).encode("utf-8")).hexdigest()
    return lock_directory() / f"{digest}.lock"


def _acquire(fd: int, *, timeout: float | None) -> None:
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    if os.name == "posix":
        import fcntl

        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if deadline is not None and time.monotonic() >= deadline:
                    raise NfoLockError("NFO lock timeout") from None
                time.sleep(0.05)
            except OSError as exc:
                raise NfoLockError("NFO lock unavailable") from exc
    elif os.name == "nt":
        try:
            import msvcrt
        except ImportError as exc:  # pragma: no cover - non-Windows fallback
            raise NfoLockError("NFO lock unavailable") from exc
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if deadline is not None and time.monotonic() >= deadline:
                    raise NfoLockError("NFO lock timeout") from exc
                time.sleep(0.05)
    else:  # pragma: no cover - unsupported platform
        raise NfoLockError("NFO lock unavailable")


def _release(fd: int) -> None:
    if os.name == "posix":
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
    elif os.name == "nt":
        try:
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except (ImportError, OSError):
            pass


@contextmanager
def recording_lock(video: Path, timeout: float | None = None):
    """Hold the shared recording lock until the context exits.

    Raises :class:`NfoLockError` when the lock directory cannot be created or
    the lock cannot be acquired within ``timeout`` seconds. ``None`` waits
    indefinitely; automation passes its remaining episode budget.
    """
    directory = lock_directory()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise NfoLockError("NFO lock directory unavailable") from exc
    if not directory.is_dir() or directory.is_symlink():
        raise NfoLockError("NFO lock directory unavailable")
    path = lock_file_for(video)
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise NfoLockError("NFO lock file is not a regular file")
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise NfoLockError("NFO lock unavailable") from exc
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise NfoLockError("NFO lock unavailable") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise NfoLockError("NFO lock file is not a regular file")
        if os.name == "nt":
            # msvcrt.locking locks a byte range; a zero-length file needs one.
            if info.st_size == 0:
                os.write(fd, b"\0")
        _acquire(fd, timeout=timeout)
        yield
    finally:
        try:
            _release(fd)
        finally:
            os.close(fd)
