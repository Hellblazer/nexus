# SPDX-License-Identifier: AGPL-3.0-or-later
"""The engine-release skill's cut-prep commands must expand and agree with the scripts they run.

nexus-9a6io fix round: the skill once told the operator to run a command carrying a variable
that lives inside a script and expands to the empty string in the operator's shell, so the
command as written never acknowledged anything. (The published-client gate that case was about
was deleted in cleanup step 11, nexus-0r1uz; the cases that still apply to the cloud gate and
the relay text remain.)
"""
from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL = (REPO_ROOT / ".claude" / "skills" / "engine-release" / "SKILL.md").read_text()


def test_the_relay_text_asks_for_the_image_smoke_with_the_production_mode() -> None:
    assert "image-smoke.sh" in SKILL
    assert "production `NX_OWNERLESS_WRITE_MODE` and `NX_CHUNK_KEY_CHECK_MODE` values" in SKILL


def test_the_size_ceilings_are_named_as_blocking_at_promotion() -> None:
    """Step 5c's post-publish re-read is gone (Sam 2026-12-15); the blocking check at promotion stays in Step 5."""
    assert "### 5c." not in SKILL
    section = SKILL.split("### 5.")[1].split("### 5b.")[0]
    assert "promote_engine_release.sh" in section
    assert "DRAFT" in section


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


def _plant_holds_tree(root: Path, *, held: bool) -> None:
    """A tree the release-holds script reads: its holds file and one changelog defining the changeset."""
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "release-holds.txt").write_text("# held changesets\n" + ("cs-held bead-1 not yet\n" if held else ""))
    changelog = root / "service" / "src" / "main" / "resources" / "db" / "changelog"
    changelog.mkdir(parents=True)
    (changelog / "db.xml").write_text('<databaseChangeLog><changeSet id="cs-held" author="t"/></databaseChangeLog>')


def test_step_3g_check_runs_as_written_and_refuses_a_tree_carrying_a_held_changeset(tmp_path: Path) -> None:
    """nexus-3wh8d.28: run the command Step 3g tells the releaser to type, against a tree standing in for $TAG_TREE.

    Clean tree: exit 0. A tree whose holds file names a changeset the tree defines: exit 1, so the cut stops."""
    cmd = next(c for c in _bash_commands(S3G) if "scripts/check_release_holds.py" in c)
    assert cmd[:4] == ["uv", "run", "python", "scripts/check_release_holds.py"], cmd
    assert "$TAG_TREE" in cmd, cmd
    argv = [sys.executable, *cmd[3:]]  # the skill's `uv run python` is the repo interpreter here
    results = {}
    for held in (False, True):
        tree = tmp_path / f"tree-{held}"
        _plant_holds_tree(tree, held=held)
        run = [str(tree) if a == "$TAG_TREE" else a for a in argv]
        proc = subprocess.run(run, capture_output=True, text=True, cwd=REPO_ROOT, timeout=60)
        results[held] = (proc.returncode, proc.stdout)
    assert results[False][0] == 0 and "RELEASE_HOLDS_CLEAR" in results[False][1], results
    assert results[True][0] == 1 and "RELEASE_HOLD cs-held" in results[True][1], results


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


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                          capture_output=True, text=True, check=True).stdout


def test_the_named_windows_surface_picks_up_a_new_windows_file_in_the_diff_step_3f_runs(tmp_path: Path) -> None:
    """Step 3f has the releaser run `git diff --stat TAG_SHA origin/develop -- <the Windows surface>`; the surface is
    only as good as that pathspec. Take the globs the skill names and let git evaluate them: every tracked Windows-named
    script and action of this repository must be selected, and in a tree committed twice a new Windows script and a new
    Windows-named action must show in the diff while a script that is not Windows surface must not."""
    bullet = S3F.split("was GREEN on a commit whose Windows surface")[1].split("equals the")[0]
    globs = [g for g in re.findall(r"`([^`]+)`", bullet) if "/" in g]
    assert {"scripts/*windows*", "scripts/windows_*.py", ".github/actions/*windows*", "service/pom.xml"} <= set(globs), globs
    tracked = _git(REPO_ROOT, "ls-files").splitlines()
    covered = set(_git(REPO_ROOT, "ls-files", "--", *globs).splitlines())
    for g in globs:
        assert _git(REPO_ROOT, "ls-files", "--", g).strip(), f"step 3f names {g}, which matches no tracked file"
    for path in tracked:
        if re.fullmatch(r"scripts/[^/]*windows[^/]*|\.github/actions/[^/]*windows[^/]*/.*", path):
            assert path in covered, f"{path} is Windows surface the skill's globs miss"
    repo = tmp_path / "tree"
    for rel in tracked:
        if rel.startswith(("scripts/", ".github/actions/")) or rel == "service/pom.xml":
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("x\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    new = ("scripts/windows_future_probe.py", "scripts/future_windows_step.sh", ".github/actions/future-windows-setup/action.yml")
    for rel in (*new, "scripts/not_a_platform_script.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("y\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "new")
    stat = _git(repo, "diff", "--stat", "HEAD~1", "HEAD", "--", *globs)
    for rel in new:
        assert rel in stat, f"{rel} is new Windows surface and the diff the skill names does not show it:\n{stat}"
    assert "not_a_platform_script" not in stat, stat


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
    """Leg B runs on every cut (Sam 2026-12-17): the release skill's 6e has no 7.76.0 PCI keep check any more."""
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
        "B": {**old, "--restart-mode": "graceful", "--max-wait": "7200", "--json": "output/gate/B.json"},
        "C": {**old, "--restart-mode": "kill", "--max-wait": "7200", "--json": "output/gate/C.json"},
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


def test_step_3h_runs_leg_b_on_every_cut_and_makes_its_worktree_for_it() -> None:
    raw = _step_3h_raw()
    leg_b_line = next(ln for ln in raw.splitlines() if re.match(r"\s*# Leg B\b", ln))
    assert "every cut" in leg_b_line and "UNPAIRED" not in leg_b_line, leg_b_line
    assert 'LEGS="A B C"' in raw and 'LEGS="A C"' not in raw and "for L in $LEGS" in raw, (
        "the host worktrees are made for A, B and C on every cut"
    )
    s = " ".join(raw.split())
    assert "B and C, on every cut, paired or unpaired" in s and "skips leg B" not in s and "UNPAIRED cut only" not in s


def test_step_3h_scopes_the_bounds_and_names_what_it_does_not_cover() -> None:
    s = _step_3h()
    assert "64 MiB" in s and "UPGRADE boot only" in s
    assert "not gated" in s and "kept build" in s, "say why later boots are reported, not gated"
    assert "do not deploy" in s and "do not tag the client release" in s and "Exit 2" in s, "red stops the deploy and the client tag"
    assert "engine tag is\nnot held" in s or "engine tag is not held" in s, "3h is a deploy gate (Sam 2026-12-15): a red does not hold the engine tag"
    assert "TAG_TREE" in s and "engine tree equals the tag commit's" in s and "new_jar_identity" in s


@pytest.mark.parametrize("leg_name", ["A", "B", "C"])
def test_each_step_3h_leg_parses_under_the_harnesss_own_argument_parser(leg_name: str, tmp_path: Path) -> None:
    """Run each leg's harness options through scripts/upgrade_boot_writes.py itself, with a jar that does not exist.

    argparse rejects an unknown flag or a bad value (exit 2 `unrecognized arguments`), and main's own cross-option
    checks (--ceiling-reboot with --restart-mid-queue, the retired --ceiling) refuse next; the first thing a clean
    command reaches is the missing-jar refusal, so seeing exactly that proves the command the skill prints is accepted
    without booting an engine."""
    _host, _steps, opts = _leg_parts(_legs()[leg_name])
    subst = {"$PREV": "7.76.0", "$TAG": "0" * 12}
    argv = [sys.executable, str(REPO_ROOT / "scripts" / "upgrade_boot_writes.py")]
    for flag, value in opts.items():
        argv.append(flag)
        if value is not None:
            argv.append(str(tmp_path / "gate.json") if flag == "--json" else subst.get(value, value))
    argv += ["--new-jar", str(tmp_path / "absent.jar")]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert proc.returncode == 2 and "no engine jar" in proc.stderr, (
        f"Leg {leg_name}: the harness did not accept the skill's command.\n{proc.stderr}")


# Phase 4 review of the release deep cut (2026-12-16): the cloud backup round trip and the cloud leg's ledger reading.

S62 = SKILL.split("### 6.2.")[1].split("### 7.")[0]


def test_step_6_2_compare_takes_the_import_marker_of_the_throwaway_tenant() -> None:
    """Walk B2: the restore relabels minted-form collection labels, so the compare without --relabels reads FAIL. The step
    fetches the marker (GET /v1/tenant/import-marker) and hands that file to the compare."""
    block = re.findall(r"```bash\n(.*?)```", S62.split("3. With the same credential")[1].split("4. Tear")[0], re.S)[0]
    lines = [ln.strip() for ln in block.splitlines()]
    fetch = next(ln for ln in lines if "/v1/tenant/import-marker" in ln)
    compare = next(ln for ln in lines if "backup_roundtrip_compare.py" in ln)
    assert "curl" in fetch and "> <dir>/marker.json" in fetch
    assert "$NX_SERVICE_TOKEN" in fetch and "-H " not in fetch, "the token stays off the command line"
    assert "--relabels <dir>/marker.json" in compare, "the compare reads the file the fetch wrote"
    assert compare.index("restored.nxtenant") < compare.index("--relabels"), "the script takes SOURCE RESTORED, then --relabels"
    script = (REPO_ROOT / "tests" / "e2e" / "backup_roundtrip_compare.py").read_text()
    assert '"--relabels" in args' in script, "the script still takes --relabels"
    assert "GET /v1/tenant/import-marker" in script


def _load_cloud_leg():
    import importlib.util

    path = REPO_ROOT / "tests" / "e2e" / "lib" / "cloud_leg.py"
    spec = importlib.util.spec_from_file_location("cloud_leg_skill_commands", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["cloud_leg_skill_commands"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_step_6_1_says_an_unpaired_cut_drives_every_unshipped_entry_additive_ones_included(tmp_path: Path) -> None:
    """Review S1: cloud_leg.ledger_entries with no release returns ALL `## Unshipped` entries, additive included."""
    step = " ".join(SKILL.split("### 6.1.")[1].split("### 6.2.")[0].split())
    assert "the `[additive]` ones included" in step and "`--accept-skip`" in step
    assert "has no `## Unshipped` entry, or only `[additive]` ones" not in step, "the old explanation was wrong"
    ledger = tmp_path / "wire-contract-pending.md"
    ledger.write_text(
        "## Unshipped\n"
        "- `fd085981d88fbb8905196e9267f2002ffbe376f4` -- bead nexus-x1 -- engine tag `engine-service-vNEXT` -- [additive] "
        "adds `GET /v1/tenant/import-marker`, safe both ways.\n\n## Shipped\n",
        encoding="utf-8",
    )
    entries = _load_cloud_leg().ledger_entries(ledger)
    assert len(entries) == 1 and entries[0].bead == "nexus-x1", "an additive entry is returned, not filtered"
