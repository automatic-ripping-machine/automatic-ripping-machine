"""Unit tests for the unified ArmService facade."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import arm.config.config as arm_cfg
import arm.db as arm_db
from arm.models.job import Job, JobState
from arm.models.system_drives import SystemDrives
from arm.models.track import Track
from arm.os_platform.base import CDS, HwEncoderCapabilities, OpticalDriveInfo


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Provide an isolated SQLite DB and arm.yaml for every test."""
    db_path = tmp_path / "arm.db"
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "arm.yaml"
    cfg_path.write_text(
        f"LOGPATH: \"{log_dir}{os.sep}\"\n"
        f"DBFILE: \"{db_path}\"\n"
        "AUTO_EJECT: true\n"
        "VIDEOTYPE: \"auto\"\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_path))
    arm_cfg.load_config(cfg_path)

    engine = arm_db.init_db(f"sqlite:///{db_path}")
    arm_db.Base.metadata.create_all(engine)
    yield tmp_path


class _FakePlatform:
    def __init__(self, drives=None, tray_status=CDS.DISC_OK, eject_ok=True):
        self._drives = drives or []
        self._tray_status = tray_status
        self._eject_ok = eject_ok
        self.ejected = []
        self.makemkv_bin = Path("/Applications/MakeMKV.app/Contents/MacOS/makemkvcon")
        self.settings_path = Path("/tmp/MakeMKV/settings.conf")
        self.hw_caps = HwEncoderCapabilities(vt_h264=True, vt_h265=True, vt_h265_10bit=True)

    def list_optical_drives(self):
        return list(self._drives)

    def get_tray_status(self, devpath):
        return self._tray_status

    def eject(self, devpath, mode="eject"):
        self.ejected.append((devpath, mode))
        return self._eject_ok

    def resolve_makemkv_binary(self):
        return self.makemkv_bin

    def makemkv_settings_path(self):
        return self.settings_path

    def detect_hw_encoders(self, handbrake_cli, ffmpeg_cli):
        return self.hw_caps


def _make_job(devpath="/dev/disk2", status="ripping", pid=4321, title="Test Movie"):
    with patch.object(Job, "parse_udev"), patch.object(Job, "get_pid"):
        job = Job(devpath)
    job.status = status
    job.pid = pid
    job.title = title
    job.progress_percent = 42.5
    job.eta = "00h05m00s"
    job.current_track = "1/3"
    job.stage = "ripping"
    return job


def test_arm_service_list_jobs_and_start_rip_spawns_module(tmp_path, monkeypatch):
    from arm.core.service import ArmService

    spawned = []
    monkeypatch.setattr("subprocess.Popen", lambda cmd, **kw: spawned.append(cmd) or type("P", (), {"pid": 123})())
    svc = ArmService()
    assert svc.list_jobs() == []
    pid = svc.start_rip("/dev/disk2", background=True)
    assert pid == 123
    assert any("arm.ripper.main" in " ".join(c) for c in spawned)


def test_scan_drives_upserts_and_marks_missing_stale(monkeypatch):
    from arm.core import service as svc_mod

    drive_a = OpticalDriveInfo(
        devpath="/dev/disk2",
        maker="ASUS",
        model="BW-16D1HT",
        serial="SN123",
        serial_id="ASUS_SN123",
        read_cd=True,
        read_dvd=True,
        read_bd=True,
        connection="USB",
    )
    drive_b = OpticalDriveInfo(
        devpath="/dev/disk3",
        maker="LG",
        model="WH16NS40",
        serial="SN456",
        serial_id="LG_SN456",
        read_cd=True,
        read_dvd=True,
        read_bd=True,
        connection="USB",
    )
    fake_platform = _FakePlatform(drives=[drive_a, drive_b])
    monkeypatch.setattr(svc_mod, "get_platform", lambda: fake_platform)

    svc = svc_mod.ArmService()
    first = svc.scan_drives()
    assert len(first) == 2
    assert {d["mount"] for d in first} == {"/dev/disk2", "/dev/disk3"}
    assert all(d["stale"] is False for d in first)

    # Remove drive_b and rescan
    fake_platform._drives = [drive_a]
    second = svc.scan_drives()
    by_serial = {d["serial_id"]: d for d in second}
    assert by_serial["ASUS_SN123"]["stale"] is False
    assert by_serial["LG_SN456"]["stale"] is True


def test_list_drives_includes_live_tray_and_active_job(monkeypatch):
    from arm.core import service as svc_mod

    fake_platform = _FakePlatform(
        drives=[OpticalDriveInfo(devpath="/dev/disk2", maker="ASUS", model="BW-16D1HT", serial_id="ASUS_1")],
        tray_status=CDS.DISC_OK,
    )
    monkeypatch.setattr(svc_mod, "get_platform", lambda: fake_platform)
    svc = svc_mod.ArmService()
    svc.scan_drives()

    with arm_db.session_scope() as session:
        job = _make_job("/dev/disk2", status="ripping", title="Dune")
        session.add(job)
        session.flush()
        drive = session.query(SystemDrives).filter_by(mount="/dev/disk2").first()
        drive.job_id_current = job.job_id

    drives = svc.list_drives()
    assert len(drives) == 1
    assert drives[0]["tray_status"] == CDS.DISC_OK.value
    assert drives[0]["current_job"]["title"] == "Dune"


def test_get_job_select_tracks_and_update_job_title():
    from arm.core.service import ArmService

    with arm_db.session_scope() as session:
        job = _make_job("/dev/disk2", status="waiting", title="Old Title")
        session.add(job)
        session.flush()
        t1 = Track(job.job_id, "0", 1200, "16:9", 23.976, True, "mkv", "t0", "t0.mkv")
        t2 = Track(job.job_id, "1", 300, "16:9", 23.976, False, "mkv", "t1", "t1.mkv")
        session.add_all([t1, t2])
        session.flush()
        job_id, t1_id, t2_id = job.job_id, t1.track_id, t2.track_id

    svc = ArmService()
    svc.select_tracks(job_id, [t1_id])
    svc.update_job_title(job_id, "New Title", year="2024", video_type="movie", imdb_id="tt1234567")

    details = svc.get_job(job_id)
    assert details is not None
    assert details["title"] == "New Title"
    assert details["title_manual"] == "New Title"
    assert details["year"] == "2024"
    assert details["video_type"] == "movie"
    assert details["imdb_id"] == "tt1234567"
    assert details["manual_start"] is True
    assert details["progress_percent"] == 42.5
    tracks_by_id = {t["track_id"]: t for t in details["tracks"]}
    assert tracks_by_id[t1_id]["process"] is True
    assert tracks_by_id[t2_id]["process"] is False


def test_abandon_job_terminates_releases_drive_and_ejects(monkeypatch):
    from arm.core import service as svc_mod

    killed_pids = []
    monkeypatch.setattr(svc_mod, "terminate_process_tree", lambda pid: killed_pids.append(pid))
    fake_platform = _FakePlatform()
    monkeypatch.setattr(svc_mod, "get_platform", lambda: fake_platform)

    with arm_db.session_scope() as session:
        job = _make_job("/dev/disk2", status="ripping", pid=9876)
        session.add(job)
        session.flush()
        drive = SystemDrives()
        drive.mount = "/dev/disk2"
        drive.stale = False
        drive.job_id_current = job.job_id
        session.add(drive)
        job_id = job.job_id

    svc = svc_mod.ArmService()
    assert svc.abandon_job(job_id) is True
    assert killed_pids == [9876]
    assert fake_platform.ejected == [("/dev/disk2", "eject")]

    with arm_db.session_scope() as session:
        job = session.get(Job, job_id)
        drive = session.query(SystemDrives).filter_by(mount="/dev/disk2").first()
        assert job.status == JobState.FAILURE.value
        assert job.ejected is True
        assert drive.job_id_current is None
        assert drive.job_id_previous == job_id


def test_eject_drive_by_id_and_devpath(monkeypatch):
    from arm.core import service as svc_mod

    fake_platform = _FakePlatform(eject_ok=True)
    monkeypatch.setattr(svc_mod, "get_platform", lambda: fake_platform)

    with arm_db.session_scope() as session:
        drive = SystemDrives()
        drive.mount = "/dev/disk4"
        drive.stale = False
        session.add(drive)
        session.flush()
        drive_id = drive.drive_id

    svc = svc_mod.ArmService()
    assert svc.eject_drive(drive_id, mode="eject") is True
    assert svc.eject_drive("/dev/disk4", mode="close") is True
    assert fake_platform.ejected == [("/dev/disk4", "eject"), ("/dev/disk4", "close")]


def test_read_log_chunk_bounded_rotation_armcat_and_traversal(tmp_path):
    from arm.core.service import ArmService

    log_dir = Path(arm_cfg.get_config()["LOGPATH"])
    log_file = log_dir / "job.log"
    log_file.write_bytes(b"noise\nARM: hello\n")

    svc = ArmService()
    chunk1 = svc.read_log_chunk("job.log", offset=0)
    assert chunk1["content"] == "noise\nARM: hello\n"
    assert chunk1["next_offset"] == log_file.stat().st_size
    assert chunk1["rotated"] is False

    armcat = svc.read_log_chunk("job.log", offset=0, mode="armcat")
    assert armcat["content"] == "ARM: hello\n"

    # Simulate rotation by replacing content
    log_file.write_bytes(b"ARM: rotated\n")
    chunk2 = svc.read_log_chunk("job.log", offset=chunk1["next_offset"], file_id=chunk1["file_id"])
    assert chunk2["rotated"] is True
    assert chunk2["offset"] == 0
    assert chunk2["content"] == "ARM: rotated\n"

    # Traversal guard
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    with pytest.raises(ValueError):
        svc.read_log_chunk("../secret.txt")


def test_get_and_update_config_persists_and_reloads():
    from arm.core.service import ArmService

    svc = ArmService()
    cfg_before = svc.get_config()
    assert cfg_before["AUTO_EJECT"] is True

    updated = svc.update_config({"AUTO_EJECT": False, "MINLENGTH": 300})
    assert updated["AUTO_EJECT"] is False
    assert updated["MINLENGTH"] == 300
    assert svc.get_config()["AUTO_EJECT"] is False


def test_run_doctor_reports_rosetta_warning_and_macos_checks(tmp_path, monkeypatch):
    from arm.core import service as svc_mod

    fake_settings = tmp_path / "settings.conf"
    fake_settings.write_text('app_Key = "T-test-key"\n', encoding="utf-8")
    fake_platform = _FakePlatform()
    fake_platform.settings_path = fake_settings

    monkeypatch.setattr(svc_mod, "get_platform", lambda: fake_platform)
    monkeypatch.setattr(svc_mod.sys, "platform", "darwin")
    monkeypatch.setattr(svc_mod.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(svc_mod.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(svc_mod, "_run_quiet", lambda cmd: "x86_64" if cmd[0] == "lipo" else "")
    monkeypatch.setattr(svc_mod.os, "access", lambda p, m: True)
    monkeypatch.setattr(svc_mod.os, "listdir", lambda p: ["Macintosh HD"])

    svc = svc_mod.ArmService()
    report = svc.run_doctor()
    assert report["platform"] == "darwin"
    assert report["arch"] == "arm64"
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["makemkv_arch"]["status"] == "warn"
    assert "Rosetta" in by_name["makemkv_arch"]["detail"]
    assert by_name["handbrake_arch"]["status"] == "warn"
    assert "Rosetta" in by_name["handbrake_arch"]["detail"]
    assert by_name["ffmpeg_arch"]["status"] == "warn"
    assert "Rosetta" in by_name["ffmpeg_arch"]["detail"]
    assert by_name["bin_cd-paranoia"]["status"] == "ok"
    assert by_name["bin_lsdvd"]["status"] == "ok"
    assert by_name["bin_abcde"]["status"] == "ok"
    assert by_name["makemkv_key"]["status"] == "ok"
    assert by_name["videotoolbox"]["status"] == "ok"
    assert by_name["tcc_volumes"]["status"] == "ok"


def test_run_doctor_darwin_skips_abcde_unless_configured_and_linux_uses_cdparanoia(monkeypatch):
    from arm.core import service as svc_mod

    fake_platform = _FakePlatform()
    monkeypatch.setattr(svc_mod, "get_platform", lambda: fake_platform)
    monkeypatch.setattr(svc_mod.os, "access", lambda p, m: True)
    monkeypatch.setattr(svc_mod.os, "listdir", lambda p: [])
    monkeypatch.setattr(svc_mod, "_run_quiet", lambda cmd: "arm64" if cmd[0] == "lipo" else "")

    svc = svc_mod.ArmService()

    # Darwin without abcde in PATH and AUDIO_RIPPER=native -> bin_abcde is skipped
    monkeypatch.setattr(svc_mod.sys, "platform", "darwin")
    monkeypatch.setattr(svc_mod.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(svc_mod.ArmService, "get_config", lambda self: {"AUDIO_RIPPER": "native"})
    monkeypatch.setattr(
        svc_mod.shutil,
        "which",
        lambda name: None if name == "abcde" else f"/opt/homebrew/bin/{name}",
    )
    report_darwin = svc.run_doctor()
    by_name_darwin = {c["name"]: c for c in report_darwin["checks"]}
    assert by_name_darwin["bin_abcde"]["status"] == "skip"
    assert "bin_cd-paranoia" in by_name_darwin
    assert "bin_cdparanoia" not in by_name_darwin
    assert by_name_darwin["handbrake_arch"]["status"] == "ok"
    assert by_name_darwin["ffmpeg_arch"]["status"] == "ok"

    # Linux uses cdparanoia and checks abcde normally
    monkeypatch.setattr(svc_mod.sys, "platform", "linux")
    monkeypatch.setattr(svc_mod.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(svc_mod.shutil, "which", lambda name: f"/usr/bin/{name}")
    report_linux = svc.run_doctor()
    by_name_linux = {c["name"]: c for c in report_linux["checks"]}
    assert "bin_cdparanoia" in by_name_linux
    assert "bin_lsdvd" in by_name_linux
    assert by_name_linux["bin_abcde"]["status"] == "ok"


def test_list_jobs_active_filter_includes_all_non_finished_states():
    from arm.core.service import ArmService

    with arm_db.session_scope() as session:
        for st in (
            JobState.IDLE.value,
            JobState.VIDEO_RIPPING.value,
            JobState.TRANSCODE_ACTIVE.value,
            JobState.VIDEO_WAITING.value,
            JobState.TRANSCODE_WAITING.value,
            JobState.VIDEO_INFO.value,
            JobState.SUCCESS.value,
            JobState.FAILURE.value,
        ):
            session.add(_make_job("/dev/disk2", status=st, title=f"Job {st}"))

    active_jobs = ArmService().list_jobs(status="active", limit=50)
    statuses = {j["status"] for j in active_jobs}
    assert statuses == {
        JobState.IDLE.value,
        JobState.VIDEO_RIPPING.value,
        JobState.TRANSCODE_ACTIVE.value,
        JobState.VIDEO_WAITING.value,
        JobState.TRANSCODE_WAITING.value,
        JobState.VIDEO_INFO.value,
    }


def test_start_rip_separates_drive_mode_and_ripmethod_env(monkeypatch):
    from arm.core.service import ArmService

    envs: list[dict[str, str]] = []

    def fake_popen(cmd, **kw):
        envs.append(kw.get("env", {}))
        return type("P", (), {"pid": 321})()

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    svc = ArmService()

    svc.start_rip("/dev/disk2", mode="manual", skip_transcode=True, eject=False, background=True)
    assert envs[-1]["ARM_DRIVE_MODE"] == "manual"
    assert "ARM_RIPMETHOD" not in envs[-1] or envs[-1]["ARM_RIPMETHOD"] != "manual"
    assert envs[-1]["ARM_SKIP_TRANSCODE"] == "true"
    assert envs[-1]["ARM_AUTO_EJECT"] == "false"

    svc.start_rip("/dev/disk2", mode="backup", background=True)
    assert envs[-1]["ARM_RIPMETHOD"] == "backup"
    assert "ARM_DRIVE_MODE" not in envs[-1] or envs[-1]["ARM_DRIVE_MODE"] != "backup"


def test_ripper_main_honors_env_overrides(monkeypatch):
    from arm.ripper import main as ripper_main
    from arm.ripper import utils as ripper_utils

    cfg_dict = {
        "SKIP_TRANSCODE": False,
        "AUTO_EJECT": True,
        "RIPMETHOD": "mkv",
    }
    monkeypatch.setenv("ARM_SKIP_TRANSCODE", "1")
    monkeypatch.setenv("ARM_AUTO_EJECT", "0")
    monkeypatch.setenv("ARM_RIPMETHOD", "backup")
    monkeypatch.setenv("ARM_DRIVE_MODE", "manual")

    ripper_main._apply_rip_env_overrides(cfg_dict)
    assert cfg_dict["SKIP_TRANSCODE"] is True
    assert cfg_dict["AUTO_EJECT"] is False
    assert cfg_dict["RIPMETHOD"] == "backup"
    assert ripper_utils.get_drive_mode("/dev/disk2") == "manual"


def test_run_quiet_ignores_nonzero_stderr(monkeypatch):
    from arm.core import service as svc_mod

    def fake_run_fail(cmd, **kw):
        return type("P", (), {"returncode": 1, "stdout": "", "stderr": "No such xattr"})()

    monkeypatch.setattr(svc_mod.subprocess, "run", fake_run_fail)
    assert svc_mod._run_quiet(["xattr", "-p", "com.apple.quarantine", "/Applications/MakeMKV.app"]) == ""

    def fake_run_ok(cmd, **kw):
        return type("P", (), {"returncode": 0, "stdout": "  arm64 \n", "stderr": ""})()

    monkeypatch.setattr(svc_mod.subprocess, "run", fake_run_ok)
    assert svc_mod._run_quiet(["lipo", "-archs", "/bin/ls"]) == "arm64"


def test_doctor_makemkv_quarantine_states(tmp_path, monkeypatch):
    from arm.core import service as svc_mod

    fake_settings = tmp_path / "settings.conf"
    fake_settings.write_text('app_Key = "T-test-key"\n', encoding="utf-8")
    fake_platform = _FakePlatform()
    fake_platform.settings_path = fake_settings

    monkeypatch.setattr(svc_mod.sys, "platform", "darwin")
    monkeypatch.setattr(svc_mod.platform, "machine", lambda: "arm64")

    orig_exists = svc_mod.Path.exists
    monkeypatch.setattr(
        svc_mod.Path,
        "exists",
        lambda self: True if str(self) == "/Applications/MakeMKV.app" else orig_exists(self),
    )

    svc = svc_mod.ArmService()

    # Empty -> no quarantine attribute
    monkeypatch.setattr(svc_mod, "_run_quiet", lambda cmd: "arm64" if cmd[0] == "lipo" else "")
    res_none = {c["name"]: c for c in svc._doctor_makemkv(fake_platform)}
    assert res_none["makemkv_quarantine"]["status"] == "ok"
    assert res_none["makemkv_quarantine"]["detail"] == "No quarantine attribute"

    # Gatekeeper approved bit 0x0040 set (e.g. 01c1) -> ok
    monkeypatch.setattr(
        svc_mod,
        "_run_quiet",
        lambda cmd: "01c1;675c1234;Safari;UUID" if cmd[0] == "xattr" else "arm64",
    )
    res_approved = {c["name"]: c for c in svc._doctor_makemkv(fake_platform)}
    assert res_approved["makemkv_quarantine"]["status"] == "ok"
    assert res_approved["makemkv_quarantine"]["detail"] == "Gatekeeper approved"

    # Unapproved quarantine (0081) -> warn
    monkeypatch.setattr(
        svc_mod,
        "_run_quiet",
        lambda cmd: "0081;675c1234;Safari;UUID" if cmd[0] == "xattr" else "arm64",
    )
    res_warn = {c["name"]: c for c in svc._doctor_makemkv(fake_platform)}
    assert res_warn["makemkv_quarantine"]["status"] == "warn"


def test_doctor_macos_digihub_rules(monkeypatch):
    from arm.core import service as svc_mod

    monkeypatch.setattr(svc_mod.sys, "platform", "darwin")
    monkeypatch.setattr(svc_mod.os, "access", lambda p, m: True)
    monkeypatch.setattr(svc_mod.os, "listdir", lambda p: [])

    svc = svc_mod.ArmService()

    # Empty defaults export -> ok
    monkeypatch.setattr(svc_mod, "_run_quiet", lambda cmd: "")
    res_empty = {c["name"]: c for c in svc._doctor_macos()}
    assert res_empty["digihub"]["status"] == "ok"

    # All rules set to action=1 (Ignore) -> ok
    ignore_plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>'
        '<key>com.apple.digihub.cd.music.appeared</key><dict><key>action</key><integer>1</integer></dict>'
        '</dict></plist>'
    )
    monkeypatch.setattr(svc_mod, "_run_quiet", lambda cmd: ignore_plist)
    res_ignore = {c["name"]: c for c in svc._doctor_macos()}
    assert res_ignore["digihub"]["status"] == "ok"
    assert "Ignore" in res_ignore["digihub"]["detail"]

    # Active rule with action != 1 -> warn naming rule
    active_plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>'
        '<key>com.apple.digihub.dvd.video.appeared</key><dict><key>action</key><integer>5</integer></dict>'
        '</dict></plist>'
    )
    monkeypatch.setattr(svc_mod, "_run_quiet", lambda cmd: active_plist)
    res_active = {c["name"]: c for c in svc._doctor_macos()}
    assert res_active["digihub"]["status"] == "warn"
    assert "com.apple.digihub.dvd.video.appeared" in res_active["digihub"]["detail"]
