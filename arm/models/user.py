from __future__ import annotations

from sqlalchemy import Column, Integer, String

from arm.db import Base


class User(Base):
    """
    Class to hold admin users
    """

    __tablename__ = "user"

    user_id = Column(Integer, index=True, primary_key=True)
    email = Column(String(64))
    password = Column(String(128))
    hash = Column(String(256))

    def __init__(self, email=None, password=None, hashed=None):
        self.email = email
        self.password = password
        self.hash = hashed

    def __repr__(self):
        """ Return users name """
        return f'<User {self.email}>'

    def __str__(self):
        """Returns a string of the object"""
        return self.__class__.__name__ + ": " + self.email

    @property
    def is_authenticated(self) -> bool:
        """Return True for authenticated user instances."""
        return True

    @property
    def is_active(self) -> bool:
        """Return True for active user instances."""
        return True

    @property
    def is_anonymous(self) -> bool:
        """Return False for non-anonymous user instances."""
        return False

    def get_id(self):
        """ Return users id """
        return self.user_id
