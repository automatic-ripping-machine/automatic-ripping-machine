"""Unmocked real-binary and macOS-framework contract tests."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS real-contract tests")


def test_macos_handbrake_presets_exist_in_real_binary():
    """Every preset in _MACOS_INIT_OVERRIDES must exist verbatim in `HandBrakeCLI --preset-list`."""
    if not shutil.which("HandBrakeCLI"):
        pytest.skip("HandBrakeCLI not installed")

    from arm.cli.commands_setup import _MACOS_INIT_OVERRIDES

    res = subprocess.run(["HandBrakeCLI", "--preset-list"], capture_output=True, text=True, check=False)
    output = (res.stdout or "") + (res.stderr or "")
    for key in ("HB_PRESET_DVD", "HB_PRESET_BD", "HB_PRESET_UHD"):
        preset = _MACOS_INIT_OVERRIDES[key]
        assert preset in output, f"{key}={preset!r} not found in `HandBrakeCLI --preset-list`"


def test_macos_music_brainz_loads_real_libdiscid():
    """`arm.ripper.music_brainz` loads Homebrew libdiscid cleanly when installed."""
    candidates = (
        Path("/opt/homebrew/lib/libdiscid.0.dylib"),
        Path("/opt/homebrew/lib/libdiscid.dylib"),
        Path("/usr/local/lib/libdiscid.0.dylib"),
        Path("/usr/local/lib/libdiscid.dylib"),
    )
    if not any(path.is_file() for path in candidates):
        pytest.skip("libdiscid not installed")

    import arm.ripper.music_brainz as mb

    assert mb.read is not None


def test_macos_diskarbitration_callbacks_wrap_as_pyobjc_closures():
    """All 3 DiskArbitration registration functions accept `_wrap_da_callback` closures."""
    import DiskArbitration as DA

    from arm.os_platform.macos_watcher import _wrap_da_callback

    for reg_fn in (
        DA.DARegisterDiskAppearedCallback,
        DA.DARegisterDiskDescriptionChangedCallback,
        DA.DARegisterDiskDisappearedCallback,
    ):
        def _cb(*_args):
            return None

        wrapped = _wrap_da_callback(reg_fn, _cb)
        assert hasattr(wrapped, "pyobjc_closure")


def test_macos_cpu_temp_and_volume_space_contracts(tmp_path):
    """Real IOKit HID CPU temp and APFS volume space helpers return valid values."""
    from arm.core.utils import get_macos_cpu_temp, get_volume_space

    temp = get_macos_cpu_temp()
    assert temp is None or (1.0 < temp < 130.0)

    total, avail, pct = get_volume_space(tmp_path)
    assert total > 0
    assert avail >= 0
    assert 0.0 <= pct <= 100.0


def test_macos_cli_tool_flag_contracts():
    """Verify real macOS CLI tools accept the exact flags ARM invokes."""
    drutil_help = subprocess.run(["drutil", "help", "tray"], capture_output=True, text=True, check=False)
    assert "open" in (drutil_help.stdout or "")
    assert "close" in (drutil_help.stdout or "")

    ioreg_help = subprocess.run(["ioreg", "-h"], capture_output=True, text=True, check=False)
    ioreg_out = (ioreg_help.stdout or "") + (ioreg_help.stderr or "")
    assert "-l list properties of all objects" in ioreg_out
    assert "-a archive output" in ioreg_out

    hdiutil_help = subprocess.run(["hdiutil", "makehybrid", "-help"], capture_output=True, text=True, check=False)
    hdi_out = (hdiutil_help.stdout or "") + (hdiutil_help.stderr or "")
    for flag in ("-iso", "-joliet", "-udf", "-o"):
        assert flag in hdi_out

    if shutil.which("cd-paranoia"):
        cdp = subprocess.run(["cd-paranoia", "--help"], capture_output=True, text=True, check=False)
        cdp_out = (cdp.stdout or "") + (cdp.stderr or "")
        assert "-B" in cdp_out and "-d" in cdp_out

    if shutil.which("lsdvd"):
        lsd = subprocess.run(["lsdvd", "-h"], capture_output=True, text=True, check=False)
        lsd_out = (lsd.stdout or "") + (lsd.stderr or "")
        assert "-Oy" in lsd_out
