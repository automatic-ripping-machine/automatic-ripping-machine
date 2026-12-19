# pylint: disable=wrong-import-position
"""Main run page for armui"""
import logging
import os
import sys
import signal

# set the PATH to repo root without leaving arm/ on sys.path[0] (prevents shadowing stdlib modules)
_script_dir = os.path.dirname(os.path.abspath(__file__))
_repo_root = os.path.abspath(os.path.join(_script_dir, ".."))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _script_dir]
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

import arm.config.config as cfg  # noqa E402
import arm.ui.settings.DriveUtils  # noqa E402
import arm.ui.utils  # noqa E402

from arm.ui import app, create_app  # noqa E402

shutdown_requested = False


def startup(flask_app=None):
    """ARM UI Startup check on database config"""
    target_app = flask_app or app
    with target_app.app_context():
        db_update = arm.ui.utils.arm_db_check()
        if db_update["db_current"]:
            arm.ui.utils.arm_db_cfg()
            target_app.logger.info("Updating Optical Drives")
            arm.ui.settings.DriveUtils.drives_update(startup=True)


def handle_shutdown(signum, frame):
    """ARM handle SIGTERM/SIGINT for graceful shutdown"""
    global shutdown_requested
    shutdown_requested = True
    logging.getLogger(__name__).info("Received shutdown signal (%s). Shutting down ARM-UI.", signum)
    sys.exit(0)


def register_signal_handlers():
    """Register SIGTERM/SIGINT handlers when running the standalone Web UI."""
    signal.signal(signal.SIGTERM, handle_shutdown)      # systemd shutdown command
    signal.signal(signal.SIGINT, handle_shutdown)       # keyboard interrupt


def is_docker():
    """
    Test to check if running inside a docker/container
    returns: Boolean
    """
    path = '/proc/self/cgroup'

    if os.path.exists('/.dockerenv'):
        return True

    if os.path.isfile(path):
        with open(path) as f:
            return any('docker' in line for line in f)

    return False


def get_host():
    host = cfg.arm_config.get('WEBSERVER_IP', '')
    if sys.platform == 'darwin' and (not host or host == 'x.x.x.x'):
        return '127.0.0.1'
    if is_docker():
        return '0.0.0.0'
    # Check if auto ip address 'x.x.x.x' - set internal ip from host
    if host == 'x.x.x.x':
        from arm.core.utils import get_local_ip
        host = get_local_ip()
    return host


# Start ARM using waitress, default number of threads is "4", set ARM count to "40"
# Higher thread count to accommodate slow blocking processes when the UI is polling the ripper during ripping
if __name__ == '__main__':
    register_signal_handlers()
    flask_app = create_app()
    host = get_host()
    port = cfg.arm_config['WEBSERVER_PORT']
    flask_app.logger.info("Starting ARM-UI on interface address - %s:%s", host, port)

    # Run ARM Startup
    startup(flask_app)

    from waitress import serve

    try:
        serve(flask_app, host=host, port=port, threads=40)
    except KeyboardInterrupt:
        flask_app.logger.info("Keyboard interrupt received, shutting down ARM-UI.")
    finally:
        flask_app.logger.info("ARM-UI shutdown complete.")
