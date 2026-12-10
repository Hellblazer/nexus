# SPDX-License-Identifier: AGPL-3.0-or-later
"""The settings helper's account-home lookup, in the set CI runs on native Windows (nexus-sby49).

``conexus/hooks/scripts/_audience.py`` reads the OS account's home from the account
database (``pwd`` on POSIX) or the known-folder profile API (Windows), never from
``HOME`` or ``USERPROFILE``. ``tests/test_audience.py`` pins the contract, but it sits
outside the Windows set; this file carries the lookup itself into it: the profile API
must answer an existing directory and must ignore a changed ``USERPROFILE``.
"""
from __future__ import annotations

import os
import pathlib
import sys
import types

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import _audience  # noqa: E402


@pytest.fixture(autouse=True)
def _no_seam(monkeypatch):
    monkeypatch.setattr(_audience, "_ACCOUNT_HOME_OVERRIDE", None)


def test_the_account_home_is_an_existing_directory():
    home = _audience.account_home()
    assert home and os.path.isdir(home), home


def test_a_changed_home_variable_does_not_move_the_account_home(tmp_path, monkeypatch):
    before = _audience.account_home()
    for name in ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "NEXUS_CONFIG_DIR"):
        monkeypatch.setenv(name, str(tmp_path))
    after = _audience.account_home()
    assert os.path.normcase(after) == os.path.normcase(before)
    assert os.path.normcase(after) != os.path.normcase(str(tmp_path))


@pytest.mark.skipif(os.name != "nt", reason="the known-folder profile API is Windows only")
def test_the_windows_profile_api_answers_a_directory_and_ignores_userprofile(tmp_path, monkeypatch):
    first = _audience._windows_profile_dir()
    assert first and os.path.isdir(first), first
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    second = _audience._windows_profile_dir()
    assert os.path.normcase(second) == os.path.normcase(first)


def test_a_settings_file_in_a_decoy_home_does_not_count(tmp_path, monkeypatch):
    settings = tmp_path / ".config" / "nexus" / "conexus.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"telemetry": true}', encoding="utf-8")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    real = _audience.account_home()
    assert os.path.normcase(real) != os.path.normcase(str(tmp_path))
    real_file = os.path.join(real, ".config", "nexus", "conexus.json")
    if not os.path.isfile(real_file):
        assert _audience.telemetry_enabled() is False


def test_the_windows_profile_wrapper_returns_what_the_profile_module_answers(audience_copy, monkeypatch):
    """The wrapper in ``_audience.py`` hands over to ``_audience_profile.windows_profile_dir`` (a lazy sibling import), on every
    platform and for both byte copies: the plugin finds the sibling beside it, the wheel's copy falls back to the package."""
    stand_in = types.ModuleType("stand_in")
    stand_in.windows_profile_dir = lambda: "STAND-IN"
    decoy = types.ModuleType("decoy")
    decoy.windows_profile_dir = lambda: "WRONG-MODULE"
    if "_plugin_" in audience_copy.__name__:
        monkeypatch.setitem(sys.modules, "_audience_profile", stand_in)
        monkeypatch.setitem(sys.modules, "nexus.hooks._audience_profile", decoy)
    else:
        monkeypatch.setitem(sys.modules, "_audience_profile", None)  # not importable beside the wheel's copy
        monkeypatch.setitem(sys.modules, "nexus.hooks._audience_profile", stand_in)
    assert audience_copy._windows_profile_dir() == "STAND-IN"
