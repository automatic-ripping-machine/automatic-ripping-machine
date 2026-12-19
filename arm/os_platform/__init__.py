"""Platform abstraction package and backend factory."""

from __future__ import annotations

import sys

from arm.os_platform.base import (
    CDS,
    DiscEvent,
    DiscInfo,
    HwEncoderCapabilities,
    OpticalDriveInfo,
    PlatformBackend,
)

__all__ = [
    "CDS",
    "DiscEvent",
    "DiscInfo",
    "HwEncoderCapabilities",
    "OpticalDriveInfo",
    "PlatformBackend",
    "get_platform",
]


def get_platform(platform_name: str | None = None) -> PlatformBackend:
    """Return the PlatformBackend implementation for the current or specified OS."""
    target = (sys.platform if platform_name is None else platform_name).lower()
    if target.startswith("linux"):
        from arm.os_platform.linux import LinuxPlatform

        return LinuxPlatform()
    if target == "darwin":
        from arm.os_platform.macos import MacOSPlatform

        return MacOSPlatform()
    raise NotImplementedError(f"Unsupported platform: {target!r}")
