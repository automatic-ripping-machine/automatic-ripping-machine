from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from arm.db import get_db_revision, get_head_revision, run_migrations

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "arm" / "migrations"


def _columns_by_name(db_url: str, table_name: str) -> dict[str, dict]:
    engine = sa.create_engine(db_url)
    try:
        inspector = sa.inspect(engine)
        return {col["name"]: col for col in inspector.get_columns(table_name)}
    finally:
        engine.dispose()


def test_migrations_upgrade_from_empty_sqlite_to_head(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'mig.db'}"
    run_migrations(db_url, MIGRATIONS_DIR)

    head = get_head_revision(MIGRATIONS_DIR)
    assert get_db_revision(db_url) == head
    assert head != "edf2272c0a9d"

    job_cols = _columns_by_name(db_url, "job")
    assert isinstance(job_cols["devpath"]["type"], sa.String)
    assert job_cols["devpath"]["type"].length == 64
    assert isinstance(job_cols["mountpoint"]["type"], sa.String)
    assert job_cols["mountpoint"]["type"].length == 255

    assert isinstance(job_cols["progress_percent"]["type"], sa.Float)
    assert job_cols["progress_percent"]["nullable"] is True
    assert isinstance(job_cols["eta"]["type"], sa.String)
    assert job_cols["eta"]["type"].length == 64
    assert job_cols["eta"]["nullable"] is True
    assert isinstance(job_cols["current_track"]["type"], sa.String)
    assert job_cols["current_track"]["type"].length == 64
    assert job_cols["current_track"]["nullable"] is True

    drives_cols = _columns_by_name(db_url, "system_drives")
    assert isinstance(drives_cols["connection"]["type"], sa.String)
    assert drives_cols["connection"]["type"].length == 32

    sysinfo_cols = _columns_by_name(db_url, "system_info")
    assert isinstance(sysinfo_cols["cpu"]["type"], sa.String)
    assert sysinfo_cols["cpu"]["type"].length == 100


def test_migrations_upgrade_preserves_rows_and_downgrade_reverts(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'mig_roundtrip.db'}"
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "edf2272c0a9d")
    assert get_db_revision(db_url) == "edf2272c0a9d"

    engine = sa.create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO job (job_id, devpath, mountpoint, status) "
                    "VALUES (1, '/dev/sr0', '/mnt/dev/sr0', 'active')"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO system_drives "
                    "(drive_id, name, mount, job_id_current, description, connection) "
                    "VALUES (1, 'sr0', '/dev/sr0', 1, 'Optical Drive', 'SATA')"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO system_info (id, name, cpu, description, mem_total) "
                    "VALUES (1, 'ARM', 'Intel i7', 'Main', 16.0)"
                )
            )
    finally:
        engine.dispose()

    run_migrations(db_url, MIGRATIONS_DIR)
    assert get_db_revision(db_url) == get_head_revision(MIGRATIONS_DIR)

    engine = sa.create_engine(db_url)
    try:
        with engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT devpath, mountpoint, progress_percent, eta, current_track "
                    "FROM job WHERE job_id = 1"
                )
            ).one()
            assert row == ("/dev/sr0", "/mnt/dev/sr0", None, None, None)

            drive_conn = conn.execute(
                sa.text("SELECT connection FROM system_drives WHERE drive_id = 1")
            ).scalar_one()
            assert drive_conn == "SATA"

            cpu = conn.execute(
                sa.text("SELECT cpu FROM system_info WHERE id = 1")
            ).scalar_one()
            assert cpu == "Intel i7"
    finally:
        engine.dispose()

    command.downgrade(cfg, "edf2272c0a9d")
    assert get_db_revision(db_url) == "edf2272c0a9d"

    job_cols = _columns_by_name(db_url, "job")
    assert job_cols["devpath"]["type"].length == 15
    assert job_cols["mountpoint"]["type"].length == 20
    assert "progress_percent" not in job_cols
    assert "eta" not in job_cols
    assert "current_track" not in job_cols

    drives_cols = _columns_by_name(db_url, "system_drives")
    assert drives_cols["connection"]["type"].length == 5

    sysinfo_cols = _columns_by_name(db_url, "system_info")
    assert sysinfo_cols["cpu"]["type"].length == 100
