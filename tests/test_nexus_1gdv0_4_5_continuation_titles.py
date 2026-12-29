# SPDX-License-Identifier: AGPL-3.0-or-later
"""The continuation block lists the ``<repo>_active`` titles with ``nx memory list``.

nexus-1gdv0.4.5 (RDR-271 TD-7): the block shelled ``nx memory get --title ""``,
which the CLI refuses, so it always showed its placeholder.  The tests run the
real ``nx memory list`` command in process (CliRunner) against a handle that
returns fixed entries, so the genuine list output is what the block reads.
Tenant-free: no real T2 is opened.
"""
from __future__ import annotations

import subprocess
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.commands import command_context as cc
from nexus.commands import continuation_context

PLACEHOLDER = "(no active-project memory)"


def _entries(project: str, n: int) -> list[dict]:
    return [
        {"id": i + 1, "project": project, "title": f"title-{i:02d}", "agent": None,
         "timestamp": "2026-12-19T00:00:00Z"}
        for i in range(n)
    ]


def _run_nx_in_process(entries: list[dict]):
    """A ``_check_output`` stand-in that runs the nx CLI in process on ``entries``."""
    seen: list[list[str]] = []

    def fake(argv, **kwargs):  # noqa: ANN001, ANN202
        args = [str(a) for a in argv]
        seen.append(args)
        tail = args[args.index("memory"):]
        handle = MagicMock()
        handle.memory.list_entries.return_value = entries
        cm = MagicMock(__enter__=MagicMock(return_value=handle), __exit__=MagicMock(return_value=False))
        with patch("nexus.commands.memory.t2_handle", return_value=cm):
            res = CliRunner().invoke(main, tail)
        if res.exit_code != 0:
            raise subprocess.CalledProcessError(res.exit_code, args, output=res.output)
        return res.output

    return fake, seen


def test_block_lists_both_titles_via_nx_memory_list(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, seen = _run_nx_in_process(_entries("MyRepo_active", 2))
    monkeypatch.setattr(cc, "_check_output", fake)

    block = continuation_context._nx_memory_titles_block("MyRepo")

    assert block[0] == "### nx memory (MyRepo_active) titles"
    assert len(block) == 3
    assert "MyRepo_active/title-00" in block[1]
    assert "MyRepo_active/title-01" in block[2]
    assert seen[0][seen[0].index("memory"):] == ["memory", "list", "--project", "MyRepo_active"]


def test_block_keeps_at_most_fifteen_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, _ = _run_nx_in_process(_entries("MyRepo_active", 20))
    monkeypatch.setattr(cc, "_check_output", fake)

    block = continuation_context._nx_memory_titles_block("MyRepo")

    assert len(block) == 1 + 15
    assert "title-14" in block[-1]


def test_empty_project_gives_the_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, _ = _run_nx_in_process([])
    monkeypatch.setattr(cc, "_check_output", fake)

    block = continuation_context._nx_memory_titles_block("MyRepo")

    assert block == ["### nx memory (MyRepo_active) titles", PLACEHOLDER]


@pytest.mark.parametrize(
    "outcome",
    [
        "",
        subprocess.CalledProcessError(1, ["nx"]),
        subprocess.TimeoutExpired(["nx"], 15),
    ],
    ids=["empty", "called-process-error", "timeout"],
)
def test_empty_output_and_failures_give_the_placeholder(
    monkeypatch: pytest.MonkeyPatch, outcome: object
) -> None:
    def fake(argv, **kwargs):  # noqa: ANN001, ANN202
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(cc, "_check_output", fake)

    assert continuation_context._nx_memory_titles_block("MyRepo") == [
        "### nx memory (MyRepo_active) titles",
        PLACEHOLDER,
    ]


def test_continuation_command_shows_the_titles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the rendered continuation lists the titles under the heading."""
    repo = tmp_path / "MyRepo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    nx_fake, _ = _run_nx_in_process(_entries("MyRepo_active", 2))

    def fake(argv, **kwargs):  # noqa: ANN001, ANN202
        if "memory" in [str(a) for a in argv]:
            return nx_fake(argv, **kwargs)
        raise FileNotFoundError("tool absent in this test")

    monkeypatch.setattr(cc, "_check_output", fake)

    res = CliRunner().invoke(main, ["command-context", "continuation"])

    assert res.exit_code == 0, res.output
    head = res.output.index("### nx memory (MyRepo_active) titles")
    assert "MyRepo_active/title-00" in res.output[head:]
    assert "MyRepo_active/title-01" in res.output[head:]
