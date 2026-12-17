# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-rbmja.6; docs/agents/plugin-only-fast-lane.md; .claude/skills/release/SKILL.md
# class: A
"""The release skill's "Plugin-only fast lane" section (nexus-rbmja.6).

The lane lives in docs/agents/plugin-only-fast-lane.md (moved out of the skill by
nexus-release-skill-restructure; the skill keeps a pointer section). It is the only
place a reader learns how to cut a plugin-only release, so it must exist, name the machinery by real paths, and not name the retired
anchored channel (nexus-rbmja retires it). Design of record: T2
nexus/design-plugin-only-fast-lane.md.
"""

from __future__ import annotations

import re
from pathlib import Path
import pytest

# A repo-structure census in the default loop: scripts/meta_tests.py runs it before a push
# when the diff reaches what it scans.
pytestmark = pytest.mark.census

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL = REPO_ROOT / ".claude" / "skills" / "release" / "SKILL.md"
LANE = REPO_ROOT / "docs" / "agents" / "plugin-only-fast-lane.md"
HEADING = "Plugin-only fast lane"

REQUIRED_TOKENS = (
    "--plugin-only",
    "check_plugin_only_eligibility.py",
    "plugin-delivery-proof.sh",
    "cherry-pick -x",
    "--develop-ref",
)
RETIRED_TOKENS = (
    "cut_plugin_release",
    "plugin_cut_back_merge",
    "plugin-release/",
    "plugin-v",
    "plugin channel cut",
)
_PATH_RE = re.compile(r"\b((?:scripts|tests/e2e)/[A-Za-z0-9_./-]*[A-Za-z0-9_])")


def _section() -> str:
    """Lines of the lane document from the "Plugin-only fast lane" heading to the next heading of
    the same or a higher level (fenced code blocks may hold `#` comments, so
    fences are tracked)."""
    lines = LANE.read_text(encoding="utf-8").splitlines()
    start = level = None
    fenced = False
    body: list[str] = []
    for line in lines:
        if line.startswith("```"):
            fenced = not fenced
        heading = None if fenced else re.match(r"^(#{1,6}) (.*)$", line)
        if start is None:
            if heading and heading.group(2).startswith(HEADING):
                start, level = True, len(heading.group(1))
            continue
        if heading and len(heading.group(1)) <= level:
            break
        body.append(line)
    assert start, f'{LANE}: no heading "{HEADING}"'
    return "\n".join(body)


def test_section_exists_and_is_not_trivial() -> None:
    assert len(_section().splitlines()) > 30


def test_every_named_script_and_e2e_path_exists() -> None:
    paths = sorted(set(_PATH_RE.findall(_section())))
    assert paths, "the section names no scripts/ or tests/e2e/ path at all"
    missing = [p for p in paths if not (REPO_ROOT / p).exists()]
    assert not missing, f"section names paths absent from the tree: {missing}"


def test_section_names_the_machinery() -> None:
    section = _section()
    absent = [t for t in REQUIRED_TOKENS if t not in section]
    assert not absent, f"section does not mention: {absent}"


def _fenced_lines(section: str) -> list[str]:
    """Every line inside a fenced block of the section, in order."""
    out: list[str] = []
    fenced = False
    for line in section.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif fenced:
            out.append(line)
    return out


def _flat(section: str) -> str:
    """The section with whitespace runs collapsed, so a pin survives re-wrapping."""
    return re.sub(r"\s+", " ", section)


def test_section_states_the_decisions_of_record() -> None:
    flat = _flat(_section())
    # the CHANGELOG engine pairing; the accepted risk of the skipped legs; no hand
    # unit suite (Sam 2026-11-18: the release PR's CI is the full run).
    for needle in ("Pairs with engine-service-v", "accepted risk", "There is no hand unit suite"):
        assert needle in flat or needle in flat.lower(), f"section lacks: {needle}"


def test_section_branches_off_the_tag_not_develop() -> None:
    commands = _fenced_lines(_section())
    assert any(
        "worktree add" in c and "-b release/vX.Y.N vX.Y.Z" in c for c in commands
    ), "no command branches release/vX.Y.N off the base tag vX.Y.Z"


def test_eligibility_verdict_and_non_passes_are_stated() -> None:
    flat = _flat(_section())
    assert "PLUGIN-ONLY ELIGIBILITY PASSED" in flat
    # exit 1 / exit 2 of the gate and the UNVERIFIED proof verdict are not passes
    assert flat.count("is not a pass") + flat.count("Neither is a pass") >= 2


def test_the_releaser_is_sam() -> None:
    flat = _flat(_section())
    assert "The releaser is Sam" in flat
    assert '"cut the release"' in flat
    assert "go for the named release" in flat


def test_engine_floor_check_precedes_the_pr_and_closes_the_lane() -> None:
    section = _section()
    commands = _fenced_lines(section)
    floor = "uv run python scripts/check_engine_release_floor.py"
    assert any(c.split("#")[0].strip() == floor for c in commands), (
        "the floor check is not a command of the lane, in its bare form"
    )
    assert "--paired-deploy-auto" in _flat(section), "the section does not say why it runs the bare form"
    # the lane is open only while the newest engine tag is the base tag's pin, and a red closes it
    flat = _flat(section)
    assert "newest published `engine-service-v*` tag is the one the base tag pins" in flat
    assert "closes the lane" in flat
    # "before the PR": the floor check comes before the command that opens the PR
    assert section.index(floor) < section.index("gh pr create --draft --base main")


def test_base_tag_machinery_is_checked_not_named_by_version() -> None:
    section = _section()
    commands = _fenced_lines(section)
    for path in (
        "scripts/check_plugin_only_eligibility.py",
        "tests/e2e/plugin-delivery-proof.sh",
    ):
        assert f"git cat-file -e vX.Y.Z:{path}" in commands
    assert any(
        c.startswith("git show vX.Y.Z:tests/e2e/release-battery.sh") and "--plugin-only" in c
        for c in commands
    )
    assert not re.search(r"engine-service-v\d", section), "a literal engine tag is named as a rule"


def test_publish_uses_the_prebuilt_branch_and_rechecks_the_pr_head() -> None:
    flat = _flat(_section())
    assert "skip Step 7's branch-creation and pre-merge lines" in flat
    assert "re-run the eligibility script on the exact PR head" in flat


def test_step_11c_stays_in_the_lane() -> None:
    section = _section()
    flat = _flat(section)
    assert "replaces Step 11c" not in flat
    assert "run Step 11c exactly as written" in flat
    # the delivery proof runs in addition; the published-bytes legs are named in the
    # lane's own prose because the proof does not replace them
    assert "fresh-install-mvv.sh --published" in flat
    assert "NEXUS_TARGET_RELEASE" in flat
    assert any(
        c.startswith("tests/e2e/plugin-delivery-proof.sh --prev") for c in _fenced_lines(section)
    )


def test_back_merge_and_cherry_pick_mechanics_are_given() -> None:
    section = _section()
    commands = _fenced_lines(section)
    flat = _flat(section)
    assert any("checkout --ours" in c for c in commands)
    assert "git cherry-pick --continue" in commands
    assert "git cherry-pick --abort" in flat and "depends on a commit you skipped" in flat
    # The lane's back-merge has conflicts (Step 11b assumes it does not). Step 11b now
    # says "conflict-free" instead of "trivially clean", because a clean merge is not
    # a correct one (nexus-qo7ie.36, feedback_release_and_develop_ci).
    assert "not conflict-free in this lane" in flat
    assert "develop's `## [Unreleased]` first" in flat
    assert "deleted from it" in flat


def test_no_hand_unit_suite_and_the_pr_opens_before_the_battery() -> None:
    """Sam 2026-11-18 (T2 nexus/sam-ruling-fast-lane-trim-2026-11-18): the release PR's CI is the full run on the
    exact head, so the lane runs no hand unit suite; the PR opens as soon as the branch builds and the battery runs
    beside its CI; eligibility runs again on the PR head; an engine-substrate hand run builds its jar outside a grant."""
    section = _section()
    commands = _fenced_lines(section)
    assert not any("scripts/watched_pytest.py" in c or "pytest -n auto" in c for c in commands), (
        "the lane still runs a hand unit suite"
    )
    pr = next((i for i, c in enumerate(commands) if c.startswith("gh pr create") and "--base main" in c), None)
    battery = next((i for i, c in enumerate(commands) if "release-battery.sh --plugin-only" in c), None)
    assert pr is not None and battery is not None and pr < battery, "the PR does not open before the battery runs"
    assert any(
        "check_plugin_only_eligibility.py" in c and "PR head" in c and i > pr for i, c in enumerate(commands)
    ), "eligibility is not re-run on the PR head after the PR opens"
    flat = _flat(section)
    assert "scripts/build-gate-jar.sh --lab-run" in flat
    assert "The merge waits for both" in flat
    assert "Step 0 (beyond the floor check" in flat and "the migration decisions" in flat
    assert "nexus-rbmja.13" in flat
    assert "in-session auto-update" in flat


def test_section_does_not_name_the_retired_channel() -> None:
    section = _section()
    present = [t for t in RETIRED_TOKENS if t in section]
    assert not present, f"section names the retired channel: {present}"


def test_skill_outside_the_section_does_not_point_at_the_retired_channel() -> None:
    text = SKILL.read_text(encoding="utf-8")
    assert "plugin channel cut" not in text
    assert "anchored" not in text.lower()


def test_the_skill_keeps_a_pointer_section_to_the_lane_document() -> None:
    """The skill names the lane under its old heading and links the document that holds the steps;
    the steps themselves are not duplicated there."""
    text = SKILL.read_text(encoding="utf-8")
    assert f"## {HEADING}" in text
    assert "docs/agents/plugin-only-fast-lane.md" in text
    # the picks gate's call (nexus-zzbtl) says `git cherry-pick -x <sha>` for any release branch; the lane's own pick line stays in the document
    assert "git cherry-pick -x <sha> [<sha> ...]" not in text, "the lane's steps have crept back into the skill"


def test_lane_states_its_full_tree_coverage_without_the_removed_battery_legs() -> None:
    """nexus-zzbtl.15: the battery lost its preflight, which was this lane's only full-tree gate there. The lane
    document says the coverage is PR CI plus the release-preflight-unique job, and names no flag or leg that is gone."""
    flat = _flat(_section())
    assert "release-preflight-unique" in flat and "full-tree" in flat
    assert "--skip-preflight" not in flat
    for gone in ("`lsg`", "`pkgup`", "`dual`", "`resolve`"):
        assert gone not in flat, f"the lane names a battery leg that no longer exists: {gone}"
