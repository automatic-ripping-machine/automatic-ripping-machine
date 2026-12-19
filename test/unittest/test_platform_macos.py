from __future__ import annotations

import os
import plistlib
import subprocess
import threading
from pathlib import Path

import pytest


def test_macos_implements_platform_backend_protocol():
    from arm.os_platform.base import PlatformBackend
    from arm.os_platform.macos import MacOSPlatform

    assert isinstance(MacOSPlatform(), PlatformBackend)


def test_macos_normalize_device_paths_and_syslog():
    from arm.os_platform.macos import MacOSPlatform, normalize_device_path

    assert normalize_device_path("disk2") == ("/dev/disk2", "/dev/rdisk2")
    assert normalize_device_path("/dev/disk2") == ("/dev/disk2", "/dev/rdisk2")
    assert normalize_device_path("/dev/rdisk3") == ("/dev/disk3", "/dev/rdisk3")
    assert normalize_device_path("disk4s1") == ("/dev/disk4s1", "/dev/rdisk4s1")
    assert MacOSPlatform().syslog_address() is None


def test_macos_normalize_volume_path_via_diskutil(monkeypatch):
    from arm.os_platform.macos import normalize_device_path

    plist_bytes = plistlib.dumps({"DeviceIdentifier": "disk5", "DeviceNode": "/dev/disk5"})

    def fake_run(cmd, **kw):
        assert cmd == ["diskutil", "info", "-plist", "/Volumes/MY_MOVIE"]
        return type("R", (), {"returncode": 0, "stdout": plist_bytes})()

    monkeypatch.setattr("subprocess.run", fake_run)
    assert normalize_device_path("/Volumes/MY_MOVIE") == ("/dev/disk5", "/dev/rdisk5")


def test_macos_normalize_invalid_path_raises(monkeypatch):
    from arm.os_platform.macos import normalize_device_path

    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: type("R", (), {"returncode": 1, "stdout": b""})(),
    )
    with pytest.raises(ValueError):
        normalize_device_path("/Volumes/NONEXISTENT")
    with pytest.raises(ValueError):
        normalize_device_path("")


def test_macos_list_optical_drives_parses_ioreg_and_diskutil(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    bd_ioreg = plistlib.dumps(
        [
            {
                "IORegistryEntryName": "BD-RE WH16NS40",
                "Device Characteristics": {
                    "Vendor Name": "HL-DT-ST",
                    "Product Name": "BD-RE WH16NS40",
                    "Product Revision Level": "1.05",
                    "Serial Number": "ABC123",
                },
                "Protocol Characteristics": {
                    "Physical Interconnect": "USB",
                    "Physical Interconnect Location": "External",
                },
                "IORegistryEntryChildren": [
                    {
                        "IORegistryEntryName": "IOMedia",
                        "BSD Name": "disk2",
                        "Whole": True,
                    }
                ],
            }
        ]
    )
    empty_plist = plistlib.dumps([])
    diskutil_info = plistlib.dumps(
        {
            "DeviceIdentifier": "disk2",
            "MountPoint": "/Volumes/BLURAY_DISC",
            "BusProtocol": "USB",
        }
    )

    def fake_run(cmd, **kw):
        if cmd[:4] == ["ioreg", "-r", "-l", "-c"]:
            cls_name = cmd[4]
            if cls_name == "IOBDBlockStorageDevice":
                return type("R", (), {"returncode": 0, "stdout": bd_ioreg})()
            return type("R", (), {"returncode": 0, "stdout": empty_plist})()
        if cmd[:3] == ["diskutil", "info", "-plist"]:
            return type("R", (), {"returncode": 0, "stdout": diskutil_info})()
        return type("R", (), {"returncode": 1, "stdout": b""})()

    monkeypatch.setattr("subprocess.run", fake_run)
    drives = MacOSPlatform().list_optical_drives()
    assert len(drives) == 1
    drive = drives[0]
    assert drive.devpath == "/dev/disk2"
    assert drive.raw_devpath == "/dev/rdisk2"
    assert drive.mountpoint == "/Volumes/BLURAY_DISC"
    assert drive.maker == "HL-DT-ST"
    assert drive.model == "BD-RE WH16NS40"
    assert drive.firmware == "1.05"
    assert drive.serial == "ABC123"
    assert drive.connection == "USB"
    assert drive.location == "External"
    assert drive.read_cd is True
    assert drive.read_dvd is True
    assert drive.read_bd is True


def test_macos_get_tray_status(monkeypatch):
    from arm.os_platform.base import CDS
    from arm.os_platform.macos import MacOSPlatform

    # Case 1: OpticalMediaType present in diskutil -> DISC_OK
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: type(
            "R",
            (),
            {
                "returncode": 0,
                "stdout": plistlib.dumps({"OpticalMediaType": "DVD-ROM"}),
            },
        )(),
    )
    assert MacOSPlatform().get_tray_status("/dev/disk2") == CDS.DISC_OK

    # Case 2: No media in diskutil, drutil reports Tray Open -> TRAY_OPEN
    def fake_tray_open(cmd, **kw):
        if cmd[0] == "diskutil":
            return type("R", (), {"returncode": 0, "stdout": plistlib.dumps({})})()
        return type("R", (), {"returncode": 0, "stdout": " Vendor   Product\n HL-DT-ST BD-RE  Tray Open\n"})()

    monkeypatch.setattr("subprocess.run", fake_tray_open)
    assert MacOSPlatform().get_tray_status("/dev/disk2") == CDS.TRAY_OPEN

    # Case 3: drutil reports No Media Inserted -> NO_DISC
    def fake_no_disc(cmd, **kw):
        if cmd[0] == "diskutil":
            return type("R", (), {"returncode": 1, "stdout": b""})()
        return type("R", (), {"returncode": 0, "stdout": " Type: No Media Inserted\n"})()

    monkeypatch.setattr("subprocess.run", fake_no_disc)
    assert MacOSPlatform().get_tray_status("/dev/disk2") == CDS.NO_DISC


def test_macos_probe_disc_bluray_dvd_and_music(monkeypatch, tmp_path):
    from arm.os_platform.macos import MacOSPlatform

    # Blu-ray with BDMV
    bd_mount = tmp_path / "BLURAY"
    (bd_mount / "BDMV").mkdir(parents=True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: type(
            "R",
            (),
            {
                "returncode": 0,
                "stdout": plistlib.dumps(
                    {
                        "VolumeName": "MY_BLURAY",
                        "FilesystemType": "udf",
                        "MountPoint": str(bd_mount),
                        "OpticalMediaType": "BD-ROM",
                    }
                ),
            },
        )(),
    )
    bd_info = MacOSPlatform().probe_disc("/dev/disk2")
    assert bd_info.devpath == "/dev/disk2"
    assert bd_info.raw_devpath == "/dev/rdisk2"
    assert bd_info.label == "MY_BLURAY"
    assert bd_info.disctype == "bluray"
    assert bd_info.fs_type == "udf"
    assert bd_info.media_type == "BD-ROM"
    assert bd_info.mountpoint == str(bd_mount)

    # DVD with VIDEO_TS (and empty AUDIO_TS)
    dvd_mount = tmp_path / "DVD"
    (dvd_mount / "VIDEO_TS").mkdir(parents=True)
    (dvd_mount / "AUDIO_TS").mkdir(parents=True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: type(
            "R",
            (),
            {
                "returncode": 0,
                "stdout": plistlib.dumps(
                    {
                        "VolumeName": "MY_DVD",
                        "FilesystemType": "udf",
                        "MountPoint": str(dvd_mount),
                        "OpticalMediaType": "DVD-ROM",
                    }
                ),
            },
        )(),
    )
    dvd_info = MacOSPlatform().probe_disc("disk2")
    assert dvd_info.disctype == "dvd"

    # Audio CD via cddafs
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: type(
            "R",
            (),
            {
                "returncode": 0,
                "stdout": plistlib.dumps(
                    {
                        "VolumeName": "Audio CD",
                        "FilesystemType": "cddafs",
                        "MountPoint": "/Volumes/Audio CD",
                        "OpticalMediaType": "CD-ROM",
                    }
                ),
            },
        )(),
    )
    cd_info = MacOSPlatform().probe_disc("/dev/rdisk2")
    assert cd_info.disctype == "music"


def test_macos_ensure_mounted(monkeypatch, tmp_path):
    from arm.os_platform.macos import MacOSPlatform

    mount_dir = tmp_path / "DISC"
    mount_dir.mkdir()
    calls = []
    responses = [
        plistlib.dumps({"MountPoint": ""}),
        b"",
        plistlib.dumps({"MountPoint": str(mount_dir)}),
    ]

    def fake_run(cmd, **kw):
        calls.append(cmd)
        stdout = responses.pop(0)
        return type("R", (), {"returncode": 0, "stdout": stdout})()

    monkeypatch.setattr("subprocess.run", fake_run)
    result = MacOSPlatform().ensure_mounted("/dev/rdisk2")
    assert result == mount_dir
    assert calls == [
        ["diskutil", "info", "-plist", "/dev/disk2"],
        ["diskutil", "mountDisk", "/dev/disk2"],
        ["diskutil", "info", "-plist", "/dev/disk2"],
    ]


def test_macos_unmount_uses_unmountdisk_not_eject(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    calls = []
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: calls.append(cmd) or type("R", (), {"returncode": 0})(),
    )
    MacOSPlatform().unmount_for_raw_access("/dev/disk2", force=True)
    assert calls == [["diskutil", "unmountDisk", "force", "/dev/disk2"]]

    calls.clear()
    MacOSPlatform().unmount_for_raw_access("/dev/rdisk2", force=False)
    assert calls == [["diskutil", "unmountDisk", "/dev/disk2"]]


def test_macos_eject_modes(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    calls = []
    monkeypatch.setattr("arm.os_platform.macos._resolve_drutil_index", lambda _dev: None)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: calls.append(cmd) or type("R", (), {"returncode": 0, "stdout": b""})(),
    )
    platform = MacOSPlatform()
    assert platform.eject("/dev/rdisk2", mode="eject") is True
    assert platform.eject("/dev/disk2", mode="close") is True
    assert calls == [
        ["diskutil", "eject", "/dev/disk2"],
        ["drutil", "tray", "close"],
    ]

    with pytest.raises(ValueError):
        platform.eject("/dev/disk2", mode="invalid")


def test_macos_makemkv_paths(monkeypatch, tmp_path):
    from arm.os_platform.macos import MacOSPlatform

    platform = MacOSPlatform()
    assert platform.makemkv_settings_path() == Path.home() / "Library" / "MakeMKV" / "settings.conf"

    app_bin = Path("/Applications/MakeMKV.app/Contents/MacOS/makemkvcon")
    monkeypatch.setattr(Path, "is_file", lambda self: self == app_bin)
    assert platform.resolve_makemkv_binary() == app_bin

    monkeypatch.setattr(Path, "is_file", lambda self: False)
    fake_cli = tmp_path / "makemkvcon"
    monkeypatch.setattr("shutil.which", lambda name: str(fake_cli) if name == "makemkvcon" else None)
    assert platform.resolve_makemkv_binary() == fake_cli


def test_macos_inhibit_sleep_runs_caffeinate(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    events = []

    class FakeProc:
        def terminate(self):
            events.append("terminate")

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            return 0

        def kill(self):
            events.append("kill")

    def fake_popen(cmd, **kw):
        events.append(("popen", cmd))
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with MacOSPlatform().inhibit_sleep("ripping"):
        events.append("inside")

    assert events[0] == ("popen", ["caffeinate", "-is", "-w", str(os.getpid())])
    assert events[1] == "inside"
    assert events[2] == "terminate"
    assert events[3][0] == "wait"


def test_macos_stubs_behave_safely():
    from arm.os_platform.base import HwEncoderCapabilities
    from arm.os_platform.macos import MacOSPlatform

    platform = MacOSPlatform()
    assert isinstance(platform.detect_hw_encoders("HandBrakeCLI", "ffmpeg"), HwEncoderCapabilities)
    assert isinstance(platform.resolve_makemkv_disc_arg("/dev/disk2"), str)
    stop = threading.Event()
    stop.set()
    assert list(platform.watch_drives(stop)) == []


def test_macos_probe_disc_and_ensure_mounted_check_child_slices(monkeypatch, tmp_path):
    from arm.os_platform.macos import MacOSPlatform

    slice_mount = tmp_path / "HYBRID_CD"
    slice_mount.mkdir()
    whole_info = plistlib.dumps({"OpticalMediaType": "CD-ROM"})
    list_plist = plistlib.dumps(
        {
            "AllDisks": ["disk2", "disk2s1"],
            "AllDisksAndPartitions": [
                {
                    "DeviceIdentifier": "disk2",
                    "Partitions": [{"DeviceIdentifier": "disk2s1"}],
                }
            ],
        }
    )
    slice_info = plistlib.dumps(
        {
            "VolumeName": "Audio CD",
            "FilesystemType": "cddafs",
            "MountPoint": str(slice_mount),
        }
    )

    def fake_run(cmd, **kw):
        if cmd == ["diskutil", "info", "-plist", "/dev/disk2"]:
            return type("R", (), {"returncode": 0, "stdout": whole_info})()
        if cmd == ["diskutil", "list", "-plist", "/dev/disk2"]:
            return type("R", (), {"returncode": 0, "stdout": list_plist})()
        if cmd == ["diskutil", "info", "-plist", "/dev/disk2s1"]:
            return type("R", (), {"returncode": 0, "stdout": slice_info})()
        if cmd == ["diskutil", "mountDisk", "/dev/disk2"]:
            return type("R", (), {"returncode": 0, "stdout": b""})()
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr("subprocess.run", fake_run)
    platform = MacOSPlatform()

    disc = platform.probe_disc("/dev/disk2")
    assert disc.disctype == "music"
    assert disc.fs_type == "cddafs"
    assert disc.label == "Audio CD"
    assert disc.mountpoint == str(slice_mount)

    mounted = platform.ensure_mounted("/dev/disk2")
    assert mounted == slice_mount


def test_macos_list_optical_drives_discovers_empty_tray_via_ioreg_and_drutil(monkeypatch):
    """Empty-tray optical drives without BSD Name are discovered via ioreg + drutil and deduplicated."""
    from arm.os_platform.macos import MacOSPlatform

    bd_services_plist = plistlib.dumps(
        [
            {
                "IORegistryEntryID": 4294971632,
                "IOObjectClass": "IOBDServices",
                "Device Characteristics": {
                    "Vendor Name": "MATSHITA",
                    "Product Name": "BD-MLT UJ272",
                    "Product Revision Level": "1.02",
                    "BD Features": 3,
                    "CD Features": 2047,
                    "DVD Features": 511,
                },
                "IORegistryEntryChildren": [
                    {"IOObjectClass": "IOBDBlockStorageDriver"},
                ],
            }
        ]
    )
    drutil_out = (
        "   Vendor   Product           Rev   Bus       SupportLevel\n"
        "1  MATSHITA BD-MLT UJ272      1.02  USB       Unsupported\n"
    )

    def fake_run(cmd, **kw):
        if cmd[:4] == ["ioreg", "-r", "-l", "-c"]:
            return type("R", (), {"returncode": 0, "stdout": bd_services_plist})()
        if cmd == ["drutil", "list"]:
            return type("R", (), {"returncode": 0, "stdout": drutil_out})()
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr("subprocess.run", fake_run)
    drives = MacOSPlatform().list_optical_drives()
    assert len(drives) == 1
    drive = drives[0]
    assert drive.devpath == "drutil:1"
    assert drive.raw_devpath == ""
    assert drive.maker == "MATSHITA"
    assert drive.model == "BD-MLT UJ272"
    assert drive.firmware == "1.02"
    assert drive.connection == "USB"
    assert drive.serial_id == "MATSHITA_BD-MLT UJ272"
    assert (drive.read_cd, drive.read_dvd, drive.read_bd) == (True, True, True)


def test_macos_empty_tray_status_and_eject_use_drutil_drive_index(monkeypatch):
    """get_tray_status and eject use `drutil -drive <idx>` for empty-tray placeholders."""
    from arm.os_platform.base import CDS
    from arm.os_platform.macos import MacOSPlatform

    cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        cmds.append(cmd)
        if cmd == ["drutil", "-drive", "1", "status"]:
            out = " Vendor   Product\n MATSHITA BD-MLT UJ272\n           No Media Inserted\n"
            return type("R", (), {"returncode": 0, "stdout": out})()
        return type("R", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr("subprocess.run", fake_run)
    plat = MacOSPlatform()
    assert plat.get_tray_status("drutil:1") == CDS.NO_DISC
    assert plat.eject("drutil:1", mode="eject") is True
    assert plat.eject("drutil:1", mode="close") is True
    assert plat.eject("drutil:1", mode="toggle") is True
    assert cmds == [
        ["drutil", "-drive", "1", "status"],
        ["drutil", "-drive", "1", "tray", "open"],
        ["drutil", "-drive", "1", "tray", "close"],
        ["drutil", "-drive", "1", "status"],
        ["drutil", "-drive", "1", "tray", "open"],
    ]
