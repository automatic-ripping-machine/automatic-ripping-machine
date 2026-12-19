"""Unmocked Flask Web UI and DB lifecycle integration tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _init_via_cli(tmp_path: Path) -> Path:
    cfg_file = tmp_path / "config" / "arm.yaml"
    media_dir = tmp_path / "media"
    env = os.environ.copy()
    env["ARM_CONFIG_FILE"] = str(cfg_file)
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "arm.cli.main",
            "init",
            "--non-interactive",
            "--media-dir",
            str(media_dir),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    return cfg_file


def test_web_ui_full_route_crawl_and_service_outside_app_context(monkeypatch, tmp_path):
    """Crawl all UI routes after `arm init` + `runui.startup()` with zero 500s or session errors."""
    cfg_file = _init_via_cli(tmp_path)
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))

    import arm.config.config as cfg_mod
    from arm.core.service import ArmService
    import arm.runui as runui
    import arm.ui as ui_mod

    cfg_mod.reload_config(cfg_file)
    monkeypatch.setattr(ui_mod, "_app", None)
    flask_app = ui_mod.create_app(cfg_file)
    runui.startup(flask_app)

    # First check /login with login enabled, then enable TESTING + LOGIN_DISABLED for route crawl
    client = flask_app.test_client()
    login_resp = client.get("/login")
    assert login_resp.status_code == 200

    flask_app.config.update(TESTING=True, LOGIN_DISABLED=True, WTF_CSRF_ENABLED=False)

    get_routes = [
        "/",
        "/index",
        "/history",
        "/database",
        "/settings",
        "/listlogs",
        "/notificationview",
        "/send_movies",
        "/activerips",
        "/error",
        "/json?mode=joblist",
        "/json?mode=getfailed",
        "/json?mode=getsuccessful",
        "/json?mode=notify_timeout",
        "/json?mode=search",
        "/json?mode=abandon&job=abc",
        "/json?mode=abandon&job=999",
    ]
    for route in get_routes:
        resp = client.get(route)
        assert resp.status_code < 500, f"GET {route} returned {resp.status_code}"
        assert b"DetachedInstanceError" not in resp.data, f"DetachedInstanceError on {route}"
        assert b"UndefinedError" not in resp.data, f"UndefinedError on {route}"
        assert b"Working outside of application context" not in resp.data, f"Context error on {route}"

    # /logreader without logfile returns validation error (400/404), never HTTP 500
    logreader_resp = client.get("/logreader")
    assert logreader_resp.status_code < 500

    # POST /save_abcde_settings with empty payload must not raise UnboundLocalError (HTTP 500)
    abcde_resp = client.post("/save_abcde_settings", data={})
    assert abcde_resp.status_code == 200

    # ArmService outside app_context in the same process (matching `arm watch --with-web`)
    drives = ArmService(cfg_file).list_drives()
    assert isinstance(drives, list)


def test_home_route_self_initializes_armui_cfg_without_startup(monkeypatch, tmp_path):
    """GET / succeeds even if `create_app()` was called without `runui.startup()`."""
    cfg_file = _init_via_cli(tmp_path)
    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))

    import arm.config.config as cfg_mod
    import arm.ui as ui_mod

    cfg_mod.reload_config(cfg_file)
    monkeypatch.setattr(ui_mod, "_app", None)
    flask_app = ui_mod.create_app(cfg_file)
    flask_app.config.update(TESTING=True, LOGIN_DISABLED=True)

    resp = flask_app.test_client().get("/")
    assert resp.status_code == 200
    assert b"UndefinedError" not in resp.data
    assert b"DetachedInstanceError" not in resp.data
