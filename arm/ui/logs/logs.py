"""
ARM route blueprint for log pages
Covers
- logs [GET]
- listlogs [GET]
- logreader [GET]
"""

import os
from pathlib import Path
from flask_login import LoginManager, login_required  # noqa: F401
from flask import render_template, request, Blueprint, send_from_directory, session
from werkzeug.routing import ValidationError

import arm.ui.utils as ui_utils
from arm.ui import app
import arm.config.config as cfg

route_logs = Blueprint('route_logs', __name__,
                       template_folder='templates',
                       static_folder='../static')


@route_logs.route('/logs')
@login_required
def logs():
    """
    This is the main page for viewing a logfile

    this holds the XHR request that sends to other routes for the data
    """
    mode = request.args['mode']
    logfile = request.args['logfile']
    session["page_title"] = "Logs"

    return render_template('logview.html', file=logfile, mode=mode)


@route_logs.route('/listlogs', defaults={'path': ''})
@login_required
def listlogs(path):
    """
    The 'View logs' page - show a list of logfiles in the log folder with creation time and size
    Gives the user links to tail/arm/Full/download
    """
    base_path = cfg.arm_config['LOGPATH']
    full_path = os.path.join(base_path, path)
    session["page_title"] = "Logs"

    # Deal with bad data
    if not os.path.exists(full_path):
        raise ValidationError

    # Get all files in directory
    files = ui_utils.get_info(full_path)
    return render_template('logfiles.html', files=files, date_format=cfg.arm_config['DATE_FORMAT'])


@route_logs.route('/logreader')
@login_required
def logreader():
    """
    The default logreader output function

    This will display or allow downloading the requested logfile
    This is where the XHR requests are sent when viewing /logs?=logfile
    """
    log_path = cfg.arm_config['LOGPATH']
    mode = request.args.get('mode')
    session["page_title"] = "Logs"

    # We should use the job id and not get the raw logfile from the user
    # Maybe search database and see if we can match the logname with a previous rip ?
    logfile = request.args.get('logfile')
    if not logfile:
        raise ValidationError("logfile parameter is required")
    # Read only a file that resolves inside LOGPATH before checking existence,
    # then one bounded read per poll; the page asks again from X-Log-Offset (#1561, #1631).
    log_root = os.path.realpath(log_path)
    full_path = os.path.join(log_root, logfile)
    real_path = os.path.realpath(full_path)
    if not real_path.startswith(log_root + os.sep):
        raise ValidationError("logfile is outside the log folder")
    ui_utils.validate_logfile(logfile, mode, Path(real_path))

    if mode == "download":
        return send_from_directory(log_root, os.path.relpath(real_path, log_root), as_attachment=True)
    if mode not in ("armcat", "full"):
        # No mode - error out
        raise ValidationError
    try:
        offset = max(0, int(request.args.get('offset', 0)))
    except ValueError:
        offset = 0
    if mode == "armcat":
        # Compatibility snapshot for direct callers. The page polls raw bytes and
        # buffers lines in the browser, so partial and oversized lines cannot stall it.
        end = os.path.getsize(real_path)
        response = app.response_class(ui_utils.generate_arm_cat(real_path, offset, end), mimetype='text/plain')
        response.headers["X-Log-Offset"] = str(end)
    else:
        data, start, next_offset, file_id = ui_utils.read_log_data(
            real_path, offset, file_id=request.args.get("file_id"))
        response = app.response_class(data, mimetype='text/plain')
        response.headers["X-Log-Start"] = str(start)
        response.headers["X-Log-Offset"] = str(next_offset)
        response.headers["X-Log-Id"] = file_id
    response.headers["Cache-Control"] = "no-store"
    return response
