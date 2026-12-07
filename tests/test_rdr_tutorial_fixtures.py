# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial/rdr
# class: U
"""RDR-263 drift test, step 2: the fixtures under ``rdr/fixtures/``.

* every fixture file exists and is in the release ledger; the program cuts a greeting at 40 characters and the vendored
  helper never reads that limit; the draft states the limit two ways (40 and 80) and passes Layer 1;
* the lesson 2 entries have rdr-research shape; the template frontmatter is the one the critique line numbers assume;
* the three critiques tally to a Critical in round 1 and none in round 2 and in the copy's round 1, and each is labelled a
  fixture before its findings; the real verdict command gives BLOCKED, PASSED, PASSED for them;
* the round-1 ``Sites:`` line names both sections, and each line holds the text the critique quotes;
* fixture copy 002 is the draft with the contradiction resolved, and its plan has exactly one step-like subheading;
* the fixtures name no bead id, person, host or branch; the copy's two status flips are frontmatter only to the close
  skill's body-change filter.

Shared helpers: tests/_rdr_tutorial_common.py.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._rdr_tutorial_common import (
    _FIX,
    _TEMPLATE,
    _frontmatter_of,
    _fx,
    _ledger_text,
    _lesson_3_file,
    _section,
)

pytestmark = pytest.mark.lint

_FIXTURE_FILES = [
    "greet",
    "vendor/split_lines",
    "draft-001.md",
    "lesson2-key-discoveries.md",
    "critique-001-r1.md",
    "critique-001-r2.md",
    "fixture-002.md",
    "critique-002-r1.md",
]

_FRONT_001 = """---
title: "Where greet reads its greeting from"
id: RDR-001
type: Feature
status: draft
priority: medium
author: learner
reviewed-by:
created: 2026-12-06
accepted_date:
related_issues: []
---

"""


def _git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway git repository with ``docs/rdr``, as the cwd, so the real preamble commands can read an RDR file."""
    import subprocess

    root = tmp_path / "practice"
    (root / "docs" / "rdr").mkdir(parents=True)
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    monkeypatch.chdir(root)
    return root


def _accept_step_count(root: Path, number: str, text: str) -> int:
    """The step count ``nx rdr preamble rdr-accept`` detects: the real counter, not a copy of its regexes.

    Accept offers the planning handoff by default and makes it mandatory at 2 or more; the track needs 1.
    """
    from click.testing import CliRunner

    from nexus.commands.rdr import rdr

    (root / "docs" / "rdr" / f"{number}-where-greet-reads-its-greeting-from.md").write_text(text, encoding="utf-8")
    result = CliRunner().invoke(rdr, ["preamble", "rdr-accept", "--", number])
    assert result.exit_code == 0, result.output
    m = re.search(r"\*\*Step count detected:\*\* (\d+)", result.output)
    assert m, result.output
    return int(m.group(1))

_LAYER_1 = [
    ("Problem Statement", ["Enumerated gaps to close"]),
    ("Context", ["Background", "Technical Environment"]),
    ("Research Findings", ["Investigation", "Key Discoveries"]),
    ("Proposed Solution", ["Approach", "Technical Design"]),
    ("Alternatives Considered", []),
    ("Trade-offs", ["Consequences", "Risks and Mitigations"]),
    ("Implementation Plan", []),
    ("Finalization Gate", []),
]


def _assert_layer_1(text: str) -> None:
    """Every item of the gate skill's Layer 1 list is present and non-empty (checked from the file as it stands)."""
    for heading, subs in _LAYER_1:
        assert re.search(rf"^## {re.escape(heading)}$", text, re.M), heading
        assert _section(text, heading).strip(), f"{heading} is empty"
        for sub in subs:
            assert _section(text, sub, 3).strip() or _section(text, sub, 4).strip(), f"{heading} / {sub} is empty"
    alt = _section(text, "Alternatives Considered")
    for part in ("**Pros**", "**Cons**", "**Reason for rejection**"):
        assert part in alt, part
    plan = _section(text, "Implementation Plan")
    assert re.search(r"^### (?:Phase|Step|Stage) \d+", plan, re.M), "no numbered Phase/Step/Stage"
    gate = _section(text, "Finalization Gate")
    assert "[" not in gate.replace("[ ]", ""), "template placeholder left in the Finalization Gate"
    assert re.search(r"^#{3,5} Gap \d+:", _section(text, "Problem Statement"), re.M)


def test_the_fixture_files_exist() -> None:
    missing = [n for n in _FIXTURE_FILES if not (_FIX / n).is_file()]
    assert not missing, missing


def test_greet_cuts_at_40_and_split_lines_does_not_touch_the_limit() -> None:
    greet = _fx("greet")
    assert re.search(r"\b40\b", greet) and not re.search(r"\b80\b", greet)
    assert greet.startswith("#!")
    split = _fx("vendor/split_lines")
    assert not re.search(r"\b(40|80)\b", split), "the vendored helper must not name greet's limit"
    assert "greet" not in split.lower()


def test_the_draft_states_the_limit_two_ways() -> None:
    body = _fx("draft-001.md")
    assert re.search(r"cuts every greeting at 40 characters", _section(body, "Proposed Solution"))
    plan = _section(body, "Implementation Plan")
    assert re.search(r"cuts every greeting at 80 characters", plan)
    # the limit appears in exactly those two sites, so the critique's Sites line is the whole set
    assert len(re.findall(r"\b(?:40|80)\b", body)) == 2


def test_the_draft_passes_layer_1_and_has_one_step_like_subheading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = _fx("draft-001.md")
    _assert_layer_1(body)
    assert _accept_step_count(_git_repo(tmp_path, monkeypatch), "001", _FRONT_001 + body) == 1
    assert not body.startswith("---"), "the draft is body only: lesson 1b keeps the frontmatter rdr-create wrote"


def test_the_lesson_2_entries_have_rdr_research_shape() -> None:
    lines = _fx("lesson2-key-discoveries.md").splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("- **✅ Verified** (spike) — ") and lines[2].startswith("- **❓ Assumed** (docs only) — ")
    assert lines[1].startswith("  *Source: ") and lines[3].startswith("  *Source: ")
    assert "split_lines" in lines[0] and "users keep" in lines[2].lower()


def test_the_template_frontmatter_is_the_one_the_critique_lines_assume() -> None:
    front = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8"))
    assert len(front) == 12, "the template frontmatter changed length: the r1 Sites line numbers move with it"


def _tally(name: str):
    from nexus.commands.rdr import _critique_tally

    return _critique_tally(_fx(name))


def _outcome(name: str, round_no: int) -> str:
    from nexus.tables.review_rounds import rule_for

    tally = _tally(name)
    assert rule_for("rdr-gate", round_no).blocks_on == "any-critical"
    return "BLOCKED" if len(tally.criticals) > 0 else "PASSED"


def test_critique_001_r1_has_a_critical_and_blocks() -> None:
    tally = _tally("critique-001-r1.md")
    assert len(tally.criticals) >= 1
    assert tally.reported_critical == len(tally.criticals) and tally.reported_significant == len(tally.significants)
    assert tally.reported_outcome == "blocked"
    assert _outcome("critique-001-r1.md", 1) == "BLOCKED"


def test_critique_001_r2_and_002_r1_have_no_critical_and_pass() -> None:
    for name, rnd in (("critique-001-r2.md", 2), ("critique-002-r1.md", 1)):
        tally = _tally(name)
        assert tally.criticals == [], name
        assert tally.reported_critical == 0 and tally.reported_outcome == "passed", name
        assert tally.reported_significant == len(tally.significants), name
        assert _outcome(name, rnd) == "PASSED", name


def test_every_critique_is_labelled_a_fixture_before_its_findings() -> None:
    for name in ("critique-001-r1.md", "critique-001-r2.md", "critique-002-r1.md"):
        text = _fx(name)
        first_heading = next(ln for ln in text.splitlines() if ln.startswith("#"))
        assert "fixture" in first_heading.lower(), name
        assert "no critic ran" in text.lower(), name
        # the label sits before the Critical section: a heading between the section and its issues would end it
        assert text.lower().index("fixture") < text.index("## Critical Issues"), name


def test_r1_sites_line_names_both_sections_and_each_line_holds_the_quoted_text() -> None:
    text = _fx("critique-001-r1.md")
    sites = next(ln for ln in text.splitlines() if ln.startswith("- **Sites**:"))
    found = re.findall(r"([A-Z][A-Za-z ]+?), line (\d+): \"([^\"]+)\"", sites)
    assert [f[0] for f in found] == ["Technical Design", "Implementation Plan"], sites
    file_lines = _lesson_3_file()
    for section, number, quoted in found:
        line = file_lines[int(number) - 1]
        assert quoted in line, (section, number, line)
        # and the line sits under the section the critique names
        heading = ""
        for ln in file_lines[: int(number) - 1]:
            m = re.match(r"^#{2,4} (.+)$", ln)
            if m:
                heading = m.group(1)
        assert heading.startswith(section) or (section == "Implementation Plan" and heading.startswith("Step 1")), (
            section,
            heading,
        )
    assert "40" in found[0][2] and "80" in found[1][2]


def test_the_lesson_3_file_shifts_the_sites_by_exactly_the_two_entries() -> None:
    """The line numbers fit only this construction: the lesson-2 entries sit before both sites."""
    with_entries = _lesson_3_file()
    base = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8")) + [""] + _fx("draft-001.md").splitlines()
    n_entries = len(_fx("lesson2-key-discoveries.md").splitlines())
    assert len(with_entries) == len(base) + n_entries
    td = next(i for i, ln in enumerate(base) if "cuts every greeting at 40" in ln)
    assert "cuts every greeting at 40" in with_entries[td + n_entries]


def test_fixture_002_is_the_draft_with_the_contradiction_resolved() -> None:
    text = _fx("fixture-002.md")
    front = _frontmatter_of(text)
    assert "reviewed-by: self" in front
    # plugin text names no RDR-NNN id (the wording lint), so the copy's id is the bare number; the code that reads it
    # takes ``rdr-0*N`` or falls back to the file name, and the file name carries the number
    assert 'id: "002"' in front and "status: draft" in front
    assert any(ln.startswith("title:") and "fixture" in ln.lower() for ln in front)
    assert not any(ln.startswith("accepted_date: 20") for ln in front)
    body = "\n".join(text.splitlines()[len(front) :])
    assert re.search(r"cuts every greeting at 40 characters", _section(body, "Proposed Solution"))
    assert re.search(r"cuts every greeting at 40 characters", _section(body, "Implementation Plan"))
    assert not re.search(r"\b80\b", text)
    _assert_layer_1(body)


def test_fixture_002_plan_has_exactly_one_step_like_subheading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # accept's threshold is two: one means the planning handoff is optional and lesson 6 declines it
    assert _accept_step_count(_git_repo(tmp_path, monkeypatch), "002", _fx("fixture-002.md")) == 1


def test_the_real_accept_counter_counts_two_steps_as_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-vacuity: the counter the two tests above read does count more than one when a plan has more."""
    two = _fx("fixture-002.md").replace("### Step 1: Read", "### Step 2: Test\n\nx\n\n### Step 1: Read")
    assert two != _fx("fixture-002.md")
    assert _accept_step_count(_git_repo(tmp_path, monkeypatch), "002", two) == 2


def test_the_fixtures_name_no_nexus_only_ids_people_hosts_or_branches() -> None:
    bad = re.compile(
        r"nexus-[a-z0-9]{4,}|\bbd\b|hal\.hildebrand|\bSam\b|\bHal\b|Hellblazer|\bchas\b|\bqwent\b|hellmini"
        r"|docs/rdr-tutorial|\$\{CLAUDE_PLUGIN_ROOT\}|nexus_rdr|T2 nexus/",
    )
    for name in _FIXTURE_FILES:
        m = bad.search(_fx(name))
        assert m is None, (name, m and m.group(0))


def test_every_fixture_file_is_in_the_pending_release_ledger() -> None:
    ledger = _ledger_text()
    for name in _FIXTURE_FILES:
        needle = f"- `conexus/skills/tutorial/rdr/fixtures/{name}`"
        assert needle in ledger, name


def _git_in(root: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
    )


def test_the_close_filter_prints_nothing_for_the_copys_two_flips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lesson 6 flips the copy to accepted and stages it without committing; lesson 7 flips it to abandoned and runs the
    close skill's own body-change command (read from the skill, run under ``sh``) against HEAD, the copy as shipped.
    Whatever the flips rewrite or insert in the frontmatter must be dropped by that command, or lesson 7 reads the diff
    as a body change and reindexes the copy."""
    from nexus.commands.rdr import _rewrite_frontmatter_status
    from tests._rdr_close_pipeline import SKIP, run_close_pipeline

    root = _git_repo(tmp_path, monkeypatch)
    path = root / "docs" / "rdr" / "rdr-002-where-greet-reads-its-greeting-from.md"
    shipped = _fx("fixture-002.md")
    path.write_text(shipped, encoding="utf-8")
    _git_in(root, "add", str(path.relative_to(root)))
    _git_in(root, "commit", "-q", "-m", "the fixture copy as lesson 1b or 6 writes it")

    def raw_diff() -> str:
        import subprocess

        return subprocess.run(["git", "-C", str(root), "diff", "HEAD", "--", str(path.relative_to(root))],
                              check=True, capture_output=True, text=True).stdout

    accepted = _rewrite_frontmatter_status(shipped, "accepted", "2026-12-06")
    path.write_text(accepted, encoding="utf-8")
    _git_in(root, "add", str(path.relative_to(root)))  # staged, not committed
    # non-vacuity: the diff really holds the flip, so an empty filtered output means "dropped", not "nothing there"
    assert "+status: accepted" in raw_diff()
    assert run_close_pipeline(root, "002") == SKIP, "the accept flip alone"

    abandoned = _rewrite_frontmatter_status(accepted, "abandoned", "2026-12-06", "tutorial: the fixture copy is closed")
    assert "status: abandoned" in abandoned
    path.write_text(abandoned, encoding="utf-8")
    _git_in(root, "add", str(path.relative_to(root)))
    assert "+status: abandoned" in raw_diff()
    assert run_close_pipeline(root, "002") == SKIP, "accept then abandon, diffed against HEAD"


def test_the_critiques_give_blocked_passed_passed_through_the_real_verdict_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The three fixture critiques through ``nx rdr preamble rdr-verdict``, with an in-memory T2 double (never a real
    ``T2Database``: the production write guard refuses one)."""
    import subprocess

    from click.testing import CliRunner

    import nexus.commands.rdr as rdr_mod

    class FakeT2:
        def __init__(self, entries: dict[str, str]) -> None:
            self.store = dict(entries)

        def __enter__(self) -> "FakeT2":
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def get_all(self, project: str | None = None) -> list[dict]:
            return [{"title": k, "content": v} for k, v in self.store.items()]

        def get(self, project: str | None = None, title: str | None = None, id: int | None = None):
            content = self.store.get(title)
            return None if content is None else {"title": title, "content": content, "id": 1}

    root = _git_repo(tmp_path, monkeypatch)
    for number, text in (("001", _FRONT_001 + _fx("draft-001.md")), ("002", _fx("fixture-002.md"))):
        (root / "docs" / "rdr" / f"{number}-where-greet-reads-its-greeting-from.md").write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
         "commit", "-q", "-m", "fixtures"],
        check=True, capture_output=True,
    )

    def verdict(store: dict[str, str], number: str, title: str) -> str:
        fake = FakeT2(store)
        monkeypatch.setattr(rdr_mod, "_t2_client_factory", lambda: fake)
        result = CliRunner().invoke(rdr_mod.rdr, ["preamble", "rdr-verdict", "--", number, title])
        assert result.exit_code == 0, result.output
        return result.output

    r1 = "001-gate-critique-2026-12-06-r1"
    out1 = verdict({r1: _fx("critique-001-r1.md")}, "001", r1)
    assert "Gate round 1" in out1 and "**Outcome: BLOCKED**" in out1, out1
    record = re.search(r"```\n(.*?)```", out1, re.DOTALL).group(1)  # the gate record the lesson writes after round 1

    r2 = "001-gate-critique-2026-12-06-r2"
    out2 = verdict({r1: _fx("critique-001-r1.md"), "001-gate-latest": record, r2: _fx("critique-001-r2.md")}, "001", r2)
    assert "Gate round 2" in out2 and "**Outcome: PASSED**" in out2, out2

    c2 = "002-gate-critique-2026-12-06-r1"
    out3 = verdict({c2: _fx("critique-002-r1.md")}, "002", c2)
    assert "Gate round 1" in out3 and "**Outcome: PASSED**" in out3, out3
    assert "fix_check: none (first gate)" in out3 and "prior:" not in out3, out3
