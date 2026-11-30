# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tests._platform.scrubbed_env``: the minimal child environment a test hands to bash and WSL.

WSL's ``bash.exe`` fails with ``Bash/Service/0x8007072c`` when its environment has no
``SystemRoot`` (labrun reproduced it on qwent), so a hand-built ``{"PATH": ..., "HOME": ...}``
cannot start bash on Windows. The helper carries the Windows-only variables and leaves a
POSIX environment exactly as given.
"""
from __future__ import annotations

import pytest

from tests import _platform


def test_posix_gets_exactly_the_given_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")

    assert _platform.scrubbed_env(PATH="/usr/bin", HOME="/h") == {"PATH": "/usr/bin", "HOME": "/h"}


def test_windows_carries_systemroot_systemdrive_and_comspec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")

    got = _platform.scrubbed_env(PATH="p", HOME="h")

    assert got == {
        "PATH": "p", "HOME": "h",
        "SYSTEMROOT": r"C:\Windows", "SYSTEMDRIVE": "C:", "COMSPEC": r"C:\Windows\System32\cmd.exe",
    }


def test_windows_keeps_a_value_the_caller_gave_and_invents_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.delenv("SYSTEMDRIVE", raising=False)
    monkeypatch.delenv("COMSPEC", raising=False)

    got = _platform.scrubbed_env(SYSTEMROOT=r"D:\Win", PATH="p")

    assert got == {"SYSTEMROOT": r"D:\Win", "PATH": "p"}
