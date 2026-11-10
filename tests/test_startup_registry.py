"""Tests for the real autostart backend's Run value name selection.

The behaviors around a value (read/write/delete against winreg) run on
Windows only and are covered by the opt-in windows_integration module;
these asserts pin the construction policy the flavor scoping rides on:
the value name comes from config (AUTOSTART_RUN_VALUE_NAME) resolved at
construction time, and an explicit name still wins.
"""
from config import APP_CONFIG
from utils.startup_registry import StartupRegistry


def test_default_value_name_is_the_flavor_scoped_one():
    # A dev/CI run is the installed flavor: the plain app name the
    # installed copies have always registered under.
    assert APP_CONFIG.AUTOSTART_RUN_VALUE_NAME == APP_CONFIG.APP_NAME
    assert StartupRegistry().value_name == APP_CONFIG.AUTOSTART_RUN_VALUE_NAME


def test_portable_verdict_drives_a_later_construction(monkeypatch):
    """The default is read at construction, not captured at import: flipping
    the flavor-driven name in config reaches any backend built afterwards."""
    monkeypatch.setattr(APP_CONFIG, "AUTOSTART_RUN_VALUE_NAME", "ShamsiTray Portable")
    assert StartupRegistry().value_name == "ShamsiTray Portable"


def test_explicit_value_name_wins_over_the_flavor(monkeypatch):
    monkeypatch.setattr(APP_CONFIG, "AUTOSTART_RUN_VALUE_NAME", "ShamsiTray Portable")
    assert StartupRegistry(value_name="ShamsiTray").value_name == "ShamsiTray"
