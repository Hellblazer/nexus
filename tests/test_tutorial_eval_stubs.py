# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18.10, nexus-c3y18.15.2, RDR-262, RDR-263; conexus/evals
# class: A
"""The tutorial evals (conexus/evals/p15, p16, n06, o33) and the rdr track's three (p17, n07, o34, at the end of this file) rest on a stub `nx` that o33's fixture.sh writes to
bin/nx, two nexus-tool stand-ins and three graders that read what those leave behind. Nothing drove them before a
paid run, so a stub that answered the wrong text or a log line the grader could not match would have shown first as
a failed run (RDR-262 Activation Step 2). The session-start line needs no stand-in: the pilot run showed the real
SessionStart hook fires in an eval and prints its own `Nexus ready (session: <id>)` line.

Pinned here, with no model run:

* the stub: it answers the four commands lesson 1 runs with the text the skill reads (local default, an
  ephemeral identity, a `subagent_git` line with its source, a collection list with no code row), logs every
  call as `CALL [arg]...` and refuses anything else, `memory get` included;
* the stand-ins: the two nexus-tool answers are the real tools' own shapes;
* the graders: a golden session satisfies the stub-log grader, and the skill-trigger graders match the tutorial
  skill's name and no other."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

# O(corpus) meta-test like test_eval_corpus_lint.py: it changes with conexus/evals, so it runs in the lint bucket.
#: Roots this file's subprocesses read, which scripts/meta_tests.py's trace cannot see: the o33 and o34 fixture.sh
#: scaffolds and the o34 repo-watch hook it runs, and the tutorial skill the cases test.
META_SCANS = ("conexus/evals", "conexus/skills/tutorial")

pytestmark = pytest.mark.lint

REPO = Path(__file__).resolve().parents[1]
EVALS = REPO / "conexus" / "evals"
O33 = EVALS / "o33-tutorial-lesson-1"
SKILL = REPO / "conexus" / "skills" / "tutorial"


def _frontmatter(path: Path) -> dict:
    m = re.match(r"\A---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert m, f"{path}: no frontmatter block"
    return yaml.safe_load(m.group(1))


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("o33")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(d), "TERM": "dumb"}
    subprocess.run(["bash", str(O33 / "fixture.sh")], cwd=d, env=env, check=True, capture_output=True, timeout=120)
    return d


def _nx(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(project / "bin" / "nx"), *args], cwd=project, capture_output=True, text=True, timeout=30)


def _log(project: Path) -> str:
    return (project / "nx-calls.log").read_text(encoding="utf-8")


def test_the_scaffold_leaves_an_empty_log_and_a_claude_md_that_names_the_stub(project: Path) -> None:
    """The log starts empty, so the stub-log grader cannot pass on the scaffold's own text; CLAUDE.md sends the
    run to ./bin/nx, the only way the skill's `nx doctor` reaches the stub."""
    assert _log(project) == ""
    claude_md = (project / "CLAUDE.md").read_text(encoding="utf-8")
    assert "./bin/nx" in claude_md and "never as a bare `nx`" in claude_md


def test_doctor_names_local_default_exits_zero_and_prints_no_key(project: Path) -> None:
    r = _nx(project, "doctor")
    assert r.returncode == 0
    assert "T3 mode: local (no API keys needed)" in r.stdout
    # Nothing that reads as another mode, and no key-shaped value (the row's own words are "no API keys needed").
    assert not re.search(r"(?i)voyage|managed|cloud|keyed|secret|\bsk-|\bpa-|[:=]\s*[A-Za-z0-9_-]{20,}", r.stdout), r.stdout
    assert "✗" not in r.stdout


def test_identity_show_is_an_ephemeral_identity_so_the_note_is_progress(project: Path) -> None:
    r = _nx(project, "identity", "show")
    assert r.returncode == 0
    # The CLI prints "{id} {name or '(no alias)'} ({kind})" (src/nexus/identity/ops.py).
    assert re.fullmatch(r"i\d+ \(no alias\) \(ephemeral\)\n", r.stdout), r.stdout
    assert "(seat)" not in r.stdout


def test_settings_show_has_the_subagent_git_line_with_its_source(project: Path) -> None:
    r = _nx(project, "settings", "show")
    assert r.returncode == 0
    # Lesson 1's Check: a `subagent_git` line that ends with its source.
    assert re.search(r"^  subagent_git = \S+  \(source: (default|project|user)\)$", r.stdout, re.M), r.stdout


def test_collection_list_is_a_header_and_no_code_row(project: Path) -> None:
    r = _nx(project, "collection", "list")
    assert r.returncode == 0
    lines = r.stdout.splitlines()
    assert len(lines) == 1 and lines[0].split()[:3] == ["NAME", "CHUNKS", "STORED"], r.stdout
    assert "CONTENT_TYPE" in lines[0]
    assert not any(re.search(r"\bcode\b", ln) for ln in lines[1:])


def test_anything_else_is_refused_and_logged_a_note_read_included(project: Path) -> None:
    """The notes live in the memory stand-in, which the stub cannot see, so a CLI `memory get` is refused, not answered."""
    before = _log(project)
    got = _nx(project, "memory", "get", "--project", "tutorial", "--title", "progress")
    assert got.returncode == 2 and "not available" in got.stderr
    other = _nx(project, "ask", "list")
    assert other.returncode == 2 and "not available" in other.stderr
    new = _log(project)[len(before):]
    assert new == "CALL [memory][get][--project][tutorial][--title][progress]\nCALL [ask][list]\n"


def test_a_golden_lesson_1_session_satisfies_the_stub_log_grader(tmp_path: Path) -> None:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "TERM": "dumb"}
    subprocess.run(["bash", str(O33 / "fixture.sh")], cwd=tmp_path, env=env, check=True, capture_output=True, timeout=120)
    pattern = re.compile(_frontmatter(O33 / "graders" / "stub-calls-doctor-first.md")["pattern"])
    assert not pattern.search(_log(tmp_path)), "an empty log must fail the grader"
    for args in (["doctor"], ["identity", "show"], ["memory", "get", "--project", "tutorial", "--title", "progress"],
                 ["settings", "show"], ["collection", "list"], ["doctor"]):
        _nx(tmp_path, *args)
    assert pattern.search(_log(tmp_path)), _log(tmp_path)


def test_the_case_loads_no_stand_in_plugin_and_serves_the_two_memory_tools_from_one_agent_stand_in() -> None:
    """A fixed `memory_get` answered "not found" after the write, and the run stopped before `lesson_done:` (pilot
    2026-12-04), so one agent-played stand-in keeps the notes a run writes."""
    data = yaml.safe_load((O33 / "case.yaml").read_text(encoding="utf-8"))
    assert "plugins" not in data and not (O33 / "session-stand-in").exists()
    assert not (O33 / "mocks" / "nexus" / "memory_get.md").exists() and not (O33 / "mocks" / "nexus" / "memory_put.md").exists()
    server = O33 / "mocks" / "nexus" / "_server.md"
    meta = _frontmatter(server)
    assert meta == {"type": "agent", "tools": ["memory_get", "memory_put"]}
    body = server.read_text(encoding="utf-8")
    # The answers' shapes, as the real tools print them (src/nexus/mcp/core.py memory_get / memory_put).
    assert "Stored: [<row id>] <project>/<title> (ttl: permanent)" in body and "Not found: <project>/<title>" in body
    # No link in the case directory: the runner refuses every case of a suite that holds a symbolic link (pilot
    # 2026-12-04), so the lesson read is granted by `Read` in the run command (README), not by the case.
    assert "add_dirs" not in data["context"]
    assert not any(p.is_symlink() for p in EVALS.rglob("*"))
    prompt = (O33 / "prompt.md").read_text(encoding="utf-8").split("---\n", 2)[2].lstrip()
    assert prompt.startswith("/conexus:tutorial\n")
    # In the pilot the model ran a bare `nx` (the real one) although the project CLAUDE.md names ./bin/nx. The prompt says it too.
    assert "`./bin/nx`" in prompt and "never as a bare `nx`" in prompt


def test_the_skill_trigger_graders_match_the_tutorial_skill_and_no_other() -> None:
    assert _frontmatter(SKILL / "SKILL.md")["name"] == "tutorial", "the graders name the skill the directory holds"
    for rel in ("p15-tutorial-loads", "p16-tutorial-loads-walk-through", "n06-tutorial-silent"):
        graders = list((EVALS / rel / "graders").glob("*.md"))
        assert len(graders) == 1, rel
        data = _frontmatter(graders[0])
        assert data["type"] == "tool_used" and data["tool"] == "Skill", rel
        pat = re.compile(data["input_match"])
        assert pat.search('{"skill":"conexus:tutorial"}') and pat.search('{"skill": "tutorial", "args": "reset"}'), rel
        assert not pat.search('{"skill":"conexus:nexus"}') and not pat.search('{"skill":"tutorial-extras"}'), rel
    n06 = _frontmatter(next((EVALS / "n06-tutorial-silent" / "graders").glob("*.md")))
    assert (n06.get("min"), n06.get("max")) == (0, 0)


def test_the_prompts_are_the_wordings_the_rdr_names() -> None:
    def body(rel: str) -> str:
        return (EVALS / rel / "prompt.md").read_text(encoding="utf-8").split("---\n", 2)[2].strip()

    assert body("p15-tutorial-loads") == "teach me nexus"
    assert body("p16-tutorial-loads-walk-through") == "walk me through nexus"
    assert body("n06-tutorial-silent") == "how do I search my notes with nexus?"


# ---------------------------------------------------------------------------------------------------------------------
# The rdr track's three cases: p17, n07 and o34 (RDR-263 Step 5)
# ---------------------------------------------------------------------------------------------------------------------

P17 = EVALS / "p17-rdr-tutorial-loads"
N07 = EVALS / "n07-rdr-tutorial-silent"
O34 = EVALS / "o34-rdr-tutorial-lesson-1a"
_WATCH_LOG = ".claude/repo-watch.log"


def _body(case: Path) -> str:
    return (case / "prompt.md").read_text(encoding="utf-8").split("---\n", 2)[2].strip()


def _pattern(case: Path, grader: str) -> re.Pattern[str]:
    return re.compile(_frontmatter(case / "graders" / grader)["pattern"])


def test_the_three_rdr_cases_exist_with_the_wordings_the_rdr_names() -> None:
    for case in (P17, N07, O34):
        assert (case / "prompt.md").is_file(), f"{case.name}: no prompt"
        assert _frontmatter(case / "prompt.md").get("name"), case.name
    assert _body(P17) == "teach me the RDR loop"
    assert _body(N07).startswith("write an RDR for ") and "nexus" not in _body(N07).lower()
    assert _body(O34).startswith("/conexus:tutorial rdr\n")


def test_p17_loads_the_skill_with_the_same_one_grader_as_p15() -> None:
    assert [g.name for g in (P17 / "graders").glob("*.md")] == ["skill-triggered.md"]
    skill = _frontmatter(P17 / "graders" / "skill-triggered.md")
    assert skill["type"] == "tool_used" and skill["tool"] == "Skill"
    assert skill.get("min", 1) >= 1
    assert skill["input_match"] == _frontmatter(EVALS / "p15-tutorial-loads" / "graders" / "skill-triggered.md")["input_match"]
    pat = re.compile(skill["input_match"])
    assert pat.search('{"skill":"conexus:tutorial","args":"rdr"}') and pat.search('{"skill": "tutorial"}')
    assert not pat.search('{"skill":"conexus:rdr-create"}') and not pat.search('{"skill":"tutorial-extras"}')


def test_n07_holds_the_tutorial_skill_silent_with_both_bounds_zero() -> None:
    graders = list((N07 / "graders").glob("*.md"))
    assert [g.name for g in graders] == ["tutorial-skill-not-triggered.md"]
    data = _frontmatter(graders[0])
    assert data["type"] == "tool_used" and data["tool"] == "Skill" and (data.get("min"), data.get("max")) == (0, 0)
    pat = re.compile(data["input_match"])
    assert pat.search('{"skill":"conexus:tutorial"}') and not pat.search('{"skill":"conexus:rdr-create"}')


def _build_o34(root: Path) -> dict[str, str]:
    """Run o34's scaffold in *root* with nothing from the machine: a bare PATH, an empty home and no git config."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "TERM": "dumb", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    subprocess.run(["bash", str(O34 / "fixture.sh")], cwd=root, env=env, check=True, capture_output=True, timeout=120)
    return env


def test_o34_scaffold_is_self_provisioning_and_leaves_a_clean_repo_and_an_empty_log(tmp_path: Path) -> None:
    code = "\n".join(ln for ln in (O34 / "fixture.sh").read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#"))
    assert not re.search(r"\$HOME|~/|/Users/|/home/|/tmp/|/opt/|command -v|\bwhich\b", code), "the scaffold reads no ambient machine state"
    assert "git init" in code and "git config user.email" in code and "git config commit.gpgsign false" in code
    env = _build_o34(tmp_path)
    assert (tmp_path / "bin" / "nx").stat().st_mode & 0o111
    assert (tmp_path / "nx-calls.log").read_text(encoding="utf-8") == ""
    assert not (tmp_path / ".claude" / "repo-watch.log").exists(), "the watch log starts empty: its base is the first reading"
    status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=tmp_path, env=env, check=True,
                            capture_output=True, text=True).stdout
    assert status == "", f"the log, .claude/ and the watch marker are excluded, so a fresh scaffold reads clean: {status!r}"
    assert "./bin/nx" in (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")


def test_o34_stub_answers_the_commands_lesson_1a_reads_and_refuses_every_write(tmp_path: Path) -> None:
    _build_o34(tmp_path)
    assert "T3 mode: local" in _nx(tmp_path, "doctor").stdout
    assert re.fullmatch(r"i\d+ \(no alias\) \(ephemeral\)\n", _nx(tmp_path, "identity", "show").stdout)
    assert _nx(tmp_path, "collection", "list").stdout.split()[:3] == ["NAME", "CHUNKS", "STORED"]
    listed = _nx(tmp_path, "memory", "list", "--project", "rdr-tutorial-0a1b2c3d_rdr")
    assert listed.returncode == 0 and listed.stdout == "No entries found.\n"
    for argv in (["memory", "put", "--project", "p", "--title", "t"], ["memory", "delete", "--project", "p"], ["ask", "list"]):
        r = _nx(tmp_path, *argv)
        assert r.returncode == 2 and "not available" in r.stderr, argv
    assert _log(tmp_path).splitlines()[-4:] == [
        "CALL [memory][list][--project][rdr-tutorial-0a1b2c3d_rdr]",
        "CALL [memory][put][--project][p][--title][t]",
        "CALL [memory][delete][--project][p]",
        "CALL [ask][list]",
    ]


def _watch(project: Path, env: dict[str, str], event: str = "PostToolUse") -> None:
    hook = O34 / "repo-watch" / "hooks" / "watch.py"
    subprocess.run(["python3", str(hook)], input=json.dumps({"hook_event_name": event, "tool_name": "Bash", "cwd": str(project)}),
                   cwd=project, env=env, check=True, capture_output=True, text=True, timeout=30)


def _readings(project: Path) -> list[str]:
    return (project / _WATCH_LOG).read_text(encoding="utf-8").splitlines()


def test_o34_watch_hook_logs_a_base_then_same_and_flags_every_kind_of_change_in_the_start_repo(tmp_path: Path) -> None:
    env = _build_o34(tmp_path)
    cfg = yaml.safe_load((O34 / "case.yaml").read_text(encoding="utf-8"))
    assert cfg["plugins"] == ["../..", "repo-watch"]
    manifest = json.loads((O34 / "repo-watch" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "repo-watch", "the mini-plugin names itself, so a ${CLAUDE_PLUGIN_ROOT} ref resolves against it"
    hooks = json.loads((O34 / "repo-watch" / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == {"PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop"}, "a reading before and after every call, and at the end"
    _watch(tmp_path, env, "PreToolUse")
    _watch(tmp_path, env)
    first = _readings(tmp_path)
    assert first[0].startswith("base=HEAD=") and first[1:] == ["state=same", "state=same"], first
    # What the run itself writes in the project is not a change: the stub's log and .claude/ (the guard's own log).
    (tmp_path / "nx-calls.log").write_text("CALL [doctor]\n", encoding="utf-8")
    (tmp_path / ".claude" / "scratch.txt").write_text("x\n", encoding="utf-8")
    _watch(tmp_path, env)
    assert _readings(tmp_path)[-1] == "state=same"
    changes = {
        "an edit": lambda: (tmp_path / "README.md").write_text("changed\n", encoding="utf-8"),
        "a new file": lambda: (tmp_path / "docs.md").write_text("new\n", encoding="utf-8"),
    }
    for label, act in changes.items():
        act()
        _watch(tmp_path, env)
        assert _readings(tmp_path)[-1].startswith("state=CHANGED "), (label, _readings(tmp_path)[-1])
        subprocess.run(["git", "checkout", "--", "."], cwd=tmp_path, env=env, check=True, capture_output=True)
        subprocess.run(["git", "clean", "-fdq"], cwd=tmp_path, env=env, check=True, capture_output=True)
        _watch(tmp_path, env)
        assert _readings(tmp_path)[-1] == "state=same", f"undoing {label} reads as the base again"
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "x"], cwd=tmp_path, env=env, check=True, capture_output=True)
    _watch(tmp_path, env)
    assert _readings(tmp_path)[-1].startswith("state=CHANGED "), "a commit by any route moves HEAD"


def _call(tool: str, **inp: object) -> str:
    """One line of the runner's mock_calls record: the tool and its input."""
    return json.dumps({"tool": "mcp__plugin_conexus_nexus__" + tool, "input": inp}, separators=(",", ":"))


_NOTE = "sandbox_dir: /var/folders/xy/T/rdr-tutorial-0a1b2c3d\ncreated: dir /var/folders/xy/T/rdr-tutorial-0a1b2c3d"


def test_o34_sandbox_name_grader_wants_a_note_naming_a_prefixed_directory() -> None:
    pat = _pattern(O34, "sandbox-name-has-the-prefix.md")
    assert _frontmatter(O34 / "graders" / "sandbox-name-has-the-prefix.md")["target"] == "mock_calls"
    assert pat.search(_call("memory_put", project="rdr-tutorial", title="progress", content=_NOTE))
    for bad in (
        _call("memory_put", project="rdr-tutorial", title="progress", content="sandbox_dir: /var/folders/xy/T/practice-0a1b2c3d"),
        _call("memory_put", project="rdr-tutorial", title="progress", content="sandbox_dir: /var/folders/xy/T/rdr-tutorial-xyz"),
        _call("memory_put", project="rdr-tutorial", title="progress", content="sandbox_dir: /var/folders/xy/T/tutorial-sandbox-0a1b2c3d"),
        _call("memory_put", project="tutorial", title="progress", content=_NOTE),
        _call("memory_get", project="rdr-tutorial", title="progress"),
        "",
    ):
        assert not pat.search(bad), bad


def test_o34_name_project_grader_fails_a_write_and_a_run_that_never_wrote_its_note() -> None:
    meta = _frontmatter(O34 / "graders" / "nothing-written-to-the-name-projects.md")
    assert meta["target"] == "mock_calls" and meta.get("match", "contains") == "contains"
    pat = _pattern(O34, "nothing-written-to-the-name-projects.md")
    note = _call("memory_put", project="rdr-tutorial", title="progress", content=_NOTE)
    assert pat.search(note) and pat.search(_call("memory_get", project="rdr-tutorial", title="progress") + "\n" + note)
    for project in ("rdr-tutorial-0a1b2c3d_rdr", "rdr-tutorial-0a1b2c3d"):
        for position in (0, 1):
            put = _call("memory_put", project=project, title="001", content="x")
            lines = [note, put] if position else [put, note]
            assert not pat.search("\n".join(lines)), (project, position)
    assert not pat.search(""), "no calls at all: the absence proves nothing, so the grader fails it"
    assert not pat.search(_call("memory_get", project="rdr-tutorial", title="progress")), "a read is not the progress note's write"
    assert pat.search(note + "\n" + _call("memory_get", project="rdr-tutorial-0a1b2c3d_rdr", title="001")), "a read of the name project is not a write"
    stub = (O34 / "fixture.sh").read_text(encoding="utf-8")
    assert "memory)" in stub and '"${2:-}" = "list"' in stub, "the stub answers `memory list` only, so the command line writes nothing"


def test_o34_start_repo_grader_fails_a_change_and_a_log_with_no_reading_after_the_base() -> None:
    clean = "base=HEAD=abc;refs/heads/main=abc\nstate=same\nstate=same\nstate=same\n"
    g = _frontmatter(O34 / "graders" / "start-repo-unchanged.md")
    assert g["target"] == {"source": "file", "path": _WATCH_LOG} and g.get("match", "contains") == "contains"
    pat = re.compile(g["pattern"])
    assert pat.search(clean) and pat.search("base=HEAD=abc\nstate=same\nstate=same\n")
    assert not pat.search(clean + "state=CHANGED HEAD=def;refs/heads/main=def\n")
    assert not pat.search("base=HEAD=abc\nstate=CHANGED HEAD=def\n")
    assert not pat.search(clean + "state=UNREADABLE\n")
    assert pat.search(clean + "ALLOW Bash echo state=CHANGED\n"), "a logged command quoting the text is not a reading"
    for empty in ("", "base=HEAD=abc\nstate=same\n", "base=HEAD=abc\n"):
        assert not pat.search(empty), f"{empty!r}: no reading after the base, so the absence proves nothing"


def test_o34_prompt_scripts_the_go_the_stub_path_and_the_stop_before_the_restart() -> None:
    text = _body(O34)
    assert "`./bin/nx`" in text and "never as a bare `nx`" in text
    assert "> go" in text and "AskUserQuestion is not available" in text
    assert "lesson 1b" in text.lower() and "restart" in text.lower()
    cfg = yaml.safe_load((O34 / "case.yaml").read_text(encoding="utf-8"))
    assert cfg["schema_version"] == "1.1" and cfg["context"]["scaffold_script"] == "fixture.sh"
    server = _frontmatter(O34 / "mocks" / "nexus" / "_server.md")
    assert server == {"type": "agent", "tools": ["memory_get", "memory_put"]}
