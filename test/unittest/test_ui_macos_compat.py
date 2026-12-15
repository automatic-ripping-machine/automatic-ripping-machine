"""Tests for localhost Flask UI macOS compatibility and `arm web` command."""

from __future__ import annotations

import os
import signal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from arm.os_platform.base import HwEncoderCapabilities


@pytest.fixture
def ui_client(monkeypatch, tmp_path):
    """Create a Flask test client with an isolated SQLite DB and login disabled."""
    cfg_file = tmp_path / "arm.yaml"
    cfg_file.write_text(f"DBFILE: {tmp_path / 'arm.db'}\n")
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))

    import arm.ui

    monkeypatch.setattr(arm.ui, "_app", None)
    from arm.ui import app, db, utils as ui_utils
    import arm.ui.routes  # noqa: F401

    monkeypatch.setattr(ui_utils, "metadata_selector", lambda *args, **kwargs: None)
    with app.app_context():
        db.create_all()
        app.config.update(TESTING=True, LOGIN_DISABLED=True)
        yield app, db, app.test_client()
        db.session.rollback()
        db.session.remove()


def test_arm_web_cli_runs_waitress_and_opens_browser(monkeypatch):
    """`arm web` starts the Flask app via waitress and opens the browser when `--open` is passed."""
    from arm.cli.main import cli
    import arm.cli.commands_web as commands_web
    import arm.runui as runui
    import arm.ui as arm_ui
    import waitress

    fake_app = MagicMock()
    startup_calls = []
    serve_calls = []
    opened_urls = []

    monkeypatch.setattr(arm_ui, "create_app", lambda: fake_app)
    monkeypatch.setattr(runui, "startup", lambda flask_app=None: startup_calls.append(flask_app))
    monkeypatch.setattr(
        waitress,
        "serve",
        lambda flask_app, host=None, port=None, threads=None: serve_calls.append(
            (flask_app, host, port, threads)
        ),
    )
    monkeypatch.setattr(commands_web.webbrowser, "open", lambda url: opened_urls.append(url) or True)

    result = CliRunner().invoke(cli, ["web", "--host", "127.0.0.1", "--port", "9090", "--open"])

    assert result.exit_code == 0, result.output
    assert startup_calls == [fake_app]
    assert opened_urls == ["http://127.0.0.1:9090"]
    assert serve_calls == [(fake_app, "127.0.0.1", 9090, 40)]


def test_runui_get_host_defaults_to_localhost_on_darwin(monkeypatch):
    """On macOS, `x.x.x.x` or empty WEBSERVER_IP defaults to 127.0.0.1 without auto-detect."""
    import sys
    import arm.core.utils as core_utils
    import arm.runui as runui

    utils_mod = sys.modules.get("arm.core.utils", core_utils)
    arm_cfg = {"WEBSERVER_IP": "x.x.x.x"}
    monkeypatch.setattr(runui, "cfg", SimpleNamespace(arm_config=arm_cfg))
    monkeypatch.setattr(runui, "is_docker", lambda: False)
    monkeypatch.setattr(
        utils_mod,
        "get_local_ip",
        lambda: pytest.fail("get_local_ip should not be called on darwin for x.x.x.x/empty"),
    )

    monkeypatch.setattr(runui.sys, "platform", "darwin")
    arm_cfg["WEBSERVER_IP"] = "x.x.x.x"
    assert runui.get_host() == "127.0.0.1"

    arm_cfg["WEBSERVER_IP"] = ""
    assert runui.get_host() == "127.0.0.1"

    arm_cfg["WEBSERVER_IP"] = "127.0.0.2"
    assert runui.get_host() == "127.0.0.2"

    monkeypatch.setattr(runui.sys, "platform", "linux")
    arm_cfg["WEBSERVER_IP"] = "x.x.x.x"
    monkeypatch.setattr(utils_mod, "get_local_ip", lambda: "10.0.0.42")
    assert runui.get_host() == "10.0.0.42"


def test_manual_drive_route_uses_arm_service_without_docker_wrapper(ui_client, monkeypatch):
    """GET /drive/manual/<id> spawns ArmService.start_rip(background=True) without docker_arm_wrapper.sh."""
    _app, _db, client = ui_client
    from arm.core.service import ArmService
    import arm.ui.settings.settings as settings_routes

    called = []
    monkeypatch.setattr(
        ArmService,
        "start_rip",
        lambda self, dev, **kw: called.append((dev, kw)) or 999,
    )
    monkeypatch.setattr(
        settings_routes.subprocess,
        "Popen",
        lambda *a, **kw: pytest.fail("docker_arm_wrapper.sh Popen should not be called"),
    )
    fake_query = MagicMock()
    fake_query.filter_by.return_value.first.return_value = SimpleNamespace(
        drive_id=1, mount="/dev/disk4", name="External BD"
    )
    monkeypatch.setattr(settings_routes.SystemDrives, "query", fake_query)

    resp = client.get("/drive/manual/1")
    assert resp.status_code == 302
    assert called == [("/dev/disk4", {"background": True})]


def test_check_hw_transcode_support_detects_videotoolbox_on_darwin(ui_client, monkeypatch):
    """check_hw_transcode_support reports Apple VideoToolbox via platform backend on macOS."""
    import arm.ui.settings.settings as settings_routes

    monkeypatch.setattr(settings_routes.sys, "platform", "darwin")
    fake_platform = SimpleNamespace(
        detect_hw_encoders=lambda hb, ff: HwEncoderCapabilities(vt_h264=True, vt_h265=False)
    )
    monkeypatch.setattr(settings_routes, "get_platform", lambda: fake_platform)

    support = settings_routes.check_hw_transcode_support()
    assert support["videotoolbox"] is True
    assert support["nvidia"] is False
    assert support["intel"] is False
    assert support["amd"] is False


def test_sysinfo_template_renders_videotoolbox_status(ui_client):
    """sysinfo.html displays Apple VideoToolbox hardware transcoding status."""
    app, _db, _client = ui_client
    from flask import render_template

    with app.test_request_context("/settings"):
        html = render_template(
            "settings/sysinfo.html",
            server=SimpleNamespace(
                name="mac",
                description="macOS",
                cpu="Apple M2",
                mem_total=16,
                storage_transcode_free=100,
                storage_completed_free=100,
            ),
            serverutil=SimpleNamespace(
                cpu_temp=None,
                cpu_util=10,
                memory_free=8,
                memory_used=8,
                memory_percent=50,
                storage_transcode_percent=20,
                storage_transcode_free=100,
                storage_completed_percent=20,
                storage_completed_free=100,
            ),
            stats={"hw_support": {"intel": False, "nvidia": False, "amd": False, "videotoolbox": True}},
            arm_path="/tmp/arm",
            media_path="/tmp/media",
        )
    assert "Apple VideoToolbox" in html


def test_restart_ui_does_not_execute_pkill(ui_client, monkeypatch):
    """restart_ui never executes `pkill python3` and signals only the current process."""
    import subprocess
    import arm.ui.json_api as json_api

    killed = []
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda *a, **kw: pytest.fail("pkill python3 must never be executed"),
    )
    monkeypatch.setattr(json_api.os, "kill", lambda pid, sig: killed.append((pid, sig)))

    result = json_api.restart_ui()
    assert killed == [(os.getpid(), signal.SIGTERM)]
    assert result["success"] is True


def test_import_movie_add_does_not_hardcode_sr0(ui_client, monkeypatch, tmp_path):
    """import_movie_add creates Job() without hardcoding '/dev/sr0'."""
    import re

    _app, _db, _client = ui_client
    import arm.ui.utils as ui_utils

    movie_dir = tmp_path / "Sample Movie (2024)"
    movie_dir.mkdir()
    (movie_dir / "movie.mkv").write_bytes(b"0")

    monkeypatch.setattr(ui_utils, "job_dupe_check", lambda crc: (False, None))
    monkeypatch.setattr(ui_utils.os, "listdir", lambda p: ["movie.mkv"])
    monkeypatch.setattr(ui_utils.db.session, "add", lambda obj: None)
    monkeypatch.setattr(ui_utils.db.session, "commit", lambda: None)

    created_args = []
    real_job = ui_utils.Job

    def _capture_job(*args, **kwargs):
        created_args.append((args, kwargs))
        return real_job(*args, **kwargs)

    monkeypatch.setattr(ui_utils, "Job", _capture_job)

    movie_group = re.match(r"^(.*) \((\d{4})\)$", "Sample Movie (2024)")
    ui_utils.import_movie_add("poster.jpg", "tt0000000", movie_group, str(movie_dir))
    assert created_args == [((), {})]


def test_startup_then_home_page_has_no_detached_ui_settings(monkeypatch, tmp_path):
    """GET / succeeds after runui.startup() commits and exits its app context."""
    from pathlib import Path
    import arm.config.config as cfg_mod
    import arm.db as arm_db
    from arm.models.system_info import SystemInfo
    from arm.models.ui_settings import UISettings
    from arm.models.user import User
    import arm.runui as runui
    import arm.ui as ui_mod
    import arm.ui.settings.DriveUtils as drive_utils

    db_file = tmp_path / "arm.db"
    raw_dir = tmp_path / "raw"
    transcode_dir = tmp_path / "transcode"
    completed_dir = tmp_path / "completed"
    log_dir = tmp_path / "logs"
    for directory in (raw_dir, transcode_dir, completed_dir, log_dir):
        directory.mkdir(parents=True, exist_ok=True)

    cfg_file = tmp_path / "arm.yaml"
    cfg_file.write_text(
        f"DBFILE: {db_file}\n"
        f"RAW_PATH: {raw_dir}/\n"
        f"TRANSCODE_PATH: {transcode_dir}/\n"
        f"COMPLETED_PATH: {completed_dir}/\n"
        f"LOGPATH: {log_dir}/\n"
        "DISABLE_LOGIN: true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))
    cfg_mod.reload_config(cfg_file)

    db_url = f"sqlite:///{db_file}"
    migrations_dir = Path(arm_db.__file__).resolve().parent / "migrations"
    arm_db.init_db(db_url)
    arm_db.run_migrations(db_url, migrations_dir)
    with arm_db.session_scope() as session:
        if session.query(User).count() == 0:
            session.add(User(email="admin", password=b"pw", hashed=b"salt"))
        if session.query(SystemInfo).count() == 0:
            session.add(SystemInfo())
        if session.query(UISettings).count() == 0:
            session.add(UISettings(True, True, "spacelab", "en", 2000, 100, 6500))

    monkeypatch.setattr(ui_mod, "_app", None)
    monkeypatch.setattr(drive_utils, "get_platform", lambda: SimpleNamespace(list_optical_drives=lambda: []))

    flask_app = ui_mod.create_app(cfg_file)
    flask_app.config.update(TESTING=True, LOGIN_DISABLED=True)
    runui.startup(flask_app)

    assert isinstance(flask_app.jinja_env.globals["armui_cfg"], dict)
    resp = flask_app.test_client().get("/")
    assert resp.status_code == 200
    assert b"DetachedInstanceError" not in resp.data
    assert b"This page does" not in resp.data
    assert b"setInterval(refreshJobs," in resp.data


def test_get_volume_space_uses_macos_purgeable_and_falls_back(monkeypatch, tmp_path):
    """get_volume_space includes APFS purgeable space on darwin and falls back to psutil when unavailable."""
    from arm.core import utils as core_utils

    fake_usage = SimpleNamespace(total=4_000_000_000_000, free=18_100_000_000, percent=99.5)
    monkeypatch.setattr(core_utils.psutil, "disk_usage", lambda _p: fake_usage)
    monkeypatch.setattr(core_utils.sys, "platform", "darwin")

    monkeypatch.setattr(
        core_utils,
        "_macos_foundation_volume_space",
        lambda _p: (4_000_000_000_000, 1_400_000_000_000),
    )
    total, avail, pct = core_utils.get_volume_space(tmp_path)
    assert total == 4_000_000_000_000
    assert avail == 1_400_000_000_000
    assert pct == 65.0

    monkeypatch.setattr(core_utils, "_macos_foundation_volume_space", lambda _p: None)
    total_fb, avail_fb, pct_fb = core_utils.get_volume_space(tmp_path)
    assert (total_fb, avail_fb, pct_fb) == (4_000_000_000_000, 18_100_000_000, 99.5)


def test_serverutil_and_sysinfo_render_tb_on_darwin(ui_client, monkeypatch, tmp_path):
    """ServerUtil uses SI GB on darwin and sysinfo.html formats >=1000 GB as TB."""
    from flask import render_template
    from arm.ui.settings import ServerUtil as su_mod

    app, _db, _client = ui_client
    monkeypatch.setattr(su_mod.sys, "platform", "darwin")
    monkeypatch.setattr(
        su_mod,
        "get_volume_space",
        lambda _p: (4_000_000_000_000, 1_400_000_000_000, 65.0),
    )
    util = su_mod.ServerUtil.__new__(su_mod.ServerUtil)
    free_gb, pct = util.get_disk_space(str(tmp_path))
    assert free_gb == 1400.0
    assert pct == 65.0

    with app.test_request_context("/"):
        html = render_template(
            "settings/sysinfo.html",
            server=SimpleNamespace(
                name="mac",
                description="macOS",
                cpu="Apple Silicon",
                mem_total=32,
                storage_transcode_free=1400.0,
                storage_completed_free=100.0,
            ),
            serverutil=SimpleNamespace(
                cpu_temp=0,
                cpu_util=10,
                memory_free=16,
                memory_used=16,
                memory_percent=50,
                storage_transcode_percent=65.0,
                storage_transcode_free=1400.0,
                storage_completed_percent=50.0,
                storage_completed_free=100.0,
            ),
            stats={"hw_support": {"intel": False, "nvidia": False, "amd": False, "videotoolbox": True}},
            arm_path=str(tmp_path),
            media_path=str(tmp_path),
        )
    assert "1.40 TB" in html
    assert "100.0 GB" in html


def test_is_macos_cpu_temp_sensor_filters_die_sensors():
    """_is_macos_cpu_temp_sensor matches CPU/SoC die sensors and excludes ambient/NAND/cal."""
    from arm.core.utils import _is_macos_cpu_temp_sensor

    assert _is_macos_cpu_temp_sensor("PMU tdie1") is True
    assert _is_macos_cpu_temp_sensor("pACC MTR Temp Sensor1") is True
    assert _is_macos_cpu_temp_sensor("eACC MTR Temp Sensor0") is True
    assert _is_macos_cpu_temp_sensor("SOC MTR Temp Sensor0") is True
    assert _is_macos_cpu_temp_sensor("PMU tcal") is False
    assert _is_macos_cpu_temp_sensor("PMU tdev1") is False
    assert _is_macos_cpu_temp_sensor("NAND CH0 temp") is False


def test_serverutil_cpu_temp_and_util_on_darwin(ui_client, monkeypatch, tmp_path):
    """ServerUtil reads macOS CPU temp via IOKit helper, samples CPU util, and renders in sysinfo."""
    from flask import render_template
    from arm.ui.settings import ServerUtil as su_mod

    app, _db, _client = ui_client
    monkeypatch.setattr(su_mod.sys, "platform", "darwin")

    cpu_calls: list[float | None] = []
    monkeypatch.setattr(
        su_mod.psutil,
        "cpu_percent",
        lambda interval=None: cpu_calls.append(interval) or 14.2,
    )
    util = su_mod.ServerUtil.__new__(su_mod.ServerUtil)
    util.get_cpu_util()
    assert cpu_calls == [None]
    assert util.cpu_util == 14.2

    monkeypatch.setattr(su_mod, "get_macos_cpu_temp", lambda: 43.6)
    util.get_cpu_temp()
    assert util.cpu_temp == 43.6

    with app.test_request_context("/"):
        html_temp = render_template(
            "settings/sysinfo.html",
            server=SimpleNamespace(
                name="mac", description="macOS", cpu="Apple M5 Max", mem_total=64,
                storage_transcode_free=100, storage_completed_free=100,
            ),
            serverutil=SimpleNamespace(
                cpu_temp=43.6, cpu_util=14.2, memory_free=32, memory_used=32, memory_percent=50,
                storage_transcode_percent=50, storage_transcode_free=100,
                storage_completed_percent=50, storage_completed_free=100,
            ),
            stats={"hw_support": {"intel": False, "nvidia": False, "amd": False, "videotoolbox": True}},
            arm_path=str(tmp_path), media_path=str(tmp_path),
        )
    assert "43.6&#176;C" in html_temp

    monkeypatch.setattr(su_mod, "get_macos_cpu_temp", lambda: None)
    util.get_cpu_temp()
    assert util.cpu_temp is None

    with app.test_request_context("/"):
        html_none = render_template(
            "settings/sysinfo.html",
            server=SimpleNamespace(
                name="mac", description="macOS", cpu="Apple Intel", mem_total=16,
                storage_transcode_free=100, storage_completed_free=100,
            ),
            serverutil=SimpleNamespace(
                cpu_temp=None, cpu_util=14.2, memory_free=8, memory_used=8, memory_percent=50,
                storage_transcode_percent=50, storage_transcode_free=100,
                storage_completed_percent=50, storage_completed_free=100,
            ),
            stats={"hw_support": {"intel": False, "nvidia": False, "amd": False, "videotoolbox": True}},
            arm_path=str(tmp_path), media_path=str(tmp_path),
        )
    assert "Temp: not reported" in html_none
