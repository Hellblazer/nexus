# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: hooks
# guards: nexus-h0krx.3, RDR-260; conexus/hooks/scripts/_audience.py, src/nexus/hooks/_audience.py
# class: U
"""``subagent_git`` strict and target were removed (nexus-h0krx.3): one value is left, ``seatbelt``.

A file that still says ``strict`` or ``target``, in the project file, its copy at ``HEAD``, the checkout the command runs in
or the user file, gets a settings problem that names the removal. The seatbelt is in effect whatever any file says, a file that
cannot be read gives a problem and defaults (nothing is forced strict), ``nx settings check`` exits 1 on each, and
``remote-test-hosts`` is a retired file. Both byte copies of the reader run every case.
"""
from __future__ import annotations

import json
import pathlib

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.commands import settings_cmd
from tests._audience_fixtures import build_posture
from tests.hooks.git_shim import init_repo

PROJECT = ".nexus/project.json"
HEAD = ".nexus/project.json at HEAD"
CWD = ".nexus/project.json (cwd checkout)"
USER = "conexus.json"
MODES = ["strict", "target"]


@pytest.fixture
def audience(audience_copy):
    return audience_copy


def _j(**settings) -> str:
    return json.dumps({"version": 1, **settings})


def _plain_repo(path: pathlib.Path, body: "str | None" = None) -> pathlib.Path:
    (path / ".git").mkdir(parents=True)
    if body is not None:
        (path / ".nexus").mkdir()
        (path / PROJECT).write_text(body, encoding="utf-8")
    return path


def _user(home: pathlib.Path, body: str) -> None:
    f = home / ".config" / "nexus" / "conexus.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body, encoding="utf-8")


def _git_problems(s) -> "list":
    return [p for p in s.problems if p.key == "subagent_git"]


def _names_the_removal(p, mode: str, file: str) -> None:
    assert p.file == file and p.category == "settings", p
    assert "removed" in p.what and '"' + mode + '"' in p.what and p.used == "seatbelt", p


def _seatbelt_in_effect(s) -> None:
    assert s.values["subagent_git"] == "seatbelt"
    assert all(fr.values.get("subagent_git") in (None, "seatbelt") for fr in s.files)
    assert s.sources["subagent_git"] == "default", "a removed value is not a file's setting"


@pytest.mark.parametrize("mode", MODES)
def test_the_project_file_gets_a_problem_and_the_seatbelt(audience, tmp_path, mode):
    repo = _plain_repo(tmp_path / "r", _j(subagent_git=mode))
    s = audience.read_settings({"cwd": str(repo)})
    [p] = _git_problems(s)
    _names_the_removal(p, mode, PROJECT)
    _seatbelt_in_effect(s)


@pytest.mark.parametrize("mode", MODES)
def test_the_user_file_gets_a_problem_and_the_seatbelt(audience, tmp_path, mode):
    _user(audience.HOME, _j(subagent_git=mode))
    repo = _plain_repo(tmp_path / "r")
    s = audience.read_settings({"cwd": str(repo)})
    [p] = _git_problems(s)
    _names_the_removal(p, mode, USER)
    _seatbelt_in_effect(s)


@pytest.mark.parametrize("mode", MODES)
def test_the_committed_copy_gets_a_problem_and_the_seatbelt(audience, tmp_path, mode):
    repo = init_repo(tmp_path / "r", {PROJECT: _j(subagent_git=mode)})
    (repo / PROJECT).write_text(_j(), encoding="utf-8")  # the working copy no longer says it; HEAD still does
    s = audience.read_settings({"cwd": str(repo)}, head=True)
    assert s.head_read
    [p] = _git_problems(s)
    _names_the_removal(p, mode, HEAD)
    _seatbelt_in_effect(s)


@pytest.mark.parametrize("mode", MODES)
def test_the_cwd_checkout_gets_a_problem_and_the_seatbelt(audience, tmp_path, monkeypatch, mode):
    primary = _plain_repo(tmp_path / "primary", _j())
    other = _plain_repo(tmp_path / "other", _j(subagent_git=mode))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(primary))
    s = audience.read_settings({"cwd": str(other)})
    assert s.payload_root == str(other) and s.session_root == str(primary)
    [p] = _git_problems(s)
    _names_the_removal(p, mode, CWD)
    _seatbelt_in_effect(s)


def test_every_file_at_once_gives_one_problem_each(audience, tmp_path):
    repo = init_repo(tmp_path / "r", {PROJECT: _j(subagent_git="target")})
    (repo / PROJECT).write_text(_j(subagent_git="strict"), encoding="utf-8")
    _user(audience.HOME, _j(subagent_git="strict"))
    s = audience.read_settings({"cwd": str(repo)}, head=True)
    assert sorted(p.file for p in _git_problems(s)) == sorted([PROJECT, HEAD, USER])
    _seatbelt_in_effect(s)


@pytest.mark.parametrize("value", ["loose", "", 3, None, ["strict"], True])
def test_any_other_value_is_a_problem_and_the_seatbelt(audience, tmp_path, value):
    repo = _plain_repo(tmp_path / "r", _j(subagent_git=value))
    s = audience.read_settings({"cwd": str(repo)})
    [p] = _git_problems(s)
    assert p.file == PROJECT and 'must be "seatbelt"' in p.what and p.used == "seatbelt", p
    _seatbelt_in_effect(s)


def test_seatbelt_is_the_one_good_value_and_names_its_source(audience, tmp_path):
    repo = _plain_repo(tmp_path / "r", _j(subagent_git="seatbelt"))
    s = audience.read_settings({"cwd": str(repo)})
    assert _git_problems(s) == [] and s.values["subagent_git"] == "seatbelt" and s.sources["subagent_git"] == "project"


def test_the_setting_has_one_value_and_it_is_also_the_default_and_the_failure_value(audience):
    spec = audience.SETTINGS["subagent_git"]
    assert spec.default == "seatbelt" and spec.failure == "seatbelt"
    for gone in ("STRICT", "TARGET", "GUARD_RANK", "TARGET_IN_STRICT_OVERRIDE", "REMOTE_HOSTS_PARTS", "guard_mode",
                 "forced_strict_clause", "remote_test_hosts"):
        assert not hasattr(audience, gone), gone
    assert "forced_strict" not in audience.Problem._fields


def test_the_notice_list_carries_the_problem(audience, tmp_path):
    """``settings_problems`` is what the SessionStart notice prints."""
    repo = _plain_repo(tmp_path / "r", _j(subagent_git="strict"))
    found = [p for p in audience.settings_problems({"cwd": str(repo)}) if p.key == "subagent_git"]
    assert len(found) == 1
    assert "removed" in audience.format_problem(found[0]) and "seatbelt" in audience.format_problem(found[0])


# --- a file that cannot be read: a problem and the defaults, nothing forced strict ---------------------------------------


@pytest.mark.parametrize("body", ["{not json", "[]", b"\xff\xfe\x00"], ids=["not-json", "not-an-object", "not-utf8"])
def test_an_unreadable_project_file_gives_a_problem_and_defaults(audience, tmp_path, body):
    repo = _plain_repo(tmp_path / "r")
    (repo / ".nexus").mkdir()
    f = repo / PROJECT
    f.write_bytes(body if isinstance(body, bytes) else body.encode())
    s = audience.read_settings({"cwd": str(repo)})
    [p] = [p for p in s.problems if p.file == PROJECT]
    assert p.key == "" and p.what.startswith("could not be read") and p.category == "settings", p
    assert p.used == "the file is ignored"
    assert s.values["subagent_git"] == "seatbelt" and s.values["advice_block"] == []
    assert all(src == "default" for k, src in s.sources.items() if k in ("subagent_git", "advice_block"))


def test_an_unreadable_user_file_gives_a_problem_and_defaults(audience, tmp_path):
    _user(audience.HOME, "{not json")
    repo = _plain_repo(tmp_path / "r")
    s = audience.read_settings({"cwd": str(repo)})
    [p] = [p for p in s.problems if p.file == USER]
    assert p.what.startswith("could not be read") and p.used == "defaults", p
    assert s.values["subagent_git"] == "seatbelt" and s.values["telemetry"] is False and s.values["t1_nudge"] is True


def test_an_unreadable_committed_copy_gives_a_problem_and_the_working_tree_values(audience, tmp_path):
    repo = init_repo(tmp_path / "r", {PROJECT: "{not json"})
    (repo / PROJECT).write_text(_j(advice_block=["pattern_kill"]), encoding="utf-8")
    s = audience.read_settings({"cwd": str(repo)}, head=True)
    [p] = [p for p in s.problems if p.file == HEAD]
    assert p.what.startswith("could not be read") and p.used == "the working-tree values" and p.category == "settings", p
    assert s.values["subagent_git"] == "seatbelt" and s.values["advice_block"] == ["pattern_kill"]


def test_a_reader_that_raises_answers_the_defaults_with_a_problem(audience, tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(audience, "_read_user", boom)
    s = audience.read_settings({"cwd": str(_plain_repo(tmp_path / "r"))})
    assert s.values["subagent_git"] == "seatbelt" and s.values["advice_block"] == []
    [p] = s.problems
    assert p.category == "settings" and p.used == "defaults" and "RuntimeError" in p.what
    monkeypatch.setattr(audience, "_read_settings", boom)
    assert audience.project_settings({"cwd": str(tmp_path)}) == {}
    monkeypatch.setattr(audience, "_user_values", boom)
    assert audience.user_settings()["subagent_git"] == "seatbelt"


def test_advice_block_still_unions_the_working_tree_the_committed_copy_the_cwd_checkout_and_the_user_file(audience, tmp_path, monkeypatch):
    primary = init_repo(tmp_path / "primary", {PROJECT: _j(advice_block=["whole_disk_scan"])})
    (primary / PROJECT).write_text(_j(advice_block=["pattern_kill"]), encoding="utf-8")
    other = _plain_repo(tmp_path / "other", _j(advice_block=["shared_glob_delete"]))
    _user(audience.HOME, _j(advice_block=["branch_bulk_delete"]))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(primary))
    got = audience.advice_blocked({"cwd": str(other)}, head=True)
    assert got == {"pattern_kill", "whole_disk_scan", "shared_glob_delete", "branch_bulk_delete"}
    assert audience.advice_blocked({"cwd": str(other)}) == {"pattern_kill", "shared_glob_delete", "branch_bulk_delete"}


# --- show and check --------------------------------------------------------------------------------------------------------


def test_show_lists_the_retired_remote_test_hosts_file(audience, tmp_path):
    f = audience.HOME / ".config" / "nexus" / "remote-test-hosts"
    f.parent.mkdir(parents=True)
    f.write_text("chas\n", encoding="utf-8")
    report = audience.build_report(str(_plain_repo(tmp_path / "r")), versions={"plugin": None, "nx": None})
    assert [r["path"] for r in report["retired"]] == [str(f)] and "no effect" in report["retired"][0]["note"]
    assert str(f) in audience.render_report(report)


def test_a_retired_file_that_is_absent_is_not_listed(audience, tmp_path):
    report = audience.build_report(str(_plain_repo(tmp_path / "r")), versions={"plugin": None, "nx": None})
    assert report["retired"] == []


def test_show_does_not_call_a_removed_value_loosened_by_head(audience, tmp_path):
    repo = init_repo(tmp_path / "r", {PROJECT: _j(subagent_git="strict")})
    (repo / PROJECT).write_text(_j(), encoding="utf-8")
    report = audience.build_report(str(repo), versions={"plugin": None, "nx": None})
    assert report["loosened"] == []


@pytest.fixture
def pin(monkeypatch):
    from nexus.hooks import _audience  # noqa: PLC0415

    monkeypatch.setattr(settings_cmd, "cli_version", lambda: "8.5.9")
    monkeypatch.setattr(settings_cmd, "plugin_version_from_record", lambda: "8.5.9")

    def _pin(posture):
        monkeypatch.setattr(_audience, "_ACCOUNT_HOME_OVERRIDE", str(posture.home))
        return posture

    return _pin


def _check(posture):
    return CliRunner().invoke(main, ["settings", "check", "--cwd", str(posture.repo)], catch_exceptions=False)


@pytest.mark.parametrize("mode", MODES)
def test_check_exits_one_on_a_project_file_with_a_removed_mode(pin, tmp_path, mode):
    posture = pin(build_posture(tmp_path, "plain"))
    (posture.repo / ".nexus").mkdir()
    (posture.repo / PROJECT).write_text(_j(subagent_git=mode), encoding="utf-8")
    result = _check(posture)
    assert result.exit_code == 1 and "removed" in result.output and PROJECT in result.output, result.output


@pytest.mark.parametrize("mode", MODES)
def test_check_exits_one_on_a_user_file_with_a_removed_mode(pin, tmp_path, mode):
    posture = pin(build_posture(tmp_path, "plain"))
    _user(posture.home, _j(subagent_git=mode))
    result = _check(posture)
    assert result.exit_code == 1 and "removed" in result.output and USER in result.output, result.output


def test_check_exits_one_on_a_committed_copy_with_a_removed_mode(pin, tmp_path):
    repo = init_repo(tmp_path / "committed", {PROJECT: _j(subagent_git="strict")})
    (repo / PROJECT).write_text(_j(), encoding="utf-8")
    pin(build_posture(tmp_path, "plain"))
    result = CliRunner().invoke(main, ["settings", "check", "--cwd", str(repo)], catch_exceptions=False)
    assert result.exit_code == 1 and HEAD in result.output and "removed" in result.output, result.output


def test_check_exits_zero_on_a_file_that_says_seatbelt(pin, tmp_path):
    posture = pin(build_posture(tmp_path, "plain"))
    (posture.repo / ".nexus").mkdir()
    (posture.repo / PROJECT).write_text(_j(subagent_git="seatbelt"), encoding="utf-8")
    result = _check(posture)
    assert result.exit_code == 0 and "no problems" in result.output, result.output
