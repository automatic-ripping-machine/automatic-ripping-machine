"""macOS platform backend implementation."""

from __future__ import annotations

import contextlib
import csv
import logging
import os
import plistlib
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Iterator, Optional

from arm.os_platform.base import (
    CDS,
    DiscEvent,
    DiscInfo,
    HwEncoderCapabilities,
    OpticalDriveInfo,
)

_DISK_DEV_RE = re.compile(r"^(?:/dev/)?r?(disk\d+(?:s\d+)?)$")
_MAKEMKV_FLIST_RE = re.compile(r"^\s*(\d+)\s*:\s*[^,]+,\s*([^,\s]+)")
_DRUTIL_LIST_RE = re.compile(
    r"^\s*(\d+)\s+(.+?)\s{2,}(\S+)\s+(USB|FireWire|ATAPI|SATA|SAS|Thunderbolt|PCI|SCSI|Unknown)\s+(.+?)\s*$"
)
_MAKEMKV_APP_BIN = Path("/Applications/MakeMKV.app/Contents/MacOS/makemkvcon")
_IOREG_CLASSES: tuple[tuple[str, tuple[bool, bool, bool]], ...] = (
    ("IOBDBlockStorageDevice", (True, True, True)),
    ("IODVDBlockStorageDevice", (True, True, False)),
    ("IOCDBlockStorageDevice", (True, False, False)),
)


def _run_plist(cmd: list[str]) -> Any:
    """Run a command returning XML plist output and parse it, or return None."""
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as err:
        logging.debug("Command %s failed: %s", cmd, err)
        return None

    if getattr(res, "returncode", 1) != 0:
        return None
    stdout = getattr(res, "stdout", b"")
    if not stdout:
        return None
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8")
    try:
        return plistlib.loads(stdout)
    except (plistlib.InvalidFileException, ValueError) as err:
        logging.debug("Failed to parse plist from %s: %s", cmd, err)
        return None


def _diskutil_info(target: str) -> dict[str, Any]:
    """Return parsed `diskutil info -plist` dictionary for target, or {}."""
    data = _run_plist(["diskutil", "info", "-plist", target])
    return data if isinstance(data, dict) else {}


def _diskutil_list_slices(block_dev: str) -> list[str]:
    """Return child partition/slice device nodes (e.g. ``/dev/disk2s1``) for ``block_dev``."""
    data = _run_plist(["diskutil", "list", "-plist", block_dev])
    if not isinstance(data, dict):
        return []
    whole_ident = block_dev.rsplit("/", 1)[-1]
    seen: set[str] = set()
    slices: list[str] = []

    def _add(ident: Any) -> None:
        if isinstance(ident, str) and ident and ident != whole_ident and ident not in seen:
            seen.add(ident)
            slices.append(f"/dev/{ident}")

    for disk_entry in data.get("AllDisksAndPartitions") or ():
        if not isinstance(disk_entry, dict):
            continue
        for key in ("Partitions", "APFSVolumes"):
            for part in disk_entry.get(key) or ():
                if isinstance(part, dict):
                    _add(part.get("DeviceIdentifier"))

    for ident in data.get("AllDisks") or ():
        _add(ident)

    return slices


def normalize_device_path(devpath: str) -> tuple[str, str]:
    """Normalize a macOS disk identifier, device node, or /Volumes path.

    Returns ``(block_dev, raw_dev)``, e.g. ``("/dev/disk2", "/dev/rdisk2")``.
    """
    cleaned = devpath.strip().rstrip("/")
    if not cleaned or cleaned.startswith("-"):
        raise ValueError(f"Invalid macOS device path: {devpath!r}")

    match = _DISK_DEV_RE.match(cleaned)
    if match:
        ident = match.group(1)
        return f"/dev/{ident}", f"/dev/r{ident}"

    info = _diskutil_info(cleaned)
    ident = info.get("DeviceIdentifier")
    if isinstance(ident, str) and ident:
        return f"/dev/{ident}", f"/dev/r{ident}"

    node = info.get("DeviceNode")
    if isinstance(node, str):
        node_match = _DISK_DEV_RE.match(node)
        if node_match:
            ident = node_match.group(1)
            return f"/dev/{ident}", f"/dev/r{ident}"

    raise ValueError(f"Cannot normalize macOS device path: {devpath!r}")


def _find_bsd_name(node: dict[str, Any]) -> Optional[str]:
    """Recursively locate the whole-disk BSD Name in an ioreg subtree."""
    bsd_name = node.get("BSD Name")
    if isinstance(bsd_name, str) and bsd_name:
        if node.get("Whole", True):
            return bsd_name

    for child in node.get("IORegistryEntryChildren", ()):
        if isinstance(child, dict):
            found = _find_bsd_name(child)
            if found:
                return found
    return bsd_name if isinstance(bsd_name, str) and bsd_name else None


def _parse_drutil_list() -> list[dict[str, str]]:
    """Run ``drutil list`` and return parsed drive rows with index, vendor, product, rev, bus."""
    try:
        res = subprocess.run(["drutil", "list"], capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if getattr(res, "returncode", 1) != 0:
        return []
    stdout = getattr(res, "stdout", "") or ""
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")

    entries: list[dict[str, str]] = []
    for line in stdout.splitlines():
        match = _DRUTIL_LIST_RE.match(line)
        if not match:
            continue
        idx, vendor_product, rev, bus, _support = match.groups()
        parts = vendor_product.strip().split(None, 1)
        vendor = parts[0] if parts else ""
        product = parts[1].strip() if len(parts) > 1 else ""
        entries.append(
            {
                "index": idx,
                "vendor": vendor,
                "product": product,
                "rev": rev.strip(),
                "bus": bus.strip(),
            }
        )
    return entries


def _match_drutil_entry(
    drutil_entries: list[dict[str, str]],
    maker: str,
    model: str,
    firmware: str,
    used_indices: set[str],
) -> Optional[dict[str, str]]:
    """Match an unused ``drutil list`` entry by vendor/product (preferring matching revision)."""
    maker_l = maker.lower()
    model_l = model.lower()
    fw_l = firmware.lower()
    candidates = [
        item
        for item in drutil_entries
        if item["index"] not in used_indices
        and item["vendor"].lower() == maker_l
        and item["product"].lower() == model_l
    ]
    if not candidates:
        return None
    chosen = next((c for c in candidates if fw_l and c["rev"].lower() == fw_l), candidates[0])
    used_indices.add(chosen["index"])
    return chosen


def _parse_ioreg_entry(
    entry: dict[str, Any],
    caps: tuple[bool, bool, bool],
    drutil_match: Optional[dict[str, str]] = None,
) -> Optional[tuple[str, OpticalDriveInfo]]:
    """Convert a single ioreg block storage entry to ``(dedup_key, OpticalDriveInfo)``."""
    dev_chars = entry.get("Device Characteristics") or {}
    proto_chars = entry.get("Protocol Characteristics") or {}
    maker = str(dev_chars.get("Vendor Name") or "").strip()
    model = str(dev_chars.get("Product Name") or entry.get("IORegistryEntryName") or "").strip()
    serial = str(dev_chars.get("Serial Number") or "").strip()
    firmware = str(dev_chars.get("Product Revision Level") or "").strip()
    connection = str(proto_chars.get("Physical Interconnect") or "").strip()
    if not connection and drutil_match:
        connection = drutil_match.get("bus", "")
    location = str(proto_chars.get("Physical Interconnect Location") or "").strip()
    serial_id = "_".join(part for part in (maker, model, serial) if part)

    bsd_name = _find_bsd_name(entry)
    if bsd_name:
        block_dev, raw_dev = normalize_device_path(bsd_name)
    elif drutil_match:
        block_dev, raw_dev = f"drutil:{drutil_match['index']}", ""
    elif entry.get("IORegistryEntryID") is not None:
        block_dev, raw_dev = f"ioreg:{entry['IORegistryEntryID']}", ""
    elif serial_id:
        block_dev, raw_dev = f"ioreg:{serial_id}", ""
    else:
        return None

    read_cd, read_dvd, read_bd = caps
    read_cd = read_cd or bool(dev_chars.get("CD Features"))
    read_dvd = read_dvd or bool(dev_chars.get("DVD Features"))
    read_bd = read_bd or bool(dev_chars.get("BD Features"))

    entry_id = entry.get("IORegistryEntryID")
    dedup_key = f"ioreg:{entry_id}" if entry_id is not None else block_dev

    return dedup_key, OpticalDriveInfo(
        devpath=block_dev,
        raw_devpath=raw_dev,
        maker=maker,
        model=model,
        serial=serial,
        connection=connection,
        read_cd=read_cd,
        read_dvd=read_dvd,
        read_bd=read_bd,
        firmware=firmware,
        location=location,
        serial_id=serial_id,
    )


def _classify_mountpoint(mountpoint: Path, media_type: str) -> str:
    """Determine ARM disctype from a mounted optical disc's directory layout."""
    del media_type
    if (mountpoint / "BDMV").is_dir():
        return "bluray"
    if (mountpoint / "VIDEO_TS").is_dir():
        return "dvd"
    if (mountpoint / "HVDVD_TS").is_dir():
        return "dvd"
    audio_ts = mountpoint / "AUDIO_TS"
    try:
        if audio_ts.is_dir() and any(audio_ts.iterdir()):
            return "data"
    except OSError:
        return "data"
    return "data"


def _run_makemkv_probe(cmd: list[str]) -> str:
    """Run a MakeMKV discovery command and return decoded stdout, or '' on failure."""
    try:
        raw = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError) as err:
        logging.debug("MakeMKV probe %s failed: %s", cmd, err)
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _parse_makemkv_drv_output(output: str, targets: set[str]) -> Optional[str]:
    """Extract 'disc:<idx>' from `makemkvcon -r --cache=1 info disc:9999` DRV lines."""
    for line in output.splitlines():
        if not line.startswith("DRV:"):
            continue
        for row in csv.reader([line[4:]]):
            if len(row) >= 7 and row[0].strip().isdigit() and row[6].strip() in targets:
                return f"disc:{int(row[0].strip())}"
    return None


def _parse_makemkv_f_list_output(output: str, targets: set[str]) -> Optional[str]:
    """Extract 'disc:<idx>' from `makemkvcon f --list` output."""
    for line in output.splitlines():
        match = _MAKEMKV_FLIST_RE.match(line)
        if match and match.group(2).strip() in targets:
            return f"disc:{int(match.group(1))}"
    return None


def _probe_encoder_output(cmd: list[str]) -> str:
    """Run an encoder probe command and return decoded output, or '' on failure."""
    try:
        raw = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=15)
    except (OSError, subprocess.SubprocessError) as err:
        logging.debug("Encoder probe %s failed: %s", cmd, err)
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _populate_disc_from_slices(block_dev: str, disc: DiscInfo) -> None:
    """Fill missing DiscInfo fields from child partition/slice nodes."""
    mount_str = disc.mountpoint or ""
    for slice_dev in _diskutil_list_slices(block_dev):
        slice_info = _diskutil_info(slice_dev)
        if not slice_info:
            continue
        if not mount_str and slice_info.get("MountPoint"):
            mount_str = str(slice_info["MountPoint"])
        if not disc.fs_type and slice_info.get("FilesystemType"):
            disc.fs_type = str(slice_info["FilesystemType"])
        if not disc.label and slice_info.get("VolumeName"):
            disc.label = str(slice_info["VolumeName"])
        if not disc.media_type and slice_info.get("OpticalMediaType"):
            disc.media_type = str(slice_info["OpticalMediaType"])
        if mount_str and disc.fs_type:
            break
    disc.mountpoint = mount_str or None


def _drutil_status(drive_idx: Optional[str] = None) -> CDS:
    """Query tray/media status via ``drutil [-drive N] status``."""
    if drive_idx is not None and not str(drive_idx).isdigit():
        return CDS.NO_INFO
    cmd = ["drutil", "-drive", str(drive_idx), "status"] if drive_idx else ["drutil", "status"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return CDS.NO_INFO
    if getattr(res, "returncode", 1) != 0:
        return CDS.NO_INFO

    output = getattr(res, "stdout", "") or ""
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    lower = output.lower()
    if "tray open" in lower:
        return CDS.TRAY_OPEN
    if "no media inserted" in lower:
        return CDS.NO_DISC
    if "busy" in lower or "not ready" in lower:
        return CDS.DRIVE_NOT_READY
    if "type:" in lower:
        return CDS.DISC_OK
    return CDS.NO_INFO


def _resolve_drutil_index(devpath: str) -> Optional[str]:
    """Resolve a ``drutil`` numeric drive index for ``devpath`` when determinable."""
    if devpath.startswith("drutil:"):
        idx = devpath.split(":", 1)[1].strip()
        return idx if idx.isdigit() else None
    entries = _parse_drutil_list()
    if len(entries) == 1:
        return entries[0]["index"]
    if devpath.startswith("/dev/"):
        info = _diskutil_info(devpath)
        media_name = str(info.get("MediaName") or "").lower()
        for entry in entries:
            if entry["product"].lower() in media_name:
                return entry["index"]
    return None


class MacOSPlatform:
    """macOS implementation of PlatformBackend."""

    def list_optical_drives(self) -> list[OpticalDriveInfo]:
        """Discover attached optical drives via ioreg/drutil and enrich with diskutil."""
        by_key: dict[str, OpticalDriveInfo] = {}
        drutil_entries = _parse_drutil_list()
        used_drutil_indices: set[str] = set()

        for ioreg_class, caps in _IOREG_CLASSES:
            entries = _run_plist(["ioreg", "-r", "-l", "-c", ioreg_class, "-a"])
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                entry_id = entry.get("IORegistryEntryID")
                pre_key = f"ioreg:{entry_id}" if entry_id is not None else None
                if pre_key and pre_key in by_key:
                    existing = by_key[pre_key]
                    existing.read_cd = existing.read_cd or caps[0]
                    existing.read_dvd = existing.read_dvd or caps[1]
                    existing.read_bd = existing.read_bd or caps[2]
                    continue

                dev_chars = entry.get("Device Characteristics") or {}
                drutil_match = _match_drutil_entry(
                    drutil_entries,
                    str(dev_chars.get("Vendor Name") or "").strip(),
                    str(dev_chars.get("Product Name") or entry.get("IORegistryEntryName") or "").strip(),
                    str(dev_chars.get("Product Revision Level") or "").strip(),
                    used_drutil_indices,
                )
                parsed = _parse_ioreg_entry(entry, caps, drutil_match=drutil_match)
                if parsed is None:
                    continue
                dedup_key, drive = parsed
                existing = by_key.get(dedup_key)
                if existing is None:
                    by_key[dedup_key] = drive
                else:
                    existing.read_cd = existing.read_cd or drive.read_cd
                    existing.read_dvd = existing.read_dvd or drive.read_dvd
                    existing.read_bd = existing.read_bd or drive.read_bd

        for drive in by_key.values():
            if not drive.devpath.startswith("/dev/"):
                continue
            info = _diskutil_info(drive.devpath)
            if not info:
                continue
            mount = info.get("MountPoint")
            if isinstance(mount, str) and mount:
                drive.mountpoint = mount
            if not drive.connection:
                drive.connection = str(info.get("BusProtocol") or "").strip()

        return list(by_key.values())

    def get_tray_status(self, devpath: str) -> CDS:
        """Query optical drive tray/disc status via diskutil and drutil."""
        if devpath.startswith("drutil:"):
            return _drutil_status(_resolve_drutil_index(devpath))
        if devpath.startswith("ioreg:"):
            return _drutil_status(_resolve_drutil_index(devpath))
        try:
            block_dev, _ = normalize_device_path(devpath)
        except ValueError:
            return CDS.NO_INFO

        info = _diskutil_info(block_dev)
        media_type = str(info.get("OpticalMediaType") or "").strip()
        if media_type and media_type.lower() != "none":
            return CDS.DISC_OK
        if info.get("MountPoint"):
            return CDS.DISC_OK

        return _drutil_status(_resolve_drutil_index(block_dev))

    def probe_disc(self, devpath: str) -> DiscInfo:
        """Probe inserted disc properties via diskutil info and mountpoint layout."""
        try:
            block_dev, raw_dev = normalize_device_path(devpath)
        except ValueError:
            return DiscInfo(devpath=devpath, raw_devpath=devpath)
        disc = DiscInfo(devpath=block_dev, raw_devpath=raw_dev)
        info = _diskutil_info(block_dev)
        if not info:
            return disc

        disc.label = str(info.get("VolumeName") or "")
        disc.fs_type = str(info.get("FilesystemType") or "")
        disc.media_type = str(info.get("OpticalMediaType") or "")
        mount_str = str(info.get("MountPoint") or "")
        disc.mountpoint = mount_str or None

        if not disc.mountpoint or not disc.fs_type:
            _populate_disc_from_slices(block_dev, disc)

        if disc.fs_type.lower() == "cddafs":
            disc.disctype = "music"
        elif disc.mountpoint:
            disc.disctype = _classify_mountpoint(Path(disc.mountpoint), disc.media_type)
        elif "BD" in disc.media_type.upper():
            disc.disctype = "bluray"
        elif "DVD" in disc.media_type.upper():
            disc.disctype = "dvd"
        return disc

    def ensure_mounted(self, devpath: str) -> Optional[Path]:
        """Return existing mountpoint for devpath, or mount via diskutil mountDisk."""
        block_dev, _ = normalize_device_path(devpath)
        info = _diskutil_info(block_dev)
        mount = info.get("MountPoint")
        if isinstance(mount, str) and mount:
            return Path(mount)

        try:
            subprocess.run(["diskutil", "mountDisk", block_dev], capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        info = _diskutil_info(block_dev)
        mount = info.get("MountPoint")
        if isinstance(mount, str) and mount:
            return Path(mount)

        for slice_dev in _diskutil_list_slices(block_dev):
            slice_info = _diskutil_info(slice_dev)
            slice_mount = slice_info.get("MountPoint")
            if isinstance(slice_mount, str) and slice_mount:
                return Path(slice_mount)
            try:
                subprocess.run(["diskutil", "mount", slice_dev], capture_output=True, timeout=30, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
            slice_info = _diskutil_info(slice_dev)
            slice_mount = slice_info.get("MountPoint")
            if isinstance(slice_mount, str) and slice_mount:
                return Path(slice_mount)

        return None

    def unmount_for_raw_access(self, devpath: str, force: bool = False) -> None:
        """Unmount filesystem without ejecting so raw device access succeeds."""
        block_dev, _ = normalize_device_path(devpath)
        cmd = ["diskutil", "unmountDisk", "force", block_dev] if force else ["diskutil", "unmountDisk", block_dev]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
            if getattr(res, "returncode", 0) != 0 and not force:
                res = subprocess.run(
                    ["diskutil", "unmountDisk", "force", block_dev],
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
            if getattr(res, "returncode", 0) != 0:
                logging.warning("diskutil unmountDisk failed for %s", block_dev)
        except (OSError, subprocess.SubprocessError) as err:
            logging.warning("diskutil unmountDisk failed for %s: %s", block_dev, err)

    def eject(self, devpath: str, mode: str = "eject") -> bool:
        """Control the optical drive tray ('eject', 'close', or 'toggle')."""
        if mode not in ("eject", "close", "toggle"):
            raise ValueError(f"Unsupported eject mode: {mode!r}")

        if devpath.startswith(("drutil:", "ioreg:")):
            idx = _resolve_drutil_index(devpath)
            prefix = ["drutil", "-drive", idx, "tray"] if idx else ["drutil", "tray"]
            if mode == "toggle":
                action = "close" if self.get_tray_status(devpath) == CDS.TRAY_OPEN else "open"
            elif mode == "eject":
                action = "open"
            else:
                action = mode
            try:
                res = subprocess.run(prefix + [action], capture_output=True, timeout=30, check=False)
            except (OSError, subprocess.SubprocessError):
                return False
            return getattr(res, "returncode", 1) == 0

        block_dev, _ = normalize_device_path(devpath)
        idx = _resolve_drutil_index(block_dev)
        drutil_prefix = ["drutil", "-drive", idx, "tray"] if idx else ["drutil", "tray"]
        if mode == "eject":
            cmd = ["diskutil", "eject", block_dev]
        elif mode == "close":
            cmd = drutil_prefix + ["close"]
        else:
            status = self.get_tray_status(block_dev)
            cmd = drutil_prefix + (["close"] if status == CDS.TRAY_OPEN else ["eject"])

        try:
            res = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
        return getattr(res, "returncode", 1) == 0

    def resolve_makemkv_binary(self) -> Optional[Path]:
        """Locate makemkvcon in MakeMKV.app or on PATH."""
        if _MAKEMKV_APP_BIN.is_file():
            return _MAKEMKV_APP_BIN
        found = shutil.which("makemkvcon")
        return Path(found) if found else None

    def resolve_makemkv_disc_arg(self, devpath: str) -> str:
        """Map a device path to MakeMKV's disc:<n> argument via makemkvcon, or dev:<raw_dev>."""
        if devpath.startswith("disc:") and devpath[5:].isdigit():
            return devpath
        if devpath.startswith("dev:/dev/"):
            return devpath
        if devpath.startswith(("drutil:", "ioreg:")):
            return ""
        block_dev, raw_dev = normalize_device_path(devpath)
        targets = {raw_dev, block_dev}
        binary = str(self.resolve_makemkv_binary() or "makemkvcon")

        drv_output = _run_makemkv_probe([binary, "-r", "--cache=1", "info", "disc:9999"])
        if drv_output:
            if disc_arg := _parse_makemkv_drv_output(drv_output, targets):
                return disc_arg

        flist_output = _run_makemkv_probe([binary, "f", "--list"])
        if flist_output:
            if disc_arg := _parse_makemkv_f_list_output(flist_output, targets):
                return disc_arg

        return f"dev:{raw_dev}"

    def makemkv_settings_path(self) -> Path:
        """Return ~/Library/MakeMKV/settings.conf."""
        return Path.home() / "Library" / "MakeMKV" / "settings.conf"

    def detect_hw_encoders(self, handbrake_cli: str, ffmpeg_cli: str) -> HwEncoderCapabilities:
        """Probe HandBrakeCLI and ffmpeg for Apple VideoToolbox encoders."""
        caps = HwEncoderCapabilities()
        if handbrake_cli:
            hb_out = _probe_encoder_output([handbrake_cli, "--help"])
            if "vt_h264" in hb_out:
                caps.vt_h264 = True
            if "vt_h265" in hb_out:
                caps.vt_h265 = True
            if "vt_h265_10bit" in hb_out:
                caps.vt_h265_10bit = True
        if ffmpeg_cli:
            ff_out = _probe_encoder_output([ffmpeg_cli, "-encoders"])
            if "h264_videotoolbox" in ff_out:
                caps.vt_h264 = True
            if "hevc_videotoolbox" in ff_out:
                caps.vt_h265 = True
        return caps

    @contextlib.contextmanager
    def inhibit_sleep(self, reason: str) -> Iterator[None]:
        """Prevent macOS idle sleep via caffeinate while the context is active."""
        logging.debug("Inhibiting macOS sleep (%s)", reason)
        proc: Optional[subprocess.Popen[bytes]] = None
        try:
            proc = subprocess.Popen(["caffeinate", "-is", "-w", str(os.getpid())])
        except OSError as err:
            logging.warning("Failed to start caffeinate: %s", err)

        try:
            yield
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def syslog_address(self) -> Optional[str]:
        """Return None on macOS (no /dev/log syslog socket by default)."""
        return None

    def watch_drives(self, stop_event: threading.Event) -> Iterator[DiscEvent]:
        """Yield drive/disc events via DiskArbitration, falling back to polling."""
        from arm.os_platform.macos_watcher import (
            watch_drives_diskarbitration,
            watch_drives_polling,
        )

        try:
            yield from watch_drives_diskarbitration(stop_event)
        except (ImportError, RuntimeError) as err:
            logging.debug("DiskArbitration unavailable (%s); falling back to polling", err)
            yield from watch_drives_polling(stop_event)
