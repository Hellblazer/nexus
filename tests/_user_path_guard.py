# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Keep every test off the real Windows user PATH (``HKCU\\Environment`` ``Path``).

The one production writer is ``RegistryUserPath.write`` (``nexus._install.userpath_core``), reached through
``ensure_user_path`` / ``remove_user_path`` from ``activate_generation`` and so from ``self_cmd._windows_flip_and_path``
(a flip, a rollback, ``nx self install``, ``nx uninstall``). A test that drives one of those with the default store
rewrites the account's persistent PATH: on 2026-11-04, for about an hour, ``test_installer_rebuild.py``'s rollback
test ran on Windows without ``machine_left_alone`` and left three ``...\\pytest-N\\...\\tools\\current\\bin`` entries
in the real PATH on qwent (labrun-ojd audit, 2026-12-02).

The writers also prepend to the test process's own ``PATH``; each test gets its own ``PATH`` back (nexus-lyfv5:
``test_self_install_bootstrap.py`` left the venv's ``bin`` off the worker's ``PATH``).

Two layers against the persistent write:

1. **The primary protection, per test, on every platform:** ``NX_USER_PATH_STORE`` is set to a file under the
   run's basetemp, so ``default_user_path_store`` returns a ``FileUserPath`` and a child process the test spawns
   inherits it. A test that wants another store sets the variable itself or injects ``store=``; a test that asserts
   the registry class passes an explicit empty environment (``default_user_path_store({})``).
2. **The backstop:** ``winreg.SetValueEx`` is wrapped in the test's own process on Windows. A write of a value named
   ``Path`` (any key, any case), reached by a direct ``RegistryUserPath()``, by a test that ``delenv``s the variable
   or by a ``winreg`` import that bypasses the store, is refused before it reaches the registry and recorded, and
   the test ERRORS at teardown even when the code under test swallowed the refusal (``_put_current_back`` catches
   ``Exception`` by design). Other values pass through. A test that provokes the refusal on purpose calls
   ``user_path_guard.acknowledge()``.

Not covered: a write by ``reg.exe``, ``setx`` or ``ctypes``/``RegSetValueEx`` (none exists in ``src/`` or
``scripts/`` today); a child process that clears ``NX_USER_PATH_STORE`` (it is inherited, not enforced); and any
attempt a test acknowledges. A pytest plugin, registered from ``tests/conftest.py``'s ``pytest_plugins``.
``config.stash[WINREG_OVERRIDE]`` lets a test session install a fake ``winreg`` (``tests/test_user_path_guard.py``
proves the teardown error through a nested session).
"""
from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Callable, Generator
from typing import Any

import pytest

#: The registry value name that holds the user PATH, compared case-insensitively.
GUARDED_VALUE = "path"

#: The env var ``default_user_path_store`` reads (``generation_core.USER_PATH_STORE_ENV``).
STORE_ENV = "NX_USER_PATH_STORE"

#: A ``winreg``-like module to guard instead of the real one: the seam that lets a test session prove the
#: guard off Windows. Unset in the suite itself.
WINREG_OVERRIDE: pytest.StashKey[Any] = pytest.StashKey()


class RealUserPathWriteError(AssertionError):
    """A test tried to write the real user PATH."""


class UserPathWriteGuard:
    """Refuses and records ``SetValueEx`` calls that name the PATH value."""

    def __init__(self) -> None:
        self.attempts: list[str] = []

    def install(self, winreg_module: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        real: Callable[..., Any] = winreg_module.SetValueEx

        def guarded(key: Any, value_name: Any, *args: Any, **kwargs: Any) -> Any:
            if str(value_name).lower() == GUARDED_VALUE:
                shown = args[-1] if args else kwargs.get("value", "")
                self.attempts.append(str(shown))
                raise RealUserPathWriteError(
                    "a test tried to write the real user PATH (winreg.SetValueEx 'Path'); inject a store "
                    "(store=FileUserPath(...) or NX_USER_PATH_STORE) or patch the caller. value: "
                    f"{shown!r}"
                )
            return real(key, value_name, *args, **kwargs)

        monkeypatch.setattr(winreg_module, "SetValueEx", guarded)

    def acknowledge(self) -> list[str]:
        """Take the recorded attempts: for a test that provoked the refusal on purpose."""
        taken, self.attempts = self.attempts, []
        return taken

    def verify(self) -> None:
        if self.attempts:
            raise RealUserPathWriteError(
                f"{len(self.attempts)} attempt(s) to write the real user PATH were refused during this test, "
                f"first value: {self.attempts[0]!r}"
            )


@pytest.fixture(autouse=True)
def user_path_guard(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
) -> Generator[UserPathWriteGuard, None, None]:
    # Per test, not per session: a file named for the test under the run's basetemp (nothing is created until a
    # store writes it, and the test's own tmp_path is untouched: a test that counts its contents still can).
    name = hashlib.sha1(request.node.nodeid.encode()).hexdigest()[:16]
    monkeypatch.setenv(STORE_ENV, str(tmp_path_factory.getbasetemp() / "userpath" / f"{name}.txt"))
    # The same writers prepend to this process's PATH, joined with ``;``, which on POSIX drops the first entry for
    # every later test in the worker. Setting it to itself makes monkeypatch put it back.
    if "PATH" in os.environ:
        monkeypatch.setenv("PATH", os.environ["PATH"])
    guard = UserPathWriteGuard()
    winreg_module = request.config.stash.get(WINREG_OVERRIDE, None)
    if winreg_module is None and sys.platform == "win32":
        import winreg as winreg_module  # noqa: PLC0415 -- exists only on Windows
    if winreg_module is not None:
        guard.install(winreg_module, monkeypatch)
    yield guard
    guard.verify()
