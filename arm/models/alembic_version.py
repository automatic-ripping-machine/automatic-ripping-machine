from __future__ import annotations

from sqlalchemy import Column, String

from arm.db import Base


class AlembicVersion(Base):
    """
    Class to hold the A.R.M db version
    """

    __tablename__ = "alembic_version"

    version_num = Column(String(36), autoincrement=False, primary_key=True)

    def __init__(self, version=None):
        self.version_num = version

    def __repr__(self):
        return f'<AlembicVersion: {self.version_num}>'

    def __str__(self):
        """Returns a string of the object"""
        return self.__class__.__name__ + ": " + self.version_num
