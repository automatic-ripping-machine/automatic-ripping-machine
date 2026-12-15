"""Database Models."""

from __future__ import annotations

from arm.db import Base, get_session

from .alembic_version import AlembicVersion  # noqa: F401
from .config import Config  # noqa: F401
from .job import Job, JobState  # noqa: F401
from .notifications import Notifications  # noqa: F401
from .system_drives import SystemDrives  # noqa: F401
from .system_info import SystemInfo  # noqa: F401
from .track import Track  # noqa: F401
from .ui_settings import UISettings  # noqa: F401
from .user import User  # noqa: F401


class _QueryProperty:
    """Lazy query descriptor delegating to ``get_session().query(cls)`` on access."""

    def __get__(self, instance, owner):
        return get_session().query(owner)


Base.query = _QueryProperty()
