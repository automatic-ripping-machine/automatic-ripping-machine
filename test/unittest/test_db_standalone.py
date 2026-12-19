from __future__ import annotations

import threading
from pathlib import Path

import pytest
from sqlalchemy import Column, Integer, String, text

from arm.db import Base

REPO_ROOT = Path(__file__).resolve().parents[2]


class _SampleItem(Base):
    __tablename__ = "sample_items_test"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False)


def test_arm_package_lazy_import_and_unknown_attr():
    import arm
    import arm.db as db_mod

    assert arm.db is db_mod
    with pytest.raises(AttributeError):
        _ = arm.nonexistent_submodule_xyz


def test_init_db_enables_sqlite_wal_and_concurrent_access(tmp_path):
    from arm.db import get_session, init_db, session_scope

    db_path = tmp_path / "arm.db"
    engine = init_db(f"sqlite:///{db_path}")
    with engine.connect() as conn:
        mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
        busy_timeout = conn.execute(text("PRAGMA busy_timeout;")).scalar()
        foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar()
    assert mode.lower() == "wal"
    assert busy_timeout == 5000
    assert foreign_keys == 1

    with session_scope() as session:
        assert session is get_session()()


def test_get_engine_and_session_before_init_raise(monkeypatch):
    import arm.db as db_mod

    monkeypatch.setattr(db_mod, "_engine", None)
    monkeypatch.setattr(db_mod, "_session_factory", None)

    with pytest.raises(RuntimeError):
        db_mod.get_engine()
    with pytest.raises(RuntimeError):
        db_mod.get_session()


def test_session_scope_commits_and_rolls_back(tmp_path):
    from arm.db import init_db, session_scope

    db_path = tmp_path / "arm_scope.db"
    engine = init_db(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine, tables=[_SampleItem.__table__])

    with session_scope() as session:
        session.add(_SampleItem(name="persisted"))

    def _failing_tx():
        with session_scope() as session:
            session.add(_SampleItem(name="rolled_back"))
            raise ValueError("boom")

    with pytest.raises(ValueError):
        _failing_tx()

    with session_scope() as session:
        names = [row.name for row in session.query(_SampleItem).all()]
    assert names == ["persisted"]


def test_concurrent_sqlite_wal_writes(tmp_path):
    from arm.db import init_db, session_scope

    db_path = tmp_path / "arm_concurrent.db"
    engine = init_db(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine, tables=[_SampleItem.__table__])

    errors = []

    def worker(idx: int) -> None:
        try:
            with session_scope() as session:
                session.add(_SampleItem(name=f"worker-{idx}"))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    with session_scope() as session:
        count = session.query(_SampleItem).count()
    assert count == 6


def test_run_migrations_and_revision_helpers_flask_free(tmp_path):
    from arm.db import get_db_revision, get_head_revision, run_migrations

    migrations_dir = REPO_ROOT / "arm" / "migrations"
    db_path = tmp_path / "migrated.db"
    db_url = f"sqlite:///{db_path}"

    head = get_head_revision(migrations_dir)
    assert head is not None
    assert get_db_revision(db_url) is None

    run_migrations(db_url, migrations_dir)

    assert get_db_revision(db_url) == head


def test_delete_job_with_config_and_track_under_foreign_keys(tmp_path):
    from arm.db import Base, init_db, session_scope
    from arm.models import Config, Job, Track

    db_path = tmp_path / "fk_delete.db"
    engine = init_db(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)

    with session_scope() as session:
        job = Job(devpath="/dev/sr0")
        job.parse_udev = lambda: None
        session.add(job)
        session.flush()
        session.add(Config({"MINLENGTH": "600"}, job_id=job.job_id))
        session.add(
            Track(
                job_id=job.job_id,
                track_number="0",
                length=120,
                aspect_ratio="16:9",
                fps=23.976,
                main_feature=True,
                source="makemkv",
                basename="t0",
                filename="t0.mkv",
            )
        )
        jid = job.job_id

    with session_scope() as session:
        session.query(Track).filter_by(job_id=jid).delete()
        session.query(Config).filter_by(job_id=jid).delete()
        session.query(Job).filter_by(job_id=jid).delete()

    with session_scope() as session:
        assert session.query(Job).filter_by(job_id=jid).count() == 0
