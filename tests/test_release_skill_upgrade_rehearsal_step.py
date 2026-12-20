"""The release skill's blocking upgrade rehearsal from the user's seat (nexus-f3yqd.5).

It runs on the release commit (Step 5a, after the version bump, so the gate's "both" starts resolve
against the candidate), before the PR is pushed (Step 7b); a failure is a blocker, never waived. Prose
that explains a threshold's history lives in docs/agents/release-gates-history.md, and the pins that
guard it read that file (nexus-release-skill-restructure).
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

DRIVER = Path(__file__).resolve().parent.parent / "scripts" / "upgrade_rehearsal.py"
HISTORY = Path(__file__).resolve().parent.parent / "docs" / "agents" / "release-gates-history.md"


def _driver():
    spec = importlib.util.spec_from_file_location("_upgrade_rehearsal_skill", DRIVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_upgrade_rehearsal_skill"] = module
    spec.loader.exec_module(module)
    return module


SKILL = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "skills"
    / "release"
    / "SKILL.md"
)


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    nxt = re.search(r"^### ", text[start + len(heading) :], re.M)
    return text[start : start + len(heading) + (nxt.start() if nxt else len(text))]


def _history() -> str:
    return " ".join(HISTORY.read_text(encoding="utf-8").split())


def test_the_rehearsal_sits_after_the_release_commit_and_before_the_push() -> None:
    text = SKILL.read_text(encoding="utf-8")
    at = text.index("### 6e. Upgrade rehearsal from the user's seat")
    assert (
        text.index("### 3. Bump version")
        < text.index("### 5a. The release commit")
        < at
        < text.index("### 7b. Push, open the release PR")
        < text.index("Part 2. When the gates are green")
    )
    # the run order is the Order table's: stage 0 and the push that opens the PR come before the battery and 6e; 6f left the
    # pre-tag run (it runs once after the deploy, in the last row)
    table = text[text.index("## Order: one gated sha") : text.index("## What a change voids")]
    assert table.index("| 8, 6e (start), 7b (push and open) |") < table.index("| 8b, 1 |") < table.index("| 6e (verdict) |") < table.index(
        "| 7b (merge), 9 |"
    )
    assert re.search(r"^\| 7 \| 6e \(verdict\) \|", table, re.M), "the order table names 6e alone in its row"
    assert "6f" in table.split("| 7b (merge), 9 |")[1], "6f comes after the tag"


def test_step_7b_opens_the_pr_only_once_6e_is_running() -> None:
    """Sam, 2026-12-20: the release shards go ahead of hand runs, so a 6e still queued when the PR opens waits behind
    them. The running check reads a line the rehearsal itself prints, so that line must stay in the script."""
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("### 7b. ") :]
    part1 = step[: step.index("\nPart 2. ")]
    marks = ["1. Stage 0 is green", "2. Start 6e", "3. Confirm that every part has its lab grant", "4. Tell halcyon", "5. Push and open the PR"]
    at = [part1.index(mark) for mark in marks]
    assert at == sorted(at) and at[-1] < part1.index("gh pr create --base main")
    assert "sam-ruling-chas-release-window-2026-12-20" in part1
    running = "build the wheel under test"
    assert f"grep -L '{running}'" in part1
    assert running in (Path(__file__).resolve().parent / "e2e" / "upgrade-rehearsal.sh").read_text(encoding="utf-8")


def test_the_numbering_note_lists_the_steps_in_the_order_tables_run_order() -> None:
    """The Order table and the numbering note's list are two statements of one run order; a reorder of one
    without the other fails here."""
    text = SKILL.read_text(encoding="utf-8")
    table = text[text.index("## Order: one gated sha") : text.index("## What a change voids")]
    from_table: list[str] = []
    for row in re.findall(r"^\| \d+ \| ([^|]+) \|", table, re.M):
        for part in row.split(","):
            from_table.append(re.sub(r"\s*\(.*\)", "", part).strip())
    note = next(line for line in text.splitlines() if line.startswith("**Numbering note.**"))
    listed = re.search(r"in the order they run \(.*?\): ([0-9a-z, ]+)\.$", note)
    assert listed is not None, "the numbering note has no run-order list"
    assert [s.strip() for s in listed.group(1).split(",")] == from_table


def test_the_step_states_the_three_starts_for_the_serial_run_and_the_parallel_form() -> None:
    step = _step()
    assert "The three starts" in step and "one after another in the serial run and split over hosts in the parallel form" in step
    assert "until the parallel form lands" not in step and "lands with the nexus-6e-parallel branch" not in step
    for start in ("the newest published version below the candidate",
                  "8.2.0, the last release whose PostgreSQL bundle has no pg_background", "`8.2.0+engine-first`"):
        assert start in step, start
    assert "0.1.187" not in step, "the dead engine-version branch is gone"
    three = step.split("**The three starts.**")[1].split("Each start whose old bundle")[0]
    assert "7.76.0" not in three and "7.99.0" not in three and "last published 7.x" not in three, (
        "neither 7.76.0 nor the last 7.x is a default start (Sam 2026-12-17, nexus-uy54u)")
    ur0 = _driver()
    assert ur0.resolve_from_versions("both", ["7.76.0", "7.99.0", "8.2.0", "8.7.1"], candidate="8.8.0") == [
        "8.7.1", "8.2.0", "8.2.0+engine-first"], "the default set has no 7.76.0 and no 7.x, which still resolve by name"
    assert ur0.resolve_from_versions("7.76.0,7.99.0", ["7.76.0", "7.99.0"], candidate="8.8.0") == ["7.76.0", "7.99.0"]
    ur = _driver()
    assert ur.start_kind("8.2.0") == ur.start_kind("8.2.0+engine-first") == "newest-below"


def _step() -> str:
    return " ".join(
        _section(SKILL.read_text(encoding="utf-8"), "### 6e. ").split()
    )  # prose wraps


def test_the_step_runs_the_gate_on_a_lab_host_in_the_background() -> None:
    step = _step()
    assert "lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh" in step
    assert "run_in_background" in step and "outruns a 10-minute foreground call" in step
    assert "7.76.0" in step
    assert "about 13 minutes" in step and "about 20 minutes" in step
    assert "50 to 75 minutes" not in step, "a total wall time nobody measured for the five starts is not claimed"
    assert "900 s" in step


def test_the_step_names_the_gate_line_and_the_exit_codes() -> None:
    step = _step()
    assert (
        "UPGRADE REHEARSAL GATE: <word>" in step
        and "the only one the wrapper reads" in step
    )
    for word in ("`PASSED`", "`FAILED`", "`NOT RUN`", "`NOT THE RELEASE GATE`"):
        assert word in step, word
    assert "exit 0" in step and "exit 1" in step and "exit 2" in step
    assert "Only exit 0 clears 6e" in step
    assert "A FAILED is a release blocker, never waived here" in step
    assert "NOT RUN and NOT THE RELEASE GATE are not passes" in step


def test_the_step_states_the_1200_s_ceilings_and_the_history_keeps_the_old_ones() -> None:
    step = _step()
    assert "`nx upgrade` from 7.76.0: 1200 s" in step
    assert "sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14" in step
    assert "twice the measurement" not in step and "120 s margin" not in step and "12 to 14 s" not in step
    history = _history()
    assert "460 to 662 s" in history and "nexus-mjmjl" in history and "conexus 8.1.1" in history
    assert "twice the measurement" in history and "209 to 211 s" in history
    # an unset ceiling is still a hold for Sam, never a pass
    assert "Sam decides" in step and "does not go past 6e" in step


def test_the_step_is_honest_about_the_limits_and_the_basis() -> None:
    step = _step()
    assert "Sam's decision of record" in step and "(Sam 2026-11-10, halcyon)" in step
    assert "300 times its 0.4 s" in step and "a pure floor against a hang" in step
    assert "bound this fixture's size" in step
    # the figures of record that were moved out with the old ceilings stay in the history file
    history = _history()
    assert "12.7 s from 8.0.0" in history and "12.6 to 14.2 s from 7.99.0" in history
    assert "420 s, calibrated on chas lab-m" in history
    # the silence margin
    assert "silence limit leaves a margin of about 2" in step and "4.0 to 5.1 s" in step


def test_the_step_states_the_pre_pci_rung_line_as_sams_and_report_only() -> None:
    """nexus-518aj: the rung line in the driver and the one the step names are the same number, and the step
    says what it is: Sam's line, set 2026-12-10, report only."""
    ur = _driver()
    step = _step()
    line = f"{ur.PRE_PCI_RUNG_CEILING_S:g} s"
    assert f"against the line of {line} that Sam set on 2026-12-10" in step
    assert f"The {line} is twice the 209 to 211 s whole-upgrade measurement" in step
    assert "provisional" not in step.lower()
    assert ur.PRE_PCI_RUNG_STEP in step
    assert "`within`, `over` or `unreadable`" in step
    assert "adds no finding and fails no start" in step
    assert "stays report only: Sam's line is revisited after two releases of readings" in step
    assert "before any move out of report mode" in step
    assert "the reading takes it out: the rung is the step less the `data-move wait total`" in step
    assert "shows up on the rung" not in step
    assert "pre-PCI rung (report only): N s" in step
    # the measurements it rests on, both on the same fixture, are in the history file
    history = _history()
    assert "103 s inside a 128 s `nx upgrade`" in history and "513 s inside" in history
    assert "the 7.76.0 start read 826 s on 2026-12-16" in history and "the reading now takes it out" in history
    assert "nexus-mjmjl" in history and "halcyon" in step
    # every mention of the line is one of the three known ones: the two above and the earlier-values list
    assert step.count(line) == 3, [m for m in step.split("\n") if line in m]


def test_the_step_scopes_sams_decision_to_the_seven_limits_he_accepted() -> None:
    step = _step()
    assert "Seven limits are Sam's decision of record" in step
    for gate_own in ("1800 s hang guard", "900 s PCI end wait", "50,000-row floor"):
        assert gate_own in step, gate_own
    assert "the ten probe errors" in step and "are the gate's own, not his" in step


def test_the_step_is_blocking_and_the_header_names_no_engine_version_branch() -> None:
    text = SKILL.read_text(encoding="utf-8")
    header = text[text.index("### 6e. ") :].splitlines()[0]
    assert "(BLOCKING, nexus-f3yqd.5)" in header and "0.1.187" not in header
    step = _step()
    assert "`--engine-jar PATH` is how to prove a fixed engine before its tag" in step
    # NEXUS_TARGET_RELEASE is the post-publish rerun, not a pre-tag gate
    assert "post-publish rerun, never the pre-tag gate" in step


def test_the_step_names_the_evidence_line_and_the_infrastructure_outcomes() -> None:
    step = _step()
    assert "FAILURE EVIDENCE PRESERVED: <dir>" in step
    assert "Copy those logs into the cut bead promptly" in step
    for outcome in ("`lab-remote` exit 98", "`lab-run` exit 137", "a dropped ssh"):
        assert outcome in step, outcome
    assert "rerun it" in step and "never run the script unwrapped" in step
    assert "the wrapper print its own `GATE: FAILED` and exit 1" in step


def test_every_driver_limit_is_in_the_step_text_and_sams_values_are_pinned() -> None:
    """A change to a limit in the driver goes red here until the skill and Sam's value agree."""
    ur = _driver()
    step = _step()
    limits = {
        "silence": (ur.DEFAULT_SILENCE_LIMIT_S, "prints nothing for {} s"),
        "newest-below": (
            ur.UPGRADE_CEILINGS_S["newest-below"],
            "`nx upgrade` from the newest release below the candidate: {} s",
        ),
        "last-7x": (
            ur.UPGRADE_CEILINGS_S["last-7x"],
            "`nx upgrade` from the last 7.x: {} s",
        ),
        "pre-pci": (ur.UPGRADE_CEILINGS_S["pre-pci"], "`nx upgrade` from 7.76.0: {} s"),
        "doctor": (ur.DOCTOR_CEILING_S, "`nx doctor` {} s"),
        "search": (ur.SEARCH_CEILING_S, "`nx search` {} s"),
        "package": (ur.PACKAGE_UPGRADE_CEILING_S, "package upgrade {} s"),
    }
    for name, (value, phrase) in limits.items():
        assert value is not None, name
        assert phrase.format(f"{value:g}") in step, (name, value, phrase)
    # Sam's accepted values, 2026-11-10 (relayed by halcyon); nx upgrade ceilings 1200 s, Sam 2026-12-14
    # (T2 nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14)
    assert {name: value for name, (value, _) in limits.items()} == {
        "silence": 10.0,
        "newest-below": 1200.0,
        "last-7x": 1200.0,
        "pre-pci": 1200.0,
        "doctor": 60.0,
        "search": 30.0,
        "package": 120.0,
    }


def test_the_step_tells_a_setup_failure_from_a_judged_breach_and_skips_the_fast_lane() -> (
    None
):
    step = _step()
    assert "A setup failure is not a judged breach" in step
    assert "`setup step ... failed`" in step and "A judged breach" in step
    assert "The plugin-only fast lane does not run it" in step
    assert "are the base tag's, apart from the version" in step
    assert "tree has no gate" not in step, (
        "the old reason decays: a later tag has the gate"
    )


def test_the_step_keeps_the_pci_keep_check_and_the_write_rate() -> None:
    step = _step()
    assert "PCI keep check" in step and "`--engine-jar PATH`" in step
    assert "DURING `nx upgrade`" in step and "second shell" in step
    assert (
        "never seeing a build in flight during `nx upgrade` is a failure".lower()
        in step.lower()
    )
    assert "MB/s" in step and "S*1024*r/MBps" in step


def test_the_step_matches_the_wrapper_on_what_exits_1_and_what_exits_2() -> None:
    step = _step()
    # a wheel build that fails is the wrapper's FAILED exit 1; no usable Python is its NOT RUN exit 2
    assert "or a wheel build that failed" in step
    assert (
        "no usable Python" in step
        and "each prints its own `GATE: NOT RUN` line" in step
    )
    # any non-default option counts, named by the rule and not by a partial list
    assert "some option was set to other than its default" in step
    assert "`--work`, the target, `--json-out` and `--keep-work` do not count" in step


def test_the_step_states_the_hang_guard_and_holds_a_pending_not_run_for_sams_call_once() -> (
    None
):
    step = _step()
    assert "1800 s hang guard" in step and "never makes a pass" in step
    assert step.count("Sam decides") == 1, "said once, where the pending ceiling is"
    assert "while the 7.76.0 ceiling is pending" not in step


def test_the_step_documents_the_seed_cache_as_preparation_only() -> None:
    step = _step()
    assert "Seed cache (preparation only; no criterion, ceiling, limit, judgment or exit code" in step
    assert "`store restored from cache <key> (saved <date>)`" in step
    assert "describes a cache miss" in step, "the wall-time sentence is for a miss"
    assert "30 days" in step
    history = _history()  # the restore mechanics moved out with the old Step 6e text
    assert "What a hit shows the judged steps, against a seed" in history
    assert "three starts a release" in history and "sees no dead catalog owner" in history
    assert "the 50,000-row floor and equals the manifest's" in history
    assert "`seeded (cache miss, saved <key>)`" in step
    assert "`--no-seed-cache`" in step and "makes a pass NOT THE RELEASE GATE" in step
    assert "`$NEXUS_UPGRADE_REHEARSAL_SEED_CACHE`" in step
    # the opt-out is a non-default option in the driver; the cache itself is not
    ur = _driver()
    ap = ur._build_parser()
    base = ["--work", "w", "--target-release", "9.9.9"]
    assert ur.non_default_flags(ap, ap.parse_args(base)) == []
    assert ur.non_default_flags(ap, ap.parse_args([*base, "--no-seed-cache"])) == ["--no-seed-cache"]
    assert ur.seed_cache.CACHE_ENV == "NEXUS_UPGRADE_REHEARSAL_SEED_CACHE"


def test_the_step_judges_the_pci_keep_check_from_the_stop_and_states_the_move_pace_ruling() -> None:
    """Sam 2026-12-14: a same-pid sighting after the stop step finished counts (`judge_pci` anchors at
    `stopped_t`), and the local data-move pace ruling makes this gate the measured run."""
    step = _step()
    assert "from the moment the `nx daemon service stop` step finished" in step and "`judge_pci`" in step
    assert "sam-ruling-880-step6e-2026-12-14" in step
    assert "`NX_DATA_MOVE_SLEEP_MS`" in step and "sam-ruling-880-local-move-pacing-2026-12-14" in step
    assert "This gate is that measured run" in step and "WAL bytes and MB/s" in step


def _obs(ur, t: float):
    return ur.PciObs(t=t, index="pci_demo", pid=4242, phase="building index", blocks_done=1, blocks_total=2,
                     tuples_done=1, tuples_total=2)


def _judge(ur, **kw) -> list[str]:
    """One in-flight build, seen at t=50 (before the restart) and t=60 (after the stop finished at 55, before the
    restart finished at 64); adopted, valid at the end, one pid, no failure events."""
    base = dict(in_flight=[_obs(ur, 50.0)], history=[_obs(ur, 50.0), _obs(ur, 60.0)], valid={"pci_demo": True},
                expected=1, still_building=[], failure_events={}, log_files=["storage_service_jar.log"],
                adopted={"pci_demo"}, restart_t=64.0)
    base.update(kw)
    return ur.judge_pci(**base)


def test_judge_pci_anchors_the_sighting_at_the_stop_and_falls_back_to_the_restart_end() -> None:
    """The behaviour the skill states: a same-pid sighting after the stop step finished counts, even when it
    falls before the whole restart finished. A mutation that anchors at restart_t always fails the first
    assertion; one that ignores restart_t when stopped_t is absent fails the second."""
    ur = _driver()
    assert _judge(ur, stopped_t=55.0) == []
    late = _judge(ur, stopped_t=None)  # no stop time recorded: the anchor is restart_t=64, the sighting at 60 is before it
    assert any("was not seen building again after the restart" in w for w in late), late
    before_stop = _judge(ur, stopped_t=61.0)  # a sighting before the stop finished proves nothing
    assert any("was not seen building again after the restart" in w for w in before_stop), before_stop


def test_the_stamp_wait_exemption_is_one_cut_and_not_a_live_rule() -> None:
    """Sam 2026-12-14 (T2 nexus/sam-ruling-870-stamp-wait-exemption-scope-2026-12-14): the 12-07 exemption was
    8.7.0's alone; from 8.8.0 on every FAILED blocks the tag."""
    step = _step()
    assert "counts as passed" not in step and "sam-ruling-870-step6e-2026-12-07" not in step
    assert "A FAILED is a release blocker, never waived here" in step
    assert "from 8.8.0 on every FAILED blocks the tag" in step
    text = SKILL.read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if "sam-ruling-870-step6e-2026-12-07" in line)
    assert "sam-ruling-870-stamp-wait-exemption-scope-2026-12-14" in row and "one cut (8.7.0)" in row
    assert "stamp-wait exemption" in _history()


def test_the_step_names_the_parallel_form_and_what_clears_it() -> None:
    step = _step()
    assert "tests/e2e/upgrade-rehearsal-parallel.sh" in step and "upgrade_rehearsal_merge.py" in step
    assert "sam-ruling-parallel-6e-2026-12-14" in step and "Either form is the gate; run one, not both" in step
    # every part's wrapper outcome counts, and a dead part is a rerun only when it is infrastructure
    assert "exit 1 or a FAILED line" in step and "fails the gate whatever the part's verdict file says" in step
    assert "exit 75, 97, 98, 130 or 137, or with 255 (an ssh drop)" in step and "rerun that part" in step
    assert "a failed fetch shows as the part's exit 2 with no verdict file" in step
    assert "never rerun only the failed part, on any host, to turn the merge green" in step
    assert "goes to Sam" not in step.split("The parallel form")[1].split("The three starts")[0]
    assert "commands.txt" in step and "keeps the run id" in step
    # the void rule is checked by the merge, which is given the worktree
    assert "the merge is given the worktree the script ran from" in step
    assert "voids on ANY new commit or tracked change, so it is stricter than the void table" in step
    assert "uncommitted bump" not in step and "Record the merge's last line and `merged.json` on the bead" in step
    assert "default `chas=1,qwent=1,hellmini=1`" in step and "each start to the first host with a free slot" in step
    assert "Slots are placement only" in step and "every part is dispatched at once, the longest first" in step
    assert "chas gets 8.2.0, qwent 8.2.0+engine-first and hellmini the newest-below start (three starts on three slots)" in step
    parallel = step.split("**The parallel form.**")[1].split("**The three starts.**")[0]
    for stale in ("one after another", "would wait for the first", "longer than 7.76.0 alone"):
        assert stale not in parallel, stale
    assert "the rest are placed in a second round by the same rule and the script says so in one line" in step
    assert "Each start is a part" in step and "its own stable detached worktree, `<main checkout>/../nexus-wt/.6e-parts/part-N`" in step
    # evidence stays on each part's host; the cut bead gets every part's lines
    assert "stays on that part's host" in step and "read every `part-N.out`" in step
    assert "per-part lines (host, lab-remote exit, starts, wheel digest)" in step
    assert "lab-remote moves a plain `--host` run only to a host of the same OS family" in step and "so dropping the pin helps only a part whose copy is cold" in step
    assert "A moved part keeps the class of the host it was planned on" in step and "`git worktree remove --force <dir>`" in step
    assert "one lock covers every release worktree that uses that root" in step and "`TRUNCATED.txt`" in step and "--class chas=lab-m,qwent=lab-4c8g" in step
    assert "`part-N/evidence`" in step and "`NEXUS_6E_PARTS_ROOT` moves the root" in step
    assert "no uncommitted change to a tracked file" in step and "prints `RELEASE_SHA` and each part's HEAD" in step
    assert "then its `collect N` line, then the merge line" in step
    assert "AGENTS.md rule 12" in step


def test_the_step_records_qwents_first_readings_of_the_ceiling() -> None:
    step = _step()
    assert "qwent's first readings of the 1200 s ceiling (2026-12-14, lab-m, one run each; T2 `nexus/6e-parallel-first-runs-2026-12-14`)" in step
    assert "took 49 minutes wall and its merge was PASSED" in step
    for reading in ("13 s from 8.7.1", "378 s from 7.99.0", "786 s from 7.76.0", "406 s from 8.2.0", "434 s from 8.2.0+engine-first"):
        assert reading in step, reading
    assert "chas, 8.8.0 gate: 18, 492, 1018, 497 and 485 s" in step
    assert "qwent has no reading" not in step


def test_a_hand_from_version_run_stays_a_trial() -> None:
    text = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "A hand `--from-version` run carries no run id and never merges, so it stays a trial" in text


def test_the_release_runs_the_parallel_form_because_a_grant_ends_at_7200_s() -> None:
    """The 8.10.2 serial run on hellmini was ended at lab-run's 7200 s cap, its three cache-miss seeds having used 6050 s (nexus-w7df4)."""
    step = _step()
    assert "**Which form the release runs.** The parallel form below" in step and "lab-run ends a grant at 7200 s" in step
    assert "the 8.10.2 serial run on hellmini was ended at that cap" in step and "6050 s of the 7200" in step
    assert "The script makes one part per start, so a grant holds one start and no more" in step
    assert "spread over chas, qwent and hellmini (the `--hosts` default, with three slots on chas and one each on qwent and hellmini" in step
    assert "The serial command above is for iterating on one start" in step
    # the time of a run is said for a miss and for a hit, each with its host, and no total nobody measured is claimed
    assert "**What a run takes.**" in step and "6050 s together, 7.76.0 alone 2721 s (hellmini, 2026-12-16, nexus-w7df4)" in step
    assert "the host those were taken on is not recorded" in step
    assert "A hit replaces the seed with a copy" in step and "puts each start's entry in the cache of its planned host and of the other Linux hosts in `--hosts` before the parts are dispatched" in step
    assert "all five starts in one part on qwent took 37 minutes" in step and "so it is not a hit-run figure" in step
    assert "Measured wall time of a parallel run whose starts are all hits from the shared store: 1513 s (25 minutes) on chas and qwent" in step
    assert "rdr229-stamp-chunks" in step and "no 7.76.0 upgrade in it" in step
    assert "30 minutes" not in step.split("**What a run takes.**")[1].split("**The parallel form.**")[0], "no unmeasured total is claimed"
    assert "about an hour" not in step
    assert "about an hour" not in (SKILL.parent.parent.parent.parent / "tests" / "e2e" / "upgrade-rehearsal.sh").read_text(encoding="utf-8")


def test_a_drift_label_is_a_finding_and_a_pass_that_carries_one_does_not_clear_6e() -> None:
    step = _step()
    assert "**A drift label is a finding.**" in step
    assert "seeder changed since bake <date>; bump SEED_FORMAT and rebake if its output changed" in step
    assert "A pass that carries a drift label on any prepare row does not clear 6e: rebake, then run the gate again" in step
    assert "says so when the pin was updated without a `SEED_FORMAT` bump" in step


def test_the_first_use_of_the_store_has_its_exact_commands() -> None:
    step = _step()
    assert "**First use of the store, and after a bump.**" in step
    assert "lab-remote --host chas! -c lab-m -- uv run python scripts/upgrade_rehearsal_seed_store.py bake --from-version <newest published below the candidate>,8.2.0 --platform linux-x86_64" in step
    assert "--platform linux-x86_64" in step and "--host hellmini! -c lab-mac-m" in step and "--platform darwin-arm64" in step
    assert "it ends with exit 3 (`SAVED ..., NOT PUBLISHED`)" in step
    assert "publish --from-version <start> --from hhildebrand@hellmini --to nxtest@chas" in step
    assert "fetch --from-version <starts> --to <user@host>" in step
    assert "`NEEDS BAKE: <start> <platform> (store holds SEED_FORMAT n, tree has m)` in one block before it dispatches" in step
    assert "chas, hellmini and qwent have default destinations" in step


def test_a_published_version_is_baked_for_both_platforms_after_publish() -> None:
    text = SKILL.read_text(encoding="utf-8")
    step = " ".join(text[text.index("### 11e. ") : text.index("### 6f. ")].split())
    assert text.index("### 11d. ") < text.index("### 11e. ") < text.index("### 6f. ")
    assert "bake --from-version X.Y.Z --platform linux-x86_64" in step and "bake --from-version X.Y.Z --platform darwin-arm64" in step
    assert "publish --from-version X.Y.Z --from hhildebrand@hellmini --to nxtest@chas" in step
    assert "never blocks" in step and "1680 s" in step
    assert "per-start runs on different hosts" not in _step(), "a part is one host's run of some of the starts"
