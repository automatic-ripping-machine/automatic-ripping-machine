"""Shared pytest fixtures isolating ARM config, database, and paths per test."""
from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import yaml
import pytest

import arm.config.config as cfg
import arm.db as arm_db

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = REPO_ROOT / "arm" / "migrations"


def pytest_configure(config):  # noqa: ARG001
    """Ensure collection-time config reads never touch the developer's host ARM config."""
    if not os.environ.get("ARM_CONFIG_FILE"):
        default_cfg = Path(tempfile.gettempdir()) / "arm-pytest-collection.yaml"
        if not default_cfg.exists():
            default_cfg.write_text("LOGLEVEL: INFO\n", encoding="utf-8")
        os.environ["ARM_CONFIG_FILE"] = str(default_cfg)


@pytest.fixture(autouse=True)
def isolated_arm_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate ARM config, SQLite WAL database, and media/log paths into tmp_path."""
    config_dir = tmp_path / "config"
    db_dir = tmp_path / "db"
    log_dir = tmp_path / "logs"
    raw_dir = tmp_path / "media" / "raw"
    transcode_dir = tmp_path / "media" / "transcode"
    completed_dir = tmp_path / "media" / "completed"
    music_dir = tmp_path / "music"

    for directory in (config_dir, db_dir, log_dir, raw_dir, transcode_dir, completed_dir, music_dir):
        directory.mkdir(parents=True, exist_ok=True)

    db_file = db_dir / "arm.db"
    config_yaml = config_dir / "arm.yaml"

    test_config = {
        "INSTALLPATH": str(REPO_ROOT),
        "DBFILE": str(db_file),
        "LOGPATH": str(log_dir),
        "RAW_PATH": str(raw_dir),
        "TRANSCODE_PATH": str(transcode_dir),
        "COMPLETED_PATH": str(completed_dir),
        "MUSIC_PATH": str(music_dir),
        "ABCDE_CONFIG_FILE": str(config_dir / "abcde.conf"),
        "APPRISE": str(config_dir / "apprise.yaml"),
        "WEBSERVER_IP": "127.0.0.1",
        "WEBSERVER_PORT": 8080,
    }
    config_yaml.write_text(yaml.safe_dump(test_config, sort_keys=False), encoding="utf-8")

    monkeypatch.setenv("ARM_CONFIG_FILE", str(config_yaml))
    cfg.reload_config(config_yaml)

    db_url = f"sqlite:///{db_file}"
    arm_db.run_migrations(db_url, MIGRATIONS_DIR)
    arm_db.init_db(db_url)

    yield

    if arm_db._session_factory is not None:
        try:
            arm_db._session_factory.remove()
        except RuntimeError:
            pass
    if arm_db._standalone_session_factory is not None:
        try:
            arm_db._standalone_session_factory.remove()
        except RuntimeError:
            pass
    if arm_db._engine is not None:
        arm_db._engine.dispose()
    arm_db._session_factory = None
    arm_db._standalone_session_factory = None
    arm_db._engine = None

    if sys.modules.get("arm.ui") is not None:
        sys.modules["arm.ui"]._app = None
