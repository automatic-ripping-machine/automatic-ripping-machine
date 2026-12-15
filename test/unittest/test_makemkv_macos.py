"""Unit tests for pure-Python MakeMKV key updater and macOS MakeMKV integration."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests


def test_update_makemkv_key_writes_macos_settings_conf(tmp_path):
    from arm.ripper.makemkv_key import update_makemkv_key

    conf = tmp_path / "settings.conf"
    assert update_makemkv_key(conf, perma_key="T-TEST-KEY") is True
    assert 'app_Key = "T-TEST-KEY"' in conf.read_text(encoding="utf-8")


def test_update_makemkv_key_replaces_existing_and_preserves_other_lines(tmp_path):
    from arm.ripper.makemkv_key import update_makemkv_key

    conf = tmp_path / "Library" / "MakeMKV" / "settings.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text('app_DataDir = "/tmp/data"\napp_Key = "T-OLD-KEY"\napp_ShowDebug = "1"\n', encoding="utf-8")

    assert update_makemkv_key(conf, perma_key="M-NEW-PERMA-KEY") is True
    content = conf.read_text(encoding="utf-8")
    assert 'app_DataDir = "/tmp/data"' in content
    assert 'app_Key = "M-NEW-PERMA-KEY"' in content
    assert "T-OLD-KEY" not in content
    assert 'app_ShowDebug = "1"' in content


def test_update_makemkv_key_rejects_invalid_serial_and_malformed_conf(tmp_path):
    from arm.ripper.makemkv_key import update_makemkv_key

    conf = tmp_path / "settings.conf"
    assert update_makemkv_key(conf, perma_key="INVALID_KEY") is False
    assert not conf.exists()

    conf.write_text("app_Key = unquoted\n", encoding="utf-8")
    assert update_makemkv_key(conf, perma_key="T-VALID-KEY") is False
    assert conf.read_text(encoding="utf-8") == "app_Key = unquoted\n"


def test_update_makemkv_key_fetches_beta_key(monkeypatch, tmp_path):
    from arm.ripper.makemkv_key import update_makemkv_key

    beta_key = "T-" + ("a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0u1V2w3X4y5Z6@7a8b9c0d1e2f3"[:66])
    assert len(beta_key) == 68

    class FakeResponse:
        text = f"<html><body>Current beta key: <code>{beta_key}</code></body></html>"

        def raise_for_status(self):
            return None

    monkeypatch.setattr("requests.get", lambda url, timeout=15.0: FakeResponse())
    conf = tmp_path / "settings.conf"
    assert update_makemkv_key(conf) is True
    assert f'app_Key = "{beta_key}"' in conf.read_text(encoding="utf-8")


def test_update_makemkv_key_network_failure_returns_false(monkeypatch, tmp_path):
    from arm.ripper.makemkv_key import update_makemkv_key

    def raise_err(url, timeout=15.0):
        raise requests.ConnectionError("network down")

    monkeypatch.setattr("requests.get", raise_err)
    conf = tmp_path / "settings.conf"
    assert update_makemkv_key(conf) is False
    assert not conf.exists()


def test_macos_resolve_makemkv_disc_arg_maps_rdisk_to_disc_index(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    drv_output = 'DRV:0,2,999,0,"BD-RE HL-DT-ST","","/dev/rdisk2"\nDRV:1,2,999,0,"DVD-ROM","","/dev/rdisk4"\n'
    monkeypatch.setattr("subprocess.check_output", lambda *a, **kw: drv_output.encode())
    assert MacOSPlatform().resolve_makemkv_disc_arg("/dev/disk4") == "disc:1"


def test_macos_resolve_makemkv_disc_arg_falls_back_to_f_list(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    def fake_check_output(cmd, *a, **kw):
        if "info" in cmd:
            return b'MSG:1005,0,1,"started"\n'
        if "f" in cmd and "--list" in cmd:
            return b"00: /IOBDServices/7A9C1234, /dev/rdisk2, HL-DT-ST BD-RE\n"
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr("subprocess.check_output", fake_check_output)
    assert MacOSPlatform().resolve_makemkv_disc_arg("/dev/disk2") == "disc:0"


def test_macos_resolve_makemkv_disc_arg_falls_back_to_dev_rdisk_on_error(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    def raise_oserror(*a, **kw):
        raise FileNotFoundError("makemkvcon not found")

    monkeypatch.setattr("subprocess.check_output", raise_oserror)
    assert MacOSPlatform().resolve_makemkv_disc_arg("/dev/disk2") == "dev:/dev/rdisk2"


def test_makemkv_prep_mkv_and_key_present_use_platform(monkeypatch, tmp_path):
    from arm.ripper import makemkv

    conf = tmp_path / "Library" / "MakeMKV" / "settings.conf"
    fake_platform = SimpleNamespace(
        makemkv_settings_path=lambda: conf,
        resolve_makemkv_binary=lambda: Path("/Applications/MakeMKV.app/Contents/MacOS/makemkvcon"),
        resolve_makemkv_disc_arg=lambda dev: "disc:0",
    )
    monkeypatch.setattr(makemkv, "get_platform", lambda: fake_platform)
    monkeypatch.setitem(makemkv.cfg.arm_config, "MAKEMKV_PERMA_KEY", "T-MACOS-KEY")

    makemkv.prep_mkv()
    assert 'app_Key = "T-MACOS-KEY"' in conf.read_text(encoding="utf-8")
    assert makemkv._makemkv_key_present() is True


def test_makemkv_prep_mkv_falls_back_to_existing_key_on_url_error(monkeypatch, tmp_path):
    from arm.ripper import makemkv

    conf = tmp_path / "settings.conf"
    conf.write_text('app_Key = "T-EXISTING-KEY"\n', encoding="utf-8")
    fake_platform = SimpleNamespace(makemkv_settings_path=lambda: conf)
    monkeypatch.setattr(makemkv, "get_platform", lambda: fake_platform)
    monkeypatch.setitem(makemkv.cfg.arm_config, "MAKEMKV_PERMA_KEY", "")
    monkeypatch.setattr(makemkv, "update_makemkv_key", lambda path, perma_key="": False)

    # Should not raise because existing key is present
    makemkv.prep_mkv()

    # Without existing key, should raise UpdateKeyRunTimeError
    conf.unlink()
    with pytest.raises(makemkv.UpdateKeyRunTimeError):
        makemkv.prep_mkv()


def test_makemkv_run_uses_platform_binary(monkeypatch):
    from arm.ripper import makemkv

    fake_bin = Path("/Applications/MakeMKV.app/Contents/MacOS/makemkvcon")
    fake_platform = SimpleNamespace(resolve_makemkv_binary=lambda: fake_bin)
    monkeypatch.setattr(makemkv, "get_platform", lambda: fake_platform)

    recorded_cmds = []

    class FakeProc:
        pid = 1234
        returncode = 0
        stdout = iter(['MSG:1005,0,1,"MakeMKV started","%1 started","MakeMKV"\n'])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_popen(cmd, **kw):
        recorded_cmds.append(cmd)
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    msgs = list(makemkv.run(["info", "disc:0"], makemkv.OutputType.MSG))
    assert len(msgs) == 1
    assert recorded_cmds[0][0] == str(fake_bin)


def test_makemkv_matches_rdisk_drv_to_disk_job_and_falls_back(tmp_path, monkeypatch):
    import arm.db as arm_db
    from arm.models.system_drives import SystemDrives
    from arm.ripper import makemkv

    db_path = tmp_path / "arm.db"
    engine = arm_db.init_db(f"sqlite:///{db_path}")
    arm_db.Base.metadata.create_all(engine)
    session = arm_db.get_session()

    drive = SystemDrives()
    drive.mount = "/dev/disk2"
    drive.mdisc = None
    drive.stale = False
    session.add(drive)
    session.commit()

    class FakeJob:
        job_id = 1
        devpath = "/dev/disk2"
        disctype = "bluray"
        title = "TEST_BD"
        drive = None
        config = SimpleNamespace(
            RIPMETHOD="mkv",
            RAW_PATH=str(tmp_path / "raw"),
            MINLENGTH=120,
            MAXLENGTH=99999,
            MKV_ARGS="",
        )

        def eject(self):
            return None

    fake_job = FakeJob()

    def fake_refresh(obj):
        obj.drive = session.query(SystemDrives).filter_by(mount="/dev/disk2").one()

    monkeypatch.setattr(makemkv.db.session, "refresh", fake_refresh)
    monkeypatch.setattr(makemkv, "prep_mkv", lambda: None)
    monkeypatch.setattr(makemkv, "setup_rawpath", lambda j, p: str(tmp_path / "raw"))
    monkeypatch.setattr(
        makemkv,
        "get_drives",
        lambda j: [SimpleNamespace(attached=True, index=0, mount="/dev/rdisk2")],
    )

    seen_mkv_calls = []

    def fake_makemkv_mkv(j, rawpath):
        seen_mkv_calls.append((j.drive.mdisc, rawpath))

    monkeypatch.setattr(makemkv, "makemkv_mkv", fake_makemkv_mkv)
    makemkv.makemkv(fake_job)
    assert fake_job.drive.mdisc == 0
    assert seen_mkv_calls == [(0, str(tmp_path / "raw"))]


def test_makemkv_mkv_resolves_mdisc_fallback_when_drive_none(tmp_path, monkeypatch):
    from arm.ripper import makemkv

    fake_platform = SimpleNamespace(resolve_makemkv_disc_arg=lambda dev: "disc:1")
    monkeypatch.setattr(makemkv, "get_platform", lambda: fake_platform)
    monkeypatch.setattr(makemkv.utils, "get_drive_mode", lambda dev: "auto")

    seen_indices = []
    monkeypatch.setattr(makemkv, "get_track_info", lambda idx, j: seen_indices.append(idx))
    monkeypatch.setattr(makemkv, "process_single_tracks", lambda j, r, m: None)

    job = SimpleNamespace(
        job_id=2,
        devpath="/dev/disk2",
        drive=None,
        config=SimpleNamespace(MAINFEATURE=False, MAXLENGTH=90000),
    )
    makemkv.makemkv_mkv(job, str(tmp_path))
    assert seen_indices == [1]
