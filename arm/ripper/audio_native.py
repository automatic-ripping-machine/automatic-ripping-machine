"""Native Python Audio CD ripper using cd-paranoia, external encoders, and mutagen."""

from __future__ import annotations

import ipaddress
import logging
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from mutagen import MutagenError
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TRCK
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4, MP4Cover
except ImportError:  # pragma: no cover - optional on Linux/Docker abcde setups
    MutagenError = RuntimeError  # type: ignore[assignment,misc]
    FLAC = Picture = None  # type: ignore[assignment,misc]
    APIC = ID3 = TALB = TDRC = TIT2 = TPE1 = TRCK = None  # type: ignore[assignment,misc]
    MP3 = MP4 = MP4Cover = None  # type: ignore[assignment,misc]

import arm.config.config as cfg
from arm.core.progress import JobProgressReporter
from arm.core.utils import safe_path_component
from arm.models.job import JobState
from arm.os_platform import get_platform
from arm.ripper.utils import database_updater

_MAX_COVER_ART_BYTES = 10 * 1024 * 1024
_WAV_TRACK_RE = re.compile(r"track(\d+)", re.IGNORECASE)

_FORMAT_EXTENSIONS: dict[str, str] = {
    "flac": ".flac",
    "mp3": ".mp3",
    "alac": ".m4a",
    "aac": ".m4a",
}


def resolve_audio_ripper(platform_name: str, configured: str) -> str:
    """Resolve the audio CD ripper backend for the current platform and config."""
    choice = (configured or "auto").strip().lower()
    if choice == "auto":
        return "native" if platform_name.lower() == "darwin" else "abcde"
    if choice in ("native", "abcde"):
        return choice
    raise ValueError(f"Unsupported AUDIO_RIPPER: {configured!r}")


def _sanitize_component(value: str, fallback: str) -> str:
    """Sanitize a single path component, falling back when empty or dot-only."""
    return safe_path_component(value, fallback=fallback)


def sanitize_album_dir(base_dir: Path | str, artist: str = "", album: str = "") -> Path:
    """Return ``<base_dir>/<Artist>/<Album>`` with safe defaults for missing metadata."""
    safe_artist = _sanitize_component(artist, "Unknown Artist")
    safe_album = _sanitize_component(album, "Unknown Album")
    return Path(base_dir) / safe_artist / safe_album


def _resolve_logfile(job: Any, logfile: str | Path) -> Path:
    """Resolve the job logfile path from job config or global LOGPATH."""
    path = Path(logfile)
    if path.is_absolute():
        return path
    log_dir = getattr(getattr(job, "config", None), "LOGPATH", None) or cfg.arm_config.get("LOGPATH") or "."
    return Path(log_dir) / path


def _extract_track_titles(job: Any) -> dict[int, str]:
    """Extract a ``{track_number: title}`` mapping from ``job.tracks``."""
    track_titles: dict[int, str] = {}
    tracks_attr = getattr(job, "tracks", None)
    if tracks_attr is None:
        return track_titles
    iterable = tracks_attr.all() if hasattr(tracks_attr, "all") else tracks_attr
    for track in iterable:
        try:
            num = int(getattr(track, "track_number", 0))
        except (TypeError, ValueError):
            continue
        title = (getattr(track, "filename", None) or getattr(track, "basename", None) or "").strip()
        if num > 0 and title:
            track_titles[num] = title
    return track_titles


def _extract_metadata(job: Any) -> tuple[str, str, str, dict[int, str]]:
    """Extract (artist, album, year, track_titles) from a Job object."""
    manual_title = (getattr(job, "title_manual", None) or "").strip()
    artist = (getattr(job, "artist", None) or "").strip()
    album = (getattr(job, "album", None) or "").strip()

    if manual_title:
        if " - " in manual_title:
            artist, album = (part.strip() for part in manual_title.split(" - ", 1))
        else:
            album = manual_title
    else:
        raw_title = (
            getattr(job, "title", None)
            or getattr(job, "title_auto", None)
            or getattr(job, "label", None)
            or ""
        ).strip()
        if raw_title and (not artist or not album):
            if " - " in raw_title:
                parsed_artist, parsed_album = (part.strip() for part in raw_title.split(" - ", 1))
                if not artist:
                    artist = parsed_artist
                if not album:
                    album = parsed_album
            elif not album:
                album = raw_title

    year = (
        getattr(job, "year_manual", None)
        or getattr(job, "year", None)
        or getattr(job, "year_auto", None)
        or ""
    ).strip()

    return artist, album, year, _extract_track_titles(job)


def _validate_public_url(url: str) -> None:
    """Ensure ``url`` is an http(s) URL resolving exclusively to public IPs."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Blocked non-HTTP(S) cover art URL scheme: {parsed.scheme!r}")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    infos = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"Could not resolve cover art host: {parsed.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError(f"Blocked non-public cover art address: {ip}")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every HTTP redirect destination against SSRF rules."""

    max_repeats = 5
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_cover_art(poster_url: str) -> tuple[bytes, str] | None:
    """Download cover art bytes safely and detect MIME type; returns None on failure."""
    url = (poster_url or "").strip()
    if not url:
        return None
    try:
        _validate_public_url(url)
        opener = urllib.request.build_opener(_SafeRedirectHandler())
        with opener.open(url, timeout=15) as resp:
            data = resp.read(_MAX_COVER_ART_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logging.warning("Failed to download cover art from %s: %s", url, exc)
        return None
    if not data or len(data) > _MAX_COVER_ART_BYTES:
        if len(data) > _MAX_COVER_ART_BYTES:
            logging.warning("Cover art from %s exceeded %d bytes; skipping", url, _MAX_COVER_ART_BYTES)
        return None
    mime = "image/png" if data.startswith(b"\x89PNG") or url.lower().endswith(".png") else "image/jpeg"
    return data, mime


def _encoder_command(audio_format: str, wav_path: Path, out_path: Path) -> list[str]:
    """Build the CLI command to encode ``wav_path`` into ``out_path``."""
    ffmpeg_bin = str(cfg.arm_config.get("FFMPEG_CLI") or "ffmpeg")
    if audio_format == "flac":
        return ["flac", "--best", "-s", "-o", str(out_path), str(wav_path)]
    if audio_format == "mp3":
        return ["lame", "-V", "0", "--quiet", str(wav_path), str(out_path)]
    if audio_format == "alac":
        return [ffmpeg_bin, "-y", "-i", str(wav_path), "-c:a", "alac", str(out_path)]
    if audio_format == "aac":
        return [ffmpeg_bin, "-y", "-i", str(wav_path), "-c:a", "aac", "-b:a", "256k", str(out_path)]
    raise ValueError(f"Unsupported AUDIO_FORMAT: {audio_format!r}")


def _tag_flac(
    path: Path, track_title: str, artist: str, album: str, track_num: int, total: int, year: str,
    cover_art: tuple[bytes, str] | None,
) -> None:
    if FLAC is None or Picture is None:
        raise RuntimeError("mutagen is required for native audio tagging")

    audio = FLAC(path)
    audio["TITLE"] = track_title
    audio["ARTIST"] = artist
    audio["ALBUM"] = album
    audio["TRACKNUMBER"] = str(track_num)
    audio["TRACKTOTAL"] = str(total)
    if year:
        audio["DATE"] = year
    if cover_art is not None:
        if hasattr(audio, "clear_pictures"):
            audio.clear_pictures()
        pic = Picture()
        pic.type = 3
        pic.mime = cover_art[1]
        pic.data = cover_art[0]
        audio.add_picture(pic)
    audio.save()


def _tag_mp3(
    path: Path, track_title: str, artist: str, album: str, track_num: int, total: int, year: str,
    cover_art: tuple[bytes, str] | None,
) -> None:
    if MP3 is None or ID3 is None:
        raise RuntimeError("mutagen is required for native audio tagging")

    audio = MP3(path, ID3=ID3)
    if audio.tags is None:
        audio.add_tags()
    audio.tags.add(TIT2(encoding=3, text=track_title))
    audio.tags.add(TPE1(encoding=3, text=artist))
    audio.tags.add(TALB(encoding=3, text=album))
    audio.tags.add(TRCK(encoding=3, text=f"{track_num}/{total}"))
    if year:
        audio.tags.add(TDRC(encoding=3, text=year))
    if cover_art is not None:
        audio.tags.add(APIC(encoding=3, mime=cover_art[1], type=3, desc="Cover", data=cover_art[0]))
    audio.save()


def _tag_mp4(
    path: Path, track_title: str, artist: str, album: str, track_num: int, total: int, year: str,
    cover_art: tuple[bytes, str] | None,
) -> None:
    if MP4 is None or MP4Cover is None:
        raise RuntimeError("mutagen is required for native audio tagging")

    audio = MP4(path)
    audio["\xa9nam"] = [track_title]
    audio["\xa9ART"] = [artist]
    audio["\xa9alb"] = [album]
    audio["trkn"] = [(track_num, total)]
    if year:
        audio["\xa9day"] = [year]
    if cover_art is not None:
        fmt = MP4Cover.FORMAT_PNG if cover_art[1] == "image/png" else MP4Cover.FORMAT_JPEG
        audio["covr"] = [MP4Cover(cover_art[0], imageformat=fmt)]
    audio.save()


def tag_audio_file(
    path: Path,
    *,
    audio_format: str,
    track_title: str,
    artist: str,
    album: str,
    track_number: int,
    total_tracks: int,
    year: str = "",
    cover_art: tuple[bytes, str] | None = None,
) -> None:
    """Write metadata tags and optional cover art to an encoded audio file."""
    handlers = {
        "flac": _tag_flac,
        "mp3": _tag_mp3,
        "alac": _tag_mp4,
        "aac": _tag_mp4,
    }
    handler = handlers.get(audio_format)
    if handler is None:
        raise ValueError(f"Unsupported AUDIO_FORMAT for tagging: {audio_format!r}")
    try:
        handler(path, track_title, artist, album, track_number, total_tracks, year, cover_art)
    except MutagenError as exc:
        raise RuntimeError(f"Audio tagging failed: {exc}") from exc


def _rip_wavs(devpath: str, work_dir: Path, log_path: Path) -> list[Path]:
    """Run ``cd-paranoia -B`` in ``work_dir`` and return sorted WAV paths."""
    if shutil.which("cd-paranoia"):
        paranoia_bin = "cd-paranoia"
    elif shutil.which("cdparanoia"):
        paranoia_bin = "cdparanoia"
    else:
        paranoia_bin = "cd-paranoia"
    cmd = [paranoia_bin, "-B", "-d", str(devpath)]
    logging.debug("Running cd-paranoia: %s", cmd)
    with open(log_path, "a", encoding="utf-8") as log_fh:
        res = subprocess.run(cmd, cwd=work_dir, stdout=log_fh, stderr=subprocess.STDOUT, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"cd-paranoia exited with code {res.returncode}")
    wavs = sorted(work_dir.glob("*.wav"))
    if not wavs:
        raise RuntimeError("cd-paranoia produced no WAV files")
    return wavs


def _mark_track_ripped(job: Any, track_num: int, dest_file: Path) -> None:
    """Update matching Track row if present on ``job``."""
    tracks_attr = getattr(job, "tracks", None)
    if tracks_attr is None:
        return
    iterable = tracks_attr.all() if hasattr(tracks_attr, "all") else tracks_attr
    for track in iterable:
        try:
            num = int(getattr(track, "track_number", 0))
        except (TypeError, ValueError):
            continue
        if num == track_num:
            track.filename = dest_file.name
            track.new_filename = str(dest_file)
            track.ripped = True
            track.status = "success"
            try:
                track.filesize = dest_file.stat().st_size
            except OSError:
                pass
            break


def rip_audio_native(job: Any, logfile: str | Path) -> bool:
    """Rip an audio CD on macOS/native Python using cd-paranoia, encoder, and mutagen."""
    if getattr(job, "disctype", "music") != "music":
        return False

    audio_format = (
        getattr(getattr(job, "config", None), "AUDIO_FORMAT", None)
        or cfg.arm_config.get("AUDIO_FORMAT")
        or "flac"
    ).strip().lower()
    if audio_format not in _FORMAT_EXTENSIONS:
        err = f"Unsupported AUDIO_FORMAT: {audio_format!r}"
        logging.error(err)
        database_updater({"status": JobState.FAILURE.value, "errors": err}, job)
        return False

    ext = _FORMAT_EXTENSIONS[audio_format]
    log_path = _resolve_logfile(job, logfile)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    raw_base = Path(
        getattr(getattr(job, "config", None), "RAW_PATH", None)
        or cfg.arm_config.get("RAW_PATH")
        or tempfile.gettempdir()
    )
    raw_base.mkdir(parents=True, exist_ok=True)
    completed_base = Path(
        getattr(getattr(job, "config", None), "COMPLETED_PATH", None)
        or cfg.arm_config.get("COMPLETED_PATH")
        or "."
    )

    database_updater({"status": JobState.AUDIO_RIPPING.value}, job)
    reporter = JobProgressReporter(getattr(job, "job_id", None))
    reporter.update(stage="ripping", percent=0.0, force=True)
    work_dir = Path(tempfile.mkdtemp(prefix=f"arm_audio_{getattr(job, 'job_id', 'job')}_", dir=raw_base))

    try:
        get_platform().unmount_for_raw_access(job.devpath, force=True)
        rip_dev = job.devpath
        if sys.platform == "darwin":
            from arm.os_platform.macos import normalize_device_path
            try:
                _, rip_dev = normalize_device_path(job.devpath)
            except ValueError:
                pass
        wav_files = _rip_wavs(rip_dev, work_dir, log_path)

        artist, album, year, track_titles = _extract_metadata(job)
        dest_dir = sanitize_album_dir(completed_base / "music", artist=artist, album=album)
        dest_dir.mkdir(parents=True, exist_ok=True)

        poster_url = getattr(job, "poster_url", None) or getattr(job, "poster_url_auto", None) or ""
        cover_art = _fetch_cover_art(poster_url)
        tag_artist = artist or "Unknown Artist"
        tag_album = album or "Unknown Album"
        total_tracks = len(wav_files)

        for idx, wav_path in enumerate(wav_files, start=1):
            m_track = _WAV_TRACK_RE.search(wav_path.name)
            track_num = int(m_track.group(1)) if m_track else idx
            track_title = track_titles.get(track_num, f"Track {track_num:02d}")
            safe_title = _sanitize_component(track_title, f"Track {track_num:02d}")
            encoded_tmp = work_dir / f"{track_num:02d} - {safe_title}{ext}"

            cmd = _encoder_command(audio_format, wav_path, encoded_tmp)
            with open(log_path, "a", encoding="utf-8") as log_fh:
                res = subprocess.run(cmd, cwd=work_dir, stdout=log_fh, stderr=subprocess.STDOUT, check=False)
            if res.returncode != 0:
                raise RuntimeError(f"Encoder {cmd[0]} failed with code {res.returncode} for {wav_path.name}")

            tag_audio_file(
                encoded_tmp,
                audio_format=audio_format,
                track_title=track_title,
                artist=tag_artist,
                album=tag_album,
                track_number=track_num,
                total_tracks=total_tracks,
                year=year,
                cover_art=cover_art,
            )

            dest_file = dest_dir / encoded_tmp.name
            shutil.move(str(encoded_tmp), str(dest_file))
            _mark_track_ripped(job, track_num, dest_file)
            reporter.update(
                stage="encoding",
                percent=(idx / total_tracks) * 100.0,
                current_track=f"{idx}/{total_tracks}",
                force=(idx == total_tracks),
            )

        database_updater({"status": JobState.IDLE.value, "path": str(dest_dir)}, job)
        logging.info("Native audio rip completed: %s (%d tracks)", dest_dir, total_tracks)
        return True
    except (OSError, RuntimeError, ValueError) as exc:
        err = f"Native audio rip failed: {exc}"
        logging.error(err)
        database_updater({"status": JobState.FAILURE.value, "errors": err}, job)
        return False
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
