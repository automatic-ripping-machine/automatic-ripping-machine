"""Unit tests for the ARM CLI core, setup, config, and drive commands."""

from __future__ import annotations

import json
import os
from pathlib import Path

from click.testing import CliRunner
import pytest

import arm.config.config as arm_cfg
import arm.db as arm_db


@pytest.fixture
def isolated_cli_env(tmp_path, monkeypatch):
    """Provide an isolated ARM_CONFIG_FILE and SQLite database for CLI tests."""
    db_path = tmp_path / "arm.db"
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "arm.yaml"
    cfg_path.write_text(
        f'LOGPATH: "{log_dir}{os.sep}"\n'
        f'DBFILE: "{db_path}"\n'
        "AUTO_EJECT: true\n"
        'VIDEOTYPE: "auto"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_path))
    arm_cfg.load_config(cfg_path)
    engine = arm_db.init_db(f"sqlite:///{db_path}")
    arm_db.Base.metadata.create_all(engine)
    return tmp_path, cfg_path, db_path


def test_cli_root_registers_expected_commands():
    from arm.cli.main import cli

    runner = CliRunner()
    res = runner.invoke(cli, ["--help"])
    assert res.exit_code == 0
    for cmd in ("init", "doctor", "config", "drives", "eject"):
        assert cmd in res.output


def test_cli_doctor_json_and_rosetta_warning(monkeypatch):
    from arm.cli.main import cli

    monkeypatch.setattr(
        "arm.core.service.ArmService.run_doctor",
        lambda self: {
            "ok": False,
            "warnings": ["HandBrakeCLI is x86_64 under Rosetta 2"],
            "checks": [],
        },
    )
    res = CliRunner().invoke(cli, ["doctor", "--json"])
    assert res.exit_code == 0
    assert "Rosetta 2" in res.output


def test_cli_doctor_rich_table(monkeypatch):
    from arm.cli.main import cli

    monkeypatch.setattr(
        "arm.core.service.ArmService.run_doctor",
        lambda self: {
            "platform": "darwin",
            "arch": "arm64",
            "ok": True,
            "checks": [
                {"name": "bin_HandBrakeCLI", "status": "ok", "detail": "/opt/homebrew/bin/HandBrakeCLI"},
                {"name": "makemkv_arch", "status": "warn", "detail": "Running x86_64 under Rosetta 2"},
            ],
        },
    )
    res = CliRunner().invoke(cli, ["doctor"])
    assert res.exit_code == 0
    assert "HandBrakeCLI" in res.output
    assert "Rosetta 2" in res.output


def test_cli_init_macos_creates_config_apprise_db_and_scans(tmp_path, monkeypatch):
    from arm.cli.main import cli

    cfg_dir = tmp_path / "config"
    arm_yaml = cfg_dir / "arm.yaml"
    media_dir = tmp_path / "media"
    monkeypatch.setenv("ARM_CONFIG_FILE", str(arm_yaml))
    monkeypatch.setattr("sys.platform", "darwin")

    scanned = []
    monkeypatch.setattr(
        "arm.core.service.ArmService.scan_drives",
        lambda self: scanned.append(True) or [
            {"drive_id": 1, "mount": "/dev/disk2", "maker": "ASUS", "model": "BW-16D1HT"}
        ],
    )

    res = CliRunner().invoke(cli, ["init", "--media-dir", str(media_dir), "--non-interactive"])
    assert res.exit_code == 0, res.output

    assert arm_yaml.is_file()
    assert (cfg_dir / "apprise.yaml").is_file()
    assert (media_dir / "raw").is_dir()
    assert (media_dir / "transcode").is_dir()
    assert (media_dir / "completed").is_dir()
    assert scanned == [True]

    loaded = arm_cfg.load_config(arm_yaml)
    assert loaded["HB_PRESET_DVD"] == "H.265 Apple VideoToolbox 1080p"
    assert loaded["HB_PRESET_BD"] == "H.265 Apple VideoToolbox 1080p"
    assert loaded["HB_PRESET_UHD"] == "H.265 Apple VideoToolbox 2160p 4K"
    assert loaded["FFMPEG_CLI"] == "ffmpeg"
    assert loaded["FFMPEG_LOCAL"] == "ffmpeg"
    assert loaded["WEBSERVER_IP"] == "127.0.0.1"
    assert loaded["AUDIO_RIPPER"] == "native"
    assert loaded["AUDIO_FORMAT"] == "flac"

    db_file = Path(loaded["DBFILE"])
    assert db_file.is_file()
    migrations_dir = Path(arm_db.__file__).resolve().parent / "migrations"
    assert arm_db.get_db_revision(f"sqlite:///{db_file}") == arm_db.get_head_revision(migrations_dir)

    from arm.models.system_info import SystemInfo
    from arm.models.user import User

    with arm_db.session_scope() as session:
        users = session.query(User).all()
        infos = session.query(SystemInfo).all()
        assert len(users) == 1
        assert users[0].email == "admin"
        assert len(infos) == 1


def test_cli_config_path_get_set_edit(isolated_cli_env, monkeypatch):
    from arm.cli.main import cli

    _, cfg_path, _ = isolated_cli_env
    runner = CliRunner()

    res_path = runner.invoke(cli, ["config", "path"])
    assert res_path.exit_code == 0
    assert str(cfg_path) in res_path.output

    res_get = runner.invoke(cli, ["config", "get", "VIDEOTYPE"])
    assert res_get.exit_code == 0
    assert "auto" in res_get.output

    res_missing = runner.invoke(cli, ["config", "get", "NON_EXISTENT_KEY_XYZ"])
    assert res_missing.exit_code != 0

    res_set_bool = runner.invoke(cli, ["config", "set", "AUTO_EJECT", "false"])
    assert res_set_bool.exit_code == 0
    assert arm_cfg.reload_config(cfg_path)["AUTO_EJECT"] is False

    res_set_int = runner.invoke(cli, ["config", "set", "MINLENGTH", "600"])
    assert res_set_int.exit_code == 0
    assert arm_cfg.reload_config(cfg_path)["MINLENGTH"] == 600

    edited = []
    monkeypatch.setattr("click.edit", lambda filename=None, **kw: edited.append(filename))
    res_edit = runner.invoke(cli, ["config", "edit"])
    assert res_edit.exit_code == 0
    assert edited == [str(cfg_path)]


def test_cli_drives_list_scan_and_json(isolated_cli_env, monkeypatch):
    from arm.cli.main import cli

    sample = [
        {
            "drive_id": 1,
            "name": "ASUS_123",
            "mount": "/dev/disk2",
            "maker": "ASUS",
            "model": "BW-16D1HT",
            "read_cd": True,
            "read_dvd": True,
            "read_bd": True,
            "tray_status": 4,
            "stale": False,
            "processing": False,
            "job_id_current": None,
        }
    ]
    monkeypatch.setattr("arm.core.service.ArmService.list_drives", lambda self: sample)
    monkeypatch.setattr("arm.core.service.ArmService.scan_drives", lambda self: sample)

    runner = CliRunner()
    res_json = runner.invoke(cli, ["drives", "--json"])
    assert res_json.exit_code == 0
    parsed = json.loads(res_json.output)
    assert parsed[0]["mount"] == "/dev/disk2"

    res_scan = runner.invoke(cli, ["drives", "--scan"])
    assert res_scan.exit_code == 0
    assert "/dev/disk2" in res_scan.output
    assert "ASUS" in res_scan.output


def test_cli_eject_explicit_sole_and_errors(isolated_cli_env, monkeypatch):
    from arm.cli.main import cli

    calls = []
    monkeypatch.setattr(
        "arm.core.service.ArmService.eject_drive",
        lambda self, target, mode="eject": calls.append((target, mode)) or True,
    )
    monkeypatch.setattr(
        "arm.core.service.ArmService.list_drives",
        lambda self: [{"drive_id": 1, "mount": "/dev/disk2", "stale": False}],
    )

    runner = CliRunner()
    res_sole = runner.invoke(cli, ["eject"])
    assert res_sole.exit_code == 0
    assert calls[-1] == (1, "eject")

    res_close = runner.invoke(cli, ["eject", "/dev/disk2", "--close"])
    assert res_close.exit_code == 0
    assert calls[-1] == ("/dev/disk2", "close")

    res_toggle = runner.invoke(cli, ["eject", "1", "--toggle"])
    assert res_toggle.exit_code == 0
    assert calls[-1] == ("1", "toggle")

    res_conflict = runner.invoke(cli, ["eject", "1", "--close", "--toggle"])
    assert res_conflict.exit_code != 0

    monkeypatch.setattr("arm.core.service.ArmService.list_drives", lambda self: [])
    res_none = runner.invoke(cli, ["eject"])
    assert res_none.exit_code != 0

    monkeypatch.setattr(
        "arm.core.service.ArmService.list_drives",
        lambda self: [
            {"drive_id": 1, "mount": "/dev/disk2", "stale": False},
            {"drive_id": 2, "mount": "/dev/disk3", "stale": False},
        ],
    )
    res_multi = runner.invoke(cli, ["eject"])
    assert res_multi.exit_code != 0
