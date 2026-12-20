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

import json
import os
import re
import shutil
import subprocess
import sys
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
    assert "uv run python scripts/stage0_checks.py --release --base" in step
    assert '"$(git merge-base origin/develop HEAD)"' in step, "the two-dot outbound diff needs the merge-base, not a moving origin/develop"
    assert "--base vX.Y.Z" in step and "plugin-only" in step, "the lane cuts off the base tag"
    assert "--paired-deploy engine-service-vX.Y.Z" in step and "--require-windows engine-service-vX.Y.Z" in step
    for leg in ("release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage", "release-plugins-static"):
        assert leg in step, leg
    assert "every red" in step and "UNVERIFIED" in step
    assert "on the laptop" in step  # nx and T2 are read by two legs
    text = _text()
    assert "grep '^version' pyproject.toml" not in text and "git diff --name-only main..HEAD" not in text, "the old Step 8 greps are stage 0's"


def test_stage_0_runs_in_report_mode_and_only_the_release_legs_block() -> None:
    step = _step("8")
    assert "scripts/stage0_checks.py --release --enforce" not in step, "stage 0 is report mode (stage0_checks.py header: promotion is the owner's later decision)"
    assert "`--enforce` is not used" in step
    blocking = step.split("A red in a release leg blocks the tag")[1].split(". ")[0]
    for leg in ("release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage", "release-plugins-static"):
        assert leg in blocking, leg
    assert "does not block" in step
    assert "meta-tests" in step and "UNVERIFIED" in step and "a report, not a block" in step
    assert "(report mode, owner release)" in step and "exits 0" in step
    script = STAGE0.read_text(encoding="utf-8")
    assert "Promotion to --enforce in the push script is the owner's decision" in script, "the premise the skill rests on"


def test_stage_0_names_only_flags_and_legs_the_script_has() -> None:
    """Read from the skill, then looked up in the script: a rename in either fails here."""
    script = STAGE0.read_text(encoding="utf-8")
    step = _step("8")
    flags = set(re.findall(r"scripts/stage0_checks\.py[^`\n]*?(--[a-z][a-z-]*)", step)) | set(re.findall(r"`(--[a-z][a-z-]*)(?: [^`]*)?`", step))
    flags |= {m for m in re.findall(r"(?<![\w-])(--[a-z][a-z-]+)", step) if m in {"--release", "--base", "--paired-deploy", "--require-windows", "--only"}}
    assert {"--release", "--base", "--paired-deploy", "--require-windows"} <= flags, flags
    for flag in flags:
        if flag in {"--only", "--release", "--base", "--paired-deploy", "--require-windows"}:
            assert f'"{flag}"' in script, flag
    legs = set(re.findall(r"`(release-(?:floor|step8|first-run|plugins)[a-z0-9-]*)`", step))
    assert {"release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage", "release-plugins-static"} <= legs, legs
    for leg in legs:
        assert f'"{leg}"' in script, leg


def test_the_stage_0_reproduce_strings_do_not_point_at_prose_that_left_the_skill() -> None:
    script = STAGE0.read_text(encoding="utf-8")
    assert "the Step 8 greps of .claude/skills/release/SKILL.md" not in script
    assert "(the Step 8 block of the release skill)" not in script
    assert "--release --only release-step8-greps" in script and "--release --only release-step8-pytest" in script


def test_the_old_preflight_legs_each_have_a_named_home() -> None:
    step = _step("8")
    for home in ("release-ledger-gate", "release-preflight-unique", "wire-ledger-shipped", "mineru-weights-published",
                 "`mandatory-pins`", "Step 7b"):
        assert home in step, home
    assert "tests/e2e/release-preflight.sh --only wire-ledger-shipped,mineru-weights-published" in step
    # the owners of those homes still carry the names
    ci = CI_YML.read_text(encoding="utf-8")
    assert "release-ledger-gate:" in ci and "release-preflight-unique:" in ci
    assert "--only wire-ledger-shipped,mineru-weights-published" in ci
    legs = re.search(r"^KNOWN_LEGS=\(([^)]*)\)", PREFLIGHT.read_text(encoding="utf-8"), re.M | re.S)
    assert legs, "release-preflight.sh has no KNOWN_LEGS"
    for leg in ("mandatory-pins", "wire-ledger-shipped", "mineru-weights-published"):
        assert leg in legs.group(1).split(), leg
    # changelog_coverage is report mode on a release PR (ci.yml), so the skill must not call it blocking
    assert "NX_LEDGER_MODE: report" in ci
    assert "changelog coverage" in step and "report mode" in step and "LEDGER-FINDING" in step
    assert "all run with `NX_LEDGER_MODE=block`" not in step and "PR CI runs them with `NX_LEDGER_MODE=block`" not in step
    assert "adds six legs" not in step, "the old sentence was unreadable; stage 0 --release adds six named legs"
    assert "adds the six release legs" in step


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


def _part_2() -> str:
    step = _step("7b")
    return step[step.index("Part 2."):]


def test_the_required_contexts_pin_is_checked_before_the_merge_by_a_leg_that_cannot_pass_by_skipping() -> None:
    part2 = _part_2()
    command = "tests/e2e/release-preflight.sh --only mandatory-pins"
    assert command in part2
    assert part2.index(command) < part2.index("gh pr merge <N> --merge"), "a red costs no extra PR cycle: it is read before the merge"
    assert "test_required_check_contexts_matches_live_branch_protection" in part2
    assert "zero skip budget" in part2 and "exactly 4" in part2 and "admin-scoped" in part2
    # falsifier: the skill must not name the leg that passes on pytest rc 0 whatever the pin did
    assert "--only ci-evidence-contexts" not in _text()
    script = PREFLIGHT.read_text(encoding="utf-8")
    assert 'NX_MANDATORY_PIN_SKIP_BUDGET="${NX_MANDATORY_PIN_SKIP_BUDGET:-0}"' in script, "the leg the skill names holds a zero skip budget"
    assert "MANDATORY_PIN_EXPECTED" in script and "expected exactly" in script
    pins = (ROOT / "tests" / "e2e" / "lib" / "mandatory_pins.sh").read_text(encoding="utf-8")
    assert "MANDATORY_PIN_EXPECTED=4" in pins, "the skill's count and the script's must agree"
    test_file = (ROOT / "tests" / "scripts" / "test_check_release_ci_evidence.py").read_text(encoding="utf-8")
    assert re.search(r"@pytest\.mark\.mandatory_regression_pin\ndef test_required_check_contexts_matches_live_branch_protection", test_file), (
        "the pin the skill names is one of the pins the leg runs"
    )
    # the vacuous form is rc-only (check() records PASS on pytest exit 0), which is why the text says it is not used
    assert 'check "ci-evidence-contexts"' in script
    assert "ci-evidence-contexts" in part2 and "passes when its pin skips" in part2, "the text says why the other leg is not used"


def test_step_9_tags_the_gated_tree_and_carries_no_pre_merge_check() -> None:
    step = _step("9")
    assert "release-preflight.sh" not in step
    assert '"$(git rev-parse "$RELEASE_SHA^{tree}")"' in step, "main's tree is compared with the gated tree, no pin PR in between"


def test_the_release_pr_job_summary_is_read_before_the_merge() -> None:
    part2 = _part_2()
    assert "release-preflight-unique" in part2
    assert "neither absent nor skipped" in part2 and "wire-ledger-shipped" in part2 and "PASS" in part2
    assert part2.index("release-preflight-unique") < part2.index("gh pr merge <N> --merge")


def test_the_battery_is_two_legs_and_the_canary_moved_to_11c() -> None:
    step = _step("1")
    assert "NX_BATTERY_PLUGIN_GATE_LIVE=0 tests/e2e/release-battery.sh" in step
    assert "two legs" in step
    assert "canary" in step and "Step 11c" in step
    assert "static pass only" in step
    cut = _step("11c")
    assert "canary" in cut and "first and only run" in cut, "11c owns the canary"
    assert "after publish is advisory" not in cut, "the only canary run is not advisory; only the per-target sweep is"
    assert "only its sweep is advisory" in cut
    assert "a red here is a plugin defect" in cut or "A canary red after publish" in cut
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
    assert text.index("### 11d. ") < text.index("### 11e. ") < text.index("### 6f. ") < text.index("### 12. Reinstall"), "6f follows 11e, before 12"
    assert "--require-deployed" in CLOUD_LEG.read_text(encoding="utf-8")
    order = text[text.index("## Order: one gated sha") : text.index("## What a change voids")]
    assert re.search(r"\| 9 \| 10, 11, 11b, 11c, 11d, 11e, 6f, 12, 12a \|", order)
    assert "| 6d, 6e, 6f |" not in order and "| 6e (verdict) |" in order


def test_the_order_table_starts_6e_before_the_pr_opens_and_reads_it_before_the_merge() -> None:
    text = _text()
    order = text[text.index("## Order: one gated sha") : text.index("## What a change voids")]
    assert (
        order.index("| 8, 6e (start), 7b (push and open) |")
        < order.index("| 8b, 1 |")
        < order.index("| 6e (verdict) |")
        < order.index("| 7b (merge), 9 |")
        < order.index("| 10, 11, 11b, 11c, 11d, 11e, 6f, 12, 12a |")
    )
    assert re.search(
        r"in the order they run \(.*?\): 7, 0, 2, 3, 4, 4a, 4b, 5, 5a, 8, 6e, 7b, 8b, 1, 6e, 7b, 9, 10, 11, 11b, 11c, 11d, 11e, 6f, 12, 12a\.", text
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
        "the freeze go", "the tag-push go", "both commits are frozen and green",
        "`TAG_SHA`", "Step 7b",
        "never queues behind an older develop run",
        "On 8.9.0 each fix went to develop first", "the back-merge",
        "nx ci check-hold --release-pr-ci", "PUSH_HOLD_REPORT release-pr-ci", "report mode",
        "NX_RELEASE_PR_CARRY", "gh variable get NX_RELEASE_PR_CARRY", "changelog-only", "gh release edit",
        "gh release view vX.Y.Z --json body",
        "scripts/select_affected_tests.py --base origin/develop",
        "25 times", "16 busy loops", "NX_TEST_SIGNAL_FENCE=fail", "lab-4c8g", "assert_integration_affected_ran.py",
    ):
        assert needle in section, needle
    ci = CI_YML.read_text(encoding="utf-8")
    assert "NX_RELEASE_PR_CARRY" in ci
    assert "--release-pr-ci" in (ROOT / "src" / "nexus" / "commands" / "ci_cmd.py").read_text(encoding="utf-8")
    assert (ROOT / "scripts" / "assert_integration_affected_ran.py").exists()
    assert (ROOT / "scripts" / "select_affected_tests.py").exists()


def test_6e_gates_the_engine_relay_of_a_paired_cut_with_a_schema_change() -> None:
    step = _step("6e")
    for needle in ("paired cut", "engine Step 5b's trigger", "engine-release Step 6", "Part 2 of the relay waits", "quotes",
                   "additive"):
        assert needle in step, needle
    assert "nexus/sam-ruling-engine-skill-legb-relay-2026-12-16" in _text()


def test_step_9_points_at_the_engine_deploy_gates_before_the_client_tag() -> None:
    step = _step("9")
    assert "3h" in step and "3j" in step and "engine-release Step 4" in step
    assert "green before the client tag" in step
    assert step.index("green before the client tag") < step.index("git tag -a vX.Y.Z")


def test_leg_b_is_not_described_as_deleted_where_the_ruling_brought_it_back() -> None:
    history = " ".join(HISTORY.read_text(encoding="utf-8").split())
    assert "leg B of 3h for a paired cut" in history and "returns for an unpaired" in history
    assert "leg B of 3h, the 5c re-read" not in history
    assert not re.search(r"leg B", _text()), "the client skill states nothing about leg B beyond the table row"


def test_each_rule_whose_script_is_not_on_develop_yet_names_a_procedure_that_works_today() -> None:
    """nexus-zzbtl.8, .16 and .17 land after this text. A releaser reading develop must never meet a step they cannot carry out."""
    section = _section("## The go and the rules of a cut")
    # rule 1: the go check is the nexus-zzbtl.17 script, run by stage 0's release-go-freeze leg, and the hand gh api reading stays valid
    rule1 = section[section.index("1. "):section.index("2. ")]
    assert "gh api" in rule1 and "Until nexus-zzbtl.17 lands" not in rule1 and "stays valid after" in rule1
    assert "scripts/check_release_go.py --tag-sha" in rule1 and "`release-go-freeze` leg" in rule1 and "--go-client-sha" in rule1
    assert (ROOT / "scripts/check_release_go.py").is_file(), "rule 1 names a script that is on this tree"
    # rule 8: the stress run is the script that landed with nexus-zzbtl.8
    rule8 = section[section.index("8. "):]
    assert "may be skipped only with a stated reason" in rule8 and "cut bead" in rule8
    assert "lab-remote --host chas! -c lab-4c8g --fetch stress.json -- uv run python scripts/stress_new_tests.py --base origin/develop --tip HEAD --proof stress.json" in rule8
    assert "Until that script lands (nexus-zzbtl.8)" not in rule8
    script = (ROOT / "scripts" / "stress_new_tests.py").read_text(encoding="utf-8")
    for flag in ("--base", "--tip", "--proof"):
        assert f'"{flag}"' in script, flag
    assert "stress-new-tests" in (ROOT / "scripts" / "push_check_gate.py").read_text(encoding="utf-8")
    # 11b: neither proof carries to the back-merge, and gate_equivalence.py judges engine legs only
    step = _step("11b")
    assert "Until the comparison command lands" not in step, "gate_equivalence.py refuses the docs-readers and write-seam legs"
    assert "--leg <name>" not in step
    assert "holds a merge" in step and "_push_proof_carry.py" in step, "the docs-readers carry refuses a range with a merge"
    assert "write-seam proof never carries" in step
    assert "engine legs only" in step
    assert "make the proof" in step and "cut bead" in step
    assert "An unverified equivalence is no proof" in step


def test_the_go_is_two_goes_and_the_prep_commit_is_defined() -> None:
    section = _section("## The go and the rules of a cut")
    rule1 = section[section.index("1. "):section.index("2. ")]
    rule2 = section[section.index("2. "):section.index("3. ")]
    assert "the freeze go" in rule1 and "the tag-push go" in rule1
    assert "the develop sha the release branch is cut from" in rule1, "the client side of the freeze go on a cut with no PR yet"
    assert "client-only" in rule1 and "one commit" in rule1
    for needle in ("prep commit", "REQUIRED_ENGINE_VERSION", "tests/ddl_ceiling.toml", "pairing line", "relay attestation",
                   "PR CI only", "Stage 0 and the battery wait", "cannot pass", "`RELEASE_SHA` is the pin commit",
                   "test_pinned_floor_is_current", "names the engine the tree still pins"):
        assert needle in rule2, needle
    five_a = _step("5a")
    assert "prep commit" in five_a and "pin commit" in five_a and "two commits" in five_a
    four = _step("4")
    assert "pairing line" in four and "names the engine the tree still pins" in four
    order = _text()[_text().index("## Order: one gated sha") : _text().index("## What a change voids")]
    assert "prep commit" in order and "pin commit" in order, "the Order table says where a paired cut differs"
    assert "before the PR is opened" not in _step("8"), "stage 0's --require-windows moved to the pin commit"
    assert "before the pin commit is pushed" in _step("8")


def test_11b_makes_both_proofs_on_the_merge_and_carries_post_gate_notes() -> None:
    """Sam 2026-12-16 replaced input-keyed reuse of these two proofs with the docs-readers patch-id carry (which refuses a
    merge) and the write-seam exact tree, so the back-merge has no reuse path: a hand input comparison is no proof."""
    step = _step("11b")
    assert "misses every input of that leg" not in step and "<equivalence evidence>" not in step
    assert "make the proof of each leg on `M`" in step
    assert "--skip-docs-readers '<reason>' --skip-write-seam '<reason>'" in step
    assert "post-gate note" in step and "release body" in step


def test_11d_rebuilds_the_meta_test_manifest_on_a_linux_lab_host() -> None:
    step = _step("11d")
    for needle in ("tests/meta_surfaces.json.gz", "scripts/meta_tests.py build", "--host chas!", "Linux", "macOS", "hellmini",
                   "scripts/meta_tests.py staleness --repo .", "0 stale", "2 run-all", "test_docs_reference_rot",
                   "test_e2e_bash32_brace_expansion_lint", "clean", "alone", "about 16 minutes", "never blocks",
                   "never rebuild", "from the primary checkout", "git commit -m", "scripts/git-push-develop.sh --source HEAD"):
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


def test_the_rulings_table_maps_the_rulings_five_process_rules_to_the_skills_rules() -> None:
    text = _text()
    table = text[text.index("## Rulings this skill carries") : text.index("## Steps")]
    assert "the ruling's process rules 1 to 5, which are rules 6, 7 and 8, Step 8, rules 1 to 3 and rule 5" in table
    assert "rule 4 there is the design's release-branch rule" in table


def test_the_lane_document_follows_the_renumbering() -> None:
    lane = " ".join(LANE.read_text(encoding="utf-8").split())
    assert "6d do not apply" not in lane and "Step 8's pre-push greps" not in lane
    assert "Step 8 (stage 0" in lane
    assert "the migration decisions" in lane
    assert "(unchanged" not in lane, "stage 0 runs with a different base on this lane"
    assert "scripts/stage0_checks.py --release --base vX.Y.Z" in lane, "the lane branch is cut off the base tag"
    assert "--enforce" not in lane
    post = lane[lane.index("**7. Post-publish.**"):]
    assert "Step 11d" in post, "the manifest rebuild runs after every client release, this lane included"
    assert "Step 11e" in post, "the seed bake for the version just published runs after every client release, this lane included"
    assert "11b, 11c, 11d, 11e, 12 and 12a" in _section("## Plugin-only fast lane")


def test_the_contributing_walk_names_the_steps_that_exist() -> None:
    text = " ".join((ROOT / "docs" / "contributing.md").read_text(encoding="utf-8").split())
    walk = text[text.index("What the skill walks, in order:"):][:2200]
    assert "the preflight (0c)" not in walk and "the pre-push verification (8)" not in walk
    assert "stage 0 on the release commit (8)" in walk and "the release battery" in walk and "(11d)" in walk
    assert "Step 6d" not in text and "Step 6e's migration paragraph" in text


def test_the_ci_rules_name_the_leg_that_runs() -> None:
    rules = (ROOT / ".claude" / "rules" / "ci-and-runners.md").read_text(encoding="utf-8")
    line = next(ln for ln in rules.splitlines() if "Never rename a required job" in ln)
    assert "--only mandatory-pins" in line and "Step 7b" in line
    assert "--only ci-evidence-contexts" not in line


def test_cutting_a_release_says_what_the_deep_cut_changed() -> None:
    text = " ".join(CUTTING.read_text(encoding="utf-8").split())
    assert "2026-12-15" in text and "stage 0" in text
    for phrase in ("removed hand preflight", "source.sha pin PR (Step 8a)", "migration-branch step (6d)", "Step 11d", "mandatory-pins"):
        assert phrase in text, phrase
    assert "nexus-zzbtl" not in text, "docs/ must not cite a bead id newer than tests/fixtures/bead_ids.txt"
    assert not re.search(r"\b0c\b", text), "Step 0c is deleted; the document names the removed preflight and no step number"


def test_the_history_file_keeps_why_each_step_left() -> None:
    text = HISTORY.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert "## The 2026-12-15 deep cut: what left the checklist and why" in text
    section = flat[flat.index("## The 2026-12-15 deep cut"):]
    for needle in ("hand preflight (0c)", "Step 8", "8a", "6d", "6f", "lsg", "pkgup", "dual", "resolve", "plugin canary",
                   "release-preflight-unique", "ci-evidence-contexts", "8.9.0", "four release-PR CI restarts",
                   "mandatory-pins", "passes when its pin skips", "the prep commit"):
        assert needle in section, needle
    assert "nexus-zzbtl" not in text, "docs/ must not cite a bead id newer than tests/fixtures/bead_ids.txt"
    assert "## 0c: why the preflight runs cheap checks first (retired 2026-12-15)" in text


def test_one_go_covers_the_freeze_and_the_tag_push() -> None:
    # Confirmation round (nexus-zzbtl.24 r2): the second go must not read as a second ask of Sam.
    flat = _flat(_text())
    assert "Sam's one go for the named release covers both; nobody asks him a second time" in flat
    assert "the owner pushes the client tag without asking again" in flat



# --- Fix round for the phase review, critique and paired-cut walk of aa718a1898 (nexus-zzbtl.21) -------------------------------

ENGINE_SKILL = ROOT / ".claude" / "skills" / "engine-release" / "SKILL.md"
CHECK_CLASSES = ROOT / "docs" / "agents" / "check-classes.md"
CI_RULES = ROOT / ".claude" / "rules" / "ci-and-runners.md"


def _rules() -> str:
    return _section("## The go and the rules of a cut")


def _rule(number: int) -> str:
    section = _rules()
    start = section.index(f" {number}. ")
    nxt = section.find(f" {number + 1}. ", start)
    return section[start : nxt if nxt != -1 else len(section)]


def test_the_relay_of_a_paired_cut_goes_in_two_parts_so_no_step_waits_on_a_later_one() -> None:
    """The walk's B1 deadlock: stage 0 needs the attestation, the attestation needs the relay, the relay waited for 6e, 6e waits for stage 0."""
    five_a = _step("5a")
    assert "Part 1 of the relay" in five_a and "Part 2 of the relay" in five_a
    assert "--record-relay-attestation" in five_a and "before the pin commit" in five_a
    assert "right after the paste" in five_a, "the attestation is recorded where the engine skill records it, after the paste"
    assert "no step here waits" in five_a, "part 2 is the only part that waits for 6e"
    assert "Before the commit, run `uv run python scripts/list_data_effects.py" not in five_a, "the client does not record it ahead of the paste"
    six_e = _step("6e")
    assert "Part 1" in six_e and "does not wait for 6e" in six_e
    assert "Part 2 of the relay" in six_e and "the deploy request" in six_e
    rule2 = _rule(2)
    assert "Part 1 of the relay" in rule2, "the pin commit follows part 1 and takes the attestation it recorded"
    stage0 = _step("8")
    assert "--paired-deploy" in stage0
    order = _text()[_text().index("## Order: one gated sha") : _text().index("## What a change voids")]
    assert "Part 1 of the relay" in order and "Part 2" in order
    # the scripts the text names: part 1's record flag exists, and stage 0's paired form is what reads it
    assert "--record-relay-attestation" in (ROOT / "scripts" / "list_data_effects.py").read_text(encoding="utf-8")
    floor = (ROOT / "scripts" / "check_engine_release_floor.py").read_text(encoding="utf-8")
    assert "check_data_effect_relay" in floor and "--paired-deploy" in floor
    # no remaining wording says the relay as a whole waits for 6e
    flat = _flat(_text())
    assert not re.search(r"(?<!Part \d of )the relay waits for this 6e", flat), "only Part 2 of the relay waits for 6e"


def test_paired_means_a_client_release_will_pin_this_tag_and_the_owner_decides_at_the_go() -> None:
    rule2 = _rule(2)
    assert "paired" in rule2 and "will pin this tag" in rule2
    assert "The owner decides which at the go and records it on the cut bead" in rule2 and "no longer pins this tag" in rule2
    assert "unpaired" in rule2 and "Step 5b.1" in rule2 and "Step 3h" in rule2, "a slip makes the cut unpaired and the unpaired-only item (5b.1) runs"
    # the client skill states nothing about leg B beyond the table row (test_leg_b_is_not_described_as_deleted...): say it without the label
    assert not re.search(r"leg B", _text())
    engine = ENGINE_SKILL.read_text(encoding="utf-8")
    assert "5b.1" in engine and "unpaired" in engine


def test_the_relay_hold_trigger_is_engine_step_5b_and_the_figures_are_the_union() -> None:
    six_e = _step("6e")
    assert "meets engine Step 5b's trigger (a changeset or a data-shape change)" in six_e
    assert "paired cut that carries a schema change" not in _text()
    for figure in ("the floor, the seed count, the row-count reconciliation, the `nx upgrade` time and WAL figure, the wall time of each start, "
                   "and the engine named on each start line",):
        assert figure in six_e, figure
    engine = _flat(ENGINE_SKILL.read_text(encoding="utf-8"))
    assert "Trigger: `service/` since the last engine tag includes a new Liquibase changeset, or any change to a data shape" in engine
    rows = [ln for ln in _text().splitlines() if ln.startswith("| ") and ("legb-relay" in ln or "Step 5b" in ln)]
    sam = next(ln for ln in rows if "nexus/sam-ruling-engine-skill-legb-relay-2026-12-16" in ln)
    assert "schema change" in sam and "Step 5b" not in sam, "Sam's row carries his ruling's words, not the widened trigger"
    wider = next(ln for ln in rows if "Step 5b" in ln)
    assert "halcyon (coordinator)" in wider and "Part 1" in wider and "Part 2" in wider


_JAVA_JOB = "Java tests + jOOQ codegen drift guard"


def _jq(expr: str, check_runs: list[dict]) -> list[str]:
    """Apply a `gh api -q` expression from the skill to a sample check-runs response, as `gh api -q` does (jq over the JSON body)."""
    jq = shutil.which("jq")
    assert jq, "jq is not on PATH: the behaviour pins below cannot run, and a pin that skips proves nothing"
    out = subprocess.run([jq, "-r", expr], input=json.dumps({"total_count": len(check_runs), "check_runs": check_runs}),
                         capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def _run(name: str, conclusion: str | None, status: str = "completed") -> dict:
    return {"name": name, "conclusion": conclusion, "status": status}


def _rule1_commands() -> tuple[str, str]:
    """(the TAG_SHA expression, the develop-sha expression) as the skill's rule 1 writes them."""
    exprs = re.findall(r"-q '([^']*)'", _rule(1))
    tag = [e for e in exprs if '!= "skipped"' in e]
    dev = [e for e in exprs if "pytest-gate" in e]
    assert len(tag) == 1 and len(dev) == 1, exprs
    return tag[0], dev[0]


def _develop_sha_green(lines: list[str], carries_service: bool) -> bool:
    """The sentence of rule 1, applied: pytest-gate reads success, and so does the Java job when the cut carries service/ changes."""
    needed = ["pytest-gate"] + ([_JAVA_JOB] if carries_service else [])
    return all(f"{name} success" in lines for name in needed)


def test_the_tag_sha_is_read_strictly_and_the_develop_sha_by_the_checks_that_judged_it() -> None:
    rule1 = _rule(1)
    assert "the engine `TAG_SHA` is green as the engine skill's Step 1b reads it" in rule1
    assert "filter=latest" in rule1 and "total_count" in rule1
    assert "`pytest-gate` for CI" not in rule1, "the old two-named-checks reading of TAG_SHA is gone"
    assert "Until nexus-zzbtl.17 lands" not in rule1 and "stays valid after" in rule1
    assert "report mode" in rule1 and "`RELEASE_GO_FREEZE_OK` means both read green" in rule1, "the marker, not the exit code, is the reading"
    engine = ENGINE_SKILL.read_text(encoding="utf-8")
    assert '.conclusion != "success" and .conclusion != "skipped"' in engine and "total_count" in engine
    tag_expr, dev_expr = _rule1_commands()

    # TAG_SHA: every latest check-run success or skipped, and at least one; a neutral or cancelled one refuses.
    all_green = [_run("pytest-gate", "success"), _run("lint", "skipped"), _run(_JAVA_JOB, "success")]
    assert _jq(tag_expr, all_green) == [], "success and skipped only reads green"
    for bad in ("neutral", "cancelled", "failure", "timed_out"):
        assert _jq(tag_expr, all_green + [_run("report-leg", bad)]) == [f"report-leg {bad}"], bad
    assert _jq(tag_expr, all_green + [_run("queued-leg", None, "in_progress")]) == ["queued-leg in_progress"], "an unfinished run is not green"
    assert _jq(".total_count", []) == ["0"], "a sha CI has not queued has no check-run: the second command reads 0"
    assert "`total_count` above 0" in rule1 and "0 is not green" in rule1

    # develop sha: pytest-gate success (plus the Java job when the cut carries service/); a neutral, skipped or cancelled other run
    # does not block, because such a run judged nothing.
    noise = [_run("report-leg", "neutral"), _run("old-run", "cancelled"), _run("optional", "skipped")]
    both = _jq(dev_expr, [_run("pytest-gate", "success"), _run(_JAVA_JOB, "success")] + noise)
    assert _develop_sha_green(both, carries_service=True) and _develop_sha_green(both, carries_service=False)
    only_gate = _jq(dev_expr, [_run("pytest-gate", "success")] + noise)
    assert _develop_sha_green(only_gate, carries_service=False), "neutral or cancelled runs do not block"
    assert not _develop_sha_green(only_gate, carries_service=True), "service/ changes need the Java job"
    assert not _develop_sha_green(_jq(dev_expr, [_run("pytest-gate", "failure")] + noise), carries_service=False)
    assert not _develop_sha_green(_jq(dev_expr, [_run("pytest-gate", "cancelled")] + noise), carries_service=False), "pytest-gate itself must succeed"
    assert not _develop_sha_green(_jq(dev_expr, [_run(_JAVA_JOB, "success")] + noise), carries_service=False), "no pytest-gate run: not green"
    assert not _develop_sha_green(_jq(dev_expr, [_run("pytest-gate", "success"), _run(_JAVA_JOB, "failure")]), carries_service=True)
    for needle in ("`pytest-gate`", _JAVA_JOB, "`service/` changes", "does not block", "judged nothing"):
        assert needle in rule1, needle
    sentence = next(sn for sn in rule1.split(". ") if "does not block" in sn)
    for word in ("neutral", "cancelled", "report-mode"):
        assert word in sentence, f"the sentence that says what does not block names {word}: {sentence}"


def test_cutting_a_release_names_no_deleted_step() -> None:
    text = CUTTING.read_text(encoding="utf-8")
    assert not re.search(r"\bStep 0c\b|\b0c\b", text), "Step 0c is deleted"


def test_the_stress_command_names_the_limit_an_integration_range_needs() -> None:
    rule8 = _rule(8)
    assert "--max-minutes 60" in rule8 and "integration" in rule8 and "partial" in rule8
    assert "--proof stress.json --max-minutes 60" in rule8
    script = (ROOT / "scripts" / "stress_new_tests.py").read_text(encoding="utf-8")
    assert '"--max-minutes"' in script and "DEFAULT_MAX_MINUTES = 30" in script and "DEFAULT_MAX_MINUTES_INTEGRATION = 60" in script
    assert 'proof["state"] = "partial"' in script


def test_a_cut_with_no_engine_cut_in_it_still_runs_the_header_class_guard_before_the_tag() -> None:
    step = _step("8")
    grep = "git diff <last-client-tag>..HEAD -U0 -- src/nexus conexus | grep '^+' | grep -oE '\"X-[A-Za-z0-9-]+\"' | sort -u"
    assert grep in step
    assert grep in ENGINE_SKILL.read_text(encoding="utf-8"), "the client text copies the engine skill's 3e grep"
    for needle in ("engine-release Step 3e", "report mode", "cut bead", "unexplained", "edge change"):
        assert needle in step, needle
    assert "git tag -l 'v[0-9]*' --sort=-v:refname | head -1" in step


def test_a_release_note_added_after_the_gates_is_built_from_the_existing_release_body() -> None:
    step = _step("11b")
    edit = step.index("gh release edit vX.Y.Z --notes-file")
    assert "gh release view vX.Y.Z --json body" in step[: edit + 80], "11b builds the file from the body the release has before it replaces it"
    assert "replaces the whole body" in step


def test_the_cloud_leg_harness_is_not_called_pre_tag() -> None:
    row = next(ln for ln in CHECK_CLASSES.read_text(encoding="utf-8").splitlines() if ln.startswith("| `tests/scripts/test_cloud_leg.py`"))
    assert "pre-tag" not in row and "after the deploy" in row


def test_dual_has_a_hand_command_until_the_nightly_step_reaches_main() -> None:
    flat = _flat(_text())
    assert "tests/e2e/dual-embedder-gate.sh" in flat and "local-service-gate-nightly.yml" in flat
    assert "until a release that carries" in flat or "until the release that carries" in flat
    assert (ROOT / "tests" / "e2e" / "dual-embedder-gate.sh").exists()
    nightly = (ROOT / ".github" / "workflows" / "local-service-gate-nightly.yml").read_text(encoding="utf-8")
    assert "tests/e2e/dual-embedder-gate.sh" in nightly and "workflow_dispatch" in nightly, "the hand routes the text names exist"


def test_the_ci_rules_call_the_mandatory_pins_hand_run_by_its_own_name() -> None:
    rules = CI_RULES.read_text(encoding="utf-8")
    assert "ci-evidence-contexts" not in rules, "that is a different leg, the one that passes when its pin skips"
    assert "mandatory-pins check" in rules


def test_11c_does_not_call_itself_the_only_canary_run_of_the_lane() -> None:
    step = _step("11c")
    assert "first and only run" in step, "a full cut runs the canary once, here"
    assert "the plugin-only lane's battery runs the live canary" in step, "the lane's battery runs it live first, so there this is the second"
    battery = (ROOT / "tests" / "e2e" / "release-battery.sh").read_text(encoding="utf-8")
    assert "NX_BATTERY_PLUGIN_GATE_LIVE" in battery and "--plugin-only" in battery


def test_the_lane_document_says_which_rules_of_a_cut_apply() -> None:
    lane = _flat(LANE.read_text(encoding="utf-8"))
    assert "The rules of a cut on this lane" in lane
    block = lane[lane.index("The rules of a cut on this lane"):][:1800]
    for needle in ("Rule 1", "Rules 2 and 3", "Rules 4 to 6", "Rules 7 and 8", "--base vX.Y.Z", "no develop sha"):
        assert needle in block, needle


def test_step_9_names_the_non_additive_relay_and_deploy_order() -> None:
    step = _step("9")
    assert "the relay goes out with a named trigger before the client tag, and the deploy fires at the tag" in step
    assert "waits for conexus to confirm the redeploy is staged" in step



# ---- cleanup round (nexus-zzbtl.21): attribution, Step 9's ledger tree, the lane's pins run, filter=latest, the 72 h window ----


def _units(text: str) -> list[str]:
    """Sentences and table cells of the flattened skill, so a credit sits beside only the claim it belongs to."""
    return [u for u in re.split(r"(?<=\.)\s+|\s\|\s|\n", text) if u.strip()]


def test_sam_is_credited_only_for_the_schema_change_hold_not_for_the_5b_trigger_or_the_two_parts() -> None:
    """His ruling (T2 nexus/sam-ruling-engine-skill-legb-relay-2026-12-16) says a paired cut with a schema change waits for 6e.
    The Step 5b trigger and the Part 1 / Part 2 split are the coordinator's, under his approve-all of the deep cut."""
    flat = _flat(_text())
    for unit in _units(flat):
        if re.search(r"Step 5b|Part 1|Part 2|two parts", unit):
            assert not re.search(r"\(Sam,? 2026-12-16", unit), f"Sam is credited beside the 5b trigger or the two parts: {unit[:240]}"
    assert "halcyon (coordinator), 2026-12-16, under Sam's approve-all of the deep cut" in flat
    assert any("a paired cut with a schema change waits for 6e" in u.lower() and re.search(r"\(Sam,? 2026-12-16", u) for u in _units(flat)), (
        "the paragraph credits Sam for the schema-change hold in his words"
    )
    row = next(ln for ln in _text().splitlines() if ln.startswith("| ") and "a paired cut with a schema change waits for 6e" in ln.lower())
    assert "nexus/sam-ruling-engine-skill-legb-relay-2026-12-16" in row, "the table row cites his ruling"
    rules = CI_RULES.read_text(encoding="utf-8")
    assert "halcyon (coordinator), 2026-12-15, under Sam's approve-all of the deep cut" in rules, "the attribution form this one matches"


_ADDITIVE_COMMAND = "uv run python scripts/check_engine_release_floor.py --client-precondition engine-service-vX.Y.Z --release vA.B.C"


def test_step_9_additive_test_is_the_floor_script_given_this_release_and_says_what_its_exits_mean() -> None:
    step = _step("9")
    assert f"`{_ADDITIVE_COMMAND}`" in step or _ADDITIVE_COMMAND in step, "Step 9 names the script's command, as the engine skill does"
    assert "`RELEASE_SHA`" in step and "release tree" in step, "the tree it runs in is named"
    assert "judges `## Unshipped` and this release's tagged Shipped entries together" in step, "what it reads, from _check_release_tree_ledger"
    assert "Step 4b has moved" in step and "``shipped in `vA.B.C` ``" in step
    for needle in ("Exit 0", "additive branch", "Exit 1", "non-additive branch", "Exit 2", "0 entries examined", "LEDGER READ REFUSED", "no wire-contract entry"):
        assert needle in step, needle
    assert 'grep -F "shipped in' not in step and "awk '" not in step, "the hand read is gone: the script reads the entries"
    assert "All wire-ledger `## Unshipped` entries carry" not in step
    assert "never the develop tip" in step, "develop's ledger lacks this release's Shipped entries"
    assert "reads nothing of them" not in step, "without --release the check reads ## Unshipped, which on develop still lists this release's entries"
    assert "without `--release` the check reads `## Unshipped`, so on develop it would judge them there" in step


def test_the_step_9_command_and_its_flags_exist_in_the_floor_script_and_agree_with_the_engine_skill() -> None:
    script = ROOT / "scripts" / "check_engine_release_floor.py"
    helptext = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, check=True).stdout
    assert "--client-precondition" in helptext and "--release" in helptext
    refused = subprocess.run([sys.executable, str(script), "--release", "v1.2.3"], capture_output=True, text=True, check=False)
    assert refused.returncode == 2 and "--release is only valid with --client-precondition" in refused.stderr
    source = script.read_text(encoding="utf-8")
    for printed in ("entries examined", "LEDGER READ REFUSED", "0 entries examined is legitimate here"):
        assert printed in source, f"the skill quotes what the script prints: {printed}"
    engine = _flat(ENGINE_SKILL.read_text(encoding="utf-8"))
    assert _ADDITIVE_COMMAND in engine and _ADDITIVE_COMMAND.replace("`", "") in _flat(_text()), "both skills give the same command"


def test_the_release_pr_ledger_only_check_judges_unshipped_only_and_step_9_judges_this_releases_entries() -> None:
    flat = _flat(_text())
    assert "`--ledger-only` also judges the `## Shipped` entries" not in flat, "the release-tree Shipped reading on the PR gate deadlocked a non-additive paired cut"
    assert "`--ledger-only` judges `## Unshipped` only, on every tree" in flat
    assert "`0 Unshipped examined; N Shipped for vX.Y.Z, judged at Step 9`" in flat
    assert "the client half shipping, which is the expected state, not a fault" in flat
    assert "Step 9's `--client-precondition` command with `--release` is the one check that judges those entries" in flat


def test_a_slipped_cut_records_the_attestation_in_the_engine_checkout() -> None:
    rule2 = _flat(_text()).split("2. A cut is paired when a client release will pin this tag", 1)[1][:2500]
    slip = rule2[rule2.index("If the client release slips"):][:900]
    assert "records and commits the relay attestation in the engine checkout" in slip
    assert slip.index("DATA EFFECTS paste") < slip.index("before `--client-precondition`"), "recorded after the paste, before the check that reads it"



def test_step_0_says_what_a_paired_cut_past_72_hours_does() -> None:
    step = _step("0")
    assert "--paired-tag-max-age-hours <h>" in step and "unpaired" in step
    assert "slips past 72 h and still pins this tag" in step, "the slip case is named"
    floor = (ROOT / "scripts" / "check_engine_release_floor.py").read_text(encoding="utf-8")
    assert '"--paired-tag-max-age-hours"' in floor and "type=float" in floor
    stage0 = STAGE0.read_text(encoding="utf-8")
    assert '"--paired-tag-max-age-hours"' in stage0, "stage 0 forwards the window to its release-floor leg"
    after = step.split("--paired-tag-max-age-hours <h>", 1)[1][:1400]
    assert "scripts/stage0_checks.py --release" in after and "--paired-deploy engine-service-vX.Y.Z --paired-tag-max-age-hours <h>" in after
    assert "run the floor check directly" not in step, "stage 0 takes the flag; no workaround"


def test_the_plugin_only_lane_runs_the_mandatory_pins_hand_run_before_its_merge() -> None:
    part2 = _step("7b").split("Part 2.")[1]
    assert "plugin-only lane" in part2 and "before the merge" in part2, "7b Part 2 says the lane runs the mandatory-pins hand run"
    lane = _flat(LANE.read_text(encoding="utf-8"))
    publish = lane[lane.index("**6. Publish.**"):][:1800]
    assert "--only mandatory-pins" in publish and "Step 7b" in publish and "before the merge" in publish
    assert publish.index("--only mandatory-pins") < publish.index("Then merge"), "the run precedes the merge it gates"
    assert "mandatory-pins" in (ROOT / "tests" / "e2e" / "release-preflight.sh").read_text(encoding="utf-8")


def _gh_shim(tmp_path: Path, runs: list[dict]) -> Path:
    """A `gh` that answers a check-runs read the way GitHub does: `filter=latest` in the URL keeps only the newest run of each name,
    anything else returns every run, stale ones too. `runs` is oldest first."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    data = tmp_path / "runs.json"
    data.write_text(json.dumps(runs), encoding="utf-8")
    shim = bindir / "gh"
    shim.write_text(
        "#!/usr/bin/env python3\n"
        "import json, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "url = next(a for a in args[1:] if not a.startswith('-') and '/' in a)\n"
        "expr = args[args.index('-q') + 1]\n"
        f"runs = json.load(open({str(data)!r}))\n"
        "if 'filter=latest' in url:\n"
        "    newest = {}\n"
        "    for r in runs:\n"
        "        newest[r['name']] = r\n"
        "    runs = list(newest.values())\n"
        "body = json.dumps({'total_count': len(runs), 'check_runs': runs})\n"
        "sys.stdout.write(subprocess.run(['jq', '-r', expr], input=body, capture_output=True, text=True, check=True).stdout)\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return bindir


def _rule1_gh_command(marker: str) -> str:
    cmds = re.findall(r"gh api [^`]*", _rule(1))
    found = [c.strip() for c in cmds if marker in c]
    assert found, (marker, cmds)
    return found[0]


def _run_rule1(tmp_path: Path, marker: str, runs: list[dict]) -> list[str]:
    shim = _gh_shim(tmp_path, runs)
    cmd = _rule1_gh_command(marker).replace("<tag-sha>", "a" * 40).replace("<develop-sha>", "b" * 40)
    out = subprocess.run(["bash", "-c", cmd], env={"PATH": f"{shim}:{os.environ['PATH']}"}, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def test_every_check_run_read_in_rule_1_carries_filter_latest() -> None:
    reads = [c for c in re.findall(r"gh api [^`]*", _rule(1)) if "check-runs" in c]
    assert len(reads) == 3, reads  # the TAG_SHA read, its total_count read, the develop sha read
    for read in reads:
        assert "filter=latest" in read, f"a check-runs read without filter=latest sees stale runs: {read[:120]}"


def test_a_stale_success_and_a_later_failure_of_pytest_gate_does_not_read_green_on_the_develop_sha(tmp_path: Path) -> None:
    stale = [_run("pytest-gate", "success"), _run(_JAVA_JOB, "success"), _run("pytest-gate", "failure")]
    lines = _run_rule1(tmp_path, "pytest-gate", stale)
    assert "pytest-gate success" not in lines, f"a rerun that failed after an earlier success reads green: {lines}"
    assert "pytest-gate failure" in lines
    assert not _develop_sha_green(lines, carries_service=False)


def test_a_failed_run_followed_by_a_green_rerun_reads_green_on_the_tag_sha(tmp_path: Path) -> None:
    rerun = [_run("pytest-gate", "failure"), _run("pytest-gate", "success"), _run("lint", "skipped")]
    assert _run_rule1(tmp_path, '!= "skipped"', rerun) == [], "the latest run of each check decides; a failure the rerun superseded is not a refusal"


# ---- the picks gate (nexus-zzbtl) ------------------------------------------------------------------------------------------

_PICKS_GATE = "scripts/check_release_picks_green.py"


def _numbered_rule(n: int) -> str:
    """Rule *n* of "The go and the rules of a cut", the one line, whitespace collapsed (the skill has other numbered lists)."""
    text = _text()
    start = text.index("## The go and the rules of a cut")
    nxt = re.search(r"^## ", text[start + 5 :], re.M)
    body = text[start : start + 5 + (nxt.start() if nxt else len(text))]
    match = re.search(rf"^{n}\. .*$", body, re.M)
    assert match, f"no rule {n} line under the rules of a cut"
    return _flat(match.group(0))


def test_the_picks_gate_is_called_at_step_7_after_the_merges_and_before_the_first_push() -> None:
    step7 = _step("7")
    assert f"uv run python {_PICKS_GATE} --release-ref HEAD --base origin/main --develop origin/develop" in step7
    assert "After any cherry-pick or merge into the release branch and before its first push" in step7
    assert step7.index("git merge origin/main") < step7.index(_PICKS_GATE), "the gate runs after the merge of main, never before it"


def test_the_picks_gate_is_called_in_the_release_branch_fix_rules_4_and_7() -> None:
    assert _PICKS_GATE in _numbered_rule(4)
    rule7 = _numbered_rule(7)
    assert f"uv run python {_PICKS_GATE} --release-ref HEAD" in rule7
    assert "before every later push to the release branch" in rule7
    assert rule7.index(_PICKS_GATE) < rule7.index("select_affected_tests"), "the picks gate comes before the affected-test selection"


def test_the_picks_gate_text_names_flags_and_exits_the_script_has() -> None:
    src = (ROOT / _PICKS_GATE).read_text(encoding="utf-8")
    for flag in ("--release-ref", "--base", "--develop"):
        assert f'"{flag}"' in src, f"the skill names {flag}; the script has no such flag"
    assert "exit 2 means gh or git could not be read" in _step("7")


def test_the_picks_gate_call_is_preceded_by_a_fetch_and_the_picks_are_made_with_x() -> None:
    step7 = _step("7")
    gate_paragraph = step7[step7.index("After any cherry-pick or merge into the release branch") :]  # the cut's own fetch is above it
    assert gate_paragraph.index("git fetch origin develop main") < gate_paragraph.index(f"python {_PICKS_GATE}")
    assert "git cherry-pick -x <sha>" in step7
    assert "git fetch origin develop main" in _numbered_rule(7)
    assert "git cherry-pick -x" in _numbered_rule(4)


def test_each_refusal_reason_of_the_picks_gate_has_a_remedy_line_in_step_7() -> None:
    text = _text()
    start = text.index("The remedy by reason:")
    block = _flat(text[start : text.index("\n\n", start)])
    for reason, remedy in (
        ("no covering run yet, or in progress", "wait for the develop run"),
        ("red:", "rerun that develop run, or fix on develop and pick the fix"),
        ("release carries content CI at D did not test", "re-pick at a develop commit that has a green run, or wait for one"),
        ("pick from a commit not on develop", "land it on develop first"),
        ("the cut point has no CI run of its own", "cut at a commit that has one"),
        ("Java job missing or not green", "Service CI on that `service/` tree"),
    ):
        assert reason in block and remedy in block, f"no remedy line for: {reason}"
    src = (ROOT / _PICKS_GATE).read_text(encoding="utf-8")
    for reason in ("no covering run yet", "which is not on develop", "release carries content CI at", "cut at a commit that has one", "fetch origin develop first"):
        assert reason in src, f"the skill documents a refusal the script does not print: {reason}"


def test_rule_1_reads_the_cut_point_from_the_gate_not_a_parallel_recipe() -> None:
    rule1 = _numbered_rule(1)
    assert "the picks gate's cut-point line" in rule1
    assert f"{_PICKS_GATE} --release-ref <develop-sha> --base origin/main" in rule1
    assert "the gate's same-`service/`-tree rule decides Java" in rule1


def test_the_plugin_only_fast_lane_names_the_picks_gate_where_the_picks_happen() -> None:
    lane = _flat(LANE.read_text(encoding="utf-8"))
    assert f"git fetch origin develop uv run python {_PICKS_GATE} --release-ref HEAD --base vX.Y.Z --develop origin/develop" in lane
    assert lane.index("git cherry-pick -x <sha>") < lane.index(_PICKS_GATE)
    assert "The picks gate refuses a pick whose develop twin has no green develop CI run yet" in lane


def test_rule_6_decision_point_names_one_decision_on_both_counts_and_no_past_cut() -> None:
    rule = _rule(6)
    assert "after 5 `synchronize` records or at the next client release, whichever comes first" in rule
    assert "0.1.213" not in _rules(), "the 0.1.213 cut has happened; a decision point cannot wait for it"
    for rule_text in (_rule(5), rule):
        assert "(colophon)" in rule_text and "halcyon" in rule_text
        assert "one enforce-or-drop decision on both" in rule_text
        assert "stay report-only" in rule_text


def test_rule_5_gives_a_hold_counting_recipe_that_names_a_real_command() -> None:
    rule = _rule(5)
    assert "nx tuple rd board/ci/nexus-develop--push" in rule and "--all --json" in rule
    assert 'select(.dims.kind == "push")' in rule
    assert "K in flight above 0" in rule and "the denominator is the number of push records" in rule
    assert "older client" in rule and "direct `git push` writes no record" in rule
    # the command exists with the flags the recipe uses
    cli = (ROOT / "src" / "nexus" / "commands" / "tuple_cmd.py").read_text(encoding="utf-8")
    for flag in ('"--pattern"', '"--all"', '"--json"'):
        assert flag in cli, f"the recipe uses {flag} but nx tuple rd has no such option"
    # the jq expression parses the line the probe prints
    assert "in flight" in (ROOT / "src" / "nexus" / "ci_release_pr.py").read_text(encoding="utf-8")


def test_rule_6_carry_join_reads_the_attempt_jobs_and_counts_the_right_reds() -> None:
    rule = _rule(6)
    assert 'gh api --paginate "repos/Hellblazer/nexus/actions/runs/<run_id>/attempts/<run_attempt>/jobs?per_page=100"' in rule
    assert "a check run has no `run_attempt`" in rule and "`filter=latest` hides a red that a rerun cleared" in rule
    assert "a conclusion of `failure`" in rule and "named in the record's `carried`" in rule
    assert "`pytest-gate` when the whole-run fan-in is the red step" in rule
    assert "lint family or in the changelog readers" in rule and "is not a miss" in rule
    assert "cancelled" in rule and "carries no information" in rule
    assert "pytest-gate or any unit" not in rule, "the muddled wording is gone"
    assert "commits/<N>/check-runs" not in rule, "the join does not read check runs"


def test_rule_6_denominator_is_paginated_filtered_to_release_branches_and_skips_the_opening_run() -> None:
    rule = _rule(6)
    assert 'gh api --paginate "repos/Hellblazer/nexus/actions/workflows/ci.yml/runs?event=pull_request&per_page=100"' in rule
    assert 'select(.head_branch | startswith("release/"))' in rule
    assert "earliest run on each `head_branch`" in rule
    assert "`carry-shadow-*` artifacts expire after 30 days" in rule
