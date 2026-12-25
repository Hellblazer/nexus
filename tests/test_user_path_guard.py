# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The user-PATH write guard (tests/_user_path_guard.py): a test that writes the real Windows
user PATH fails, even when the code under test swallows the refusal. Labrun-ojd audit 2026-12-02:
three leaked pytest tools\\current\\bin entries in the real HKCU Path on qwent."""
from __future__ import annotations

import os
import sys
import types

import pytest

from nexus._install import generation_core as gen_core
from nexus._install import userpath_core
from tests._user_path_guard import RealUserPathWriteError, UserPathWriteGuard


def _fake_winreg() -> types.ModuleType:
    mod = types.ModuleType("winreg")
    mod.written = []  # type: ignore[attr-defined]
    mod.SetValueEx = lambda key, name, reserved, kind, value: mod.written.append((name, value))  # type: ignore[attr-defined]
    return mod


@pytest.mark.parametrize("name", ["Path", "PATH", "path"])
def test_a_path_write_is_refused_before_it_reaches_the_registry_and_fails_the_test_at_teardown(
    monkeypatch, name,
) -> None:
    winreg = _fake_winreg()
    guard = UserPathWriteGuard()
    guard.install(winreg, monkeypatch)
    with pytest.raises(RealUserPathWriteError, match="real user PATH"):
        winreg.SetValueEx(object(), name, 0, 2, r"C:\leak\bin")
    assert winreg.written == [], "the write never reached the registry"
    # A caller that catches Exception (as _put_current_back does) cannot hide it from the test.
    with pytest.raises(RealUserPathWriteError, match="1 attempt"):
        guard.verify()
    assert guard.acknowledge() == [r"C:\leak\bin"]
    guard.verify()


def test_other_registry_values_pass_through(monkeypatch) -> None:
    winreg = _fake_winreg()
    guard = UserPathWriteGuard()
    guard.install(winreg, monkeypatch)
    winreg.SetValueEx(object(), "TEMP", 0, 1, "x")
    assert winreg.written == [("TEMP", "x")]
    guard.verify()


@pytest.mark.skipif(sys.platform != "win32", reason="the registry store exists only on Windows")
def test_the_live_guard_refuses_the_registry_store_on_windows(user_path_guard) -> None:
    """The autouse fixture is armed in every test: the real store's write is refused."""
    with pytest.raises(RealUserPathWriteError):
        userpath_core.RegistryUserPath().write(r"C:\leak\bin", userpath_core.REG_EXPAND_SZ)
    assert user_path_guard.acknowledge() == [r"C:\leak\bin"]


def test_an_ordinary_test_gets_a_file_store_not_the_registry() -> None:
    """The primary protection: the default store is a FileUserPath on every platform, so a flip or a rollback
    that takes the default store writes a file, never HKCU."""
    store = gen_core.default_user_path_store()
    assert isinstance(store, gen_core.FileUserPath)
    assert os.environ["NX_USER_PATH_STORE"] == str(store.path)
    assert not isinstance(store, gen_core.RegistryUserPath)
    store.write(r"C:\somewhere\bin", userpath_core.REG_EXPAND_SZ)
    assert store.read() == (r"C:\somewhere\bin", userpath_core.REG_EXPAND_SZ)


def test_the_store_file_is_named_per_test_and_not_yet_created() -> None:
    first = os.environ["NX_USER_PATH_STORE"]
    assert first.endswith(".txt") and not os.path.exists(first)


_FAKE_WINREG_CONFTEST = '''
import types

import pytest

from tests import _user_path_guard as g


def pytest_configure(config):
    fake = types.ModuleType("winreg")
    fake.written = []
    fake.SetValueEx = lambda key, name, reserved, kind, value: fake.written.append((name, value))
    config.stash[g.WINREG_OVERRIDE] = fake
    config._fake_winreg = fake
'''


def test_a_refused_write_that_the_code_under_test_swallows_still_errors_the_test_at_teardown(pytester) -> None:
    pytester.makeconftest(
        'pytest_plugins = ["tests._user_path_guard"]\n' + _FAKE_WINREG_CONFTEST
    )
    pytester.makepyfile(
        test_swallow='''
def test_swallows(request):
    fake = request.config._fake_winreg
    try:
        fake.SetValueEx(object(), "Path", 0, 2, r"C:\\leak\\bin")
    except Exception:  # the code under test catches everything, as _put_current_back does
        pass
    assert fake.written == []


def test_innocent(request):
    request.config._fake_winreg.SetValueEx(object(), "TEMP", 0, 1, "x")
'''
    )
    result = pytester.runpytest_inprocess("-p", "no:randomly", "-p", "no:cacheprovider", "-q")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*attempt(s) to write the real user PATH were refused*"])


def test_a_test_that_promotes_a_user_path_entry_leaves_the_next_test_its_own_path(pytester) -> None:
    """``ensure_user_path`` also prepends to the process PATH, joined with ``;``. A test that drove it on POSIX left
    ``<tmp>/bin;<first entry>`` behind, which loses the first entry (the venv's ``bin``) for the rest of the
    worker: ``nx-hook`` was then not found by ``test_hook_launcher_uv`` (nexus-lyfv5)."""
    pytester.makeconftest('pytest_plugins = ["tests._user_path_guard"]\n')
    pytester.makepyfile(
        test_promote='''
import os

from nexus._install import generation_core as gen_core

BEFORE = []


def test_promotes(tmp_path):
    BEFORE.append(os.environ["PATH"])
    result = gen_core.ensure_user_path(tmp_path / "bin", uv_bin=tmp_path / "uv")
    assert result.process_changed and os.environ["PATH"] != BEFORE[0]


def test_the_next_one():
    assert os.environ["PATH"] == BEFORE[0]
'''
    )
    result = pytester.runpytest_inprocess("-p", "no:randomly", "-p", "no:cacheprovider", "-q")
    result.assert_outcomes(passed=2)
