from __future__ import annotations

import logging
from typing import Any

from alembic import context
from sqlalchemy import engine_from_config, pool

config = context.config
logger = logging.getLogger("alembic.env")

_SQLALCHEMY_URL_OPT = "sqlalchemy.url"
_configured_url = config.get_main_option(_SQLALCHEMY_URL_OPT)
_flask_configure_args: dict[str, Any] = {}

if _configured_url:
    from arm.db import Base

    target_metadata = Base.metadata
else:
    from flask import current_app

    config.set_main_option(
        _SQLALCHEMY_URL_OPT,
        current_app.config.get("SQLALCHEMY_DATABASE_URI"),
    )
    target_metadata = current_app.extensions["migrate"].db.metadata
    _flask_configure_args = dict(current_app.extensions["migrate"].configure_args)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option(_SQLALCHEMY_URL_OPT)
    render_as_batch = bool(url and url.startswith("sqlite"))
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=render_as_batch,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""

    def process_revision_directives(_context, _revision, directives):
        if getattr(config.cmd_opts, "autogenerate", False):
            script = directives[0]
            if script.upgrade_ops.is_empty():
                directives[:] = []
                logger.info("No changes in schema detected.")

    engine = engine_from_config(
        config.get_section(config.config_ini_section),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    configure_args = dict(_flask_configure_args)
    connection = engine.connect()
    if connection.dialect.name == "sqlite":
        configure_args.setdefault("render_as_batch", True)

    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        process_revision_directives=process_revision_directives,
        **configure_args,
    )

    try:
        with context.begin_transaction():
            context.run_migrations()
    finally:
        connection.close()
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
