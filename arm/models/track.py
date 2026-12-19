from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, Column, Float, ForeignKey, Integer, String, Text

from arm.db import Base


class Track(Base):
    """ Holds all the individual track details for each job """

    __tablename__ = "track"

    track_id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey('job.job_id'))
    track_number = Column(String(4))
    length = Column(Integer)
    aspect_ratio = Column(String(20))
    fps = Column(Float)
    main_feature = Column(Boolean)
    basename = Column(String(256))
    filename = Column(String(256))
    orig_filename = Column(String(256))
    new_filename = Column(String(256))
    ripped = Column(Boolean)
    status = Column(String(32))
    error = Column(Text)
    source = Column(String(32))
    process = Column(Boolean)
    chapters = Column(Integer, default=0)
    filesize = Column(BigInteger, default=0)

    def __init__(self, job_id, track_number, length, aspect_ratio,
                 fps, main_feature, source, basename, filename,
                 chapters=0, filesize=0):
        """Return a track object"""
        self.job_id = job_id
        self.track_number = track_number
        self.length = length
        self.aspect_ratio = aspect_ratio
        self.fps = fps
        self.main_feature = main_feature
        self.source = source
        self.basename = basename
        self.filename = filename
        self.ripped = False
        self.process = False
        self.chapters = chapters
        self.filesize = filesize

    def __repr__(self):
        return f'<Track {self.track_number}>'

    def __str__(self):
        """Returns a string of the object"""
        return self.__class__.__name__ + ": " + self.track_number
