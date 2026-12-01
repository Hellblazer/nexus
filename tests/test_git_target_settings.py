# SPDX-License-Identifier: AGPL-3.0-or-later
"""``subagent_git: "target"`` in the settings reader (RDR-260 Decision 2): both byte copies of ``_audience.py``.

The order is ``seatbelt`` < ``target`` < ``strict``, strictest of the files wins (RDR-259 Decision 3), and every value that is
not one of the three still forces strict (RDR-259 Decision 4), so a plugin older than this change reads ``"target"`` as strict
and reports it.
"""
from __future__ import annotations

import json
import pathlib

import pytest


def _repo(path: pathlib.Path, **project) -> pathlib.Path:
    (path / ".git").mkdir(parents=True)
    if project:
        (path / ".nexus").mkdir()
        (path / ".nexus" / "project.json").write_text(json.dumps({"version": 1, **project}), encoding="utf-8")
    return path


def _user(home: pathlib.Path, **user) -> None:
    f = home / ".config" / "nexus" / "conexus.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(user), encoding="utf-8")


@pytest.fixture
def audience(audience_copy):
    return audience_copy


def test_target_is_a_value_between_seatbelt_and_strict(audience) -> None:
    assert (audience.SEATBELT, audience.TARGET, audience.STRICT) == ("seatbelt", "target", "strict")
    assert audience.GUARD_RANK == {"seatbelt": 0, "target": 1, "strict": 2}


def test_a_project_that_says_target_gets_target_and_no_problem(audience, tmp_path) -> None:
    repo = _repo(tmp_path / "r", subagent_git="target")
    s = audience.read_settings({"cwd": str(repo)})
    assert s.values["subagent_git"] == "target" and s.sources["subagent_git"] == "project"
    assert s.problems == []
    assert audience.guard_mode({"cwd": str(repo)}) == "target"


def test_the_default_is_still_the_seatbelt(audience, tmp_path) -> None:
    assert audience.guard_mode({"cwd": str(_repo(tmp_path / "plain"))}) == "seatbelt"
    assert audience.guard_mode({"cwd": str(_repo(tmp_path / "set", subagent_git="seatbelt"))}) == "seatbelt"


@pytest.mark.parametrize(
    ("project", "user", "expected"),
    [
        ("target", None, "target"),
        ("target", "seatbelt", "target"),
        ("seatbelt", "target", "target"),
        ("target", "strict", "strict"),
        ("strict", "target", "strict"),
        ("seatbelt", "strict", "strict"),
        ("strict", "seatbelt", "strict"),
        ("target", "target", "target"),
        (None, "target", "target"),
    ],
)
def test_the_strictest_of_the_files_wins(audience, tmp_path, project, user, expected) -> None:
    """A project's ``target`` can never loosen a user's ``strict``; its ``seatbelt`` can never lower a user's ``target``."""
    repo = _repo(tmp_path / "r", **({"subagent_git": project} if project else {}))
    if user is not None:
        _user(audience.HOME, subagent_git=user)
    assert audience.guard_mode({"cwd": str(repo)}) == expected


@pytest.mark.parametrize("value", ["bogus", "Target", "TARGET", True, 1, None, ["target"], {"x": 1}])
def test_a_value_that_is_not_one_of_the_three_forces_strict_and_is_reported(audience, tmp_path, value) -> None:
    repo = _repo(tmp_path / "r", subagent_git=value)
    s = audience.read_settings({"cwd": str(repo)})
    assert s.values["subagent_git"] == "strict"
    reports = [p for p in s.problems if p.key == "subagent_git"]
    assert reports and reports[0].forced_strict and '"target"' in reports[0].what
    assert audience.guard_mode({"cwd": str(repo)}) == "strict"


def test_a_broken_file_forces_strict_not_target(audience, tmp_path) -> None:
    repo = _repo(tmp_path / "r")
    (repo / ".nexus").mkdir()
    (repo / ".nexus" / "project.json").write_text("{not json", encoding="utf-8")
    assert audience.guard_mode({"cwd": str(repo)}) == "strict"


def test_a_reader_that_fails_answers_strict(audience, monkeypatch) -> None:
    monkeypatch.setattr(audience, "read_settings", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert audience.guard_mode({"cwd": "/nonexistent"}) == "strict"


def test_the_committed_copy_can_raise_target_to_strict_but_not_lower_it(audience, tmp_path) -> None:
    """The ``HEAD`` read adds a stricter committed value; it never lets the working tree loosen one."""
    import subprocess  # noqa: PLC0415

    repo = tmp_path / "r"
    repo.mkdir()
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "PATH": __import__("os").environ["PATH"]}

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args], cwd=repo, check=True,
                       capture_output=True, env=env)

    git("init", "-q")
    (repo / ".nexus").mkdir()
    (repo / ".nexus" / "project.json").write_text(json.dumps({"version": 1, "subagent_git": "strict"}), encoding="utf-8")
    git("add", ".nexus/project.json")
    git("commit", "-q", "-m", "x")
    (repo / ".nexus" / "project.json").write_text(json.dumps({"version": 1, "subagent_git": "target"}), encoding="utf-8")
    assert audience.guard_mode({"cwd": str(repo)}) == "target", "the working tree alone says target"
    assert audience.guard_mode({"cwd": str(repo)}, head=True) == "strict", "the committed copy says strict"
