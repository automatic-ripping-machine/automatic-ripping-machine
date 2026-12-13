"""Tests for the ARM UI bind address."""

from arm import runui


def test_docker_binds_to_all_interfaces(monkeypatch):
    monkeypatch.setitem(runui.cfg.arm_config, "WEBSERVER_IP", "192.0.2.10")
    monkeypatch.setattr(runui, "is_docker", lambda: True)

    assert runui.get_host() == "0.0.0.0"


def test_non_docker_preserves_configured_host(monkeypatch):
    monkeypatch.setitem(runui.cfg.arm_config, "WEBSERVER_IP", "192.0.2.10")
    monkeypatch.setattr(runui, "is_docker", lambda: False)

    assert runui.get_host() == "192.0.2.10"
