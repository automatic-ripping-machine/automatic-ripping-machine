#!/usr/bin/env python3
"""
The main runner for Automatic Ripping Machine

For help please visit https://github.com/automatic-ripping-machine/automatic-ripping-machine
"""
import argparse  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import sys
import time  # noqa: E402
import datetime  # noqa: E402
import re  # noqa: E402
from argparse import Namespace
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path
from signal import SIGINT, signal, SIGTERM
from typing import Any, Optional

# If the arm module can't be found, add the folder this file is in to PYTHONPATH
# This is a bad workaround for non-existent packaging
if find_spec("arm") is None:
    sys.path.append(str(Path(__file__).parents[2]))

import arm.config.config as cfg  # noqa E402
from arm.models.config import Config  # noqa: E402
from arm.models.job import Job, JobState  # noqa: E402
from arm.models.system_drives import CDS, SystemDrives  # noqa: E402
from arm.ripper import (arm_ripper, identify, logger,  # noqa: E402
                        music_brainz, utils)
from arm.ripper.ARMInfo import ARMInfo  # noqa E402
from arm.core import constants  # noqa E402
from arm.core.locks import DriveLockedError, acquire_drive_lock  # noqa E402
import arm.db as arm_db  # noqa E402
from arm.os_platform import get_platform  # noqa: E402
from arm.ui.settings import DriveUtils as drive_utils  # noqa E402

job: Optional[Job] = None
args: Optional[Namespace] = None
log_file: Optional[str] = None
_drive_lock_stack: Optional[ExitStack] = None


def entry():
    """ Entry to program, parses arguments"""
    parser = argparse.ArgumentParser(description='Process disc using ARM')
    parser.add_argument('-d', '--devpath', help='Devpath', required=True)
    parser.add_argument(
        "--syslog",
        help="Log to /dev/log",
        required=False,
        default=True,
        action=argparse.BooleanOptionalAction,
    )
    return parser.parse_args()


def log_udev_params(dev_path):
    """log all platform disc/device parameters"""

    logging.debug("******************* Logging disc attributes *******************")
    info = get_platform().probe_disc(dev_path)
    logging.debug(f"devpath:{info.devpath}")
    logging.debug(f"raw_devpath:{info.raw_devpath}")
    logging.debug(f"mountpoint:{info.mountpoint}")
    logging.debug(f"label:{info.label}")
    logging.debug(f"disctype:{info.disctype}")
    logging.debug(f"fs_type:{info.fs_type}")
    logging.debug(f"media_type:{info.media_type}")
    logging.debug("******************* End disc attributes *******************")


def log_arm_params(job):
    """log all entry parameters"""

    # log arm parameters
    logging.info("******************* Logging ARM variables *******************")
    for key in ("devpath", "mountpoint", "title", "year", "video_type",
                "hasnicetitle", "label", "disctype", "manual_start"):
        logging.info(f"{key}: {str(getattr(job, key))}")
    logging.info("******************* End of ARM variables *******************")
    logging.info("******************* Logging config parameters *******************")
    for key in ("SKIP_TRANSCODE", "MAINFEATURE", "MINLENGTH", "MAXLENGTH",
                "VIDEOTYPE", "MANUAL_WAIT", "MANUAL_WAIT_TIME", "RIPMETHOD",
                "MKV_ARGS", "DELRAWFILES", "HB_PRESET_DVD", "HB_PRESET_BD",
                "HB_ARGS_DVD", "HB_ARGS_BD", "FFMPEG_CLI", "FFMPEG_LOCAL", "USE_FFMPEG",
                "FFMPEG_ARGS", "RAW_PATH", "TRANSCODE_PATH",
                "COMPLETED_PATH", "EXTRAS_SUB", "EMBY_REFRESH", "EMBY_SERVER",
                "EMBY_PORT", "NOTIFY_RIP", "NOTIFY_TRANSCODE",
                "MAX_CONCURRENT_TRANSCODES", "MAX_CONCURRENT_MAKEMKVINFO"):
        logging.info(f"{key.lower()}: {str(cfg.arm_config.get(key, '<not given>'))}")
    logging.info("******************* End of config parameters *******************")


def check_fstab():
    """
    Check the fstab entries to see if ARM has been set up correctly
    :return: None

    # todo: remove this from the ripper and add into the ARM UI with a warning
    """
    if not sys.platform.startswith("linux"):
        return
    logging.info("Checking for fstab entry.")
    try:
        with open('/etc/fstab', 'r') as fstab:
            lines = fstab.readlines()
    except OSError as error:
        logging.warning(f"Could not read /etc/fstab ({error}). Skipping fstab check.")
        return
    for line in lines:
        # Now grabs the real uncommented fstab entry
        if re.search("^" + re.escape(job.devpath), line):
            logging.info(f"fstab entry is: {line.rstrip()}")
            return
    logging.error("No fstab entry found.  ARM will likely fail.")


def main():
    """main disc processing function"""
    logging.info("Starting Disc identification")
    identify.identify(job)

    # Check db for entries matching the crc and successful
    have_dupes = utils.job_dupe_check(job)
    logging.debug(f"Value of have_dupes: {have_dupes}")

    utils.notify_entry(job)
    # Check if user has manual wait time enabled
    utils.check_for_wait(job)

    log_arm_params(job)
    check_fstab()

    # Ripper type assessment for the various media types
    # Type: dvd/bluray
    if job.disctype in ["dvd", "bluray"]:
        arm_ripper.rip_visual_media(have_dupes, job, log_file, job.has_track_99)

    # Type: Music
    elif job.disctype == "music":
        # Only query MusicBrainz again if identify() did not already populate title/tracks
        tracks = getattr(job, "tracks", None)
        has_tracks = tracks is not None and (tracks.count() > 0 if hasattr(tracks, "count") else bool(tracks))
        if not getattr(job, "hasnicetitle", False) and not has_tracks:
            music_brainz.main(job)
        if utils.rip_music(job, log_file):
            utils.notify(job, constants.NOTIFY_TITLE, f"Music CD: {job.title} {constants.PROCESS_COMPLETE}")
            utils.scan_emby()
            # This shouldn't be needed. but to be safe
            job.status = JobState.SUCCESS.value
            arm_db.get_session().commit()
        else:
            logging.critical("Music rip failed.  See previous errors.  Exiting. ")
            # Raise so __main__ marks the job as failed rather than successful.
            # Reuse the rip's own error, since the handler overwrites job.errors
            raise utils.RipperException(job.errors or "Music rip failed")

    # Type: Data
    elif job.disctype == "data":
        logging.info("Disc identified as data")
        if utils.rip_data(job):
            utils.notify(job, constants.NOTIFY_TITLE, f"Data disc: {job.label} copying complete. ")
        else:
            logging.critical("Data rip failed.  See previous errors.  Exiting.")
            raise utils.RipperException(job.errors or "Data rip failed")

    # Type: undefined
    else:
        logging.critical("Couldn't identify the disc type. Exiting without any action.")
        raise utils.RipperException(f"Couldn't identify the disc type: {job.disctype}")


def _parse_env_bool(raw: Optional[str]) -> Optional[bool]:
    """Parse an environment boolean override ('1'/'true' or '0'/'false')."""
    if raw is None:
        return None
    norm = raw.strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    return None


def _apply_rip_env_overrides(arm_config: dict[str, Any]) -> None:
    """Apply ARM_* environment variable overrides onto the active config dict."""
    skip_transcode = _parse_env_bool(os.environ.get("ARM_SKIP_TRANSCODE"))
    if skip_transcode is not None:
        arm_config["SKIP_TRANSCODE"] = skip_transcode

    auto_eject = _parse_env_bool(os.environ.get("ARM_AUTO_EJECT"))
    if auto_eject is not None:
        arm_config["AUTO_EJECT"] = auto_eject

    ripmethod = (os.environ.get("ARM_RIPMETHOD") or "").strip().lower()
    if ripmethod in ("mkv", "backup", "backup_dvd"):
        arm_config["RIPMETHOD"] = ripmethod


def setup():
    global job
    global args
    global log_file

    def signal_handler(signum, _frame_type):
        sig_name = "SIGINT" if signum == SIGINT else "SIGTERM"
        raise utils.RipperException(f"Received {sig_name}")

    # Handle SIGTERM/SIGINT so we can exit gracefully. Without this, no except: or finally: blocks
    # are run and the program exits immediately, potentially leaving the database in an invalid state.
    signal(SIGTERM, signal_handler)
    signal(SIGINT, signal_handler)

    # Get arguments from arg parser
    args = entry()
    raw_devpath = args.devpath.strip()
    devpath = raw_devpath if raw_devpath.startswith("/") else f"/dev/{raw_devpath}"
    devpath = re.sub(r"^(/dev/)r?(disk\d+)(?:s\d+)?$", r"\1\2", devpath)
    if _drive_lock_stack is not None:
        _drive_lock_stack.enter_context(acquire_drive_lock(devpath))
    # Setup base logger - will log to <log directory>/arm.log, syslog & stdout
    # This will catch any permission errors
    arm_log = logger.create_early_logger(syslog=args.syslog)
    # Make sure all directories are fully setup
    utils.arm_setup(arm_log)
    _apply_rip_env_overrides(cfg.arm_config)
    from sqlalchemy.exc import MultipleResultsFound, NoResultFound
    try:
        drive = SystemDrives.query.filter_by(mount=devpath).one()  # unique mounts
    except (NoResultFound, MultipleResultsFound):
        from arm.core.service import ArmService
        ArmService().scan_drives()
        drive = SystemDrives.query.filter_by(mount=devpath).first()
        if drive is None:
            raise utils.RipperException(f"No optical drive registered for device [{devpath}].")

    # With some drives and some disks, there is a race condition between creating the Job()
    # below and the drive being ready, so give it a chance to get ready (observed with LG SP80NB80)
    for num in range(1, 11):
        drive.tray_status()
        if drive.ready:
            break
        msg = f"[{num} of 10] Drive [{drive.mount}] appears to be empty or is not ready. Waiting 1s"
        logging.info(msg)
        time.sleep(1)
    else:  # no break
        if drive.tray in (CDS.TRAY_OPEN, CDS.NO_DISC):
            raise utils.DriveEmptyException(
                f"No disc in drive [{drive.mount}] (ioctl tray status: {drive.tray}). Nothing to rip.")
        raise utils.RipperException(f"Timed out waiting for drive to be ready (ioctl tray status: {drive.tray}).")

    # ARM Job starts
    # Create new job
    job = Job(devpath)
    # Setup logging
    log_file = logger.setup_job_log(job)

    # Capture and report the ARM Info
    arminfo = ARMInfo(cfg.arm_config["INSTALLPATH"], cfg.arm_config['DBFILE'])
    job.arm_version = arminfo.arm_version
    arminfo.get_values()

    # Clean up any stale/zombie jobs before checking for duplicate active runs
    utils.clean_old_jobs()
    # Sometimes drives trigger twice this stops multi runs from 1 udev trigger
    utils.duplicate_run_check(devpath)

    logging.info(f"************* Starting ARM processing at {datetime.datetime.now()} *************")
    # Set job status and start time
    job.status = JobState.IDLE.value
    job.start_time = datetime.datetime.now()
    utils.database_adder(job)
    # Sleep to lower chances of db locked - unlikely to be needed
    time.sleep(1)
    # Associate the job with the drive in the database
    drive_utils.update_drive_job(job)
    # Add the job.config to db
    config = Config(cfg.arm_config, job_id=job.job_id)  # noqa: F811
    # Check if the drive mode is set to manual (or overridden by ARM_DRIVE_MODE)
    env_drive_mode = (os.environ.get("ARM_DRIVE_MODE") or "").strip().lower()
    effective_drive_mode = env_drive_mode if env_drive_mode in ("auto", "manual") else drive.drive_mode
    logging.debug(f"drive_mode: {effective_drive_mode}")
    job.manual_mode = effective_drive_mode == 'manual'
    arm_db.get_session().commit()
    utils.database_adder(config)

    try:
        # Delete old log files
        logger.clean_up_logs(cfg.arm_config["LOGPATH"], cfg.arm_config["LOGLIFE"])
    except Exception as error:
        logging.error(error, exc_info=True)

    logging.info(f"Job: {job.label}")  # This will sometimes be none
    # Log all params/attribs from the drive
    log_udev_params(devpath)


def run():
    """Set up and process one disc, then record how the job ended."""
    global job, _drive_lock_stack
    job = None
    arm_db.init_db(f"sqlite:///{cfg.get_config()['DBFILE']}")
    with ExitStack() as lock_stack:
        _drive_lock_stack = lock_stack
        lock_stack.enter_context(get_platform().inhibit_sleep("ARM rip"))
        try:
            setup()
            main()
        except (utils.DriveEmptyException, DriveLockedError) as error:
            # Opening or ejecting the tray starts ARM too, and a locked drive
            # means another ARM instance is already processing it.
            logging.info(error)
        except Exception as error:
            logging.critical("A fatal error has occurred and ARM is exiting.")
            print_stacktrace = (
                logging.getLogger().getEffectiveLevel() == logging.DEBUG
                or not isinstance(error, utils.RipperException)
            )
            logging.critical(error, exc_info=(error if print_stacktrace else None),)

            if job:
                utils.notify(
                    job,
                    constants.NOTIFY_TITLE,
                    f"ARM encountered a fatal error processing {job.title}. "
                    f"Check the logs for more details. {error}"
                )
                job.status = JobState.FAILURE.value
                job.errors = str(error)
            else:
                utils.notify(
                    None,
                    constants.NOTIFY_TITLE,
                    f"ARM encountered a fatal error during job setup. "
                    f"Check the logs for more details. {error}"
                )
            # Possibly add cleanup section here for failed job files
        else:
            if job:
                job.status = JobState.SUCCESS.value
        finally:
            _drive_lock_stack = None
            if job:
                session = arm_db.get_session()
                try:
                    job.eject()  # each job stores its eject status, so it is safe to call.
                    job.stop_time = datetime.datetime.now()
                    if job.start_time:
                        job_length = job.stop_time - job.start_time
                        minutes, seconds = divmod(job_length.seconds + job_length.days * 86400, 60)
                        hours, minutes = divmod(minutes, 60)
                        job.job_length = f'{hours:d}:{minutes:02d}:{seconds:02d}'
                    else:
                        job.job_length = "0:00:00"
                    session.commit()
                except Exception:
                    session.rollback()
                    raise


if __name__ == "__main__":
    run()
