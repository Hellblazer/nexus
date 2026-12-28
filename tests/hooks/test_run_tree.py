# SPDX-License-Identifier: AGPL-3.0-or-later
"""``conexus/hooks/scripts/_run_tree.py``: a hook's child under a bound that holds (nexus-od6ju.3).

Every child here is a real process. On Windows an installed ``nx`` is a launcher ``.exe`` with a ``python.exe`` behind it,
which the suite's own Windows fake is too, so a test that leaves one hanging exercises the shape that stalled the hooks.
"""
from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

from tests._module_seam import setattr_in
from tests._platform import IS_WINDOWS, WINDOWS_SHEBANG, install_windows_exe_fake

HOOKS = Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts"


def _load(name: str, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(HOOKS))
    spec = importlib.util.spec_from_file_location(f"{name}_under_run_tree_test", HOOKS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def run_tree(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return _load("_run_tree", monkeypatch)


def _program(bindir: Path, name: str, body: str) -> str:
    bindir.mkdir(exist_ok=True)
    if IS_WINDOWS:
        return str(install_windows_exe_fake(bindir, name, f"{WINDOWS_SHEBANG}\n{body}\n"))
    path = bindir / name
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_a_child_that_finishes_reads_as_subprocess_run_would(run_tree: ModuleType, tmp_path: Path) -> None:
    body = ('import sys\nsys.stdout.buffer.write("a \\u25cf\\r\\nb\\r\\n".encode("utf-8"))\n'
            'sys.stderr.write("stdin=" + repr(sys.stdin.read()))\nsys.exit(3)')
    done = run_tree.run([sys.executable, "-c", body], timeout=60)
    assert (done.returncode, done.stdout, done.stderr) == (3, "a \u25cf\nb\n", "stdin=''")


def test_a_program_that_cannot_start_is_an_oserror(run_tree: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(OSError):
        run_tree.run([str(tmp_path / "no-such-program")], timeout=5)


def test_what_arrived_is_kept_when_something_else_still_holds_the_pipe(
        run_tree: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The kill reaches the child and not what holds its pipes, so the read never sees the end of them."""
    pid_file = tmp_path / "holder.pid"
    body = ("import subprocess, sys, time\n"
            "sys.stdout.write('partial out\\n'); sys.stdout.flush()\n"
            "sys.stderr.write('partial err\\n'); sys.stderr.flush()\n"
            "holder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(holder.pid))\n"
            "time.sleep(30)")
    monkeypatch.setattr(run_tree, "_kill_tree", lambda *_a: None)
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as cut:
            run_tree.run([sys.executable, "-c", body], timeout=8)
        assert time.monotonic() - started < 8 + 6
        assert (cut.value.stdout, cut.value.stderr) == ("partial out\n", "partial err\n")
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text(encoding="utf-8")), signal.SIGTERM)
            except OSError:
                pass


def test_ending_the_tree_stays_inside_the_callers_bound(
        run_tree: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound is what the caller has left. A ``taskkill`` that does not answer must not take seconds past it."""
    _program(tmp_path / "bin", "taskkill", "import time\ntime.sleep(30)")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    setattr_in(monkeypatch, run_tree, "os.name", "nt")  # the Windows arm, on every platform
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_tree.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=3)
    assert time.monotonic() - started < 3 + 3.5


def _settings_probe(module: ModuleType, nx: str, monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.setattr(module, "PROBE_TIMEOUT_S", 2)
    monkeypatch.setattr(module, "_nx", lambda: nx)
    return module._nx_has_settings()


def _version_probe(module: ModuleType, nx: str, monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.setattr(module, "_CLI_VERSION_TIMEOUT_S", 2.0)
    monkeypatch.setattr(module._cli_lookup, "resolve", lambda _name: nx)
    return module.read_cli_version()


def _action_probe(module: ModuleType, nx: str, monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.setattr(module, "_NX_VERSION_TIMEOUT_S", 2, raising=False)
    monkeypatch.setattr(module, "resolve_nx", lambda: nx)
    return module.installed_nx_version()


@pytest.mark.parametrize(("script", "probe", "unanswered"), [
    ("settings_notice", _settings_probe, False),
    ("version_lockstep_hook", _version_probe, None),
    ("version_lockstep_action", _action_probe, None),
], ids=["settings-notice", "lockstep-hook", "lockstep-action"])
def test_a_hung_nx_does_not_hold_the_other_probes_past_their_bound(
        script: str, probe, unanswered: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other hook scripts that read ``nx``. On Windows ``subprocess.run`` returned when the ``python.exe`` behind the
    launcher did."""
    module = _load(script, monkeypatch)
    nx = _program(tmp_path / "bin", "nx", "import time\ntime.sleep(30)")
    started = time.monotonic()
    assert probe(module, nx, monkeypatch) == unanswered
    assert time.monotonic() - started < 2 + 6
