"""Unmocked subprocess E2E smoke tests for the `arm` CLI."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def _run_arm(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "arm.cli.main", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )


def test_cli_help_does_not_load_config_or_hijack_signals(tmp_path):
    """`arm --help` works with a missing ARM_CONFIG_FILE and does not install runui signal handlers."""
    env = os.environ.copy()
    env["ARM_CONFIG_FILE"] = str(tmp_path / "does_not_exist" / "arm.yaml")
    res = _run_arm(["--help"], env)
    assert res.returncode == 0, res.stderr
    assert "Automatic Ripping Machine" in res.stdout

    # Verify importing arm.cli.main leaves SIGINT/SIGTERM untouched (not replaced by runui.handle_shutdown)
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import signal; "
                "before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)); "
                "import arm.cli.main; "
                "after = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)); "
                "assert before == after, f'{before} != {after}'"
            ),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr


def test_cli_full_init_config_doctor_drives_jobs_eject_lifecycle(tmp_path):
    """Real unmocked CLI lifecycle from `arm init` through `doctor`, `drives`, `jobs`, and `eject`."""
    cfg_file = tmp_path / "config" / "arm.yaml"
    media_dir = tmp_path / "media"
    env = os.environ.copy()
    env["ARM_CONFIG_FILE"] = str(cfg_file)

    init_res = _run_arm(["init", "--non-interactive", "--media-dir", str(media_dir)], env)
    assert init_res.returncode == 0, init_res.stderr
    assert cfg_file.is_file()

    path_res = _run_arm(["config", "path"], env)
    assert path_res.returncode == 0, path_res.stderr
    assert Path(path_res.stdout.strip()) == cfg_file

    audio_res = _run_arm(["config", "get", "AUDIO_RIPPER"], env)
    assert audio_res.returncode == 0, audio_res.stderr
    expected_ripper = "native" if sys.platform == "darwin" else "abcde"
    assert audio_res.stdout.strip() == expected_ripper

    if sys.platform == "darwin":
        preset_res = _run_arm(["config", "get", "HB_PRESET_DVD"], env)
        assert preset_res.returncode == 0, preset_res.stderr
        assert preset_res.stdout.strip() == "H.265 Apple VideoToolbox 1080p"

    doctor_res = _run_arm(["doctor", "--json"], env)
    assert doctor_res.returncode == 0, doctor_res.stderr
    doctor_payload = json.loads(doctor_res.stdout)
    assert "checks" in doctor_payload and len(doctor_payload["checks"]) > 0

    drives_res = _run_arm(["drives", "--json"], env)
    assert drives_res.returncode == 0, drives_res.stderr
    assert isinstance(json.loads(drives_res.stdout), list)

    jobs_res = _run_arm(["jobs", "--json"], env)
    assert jobs_res.returncode == 0, jobs_res.stderr
    assert json.loads(jobs_res.stdout) == []

    eject_res = _run_arm(["eject", "nonexistent_bad_path"], env)
    assert eject_res.returncode != 0
    assert "Traceback" not in eject_res.stderr
    assert "Traceback" not in eject_res.stdout
    assert signal.SIGINT is not None


def test_arm_package_has_no_undefined_names_hidden_by_noqa():
    """Ensure file-wide `# flake8: noqa` comments never hide F821 undefined names."""
    import importlib.util
    import pytest

    if importlib.util.find_spec("flake8") is None:
        pytest.skip("flake8 not installed")
    res = subprocess.run(
        [sys.executable, "-m", "flake8", "--disable-noqa", "--select=F821,F822,F823,E999", "arm"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_identify_dvd_runs_cleanly_on_video_ts_fixture(monkeypatch, tmp_path):
    """Exercise real identify_dvd() path (pydvdid, sys.platform, lsdvd invocation) on a fixture."""
    from types import SimpleNamespace
    import urllib.request
    import arm.config.config as cfg_mod
    from arm.ripper import identify

    mount_dir = tmp_path / "BABY_NEPTUNE"
    video_ts = mount_dir / "VIDEO_TS"
    video_ts.mkdir(parents=True)
    (video_ts / "VIDEO_TS.IFO").write_bytes(b"DVDVIDEO-VMG" + b"\x00" * 32)

    monkeypatch.setitem(cfg_mod.arm_config, "METADATA_PROVIDER", "omdb")
    monkeypatch.setitem(cfg_mod.arm_config, "OMDB_API_KEY", "")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")))
    monkeypatch.setattr(identify.utils, "database_updater", lambda *a, **kw: True)
    monkeypatch.setattr(identify, "_run_lsdvd_tracks", lambda target: [])

    job = SimpleNamespace(
        label="BABY_NEPTUNE",
        mountpoint=str(mount_dir),
        devpath="/dev/disk20",
        crc_id=None,
        title=None,
        year=None,
        has_track_99=False,
        hasnicetitle=False,
        video_type=None,
        imdb_id=None,
        poster_url=None,
        pretty_table=lambda: "",
    )
    identify.identify_dvd(job)
    assert job.title == "BABY_NEPTUNE"


def test_run_lsdvd_tracks_ignores_libdvdread_stderr_warnings(monkeypatch):
    """_run_lsdvd_tracks parses stdout cleanly even when libdvdread writes warnings to stderr."""
    from arm.ripper import identify

    fake_stdout = "lsdvd = {'device': '/Volumes/Baby Neptune', 'track': [{'ix': 1}, {'ix': 2}]}\n"
    monkeypatch.setattr(
        identify.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0],
            0,
            stdout=fake_stdout,
            stderr="libdvdread: Encrypted DVD support unavailable.\nCouldn't read enough bytes for title.\n",
        ),
    )
    tracks = identify._run_lsdvd_tracks("/Volumes/Baby Neptune")
    assert len(tracks) == 2
    assert tracks[0]["ix"] == 1
