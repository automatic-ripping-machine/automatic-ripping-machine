from __future__ import annotations

import sys
import threading
import types
from contextlib import nullcontext
from dataclasses import fields
from enum import IntEnum
from pathlib import Path
from typing import ContextManager, Iterator, Optional

import pytest


class _DummyBackend:
    def list_optical_drives(self):
        return []

    def get_tray_status(self, devpath: str):
        from arm.os_platform.base import CDS

        return CDS.NO_DISC

    def probe_disc(self, devpath: str):
        from arm.os_platform.base import DiscInfo

        return DiscInfo(devpath=devpath)

    def ensure_mounted(self, devpath: str) -> Optional[Path]:
        return None

    def unmount_for_raw_access(self, devpath: str, force: bool = False) -> None:
        return None

    def eject(self, devpath: str, mode: str = "eject") -> bool:
        return True

    def resolve_makemkv_binary(self) -> Optional[Path]:
        return None

    def resolve_makemkv_disc_arg(self, devpath: str) -> str:
        return devpath

    def makemkv_settings_path(self) -> Path:
        return Path("settings.conf")

    def detect_hw_encoders(self, handbrake_cli: str, ffmpeg_cli: str):
        from arm.os_platform.base import HwEncoderCapabilities

        return HwEncoderCapabilities()

    def inhibit_sleep(self, reason: str) -> ContextManager[None]:
        return nullcontext()

    def syslog_address(self) -> Optional[str]:
        return None

    def watch_drives(self, stop_event: threading.Event) -> Iterator:
        return iter(())


class _IncompleteBackend:
    def list_optical_drives(self):
        return []


def test_cds_int_enum_values():
    from arm.os_platform.base import CDS

    assert issubclass(CDS, IntEnum)
    assert CDS.NO_INFO == 0
    assert CDS.NO_DISC == 1
    assert CDS.TRAY_OPEN == 2
    assert CDS.DRIVE_NOT_READY == 3
    assert CDS.DISC_OK == 4


def test_platform_dataclasses_fields_and_defaults():
    from arm.os_platform.base import (
        DiscEvent,
        DiscInfo,
        HwEncoderCapabilities,
        OpticalDriveInfo,
    )

    assert [f.name for f in fields(OpticalDriveInfo)] == [
        "devpath",
        "raw_devpath",
        "mountpoint",
        "maker",
        "model",
        "serial",
        "connection",
        "read_cd",
        "read_dvd",
        "read_bd",
        "firmware",
        "location",
        "mdisc",
        "serial_id",
    ]
    drive = OpticalDriveInfo(devpath="/dev/disk2", raw_devpath="/dev/rdisk2")
    assert drive.devpath == "/dev/disk2"
    assert drive.raw_devpath == "/dev/rdisk2"
    assert drive.mountpoint is None
    assert drive.read_cd is False
    assert drive.read_dvd is False
    assert drive.read_bd is False
    assert drive.mdisc is None

    assert [f.name for f in fields(DiscInfo)] == [
        "devpath",
        "raw_devpath",
        "mountpoint",
        "label",
        "disctype",
        "fs_type",
        "media_type",
    ]
    disc = DiscInfo(devpath="/dev/disk2")
    assert disc.disctype == "unknown"
    assert disc.mountpoint is None
    assert disc.label == ""

    assert [f.name for f in fields(HwEncoderCapabilities)] == [
        "nvenc",
        "qsv",
        "vcn",
        "vt_h264",
        "vt_h265",
        "vt_h265_10bit",
    ]
    caps = HwEncoderCapabilities()
    assert caps.nvenc is False
    assert caps.qsv is False
    assert caps.vcn is False
    assert caps.vt_h264 is False
    assert caps.vt_h265 is False
    assert caps.vt_h265_10bit is False

    assert [f.name for f in fields(DiscEvent)] == [
        "event_type",
        "devpath",
        "raw_devpath",
        "mountpoint",
        "volume_name",
    ]
    event = DiscEvent(event_type="inserted", devpath="/dev/disk2")
    assert event.event_type == "inserted"
    assert event.devpath == "/dev/disk2"
    assert event.mountpoint is None
    assert event.volume_name == ""


def test_platform_backend_runtime_checkable_protocol():
    from arm.os_platform.base import PlatformBackend

    assert isinstance(_DummyBackend(), PlatformBackend)
    assert not isinstance(_IncompleteBackend(), PlatformBackend)


def test_get_platform_selects_backend_lazily(monkeypatch):
    from arm.os_platform import get_platform
    from arm.os_platform.base import PlatformBackend

    fake_linux = types.ModuleType("arm.os_platform.linux")
    fake_linux.LinuxPlatform = _DummyBackend
    fake_macos = types.ModuleType("arm.os_platform.macos")
    fake_macos.MacOSPlatform = _DummyBackend

    monkeypatch.setitem(sys.modules, "arm.os_platform.linux", fake_linux)
    monkeypatch.setitem(sys.modules, "arm.os_platform.macos", fake_macos)

    linux_backend = get_platform("linux")
    assert isinstance(linux_backend, PlatformBackend)

    darwin_backend = get_platform("darwin")
    assert isinstance(darwin_backend, PlatformBackend)

    monkeypatch.setattr(sys, "platform", "darwin")
    auto_backend = get_platform()
    assert isinstance(auto_backend, PlatformBackend)


def test_get_platform_unsupported_raises_not_implemented(monkeypatch):
    from arm.os_platform import get_platform

    with pytest.raises(NotImplementedError):
        get_platform("win32")

    monkeypatch.setattr(sys, "platform", "freebsd13")
    with pytest.raises(NotImplementedError):
        get_platform()
