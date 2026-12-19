from __future__ import annotations

import importlib
from pathlib import Path
import sys

import pytest


def test_import_config_without_existing_files_or_abcde(tmp_path, monkeypatch):
    missing = tmp_path / "missing.yaml"
    monkeypatch.setenv("ARM_CONFIG_FILE", str(missing))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")

    import arm.config.config as cfg

    importlib.reload(cfg)
    assert not missing.exists()
    loaded = cfg.get_config()
    assert isinstance(loaded, dict)
    assert "LOGLEVEL" in loaded
    assert cfg.abcde_config == ""
    assert cfg.apprise_config == {}
    assert not missing.exists()


def test_default_config_paths_macos_vs_linux(tmp_path, monkeypatch):
    from arm.config.config import ArmConfigPaths, default_config_paths

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    mac = default_config_paths("darwin")
    lin = default_config_paths("linux")

    assert isinstance(mac, ArmConfigPaths)
    assert isinstance(lin, ArmConfigPaths)

    assert "Application Support/ARM" in str(mac.arm_yaml)
    assert mac.config_dir == mac.arm_yaml.parent
    assert mac.apprise_yaml == mac.config_dir / "apprise.yaml"
    assert mac.abcde_conf == mac.config_dir / "abcde.conf"
    assert mac.db_file == mac.config_dir / "arm.db"
    assert mac.runtime_dir == mac.config_dir / "run"
    assert "Library/Logs/ARM" in str(mac.log_dir)
    assert str(mac.raw_dir).endswith("Movies/ARM/raw")
    assert str(mac.transcode_dir).endswith("Movies/ARM/transcode")
    assert str(mac.completed_dir).endswith("Movies/ARM/completed")
    assert str(mac.music_dir).endswith("Music/ARM")

    assert str(lin.config_dir) == "/etc/arm/config"
    assert str(lin.arm_yaml) == "/etc/arm/config/arm.yaml"
    assert str(lin.apprise_yaml) == "/etc/arm/config/apprise.yaml"
    assert str(lin.abcde_conf) == "/etc/arm/config/abcde.conf"
    assert str(lin.db_file) == "/home/arm/db/arm.db"
    assert str(lin.log_dir) == "/home/arm/logs"
    assert str(lin.runtime_dir) == "/home/arm/run"
    assert str(lin.raw_dir) == "/home/arm/media/raw"
    assert str(lin.transcode_dir) == "/home/arm/media/transcode"
    assert str(lin.completed_dir) == "/home/arm/media/completed"
    assert str(lin.music_dir) == "/home/arm/music"


def test_load_config_merges_template_without_rewriting_file(tmp_path):
    from arm.config.config import load_config

    cfg_file = tmp_path / "arm.yaml"
    original = "ARM_NAME: TestRig\nWEBSERVER_PORT: 9090\n"
    cfg_file.write_text(original, encoding="utf-8")

    loaded = load_config(cfg_file)

    assert loaded["ARM_NAME"] == "TestRig"
    assert loaded["WEBSERVER_PORT"] == 9090
    assert "DATE_FORMAT" in loaded
    assert cfg_file.read_text(encoding="utf-8") == original


def test_reload_config_and_importlib_reload(tmp_path, monkeypatch):
    import arm.config.config as cfg

    cfg_file = tmp_path / "arm.yaml"
    cfg_file.write_text("LOGLEVEL: INFO\n", encoding="utf-8")
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))

    importlib.reload(cfg)
    assert cfg.arm_config["LOGLEVEL"] == "INFO"

    cfg_file.write_text("LOGLEVEL: DEBUG\n", encoding="utf-8")
    reloaded = cfg.reload_config()
    assert reloaded["LOGLEVEL"] == "DEBUG"
    assert cfg.arm_config["LOGLEVEL"] == "DEBUG"

    cfg_file.write_text("LOGLEVEL: WARNING\n", encoding="utf-8")
    importlib.reload(cfg)
    assert cfg.arm_config["LOGLEVEL"] == "WARNING"
    assert Path(cfg.arm_config_path) == cfg_file


def test_write_arm_config_roundtrip_and_comments(tmp_path):
    from arm.config.config import load_config, write_arm_config

    target = tmp_path / "nested" / "arm.yaml"
    sample = {
        "ARM_NAME": "MacStudio",
        "PREVENT_99": True,
        "WEBSERVER_PORT": 8080,
        "COMPLETED_PATH": str(tmp_path / "completed"),
        "CHOWN_USER": None,
    }

    write_arm_config(sample, target)

    text = target.read_text(encoding="utf-8")
    assert "# ARM (Automatic Ripping Machine) config file" in text
    assert "## Directory setup ##" in text

    reloaded = load_config(target)
    assert reloaded["ARM_NAME"] == "MacStudio"
    assert reloaded["PREVENT_99"] is True
    assert reloaded["WEBSERVER_PORT"] == 8080
    assert reloaded["COMPLETED_PATH"] == str(tmp_path / "completed")
    assert reloaded["CHOWN_USER"] is None


def test_lazy_proxies_load_abcde_and_apprise_when_present(tmp_path, monkeypatch):
    import arm.config.config as cfg

    abcde_file = tmp_path / "abcde.conf"
    abcde_file.write_text("OUTPUTTYPE=flac\n", encoding="utf-8")
    apprise_file = tmp_path / "apprise.yaml"
    apprise_file.write_text("urls:\n  - json://localhost\n", encoding="utf-8")
    cfg_file = tmp_path / "arm.yaml"
    cfg_file.write_text(
        f"ABCDE_CONFIG_FILE: {abcde_file}\nAPPRISE: {apprise_file}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))

    importlib.reload(cfg)
    assert cfg.abcde_config_path == str(abcde_file)
    assert cfg.abcde_config == "OUTPUTTYPE=flac\n"
    assert cfg.apprise_config_path == str(apprise_file)
    assert cfg.apprise_config == {"urls": ["json://localhost"]}

    with pytest.raises(AttributeError):
        _ = cfg.does_not_exist_attr


def test_partial_arm_yaml_on_darwin_uses_macos_defaults(tmp_path, monkeypatch):
    import arm.config.config as cfg

    monkeypatch.setattr(cfg.sys, "platform", "darwin")
    cfg_file = tmp_path / "arm.yaml"
    custom_completed = str(tmp_path / "custom-completed")
    cfg_file.write_text(
        f"ARM_NAME: MacMini\nCOMPLETED_PATH: {custom_completed}\n",
        encoding="utf-8",
    )

    loaded = cfg.load_config(cfg_file)
    mac_paths = cfg.default_config_paths("darwin")

    assert loaded["ARM_NAME"] == "MacMini"
    assert loaded["COMPLETED_PATH"] == custom_completed
    assert loaded["DBFILE"] == str(mac_paths.db_file)
    assert loaded["LOGPATH"].startswith(str(mac_paths.log_dir))
    assert loaded["RAW_PATH"].startswith(str(mac_paths.raw_dir))
    assert loaded["TRANSCODE_PATH"].startswith(str(mac_paths.transcode_dir))
    assert loaded["ABCDE_CONFIG_FILE"] == str(mac_paths.abcde_conf)
    assert loaded["APPRISE"] == str(mac_paths.apprise_yaml)
    assert "/home/arm/" not in loaded["DBFILE"]
    assert "/etc/arm/" not in loaded["ABCDE_CONFIG_FILE"]
