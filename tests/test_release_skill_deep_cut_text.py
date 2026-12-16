# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.21; .claude/skills/release/SKILL.md,docs/agents/cutting-a-release.md,docs/agents/release-gates-history.md
# class: A
"""The release skill after the 2026-12-15 deep cut (Sam, "approve all"; T2 nexus/release-deep-cut-plan-2026-12-15).

The deep cut moved or deleted gates in scripts and CI first; this pins the text that says so. Hand 0c, hand Step 8, 8a and 6d
are gone as steps, 6f runs once after the deploy, the battery is two legs, the plugin canary is Step 11c's, Step 11d rebuilds the
meta-test manifest, and the rules of a cut (the go, fixes on the release branch, develop pushes held, what a push to the release PR
reruns) are stated once. Every flag, leg and job the text names is looked up in the script or workflow that owns it, so a rename
there fails here and not on a cut.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / ".claude" / "skills" / "release" / "SKILL.md"
HISTORY = ROOT / "docs" / "agents" / "release-gates-history.md"
CUTTING = ROOT / "docs" / "agents" / "cutting-a-release.md"
LANE = ROOT / "docs" / "agents" / "plugin-only-fast-lane.md"
STAGE0 = ROOT / "scripts" / "stage0_checks.py"
PREFLIGHT = ROOT / "tests" / "e2e" / "release-preflight.sh"
CLOUD_LEG = ROOT / "tests" / "e2e" / "cloud-leg.sh"
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _step(label: str) -> str:
    """The body of `### <label>. ...` up to the next `##` or `###` heading, whitespace collapsed (a pin survives re-wrapping)."""
    text = _text()
    match = re.search(rf"^### {re.escape(label)}\. .*$", text, re.M)
    assert match, f"no heading `### {label}. ` in the release skill"
    rest = text[match.end():]
    nxt = re.search(r"^#{2,3} ", rest, re.M)
    return _flat(match.group(0) + " " + (rest[: nxt.start()] if nxt else rest))


def _section(heading: str) -> str:
    text = _text()
    start = text.index(heading)
    nxt = re.search(r"^## ", text[start + len(heading):], re.M)
    return _flat(text[start : start + len(heading) + (nxt.start() if nxt else len(text))])


def test_the_deleted_steps_have_no_heading_and_no_reference() -> None:
    text = _text()
    for label in ("0c", "6d", "8a"):
        assert not re.search(rf"^### {label}\.", text, re.M), f"Step {label} is deleted"
    assert not re.search(r"\b(0c|6d|8a)\b", text), "a deleted step number is still named: " + str(
        sorted(set(re.findall(r"\b(?:0c|6d|8a)\b", text)))
    )
    for residue in ("PIN_SHA", "release/vX.Y.Z-pin-sha", "pin sha for vX.Y.Z"):
        assert residue not in text, f"the source.sha pin PR left residue: {residue}"
    assert "release-preflight.sh`" not in text.replace("tests/e2e/release-preflight.sh --only", ""), (
        "the whole hand preflight is gone; only its --only legs are named"
    )


def test_step_8_is_stage_0_on_the_release_commit() -> None:
    step = _step("8")
    assert step.startswith("### 8. Stage 0"), step[:80]
    assert "uv run python scripts/stage0_checks.py --release --enforce" in step
    assert "--paired-deploy engine-service-vX.Y.Z" in step and "--require-windows engine-service-vX.Y.Z" in step
    for leg in ("release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage", "release-plugins-static"):
        assert leg in step, leg
    assert "every red" in step and "UNVERIFIED" in step
    assert "on the laptop" in step  # nx and T2 are read by two legs
    text = _text()
    assert "grep '^version' pyproject.toml" not in text and "git diff --name-only main..HEAD" not in text, "the old Step 8 greps are stage 0's"


def test_stage_0_names_only_flags_and_legs_the_script_has() -> None:
    script = STAGE0.read_text(encoding="utf-8")
    for flag in ("--release", "--enforce", "--paired-deploy", "--require-windows"):
        assert f'"{flag}"' in script, flag
    for leg in ("release-floor", "release-floor-windows", "release-step8-greps", "release-step8-pytest",
                "release-first-run-triage", "release-plugins-static"):
        assert f'"{leg}"' in script, leg


def test_the_old_preflight_legs_each_have_a_named_home() -> None:
    step = _step("8")
    for home in ("release-ledger-gate", "release-preflight-unique", "wire-ledger-shipped", "mineru-weights-published",
                 "nightly", "`ci-evidence-contexts`", "Step 9"):
        assert home in step, home
    assert "tests/e2e/release-preflight.sh --only wire-ledger-shipped,mineru-weights-published" in step
    # the owners of those homes still carry the names
    ci = CI_YML.read_text(encoding="utf-8")
    assert "release-ledger-gate:" in ci and "release-preflight-unique:" in ci
    assert "--only wire-ledger-shipped,mineru-weights-published" in ci
    legs = re.search(r"^KNOWN_LEGS=\(([^)]*)\)", PREFLIGHT.read_text(encoding="utf-8"), re.M | re.S)
    assert legs, "release-preflight.sh has no KNOWN_LEGS"
    for leg in ("ci-evidence-contexts", "wire-ledger-shipped", "mineru-weights-published"):
        assert leg in legs.group(1).split(), leg
    assert "NX_LEDGER_MODE=block" in step


def test_the_first_run_gate_rule_stays_in_the_skill() -> None:
    step = _step("8")
    assert "nexus/first-run-ux-triage" in step
    assert "`fixed <sha>`" in step and "`accepted (Sam <date>" in step
    assert "`fix-<version>`" in step and "`proposed-accept`" in step
    assert "A first-run finding that turns up during the cut is added there before the cut goes on" in step


def test_the_peer_holdout_and_machinery_rehearsal_rules_moved_to_step_7() -> None:
    step = _step("7")
    assert "At the cut announcement, list every finished item a peer is holding back" in step
    assert "rehearse the whole flow end to end in isolation" in step


def test_8b_is_triggered_by_the_ci_job_not_by_0c() -> None:
    step = _step("8b")
    assert "release-preflight-unique" in step
    assert "tests/e2e/release-preflight.sh --only mineru-weights-published" in step
    assert "0c" not in step


def test_the_hand_check_of_the_required_contexts_is_a_step_9_command_before_the_tag() -> None:
    step = _step("9")
    command = "tests/e2e/release-preflight.sh --only ci-evidence-contexts"
    assert command in step
    assert step.index(command) < step.index("git tag -a vX.Y.Z"), "the hand check comes before the tag"
    assert "test_required_check_contexts_matches_live_branch_protection" in step
    assert "403" in step and "nightly" in step, "the text says why it stays a hand step"
    assert '"$(git rev-parse "$RELEASE_SHA^{tree}")"' in step, "main's tree is compared with the gated tree, no pin PR in between"


def test_the_battery_is_two_legs_and_the_canary_moved_to_11c() -> None:
    step = _step("1")
    assert "NX_BATTERY_PLUGIN_GATE_LIVE=0 tests/e2e/release-battery.sh" in step
    assert "two legs" in step
    assert "canary" in step and "Step 11c" in step
    assert "static pass only" in step
    cut = _step("11c")
    assert "canary" in cut and "first and only run" in cut, "11c owns the canary"
    assert "NX_BATTERY_PLUGIN_GATE_LIVE" in (ROOT / "tests" / "e2e" / "release-battery.sh").read_text(encoding="utf-8")


def test_the_migration_decisions_of_6d_are_in_6e() -> None:
    step = _step("6e")
    for needle in ("A release that ships a data migration", "IRREVERSIBLE", "rollback", "freeze window",
                   "row-count reconciliation", "upgrade_ladder", "50,000-row floor"):
        assert needle in step, needle
    assert "docs/contributing.md" in step  # the rationale pointer the 6d section carried


def test_6f_runs_once_after_the_deploy_off_the_tag_path() -> None:
    text = _text()
    step = _step("6f")
    assert step.startswith("### 6f. Cloud leg"), step[:80]
    assert "--require-deployed" in step and "--window <window-id>" in step
    assert "once" in step and "after the deploy" in step and "off the tag path" in step
    assert "never blocks the tag" in step
    assert text.index("### 11d. ") < text.index("### 6f. ") < text.index("### 12. Reinstall"), "6f follows 11d, before 12"
    assert "--require-deployed" in CLOUD_LEG.read_text(encoding="utf-8")
    order = text[text.index("## Order: one gated sha") : text.index("## What a change voids")]
    assert re.search(r"\| 9 \| 10, 11, 11b, 11c, 11d, 6f, 12, 12a \|", order)
    assert "| 6d, 6e, 6f |" not in order and "| 6e |" in order


def test_the_order_table_runs_stage_0_then_the_battery_then_6e_then_the_merge() -> None:
    text = _text()
    order = text[text.index("## Order: one gated sha") : text.index("## What a change voids")]
    assert (
        order.index("| 8, 7b (push and open) |")
        < order.index("| 8b, 1 |")
        < order.index("| 6e |")
        < order.index("| 7b (merge), 9 |")
        < order.index("| 10, 11, 11b, 11c, 11d, 6f, 12, 12a |")
    )
    assert re.search(
        r"in the order they run \(.*?\): 7, 0, 2, 3, 4, 4a, 4b, 5, 5a, 8, 7b, 8b, 1, 6e, 7b, 9, 10, 11, 11b, 11c, 11d, 6f, 12, 12a\.", text
    )


def test_the_voids_table_has_no_hand_preflight_or_6f_column() -> None:
    text = _text()
    header = next(ln for ln in text.splitlines() if ln.startswith("| Change class |"))
    cells = [c.strip() for c in header.strip("|").split("|")]
    assert cells == ["Change class", "stage 0 and PR CI", "mvv", "plugins", "6e"], cells
    voids = text[text.index("## What a change voids") : text.index("## Iterate, then gate")]
    table = [ln for ln in voids.splitlines() if ln.startswith("| ") and not ln.startswith("| Change class")]
    assert len(table) >= 10, "the table has its rows"
    for row in table:
        assert len(row.strip("|").split("|")) == 5, row
    section = _section("## What a change voids")
    assert "6f runs once, after the deploy" in section


def test_the_rules_of_a_cut_are_stated_once() -> None:
    section = _section("## The go and the rules of a cut")
    for needle in (
        "both commits are frozen and green",
        "`TAG_SHA`", "client PR head", "Step 7b", "the prep head",
        "never queues behind an older develop run",
        "release branch", "the back-merge",
        "nx ci check-hold --release-pr-ci", "PUSH_HOLD_REPORT release-pr-ci", "report mode",
        "NX_RELEASE_PR_CARRY", "changelog-only", "gh release edit",
        "scripts/select_affected_tests.py --base origin/develop",
        "25 times", "16 busy loops", "NX_TEST_SIGNAL_FENCE=fail", "lab-4c8g", "assert_integration_affected_ran.py",
    ):
        assert needle in section, needle
    ci = CI_YML.read_text(encoding="utf-8")
    assert "NX_RELEASE_PR_CARRY" in ci
    assert "--release-pr-ci" in (ROOT / "src" / "nexus" / "commands" / "ci_cmd.py").read_text(encoding="utf-8")
    assert (ROOT / "scripts" / "assert_integration_affected_ran.py").exists()
    assert (ROOT / "scripts" / "select_affected_tests.py").exists()


def test_11b_takes_proofs_by_gate_equivalence_and_carries_post_gate_notes() -> None:
    step = _step("11b")
    assert "gate equivalence" in step
    assert "misses every input of that leg" in step
    assert "post-gate note" in step and "release body" in step


def test_11d_rebuilds_the_meta_test_manifest_on_a_linux_lab_host() -> None:
    step = _step("11d")
    for needle in ("tests/meta_surfaces.json.gz", "scripts/meta_tests.py build", "--host chas!", "Linux", "macOS", "hellmini",
                   "scripts/meta_tests.py staleness --repo .", "0 stale", "2 run-all", "test_docs_reference_rot",
                   "test_e2e_bash32_brace_expansion_lint", "clean", "alone", "about 16 minutes", "never blocks",
                   "never rebuild"):
        assert needle in step, needle
    text = _text()
    assert text.index("### 11b. ") < text.index("### 11c. ") < text.index("### 11d. ") < text.index("### 6f. ") < text.index("### 12. ")
    meta = (ROOT / "scripts" / "meta_tests.py").read_text(encoding="utf-8")
    assert 'sub.add_parser("build")' in meta and 'sub.add_parser("staleness"' in meta


def test_the_rulings_table_carries_the_deep_cut() -> None:
    text = _text()
    assert "nexus/sam-ruling-release-deep-cut-approve-all-2026-12-15" in text
    assert "nexus/sam-ruling-release-process-cuts-2026-12-15" in text
    table = text[text.index("## Rulings this skill carries") : text.index("## Steps")]
    rows = [ln for ln in table.splitlines() if ln.startswith("| ") and not ln.startswith("| Ruling")]
    assert len(rows) >= 20
    for row in rows:
        step_cell = row.strip("|").split("|")[-1]
        assert not re.search(r"\b(0c|6d|8a)\b", step_cell), row


def test_the_lane_document_follows_the_renumbering() -> None:
    lane = " ".join(LANE.read_text(encoding="utf-8").split())
    assert "6d do not apply" not in lane and "Step 8's pre-push greps" not in lane
    assert "Step 8 (stage 0" in lane
    assert "the migration decisions" in lane


def test_cutting_a_release_says_what_the_deep_cut_changed() -> None:
    text = " ".join(CUTTING.read_text(encoding="utf-8").split())
    assert "2026-12-15" in text and "stage 0" in text
    for gone in ("0c", "8a", "6d"):
        assert gone in text
    assert "nexus-zzbtl" not in text, "docs/ must not cite a bead id newer than tests/fixtures/bead_ids.txt"


def test_the_history_file_keeps_why_each_step_left() -> None:
    text = HISTORY.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert "## The 2026-12-15 deep cut: what left the checklist and why" in text
    section = flat[flat.index("## The 2026-12-15 deep cut"):]
    for needle in ("hand preflight (0c)", "Step 8", "8a", "6d", "6f", "lsg", "pkgup", "dual", "resolve", "plugin canary",
                   "release-preflight-unique", "ci-evidence-contexts", "8.9.0", "four release-PR CI restarts"):
        assert needle in section, needle
    assert "nexus-zzbtl" not in text, "docs/ must not cite a bead id newer than tests/fixtures/bead_ids.txt"
    assert "## 0c: why the preflight runs cheap checks first (retired 2026-12-15)" in text
