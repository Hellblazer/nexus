# SPDX-License-Identifier: AGPL-3.0-or-later
"""``subagent_rules`` and ``subagent_rules_agents`` in the settings reader (RDR-261 Phase 1, nexus-y1ijm.2).

The two keys name a project's rules file and the agent types that get it. Both byte copies of ``_audience.py`` are driven
(``audience_copy`` is parametrised over them): the path checks, the per-key problem wording, the label, the reader of the payload's
own checkout (which departs from RDR-259's session-root rule on purpose) and the cleaner a multi-line file needs.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess

import pytest

from tests._platform import posix_only

RULES = ".nexus/subagent-rules.md"


def _repo(path: pathlib.Path, **project) -> pathlib.Path:
    (path / ".git").mkdir(parents=True)
    if project:
        (path / ".nexus").mkdir()
        (path / ".nexus" / "project.json").write_text(json.dumps({"version": 1, **project}), encoding="utf-8")
    return path


def _problem_for(problems, key):
    return [p for p in problems if p.key == key]


def test_the_two_rows_are_project_only_text_keys(audience_copy):
    s = audience_copy.SETTINGS
    keys = list(s)
    i = keys.index("subagent_rules")
    assert keys[i:i + 7] == [
        "subagent_rules", "subagent_rules_agents",
        "telemetry", "session_state_post", "t1_nudge", "board_reminder", "restart_continuation_check",
    ]
    assert tuple(s["subagent_rules"]) == ("subagent_rules", "line", None, True, False, "project only", None, 200)
    assert tuple(s["subagent_rules_agents"]) == ("subagent_rules_agents", "lines", [], True, False, "project only", [], 80)


def test_a_valid_pair_is_read_with_the_session_roots_source(audience_copy, tmp_path):
    repo = _repo(tmp_path / "r", subagent_rules=RULES, subagent_rules_agents=["nexus-code-review-expert"])
    s = audience_copy.read_settings({"cwd": str(repo)})
    assert s.values["subagent_rules"] == RULES and s.sources["subagent_rules"] == "project"
    assert s.values["subagent_rules_agents"] == ["nexus-code-review-expert"] and s.sources["subagent_rules_agents"] == "project"
    assert s.problems == []


def test_a_user_file_cannot_set_either_key(audience_copy, tmp_path):
    repo = _repo(tmp_path / "r")
    conf = audience_copy.HOME / ".config" / "nexus" / "conexus.json"
    conf.parent.mkdir(parents=True)
    conf.write_text(json.dumps({"subagent_rules": RULES, "subagent_rules_agents": ["x"]}), encoding="utf-8")
    s = audience_copy.read_settings({"cwd": str(repo)})
    assert s.values["subagent_rules"] is None and s.values["subagent_rules_agents"] == []
    assert sorted(p.key for p in s.problems) == ["subagent_rules", "subagent_rules_agents"]


def _outside_link(tmp_path: pathlib.Path, repo: pathlib.Path) -> str:
    target = tmp_path / "elsewhere.md"
    target.write_text("outside", encoding="utf-8")
    link = repo / ".nexus" / "link.md"
    link.symlink_to(target)
    return ".nexus/link.md"


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        pytest.param("dotdot", "has a .. part", id="dotdot"),
        pytest.param("dotdot-backslash", "has a .. part", id="dotdot-backslash"),
        pytest.param("absolute", "is absolute", id="absolute"),
        pytest.param("drive", "is absolute", id="drive-letter"),
        pytest.param("symlink", "resolves outside the repository", id="symlink-out", marks=posix_only("a symlink needs no privilege")),
    ],
)
def test_a_value_that_leaves_the_repository_is_refused_with_its_reason_in_both_readers(audience_copy, tmp_path, kind, reason):
    repo = _repo(tmp_path / "r", subagent_rules_agents=["nexus-code-review-expert"])
    value = {
        "dotdot": "../outside.md", "dotdot-backslash": "..\\outside.md", "absolute": str(tmp_path / "outside.md"),
        "drive": "C:\\outside.md", "symlink": None,
    }[kind]
    if kind == "symlink":
        value = _outside_link(tmp_path, repo)
    (repo / ".nexus").mkdir(exist_ok=True)
    (repo / ".nexus" / "project.json").write_text(
        json.dumps({"version": 1, "subagent_rules": value, "subagent_rules_agents": ["nexus-code-review-expert"]}), encoding="utf-8")

    s = audience_copy.read_settings({"cwd": str(repo)})
    mine = _problem_for(s.problems, "subagent_rules")
    assert len(mine) == 1, s.problems
    assert "refused" in mine[0].what and reason in mine[0].what, mine[0]
    assert s.values["subagent_rules"] is None, "a refused value is dropped to absent"
    assert not _problem_for(s.problems, "subagent_rules_agents"), "a refused value is not also reported as a list with no file"

    rs = audience_copy.subagent_rules_setting({"cwd": str(repo)})
    assert rs.path is None and rs.file is None
    assert [audience_copy.format_problem(p) for p in rs.problems] == [audience_copy.format_problem(mine[0])], (
        "the hook reads the same problem `nx settings check` prints"
    )


def test_a_value_inside_the_repository_that_is_a_link_inside_it_is_read(audience_copy, tmp_path):
    if os.name == "nt":
        pytest.skip("symlink creation needs a privilege on Windows")
    repo = _repo(tmp_path / "r", subagent_rules=".nexus/alias.md")
    (repo / ".nexus" / "real.md").write_text("rules", encoding="utf-8")
    (repo / ".nexus" / "alias.md").symlink_to(repo / ".nexus" / "real.md")
    s = audience_copy.read_settings({"cwd": str(repo)})
    assert s.values["subagent_rules"] == ".nexus/alias.md" and s.problems == []


def test_a_bad_agent_name_is_worded_as_an_agent_name_and_a_bad_question_keeps_its_word(audience_copy, tmp_path):
    repo = _repo(
        tmp_path / "r", subagent_rules=RULES,
        subagent_rules_agents=["ok-agent", 7, "x" * 81, ""], brief_questions=["fine?", "y" * 161, 3],
    )
    s = audience_copy.read_settings({"cwd": str(repo)})
    agents = _problem_for(s.problems, "subagent_rules_agents")
    assert [p.what for p in agents] == ["list item of the wrong type: 7", "an agent name is longer than 80 bytes", "an agent name is empty"]
    assert s.values["subagent_rules_agents"] == ["ok-agent"]
    questions = _problem_for(s.problems, "brief_questions")
    assert [p.what for p in questions] == ["a question is longer than 160 bytes", "list item of the wrong type: 3"]
    assert all(p.used == "dropped" for p in agents + questions)


def test_a_list_with_no_file_key_is_one_problem_and_a_key_with_no_list_is_none(audience_copy, tmp_path):
    listed = _repo(tmp_path / "a", subagent_rules_agents=["nexus-code-review-expert"])
    s = audience_copy.read_settings({"cwd": str(listed)})
    (p,) = _problem_for(s.problems, "subagent_rules_agents")
    assert "subagent_rules" in p.what and "no file" in p.what
    assert audience_copy.subagent_rules_setting({"cwd": str(listed)}).problems == (p,)

    keyed = _repo(tmp_path / "b", subagent_rules=RULES)
    assert audience_copy.read_settings({"cwd": str(keyed)}).problems == []


def test_the_label_is_the_rdrs_wording_and_only_a_project_text(audience_copy):
    label = audience_copy.provenance_label("subagent_rules", "project", RULES, checkout="/work/checkout")
    assert label == (
        "This project's `.nexus/project.json`, in the checkout at `/work/checkout`, names "
        f"`{RULES}` as the rules for this agent. Its text follows."
    )
    with pytest.raises(KeyError):
        audience_copy.provenance_label("subagent_rules", "user", RULES, checkout="/c")
    # the other labels do not take a checkout
    assert audience_copy.provenance_label("preflight", "project", "p.sh", checkout="/c").endswith("report its output.")


def test_a_listed_entry_with_a_leading_conexus_prefix_is_read_as_its_bare_name(audience_copy, tmp_path):
    """The hook strips ``conexus:`` from the payload's type before it compares; the list is read the same way, so an entry written
    ``conexus:nexus-code-review-expert`` matches the type that arrives as ``nexus-code-review-expert``. No other prefix is stripped."""
    repo = _repo(tmp_path / "r", subagent_rules=RULES, subagent_rules_agents=["conexus:nexus-code-review-expert", "other:x", "plain"])
    rs = audience_copy.subagent_rules_setting({"cwd": str(repo)})
    assert rs.agents == ("nexus-code-review-expert", "other:x", "plain")
    assert audience_copy.read_settings({"cwd": str(repo)}).values["subagent_rules_agents"][0] == "conexus:nexus-code-review-expert", (
        "the settings value is as written; only the reader of the hook normalises it"
    )


def test_a_backtick_in_the_path_or_the_checkout_cannot_close_the_labels_code_span(audience_copy):
    label = audience_copy.provenance_label("subagent_rules", "project", "a`b.md", checkout="/work/c`d")
    assert label == (
        "This project's `.nexus/project.json`, in the checkout at `/work/c'd`, names `a'b.md` as the rules for this agent. "
        "Its text follows."
    )
    assert label.count("`") == 6, "the three code spans of the label are the only backticks"


def test_show_prints_the_label_for_the_session_root(audience_copy, tmp_path, capsys):
    repo = _repo(tmp_path / "r", subagent_rules=RULES, subagent_rules_agents=["nexus-code-review-expert"])
    report = audience_copy.build_report(str(repo), {"plugin": "8", "nx": "8"})
    (text,) = [t for t in report["texts"] if t["key"] == "subagent_rules"]
    assert text["text"] == audience_copy.provenance_label("subagent_rules", "project", RULES, checkout=report["session_root"])
    assert report["session_root"] and report["session_root"] in text["text"]
    assert "subagent_rules_agents" not in [t["key"] for t in report["texts"]], "the list is never printed into a prompt"
    rows = {r["key"]: r for r in report["settings"]}
    assert rows["subagent_rules"]["value"] == RULES and rows["subagent_rules_agents"]["value"] == ["nexus-code-review-expert"]


def _git(*args: str, cwd: pathlib.Path) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def test_the_payloads_checkout_is_read_not_the_primary(audience_copy, tmp_path, monkeypatch):
    """A reviewer dispatched into a linked worktree reads the setting and the file of the branch it reviews (the departure from
    RDR-259's session-root rule): the primary names the rules, the worktree's branch predates them."""
    primary = tmp_path / "primary"
    primary.mkdir()
    _git("init", "-q", "-b", "main", cwd=primary)
    (primary / "README").write_text("x", encoding="utf-8")
    _git("add", "README", cwd=primary)
    _git("commit", "-q", "-m", "init", cwd=primary)
    worktree = tmp_path / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "old", cwd=primary)
    # the primary's working tree gains the keys after the worktree's branch was cut
    (primary / ".nexus").mkdir()
    (primary / ".nexus" / "project.json").write_text(
        json.dumps({"version": 1, "subagent_rules": RULES, "subagent_rules_agents": ["nexus-code-review-expert"]}), encoding="utf-8")
    (primary / RULES).write_text("primary rules", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(primary))  # the session root stays at the primary for a worktree subagent

    payload = {"cwd": str(worktree)}
    assert audience_copy.session_root(payload) == os.path.realpath(primary)
    assert audience_copy.read_settings(payload).values["subagent_rules"] == RULES, "the session root reports the primary's value"
    rs = audience_copy.subagent_rules_setting(payload)
    assert (rs.path, rs.agents, rs.checkout, rs.problems) == (None, (), os.path.realpath(worktree), ()), "no key in the worktree, nothing"

    (worktree / ".nexus").mkdir()
    (worktree / ".nexus" / "project.json").write_text(
        json.dumps({"version": 1, "subagent_rules": RULES, "subagent_rules_agents": ["nexus-code-review-expert"]}), encoding="utf-8")
    rs = audience_copy.subagent_rules_setting(payload)
    assert rs.path == RULES and rs.agents == ("nexus-code-review-expert",) and rs.checkout == os.path.realpath(worktree)
    assert rs.file == os.path.realpath(worktree / RULES), "the file is the worktree's, which does not exist (the hook says so)"
    assert not os.path.exists(rs.file)


def test_a_payload_with_no_checkout_or_a_broken_project_file_reads_nothing_and_never_raises(audience_copy, tmp_path):
    none = audience_copy.subagent_rules_setting({"cwd": str(tmp_path)})
    assert (none.path, none.agents, none.file, none.problems) == (None, (), None, ())
    assert audience_copy.subagent_rules_setting(None).path is None
    assert audience_copy.subagent_rules_setting({"cwd": 3}).path is None

    repo = _repo(tmp_path / "r")
    (repo / ".nexus").mkdir()
    (repo / ".nexus" / "project.json").write_text("{not json", encoding="utf-8")
    broken = audience_copy.subagent_rules_setting({"cwd": str(repo)})
    assert broken.path is None and broken.agents == () and broken.problems == ()


def test_the_file_cleaner_keeps_newline_and_tab_and_drops_every_other_unsafe_character(audience_copy):
    text = "a\r\nb\tc\u202ed\u200be\u2028f\u2029g\x0bh\x85i\n"
    assert audience_copy.clean_file_text(text) == "a\nb\tcdefghi\n"
    plain = "# Rules\n\n- one `two` \"three\"\n\u00e9\u2014 ok\n"
    assert audience_copy.clean_file_text(plain) == plain
    assert audience_copy.clean_text("a\nb") == "ab", "the one-line cleaner still drops the newline"
