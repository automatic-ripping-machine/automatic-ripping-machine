"""macOS LaunchAgent service management commands for the ARM CLI."""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
from typing import Any

import click

from arm.config.config import default_config_paths

_SERVICE_LABEL = "com.arm.agent"
_DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def _launchagent_plist_path() -> Path:
    """Return the user LaunchAgent plist path."""
    return Path.home() / "Library" / "LaunchAgents" / f"{_SERVICE_LABEL}.plist"


def _default_log_dir() -> Path:
    """Return the default ARM log directory."""
    return default_config_paths().log_dir


def build_launchagent_plist(
    python_bin: str,
    log_dir: Path,
    with_web: bool = False,
) -> dict[str, Any]:
    """Build a LaunchAgent plist dictionary for running ``arm watch``."""
    args = [python_bin, "-m", "arm.cli.main", "watch"]
    if with_web:
        args.append("--with-web")
    log_root = Path(log_dir)
    env_vars: dict[str, str] = {
        "PATH": _DEFAULT_PATH,
        "PYTHONUNBUFFERED": "1",
    }
    arm_cfg_file = os.environ.get("ARM_CONFIG_FILE")
    if arm_cfg_file:
        env_vars["ARM_CONFIG_FILE"] = arm_cfg_file
    return {
        "Label": _SERVICE_LABEL,
        "ProgramArguments": args,
        "EnvironmentVariables": env_vars,
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(log_root / "arm-agent.stdout.log"),
        "StandardErrorPath": str(log_root / "arm-agent.stderr.log"),
    }


def _require_darwin() -> None:
    if sys.platform != "darwin":
        raise click.ClickException("arm service is only supported on macOS (LaunchAgent).")


def _atomic_write_plist(plist_path: Path, plist_data: dict[str, Any]) -> None:
    """Write a LaunchAgent plist atomically with 0o600 permissions."""
    fd, tmp_name = tempfile.mkstemp(prefix=".com.arm.", suffix=".plist.tmp", dir=str(plist_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            plistlib.dump(plist_data, handle)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, plist_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _gui_domain() -> str:
    """Return the launchctl GUI domain for the current user."""
    return f"gui/{os.getuid()}"


def _service_target() -> str:
    """Return the launchctl service target for the ARM LaunchAgent."""
    return f"{_gui_domain()}/{_SERVICE_LABEL}"


@click.group("service")
def service_group() -> None:
    """Manage the macOS LaunchAgent background service."""


@service_group.command("install")
@click.option("--with-web", is_flag=True, help="Also serve the ARM Web UI from the LaunchAgent.")
def service_install_cmd(with_web: bool) -> None:
    """Install and bootstrap the ARM LaunchAgent."""
    _require_darwin()
    plist_path = _launchagent_plist_path()
    log_dir = _default_log_dir()
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    plist_data = build_launchagent_plist(sys.executable, log_dir, with_web=with_web)
    _atomic_write_plist(plist_path, plist_data)

    subprocess.run(["launchctl", "bootout", _service_target()], capture_output=True, text=True, check=False)
    res = None
    for attempt in range(3):
        res = subprocess.run(
            ["launchctl", "bootstrap", _gui_domain(), str(plist_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            break
        if attempt < 2:
            time.sleep(0.3)
    assert res is not None
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise click.ClickException(f"launchctl bootstrap failed: {detail or res.returncode}")
    click.echo(f"Installed and started {_SERVICE_LABEL} ({plist_path}).")


@service_group.command("uninstall")
def service_uninstall_cmd() -> None:
    """Bootout and remove the ARM LaunchAgent."""
    _require_darwin()
    plist_path = _launchagent_plist_path()
    subprocess.run(["launchctl", "bootout", _service_target()], capture_output=True, text=True, check=False)
    if plist_path.exists():
        plist_path.unlink()
    click.echo(f"Uninstalled {_SERVICE_LABEL}.")


@service_group.command("status")
def service_status_cmd() -> None:
    """Show the current status of the ARM LaunchAgent."""
    _require_darwin()
    plist_path = _launchagent_plist_path()
    if not plist_path.exists():
        click.echo(f"{_SERVICE_LABEL}: not installed ({plist_path} missing)")
        return

    res = subprocess.run(
        ["launchctl", "print", _service_target()],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        click.echo(f"{_SERVICE_LABEL}: installed ({plist_path}), not loaded")
        return
    click.echo(f"{_SERVICE_LABEL}: loaded ({plist_path})")
    output = (res.stdout or "").strip()
    if output:
        click.echo(output)
