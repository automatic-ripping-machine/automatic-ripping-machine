"""Unit tests for the ARM CLI rip, jobs, logs, and abandon commands."""

from __future__ import annotations

import json
import os
import signal

from click.testing import CliRunner
import pytest

import arm.config.config as arm_cfg
import arm.db as arm_db
from arm.models.job import Job, JobState
from arm.models.system_drives import SystemDrives
from arm.models.track import Track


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
    return tmp_path, cfg_path, db_path, log_dir


def test_cli_jobs_and_abandon_json(monkeypatch):
    from arm.cli.main import cli

    calls: list[tuple[str | None, int]] = []

    def fake_list_jobs(self, status=None, limit=50):
        calls.append((status, limit))
        return [
            {
                "job_id": 7,
                "title": "Test",
                "status": "active",
                "stage": "ripping",
                "progress_percent": 42.5,
                "disctype": "dvd",
                "start_time": "2026-12-14T00:00:00",
            }
        ]

    monkeypatch.setattr("arm.core.service.ArmService.list_jobs", fake_list_jobs)

    res = CliRunner().invoke(cli, ["jobs", "--json"])
    assert res.exit_code == 0
    assert '"job_id": 7' in res.output
    assert calls[-1] == (None, 50)

    res_active = CliRunner().invoke(cli, ["jobs", "--active", "--limit", "10", "--json"])
    assert res_active.exit_code == 0
    assert calls[-1] == ("active", 10)

    res_failed = CliRunner().invoke(cli, ["jobs", "--failed", "--json"])
    assert res_failed.exit_code == 0
    assert calls[-1] == ("fail", 50)

    res_success = CliRunner().invoke(cli, ["jobs", "--success", "--json"])
    assert res_success.exit_code == 0
    assert calls[-1] == ("success", 50)

    res_conflict = CliRunner().invoke(cli, ["jobs", "--active", "--failed"])
    assert res_conflict.exit_code != 0

    res_table = CliRunner().invoke(cli, ["jobs"])
    assert res_table.exit_code == 0
    assert "Test" in res_table.output
    assert "42.5%" in res_table.output

    abandoned: list[int] = []
    monkeypatch.setattr(
        "arm.core.service.ArmService.abandon_job",
        lambda self, job_id: abandoned.append(job_id) or (job_id == 7),
    )

    res_abandon = CliRunner().invoke(cli, ["abandon", "7"])
    assert res_abandon.exit_code == 0
    assert abandoned == [7]

    res_missing = CliRunner().invoke(cli, ["abandon", "999"])
    assert res_missing.exit_code != 0


def test_cli_logs_by_job_id_and_arm_only(isolated_cli_env):
    from arm.cli.main import cli

    _tmp, _cfg, _db, log_dir = isolated_cli_env
    log_file = log_dir / "job_12.log"
    log_file.write_text(
        "2026-12-14 INFO ARM: Starting rip\n"
        "2026-12-14 DEBUG HandBrake raw line\n"
        "2026-12-14 INFO ARM: Completed\n",
        encoding="utf-8",
    )

    with arm_db.session_scope() as session:
        job = Job("/dev/disk2")
        job.logfile = "job_12.log"
        job.status = JobState.SUCCESS.value
        session.add(job)
        session.flush()
        job_id = job.job_id

    runner = CliRunner()
    res_full = runner.invoke(cli, ["logs", str(job_id)])
    assert res_full.exit_code == 0
    assert "ARM: Starting rip" in res_full.output
    assert "HandBrake raw line" in res_full.output

    res_arm = runner.invoke(cli, ["logs", str(job_id), "--arm-only"])
    assert res_arm.exit_code == 0
    assert "ARM: Starting rip" in res_arm.output
    assert "ARM: Completed" in res_arm.output
    assert "HandBrake raw line" not in res_arm.output

    res_by_name = runner.invoke(cli, ["logs", "job_12.log", "--arm-only"])
    assert res_by_name.exit_code == 0
    assert "ARM: Starting rip" in res_by_name.output

    res_missing = runner.invoke(cli, ["logs", "99999"])
    assert res_missing.exit_code != 0


def test_cli_rip_drive_resolution_errors(monkeypatch):
    from arm.cli.main import cli

    monkeypatch.setattr("arm.core.service.ArmService.list_drives", lambda self: [])
    res_none = CliRunner().invoke(cli, ["rip"])
    assert res_none.exit_code != 0

    monkeypatch.setattr(
        "arm.core.service.ArmService.list_drives",
        lambda self: [
            {"drive_id": 1, "mount": "/dev/disk2", "stale": False},
            {"drive_id": 2, "mount": "/dev/disk3", "stale": False},
        ],
    )
    res_many = CliRunner().invoke(cli, ["rip"])
    assert res_many.exit_code != 0


def test_cli_rip_manual_track_selection_and_json(isolated_cli_env, monkeypatch):
    from arm.cli.main import cli

    with arm_db.session_scope() as session:
        drive = SystemDrives()
        drive.name = "disk2"
        drive.mount = "/dev/disk2"
        drive.stale = False
        session.add(drive)
        job = Job("/dev/disk2")
        job.status = JobState.MANUAL_WAIT_STARTED.value
        job.manual_mode = True
        job.manual_start = False
        session.add(job)
        session.flush()
        job_id = job.job_id
        t1 = Track(job_id, "0", 3600, "16:9", 24.0, True, "makemkv", "t0", "t0.mkv")
        t2 = Track(job_id, "1", 120, "16:9", 24.0, False, "makemkv", "t1", "t1.mkv")
        session.add_all([t1, t2])
        session.flush()
        t1_id = t1.track_id

    class FakeProc:
        pid = 4242

        def __init__(self):
            self.calls = 0

        def poll(self):
            self.calls += 1
            return 0 if self.calls >= 3 else None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr("arm.cli.commands_rip._spawn_rip_process", lambda *args, **kwargs: FakeProc())
    monkeypatch.setattr("arm.cli.commands_rip.time.sleep", lambda _sec: None)
    monkeypatch.setattr("arm.core.service._safe_tray_status", lambda *args, **kwargs: None)

    selected: list[tuple[int, list[int]]] = []
    orig_select = None

    from arm.core.service import ArmService
    orig_select = ArmService.select_tracks

    def spy_select(self, jid, tids):
        selected.append((jid, list(tids)))
        return orig_select(self, jid, tids)

    monkeypatch.setattr("arm.core.service.ArmService.select_tracks", spy_select)

    res = CliRunner().invoke(cli, ["rip", "/dev/disk2", "--mode", "manual"], input=f"{t1_id}\n")
    assert res.exit_code == 0
    assert selected == [(job_id, [t1_id])]

    # Also test --json output on clean completion
    res_json = CliRunner().invoke(cli, ["rip", "/dev/disk2", "--json"])
    assert res_json.exit_code == 0
    payload = json.loads(res_json.output)
    assert payload["devpath"] == "/dev/disk2"
    assert payload["exit_code"] == 0


@pytest.mark.parametrize("no_eject,expect_eject", [(False, True), (True, False)])
def test_cli_rip_sigint_sigterm_teardown(isolated_cli_env, monkeypatch, no_eject, expect_eject):
    from arm.cli.main import cli

    with arm_db.session_scope() as session:
        drive = SystemDrives()
        drive.name = "disk2"
        drive.mount = "/dev/disk2"
        drive.stale = False
        session.add(drive)
        job = Job("/dev/disk2")
        job.status = JobState.IDLE.value
        job.pid = 5555
        session.add(job)
        session.flush()
        job_id = job.job_id
        drive.job_id_current = job_id

    class InterruptedProc:
        pid = 5555

        def poll(self):
            raise KeyboardInterrupt()

    terminated: list[int | None] = []
    ejected: list[tuple[str, str]] = []

    class FakePlatform:
        def eject(self, devpath, mode="eject"):
            ejected.append((devpath, mode))
            return True

    monkeypatch.setattr("arm.cli.commands_rip._spawn_rip_process", lambda *args, **kwargs: InterruptedProc())
    monkeypatch.setattr("arm.cli.commands_rip.terminate_process_tree", lambda pid: terminated.append(pid))
    monkeypatch.setattr("arm.cli.commands_rip.get_platform", lambda: FakePlatform())

    args = ["rip", "/dev/disk2"]
    if no_eject:
        args.append("--no-eject")

    res = CliRunner().invoke(cli, args)
    assert res.exit_code != 0
    assert 5555 in terminated

    with arm_db.session_scope() as session:
        refreshed_job = session.get(Job, job_id)
        refreshed_drive = session.query(SystemDrives).filter_by(mount="/dev/disk2").one()
        assert refreshed_job.status == JobState.FAILURE.value
        assert refreshed_drive.job_id_current is None

    if expect_eject:
        assert ejected == [("/dev/disk2", "eject")]
    else:
        assert ejected == []


def test_cli_rip_sigterm_raises_signal_exit(isolated_cli_env, monkeypatch):
    from arm.cli.commands_rip import _install_signal_handlers

    handlers: dict[int, object] = {}
    monkeypatch.setattr("arm.cli.commands_rip.signal.signal", lambda sig, fn: handlers.setdefault(sig, fn))
    monkeypatch.setattr("arm.cli.commands_rip.signal.getsignal", lambda sig: signal.SIG_DFL)

    _install_signal_handlers()
    assert signal.SIGTERM in handlers
    with pytest.raises(KeyboardInterrupt):
        handlers[signal.SIGTERM](signal.SIGTERM, None)


def test_cli_jobs_lazy_db_init_without_pre_init(isolated_cli_env, monkeypatch):
    from arm.cli.main import cli

    with arm_db.session_scope() as session:
        job = Job("/dev/disk2")
        job.title = "Lazy Init Job"
        job.status = JobState.IDLE.value
        session.add(job)

    # Simulate fresh CLI invocation before arm_db.init_db() has been called
    monkeypatch.setattr(arm_db, "_session_factory", None)
    monkeypatch.setattr(arm_db, "_engine", None)

    res = CliRunner().invoke(cli, ["jobs", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert len(payload) == 1
    assert payload[0]["title"] == "Lazy Init Job"


def test_find_latest_job_for_rip_ignores_stale_finished_and_matches_pid(isolated_cli_env):
    from arm.cli.commands_rip import _find_latest_job_for_rip
    from arm.core.service import ArmService

    with arm_db.session_scope() as session:
        old_finished = Job("/dev/disk2")
        old_finished.status = JobState.SUCCESS.value
        old_finished.pid = 1111
        session.add(old_finished)
        session.flush()
        pre_max_id = old_finished.job_id

    svc = ArmService()
    # Before the new ripper creates its DB row, stale finished job on same devpath must not match
    assert _find_latest_job_for_rip(svc, "/dev/disk2", pid=2222, pre_spawn_max_id=pre_max_id) is None

    with arm_db.session_scope() as session:
        new_job = Job("/dev/rdisk2")
        new_job.status = JobState.TRANSCODE_ACTIVE.value
        new_job.pid = 2222
        session.add(new_job)
        session.flush()
        new_id = new_job.job_id

    matched_by_pid = _find_latest_job_for_rip(svc, "/dev/disk2", pid=2222, pre_spawn_max_id=pre_max_id)
    assert matched_by_pid is not None
    assert matched_by_pid["job_id"] == new_id

    matched_by_devpath = _find_latest_job_for_rip(svc, "/dev/disk2", pid=9999, pre_spawn_max_id=pre_max_id)
    assert matched_by_devpath is not None
    assert matched_by_devpath["job_id"] == new_id


def test_cleanup_interrupted_rip_cleans_up_transcoding_job(isolated_cli_env, monkeypatch):
    from arm.cli.commands_rip import _cleanup_interrupted_rip
    from arm.core.service import ArmService

    with arm_db.session_scope() as session:
        drive = SystemDrives()
        drive.name = "disk2"
        drive.mount = "/dev/disk2"
        drive.stale = False
        session.add(drive)
        job = Job("/dev/disk2")
        job.status = JobState.TRANSCODE_ACTIVE.value
        job.pid = 7777
        session.add(job)
        session.flush()
        job_id = job.job_id
        drive.job_id_current = job_id

    monkeypatch.setattr("arm.cli.commands_rip.terminate_process_tree", lambda pid: None)
    _cleanup_interrupted_rip(ArmService(), "/dev/rdisk2", pid=None, no_eject=True)

    with arm_db.session_scope() as session:
        refreshed = session.get(Job, job_id)
        assert refreshed.status == JobState.FAILURE.value
        assert refreshed.errors == "Interrupted by user"


def test_resolve_drive_devpath_rescans_macos_empty_tray_placeholder(monkeypatch):
    """_resolve_drive_devpath rescans drutil:/ioreg: placeholders and errors cleanly if still empty."""
    import click
    from arm.cli.commands_rip import _resolve_drive_devpath

    class FakeSvc:
        def __init__(self, scanned):
            self._scanned = scanned
            self.scans = 0

        def list_drives(self):
            return [{"drive_id": 1, "mount": "drutil:1", "stale": False}]

        def scan_drives(self):
            self.scans += 1
            return self._scanned

    svc_inserted = FakeSvc([{"drive_id": 1, "mount": "/dev/disk4", "stale": False}])
    assert _resolve_drive_devpath(svc_inserted, None) == "/dev/disk4"
    assert svc_inserted.scans == 1

    svc_empty = FakeSvc([{"drive_id": 1, "mount": "drutil:1", "stale": False}])
    with pytest.raises(click.ClickException, match="tray is empty"):
        _resolve_drive_devpath(svc_empty, None)
