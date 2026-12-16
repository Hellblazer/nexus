# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mailbox drain asks to be re-exec'd into a venv on its own base python only when its board reminder can run (nexus-xmqr2).

The re-exec is for the board thread's ``nexus`` import. The drain decides before it has read stdin, so the gate cannot use the
session id: it is the ``board_reminder`` setting on AND at least one identity token file on this machine (a directory listing,
the directory ``_identity_lookup`` reads). A machine with no identity, or with the reminder off, pays no second interpreter
start; any failure in the gate means the default rule, so the gate cannot touch mail. The cases are the same-base ones, where
the generation venv and the running interpreter share one real path and only the ``needs_nexus`` rule tells them apart.
"""
from __future__ import annotations

import io
import os
import pathlib
import runpy
import sys
import types

import pytest

from tests._module_seam import setattr_in
from tests._platform import IS_WINDOWS

SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import _board_reminder  # noqa: E402
import _interpreter  # noqa: E402

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="symlinked venv layout is POSIX")


def _same_base_venv(root: pathlib.Path) -> str:
    (root / "bin").mkdir(parents=True)
    exe = root / "bin" / "python"
    exe.symlink_to(os.path.realpath(sys.executable))
    (root / "pyvenv.cfg").write_text(f"home = {os.path.dirname(os.path.realpath(sys.executable))}\n", encoding="utf-8")
    return str(exe)


def _setting(monkeypatch, on: bool | None) -> None:
    """The plugin's ``_audience`` as the gate imports it: on, off, or a helper that cannot be imported (``None``)."""
    monkeypatch.setitem(sys.modules, "_audience", None if on is None else types.SimpleNamespace(board_reminder_enabled=lambda: on))


@pytest.fixture()
def machine(tmp_path, monkeypatch):
    """A config dir with no identity, a same-base generation venv named by ``NX_HOOK_PYTHON``, and a recorded ``os.execv``."""
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
    monkeypatch.delenv("NX_CONFIG_DIR", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv(_interpreter._MARKER, raising=False)
    generation = _same_base_venv(tmp_path / "generation")
    monkeypatch.setenv("NX_HOOK_PYTHON", generation)
    execs: list[tuple[str, list[str]]] = []
    setattr_in(monkeypatch, _interpreter, "os.execv", lambda target, argv: execs.append((target, list(argv))))
    yield types.SimpleNamespace(config=config, generation=generation, execs=execs)
    os.environ.pop(_interpreter._MARKER, None)


def _bind_an_identity(config: pathlib.Path) -> None:
    (config / "identity").mkdir(exist_ok=True)
    (config / "identity" / "4242.1700000000.token").write_text("tok\n", encoding="utf-8")


def _run_the_drain(monkeypatch) -> None:
    """Run the real script as ``__main__`` with an empty payload; the exec is recorded, not taken, so the run falls through."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(sys, "argv", [str(SCRIPTS / "mailbox_drain.py")])
    with pytest.raises(SystemExit):
        runpy.run_path(str(SCRIPTS / "mailbox_drain.py"), run_name="__main__")


def test_no_identity_on_the_machine_means_no_reexec(machine, monkeypatch) -> None:
    _setting(monkeypatch, True)
    _run_the_drain(monkeypatch)
    assert machine.execs == []


def test_an_empty_identity_directory_means_no_reexec(machine, monkeypatch) -> None:
    _setting(monkeypatch, True)
    (machine.config / "identity").mkdir()
    (machine.config / "identity" / "notes.txt").write_text("x", encoding="utf-8")
    _run_the_drain(monkeypatch)
    assert machine.execs == []


def test_the_reminder_off_means_no_reexec_even_with_an_identity(machine, monkeypatch) -> None:
    _bind_an_identity(machine.config)
    _setting(monkeypatch, False)
    _run_the_drain(monkeypatch)
    assert machine.execs == []


def test_an_identity_and_the_reminder_on_reexecs_into_the_same_base_venv(machine, monkeypatch) -> None:
    _bind_an_identity(machine.config)
    _setting(monkeypatch, True)
    _run_the_drain(monkeypatch)
    assert [target for target, _ in machine.execs] == [machine.generation]


def test_a_setting_helper_that_cannot_load_leaves_the_reminder_on(machine, monkeypatch) -> None:
    """The thread's default when ``_audience`` will not import is on; the gate agrees, so the thread has a nexus to import."""
    _bind_an_identity(machine.config)
    _setting(monkeypatch, None)
    assert _board_reminder.wants_nexus() is True


@pytest.mark.parametrize("break_it", ["identity-is-a-file", "setting-raises"])
def test_any_failure_in_the_gate_means_the_default_rule(machine, monkeypatch, break_it) -> None:
    if break_it == "identity-is-a-file":
        _setting(monkeypatch, True)
        (machine.config / "identity").write_text("not a directory", encoding="utf-8")
    else:
        _bind_an_identity(machine.config)

        def boom() -> bool:
            raise RuntimeError("settings unreadable")

        monkeypatch.setitem(sys.modules, "_audience", types.SimpleNamespace(board_reminder_enabled=boom))
    assert _board_reminder.wants_nexus() is False
    _run_the_drain(monkeypatch)
    assert machine.execs == []
