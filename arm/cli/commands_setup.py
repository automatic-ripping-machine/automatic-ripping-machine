"""Setup, diagnostic, and configuration commands for the ARM CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

import click
from rich.console import Console
from rich.table import Table
import yaml

import arm.config.config as arm_cfg
from arm.core.service import ArmService
import arm.db as arm_db

_REPO_ROOT = Path(__file__).resolve().parents[2]

_MACOS_INIT_OVERRIDES: dict[str, str] = {
    "HB_PRESET_DVD": "H.265 Apple VideoToolbox 1080p",
    "HB_PRESET_BD": "H.265 Apple VideoToolbox 1080p",
    "HB_PRESET_UHD": "H.265 Apple VideoToolbox 2160p 4K",
    "FFMPEG_CLI": "ffmpeg",
    "FFMPEG_LOCAL": "ffmpeg",
    "WEBSERVER_IP": "127.0.0.1",
    "AUDIO_RIPPER": "native",
    "AUDIO_FORMAT": "flac",
}

_STATUS_STYLES: dict[str, str] = {
    "ok": "green",
    "warn": "yellow",
    "fail": "red",
    "skip": "dim",
}


def _resolve_config_file() -> Path:
    """Return the active arm.yaml path without modifying files on disk."""
    env_cfg = os.environ.get("ARM_CONFIG_FILE")
    if env_cfg:
        return Path(env_cfg)
    return arm_cfg.default_config_paths().arm_yaml


def _ensure_apprise_file(apprise_path: Path) -> None:
    """Create apprise.yaml from the repo template if it does not already exist."""
    if apprise_path.exists():
        return
    apprise_path.parent.mkdir(parents=True, exist_ok=True)
    template = _REPO_ROOT / "setup" / "apprise.yaml"
    if template.is_file():
        apprise_path.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        apprise_path.write_text("# Apprise notification configuration\nurls: []\n", encoding="utf-8")


def _parse_config_value(raw: str) -> Any:
    """Parse a CLI config value string into a native Python scalar where appropriate."""
    if raw == "":
        return ""
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw
    if isinstance(parsed, (bool, int, float, str)):
        return parsed
    if parsed is None:
        return None
    return raw


def _seed_default_user_and_system_info() -> None:
    """Idempotently seed the default admin User and SystemInfo rows."""
    import bcrypt

    from arm.models.system_info import SystemInfo
    from arm.models.user import User

    with arm_db.session_scope() as session:
        if session.query(User).count() == 0:
            hashed = bcrypt.gensalt(12)
            default_user = User(
                email="admin",
                password=bcrypt.hashpw(b"password", hashed),
                hashed=hashed,
            )
            session.add(default_user)
            click.echo(
                "Warning: Seeded default Web UI credentials (admin/password). "
                "Change the password after logging in.",
                err=True,
            )
        if session.query(SystemInfo).count() == 0:
            session.add(SystemInfo())


def _chmod_safe(path: Path, mode: int) -> None:
    """Best-effort chmod without failing on platforms/filesystems that reject it."""
    try:
        if path.exists():
            os.chmod(path, mode)
    except OSError:
        pass


def _read_existing_user_keys(arm_yaml: Path) -> set[str]:
    """Return top-level keys already present in an existing user arm.yaml."""
    if not arm_yaml.is_file():
        return set()
    try:
        loaded = yaml.safe_load(arm_yaml.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return {str(k) for k in loaded}
    except (OSError, yaml.YAMLError):
        pass
    return set()


def _apply_init_defaults(
    cfg: dict[str, Any],
    existing_keys: set[str],
    path_defaults: dict[str, str],
) -> None:
    """Populate path and macOS defaults without clobbering existing user customizations."""
    for key, val in path_defaults.items():
        if key not in existing_keys or not str(cfg.get(key) or "").strip():
            cfg[key] = val
    if sys.platform == "darwin":
        for key, val in _MACOS_INIT_OVERRIDES.items():
            if key not in existing_keys:
                cfg[key] = val
        install_path = str(cfg.get("INSTALLPATH") or "").strip()
        if not install_path or not Path(install_path).is_dir():
            cfg["INSTALLPATH"] = f"{_REPO_ROOT}{os.sep}"


@click.command("init")
@click.option(
    "--media-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Root media directory.",
)
@click.option("--non-interactive", is_flag=True, help="Accept defaults without prompting.")
def init_cmd(media_dir: Path | None, non_interactive: bool) -> None:
    """Initialize ARM directories, config files, database, and optical drives."""
    paths = arm_cfg.default_config_paths()
    env_cfg = os.environ.get("ARM_CONFIG_FILE")
    arm_yaml = Path(env_cfg) if env_cfg else paths.arm_yaml
    config_dir = arm_yaml.parent

    default_media_root = paths.raw_dir.parent
    if media_dir is not None:
        media_root = media_dir
    elif non_interactive:
        media_root = default_media_root
    else:
        media_root = Path(click.prompt("Media directory", default=str(default_media_root)))

    raw_dir = media_root / "raw"
    transcode_dir = media_root / "transcode"
    completed_dir = media_root / "completed"
    log_dir = (config_dir / "logs") if env_cfg else paths.log_dir
    db_file = (config_dir / "arm.db") if env_cfg else paths.db_file
    apprise_yaml = (config_dir / "apprise.yaml") if env_cfg else paths.apprise_yaml

    for directory in (config_dir, log_dir, db_file.parent, raw_dir, transcode_dir, completed_dir):
        directory.mkdir(parents=True, exist_ok=True)
    _chmod_safe(config_dir, 0o700)

    existing_user_keys = _read_existing_user_keys(arm_yaml)
    cfg = dict(arm_cfg.load_config(arm_yaml))
    _apply_init_defaults(
        cfg,
        existing_user_keys,
        {
            "RAW_PATH": f"{raw_dir}{os.sep}",
            "TRANSCODE_PATH": f"{transcode_dir}{os.sep}",
            "COMPLETED_PATH": f"{completed_dir}{os.sep}",
            "LOGPATH": f"{log_dir}{os.sep}",
            "DBFILE": str(db_file),
            "APPRISE": str(apprise_yaml),
        },
    )

    arm_cfg.write_arm_config(cfg, arm_yaml)
    arm_cfg.reload_config(arm_yaml)
    _ensure_apprise_file(apprise_yaml)
    _chmod_safe(arm_yaml, 0o600)
    _chmod_safe(apprise_yaml, 0o600)

    db_url = f"sqlite:///{db_file}"
    migrations_dir = Path(arm_db.__file__).resolve().parent / "migrations"
    arm_db.init_db(db_url)
    arm_db.run_migrations(db_url, migrations_dir)
    _seed_default_user_and_system_info()
    _chmod_safe(db_file, 0o600)

    drives: list[dict[str, Any]] = []
    try:
        drives = ArmService(arm_yaml).scan_drives()
    except (ModuleNotFoundError, NotImplementedError, OSError) as exc:
        click.echo(f"Warning: drive scan skipped ({exc})", err=True)

    click.echo(f"Initialized ARM config at {arm_yaml}")
    click.echo(f"Database migrated at {db_file}")
    click.echo(f"Detected {len(drives)} optical drive(s)")


@click.command("doctor")
@click.option("--json", "as_json", is_flag=True, help="Output diagnostics as JSON.")
def doctor_cmd(as_json: bool) -> None:
    """Check external tools, encoders, MakeMKV, libraries, and OS permissions."""
    report = ArmService().run_doctor()
    if as_json:
        click.echo(json.dumps(report, indent=2))
        return

    console = Console()
    table = Table(title="ARM Doctor")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Detail")

    for item in report.get("checks", []):
        status = str(item.get("status", "unknown"))
        style = _STATUS_STYLES.get(status, "")
        status_text = f"[{style}]{status}[/{style}]" if style else status
        table.add_row(str(item.get("name", "")), status_text, str(item.get("detail", "")))

    console.print(table)
    for warning in report.get("warnings", []):
        console.print(f"[yellow]Warning:[/yellow] {warning}")
    overall = "[green]OK[/green]" if report.get("ok") else "[red]ISSUES DETECTED[/red]"
    console.print(f"Overall status: {overall}")


@click.group("config")
def config_group() -> None:
    """Inspect and modify ARM configuration."""


@config_group.command("path")
def config_path_cmd() -> None:
    """Print the active arm.yaml path."""
    click.echo(str(_resolve_config_file()))


@config_group.command("get")
@click.argument("key")
def config_get_cmd(key: str) -> None:
    """Print the value of a configuration key."""
    cfg = ArmService().get_config()
    if key not in cfg:
        raise click.ClickException(f"Config key not found: {key}")
    value = cfg[key]
    if isinstance(value, (dict, list)):
        click.echo(json.dumps(value, indent=2))
    else:
        click.echo("" if value is None else str(value))


@config_group.command("set")
@click.argument("key")
@click.argument("value")
def config_set_cmd(key: str, value: str) -> None:
    """Set a configuration key in arm.yaml."""
    parsed = _parse_config_value(value)
    ArmService().update_config({key: parsed})
    click.echo(f"{key}={parsed}")


@config_group.command("edit")
def config_edit_cmd() -> None:
    """Open arm.yaml in the default editor."""
    cfg_path = _resolve_config_file()
    click.edit(filename=str(cfg_path))
