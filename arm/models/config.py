from __future__ import annotations

from prettytable import PrettyTable
from sqlalchemy import Boolean, Column, ForeignKey, Integer, String

from arm.db import Base


hidden_attribs = ("OMDB_API_KEY", "EMBY_USERID", "EMBY_PASSWORD",
                  "EMBY_API_KEY", "PB_KEY", "IFTTT_KEY", "PO_KEY",
                  "PO_USER_KEY", "PO_APP_KEY", "ARM_API_KEY",
                  "TMDB_API_KEY", "MAKEMKV_PERMA_KEY", "_sa_instance_state")
HIDDEN_VALUE = "<hidden>"


class Config(Base):
    """ Holds all the config settings for each job
    as these may change between each job """

    __tablename__ = "config"

    CONFIG_ID = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey('job.job_id'))
    ARM_CHECK_UDF = Column(Boolean)
    GET_VIDEO_TITLE = Column(Boolean)
    SKIP_TRANSCODE = Column(Boolean)
    VIDEOTYPE = Column(String(25))
    MINLENGTH = Column(String(6))
    MAXLENGTH = Column(String(6))
    MANUAL_WAIT = Column(Boolean)
    MANUAL_WAIT_TIME = Column(Integer)
    RAW_PATH = Column(String(255))
    TRANSCODE_PATH = Column(String(255))
    COMPLETED_PATH = Column(String(255))
    EXTRAS_SUB = Column(String(255))
    INSTALLPATH = Column(String(255))
    LOGPATH = Column(String(255))
    LOGLEVEL = Column(String(255))
    LOGLIFE = Column(Integer)
    DBFILE = Column(String(255))
    WEBSERVER_IP = Column(String(25))
    WEBSERVER_PORT = Column(Integer)
    UI_BASE_URL = Column(String(128))
    SET_MEDIA_PERMISSIONS = Column(Boolean)
    CHMOD_VALUE = Column(Integer)
    SET_MEDIA_OWNER = Column(Boolean)
    CHOWN_USER = Column(String(50))
    CHOWN_GROUP = Column(String(50))
    RIPMETHOD = Column(String(25))
    MKV_ARGS = Column(String(25))
    DELRAWFILES = Column(Boolean)
    HASHEDKEYS = Column(Boolean)
    HB_PRESET_DVD = Column(String(256))
    HB_PRESET_BD = Column(String(256))
    DEST_EXT = Column(String(10))
    HANDBRAKE_CLI = Column(String(25))
    FFMPEG_PRE_FILE_ARGS = Column(String(512))
    FFMPEG_POST_FILE_ARGS = Column(String(512))
    FFMPEG_CLI = Column(String(256))
    FFMPEG_LOCAL = Column(String(256))
    USE_FFMPEG = Column(Boolean)
    MAINFEATURE = Column(Boolean)
    HB_ARGS_DVD = Column(String(256))
    HB_ARGS_BD = Column(String(256))
    EMBY_REFRESH = Column(Boolean)
    EMBY_SERVER = Column(String(25))
    EMBY_PORT = Column(String(6))
    EMBY_CLIENT = Column(String(25))
    EMBY_DEVICE = Column(String(50))
    EMBY_DEVICEID = Column(String(128))
    EMBY_USERNAME = Column(String(50))
    EMBY_USERID = Column(String(128))
    EMBY_PASSWORD = Column(String(128))
    EMBY_API_KEY = Column(String(64))
    NOTIFY_RIP = Column(Boolean)
    NOTIFY_TRANSCODE = Column(Boolean)
    PB_KEY = Column(String(64))
    IFTTT_KEY = Column(String(64))
    IFTTT_EVENT = Column(String(25))
    PO_USER_KEY = Column(String(64))
    PO_APP_KEY = Column(String(64))
    OMDB_API_KEY = Column(String(64))

    def __init__(self, c, job_id):
        self.__dict__.update(c)
        self.job_id = job_id

    def __str__(self):
        """Returns a string of the object"""
        return_string = self.__class__.__name__ + ": "
        for attr, value in self.__dict__.items():
            if str(attr) in hidden_attribs and value:
                value = HIDDEN_VALUE
            return_string = return_string + "(" + str(attr) + "=" + str(value) + ") "

        return return_string

    def list_params(self):
        """Returns a string of the object"""
        return_string = self.__class__.__name__ + ": "
        for attr, value in self.__dict__.items():
            if return_string:
                return_string = return_string + "\n"
            if str(attr) in hidden_attribs and value:
                value = HIDDEN_VALUE
            return_string = return_string + str(attr) + ":" + str(value)

        return return_string

    def pretty_table(self):
        """Returns a string of the PrettyTable"""
        pretty_table = PrettyTable()
        pretty_table.field_names = ["Config", "Value"]
        pretty_table._max_width = {"Config": 20, "Value": 30}
        for attr, value in self.__dict__.items():
            if str(attr) in hidden_attribs and value:
                value = HIDDEN_VALUE
            pretty_table.add_row([str(attr), str(value)])
        return str(pretty_table.get_string())

    def get_d(self):
        """
        Return a dict of class - exclude any sensitive info
        :return: dict containing all attribs from class
        """
        return_dict = {}
        for key, value in self.__dict__.items():
            if str(key) not in hidden_attribs:
                return_dict[str(key)] = str(value)
        return return_dict
