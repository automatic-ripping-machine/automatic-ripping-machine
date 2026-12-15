"""Web UI launch command for the ARM CLI."""

from __future__ import annotations

import urllib.parse
import webbrowser

import click


@click.command("web")
@click.option("--host", default="127.0.0.1", show_default=True, help="Interface address to bind the web UI.")
@click.option("--port", default=8080, show_default=True, type=int, help="TCP port for the web UI.")
@click.option("--open", "open_browser", is_flag=True, help="Open the web UI in the default browser.")
def web_cmd(host: str, port: int, open_browser: bool) -> None:
    """Start the ARM Flask web UI on localhost."""
    import arm.runui as runui
    from arm.ui import create_app

    runui.register_signal_handlers()
    flask_app = create_app()
    flask_app.logger.info("Starting ARM-UI on interface address - %s:%s", host, port)
    runui.startup(flask_app)
    if open_browser:
        browser_host = "127.0.0.1" if host == "0.0.0.0" else host
        webbrowser.open(urllib.parse.urlunsplit(("http", f"{browser_host}:{port}", "", "", "")))
    import waitress

    waitress.serve(flask_app, host=host, port=port, threads=40)
