# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx identity work --kind labrun`` is now ``--kind remote-run`` (nexus-sby49, Sam's ruling of 2026-11-28).

``labrun`` named a nexus-side lab scheduler in a product CLI that every user reads. The canonical value is ``remote-run``; ``labrun``
stays as a hidden alias that prints one stderr line, the way ``--sam-words`` did for ``--user-words``. The stored value is unchanged: the engine's ``identity_work_kind_ck`` CHECK and its Java ``KINDS`` accept ``labrun`` and
not ``remote-run``, so an existing row reads as before and no migration runs. Pure click and no engine: no T2 tenant.
"""
from __future__ import annotations

from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from nexus.commands import identity_cmd
from nexus.identity import work

DEPRECATION = "Deprecated: --kind labrun is now --kind remote-run."


def _convert(value: str) -> str:
    return identity_cmd._KindType(identity_cmd._KINDS).convert(value, None, None)


def test_remote_run_is_the_canonical_kind_and_maps_to_the_stored_value() -> None:
    assert "remote-run" in identity_cmd._KINDS and "labrun" not in identity_cmd._KINDS
    assert _convert("remote-run") == "labrun"
    assert work.STORED_KIND["remote-run"] == "labrun" and "labrun" in work.KINDS and "remote-run" not in work.KINDS


@pytest.mark.parametrize("kind", ["worktree", "tmux", "watcher", "wait", "agent"])
def test_every_other_kind_is_unchanged(kind: str) -> None:
    assert _convert(kind) == kind


def test_labrun_still_works_as_a_hidden_alias_and_says_so_once_on_stderr(capsys) -> None:
    assert _convert("labrun") == "labrun"
    out, err = capsys.readouterr()
    assert out == "" and err.count(DEPRECATION) == 1
    assert "removed in the second client release after the one that first ships --kind remote-run" in err


def test_an_unknown_kind_is_refused_and_the_error_never_offers_the_retired_name() -> None:
    with pytest.raises(click.BadParameter) as err:
        _convert("nonsense")
    assert "remote-run" in str(err.value) and "labrun" not in str(err.value)


@pytest.mark.parametrize("sub", ["register", "done", "forget", "owners", "run"])
def test_help_lists_remote_run_and_not_the_alias(sub: str) -> None:
    from nexus.cli import main

    out = CliRunner().invoke(main, ["identity", "work", sub, "--help"]).output
    assert "remote-run" in out and "labrun" not in out, out


def test_may_stop_help_does_not_offer_the_alias_either() -> None:
    from nexus.cli import main

    out = CliRunner().invoke(main, ["identity", "may-stop", "--help"]).output
    assert "remote-run" in out and "labrun" not in out, out


# --- what a person reads, what a script reads, and what is stored ----------------------------------------------------------

import json
import sys

from tests.test_identity_cmd import Box

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


@pytest.fixture
def caller(box: Box, monkeypatch: pytest.MonkeyPatch) -> str:
    """The process holds a running seat, so register/done/forget/run act for it."""
    me = box.running_seat("alpha", 100)
    monkeypatch.setattr(work, "caller_identity", lambda: me)
    return me


def _stored(box: Box, me: str) -> list[tuple[str, str]]:
    return [(k, r) for (i, k, r) in box.engine.work if i == me]


def test_register_with_remote_run_stores_labrun_and_every_line_says_remote_run(box: Box, caller: str) -> None:
    out = box.run("work", "register", "--kind", "remote-run", "--ref", "r1")
    assert out.exit_code == 0 and "remote-run r1" in out.output and "labrun" not in out.output, out.output
    assert _stored(box, caller) == [("labrun", "r1")], "the engine's CHECK accepts the stored value only"
    listing = box.run("work", "list")
    assert "remote-run" in listing.output and "labrun" not in listing.output, listing.output
    owners = box.run("work", "owners", "--kind", "remote-run", "--ref", "r1")
    assert "remote-run r1:" in owners.output and "labrun" not in owners.output, owners.output
    done = box.run("work", "done", "--kind", "remote-run", "--ref", "r1")
    assert "done remote-run r1" in done.output and "labrun" not in done.output, done.output
    gone = box.run("work", "forget", "--kind", "remote-run", "--ref", "r1")
    assert "forgot remote-run r1" in gone.output and "labrun" not in gone.output, gone.output
    again = box.run("work", "forget", "--kind", "remote-run", "--ref", "r1")
    assert "had no remote-run r1" in again.output and "labrun" not in again.output, again.output
    nothing = box.run("work", "done", "--kind", "remote-run", "--ref", "r2")
    assert "has no remote-run r2" in nothing.output and "labrun" not in nothing.output, nothing.output


def test_may_stop_names_the_kind_as_a_person_reads_it(box: Box, caller: str) -> None:
    other = box.running_seat("beta", 200)
    box.engine.put_work(other, "labrun", "r9", "running")
    out = box.run("may-stop", "--kind", "remote-run", "--ref", "r9")
    assert out.exit_code == 3 and "remote-run r9 is owned by" in out.output and "labrun" not in out.output, out.output


def test_list_json_keeps_the_stored_kind_that_the_restart_script_matches(box: Box, caller: str) -> None:
    box.run("work", "register", "--kind", "remote-run", "--ref", "r1")
    report = json.loads(box.run("work", "list", "--json").stdout)
    assert [(w["kind"], w["ref"]) for w in report["work"]] == [("labrun", "r1")], report


def test_a_remote_run_row_still_blocks_the_restart_scripts_ready_gate(box: Box, caller: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """scripts/claude-restart-sessions reads ``list --json`` and blocks ready on its WORK_ENDS_WITH_SESSION kinds, which name the
    stored ``labrun``. A row registered under the new name must still block: the script is fed the CLI's own JSON."""
    import importlib.machinery
    import importlib.util
    import subprocess

    box.run("work", "register", "--kind", "remote-run", "--ref", "pytest-full")
    body = box.run("work", "list", "--json").stdout
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_remote_run", str(ROOT / "scripts" / "claude-restart-sessions"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    crs = importlib.util.module_from_spec(spec)
    loader.exec_module(crs)
    monkeypatch.setattr(crs, "_nx_identity", lambda *a, **k: subprocess.CompletedProcess(a, 0, body, ""))
    lines = crs.session_work({"sessionId": "sid-100"})
    assert lines == ["labrun pytest-full"], lines
    assert crs.blocking_work(lines) == ["labrun pytest-full"], "a running remote-run row is cut off by a restart"


def test_the_labrun_alias_prints_exactly_one_stderr_line_and_stores_labrun(box: Box, caller: str) -> None:
    out = box.run("work", "register", "--kind", "labrun", "--ref", "r1")
    assert out.exit_code == 0, out.output
    assert out.stderr.count(DEPRECATION) == 1 and out.stderr.strip().count("\n") == 0, out.stderr
    assert "remote-run r1" in out.stdout and "labrun" not in out.stdout, "stdout is what it was, under the new name"
    assert _stored(box, caller) == [("labrun", "r1")]


def test_the_labrun_alias_on_run_prints_one_line_and_registers_the_row(box: Box, caller: str) -> None:
    out = box.run("work", "run", "--kind", "labrun", "--ref", "r2", "--", sys.executable, "-c", "pass")
    assert out.exit_code == 0, out.output
    assert out.stderr.count(DEPRECATION) == 1, out.stderr
    assert ("labrun", "r2") in [(k, r) for (_i, k, r) in box.engine.work], "the row was registered as labrun"


def test_a_remote_run_run_prints_no_notice(box: Box, caller: str) -> None:
    out = box.run("work", "run", "--kind", "remote-run", "--ref", "r3", "--", sys.executable, "-c", "pass")
    assert out.exit_code == 0 and "Deprecated" not in out.stderr, out.stderr
