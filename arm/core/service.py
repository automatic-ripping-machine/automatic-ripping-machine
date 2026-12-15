"""Unified programmatic service facade shared by CLI and Web UI."""

from __future__ import annotations

import ctypes.util
from datetime import datetime
import hashlib
import logging
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import threading
from typing import Any

import psutil

import arm.config.config as arm_cfg
import arm.db as arm_db
from arm.core.utils import safe_path_component, terminate_process_tree
from arm.models.job import Job, JobState
from arm.models.system_drives import SystemDrives
from arm.models.track import Track
from arm.os_platform import get_platform
from arm.os_platform.base import OpticalDriveInfo

logger = logging.getLogger(__name__)

LOG_CHUNK_BYTES = 1024 * 1024

_COMMON_LIB_DIRS = (
    Path("/opt/homebrew/lib"),
    Path("/usr/local/lib"),
    Path("/usr/lib"),
    Path("/usr/lib/x86_64-linux-gnu"),
    Path("/usr/lib/aarch64-linux-gnu"),
)


def _run_quiet(cmd: list[str]) -> str:
    """Run a diagnostic command and return trimmed stdout, or empty string on error."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        if proc.returncode != 0:
            return ""
        return (proc.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _is_quarantine_approved(raw_value: str) -> bool:
    """Return True if a com.apple.quarantine xattr value has the Gatekeeper-approved bit (0x0040) set."""
    token = raw_value.strip().split(";", 1)[0].strip()
    if not token:
        return False
    try:
        flags = int(token, 16)
    except ValueError:
        return False
    return bool(flags & 0x0040)


def _digihub_active_rules(raw_plist: str) -> list[str] | None:
    """Parse ``defaults export com.apple.digihub -`` output and return active (non-Ignore) rule keys."""
    try:
        parsed = plistlib.loads(raw_plist.encode("utf-8"))
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return sorted(
        str(key)
        for key, val in parsed.items()
        if isinstance(val, dict) and val.get("action") != 1
    )


def _pid_matches_hash(pid: int, pid_hash: int | None) -> bool:
    """Verify ``pid`` still matches ``pid_hash`` (when recorded) to avoid PID-reuse kills."""
    if pid_hash is None:
        return True
    try:
        return int(psutil.Process(int(pid)).create_time()) == int(pid_hash)
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return False


def _serialize_track(track: Track) -> dict[str, Any]:
    """Serialize a Track ORM row into a plain dict."""
    return {
        "track_id": track.track_id,
        "job_id": track.job_id,
        "track_number": track.track_number,
        "length": track.length,
        "aspect_ratio": track.aspect_ratio,
        "fps": track.fps,
        "main_feature": bool(track.main_feature),
        "basename": track.basename,
        "filename": track.filename,
        "orig_filename": track.orig_filename,
        "new_filename": track.new_filename,
        "ripped": bool(track.ripped),
        "status": track.status,
        "error": track.error,
        "source": track.source,
        "process": bool(track.process),
        "chapters": track.chapters,
        "filesize": track.filesize,
    }


def _serialize_job(job: Job, include_tracks: bool = True) -> dict[str, Any]:
    """Serialize a Job ORM row (and optionally its tracks) into a plain dict."""
    tracks: list[dict[str, Any]] = []
    if include_tracks:
        tracks = [_serialize_track(track) for track in job.tracks.order_by(Track.track_id).all()]
    return {
        "job_id": job.job_id,
        "arm_version": job.arm_version,
        "crc_id": job.crc_id,
        "logfile": job.logfile,
        "start_time": job.start_time.isoformat() if job.start_time else None,
        "stop_time": job.stop_time.isoformat() if job.stop_time else None,
        "job_length": job.job_length,
        "status": job.status,
        "stage": job.stage,
        "no_of_titles": job.no_of_titles,
        "title": job.title,
        "title_auto": job.title_auto,
        "title_manual": job.title_manual,
        "year": job.year,
        "year_auto": job.year_auto,
        "year_manual": job.year_manual,
        "video_type": job.video_type,
        "video_type_auto": job.video_type_auto,
        "video_type_manual": job.video_type_manual,
        "imdb_id": job.imdb_id,
        "imdb_id_auto": job.imdb_id_auto,
        "imdb_id_manual": job.imdb_id_manual,
        "poster_url": job.poster_url,
        "devpath": job.devpath,
        "mountpoint": job.mountpoint,
        "hasnicetitle": bool(job.hasnicetitle),
        "errors": job.errors,
        "disctype": job.disctype,
        "label": job.label,
        "path": job.path,
        "ejected": bool(job.ejected),
        "finished": bool(job.finished),
        "updated": bool(job.updated),
        "pid": job.pid,
        "is_iso": bool(job.is_iso),
        "manual_start": bool(job.manual_start),
        "manual_mode": bool(job.manual_mode),
        "progress_percent": job.progress_percent,
        "eta": job.eta,
        "current_track": job.current_track,
        "tracks": tracks,
    }


def _safe_tray_status(devpath: str | None, stale: bool) -> int | None:
    """Query live tray status from the active platform backend without raising."""
    if stale or not devpath:
        return None
    try:
        return get_platform().get_tray_status(devpath).value
    except (ModuleNotFoundError, NotImplementedError, OSError):
        return None


def _serialize_drive(drive: SystemDrives, tray_status: int | None) -> dict[str, Any]:
    """Serialize a SystemDrives ORM row with live tray status and active job info."""
    current_job = _serialize_job(drive.job_current, include_tracks=False) if drive.job_current else None
    return {
        "drive_id": drive.drive_id,
        "name": drive.name,
        "description": drive.description,
        "serial_id": drive.serial_id,
        "maker": drive.maker,
        "model": drive.model,
        "serial": drive.serial,
        "connection": drive.connection,
        "firmware": drive.firmware,
        "location": drive.location,
        "mount": drive.mount,
        "devpath": drive.mount,
        "type": drive.type,
        "read_cd": bool(drive.read_cd),
        "read_dvd": bool(drive.read_dvd),
        "read_bd": bool(drive.read_bd),
        "stale": bool(drive.stale),
        "mdisc": drive.mdisc,
        "drive_mode": drive.drive_mode,
        "job_id_current": drive.job_id_current,
        "job_id_previous": drive.job_id_previous,
        "tray_status": tray_status,
        "processing": bool(drive.job_id_current is not None),
        "current_job": current_job,
    }


def _drive_serial_key(drive: OpticalDriveInfo) -> str:
    """Compute a stable serial identifier for an OpticalDriveInfo."""
    if drive.serial_id:
        return drive.serial_id
    combined = "_".join(part for part in (drive.maker, drive.serial) if part).strip("_")
    return combined or drive.devpath


def _apply_drive_info(db_drive: SystemDrives, drive: OpticalDriveInfo, serial_id: str) -> None:
    """Copy fields from OpticalDriveInfo onto a SystemDrives row."""
    new_mount = (drive.devpath or "")[:100]
    if db_drive.mount and db_drive.mount != new_mount:
        db_drive.mdisc = None
    db_drive.serial_id = serial_id[:100]
    db_drive.maker = (drive.maker or "")[:25]
    db_drive.model = (drive.model or "")[:50]
    db_drive.serial = (drive.serial or "")[:25]
    db_drive.connection = (drive.connection or "")[:32]
    db_drive.read_cd = bool(drive.read_cd)
    db_drive.read_dvd = bool(drive.read_dvd)
    db_drive.read_bd = bool(drive.read_bd)
    db_drive.mount = new_mount
    db_drive.firmware = (drive.firmware or "")[:10]
    db_drive.location = (drive.location or "")[:255]
    if drive.mdisc is not None and not isinstance(drive.mdisc, bool):
        db_drive.mdisc = int(drive.mdisc)
    db_drive.stale = False


def _find_library(lib_name: str) -> str | None:
    """Locate a shared library via ctypes.util or common system directories."""
    found = ctypes.util.find_library(lib_name)
    if found:
        return found
    for directory in _COMMON_LIB_DIRS:
        if not directory.is_dir():
            continue
        for ext in ("dylib", "so"):
            candidate = directory / f"lib{lib_name}.{ext}"
            if candidate.exists():
                return str(candidate)
    return None


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    """Build a single doctor check result dict."""
    return {"name": name, "status": status, "detail": detail}


def _check_macos_arch(check_name: str, bin_path: str | Path) -> dict[str, str]:
    """Inspect Mach-O architecture on Apple Silicon and warn on x86_64-only binaries."""
    archs = _run_quiet(["lipo", "-archs", str(bin_path)]) or _run_quiet(["file", str(bin_path)])
    if "arm64" in archs:
        return _check(check_name, "ok", f"Native arm64 slice ({archs})")
    if "x86_64" in archs:
        return _check(check_name, "warn", f"Running x86_64 under Rosetta 2 ({archs})")
    return _check(check_name, "warn", archs or "Could not inspect binary architecture")


def _resolve_executable(cmd_or_path: str) -> str | None:
    """Resolve an executable name via PATH or an explicit filesystem path."""
    found = shutil.which(cmd_or_path)
    if found:
        return found
    candidate = Path(cmd_or_path)
    return str(candidate) if candidate.is_file() else None


class ArmService:
    """Single programmatic service facade used by both CLI and Web UI."""

    def __init__(self, config_path: str | Path | None = None) -> None:
        self._config_path = Path(config_path) if config_path is not None else None

    def _ensure_db(self) -> None:
        """Lazily initialize arm.db when no session factory is active yet."""
        if arm_db._session_factory is None:
            db_file = self.get_config()["DBFILE"]
            arm_db.init_db(f"sqlite:///{db_file}")

    def scan_drives(self) -> list[dict[str, Any]]:
        """Discover attached optical drives, upsert SystemDrives rows, and return serialized drives."""
        self._ensure_db()
        discovered = get_platform().list_optical_drives()
        with arm_db.session_scope() as session:
            for existing in session.query(SystemDrives).all():
                existing.stale = True

            for drive in discovered:
                serial_id = _drive_serial_key(drive)
                db_drive = (
                    session.query(SystemDrives)
                    .filter_by(serial_id=serial_id, stale=True)
                    .order_by(SystemDrives.mount)
                    .first()
                )
                if db_drive is None:
                    db_drive = session.query(SystemDrives).filter_by(mount=drive.devpath).first()
                if db_drive is None:
                    db_drive = SystemDrives()
                    db_drive.name = serial_id[:100]
                    session.add(db_drive)

                _apply_drive_info(db_drive, drive, serial_id)
                session.flush()

                conflicts = (
                    session.query(SystemDrives)
                    .filter(SystemDrives.drive_id != db_drive.drive_id, SystemDrives.mount == db_drive.mount)
                    .all()
                )
                for conflict in conflicts:
                    conflict.mount = ""

            rows = session.query(SystemDrives).order_by(SystemDrives.drive_id).all()
            return [_serialize_drive(row, _safe_tray_status(row.mount, bool(row.stale))) for row in rows]

    def list_drives(self) -> list[dict[str, Any]]:
        """Return serialized SystemDrives rows with live tray status and active job info."""
        self._ensure_db()
        with arm_db.session_scope() as session:
            rows = session.query(SystemDrives).order_by(SystemDrives.drive_id).all()
            return [_serialize_drive(row, _safe_tray_status(row.mount, bool(row.stale))) for row in rows]

    def _build_rip_env(
        self,
        mode: str | None,
        skip_transcode: bool | None,
        eject: bool | None,
    ) -> dict[str, str]:
        env = os.environ.copy()
        repo_root = str(Path(__file__).resolve().parents[2])
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else repo_root
        if self._config_path is not None:
            env["ARM_CONFIG_FILE"] = str(self._config_path)
        if mode is not None:
            norm_mode = mode.lower()
            if norm_mode in ("auto", "manual"):
                env["ARM_DRIVE_MODE"] = norm_mode
            elif norm_mode in ("mkv", "backup", "backup_dvd"):
                env["ARM_RIPMETHOD"] = norm_mode
            else:
                raise ValueError(f"Unsupported rip mode: {mode!r}")
        if skip_transcode is not None:
            env["ARM_SKIP_TRANSCODE"] = "true" if skip_transcode else "false"
        if eject is not None:
            env["ARM_AUTO_EJECT"] = "true" if eject else "false"
        return env

    def start_rip(
        self,
        devpath: str,
        mode: str | None = None,
        skip_transcode: bool | None = None,
        eject: bool | None = None,
        background: bool = True,
    ) -> int:
        """Spawn ``arm.ripper.main`` for ``devpath`` without shell wrappers."""
        cmd = [sys.executable, "-m", "arm.ripper.main", "-d", devpath]
        popen_kwargs: dict[str, Any] = {"env": self._build_rip_env(mode, skip_transcode, eject)}
        if background:
            popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)
            wait_fn = getattr(proc, "wait", None)
            if callable(wait_fn):
                threading.Thread(target=wait_fn, daemon=True).start()
            return proc.pid
        proc = subprocess.Popen(cmd, **popen_kwargs)
        return int(proc.wait() or 0)

    def list_jobs(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """List jobs ordered newest-first, optionally filtered by status."""
        self._ensure_db()
        with arm_db.session_scope() as session:
            query = session.query(Job).order_by(Job.job_id.desc())
            if status == "active":
                query = query.filter(~Job.finished)
            elif status is not None:
                query = query.filter(Job.status == status)
            if limit and limit > 0:
                query = query.limit(int(limit))
            return [_serialize_job(job) for job in query.all()]

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        """Return a serialized Job dict by ID, or None if not found."""
        self._ensure_db()
        with arm_db.session_scope() as session:
            job = session.get(Job, int(job_id))
            if job is None:
                return None
            return _serialize_job(job)

    def select_tracks(self, job_id: int, track_ids: list[int]) -> None:
        """Mark selected tracks for processing and set ``manual_start=True`` on the job."""
        self._ensure_db()
        selected = {int(tid) for tid in track_ids}
        with arm_db.session_scope() as session:
            job = session.get(Job, int(job_id))
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            for track in job.tracks.all():
                track.process = track.track_id in selected
            job.manual_start = True

    def update_job_title(
        self,
        job_id: int,
        title: str,
        year: str = "",
        video_type: str = "",
        imdb_id: str = "",
    ) -> None:
        """Update manual title metadata on a job."""
        self._ensure_db()
        safe_title = safe_path_component(title, fallback="")
        if not safe_title:
            raise ValueError("Title cannot be empty or contain only invalid characters")
        safe_year = safe_path_component(year, fallback="") if year else ""
        with arm_db.session_scope() as session:
            job = session.get(Job, int(job_id))
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            job.title = safe_title
            job.title_manual = safe_title
            if safe_year:
                job.year = safe_year
                job.year_manual = safe_year
            if video_type:
                job.video_type = video_type
                job.video_type_manual = video_type
            if imdb_id:
                job.imdb_id = imdb_id
                job.imdb_id_manual = imdb_id
            job.hasnicetitle = True
            job.updated = True

    def abandon_job(self, job_id: int) -> bool:
        """Terminate job process tree, mark job failed, release drive, and eject if configured."""
        self._ensure_db()
        auto_eject = bool(self.get_config().get("AUTO_EJECT"))
        with arm_db.session_scope() as session:
            job = session.get(Job, int(job_id))
            if job is None:
                return False
            pid = job.pid
            pid_hash = job.pid_hash
            already_ejected = bool(job.ejected)
            drive = job.drive or session.query(SystemDrives).filter_by(job_id_current=job.job_id).first()
            devpath = job.devpath or (drive.mount if drive else None)

        if pid is not None and _pid_matches_hash(pid, pid_hash):
            terminate_process_tree(pid)

        ejected_now = False
        if auto_eject and not already_ejected and devpath:
            try:
                ejected_now = bool(get_platform().eject(devpath, mode="eject"))
            except (ModuleNotFoundError, NotImplementedError, OSError) as exc:
                logger.warning("Failed to eject %s while abandoning job %s: %s", devpath, job_id, exc)

        with arm_db.session_scope() as session:
            job = session.get(Job, int(job_id))
            if job is None:
                return False
            job.status = JobState.FAILURE.value
            job.stop_time = datetime.now()
            if ejected_now:
                job.ejected = True
            drive = job.drive or session.query(SystemDrives).filter_by(job_id_current=job.job_id).first()
            if drive is not None:
                drive.release_current_job()
            return True

    def eject_drive(self, drive_id_or_devpath: str | int, mode: str = "eject") -> bool:
        """Resolve a drive by ID or devpath and control its tray."""
        self._ensure_db()
        with arm_db.session_scope() as session:
            drive: SystemDrives | None = None
            if isinstance(drive_id_or_devpath, int) or str(drive_id_or_devpath).isdigit():
                drive = session.get(SystemDrives, int(drive_id_or_devpath))
                if drive is None or not drive.mount:
                    return False
                devpath = drive.mount
            else:
                devpath = str(drive_id_or_devpath)
                drive = session.query(SystemDrives).filter_by(mount=devpath).first()

            try:
                ok = bool(get_platform().eject(devpath, mode=mode))
            except (ValueError, OSError):
                return False
            if ok and drive is not None:
                drive.release_current_job()
            return ok

    def read_log_chunk(
        self,
        logfile: str,
        offset: int = 0,
        file_id: str | None = None,
        mode: str = "full",
    ) -> dict[str, Any]:
        """Read a bounded 1 MiB log chunk inside LOGPATH with rotation detection."""
        log_root = os.path.realpath(
            str(self.get_config().get("LOGPATH") or arm_cfg.default_config_paths().log_dir)
        )
        candidate = os.path.realpath(os.path.join(log_root, logfile))
        if os.path.commonpath([log_root, candidate]) != log_root or candidate == log_root:
            raise ValueError(f"Log path {logfile!r} resolves outside LOGPATH")
        if not os.path.isfile(candidate):
            raise FileNotFoundError(f"Log file not found: {logfile}")

        with open(candidate, "rb") as handle:
            stat = os.fstat(handle.fileno())
            prefix = handle.read(64)
            current_id = f"{stat.st_dev}:{stat.st_ino}:{hashlib.sha256(prefix).hexdigest()}"
            rotated = file_id is not None and file_id != current_id
            start = offset if (0 <= offset <= stat.st_size and not rotated) else 0
            handle.seek(start)
            raw = handle.read(LOG_CHUNK_BYTES)

        if len(raw) == LOG_CHUNK_BYTES and b"\n" in raw:
            raw = raw[:raw.rindex(b"\n") + 1]
        next_offset = start + len(raw)
        text = raw.decode("utf-8", errors="replace")
        if mode == "armcat":
            text = "".join(line for line in text.splitlines(keepends=True) if "ARM:" in line)

        return {
            "logfile": os.path.basename(candidate),
            "content": text,
            "offset": start,
            "next_offset": next_offset,
            "file_id": current_id,
            "rotated": rotated,
            "size": stat.st_size,
        }

    def get_config(self) -> dict[str, Any]:
        """Return the active ARM configuration dictionary."""
        if self._config_path is not None:
            return dict(arm_cfg.load_config(self._config_path))
        return dict(arm_cfg.get_config())

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Merge ``patch`` into arm.yaml, write it to disk, and reload config."""
        current = self.get_config()
        current.update(patch)
        target = self._config_path or Path(arm_cfg.arm_config_path)
        arm_cfg.write_arm_config(current, target)
        return dict(arm_cfg.reload_config(target))

    def run_doctor(self) -> dict[str, Any]:
        """Run environment, binary, MakeMKV, encoder, library, and macOS permission checks."""
        checks: list[dict[str, str]] = []
        cfg_data = self.get_config()
        plat = get_platform()

        checks.extend(self._doctor_binaries(cfg_data))
        checks.extend(self._doctor_makemkv(plat))
        checks.extend(self._doctor_encoders(plat, cfg_data))
        checks.extend(self._doctor_libraries())
        checks.extend(self._doctor_macos())

        return {
            "platform": sys.platform,
            "arch": platform.machine(),
            "ok": all(c["status"] != "fail" for c in checks),
            "checks": checks,
        }

    def _doctor_binaries(self, cfg_data: dict[str, Any] | None = None) -> list[dict[str, str]]:
        """Check availability of external CLI dependencies."""
        cfg = cfg_data if cfg_data is not None else self.get_config()
        cd_paranoia_bin = "cd-paranoia" if sys.platform == "darwin" else "cdparanoia"
        bins = ["HandBrakeCLI", "ffmpeg", "ffprobe", "lsdvd", cd_paranoia_bin, "flac"]
        if sys.platform == "darwin":
            bins.extend(["drutil", "diskutil"])
        else:
            bins.extend(["abcde", "eject"])

        results: list[dict[str, str]] = []
        for binary in bins:
            path = shutil.which(binary)
            status = "ok" if path else "warn"
            results.append(_check(f"bin_{binary}", status, path or f"{binary} not found in PATH"))

        if sys.platform == "darwin":
            abcde_path = shutil.which("abcde")
            audio_ripper = str(cfg.get("AUDIO_RIPPER") or "").lower()
            if abcde_path:
                results.append(_check("bin_abcde", "ok", abcde_path))
            elif audio_ripper == "abcde":
                results.append(
                    _check("bin_abcde", "warn", "abcde not found in PATH (required when AUDIO_RIPPER=abcde)")
                )
            else:
                results.append(_check("bin_abcde", "skip", "Optional on macOS (AUDIO_RIPPER != abcde)"))
        return results

    @staticmethod
    def _check_makemkv_key(settings_path: Path) -> dict[str, str]:
        try:
            has_key = (
                "app_Key" in settings_path.read_text(encoding="utf-8", errors="replace")
                if settings_path.is_file()
                else False
            )
            return _check(
                "makemkv_key",
                "ok" if has_key else "warn",
                f"app_Key configured in {settings_path}" if has_key else f"app_Key not found in {settings_path}",
            )
        except PermissionError:
            return _check("makemkv_key", "warn", f"Cannot read {settings_path} (permission denied)")
        except OSError:
            return _check("makemkv_key", "warn", f"app_Key not found in {settings_path}")

    @staticmethod
    def _check_makemkv_quarantine() -> dict[str, str]:
        app_path = Path("/Applications/MakeMKV.app")
        if not app_path.exists():
            return _check("makemkv_quarantine", "skip", "/Applications/MakeMKV.app not present")
        quarantine = _run_quiet(["xattr", "-p", "com.apple.quarantine", str(app_path)])
        if not quarantine:
            return _check("makemkv_quarantine", "ok", "No quarantine attribute")
        if _is_quarantine_approved(quarantine):
            return _check("makemkv_quarantine", "ok", "Gatekeeper approved")
        return _check(
            "makemkv_quarantine",
            "warn",
            "com.apple.quarantine attribute is set (open MakeMKV.app once)",
        )

    def _doctor_makemkv(self, plat: Any) -> list[dict[str, str]]:
        """Check MakeMKV binary, license key, quarantine attribute, and Apple Silicon architecture."""
        mkv_bin = plat.resolve_makemkv_binary()
        results = [
            _check("makemkv_bin", "ok", str(mkv_bin))
            if mkv_bin
            else _check("makemkv_bin", "warn", "makemkvcon not found"),
            self._check_makemkv_key(plat.makemkv_settings_path()),
        ]
        if sys.platform == "darwin":
            results.append(self._check_makemkv_quarantine())
            if platform.machine() == "arm64" and mkv_bin:
                results.append(_check_macos_arch("makemkv_arch", mkv_bin))
        return results

    @staticmethod
    def _check_darwin_encoder_arches(hb_cli: str, ff_cli: str) -> list[dict[str, str]]:
        if platform.machine() != "arm64":
            return []
        results: list[dict[str, str]] = []
        for check_name, cli_name in (("handbrake_arch", hb_cli), ("ffmpeg_arch", ff_cli)):
            resolved = _resolve_executable(cli_name)
            if resolved:
                results.append(_check_macos_arch(check_name, resolved))
        return results

    def _doctor_encoders(self, plat: Any, cfg_data: dict[str, Any]) -> list[dict[str, str]]:
        """Check hardware video encoder availability."""
        hb_cli = str(cfg_data.get("HANDBRAKE_CLI") or "HandBrakeCLI")
        ff_cli = str(cfg_data.get("FFMPEG_CLI") or "ffmpeg")
        caps = plat.detect_hw_encoders(hb_cli, ff_cli)
        if sys.platform == "darwin":
            vt_ok = caps.vt_h264 or caps.vt_h265 or caps.vt_h265_10bit
            detail = (
                f"vt_h264={caps.vt_h264}, vt_h265={caps.vt_h265}, vt_h265_10bit={caps.vt_h265_10bit}"
            )
            results = [_check("videotoolbox", "ok" if vt_ok else "warn", detail)]
            results.extend(self._check_darwin_encoder_arches(hb_cli, ff_cli))
            return results
        hw_ok = caps.nvenc or caps.qsv or caps.vcn
        detail = f"nvenc={caps.nvenc}, qsv={caps.qsv}, vcn={caps.vcn}"
        return [_check("hw_encoders", "ok" if hw_ok else "warn", detail)]

    def _doctor_libraries(self) -> list[dict[str, str]]:
        """Check libdvdcss and libdiscid availability."""
        results: list[dict[str, str]] = []
        for lib in ("dvdcss", "discid"):
            found = _find_library(lib)
            results.append(_check(f"lib_{lib}", "ok" if found else "warn", found or f"lib{lib} not found"))
        return results

    def _doctor_macos(self) -> list[dict[str, str]]:
        """Check macOS-specific TCC /Volumes access and com.apple.digihub defaults."""
        if sys.platform != "darwin":
            return []
        results: list[dict[str, str]] = []
        try:
            readable = os.access("/Volumes", os.R_OK)
            if readable:
                os.listdir("/Volumes")
            results.append(
                _check("tcc_volumes", "ok" if readable else "fail", "/Volumes is readable" if readable else "Denied")
            )
        except OSError as exc:
            results.append(_check("tcc_volumes", "fail", f"/Volumes access error: {exc}"))

        digihub = _run_quiet(["defaults", "export", "com.apple.digihub", "-"])
        if not digihub:
            results.append(_check("digihub", "ok", "No com.apple.digihub auto-launch rules detected"))
        else:
            active = _digihub_active_rules(digihub)
            if active is None:
                results.append(_check("digihub", "warn", "com.apple.digihub has auto-launch rules configured"))
            elif active:
                results.append(
                    _check("digihub", "warn", f"Active com.apple.digihub auto-launch rules: {', '.join(active)}")
                )
            else:
                results.append(_check("digihub", "ok", "com.apple.digihub rules set to Ignore"))
        return results
