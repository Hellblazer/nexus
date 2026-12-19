# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The REAL ``release-battery.sh``, end to end, with stubbed legs.

The real script runs in a throwaway repo whose legs are stub scripts at the paths the battery
names, so a mutation of the top-level glue (the environment reaching ``battery_verdict``, the exit
status leaving the script, the report loop's treatment of a state) changes what the script prints
and returns.

Each test names the mutation it was shown red under.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E = REPO_ROOT / "tests" / "e2e"

#: leg -> the verdict line the stub prints when it passes (the battery's own verdict regexes).
_PASS_LINE = {
    "mvv": "FRESH-INSTALL MVV PASSED",
    "plugins": "PLUGIN OUT-OF-REPO GATE PASSED",
}
#: nexus-zzbtl.15: the legs the battery dropped. Their stubs stay in the fixture and print a passing line, so a
#: battery that still ran one shows in ``ran_legs()`` instead of passing unseen. lsg and dual live in the nightly
#: local-service gate workflow, pkgup's published form in Step 11c, resolve in PR CI's constraints-resolve-gate,
#: and the preflight's two unique legs in the release-preflight-unique CI job.
_REMOVED = {
    "preflight": "PREFLIGHT PASSED",
    "lsg": "LOCAL-SERVICE GATE PASSED",
    "pkgup": "PACKAGE-UPGRADE CONVERGENCE MVV PASSED",
    "dual": "DUAL-EMBEDDER GATE PASSED",
    "resolve": "CONSTRAINTS RESOLVE GATE PASSED",
}
#: the one leg ``--plugin-only`` skips by design, and the leg it keeps (nexus-z7ddd: the plugin
#: out-of-repo gate runs in both modes, because the plugin trees are what a plugin-only release changes).
_FULL = ("mvv",)
_ALWAYS = ("plugins",)
_GROUP = (*_FULL, *_ALWAYS)

#: nexus-rbmja.3: the two legs only ``--plugin-only`` defines (the default battery has neither).
_PASS_LINE.update({
    "skew": "HOOK-CLI SKEW GATE PASSED",
    "lockstep": "PLUGIN LOCKSTEP TESTS PASSED",
})
_PLUGIN_GROUP = ("skew", "lockstep")
_TAG = "v7.86.3"
_ELIGIBLE = "PLUGIN-ONLY ELIGIBILITY PASSED"
#: What a skipped leg claims, and no more (nexus-rbmja.5): the diff from the tag moves nothing the
#: wheel or engine are built from but the version strings; tests/ and the plugin trees do differ.
_SKIP_STATUS = f"SKIPPED(plugin-only: wheel and engine identical to {_TAG} but for the version)"


class _Battery:
    """A throwaway repo holding the real battery script and stub legs."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "repo"
        self.fake_claude = tmp_path / "fake-claude"
        self.fake_claude.write_text("#!/bin/bash\nexit 0\n")
        self.fake_claude.chmod(0o755)
        self.out = tmp_path / "legout"
        self.ran = tmp_path / "ran"
        for d in (self.out, self.ran):
            d.mkdir()
        e2e = self.root / "tests" / "e2e"
        (e2e / "lib").mkdir(parents=True)
        shutil.copy(E2E / "release-battery.sh", e2e / "release-battery.sh")
        # The battery sources this at start and refuses without a python >= 3.10 (nexus-u67ow).
        shutil.copy(E2E / "lib" / "python.sh", e2e / "lib" / "python.sh")
        for rel, key in (
            ("tests/e2e/release-preflight.sh", "preflight"),
            ("tests/e2e/local-service-gate.sh", "lsg"),
            ("tests/e2e/fresh-install-mvv.sh", "mvv"),
            ("tests/e2e/migration-rehearsal/run.sh", "pkgup"),
            ("tests/e2e/dual-embedder-gate.sh", "dual"),
            ("tests/e2e/constraints-resolve-gate.sh", "resolve"),
            ("tests/e2e/plugin-out-of-repo-gate.sh", "plugins"),
            ("tests/e2e/hook-cli-skew/run.sh", "skew"),
            ("tests/e2e/plugin-lockstep-tests.sh", "lockstep"),
        ):
            self._stub(rel, f'k={key}\n{self._leg_body()}')
        # The eligibility gate (nexus-rbmja.1) is a python script the battery runs with the resolved
        # interpreter; the stub records its argv, touches ``ran/elig`` and answers from ``legout``.
        eligibility = self.root / "scripts" / "check_plugin_only_eligibility.py"
        eligibility.parent.mkdir(parents=True)
        eligibility.write_text(
            "import pathlib, sys\n"
            f"out = pathlib.Path({str(self.out)!r}); ran = pathlib.Path({str(self.ran)!r})\n"
            "(ran / 'elig').touch()\n"
            "(out / 'elig.args').write_text(' '.join(sys.argv[1:]))\n"
            "sys.stdout.write((out / 'elig.out').read_text())\n"
            "sys.exit(int((out / 'elig.rc').read_text()))\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
             "commit", "-q", "-m", "fixture"], cwd=self.root, check=True)
        for leg, line in {**_PASS_LINE, **_REMOVED}.items():
            self.set_leg(leg, line + "\n", 0)
        self.set_leg("elig", f"{_ELIGIBLE}\n", 0)

    def _leg_body(self) -> str:
        return (f'touch "{self.ran}/$k"; printf "%s" "$*" >"{self.out}/$k.args"; '
                f'cat "{self.out}/$k.out"; exit "$(cat "{self.out}/$k.rc")"\n')

    def _stub(self, rel: str, body: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)

    def set_leg(self, leg: str, text: str, rc: int) -> None:
        (self.out / f"{leg}.out").write_text(text)
        (self.out / f"{leg}.rc").write_text(str(rc))

    def run(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        r = subprocess.run(
            ["bash", str(self.root / "tests" / "e2e" / "release-battery.sh"), "--max-parallel", "20", *args],
            capture_output=True, text=True, timeout=300, cwd=self.root,
            env={"PATH": os.environ["PATH"], "HOME": str(self.root.parent),
                 "NX_GATE_CLAUDE": str(self.fake_claude), **(env or {})},
        )
        work = re.search(r"RELEASE BATTERY: work=(\S+)", r.stdout)
        if work:  # the battery leaves its work dir (logs) behind by design
            shutil.rmtree(work.group(1), ignore_errors=True)
        return r

    def ran_legs(self) -> set[str]:
        return {p.name for p in self.ran.iterdir()}


@pytest.fixture()
def battery(tmp_path: Path) -> _Battery:
    return _Battery(tmp_path)


def _row(out: str, leg: str) -> str:
    m = re.search(rf"^{leg}\s+(.*)$", out, re.M)
    assert m, f"no report row for {leg}:\n{out}"
    return m.group(1)


def test_a_clean_run_passes_and_runs_exactly_the_kept_legs(battery: _Battery) -> None:
    """The control case for everything below: stub legs print their pass lines and the battery ends
    PASSED. The battery is mvv and plugins, and nothing else: no preflight, lsg, pkgup, dual or resolve
    (nexus-zzbtl.15)."""
    r = battery.run()
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.stdout.rstrip().splitlines()[-1] == "RELEASE BATTERY PASSED", r.stdout
    assert battery.ran_legs() == {"mvv", "plugins"}, "every kept leg ran, and nothing else"
    for leg in _REMOVED:
        assert not re.search(rf"^{leg}\s", r.stdout, re.M), f"{leg} has no row in the table:\n{r.stdout}"


def test_plan_lists_exactly_the_kept_legs(battery: _Battery) -> None:
    """nexus-zzbtl.15 acceptance: ``--plan`` names mvv and plugins, both pending, and runs no leg. Mutation
    (put a dropped leg back in the table): the plan grows a row."""
    r = battery.run("--plan")
    assert r.returncode == 0, (r.stdout, r.stderr)
    plan = [tuple(m.groups()) for m in re.finditer(r"^PLAN (\S+) (\S+) (.*)$", r.stdout, re.M)]
    assert plan == [("mvv", "group", "PENDING"), ("plugins", "group", "PENDING")], plan
    assert battery.ran_legs() == set(), "--plan runs no leg"


@pytest.mark.parametrize("leg", sorted(_REMOVED))
def test_a_removed_leg_is_unknown_to_only(battery: _Battery, leg: str) -> None:
    """A name that left the table is a usage error, never a silent no-op that still prints PASSED. Mutation
    (keep the leg defined): the run starts."""
    r = battery.run("--only", leg)
    assert r.returncode == 2 and f"unknown leg '{leg}'" in r.stderr, (r.stdout, r.stderr)
    assert battery.ran_legs() == set()


@pytest.mark.parametrize("args", [("--skip-preflight",), ("--skip-preflight", "--only", "mvv"),
                                  ("--plugin-only", _TAG, "--skip-preflight")])
def test_skip_preflight_is_gone_and_runs_nothing(battery: _Battery, args: tuple[str, ...]) -> None:
    """nexus-zzbtl.15: the battery has no preflight and no HEAD-bound verdict marker, so the flag that
    trusted the marker is an unknown argument in both modes. Mutation (restore the flag): it parses."""
    r = battery.run(*args)
    assert r.returncode == 2 and "unknown arg: --skip-preflight" in r.stderr, (r.stdout, r.stderr)
    assert battery.ran_legs() == set()


def test_the_battery_never_reads_or_writes_a_preflight_marker() -> None:
    """The marker release-preflight.sh used to write and the battery used to check is gone from both."""
    for script in ("release-battery.sh", "release-preflight.sh"):
        text = (E2E / script).read_text(encoding="utf-8")
        assert "release-preflight-verdict" not in text, script
    assert "tests/e2e/release-preflight.sh" not in (E2E / "release-battery.sh").read_text(encoding="utf-8").split("set -uo pipefail", 1)[1], \
        "the battery's code never calls the preflight"


def test_the_header_says_where_the_plugin_only_lane_gets_its_full_tree_coverage() -> None:
    """nexus-zzbtl.15: the preflight was the lane's only full-tree gate in the battery. The header of the
    script, which ``--help`` prints, says the coverage moved: PR CI and the release-preflight-unique job."""
    header = (E2E / "release-battery.sh").read_text(encoding="utf-8").split("set -uo pipefail", 1)[0]
    assert "release-preflight-unique" in header and "PR CI" in header
    help_out = subprocess.run(["bash", str(E2E / "release-battery.sh"), "--help"], capture_output=True, text=True,
                              cwd=REPO_ROOT, timeout=60, check=False).stdout
    assert "release-preflight-unique" in help_out and "--skip-preflight" not in help_out


def test_only_names_a_real_leg_and_skips_the_rest(battery: _Battery) -> None:
    """Mutation (drop the ``--only`` skip): the unnamed legs run anyway and the verdict loses its
    PARTIAL marker."""
    r = battery.run("--only", "mvv")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert battery.ran_legs() == {"mvv"}
    assert _row(r.stdout, "plugins").startswith("SKIPPED")
    assert "PARTIAL" in r.stdout.rstrip().splitlines()[-1], r.stdout


def test_a_red_leg_makes_the_battery_exit_nonzero(battery: _Battery) -> None:
    """M12. Mutation (``exit $?`` -> ``exit 0`` after battery_verdict): the verdict line says FAILED
    and the process exits 0, which a CI step or a wrapper reads as a pass. The other leg still runs."""
    battery.set_leg("mvv", "FRESH-INSTALL MVV FAILED: the install did not converge\n", 1)
    r = battery.run()
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "RELEASE BATTERY FAILED: 1 red leg(s)" in r.stdout
    assert _row(r.stdout, "mvv").startswith("FAILED")
    assert battery.ran_legs() == {"mvv", "plugins"}, "a red leg does not stop the group"


def test_a_leg_that_exits_zero_without_its_verdict_line_is_missing_not_passed(battery: _Battery) -> None:
    """nexus-f2g8u. Mutation (treat rc 0 as a pass): a leg that printed nothing reads PASSED."""
    battery.set_leg("mvv", "no verdict here\n", 0)
    r = battery.run()
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert _row(r.stdout, "mvv").startswith("MISSING")


# ── nexus-rbmja.3: --plugin-only vX.Y.Z ─────────────────────────────────────────────────────────────
_SKIPPED_LEGS = _FULL  # mvv: shown SKIPPED, never omitted


def _plugin(battery: _Battery, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return battery.run("--plugin-only", _TAG, *args, env=env)


@pytest.mark.parametrize(
    ("text", "rc"),
    [
        ("INELIGIBLE: src/nexus/x.py [M] outside the plugin channel\nPLUGIN-ONLY ELIGIBILITY FAILED\n", 1),
        ("PLUGIN-ONLY ELIGIBILITY UNVERIFIED\n", 2),
        # exit 0 with no verdict line is not ELIGIBLE (a gate that says nothing proves nothing)
        ("", 0),
        ("some other text\n", 0),
    ],
    ids=["ineligible", "unverified", "silent-exit-0", "no-verdict-line"],
)
def test_plugin_only_refuses_before_any_leg_unless_eligible(battery: _Battery, text: str, rc: int) -> None:
    """(a) and the silent-pass edge. Mutation (drop the eligibility refusal): the battery runs the
    plugins, skew and lockstep legs on a tree the gate refused, and exits 0."""
    battery.set_leg("elig", text, rc)
    r = _plugin(battery)
    assert r.returncode == 2, (r.stdout, r.stderr)
    last = [ln for ln in text.splitlines() if ln.strip()][-1:] or [f"(no verdict line; eligibility exit {rc})"]
    assert f"BATTERY REFUSED: plugin-only mode: {last[0]}" in r.stderr, r.stderr
    assert battery.ran_legs() == {"elig"}, "no leg may start on a refused tree"
    assert "RELEASE BATTERY PASSED" not in r.stdout


def test_plugin_only_asks_the_gate_about_the_named_tag(battery: _Battery) -> None:
    """Mutation (pass the wrong tag or none): the gate diffs from the wrong base."""
    _plugin(battery)
    assert (battery.out / "elig.args").read_text() == f"--base {_TAG}"


@pytest.mark.parametrize("spelling", [("--plugin-only", "7.86.3"), ("--plugin-only", "main"), ("--plugin-only",)])
def test_plugin_only_wants_a_client_tag(battery: _Battery, spelling: tuple[str, ...]) -> None:
    """The argument is the last client tag, vX.Y.Z; anything else is a usage error before the gate."""
    r = battery.run(*spelling)
    assert r.returncode == 2 and battery.ran_legs() == set(), (r.stdout, r.stderr)


def test_plugin_only_skips_mvv_by_design_and_runs_plugins_skew_and_lockstep(battery: _Battery) -> None:
    """(b) Mutation (run mvv anyway, or omit it from the table): the ran set grows or the SKIPPED row
    vanishes. Mutation (bare closing line): a plugin-only run reads as a full release verdict. The lane
    has no battery preflight (nexus-zzbtl.15): its full-tree coverage is PR CI plus release-preflight-unique."""
    r = _plugin(battery)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert battery.ran_legs() == {"elig", *_ALWAYS, *_PLUGIN_GROUP}, "only plugins, skew, lockstep run"
    for leg in _SKIPPED_LEGS:
        assert _row(r.stdout, leg).startswith(_SKIP_STATUS), r.stdout
    for leg in (*_ALWAYS, *_PLUGIN_GROUP):
        assert _row(r.stdout, leg).startswith("PASSED"), r.stdout
    closing = r.stdout.rstrip().splitlines()[-1]
    assert closing == f"RELEASE BATTERY PASSED (PLUGIN-ONLY vs {_TAG}: 1 leg(s) skipped by design)", closing


@pytest.mark.parametrize("leg", _PLUGIN_GROUP)
def test_a_red_plugin_only_leg_fails_the_battery(battery: _Battery, leg: str) -> None:
    """(c) Mutation (count only the default legs as red): a red skew or lockstep leg exits 0."""
    battery.set_leg(leg, f"{_PASS_LINE[leg].replace('PASSED', 'FAILED')}: boom\n", 1)
    r = _plugin(battery)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "RELEASE BATTERY FAILED: 1 red leg(s)" in r.stdout
    assert _row(r.stdout, leg).startswith("FAILED")
    assert "PASSED (PLUGIN-ONLY" not in r.stdout


@pytest.mark.parametrize("leg", _PLUGIN_GROUP)
def test_a_plugin_only_leg_that_exits_zero_without_its_verdict_line_is_missing(battery: _Battery, leg: str) -> None:
    """(d) nexus-f2g8u on the new legs. Mutation (give skew or lockstep a verdict regex that matches
    anything): a leg that printed nothing reads PASSED."""
    battery.set_leg(leg, "nothing to see\n", 0)
    r = _plugin(battery)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert _row(r.stdout, leg).startswith("MISSING")


def test_plan_lists_the_plugin_only_statuses(battery: _Battery) -> None:
    """(e) Mutation (skip the status assignment, or define the legs after the plan prints)."""
    r = _plugin(battery, "--plan")
    assert r.returncode == 0, (r.stdout, r.stderr)
    plan = {m.group(1): m.group(3) for m in re.finditer(r"^PLAN (\S+) (\S+) (.*)$", r.stdout, re.M)}
    assert list(plan) == [*_GROUP, *_PLUGIN_GROUP], plan
    for leg in _SKIPPED_LEGS:
        assert plan[leg] == _SKIP_STATUS, plan
    for leg in (*_ALWAYS, *_PLUGIN_GROUP):
        assert plan[leg] == "PENDING", plan
    assert battery.ran_legs() == {"elig"}, "--plan runs the gate and no leg"


def test_the_default_battery_has_no_skew_or_lockstep_leg(battery: _Battery) -> None:
    """(f) Mutation (define skew and lockstep unconditionally): the default battery grows two legs and
    the full-release leg set changes."""
    r = battery.run()
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert battery.ran_legs() == set(_GROUP), "no eligibility gate, skew or lockstep in the default battery"
    assert not re.search(r"^(skew|lockstep)\s", r.stdout, re.M), r.stdout
    assert r.stdout.rstrip().splitlines()[-1] == "RELEASE BATTERY PASSED"
    plan = battery.run("--plan").stdout
    assert "skew" not in plan and "lockstep" not in plan and "SKIPPED" not in plan, plan
    r = battery.run("--only", "skew")
    assert r.returncode == 2 and "unknown leg 'skew'" in r.stderr, (r.stdout, r.stderr)


def test_only_composes_with_plugin_only_and_the_verdict_names_both(battery: _Battery) -> None:
    """Mutation (let --only re-enable a plugin-skipped leg): ``--only mvv`` would run the heavy leg
    the mode exists to skip."""
    r = _plugin(battery, "--only", "skew")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert battery.ran_legs() == {"elig", "skew"}
    assert _row(r.stdout, "lockstep").startswith("SKIPPED(--only)")
    closing = r.stdout.rstrip().splitlines()[-1]
    assert closing.startswith("RELEASE BATTERY PASSED (PARTIAL:") and "PLUGIN-ONLY" in closing, closing
    r = _plugin(battery, "--only", "mvv")
    assert "mvv" not in battery.ran_legs() and _row(r.stdout, "mvv").startswith("SKIPPED(plugin-only"), r.stdout


# ── nexus-rbmja.5: the phase-1 review findings ────────────────────────────────────────────────────────


def test_the_skipped_legs_claim_only_what_the_gate_proved(battery: _Battery) -> None:
    """Mutation (restore "inputs identical to"): tests/, the plugin trees and the version strings differ
    from the tag, so that wording is false; the table must say wheel and engine, but for the version."""
    r = _plugin(battery)
    assert "inputs identical" not in r.stdout, r.stdout
    for leg in _SKIPPED_LEGS:
        assert _row(r.stdout, leg).startswith(_SKIP_STATUS), r.stdout


def test_plugin_only_refuses_a_nonzero_gate_exit_even_with_a_passed_last_line(battery: _Battery) -> None:
    """The gate is ELIGIBLE only on exit 0 AND its verdict line. Mutation (judge by the last line
    alone): a gate that printed PASSED and exited 1 runs the battery."""
    battery.set_leg("elig", f"{_ELIGIBLE}\n", 1)
    r = _plugin(battery)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert f"BATTERY REFUSED: plugin-only mode: {_ELIGIBLE}" in r.stderr
    assert battery.ran_legs() == {"elig"}


def test_the_equals_spelling_of_plugin_only_is_the_same_mode(battery: _Battery) -> None:
    """Mutation (drop the ``--plugin-only=*`` arm): the spelling is an unknown argument, exit 2."""
    r = battery.run(f"--plugin-only={_TAG}")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (battery.out / "elig.args").read_text() == f"--base {_TAG}"
    assert battery.ran_legs() == {"elig", *_ALWAYS, *_PLUGIN_GROUP}
    assert r.stdout.rstrip().splitlines()[-1].startswith(f"RELEASE BATTERY PASSED (PLUGIN-ONLY vs {_TAG}")
    assert battery.run("--plugin-only=7.86.3").returncode == 2


def test_the_banner_names_the_mode_and_the_base_and_only_in_that_mode(battery: _Battery) -> None:
    """Mutation (drop the banner suffix): a log opens without saying it is a plugin-only run."""
    r = _plugin(battery)
    banner = next(ln for ln in r.stdout.splitlines() if ln.startswith("RELEASE BATTERY: work="))
    assert banner.endswith(f"mode=plugin-only base={_TAG}"), banner
    banner = next(ln for ln in battery.run().stdout.splitlines() if ln.startswith("RELEASE BATTERY: work="))
    assert "mode=" not in banner, banner


def test_the_gate_output_is_echoed_into_the_log_on_a_pass(battery: _Battery) -> None:
    """The examined-count line is the evidence of what was checked; it must reach the log. Mutation
    (drop the ``printf`` of the gate's output after a pass)."""
    battery.set_leg("elig", f"examined {_TAG}..HEAD: 3 changed paths (3 channel)\n{_ELIGIBLE}\n", 0)
    r = _plugin(battery)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert f"examined {_TAG}..HEAD: 3 changed paths (3 channel)" in r.stdout


def test_the_gate_output_reaches_stderr_on_a_refusal(battery: _Battery) -> None:
    """Mutation (drop the echo before the refusal): the operator sees a verdict and no offenders."""
    battery.set_leg("elig", "INELIGIBLE: src/nexus/x.py [M] outside the plugin channel\nPLUGIN-ONLY ELIGIBILITY FAILED: 1 problem(s)\n", 1)
    r = _plugin(battery)
    assert r.returncode == 2
    assert "INELIGIBLE: src/nexus/x.py [M] outside the plugin channel" in r.stderr


def _dirty(battery: _Battery, how: str) -> None:
    if how == "modified":
        (battery.root / "scripts" / "check_plugin_only_eligibility.py").write_text("# edited\n")
    else:
        (battery.root / "untracked.txt").write_text("x\n")


@pytest.mark.parametrize("how", ["modified", "untracked"])
def test_plugin_only_refuses_a_dirty_tree_before_the_gate_or_any_leg(battery: _Battery, how: str) -> None:
    """Eligibility reads committed HEAD and the legs run the working tree. Mutation (drop the
    porcelain check): the gate passes on HEAD and the legs run uncommitted bytes."""
    _dirty(battery, how)
    r = _plugin(battery)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "BATTERY REFUSED: plugin-only mode: the working tree has changes or untracked paths" in r.stderr
    assert ("check_plugin_only_eligibility.py" if how == "modified" else "untracked.txt") in r.stderr
    assert battery.ran_legs() == set(), "neither the gate nor any leg may start on a dirty tree"


def test_a_dirty_tree_does_not_stop_the_full_battery(battery: _Battery) -> None:
    """The refusal is a plugin-only rule: the full battery has its own dirty-tree banner and a
    developer's sweep must still run. Mutation (move the check out of the plugin-only branch)."""
    _dirty(battery, "untracked")
    r = battery.run()
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert battery.ran_legs() == set(_GROUP)


# ── nexus-z7ddd: the plugin out-of-repo gate leg ──────────────────────────────────────────────────────


def test_the_plugins_leg_runs_the_canary_where_claude_is_and_static_only_where_it_is_not(
        battery: _Battery, tmp_path: Path) -> None:
    """Mutation (drop the claude probe, or always pass --static-only): a laptop battery never runs the
    canary, or a chas battery asks for a canary it cannot make and goes red on exit 2. One knob,
    NX_GATE_CLAUDE, is what the battery probes and what the gate runs."""
    r = battery.run()
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (battery.out / "plugins.args").read_text() == "--all", "claude is on PATH: the canary is asked for"
    assert r.stdout.rstrip().splitlines()[-1] == "RELEASE BATTERY PASSED", "and the closing line is bare"
    r = battery.run(env={"NX_GATE_CLAUDE": str(tmp_path / "no-such-claude")})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (battery.out / "plugins.args").read_text() == "--all --static-only", "no claude: the static pass, by name"
    r = battery.run(env={"NX_BATTERY_PLUGIN_GATE_LIVE": "0"})
    assert (battery.out / "plugins.args").read_text() == "--all --static-only", "the operator asked for static"
    r = battery.run(env={"NX_BATTERY_CLAUDE": str(tmp_path / "no-such-claude")})
    assert (battery.out / "plugins.args").read_text() == "--all", "the retired NX_BATTERY_CLAUDE knob decides nothing"


def test_a_static_only_plugins_leg_is_named_in_the_closing_line_in_both_modes(
        battery: _Battery, tmp_path: Path) -> None:
    """The row says static-only; the LAST line is what a reader takes away. Mutation (drop the note from
    battery_verdict): a battery run where the canary never ran closes on a bare PASSED."""
    env = {"NX_GATE_CLAUDE": str(tmp_path / "no-such-claude")}
    note = "plugins leg static pass only: the canary did not run"
    r = battery.run(env=env)
    assert r.returncode == 0, (r.stdout, r.stderr)
    closing = r.stdout.rstrip().splitlines()[-1]
    assert closing.startswith("RELEASE BATTERY PASSED (") and note in closing, closing
    r = _plugin(battery, env=env)
    closing = r.stdout.rstrip().splitlines()[-1]
    assert f"PLUGIN-ONLY vs {_TAG}" in closing and note in closing, closing
    r = battery.run("--only", "mvv", env=env)
    assert "PARTIAL" in r.stdout.rstrip().splitlines()[-1]
    assert note not in r.stdout.rstrip().splitlines()[-1], "the plugins leg did not run under --only mvv"
    battery.set_leg("plugins", "PLUGIN OUT-OF-REPO GATE FAILED -- all\n", 1)
    r = battery.run(env=env)
    assert r.stdout.rstrip().splitlines()[-1] == "RELEASE BATTERY FAILED: 1 red leg(s)"


def test_a_red_plugins_leg_fails_the_battery_in_both_modes(battery: _Battery) -> None:
    """Mutation (leave the leg out of the red count, or of the plugin-only table): a plugin that fails
    from outside a nexus checkout ships."""
    battery.set_leg("plugins", "PLUGIN OUT-OF-REPO GATE FAILED -- conexus\n", 1)
    for r in (battery.run(), _plugin(battery)):
        assert r.returncode == 1, (r.stdout, r.stderr)
        assert _row(r.stdout, "plugins").startswith("FAILED"), r.stdout
        assert "RELEASE BATTERY FAILED: 1 red leg(s)" in r.stdout


def test_a_plugins_leg_that_exits_zero_without_its_verdict_line_is_missing(battery: _Battery) -> None:
    """nexus-f2g8u: a gate that says nothing proves nothing. The gate's UNVERIFIED line (exit 2) is
    not a pass either."""
    battery.set_leg("plugins", "nothing to see\n", 0)
    assert _row(battery.run().stdout, "plugins").startswith("MISSING")
    battery.set_leg("plugins", "PLUGIN OUT-OF-REPO GATE UNVERIFIED -- no live run produced a result\n", 2)
    r = battery.run()
    assert r.returncode == 1 and _row(r.stdout, "plugins").startswith("FAILED"), r.stdout
    assert "GATE UNVERIFIED" in _row(r.stdout, "plugins"), "the row carries the gate's own UNVERIFIED line, not a child's PASSED"
    battery.set_leg("plugins", "PLUGIN OUT-OF-REPO GATE PASSED -- /x/conexus\nPLUGIN OUT-OF-REPO GATE UNVERIFIED -- all\n", 2)
    assert "GATE UNVERIFIED -- all" in _row(battery.run().stdout, "plugins")


def test_the_plugins_leg_reports_a_static_only_pass_in_the_table(battery: _Battery) -> None:
    """The verdict line is the evidence of what ran: a static-only pass must read as one."""
    battery.set_leg("plugins", "PLUGIN OUT-OF-REPO GATE PASSED (static pass only) -- all: 2 passed, 2 not applicable, 1s\n", 0)
    r = battery.run()
    assert "PASSED (static pass only)" in _row(r.stdout, "plugins"), r.stdout


def test_a_battery_whose_mvv_leg_ran_on_a_draft_engine_says_so_on_its_closing_line(battery: _Battery) -> None:
    """Emergency patch release (Sam, 2026-12-19): the mvv leg may install the engine from the draft release. The
    table row carries the leg's own label; the LAST line is what a reader keeps, so it names the draft too.
    Mutation (drop the draft mode from battery_verdict): the draft pass closes on a bare PASSED."""
    note = "mvv leg on the DRAFT engine release"
    battery.set_leg(
        "mvv", "FRESH-INSTALL MVV PASSED [engine from DRAFT release engine-service-v0.1.9, gate-only]\n", 0
    )
    r = battery.run()
    assert r.returncode == 0, (r.stdout, r.stderr)
    closing = r.stdout.rstrip().splitlines()[-1]
    assert closing.startswith("RELEASE BATTERY PASSED (") and note in closing and "--acquire" in closing, closing
    r = battery.run("--only", "mvv")
    assert "PARTIAL" in r.stdout.rstrip().splitlines()[-1] and note in r.stdout.rstrip().splitlines()[-1]
    # the variable alone (a leg that lost its label) also names it
    battery.set_leg("mvv", "FRESH-INSTALL MVV PASSED\n", 0)
    r = battery.run(env={"NX_ENGINE_FROM_DRAFT": "engine-service-v0.1.9"})
    assert note in r.stdout.rstrip().splitlines()[-1], r.stdout
    # and the default closing line is still bare
    r = battery.run()
    assert r.stdout.rstrip().splitlines()[-1] == "RELEASE BATTERY PASSED", r.stdout
    battery.set_leg("mvv", "FRESH-INSTALL MVV FAILED [engine from DRAFT release engine-service-v0.1.9, gate-only]\n", 1)
    r = battery.run()
    assert r.stdout.rstrip().splitlines()[-1] == "RELEASE BATTERY FAILED: 1 red leg(s)"
