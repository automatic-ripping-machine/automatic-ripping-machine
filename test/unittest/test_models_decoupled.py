from __future__ import annotations

import os
import subprocess
import sys

import psutil
import pytest


def test_models_import_without_pyudev_or_flask():
    script = (
        "import sys\n"
        "for mod in ('pyudev', 'fcntl', 'flask', 'flask_login', 'flask_sqlalchemy', 'arm.ui'):\n"
        "    sys.modules[mod] = None\n"
        "from arm.models import (\n"
        "    AlembicVersion, Config, Job, Notifications,\n"
        "    SystemDrives, SystemInfo, Track, UISettings, User,\n"
        ")\n"
        "job = Job()\n"
        "assert job.devpath is None\n"
        "assert hasattr(User, 'is_authenticated')\n"
        "user = User(email='a@b.com')\n"
        "assert user.is_authenticated is True\n"
        "assert user.is_active is True\n"
        "assert user.is_anonymous is False\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stderr:\n{result.stderr}"


def test_darwin_cpu_info_returns_str(monkeypatch):
    from arm.models.system_info import SystemInfo

    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"Apple M2 Max\n")
    info = SystemInfo()
    assert isinstance(info.cpu, str)
    assert info.cpu == "Apple M2 Max"


def test_job_pid_hash_and_is_process_alive(monkeypatch):
    from arm.models.job import Job

    job = Job()
    expected_create_time = int(psutil.Process(os.getpid()).create_time())
    assert job.pid == os.getpid()
    assert job.pid_hash == expected_create_time
    assert job.is_process_alive() is True

    # Recycled PID (create_time mismatch) must report not alive
    job.pid_hash = expected_create_time - 100
    assert job.is_process_alive() is False

    # Missing PID must report not alive
    job.pid = None
    assert job.is_process_alive() is False

    # Non-existent PID must report not alive
    job.pid = 99999999
    job.pid_hash = 12345
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: False)
    assert job.is_process_alive() is False


def test_models_work_with_standalone_db_and_query_property(tmp_path, monkeypatch):
    from arm.db import Base, init_db, session_scope
    from arm.models import Job, SystemDrives, SystemInfo

    monkeypatch.setattr(Job, "parse_udev", lambda self: None)

    db_path = tmp_path / "models_test.db"
    engine = init_db(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)

    with session_scope() as session:
        job = Job(devpath="/dev/rdisk4_long_device_path_for_macos")
        job.mountpoint = "/Volumes/MY_VERY_LONG_VOLUME_MOUNT_PATH_TEST"
        job.progress_percent = 42.5
        job.eta = "00:12:34"
        job.current_track = "Track 01"
        session.add(job)

        drive = SystemDrives()
        drive.connection = "USB 3.2 Gen 2x2 External"
        session.add(drive)

        info = SystemInfo(name="Mac Mini", description="test")
        info.cpu = "Apple M2 Pro (12-core CPU, 19-core GPU)"
        info.mem_total = 32.0
        session.add(info)

    queried_job = Job.query.filter_by(eta="00:12:34").one()
    assert queried_job.devpath == "/dev/rdisk4_long_device_path_for_macos"
    assert queried_job.mountpoint == "/Volumes/MY_VERY_LONG_VOLUME_MOUNT_PATH_TEST"
    assert queried_job.progress_percent == pytest.approx(42.5)
    assert queried_job.current_track == "Track 01"

    queried_drive = SystemDrives.query.first()
    assert queried_drive.connection == "USB 3.2 Gen 2x2 External"

    queried_info = SystemInfo.query.first()
    assert queried_info.cpu == "Apple M2 Pro (12-core CPU, 19-core GPU)"


def test_query_before_init_db_raises(monkeypatch):
    import arm.db as arm_db
    from arm.models.job import Job

    monkeypatch.setattr(arm_db, "_session_factory", None)
    with pytest.raises(RuntimeError, match="Database not initialized"):
        _ = Job.query


def test_system_drives_tray_status_non_linux_returns_none(monkeypatch):
    import sys

    from arm.models.system_drives import _tray_status

    monkeypatch.setattr(sys, "platform", "win32")
    assert _tray_status("/dev/rdisk4") is None
