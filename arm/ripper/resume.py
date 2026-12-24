#!/usr/bin/env python3
"""
Resume a failed ARM job at the transcode step

Usage: resume.py --job-id <id>

Re-uses the raw MakeMKV rip of the failed job, deletes the partial transcode output,
transcodes again and runs the normal post processing.
"""
import argparse
import datetime
import logging
import os
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path

# If the arm module can't be found, add the folder this file is in to PYTHONPATH
# This is a bad workaround for non-existent packaging
if find_spec("arm") is None:
    sys.path.append(str(Path(__file__).parents[2]))

import arm.config.config as cfg  # noqa E402
from arm.models.job import Job, JobState, JobStep  # noqa E402
from arm.ripper import arm_ripper, logger, utils  # noqa E402
from arm.ui import db, constants  # noqa E402


def _is_inside(path, parent):
    """True if path is strictly inside parent (resolves symlinks and .. )"""
    path, parent = os.path.realpath(path), os.path.realpath(parent)
    return path != parent and os.path.commonpath([path, parent]) == parent


def check_resumable(job):
    """
    Check a job can be resumed at the transcode step\n
    :param job: Job to check, or None
    :return: (True, "") if it can be resumed, otherwise (False, reason)
    """
    if job is None:
        return False, "Job not found"
    if job.status != JobState.FAILURE.value:
        return False, f"Job status is '{job.status}', only failed jobs can be resumed"
    if job.last_step != JobStep.TRANSCODE.value:
        return False, "Job did not fail during transcoding"
    if job.config is None:
        return False, "Job has no saved config"
    if job.config.SKIP_TRANSCODE:
        return False, "Transcoding was disabled for this job"
    if not job.raw_path or not job.transcode_path or not job.path:
        return False, "Job has no saved raw/transcode path"
    if not _is_inside(job.raw_path, job.config.RAW_PATH):
        return False, "Raw path is not inside RAW_PATH"
    if not _is_inside(job.transcode_path, job.config.TRANSCODE_PATH):
        return False, "Transcode path is not inside TRANSCODE_PATH"
    if not os.path.isdir(job.raw_path) or not os.listdir(job.raw_path):
        return False, "Raw files no longer exist"
    return True, ""


def prepare_resume(job):
    """
    Reset the job so the transcode step can run again\n
    Deletes the partial transcode output, resets track filenames and job status
    """
    # Partial output from the failed run, the transcoders can't continue a half written file
    shutil.rmtree(job.transcode_path, ignore_errors=True)
    os.makedirs(job.transcode_path, exist_ok=True)
    # The transcoders rename track.filename to the output extension, put the .mkv names back
    for track in job.tracks:
        if track.orig_filename:
            track.filename = track.orig_filename
            track.orig_filename = None
    job.status = JobState.IDLE.value
    job.errors = None
    job.stop_time = None
    job.job_length = None
    job.start_time = datetime.datetime.now()
    job.get_pid()  # the UI abandons a job by killing job.pid, so point it at this process
    db.session.commit()


def resume_job(job_id):
    """Resume the failed job at the transcode step"""
    # Check again here, the job may have changed since the UI checked it
    job = Job.query.get(job_id)
    resumable, reason = check_resumable(job)
    if not resumable:
        raise utils.RipperException(f"Job {job_id} can't be resumed: {reason}")

    # Claim the job, so a second resume of the same job (e.g. a double click) is refused
    claimed = Job.query.filter_by(job_id=job_id, status=JobState.FAILURE.value).update(
        {'status': JobState.IDLE.value})
    db.session.commit()
    if not claimed:
        raise utils.RipperException(f"Job {job_id} is already being resumed")
    db.session.refresh(job)

    log_file = logger.reopen_job_log(job)
    logging.info(f"************* Resuming job {job_id} at transcode - {datetime.datetime.now()} *************")
    try:
        # Delete the partial output and reset the job, then transcode the raw rip and finish as a normal run
        prepare_resume(job)
        # protection=True: the raw files exist, so the job was ripped with MakeMKV
        arm_ripper.start_transcode(job, log_file, job.raw_path, job.transcode_path, True)
        arm_ripper.finish_visual_media(
            job, True, utils.convert_job_type(job.video_type), utils.fix_job_title(job),
            job.raw_path, job.transcode_path, job.path, job.raw_path)
    except Exception as error:
        # last_step keeps the step that failed, so a transcode failure can be resumed again
        logging.critical(f"Resume of job {job_id} failed: {error}", exc_info=True)
        utils.notify(job, constants.NOTIFY_TITLE,
                     f"ARM failed to resume {job.title}. Check the logs for more details. {error}")
        job.status = JobState.FAILURE.value
        job.errors = str(error)
    else:
        job.status = JobState.SUCCESS.value
    finally:
        job.stop_time = datetime.datetime.now()
        minutes, seconds = divmod(int((job.stop_time - job.start_time).total_seconds()), 60)
        hours, minutes = divmod(minutes, 60)
        job.job_length = f'{hours:d}:{minutes:02d}:{seconds:02d}'
        db.session.commit()
    return job.status == JobState.SUCCESS.value


def entry():
    parser = argparse.ArgumentParser(description='Resume a failed ARM job at the transcode step')
    parser.add_argument('-j', '--job-id', type=int, required=True, help='Id of the failed job')
    return parser.parse_args()


if __name__ == "__main__":
    args = entry()
    logger.create_early_logger()
    utils.arm_setup(logging.getLogger("ARM"))
    sys.exit(0 if resume_job(args.job_id) else 1)
