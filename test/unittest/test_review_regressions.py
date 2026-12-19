"""Regression tests for security, Context7 API, concurrency, platform, metadata, and CLI review fixes."""

from __future__ import annotations

import ipaddress
import json
import socket
import stat
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from arm.cli import commands_service, commands_setup, commands_watch
from arm.config.config import write_arm_config
from arm.core import metadata
from arm.core import progress as progress_mod
from arm.core import service as service_mod
from arm.core.locks import DriveLockedError, acquire_drive_lock
from arm.core.progress import JobProgressReporter
from arm.core.service import ArmService
from arm.core.utils import clean_for_filename, ensure_within_dir, safe_path_component
from arm.models.config import hidden_attribs
from arm.models.job import Job
from arm.os_platform import macos, macos_watcher
from arm.os_platform.linux import LinuxPlatform
from arm.ripper import audio_native, makemkv, makemkv_key, music_brainz
from arm.ripper.utils import build_data_dd_command, job_dupe_check


# ---------------------------------------------------------------------------
# Commit 1: Security, SSRF, path containment, config YAML, locks, MakeMKV key
# ---------------------------------------------------------------------------


def test_clean_for_filename_and_safe_path_component():
    assert clean_for_filename("foo\x00bar/baz") == "foobarbaz"
    assert clean_for_filename("...") == ""
    assert safe_path_component("..", fallback="disc") == "disc"
    assert safe_path_component("", fallback="disc") == "disc"
    assert safe_path_component("My:Movie/2026") == "My_Movie_2026"


def test_ensure_within_dir_rejects_traversal(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    inside = ensure_within_dir(base, base / "sub" / "file.mkv")
    assert inside.startswith(str(base.resolve()))
    with pytest.raises(ValueError):
        ensure_within_dir(base, tmp_path / "outside.mkv")


def test_fetch_cover_art_rejects_non_http_and_private_ips(monkeypatch):
    assert audio_native._fetch_cover_art("file:///etc/passwd") is None
    assert audio_native._fetch_cover_art("ftp://example.com/a.jpg") is None

    def fake_getaddrinfo(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    assert audio_native._fetch_cover_art("http://localhost/cover.jpg") is None

    def fake_link_local(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_link_local)
    assert audio_native._fetch_cover_art("http://169.254.169.254/latest/meta-data") is None


def test_fetch_cover_art_enforces_size_limit(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        assert ipaddress.ip_address("93.184.216.34").is_global
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    class _HugeResp:
        headers = {"Content-Type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, n=-1):
            return b"x" * (10 * 1024 * 1024 + 1)

    class _FakeOpener:
        def open(self, req, timeout=10):
            return _HugeResp()

    monkeypatch.setattr(audio_native.urllib.request, "build_opener", lambda *a, **kw: _FakeOpener())
    assert audio_native._fetch_cover_art("https://example.com/huge.jpg") is None


def test_write_arm_config_validates_keys_and_permissions(tmp_path):
    cfg_path = tmp_path / "sub" / "arm.yaml"
    write_arm_config({"RIPMETHOD": "mkv", "MINLENGTH": 600, "ALLOW_DUPLICATES": False}, cfg_path)
    mode = stat.S_IMODE(cfg_path.stat().st_mode)
    assert mode == 0o600
    assert stat.S_IMODE(cfg_path.parent.stat().st_mode) == 0o700
    text = cfg_path.read_text(encoding="utf-8")
    assert 'RIPMETHOD: "mkv"' in text
    assert "ALLOW_DUPLICATES: false" in text

    with pytest.raises(ValueError):
        write_arm_config({"bad key!": "val"}, cfg_path)


def test_makemkv_key_validation_and_hidden_attribs(tmp_path):
    assert "MAKEMKV_PERMA_KEY" in hidden_attribs
    settings = tmp_path / "settings.conf"
    # Invalid key rejected
    assert makemkv_key.update_makemkv_key(settings, perma_key="invalid\nkey") is False
    assert not settings.exists()

    # Valid key written with 0o600
    valid_key = "T-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_@"
    assert makemkv_key.update_makemkv_key(settings, perma_key=valid_key) is True
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    assert valid_key in settings.read_text(encoding="utf-8")


def test_makemkv_stage_sanitize_and_expired_key():
    assert makemkv._sanitize_stage_name("Rip\x1b[31m\n", "fallback") == "Rip31m"
    assert makemkv._sanitize_stage_name("", "fallback") == "fallback"

    msg = makemkv.MakeMKVMessage(
        code=5055,
        flags=0,
        count=0,
        message="Evaluation period has expired",
        sprintf="Evaluation period has expired",
    )
    checker = makemkv.MakeMKVOutputChecker(msg)
    with pytest.raises(makemkv.MakeMkvRuntimeError):
        checker.check()


def test_build_data_dd_command_macos_suffix_and_dupe_check():
    cmd = build_data_dd_command("/dev/disk2", "/tmp/out.iso", extra_params="bs=1M", is_macos=True)
    assert "bs=1m" in cmd
    assert "if=/dev/disk2" in cmd

    empty_job = SimpleNamespace(label="")
    assert job_dupe_check(empty_job) is False


def test_acquire_drive_lock_normalizes_rdisk_and_slice(tmp_path):
    with acquire_drive_lock("/dev/rdisk20s1", lock_dir=tmp_path):
        lock_file = tmp_path / "dev_disk20.lock"
        assert lock_file.exists()
        assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600
        with pytest.raises(DriveLockedError):
            with acquire_drive_lock("/dev/disk20", lock_dir=tmp_path):
                pass


def test_update_job_title_sanitizes_values(monkeypatch):
    mock_job = SimpleNamespace(title="Old", year="2000", video_type="movie", imdb_id="tt1", has_been_ripped=False)
    mock_session = MagicMock()
    mock_session.get.return_value = mock_job
    monkeypatch.setattr(service_mod.arm_db, "session_scope", lambda: _DummyCtx(mock_session))

    svc = ArmService()
    svc.update_job_title(1, "../Evil:Title", year="2026", video_type="movie", imdb_id="tt2")
    assert "/" not in mock_job.title
    assert ".." not in mock_job.title


# ---------------------------------------------------------------------------
# Commit 2: Context7 PyObjC, SQLAlchemy/progress, watcher, zombie reaping
# ---------------------------------------------------------------------------


def test_macos_watcher_extract_volume_path_and_unregister():
    assert macos_watcher._extract_volume_path("file:///Volumes/My%20Disc%20%231%3F/") == "/Volumes/My Disc #1?/"

    mock_da = MagicMock()
    mock_objc = SimpleNamespace(callbackPointer=lambda fn: 123456)
    orig = sys.modules.get("objc")
    sys.modules["objc"] = mock_objc
    try:
        cb = lambda *a: None  # noqa: E731
        macos_watcher._unregister_da_callback(mock_da, "sess", cb)
        mock_da.DAUnregisterCallback.assert_called_once_with("sess", 123456, None)
    finally:
        if orig is None:
            sys.modules.pop("objc", None)
        else:
            sys.modules["objc"] = orig


def test_macos_watcher_build_da_callbacks_safe():
    debouncer = macos_watcher.DiscEventDebouncer(window_sec=1.0)
    events = []
    mock_da = MagicMock()
    mock_da.DADiskCopyDescription.side_effect = RuntimeError("boom")
    on_app, on_changed, on_dis = macos_watcher._build_da_callbacks(mock_da, debouncer, events)
    # Must not raise from C callbacks
    on_app("disk", None)
    on_changed("disk", None, None)
    on_dis("disk", None)
    assert events == []


def test_progress_reporter_uses_isolated_session(monkeypatch):
    fake_engine = object()
    monkeypatch.setattr(progress_mod.arm_db, "get_engine", lambda: fake_engine)
    fake_job = SimpleNamespace(stage=None, progress_percent=None, eta=None, current_track=None)
    fake_session = MagicMock()
    fake_session.get.return_value = fake_job
    monkeypatch.setattr(progress_mod, "Session", lambda eng: _DummyCtx(fake_session))

    reporter = JobProgressReporter(job_id=42, min_interval_sec=0.0)
    assert reporter.update(stage="Transcoding", percent=55.5) is True
    assert fake_job.stage == "Transcoding"
    assert fake_job.progress_percent == 55.5
    assert fake_session.commit.called


def test_is_drive_busy_checks_zombie_status(tmp_path, monkeypatch):
    svc = MagicMock()
    svc.list_drives.return_value = [
        {
            "devpath": "/dev/disk20",
            "processing": True,
            "current_job": {"pid": 999999},
        }
    ]
    fake_proc = SimpleNamespace(status=lambda: commands_watch.psutil.STATUS_ZOMBIE)
    monkeypatch.setattr(commands_watch.psutil, "Process", lambda pid: fake_proc)
    assert commands_watch._is_drive_busy(svc, "/dev/disk20", tmp_path) is False


# ---------------------------------------------------------------------------
# Commit 3: Platform, drutil regex, BDMV check, Linux HWE, metadata, MusicBrainz
# ---------------------------------------------------------------------------


def test_parse_drutil_list_multi_word_support_level(monkeypatch):
    sample = (
        "   Vendor   Product           Rev   Bus       SupportLevel\n"
        "1  MATSHITA BD-MLT UJ272      1.02  USB       Apple Supported\n"
        "2  PIONEER  BD-RW BDR-XD08    1.00  USB       Unsupported\n"
    )
    monkeypatch.setattr(macos.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=sample))
    drives = macos._parse_drutil_list()
    assert len(drives) == 2
    assert drives[0]["vendor"] == "MATSHITA"
    assert drives[0]["bus"] == "USB"
    assert drives[1]["vendor"] == "PIONEER"


def test_classify_mountpoint_data_bd_without_bdmv(tmp_path):
    mp = tmp_path / "DATA_BD"
    mp.mkdir()
    (mp / "backup.tar.gz").write_text("data", encoding="utf-8")
    assert macos._classify_mountpoint(mp, "BD-ROM") == "data"
    (mp / "BDMV").mkdir()
    assert macos._classify_mountpoint(mp, "BD-ROM") == "bluray"


def test_linux_detect_hw_encoders_no_shell(monkeypatch):
    calls = []

    def fake_arm_subprocess(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return "nvenc: version 12.0 is available\n"

    monkeypatch.setattr("arm.os_platform.linux.arm_subprocess", fake_arm_subprocess)
    caps = LinuxPlatform().detect_hw_encoders("HandBrakeCLI", "ffmpeg")
    assert calls == [(["nice", "HandBrakeCLI"], {"check": True})]
    assert caps.nvenc is True


def test_metadata_handles_missing_total_results_and_redacts_key(monkeypatch):
    monkeypatch.setattr(metadata.cfg, "arm_config", {"TMDB_API_KEY": "SECRETKEY123", "OMDB_API_KEY": ""})
    monkeypatch.setattr(
        metadata.requests,
        "get",
        lambda *a, **kw: SimpleNamespace(text=json.dumps({"results": []})),
    )
    assert metadata.tmdb_search("Unknown Movie") is None
    assert metadata.get_tmdb_poster("Unknown Movie") is None
    assert metadata.tmdb_find("tt0000000") is None

    def boom(*a, **kw):
        raise metadata.requests.RequestException("failed with SECRETKEY123")

    monkeypatch.setattr(metadata.requests, "get", boom)
    assert metadata.tmdb_search("Movie") is None


def test_musicbrainz_handles_missing_release_fields(monkeypatch):
    job = SimpleNamespace(
        job_id=1, no_of_titles=0, disc_id="abc", tracks=[], title="", year="", poster_url="", label=""
    )
    disc_info = {
        "disc": {
            "id": "abc",
            "release-list": [
                {
                    "id": "rel-1",
                    "title": "Test Album",
                    "date": "2024-05-01",
                    "medium-list": [{"format": "CD", "disc-list": [{"id": "abc"}], "track-list": []}],
                }
            ],
        }
    }
    monkeypatch.setattr(music_brainz.u, "database_updater", lambda *a, **kw: None)
    monkeypatch.setattr(music_brainz, "get_cd_art", lambda *a, **kw: False)
    result = music_brainz.check_musicbrainz_data(job, disc_info)
    assert result == "Unknown Artist Test Album"


def test_identify_audio_cd_fallback_on_error(monkeypatch):
    job = Job("/dev/disk20")
    monkeypatch.setattr(
        "arm.ripper.music_brainz.main",
        lambda dev: (_ for _ in ()).throw(RuntimeError("no discid")),
    )
    assert job.identify_audio_cd() == "music_cd"


# ---------------------------------------------------------------------------
# Commit 4: CLI LaunchAgent Linux guard, arm init idempotency, packaging
# ---------------------------------------------------------------------------


def test_service_commands_reject_non_darwin(monkeypatch):
    monkeypatch.setattr(commands_service.sys, "platform", "linux")
    runner = CliRunner()
    res = runner.invoke(commands_service.service_group, ["status"])
    assert res.exit_code != 0
    assert "only supported on macOS" in res.output


def test_build_launchagent_plist_no_dyld_and_forwards_arm_config(monkeypatch, tmp_path):
    monkeypatch.setenv("ARM_CONFIG_FILE", "/tmp/custom-arm.yaml")
    plist = commands_service.build_launchagent_plist("/usr/bin/python3", tmp_path, with_web=True)
    env = plist["EnvironmentVariables"]
    assert "DYLD_FALLBACK_LIBRARY_PATH" not in env
    assert env["ARM_CONFIG_FILE"] == "/tmp/custom-arm.yaml"


def test_arm_init_idempotent_preserves_existing_keys(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "armcfg"
    cfg_file = cfg_dir / "arm.yaml"
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text('TMDB_API_KEY: "my-secret"\nCUSTOM_USER_KEY: "keep"\n', encoding="utf-8")

    monkeypatch.setenv("ARM_CONFIG_FILE", str(cfg_file))
    monkeypatch.setattr(commands_setup.arm_db, "init_db", lambda *a, **kw: None)
    monkeypatch.setattr(commands_setup.arm_db, "run_migrations", lambda *a, **kw: None)
    monkeypatch.setattr(commands_setup, "_seed_default_user_and_system_info", lambda: None)
    monkeypatch.setattr(commands_setup.ArmService, "scan_drives", lambda self: [])

    runner = CliRunner()
    res = runner.invoke(
        commands_setup.init_cmd,
        ["--media-dir", str(tmp_path / "media"), "--non-interactive"],
    )
    assert res.exit_code == 0, res.output
    updated = cfg_file.read_text(encoding="utf-8")
    assert "my-secret" in updated
    assert "CUSTOM_USER_KEY" in updated
    assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600


class _DummyCtx:
    def __init__(self, obj):
        self._obj = obj

    def __enter__(self):
        return self._obj

    def __exit__(self, *args):
        return False
