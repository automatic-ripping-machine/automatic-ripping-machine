"""Main arm ui file"""
from __future__ import annotations

import logging
from logging.config import dictConfig
import os
from pathlib import Path
import secrets
import sys  # noqa: F401
from getpass import getpass  # noqa: F401

import bcrypt  # noqa: F401
from flask import Flask, current_app, has_app_context  # noqa: F401
from flask.logging import default_handler  # noqa: F401
from flask_cors import CORS
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from werkzeug.local import LocalProxy

import arm.config.config as cfg
import arm.db as arm_db
from arm.db import Base
from arm.models import _QueryProperty


class _ArmSQLAlchemy(SQLAlchemy):
    """SQLAlchemy extension that falls back to arm.db's standalone session outside app context."""

    _session_override = None

    @property
    def session(self):
        if self._session_override is not None:
            return self._session_override
        if not has_app_context():
            if arm_db._standalone_session_factory is not None:
                return arm_db._standalone_session_factory
            if arm_db._session_factory is not None and arm_db._session_factory is not self._fsa_session:
                return arm_db._session_factory
        return self._fsa_session

    @session.setter
    def session(self, value) -> None:
        if hasattr(self, "_fsa_session"):
            self._session_override = value
        else:
            self._fsa_session = value

    @session.deleter
    def session(self) -> None:
        self._session_override = None


csrf = CSRFProtect()
login_manager = LoginManager()
db = _ArmSQLAlchemy(model_class=Base)
Base.query = _QueryProperty()
migrate = Migrate()

_app: Flask | None = None


def create_app(config_path: str | Path | None = None) -> Flask:
    """Create, configure, and return the ARM Flask application."""
    global _app

    if config_path is not None:
        os.environ["ARM_CONFIG_FILE"] = str(config_path)

    from arm.ripper.logger import short_format

    dictConfig({
        'version': 1,
        'formatters': {'default': {
            'format': short_format,
            'datefmt': cfg.arm_config["DATE_FORMAT"],
        }},
        'handlers': {
            'wsgi': {
                'class': 'logging.StreamHandler',
                'stream': 'ext://flask.logging.wsgi_errors_stream',
                'formatter': 'default',
            },
            "console": {"class": "logging.StreamHandler"},
            "null": {"class": "logging.NullHandler"},
        },
        'root': {
            'level': cfg.arm_config["LOGLEVEL"],
            'handlers': ['wsgi'],
        },
    })

    flask_app = Flask(__name__)
    _app = flask_app

    sqlitefile = 'sqlite:///' + cfg.arm_config['DBFILE']

    csrf.init_app(flask_app)
    ws_port = cfg.arm_config.get("WEBSERVER_PORT") or 8080
    cors_origins = cfg.arm_config.get("CORS_ORIGINS") or [
        f"http://127.0.0.1:{ws_port}",
        f"http://localhost:{ws_port}",
    ]
    CORS(flask_app, resources={r"/*": {"origins": cors_origins}})
    login_manager.init_app(flask_app)

    flask_app.config['SQLALCHEMY_DATABASE_URI'] = sqlitefile
    flask_app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    flask_app.config['SECRET_KEY'] = os.environ.get("ARM_SECRET_KEY") or secrets.token_hex(32)
    flask_app.config['LOGIN_DISABLED'] = cfg.arm_config['DISABLE_LOGIN']
    flask_app.logger.debug(f"Disable Login: {cfg.arm_config['DISABLE_LOGIN']}")
    os.environ.setdefault("WERKZEUG_DEBUG_PIN", secrets.token_hex(6))

    db.init_app(flask_app)
    migrate.init_app(flask_app, db)

    with flask_app.app_context():
        if sqlitefile.startswith("sqlite"):
            arm_db._attach_sqlite_pragmas(db.engine)
        arm_db.bind_flask_engine(db.engine, db.session)

    # Register route blueprints post-database declaration to avoid circular loops
    from arm.ui.settings.settings import route_settings
    from arm.ui.logs.logs import route_logs
    from arm.ui.auth.auth import route_auth
    from arm.ui.database.database import route_database
    from arm.ui.history.history import route_history
    from arm.ui.jobs.jobs import route_jobs
    from arm.ui.sendmovies.sendmovies import route_sendmovies
    from arm.ui.notifications.notifications import route_notifications
    from arm.ui.routes import register_routes

    flask_app.register_blueprint(route_settings)
    flask_app.register_blueprint(route_logs)
    flask_app.register_blueprint(route_auth)
    flask_app.register_blueprint(route_database)
    flask_app.register_blueprint(route_history)
    flask_app.register_blueprint(route_jobs)
    flask_app.register_blueprint(route_sendmovies)
    flask_app.register_blueprint(route_notifications)
    register_routes(flask_app)

    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    return flask_app


def _get_app() -> Flask:
    """Return the active Flask app, creating it lazily on first access."""
    if _app is None:
        return create_app()
    return _app


app = LocalProxy(_get_app)
