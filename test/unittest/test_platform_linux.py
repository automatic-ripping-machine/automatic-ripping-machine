"""Unit tests for LinuxPlatform backend and ripper/model platform wiring."""

from __future__ import annotations

import json
import logging
import logging.handlers
import subprocess
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from arm.os_platform.base import (
    CDS,
    DiscEvent,
    DiscInfo,
    HwEncoderCapabilities,
    OpticalDriveInfo,
    PlatformBackend,
)


def test_linux_platform_syslog_and_makemkv_paths():
    from arm.os_platform.linux import LinuxPlatform

    p = LinuxPlatform()
    assert isinstance(p, PlatformBackend)
    assert p.syslog_address() == "/dev/log"
    assert str(p.makemkv_settings_path()).endswith(".MakeMKV/settings.conf")


def test_linux_platform_makemkv_binary_and_disc_arg(monkeypatch):
    from arm.os_platform.linux import LinuxPlatform

    p = LinuxPlatform()
    monkeypatch.setattr("arm.os_platform.linux.shutil.which", lambda name: "/usr/bin/makemkvcon")
    assert p.resolve_makemkv_binary() == Path("/usr/bin/makemkvcon")

    monkeypatch.setattr("arm.os_platform.linux.shutil.which", lambda name: None)
    assert p.resolve_makemkv_binary() is None

    assert p.resolve_makemkv_disc_arg("/dev/sr0") == "dev:/dev/sr0"
    assert p.resolve_makemkv_disc_arg("disc:1") == "disc:1"


def test_linux_platform_inhibit_sleep_is_noop():
    from arm.os_platform.linux import LinuxPlatform

    p = LinuxPlatform()
    with p.inhibit_sleep("ripping") as val:
        assert val is None


def test_linux_platform_list_optical_drives(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform

    sr0 = MagicMock()
    sr0.device_node = "/dev/sr0"
    sr0.properties = {
        "ID_TYPE": "cd",
        "ID_CDROM": "1",
        "ID_VENDOR_ENC": "HL-DT-ST\\x20",
        "ID_MODEL_ENC": "BD-RE\\x20WH16NS60",
        "ID_SERIAL_SHORT": "ABC123",
        "ID_BUS": "ata",
        "ID_CDROM_CD": "1",
        "ID_CDROM_DVD": "1",
        "ID_CDROM_BD": "1",
        "ID_REVISION": "1.02",
        "ID_PATH": "pci-0000:00:17.0-ata-1",
    }
    loop0 = MagicMock()
    loop0.device_node = "/dev/loop0"
    loop0.properties = {}
    nvme0 = MagicMock()
    nvme0.device_node = "/dev/nvme0n1"
    nvme0.properties = {}

    fake_ctx = MagicMock()
    fake_ctx.list_devices.return_value = [loop0, nvme0, sr0]
    fake_pyudev = types.SimpleNamespace(Context=lambda: fake_ctx)
    monkeypatch.setattr(linux_mod, "pyudev", fake_pyudev)

    drives = LinuxPlatform().list_optical_drives()
    assert len(drives) == 1
    d = drives[0]
    assert isinstance(d, OpticalDriveInfo)
    assert d.devpath == "/dev/sr0"
    assert d.maker == "HL-DT-ST "
    assert d.model == "BD-RE WH16NS60"
    assert d.serial == "ABC123"
    assert d.read_cd is True
    assert d.read_dvd is True
    assert d.read_bd is True

    monkeypatch.setattr(linux_mod, "pyudev", None)
    assert LinuxPlatform().list_optical_drives() == []


def test_linux_platform_get_tray_status(monkeypatch):
    from arm.os_platform.linux import LinuxPlatform

    p = LinuxPlatform()
    closed = []
    monkeypatch.setattr("arm.os_platform.linux.os.open", lambda path, flags: 42)
    monkeypatch.setattr("arm.os_platform.linux.os.close", lambda fd: closed.append(fd))

    with patch("fcntl.ioctl", return_value=4):
        assert p.get_tray_status("/dev/sr0") == CDS.DISC_OK
    assert closed == [42]

    def raise_fnf(path, flags):
        raise FileNotFoundError("missing")

    monkeypatch.setattr("arm.os_platform.linux.os.open", raise_fnf)
    assert p.get_tray_status("/dev/sr0") == CDS.NO_INFO

    def raise_oserror(path, flags):
        raise OSError("not optical")

    monkeypatch.setattr("arm.os_platform.linux.os.open", raise_oserror)
    assert p.get_tray_status("/dev/sda") == CDS.NO_INFO


def test_linux_platform_probe_disc(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform

    fake_device = {
        "ID_FS_LABEL": "MY_MOVIE",
        "ID_CDROM_MEDIA_BD": "1",
        "ID_FS_TYPE": "udf",
    }
    fake_pyudev = types.SimpleNamespace(
        Context=lambda: MagicMock(),
        Devices=types.SimpleNamespace(from_device_file=lambda ctx, dev: fake_device),
    )
    monkeypatch.setattr(linux_mod, "pyudev", fake_pyudev)

    info = LinuxPlatform().probe_disc("/dev/sr0")
    assert isinstance(info, DiscInfo)
    assert info.label == "MY_MOVIE"
    assert info.disctype == "bluray"
    assert info.fs_type == "udf"

    monkeypatch.setattr(linux_mod, "pyudev", None)
    fallback = LinuxPlatform().probe_disc("/dev/sr0")
    assert fallback.disctype == "unknown"


def test_linux_platform_mount_and_unmount(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform

    calls = []

    def fake_subproc(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "findmnt":
            if len([c for c in calls if c[0] == "findmnt"]) == 1:
                return ""
            return json.dumps({"filesystems": [{"target": "/mnt/sr0"}]})
        return ""

    monkeypatch.setattr(linux_mod, "arm_subprocess", fake_subproc)
    monkeypatch.setattr("arm.os_platform.linux.os.access", lambda p, m: True)

    p = LinuxPlatform()
    assert p.ensure_mounted("/dev/sr0") == Path("/mnt/sr0")
    assert ["mount", "--source", "/dev/sr0"] in calls

    p.unmount_for_raw_access("/dev/sr0")
    assert ["umount", "/dev/sr0"] in calls
    p.unmount_for_raw_access("/dev/sr0", force=True)
    assert ["umount", "-f", "/dev/sr0"] in calls


def test_linux_platform_eject(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return type("Res", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(linux_mod.subprocess, "run", fake_run)
    p = LinuxPlatform()
    assert p.eject("/dev/sr0") is True
    assert calls[-1] == ["eject", "--verbose", "--cdrom", "--scsi", "/dev/sr0"]
    assert p.eject("/dev/sr0", mode="close") is True
    assert "--trayclose" in calls[-1]
    assert p.eject("/dev/sr0", mode="toggle") is True
    assert "--traytoggle" in calls[-1]

    with pytest.raises(ValueError):
        p.eject("/dev/sr0", mode="invalid")

    def fail_run(cmd, **kwargs):
        return type("Res", (), {"returncode": 1, "stdout": "", "stderr": "busy"})()

    monkeypatch.setattr(linux_mod.subprocess, "run", fail_run)
    assert p.eject("/dev/sr0") is False


def test_linux_platform_detect_hw_encoders(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform

    hb_out = (
        "nvenc: version 12.0 is available\n"
        "qsv: is available on this system\n"
        "vcn: is not available on this system\n"
    )
    monkeypatch.setattr(linux_mod, "arm_subprocess", lambda *a, **k: hb_out)
    caps = LinuxPlatform().detect_hw_encoders("HandBrakeCLI", "ffmpeg")
    assert isinstance(caps, HwEncoderCapabilities)
    assert caps.nvenc is True
    assert caps.qsv is True
    assert caps.vcn is True  # matches existing regex 'vcn:\\sis(.*?)available\\son'

    def fail_subproc(*a, **k):
        raise subprocess.CalledProcessError(1, "HandBrakeCLI")

    monkeypatch.setattr(linux_mod, "arm_subprocess", fail_subproc)
    caps_err = LinuxPlatform().detect_hw_encoders("HandBrakeCLI", "ffmpeg")
    assert caps_err == HwEncoderCapabilities()


def test_linux_platform_watch_drives(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform

    stop = threading.Event()
    fake_dev = MagicMock()
    fake_dev.action = "change"
    fake_dev.device_node = "/dev/sr0"
    fake_dev.properties = {"ID_CDROM": "1", "ID_FS_LABEL": "DISC_LABEL"}

    def fake_poll(timeout=1.0):
        stop.set()
        return fake_dev

    fake_monitor = MagicMock()
    fake_monitor.poll.side_effect = fake_poll
    fake_pyudev = types.SimpleNamespace(
        Context=lambda: MagicMock(),
        Monitor=types.SimpleNamespace(from_netlink=lambda ctx: fake_monitor),
    )
    monkeypatch.setattr(linux_mod, "pyudev", fake_pyudev)

    events = list(LinuxPlatform().watch_drives(stop))
    assert len(events) == 1
    assert events[0] == DiscEvent(
        event_type="change",
        devpath="/dev/sr0",
        raw_devpath="/dev/sr0",
        volume_name="DISC_LABEL",
    )


def test_wired_callers_use_get_platform(monkeypatch, tmp_path):
    import arm.config.config as cfg
    from arm.models.job import Job
    from arm.models.system_drives import SystemDrives
    from arm.ripper import identify, logger, main as ripper_main
    from arm.ui.settings import DriveUtils

    fake_platform = MagicMock()
    fake_platform.probe_disc.return_value = DiscInfo(
        devpath="/dev/sr0", raw_devpath="/dev/sr0", label="TEST_DISC", disctype="dvd"
    )
    fake_platform.get_tray_status.return_value = CDS.DISC_OK
    fake_platform.eject.return_value = True
    fake_platform.list_optical_drives.return_value = [
        OpticalDriveInfo(devpath="/dev/sr0", maker="ASUS", model="BW-16D1HT", serial="S123")
    ]
    fake_platform.ensure_mounted.return_value = Path("/mnt/sr0")
    fake_platform.syslog_address.return_value = None

    with patch("arm.os_platform.get_platform", return_value=fake_platform), \
            patch.object(DriveUtils, "get_platform", return_value=fake_platform), \
            patch.object(identify, "get_platform", return_value=fake_platform), \
            patch.object(logger, "get_platform", return_value=fake_platform), \
            patch.object(ripper_main, "get_platform", return_value=fake_platform):
        job = Job("/dev/sr0")
        assert job.label == "TEST_DISC"
        assert job.disctype == "dvd"

        drive = SystemDrives()
        drive.mount = "/dev/sr0"
        drive.stale = False
        assert drive.tray_status().value == CDS.DISC_OK.value
        assert drive.ready is True
        assert drive.eject() is None

        found = list(DriveUtils.drives_search())
        assert len(found) == 1
        assert found[0].mount == "/dev/sr0"

        dummy_job = types.SimpleNamespace(devpath="/dev/sr0", mountpoint=None)
        assert identify.check_mount(dummy_job) is True
        assert dummy_job.mountpoint == "/mnt/sr0"

        ripper_main.log_udev_params("/dev/sr0")

        monkeypatch.setitem(cfg.arm_config, "LOGPATH", str(tmp_path))
        root = logging.getLogger()
        before, level = list(root.handlers), root.level
        try:
            logger.create_early_logger(stdout=False, syslog=True, file=False)
            added = [h for h in root.handlers if h not in before]
            assert not any(isinstance(h, logging.handlers.SysLogHandler) for h in added)
        finally:
            for h in [h for h in root.handlers if h not in before]:
                root.removeHandler(h)
                h.close()
            root.setLevel(level)


def test_linux_serial_id_and_no_double_unicode_escape(monkeypatch):
    from arm.os_platform import linux as linux_mod
    from arm.os_platform.linux import LinuxPlatform
    from arm.ui.settings import DriveUtils

    sr0 = MagicMock()
    sr0.device_node = "/dev/sr0"
    sr0.properties = {
        "ID_TYPE": "cd",
        "ID_CDROM": "1",
        "ID_VENDOR_ENC": "AC\\\\ME",
        "ID_MODEL_ENC": "Drive\\\\01",
        "ID_SERIAL_SHORT": "XYZ",
        "ID_SERIAL": "AC_ME_Drive_01_XYZ",
    }
    fake_ctx = MagicMock()
    fake_ctx.list_devices.return_value = [sr0]
    monkeypatch.setattr(linux_mod, "pyudev", types.SimpleNamespace(Context=lambda: fake_ctx))

    drives = LinuxPlatform().list_optical_drives()
    assert len(drives) == 1
    assert drives[0].serial_id == "AC_ME_Drive_01_XYZ"
    assert drives[0].maker == "AC\\ME"
    assert drives[0].model == "Drive\\01"

    monkeypatch.setattr(DriveUtils, "get_platform", lambda: LinuxPlatform())
    found = list(DriveUtils.drives_search())
    assert len(found) == 1
    assert found[0].serial_id == "AC_ME_Drive_01_XYZ"
    assert found[0].maker == "AC\\ME"
    assert found[0].model == "Drive\\01"
