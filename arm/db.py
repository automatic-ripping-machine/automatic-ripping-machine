from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, declarative_base, scoped_session, sessionmaker

Base = declarative_base()

_engine: Engine | None = None
_session_factory: scoped_session | None = None
_standalone_session_factory: scoped_session | None = None


def _remove_session_factory(factory: scoped_session | None) -> None:
    """Safely remove a scoped_session registry, ignoring missing Flask app context."""
    if factory is None:
        return
    try:
        factory.remove()
    except RuntimeError:
        # Flask-SQLAlchemy's scoped_session raises outside an app context
        pass


def _session_factory_has_context(factory: scoped_session) -> bool:
    """Return False if ``factory``'s scopefunc raises RuntimeError outside an app context."""
    scopefunc = getattr(getattr(factory, "registry", None), "scopefunc", None)
    if callable(scopefunc):
        try:
            scopefunc()
        except RuntimeError:
            return False
    return True


def bind_flask_engine(engine: Engine, flask_session: scoped_session) -> None:
    """Bind Flask-SQLAlchemy's engine/session while keeping a standalone fallback session."""
    global _engine, _session_factory, _standalone_session_factory

    _remove_session_factory(_standalone_session_factory)
    if _session_factory is not None and _session_factory is not flask_session:
        _remove_session_factory(_session_factory)
    if _engine is not None and _engine is not engine:
        _engine.dispose()

    _engine = engine
    _standalone_session_factory = scoped_session(sessionmaker(bind=engine, autoflush=False))
    _session_factory = flask_session


def _attach_sqlite_pragmas(engine: Engine) -> None:
    """Configure SQLite WAL mode, busy timeout, and foreign keys on connect."""

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        has_ac = hasattr(dbapi_connection, "autocommit")
        prev_ac = getattr(dbapi_connection, "autocommit", None)
        if has_ac:
            dbapi_connection.autocommit = True
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.execute("PRAGMA foreign_keys=ON;")
        finally:
            cursor.close()
            if has_ac:
                dbapi_connection.autocommit = prev_ac


def init_db(db_url: str) -> Engine:
    """Initialize the module-level SQLAlchemy engine and scoped session factory."""
    global _engine, _session_factory, _standalone_session_factory

    _remove_session_factory(_standalone_session_factory)
    _remove_session_factory(_session_factory)
    if _engine is not None:
        _engine.dispose()

    is_sqlite = db_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(db_url, connect_args=connect_args)
    if is_sqlite:
        _attach_sqlite_pragmas(engine)

    _engine = engine
    _session_factory = scoped_session(sessionmaker(bind=engine, autoflush=False))
    _standalone_session_factory = _session_factory
    return engine


def get_engine() -> Engine:
    """Return the initialized SQLAlchemy engine."""
    if _engine is None:
        raise RuntimeError("Database not initialized. Call init_db() first.")
    return _engine


def get_session() -> scoped_session:
    """Return the initialized SQLAlchemy scoped_session registry."""
    if _session_factory is None:
        raise RuntimeError("Database not initialized. Call init_db() first.")
    if (
        _standalone_session_factory is not None
        and _session_factory is not _standalone_session_factory
        and not _session_factory_has_context(_session_factory)
    ):
        return _standalone_session_factory
    return _session_factory


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a transactional scope around a series of operations."""
    factory = get_session()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        if factory is _standalone_session_factory:
            factory.remove()


def run_migrations(db_url: str, migrations_dir: str | Path) -> None:
    """Upgrade the target database to Alembic head without requiring Flask."""
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    command.upgrade(cfg, "head")


def get_db_revision(db_url: str) -> str | None:
    """Return the current Alembic revision applied to the target database."""
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


def get_head_revision(migrations_dir: str | Path) -> str | None:
    """Return the head Alembic revision from the migrations directory."""
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    script = ScriptDirectory.from_config(cfg)
    return script.get_current_head()
