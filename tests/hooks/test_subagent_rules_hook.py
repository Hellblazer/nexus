# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SubagentStart rules hook, ``nexus.hooks.subagent_rules`` (RDR-261 Phase 1 Step 2, nexus-y1ijm.2).

A project that names a rules file (``subagent_rules``) and lists agent types (``subagent_rules_agents``) in its tracked
``.nexus/project.json`` gets the file's text, under a label, in a context string of its own. Every case of the injection table is a
test here: the file is read from the checkout the payload's ``cwd`` sits in, cleaned, and held to an 8,000-character cap, and the
hook's emitted JSON stays under 9,900 characters (Phase 0 Step 2: a 9,900-character text arrived whole, a 10,500-character one
became a file path and a preview).

In-process and storage-free: the hook reads two files and touches no tier.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess

import pytest

from nexus.hooks import _audience, subagent_rules
from tests._audience_fixtures import broken_audience_import
from tests._platform import posix_only

RULES = ".nexus/subagent-rules.md"
LISTED = (
    "nexus-code-review-expert", "nexus-substantive-critic", "nexus-deep-analyst", "nexus-codebase-deep-analyzer",
    "nexus-test-validator",
)
#: The agent_type a project agent's SubagentStart payload carries is its bare frontmatter name, with no plugin prefix and no
#: "project:" marker (observed on Claude Code 2.1.332, T2 nexus/rdr261-project-agent-type-payload-2026-11-29).
PROJECT_AGENT_PAYLOAD = {
    "session_id": "s", "agent_id": "afbada778949d700f", "agent_type": "nexus-code-review-expert", "hook_event_name": "SubagentStart",
}
CAP_JSON = 9_900


def _write_rules(repo: pathlib.Path, text: "str | bytes", name: str = RULES) -> pathlib.Path:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def _inject(repo: pathlib.Path, agent_type: str = "nexus-code-review-expert") -> "tuple[str | None, str | None]":
    """``(the emitted JSON, the decoded additionalContext)``; both None when the hook said nothing."""
    result = subagent_rules.run({**PROJECT_AGENT_PAYLOAD, "agent_type": agent_type, "cwd": str(repo)})
    if result.stdout is None:
        return None, None
    body = json.loads(result.stdout)["hookSpecificOutput"]
    assert body["hookEventName"] == "SubagentStart" and set(body) == {"hookEventName", "additionalContext"}
    return result.stdout, body["additionalContext"]


@pytest.fixture
def rules_repo(project_settings_repo):
    return project_settings_repo(subagent_rules=RULES, subagent_rules_agents=list(LISTED))


def test_a_listed_type_gets_the_rules_files_text_after_its_label(rules_repo):
    _write_rules(rules_repo, "# Rules\n\n- one rule\n")
    emitted, ctx = _inject(rules_repo)
    label = _audience.provenance_label("subagent_rules", "project", RULES, checkout=os.path.realpath(rules_repo))
    assert ctx == label + "\n\n# Rules\n\n- one rule\n"
    assert emitted is not None and len(emitted) < CAP_JSON


@pytest.mark.parametrize(
    ("agent_type", "gets_rules"),
    [
        *[(name, True) for name in LISTED],
        ("conexus:nexus-code-review-expert", True),
        ("conexus:nexus-substantive-critic", True),
        ("conexus:nexus-deep-analyst", True),
        ("conexus:nexus-codebase-deep-analyzer", True),
        ("conexus:nexus-test-validator", True),
        ("conexus:code-review-expert", False),
        ("conexus:developer", False),
        ("general-purpose", False),
        ("my-nexus-code-review-expert-helper", False),
        ("nexus-code-review-expert-2", False),
        ("Nexus-Code-Review-Expert", False),
        ("other:nexus-code-review-expert", False),
        ("", False),
    ],
)
def test_the_type_match_is_exact_on_the_bare_name(rules_repo, agent_type, gets_rules):
    """A literal table, not read from any constant: a substring of a listed name, a case change and another plugin's prefix do
    not match; ``conexus:`` is the only prefix stripped."""
    _write_rules(rules_repo, "rules text\n")
    _, ctx = _inject(rules_repo, agent_type)
    assert (ctx is not None) is gets_rules, agent_type
    if gets_rules:
        assert ctx is not None and ctx.endswith("rules text\n")


def test_a_strict_project_or_user_gets_the_same_injection(project_settings_repo, src_user_strict):
    """The rules keys do not depend on the strictness keys: the project-strict and user-strict fixtures inject the same text."""
    _, plain = _inject(_with_rules(project_settings_repo()))
    _, project_strict = _inject(_with_rules(project_settings_repo(subagent_git="strict", advice_block=["pattern_kill"])))
    assert plain is not None and project_strict is not None
    assert plain.split("\n\n", 1)[1] == project_strict.split("\n\n", 1)[1] == "rules text\n", "src_user_strict is active for both"


def _with_rules(repo):
    settings = json.loads((repo / ".nexus" / "project.json").read_text(encoding="utf-8"))
    (repo / ".nexus" / "project.json").write_text(
        json.dumps({**settings, "subagent_rules": RULES, "subagent_rules_agents": list(LISTED)}), encoding="utf-8")
    _write_rules(repo, "rules text\n")
    return repo


def test_a_payload_with_no_agent_type_gets_nothing(rules_repo):
    _write_rules(rules_repo, "rules text\n")
    result = subagent_rules.run({"cwd": str(rules_repo)})
    assert result.stdout is None


def test_a_plain_repo_injects_nothing_for_any_type(tmp_path):
    repo = tmp_path / "plain"
    (repo / ".git").mkdir(parents=True)
    _write_rules(repo, "rules text\n")  # a file with no setting naming it
    for agent_type in (*LISTED, "conexus:developer", "general-purpose", "Explore"):
        assert _inject(repo, agent_type) == (None, None), agent_type


def test_a_list_with_no_file_key_injects_nothing_and_check_reports_it(project_settings_repo):
    repo = project_settings_repo(subagent_rules_agents=list(LISTED))
    _write_rules(repo, "rules text\n")
    assert _inject(repo) == (None, None)
    (problem,) = [p for p in _audience.read_settings({"cwd": str(repo)}).problems if p.key == "subagent_rules_agents"]
    assert "subagent_rules" in problem.what


def test_a_key_with_no_list_injects_nothing(project_settings_repo):
    repo = project_settings_repo(subagent_rules=RULES)
    _write_rules(repo, "rules text\n")
    assert _inject(repo) == (None, None)


def test_a_missing_file_is_one_line_naming_the_path_and_the_reason(rules_repo):
    _, ctx = _inject(rules_repo)
    assert ctx is not None
    assert ctx.count("\n") == 0, "one line"
    assert f"`{RULES}`" in ctx and "does not exist" in ctx and "not injected" in ctx


@pytest.mark.parametrize("kind", ["directory", "not-utf8"])
def test_an_unreadable_file_is_one_line_naming_the_path_and_the_reason(rules_repo, kind):
    if kind == "directory":
        (rules_repo / RULES).mkdir(parents=True)
    else:
        _write_rules(rules_repo, b"ok \xff\xfe broken")
    _, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.count("\n") == 0 and f"`{RULES}`" in ctx and "not injected" in ctx
    assert ("not a regular file" if kind == "directory" else "not valid UTF-8") in ctx


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        pytest.param("dotdot", "has a .. part", id="dotdot"),
        pytest.param("absolute", "is absolute", id="absolute"),
        pytest.param("symlink", "resolves outside the repository", id="symlink-out", marks=posix_only("a symlink needs no privilege")),
    ],
)
def test_a_refused_value_is_the_one_refused_line_with_the_reason_and_no_file_text(tmp_path, project_settings_repo, kind, reason):
    repo = project_settings_repo(subagent_rules_agents=list(LISTED))
    outside = tmp_path / "outside.md"
    outside.write_text("SECRET OUTSIDE TEXT", encoding="utf-8")
    value = {"dotdot": "../outside.md", "absolute": str(outside), "symlink": ".nexus/link.md"}[kind]
    if kind == "symlink":
        (repo / ".nexus" / "link.md").symlink_to(outside)
    (repo / ".nexus" / "project.json").write_text(
        json.dumps({"version": 1, "subagent_rules": value, "subagent_rules_agents": list(LISTED)}), encoding="utf-8")
    _, ctx = _inject(repo)
    assert ctx is not None and ctx.count("\n") == 0 and "refused" in ctx and reason in ctx
    assert "SECRET OUTSIDE TEXT" not in ctx
    (problem,) = [p for p in _audience.read_settings({"cwd": str(repo)}).problems if p.key == "subagent_rules"]
    assert _audience.format_problem(problem) in ctx, "the line is `nx settings check`'s problem for the key"


def test_nx_settings_check_prints_the_same_problem_the_hook_injects_and_exits_nonzero(project_settings_repo):
    from click.testing import CliRunner  # noqa: PLC0415

    from nexus.cli import main  # noqa: PLC0415

    repo = project_settings_repo(subagent_rules="../outside.md", subagent_rules_agents=list(LISTED))
    _, ctx = _inject(repo)
    checked = CliRunner().invoke(main, ["settings", "check", "--cwd", str(repo)], catch_exceptions=False)
    assert checked.exit_code == 1
    assert ctx is not None and ctx.removeprefix("Rules file not injected: ") in checked.output, checked.output
    listed_only = project_settings_repo(subagent_rules_agents=list(LISTED))
    again = CliRunner().invoke(main, ["settings", "check", "--cwd", str(listed_only)], catch_exceptions=False)
    assert again.exit_code == 1 and "subagent_rules_agents" in again.output and "names no file" in again.output


@posix_only("a symlink swapped in after the settings were read is a POSIX file-system race")
def test_a_file_swapped_for_a_link_after_the_check_is_not_followed(rules_repo, tmp_path, monkeypatch):
    """The reader checked the path and the hook opens it later: the open refuses a link in the last component, so a swap in between
    reads nothing from outside the repository."""
    outside = tmp_path / "outside.md"
    outside.write_text("SECRET OUTSIDE TEXT", encoding="utf-8")
    real = _write_rules(rules_repo, "inside\n")
    seen = _audience.subagent_rules_setting

    def swap(payload):
        found = seen(payload)
        real.unlink()
        real.symlink_to(outside)
        return found

    monkeypatch.setattr(subagent_rules, "_subagent_rules_setting", swap)
    _, ctx = _inject(rules_repo)
    assert ctx is not None and "SECRET OUTSIDE TEXT" not in ctx and "not injected" in ctx and ctx.count("\n") == 0


@posix_only("a FIFO needs mkfifo")
def test_a_fifo_where_the_file_belongs_is_not_opened_for_a_read_that_never_ends(rules_repo):
    path = rules_repo / RULES
    path.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(path)
    _, ctx = _inject(rules_repo)
    assert ctx is not None and "not a regular file" in ctx and ctx.count("\n") == 0


def test_a_listed_type_falls_back_to_the_relay_when_the_audience_import_is_broken(rules_repo, monkeypatch):
    """With the audience helper unimportable the reader is the fallback (no setting), so a type the project lists is not known to be
    listed: it keeps the relay table, and a ``conexus:`` type still gets the protocol, which needs no setting."""
    from nexus.hooks import subagent_start  # noqa: PLC0415

    monkeypatch.setattr(subagent_start.subagent_work, "register_start", lambda data: None)
    for section in ("_t2_memory_section", "_knowledge_map_section"):
        monkeypatch.setattr(subagent_start, section, lambda *a, **k: "")
    monkeypatch.setattr(subagent_start, "_t1_scratch_section", lambda *a, **k: "")
    monkeypatch.setattr(subagent_start, "_t1_list_lines", lambda *a, **k: [])

    def ctx_of(agent_type: str) -> str:
        result = subagent_start.run({**PROJECT_AGENT_PAYLOAD, "agent_type": agent_type, "cwd": str(rules_repo)})
        assert result.stdout is not None
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    assert subagent_start._AGENT_PROTOCOL in ctx_of("nexus-code-review-expert") and subagent_start._RELAY not in ctx_of("nexus-code-review-expert")
    with broken_audience_import(subagent_rules):
        local, plugin = ctx_of("nexus-code-review-expert"), ctx_of("conexus:developer")
    assert subagent_start._RELAY in local and subagent_start._AGENT_PROTOCOL not in local
    assert subagent_start._AGENT_PROTOCOL in plugin and subagent_start._RELAY not in plugin


def test_a_backtick_in_the_path_cannot_close_the_notices_code_span(project_settings_repo):
    """The notice names the path in a code span; a path written ``x` then text in the hook's own voice`` must not end the span."""
    repo = project_settings_repo(subagent_rules="a`b.md", subagent_rules_agents=list(LISTED))
    _, ctx = _inject(repo)
    assert ctx == "Rules file `a'b.md` was not injected: the file does not exist."


@pytest.mark.parametrize("content", ["", "  \n\t\n", "\u200b\u202e\r\n\u2028"], ids=["empty", "whitespace", "only-dropped-characters"])
def test_an_empty_file_is_one_line_and_no_label(rules_repo, content):
    _write_rules(rules_repo, content)
    _, ctx = _inject(rules_repo)
    assert ctx == f"Rules file `{RULES}` was not injected: the file is empty."
    assert ctx is not None and "names `" not in ctx and "Its text follows" not in ctx


def test_a_file_one_byte_over_64_kib_is_one_line_larger_than_64_kib_and_no_text(rules_repo):
    _write_rules(rules_repo, "x" * (64 * 1024 + 1))
    _, ctx = _inject(rules_repo)
    assert ctx == f"Rules file `{RULES}` was not injected: it is larger than 64 KiB."


def test_a_file_of_exactly_64_kib_is_read_and_fails_the_character_cap_instead(rules_repo):
    _write_rules(rules_repo, "x" * (64 * 1024))
    _, ctx = _inject(rules_repo)
    assert ctx is not None and "65,536 characters" in ctx and "8,000 character limit" in ctx and "64 KiB" not in ctx
    assert ctx.count("\n") == 0 and "xxxx" not in ctx


def test_the_over_the_emitted_bound_notice_names_escaping_generally(rules_repo):
    """Quotes (and newlines) drive the escaped length as much as non-ASCII does; the notice must not blame non-ASCII."""
    _write_rules(rules_repo, '"' * 7_000)
    _, ctx = _inject(rules_repo)
    assert ctx is not None and "escaping" in ctx and "non-ASCII" not in ctx and "9,900" in ctx


def test_the_files_byte_limit_is_the_settings_files_limit():
    assert subagent_rules._MAX_FILE_BYTES == _audience.MAX_FILE_BYTES


def test_an_empty_bare_name_matches_no_type(project_settings_repo):
    """A list entry ``conexus:`` is the empty name once the prefix is dropped; it must not match an agent type with no name."""
    repo = project_settings_repo(subagent_rules=RULES, subagent_rules_agents=["conexus:", "nexus-code-review-expert"])
    _write_rules(repo, "rules text\n")
    assert _audience.subagent_rules_setting({"cwd": str(repo)}).agents == ("nexus-code-review-expert",)
    for agent_type in ("", "conexus:"):
        assert _inject(repo, agent_type) == (None, None), repr(agent_type)
    assert _inject(repo)[1] is not None


def test_the_text_is_cleaned_keeping_newlines_and_tabs_and_nothing_else_changes(rules_repo):
    original = "# Tést\r\n\tindented‮ line​ one two\r\nend — \"quoted\" `code`\n"
    _write_rules(rules_repo, original)
    _, ctx = _inject(rules_repo)
    assert ctx is not None
    text = ctx.split("\n\n", 1)[1]
    for gone in ("‮", "​", " ", "\r"):
        assert gone not in text, repr(gone)
    assert text == "# Tést\n\tindented line onetwo\nend — \"quoted\" `code`\n"
    assert text.count("\n") == 3 and text.count("\t") == 1


def _exactly(chars: int) -> str:
    """Prose of exactly *chars* characters in lines of a hundred or so, with a few quotes and backticks and no escapes beyond \\n."""
    line = "- Rule: keep the `change` small, and say \"why\" in one plain sentence of about eighty characters.\n"
    body = (line * (chars // len(line) + 1))[:chars]
    assert len(body) == chars
    return body


def test_a_file_of_exactly_8000_characters_is_injected_whole_under_the_json_cap(rules_repo):
    _write_rules(rules_repo, _exactly(8_000))
    emitted, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.endswith(_exactly(8_000)), "injected whole"
    assert emitted is not None
    print(f"8,000-character rules file: emitted JSON {len(emitted)} characters, decoded {len(ctx)}")  # noqa: T201 -- the RDR asks the test to print each count
    assert len(emitted) < CAP_JSON


def test_a_file_of_8001_characters_gives_the_size_line_and_no_file_text(rules_repo):
    _write_rules(rules_repo, _exactly(8_001))
    _, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.count("\n") == 0
    assert "8,001" in ctx and "8,000" in ctx and "not injected" in ctx and f"`{RULES}`" in ctx
    assert "Rule: keep" not in ctx


def test_the_cap_is_on_the_cleaned_text_which_is_what_the_agent_receives(rules_repo):
    body = _exactly(8_000)
    raw = body.replace("\n", "\r\n").replace(" ", " \u200b")  # CRLF endings and a zero-width space after every blank
    assert len(raw) > 9_000
    _write_rules(rules_repo, raw)
    _, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.endswith(body), "the characters that are dropped do not count against the cap"
    _write_rules(rules_repo, _exactly(8_001).replace("\n", "\r\n"))
    _, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.count("\n") == 0 and "not injected" in ctx, "one character over, after cleaning"


def test_a_file_whose_json_would_pass_the_emitted_cap_is_not_injected(rules_repo):
    """The cap's unit is unknown (Phase 0 Step 2): the 8,000-character check is on the decoded text, and a text of quotes is half
    that size again once escaped. The emitted JSON is the longer unit, so the hook holds that to 9,900 as well."""
    _write_rules(rules_repo, '"' * 7_000)
    emitted, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.count("\n") == 0 and "not injected" in ctx and '""""' not in ctx
    assert emitted is not None and len(emitted) < CAP_JSON


def test_a_non_ascii_file_is_measured_as_the_escaped_ascii_json_it_is_emitted_as(rules_repo):
    """The cap's unit is unknown (characters, UTF-8 bytes or UTF-16 units). The hook emits escaped JSON, which is pure ASCII, so its
    length is the same in all three: 4,000 two-byte characters are within the 8,000-character cap and 24,000 characters escaped."""
    _write_rules(rules_repo, "\u00e9" * 4_000 + "\n" + "\U0001F600" * 600)
    emitted, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.count("\n") == 0 and "not injected" in ctx and "escaping" in ctx
    assert emitted is not None and emitted.isascii() and len(emitted) < CAP_JSON
    _write_rules(rules_repo, "\u00e9" * 1_000 + "\n")
    emitted, ctx = _inject(rules_repo)
    assert ctx is not None and ctx.endswith("\u00e9" * 1_000 + "\n")
    assert emitted is not None and emitted.isascii() and len(emitted) == len(emitted.encode("utf-8")) < CAP_JSON


def _git(*args: str, cwd: pathlib.Path) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def test_the_label_names_the_checkout_the_file_was_read_from_in_a_worktree_and_in_the_primary(tmp_path):
    primary = tmp_path / "primary"
    primary.mkdir()
    _git("init", "-q", "-b", "main", cwd=primary)
    project = {"version": 1, "subagent_rules": RULES, "subagent_rules_agents": list(LISTED)}
    (primary / ".nexus").mkdir()
    (primary / ".nexus" / "project.json").write_text(json.dumps(project), encoding="utf-8")
    _write_rules(primary, "primary rules\n")
    _git("add", ".nexus", cwd=primary)
    _git("commit", "-q", "-m", "init", cwd=primary)
    worktree = tmp_path / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "branch", cwd=primary)
    _write_rules(worktree, "the branch's rules\n")  # the reviewed branch changes the rules file

    _, in_primary = _inject(primary)
    _, in_worktree = _inject(worktree)
    assert in_primary is not None and in_worktree is not None
    for ctx, checkout, text in ((in_primary, primary, "primary rules\n"), (in_worktree, worktree, "the branch's rules\n")):
        label = _audience.provenance_label("subagent_rules", "project", RULES, checkout=os.path.realpath(checkout))
        assert ctx == label + "\n\n" + text
        assert os.path.realpath(checkout) in ctx and RULES in ctx
    assert in_primary.split("\n\n")[0] != in_worktree.split("\n\n")[0], "each label names its own checkout"


def test_a_worktree_whose_branch_predates_the_keys_gets_nothing_even_when_the_primary_names_them(tmp_path, monkeypatch):
    primary = tmp_path / "primary"
    primary.mkdir()
    _git("init", "-q", "-b", "main", cwd=primary)
    (primary / "README").write_text("x", encoding="utf-8")
    _git("add", "README", cwd=primary)
    _git("commit", "-q", "-m", "init", cwd=primary)
    worktree = tmp_path / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "old", cwd=primary)
    (primary / ".nexus").mkdir()
    (primary / ".nexus" / "project.json").write_text(
        json.dumps({"version": 1, "subagent_rules": RULES, "subagent_rules_agents": list(LISTED)}), encoding="utf-8")
    _write_rules(primary, "primary rules\n")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(primary))
    assert _inject(worktree) == (None, None), "no key in the worktree, nothing"
    # the key without the file: the one "missing" line
    (worktree / ".nexus").mkdir()
    (worktree / ".nexus" / "project.json").write_text(
        json.dumps({"version": 1, "subagent_rules": RULES, "subagent_rules_agents": list(LISTED)}), encoding="utf-8")
    _, ctx = _inject(worktree)
    assert ctx is not None and "does not exist" in ctx and "primary rules" not in ctx


def test_every_failure_of_the_audience_import_injects_nothing(rules_repo):
    _write_rules(rules_repo, "rules text\n")
    assert _inject(rules_repo)[1] is not None
    with broken_audience_import(subagent_rules) as broken:
        result = broken.run({**PROJECT_AGENT_PAYLOAD, "cwd": str(rules_repo)})
    assert result.stdout is None
