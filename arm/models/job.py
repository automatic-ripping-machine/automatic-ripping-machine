from __future__ import annotations

import enum
import logging
import os
import shlex
import subprocess
import sys
import time
from datetime import datetime as dt

import psutil
from prettytable import PrettyTable
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, Text
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import relationship

import arm.config.config as cfg
from arm.db import Base

# THESE IMPORTS ARE REQUIRED FOR THE Relationships to work
from arm.models.track import Track  # noqa: F401
from arm.models.config import Config  # noqa: F401


def _disc_dir_exists(mountpoint, name):
    """Check if a directory name exists in a disc mountpoint.

    Uses os.listdir on the parent rather than os.path.isdir on the target,
    to handle burned UDF discs where the directory entry is visible in the
    listing but os.stat() fails with a stale file handle.
    """
    try:
        return name.upper() in [e.upper() for e in os.listdir(mountpoint)]
    except OSError:
        return False


def _listdir_safe(path):
    """Return os.listdir(path), or [] if the path is inaccessible."""
    try:
        return os.listdir(path)
    except OSError:
        return []


class JobState(str, enum.Enum):
    """Possible states for Job.status.

    The origin of the states is getting unclear at this point. Therefore, the
    possible `Job.status` states are defined as fixed enums to handle and group
    them better. Some come from CD, some from DVD ripping.

    Note: The timestamps could also be saved particularily for each step to
          show, for example, the pure transcoding time without the waiting
          time.
    """

    # Job Finished States
    SUCCESS = "success"
    FAILURE = "fail"

    # Manual wait (see job.config.MANUAL_WAIT)
    MANUAL_WAIT_STARTED = "waiting"

    # Job Initialized or Pending
    IDLE = "active"
    """An Idle Job may proceed to ripping or to finished.

    - When initializing a job, the job is set to active
    - After Handbrake finishes, Job is set to active
    - After ABCD finishes, Job is set to active
    """

    # Video Ripping States
    VIDEO_RIPPING = "ripping"
    """Indicate that makemkv is ripping."""
    VIDEO_WAITING = "waiting"
    """Indicate that the job waits for user input or for the next queue slot."""
    VIDEO_INFO = "info"
    """Indicate that the job calls makemkv info"""

    # Audio ripping states
    AUDIO_RIPPING = "ripping"

    # Transcoding states
    TRANSCODE_ACTIVE = "transcoding"
    TRANSCODE_WAITING = "waiting_transcode"


JOB_STATUS_FINISHED = {
    JobState.SUCCESS,
    JobState.FAILURE,
}
JOB_STATUS_RIPPING = {
    JobState.AUDIO_RIPPING,
    JobState.VIDEO_RIPPING,
    JobState.MANUAL_WAIT_STARTED,  # <-- not ripping, but undistinguishable
    JobState.VIDEO_WAITING,
    JobState.VIDEO_INFO,
}
JOB_STATUS_TRANSCODING = {
    JobState.TRANSCODE_ACTIVE,
    JobState.TRANSCODE_WAITING,
}


class Job(Base):
    """
    Job Class hold most of the details for each job
    connects to track, config
    """

    __tablename__ = "job"

    job_id = Column(Integer, primary_key=True)
    arm_version = Column(String(20))
    crc_id = Column(String(63))
    logfile = Column(String(256))
    start_time = Column(DateTime)
    stop_time = Column(DateTime)
    job_length = Column(String(12))
    status = Column(String(32))
    """Now that we have JobState, we should migrate this column.
    status = Column(
        Enum(JobState, name="job_state_enum", native_enum=False, validate_strings=True),
        nullable=False
    )
    """
    stage = Column(String(63))
    no_of_titles = Column(Integer)
    title = Column(String(256))
    title_auto = Column(String(256))
    title_manual = Column(String(256))
    year = Column(String(4))
    year_auto = Column(String(4))
    year_manual = Column(String(4))
    video_type = Column(String(20))
    video_type_auto = Column(String(20))
    video_type_manual = Column(String(20))
    imdb_id = Column(String(15))
    imdb_id_auto = Column(String(15))
    imdb_id_manual = Column(String(15))
    poster_url = Column(String(256))
    poster_url_auto = Column(String(256))
    poster_url_manual = Column(String(256))
    devpath = Column(String(64))
    mountpoint = Column(String(255))
    hasnicetitle = Column(Boolean)
    errors = Column(Text)
    disctype = Column(String(20))  # dvd/bluray/data/music/unknown
    label = Column(String(256))
    path = Column(String(256))
    ejected = Column(Boolean)
    updated = Column(Boolean)
    pid = Column(Integer)
    pid_hash = Column(Integer)
    is_iso = Column(Boolean)
    manual_start = Column(Boolean)
    manual_mode = Column(Boolean)
    progress_percent = Column(Float)
    eta = Column(String(64))
    current_track = Column(String(64))
    tracks = relationship('Track', backref='job', lazy='dynamic')
    config = relationship('Config', uselist=False, backref="job")

    def __init__(self, devpath: str | None = None):
        """Return a disc object"""
        self.devpath = devpath
        self.mountpoint = ""
        self.hasnicetitle = False
        self.video_type = "unknown"
        self.ejected = False
        self.updated = False
        if cfg.arm_config['VIDEOTYPE'] != "auto":
            self.video_type = cfg.arm_config['VIDEOTYPE']
        self.parse_udev()
        self.get_pid()
        self.stage = str(round(time.time() * 100))
        self.manual_start = False
        self.manual_mode = False
        self.has_track_99 = False

        if self.disctype == "dvd" and not self.label and devpath:
            logging.info("No disk label Available. Trying lsdvd")
            lsdvd_target = self.mountpoint if sys.platform == "darwin" and self.mountpoint else devpath
            command = f"lsdvd {shlex.quote(str(lsdvd_target))} | grep 'Disc Title' | cut -d ' ' -f 3-"
            lsdvdlbl = subprocess.check_output(command, shell=True).strip().decode("utf-8", errors="replace")
            self.label = lsdvdlbl

    def __str__(self):
        """Returns a string of the object"""

        return_string = self.__class__.__name__ + ": "
        for attr, value in self.__dict__.items():
            return_string = return_string + "(" + str(attr) + "=" + str(value) + ") "

        return return_string

    def __repr__(self):
        return f'<Job {self.label}>'

    def parse_udev(self) -> None:
        """Parse disc properties for current disc via the active platform backend."""
        self.disctype = "unknown"
        if not self.devpath:
            return
        try:
            from arm.os_platform import get_platform

            info = get_platform().probe_disc(self.devpath)
        except (ModuleNotFoundError, NotImplementedError):
            logging.debug("Platform backend not available; skipping disc probe")
            return
        if info.label:
            self.label = info.label
        if info.mountpoint:
            self.mountpoint = info.mountpoint
        self.disctype = info.disctype

    def get_pid(self) -> None:
        """
        Get the jobs process id and creation timestamp hash.
        :return: None
        """
        pid = os.getpid()
        process_id = psutil.Process(pid)
        self.pid = pid
        self.pid_hash = int(process_id.create_time())

    def is_process_alive(self) -> bool:
        """Return True if this job's recorded process is still running."""
        if self.pid is None or not psutil.pid_exists(self.pid):
            return False
        try:
            proc = psutil.Process(self.pid)
            if proc.status() == psutil.STATUS_ZOMBIE:
                return False
            if self.pid_hash is not None and int(proc.create_time()) != self.pid_hash:
                return False
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        return True

    def get_disc_type(self, found_hvdvd_ts):
        """
        Checks/corrects the current disc-type
        :param found_hvdvd_ts:  gets pushed in from utils - saves importing utils
        :return: None
        """
        if self.disctype == "music":
            from arm.ripper import music_brainz

            logging.debug("Disc is music.")
            self.label = music_brainz.main(self)
        elif _disc_dir_exists(self.mountpoint, "AUDIO_TS") and _listdir_safe(self.mountpoint + "/AUDIO_TS"):
            logging.debug(f"Found: {self.mountpoint}/AUDIO_TS")
            self.disctype = "data"
        elif _disc_dir_exists(self.mountpoint, "VIDEO_TS"):
            logging.debug(f"Found: {self.mountpoint}/VIDEO_TS")
            self.disctype = "dvd"
        elif _disc_dir_exists(self.mountpoint, "BDMV"):
            logging.debug(f"Found: {self.mountpoint}/BDMV")
            self.disctype = "bluray"
        elif _disc_dir_exists(self.mountpoint, "HVDVD_TS"):
            logging.debug(f"Found: {self.mountpoint}/HVDVD_TS")
            # do something here
        elif found_hvdvd_ts:
            logging.debug("Found file: HVDVD_TS")
            # do something here too
        else:
            logging.debug("Did not find valid dvd/bd files. Changing disc-type to 'data'")
            self.disctype = "data"

    def identify_audio_cd(self):
        """
        Get the title for audio cds to use for the logfile name.

        Needs the job class passed into it so it can be forwarded to mb

        return - only the logfile - setup_logging() adds the full path
        """
        from arm.ripper import music_brainz

        # Use the music label if we can find it - defaults to music_cd.log
        try:
            disc_id = music_brainz.get_disc_id(self)
            logging.debug(f"music_id: {disc_id}")
            mb_title = music_brainz.get_title(disc_id, self)
            logging.debug(f"mm_title: {mb_title}")
        except Exception as exc:
            logging.warning(f"Audio CD identification failed ({exc}); using default log name.")
            return "music_cd"

        if mb_title == "not identified":
            self.label = self.title = mb_title
            return "music_cd"
        else:
            return mb_title

    def pretty_table(self):
        """Returns a string of the prettytable"""
        pretty_table = PrettyTable()
        pretty_table.field_names = ["Config", "Value"]
        pretty_table._max_width = {"Config": 50, "Value": 60}
        for attr, value in self.__dict__.items():
            if attr == "config":
                pretty_table.add_row([str(attr), str(value.pretty_table())])
            else:
                pretty_table.add_row([str(attr), str(value)])
        return str(pretty_table.get_string())

    def get_d(self):
        """
        Return a dict of class - exclude the _sa_instance_state
        :return: dict containing all attribs from class
        """
        return_dict = {}
        for key, value in self.__dict__.items():
            if '_sa_instance_state' not in key:
                return_dict[str(key)] = str(value)
        return return_dict

    def eject(self):
        """Eject disc if it hasn't previously been ejected
        """
        if self.ejected:
            logging.debug("The drive associated with this job has already been ejected.")
            return
        if self.drive is None:
            logging.warning("No drive was backpopulated with this job!")
            return
        if not cfg.arm_config['AUTO_EJECT']:
            logging.info("Skipping auto eject")
            self.drive.release_current_job()  # release job without ejecting
            return
        self.drive.eject()
        self.ejected = True

    @hybrid_property
    def finished(self):
        return JobState(self.status) in JOB_STATUS_FINISHED

    @finished.expression
    def finished(cls):
        return cls.status.in_([js.value for js in JOB_STATUS_FINISHED])

    @property
    def idle(self):
        return JobState(self.status) == JobState.IDLE

    @property
    def ripping(self):
        return JobState(self.status) in JOB_STATUS_RIPPING

    @property
    def run_time(self):
        return abs(dt.now() - self.start_time).total_seconds()

    @property
    def ripping_finished(self):
        """Indicates that the ripping process has finished.

        Note: This usually means that we are transcoding and the drive is not
              currently used.
        """
        if self.finished:
            logging.info("Job is finished.")
            return True
        if not self.ripping:
            logging.info("Job is not ripping.")
            return True
        if self.drive is None:
            logging.info("No drive was backpopulated with this job!")
            return True
        if self.ejected:
            logging.info(f"Drive {self.devpath} was ejected. No ripping process active.")
            return True
        logging.info(f"Job is ripping {self.devpath}.")
        return False
