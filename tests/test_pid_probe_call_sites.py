# SPDX-License-Identifier: AGPL-3.0-or-later
"""The liveness probes in ``tests/`` and ``scripts/`` that ``os.kill(pid, 0)`` used to serve.

On Windows ``os.kill(pid, 0)`` is not a probe: CPython sends ``CTRL_C_EVENT`` to the target's
console process group, and a dead pid raises ``OSError`` (WinError 87), not
``ProcessLookupError``. ``tests/_suite_lease._pid_alive`` read a dead holder (pid from
2026-11-01) as alive on qwent's Windows side and refused two runs after a 30-minute wait each.

Each call site now goes through the one Windows-safe probe. The Windows cases run a real child
and need the Windows kernel; the POSIX cases keep the dead / alive / EPERM answers each site gave
before. ``tests/daemon/test_pid_alive_windows.py`` covers ``service_registry.pid_alive`` itself.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

from tests import _child_process, _suite_lease, _tmp_root
from tests import conftest as root_conftest
from tests._module_seam import patch_in

_WINDOWS = sys.platform == "win32"
_REPO = Path(__file__).resolve().parents[1]
_SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


def _load_lab_preflight() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("lab_preflight_pid_probe", str(_REPO / "scripts" / "lab-preflight"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


_LAB_PREFLIGHT = _load_lab_preflight()


def _tmp_root_probe(pid: int) -> bool:
    return _tmp_root._owner_is_live({"pid": pid})


def _pytest_root_probe_factory(tmp_path: Path) -> Callable[[int], bool]:
    def probe(pid: int) -> bool:
        root = tmp_path / f"pytest-of-{pid}"
        root.mkdir(exist_ok=True)
        (root / ".lock").write_text(str(pid))
        return root_conftest._pytest_root_is_live(root)

    return probe


@pytest.fixture(params=["suite_lease", "tmp_root_owner", "pytest_root_lock", "lab_preflight"])
def probe(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[int], bool]:
    """Every call site that decides whether a recorded pid is still running."""
    match request.param:
        case "suite_lease":
            return _suite_lease._pid_alive
        case "tmp_root_owner":
            return _tmp_root_probe
        case "pytest_root_lock":
            return _pytest_root_probe_factory(tmp_path)
        case _:
            return _LAB_PREFLIGHT._pid_alive


@pytest.fixture
def child() -> Iterator[subprocess.Popen[bytes]]:
    proc = subprocess.Popen(_SLEEPER)  # noqa: S603 - fixed argv, test-owned
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)


def _exited_pid() -> int:
    done = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 - fixed argv, test-owned
    done.wait(timeout=30)
    return done.pid


@pytest.mark.skipif(not _WINDOWS, reason="needs the Windows kernel: os.kill(pid, 0) is CTRL_C_EVENT only there")
class TestWindowsProbes:
    def test_probing_a_live_child_reads_alive_and_leaves_it_running(
        self, probe: Callable[[int], bool], child: subprocess.Popen[bytes],
    ) -> None:
        assert probe(child.pid) is True
        assert probe(child.pid) is True  # a second probe does not change the answer either
        # Non-vacuity: the sleeper itself is still running, so nothing signalled it.
        assert child.poll() is None, "the probe ended the child it was asked about"

    def test_a_pid_that_has_exited_reads_dead(self, probe: Callable[[int], bool]) -> None:
        assert probe(_exited_pid()) is False

    def test_a_child_killed_while_probed_flips_to_dead(
        self, probe: Callable[[int], bool], child: subprocess.Popen[bytes],
    ) -> None:
        assert probe(child.pid) is True
        child.kill()
        child.wait(timeout=30)
        assert probe(child.pid) is False


@pytest.mark.skipif(_WINDOWS, reason="the POSIX arm: signal 0 is a real probe here, and EPERM is patched in")
class TestPosixProbes:
    def test_own_pid_is_alive(self, probe: Callable[[int], bool]) -> None:
        assert probe(os.getpid()) is True

    def test_an_exited_child_is_dead(self, probe: Callable[[int], bool]) -> None:
        assert probe(_exited_pid()) is False

    def test_a_live_child_is_alive_and_untouched(
        self, probe: Callable[[int], bool], child: subprocess.Popen[bytes],
    ) -> None:
        assert probe(child.pid) is True
        assert child.poll() is None

    def test_eperm_reads_alive(self, probe: Callable[[int], bool]) -> None:
        # A process owned by another user answers EPERM: it exists, so the site keeps it as live.
        # The fixed sites share tests._child_process.pid_alive; lab-preflight (stdlib only) has its own.
        with patch_in("tests._child_process", "os.kill", side_effect=PermissionError()), \
             patch_in(_LAB_PREFLIGHT, "os.kill", side_effect=PermissionError()):
            assert probe(4242) is True


class TestChildProcessHelperDelegatesOnWindows:
    def test_the_shared_test_probe_asks_the_registry_not_signal_zero_on_windows(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``tests._child_process.pid_alive`` is what the fixed call sites share: off POSIX it must
        reach ``service_registry.pid_alive`` and never ``os.kill``."""
        calls: list[int] = []
        monkeypatch.setattr(_child_process, "_POSIX", False)
        monkeypatch.setattr("nexus.daemon.service_registry.pid_alive", lambda pid: (calls.append(pid), True)[1])
        with patch_in("tests._child_process", "os.kill", side_effect=AssertionError("signalled")):
            assert _child_process.pid_alive(777) is True
        assert calls == [777]
