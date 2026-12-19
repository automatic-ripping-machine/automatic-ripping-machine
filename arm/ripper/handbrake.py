#!/usr/bin/env python3
"""Handbrake processing of dvd/blu-ray"""

from __future__ import annotations

import os
import logging
import subprocess
import re
import shlex
import threading
import time
from pathlib import Path
import arm.config.config as cfg

from arm.core.progress import JobProgressReporter
from arm.ripper import utils
from arm.ui import app, db  # noqa E402
from arm.models.job import JobState

PROCESS_COMPLETE = "Handbrake processing complete"
_HB_PROGRESS_RE = re.compile(r"Encoding: task \d+ of \d+, (\d{1,3}\.\d{2}) %.*?ETA ([\dhms]+)")


def _tail_handbrake_progress(logfile, offset: int, progress_reporter, current_track) -> int:
    """Read newly appended HandBrake log lines and emit progress updates."""
    if not logfile or not os.path.exists(logfile):
        return offset
    try:
        with open(logfile, "r", encoding="utf-8", errors="replace") as fh:
            fh.seek(offset)
            chunk = fh.read()
            new_offset = fh.tell()
    except OSError:
        return offset
    matches = list(_HB_PROGRESS_RE.finditer(chunk))
    if matches:
        last = matches[-1]
        progress_reporter.update(
            stage="transcoding",
            percent=float(last.group(1)),
            eta=last.group(2),
            current_track=current_track,
        )
    return new_offset


def _drain_stream(stream, chunks: list[str]) -> None:
    """Continuously drain a subprocess stdout/stderr pipe to prevent deadlock."""
    if stream is None:
        return
    try:
        for line in stream:
            chunks.append(line)
    finally:
        if hasattr(stream, "close"):
            try:
                stream.close()
            except OSError:
                pass


def _run_with_progress(cmd, progress_reporter, logfile, current_track) -> str:
    """Run HandBrake via Popen, draining stdout in a thread while tailing ``logfile``."""
    progress_reporter.update(stage="transcoding", percent=0.0, current_track=current_track, force=True)
    offset = os.path.getsize(logfile) if logfile and os.path.exists(logfile) else 0
    proc = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    chunks: list[str] = []
    reader = threading.Thread(target=_drain_stream, args=(proc.stdout, chunks), daemon=True)
    reader.start()
    try:
        while proc.poll() is None:
            offset = _tail_handbrake_progress(logfile, offset, progress_reporter, current_track)
            time.sleep(0.5)
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        raise
    finally:
        reader.join(timeout=5.0)
    hand_brake_output = "".join(chunks)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=hand_brake_output)
    _tail_handbrake_progress(logfile, offset, progress_reporter, current_track)
    progress_reporter.update(stage="transcoding", percent=100.0, current_track=current_track, force=True)
    return hand_brake_output


def run_handbrake_command(
    cmd,
    track=None,
    track_number=None,
    progress_reporter=None,
    logfile=None,
    current_track=None,
):
    """
    Execute a HandBrake command and handle errors consistently.

    :param cmd: The HandBrake command to execute
    :param track: Optional track object to update status
    :param track_number: Optional track number for error messages
    :param progress_reporter: Optional JobProgressReporter instance
    :param logfile: Optional HandBrake logfile path for progress tailing
    :param current_track: Optional track label for progress updates
    :return: Output from HandBrake command
    :raises subprocess.CalledProcessError: If HandBrake fails
    """
    logging.debug(f"Sending command: {cmd}")

    try:
        if progress_reporter is None:
            hand_brake_output = subprocess.check_output(
                cmd,
                shell=True
            ).decode("utf-8")
        else:
            hand_brake_output = _run_with_progress(cmd, progress_reporter, logfile, current_track)
        logging.debug(f"Handbrake exit code: {hand_brake_output}")
        if track:
            track.status = "success"
        return hand_brake_output
    except subprocess.CalledProcessError as hb_error:
        if track_number:
            err = f"Handbrake encoding of title {track_number} failed with code: {hb_error.returncode}" \
                  f"({hb_error.output})"
        else:
            err = f"Call to handbrake failed with code: {hb_error.returncode}({hb_error.output})"
        logging.error(err)
        if track:
            track.status = "fail"
            track.error = err
        raise subprocess.CalledProcessError(hb_error.returncode, cmd)


def build_handbrake_command(srcpath, filepathname, hb_preset, hb_args, logfile,
                            track_number=None, main_feature=False):
    """
    Build a HandBrake command string with consistent formatting.

    :param srcpath: Path to source for HB (dvd or files)
    :param filepathname: Full output path including filename
    :param hb_preset: HandBrake preset to use
    :param hb_args: Additional HandBrake arguments
    :param logfile: Logfile for HB to redirect output to
    :param track_number: Optional track number to encode
    :param main_feature: Whether to use --main-feature flag
    :return: Formatted command string
    """
    cmd = f"nice {shlex.quote(str(cfg.arm_config['HANDBRAKE_CLI']))} " \
          f"-i {shlex.quote(srcpath)} " \
          f"-o {shlex.quote(filepathname)} "

    if main_feature:
        cmd += "--main-feature "

    if hb_preset:
        cmd += f"--preset {shlex.quote(hb_preset)} "

    if track_number is not None:
        cmd += f"-t {shlex.quote(str(track_number))} "

    # hb_args is the operator's own HandBrake argument string; every path is quoted (#1457:
    # a title such as "Ocean's Eleven" puts a single quote into the log file name).
    cmd += f"{hb_args} " \
           f">> {shlex.quote(str(logfile))} 2>&1"

    return cmd


def handbrake_sleep_check(job):
    """Wait until there is a spot to transcode.

    If handbrake is used as a ripping utility (the source path is a device),
    this means that the drive is blocked. If we transcode after makemkv, the
    drive associated to the job is ejected at this point.
    """
    logging.debug("Handbrake starting.")
    utils.database_updater({"status": JobState.TRANSCODE_WAITING.value}, job)
    # TODO: send a notification that jobs are waiting ?
    utils.sleep_check_process("HandBrakeCLI", int(cfg.arm_config["MAX_CONCURRENT_TRANSCODES"]))
    logging.debug(f"Setting job status to '{JobState.TRANSCODE_ACTIVE.value}'")
    utils.database_updater({"status": JobState.TRANSCODE_ACTIVE.value}, job)


def handbrake_main_feature(srcpath, basepath, logfile, job):
    """
    Process dvd with main_feature enabled.\n\n
    :param srcpath: Path to source for HB (dvd or files)\n
    :param basepath: Path where HB will save trancoded files\n
    :param logfile: Logfile for HB to redirect output to\n
    :param job: Disc object\n
    :return: None
    """
    handbrake_sleep_check(job)
    logging.info("Starting DVD Movie main_feature processing")

    filename = job.title + "." + cfg.arm_config["DEST_EXT"]
    filepathname = os.path.join(basepath, filename)
    logging.info(f"Ripping title main_feature to {shlex.quote(filepathname)}")

    get_track_info(srcpath, job)

    track = job.tracks.filter_by(main_feature=True).first()
    if track is None:
        msg = "No main feature found by Handbrake. Turn main_feature to false in arm.yml and try again."
        logging.error(msg)
        raise RuntimeError(msg)

    track.filename = track.orig_filename = filename
    db.session.commit()

    is_uhd = _is_uhd_job(job) or (getattr(job, "disctype", None) == "bluray" and _detect_uhd_from_source(srcpath))
    hb_args, hb_preset = correct_hb_settings(job, is_uhd=is_uhd)
    cmd = build_handbrake_command(srcpath, filepathname, hb_preset, hb_args, logfile, main_feature=True)

    reporter = JobProgressReporter(getattr(job, "job_id", None))
    try:
        run_handbrake_command(cmd, track, progress_reporter=reporter, logfile=logfile, current_track="1/1")
        logging.info("Handbrake call successful")
    except subprocess.CalledProcessError:
        job.errors = track.error
        job.status = JobState.FAILURE.value
        db.session.commit()
        raise

    logging.info(PROCESS_COMPLETE)
    logging.debug(f"\n\r{job.pretty_table()}")
    track.ripped = True
    db.session.commit()


def handbrake_all(srcpath, basepath, logfile, job):
    """
    Process all titles on the dvd\n
    :param srcpath: Path to source for HB (dvd or files)\n
    :param basepath: Path where HB will save trancoded files\n
    :param logfile: Logfile for HB to redirect output to\n
    :param job: Disc object\n
    :return: None
    """
    handbrake_sleep_check(job)
    logging.info("Starting BluRay/DVD transcoding - All titles")

    is_uhd = _is_uhd_job(job) or (getattr(job, "disctype", None) == "bluray" and _detect_uhd_from_source(srcpath))
    hb_args, hb_preset = correct_hb_settings(job, is_uhd=is_uhd)
    get_track_info(srcpath, job)
    reporter = JobProgressReporter(getattr(job, "job_id", None))

    logging.debug(f"Total number of tracks is {job.no_of_titles}")

    for track in job.tracks:
        # Don't raise error if we past max titles, skip and continue till HandBrake finishes
        if job.no_of_titles is not None and int(track.track_number) > int(job.no_of_titles):
            continue
        if track.length < int(cfg.arm_config["MINLENGTH"]):
            # too short
            logging.info(f"Track #{track.track_number} of {job.no_of_titles}. "
                         f"Length ({track.length}) is less than minimum length ({cfg.arm_config['MINLENGTH']}). "
                         f"Skipping...")
        elif track.length > int(cfg.arm_config["MAXLENGTH"]):
            # too long
            logging.info(f"Track #{track.track_number} of {job.no_of_titles}. "
                         f"Length ({track.length}) is greater than maximum length ({cfg.arm_config['MAXLENGTH']}). "
                         f"Skipping...")
        else:
            # just right
            logging.info(f"Processing track #{track.track_number} of {job.no_of_titles}. "
                         f"Length is {track.length} seconds.")

            track.filename = track.orig_filename = f"title_{track.track_number}.{cfg.arm_config['DEST_EXT']}"
            filepathname = os.path.join(basepath, track.filename)

            logging.info(f"Transcoding title {track.track_number} to {shlex.quote(filepathname)}")

            db.session.commit()

            cmd = build_handbrake_command(srcpath, filepathname, hb_preset, hb_args, logfile,
                                          track_number=track.track_number)

            try:
                run_handbrake_command(
                    cmd,
                    track,
                    track.track_number,
                    progress_reporter=reporter,
                    logfile=logfile,
                    current_track=f"{track.track_number}/{job.no_of_titles}",
                )
            except subprocess.CalledProcessError:
                db.session.commit()
                raise

            track.ripped = True
            db.session.commit()

    logging.info(PROCESS_COMPLETE)
    logging.debug(f"\n\r{job.pretty_table()}")


_VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m2ts", ".ts", ".vob", ".mpg", ".mpeg", ".avi"}


def _first_video_file(srcpath: str) -> Path | None:
    """Return the first video file in ``srcpath`` (or ``srcpath`` itself if a file)."""
    path = Path(srcpath)
    if path.is_file():
        return path
    if not path.is_dir():
        return None
    bdmv_stream = path / "BDMV" / "STREAM"
    search_dir = bdmv_stream if bdmv_stream.is_dir() else path
    for entry in sorted(search_dir.iterdir()):
        if entry.is_file() and entry.suffix.lower() in _VIDEO_EXTENSIONS:
            return entry
    return None


def _detect_uhd_from_source(srcpath: str, ffprobe_cli: str = "ffprobe") -> bool:
    """Probe the first video stream in ``srcpath`` with ffprobe; return True if height >= 2160."""
    if not srcpath:
        return False
    target = _first_video_file(srcpath)
    if target is None:
        return False
    try:
        raw = subprocess.check_output(
            [
                ffprobe_cli,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=height",
                "-of",
                "csv=p=0",
                str(target),
            ],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    for line in text.splitlines():
        cleaned = line.strip().rstrip(",")
        if cleaned.isdigit():
            return int(cleaned) >= 2160
    return False


def _is_uhd_job(job, is_uhd: bool = False) -> bool:
    """Return True if explicit flag or job metadata indicates 4K/UHD Blu-ray content."""
    if is_uhd or getattr(job, "is_uhd", False):
        return True
    resolution = str(getattr(job, "resolution", "") or "").lower()
    if "2160" in resolution or "3840" in resolution or "4k" in resolution or "uhd" in resolution:
        return True
    height = getattr(job, "video_height", 0) or 0
    if isinstance(height, (int, float)) and height >= 2160:
        return True
    return False


def select_handbrake_preset(job, is_uhd: bool = False) -> str:
    """Select the HandBrake preset for a job, routing UHD Blu-rays to HB_PRESET_UHD if set."""
    if job.disctype == "dvd":
        return getattr(job.config, "HB_PRESET_DVD", "") or ""
    if job.disctype == "bluray":
        if _is_uhd_job(job, is_uhd):
            uhd_preset = getattr(job.config, "HB_PRESET_UHD", None) or cfg.arm_config.get("HB_PRESET_UHD")
            if uhd_preset:
                return str(uhd_preset)
        return getattr(job.config, "HB_PRESET_BD", "") or ""
    return ""


def correct_hb_settings(job, is_uhd: bool = False):
    """
    Get the correct custom arguments/presets for this disc
    :param job: The job
    :param is_uhd: Whether the source is UHD/4K
    :return: Correct preset and string arguments from A.R.M config
    """
    hb_args = ""
    if job.disctype == "dvd":
        hb_args = job.config.HB_ARGS_DVD
    elif job.disctype == "bluray":
        hb_args = job.config.HB_ARGS_BD
    hb_preset = select_handbrake_preset(job, is_uhd=is_uhd)
    return hb_args, hb_preset


def handbrake_mkv(srcpath, basepath, logfile, job):
    """
    Process all mkv files in a directory.\n\n
    :param srcpath: Path to source for HB (dvd or files)\n
    :param basepath: Path where HB will save trancoded files\n
    :param logfile: Logfile for HB to redirect output to\n
    :param job: Disc object\n
    :return: None
    """
    # Added to limit number of transcodes
    handbrake_sleep_check(job)
    logging.info("Starting Handbrake for MKV files.")
    is_uhd = _is_uhd_job(job) or (getattr(job, "disctype", None) == "bluray" and _detect_uhd_from_source(srcpath))
    hb_args, hb_preset = correct_hb_settings(job, is_uhd=is_uhd)

    reporter = JobProgressReporter(getattr(job, "job_id", None))
    mkv_files = [
        name for name in sorted(os.listdir(srcpath))
        if not name.startswith(".") and os.path.isfile(os.path.join(srcpath, name))
    ]
    total_files = len(mkv_files)

    # This will fail if the directory raw gets deleted
    for idx, files in enumerate(mkv_files, start=1):
        srcpathname = os.path.join(srcpath, files)
        destfile = os.path.splitext(files)[0]
        # MakeMKV always saves in mkv we need to update the db with the new filename
        logging.debug(destfile + ".mkv")
        job_current_track = job.tracks.filter_by(filename=destfile + ".mkv")
        for track in job_current_track:
            logging.debug("filename: " + track.filename)
            track.orig_filename = track.filename
            track.filename = destfile + "." + cfg.arm_config["DEST_EXT"]
            logging.debug("UPDATED filename: " + track.filename)
            db.session.commit()
        filename = destfile + "." + cfg.arm_config["DEST_EXT"]
        filepathname = os.path.join(basepath, filename)

        logging.info(f"Transcoding file {shlex.quote(files)} to {shlex.quote(filepathname)}")

        cmd = build_handbrake_command(srcpathname, filepathname, hb_preset, hb_args, logfile)
        run_handbrake_command(
            cmd,
            progress_reporter=reporter,
            logfile=logfile,
            current_track=f"{idx}/{total_files}",
        )

    logging.info(PROCESS_COMPLETE)
    logging.debug(f"\n\r{job.pretty_table()}")


def get_track_info(srcpath, job):
    """
    Use HandBrake to get track info and update Track class\n\n
    :param srcpath: Path to disc\n
    :param job: Job instance\n
    :return: None
    """
    logging.info("Using HandBrake to get information on all the tracks on the disc.  This will take a few minutes...")

    cmd = f'{cfg.arm_config["HANDBRAKE_LOCAL"]} -i {shlex.quote(srcpath)} -t 0 --scan'
    logging.debug(f"Sending command: {cmd}")
    hand_break_output = handbrake_char_encoding(cmd)

    if hand_break_output is not None:
        t_pattern = re.compile(r'.*\+ title *')
        pattern = re.compile(r'.*duration:.*')
        seconds = 0
        t_no = 0
        fps = float(0)
        aspect = 0
        result = None
        main_feature = False
        for line in hand_break_output:

            # get number of titles
            if result is None:
                # scan: DVD has 12 title(s)
                result = re.search(r'scan: (BD|DVD) has (\d{1,3}) title\(s\)', line)

                if result:
                    titles = result.group(2).strip()
                    logging.debug(f"Line found is: {line}")
                    logging.info(f"Found {titles} titles")
                    job.no_of_titles = int(titles)
                    db.session.commit()

            main_feature, t_no = title_finder(aspect, fps, job, line, main_feature, seconds, t_no, t_pattern)
            seconds = seconds_builder(line, pattern, seconds)
            main_feature = is_main_feature(line, main_feature)

            if (re.search(" fps", line)) is not None:
                fps = line.rsplit(' ', 2)[-2]
                aspect = line.rsplit(' ', 3)[-3]
                aspect = str(aspect).replace(",", "")
    else:
        logging.info("HandBrake unable to get track information")
        return

    utils.put_track(job, t_no, seconds, aspect, fps, main_feature, "HandBrake")


def title_finder(aspect, fps, job, line, main_feature, seconds, t_no, t_pattern):
    """

    :param aspect:
    :param fps:
    :param job:
    :param line:
    :param main_feature:
    :param seconds:
    :param t_no:
    :param t_pattern:
    :return: None
    """
    if (re.search(t_pattern, line)) is not None:
        if t_no != 0:
            utils.put_track(job, t_no, seconds, aspect, fps, main_feature, "HandBrake")

        main_feature = False
        t_no = line.rsplit(' ', 1)[-1]
        t_no = t_no.replace(":", "")
    return main_feature, t_no


def is_main_feature(line, main_feature):
    """
    Check if we can find 'Main Feature' in hb output line\n
    :param str line: Line from HandBrake output
    :param bool main_feature:
    :return bool main_feature: Return true if we fine main feature
    """
    if (re.search("Main Feature", line)) is not None:
        main_feature = True
    return main_feature


def seconds_builder(line, pattern, seconds):
    """
    Find the track time and convert to seconds\n
    :param line: Line from HandBrake output
    :param pattern: regex patter
    :param seconds:
    :return:
    """
    if (re.search(pattern, line)) is not None:
        time = line.split()
        hour, mins, secs = time[2].split(':')
        seconds = int(hour) * 3600 + int(mins) * 60 + int(secs)
    return seconds


def handbrake_char_encoding(cmd):
    """
    Allows us to try multiple char encoding types\n\n
    :param cmd: CMD to push
    :return: the output from HandBrake or None if it fails
    """
    charset_found = False
    hand_brake_output = None
    try:
        hand_brake_output = subprocess.check_output(
            cmd,
            stderr=subprocess.STDOUT,
            shell=True
        ).decode('utf-8', 'ignore').splitlines()
    except subprocess.CalledProcessError as hb_error:
        logging.error("Couldn't find a valid track with utf-8 encoding. Trying with cp437")
        logging.error(f"Specific error is: {hb_error}")
    else:
        charset_found = True
    if not charset_found:
        try:
            hand_brake_output = subprocess.check_output(
                cmd,
                stderr=subprocess.STDOUT,
                shell=True
            ).decode('cp437').splitlines()
        except subprocess.CalledProcessError as hb_error:
            logging.error("Couldn't find a valid track. "
                          "Try running the command manually to see more specific errors.")
            logging.error(f"Specific error is: {hb_error}")
            # If it doesn't work now we either have bad encoding or HB has ran into issues
    return hand_brake_output
