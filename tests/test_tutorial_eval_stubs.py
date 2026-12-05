# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18.10, RDR-262; conexus/evals
# class: A
"""The tutorial evals (conexus/evals/p15, p16, n06, o33) rest on a stub `nx` that o33's fixture.sh writes to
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

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

# O(corpus) meta-test like test_eval_corpus_lint.py: it changes with conexus/evals, so it runs in the lint bucket.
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
