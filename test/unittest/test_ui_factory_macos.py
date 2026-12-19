from __future__ import annotations

import os
import subprocess
import sys


def test_server_util_cpu_temp_missing_sensors(monkeypatch):
    from arm.ui.settings import ServerUtil as su_mod

    monkeypatch.setattr(su_mod.sys, "platform", "linux")
    monkeypatch.delattr("psutil.sensors_temperatures", raising=False)
    su = su_mod.ServerUtil.__new__(su_mod.ServerUtil)
    su.get_cpu_temp()  # must not raise AttributeError
    assert su.cpu_temp is None


def test_create_app_registers_blueprints_without_import_side_effects(tmp_path, monkeypatch):
    monkeypatch.setenv("ARM_CONFIG_FILE", str(tmp_path / "arm.yaml"))
    import arm.ui
    monkeypatch.setattr(arm.ui, "_app", None)
    from arm.ui import create_app

    app = create_app()
    assert "route_jobs" in app.blueprints
    assert "route_auth" in app.blueprints
    assert "route_settings" in app.blueprints


def test_import_arm_ui_has_no_app_creation_side_effects(tmp_path, monkeypatch):
    script = (
        "import os, sys\n"
        f"os.environ['ARM_CONFIG_FILE'] = {str(tmp_path / 'arm.yaml')!r}\n"
        "import arm.ui\n"
        "assert arm.ui._app is None\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stderr:\n{result.stderr}"


def test_get_processor_name_darwin_returns_str(monkeypatch):
    from arm.ui import utils as ui_utils

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"Apple M2 Max\n")
    result = ui_utils.get_processor_name()
    assert isinstance(result, str)
    assert result == "Apple M2 Max"


def test_fix_permissions_defaults_uid_gid_to_current_process(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import arm.ui
    monkeypatch.setattr(arm.ui, "_app", None)
    from arm.ui import create_app, utils as ui_utils

    monkeypatch.setenv("ARM_CONFIG_FILE", str(tmp_path / "arm.yaml"))
    app = create_app()

    media_dir = tmp_path / "completed" / "TestMovie (2024)"
    media_dir.mkdir(parents=True)
    (media_dir / "movie.mkv").write_text("data")

    fake_job = SimpleNamespace(
        path=str(media_dir),
        logfile="test.log",
        title="TestMovie",
        year="2024",
        config=SimpleNamespace(
            CHMOD_VALUE="755",
            SET_MEDIA_OWNER=True,
            CHOWN_USER="",
            CHOWN_GROUP="",
            COMPLETED_PATH=str(tmp_path / "completed"),
        ),
    )

    chown_calls = []
    monkeypatch.setattr(ui_utils, "job_id_validator", lambda j_id: None)
    monkeypatch.setattr(ui_utils, "Job", SimpleNamespace(query=SimpleNamespace(get=lambda j_id: fake_job)))
    monkeypatch.setattr(os, "chmod", lambda path, mode: None)
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: chown_calls.append((path, uid, gid)))

    with app.app_context():
        result = ui_utils.fix_permissions(1)

    assert result["success"] is True
    assert chown_calls
    for _, uid, gid in chown_calls:
        assert uid == os.getuid()
        assert gid == os.getgid()
