"""macOS optical disc hotplug watcher using DiskArbitration with polling fallback."""

from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable, Iterator, Optional
from urllib.parse import unquote

from arm.os_platform.base import CDS, DiscEvent
from arm.os_platform.macos import MacOSPlatform

logger = logging.getLogger(__name__)

_OPTICAL_MEDIA_KINDS = frozenset({"IOCDMedia", "IODVDMedia", "IOBDMedia"})
_OPTICAL_TYPE_TOKENS = ("CD", "DVD", "BD", "OPTICAL")
_SLICE_SUFFIX_RE = re.compile(r"s\d+$")


class DiscEventDebouncer:
    """Coalesce DiskArbitration appeared/description-changed events per volume."""

    def __init__(
        self,
        window_sec: float = 2.0,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.window_sec = float(window_sec)
        self._clock = clock or time.monotonic
        self._last_seen: dict[str, tuple[str, float]] = {}

    def should_emit(
        self,
        devpath: str,
        volume_path: Optional[str],
        allow_unmounted: bool = False,
    ) -> bool:
        """Return True when the event should be emitted (outside the debounce window)."""
        if not volume_path and not allow_unmounted:
            return False
        vol_key = volume_path or "__unmounted__"
        now = self._clock()
        prev = self._last_seen.get(devpath)
        if prev is not None:
            prev_vol, prev_ts = prev
            if prev_vol == vol_key and (now - prev_ts) < self.window_sec:
                return False
        self._last_seen[devpath] = (vol_key, now)
        return True

    def clear(self, devpath: str) -> None:
        """Reset debounce state for ``devpath`` when media disappears."""
        self._last_seen.pop(devpath, None)


def _bsd_to_devpaths(bsd_name: str) -> tuple[str, str]:
    """Normalize a BSD disk name (including slice suffix) to whole-disk paths."""
    cleaned = re.sub(r"^(?:/dev/)?r?", "", bsd_name.strip())
    whole = _SLICE_SUFFIX_RE.sub("", cleaned)
    return f"/dev/{whole}", f"/dev/r{whole}"


def _extract_volume_path(raw_vol: Any) -> Optional[str]:
    """Convert a DiskArbitration volume path (CFURL/NSURL/Path/str) to a filesystem string."""
    if raw_vol is None:
        return None
    path_attr = getattr(raw_vol, "path", None)
    if callable(path_attr):
        resolved = path_attr()
        return str(resolved) if resolved else None
    if isinstance(raw_vol, Path):
        return str(raw_vol)
    text = str(raw_vol).strip()
    if not text:
        return None
    if text.startswith("file://"):
        without_scheme = text[len("file://"):]
        if without_scheme.startswith("localhost/"):
            without_scheme = without_scheme[len("localhost"):]
        return unquote(without_scheme) or None
    return text


def _desc_looks_optical(da_mod: Any, desc: Any) -> bool:
    """Return True if a DADisk description dictionary describes optical media."""
    if not desc:
        return False
    media_kind = str(desc.get(da_mod.kDADiskDescriptionMediaKindKey) or "")
    if media_kind in _OPTICAL_MEDIA_KINDS:
        return True
    media_type = str(desc.get(da_mod.kDADiskDescriptionMediaTypeKey) or "").upper()
    return any(token in media_type for token in _OPTICAL_TYPE_TOKENS)


def _is_optical_disk(da_mod: Any, disk_ref: Any, desc: Any) -> bool:
    """Check whether ``disk_ref`` (or its whole-disk parent) is an optical drive."""
    if _desc_looks_optical(da_mod, desc):
        return True
    copy_whole = getattr(da_mod, "DADiskCopyWholeDisk", None)
    if callable(copy_whole):
        whole = copy_whole(disk_ref)
        if whole is not None and whole is not disk_ref:
            whole_desc = da_mod.DADiskCopyDescription(whole)
            if _desc_looks_optical(da_mod, whole_desc):
                return True
    return False


def _wrap_da_callback(register_fn: Any, fn: Callable[..., None]) -> Any:
    """Wrap a DiskArbitration callback with ``objc.callbackFor`` when PyObjC metadata is present."""
    if not hasattr(register_fn, "__metadata__"):
        return fn
    try:
        import objc  # type: ignore[import-not-found]
    except ImportError:
        return fn
    return objc.callbackFor(register_fn)(fn)


def _unregister_da_callback(da_mod: Any, session: Any, cb: Any) -> None:
    """Unregister a DiskArbitration callback using ``objc.callbackPointer`` when available."""
    target = cb
    try:
        import objc  # type: ignore[import-not-found]

        target = objc.callbackPointer(cb)
    except (ImportError, TypeError, ValueError, AttributeError):
        target = cb
    da_mod.DAUnregisterCallback(session, target, None)


def _extract_bsd_name(da_mod: Any, disk_ref: Any, desc: Any) -> str:
    """Extract BSD disk name from description dict or ``DADiskGetBSDName``."""
    bsd_name = str(desc.get(da_mod.kDADiskDescriptionMediaBSDNameKey) or "") if desc else ""
    if not bsd_name and hasattr(da_mod, "DADiskGetBSDName"):
        raw_bsd = da_mod.DADiskGetBSDName(disk_ref)
        bsd_name = (
            raw_bsd.decode("utf-8", errors="replace")
            if isinstance(raw_bsd, (bytes, bytearray))
            else str(raw_bsd or "")
        )
    return bsd_name


def _cleanup_da_session(da_mod: Any, session: Any, runloop: Any, scheduled: bool, registered: list[Any]) -> None:
    """Unregister DiskArbitration callbacks and unschedule the session from the runloop."""
    import CoreFoundation as CF  # type: ignore[import-not-found]

    for cb in registered:
        try:
            _unregister_da_callback(da_mod, session, cb)
        except Exception:  # pragma: no cover - defensive cleanup
            pass
    if scheduled:
        try:
            da_mod.DASessionUnscheduleFromRunLoop(session, runloop, CF.kCFRunLoopDefaultMode)
        except Exception:  # pragma: no cover - defensive cleanup
            pass


def _build_da_callbacks(
    da_mod: Any,
    active_debouncer: DiscEventDebouncer,
    events: deque[DiscEvent],
):
    """Build wrapped DiskArbitration appeared/changed/disappeared callbacks."""
    seen_optical_bsds: set[str] = set()

    def _on_appeared_or_changed(disk_ref: Any, _context: Any) -> None:
        try:
            desc = da_mod.DADiskCopyDescription(disk_ref)
            if not desc or not _is_optical_disk(da_mod, disk_ref, desc):
                return
            bsd_name = str(desc.get(da_mod.kDADiskDescriptionMediaBSDNameKey) or "")
            if not bsd_name:
                return
            seen_optical_bsds.add(bsd_name)
            devpath, raw_devpath = _bsd_to_devpaths(bsd_name)
            vol_path = _extract_volume_path(desc.get(da_mod.kDADiskDescriptionVolumePathKey))
            media_size = desc.get(getattr(da_mod, "kDADiskDescriptionMediaSizeKey", "DAMediaSize"))
            allow_unmounted = bool(vol_path is None and media_size)
            if not active_debouncer.should_emit(devpath, vol_path, allow_unmounted=allow_unmounted):
                return
            vol_name = str(desc.get(da_mod.kDADiskDescriptionVolumeNameKey) or "")
            events.append(
                DiscEvent(
                    event_type="inserted",
                    devpath=devpath,
                    raw_devpath=raw_devpath,
                    mountpoint=vol_path,
                    volume_name=vol_name,
                )
            )
        except Exception:
            logger.exception("Unhandled error in DiskArbitration appeared/changed callback")

    def _on_description_changed(disk_ref: Any, _keys: Any, context: Any) -> None:
        _on_appeared_or_changed(disk_ref, context)

    def _on_disappeared(disk_ref: Any, _context: Any) -> None:
        try:
            desc = da_mod.DADiskCopyDescription(disk_ref)
            bsd_name = _extract_bsd_name(da_mod, disk_ref, desc)
            if not bsd_name:
                return
            if desc:
                if not _is_optical_disk(da_mod, disk_ref, desc):
                    return
            elif bsd_name not in seen_optical_bsds:
                return
            seen_optical_bsds.discard(bsd_name)
            devpath, raw_devpath = _bsd_to_devpaths(bsd_name)
            active_debouncer.clear(devpath)
            events.append(DiscEvent(event_type="removed", devpath=devpath, raw_devpath=raw_devpath))
        except Exception:
            logger.exception("Unhandled error in DiskArbitration disappeared callback")

    return (
        _wrap_da_callback(da_mod.DARegisterDiskAppearedCallback, _on_appeared_or_changed),
        _wrap_da_callback(da_mod.DARegisterDiskDescriptionChangedCallback, _on_description_changed),
        _wrap_da_callback(da_mod.DARegisterDiskDisappearedCallback, _on_disappeared),
    )


def watch_drives_diskarbitration(
    stop_event: threading.Event,
    debouncer: Optional[DiscEventDebouncer] = None,
) -> Iterator[DiscEvent]:
    """Yield optical disc events using macOS DiskArbitration callbacks."""
    import CoreFoundation as CF  # type: ignore[import-not-found]
    import DiskArbitration as DA  # type: ignore[import-not-found]

    if stop_event.is_set():
        return

    active_debouncer = debouncer or DiscEventDebouncer()
    events: deque[DiscEvent] = deque()
    on_appeared, on_changed, on_disappeared = _build_da_callbacks(DA, active_debouncer, events)

    session = DA.DASessionCreate(CF.kCFAllocatorDefault)
    if session is None:
        raise RuntimeError("Failed to create DiskArbitration session")
    runloop = CF.CFRunLoopGetCurrent()
    scheduled = False
    registered: list[Any] = []

    try:
        DA.DASessionScheduleWithRunLoop(session, runloop, CF.kCFRunLoopDefaultMode)
        scheduled = True
        DA.DARegisterDiskAppearedCallback(session, None, on_appeared, None)
        registered.append(on_appeared)
        DA.DARegisterDiskDescriptionChangedCallback(session, None, None, on_changed, None)
        registered.append(on_changed)
        DA.DARegisterDiskDisappearedCallback(session, None, on_disappeared, None)
        registered.append(on_disappeared)

        while not stop_event.is_set():
            CF.CFRunLoopRunInMode(CF.kCFRunLoopDefaultMode, 0.5, False)
            while events:
                yield events.popleft()
    finally:
        _cleanup_da_session(DA, session, runloop, scheduled, registered)


def watch_drives_polling(
    stop_event: threading.Event,
    interval: float = 2.0,
    platform: Any = None,
) -> Iterator[DiscEvent]:
    """Yield optical disc events by polling platform drive/tray status."""
    if platform is not None:
        plat = platform
    elif sys.platform == "darwin":
        plat = MacOSPlatform()
    else:
        from arm.os_platform import get_platform

        plat = get_platform()
    prev_present: dict[str, bool] = {}

    while not stop_event.is_set():
        drives = plat.list_optical_drives()
        seen_devs: set[str] = set()
        for drive in drives:
            if not drive.devpath.startswith("/dev/"):
                continue
            seen_devs.add(drive.devpath)
            has_disc = plat.get_tray_status(drive.devpath) == CDS.DISC_OK
            was_present = prev_present.get(drive.devpath, False)
            if has_disc and not was_present:
                disc = plat.probe_disc(drive.devpath)
                yield DiscEvent(
                    event_type="inserted",
                    devpath=drive.devpath,
                    raw_devpath=drive.raw_devpath,
                    mountpoint=disc.mountpoint,
                    volume_name=disc.label,
                )
            elif not has_disc and was_present:
                yield DiscEvent(
                    event_type="removed",
                    devpath=drive.devpath,
                    raw_devpath=drive.raw_devpath,
                )
            prev_present[drive.devpath] = has_disc

        for old_dev in list(prev_present):
            if old_dev not in seen_devs and prev_present.pop(old_dev, False):
                yield DiscEvent(event_type="removed", devpath=old_dev, raw_devpath="")

        if stop_event.wait(interval):
            break
