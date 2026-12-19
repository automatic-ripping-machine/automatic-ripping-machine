"""Pure-Python MakeMKV key fetcher and settings.conf updater."""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Optional

import requests

MAKEMKV_SERIAL_URL = "https://forum.makemkv.com/forum/viewtopic.php?f=5&t=1053"
_BETA_KEY_RE = re.compile(r"T-[\w@]{66}")
_VALID_KEY_RE = re.compile(r"^[A-Z]-[A-Za-z0-9@_-]{8,128}$")
_APP_KEY_LINE_RE = re.compile(r'^app_Key\s*=\s*"[^"]*"', re.MULTILINE)
_ANY_APP_KEY_RE = re.compile(r"^app_Key\b", re.MULTILINE)
_KEY_PRESENT_RE = re.compile(r'app_Key\s*=\s*"[A-Z]-.+"')


def fetch_beta_key(url: str = MAKEMKV_SERIAL_URL, timeout: float = 15.0) -> Optional[str]:
    """Fetch the current MakeMKV beta key from the official forum post."""
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
    except requests.RequestException as err:
        logging.error("Failed to fetch MakeMKV beta key from %s: %s", url, err)
        return None

    match = _BETA_KEY_RE.search(response.text)
    if not match:
        logging.error("MakeMKV beta key not found at %s", url)
        return None
    return match.group(0)


def key_is_present(settings_path: Path) -> bool:
    """Return True if settings_path already contains a valid-looking app_Key entry."""
    try:
        contents = settings_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return _KEY_PRESENT_RE.search(contents) is not None


def _atomic_write_text(target: Path, content: str) -> None:
    """Atomically write text to target via a temporary file in the same directory."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        if hasattr(os, "geteuid") and os.geteuid() == 0 and hasattr(os, "chown"):
            ref = target if target.exists() else target.parent
            st = ref.stat()
            os.chown(tmp_path, st.st_uid, st.st_gid)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _merge_app_key(existing: str, key: str) -> Optional[str]:
    """Return updated settings.conf content, or None if existing app_Key line is malformed."""
    new_line = f'app_Key = "{key}"'
    if _APP_KEY_LINE_RE.search(existing):
        return _APP_KEY_LINE_RE.sub(lambda _m: new_line, existing, count=1)
    if _ANY_APP_KEY_RE.search(existing):
        logging.error("Malformed app_Key entry in MakeMKV settings.conf")
        return None
    if not existing:
        return f"{new_line}\n"
    separator = "" if existing.endswith("\n") else "\n"
    return f"{existing}{separator}{new_line}\n"


def update_makemkv_key(settings_path: Path, perma_key: str = "") -> bool:
    """Update MakeMKV's settings.conf with perma_key or the current forum beta key.

    Returns True if settings_path was updated successfully, False otherwise.
    """
    key = perma_key.strip() if perma_key else ""
    if not key:
        fetched = fetch_beta_key()
        if not fetched:
            return False
        key = fetched

    if not _VALID_KEY_RE.match(key):
        logging.error("Invalid MakeMKV serial key format")
        return False

    existing = ""
    if settings_path.exists():
        try:
            existing = settings_path.read_text(encoding="utf-8")
        except OSError as err:
            logging.error("Failed to read %s: %s", settings_path, err)
            return False

    updated = _merge_app_key(existing, key)
    if updated is None:
        return False

    try:
        _atomic_write_text(settings_path, updated)
    except OSError as err:
        logging.error("Failed to write %s: %s", settings_path, err)
        return False

    return True
