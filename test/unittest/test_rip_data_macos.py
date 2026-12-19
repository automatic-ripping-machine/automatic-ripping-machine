"""Unit tests for macOS data / ISO ripping (BSD dd and hdiutil)."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import arm.config.config as cfg
from arm.ripper import utils


def _make_data_job(tmp_path: Path, devpath: str = "/dev/disk2", label: str = "MY_DATA") -> SimpleNamespace:
    config = SimpleNamespace(
        RAW_PATH=str(tmp_path / "raw"),
        COMPLETED_PATH=str(tmp_path / "completed"),
        LOGPATH=str(tmp_path / "logs"),
    )
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        label=label,
        video_type="unknown",
        devpath=devpath,
        logfile="job.log",
        config=config,
        status="active",
        errors=None,
    )


def test_build_macos_dd_command_strips_gnu_status_progress(caplog):
    from arm.ripper.utils import build_data_dd_command

    with caplog.at_level(logging.WARNING):
        cmd = build_data_dd_command("/dev/rdisk2", "/tmp/out.part", "conv=noerror,sync status=progress", is_macos=True)

    assert "status=progress" not in cmd
    assert "bs=2048" in cmd
    assert "if=/dev/rdisk2" in cmd
    assert "of=/tmp/out.part" in cmd
    assert "conv=noerror,sync" in cmd
    assert "status=progress" in caplog.text


def test_build_macos_dd_command_preserves_explicit_bs():
    from arm.ripper.utils import build_data_dd_command

    cmd = build_data_dd_command("/dev/rdisk2", "/tmp/out.part", "bs=4096 conv=sync", is_macos=True)

    assert "bs=4096" in cmd
    assert "bs=2048" not in cmd


def test_build_linux_dd_command_preserves_status_progress():
    from arm.ripper.utils import build_data_dd_command

    cmd = build_data_dd_command("/dev/sr0", "/tmp/out.part", "conv=noerror,sync status=progress", is_macos=False)

    assert "status=progress" in cmd
    assert "bs=2048" not in cmd


def test_rip_data_macos_dd_unmounts_and_targets_rdisk(tmp_path, monkeypatch):
    job = _make_data_job(tmp_path, devpath="/dev/disk2", label="DATA_MAC")
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_METHOD", "dd")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_PARAMETERS", "conv=noerror,sync status=progress")
    monkeypatch.setattr(utils, "database_updater", lambda vals, j: [setattr(j, k, v) for k, v in vals.items()])

    call_order = []
    fake_platform = MagicMock()
    fake_platform.unmount_for_raw_access.side_effect = lambda dev: call_order.append(("unmount", dev))
    monkeypatch.setattr(utils, "get_platform", lambda: fake_platform)

    captured = {}

    def fake_check_output(cmd, **kwargs):
        call_order.append(("dd", cmd))
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        of_arg = next(arg for arg in cmd if arg.startswith("of="))
        Path(of_arg[3:]).write_bytes(b"iso-bytes")
        return b""

    monkeypatch.setattr(utils.subprocess, "check_output", fake_check_output)

    assert utils.rip_data(job) is True
    assert call_order[0] == ("unmount", "/dev/disk2")
    assert call_order[1][0] == "dd"
    cmd = captured["cmd"]
    assert cmd[0] == "dd"
    assert "if=/dev/rdisk2" in cmd
    assert "bs=2048" in cmd
    assert "status=progress" not in cmd
    assert "conv=noerror,sync" in cmd
    final_iso = tmp_path / "completed" / "unidentified" / "DATA_MAC" / "DATA_MAC.iso"
    assert final_iso.read_bytes() == b"iso-bytes"
    assert not (tmp_path / "raw" / "DATA_MAC").exists()


def test_rip_data_macos_hdiutil_mounts_and_creates_iso(tmp_path, monkeypatch):
    job = _make_data_job(tmp_path, devpath="/dev/disk3", label="HYBRID_DISC")
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_METHOD", "hdiutil")
    monkeypatch.setattr(utils, "database_updater", lambda vals, j: [setattr(j, k, v) for k, v in vals.items()])

    fake_platform = MagicMock()
    fake_platform.ensure_mounted.return_value = Path("/Volumes/HYBRID_DISC")
    monkeypatch.setattr(utils, "get_platform", lambda: fake_platform)

    captured = {}

    def fake_check_output(cmd, **kwargs):
        captured["cmd"] = cmd
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).write_bytes(b"hdiutil-iso")
        return b""

    monkeypatch.setattr(utils.subprocess, "check_output", fake_check_output)

    assert utils.rip_data(job) is True
    fake_platform.ensure_mounted.assert_called_once_with("/dev/disk3")
    fake_platform.unmount_for_raw_access.assert_not_called()
    cmd = captured["cmd"]
    assert cmd[:6] == ["hdiutil", "makehybrid", "-iso", "-joliet", "-udf", "-o"]
    assert cmd[6].endswith("HYBRID_DISC.iso")
    assert cmd[7] == "/Volumes/HYBRID_DISC"
    final_iso = tmp_path / "completed" / "unidentified" / "HYBRID_DISC" / "HYBRID_DISC.iso"
    assert final_iso.read_bytes() == b"hdiutil-iso"


def test_rip_data_macos_hdiutil_mount_failure_marks_job_failed(tmp_path, monkeypatch):
    job = _make_data_job(tmp_path, devpath="/dev/disk3", label="UNMOUNTABLE")
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_METHOD", "hdiutil")
    monkeypatch.setattr(utils, "database_updater", lambda vals, j: [setattr(j, k, v) for k, v in vals.items()])

    fake_platform = MagicMock()
    fake_platform.ensure_mounted.return_value = None
    monkeypatch.setattr(utils, "get_platform", lambda: fake_platform)
    check_output = MagicMock()
    monkeypatch.setattr(utils.subprocess, "check_output", check_output)

    assert utils.rip_data(job) is False
    assert job.status == "fail"
    assert "mount" in job.errors.lower()
    check_output.assert_not_called()


def test_rip_data_macos_dd_failure_without_output_file_marks_failed(tmp_path, monkeypatch):
    job = _make_data_job(tmp_path, devpath="/dev/disk2", label="FAIL_DISC")
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_METHOD", "dd")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_PARAMETERS", "")
    monkeypatch.setattr(utils, "database_updater", lambda vals, j: [setattr(j, k, v) for k, v in vals.items()])
    monkeypatch.setattr(utils, "get_platform", lambda: MagicMock())

    def fail_dd(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, ["dd"], output=b"Input/output error")

    monkeypatch.setattr(utils.subprocess, "check_output", fail_dd)

    assert utils.rip_data(job) is False
    assert job.status == "fail"
    assert "Data rip failed with code: 1" in job.errors


def test_rip_data_linux_preserves_legacy_dd_behavior(tmp_path, monkeypatch):
    job = _make_data_job(tmp_path, devpath="/dev/sr0", label="LINUX_DISC")
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_PARAMETERS", "status=progress")
    monkeypatch.setattr(utils, "database_updater", lambda vals, j: [setattr(j, k, v) for k, v in vals.items()])

    fake_platform = MagicMock()
    monkeypatch.setattr(utils, "get_platform", lambda: fake_platform)

    captured = {}

    def fake_dd(cmd, shell):
        captured["cmd"] = cmd
        captured["shell"] = shell
        part_file = cmd.split('of="', 1)[1].split('"', 1)[0]
        Path(part_file).write_bytes(b"linux-iso")
        return b""

    monkeypatch.setattr(utils.subprocess, "check_output", fake_dd)

    assert utils.rip_data(job) is True
    assert captured["shell"] is True
    assert isinstance(captured["cmd"], str)
    assert 'dd if="/dev/sr0"' in captured["cmd"]
    assert "status=progress" in captured["cmd"]
    fake_platform.unmount_for_raw_access.assert_not_called()
    fake_platform.ensure_mounted.assert_not_called()


def test_rip_data_macos_unsupported_method_raises_value_error(tmp_path, monkeypatch):
    job = _make_data_job(tmp_path, devpath="/dev/disk2", label="BAD_METHOD")
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_METHOD", "bogus")

    with pytest.raises(ValueError, match="Unsupported DATA_RIP_METHOD"):
        utils.rip_data(job)
