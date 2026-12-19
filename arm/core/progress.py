"""Structured, throttled job progress reporting backed by SQLite WAL."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

import arm.db as arm_db
from arm.models.job import Job


def _clamp_percent(percent: float) -> float:
    """Clamp a progress percentage to the [0.0, 100.0] interval."""
    return round(max(0.0, min(100.0, float(percent))), 2)


class JobProgressReporter:
    """Throttled progress reporter that writes structured state to the ``job`` table."""

    def __init__(
        self,
        job_id: Optional[int],
        min_interval_sec: float = 1.5,
        callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.job_id = job_id
        self.min_interval_sec = float(min_interval_sec)
        self.callback = callback
        self._last_update: Optional[float] = None

    def update(
        self,
        stage: Optional[str] = None,
        percent: Optional[float] = None,
        eta: Optional[str] = None,
        current_track: Optional[str] = None,
        force: bool = False,
    ) -> bool:
        """Persist and/or emit a progress update if the throttle interval has elapsed.

        Returns ``True`` if the update was emitted, ``False`` if throttled.
        """
        now = time.monotonic()
        if not force and self._last_update is not None and (now - self._last_update) < self.min_interval_sec:
            return False

        percent_val = _clamp_percent(percent) if percent is not None else None
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "stage": stage,
            "progress_percent": percent_val,
            "eta": eta,
            "current_track": current_track,
        }

        if self.job_id is not None:
            self._persist_to_db(stage=stage, percent=percent_val, eta=eta, current_track=current_track)

        if self.callback is not None:
            self.callback(payload)

        self._last_update = now
        return True

    def _persist_to_db(
        self,
        stage: Optional[str],
        percent: Optional[float],
        eta: Optional[str],
        current_track: Optional[str],
    ) -> None:
        """Write non-None progress fields onto the matching ``Job`` row in an isolated session."""
        try:
            engine = arm_db.get_engine()
        except RuntimeError:
            return

        try:
            with Session(engine) as session:
                job = session.get(Job, self.job_id)
                if job is None:
                    return
                if stage is not None:
                    job.stage = str(stage)[:63]
                if percent is not None:
                    job.progress_percent = percent
                if eta is not None:
                    job.eta = str(eta)[:64]
                if current_track is not None:
                    job.current_track = str(current_track)[:64]
                session.commit()
        except Exception as exc:  # pragma: no cover - defensive guard for ripper resilience
            logging.debug("Failed to persist job progress for job_id=%s: %s", self.job_id, exc)
