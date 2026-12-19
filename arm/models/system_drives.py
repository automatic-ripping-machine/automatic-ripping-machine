"""Database Model for Drive Information on the System
"""

from __future__ import annotations

import enum
import logging

from sqlalchemy import Boolean, Column, ForeignKey, Integer, SmallInteger, String, Unicode
from sqlalchemy.orm import backref, relationship

from arm.db import Base


class CDS(enum.Enum):
    """CD Status

    ioctl defines may (not very likely) change.
    see https://github.com/torvalds/linux/blob/master/include/uapi/linux/cdrom.h
    """
    NO_INFO = 0
    """CDS_NO_INFO"""
    NO_DISC = 1
    """CDS_NO_INFO"""
    TRAY_OPEN = 2
    """CDS_TRAY_OPEN"""
    DRIVE_NOT_READY = 3
    """CDS_DRIVE_NOT_READY"""
    DISC_OK = 4
    """CDS_DISC_OK"""
    ERROR = None


def _tray_status(devpath, logger=logging):
    """Query optical drive tray status via the active platform backend."""
    del logger
    try:
        from arm.os_platform import get_platform

        return get_platform().get_tray_status(devpath).value
    except (ModuleNotFoundError, NotImplementedError, OSError):
        return None


class SystemDrives(Base):  # pylint: disable=too-many-instance-attributes
    """
    Class to hold the system cd/dvd/Blu-ray drive information
    """

    __tablename__ = "system_drives"

    drive_id = Column(Integer, index=True, primary_key=True)

    # static information:
    serial_id = Column(String(100))  # maker+serial (static identification)
    maker = Column(String(25))
    model = Column(String(50))
    serial = Column(String(25))
    connection = Column(String(32))
    read_cd = Column(Boolean)
    read_dvd = Column(Boolean)
    read_bd = Column(Boolean)

    # dynamic information (subject to change):
    mount = Column(String(100))  # mount point (may change on startup)
    firmware = Column(String(10))
    location = Column(String(255))
    stale = Column(Boolean)  # indicate that this drive was not found.
    mdisc = Column(SmallInteger)
    _tray = None  # Numeric Tray Status

    # cross references:
    job_id_current = Column(Integer, ForeignKey("job.job_id"))
    job_id_previous = Column(Integer, ForeignKey("job.job_id"))
    drive_mode = Column(String(100))
    # relationship - join current and previous jobs to the jobs table
    job_current = relationship("Job", foreign_keys=[job_id_current],
                               backref=backref("drive", uselist=False))
    job_previous = relationship("Job", foreign_keys=[job_id_previous])  # No backref, one-way only

    # user input:
    name = Column(String(100))
    description = Column(Unicode(200))

    def __init__(self):
        # mark drive info as outdated
        self.stale = True
        self.mdisc = None

        # cross references
        self.job_id_current = None
        self.job_id_previous = None

        # user input
        self.description = ""
        self.name = ""
        self.drive_mode = "auto"

    def update(self, drive):
        """
        Update database object with drive information

        Parameters
        ----------
        drive: arm.ui.settings.DriveUtils.Drive
        """
        # static information
        self.serial_id = drive.serial_id
        self.maker = drive.maker
        self.model = drive.model
        self.serial = drive.serial
        self.connection = drive.connection
        self.read_cd = drive.read_cd
        self.read_dvd = drive.read_dvd
        self.read_bd = drive.read_bd
        # dynamic information
        self.mount = drive.mount
        self.firmware = drive.firmware
        self.location = drive.location
        # mark drive info as updated
        self.stale = False

    @property
    def type(self):
        """find the Drive type (CD, DVD, Blu-ray) from the udev values"""
        temp = ""
        if self.read_cd:
            temp += "CD"
        if self.read_dvd:
            temp += "/DVD"
        if self.read_bd:
            temp += "/BluRay"
        return temp

    def tray_status(self):
        """Query and update tray status.
        """
        if self.stale:
            self.tray = None
        else:
            self.tray = _tray_status(self.mount)
        logging.debug(f"Drive '{self.mount}': tray status '{self.tray}'")
        return self.tray

    @property
    def tray(self):
        """Tray Status EnumItem
        """
        return CDS(self._tray)

    @tray.setter
    def tray(self, value):
        self._tray = CDS(value).value

    @property
    def open(self):
        """Drive tray open"""
        return self.tray == CDS.TRAY_OPEN

    @property
    def ready(self):
        """Drive has medium loaded and is ready for reading."""
        return self.tray == CDS.DISC_OK

    def eject(self, method="eject"):
        """Open or close the drive via the active platform backend.

        Parameters
        ----------
        method: str: eject (default), close, toggle

        Returns
        -------
        str or None
            Returns `None` if no (known) error occurred and `str` with the error
            message otherwise.
        """
        from arm.os_platform import get_platform

        try:
            if not get_platform().eject(self.mount, mode=method):
                return f"Failed to {method} drive '{self.mount}'"
        except (ValueError, OSError) as err:
            return f"Failed to {method} drive '{self.mount}': {err}"
        finally:
            self.release_current_job()
        return None

    def debug(self, logger=logging):
        """
        Report the current drive status (debug)
        """
        logger.debug("*********")
        logger.debug(f"Name: '{self.name}'")
        logger.debug(f"Drive: '{self.maker} {self.model} ({self.firmware})'")
        logger.debug(f"Type: {self.type}")
        logger.debug(f"Description: '{self.description}'")
        logger.debug(f"Mount: '{self.mount}'")
        jobs = (
            ("Current", self.job_id_current, self.job_current),
            ("Previous", self.job_id_previous, self.job_previous),
        )
        for job_name, job_id, job in jobs:
            logger.debug(f"Job {job_name}: {job_id})")
            if job_id and job is not None:
                logger.debug(f"Job - Status: {job.status}")
                logger.debug(f"Job - Type: {job.video_type}")
                logger.debug(f"Job - Title: {job.title}")
                logger.debug(f"Job - Year: {job.year}")
        logger.debug("*********")

    @property
    def processing(self):
        """Drive has an associated job."""
        return self.job_current is not None

    def release_current_job(self):
        if self.job_id_current is None:
            return
        logging.info("Releasing current job from drive")
        # Preserve as previous job
        self.job_id_previous = self.job_id_current
        # Resetting current job to None in order to release it
        self.job_id_current = None

    def new_job(self, job_id):
        """new job assigned to the drive, update with new job id, and previous job_id"""
        logging.info("Creating new job for drive.")
        self.release_current_job()
        self.job_id_current = job_id
