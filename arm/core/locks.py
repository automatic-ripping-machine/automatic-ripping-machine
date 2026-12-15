"""Per-drive advisory file locking using POSIX flock."""

from __future__ import annotations

import errno
import fcntl
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from arm.config.config import default_config_paths, get_config

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_RDISK_RE = re.compile(r"^(/dev/)r?(disk\d+)(?:s\d+)?$")


class DriveLockedError(RuntimeError):
    """Raised when a drive lock cannot be acquired because another process holds it."""


def _drive_slug(devpath: str) -> str:
    """Convert a device path such as ``/dev/disk2`` into a safe lock filename stem."""
    canonical = _RDISK_RE.sub(r"\1\2", (devpath or "").strip())
    slug = _SLUG_RE.sub("_", canonical).strip("_")
    return slug or "drive"


def _fallback_lock_dir() -> Path:
    """Resolve a writable fallback lock directory from DBFILE parent or temp dir."""
    try:
        dbfile = get_config().get("DBFILE")
        if dbfile:
            return Path(str(dbfile)).parent / "locks"
    except Exception:
        pass
    return Path(tempfile.gettempdir()) / "arm-locks"


@contextmanager
def acquire_drive_lock(devpath: str, lock_dir: Optional[Path] = None) -> Iterator[None]:
    """Acquire an exclusive non-blocking ``flock`` for ``devpath``.

    :param devpath: Device path to lock (e.g. ``/dev/disk2`` or ``/dev/sr0``).
    :param lock_dir: Directory to store lockfiles in. Defaults to
        ``default_config_paths().runtime_dir / "locks"`` (falling back to DBFILE parent / temp dir if unwritable).
    :raises DriveLockedError: If another open file handle already holds the lock.
    """
    target_dir = Path(lock_dir) if lock_dir is not None else default_config_paths().runtime_dir / "locks"
    slug = _drive_slug(devpath)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        lock_path = target_dir / f"{slug}.lock"
        fd = os.open(lock_path, flags, 0o600)
    except PermissionError:
        if lock_dir is not None:
            raise
        target_dir = _fallback_lock_dir()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            lock_path = target_dir / f"{slug}.lock"
            fd = os.open(lock_path, flags, 0o600)
        except PermissionError:
            target_dir = Path(tempfile.gettempdir()) / "arm-locks"
            target_dir.mkdir(parents=True, exist_ok=True)
            lock_path = target_dir / f"{slug}.lock"
            fd = os.open(lock_path, flags, 0o600)
    fh = os.fdopen(fd, "r+", encoding="utf-8")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                raise DriveLockedError(f"Drive {devpath} is already locked ({lock_path})") from exc
            raise

        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        try:
            yield
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        fh.close()
