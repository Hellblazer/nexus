# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx identity work --kind labrun`` is now ``--kind remote-run`` (nexus-sby49, Sam's ruling of 2026-11-28).

``labrun`` named a nexus-side lab scheduler in a product CLI that every user reads. The canonical value is ``remote-run``; ``labrun``
stays as a hidden alias that prints one stderr line, the way ``--sam-words`` did for ``--user-words``. The stored value is unchanged: the engine's ``identity_work_kind_ck`` CHECK and its Java ``KINDS`` accept ``labrun`` and
not ``remote-run``, so an existing row reads as before and no migration runs. Pure click and no engine: no T2 tenant.
"""
from __future__ import annotations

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


def test_a_stored_labrun_row_reads_and_shows_under_the_new_name() -> None:
    row = work.Work.of({"identity": "i1", "kind": "labrun", "ref": "chas:1:2", "state": "running"})
    assert row.kind == "labrun", "the row reads as stored"
    assert row.label() == "remote-run chas:1:2"
