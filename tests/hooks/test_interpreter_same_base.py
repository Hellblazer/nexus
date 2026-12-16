# SPDX-License-Identifier: AGPL-3.0-or-later
"""``_interpreter`` re-execs into a generation venv that shares a base interpreter with the running one (nexus-xmqr2).

The guard used to compare real paths, and a venv's ``bin/python`` is a symlink to its base interpreter, so two different
environments on the same CPython looked like one. ``uv tool run --python >=3.12`` picked a base the generation venv also
used, the hook stayed on a bare interpreter with no ``nexus``, and every script that imports it read nothing. The guard now
asks whether the running process IS the target's environment (``sys.prefix`` against the venv root), and keeps the
real-path comparison for a bare interpreter, which has no environment of its own.
"""
from __future__ import annotations

import os
import pathlib
import runpy
import sys

import pytest

from tests._module_seam import setattr_in
from tests._platform import IS_WINDOWS

SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import _interpreter  # noqa: E402

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="symlinked venv layout is POSIX")


def _fake_venv(root: pathlib.Path, *, venv: bool) -> str:
    """``root/bin/python`` as a symlink to the running interpreter's base, with or without a ``pyvenv.cfg``."""
    (root / "bin").mkdir(parents=True)
    exe = root / "bin" / "python"
    exe.symlink_to(os.path.realpath(sys.executable))
    if venv:
        (root / "pyvenv.cfg").write_text("home = /nowhere\n", encoding="utf-8")
    return str(exe)


def test_a_venv_on_the_same_base_python_is_not_the_running_environment(tmp_path) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    assert os.path.realpath(other) == os.path.realpath(sys.executable), "the premise: one base interpreter"
    assert _interpreter._is_current(other) is False


def test_the_running_interpreter_is_its_own_environment() -> None:
    assert _interpreter._is_current(sys.executable) is True


def test_a_venv_is_current_when_the_process_runs_inside_it(tmp_path, monkeypatch) -> None:
    exe = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "generation"))
    assert _interpreter._is_current(exe) is True


def test_a_bare_interpreter_on_the_same_realpath_is_the_running_one(tmp_path) -> None:
    assert _interpreter._is_current(_fake_venv(tmp_path / "bare", venv=False)) is True


@pytest.fixture()
def execs(monkeypatch):
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.delenv(_interpreter._MARKER, raising=False)
    setattr_in(monkeypatch, _interpreter, "os.execv", lambda target, argv: calls.append((target, list(argv))))
    yield calls
    os.environ.pop(_interpreter._MARKER, None)


def _run_as_main(tmp_path: pathlib.Path) -> None:
    probe = tmp_path / "probe_hook.py"
    probe.write_text(
        f"import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\nimport _interpreter\n_interpreter.reexec_if_needed()\n", encoding="utf-8",
    )
    runpy.run_path(str(probe), run_name="__main__")


def test_a_hook_reexecs_into_a_generation_venv_that_shares_its_base_python(tmp_path, monkeypatch, execs) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda: other)
    _run_as_main(tmp_path)
    assert [target for target, _ in execs] == [other]


def test_the_marker_still_stops_a_second_pass(tmp_path, monkeypatch, execs) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda: other)
    monkeypatch.setenv(_interpreter._MARKER, "1")
    _run_as_main(tmp_path)
    assert execs == []


def test_a_hook_already_in_the_target_environment_does_not_exec(tmp_path, monkeypatch, execs) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda: other)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "generation"))
    _run_as_main(tmp_path)
    assert execs == []
