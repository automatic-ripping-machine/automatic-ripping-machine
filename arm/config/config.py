#!/usr/bin/python3
"""Lazy, OS-aware YAML configuration loader."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

import yaml

import arm.config.config_utils as config_utils

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMMENTS_FILE = Path(__file__).resolve().parent / "comments.json"
_LAZY_ATTRS = (
    "arm_config",
    "arm_config_path",
    "abcde_config",
    "abcde_config_path",
    "apprise_config",
    "apprise_config_path",
)

arm_config: dict[str, Any]
arm_config_path: str
abcde_config: str
abcde_config_path: str
apprise_config: dict[str, Any]
apprise_config_path: str


@dataclass(frozen=True)
class ArmConfigPaths:
    """Resolved OS-specific default filesystem paths for ARM."""

    config_dir: Path
    arm_yaml: Path
    apprise_yaml: Path
    abcde_conf: Path
    db_file: Path
    log_dir: Path
    runtime_dir: Path
    raw_dir: Path
    transcode_dir: Path
    completed_dir: Path
    music_dir: Path


_MACOS_APP_SUPPORT = "Application Support"
_ARM_YAML_FILENAME = "arm.yaml"


def default_config_paths(platform_name: str | None = None) -> ArmConfigPaths:
    """Return OS-appropriate default paths for ARM config, DB, logs, and media."""
    target = (platform_name or sys.platform).lower()
    if target.startswith("darwin"):
        home = Path.home()
        try:
            from platformdirs.macos import MacOS
            mac_dirs = MacOS("ARM")
            config_dir = Path(mac_dirs.user_config_dir)
            log_dir = Path(mac_dirs.user_log_dir)
        except ImportError:
            config_dir = home / "Library" / _MACOS_APP_SUPPORT / "ARM"
            log_dir = home / "Library" / "Logs" / "ARM"
        if _MACOS_APP_SUPPORT not in str(config_dir):
            config_dir = home / "Library" / _MACOS_APP_SUPPORT / "ARM"
        movies_dir = home / "Movies" / "ARM"
        return ArmConfigPaths(
            config_dir=config_dir,
            arm_yaml=config_dir / _ARM_YAML_FILENAME,
            apprise_yaml=config_dir / "apprise.yaml",
            abcde_conf=config_dir / "abcde.conf",
            db_file=config_dir / "arm.db",
            log_dir=log_dir,
            runtime_dir=config_dir / "run",
            raw_dir=movies_dir / "raw",
            transcode_dir=movies_dir / "transcode",
            completed_dir=movies_dir / "completed",
            music_dir=home / "Music" / "ARM",
        )

    config_dir = Path("/etc/arm/config")
    return ArmConfigPaths(
        config_dir=config_dir,
        arm_yaml=config_dir / _ARM_YAML_FILENAME,
        apprise_yaml=config_dir / "apprise.yaml",
        abcde_conf=config_dir / "abcde.conf",
        db_file=Path("/home/arm/db/arm.db"),
        log_dir=Path("/home/arm/logs"),
        runtime_dir=Path("/home/arm/run"),
        raw_dir=Path("/home/arm/media/raw"),
        transcode_dir=Path("/home/arm/media/transcode"),
        completed_dir=Path("/home/arm/media/completed"),
        music_dir=Path("/home/arm/music"),
    )


_arm_config: dict[str, Any] | None = None
_arm_config_path: str | None = None
_abcde_config: str | None = None
_abcde_config_path: str | None = None
_apprise_config: dict[str, Any] | None = None
_apprise_config_path: str | None = None
_loaded_env_config_file: str | None = None
_loaded_explicit_path: Path | None = None


def _reset_lazy_globals() -> None:
    """Clear any directly assigned lazy attributes so __getattr__ stays active."""
    for attr in _LAZY_ATTRS:
        globals().pop(attr, None)


_reset_lazy_globals()


def _load_yaml_dict(fp: str | Path) -> dict[str, Any]:
    with open(fp, "r", encoding="utf-8") as yaml_file:
        data = yaml.safe_load(yaml_file)
    return data if isinstance(data, dict) else {}


def _load_abcde(fp: str | Path | None) -> str:
    if not fp:
        return ""
    try:
        with open(fp, "r", encoding="utf-8") as abcde_read_file:
            return abcde_read_file.read()
    except OSError:
        return ""


def _resolve_target_path(config_path: str | Path | None) -> Path:
    if config_path is not None:
        return Path(config_path)
    env_path = os.environ.get("ARM_CONFIG_FILE")
    if env_path:
        return Path(env_path)
    return default_config_paths().arm_yaml


def _resolve_template_path(user_cfg: dict[str, Any]) -> Path:
    install_path = user_cfg.get("INSTALLPATH")
    if install_path:
        candidate = Path(str(install_path)) / "setup" / _ARM_YAML_FILENAME
        if candidate.is_file():
            return candidate
    return _REPO_ROOT / "setup" / _ARM_YAML_FILENAME


def _apply_darwin_defaults(merged: dict[str, Any], paths: ArmConfigPaths) -> None:
    merged["ABCDE_CONFIG_FILE"] = str(paths.abcde_conf)
    merged["APPRISE"] = str(paths.apprise_yaml)
    merged["RAW_PATH"] = f"{paths.raw_dir}{os.sep}"
    merged["TRANSCODE_PATH"] = f"{paths.transcode_dir}{os.sep}"
    merged["COMPLETED_PATH"] = f"{paths.completed_dir}{os.sep}"
    merged["LOGPATH"] = f"{paths.log_dir}{os.sep}"
    merged["DBFILE"] = str(paths.db_file)
    merged["INSTALLPATH"] = f"{_REPO_ROOT}{os.sep}"
    if not merged.get("AUDIO_RIPPER") or merged.get("AUDIO_RIPPER") == "abcde":
        merged["AUDIO_RIPPER"] = "native"


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load ARM configuration without modifying files on disk."""
    global _arm_config, _arm_config_path
    global _abcde_config, _abcde_config_path
    global _apprise_config, _apprise_config_path
    global _loaded_env_config_file, _loaded_explicit_path

    target = _resolve_target_path(config_path)
    user_exists = target.is_file()
    user_cfg = _load_yaml_dict(target) if user_exists else {}

    template_path = _resolve_template_path(user_cfg)
    merged = _load_yaml_dict(template_path) if template_path.is_file() else {}
    if sys.platform == "darwin":
        _apply_darwin_defaults(merged, default_config_paths("darwin"))
    merged.update(user_cfg)

    os_paths = default_config_paths()
    abcde_path = str(merged.get("ABCDE_CONFIG_FILE") or os_paths.abcde_conf)
    apprise_path = str(merged.get("APPRISE") or os_paths.apprise_yaml)

    try:
        apprise_cfg = _load_yaml_dict(apprise_path)
    except OSError:
        apprise_cfg = {}

    _reset_lazy_globals()
    _arm_config = merged
    _arm_config_path = str(target)
    _abcde_config_path = abcde_path
    _abcde_config = _load_abcde(abcde_path)
    _apprise_config_path = apprise_path
    _apprise_config = apprise_cfg
    _loaded_env_config_file = os.environ.get("ARM_CONFIG_FILE")
    _loaded_explicit_path = Path(config_path) if config_path is not None else None
    return _arm_config


def _ensure_loaded() -> None:
    env_changed = os.environ.get("ARM_CONFIG_FILE") != _loaded_env_config_file
    if _arm_config is None or env_changed:
        load_config()


def get_config() -> dict[str, Any]:
    """Return the active ARM configuration dict, loading lazily if needed."""
    _ensure_loaded()
    assert _arm_config is not None
    return _arm_config


def reload_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Reload ARM configuration from disk."""
    target = config_path
    if target is None and not os.environ.get("ARM_CONFIG_FILE"):
        target = _loaded_explicit_path
    return load_config(target)


def _load_comments() -> dict[str, Any]:
    if not _COMMENTS_FILE.is_file():
        return {}
    with open(_COMMENTS_FILE, "r", encoding="utf-8") as comments_file:
        data = json.load(comments_file)
    return data if isinstance(data, dict) else {}


_VALID_CONFIG_KEY_RE = re.compile(r"^[A-Za-z_]\w*$")


def _format_arm_value(key: str, value: Any) -> str:
    if not _VALID_CONFIG_KEY_RE.match(str(key)):
        raise ValueError(f"Invalid config key: {key!r}")
    if value is None:
        return f"{key}:\n"
    if isinstance(value, bool):
        return f"{key}: {'true' if value else 'false'}\n"
    if isinstance(value, int):
        return f"{key}: {value}\n"
    text_value = str(value)
    lowered = text_value.lower()
    if lowered in ("true", "false"):
        return f"{key}: {lowered}\n"
    try:
        post_value = int(text_value)
        return f"{key}: {post_value}\n"
    except ValueError:
        return f"{key}: {json.dumps(text_value)}\n"


def _atomic_write_config(target: Path, content: str) -> None:
    """Atomically write config text with 0o600 permissions."""
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".arm_cfg.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def write_arm_config(config: dict[str, Any], target_path: str | Path) -> None:
    """Serialize an ARM config dictionary to YAML with section and key comments."""
    target = Path(target_path)
    comments = _load_comments()

    if not comments:
        for key in config:
            if not _VALID_CONFIG_KEY_RE.match(str(key)):
                raise ValueError(f"Invalid config key: {key!r}")
        _atomic_write_config(target, yaml.safe_dump(dict(config), sort_keys=False))
        return

    begin_header = comments.get("ARM_CFG_GROUPS", {}).get("BEGIN", "")
    lines = [begin_header + "\n\n"] if begin_header else []
    for key, value in dict(config).items():
        lines.append(config_utils.arm_yaml_check_groups(comments, key))
        comment = comments.get(str(key))
        lines.append(f"\n{comment}\n" if comment else "\n")
        lines.append(_format_arm_value(key, value))

    _atomic_write_config(target, "".join(lines))


def __getattr__(name: str) -> Any:
    if name not in _LAZY_ATTRS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    _ensure_loaded()
    return {
        "arm_config": _arm_config,
        "arm_config_path": _arm_config_path,
        "abcde_config": _abcde_config,
        "abcde_config_path": _abcde_config_path,
        "apprise_config": _apprise_config,
        "apprise_config_path": _apprise_config_path,
    }[name]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_ATTRS))
