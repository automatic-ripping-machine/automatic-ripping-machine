"""Optical drive inspection and tray control commands for the ARM CLI."""

from __future__ import annotations

import json
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from arm.core.service import ArmService


def _format_capabilities(drive: dict[str, Any]) -> str:
    caps = [
        label
        for key, label in (("read_cd", "CD"), ("read_dvd", "DVD"), ("read_bd", "BD"))
        if drive.get(key)
    ]
    return "/".join(caps) or "-"


def _format_drive_status(drive: dict[str, Any]) -> str:
    if drive.get("stale"):
        return "stale"
    if drive.get("processing"):
        job_id = drive.get("job_id_current")
        return f"ripping (job {job_id})" if job_id is not None else "ripping"
    return "idle"


@click.command("drives")
@click.option("--scan", is_flag=True, help="Probe hardware for optical drives before listing.")
@click.option("--json", "as_json", is_flag=True, help="Output drive list as JSON.")
def drives_cmd(scan: bool, as_json: bool) -> None:
    """List known optical drives (or scan hardware with --scan)."""
    svc = ArmService()
    drives = svc.scan_drives() if scan else svc.list_drives()
    if as_json:
        click.echo(json.dumps(drives, indent=2))
        return

    if not drives:
        click.echo("No optical drives found. Run 'arm drives --scan' to probe attached drives.")
        return

    console = Console()
    table = Table(title="Optical Drives")
    table.add_column("ID", justify="right")
    table.add_column("Device")
    table.add_column("Hardware")
    table.add_column("Caps")
    table.add_column("Tray")
    table.add_column("Status")

    for drive in drives:
        hardware = " ".join(part for part in (drive.get("maker"), drive.get("model")) if part) or drive.get("name", "")
        tray = "-" if drive.get("tray_status") is None else str(drive["tray_status"])
        table.add_row(
            str(drive.get("drive_id", "")),
            str(drive.get("mount") or drive.get("devpath") or ""),
            str(hardware),
            _format_capabilities(drive),
            tray,
            _format_drive_status(drive),
        )
    console.print(table)


@click.command("eject")
@click.argument("drive", required=False, default=None)
@click.option("--close", "close_tray", is_flag=True, help="Close the optical drive tray.")
@click.option("--toggle", "toggle_tray", is_flag=True, help="Toggle the optical drive tray.")
def eject_cmd(drive: str | None, close_tray: bool, toggle_tray: bool) -> None:
    """Eject, close, or toggle an optical drive tray."""
    if close_tray and toggle_tray:
        raise click.UsageError("Cannot specify both --close and --toggle.")

    mode = "close" if close_tray else ("toggle" if toggle_tray else "eject")
    svc = ArmService()
    target: str | int

    if drive is not None:
        target = drive
    else:
        available = [d for d in svc.list_drives() if not d.get("stale")]
        if not available:
            raise click.ClickException("No optical drives found. Specify a drive or run 'arm drives --scan'.")
        if len(available) > 1:
            raise click.ClickException("Multiple optical drives found. Specify a drive ID or device path.")
        target = available[0]["drive_id"]

    if not svc.eject_drive(target, mode=mode):
        raise click.ClickException(f"Failed to {mode} drive {target}.")
    click.echo(f"Drive {target}: {mode} succeeded.")
