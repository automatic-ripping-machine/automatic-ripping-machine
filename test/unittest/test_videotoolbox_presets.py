"""Tests for Apple VideoToolbox detection, HB_PRESET_UHD routing, and FFMPEG_CLI matching."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import arm.config.config as cfg


def test_macos_detects_videotoolbox_encoders(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    monkeypatch.setattr(
        "subprocess.check_output",
        lambda cmd, **kw: b"vt_h264\nvt_h265\nvt_h265_10bit\nh264_videotoolbox\nhevc_videotoolbox\n",
    )
    caps = MacOSPlatform().detect_hw_encoders("HandBrakeCLI", "ffmpeg")
    assert caps.vt_h264 and caps.vt_h265 and caps.vt_h265_10bit


def test_macos_detect_hw_encoders_handles_missing_binaries(monkeypatch):
    from arm.os_platform.base import HwEncoderCapabilities
    from arm.os_platform.macos import MacOSPlatform

    def _raise(*args, **kwargs):
        raise FileNotFoundError("not found")

    monkeypatch.setattr("subprocess.check_output", _raise)
    caps = MacOSPlatform().detect_hw_encoders("HandBrakeCLI", "ffmpeg")
    assert caps == HwEncoderCapabilities()


def test_macos_detect_hw_encoders_ffmpeg_only(monkeypatch):
    from arm.os_platform.macos import MacOSPlatform

    def _fake_output(cmd, **kwargs):
        if cmd[0] == "HandBrakeCLI":
            raise subprocess.CalledProcessError(1, cmd)
        return b" V..... h264_videotoolbox\n V..... hevc_videotoolbox\n"

    monkeypatch.setattr("subprocess.check_output", _fake_output)
    caps = MacOSPlatform().detect_hw_encoders("HandBrakeCLI", "ffmpeg")
    assert caps.vt_h264 is True
    assert caps.vt_h265 is True
    assert caps.vt_h265_10bit is False


def test_select_handbrake_preset_uhd_configured(monkeypatch):
    from arm.ripper import handbrake

    monkeypatch.setitem(cfg.arm_config, "HB_PRESET_UHD", "H.265 MKV 2160p60")
    job = SimpleNamespace(
        disctype="bluray",
        config=SimpleNamespace(HB_PRESET_BD="HQ 1080p30 Surround", HB_PRESET_DVD="HQ 720p30 Surround"),
    )
    assert handbrake.select_handbrake_preset(job, is_uhd=True) == "H.265 MKV 2160p60"


def test_select_handbrake_preset_uhd_fallback_to_bd(monkeypatch):
    from arm.ripper import handbrake

    monkeypatch.setitem(cfg.arm_config, "HB_PRESET_UHD", "")
    job = SimpleNamespace(
        disctype="bluray",
        config=SimpleNamespace(HB_PRESET_BD="HQ 1080p30 Surround", HB_PRESET_DVD="HQ 720p30 Surround"),
    )
    assert handbrake.select_handbrake_preset(job, is_uhd=True) == "HQ 1080p30 Surround"


def test_select_handbrake_preset_bluray_and_dvd(monkeypatch):
    from arm.ripper import handbrake

    monkeypatch.setitem(cfg.arm_config, "HB_PRESET_UHD", "H.265 MKV 2160p60")
    bd_job = SimpleNamespace(
        disctype="bluray",
        config=SimpleNamespace(HB_PRESET_BD="HQ 1080p30 Surround", HB_PRESET_DVD="HQ 720p30 Surround"),
    )
    dvd_job = SimpleNamespace(
        disctype="dvd",
        config=SimpleNamespace(HB_PRESET_BD="HQ 1080p30 Surround", HB_PRESET_DVD="HQ 720p30 Surround"),
    )
    assert handbrake.select_handbrake_preset(bd_job, is_uhd=False) == "HQ 1080p30 Surround"
    assert handbrake.select_handbrake_preset(dvd_job, is_uhd=True) == "HQ 720p30 Surround"


def test_correct_hb_settings_uses_uhd_preset(monkeypatch):
    from arm.ripper import handbrake

    monkeypatch.setitem(cfg.arm_config, "HB_PRESET_UHD", "H.265 VideoToolbox 2160p")
    job = SimpleNamespace(
        disctype="bluray",
        config=SimpleNamespace(
            HB_ARGS_BD="--subtitle scan",
            HB_PRESET_BD="HQ 1080p30 Surround",
            HB_ARGS_DVD="",
            HB_PRESET_DVD="HQ 720p30 Surround",
        ),
    )
    hb_args, hb_preset = handbrake.correct_hb_settings(job, is_uhd=True)
    assert hb_args == "--subtitle scan"
    assert hb_preset == "H.265 VideoToolbox 2160p"


def test_ffmpeg_sleep_check_normalizes_cli_name(monkeypatch):
    from arm.ripper import ffmpeg

    recorded = []
    monkeypatch.setitem(cfg.arm_config, "FFMPEG_CLI", "/opt/homebrew/bin/FFMPEG")
    monkeypatch.setitem(cfg.arm_config, "MAX_CONCURRENT_TRANSCODES", 2)
    monkeypatch.setattr(ffmpeg.utils, "database_updater", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        ffmpeg.utils,
        "sleep_check_process",
        lambda proc_str, max_procs, **kw: recorded.append((proc_str, max_procs)),
    )

    ffmpeg.ffmpeg_sleep_check(SimpleNamespace())
    assert recorded == [("ffmpeg", 2)]


def test_sleep_check_process_matches_lowercase_ffmpeg(monkeypatch):
    from arm.ripper import utils

    calls = [0]

    def _fake_iter(attrs):
        calls[0] += 1
        if calls[0] == 1:
            return [SimpleNamespace(info={"name": "ffmpeg"})]
        return []

    monkeypatch.setattr(utils.psutil, "process_iter", _fake_iter)
    monkeypatch.setattr(utils.time, "sleep", lambda s: None)

    assert utils.sleep_check_process("FFMPEG", 1, sleep=(1, 2, 1)) is True
    assert calls[0] == 2


def test_handbrake_mkv_and_main_feature_select_uhd_preset_via_ffprobe(tmp_path, monkeypatch):
    from arm.ripper import handbrake

    src_dir = tmp_path / "raw"
    src_dir.mkdir()
    (src_dir / "title_t00.mkv").write_bytes(b"")
    out_dir = tmp_path / "transcode"
    out_dir.mkdir()
    log_file = tmp_path / "hb.log"

    monkeypatch.setitem(cfg.arm_config, "HB_PRESET_UHD", "H.265 VideoToolbox 2160p")
    monkeypatch.setitem(cfg.arm_config, "DEST_EXT", "mkv")
    monkeypatch.setattr(handbrake, "handbrake_sleep_check", lambda job: None)
    monkeypatch.setattr(handbrake.db.session, "commit", lambda: None)
    monkeypatch.setattr(handbrake.subprocess, "check_output", lambda *a, **kw: b"2160\n")

    recorded_cmds = []
    monkeypatch.setattr(
        handbrake,
        "build_handbrake_command",
        lambda src, dst, preset, args, log, **kw: recorded_cmds.append(preset) or ["HandBrakeCLI"],
    )
    monkeypatch.setattr(handbrake, "run_handbrake_command", lambda *a, **kw: None)

    fake_track = SimpleNamespace(
        filename="title_t00.mkv",
        orig_filename="",
        ripped=False,
        error="",
        main_feature=True,
    )

    class FakeTracks:
        def filter_by(self, **kw):
            return self

        def first(self):
            return fake_track

        def __iter__(self):
            return iter([fake_track])

    job = SimpleNamespace(
        job_id=99,
        disctype="bluray",
        title="UHD_MOVIE",
        tracks=FakeTracks(),
        pretty_table=lambda: "",
        config=SimpleNamespace(
            HB_ARGS_BD="--subtitle scan",
            HB_PRESET_BD="HQ 1080p30 Surround",
            HB_ARGS_DVD="",
            HB_PRESET_DVD="HQ 720p30 Surround",
        ),
    )

    handbrake.handbrake_mkv(str(src_dir), str(out_dir), str(log_file), job)
    monkeypatch.setattr(handbrake, "get_track_info", lambda src, j: None)
    handbrake.handbrake_main_feature(str(src_dir), str(out_dir), str(log_file), job)

    assert recorded_cmds == ["H.265 VideoToolbox 2160p", "H.265 VideoToolbox 2160p"]
