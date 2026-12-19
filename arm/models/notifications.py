from __future__ import annotations

import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String

from arm.db import Base


class Notifications(Base):
    """
    Class to hold the A.R.M notifications
    """

    __tablename__ = "notifications"

    id = Column(Integer, autoincrement=True, primary_key=True)
    seen = Column(Boolean)
    trigger_time = Column(DateTime)
    dismiss_time = Column(DateTime)
    title = Column(String(256))
    message = Column(String(256))
    diff_time = None
    cleared = Column(Boolean, default=False, nullable=False)
    cleared_time = Column(DateTime)

    def __init__(self, title=None, message=None):
        self.seen = False
        self.trigger_time = datetime.datetime.now()
        self.title = title
        self.message = message

    def __repr__(self):
        return f'<Notification {self.id}>'

    def __str__(self):
        """Returns a string of the object"""

        return_string = self.__class__.__name__ + ": "
        for attr, value in self.__dict__.items():
            return_string = return_string + "(" + str(attr) + "=" + str(value) + ") "

        return return_string

    def get_d(self):
        """ Returns a dict of the object"""
        return_dict = {}
        for key, value in self.__dict__.items():
            if '_sa_instance_state' not in key:
                return_dict[str(key)] = str(value)
        return return_dict
