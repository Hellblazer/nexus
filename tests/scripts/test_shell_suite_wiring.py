# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wiring gate for eleven shell *_test.sh suites nothing ran (nexus-fcjt7).

Found by the nexus-iexvl round-2 critique and confirmed by a repo-wide
reference scan 2026-09-14: eleven ``*_test.sh`` suites under ``scripts/`` and
``tests/e2e/`` were referenced by NOTHING — no pytest wrapper, no CI job, no
e2e runner step, no release battery step. Every other ``*_test.sh`` suite in
this repo is driven by a pytest wrapper following this same shape (see
``tests/hooks/test_expectations_shellib_gate.py``,
``tests/scripts/test_exit_diagnostics_sh.py``); these eleven were not, so a
regression in any of them — the build-gate-jar cache, the release.properties
lease, the bare-mvnw lint's own exemption lists, run.sh's / local-service-
gate.sh's own guard wiring, the shared build lease, the mvnw signal-forwarding
wrapper, or the RDR-184 P0 lock/commit-scope-audit shellibs — could break
silently. ``bare_mvnw_lint_test.sh`` itself was two failures deep
(nexus-q1upi) before this file existed to report it to anything, and
``harness_lock_test.sh`` was found ALREADY RED (nexus-fcjt7 round 2, see
below) the same way.

Round 1 (2026-09-14) wired six of these. Round 2, the SAME day, found five
more of the identical unwired class:

- The substantive-critic pass on round 1 (nexus-fcjt7 T2 [25639]) found
  ``tests/e2e/lib/lock_test.sh``, ``harness_lock_test.sh``, and
  ``commit_scope_audit_test.sh`` — all three self-provisioning, all three
  referenced only in comments ("Test seam: ...") and cross-file prose, never
  executed by anything. ``harness_lock_test.sh`` was RED at the time it was
  found: 56 passed, 1 failed, on a stale table entry naming
  ``tests/e2e/t2-migration-sqlite/run.sh`` — a harness deleted outright at
  e3c00252a (RDR-158 P3, the SQLite opt-out backend retirement). The table's
  own non-vacuity check correctly tripped ("silently unwired"); nothing
  reported the trip because nothing ran the suite. Fixed here by removing
  the entry — the harness is gone, not renamed, so there is nothing to
  repoint it to.
- Round 1's own docstring asserted ``build-lease_test.sh`` and
  ``mvnw-leased_test.sh`` were "wired by pre-existing pytest wrappers"
  (citing ``tests/scripts/test_build_lease_callers_wait.py``). That claim
  does not survive a check of what that file actually does: it is a static
  grep-based lint (``test_no_bare_acquire_outside_the_lease_library``) that
  EXEMPTS both suites from a bare-``build_lease_acquire`` scan — it never
  invokes either one. Same unwired class as the other four, just harder to
  see because the wrapper's own docstring already discusses both files by
  name.

NON-VACUITY. Each suite prints its own ``<name>: N passed, M failed``
summary line (``mvnw-leased_test.sh`` appends a third ``, K skipped`` field
for one OS-signal-delivery-dependent check it cannot exercise in every
execution environment, with an inline explanation of why that is an
environment property and not a reported failure; the regex below matches
the shared ``N passed, M failed`` prefix regardless). A wrapper that only
checked the subprocess return code could pass on a suite that silently ran
zero assertions; this checks, in order: (1) the summary line is present at
all — an abort before the final print produces neither a summary line nor a
"[FAIL]" tail, so a bare stdout-grep-for-FAIL wrapper would see nothing and
call it clean (the exact shape ``tests/hooks/test_expectations_shellib_gate.py``
guards against for its own suite); (2) the subprocess return code is 0 —
every suite here ends ``[[ $FAIL -eq 0 ]]``, so the exit code is the honest
signal an abort cannot fake; (3) the reported ``passed`` count is at least
FLOOR (never a bare "some tests ran") and ``failed`` is exactly 0. A floor,
not an exact pin, because these eleven suites have several different authors
and purposes and this file's job is "did anything not run", not "did the
exact assertion count of someone else's suite drift" — the per-suite exact
pin belongs in that suite's own file, if anyone wants one.

ISOLATION. All eleven suites self-provision a throwaway git repository, a
throwaway lockdir under the machine-global lock root, or (for
``local_service_gate_guard_test.sh``) a throwaway repo plus a sed-extracted
fragment of the real file under test, under ``mktemp -d`` and copy the real
``scripts/lib/*.sh`` library files into it; ``build_lease_acquire`` and
``gate_jar_cache_*`` resolve their storage root from the SOURCED file's own
``BASH_SOURCE``, not the caller's cwd, so a copied library resolves against
the throwaway repo's own ``.git``, never this checkout's real build lease,
release.properties, or gate-jar cache. Of the new round-2 suites, only
``commit_scope_audit_test.sh`` makes real git commits — inside its own two
throwaway repos, both configured with LOCAL ``user.email``/``user.name``,
never ``--global`` — so a runner with no ambient git identity at all
(verified in an ``ubuntu:24.04`` container with no ``~/.gitconfig``) still
passes; ``lock_test.sh``, ``harness_lock_test.sh``, ``build-lease_test.sh``,
and ``mvnw-leased_test.sh`` make no git commits at all. Verified by hand
2026-09-14: none of the eleven suites' real functions or copied libraries
touch this checkout's
``.git/nexus-build-lease``, ``.git/nexus-gate-jar-cache``, or
``service/src/main/resources/META-INF/nexus/release.properties``.

PLACEMENT (default suite, not the lint bucket). ``tests/AGENTS.md`` draws
the default-loop/lint-bucket line on STRUCTURE, not wall-clock time: the
lint bucket is "only safe for FILESYSTEM-scanned censuses" — an
`rglob`-driven scan whose cost and scope grow with repo size, and which only
changes when repo structure changes, not application behavior. None of
these eleven wrappers is that. Each is a fixed-count subprocess invocation
of one self-contained shell suite testing that suite's OWN runtime
behavior (lock contention, lease acquisition, signal forwarding, commit-
scope detection) — the same shape as every other shell-suite wrapper
already in the default loop (`test_build_lease_callers_wait.py`,
`test_expectations_shellib_gate.py`, `test_exit_diagnostics_sh.py`). A
round-1 version of this docstring justified the placement by an observed
"~10s" runtime instead, which `tests/AGENTS.md` does not name as a
criterion anywhere; that framing is retracted here. Measured 2026-09-14
(this box, ``TMPDIR`` on external SSD): all eleven run in roughly 0-16
seconds combined — incidental, not the reason they belong here.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._sigterm_guard import run_suite

REPO_ROOT = Path(__file__).resolve().parents[2]

_SUMMARY_RE_TEMPLATE = r"{name}: (\d+) passed, (\d+) failed"


#: Wall-clock limit for one suite run, after which ``run_suite`` kills it and the test fails with no
#: summary line. A suite whose serial time is close to this gets its own ``timeout_s``.
_DEFAULT_SUITE_TIMEOUT_S: float = 120


class _Suite:
    """One unwired shell suite: where it lives, and the non-vacuity floor
    for its own reported ``passed`` count (see module docstring)."""

    __slots__ = ("path", "min_passed", "skips_only_in_child_pid_namespace", "timeout_s")

    def __init__(
        self,
        relpath: str,
        min_passed: int,
        *,
        skips_only_in_child_pid_namespace: bool = False,
        timeout_s: float = _DEFAULT_SUITE_TIMEOUT_S,
    ) -> None:
        self.path = REPO_ROOT / relpath
        self.min_passed = min_passed
        self.skips_only_in_child_pid_namespace = skips_only_in_child_pid_namespace
        self.timeout_s = timeout_s

    @property
    def id(self) -> str:
        return self.path.name



def _bin_bash_is_pre_4() -> bool:
    """True when this host's /bin/bash is older than 4, the same probe the
    suite's own Test F guard uses. There Test F runs its 3 extra assertions,
    so the floor is 19; on bash 4+ (every Linux CI runner) it is 16. A single
    floor of 16 would let those 3 assertions stop running on macOS unseen."""
    bash = Path("/bin/bash")
    if not bash.exists():
        return False
    probe = subprocess.run(
        [str(bash), "-c", "(( BASH_VERSINFO[0] >= 4 ))"],
        capture_output=True,
        check=False,
    )
    return probe.returncode != 0


#: ``lock_test.sh`` passes this many assertions where its flock tests (10-16, nexus-fuz9t) run,
#: and this many where they print one skip line instead (darwin, no flock(1)).
_LOCK_SUITE_FLOOR_WITH_FLOCK = 51
_LOCK_SUITE_FLOOR_WITHOUT_FLOCK = 35


def _lock_suite_has_flock_tests() -> bool:
    """True when ``lock_test.sh``'s flock tests (10-16, nexus-fuz9t) run on this host: flock(1)
    installed and a bash of 4.1 or newer (the ``{fd}`` redirection). On darwin, which has no
    flock(1), the suite prints one skip line and reports 30, so the floor follows the host as the
    /bin/bash one above does; on a host that runs them, 44 means they were not skipped. A Linux
    host always has util-linux's flock, so on Linux the full floor applies whatever this probe
    says, and :class:`TestLinuxHostsRunTheFlockTests` fails: a pool host that lost flock(1) must
    not slide to the lower floor and stop running tests 10-16 unseen."""
    if shutil.which("flock") is None:
        return False
    probe = subprocess.run(
        ["bash", "-c", "(( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 401 ))"],
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


# Floors are the exact passed count measured 2026-09-14 (nexus-fcjt7) --
# tight enough to catch a suite quietly running fewer assertions than it
# used to, loose enough that adding a new assertion to one of these suites
# never requires touching this file.
SUITES = [
    # 130, not 24 (nexus-t6t9f): 139 pass in the foreground launch this file uses; a launch that ignores
    # HUP/QUIT at entry skips their cases (121), so the floor sits between and catches a silent skip.
    # timeout_s 300: the suite takes 79 s serially on chas (its lease-holder and signal cases sleep on
    # purpose), so under a 12-worker lab-l run it passed the 120 s default and was killed mid-run with
    # no summary line, a flake rather than a regression.
    _Suite("scripts/build-gate-jar_test.sh", 130, timeout_s=300),
    _Suite("scripts/lib/bare_mvnw_lint_test.sh", 2),
    _Suite("scripts/lib/gate-jar-cache_test.sh", 24),
    _Suite("scripts/lib/release-props-lease_test.sh", 28),
    _Suite("tests/e2e/local_service_gate_guard_test.sh", 9),
    # nexus-p2m1x.16: the RDR-229 P2.R gate's own guard (absent dependencies exit 2 before any work, a skipped or
    # unrecorded substrate run exits 2, no exit path but the report's, the report's exit codes): 25 measured.
    _Suite("tests/e2e/rdr229_p2r_mvv_guard_test.sh", 25),
    # nexus-p2m1x.39: the RDR-229 P3.R gate's own guard (absent dependencies and files exit 2 before any work, a skipped,
    # unrecorded or unguarded substrate run exits 2, no exit path but the report's, no cloud host, the report's exit codes
    # and its refusal of a check the guard did not turn red): 36 measured.
    _Suite("tests/e2e/rdr229_p3r_mvv_guard_test.sh", 39),
    _Suite("tests/e2e/dual_embedder_gate_guard_test.sh", 100),  # 100 pass: 49 (nexus-8x0tg) + the canned-engine checks (nexus-clvut) + the nearest-vector checks (nexus-lpu6e)
    # Round 2 (nexus-fcjt7): found by the substantive-critic pass on round 1
    # plus a re-check of round 1's own "already wired" claim about the two
    # build-lease suites (see module docstring).
    _Suite(
        "tests/e2e/lib/lock_test.sh",
        _LOCK_SUITE_FLOOR_WITH_FLOCK
        if _lock_suite_has_flock_tests() or sys.platform.startswith("linux")
        else _LOCK_SUITE_FLOOR_WITHOUT_FLOCK,
    ),
    # 52 (nexus-xzwyo: private lock roots, the overlap sections, the e2e_lock_root wiring checks, the empty-root refusal). It was 32
    # after nexus-boz84 dropped the per-harness wall-clock assertion (35 before; 3 harnesses, one assertion
    # each); the output checks still prove no harness body ran.
    _Suite("tests/e2e/lib/harness_lock_test.sh", 52),
    # 16, not the 19 this suite reports on macOS: its Test F only runs its
    # 3 assertions under the stock macOS /bin/bash 3.2 (the guard's actual
    # target); on any host whose /bin/bash is already 4+ -- every Linux CI
    # runner included -- Test F degrades to one [skip] line and those 3
    # assertions never execute. 16 is the floor this suite ACTUALLY reports
    # on ubuntu-latest (verified in an ubuntu:24.04 container, nexus-fcjt7
    # round 2), so the floor follows the host's /bin/bash, not the OS name.
    _Suite(
        "tests/e2e/lib/commit_scope_audit_test.sh",
        19 if _bin_bash_is_pre_4() else 16,
    ),
    # 71 as an ordinary user, 70 as root: Test 10 (the pgid-liveness pin) takes
    # one `ok` instead of two when the process is root (measured in
    # python:3.12-slim, which runs as root: "39 passed, 0 failed" before Test 13;
    # round-3 review L1). Same precedent as the /bin/bash floor above: the floor
    # follows the host, here the effective uid. Nothing known in CI runs as root; a
    # root hand run or container does. Deleting Test 10 still turns either floor red.
    # Was 40/39; nexus-jqk5c added Test 13 (the lease-events log) and the floor is
    # lifted to what the suite now reports (66 at the first commit, 71 after its fix
    # round: the suite lease name, the lost mv race, the 0664 file mode, and the
    # set -e check now run against both unwritable-log shapes), so deleting Test 13
    # turns it red too. nexus-3mdmp added Test 10b (two stubbed-kill parse checks, +2 for every
    # user); inside a child PID namespace Test 10's real probe is a counted skip, not an ok.
    _Suite(
        "scripts/lib/build-lease_test.sh",
        72 if os.geteuid() == 0 else 73,
        skips_only_in_child_pid_namespace=True,
    ),
    _Suite("scripts/mvnw-leased_test.sh", 22),
    # nexus-20onx round 3: leg B3's compare logic, sourced from the real cloud
    # gate script and fed canned /v1/status bodies (11 cases + 3 wiring checks;
    # round 4: 4 unreadable-body cases, S4, 17 in all). nexus-wbfpw.50: leg J's reaper verdict (17
    # cases), its 3 wiring checks and the leg-K read-only audit, 38 in all. Fix round: 6 more J cases
    # (last_pass, since-boot counter), 10 _edge_expect cases (the engine's own message fragment) and 21
    # audit negatives over mutated copies of the gate, 75 in all. nexus-tu8wp.3: leg L (the per-collection
    # search route through the edge): 20 verdict cases over _route_probe_verdict, 7 wiring checks, the
    # widened audit and 11 negatives over mutated copies of the gate, 115 in all.
    # nexus-0bl77: leg N (the test-only tenant-reset route is absent, fails closed): 19 verdict cases over the two
    # judges (8 N1, 11 N2), 4 wiring checks and 7 negatives over mutated copies of the gate, 180 in all (the first
    # cut's prose said 17 and 9; the counts were 19 and 7). nexus-69be4: the probe judge calls a 403, 400 or 503
    # REGISTERED only on the engine's own body text and INCONCLUSIVE on an edge-shaped body, and the 404 ok line
    # prints the body head: 24 N2 cases (13 more), so 32 verdict cases, 4 wiring checks and 7 negatives, 193 in all.
    # nexus-uwggq.2.8: leg A's /version contract moves into _version_contract_verdict: 11 cases (all true, each of the
    # three RDR-241 route flags absent, false and the string "true", the older steps flag) and 2 wiring checks, 220 in all.
    # nexus-6pfgb.66 (RDR-236 Phase 4 Step 2c): leg B3b (the chunk-key allow-list's mode, the twin of B3): 9 verdict
    # cases over _chunk_key_mode_verdict and 4 wiring checks, 236 in all (the suite measured 223 before them).
    # engine-service-v1.0.2 pin: leg A's canned /version serves the pin, plus one engine above it and one below: 238.
    _Suite("tests/e2e/cloud_client_path_gate_b3_test.sh", 238),
    # nexus-u67ow: lib/python.sh, the one-interpreter resolver the e2e harness uses in place of a
    # bare python3 (hellmini's is 3.9.6). Stub interpreters on a PATH of their own; 37 measured.
    _Suite("tests/e2e/lib/python_test.sh", 37),
    # nexus-rbmja.7: the offline self-test of tests/e2e/plugin-delivery-proof.sh (a stub claude and a
    # fixture repo; no network, no real claude). 73 measured: delivery, stale cache, stale installPath,
    # missing installPath, deleted-file-left, wrong/absent registry after install, the real-marketplace
    # leg, UNVERIFIED cases and the HOME/env/git/python canaries.
    _Suite("tests/e2e/plugin_delivery_proof_test.sh", 79),
]


#: The lease variables a suite must neither depend on nor be harmed by inheriting. CI's lease step
#: exports NX_BUILD_LEASE_ROOT to every later step, and an nxtest hand run sets it by design; each
#: suite unsets them and assumes the lease root is its own fake repo's. The base env drops the
#: operator's values; TestSuitesAreGreen then exports a peer-held root of its own.
_LEASE_ENV_PREFIXES = ("NX_BUILD_LEASE_ROOT", "NX_SUITE_LEASE_")



def _env_without_lease_vars() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(_LEASE_ENV_PREFIXES)}


class TestLinuxHostsRunTheFlockTests:
    """nexus-fuz9t: the flock tests of ``lock_test.sh`` are the ones that prove liveness survives a
    PID namespace. Darwin has no flock(1) and keeps the lower floor; a Linux host without it (a pool
    host that lost util-linux, a bash older than 4.1) fails here instead of running 30 and skipping
    them without a word."""

    def test_a_linux_host_has_flock_and_a_bash_that_can_use_it(self) -> None:
        lock_floor = next(s.min_passed for s in SUITES if s.path == REPO_ROOT / "tests/e2e/lib/lock_test.sh")
        if sys.platform.startswith("linux"):
            assert _lock_suite_has_flock_tests(), (
                "lock_test.sh would skip its flock tests (10-16) on this Linux host: flock(1) is missing "
                "or bash is older than 4.1. Install util-linux; do not lower the floor."
            )
            assert lock_floor == _LOCK_SUITE_FLOOR_WITH_FLOCK
        else:
            # darwin: no flock(1) unless installed by hand; the floor must follow the probe, so a host
            # without flock gets the lower floor and a host with it still runs tests 10-16.
            expected = _LOCK_SUITE_FLOOR_WITH_FLOCK if _lock_suite_has_flock_tests() else _LOCK_SUITE_FLOOR_WITHOUT_FLOCK
            assert lock_floor == expected


#: EVERY suite, not a hand-kept list of the ones known to be sensitive. Measured on
#: the qwentescence host (nxtest exports NX_BUILD_LEASE_ROOT=/var/lib/nx-suite-lease,
#: where another run holds the leases): six suites fail or hang there and the other
#: five pass. Three of them (build-lease, mvnw-leased, and a since-deleted run.sh guard suite) failed against
#: an EMPTY inherited root; the other three (release-props-lease,
#: local_service_gate_guard, build-gate-jar; nexus-mntbl) only fail when the shared
#: root carries a live holder, which _held_shared_lease_root below pre-holds. A list of "the
#: sensitive ones" went stale exactly this way, so a new suite is covered by being
#: in SUITES (TestSuitesAreGreen runs every one of them with the root exported).
def _held_shared_lease_root(tmp_path: Path) -> tuple[Path, dict[str, list[str]]]:
    """A shared lease root where a live peer holds both leases, as another run does on the shared
    qwentescence host. A suite that inherits the root queues behind this holder and fails; a suite that
    unsets it never sees it. This process is alive for the whole test, so its pid is a live holder."""
    shared = tmp_path / "shared-lease-root"
    shared.mkdir()
    held: dict[str, list[str]] = {}
    for resource in ("service", "suite"):
        lease = shared / resource
        lease.mkdir()
        (lease / "pid").write_text(f"{os.getpid()}\n")
        (lease / "label").write_text("a peer run holding the shared lease\n")
        held[resource] = sorted(p.name for p in lease.iterdir())
    return shared, held


class TestSuitesAreGreen:
    """Each suite runs ONCE, with the documented lease export inherited (suite audit item 6: it used to
    run twice, scrubbed here and exported in a second class; the second runs were about 218 s of
    recorded test time per full suite, about 36 s per CI shard). The suites' own ``unset``
    is what makes an inherited root harmless, so one run with the root exported, and a live peer holding
    its leases, proves both that the suite is green and that it neither fails on nor writes into the
    shared root."""

    @pytest.mark.parametrize("suite", SUITES, ids=lambda s: s.id)
    def test_suite_runs_clean(self, suite: _Suite, tmp_path: Path) -> None:
        shared, held = _held_shared_lease_root(tmp_path)
        env = _env_without_lease_vars()
        env["NX_BUILD_LEASE_ROOT"] = str(shared)
        env["NX_SUITE_LEASE_WAIT"] = "1"
        start = time.monotonic()
        result = run_suite(suite.path, cwd=REPO_ROOT, env=env, timeout=suite.timeout_s)
        elapsed = time.monotonic() - start

        summary_re = re.compile(_SUMMARY_RE_TEMPLATE.format(name=re.escape(suite.id)))
        match = summary_re.search(result.stdout)
        assert match is not None, (
            f"{suite.id} produced no 'N passed, M failed' summary line -- "
            "the suite aborted before reaching its own final print (elapsed "
            f"{elapsed:.1f}s).\n"
            f"rc={result.returncode}\n"
            f"--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}"
        )
        passed, failed = int(match.group(1)), int(match.group(2))

        assert result.returncode == 0, (
            f"{suite.id} exited {result.returncode} with NX_BUILD_LEASE_ROOT exported to a peer-held root "
            f"(reported passed={passed} "
            f"failed={failed}) -- the process exit code is the load-bearing "
            "signal here, not stdout content.\n"
            f"--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}"
        )
        assert passed >= suite.min_passed and failed == 0, (
            f"{suite.id} reported passed={passed} failed={failed}, expected "
            f"passed>={suite.min_passed} and failed==0 -- a count below the "
            "floor means fewer assertions ran than this file has ever seen "
            "pass, which is exactly the silent-degradation class nexus-fcjt7 "
            "exists to catch.\n"
            f"--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}"
        )
        # nexus-3mdmp: build-lease may skip its real EPERM probe only inside a child PID namespace (a
        # lab-run per-job namespace hides every other user's process). In the initial namespace,
        # or with no /proc at all (macOS), a skip is a probe that silently stopped running. Other
        # suites' skips (mvnw-leased's SIGINT case under an ignored SIGINT, build-gate-jar's per-signal
        # skips) depend on other conditions, so the bound applies only to suites that opt in.
        skipped = re.search(rf"{re.escape(suite.id)}: \d+ passed, \d+ failed, (\d+) skipped", result.stdout)
        if suite.skips_only_in_child_pid_namespace:
            assert skipped is not None, f"{suite.id} printed no skipped count\n{result.stdout}"
            assert int(skipped.group(1)) <= _MAX_SKIPS_IN_A_CHILD_PID_NAMESPACE, result.stdout
            if not _in_child_pid_namespace():
                assert int(skipped.group(1)) == 0, (
                    f"{suite.id} skipped {skipped.group(1)} probe(s) outside a child PID namespace\n"
                    f"--- stdout ---\n{result.stdout}"
                )
        assert sorted(p.name for p in shared.iterdir()) == ["service", "suite"], (
            f"{suite.id} wrote into the inherited lease root: {sorted(p.name for p in shared.iterdir())}"
        )
        for resource, files in held.items():
            lease = shared / resource
            assert sorted(p.name for p in lease.iterdir()) == files, f"{suite.id} touched the peer's {resource} lease"
            assert (lease / "pid").read_text().strip() == str(os.getpid()), f"{suite.id} took over the peer's {resource} lease"


_INIT_PID_NAMESPACE: str = "pid:[4026531836]"  # PROC_PID_INIT_INO, 0xEFFFFFFC
_MAX_SKIPS_IN_A_CHILD_PID_NAMESPACE: int = 1  # build-lease Test 10's real EPERM probe


def _in_child_pid_namespace() -> bool:
    try:
        return os.readlink("/proc/self/ns/pid") != _INIT_PID_NAMESPACE
    except OSError:
        return False
