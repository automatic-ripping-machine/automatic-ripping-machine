"""Root Click CLI entrypoint for Automatic Ripping Machine."""

from __future__ import annotations

import click

from arm.cli.commands_drives import drives_cmd, eject_cmd
from arm.cli.commands_jobs import abandon_cmd, jobs_cmd, logs_cmd
from arm.cli.commands_rip import rip_cmd
from arm.cli.commands_service import service_group
from arm.cli.commands_setup import config_group, doctor_cmd, init_cmd
from arm.cli.commands_watch import watch_cmd
from arm.cli.commands_web import web_cmd


@click.group(help="Automatic Ripping Machine (ARM) command-line interface.")
def cli() -> None:
    """Root command group for ARM."""


cli.add_command(init_cmd)
cli.add_command(doctor_cmd)
cli.add_command(config_group)
cli.add_command(drives_cmd)
cli.add_command(eject_cmd)
cli.add_command(rip_cmd)
cli.add_command(jobs_cmd)
cli.add_command(logs_cmd)
cli.add_command(abandon_cmd)
cli.add_command(watch_cmd)
cli.add_command(web_cmd)
cli.add_command(service_group)


if __name__ == "__main__":
    cli()
