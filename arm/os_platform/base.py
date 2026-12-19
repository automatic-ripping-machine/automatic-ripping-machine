"""Platform abstraction contract and shared data models."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import ContextManager, Iterator, Optional, Protocol, runtime_checkable


class CDS(IntEnum):
    """Optical drive tray and disc status codes (matching Linux cdrom.h)."""

    NO_INFO = 0
    NO_DISC = 1
    TRAY_OPEN = 2
    DRIVE_NOT_READY = 3
    DISC_OK = 4


@dataclass
class OpticalDriveInfo:
    """Metadata and capabilities for an attached optical drive."""

    devpath: str
    raw_devpath: str = ""
    mountpoint: Optional[str] = None
    maker: str = ""
    model: str = ""
    serial: str = ""
    connection: str = ""
    read_cd: bool = False
    read_dvd: bool = False
    read_bd: bool = False
    firmware: str = ""
    location: str = ""
    mdisc: Optional[int] = None
    serial_id: str = ""


@dataclass
class DiscInfo:
    """Probed optical disc properties."""

    devpath: str
    raw_devpath: str = ""
    mountpoint: Optional[str] = None
    label: str = ""
    disctype: str = "unknown"
    fs_type: str = ""
    media_type: str = ""


@dataclass
class HwEncoderCapabilities:
    """Available hardware video encoder capabilities."""

    nvenc: bool = False
    qsv: bool = False
    vcn: bool = False
    vt_h264: bool = False
    vt_h265: bool = False
    vt_h265_10bit: bool = False


@dataclass
class DiscEvent:
    """Drive or disc hotplug/state-change event."""

    event_type: str
    devpath: str
    raw_devpath: str = ""
    mountpoint: Optional[str] = None
    volume_name: str = ""


@runtime_checkable
class PlatformBackend(Protocol):
    """OS-specific backend contract for optical drive and media operations."""

    def list_optical_drives(self) -> list[OpticalDriveInfo]:
        """Discover currently attached optical drives."""
        ...

    def get_tray_status(self, devpath: str) -> CDS:
        """Return current tray/disc status for a drive."""
        ...

    def probe_disc(self, devpath: str) -> DiscInfo:
        """Probe inserted disc type, label, and filesystem metadata."""
        ...

    def ensure_mounted(self, devpath: str) -> Optional[Path]:
        """Return mountpoint for devpath, mounting the disc if needed."""
        ...

    def unmount_for_raw_access(self, devpath: str, force: bool = False) -> None:
        """Unmount filesystem without ejecting so raw device access succeeds."""
        ...

    def eject(self, devpath: str, mode: str = "eject") -> bool:
        """Control the optical drive tray ('eject', 'close', or 'toggle')."""
        ...

    def resolve_makemkv_binary(self) -> Optional[Path]:
        """Locate the makemkvcon executable on this platform, if installed."""
        ...

    def resolve_makemkv_disc_arg(self, devpath: str) -> str:
        """Map a drive device path to MakeMKV's disc:<n> or dev:<path> argument."""
        ...

    def makemkv_settings_path(self) -> Path:
        """Return the platform path to MakeMKV's settings.conf."""
        ...

    def detect_hw_encoders(self, handbrake_cli: str, ffmpeg_cli: str) -> HwEncoderCapabilities:
        """Probe HandBrakeCLI and ffmpeg for supported hardware encoders."""
        ...

    def inhibit_sleep(self, reason: str) -> ContextManager[None]:
        """Context manager preventing system idle sleep while active."""
        ...

    def syslog_address(self) -> Optional[str]:
        """Return local syslog socket path if applicable on this platform."""
        ...

    def watch_drives(self, stop_event: threading.Event) -> Iterator[DiscEvent]:
        """Yield drive/disc events until stop_event is set."""
        ...
