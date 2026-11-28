# SPDX-License-Identifier: AGPL-3.0-or-later
"""The engine-release skill's cut-prep commands must expand and agree with the scripts they run.

nexus-9a6io fix round: the skill once told the operator to run a command carrying a variable
that lives inside a script and expands to the empty string in the operator's shell, so the
command as written never acknowledged anything. (The published-client gate that case was about
was deleted in cleanup step 11, nexus-0r1uz; the cases that still apply to the cloud gate and
the relay text remain.)
"""
from __future__ import annotations

import glob
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL = (REPO_ROOT / ".claude" / "skills" / "engine-release" / "SKILL.md").read_text()


def test_step_6_1_asserts_the_live_ownerless_mode_in_both_postures() -> None:
    section = SKILL.split("### 6.1.")[1].split("### 7.")[0]
    assert "NX_EXPECTED_OWNERLESS_WRITE_MODE=log-only" in section
    assert "NX_EXPECTED_OWNERLESS_WRITE_MODE=enforce" in section
    gate = (REPO_ROOT / "tests" / "e2e" / "cloud-client-path-gate.sh").read_text()
    assert "NX_EXPECTED_OWNERLESS_WRITE_MODE" in gate and "ownerless_write_mode" in gate


def test_the_relay_text_asks_for_the_image_smoke_with_the_production_mode() -> None:
    assert "image-smoke.sh" in SKILL
    assert "production `NX_OWNERLESS_WRITE_MODE` and `NX_CHUNK_KEY_CHECK_MODE` values" in SKILL


def test_the_size_ceilings_are_named_as_blocking_at_promotion() -> None:
    section = SKILL.split("### 5c.")[1].split("### 6.")[0]
    assert "promote_engine_release.sh" in section
    assert "BLOCKING" in section


def test_the_relay_does_not_claim_image_smoke_catches_a_valid_wrong_mode() -> None:
    """image-smoke booting with the production value catches only an INVALID value; the first
    deploy's relay must carry a /v1/status log-only assertion before the push."""
    assert "not its own default, so a mis-wired parameter fails before the push" not in SKILL
    assert "catches only an INVALID value" in SKILL
    assert "`ownerless_write_mode` must equal `log-only`" in SKILL
    runbook = (REPO_ROOT / "docs" / "operations" / "ownerless-write-cutover.md").read_text()
    assert "catches only an INVALID value" in runbook
    assert "must equal `log-only`" in runbook
    assert "must boot the image with the production value so a bad value fails before" not in runbook


def test_unverified_conexus_side_facts_are_marked_unverified_in_the_runbook() -> None:
    runbook = (REPO_ROOT / "docs" / "operations" / "ownerless-write-cutover.md").read_text()
    assert "the CloudWatch log group\n   is unverified" in runbook or "CloudWatch log group\n   is unverified" in runbook
    assert "share one egress" not in runbook
    assert "is **unverified**" in runbook


def test_the_enforce_flip_is_a_named_bead_that_follows_the_cut() -> None:
    """Critique S2: nexus-z0o2p.40 is named where a cut reader would otherwise wait on, or sign off
    without, the flip."""
    s61 = SKILL.split("### 6.1.")[1].split("### 7.")[0]
    assert "nexus-z0o2p.40" in s61 and "FOLLOWS the cut" in s61 and "NOT a Step 6.1 or Step 7 precondition" in s61
    s7 = SKILL.split("### 7.")[1].split("### 8.")[0]
    assert "nexus-z0o2p.40" in s7 and "follows the cut" in s7
    runbook = (REPO_ROOT / "docs" / "operations" / "ownerless-write-cutover.md").read_text()
    assert "nexus-z0o2p.40" in runbook and "FOLLOWS the\n   cut" in runbook


def test_the_pre_push_mode_assertion_is_named_as_conexus_owned_in_every_place_that_states_it() -> None:
    """Critique S1: no nexus code reads the mode before the push, so every document that states the
    assertion must say it is conexus's hold-the-push line."""
    runbook = (REPO_ROOT / "docs" / "operations" / "ownerless-write-cutover.md").read_text()
    for name, text in (("skill", SKILL), ("runbook", " ".join(runbook.split()))):
        assert "hold-the-push line" in text, name
        assert "nothing in this repo checks it" in text, name
    # the gate's own reader really does not know the field: the claim above is checkable
    floor = (REPO_ROOT / "scripts" / "check_engine_release_floor.py").read_text()
    assert "ownerless_write_mode" not in floor


def test_standing_instructions_that_run_the_cloud_gate_name_the_mode_variable() -> None:
    """Critique round 3 L1: run plain, the gate FAILS leg B3 on any engine that reports a mode, so
    every instruction that tells an operator to run it must say what to set."""
    for rel in (".claude/rules/releases-and-engine.md", "docs/agents/engine-service-release.md", "docs/contributing.md", "docs/runbooks/rdr-191-phase5-cloud-fk.md"):
        text = (REPO_ROOT / rel).read_text()
        assert "cloud-client-path-gate.sh" in text, rel
        for m in re.finditer(r"cloud-client-path-gate\.sh", text):
            window = text[max(0, m.start() - 700): m.end() + 900]
            if "NX_EXPECTED_OWNERLESS_WRITE_MODE" in window:
                break
        else:
            raise AssertionError(f"{rel} runs the cloud gate without naming NX_EXPECTED_OWNERLESS_WRITE_MODE nearby")
    assert "ONLY an engine from before the refusal" in SKILL.split("### 6.1.")[1].split("### 7.")[0]


# --------------------------------------------------------------------------- #
# Step 3f: the pre-cut Windows commands exist and parse (RDR-224 review finding 11)
# --------------------------------------------------------------------------- #

S3F = SKILL.split("### 3f.")[1].split("### 3g.")[0]
S3G = SKILL.split("### 3g.")[1].split("### 3h.")[0]
#: The `gh run list --json` fields gh documents; the skill's command may name only these.
GH_RUN_LIST_FIELDS = {
    "attempt", "conclusion", "createdAt", "databaseId", "displayTitle", "event", "headBranch", "headSha",
    "name", "number", "startedAt", "status", "updatedAt", "url", "workflowDatabaseId", "workflowName",
}


def _bash_commands(section: str) -> list[list[str]]:
    out: list[list[str]] = []
    for block in re.findall(r"```bash\n(.*?)```", section, re.S):
        for line in block.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(shlex.split(line, comments=True))
    return out


def test_step_3f_has_the_two_commands_a_pre_cut_reader_runs() -> None:
    cmds = _bash_commands(S3F)
    assert ["gh", "variable", "get", "NX_WINDOWS_RELEASE_LEGS"] in cmds
    assert any(c[:4] == ["uv", "run", "python", "scripts/check_engine_release_floor.py"] for c in cmds), cmds
    assert len(cmds) == 2, f"a third command was added to step 3f without a pin: {cmds}"


def test_step_3g_checks_the_release_holds_on_the_tree_it_will_tag() -> None:
    """nexus-3wh8d.28: the pre-tag release-holds check runs the real script against the worktree being tagged."""
    cmds = _bash_commands(S3G)
    assert ["uv", "run", "python", "scripts/check_release_holds.py", "--root", "$TAG_TREE"] in cmds, cmds
    assert (Path(__file__).resolve().parents[2] / "scripts" / "check_release_holds.py").is_file()


def test_the_switch_variable_step_3f_reads_is_the_one_the_workflows_use() -> None:
    for wf in ("engine-service-release.yml", "windows-pg-bundle-rehearsal.yml"):
        assert "vars.NX_WINDOWS_RELEASE_LEGS" in (REPO_ROOT / ".github" / "workflows" / wf).read_text(), wf


def test_the_post_cut_check_is_a_real_option_of_a_real_script_with_a_well_formed_tag() -> None:
    cmd = next(c for c in _bash_commands(S3F) if "check_engine_release_floor.py" in " ".join(c))
    script = REPO_ROOT / cmd[3]
    assert script.is_file(), cmd
    assert "--require-windows" in cmd
    tag = cmd[cmd.index("--require-windows") + 1]
    assert re.fullmatch(r"engine-service-vX\.Y\.Z", tag), f"the placeholder tag changed shape: {tag}"
    helptext = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=60).stdout
    assert "--require-windows" in helptext, "the skill names an option the script does not accept"


def test_the_dispatch_run_listing_names_a_real_workflow_a_real_trigger_and_real_json_fields() -> None:
    cmd = re.search(r"`(gh run list [^`]+)`", S3F)
    assert cmd, "step 3f lost its gh run list command"
    tokens = shlex.split(cmd.group(1))
    wf = next(t.split("=", 1)[1] for t in tokens if t.startswith("--workflow="))
    event = next(t.split("=", 1)[1] for t in tokens if t.startswith("--event="))
    path = REPO_ROOT / ".github" / "workflows" / wf
    assert path.is_file(), wf
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    on = doc.get("on") or doc.get(True)
    assert event in on, f"{wf} has no {event} trigger, so the listing can never find the run step 3f asks for"
    fields = set(tokens[tokens.index("--json") + 1].split(","))
    assert fields and fields <= GH_RUN_LIST_FIELDS, fields - GH_RUN_LIST_FIELDS


def test_every_path_in_the_named_windows_surface_exists_and_nothing_windows_is_left_out() -> None:
    """The bullet lists the globs whose equality with the tagged commit the dispatch run proves. Each glob
    must match something, and every windows-named script and action in the repo must be matched."""
    bullet = S3F.split("was GREEN on a commit whose Windows surface")[1].split("equals the")[0]
    globs = [g for g in re.findall(r"`([^`]+)`", bullet) if "/" in g]
    assert {"scripts/*windows*", "scripts/windows_*.py", ".github/actions/*windows*", "service/pom.xml"} <= set(globs), globs
    for g in globs:
        assert glob.glob(str(REPO_ROOT / g)), f"step 3f names {g}, which matches nothing"
    covered = {p for g in globs for p in glob.glob(str(REPO_ROOT / g))}
    for pattern in ("scripts/*windows*", ".github/actions/*windows*"):
        for p in glob.glob(str(REPO_ROOT / pattern)):
            assert p in covered, f"{p} is Windows surface the skill's globs miss"
    assert (REPO_ROOT / ".github" / "actions" / "resolve-windows-python").is_dir(), (
        "the premise of the *windows* glob: an action whose name does not START with windows-"
    )


# nexus-f3yqd.1: the upgrade-boot write gate (Sam's release criterion, 2026-11-10).

def _step_3h_raw() -> str:
    assert "### 3h." in SKILL, "the engine-release skill has no Step 3h (the upgrade-boot write gate)"
    return SKILL.split("### 3h.")[1].split("### 4.")[0]


def _step_3h() -> str:
    return " ".join(_step_3h_raw().split())


def _legs() -> dict[str, str]:
    """Each leg's command (the lines after its `# Leg X` marker), joined with continuations removed."""
    block = _step_3h_raw().split("```bash")[1].split("```")[0]
    legs: dict[str, list[str]] = {}
    cur = None
    for line in block.splitlines():
        m = re.match(r"\s*# Leg ([ABC])\b", line)
        if m:
            cur = m.group(1)
            legs[cur] = []
        elif cur:
            legs[cur].append(line.rstrip("\\").strip())
    return {k: " ".join(v) for k, v in legs.items()}


_FLAGS_WITHOUT_VALUE = frozenset({"--no-pci-wait"})


def _leg_parts(leg: str) -> tuple[list[str], list[str], dict[str, str | None]]:
    """A leg as (the ssh host, the remote script's steps, the harness's options).

    The legs build the gate jar, so they run over ssh in the pool host's own clone, as engine builds do
    (``build-gate-jar.sh --lab-run`` takes the build lease before the grant), never through lab-remote:
    inside a grant the jar build refuses at once while another build holds the lease (nexus-dfg0q).
    Tokenised with shlex so a bound with digits appended, or a dropped option, changes
    an exact comparison instead of passing a substring check."""
    outer = shlex.split(leg)
    assert outer[0] == "ssh" and len(outer) == 3, f"not one ssh command with one remote script: {leg}"
    host, script = outer[1:2], outer[2]
    steps = [x.strip() for x in script.split("&&")]
    argv = shlex.split(steps[-1])
    assert argv[:4] == ["lab-run", "-c", "lab-m", "--"], f"the harness runs under a lab-m grant: {argv}"
    argv = argv[4:]
    assert argv[:3] == ["uv", "run", "python"] and argv[3] == "scripts/upgrade_boot_writes.py", argv
    opts: dict[str, str | None] = {}
    toks = argv[4:]
    i = 0
    while i < len(toks):
        flag = toks[i]
        assert flag.startswith("--") and flag not in opts, f"bad or repeated option {flag!r} in {argv}"
        if flag in _FLAGS_WITHOUT_VALUE:
            opts[flag] = None
            i += 1
        else:
            opts[flag] = toks[i + 1]
            i += 2
    return host, steps, opts


_BOUND = "67108864"  # 64 MiB, Sam 2026-11-10 (halcyon)


def test_step_3h_has_exactly_the_three_legs_each_with_its_own_bound() -> None:
    legs = _legs()
    assert sorted(legs) == ["A", "B", "C"], f"Step 3h legs: {sorted(legs)}"
    old = {
        "--prev-client": "7.76.0",
        "--new-jar-commit": "$TAG",
        "--no-pci-wait": None,
        "--collections": "7",
        "--rows": "30000",
        "--rot": "pending_aspect_queue",
        "--restart-mid-queue": "3",
        "--ceiling-boot": _BOUND,
    }
    expected = {
        "A": {
            "--prev-client": "$PREV",
            "--new-jar-commit": "$TAG",
            # no --ceiling (total through settle): every leg's byte bound is migrate + ready, and leg A's reboot
            # (Sam, T2 nexus/sam-ruling-upgrade-gate-move-pacing-2026-11-23); the moves' WAL is move_wal_bytes
            "--ceiling-boot": _BOUND,
            "--ceiling-reboot": _BOUND,
            "--json": "output/gate/A.json",
        },
        "B": {**old, "--restart-mode": "graceful", "--json": "output/gate/B.json"},
        "C": {**old, "--restart-mode": "kill", "--json": "output/gate/C.json"},
    }
    for name, leg in legs.items():
        host, steps, opts = _leg_parts(leg)
        assert host == ["$H-test"], f"Leg {name} must name its Linux pool host (the harness reads /proc): {host}"
        assert steps[:4] == [
            f"cd ~/src/nexus-wt/engine-cut-$TAG-{name}",
            "uv sync -q",
            "NX_BUILD_LEASE_WAIT=28800 NX_GATE_JAR_CACHE=off scripts/build-gate-jar.sh --lab-run lab-m",
            "mkdir -p output/gate",
        ], f"Leg {name} must build the stamped jar in its own tag-tree worktree, lease before grant: {steps}"
        assert opts == expected[name], f"Leg {name} harness options differ:\n{opts}\n!=\n{expected[name]}"


def test_step_3h_scopes_the_bounds_and_names_what_it_does_not_cover() -> None:
    s = _step_3h()
    assert "64 MiB" in s and "UPGRADE boot only" in s
    assert "not gated" in s and "kept build" in s, "say why later boots are reported, not gated"
    assert "do not tag" in s and "Exit 2" in s, "red stops the tag; a harness failure is rerun, never tagged on"
    assert "TAG_TREE" in s and "engine tree equals the tag commit's" in s and "new_jar_identity" in s


def test_every_harness_flag_step_3h_names_exists_in_the_harness() -> None:
    harness = (REPO_ROOT / "scripts" / "upgrade_boot_writes.py").read_text()
    used = set()
    for leg in _legs().values():
        cmd = leg.split("upgrade_boot_writes.py", 1)[1]
        used |= set(re.findall(r"(--[a-z][a-z-]+)", cmd))
    assert used, "Step 3h names no harness flag"
    missing = sorted(f for f in used if not re.search(r'add_argument\(\s*"' + re.escape(f) + r'"', harness))
    assert not missing, f"Step 3h names flags the harness does not define: {missing}"
