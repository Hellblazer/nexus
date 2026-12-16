# SPDX-License-Identifier: AGPL-3.0-or-later
"""``_interpreter`` re-execs into a generation venv that shares a base interpreter with the running one, for a caller that asks (nexus-xmqr2).

The guard compares real paths, and a venv's ``bin/python`` is a symlink to its base interpreter, so two different environments
on the same CPython look like one. ``uv tool run --python >=3.12`` can pick a base the generation venv also uses; a script that
imports ``nexus`` then stays on a bare interpreter and reads nothing. ``reexec_if_needed(needs_nexus=True)`` (the mailbox drain,
whose board reminder imports it) asks whether the running process IS the target's environment (``sys.prefix`` against the venv
root). The default keeps the real-path rule, so the routing guards and every other caller, which import nothing outside the
standard library, pay no second interpreter start for it.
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
        (root / "pyvenv.cfg").write_text(f"home = {os.path.dirname(os.path.realpath(sys.executable))}\n", encoding="utf-8")
    return str(exe)


def test_a_venv_on_the_same_base_python_is_not_the_running_environment_for_a_caller_that_needs_nexus(tmp_path) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    assert os.path.realpath(other) == os.path.realpath(sys.executable), "the premise: one base interpreter"
    assert _interpreter._is_current(other, needs_nexus=True) is False


def test_by_default_the_same_real_path_is_the_running_interpreter(tmp_path) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    assert _interpreter._is_current(other) is True


def test_the_running_interpreter_is_its_own_environment_in_both_modes() -> None:
    assert _interpreter._is_current(sys.executable) is True
    assert _interpreter._is_current(sys.executable, needs_nexus=True) is True


def test_a_venv_is_current_when_the_process_runs_inside_it(tmp_path, monkeypatch) -> None:
    exe = _fake_venv(tmp_path / "generation", venv=True)
    setattr_in(monkeypatch, _interpreter, "sys.prefix", str(tmp_path / "generation"))
    assert _interpreter._is_current(exe, needs_nexus=True) is True


def test_a_bare_interpreter_on_the_same_realpath_is_the_running_one_in_both_modes(tmp_path) -> None:
    bare = _fake_venv(tmp_path / "bare", venv=False)
    assert _interpreter._is_current(bare) is True
    assert _interpreter._is_current(bare, needs_nexus=True) is True


@pytest.fixture()
def execs(monkeypatch):
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.delenv(_interpreter._MARKER, raising=False)
    setattr_in(monkeypatch, _interpreter, "os.execv", lambda target, argv: calls.append((target, list(argv))))
    yield calls
    os.environ.pop(_interpreter._MARKER, None)


def _run_as_main(tmp_path: pathlib.Path, call: str = "reexec_if_needed()") -> None:
    probe = tmp_path / "probe_hook.py"
    probe.write_text(
        f"import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\nimport _interpreter\n_interpreter.{call}\n", encoding="utf-8",
    )
    runpy.run_path(str(probe), run_name="__main__")


def test_a_hook_that_needs_nexus_reexecs_into_a_generation_venv_that_shares_its_base_python(tmp_path, monkeypatch, execs) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda needs_nexus=False: other)
    _run_as_main(tmp_path, "reexec_if_needed(needs_nexus=True)")
    assert [target for target, _ in execs] == [other]


def test_a_hook_that_does_not_ask_stays_put_on_the_same_real_path(tmp_path, monkeypatch, execs) -> None:
    """The routing guards and every other caller: no probe-and-exec for a venv on their own base python."""
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda needs_nexus=False: other)
    _run_as_main(tmp_path)
    assert execs == []


def test_resolve_hands_the_flag_down_to_every_candidate_check(tmp_path, monkeypatch) -> None:
    """The probe skip in ``_runs`` uses the same rule, so a same-base generation is probed (and returned) only when asked."""
    tools = tmp_path / "tools"
    tools.mkdir()
    _fake_venv(tmp_path / "generation", venv=True)
    (tools / "current").symlink_to(tmp_path / "generation")
    monkeypatch.setenv("NX_TOOLS_DIR", str(tools))
    monkeypatch.delenv("NX_HOOK_PYTHON", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    seen: list[bool] = []
    real = _interpreter._is_current
    monkeypatch.setattr(_interpreter, "_is_current", lambda exe, needs_nexus=False: seen.append(needs_nexus) or real(exe, needs_nexus))
    assert _interpreter.resolve(needs_nexus=True) == str(tools / "current" / "bin" / "python")
    assert seen and all(seen)


def test_the_marker_still_stops_a_second_pass(tmp_path, monkeypatch, execs) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda needs_nexus=False: other)
    monkeypatch.setenv(_interpreter._MARKER, "1")
    _run_as_main(tmp_path, "reexec_if_needed(needs_nexus=True)")
    assert execs == []


def test_a_hook_already_in_the_target_environment_does_not_exec(tmp_path, monkeypatch, execs) -> None:
    other = _fake_venv(tmp_path / "generation", venv=True)
    monkeypatch.setattr(_interpreter, "resolve", lambda needs_nexus=False: other)
    setattr_in(monkeypatch, _interpreter, "sys.prefix", str(tmp_path / "generation"))
    _run_as_main(tmp_path, "reexec_if_needed(needs_nexus=True)")
    assert execs == []


def test_only_the_mailbox_drain_asks_for_nexus() -> None:
    callers = {
        p.relative_to(SCRIPTS).as_posix()
        for p in SCRIPTS.rglob("*.py")
        if "reexec_if_needed(needs_nexus=" in p.read_text(encoding="utf-8") and p.name != "_interpreter.py"
    }
    assert callers == {"mailbox_drain.py"}
