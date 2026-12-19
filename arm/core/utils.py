"""Standalone core utilities for ARM (no Flask/arm.ui dependency)."""
from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import re
import socket
import sys
from typing import Any

import psutil

logger = logging.getLogger(__name__)


def get_local_ip() -> str:
    """Return the primary non-loopback IPv4 address using stdlib sockets, or '127.0.0.1'."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((socket.inet_ntoa(bytes((192, 0, 2, 1))), 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def clean_for_filename(string: str) -> str:
    """Clean up a string for safe use in a filename."""
    string = (string or "").replace("\x00", "")
    string = re.sub(r"\[(.*?)]", "", string)
    string = re.sub(r"\s+", "-", string)
    string = string.replace(" : ", " - ")
    string = string.replace(":", "-")
    string = string.replace("&", "and")
    string = string.replace("\\", " - ")
    string = string.replace(" ", " - ")
    string = string.strip()
    cleaned = re.sub(r"[^\w.() -]", "", string)
    if not cleaned or not cleaned.strip(". "):
        return ""
    return cleaned


_UNSAFE_PATH_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_path_component(value: str, fallback: str = "unnamed", max_bytes: int = 200) -> str:
    """Return a single filesystem-safe path component, bounded in UTF-8 bytes."""
    cleaned = _UNSAFE_PATH_CHARS_RE.sub("_", (value or "").replace("\x00", "").strip()).strip(". ")
    if not cleaned:
        return fallback
    encoded = cleaned.encode("utf-8")
    if len(encoded) > max_bytes:
        cleaned = encoded[:max_bytes].decode("utf-8", errors="ignore").strip(". ")
    return cleaned or fallback


def ensure_within_dir(base_dir: str | os.PathLike[str], target: str | os.PathLike[str]) -> str:
    """Verify ``target`` resolves inside ``base_dir`` and return its realpath."""
    base_real = os.path.realpath(os.fspath(base_dir))
    target_real = os.path.realpath(os.fspath(target))
    if os.path.commonpath([base_real, target_real]) != base_real:
        raise ValueError(f"Path escapes base directory: {target_real} not inside {base_real}")
    return target_real


def terminate_process_tree(pid: int | None, timeout: float = 5.0) -> None:
    """Terminate the process for ``pid`` and all of its recursive children."""
    if pid is None:
        logger.warning("PID not found for job.")
        return
    try:
        job_process = psutil.Process(pid)
        # Collect children before the parent dies so they don't get re-parented
        processes = job_process.children(recursive=True) + [job_process]
        for process in processes:
            with contextlib.suppress(psutil.NoSuchProcess):
                process.terminate()
        _, alive = psutil.wait_procs(processes, timeout=timeout)
        for process in alive:
            logger.warning("Process %s did not exit after SIGTERM, killing it.", process.pid)
            with contextlib.suppress(psutil.NoSuchProcess):
                process.kill()
    except psutil.NoSuchProcess:
        logger.warning("Process id %s was not found. Job has already been terminated.", pid)
    except psutil.AccessDenied as err:
        message = f"Access denied abandoning job: {pid}!"
        logger.error(message)
        raise ValueError(message) from err
    else:
        logger.debug("Job with PID %s was terminated.", pid)


def _macos_foundation_volume_space(path: str) -> tuple[int, int] | None:
    """Query macOS Foundation for (total_bytes, important_available_bytes) including APFS purgeable space."""
    try:
        from Foundation import (
            NSURL,
            NSURLVolumeAvailableCapacityForImportantUsageKey,
            NSURLVolumeTotalCapacityKey,
        )
    except ImportError:
        return None

    url = NSURL.fileURLWithPath_(os.path.abspath(path))
    ok_total, total, _ = url.getResourceValue_forKey_error_(None, NSURLVolumeTotalCapacityKey, None)
    ok_avail, avail, _ = url.getResourceValue_forKey_error_(
        None, NSURLVolumeAvailableCapacityForImportantUsageKey, None
    )
    if not (ok_total and ok_avail) or total is None or avail is None:
        return None
    total_int = int(total)
    avail_int = int(avail)
    if total_int <= 0 or avail_int <= 0:
        return None
    return total_int, avail_int


def get_volume_space(path: str | os.PathLike[str]) -> tuple[int, int, float]:
    """Return ``(total_bytes, available_bytes, used_percent)`` for ``path``."""
    target = os.fspath(path)
    usage = psutil.disk_usage(target)
    if sys.platform == "darwin":
        mac_space = _macos_foundation_volume_space(target)
        if mac_space is not None:
            total_bytes, important_avail = mac_space
            avail_bytes = min(total_bytes, max(important_avail, int(usage.free)))
            used_bytes = max(0, total_bytes - avail_bytes)
            percent = round((used_bytes / total_bytes) * 100.0, 1) if total_bytes > 0 else 0.0
            return total_bytes, avail_bytes, percent
    return int(usage.total), int(usage.free), float(usage.percent)


_MACOS_CPU_TEMP_MARKERS = ("tdie", "pacc mtr", "eacc mtr", "soc mtr")


def _is_macos_cpu_temp_sensor(name: str) -> bool:
    """Return True if an IOHID thermal sensor product name represents a CPU/SoC die."""
    lower = name.lower()
    return any(marker in lower for marker in _MACOS_CPU_TEMP_MARKERS)


_IOKIT_THERMAL_LIBS: tuple | None = None


def _load_iokit_thermal_libs():
    """Load and cache IOKit and CoreFoundation ctypes bindings for HID thermal sensors."""
    global _IOKIT_THERMAL_LIBS
    if _IOKIT_THERMAL_LIBS is not None:
        return _IOKIT_THERMAL_LIBS

    iokit = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
    cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
    cf.CFGetTypeID.restype = ctypes.c_ulong
    cf.CFStringGetTypeID.argtypes = []
    cf.CFStringGetTypeID.restype = ctypes.c_ulong
    cf.CFNumberCreate.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
    cf.CFNumberCreate.restype = ctypes.c_void_p
    cf.CFDictionaryCreate.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    cf.CFDictionaryCreate.restype = ctypes.c_void_p
    cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
    cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
    cf.CFRelease.argtypes = [ctypes.c_void_p]

    iokit.IOHIDEventSystemClientCreate.argtypes = [ctypes.c_void_p]
    iokit.IOHIDEventSystemClientCreate.restype = ctypes.c_void_p
    iokit.IOHIDEventSystemClientSetMatching.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    iokit.IOHIDEventSystemClientCopyServices.argtypes = [ctypes.c_void_p]
    iokit.IOHIDEventSystemClientCopyServices.restype = ctypes.c_void_p
    iokit.IOHIDServiceClientCopyProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    iokit.IOHIDServiceClientCopyProperty.restype = ctypes.c_void_p
    iokit.IOHIDServiceClientCopyEvent.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_int32, ctypes.c_int64]
    iokit.IOHIDServiceClientCopyEvent.restype = ctypes.c_void_p
    iokit.IOHIDEventGetFloatValue.argtypes = [ctypes.c_void_p, ctypes.c_int32]
    iokit.IOHIDEventGetFloatValue.restype = ctypes.c_double
    _IOKIT_THERMAL_LIBS = (iokit, cf)
    return _IOKIT_THERMAL_LIBS


def _read_hid_sensor_temp(iokit, cf, svc: int, prod_key: int, utf8_enc: int) -> tuple[str, float | None]:
    """Read (product_name, temperature_celsius) from a single IOHIDServiceClient."""
    buf = ctypes.create_string_buffer(256)
    name = ""
    prop = iokit.IOHIDServiceClientCopyProperty(svc, prod_key)
    if prop:
        try:
            if cf.CFGetTypeID(prop) == cf.CFStringGetTypeID() and cf.CFStringGetCString(prop, buf, 256, utf8_enc):
                name = buf.value.decode("utf-8", errors="replace")
        finally:
            cf.CFRelease(prop)

    ev = iokit.IOHIDServiceClientCopyEvent(svc, 15, 0, 0)
    if not ev:
        return name, None
    try:
        temp = float(iokit.IOHIDEventGetFloatValue(ev, 15 << 16))
    finally:
        cf.CFRelease(ev)
    return name, temp


def _create_hid_matching(cf: Any, utf8_enc: int) -> tuple[Any, Any, list[int]] | None:
    """Create IOKit HID matching dictionary and Product key for Apple Silicon thermal sensors."""
    sint32_type = 3
    k1 = cf.CFStringCreateWithCString(None, b"PrimaryUsagePage", utf8_enc)
    k2 = cf.CFStringCreateWithCString(None, b"PrimaryUsage", utf8_enc)
    v1 = cf.CFNumberCreate(None, sint32_type, ctypes.byref(ctypes.c_int32(0xFF00)))
    v2 = cf.CFNumberCreate(None, sint32_type, ctypes.byref(ctypes.c_int32(5)))
    prod_key = cf.CFStringCreateWithCString(None, b"Product", utf8_enc)
    cf_refs = [ref for ref in (k1, k2, v1, v2, prod_key) if ref]
    if not all((k1, k2, v1, v2, prod_key)):
        _release_cf_refs(cf, None, None, cf_refs)
        return None
    keys = (ctypes.c_void_p * 2)(k1, k2)
    vals = (ctypes.c_void_p * 2)(v1, v2)
    matching = cf.CFDictionaryCreate(
        None, keys, vals, 2, cf.kCFTypeDictionaryKeyCallBacks, cf.kCFTypeDictionaryValueCallBacks
    )
    if matching:
        cf_refs.append(matching)
    return matching, prod_key, cf_refs


def _release_cf_refs(cf: Any, services: Any, client: Any, cf_refs: list[int]) -> None:
    """Release CoreFoundation objects created during IOKit HID queries."""
    if services:
        cf.CFRelease(services)
    if client:
        cf.CFRelease(client)
    for ref in cf_refs:
        cf.CFRelease(ref)


def get_macos_cpu_temp() -> float | None:
    """Return average Apple Silicon CPU/SoC die temperature in Celsius via IOKit HID, or None."""
    if sys.platform != "darwin":
        return None
    utf8_enc = 0x08000100
    cf_refs: list[int] = []
    client = None
    services = None
    cf = None
    try:
        iokit, cf = _load_iokit_thermal_libs()
        created = _create_hid_matching(cf, utf8_enc)
        if created is None:
            return None
        matching, prod_key, cf_refs = created
        client = iokit.IOHIDEventSystemClientCreate(None)
        if not client:
            return None
        if matching:
            iokit.IOHIDEventSystemClientSetMatching(client, matching)
        services = iokit.IOHIDEventSystemClientCopyServices(client)
        if not services:
            return None

        readings: list[float] = []
        for idx in range(cf.CFArrayGetCount(services)):
            svc = cf.CFArrayGetValueAtIndex(services, idx)
            name, temp = _read_hid_sensor_temp(iokit, cf, svc, prod_key, utf8_enc)
            if temp is not None and _is_macos_cpu_temp_sensor(name) and 1.0 < temp < 130.0:
                readings.append(temp)
        return round(sum(readings) / len(readings), 1) if readings else None
    except (OSError, AttributeError, ValueError, TypeError):
        return None
    finally:
        if cf is not None:
            _release_cf_refs(cf, services, client, cf_refs)
