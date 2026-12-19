"""Unit tests for macOS DiskArbitration/polling watcher and LaunchAgent service CLI."""

from __future__ import annotations

import plistlib
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock

from click.testing import CliRunner

from arm.os_platform.base import CDS, DiscEvent, DiscInfo, OpticalDriveInfo


def test_launchagent_plist_includes_homebrew_path(tmp_path):
    from arm.cli.commands_service import build_launchagent_plist

    plist = build_launchagent_plist(python_bin="/usr/bin/python3", log_dir=tmp_path, with_web=True)
    assert "/opt/homebrew/bin" in plist["EnvironmentVariables"]["PATH"]
    assert "/usr/sbin" in plist["EnvironmentVariables"]["PATH"]
    assert "/sbin" in plist["EnvironmentVariables"]["PATH"]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] is True
    assert plist["Label"] == "com.arm.agent"
    assert plist["ProgramArguments"][:4] == ["/usr/bin/python3", "-m", "arm.cli.main", "watch"]
    assert "--with-web" in plist["ProgramArguments"]
    assert str(tmp_path) in plist["StandardOutPath"]
    assert str(tmp_path) in plist["StandardErrorPath"]


def test_launchagent_plist_without_web(tmp_path):
    from arm.cli.commands_service import build_launchagent_plist

    plist = build_launchagent_plist(python_bin="/usr/bin/python3", log_dir=tmp_path, with_web=False)
    assert plist["ProgramArguments"] == ["/usr/bin/python3", "-m", "arm.cli.main", "watch"]


def test_watcher_debounces_appeared_and_description_changed():
    from arm.os_platform.macos_watcher import DiscEventDebouncer

    debouncer = DiscEventDebouncer(window_sec=2.0)
    assert debouncer.should_emit("/dev/disk2", volume_path=None) is False
    assert debouncer.should_emit("/dev/disk2", volume_path="/Volumes/DVD") is True
    assert debouncer.should_emit("/dev/disk2", volume_path="/Volumes/DVD") is False


def test_watcher_debouncer_resets_on_clear_and_after_window():
    from arm.os_platform.macos_watcher import DiscEventDebouncer

    now = [100.0]
    debouncer = DiscEventDebouncer(window_sec=2.0, clock=lambda: now[0])
    assert debouncer.should_emit("/dev/disk2", "/Volumes/DVD") is True
    assert debouncer.should_emit("/dev/disk2", "/Volumes/DVD") is False

    debouncer.clear("/dev/disk2")
    assert debouncer.should_emit("/dev/disk2", "/Volumes/DVD") is True

    now[0] = 103.0
    assert debouncer.should_emit("/dev/disk2", "/Volumes/DVD") is True


def test_polling_watcher_emits_inserted_and_removed(monkeypatch):
    from arm.os_platform.macos_watcher import watch_drives_polling

    drive = OpticalDriveInfo(devpath="/dev/disk2", raw_devpath="/dev/rdisk2")
    statuses = iter([CDS.NO_DISC, CDS.DISC_OK, CDS.DISC_OK, CDS.NO_DISC])
    stop_event = threading.Event()

    class FakePlatform:
        def list_optical_drives(self):
            return [drive]

        def get_tray_status(self, devpath):
            try:
                return next(statuses)
            except StopIteration:
                stop_event.set()
                return CDS.NO_DISC

        def probe_disc(self, devpath):
            return DiscInfo(
                devpath=devpath,
                raw_devpath="/dev/rdisk2",
                mountpoint="/Volumes/MY_DVD",
                label="MY_DVD",
                disctype="dvd",
            )

    monkeypatch.setattr("arm.os_platform.macos_watcher.MacOSPlatform", FakePlatform)
    monkeypatch.setattr("arm.os_platform.get_platform", lambda: FakePlatform())
    events = list(watch_drives_polling(stop_event, interval=0.0))

    assert len(events) == 2
    assert events[0] == DiscEvent(
        event_type="inserted",
        devpath="/dev/disk2",
        raw_devpath="/dev/rdisk2",
        mountpoint="/Volumes/MY_DVD",
        volume_name="MY_DVD",
    )
    assert events[1] == DiscEvent(
        event_type="removed",
        devpath="/dev/disk2",
        raw_devpath="/dev/rdisk2",
    )


def test_diskarbitration_watcher_with_mocked_frameworks(monkeypatch):
    from arm.os_platform.macos_watcher import watch_drives_diskarbitration

    callbacks: dict[str, object] = {}
    stop_event = threading.Event()

    fake_cf = types.ModuleType("CoreFoundation")
    fake_cf.kCFAllocatorDefault = None
    fake_cf.kCFRunLoopDefaultMode = "kCFRunLoopDefaultMode"
    fake_cf.CFRunLoopGetCurrent = lambda: "runloop"

    def fake_run_in_mode(_mode, _seconds, _ret):
        on_appeared = callbacks["appeared"]
        on_changed = callbacks["changed"]
        on_disappeared = callbacks["disappeared"]
        on_appeared("disk_ref", None)
        on_changed("disk_ref", ["DAVolumePath"], None)
        on_disappeared("disk_ref", None)
        stop_event.set()
        return 0

    fake_cf.CFRunLoopRunInMode = fake_run_in_mode

    fake_da = types.ModuleType("DiskArbitration")
    fake_da.kDADiskDescriptionMediaBSDNameKey = "DAMediaBSDName"
    fake_da.kDADiskDescriptionMediaKindKey = "DAMediaKind"
    fake_da.kDADiskDescriptionMediaTypeKey = "DAMediaType"
    fake_da.kDADiskDescriptionVolumePathKey = "DAVolumePath"
    fake_da.kDADiskDescriptionVolumeNameKey = "DAVolumeName"
    unregistered: list[object] = []
    fake_da.DASessionCreate = lambda _alloc: "da_session"
    fake_da.DASessionScheduleWithRunLoop = lambda _s, _rl, _m: None
    fake_da.DASessionUnscheduleFromRunLoop = lambda _s, _rl, _m: None
    fake_da.DAUnregisterCallback = lambda _s, cb, _ctx: unregistered.append(cb)
    fake_da.DADiskCopyWholeDisk = lambda disk: disk

    def reg_appeared(_s, _m, cb, _ctx):
        callbacks["appeared"] = cb

    def reg_changed(_s, _m, _keys, cb, _ctx):
        callbacks["changed"] = cb

    def reg_disappeared(_s, _m, cb, _ctx):
        callbacks["disappeared"] = cb

    fake_da.DARegisterDiskAppearedCallback = reg_appeared
    fake_da.DARegisterDiskDescriptionChangedCallback = reg_changed
    fake_da.DARegisterDiskDisappearedCallback = reg_disappeared

    desc_calls = {"count": 0}

    def copy_desc(_disk):
        desc_calls["count"] += 1
        if desc_calls["count"] == 1:
            return {
                "DAMediaBSDName": "disk2",
                "DAMediaKind": "IODVDMedia",
                "DAMediaType": "DVD-ROM",
                "DAVolumePath": None,
                "DAVolumeName": None,
            }
        return {
            "DAMediaBSDName": "disk2",
            "DAMediaKind": "IODVDMedia",
            "DAMediaType": "DVD-ROM",
            "DAVolumePath": Path("/Volumes/TEST_DVD"),
            "DAVolumeName": "TEST_DVD",
        }

    fake_da.DADiskCopyDescription = copy_desc

    monkeypatch.setitem(sys.modules, "CoreFoundation", fake_cf)
    monkeypatch.setitem(sys.modules, "DiskArbitration", fake_da)

    events = list(watch_drives_diskarbitration(stop_event))
    assert len(events) == 2
    assert events[0].event_type == "inserted"
    assert events[0].devpath == "/dev/disk2"
    assert events[0].raw_devpath == "/dev/rdisk2"
    assert events[0].mountpoint == "/Volumes/TEST_DVD"
    assert events[0].volume_name == "TEST_DVD"
    assert events[1].event_type == "removed"
    assert events[1].devpath == "/dev/disk2"
    assert len(unregistered) == 3


def test_macos_platform_watch_drives_falls_back_to_polling(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    def fail_da(_stop_event):
        raise ImportError("No DiskArbitration")

    expected = [DiscEvent(event_type="inserted", devpath="/dev/disk2")]
    monkeypatch.setattr("arm.os_platform.macos_watcher.watch_drives_diskarbitration", fail_da)
    monkeypatch.setattr("arm.os_platform.macos_watcher.watch_drives_polling", lambda _stop: iter(expected))

    events = list(MacOSPlatform().watch_drives(threading.Event()))
    assert events == expected


def test_cli_watch_spawns_rip_and_skips_locked_drive(monkeypatch, tmp_path):
    from arm.cli.main import cli
    from arm.core.locks import acquire_drive_lock
    from arm.core.service import ArmService

    events = [
        DiscEvent(event_type="inserted", devpath="/dev/disk2", volume_name="DVD_ONE"),
        DiscEvent(event_type="inserted", devpath="/dev/disk3", volume_name="DVD_TWO"),
        DiscEvent(event_type="removed", devpath="/dev/disk2"),
    ]
    monkeypatch.setattr("arm.cli.commands_watch.watch_drives_polling", lambda _stop: iter(events))

    started: list[str] = []
    monkeypatch.setattr(ArmService, "start_rip", lambda self, devpath: started.append(devpath) or 1234)
    monkeypatch.setattr(ArmService, "list_drives", lambda self: [{"devpath": "/dev/disk3", "stale": False}])
    monkeypatch.setattr(ArmService, "scan_drives", lambda self: [])

    lock_dir = tmp_path / "locks"
    monkeypatch.setattr("arm.cli.commands_watch._default_lock_dir", lambda: lock_dir)

    with acquire_drive_lock("/dev/disk2", lock_dir=lock_dir):
        res = CliRunner().invoke(cli, ["watch", "--poll"])

    assert res.exit_code == 0
    assert started == ["/dev/disk3"]


def test_cli_service_install_status_uninstall(monkeypatch, tmp_path):
    from arm.cli import commands_service
    from arm.cli.main import cli

    monkeypatch.setattr(commands_service.sys, "platform", "darwin")

    plist_path = tmp_path / "LaunchAgents" / "com.arm.agent.plist"
    log_dir = tmp_path / "logs"
    monkeypatch.setattr("arm.cli.commands_service._launchagent_plist_path", lambda: plist_path)
    monkeypatch.setattr("arm.cli.commands_service._default_log_dir", lambda: log_dir)

    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = "state = running\n"
        proc.stderr = ""
        return proc

    monkeypatch.setattr("arm.cli.commands_service.subprocess.run", fake_run)

    runner = CliRunner()
    res_install = runner.invoke(cli, ["service", "install", "--with-web"])
    assert res_install.exit_code == 0
    assert plist_path.is_file()
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["Label"] == "com.arm.agent"
    assert "--with-web" in parsed["ProgramArguments"]
    assert any("bootstrap" in cmd for cmd in calls)

    res_status = runner.invoke(cli, ["service", "status"])
    assert res_status.exit_code == 0
    assert "running" in res_status.output.lower()

    res_uninstall = runner.invoke(cli, ["service", "uninstall"])
    assert res_uninstall.exit_code == 0
    assert not plist_path.exists()
    assert any("bootout" in cmd for cmd in calls)


def test_cli_root_registers_watch_and_service():
    from arm.cli.main import cli

    res = CliRunner().invoke(cli, ["--help"])
    assert res.exit_code == 0
    assert "watch" in res.output
    assert "service" in res.output


def test_cli_watch_scans_unknown_hotplug_drive(monkeypatch, tmp_path):
    from arm.cli.main import cli
    from arm.core.service import ArmService

    events = [DiscEvent(event_type="inserted", devpath="/dev/disk9", volume_name="NEW_USB_DVD")]
    monkeypatch.setattr("arm.cli.commands_watch.watch_drives_polling", lambda _stop: iter(events))

    scanned: list[bool] = []
    started: list[str] = []
    monkeypatch.setattr(ArmService, "list_drives", lambda self: [])
    monkeypatch.setattr(ArmService, "scan_drives", lambda self: scanned.append(True) or [])
    monkeypatch.setattr(ArmService, "start_rip", lambda self, devpath: started.append(devpath) or 5678)
    monkeypatch.setattr("arm.cli.commands_watch._default_lock_dir", lambda: tmp_path / "locks")

    res = CliRunner().invoke(cli, ["watch", "--poll"])
    assert res.exit_code == 0
    assert scanned == [True]
    assert started == ["/dev/disk9"]


def test_start_web_ui_thread_uses_runui_startup_get_host_and_waitress(monkeypatch):
    from arm.cli.commands_watch import _start_web_ui_thread
    from arm.core.service import ArmService

    calls: list[tuple[str, object]] = []
    fake_app = object()

    monkeypatch.setattr("arm.ui.create_app", lambda: fake_app)
    monkeypatch.setattr("arm.runui.startup", lambda app: calls.append(("startup", app)))
    monkeypatch.setattr("arm.runui.get_host", lambda: "127.0.0.1")
    monkeypatch.setattr(
        "waitress.serve",
        lambda app, host=None, port=None, threads=None: calls.append(("serve", (app, host, port, threads))),
    )
    monkeypatch.setattr(ArmService, "get_config", lambda self: {"WEBSERVER_PORT": 8181})

    class ImmediateThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr("arm.cli.commands_watch.threading.Thread", ImmediateThread)

    _start_web_ui_thread(ArmService())
    assert calls == [
        ("startup", fake_app),
        ("serve", (fake_app, "127.0.0.1", 8181, 40)),
    ]


def test_wrap_da_callback_creates_pyobjc_closures_on_darwin():
    """_wrap_da_callback passes through mocks and creates PyObjC closures for DiskArbitration."""
    from arm.os_platform.macos_watcher import _wrap_da_callback

    def plain_fn(*_args):
        return None

    assert _wrap_da_callback(lambda *_a: None, plain_fn) is plain_fn

    if sys.platform != "darwin":
        return

    import DiskArbitration as DA

    for reg_fn in (
        DA.DARegisterDiskAppearedCallback,
        DA.DARegisterDiskDescriptionChangedCallback,
        DA.DARegisterDiskDisappearedCallback,
    ):
        def cb(*_args):
            return None

        wrapped = _wrap_da_callback(reg_fn, cb)
        assert hasattr(wrapped, "pyobjc_closure")


def test_polling_watcher_skips_empty_tray_placeholders(monkeypatch):
    """watch_drives_polling ignores drutil:/ioreg: placeholders without /dev/diskN."""
    from arm.os_platform.macos_watcher import watch_drives_polling

    stop_event = threading.Event()
    calls = 0

    class FakePlatform:
        def list_optical_drives(self):
            nonlocal calls
            calls += 1
            if calls >= 2:
                stop_event.set()
            return [OpticalDriveInfo(devpath="drutil:1", raw_devpath="")]

        def get_tray_status(self, _devpath):
            raise AssertionError("Should not query get_tray_status for drutil:1 placeholder")

    monkeypatch.setattr("arm.os_platform.macos_watcher.MacOSPlatform", FakePlatform)
    monkeypatch.setattr("arm.os_platform.get_platform", lambda: FakePlatform())
    events = list(watch_drives_polling(stop_event, interval=0.0))
    assert events == []


def test_arm_service_works_outside_app_context_after_create_app(monkeypatch, tmp_path):
    """ArmService/arm_db.session_scope works outside Flask app_context after create_app()."""
    import arm.config.config as cfg_mod
    import arm.core.service as service_mod
    import arm.db as arm_db
    from arm.core.service import ArmService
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

    fake_plat = types.SimpleNamespace(
        list_optical_drives=lambda: [OpticalDriveInfo(devpath="/dev/disk4", raw_devpath="/dev/rdisk4")],
        get_tray_status=lambda _dev: CDS.DISC_OK,
    )
    monkeypatch.setattr(ui_mod, "_app", None)
    monkeypatch.setattr(drive_utils, "get_platform", lambda: fake_plat)
    monkeypatch.setattr(service_mod, "get_platform", lambda: fake_plat)

    flask_app = ui_mod.create_app(cfg_file)
    runui.startup(flask_app)

    svc = ArmService(cfg_file)
    drives = svc.list_drives()
    assert len(drives) == 1
    assert drives[0]["mount"] == "/dev/disk4"
    scanned = svc.scan_drives()
    assert len(scanned) == 1
    assert scanned[0]["mount"] == "/dev/disk4"
