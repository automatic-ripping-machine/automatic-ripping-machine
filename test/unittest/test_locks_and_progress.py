"""Unit tests for per-drive file locking and structured SQLite progress reporting."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def test_drive_lock_blocks_concurrent_acquisition(tmp_path):
    from arm.core.locks import DriveLockedError, acquire_drive_lock

    with acquire_drive_lock("/dev/disk2", tmp_path):
        with pytest.raises(DriveLockedError):
            with acquire_drive_lock("/dev/disk2", tmp_path):
                pass


def test_drive_lock_releases_and_isolates_drives(tmp_path):
    from arm.core.locks import acquire_drive_lock

    with acquire_drive_lock("/dev/disk2", tmp_path):
        with acquire_drive_lock("/dev/disk3", tmp_path):
            pass

    # Re-acquiring /dev/disk2 after exit succeeds
    with acquire_drive_lock("/dev/disk2", tmp_path):
        pass


def test_drive_lock_default_dir_uses_runtime_dir(tmp_path, monkeypatch):
    from arm.config.config import ArmConfigPaths
    from arm.core import locks

    fake_paths = ArmConfigPaths(
        config_dir=tmp_path,
        arm_yaml=tmp_path / "arm.yaml",
        apprise_yaml=tmp_path / "apprise.yaml",
        abcde_conf=tmp_path / "abcde.conf",
        db_file=tmp_path / "arm.db",
        log_dir=tmp_path / "logs",
        runtime_dir=tmp_path / "runtime",
        raw_dir=tmp_path / "raw",
        transcode_dir=tmp_path / "transcode",
        completed_dir=tmp_path / "completed",
        music_dir=tmp_path / "music",
    )
    monkeypatch.setattr(locks, "default_config_paths", lambda: fake_paths)

    with locks.acquire_drive_lock("/dev/disk4"):
        lock_files = list((tmp_path / "runtime" / "locks").glob("*.lock"))
        assert len(lock_files) == 1


def test_progress_reporter_throttling_and_force(monkeypatch):
    from arm.core import progress as progress_mod

    now = [100.0]
    monkeypatch.setattr(progress_mod.time, "monotonic", lambda: now[0])

    events = []
    reporter = progress_mod.JobProgressReporter(
        job_id=None,
        min_interval_sec=1.5,
        callback=events.append,
    )

    assert reporter.update(stage="ripping", percent=10.0) is True
    assert reporter.update(stage="ripping", percent=20.0) is False
    assert reporter.update(stage="ripping", percent=25.0, force=True) is True

    now[0] = 102.0
    assert reporter.update(stage="ripping", percent=50.0, eta="00h01m00s", current_track="1/2") is True
    assert len(events) == 3
    assert events[-1]["progress_percent"] == 50.0
    assert events[-1]["eta"] == "00h01m00s"
    assert events[-1]["current_track"] == "1/2"


def test_progress_reporter_updates_sqlite_job(tmp_path):
    import arm.db as arm_db
    from arm.core.progress import JobProgressReporter
    from arm.models.job import Job

    db_path = tmp_path / "arm.db"
    engine = arm_db.init_db(f"sqlite:///{db_path}")
    arm_db.Base.metadata.create_all(engine)

    session = arm_db.get_session()
    with patch.object(Job, "parse_udev"), patch.object(Job, "get_pid"):
        job = Job("/dev/disk2")
    job.status = "ripping"
    session.add(job)
    session.commit()
    job_id = job.job_id

    reporter = JobProgressReporter(job_id=job_id, min_interval_sec=0.0)
    assert reporter.update(
        stage="ripping",
        percent=42.5,
        eta="00h03m10s",
        current_track="1/4",
        force=True,
    ) is True

    session.expire_all()
    refreshed = session.get(Job, job_id)
    assert refreshed is not None
    assert refreshed.stage == "ripping"
    assert refreshed.progress_percent == pytest.approx(42.5)
    assert refreshed.eta == "00h03m10s"
    assert refreshed.current_track == "1/4"


def test_json_api_process_logfile_prefers_db_progress(monkeypatch):
    from arm.ui import json_api

    monkeypatch.setattr(
        json_api,
        "process_makemkv_logfile",
        lambda *_a, **_kw: pytest.fail("Should not scrape MakeMKV log when DB progress is set"),
    )
    monkeypatch.setattr(
        json_api,
        "process_handbrake_logfile",
        lambda *_a, **_kw: pytest.fail("Should not scrape HandBrake log when DB progress is set"),
    )

    job = SimpleNamespace(
        job_id=7,
        disctype="bluray",
        status="ripping",
        logfile="7.log",
        progress_percent=67.5,
        eta="00h02m00s",
        stage="ripping",
        current_track="2/3",
    )
    results = {}
    out = json_api.process_logfile("/tmp/7.log", job, results)
    assert out["progress"] == "67.50"
    assert out["progress_round"] == 67
    assert out["eta"] == "00h02m00s"
    assert out["stage"] == "ripping"
    assert out["current_track"] == "2/3"


def test_json_api_process_logfile_falls_back_when_db_progress_none(monkeypatch):
    from arm.ui import json_api

    called = []
    monkeypatch.setattr(
        json_api,
        "process_makemkv_logfile",
        lambda job, res: called.append(job.job_id) or res,
    )
    job = SimpleNamespace(
        job_id=8,
        disctype="dvd",
        status="ripping",
        logfile="8.log",
        progress_percent=None,
    )
    json_api.process_logfile("/tmp/8.log", job, {})
    assert called == [8]


def test_makemkv_run_reports_prgv_progress(tmp_path, monkeypatch):
    from arm.ripper import makemkv

    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.stdout = iter([
        'PRGC:1,0,"Saving"',
        "PRGV:32768,32768,65536",
    ])
    fake_popen = MagicMock()
    fake_popen.__enter__ = MagicMock(return_value=fake_proc)
    fake_popen.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr(
        makemkv,
        "get_platform",
        lambda: SimpleNamespace(resolve_makemkv_binary=lambda: tmp_path / "makemkvcon"),
    )
    monkeypatch.setattr(makemkv.subprocess, "Popen", lambda *_a, **_kw: fake_popen)

    events = []
    from arm.core.progress import JobProgressReporter
    reporter = JobProgressReporter(job_id=None, min_interval_sec=0.0, callback=events.append)

    list(makemkv.run(["info"], makemkv.OutputType.MSG, progress_reporter=reporter))
    assert any(e["progress_percent"] == pytest.approx(50.0) for e in events)
    assert events[-1]["progress_percent"] == pytest.approx(100.0)


def test_ffmpeg_run_transcode_cmd_reports_progress(monkeypatch):
    from arm.ripper import ffmpeg

    monkeypatch.setattr(ffmpeg.cfg, "arm_config", {
        "FFMPEG_CLI": "ffmpeg",
        "FFMPEG_ARGS": "",
    }, raising=False)
    monkeypatch.setattr(ffmpeg.subprocess, "check_output", lambda *_a, **_kw: b"10.0\n")

    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("frame=10 fps=30 q=28.0 size=100kB time=00:00:05.00 bitrate=100kbits/s\n")
    fake_proc.returncode = 0
    fake_proc.wait = MagicMock(return_value=0)
    monkeypatch.setattr(ffmpeg.subprocess, "Popen", lambda *_a, **_kw: fake_proc)

    events = []
    orig_reporter = ffmpeg.JobProgressReporter

    def _capture_reporter(job_id, **_kw):
        return orig_reporter(job_id=job_id, min_interval_sec=0.0, callback=events.append)

    monkeypatch.setattr(ffmpeg, "JobProgressReporter", _capture_reporter)

    job = SimpleNamespace(
        job_id=None,
        disctype="dvd",
        config=SimpleNamespace(FFMPEG_PRE_FILE_ARGS="", FFMPEG_POST_FILE_ARGS="-c:v libx264"),
    )
    ffmpeg.run_transcode_cmd("/tmp/title00.mkv", "/tmp/out.mp4", job)

    assert any(e["progress_percent"] == pytest.approx(50.0) for e in events)
    assert events[-1]["progress_percent"] == pytest.approx(100.0)
    assert events[-1]["stage"] == "transcoding"


def test_audio_native_reports_progress(tmp_path, monkeypatch):
    from arm.ripper import audio_native

    wav1 = tmp_path / "track01.cdda.wav"
    wav2 = tmp_path / "track02.cdda.wav"
    wav1.write_bytes(b"RIFF")
    wav2.write_bytes(b"RIFF")

    monkeypatch.setattr(audio_native, "_rip_wavs", lambda *_a, **_kw: [wav1, wav2])
    monkeypatch.setattr(audio_native, "_fetch_cover_art", lambda *_a, **_kw: None)
    monkeypatch.setattr(audio_native, "tag_audio_file", lambda *_a, **_kw: None)
    monkeypatch.setattr(audio_native, "database_updater", lambda *_a, **_kw: None)

    fake_platform = MagicMock()
    monkeypatch.setattr(audio_native, "get_platform", lambda: fake_platform)

    def _fake_subproc_run(cmd, **_kw):
        out_path = cmd[-2]
        with open(out_path, "wb") as fh:
            fh.write(b"fLaC")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(audio_native.subprocess, "run", _fake_subproc_run)

    events = []
    orig_reporter = audio_native.JobProgressReporter

    def _capture_reporter(job_id, **_kw):
        return orig_reporter(job_id=job_id, min_interval_sec=0.0, callback=events.append)

    monkeypatch.setattr(audio_native, "JobProgressReporter", _capture_reporter)

    job = SimpleNamespace(
        job_id=None,
        disctype="music",
        devpath="/dev/disk2",
        title="Artist - Album",
        artist="Artist",
        album="Album",
        year="2020",
        tracks=[],
        config=SimpleNamespace(
            AUDIO_FORMAT="flac",
            LOGPATH=str(tmp_path / "logs"),
            RAW_PATH=str(tmp_path / "raw"),
            COMPLETED_PATH=str(tmp_path / "completed"),
        ),
    )
    assert audio_native.rip_audio_native(job, "audio.log") is True
    assert events[0]["stage"] == "ripping"
    assert events[-1]["stage"] == "encoding"
    assert events[-1]["progress_percent"] == pytest.approx(100.0)
    assert events[-1]["current_track"] == "2/2"


def test_rip_data_reports_progress(tmp_path, monkeypatch):
    from arm.ripper import utils

    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr(utils.cfg, "arm_config", {"DATA_RIP_PARAMETERS": "bs=1M"}, raising=False)
    monkeypatch.setattr(utils, "convert_job_type", lambda _vt: "data")
    monkeypatch.setattr(utils, "move_files_main", lambda *_a, **_kw: True)
    monkeypatch.setattr(utils.subprocess, "check_output", lambda *_a, **_kw: b"")

    events = []
    orig_reporter = utils.JobProgressReporter

    def _capture_reporter(job_id, **_kw):
        return orig_reporter(job_id=job_id, min_interval_sec=0.0, callback=events.append)

    monkeypatch.setattr(utils, "JobProgressReporter", _capture_reporter)

    log_dir = tmp_path / "logs"
    log_dir.mkdir(exist_ok=True)
    job = SimpleNamespace(
        job_id=None,
        devpath="/dev/sr0",
        label="MY_DATA",
        video_type="data",
        logfile="data.log",
        config=SimpleNamespace(
            RAW_PATH=str(tmp_path / "raw"),
            COMPLETED_PATH=str(tmp_path / "completed"),
            LOGPATH=str(log_dir),
        ),
    )
    assert utils.rip_data(job) is True
    assert events[0]["progress_percent"] == pytest.approx(0.0)
    assert events[-1]["progress_percent"] == pytest.approx(100.0)


def test_handbrake_run_command_reports_progress(tmp_path, monkeypatch):
    from arm.core.progress import JobProgressReporter
    from arm.ripper import handbrake

    hb_log = tmp_path / "hb.log"
    hb_log.write_text("", encoding="utf-8")

    poll_count = [0]

    def _fake_poll():
        poll_count[0] += 1
        if poll_count[0] == 1:
            with open(hb_log, "a", encoding="utf-8") as fh:
                fh.write("Encoding: task 1 of 1, 55.25 % (30.00 fps, avg 29.50 fps, ETA 00h01m12s)\n")
            return None
        return 0

    fake_proc = MagicMock()
    fake_proc.poll = _fake_poll
    fake_proc.returncode = 0
    fake_proc.stdout = io.StringIO("line1\nline2\n")
    monkeypatch.setattr(handbrake.subprocess, "Popen", lambda *_a, **_kw: fake_proc)
    monkeypatch.setattr(handbrake.time, "sleep", lambda _s: None)

    events = []
    reporter = JobProgressReporter(job_id=None, min_interval_sec=0.0, callback=events.append)
    out = handbrake.run_handbrake_command(
        "HandBrakeCLI -i a -o b",
        progress_reporter=reporter,
        logfile=str(hb_log),
        current_track="1/1",
    )

    assert out == "line1\nline2\n"
    assert events[0]["progress_percent"] == pytest.approx(0.0)
    assert any(
        e["progress_percent"] == pytest.approx(55.25) and e["eta"] == "00h01m12s"
        for e in events
    )
    assert events[-1]["progress_percent"] == pytest.approx(100.0)
    assert events[-1]["stage"] == "transcoding"


def test_ripper_main_run_exits_quietly_on_drive_locked(tmp_path, monkeypatch):
    from arm.core.locks import DriveLockedError
    from arm.ripper import main as ripper_main

    monkeypatch.setattr(ripper_main.cfg, "get_config", lambda: {"DBFILE": str(tmp_path / "arm.db")})
    monkeypatch.setattr(ripper_main, "setup", MagicMock(side_effect=DriveLockedError("locked")))
    main_mock = MagicMock()
    monkeypatch.setattr(ripper_main, "main", main_mock)
    notify_mock = MagicMock()
    monkeypatch.setattr(ripper_main.utils, "notify", notify_mock)

    ripper_main.run()
    main_mock.assert_not_called()
    notify_mock.assert_not_called()


def test_drive_lock_canonicalizes_disk_and_rdisk(tmp_path):
    from arm.core.locks import DriveLockedError, acquire_drive_lock

    with acquire_drive_lock("/dev/disk2", tmp_path):
        with pytest.raises(DriveLockedError):
            with acquire_drive_lock("/dev/rdisk2", tmp_path):
                pass
    assert (tmp_path / "dev_disk2.lock").exists()


def test_ripper_main_run_enters_inhibit_sleep(tmp_path, monkeypatch):
    import contextlib
    from arm.ripper import main as ripper_main

    events = []

    @contextlib.contextmanager
    def fake_inhibit(reason):
        events.append(("enter", reason))
        try:
            yield
        finally:
            events.append(("exit", reason))

    monkeypatch.setattr(ripper_main.cfg, "get_config", lambda: {"DBFILE": str(tmp_path / "arm.db")})
    monkeypatch.setattr(ripper_main, "get_platform", lambda: SimpleNamespace(inhibit_sleep=fake_inhibit))
    monkeypatch.setattr(ripper_main, "setup", lambda: events.append("setup"))
    monkeypatch.setattr(ripper_main, "main", lambda: events.append("main"))

    ripper_main.run()
    assert events == [("enter", "ARM rip"), "setup", "main", ("exit", "ARM rip")]
