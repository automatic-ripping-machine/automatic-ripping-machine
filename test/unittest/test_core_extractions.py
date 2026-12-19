"""Tests for arm.core extractions and stdlib networking (no Flask/arm.ui dependency)."""
from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path


def test_core_metadata_and_ip_import_without_flask():
    from arm.core import constants, metadata, utils

    ip = utils.get_local_ip()
    assert isinstance(ip, str)
    assert len(ip) > 0
    assert hasattr(metadata, "tmdb_search")
    assert hasattr(constants, "NOTIFY_TITLE")
    assert hasattr(metadata, "call_omdb_api")


def test_core_modules_do_not_import_flask_or_arm_ui(monkeypatch):
    for mod_name in list(sys.modules):
        if mod_name == "arm.core" or mod_name.startswith("arm.core."):
            monkeypatch.delitem(sys.modules, mod_name, raising=False)
    monkeypatch.setitem(sys.modules, "flask", None)
    monkeypatch.setitem(sys.modules, "arm.ui", None)

    from arm.core import constants, metadata, utils

    assert hasattr(constants, "NOTIFY_TITLE")
    assert hasattr(metadata, "tmdb_search")
    assert hasattr(utils, "get_local_ip")


def test_get_local_ip_fallback_on_oserror(monkeypatch):
    from arm.core import utils

    class FailingSocket:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def connect(self, addr):
            raise OSError("network unreachable")

    monkeypatch.setattr(socket, "socket", FailingSocket)
    assert utils.get_local_ip() == "127.0.0.1"


def test_clean_for_filename():
    from arm.core import utils

    assert utils.clean_for_filename("Movie: The Sequel [2024] & More") == "Movie--The-Sequel-and-More"
    assert utils.clean_for_filename("  Simple Title  ") == "-Simple-Title-"


def test_terminate_process_tree_handles_none_and_missing_pid():
    from arm.core import utils

    utils.terminate_process_tree(None)
    utils.terminate_process_tree(99999999)


def test_ui_shims_reexport_core():
    from arm.core import constants as core_constants
    from arm.core import metadata as core_metadata

    repo_root = Path(__file__).resolve().parents[2]
    for name, path, checks in [
        (
            "_shim_ui_constants",
            repo_root / "arm" / "ui" / "constants.py",
            lambda mod: mod.NOTIFY_TITLE == core_constants.NOTIFY_TITLE,
        ),
        (
            "_shim_ui_metadata",
            repo_root / "arm" / "ui" / "metadata.py",
            lambda mod: (
                mod.tmdb_search is core_metadata.tmdb_search
                and mod.call_omdb_api is core_metadata.call_omdb_api
            ),
        ),
    ]:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert checks(mod)
