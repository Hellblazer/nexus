#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Upgrade rehearsal from the user's seat (nexus-f3yqd.5): the release gate's driver.

Two upgrades in a row did a ~20 minute silent rewrite on the first engine boot after
``nx upgrade``. Nothing measured what a user sees. This driver does, per starting version:

    install-prev      the previous published conexus as a uv tool, in a throwaway HOME   (setup)
    prepare           a sizeable local store written by that old client                  (setup)
    start-old         the old client starts its stack on that store: a user's engine is up (setup)
    package-upgrade   ``uv tool install --force <candidate>``, the way a user does it
    upgrade           ``nx upgrade``
    doctor            ``nx doctor``
    search            ``nx search`` for a seeded sentinel
    pci-restart-check (pre-PCI starts only, below)

Every judged step runs under a pty (nx's tty output and progress lines appear), every output
chunk is timestamped, and a step FAILS when it prints nothing for more than the silence limit,
runs past its ceiling, or exits non-zero. A breached step is killed with its whole process group
and the run stops there; the steps after it are reported as not run.

Non-vacuity: the prepared store's row count must reach a floor (PG's own count, read before and after
``nx upgrade``, must too and must not fall), ``nx --version`` after the package upgrade must name the
candidate, every judged step must have run, ``nx upgrade`` must not report DEFERRED work, doctor must
have printed something and no ``✗``, and the search must return the sentinel.

Write rate. Around ``nx upgrade`` the driver reads the install's own PG (its bundled psql and
``pg_credentials``): ``pg_current_wal_lsn()`` and the ``pg_stat_wal`` / ``pg_stat_io`` write counters,
before and after. The verdict and the table carry the WAL bytes, the step's seconds and MB/s
(MB = 2**20 bytes). Extrapolation: the bytes an upgrade writes scale with the store, so at the
measured MB/s a store of S GB spends about S*1024*r/MBps seconds on that work, r being this run's
WAL bytes over store bytes (also recorded; r = 1 gives S*1024/MBps). The 2.4 GB fixture bounds only
itself, and a step of a couple of seconds gives a noisy rate.

PCI keep check (user's-seat proof of the restart fix). It runs only on an explicit ``--from-version 7.76.0``: the
``both`` set no longer includes that start (Sam 2026-12-17, nexus-uy54u), so engine-release Step 3h Leg B is the
graceful-restart-with-a-build-in-flight check on every engine cut. A start from a release that predates the
per-collection indexes (``PRE_PCI_VERSION``, pins engine 0.1.156) has its upgrade boot build every
``pci_`` index, and ``nx upgrade`` waits for every build before it returns, so a restart AFTER it
proves nothing. Sam's case is a restart while the long upgrade is still running. A watcher polls
``pg_stat_progress_create_index`` from before ``nx upgrade``; the first time it shows a ``pci_``
build in flight while ``nx upgrade`` is still running, a second thread restarts the engine the way
a user in a second shell does (``nx daemon service stop`` then ``start``, same HOME and environment,
no ``--with-pg``) and records the (index, pid, progress) at that moment, the restart's own outputs
and exit codes, and what ``nx upgrade`` did after it (its exit code and output are judged by its own
step rules). After the search step the driver waits (bounded) for every ``pci_`` index to be valid
and judges by backend pid: the in-flight build is kept only if the same (index, pid) is seen building
after the restart, the engine log carries ``event=pci_anchor_adopted`` for the index, and it ends
valid; a new pid, a ``failed_build`` drop, ``CONNECTION_LOST`` or ``57P01`` after the restart is the
failure (``PCI_FAILURE_EVENTS``). Never having seen a build in flight during ``nx upgrade`` is a
FAILURE (vacuous), not a pass. The fix ships in an engine newer than the wheel's pin: pass
``--engine-jar`` (or ``NEXUS_SERVICE_JAR``) to run the check against a jar built from the fix; the
override applies from ``start-old`` on, never to the old client's stack.

Old-bundle starts (nexus-f3yqd.2.23). Every start whose own extracted bundle lacks pg_background before ``nx upgrade``
(the 7.x starts too, Sam 2026-11-21) is judged the same way (``judges_bundle``). conexus 8.2.0 is the last release whose PostgreSQL bundle has no pg_background
(engine 0.1.189's); an install first set up on it keeps that bundle. ``both`` therefore adds two starts from it. After
``nx upgrade`` each must show ``pg_background.control`` in the extracted bundle, ``pg_background`` in ``pg_extension``,
no blocked data move and no ``PostgreSQL bundle`` warning in ``nx doctor``; a start whose bundle already had it is a
finding (nothing was exercised). ``8.2.0`` is the ordinary hop, where the engine changes and the refresh comes with it.
``8.2.0+engine-first`` is the constructed leg: ``nx daemon service install-binary <pin> --no-pg-bundle`` puts the
candidate's pinned engine on the box first, so the engine is already current and only the bundle leg of a plain
``nx upgrade`` can fix it. The first ``nx`` call after a version change runs a finish pass that would install the
engine and the bundle, so the driver sets the version stamp first; it waits for the engine to idle by the product's own
rule (``engine_busy_reason``, boot work included) because the bundle leg defers while it works; and right before
``nx upgrade`` it checks that the engine is the pin and the bundle still lacks pg_background (else the leg is vacuous).

The ``nx upgrade`` ceiling is 1200 s for every start (Sam 2026-12-14, T2
nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14). The earlier per-start values (120 s from the newest release below
the candidate and from the last 7.x, 420 s and then 600 s from 7.76.0) and the measurements behind them (chas lab-m, 2026-11-10,
conexus 8.1.0 with engine 0.1.186; the f3yqd.1 seeder's 86,000 rows, 2.4 GB, and for 7.76.0 140,000 rows in five collections,
2.6 GB; 209-211 s from 7.76.0 after the rung-scan fix, nexus-mjmjl) are in docs/agents/release-gates-history.md. The silence
limit is 10 s against a longest silent gap of 4.0-5.1 s measured (about twice). doctor (60 s, 7.5 s measured) and search (30 s,
2.8 s) sit at about 8 to 11 times the slowest measured; only the package upgrade (120 s against 0.4 s) is a pure floor against a hang, not a margin. All of them bound
THIS fixture; a much larger store needs its own measurement. The 7.76.0 start also reads its pre-PCI rung (``nx upgrade``'s "Run the upgrade ladder's data steps", from the
summary ``nx upgrade`` prints) and records it in ``verdict.json`` and the table, REPORT ONLY: it adds no finding
and fails nothing. Its 420 s line was set by Sam on 2026-12-10 (twice the whole-upgrade 209-211 s) and stays report only,
revisited after two releases of readings before any move out of report mode; the rung alone measured 103 s with the fix (conexus 8.7.1 / engine 0.1.209) and 513 s before
it (conexus 8.1.0 / engine 0.1.186), chas lab-m, one run each, 2026-12-10 (nexus-518aj, owner halcyon;
nexus-mjmjl is the incident). Sam accepted the seven limits (the 10 s silence
limit, the three ``nx upgrade`` ceilings, doctor, search and the package upgrade) on 2026-11-10 (relayed by
halcyon). The 1800 s hang guard, the 900 s PCI end wait, the 50,000-row floor and the ten probe errors are
the gate's own. The PCI keep check passes on an engine 0.1.187 or later and fails on 0.1.186 (aspects-005-2),
so a release candidate pins 0.1.187 or later before the 7.76.0 start can pass (``--engine-jar`` proves a fixed
engine before its tag).

    upgrade_rehearsal.py --work DIR --target-wheel dist/conexus-X-py3-none-any.whl
    upgrade_rehearsal.py --work DIR --target-release 8.1.0 --from-version 8.0.0
    upgrade_rehearsal.py --work DIR --target-wheel W --from-version 7.76.0 --engine-jar service/target/nexus-service-X.jar

Seed cache (``upgrade_rehearsal_seed_cache.py``, preparation only). Each start's prepared store is kept on
the run host (``~/.cache/lab-remote/upgrade-rehearsal-seeds/``, ``$NEXUS_UPGRADE_REHEARSAL_SEED_CACHE``) and
restored in place of the seeder when the key matches (previous release, its engine pin, platform, prepare
template and SEED_FORMAT, which a person bumps when the seeder's output changes; a seeder edit shows as "seeder
changed since bake" on the prepare row, not as a miss). A restore is checked (an empty destination, a manifest inventory
that hashes every file, clean shutdown, a PG-alone row count at or above the floor and equal to the manifest's)
and any doubt seeds in full. A hit gives the store a fresh PG port and moves the old run dir to the new one in
text files and the catalog's path columns. The cache is never a judged step: the prepare row of the table is a
setup row, ``store restored from cache <key> (saved <date>)`` or ``seeded (cache miss, saved <key>)``. ``--no-seed-cache`` is a non-default setting; a custom
``--prepare-cmd`` bypasses the cache.

The last line is ``UPGRADE REHEARSAL GATE: <word> ...`` (the per-start lines say ``UPGRADE REHEARSAL START``)
and the exit code says the same word. Exit 0 PASSED: every start passed and no non-default flag was used.
1 FAILED: a breach, a step failure or a non-vacuity finding in any start (a failure outranks a pending
ceiling). 2 NOT RUN (the harness could not start: unreachable index, unknown version, bad flags, a wheel
whose version is already on PyPI; or a start's ceiling is pending) or NOT THE RELEASE GATE (every start
passed under a flag that changes what is judged: --standin, --rows-floor, --silence-limit, a --*-ceiling,
--prepare-cmd, --no-pci-restart-check, a single --from-version, --engine-jar).
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import dataclasses
import errno
import fcntl
import getpass
import glob
import importlib.util
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path



def _load_sibling(name: str):
    """A module beside this script (``scripts/<name>.py``), loaded by path: this script is run, and
    imported by tests, without ``scripts/`` on ``sys.path``."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


seed_cache = _load_sibling("upgrade_rehearsal_seed_cache")
seed_format = _load_sibling("upgrade_rehearsal_seed_format")
seed_store = _load_sibling("upgrade_rehearsal_seed_store")
install_cache = _load_sibling("upgrade_rehearsal_install_cache")

# --- named limits, from the 2026-11-10 real-store runs (slowest measured in brackets) ---------
DEFAULT_SILENCE_LIMIT_S: float = (
    10.0  # Sam's decision of record (Sam 2026-11-10, halcyon)
    # [longest gap 4.0-5.1 s on the current build, so a margin of about 2; 5.7 s doctor on an older
    #  build; 11.9 s nx upgrade from 7.99.0 on a build before the heartbeats, a breach]
)
#: ``nx upgrade`` ceiling by kind of start (``start_kind``). ``None`` means PENDING: the value is not
#: set yet, a run from that start can never be a PASS (verdict PENDING, combined NOT RUN, exit 2) and
#: only ``UPGRADE_PENDING_HANG_GUARD_S`` bounds it. Measured, 86,000-row store (2.4 GB) for the first
#: two and 140,000 rows in five collections (2.6 GB) for the third, chas lab-m, 2026-11-10:
#:   newest-below: 12.7 s from 8.0.0 (a real engine change, 0.1.184 to 0.1.186).  -> 120 s
#:   last-7x:      12.6-14.2 s from 7.99.0.               -> 120 s
#:   pre-pci:      460-662 s from 7.76.0 on develop d258282c6 (every pci_ index built inside the
#:                 upgrade); 211 s with the rung-scan fix e979863a6 (nexus-mjmjl, in conexus 8.1.1)
#:                 and 209.1 s on develop after 8.1.1                 -> 420 s (twice: host spread
#:                 about 1.45x, 365 s qwent vs 531 s chas before the fix; the 460-662 s still fails)
#: 2026-12-07, conexus 8.7.0 / engine 0.1.208: the first `nx upgrade` waits behind the boot floor while the
#: P4.1 data moves run (ladder Step 3 retries a boot_floor 503 every 5 s). Measured at a 3600 s ceiling on
#: qwent lab-m: 8.6.0 362 s, 7.99.0 441 s, 8.2.0 442 s, 7.76.0 448 s (140k rows). Sam (T2
#: nexus/sam-ruling-870-step6e-2026-12-07): every start's ceiling is 600 s. Since 8.8.0 nx upgrade waits for the
#: RDR-229 moves (local pause 0) and the engine's one restart: qwent lab-m 7.99.0 395.5 s, 8.2.0 374.9 s, 7.76.0 over
#: 600 s (killed while finishing gate 3). Sam (T2 nexus/sam-ruling-880-776-ceiling-2026-12-14): 7.76.0 gets 1200 s.
#: Then 8.2.0 took 590 s against 375 s a run before (host load on the chunks stamp), and a lost on_complete lock race
#: adds the engine's retry backoff. Sam (T2 nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14): every start 1200 s.
#: A None entry makes that start PENDING: never a PASS, only the hang guard bounding it.
UPGRADE_CEILINGS_S: dict[str, float | None] = {
    "newest-below": 1200.0,
    "last-7x": 1200.0,
    "pre-pci": 1200.0,
}
#: The pre-PCI rung: how long the 7.76.0 start's ``nx upgrade`` spends in its own step "Run the upgrade
#: ladder's data steps" (the title ``nx upgrade`` announces, ``commands/upgrade.py``; read back from the step
#: durations ``nx upgrade`` prints in its summary), recorded beside ``UPGRADE_CEILINGS_S["pre-pci"]``. Sam's
#: 600 s for the whole upgrade (2026-12-07, engine 0.1.208's boot-floor wait) sits above the 460-662 s the whole
#: upgrade took before the rung-scan fix (nexus-mjmjl, conexus 8.1.1), so the whole-upgrade number stopped
#: catching that regression; this reading is meant to show it.
#: REPORT MODE (RDR-258 rule (h)): the reading goes to verdict.json (``pre_pci_rung``) and the table and never
#: adds a finding or fails a start. Owner: halcyon (release conductor), bead nexus-518aj.
#: PRE_PCI_RUNG_CEILING_S is not a measured limit: Sam set the 420 s line on 2026-12-10 (board ask rung-ceiling),
#: still report only, and it is revisited after two releases of readings before any move out of report mode.
#: 420 s is twice the 209-211 s the whole upgrade took with the fix, a whole-upgrade figure. The rung itself,
#: same fixture (140,042 rows in five collections), chas lab-m, one run each, 2026-12-10: 103 s with the fix
#: (conexus 8.7.1, engine 0.1.209) and 513 s before it (conexus 8.1.0, engine 0.1.186; the whole upgrade 528 s).
#: Alarm value: none beyond that pair; the line sits between 103 s and 513 s. An engine data-move wait runs
#: inside the ladder step (engine 0.1.208's accepted 448 s upgrade put its rung near 428 s, by estimate), so the
#: reading is the step less the wait's own ``data-move wait total`` line (nexus-zzbtl): the rung scan alone. A
#: wait that printed no total, or a total the step cannot hold, makes the reading ``unreadable`` and names why.
PRE_PCI_RUNG_STEP: str = "Run the upgrade ladder's data steps"
#: The line ``nx upgrade``'s data-move wait prints when it opens (``nexus.upgrade_data_move_wait.ENGAGED_OPENING``; a test pins them equal).
DATA_MOVE_WAIT_OPENING: str = "the engine is still moving collections to ids (RDR-229)"
PRE_PCI_RUNG_CEILING_S: float = 420.0
UPGRADE_CEILING_PENDING_NOTE: str = (
    "upgrade ceiling PENDING (the start's UPGRADE_CEILINGS_S entry is None: set it from a measurement "
    "on the candidate's engine before this start can pass)"
)
#: A hang guard for a start whose ceiling is pending. It is NOT a ceiling and never makes a PASS.
UPGRADE_PENDING_HANG_GUARD_S: float = 1800.0
DOCTOR_CEILING_S: float = 60.0  # [7.5 s]
SEARCH_CEILING_S: float = 30.0  # [2.8 s]
PACKAGE_UPGRADE_CEILING_S: float = 120.0  # [0.4 s]; a floor, not a margin
VERSION_CHECK_CEILING_S: float = 60.0
# Setup steps are not under test: a generous ceiling, no silence limit.
INSTALL_PREV_CEILING_S: float = 900.0
PREPARE_CEILING_S: float = 3600.0
START_OLD_CEILING_S: float = 600.0
CLEANUP_CEILING_S: float = 120.0
DEFAULT_ROWS_FLOOR: int = 50_000
KILL_GRACE_S: float = 3.0
#: A pty wide enough that rich never wraps a line of ours (the sentinel is matched as text).
TERM_COLUMNS: int = 250
TERM_LINES: int = 50
#: SIGINT (fast shutdown) to a stray postmaster, then this long (bounded) before SIGKILL.
REAP_GRACE_S: float = 60.0

JUDGED_STEPS: tuple[str, ...] = ("package-upgrade", "upgrade", "doctor", "search")

# The real seeder's sentinel (marginalia's scripts/upgrade_boot_writes.py, f3yqd.1).
SENTINEL_QUERY = "heron counts amber lanterns ferry"
SENTINEL_EXPECT = "bootw-a-first-note"
REAL_PREPARE_CMD = (
    "{uv} run python scripts/upgrade_boot_writes.py --prepare-only --work {work} "
    "--prev-client {prev} --json {json}"
)
STANDIN_PREPARE_CMD = (
    "{python} scripts/upgrade_rehearsal_standin_prepare.py --work {work} "
    "--prev-client {prev} --json {json} --nx {nx}"
)
STANDIN_SENTINEL_QUERY = "kestrel counts copper lanterns harbour"
STANDIN_SENTINEL_EXPECT = "rehearsal-standin-sentinel"
STANDIN_ROWS_FLOOR = 100

# --- the write rate and the PCI keep check: every named string and bound, in one place -----------
MB: int = 2**20  # the "MB" of every figure here; 1 GB = 1024 MB
#: Last conexus before the per-collection indexes (pins engine 0.1.156); PCI first ships in
#: 0.1.158 / 7.77.0. Starting from it, the upgrade boot builds every ``pci_`` index.
PRE_PCI_VERSION: str = "7.76.0"
PCI_FIRST_VERSION: str = "7.77.0"
PCI_STEP: str = "pci-restart-check"
#: A collection builds its own index at or above this row count (NX_SEARCH_PCI_BUILD_MIN_ROWS default).
PCI_BUILD_MIN_ROWS: int = 20_000
#: Large collections the pre-PCI prepare seeds (each above the threshold, ~27k rows, one ``pci_``
#: build each, ~30 s at defaults): five, so a queue exists when the first build is seen.
PCI_COLLECTIONS_DEFAULT: int = 5
PRE_PCI_PREPARE_CMD = REAL_PREPARE_CMD + " --no-pci-wait --collections {collections}"
#: A per-collection index name as ``index_relid::regclass::text`` prints it (PciCatalog.PREFIX + 24 hex).
PCI_INDEX_RE = re.compile(r"^(?:nexus\.)?(pci_[0-9a-f]{24})$")
#: Engine log events, as the needles one line must carry together (wren, the reviewed fix commit).
PCI_FAILURE_EVENTS: dict[str, tuple[str, ...]] = {
    "pci_index_dropped": ("event=pci_index_dropped", "reason=failed_build"),
    "pci_index_build_not_done": (
        "event=pci_index_build_not_done",
        "outcome=CONNECTION_LOST",
    ),
    "pci_ddl_failed": ("event=pci_ddl_failed", "sqlstate=57P01"),
}
EVENT_BUILDERS_KEPT: tuple[str, ...] = (
    "event=pci_builders_kept",
    "reason=only_run_always_pending",
)
#: A surviving build, adopted by the next boot (PciReconciler.java:977): the line carries
#: ``index=<name>``, which ties it to the build; an adopted survivor logs ``reason=missing``.
EVENT_INDEX_ADOPTED: tuple[str, ...] = ("event=pci_anchor_adopted",)
_INDEX_FIELD_RE = re.compile(r"\bindex=(pci_[0-9a-f]{24})\b")
#: The supervisor's engine child-log stems: native binary first, then a NEXUS_SERVICE_JAR launch.
ENGINE_LOG_STEMS: tuple[str, ...] = ("storage_service_native", "storage_service_jar")
PCI_POLL_S: float = 0.5
#: The restart trigger looks at the watcher's latest sighting this often (the watcher itself polls
#: every ``PCI_POLL_S``; the trigger only adds this to the delay between a build starting and the stop).
PCI_TRIGGER_POLL_S: float = 0.1
#: How long past the end of nx upgrade a restart already under way is given to finish.
PCI_RESTART_JOIN_S: float = 2 * 300.0 + 30.0
#: Watcher probe failures (a SQL error, a psql timeout; PG merely not accepting connections is not
#: one) tolerated before the pid history is called unreliable: the watcher polls twice a second for
#: the whole upgrade, so ten is under 1% of a ten-minute window.
PCI_PROBE_ERROR_LIMIT: int = 10
PCI_END_STATE_BOUND_S: float = (
    900.0  # a killed build's rebuild can wait for a 600 s sweep pass
)
PCI_RESTART_CEILING_S: float = 300.0
PROBE_SNAPSHOT_BOUND_S: float = 30.0

#: nexus-f3yqd.2.23. The last release whose PostgreSQL bundle has no pg_background (engine-service-v0.1.189's;
#: 8.2.1 pinned 0.1.190, the first bundle with it). An install first set up on it keeps that bundle, so two
#: more starts run from it: ``8.2.0`` (the engine changes, and the refresh comes with it) and
#: ``8.2.0+engine-first`` (``install-binary <pin> --no-pg-bundle`` first, so the engine is already the pinned
#: one and only the bundle leg of a plain ``nx upgrade`` can fix it). A start is ``<version>[+<variant>]``.
OLD_BUNDLE_VERSION: str = "8.2.0"
ENGINE_FIRST: str = "engine-first"
ENGINE_FIRST_STEP: str = "install-pinned-engine"
ENGINE_FIRST_CEILING_S: float = 900.0  # a ~190 MB download and a restart; judged on exit, never on silence
IDLE_WAIT_BOUND_S: float = 900.0
IDLE_POLLS: int = 3
IDLE_POLL_S: float = 5.0
_PG_BACKGROUND_CONTROLS = (
    Path("pg-bundle/bundle/share/postgresql/extension/pg_background.control"),
    Path("pg-bundle/bundle/share/extension/pg_background.control"),
)


def split_start(spec: str) -> tuple[str, str]:
    """``8.2.0+engine-first`` is ``("8.2.0", "engine-first")``; a plain version has no variant."""
    version, _, variant = spec.partition("+")
    return version, variant


def engine_first_argv(nx: str, pin: str) -> list[str]:
    """The constructed converged-engine leg: the candidate's pinned engine, and not its bundle."""
    return [nx, "daemon", "service", "install-binary", f"engine-service-v{pin}", "--no-pg-bundle"]


def bundle_has_pg_background(config: Path) -> bool:
    """The install's extracted PostgreSQL bundle carries pg_background's control file."""
    return any((config / rel).is_file() for rel in _PG_BACKGROUND_CONTROLS)


def bundle_state_before(config: Path) -> bool | None:
    """What a start's own extracted bundle holds before ``nx upgrade``: True with pg_background's control file, False
    with an extension directory that lacks it, ``None`` with no extension directory at all (nothing to read). Measured
    on chas, 2026-11-21: the 7.76.0, 7.99.0 and 8.2.0 seeds extract under ``pg-bundle/bundle/share/postgresql/extension``
    without pg_background."""
    if not any((config / rel.parent).is_dir() for rel in _PG_BACKGROUND_CONTROLS):
        return None
    return bundle_has_pg_background(config)


def judges_bundle(*, scenario: bool, before: bool | None) -> bool:
    """Whether a start's bundle refresh is judged: every old-bundle start (8.2.0 and its variant, judged even when its
    bundle turns out to have pg_background, which is then "not exercised", or has none to read, which is a finding),
    and every other start whose own bundle lacks pg_background. Decided from the start's bundle, never a version
    list (Sam, 2026-11-21: the 7.x legs too). Any other start is not judged and says so in the run log: one whose bundle
    has pg_background is not an old-bundle start, and one with no extracted bundle has nothing the product refreshes
    (``pg_bundle_refresh.refresh_applicable`` is false there too)."""
    return scenario or before is False


def bundle_refresh_findings(
    *, before: bool | None, after: bool | None, extension: bool | None, doctor_text: str, variant: str,
) -> list[str]:
    """What an old-bundle start must show after ``nx upgrade``: the control file is in the extracted bundle, the
    extension is in the database, and nothing is blocked or pending in ``nx doctor``. A start whose bundle already
    had pg_background exercised nothing, which is a finding, not a pass."""
    leg = f" ({variant} leg)" if variant else ""
    if before is None:
        return [f"old-bundle{leg}: the bundle before nx upgrade could not be read"]
    if before:
        return [f"old-bundle{leg}: the start's bundle already had pg_background, so nothing was exercised"]
    out: list[str] = []
    if not after:
        out.append(f"old-bundle{leg}: pg_background.control is still missing from the extracted bundle after nx upgrade")
    if not extension:
        out.append(
            f"old-bundle{leg}: pg_extension has no pg_background after nx upgrade"
            + (" (the query could not run)" if extension is None else "")
        )
    text = strip_ansi(doctor_text)
    blocked = [ln.strip() for ln in text.splitlines() if re.search(r"Data move\b.*\bblocked", ln)]
    if blocked:
        out.append(f"old-bundle{leg}: a registered move is blocked: " + "; ".join(blocked)[:300])
    if re.search(r"^\s*(?:\S+\s+)?PostgreSQL bundle:", text, re.MULTILINE):  # the row's label, not a fix line naming it
        out.append(f"old-bundle{leg}: nx doctor still has a PostgreSQL bundle row")
    return out


def busy_per_product(python: Path, config: Path, env: dict[str, str]) -> str | None:
    """Why the candidate's own idle rule (``nexus.daemon.pg_bundle_refresh.engine_busy_reason``: ``boot_work`` empty
    but for a data move that is only blocked, failed or paused, and no index build or vacuum) says the engine is
    busy, or ``None`` when it is idle. Run with the installed candidate's python, so the rehearsal judges by the rule
    the bundle leg itself uses, including its ``moves_can_run`` (on a bundle without pg_background no move can run,
    so a queued one is not work; F33). A run that fails to answer is busy: unknown is not idle."""
    code = (
        "import sys; from pathlib import Path; "
        "from nexus.daemon.pg_bundle_refresh import bundle_lacks_pg_background, engine_busy_reason; "
        "cfg = Path(sys.argv[1]); "
        "print('NX_BUSY=' + (engine_busy_reason(cfg, moves_can_run=not bundle_lacks_pg_background(cfg)) or ''))"
    )
    try:
        done = subprocess.run(  # noqa: S603 - the installed candidate's interpreter, fixed argv
            [str(python), "-I", "-c", code, str(config)], env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the idle rule could not run: {exc}"
    if done.returncode != 0:
        return f"the idle rule exited {done.returncode}: {done.stderr.strip()[-200:]}"
    # The answer is the marked line: the candidate's logging can write lines of its own to stdout.
    answers = [ln[len("NX_BUSY="):].strip() for ln in done.stdout.splitlines() if ln.startswith("NX_BUSY=")]
    if not answers:
        return f"the idle rule gave no answer: {done.stdout.strip()[-200:]}"
    return answers[-1] or None


#: The retry count an old-bundle leg stamps on its blocked moves before ``nx upgrade``: 6 and up is the 15-minute
#: backoff cap of the engine's ``MoveRetryPolicy`` (F33).
SEED_TRANSIENT_RETRIES: int = 7


def seed_long_blocked_moves(sql: Callable[[str], list[list[str]] | None]) -> int:
    """Make every move blocked on a missing pg_background look as if it had been blocked for days: retries at the
    15-minute backoff, its last attempt just now. The leg then judges ``nx doctor`` right after ``nx upgrade`` as
    declared, so it proves the client's post-swap reset clears that worst case, not only a first retry (F33, Sam's
    ruling). Returns the rows stamped; 0 when the registry table does not exist yet or no move is blocked so."""
    exists = sql("select to_regclass('nexus.data_moves') is not null")
    if not exists or exists[0][0] != "t":
        return 0
    rows = sql(
        f"with s as (update nexus.data_moves set transient_retries = {SEED_TRANSIENT_RETRIES}, last_transient_at = now() "
        "where last_transient ~ 'pg_background is not installed' returning 1) select count(*) from s"
    )
    return int(rows[0][0]) if rows else 0


def wait_until_idle(
    busy: Callable[[], str | None], *, bound_s: float = IDLE_WAIT_BOUND_S, polls: int = IDLE_POLLS,
    poll_s: float = IDLE_POLL_S, clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """True once *busy* has said "idle" (``None``) for *polls* reads in a row. The converged-engine leg waits for the
    engine to idle after ``install-binary`` boots a new engine, because the bundle leg defers while one is working."""
    deadline, quiet = clock() + bound_s, 0
    while clock() < deadline:
        quiet = quiet + 1 if busy() is None else 0
        if quiet >= polls:
            return True
        sleep(poll_s)
    return False


def installed_engine_version(config: Path) -> str | None:
    """The engine version the install's receipt names (``service/nexus-service.meta.json``), or ``None``."""
    try:
        data = json.loads((config / "service" / "nexus-service.meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version.lstrip("v") if isinstance(version, str) else None


def engine_first_findings(*, bundle_present: bool | None, engine: str | None, pin: str | None) -> list[str]:
    """What the constructed converged-engine leg must hold right before ``nx upgrade``: the engine is already the
    candidate's pin and the bundle still lacks pg_background. Otherwise the finish pass of an earlier ``nx`` call did
    the work, and ``nx upgrade`` would judge nothing."""
    out: list[str] = []
    if bundle_present is None or bundle_present:
        out.append(
            f"engine-first: the bundle {'could not be read' if bundle_present is None else 'already has pg_background'} "
            f"before nx upgrade, so the converged-engine leg did not run"
        )
    if pin is None or engine != pin:
        out.append(f"engine-first: the engine is {engine!r} before nx upgrade, not the candidate's pin {pin!r}")
    return out


_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def say(text: str = "", *, err: bool = False) -> None:
    """One line to stdout (or stderr), flushed: a long run must show its progress as it goes."""
    stream = sys.stderr if err else sys.stdout
    stream.write(text + "\n")
    stream.flush()


class RehearsalError(Exception):
    """The harness cannot proceed (not a step failure)."""


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


@dataclasses.dataclass
class StepResult:
    name: str
    status: str  # ok | silent | ceiling | failed | not-run
    exit_code: int | None = None
    wall_s: float = 0.0
    longest_gap_s: float = 0.0
    output_bytes: int = 0
    reason: str = ""
    tail: str = ""
    argv: list[str] = dataclasses.field(default_factory=list)
    silence_limit_s: float | None = None
    ceiling_s: float | None = None
    ceiling_pending: bool = False  # the step's ceiling is not set yet: never a PASS

    @property
    def ok(self) -> bool:
        return self.status == "ok"


# --- the watchdog ----------------------------------------------------------------------------


def _set_winsize(fd: int, rows: int = TERM_LINES, cols: int = TERM_COLUMNS) -> None:
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass


def _kill_group(proc: subprocess.Popen) -> None:
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        if proc.poll() is not None:
            break
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    # A child that ignored TERM may outlive the leader: one last KILL to the group.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_step(
    name: str,
    argv: Sequence[str],
    *,
    env: dict[str, str],
    cwd: Path,
    silence_limit_s: float | None,
    ceiling_s: float | None,
    log_dir: Path,
    clock: Callable[[], float] = time.monotonic,
) -> StepResult:
    """Run one command under a pty and judge it. ``None`` limits mean unlimited."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{name}.log"
    chunks_path = log_dir / f"{name}.chunks.jsonl"
    result = StepResult(
        name=name,
        status="failed",
        argv=list(argv),
        silence_limit_s=silence_limit_s,
        ceiling_s=ceiling_s,
    )
    master, slave = pty.openpty()
    _set_winsize(slave)
    start = clock()
    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=slave,
            stderr=slave,
            env=env,
            cwd=str(cwd),
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        os.close(master)
        os.close(slave)
        result.reason = f"could not start: {exc}"
        result.exit_code = 127
        log_path.write_text(result.reason + "\n")
        return result
    os.close(slave)

    last = start
    longest = 0.0
    total = 0
    tail = b""
    eof = False
    breach = ""
    status = ""

    def take(data: bytes, now: float) -> None:
        nonlocal last, longest, total, tail
        longest = max(longest, now - last)
        last = now
        total += len(data)
        tail = (tail + data)[-600:]
        logf.write(data)
        logf.flush()
        chunkf.write(
            json.dumps(
                {
                    "t": round(now - start, 3),
                    "n": len(data),
                    "s": data[:160].decode("utf-8", "replace"),
                }
            )
            + "\n"
        )
        chunkf.flush()  # as the log: a kill from outside must not lose the timeline's tail

    exited_at: float | None = None
    with open(log_path, "wb") as logf, open(chunks_path, "w") as chunkf:
        try:
            while True:
                now = clock()
                if ceiling_s is not None and now - start > ceiling_s:
                    longest = max(longest, now - last)
                    status, breach = (
                        "ceiling",
                        f"ran past its ceiling of {ceiling_s:g}s (killed at {now - start:.1f}s)",
                    )
                    break
                if silence_limit_s is not None and now - last > silence_limit_s:
                    longest = max(longest, now - last)
                    status, breach = (
                        "silent",
                        f"silent: printed nothing for {now - last:.1f}s (limit {silence_limit_s:g}s)",
                    )
                    break
                if proc.poll() is not None:
                    exited_at = now
                    break
                if eof:
                    time.sleep(0.1)
                    continue
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    try:
                        data = os.read(master, 65536)
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        data = b""  # EIO on a pty master: every slave end closed, end of output
                    if data:
                        take(data, clock())
                    else:
                        eof = True
        except BaseException:
            # A signal turned into SystemExit, or a read error: the step's process group must not
            # outlive the driver (a stack left running holds the store and a SysV segment).
            _kill_group(proc)
            os.close(master)
            raise
        if status:
            _kill_group(proc)
        else:
            # The leader exited: drain what the pty still holds (a daemon that kept the slave
            # open must not hold the step open, so stop at the first quiet moment).
            while True:
                ready, _, _ = select.select([master], [], [], 0.2)
                if not ready:
                    break
                try:
                    data = os.read(master, 65536)
                except OSError:
                    break
                if not data:
                    break
                take(data, clock())
    end = clock()
    os.close(master)
    result.wall_s = round(end - start, 3)
    # The silence after the last output counts up to the moment the exit was seen, not up to the end
    # of the drain (whose quiet wait is ours, not the step's).
    if exited_at is not None:
        longest = max(longest, exited_at - last)
    result.longest_gap_s = round(longest, 3)
    result.output_bytes = total
    result.exit_code = proc.returncode
    result.tail = strip_ansi(tail.decode("utf-8", "replace")).strip()[-300:]
    if status:
        result.status, result.reason = status, breach
    elif proc.returncode != 0:
        result.status, result.reason = "failed", f"exit code {proc.returncode}"
    else:
        result.status = "ok"
    return result


# --- non-vacuity and version selection (pure) -------------------------------------------------


def total_rows(prepare: dict) -> int:
    cols = prepare.get("collections") or {}
    return int(sum(int(v) for v in cols.values()))


def nonvacuity_findings(
    prepare: dict,
    steps: Sequence[StepResult],
    *,
    floor: int,
    doctor_text: str,
    search_text: str,
    sentinel_expect: str,
    upgrade_text: str = "",
    required_steps: Sequence[str] = JUDGED_STEPS,
) -> list[str]:
    findings: list[str] = []
    if prepare.get("verdict") != "prepared":
        findings.append(
            f"prepare verdict was {prepare.get('verdict')!r}, not 'prepared'"
        )
    rows = total_rows(prepare)
    if rows < floor:
        findings.append(
            f"prepared store holds {rows} rows, below the floor of {floor}: the rehearsal would prove nothing"
        )
    by_name = {s.name: s for s in steps}
    for name in required_steps:
        s = by_name.get(name)
        if s is None or s.status == "not-run":
            findings.append(f"step {name} did not run")
    if (
        by_name.get("upgrade") is not None
        and by_name["upgrade"].ok
        and "DEFERRED" in strip_ansi(upgrade_text)
    ):
        # `nx upgrade` exits 0 when the engine is down and defers every rung: a green that did none
        # of the work. The rehearsal keeps the old stack up so the engine boot happens inside it.
        findings.append(
            "nx upgrade reported DEFERRED work: the engine was not reachable, so the upgrade did not run"
        )
    doctor = strip_ansi(doctor_text)
    if by_name.get("doctor") is not None and by_name["doctor"].ok:
        if not doctor.strip():
            findings.append("doctor printed no output: nothing was checked")
        elif "✗" in doctor:
            bad = [ln.strip() for ln in doctor.splitlines() if "✗" in ln]
            findings.append("doctor reported ✗: " + "; ".join(bad)[:300])
    if by_name.get("search") is not None and by_name["search"].ok:
        if sentinel_expect not in strip_ansi(search_text):
            findings.append(
                f"search did not return the seeded sentinel ({sentinel_expect!r})"
            )
    return findings


#: ``nx doctor``'s convergence row names the engine the install serves (``doctor.py``, engine convergence).
_SERVING_ENGINE_RE = re.compile(r"Engine convergence: installed engine v(\d+\.\d+\.\d+)")
#: The pin line in ``nexus/engine_version.py``: ``REQUIRED_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 187)``.
_PIN_RE = re.compile(r"^REQUIRED_ENGINE_VERSION\b[^=]*=\s*\((\d+),\s*(\d+),\s*(\d+)\)", re.M)


def engine_pin_of_wheel(path: Path) -> str:
    """The engine the candidate wheel pins (``REQUIRED_ENGINE_VERSION``), read from the wheel itself:
    its ``nx upgrade`` installs exactly that engine, so the rehearsal can check it ran (nexus-jh1f2)."""
    try:
        with zipfile.ZipFile(path) as z:
            text = z.read("nexus/engine_version.py").decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise RehearsalError(f"cannot read REQUIRED_ENGINE_VERSION from {path.name}: {exc}") from exc
    m = _PIN_RE.search(text)
    if not m:
        raise RehearsalError(f"{path.name} has no REQUIRED_ENGINE_VERSION line in nexus/engine_version.py")
    return ".".join(m.groups())


def serving_engine_from_doctor(doctor_text: str) -> str | None:
    m = _SERVING_ENGINE_RE.search(strip_ansi(doctor_text))
    return m.group(1) if m else None


def engine_identity_findings(
    doctor_text: str, *, expected: str | None, doctor_ok: bool, engine_jar: str | None
) -> list[str]:
    """The engine that served the upgraded install must be the one the candidate pins. Not judged
    when there is no wheel pin (a published target), when a jar override is declared (the run is
    already not the release gate), or when doctor failed (that is its own finding)."""
    if expected is None or engine_jar or not doctor_ok:
        return []
    serving = serving_engine_from_doctor(doctor_text)
    if serving is None:
        pending = [ln.strip() for ln in strip_ansi(doctor_text).splitlines() if "ngine convergence" in ln]
        detail = f": {pending[0][:200]}" if pending else " (no engine convergence row)"
        return [f"nx doctor did not report the install converged on engine v{expected}{detail}"]
    if serving != expected:
        return [f"the install converged on engine v{serving}, but the rehearsal expects v{expected}: the wrong engine ran"]
    return []


def store_rows_findings(
    before: int | None, after: int | None, *, floor: int
) -> list[str]:
    """The store's own row count (``nexus.chunks`` read through the install's PG), before and after
    ``nx upgrade``: a count that cannot be read, one under the floor, or fewer rows after than before
    is a finding. The prepare JSON is the seeder's claim; this is what PG holds."""
    out: list[str] = []
    if before is None:
        out.append(
            "the store's rows could not be counted before nx upgrade: nothing was proved"
        )
    elif before < floor:
        out.append(
            f"PG holds {before} rows before nx upgrade, below the floor of {floor}: the rehearsal would prove nothing"
        )
    if after is None:
        out.append(
            "the store's rows could not be counted after nx upgrade: data survival is unproven"
        )
    else:
        if after < floor:
            out.append(
                f"PG holds {after} rows after nx upgrade, below the floor of {floor}"
            )
        if before is not None and after < before:
            out.append(
                f"nx upgrade lost rows: {before} before, {after} after ({before - after} fewer)"
            )
    return out


def version_findings(printed: str, candidate: str) -> list[str]:
    """``nx --version`` after the package upgrade must name the candidate; anything else means the
    steps after it exercised some other client."""
    text = strip_ansi(printed)
    pat = rf"(?<![\d.]){re.escape(candidate)}(?![\d.])"
    if re.search(pat, text):
        return []
    return [
        f"after package-upgrade nx --version printed {text.strip()[:120]!r}, not the candidate {candidate}"
    ]


_VER = re.compile(r"(\d+(?:\.\d+)*)(?:\.post(\d+))?")


def _vkey(version: str) -> tuple[tuple[int, ...], int] | None:
    """Sort key for a final or post release; None for a pre/dev/local release."""
    m = _VER.fullmatch(version)
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split(".")), int(m.group(2) or 0)


def resolve_from_versions(
    spec: str, published: Sequence[str], *, candidate: str
) -> list[str]:
    """``both`` is [newest published below the candidate], then the two old-bundle starts. Neither PRE_PCI_VERSION
    nor the last published 7.x is in it (Sam 2026-12-17, nexus-uy54u); each is still a valid explicit
    ``--from-version`` for a hand run."""
    finals = {v: _vkey(v) for v in published}
    finals = {v: k for v, k in finals.items() if k is not None}
    if spec != "both":
        # one start, or a comma list of them: a part of the parallel gate (upgrade_rehearsal_merge.py)
        picked: list[str] = []
        for one in spec.split(","):
            base, variant = split_start(one)
            old = _vkey(OLD_BUNDLE_VERSION)
            if base not in published or (variant and (variant != ENGINE_FIRST or _vkey(base) is None or _vkey(base) > old)):
                raise RehearsalError(
                    f"--from-version {one} is not a published conexus version"
                    + (f" (a +{ENGINE_FIRST} start needs one up to {OLD_BUNDLE_VERSION}, whose bundle lacks pg_background)" if variant else "")
                )
            if one in picked:
                raise RehearsalError(f"--from-version names {one} twice")
            picked.append(one)
        return picked
    ckey = _vkey(candidate)
    if ckey is None:
        raise RehearsalError(
            f"candidate version {candidate!r} is not a final release version"
        )
    below = sorted((v for v, k in finals.items() if k < ckey), key=lambda v: finals[v])
    if not below:
        raise RehearsalError(
            f"no published conexus version below {candidate}: nothing to upgrade from"
        )
    out = [below[-1]]
    old = _vkey(OLD_BUNDLE_VERSION)
    if old is not None and old < ckey and OLD_BUNDLE_VERSION in published:
        # nexus-f3yqd.2.23: an install first set up before pg_background shipped in the bundle (see
        # OLD_BUNDLE_VERSION). PyPI lists it; a published list that does not (a test's) has no such start.
        for start in (OLD_BUNDLE_VERSION, f"{OLD_BUNDLE_VERSION}+{ENGINE_FIRST}"):
            if start not in out:
                out.append(start)
    return out


def fetch_published_versions(timeout: float = 30.0) -> list[str]:
    try:
        with urllib.request.urlopen(
            "https://pypi.org/pypi/conexus/json", timeout=timeout
        ) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001 - any failure here is "cannot start", never a skip
        raise RehearsalError(
            f"could not read the published conexus versions from PyPI: {exc}"
        ) from exc
    return [
        v
        for v, files in data.get("releases", {}).items()
        if files and not any(f.get("yanked") for f in files)
    ]


# --- the install's own PG: credentials, bundled psql, counters --------------------------------


class ProbeError(Exception):
    """The install's PG could not be queried (no credentials, no psql, a SQL error, a timeout)."""


def parse_credentials(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


_PG_DOWN = (
    "could not connect",
    "Connection refused",
    "starting up",
    "shutting down",
    "server closed the connection",
    "terminating connection",
)


class PgProbe:
    """Queries of the install's PG through its own bundled psql and ``pg_credentials``.

    The password travels in PGPASSWORD, never on a command line, and no message built here repeats
    it. A cluster that is not accepting connections is ``None`` (the caller retries); anything else
    that fails is a ProbeError.
    """

    def __init__(self, config_dir: Path, *, timeout: float = 30.0) -> None:
        self.config_dir = Path(config_dir)
        self.timeout = timeout

    def _creds(self) -> dict[str, str]:
        path = self.config_dir / "pg_credentials"
        try:
            return parse_credentials(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ProbeError(f"cannot read {path} (pg_credentials): {exc}") from exc

    def sql(self, query: str) -> list[list[str]] | None:
        c = self._creds()
        bundle = self.config_dir / "pg-bundle" / "bundle"
        try:
            port, url = c["PG_PORT"], c["NX_DB_URL"]
        except KeyError as exc:
            raise ProbeError(f"pg_credentials has no {exc.args[0]}") from exc
        # The cluster superuser where the install recorded its password; installs that predate
        # PG_SUPERUSER_PASS record only the schema owner, which owns every nexus table.
        if "PG_SUPERUSER_PASS" in c:
            user, password = getpass.getuser(), c["PG_SUPERUSER_PASS"]
        else:
            try:
                user, password = c["NX_DB_ADMIN_USER"], c["NX_DB_ADMIN_PASS"]
            except KeyError as exc:
                raise ProbeError(f"pg_credentials has no {exc.args[0]}") from exc
        env = {
            "PATH": "/usr/bin:/bin",
            "LD_LIBRARY_PATH": f"{bundle / 'lib'}:{os.environ.get('LD_LIBRARY_PATH', '')}".rstrip(
                ":"
            ),
            "PGPASSWORD": password,
            "PGCONNECT_TIMEOUT": "3",
        }
        dbname = url.rsplit("/", 1)[-1].split("?", 1)[0]
        argv = [
            str(bundle / "bin" / "psql"),
            "-XAtq",
            "-F",
            "\t",
            "-h",
            "127.0.0.1",
            "-p",
            port,
            "-U",
            user,
            "-d",
            dbname,
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            query,
        ]
        try:
            r = subprocess.run(
                argv, env=env, capture_output=True, text=True, timeout=self.timeout
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProbeError(f"psql did not run: {type(exc).__name__}: {exc}") from exc
        if r.returncode != 0:
            err = r.stderr.replace(password, "***") if password else r.stderr
            if any(t in err for t in _PG_DOWN):
                return None
            raise ProbeError(f"psql failed: {err.strip()[:400]}")
        return [line.split("\t") for line in r.stdout.splitlines() if line]


ROWS_SQL = "select count(*)::bigint from nexus.chunks"


def count_rows(
    sql: SqlFn,
    *,
    bound_s: float = PROBE_SNAPSHOT_BOUND_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """The store's chunk rows, retried while PG is down (an upgrade can restart it); loud at the bound."""
    deadline = clock() + bound_s
    while True:
        rows = sql(ROWS_SQL)
        if rows is not None:
            return int(rows[0][0])
        if clock() >= deadline:
            raise ProbeError(f"PG did not accept connections within {bound_s:g}s")
        sleep(0.5)


def lsn_bytes(lsn: str) -> int:
    hi, lo = lsn.split("/")
    return (int(hi, 16) << 32) + int(lo, 16)


@dataclasses.dataclass(frozen=True)
class PgCounters:
    lsn: int  # pg_current_wal_lsn() as a byte position: the figure that cannot be reset
    wal_bytes: int | None  # pg_stat_wal.wal_bytes
    io_write_bytes: int | None  # pg_stat_io, summed over every backend and context
    io_extend_bytes: int | None


_IO_SQL_BYTES = "select coalesce(sum(write_bytes),0)::bigint, coalesce(sum(extend_bytes),0)::bigint from pg_stat_io"
_IO_SQL_OPS = (
    "select coalesce(sum(writes*op_bytes),0)::bigint, coalesce(sum(extends*op_bytes),0)::bigint "
    "from pg_stat_io"
)
SqlFn = Callable[[str], "list[list[str]] | None"]


def read_counters(sql: SqlFn) -> PgCounters | None:
    """One reading, or None while PG is not accepting connections. The LSN must read; the stat
    views are best-effort (older PG, a stat that is not there) and come back None."""
    rows = sql("select pg_current_wal_lsn()::text")
    if rows is None:
        return None
    lsn = lsn_bytes(rows[0][0])
    wal: int | None = None
    try:
        w = sql("select wal_bytes::bigint from pg_stat_wal")
        wal = int(w[0][0]) if w else None
    except (ProbeError, ValueError, IndexError):
        pass
    io_w = io_e = None
    for q in (
        _IO_SQL_BYTES,
        _IO_SQL_OPS,
    ):  # PG18 has write_bytes; PG16-17 have op_bytes
        try:
            io = sql(q)
            if io:
                io_w, io_e = int(io[0][0]), int(io[0][1])
                break
        except (ProbeError, ValueError, IndexError):
            continue
    return PgCounters(lsn, wal, io_w, io_e)


def take_counters(
    sql: SqlFn,
    *,
    bound_s: float = PROBE_SNAPSHOT_BOUND_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> PgCounters:
    """A reading, retried while PG is down (an upgrade can restart it); loud at the bound."""
    deadline = clock() + bound_s
    while True:
        got = read_counters(sql)
        if got is not None:
            return got
        if clock() >= deadline:
            raise ProbeError(f"PG did not accept connections within {bound_s:g}s")
        sleep(0.5)


def write_rate(
    before: PgCounters,
    after: PgCounters,
    wall_s: float,
    store_bytes: int | None = None,
) -> dict:
    """What PG wrote between two readings. The LSN is the figure; the stat counters reset on a
    crash, so one that went backwards is dropped (None) rather than reported negative."""
    wal = after.lsn - before.lsn
    if wal < 0:
        raise ProbeError(
            f"the WAL position went backwards ({before.lsn} to {after.lsn}): not the same cluster"
        )

    def delta(a: int | None, b: int | None) -> int | None:
        if a is None or b is None or b < a:
            return None
        return b - a

    mb_per_s = (wal / MB) / wall_s if wall_s > 0 else None
    return {
        "wal_bytes": wal,
        "wal_mb": round(wal / MB, 1),
        "seconds": round(wall_s, 1),
        "mb_per_s": None if mb_per_s is None else round(mb_per_s, 2),
        "pg_stat_wal_bytes": delta(before.wal_bytes, after.wal_bytes),
        "io_write_bytes": delta(before.io_write_bytes, after.io_write_bytes),
        "io_extend_bytes": delta(before.io_extend_bytes, after.io_extend_bytes),
        "store_bytes": store_bytes,
        "wal_per_store_byte": round(wal / store_bytes, 4) if store_bytes else None,
        "seconds_per_gb_of_wal": round(1024 / mb_per_s, 1) if mb_per_s else None,
    }


# --- the PCI keep check ------------------------------------------------------------------------


def is_pre_pci(version: str) -> bool:
    version = split_start(version)[0]
    key, first = _vkey(version), _vkey(PCI_FIRST_VERSION)
    return key is not None and first is not None and key < first


def start_kind(version: str) -> str:
    """Which ``UPGRADE_CEILINGS_S`` entry a start uses: the pre-PCI release, the 7.x line, or any
    newer start (the newest published version below the candidate)."""
    version = split_start(version)[0]
    if is_pre_pci(version):
        return "pre-pci"
    key = _vkey(version)
    if key is not None and key[0][0] == 7:
        return "last-7x"
    return "newest-below"


def upgrade_ceiling_for(
    version: str,
    table: dict[str, float | None] | None = None,
    override: float | None = None,
) -> float | None:
    """The ``nx upgrade`` ceiling for a start; ``None`` is PENDING. ``override`` is --upgrade-ceiling."""
    if override is not None:
        return override
    return (UPGRADE_CEILINGS_S if table is None else table)[start_kind(version)]


_SUMMARY_DURATION_RE = re.compile(r"^\s*(?:(\d+) h (\d+) m|(\d+) m (\d+) s|(\d+(?:\.\d+)?) s)\s*(?:\(failed\))?\s*$")


#: How far the step summary's duration can read under the true time (``progress.step_report.format_duration``): a tenth of a second
#: under a minute, the second to the hour, and from an hour up the seconds are dropped after rounding to the second, so up to 59.5 s.
_ROUNDING_S = {"plain": 0.05, "minutes": 0.5, "hours": 60.0}
_SUMMARY_ROW_RE = re.compile(
    r"^\s*\d+\.\s+(?P<what>.+?)\s{2,}(?P<dur>\d+ h \d+ m|\d+ m \d+ s|\d+(?:\.\d+)? s)\s*(?:\(failed\))?\s*$"
)


def _duration_reading(text: str) -> tuple[float, float] | None:
    """A summary duration (``12.0 s``, ``1 m 05 s``, ``1 h 02 m``) as (seconds, the rounding it carries), or ``None``."""
    d = _SUMMARY_DURATION_RE.match(text)
    if d is None:
        return None
    hours, minutes, m2, s2, plain = d.groups()
    if hours is not None:
        return int(hours) * 3600.0 + int(minutes) * 60.0, _ROUNDING_S["hours"]
    if m2 is not None:
        return int(m2) * 60.0 + int(s2), _ROUNDING_S["minutes"]
    return float(plain), _ROUNDING_S["plain"]


def rung_reading(upgrade_text: str) -> tuple[float, float] | None:
    """The rung step's time from ``nx upgrade``'s summary row (``  3. <what>  3 m 15 s``), as (seconds, the rounding the form carries);
    ``None`` when no row names it."""
    for line in strip_ansi(upgrade_text).splitlines():
        m = re.match(r"^\s*\d+\.\s+" + re.escape(PRE_PCI_RUNG_STEP) + r"(?=\s)(.*)$", line)
        if m is None:
            continue
        if (read := _duration_reading(m.group(1))) is not None:
            return read
    return None


def rung_seconds(upgrade_text: str) -> float | None:
    """The seconds ``nx upgrade`` spent in the rung step, read from its summary row (``step_report.format_duration``: ``12.0 s``,
    ``1 m 05 s``, ``1 h 02 m``). ``None`` when no row names it."""
    read = rung_reading(upgrade_text)
    return None if read is None else read[0]


def step_rows(upgrade_text: str) -> dict[str, float]:
    """Every row of ``nx upgrade``'s step summary, step title to seconds (a title seen twice adds up). Empty when there is no summary."""
    rows: dict[str, float] = {}
    for line in strip_ansi(upgrade_text).splitlines():
        m = _SUMMARY_ROW_RE.match(line)
        read = None if m is None else _duration_reading(m.group("dur"))
        if m is not None and read is not None:
            rows[m.group("what")] = rows.get(m.group("what"), 0.0) + read[0]
    return rows


_DATA_MOVE_PHASE_RE = re.compile(r"^data-move phase (?P<name>.+): (?P<secs>\d+\.\d)s$")
_DATA_MOVE_TOTAL_RE = re.compile(r"^data-move wait total: (\d+\.\d)s$")
#: The split's own rounding: each line and the total are to a tenth, so N phases sum to within 0.05 * (N + 1) s of the total. A gap
#: over that, or over this floor when N is small, is a split that does not add up (lines missing, or from another wait).
DATA_MOVE_SPLIT_TOLERANCE_S: float = 1.0


def _wait_lines(upgrade_text: str) -> list[str]:
    return [ln.strip() for ln in strip_ansi(upgrade_text).splitlines() if ln.strip().startswith("data-move ")]


def data_move_wait_opened(upgrade_text: str) -> bool:
    """Whether the data-move wait opened (printed its opening line): it then owes a ``data-move wait total`` line."""
    return DATA_MOVE_WAIT_OPENING in strip_ansi(upgrade_text)


def data_move_wait_seconds(upgrade_text: str) -> float | None:
    """The seconds ``nx upgrade``'s data-move wait took, from its ``data-move wait total: N.Ns`` line (nexus-zzbtl). The wait runs inside
    the ladder step, so this is the part of that step the rung scan did not spend. ``None`` when no total line was printed: the wait
    had nothing to wait for, or it opened and its total is missing (:func:`data_move_wait_opened` tells which)."""
    found = [m.group(1) for ln in _wait_lines(upgrade_text) if (m := _DATA_MOVE_TOTAL_RE.match(ln))]
    return float(found[-1]) if found else None


def data_move_phases(upgrade_text: str) -> dict[str, float]:
    """The wait's ``data-move phase <name>: N.Ns`` lines, by phase name, in print order (a name printed twice adds up); empty when it
    printed none. The name is everything between ``phase `` and the last ``: N.Ns``, so a name with spaces or colons is kept."""
    out: dict[str, float] = {}
    for ln in _wait_lines(upgrade_text):
        if (m := _DATA_MOVE_PHASE_RE.match(ln)) is not None:
            out[m.group("name")] = round(out.get(m.group("name"), 0.0) + float(m.group("secs")), 1)
    return out


def data_move_split_check(upgrade_text: str) -> dict | None:
    """The split read back against its own total: ``{phases_sum_s, total_s, mismatch, unparsed}``, or ``None`` when the wait printed
    neither phases nor a total. ``mismatch`` is true when the phases do not add up to the total within
    :data:`DATA_MOVE_SPLIT_TOLERANCE_S`, when a ``data-move phase`` line has the wrong shape (listed in ``unparsed``, never dropped), or
    when one of the two halves is missing. Record only: it fails nothing."""
    phases = data_move_phases(upgrade_text)
    total = data_move_wait_seconds(upgrade_text)
    unparsed = [
        ln for ln in _wait_lines(upgrade_text)
        if ln.startswith("data-move phase") and _DATA_MOVE_PHASE_RE.match(ln) is None
    ]
    if not phases and total is None and not unparsed:
        return None
    total_sum = round(sum(phases.values()), 1)
    mismatch = bool(unparsed) or total is None or not phases or abs(total_sum - total) > max(DATA_MOVE_SPLIT_TOLERANCE_S, 0.05 * (len(phases) + 1))
    return {"phases_sum_s": total_sum, "total_s": total, "mismatch": mismatch, "unparsed": unparsed}


def pre_pci_rung_report(from_version: str, upgrade_text: str, *, upgrade_ok: bool) -> dict | None:
    """The pre-PCI rung's reading for the verdict, in report mode: ``{step, seconds, step_seconds, data_move_wait_s, reason, ceiling_s,
    state}`` with ``state`` ``within`` or ``over`` the ceiling, or ``unreadable`` (``seconds`` is then ``None`` and ``reason`` says why).
    ``None`` for any other start and for a failed ``nx upgrade`` (a failure already). Never a finding.

    ``nx upgrade`` runs its data-move wait inside the ladder step (nexus-zzbtl), so the step's printed time is the wait plus the rung
    scan. ``seconds`` is the step less the wait's own ``data-move wait total`` line, which is the rung scan alone, the thing the
    nexus-mjmjl regression slowed; ``step_seconds`` and ``data_move_wait_s`` keep both figures (``data_move_wait_s`` is ``None`` when the
    wait printed no total). The step is printed rounded (a tenth of a second, the second, or the minute from an hour up), so a wait
    longer than the step by no more than that rounding clamps to zero. Anything beyond it is not a rung scan of zero: the wait ran
    outside the step, or the lines are not this step's, so the reading is ``unreadable``. So is a wait that opened and printed no
    total (a wait cut short): its length is unknown, and treating it as zero would read the whole step as the scan."""
    if start_kind(from_version) != "pre-pci" or not upgrade_ok:
        return None
    read = rung_reading(upgrade_text)
    step_seconds = None if read is None else read[0]
    wait_s = data_move_wait_seconds(upgrade_text)
    seconds: float | None = None
    reason: str | None = None
    if read is None:
        reason = "no summary row names the step"
    elif wait_s is None and data_move_wait_opened(upgrade_text):
        reason = "the data-move wait opened and printed no `data-move wait total` line, so how much of the step it took is unknown"
    elif wait_s is not None and wait_s - read[0] > read[1] + 0.05:
        reason = (
            f"the data-move wait total ({wait_s:g} s) is longer than the ladder step ({read[0]:g} s, rounded to {read[1]:g} s), "
            "so it did not run inside this step"
        )
    else:
        seconds = max(0.0, read[0] - (wait_s or 0.0))
    state = (
        "unreadable"
        if seconds is None
        else ("over" if seconds > PRE_PCI_RUNG_CEILING_S else "within")
    )
    return {
        "step": PRE_PCI_RUNG_STEP,
        "seconds": seconds,
        "step_seconds": step_seconds,
        "data_move_wait_s": wait_s,
        "reason": reason,
        "ceiling_s": PRE_PCI_RUNG_CEILING_S,
        "state": state,
    }


def format_pre_pci_rung(rung: dict) -> str:
    """The table line for the rung reading (report only: it judges nothing)."""
    c = f"{rung['ceiling_s']:g} s"
    if rung["state"] == "unreadable":
        why = rung.get("reason")
        if why and why != "no summary row names the step":
            return f"pre-PCI rung (report only): not readable ({why}), so its time is unproven"
        return "pre-PCI rung (report only): not readable from nx upgrade's summary, so its time is unproven"
    word = "OVER" if rung["state"] == "over" else "within"
    line = f"pre-PCI rung (report only): {rung['seconds']:g} s, {word} the {c} ceiling"
    if rung.get("data_move_wait_s"):
        line += f" (the ladder step took {rung['step_seconds']:g} s, less the {rung['data_move_wait_s']:g} s data-move wait inside it)"
    return line


def pci_check_enabled(flag: bool | None, version: str, *, standin: bool) -> bool:
    """On by default for a pre-PCI start (not with the stand-in prepare, whose store is too small to
    build any pci_ index); an explicit flag decides otherwise."""
    if flag is not None:
        return flag
    return is_pre_pci(version) and not standin


def prepare_template_for(version: str, prepare_cmd: str, *, standin: bool) -> str:
    """The default real prepare, for a pre-PCI start, asks for N large collections and does not wait
    for per-collection indexes its engine cannot build. An explicit --prepare-cmd is left alone."""
    if not standin and prepare_cmd == REAL_PREPARE_CMD and is_pre_pci(split_start(version)[0]):
        return PRE_PCI_PREPARE_CMD
    return prepare_cmd


def expected_pci_indexes(prepare: dict) -> int:
    cols = prepare.get("collections") or {}
    return sum(1 for v in cols.values() if int(v) >= PCI_BUILD_MIN_ROWS)


@dataclasses.dataclass(frozen=True)
class PciObs:
    t: float
    index: str
    pid: int
    phase: str
    blocks_done: int
    blocks_total: int
    tuples_done: int
    tuples_total: int

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "pid": self.pid,
            "phase": self.phase,
            "blocks_done": self.blocks_done,
            "blocks_total": self.blocks_total,
            "tuples_done": self.tuples_done,
            "tuples_total": self.tuples_total,
            "t_s": round(self.t, 1),
        }


PROGRESS_SQL = (
    "select index_relid::regclass::text, pid, phase, blocks_done, blocks_total, tuples_done, "
    "tuples_total from pg_stat_progress_create_index"
)
#: The third column says whether the index is id-keyed: its predicate is ``(collection_id = '<id>'::bigint)``; a name-keyed
#: index's is ``(collection = '<name>'::text)`` (``PciCatalog.COLLECTION_ID_PREDICATE``).
VALIDITY_SQL = (
    "select c.relname, i.indisvalid, "
    "coalesce(pg_get_expr(i.indpred, i.indrelid) like '(collection\\_id = %' escape '\\', false) "
    "from pg_index i join pg_class c on c.oid = i.indexrelid "
    "where c.relname like 'pci\\_%' escape '\\'"
)


def parse_progress(rows: Sequence[Sequence[str]], t: float) -> list[PciObs]:
    out: list[PciObs] = []
    for r in rows:
        m = PCI_INDEX_RE.match(r[0])
        if m:
            out.append(
                PciObs(t, m.group(1), int(r[1]), r[2], *(int(x or 0) for x in r[3:7]))
            )
    return out


def parse_validity(rows: Sequence[Sequence[str]]) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for row in rows:
        m = PCI_INDEX_RE.match(row[0])
        if m:
            out[m.group(1)] = row[1] == "t"
    return out


def parse_id_keyed(rows: Sequence[Sequence[str]]) -> set[str]:
    """The ``pci_`` indexes whose predicate is on ``collection_id`` (third column of ``VALIDITY_SQL``). A row without
    the column is an error, never "name-keyed": the key-aware judgement must not pass on a read that cannot tell."""
    out: set[str] = set()
    for row in rows:
        m = PCI_INDEX_RE.match(row[0])
        if m and len(row) > 2 and row[2] == "t":
            out.add(m.group(1))
        elif m and len(row) <= 2:
            raise ValueError(f"validity row for {row[0]} has no key column")
    return out


class PciWatcher:
    """Polls pg_stat_progress_create_index for pci_ builds and keeps every sighting: the pid history
    that tells a kept build from a rebuilt one. ``poll_once`` is the unit; ``start`` runs it on a
    thread every ``poll_s`` until ``stop``."""

    def __init__(
        self,
        sql: SqlFn,
        *,
        poll_s: float = PCI_POLL_S,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._sql, self._poll_s, self._clock = sql, poll_s, clock
        self._t0 = clock()
        self._wall0 = wall()   # the UTC epoch at ``now() == 0``: how a sighting is tied to an engine-log stamp
        self._lock = threading.Lock()
        self._history: list[PciObs] = []
        self._latest: list[PciObs] = []
        self.errors = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def now(self) -> float:
        return self._clock() - self._t0

    def wall_at(self, t: float) -> float:
        """UTC epoch seconds of watcher time ``t``."""
        return self._wall0 + t

    def poll_once(self) -> list[PciObs]:
        try:
            rows = self._sql(PROGRESS_SQL)
        except ProbeError:
            with self._lock:
                self.errors += 1
                self._latest = []
            return []
        obs = parse_progress(rows or [], self.now()) if rows is not None else []
        with self._lock:
            self._latest = obs
            self._history.extend(obs)
        return obs

    def latest(self) -> list[PciObs]:
        with self._lock:
            return list(self._latest)

    def history(self) -> list[PciObs]:
        with self._lock:
            return list(self._history)

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.is_set():
                self.poll_once()
                self._stop.wait(self._poll_s)

        self._thread = threading.Thread(target=loop, name="pci-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)


@dataclasses.dataclass
class RestartOutcome:
    """What the restart did: ``error`` is None when the engine stopped and started; ``steps`` carries
    each command's own status, exit code, wall time and output tail."""

    error: str | None
    steps: list[dict] = dataclasses.field(default_factory=list)
    #: The watcher clock when the stop step finished (before the start began); ``None`` when it was not recorded.
    stopped_s: float | None = None


@dataclasses.dataclass
class RestartRecord:
    """The restart the trigger made: what was in flight at the first sighting, when (watcher clock and
    trigger clock), whether nx upgrade was still running at the start and at the end, the engine-log
    marks taken before the stop, and the restart's own outcome."""

    in_flight: list[PciObs]
    t_s: float
    at_clock: float
    upgrade_running_at_start: bool
    marks: dict
    outcome: RestartOutcome | None = None
    restarted_s: float | None = None
    done_clock: float | None = None
    upgrade_running_after: bool | None = None


class PciRestartTrigger:
    """The second shell. The watcher polls from before nx upgrade; the first time it shows a pci_
    build in flight while nx upgrade is still running, this restarts the engine the way a user would
    (``restart`` runs nx daemon service stop, then start) and records what was in flight and what the
    restart printed. It fires once. ``poll_once`` is the unit (True when finished: fired, or nx
    upgrade ended with nothing in flight); ``start`` runs it on a thread."""

    def __init__(
        self,
        watcher: PciWatcher,
        restart: Callable[[], RestartOutcome],
        upgrade_running: Callable[[], bool],
        engine_log: EngineLog,
        *,
        poll_s: float = PCI_TRIGGER_POLL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._watcher, self._restart, self._running = watcher, restart, upgrade_running
        self._log, self._poll_s, self._clock = engine_log, poll_s, clock
        self.record: RestartRecord | None = None
        self.finished = False
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    def poll_once(self) -> bool:
        if self.finished:
            return True
        if not self._running():
            self.finished = (
                True  # nx upgrade is over; a later sighting is not "during" it
            )
            return True
        obs = self._watcher.latest()
        if not obs:
            return False
        rec = RestartRecord(
            in_flight=obs,
            t_s=self._watcher.now(),
            at_clock=self._clock(),
            upgrade_running_at_start=True,
            marks=self._log.mark(),
        )
        self.record = rec
        try:
            rec.outcome = self._restart()
        except (
            OSError,
            RehearsalError,
        ) as exc:  # the restart itself broke: evidence, not a crash
            rec.outcome = RestartOutcome(
                f"the restart raised {type(exc).__name__}: {exc}"
            )
        rec.restarted_s = self._watcher.now()
        rec.done_clock = self._clock()
        rec.upgrade_running_after = self._running()
        self.finished = True
        return True

    def start(self) -> None:
        def loop() -> None:
            while not self._cancel.is_set() and not self.poll_once():
                self._cancel.wait(self._poll_s)

        self._thread = threading.Thread(target=loop, name="pci-restart", daemon=True)
        self._thread.start()

    def join(self, timeout: float) -> bool:
        """Wait for the thread; False when a restart is still under way at the timeout."""
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            return not self._thread.is_alive()
        return True

    def cancel(self) -> None:
        self._cancel.set()


class EngineLog:
    """The engine's child log (both stems), read from a mark. A restart can rotate the file at open:
    a file now smaller than its mark is the new one (read whole) and its ``.1`` the old one (read from
    the mark), so a line written during the stop is not lost."""

    def __init__(self, config_dir: Path) -> None:
        self._dir = Path(config_dir) / "logs"

    def mark(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for stem in ENGINE_LOG_STEMS:
            try:
                out[stem] = (self._dir / f"{stem}.log").stat().st_size
            except OSError:
                pass
        return out

    def _read(
        self, path: Path, offset: int, lines: list[str], files: list[str]
    ) -> bool:
        try:
            with path.open("rb") as f:
                f.seek(offset)
                lines.extend(raw.decode("utf-8", "replace") for raw in f)
        except OSError:
            return False
        files.append(path.name)
        return True

    def all_lines(self) -> list[str]:
        """Every line both stems still hold: the rotated ``.1`` file, then the current one. The judge of a name-keyed
        index needs the line its build began on, which the pre-restart engine wrote (read from no mark)."""
        lines: list[str] = []
        for stem in ENGINE_LOG_STEMS:
            path = self._dir / f"{stem}.log"
            self._read(Path(f"{path}.1"), 0, lines, [])
            self._read(path, 0, lines, [])
        return lines

    def lines_since(self, marks: dict[str, int]) -> tuple[list[str], list[str]]:
        lines: list[str] = []
        files: list[str] = []
        for stem in ENGINE_LOG_STEMS:
            path = self._dir / f"{stem}.log"
            off = marks.get(stem, 0)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if (
                size < off
            ):  # rotated at open: the old file's remainder, then the new file
                self._read(Path(f"{path}.1"), off, lines, files)
                off = 0
            self._read(path, off, lines, files)
        return lines, files


@dataclasses.dataclass
class PciReport:
    passed: bool
    findings: list[str]
    evidence: dict
    wall_s: float


def _find_events(lines: Sequence[str], needles: tuple[str, ...]) -> list[str]:
    return [ln.strip()[:300] for ln in lines if all(n in ln for n in needles)]


EVENT_INDEX_RETIRED: tuple[str, ...] = ("event=pci_index_dropped", "reason=replaced_by_id")


def retired_indexes(lines: Sequence[str]) -> set[str]:
    """Name-keyed indexes the engine log says the gate-3 retire dropped (``REPLACED_BY_ID``)."""
    out: set[str] = set()
    for ln in lines:
        if all(n in ln for n in EVENT_INDEX_RETIRED):
            out.update(_INDEX_FIELD_RE.findall(ln))
    return out


EVENT_BUILD_START: str = "event=pci_build_start"
_BY_ID_RE = re.compile(r"\bby_id=(true|false)\b")
_GATE2_RE = re.compile(r"\bgate2=(true|false)\b")


def name_build_starts(lines: Sequence[str]) -> dict[str, list[bool | None]]:
    """For each name-keyed index, the ``gate2`` value of every ``event=pci_build_start`` line naming it: True when gate 2
    held when the build began (the engine reads it just before the statement goes out), False when it did not, None
    when the line has no ``gate2`` field. An id-keyed build (``by_id=true``) is not listed."""
    out: dict[str, list[bool | None]] = {}
    for ln in lines:
        if EVENT_BUILD_START not in ln:
            continue
        idx = _INDEX_FIELD_RE.search(ln)
        by_id = _BY_ID_RE.search(ln)
        if idx is None or by_id is None or by_id.group(1) == "true":
            continue
        g = _GATE2_RE.search(ln)
        out.setdefault(idx.group(1), []).append(None if g is None else g.group(1) == "true")
    return out


def adopted_indexes(lines: Sequence[str]) -> set[str]:
    """Indexes the engine log says it adopted (a build kept through the restart)."""
    out: set[str] = set()
    for ln in lines:
        if all(n in ln for n in EVENT_INDEX_ADOPTED):
            out.update(_INDEX_FIELD_RE.findall(ln))
    return out


#: The engine's line for builders ended by a data move's completion (``PciBuilders.terminateOrThrow``, from
#: ``VerifyingFinisher``): ``event=pci_builders_terminated count=<n> reason=data_move_on_complete move=<label>``.
EVENT_BUILDERS_TERMINATED: str = "event=pci_builders_terminated"
DATA_MOVE_TERMINATION_REASON: str = "reason=data_move_on_complete"
_TERMINATED_COUNT_RE = re.compile(r"\bcount=(\d+)\b")
_TERMINATED_MOVE_RE = re.compile(r"\bmove=(\S+)")
_RERUN_SUFFIX_RE = re.compile(r"-rerun-[0-9]+$")
#: The moves whose first run's completion locks no chunk leaf, so it must end no build: the four foreign-key-table stamp and
#: validation moves (``ChunkFamily.FK_TABLE_NO_CONFLICT_LABELS``) and the three P4.1 id NOT NULL moves
#: (``ChunkFamily.ID_NOT_NULL_LABELS``), each of which only validates a constraint of its own table. Matched by exact label: a
#: ``-rerun-N`` registers after gate 2, when an id-unique build can be running on that table, and ends builders by the engine's rule.
NO_CONFLICT_MOVES: frozenset[str] = frozenset(
    {
        "rdr229-stamp-catalog_document_chunks",
        "rdr229-stamp-topic_assignments",
        "rdr229-stamp-chunk_orphaned_at",
        "rdr229-fkvalidate-topic_assignments",
        "rdr229-p41-idnn-chunk_orphaned_at",
        "rdr229-p41-idnn-catalog_document_chunks",
        "rdr229-p41-idnn-topic_assignments",
    }
)
#: The one move family whose completion reaches every chunk leaf and so legitimately ends the builders: it validates on
#: ``nexus.chunks``. A ``-rerun-N`` of it is the same move.
LEGIT_KILL_MOVE: str = "rdr229-stamp-chunks"
#: A kill is tied to a build by time within this slack: the watcher stamps a sighting after its query returns, the engine
#: stamps the kill as it logs it, and both read one host's clock.
PCI_KILL_TIE_TOLERANCE_S: float = 1.0
#: How long after an index's last sighting under its old pid a kill may fall and still have ended it: the build leaves
#: ``pg_stat_progress_create_index`` as it ends, so the watcher misses it within two polls, plus the tolerance. A slower
#: watcher (a gap, a slow query) puts the kill outside the window and the build stays unexplained: the check fails closed.
PCI_KILL_AFTER_LAST_SIGHTING_S: float = 2 * PCI_POLL_S + PCI_KILL_TIE_TOLERANCE_S
_LOG_STAMP_RE = re.compile(r"^\s*(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d):(\d\d)(?:[,.](\d{1,3}))?")


def log_epoch(line: str) -> float | None:
    """UTC epoch seconds of the engine-log stamp a line starts with (``%d{ISO8601, UTC}``: ``2026-12-17 22:34:58,559``), or None
    when it has none."""
    m = _LOG_STAMP_RE.match(line)
    if m is None:
        return None
    y, mo, d, h, mi, s = (int(g) for g in m.groups()[:6])
    ms = m.group(7)
    return float(calendar.timegm((y, mo, d, h, mi, s))) + (int(ms.ljust(3, "0")) / 1000.0 if ms else 0.0)


@dataclasses.dataclass(frozen=True)
class DataMoveKill:
    """One ``pci_builders_terminated`` line that ended at least one builder, the data move that did it, and when (UTC epoch
    seconds from the line's stamp; None when it has none)."""

    move: str
    count: int
    line: str
    ts: float | None = None

    @property
    def no_conflict(self) -> bool:
        """True when the move is one whose completion conflicts with no build: ending builders for it is the bug."""
        return self.move in NO_CONFLICT_MOVES

    @property
    def legit(self) -> bool:
        """True for ``rdr229-stamp-chunks`` and its ``-rerun-N``: it reaches the leaves, so ending the builders is its rule."""
        return _RERUN_SUFFIX_RE.sub("", self.move, count=1) == LEGIT_KILL_MOVE


def data_move_terminations(lines: Sequence[str]) -> list[DataMoveKill]:
    """Every ``pci_builders_terminated ... reason=data_move_on_complete move=<label>`` line with ``count`` above 0.
    A count of 0 ended nothing; another reason (the boot's) is not a data move's."""
    out: list[DataMoveKill] = []
    for ln in lines:
        if EVENT_BUILDERS_TERMINATED not in ln or DATA_MOVE_TERMINATION_REASON not in ln:
            continue
        n = _TERMINATED_COUNT_RE.search(ln)
        mv = _TERMINATED_MOVE_RE.search(ln)
        if n is None or mv is None or int(n.group(1)) == 0:
            continue
        out.append(DataMoveKill(mv.group(1), int(n.group(1)), ln.strip()[:300], log_epoch(ln)))
    return out


def builders_kept(lines: Sequence[str]) -> bool:
    """True when the boot kept at least one builder: a ``pci_builders_kept`` line whose parsed ``count`` is above 0. A line
    with no count, or ``count=0`` (``SchemaMigrator`` logs it when there was nothing to keep), kept nothing."""
    for ln in lines:
        if all(n in ln for n in EVENT_BUILDERS_KEPT):
            n = _TERMINATED_COUNT_RE.search(ln)
            if n is not None and int(n.group(1)) > 0:
                return True
    return False


def failed_build_drops(lines: Sequence[str]) -> dict[str, list[float | None]]:
    """For each index the engine log says it dropped as ``failed_build`` (an INVALID index no build is making), the stamp
    of each such line (None when a line has none)."""
    out: dict[str, list[float | None]] = {}
    for ln in lines:
        if all(n in ln for n in PCI_FAILURE_EVENTS["pci_index_dropped"]):
            for idx in _INDEX_FIELD_RE.findall(ln):
                out.setdefault(idx, []).append(log_epoch(ln))
    return out


@dataclasses.dataclass
class KillTies:
    """What ``in_flight_kills`` tied: index to the kills that ended it, split by what the move may do (``blamed``,
    ``legit``), and for each legit index the watcher-log time span of its death (``windows``, UTC epoch seconds)."""

    blamed: dict[str, list[DataMoveKill]]
    legit: dict[str, list[DataMoveKill]]
    windows: dict[str, tuple[float, float]]


def in_flight_kills(
    in_flight: Sequence[PciObs],
    adopted: AbstractSet[str],
    kills: Sequence[DataMoveKill],
    kept: bool,
    *,
    history: Sequence[PciObs] = (),
    present: AbstractSet[str] = frozenset(),
    drops: Mapping[str, Sequence[float | None]] | None = None,
    wall_of: Callable[[float], float] | None = None,
) -> KillTies:
    """Which in-flight indexes a data move ended. Needs positive evidence, never mere absence: the boot kept builders
    (``kept``: a ``pci_builders_kept`` line with count above 0), the index was never adopted, and a data move's completion
    ended builders after the restart AND the kill is tied to this index's death by time. The termination line names no
    index, so the tie is the clock: the engine logs UTC and ``wall_of`` maps a watcher time to it. A build the kill ended
    leaves the progress view at the kill, so the kill must fall at ``PCI_KILL_TIE_TOLERANCE_S`` before the index's last
    sighting under its old pid at the earliest and ``PCI_KILL_AFTER_LAST_SIGHTING_S`` after it at the latest (two polls
    and the tolerance: a watcher gap makes the kill fall outside, and the index stays unexplained). Within that window
    the kill must also fit the index's fate: it falls no later than the new pid's first sighting when the index was
    rebuilt, or, when the index is absent at the end, a ``failed_build`` drop line of the engine's follows at or after it
    (``present`` holds the indexes in pg_index at the end). An index still present under its original pid is never tied:
    nothing ended it. A kill with no stamp, or with no ``wall_of``, ties to nothing. Each kill excuses at most its
    ``count`` indexes, the ones whose last sighting is nearest the kill first, and an index is excused by one kill only
    (kills are assigned in time order, every kill taking its indexes, whatever its label). Of the kills that took an
    index: a move whose completion conflicts with no build did it (``blamed``: a product bug), or ``rdr229-stamp-chunks``
    (or its re-run) did (``legit``: it reaches the leaves, so ending the builders is its rule). A kill by any other
    label explains nothing. ``windows`` gives, for each legit index, the span of watcher-log time its death covers (the
    last old sighting less the tolerance, to the new pid's first sighting or the drop line, plus the tolerance): the
    judge excuses that index's failure events inside it and no others."""
    ties = KillTies({}, {}, {})
    if not kills or not kept or wall_of is None:
        return ties
    tol = PCI_KILL_TIE_TOLERANCE_S
    taken: set[str] = set()
    for k in sorted((k for k in kills if k.ts is not None), key=lambda k: k.ts or 0.0):
        assert k.ts is not None
        near: list[tuple[float, str, float, float]] = []
        for o in in_flight:
            if o.index in adopted or o.index in taken:
                continue
            mine = [h for h in history if h.index == o.index]
            last_old = max((h.t for h in mine if h.pid == o.pid), default=o.t)
            new_first = min((h.t for h in mine if h.pid != o.pid and h.t > last_old), default=None)
            after = k.ts - wall_of(last_old)
            if after < -tol or after > PCI_KILL_AFTER_LAST_SIGHTING_S:
                continue
            if new_first is not None:
                if k.ts > wall_of(new_first) + tol:
                    continue
                until = wall_of(new_first) + tol
            elif o.index in present:
                continue   # still there under its own pid: nothing ended it
            else:
                dropped = [d for d in (drops or {}).get(o.index, ()) if d is not None and d >= k.ts - tol]
                if not dropped:
                    continue
                until = min(dropped) + tol
            near.append((abs(after), o.index, wall_of(last_old) - tol, until))
        for _, idx, lo, until in sorted(near)[: k.count]:
            taken.add(idx)
            if k.no_conflict:
                ties.blamed.setdefault(idx, []).append(k)
            elif k.legit:
                ties.legit.setdefault(idx, []).append(k)
                ties.windows[idx] = (lo, until)
    for idx in ties.blamed:
        ties.legit.pop(idx, None)
        ties.windows.pop(idx, None)
    return ties


def judge_pci(
    *,
    in_flight: Sequence[PciObs],
    history: Sequence[PciObs],
    valid: dict[str, bool] | None,
    expected: int,
    still_building: Sequence[PciObs],
    failure_events: dict[str, list[str]],
    log_files: Sequence[str],
    adopted: AbstractSet[str] = frozenset(),
    restart_t: float = 0.0,
    stopped_t: float | None = None,
    probe_errors: int = 0,
    id_keyed: AbstractSet[str] | None = None,
    retired: AbstractSet[str] = frozenset(),
    build_starts: Mapping[str, Sequence[bool | None]] | None = None,
    data_move_kills: Sequence[DataMoveKill] = (),
    boot_kept: bool = False,
    failed_build_drops: Mapping[str, Sequence[float | None]] | None = None,
    wall_of: Callable[[float], float] | None = None,
) -> list[str]:
    """The pass rule. By pid: a build is identified by (index, backend pid); a new pid for the same
    index is a rebuild (what the restart fix must prevent). The same pid is not enough to call a
    build kept: it leaves pg_stat_progress_create_index when it finishes AND when the next boot
    terminates it (0.1-3.4 s in), so a kept build also needs the same (index, pid) seen after the
    restart, the engine log's adoption line naming the index, and the index valid at the end.
    "Seen after the restart" is anchored at ``stopped_t``, when the STOP step finished (the watcher clock): a pid still
    in the progress view after the stop survived it, which is what the stop could have killed. Anchored at ``restart_t``,
    when the whole restart finished (the stop, then the 9 s ``nx daemon service start``), a build that completes during
    the start can never be seen "after" and a kept build fails (qwent run B9R6FV: in flight at 53.6 s, last seen 61.4 s,
    stop finished 55.0 s, restart finished 64.1 s, adopted, valid, one pid). ``scripts/upgrade_boot_writes.py``
    ``resume_analysis`` counts a pid alive after the stop as kept for the same reason. Without ``stopped_t`` the anchor
    falls back to ``restart_t`` (a restart that recorded no stop time). The single-pid, adoption-line and valid-at-end
    rules are unchanged.

    What the sighting proves: a pid still in the progress view after the stop finished survived the stop (a build the
    stop killed leaves the view at once). It does not prove the build kept running to the end. A kill that a later
    sighting could hide, or a rebuild, is caught by the other rules: the adoption line, a second pid for the index, the
    failure events and the index being valid at the end.

    ``id_keyed`` (nexus-zzbtl) is the set of ``pci_`` indexes whose predicate is on ``collection_id``; None means the
    read could not tell and the count rule below stays the floor it was (a PCI-era start, which holds name indexes its
    old engine built). Given, the rule is exact: ``expected`` id-keyed indexes are valid, not "at least ``expected``
    indexes of either key", and every name-keyed index is judged by WHEN ITS BUILD BEGAN. An engine that holds the
    singleton lock builds no name index once gate 2 holds (it re-reads the gate before each name build), so a name
    build is legitimate only if it began before gate 2, however many there were (a first pass builds them one by one
    while the stamp runs) and whether the index is still valid or the gate-3 retire has dropped it
    (``retired``: the engine log's ``reason=replaced_by_id``). ``build_starts`` (``name_build_starts``) is each name
    index's ``event=pci_build_start`` lines, each with the ``gate2`` value the engine read as the build began. A name
    index with no start line, or a start line with no ``gate2`` field, is a finding, never a pass: the check does not
    pass on an absent line. A name index began after gate 2 is a finding wherever it ended.

    Data moves (nexus-zzbtl). A data move's completion ends every in-flight builder when it reaches the chunk leaves
    (``rdr229-stamp-chunks``), and the engine logs ``pci_builders_terminated ... reason=data_move_on_complete move=<label>``
    (``data_move_kills``, count above 0 only). An in-flight index the boot kept (``boot_kept``: a ``pci_builders_kept`` line
    with count above 0) and that no adoption line names was then ended by a move, not by the boot: the finding names the
    move, provided the kill is tied to the index's death (``in_flight_kills``: it falls from ``PCI_KILL_TIE_TOLERANCE_S``
    before the index's last sighting under the old pid to ``PCI_KILL_AFTER_LAST_SIGHTING_S`` after it, and no later than
    the new pid's first sighting, or, for an index absent at the end, a ``failed_build`` drop line after it; an index
    still present under its original pid is never tied; a kill excuses at most ``count`` indexes, nearest first;
    ``wall_of`` maps watcher time to the log's UTC stamps). A kill tied to the index is held against the build when the
    move is one whose completion conflicts with no build (``NO_CONFLICT_MOVES``: ending anything for it is the product
    bug). A tied kill by ``rdr229-stamp-chunks`` or its re-run reaches the leaves and is legitimate for that one death:
    the index may then be absent at the end (with the drop line) or rebuilt under ONE new pid (the report names the
    move); a second new pid is a finding, and so is every failure event of the index outside the death's window (from the
    tolerance before its last old sighting to the new pid's first sighting or the drop line) or with no log stamp. An
    INVALID leftover is still reported by the end-state rule. A kill by any other label, or one the clock does not tie to
    the index, explains nothing: the unexplained-kill finding stands. The exemption is separate from ``retired``, which is
    the gate-3 retire (``replaced_by_id``) alone: it rests on a tied kill, never on absence. A no-conflict move's kill is
    a finding whether or not an in-flight index is tied to it. Failure events count only for the in-flight indexes: a
    later, legitimate kill of an unrelated build is not this check's business."""
    anchor = restart_t if stopped_t is None else stopped_t
    ties = in_flight_kills(
        in_flight,
        adopted,
        data_move_kills,
        boot_kept,
        history=history,
        present=set((valid or {}).keys()),
        drops=failed_build_drops,
        wall_of=wall_of,
    )
    blamed, legit = ties.blamed, ties.legit
    why: list[str] = []
    for k in data_move_kills:
        if k.no_conflict:
            why.append(
                f"data move {k.move} ended {k.count} index build(s) when it completed ({k.line}): its completion only "
                "validates a constraint of its own table and conflicts with no build on a chunk leaf, so it must end none "
                "(ChunkFamily.validatesWithoutConflict)"
            )
    pids: dict[str, list[int]] = {}
    for o in history:
        if o.pid not in pids.setdefault(o.index, []):
            pids[o.index].append(o.pid)
    still = {o.index: o.pid for o in still_building}
    for o in in_flight:
        seen = pids.get(o.index, [o.pid])
        if o.index in legit and len(seen) > 2:   # the one rebuild after its death is excused; a further pid is not
            why.append(
                f"{o.index} was building under pid {o.pid} at the restart, was ended by "
                f"{', '.join(sorted({k.move for k in legit[o.index]}))} and rebuilt under pid {seen[1]}, and was then built "
                f"again under pid(s) {seen[2:]}: the excuse covers that one death only"
            )
        elif len(seen) > 1 and o.index not in legit:
            why.append(
                f"{o.index} was building under pid {o.pid} at the restart and was then built "
                f"under pid(s) {[p for p in seen if p != o.pid]}: the restart killed the build "
                "and it was rebuilt"
            )
    for o in in_flight:
        if not any(
            h.index == o.index and h.pid == o.pid and h.t > anchor for h in history
        ):
            why.append(
                f"{o.index} (pid {o.pid}) was not seen building again after the restart: it left the "
                "progress view during the stop"
            )
        if o.index in blamed:
            moves = ", ".join(sorted({k.move for k in blamed[o.index]}))
            why.append(
                f"{o.index} (pid {o.pid}) was in flight at the restart and the boot kept it "
                f"({' '.join(EVENT_BUILDERS_KEPT)}), then data move {moves} ended it when it completed "
                f"({EVENT_BUILDERS_TERMINATED} {DATA_MOVE_TERMINATION_REASON}), not the restart"
            )
        elif o.index in legit:
            pass  # a move that reaches the chunk leaves ended it: the kill is the engine's rule, not a failure
        elif o.index not in adopted:
            why.append(
                f"{o.index} (pid {o.pid}) was in flight at the restart but the engine log carries no "
                f"{' '.join(EVENT_INDEX_ADOPTED)} line with index={o.index}: a build that leaves the "
                "progress view without an adoption line was ended by the boot (kept, then terminated), "
                "not kept"
            )
    for idx, ps in sorted(pids.items()):
        if len(ps) > (2 if idx in legit else 1) and not any(f"{idx} was building" in w for w in why):
            why.append(f"{idx} was built by {len(ps)} pids {ps}")
    v = valid or {}
    bad = sorted(i for i, ok in v.items() if not ok)
    if id_keyed is None:
        n_valid = sum(1 for ok in v.values() if ok)
        if n_valid < expected or bad:
            part = f"only {n_valid} of {expected} expected pci_ indexes were valid at the end"
            if bad:
                part += f"; invalid: {bad}"
            why.append(part)
    else:
        n_id = sum(1 for i, ok in v.items() if ok and i in id_keyed)
        if n_id != expected or bad:
            part = f"{n_id} id-keyed pci_ indexes were valid at the end, expected exactly {expected}"
            if bad:
                part += f"; invalid: {bad}"
            why.append(part)
        name_keyed = {i for i, ok in v.items() if ok and i not in id_keyed} | set(retired)
        for idx in sorted(name_keyed):
            gates = list((build_starts or {}).get(idx) or [])
            gone = " (dropped by the gate-3 retire)" if idx in retired and idx not in v else ""
            if not gates:
                why.append(
                    f"name-keyed {idx}{gone}: the engine log has no {EVENT_BUILD_START} line naming it, so when its "
                    "build began against gate 2 cannot be told; not passed on an absent line"
                )
            elif any(g is None for g in gates):
                why.append(
                    f"name-keyed {idx}{gone}: its {EVENT_BUILD_START} line carries no gate2 field, so when its build "
                    "began against gate 2 cannot be told; not passed on an absent field"
                )
            elif any(gates):
                why.append(
                    f"name-keyed {idx}{gone} began building after gate 2 held ({EVENT_BUILD_START} gate2=true): the "
                    "engine builds no name index once the stamp is complete"
                )
    for o in in_flight:
        if o.index in legit and o.index not in v:
            continue   # ended by a move that reaches the leaves, tied by time to the engine's own drop: the absence is what that leaves
                       # (a rebuilt index is in v and is judged below; an INVALID row is reported by the end-state rule)
        if id_keyed is not None and o.index in retired and o.index not in v:
            continue   # dropped by the gate-3 retire, named in the engine log: a name index that did its job
        if not v.get(o.index):
            why.append(
                f"{o.index}, in flight at the restart under pid {o.pid}, is not valid at the end "
                f"({'invalid' if o.index in v else 'absent from pg_index'})"
            )
        if o.index in still and not v.get(o.index):
            why.append(
                f"{o.index} was still building under pid {still[o.index]} at the end of the bound "
                f"({'its original pid' if still[o.index] == o.pid else 'not its original pid'})"
            )
    in_flight_idx = {o.index for o in in_flight}

    def counts(ln: str) -> bool:
        """A failure line counts when it names an in-flight index it is not excused for. A legit index is excused only for
        the lines inside its one death (its window); a line outside it, or with no stamp, is judged like any other."""
        for idx in set(_INDEX_FIELD_RE.findall(ln)) & in_flight_idx:
            win, ts = ties.windows.get(idx), log_epoch(ln)
            if idx not in legit or win is None or ts is None or not (win[0] <= ts <= win[1]):
                return True
        return False

    for name, all_lines in failure_events.items():
        lines = [ln for ln in all_lines if counts(ln)]
        if lines:
            why.append(
                f"engine log carries {len(lines)} {name} event(s) after the restart for an in-flight index, e.g. {lines[0]}"
            )
    if not log_files:
        why.append(
            "no engine log was readable under logs/ (storage_service_native.log or "
            "storage_service_jar.log): the event scan proved nothing"
        )
    if probe_errors > PCI_PROBE_ERROR_LIMIT:
        why.append(
            f"the watcher's PG probe failed {probe_errors} times (limit {PCI_PROBE_ERROR_LIMIT}): "
            "the pid history has gaps, so a rebuild may have gone unseen"
        )
    return why


def run_pci_check(
    *,
    watcher: PciWatcher,
    sql: SqlFn,
    record: RestartRecord | None,
    engine_log: EngineLog,
    expected: int,
    end_bound_s: float = PCI_END_STATE_BOUND_S,
    poll_s: float = PCI_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    note: Callable[[str], None] = lambda _msg: None,
    upgrade: dict | None = None,
    key_aware: bool = False,
) -> PciReport:
    """Judge a restart made DURING nx upgrade. ``record`` is what the trigger did (None: it never saw
    a build in flight while nx upgrade ran, a vacuous FAILURE). After a restart, wait for every pci_
    index to be valid, then judge by pid and by the engine log. ``watcher`` must still be polling (a
    thread in production). ``upgrade`` is nx upgrade's own outcome after the restart, recorded as
    evidence (the step's own rules judge it).

    ``key_aware`` (a pre-PCI start, nexus-zzbtl) judges the end state by key: exactly ``expected`` id-keyed
    indexes are valid, and every name-keyed index (valid, or dropped by the retire) began building before gate 2,
    which the engine log's ``pci_build_start`` lines say (``judge_pci``). The wait for the end state counts id-keyed
    indexes only."""
    start = clock()
    evidence: dict = {"expected_pci_indexes": expected}
    if upgrade is not None:
        evidence["nx_upgrade"] = upgrade

    def done(findings: list[str]) -> PciReport:
        evidence["builders"] = _builders(watcher.history())
        evidence["timeline"] = _timeline(watcher.history())
        evidence["watcher_probe_errors"] = watcher.errors
        return PciReport(not findings, findings, evidence, round(clock() - start, 1))

    if record is None:
        evidence["in_flight_at_restart"] = []
        seen = sorted({o.index for o in watcher.history()})
        return done(
            [
                "no pci_ index build was seen in flight while nx upgrade was running "
                f"(builds seen at any time, including after it returned: {seen or 'none'}): "
                "the restart was not exercised, so nothing was proved; the builds may have "
                "finished first or never started, so raise --pci-collections"
            ]
        )
    in_flight = record.in_flight
    evidence["in_flight_at_restart"] = [o.as_dict() for o in in_flight]
    evidence["restart_s"] = round(record.t_s, 1)
    evidence["restart"] = {
        "upgrade_running_at_start": record.upgrade_running_at_start,
        "upgrade_running_after": record.upgrade_running_after,
        "steps": list(record.outcome.steps) if record.outcome else [],
    }
    note(
        "restarted during nx upgrade with in flight: "
        + ", ".join(f"{o.index} pid {o.pid}" for o in in_flight)
    )
    if record.outcome is None or record.outcome.error:
        err = record.outcome.error if record.outcome else "the restart never finished"
        return done([f"the engine restart did not complete: {err}"])
    evidence["restarted_s"] = round(record.restarted_s or 0.0, 1)

    deadline = clock() + end_bound_s
    valid: dict[str, bool] | None = None
    keyed: set[str] | None = set() if key_aware else None   # a read that never answered tells no key: judged as none id-keyed
    reached = False
    while True:
        try:
            rows = sql(VALIDITY_SQL)
        except ProbeError:
            rows = None
        if rows is not None:
            valid = parse_validity(rows)
            try:
                keyed = parse_id_keyed(rows) if key_aware else None
            except ValueError as exc:
                return done([f"the validity read cannot tell the key of an index: {exc}"])
            counted = (
                sum(1 for ok in valid.values() if ok)
                if keyed is None
                else sum(1 for i, ok in valid.items() if ok and i in keyed)
            )
            if counted >= expected and all(valid.values()) and not watcher.latest():
                reached = True
                break
        if clock() >= deadline:
            break
        sleep(poll_s)
    evidence["end_state_reached"] = reached
    evidence["end_state_s"] = round(watcher.now(), 1)
    note(
        f"end state {'reached' if reached else 'NOT reached'} at {evidence['end_state_s']} s: "
        f"{sum(1 for ok in (valid or {}).values() if ok)}/{expected} valid"
        + (
            ""
            if keyed is None
            else f" ({sum(1 for i, ok in (valid or {}).items() if ok and i in keyed)} id-keyed)"
        )
    )
    lines, files = engine_log.lines_since(record.marks)
    kills = data_move_terminations(lines)
    failure_events = {
        name: _find_events(lines, needles)
        for name, needles in PCI_FAILURE_EVENTS.items()
    }
    evidence["valid_at_end"] = sorted(i for i, ok in (valid or {}).items() if ok)
    evidence["invalid_at_end"] = sorted(i for i, ok in (valid or {}).items() if not ok)
    if keyed is not None:
        ok_at_end = {i for i, ok in (valid or {}).items() if ok}
        evidence["id_keyed_valid_at_end"] = sorted(ok_at_end & keyed)
        evidence["name_keyed_valid_at_end"] = sorted(ok_at_end - keyed)
    evidence["log"] = {
        "files": list(files),
        "failure_events": [ln for evs in failure_events.values() for ln in evs],
        "kept": _find_events(lines, EVENT_BUILDERS_KEPT),
        "adopted": _find_events(lines, EVENT_INDEX_ADOPTED),
        "adopted_indexes": sorted(adopted_indexes(lines)),
        "retired_indexes": sorted(retired_indexes(lines)),
        "data_move_terminations": [k.line for k in kills],
    }
    boot_kept = builders_kept(lines)
    drops = failed_build_drops(lines)
    ties = in_flight_kills(
        in_flight,
        adopted_indexes(lines),
        kills,
        boot_kept,
        history=watcher.history(),
        present=set((valid or {}).keys()),
        drops=drops,
        wall_of=watcher.wall_at,
    )
    new_pids = _builders(watcher.history())
    blamed, legit = ties.blamed, ties.legit
    evidence["in_flight_ended_by_data_move"] = {
        "no_conflict_move": {i: sorted({k.move for k in ks}) for i, ks in sorted(blamed.items())},
        "reaches_the_leaves": {i: sorted({k.move for k in ks}) for i, ks in sorted(legit.items())},
        "rebuilt_after": {
            o.index: [p for p in new_pids.get(o.index, []) if p != o.pid]
            for o in in_flight
            if o.index in legit and len(new_pids.get(o.index, [])) > 1
        },
    }
    starts = name_build_starts(engine_log.all_lines()) if key_aware else None
    if starts is not None:
        evidence["log"]["name_build_starts"] = {i: list(g) for i, g in sorted(starts.items())}
    why = judge_pci(
        in_flight=in_flight,
        history=watcher.history(),
        valid=valid,
        expected=expected,
        still_building=watcher.latest(),
        failure_events=failure_events,
        log_files=files,
        adopted=adopted_indexes(lines),
        restart_t=record.restarted_s if record.restarted_s is not None else record.t_s,
        stopped_t=record.outcome.stopped_s if record.outcome is not None else None,
        probe_errors=watcher.errors,
        id_keyed=keyed,
        retired=retired_indexes(lines),
        build_starts=starts,
        data_move_kills=kills,
        boot_kept=boot_kept,
        failed_build_drops=drops,
        wall_of=watcher.wall_at,
    )
    return done(why)


def output_after(chunks_path: Path, t_s: float, *, limit: int = 12) -> list[str]:
    """The last ``limit`` printable output chunks a step logged at or after ``t_s`` seconds into it
    (``<step>.chunks.jsonl``: one {"t", "n", "s"} per read, ``s`` its first 160 bytes)."""
    out: list[str] = []
    try:
        raw = chunks_path.read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in raw:
        try:
            c = json.loads(line)
        except ValueError:
            continue
        if float(c.get("t", 0.0)) < t_s:
            continue
        text = " ".join(strip_ansi(str(c.get("s", ""))).replace("\r", " ").split())
        if text and (not out or out[-1] != text):
            out.append(text[:160])
    return out[-limit:]


def upgrade_after_restart(
    step: StepResult, chunks_path: Path, restart_at_s: float, restarted_at_s: float
) -> dict:
    """What nx upgrade did after the second shell restarted the engine under it: its own status,
    exit code, how long it ran on, and the output it printed from the restart on."""
    return {
        "status": step.status,
        "exit_code": step.exit_code,
        "reason": step.reason,
        "wall_s": round(step.wall_s, 1),
        "restart_at_s": round(restart_at_s, 1),
        "restart_done_at_s": round(restarted_at_s, 1),
        "ran_on_after_restart_s": round(max(0.0, step.wall_s - restarted_at_s), 1),
        "ended_during_restart": step.wall_s < restarted_at_s,
        "output_after_restart": output_after(chunks_path, restart_at_s),
    }


def _builders(history: Sequence[PciObs]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for o in history:
        if o.pid not in out.setdefault(o.index, []):
            out[o.index].append(o.pid)
    return out


def _timeline(history: Sequence[PciObs]) -> list[dict]:
    """Each (index, pid) build, first and last sighting and where it had got to."""
    spans: dict[tuple[str, int], list[PciObs]] = {}
    for o in history:
        spans.setdefault((o.index, o.pid), []).append(o)
    out = []
    for (idx, pid), xs in sorted(spans.items(), key=lambda kv: kv[1][0].t):
        last = xs[-1]
        out.append(
            {
                "index": idx,
                "pid": pid,
                "first_s": round(xs[0].t, 1),
                "last_s": round(last.t, 1),
                "phase": last.phase,
                "blocks": f"{last.blocks_done}/{last.blocks_total}",
                "tuples": f"{last.tuples_done}/{last.tuples_total}",
            }
        )
    return out


# --- the engine supply override ------------------------------------------------------------------


def resolve_engine_jar(value: str | None) -> str | None:
    """``--engine-jar`` or NEXUS_SERVICE_JAR: a built engine jar to run from the upgrade on."""
    if not value:
        return None
    p = Path(value).expanduser().resolve()
    if not p.is_file():
        raise RehearsalError(f"engine jar {value!r} does not exist")
    return str(p)


def _ambient_java_dir() -> str:
    java = shutil.which("java")
    return str(Path(java).resolve().parent) if java else ""


def engine_env(
    base: dict[str, str], jar: str | None, *, java_dir: str
) -> dict[str, str]:
    """The environment of every step from the old stack's start on: a jar override applies to the
    new client's engine launches only (never to the old client's stack), and a JVM launch needs java."""
    if not jar:
        return dict(base)
    env = dict(base)
    env["NEXUS_SERVICE_JAR"] = jar
    if java_dir:
        env["PATH"] = f"{java_dir}:{env.get('PATH', '')}".rstrip(":")
    return env


# --- verdict ---------------------------------------------------------------------------------


def build_verdict(
    *,
    from_version: str,
    target: str,
    steps: Sequence[StepResult],
    findings: list[str],
    prepare: dict | None,
    floor: int,
    write_rate: dict | None = None,
    pci_check: dict | None = None,
    engine_jar: str | None = None,
    store_rows: dict | None = None,
    engine: str | None = None,
    setup: dict | None = None,
    pre_pci_rung: dict | None = None,
    data_move_phases: dict | None = None,
    data_move_wait_s: float | None = None,
    upgrade_step_seconds: dict | None = None,
    data_move_split_check: dict | None = None,
) -> dict:
    """One start's verdict. ``state`` is FAILED (a breach, a failed step, any finding, or no steps),
    else PENDING (a step whose ceiling is not set yet: never a pass), else PASSED; ``passed`` is true
    only for PASSED."""
    failed = [s for s in steps if s.status not in ("ok", "not-run")]
    pending = [s.name for s in steps if s.ceiling_pending]
    if failed or findings or not steps:
        state = "FAILED"
    elif pending:
        state = "PENDING"
    else:
        state = "PASSED"
    upgrade = next((s for s in steps if s.name == "upgrade"), None)
    verdict = {
        "from_version": from_version,
        "target": target,
        "passed": state == "PASSED",
        "state": state,
        "pending": pending,
        "findings": list(findings),
        "rows_floor": floor,
        "prepared_rows": total_rows(prepare) if prepare else 0,
        "store_rows": store_rows,
        "prepare": prepare or {},
        "engine_jar": engine_jar,
        "engine": engine,
        "upgrade_ceiling_s": None if upgrade is None else upgrade.ceiling_s,
        "steps": [dataclasses.asdict(s) for s in steps],
        "write_rate": write_rate,
        "pci_check": pci_check,
        "pre_pci_rung": pre_pci_rung,
        # ``nx upgrade``'s data-move wait on this start (nexus-zzbtl), record only, judged by nothing. ``data_move_wait_s`` is its total
        # (``None``: the wait did not engage); ``upgrade_step_seconds`` is every row of ``nx upgrade``'s step summary; ``data_move_phases``
        # is the wait split by phase, with ``data_move_phases_sum_s`` beside the total and ``data_move_phases_mismatch`` true when they
        # differ by more than a second or a phase line was malformed. The named-move time is a LOWER BOUND on the engine's move work:
        # a move that runs after the floor opens is outside the wait, and the engine-first leg drains its moves in the driver's own idle
        # wait outside ``nx upgrade``. The rehearsal's injected PCI restart is inside the wait too and is not subtracted: its
        # ``restart_s`` and ``restarted_s`` are in ``pci_check``, on the same clock as ``nx upgrade``'s start, for a reader to place.
        "data_move_wait_s": data_move_wait_s,
        "upgrade_step_seconds": dict(upgrade_step_seconds or {}),
        "data_move_phases": dict(data_move_phases or {}),
        "data_move_phases_sum_s": None if data_move_split_check is None else data_move_split_check["phases_sum_s"],
        "data_move_phases_mismatch": None if data_move_split_check is None else data_move_split_check["mismatch"],
    }
    if setup is not None:
        # How the store came to be (restored or seeded): never a judged step, never in ``steps``.
        verdict["setup"] = setup
    if os.environ.get("NX_ENGINE_FROM_DRAFT"):
        verdict["engine_from_draft"] = os.environ["NX_ENGINE_FROM_DRAFT"]  # gate-only source of the engine, named in the gate line
    return verdict


def _mb(n: int | None) -> str:
    return "n/a" if n is None else f"{n / MB:.1f} MB"


def format_write_rate(wr: dict | None) -> str:
    """One line: what PG wrote during ``nx upgrade`` and at what rate (MB = 2**20 bytes)."""
    if not wr:
        return ""
    rate = "n/a" if wr.get("mb_per_s") is None else f"{wr['mb_per_s']:.1f} MB/s"
    ratio = wr.get("wal_per_store_byte")
    return (
        f"write rate (nx upgrade): {wr['wal_mb']:.1f} MB WAL in {wr['seconds']:.1f} s = {rate}"
        f" (MB = 2**20 bytes); pg_stat_wal {_mb(wr.get('pg_stat_wal_bytes'))};"
        f" pg_stat_io writes {_mb(wr.get('io_write_bytes'))}, extends {_mb(wr.get('io_extend_bytes'))};"
        f" WAL per store byte {'n/a' if ratio is None else ratio}"
    )


def format_pci(pci: dict | None) -> list[str]:
    if not pci:
        return []
    out: list[str] = []
    if pci.get("not_run"):
        for t in pci.get("timeline") or []:
            out.append(
                f"pci watch (check not run): {t['index']} pid {t['pid']} seen {t['first_s']}-{t['last_s']} s"
                f" ({t['phase']}; blocks {t['blocks']}, tuples {t['tuples']})"
            )
        return out or ["pci watch (check not run): no pci_ build seen"]
    rs = pci.get("restart") or {}
    for f in pci.get("in_flight_at_restart") or []:
        out.append(
            f"pci restart check: in flight at the restart (nx upgrade still running: "
            f"{rs.get('upgrade_running_at_start')}): {f['index']} pid {f['pid']}"
            f" ({f['phase']}; blocks {f['blocks_done']}/{f['blocks_total']},"
            f" tuples {f['tuples_done']}/{f['tuples_total']}) at {f['t_s']} s"
        )
    ended = pci.get("in_flight_ended_by_data_move") or {}
    for idx, moves in sorted((ended.get("reaches_the_leaves") or {}).items()):
        then = (ended.get("rebuilt_after") or {}).get(idx)
        out.append(
            f"pci restart check: {idx} ended by {', '.join(moves)}, then rebuilt (pid(s) {then})"
            if then
            else f"pci restart check: {idx} ended by {', '.join(moves)} (a move that reaches the chunk leaves)"
        )
    if not pci.get("in_flight_at_restart"):
        out.append(
            "pci restart check: no pci_ build was in flight while nx upgrade ran "
            "(the restart was not exercised)"
        )
    if rs.get("steps"):
        out.append(
            "pci restart check: restart: "
            + "; ".join(
                f"{x['name']} {x['status']} exit {x['exit_code']} in {x['wall_s']:.1f} s"
                for x in rs["steps"]
            )
        )
    up = pci.get("nx_upgrade")
    if up:
        out.append(
            f"pci restart check: nx upgrade after the restart (at {up['restart_at_s']} s of "
            f"{up['wall_s']} s): {up['status']} exit {up['exit_code']}, ran on "
            f"{up['ran_on_after_restart_s']} s; output after it: "
            + (" | ".join(up.get("output_after_restart") or []) or "none")
        )
    for idx, pids in sorted((pci.get("builders") or {}).items()):
        out.append(f"pci restart check: {idx} seen building under pid(s) {pids}")
    if (
        "restarted_s" not in pci
    ):  # the engine was never restarted: nothing after it to report
        return out
    log = pci.get("log") or {}
    out.append(
        f"pci restart check: valid at end {len(pci.get('valid_at_end') or [])}/{pci.get('expected_pci_indexes')}"
        + (
            f" ({len(pci['id_keyed_valid_at_end'])} id-keyed, {len(pci.get('name_keyed_valid_at_end') or [])} name-keyed);"
            if "id_keyed_valid_at_end" in pci
            else ";"
        )
        +
        f" engine log after restart: failure events {len(log.get('failure_events') or [])},"
        f" builders_kept {len(log.get('kept') or [])}, index_adopted {len(log.get('adopted') or [])}"
    )
    return out


def format_table(verdict: dict) -> str:
    head = f"upgrade rehearsal: from {verdict['from_version']} to {verdict['target']}"
    cols = f"{'step':<19}{'status':<9}{'wall s':>9}{'longest gap s':>15}{'out bytes':>11}{'exit':>6}  note"
    lines = [head, cols, "-" * len(cols)]
    inst = (verdict.get("setup") or {}).get("install")
    if inst:
        # a setup row: how the previous client was installed (a baked wheel cache or PyPI); it judges nothing
        lines.append(
            f"{'install (setup)':<19}{'setup':<9}{inst.get('wall_s', 0.0):>9.1f}{'':>15}{'':>11}{'':>6}  {inst['label']}"
        )
    prep = (verdict.get("setup") or {}).get("prepare")
    if prep:
        # a setup row: it says how the store was prepared and judges nothing
        lines.append(
            f"{'prepare (setup)':<19}{'setup':<9}{prep.get('wall_s', 0.0):>9.1f}{'':>15}{'':>11}{'':>6}  {prep['label']}"
        )
    for s in verdict["steps"]:
        lines.append(
            f"{s['name']:<19}{s['status']:<9}{s['wall_s']:>9.1f}{s['longest_gap_s']:>15.1f}"
            f"{s['output_bytes']:>11}{'' if s['exit_code'] is None else s['exit_code']:>6}  {s['reason']}"
        )
    if verdict.get("pending"):
        lines.append(f"PENDING: {UPGRADE_CEILING_PENDING_NOTE}")
    elif verdict.get("upgrade_ceiling_s") is not None:
        lines.append(f"upgrade ceiling: {verdict['upgrade_ceiling_s']:g} s")
    rung = verdict.get("pre_pci_rung")
    if rung:
        lines.append(format_pre_pci_rung(rung))
    if verdict.get("data_move_phases_mismatch"):
        lines.append(
            f"data-move split (record only): the phases add up to {verdict.get('data_move_phases_sum_s'):g} s "
            + ("and the wait printed no total" if verdict.get("data_move_wait_s") is None else f"and the wait's total is {verdict['data_move_wait_s']:g} s")
            + ", or a phase line was malformed"
        )
    sr = verdict.get("store_rows")
    if sr:
        lines.append(
            f"store rows (nexus.chunks): {sr.get('before')} before nx upgrade, {sr.get('after')} after"
        )
    wr = format_write_rate(verdict.get("write_rate"))
    if wr:
        lines.append(wr)
    lines.extend(format_pci(verdict.get("pci_check")))
    if verdict.get("engine_jar"):
        lines.append(f"engine jar override: {verdict['engine_jar']}")
    for f in verdict["findings"]:
        lines.append(f"finding: {f}")
    return "\n".join(lines)


START_MARK = "UPGRADE REHEARSAL START"
GATE_MARK = "UPGRADE REHEARSAL GATE:"
#: What the wrapper matches: the combined line only, never a per-start line.
GATE_WORDS: tuple[str, ...] = ("PASSED", "FAILED", "NOT RUN", "NOT THE RELEASE GATE")
EXIT_PASSED, EXIT_FAILED, EXIT_NOT_RUN = 0, 1, 2


def verdict_line(verdict: dict) -> str:
    """One start's line. It never starts with the gate marker: only ``gate_result`` speaks for the gate."""
    state = verdict["state"]
    bad = [s["name"] for s in verdict["steps"] if s["status"] not in ("ok", "not-run")]
    tail = ""
    if state == "FAILED":
        tail = f" at {', '.join(bad) or 'non-vacuity'}"
    elif state == "PENDING":
        tail = f": {UPGRADE_CEILING_PENDING_NOTE}"
    return (
        f"{START_MARK} (from {verdict['from_version']}): {state}: to {verdict['target']}"
        f" ({verdict['prepared_rows']} rows"
        + (f", engine v{verdict['engine']}" if verdict.get("engine") else "")
        + f"){tail}"
    )


def gate_result(
    verdicts: Sequence[dict], flags: Sequence[str] = ()
) -> tuple[str, str, int]:
    """(word, last line, exit code) for the whole gate. Only a run with every start PASSED and no
    non-default flag is PASSED (exit 0). A real failure outranks a pending ceiling (FAILED, exit 1);
    a pending ceiling, or a run under non-default flags, is not the release gate (exit 2)."""
    names = ", ".join(v["from_version"] for v in verdicts)
    target = verdicts[0]["target"] if verdicts else "?"
    note = f" (NOT THE RELEASE GATE: {', '.join(flags)})" if flags else ""
    failed = [v for v in verdicts if v["state"] == "FAILED"]
    pending = [v for v in verdicts if v["state"] == "PENDING"]
    if not verdicts or failed:
        bad = []
        for v in failed:
            at = [s["name"] for s in v["steps"] if s["status"] not in ("ok", "not-run")]
            bad.append(
                f"{v['from_version']} ({'at ' + ', '.join(at) if at else 'non-vacuity'})"
            )
        extra = (
            f"; pending: {', '.join(v['from_version'] for v in pending)}"
            if pending
            else ""
        )
        return (
            "FAILED",
            f"{GATE_MARK} FAILED{note}: from {', '.join(bad) or names}{extra}",
            EXIT_FAILED,
        )
    if pending:
        who = ", ".join(v["from_version"] for v in pending)
        return (
            "NOT RUN",
            f"{GATE_MARK} NOT RUN{note}: {UPGRADE_CEILING_PENDING_NOTE}; start(s) {who} cannot pass "
            f"until it is set; passed: {', '.join(v['from_version'] for v in verdicts if v['state'] == 'PASSED') or 'none'}",
            EXIT_NOT_RUN,
        )
    if flags:
        return (
            "NOT THE RELEASE GATE",
            f"{GATE_MARK} NOT THE RELEASE GATE ({', '.join(flags)}): starts {names} passed under "
            f"non-default settings to {target}",
            EXIT_NOT_RUN,
        )
    drafts = sorted({d for v in verdicts if (d := v.get("engine_from_draft"))})
    source = f" [engine from DRAFT release {', '.join(drafts)}, gate-only]" if drafts else ""
    return ("PASSED", f"{GATE_MARK} PASSED: from {names} to {target}{source}", EXIT_PASSED)


def combined_line(verdicts: Sequence[dict], flags: Sequence[str] = ()) -> str:
    return gate_result(verdicts, flags)[1]


def write_verdict(verdict: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n")


# --- one rehearsal ---------------------------------------------------------------------------


def profiled(logs: Path, argv: list[str]) -> list[str]:
    """``argv`` under py-spy (diagnosis only): idle frames included and every sample timestamped
    (chrometrace), so a silent stretch in the chunk log can be matched to what the process was
    doing. py-spy is the parent of the profiled process, so ptrace_scope 1 allows it. No
    --subprocesses: py-spy would follow the engine nx upgrade starts and never exit."""
    return [
        "uvx",
        "--from",
        "py-spy",
        "py-spy",
        "record",
        "--idle",
        "--format",
        "chrometrace",
        "--rate",
        "20",
        "-o",
        str(logs / "upgrade.pyspy.json"),
        "--",
        *argv,
    ]


@dataclasses.dataclass
class Config:
    work: Path
    repo: Path
    target_spec: str  # what `uv tool install --force` receives
    target_label: str
    candidate: str
    prepare_cmd: str
    rows_floor: int
    sentinel_query: str
    sentinel_expect: str
    silence_limit_s: float
    ceilings: dict[
        str, float
    ]  # package-upgrade, doctor, search; nx upgrade's is per start
    upgrade_ceilings: dict[str, float | None] = dataclasses.field(
        default_factory=lambda: dict(UPGRADE_CEILINGS_S)
    )
    upgrade_ceiling_override: float | None = None  # --upgrade-ceiling: every start
    python: str = "3.12"
    standin: bool = False
    engine_jar: str | None = None  # NEXUS_SERVICE_JAR for every step from start-old on
    pci_check: bool | None = None  # None: on for a pre-PCI start
    pci_collections: int = PCI_COLLECTIONS_DEFAULT
    pci_end_bound_s: float = PCI_END_STATE_BOUND_S
    profile_upgrade: bool = (
        False  # run nx upgrade under py-spy (timestamped samples, diagnosis only)
    )
    restart_gap_s: float = (
        0.0  # diagnosis only: seconds between the restart's stop and start
    )
    keep_work: bool = (
        False  # --keep-work: the PG store (base, pg_wal) stays after each start
    )
    expected_engine: str | None = None  # the candidate wheel's REQUIRED_ENGINE_VERSION, "0.1.187"
    # The seed cache (preparation only; see upgrade_rehearsal_seed_cache.py). None: not used, and
    # ``seed_cache_off`` says why for the step table. ``seed_inputs`` are the files the seeder reads.
    seed_cache_dir: Path | None = None
    seed_cache_off: str | None = None
    seed_inputs: tuple[Path, ...] = ()
    # The install cache (``install-prev`` only; see upgrade_rehearsal_install_cache.py). None: the plain install, and
    # ``install_cache_off`` says why for the setup row.
    install_cache_dir: Path | None = None
    install_cache_off: str | None = None
    pg_major: object | None = None


def _ambient_uv_dir() -> str:
    uv = shutil.which("uv")
    return str(Path(uv).parent) if uv else ""


def build_env(home: Path, config: Path) -> dict[str, str]:
    """The only environment a step sees: no cloud, no Voyage key, no ambient steering."""
    path = ":".join(
        p
        for p in (str(home / ".local" / "bin"), _ambient_uv_dir(), "/usr/bin", "/bin")
        if p
    )
    env = {
        "HOME": str(home),
        "PATH": path,
        "TERM": "xterm-256color",
        "NEXUS_CONFIG_DIR": str(config),
        "NX_LOCAL": "1",
        "NX_NO_TELEMETRY": "1",
        # rich wraps at the terminal width; the sentinel is matched as text, so never let it wrap
        "COLUMNS": str(TERM_COLUMNS),
        "LINES": str(TERM_LINES),
    }
    # Gate-only draft-engine opt-in (emergency patch release; src/nexus/daemon/draft_engine.py): the tag and the
    # directory of fetched assets, never a token.
    if os.environ.get("NX_ENGINE_FROM_DRAFT"):
        for k in ("NX_ENGINE_FROM_DRAFT", "NX_ENGINE_DRAFT_DIR"):
            if os.environ.get(k):
                env[k] = os.environ[k]
    # A user's shell always carries its login name; without it getpass and the engine's PG
    # provisioning disagree on the cluster superuser (first measuring run, 2026-11-10).
    for k in (
        "USER",
        "LOGNAME",
        "LANG",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "https_proxy",
        "http_proxy",
    ):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def parse_cmdline(raw: bytes) -> list[str]:
    """argv from the bytes of ``/proc/<pid>/cmdline``: arguments each ended by a NUL (an argument may
    hold spaces, which a ``ps`` line cannot show). An empty argument is dropped."""
    return [a for a in raw.decode("utf-8", "replace").split("\0") if a]


def cmdline_of(pid: int) -> list[str] | None:
    """The process's argv: /proc where there is one, else ps; None when it cannot be read."""
    try:
        return parse_cmdline(Path(f"/proc/{pid}/cmdline").read_bytes())
    except OSError:
        pass
    try:
        r = subprocess.run(
            ["ps", "-o", "args=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.split() if r.returncode == 0 and r.stdout.strip() else None


def is_our_postmaster(argv: Sequence[str] | None, run_dir: Path) -> bool:
    """A postgres whose data directory (``-D``) is under ``run_dir``: the only process this driver
    ever signals. A pid file can be stale and its pid reused by something else."""
    if not argv or Path(argv[0]).name not in ("postgres", "postmaster"):
        return False
    root = str(run_dir.resolve())
    for i, a in enumerate(argv):
        d = (
            argv[i + 1]
            if a == "-D" and i + 1 < len(argv)
            else (a[2:] if a.startswith("-D") and len(a) > 2 else "")
        )
        if d and (str(Path(d).resolve()) + os.sep).startswith(root + os.sep):
            return True
    return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie is gone for our purposes (ps knows; /proc says Z)
        status = Path(f"/proc/{pid}/status").read_text()
        if "\nState:\tZ" in status:
            return False
    except OSError:
        pass
    return True


def _reap_postmasters(
    run_dir: Path,
    *,
    grace_s: float = REAP_GRACE_S,
    cmdline: Callable[[int], list[str] | None] = cmdline_of,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """Ensure no postmaster outlives the run. Only a pid read from a pid file under OUR run dir whose
    process is a postgres with its data dir under it is signalled: SIGINT (fast shutdown), then up to
    ``grace_s`` for it to go, then SIGKILL. Anything else is reported and left alone."""
    notes: list[str] = []
    for pidfile in glob.glob(str(run_dir / "**" / "postmaster.pid"), recursive=True):
        try:
            pid = int(Path(pidfile).read_text().splitlines()[0])
        except (OSError, ValueError, IndexError):
            continue
        if not _pid_alive(pid):
            continue
        if not is_our_postmaster(cmdline(pid), run_dir):
            notes.append(
                f"pid {pid} from {pidfile} is not a postgres under {run_dir}: left alone"
            )
            continue
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            continue
        deadline = clock() + grace_s
        while _pid_alive(pid) and clock() < deadline:
            sleep(0.5)
        how = "ended after SIGINT"
        if _pid_alive(pid):
            if not is_our_postmaster(cmdline(pid), run_dir):
                # The postmaster went and its pid now belongs to something else: never kill that.
                how = "ended after SIGINT (its pid now belongs to another process: left alone)"
            else:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                for _ in range(20):
                    if not _pid_alive(pid):
                        break
                    sleep(0.25)
                how = f"still running {grace_s:g}s after SIGINT: SIGKILLed"
        notes.append(f"stray postmaster {pid} under {run_dir}: {how}")
    return notes


#: The bulk of a PG data dir; what is freed once a start has its verdict (the logs stay as evidence).
STORE_BULK_DIRS: tuple[str, ...] = ("base", "pg_wal")


def reclaim_store(config: Path, run_dir: Path) -> list[str]:
    """Free a finished start's PG store (its ``base`` and ``pg_wal``) so the disk holds one store at
    a time. Only the data dir its own ``pg_credentials`` names, only when it is under ``run_dir``,
    and the caller has already stopped and reaped the cluster."""
    try:
        creds = parse_credentials(
            (config / "pg_credentials").read_text(encoding="utf-8")
        )
        data = Path(creds["PG_DATA"]).resolve()
    except (OSError, KeyError):
        return []
    if (
        not (str(data) + os.sep).startswith(str(run_dir.resolve()) + os.sep)
        or data == run_dir.resolve()
    ):
        return [f"store at {data} is outside {run_dir}: not reclaimed"]
    freed = []
    for name in STORE_BULK_DIRS:
        d = data / name
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            freed.append(name)
    return [f"reclaimed {', '.join(freed)} of the store at {data}"] if freed else []


class _Terminated(SystemExit):
    """SIGTERM/SIGHUP, as an exit that lets every ``finally`` (stack stop, reap) run."""


class _ExitState:
    """What the SIGTERM/SIGHUP handler knows: whether it has fired, whether the cleanup is running
    (a signal then is held, not raised), and the exit code of a signal held during it."""

    def __init__(self) -> None:
        self.fired = False
        self.cleaning = False
        self.held: int | None = None


_EXIT = _ExitState()


def install_exit_handlers() -> None:
    """SIGTERM and SIGHUP become SystemExit(128+signal) in the main thread, once: a lab-run cancel, a
    closed ssh session or a wrapper's kill must run the cleanup, not leave a postmaster and a store.
    A signal that lands once the cleanup has begun (``protected_cleanup``) is held until it ends."""
    _EXIT.__init__()

    def handler(signum: int, _frame: object) -> None:
        if _EXIT.cleaning:
            if _EXIT.held is None:
                _EXIT.held = (
                    128 + signum
                )  # acted on when the cleanup is done, never in its middle
            return
        if _EXIT.fired:
            return  # already unwinding; a second signal must not cut the unwind short
        _EXIT.fired = True
        raise _Terminated(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, handler)


@contextlib.contextmanager
def protected_cleanup() -> Iterator[None]:
    """The stack stop, the reap and the store reclaim: a SIGTERM/SIGHUP landing inside must not skip
    them (the handler would raise out of the middle of a stop), so it is held and raised when the block
    ends. A signal in the few bytecodes before the block starts is the one gap left."""
    _EXIT.cleaning = True
    try:
        yield
    finally:
        _EXIT.cleaning = False
    held, _EXIT.held = _EXIT.held, None
    if held is not None:
        _EXIT.fired = True
        raise _Terminated(held)


def installed_engine_pin(home: Path) -> str | None:
    """The engine tag the previous release pins (``REQUIRED_ENGINE_VERSION``), read from the client
    install-prev put in the throwaway HOME; None when it cannot be read."""
    pattern = str(
        home
        / ".local/share/uv/tools/conexus/lib/python3*/site-packages/nexus/engine_version.py"
    )
    for path in sorted(glob.glob(pattern)):
        try:
            m = _PIN_RE.search(Path(path).read_text(encoding="utf-8"))
        except OSError:
            continue
        if m:
            return ".".join(m.groups())
    return None


def _store_sql(config: Path):
    """psql against the install's own PG, as the cache's SQL helpers want it: a failure is a
    ``SeedCacheError`` (not a ``ProbeError``, which no cache handler names) and a PG that is not
    accepting connections is one too, since the cache starts it and waits for it."""
    probe = PgProbe(config)

    def sql(query: str) -> list[list[str]]:
        try:
            rows = probe.sql(query)
        except ProbeError as exc:
            raise seed_cache.SeedCacheError(f"ProbeError: {exc}") from exc
        if rows is None:
            raise seed_cache.SeedCacheError("PG is not accepting connections")
        return rows

    return sql


def _offline_read(config: Path, olds):
    """The store's rows and path-column hits, with its PG started alone and stopped again."""
    return seed_cache.rows_with_pg_up(
        config, lambda: seed_cache.read_store(_store_sql(config), olds)
    )


def _offline_rewrite(config: Path, pairs, shift_s: float = 0.0):
    """The same, rewriting the saved run dir to this one in the path columns and moving the tuple space's
    clock forward by the time since the save."""
    return seed_cache.rows_with_pg_up(
        config, lambda: seed_cache.rewrite_store(_store_sql(config), pairs, shift_s)
    )


def seed_plan(cfg: Config, from_version: str, home: Path, log: Callable[[str], None]):
    """The cache and the key for this start's preparation, or the reason there is none (a string)."""
    if cfg.seed_cache_dir is None:
        return cfg.seed_cache_off or "no seed cache directory"
    pin = installed_engine_pin(home)
    if pin is None:
        return f"the engine pin of conexus {from_version} cannot be read from its install"
    if not cfg.seed_inputs:
        return "no seeder files to key on"
    try:
        seeder = seed_cache.hash_inputs(cfg.seed_inputs)  # recorded in the entry, not part of its key
    except OSError as exc:
        return f"the seeder's files cannot be read: {exc}"
    inputs = seed_cache.KeyInputs(
        from_version=from_version,
        kind="standin" if cfg.standin else "real",
        engine_pin=pin,
        python=cfg.python,
        prepare_template=prepare_template_for(
            from_version, cfg.prepare_cmd, standin=cfg.standin
        ),
        collections=cfg.pci_collections,
        seed_format=seed_format.SEED_FORMAT,
        platform=seed_cache.platform_tag(),
        seeder=seeder,
    )
    cache = seed_cache.SeedCache(
        cfg.seed_cache_dir,
        read_fn=_offline_read,
        rewrite_fn=_offline_rewrite,
        log=log,
        pick_port=seed_cache.free_port,
        clean_check=seed_cache.stopped_clean,
    )
    return cache, inputs


def rehearse(from_version: str, cfg: Config) -> dict:
    version, variant = split_start(from_version)
    bundle_scenario = version == OLD_BUNDLE_VERSION or bool(variant)
    bundle_before: bool | None = None
    bundle_judged = bundle_scenario
    bundle_after: bool | None = None
    extension_present: bool | None = None
    run_dir = cfg.work if cfg.pg_major is not None else cfg.work / f"from-{from_version}"
    home, config, logs, cwd = (
        run_dir / "home",
        run_dir / "config",
        run_dir / "logs",
        run_dir / "cwd",
    )
    for d in (home, config, logs, cwd):
        d.mkdir(parents=True, exist_ok=True)
    env = build_env(home, config)
    nx = str(home / ".local" / "bin" / "nx")
    steps: list[StepResult] = []
    prepare: dict | None = None
    findings: list[str] = []
    texts: dict[str, str] = {}
    stop = False
    cur = {
        "env": env
    }  # swapped for the engine-override environment once the old stack is up
    pci_on = pci_check_enabled(cfg.pci_check, from_version, standin=cfg.standin)
    write_rate_info: dict | None = None
    store_rows: dict | None = None
    setup_prepare: dict | None = None
    setup_install: dict | None = None
    pci_evidence: dict | None = None
    why_not_run = (
        "an earlier step failed"  # the real reason, set where a step stops the run
    )
    probe = PgProbe(config)
    watcher: PciWatcher | None = None
    trigger: PciRestartTrigger | None = None
    upgrade_done = threading.Event()
    upgrade_info: dict | None = None

    def go(
        name: str,
        argv: list[str],
        *,
        silence: float | None,
        ceiling: float,
        where: Path = cwd,
        judged: bool = True,
        env_extra: dict[str, str] | None = None,
        record: bool = True,
    ) -> StepResult:
        shown = "".join(f"{k}={shlex.quote(v)} " for k, v in (env_extra or {}).items())
        say(f"[{from_version}] {name}: {shown}{' '.join(shlex.quote(a) for a in argv)}")
        r = run_step(
            name,
            argv,
            env={**cur["env"], **(env_extra or {})},
            cwd=where,
            silence_limit_s=silence,
            ceiling_s=ceiling,
            log_dir=logs,
        )
        say(
            f"[{from_version}] {name}: {r.status} in {r.wall_s:.1f}s (longest gap {r.longest_gap_s:.1f}s) {r.reason}"
        )
        if judged:
            steps.append(r)
        elif not r.ok and record:
            findings.append(
                f"setup step {name} {r.status}: {r.reason}; tail: {r.tail[-200:]}"
            )
        texts[name] = (
            Path(logs / f"{name}.log").read_text(errors="replace")
            if (logs / f"{name}.log").exists()
            else ""
        )
        return r

    def restart_engine() -> RestartOutcome:
        """A second shell: nx daemon service stop, then start (no --with-pg), same HOME and env."""
        done: list[dict] = []
        stopped_s: float | None = None
        for sub in ("stop", "start"):
            if sub == "start" and cfg.restart_gap_s > 0:
                # diagnosis only: a user who waits before starting the engine again, long enough
                # that a client call outlives the pooled client's stale-connection retry
                say(
                    f"[{from_version}] pci-restart: waiting {cfg.restart_gap_s:.0f}s before start"
                )
                time.sleep(cfg.restart_gap_s)
            argv = [nx, "daemon", "service", sub]
            say(
                f"[{from_version}] pci-restart-{sub}: {' '.join(argv)} (nx upgrade still running)"
            )
            rr = run_step(
                f"pci-restart-{sub}",
                argv,
                env=cur["env"],
                cwd=cwd,
                silence_limit_s=None,
                ceiling_s=PCI_RESTART_CEILING_S,
                log_dir=logs,
            )
            say(
                f"[{from_version}] pci-restart-{sub}: {rr.status} exit {rr.exit_code} in {rr.wall_s:.1f}s {rr.reason}"
            )
            done.append(
                {
                    "name": f"nx daemon service {sub}",
                    "status": rr.status,
                    "exit_code": rr.exit_code,
                    "wall_s": round(rr.wall_s, 1),
                    "reason": rr.reason,
                    "tail": strip_ansi(rr.tail)[-300:],
                }
            )
            if not rr.ok:
                return RestartOutcome(
                    f"nx daemon service {sub} {rr.status}: {rr.reason}", done, stopped_s
                )
            if sub == "stop" and watcher is not None:
                stopped_s = watcher.now()   # the anchor of "seen after the restart" (judge_pci)
        return RestartOutcome(None, done, stopped_s)

    def install_step(name, argv, env_extra, ceiling_s, record) -> StepResult:
        return go(name, argv, silence=None, ceiling=ceiling_s, judged=False, env_extra=env_extra, record=record)

    def uv_says(*args: str, timeout: float = 30.0) -> str | None:
        """One short uv command in the step environment (its HOME is the throwaway one); None when it does not answer."""
        try:
            out = subprocess.run(
                ["uv", *args], env=cur["env"], capture_output=True, text=True, timeout=timeout, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    def home_uv_cache() -> Path | None:
        said = uv_says("cache", "dir")
        return Path(said) if said else None

    def clean_tool_dir() -> None:
        """After an install that did not finish: no half-made conexus tool left for the next one to trip over."""
        uv_says("tool", "uninstall", "conexus")
        shutil.rmtree(home / ".local" / "share" / "uv" / "tools" / "conexus", ignore_errors=True)

    try:
        installed = install_cache.install_prev(
            install_step,
            version=version,
            python=cfg.python,
            root=cfg.install_cache_dir,
            platform=seed_cache.platform_tag(),
            off_reason=cfg.install_cache_off,
            ceiling_s=INSTALL_PREV_CEILING_S,
            log=lambda m: say(f"[{from_version}] {m}"),
            home_cache=home_uv_cache,
            host_uv=lambda: uv_says("--version"),
            clean=clean_tool_dir,
        )
        setup_install = installed.as_row()
        say(f"[{from_version}] install-prev: {installed.label} ({installed.seconds:.1f}s)")
        r = installed.result
        stop = not installed.ok
        if stop:
            why_not_run = f"setup step install-prev {r.status}: {r.reason}"
        elif not Path(nx).exists():
            findings.append(f"install-prev left no nx at {nx}")
            why_not_run = f"install-prev left no nx at {nx}"
            stop = True

        if not stop:
            json_path = run_dir / "prepare.json"
            prepare_t0 = time.monotonic()
            plan = seed_plan(
                cfg, version, home, lambda m: say(f"[{from_version}] {m}")
            )
            rejected: str | None = None
            missed: str | None = None
            if not isinstance(plan, str):
                cache_, key_ = plan
                res = cache_.restore(key_, run_dir, floor=cfg.rows_floor)
                if res.ok:
                    prepare = res.prepare
                    setup_prepare = {
                        "source": "cache",
                        "key": key_.name,
                        "label": (
                            f"store restored from cache {key_.name}"
                            + (f" (saved {res.saved_at[:10]})" if res.saved_at else "")
                            + (f"; {res.seeder_drift}" if res.seeder_drift else "")
                        ),
                        "saved_at": res.saved_at,
                        "pg_port": res.port,
                        "path_rows_rewritten": res.path_rows,
                        "seconds": round(res.seconds, 1),
                        "rows": res.rows,
                        "relocated_files": res.relocated.files,
                        "relocated_links": res.relocated.links,
                    }
                    say(
                        f"[{from_version}] prepare: {setup_prepare['label']} ({res.rows} rows, "
                        f"{res.seconds:.1f}s, {res.relocated.files} files and {res.relocated.links} "
                        "links rewritten to this run dir)"
                    )
                elif res.reason.startswith("no entry for this key"):
                    # nothing was rejected: the cache holds another key (a bumped SEED_FORMAT, a new engine pin)
                    missed = res.reason
                    say(f"[{from_version}] seed cache: {res.reason}: seeding in full")
                elif res.reason != "no entry":
                    rejected = res.reason
                    say(
                        f"[{from_version}] seed cache: entry {key_.name} not used ({res.reason}): "
                        "seeding in full"
                    )
            if prepare is None:
                argv = [
                    t.format(
                        uv="uv",
                        python=sys.executable,
                        work=str(run_dir),
                        prev=version,
                        json=str(json_path),
                        nx=nx,
                        collections=cfg.pci_collections,
                    )
                    for t in shlex.split(
                        prepare_template_for(
                            from_version, cfg.prepare_cmd, standin=cfg.standin
                        )
                    )
                ]
                r = go(
                    "prepare",
                    argv,
                    silence=None,
                    ceiling=PREPARE_CEILING_S,
                    where=cfg.repo,
                    judged=False,
                )
                stop = not r.ok
                if stop:
                    why_not_run = f"setup step prepare {r.status}: {r.reason}"
                else:
                    try:
                        prepare = json.loads(json_path.read_text())
                    except (OSError, ValueError) as exc:
                        findings.append(
                            f"prepare left no readable JSON at {json_path}: {exc}"
                        )
                        why_not_run = f"prepare left no readable JSON at {json_path}"
                        stop = True
                if prepare is not None and prepare.get("verdict") != "prepared":
                    findings.append(f"prepare verdict {prepare.get('verdict')!r}")
                    why_not_run = f"prepare verdict {prepare.get('verdict')!r}"
                    stop = True
                if isinstance(plan, str):
                    setup_prepare = {
                        "source": "seeded",
                        "key": None,
                        "label": f"seeded (seed cache off: {plan})",
                    }
                elif not stop and prepare is not None:
                    cache_, key_ = plan
                    saved = cache_.save(key_, run_dir, floor=cfg.rows_floor)
                    why = (
                        f"rejected: {rejected}; "
                        if rejected is not None
                        else f"{missed}; "
                        if missed is not None
                        else ""
                    )
                    label = (
                        f"seeded (cache miss, {why}saved {key_.name})"
                        if saved.saved
                        else f"seeded (cache miss, {why}not saved: {saved.reason})"
                    )
                    if saved.saved:  # a full seed on the host that holds the shared store also publishes it
                        try:
                            pub = seed_store.publish_after_save(
                                cfg.seed_cache_dir, key_.name, lambda m: say(f"[{from_version}] {m}")
                            )
                        except Exception as exc:  # noqa: BLE001 - a publish never fails a start
                            pub = seed_store.Published("failed", key_.name, f"{type(exc).__name__}: {exc}")
                        if pub is not None:
                            label += (
                                "; published to the shared store"
                                if pub.status in ("published", "exists")
                                else f"; not published: {pub.reason}"
                            )
                    setup_prepare = {
                        "source": "seeded",
                        "key": key_.name,
                        "label": label,
                        "saved": saved.saved,
                        "save_seconds": round(saved.seconds, 1),
                    }
                    say(f"[{from_version}] prepare: {label}")
                else:
                    setup_prepare = {
                        "source": "seeded",
                        "key": None,
                        "label": "seeded (the prepare step failed)",
                    }
            if setup_prepare is not None:
                setup_prepare["wall_s"] = round(time.monotonic() - prepare_t0, 1)

        # The box a user upgrades has its engine running: the old stack comes up on the old data
        # before the package moves, so the new engine's first boot happens inside `nx upgrade`.
        if not stop:
            r = go(
                "start-old",
                [nx, "daemon", "service", "start"],
                silence=None,
                ceiling=START_OLD_CEILING_S,
                judged=False,
            )
            stop = not r.ok
            if stop:
                why_not_run = f"setup step start-old {r.status}: {r.reason}"
        if not stop:
            bundle_before = bundle_state_before(config)  # what the old install's bundle holds, before anything moves
            bundle_judged = judges_bundle(scenario=bundle_scenario, before=bundle_before)
            say(
                f"[{from_version}] bundle before nx upgrade: "
                + {True: "has pg_background", False: "lacks pg_background", None: "no extracted bundle (nothing the product refreshes)"}[bundle_before]
                + ("; the refresh is judged" if bundle_judged else "; not an old-bundle start, the refresh is not judged")
            )
        if cfg.pg_major is not None:
            if stop or findings:
                raise RuntimeError(f"PG17 setup failed: {why_not_run} {findings}")
            write_verdict({"setup": setup_prepare, "prepare": prepare}, run_dir / "verdict.json")
            measured = _load_sibling("upgrade_rehearsal_pg_major").exercise(
                sys.modules[__name__], cfg, env, cwd, config, nx, probe
            )
            measured["setup"] = setup_prepare
            measured["findings"] = findings  # Includes any strays found by the finally block.
            return measured
        # From here the NEW client runs: a jar override applies to it, never to the old stack above.
        cur["env"] = engine_env(
            env,
            cfg.engine_jar,
            java_dir=_ambient_java_dir() if cfg.engine_jar else "",
        )

        sil = cfg.silence_limit_s
        upgrade_ceiling = upgrade_ceiling_for(
            from_version, cfg.upgrade_ceilings, cfg.upgrade_ceiling_override
        )
        plan = [
            (
                "package-upgrade",
                [
                    "uv",
                    "tool",
                    "install",
                    "--force",
                    "--python",
                    cfg.python,
                    cfg.target_spec,
                ],
            ),
            *(
                [(ENGINE_FIRST_STEP, None)] if variant == ENGINE_FIRST else []
            ),  # argv is resolved once the candidate is installed: its engine pin
            (
                "upgrade",
                profiled(logs, [nx, "upgrade"])
                if cfg.profile_upgrade
                else [nx, "upgrade"],
            ),
            ("doctor", [nx, "doctor"]),
            ("search", [nx, "search", cfg.sentinel_query, "-m", "5"]),
        ]
        rows_before: int | None = None
        for name, argv in plan:
            if stop:
                steps.append(
                    StepResult(name=name, status="not-run", reason=why_not_run)
                )
                continue
            if argv is None:  # the converged-engine leg: the candidate's own pinned engine, without its bundle
                pin = installed_engine_pin(home)
                if pin is None:
                    findings.append("the candidate's engine pin cannot be read, so the engine-first leg cannot run")
                    why_not_run = "the engine-first leg needs the candidate's engine pin"
                    stop = True
                    steps.append(StepResult(name=name, status="not-run", reason=why_not_run))
                    continue
                argv = engine_first_argv(nx, pin)
                # The first nx call after a version change runs the finish pass, which installs the engine AND now
                # the bundle: consume the stamp first, so install-pinned-engine is the only thing that moves.
                (config / "last_seen_version").write_text(cfg.candidate + "\n", encoding="utf-8")
                say(f"[{from_version}] engine-first: version stamp set to {cfg.candidate} (no finish pass)")
            if name == "upgrade" and variant == ENGINE_FIRST:
                # immediately before nx upgrade: the engine is the pin and the old bundle is still the old bundle
                findings.extend(
                    engine_first_findings(
                        bundle_present=bundle_has_pg_background(config),
                        engine=installed_engine_version(config),
                        pin=installed_engine_pin(home),
                    )
                )
            before: PgCounters | None = None
            if name == "upgrade" and bundle_judged:
                try:
                    seeded = seed_long_blocked_moves(probe.sql)
                except ProbeError as exc:
                    findings.append(f"old-bundle: seeding the blocked moves' retry state failed: {exc}")
                else:
                    say(f"[{from_version}] old-bundle: seeded {seeded} blocked moves at retries={SEED_TRANSIENT_RETRIES}")
                    if variant == ENGINE_FIRST and not seeded:
                        # The engine-first leg runs the pinned engine on the old bundle, so its moves are blocked.
                        findings.append("old-bundle (engine-first leg): no move was blocked on pg_background to seed")
            if name == "upgrade":
                try:
                    before = take_counters(probe.sql)
                except ProbeError as exc:
                    findings.append(f"write-rate probe failed before nx upgrade: {exc}")
                try:
                    rows_before = count_rows(probe.sql)
                except ProbeError as exc:
                    findings.append(f"row count failed before nx upgrade: {exc}")
                if pci_on and before is not None:
                    # From before the upgrade boot: every sighting of a pci_ build and its pid counts.
                    watcher = PciWatcher(probe.sql)
                    watcher.start()
                    trigger = PciRestartTrigger(
                        watcher,
                        restart_engine,
                        lambda: not upgrade_done.is_set(),
                        EngineLog(config),
                    )
                    trigger.start()
            upgrade_t0 = time.monotonic()
            pending = name == "upgrade" and upgrade_ceiling is None
            if name == ENGINE_FIRST_STEP:
                ceiling = ENGINE_FIRST_CEILING_S
            elif name != "upgrade":
                ceiling = cfg.ceilings[name]
            elif upgrade_ceiling is None:
                ceiling = UPGRADE_PENDING_HANG_GUARD_S  # never "no limit": see the pending note
            else:
                ceiling = upgrade_ceiling
            try:
                r = go(
                    name, argv, silence=None if name == ENGINE_FIRST_STEP else sil, ceiling=ceiling,
                )
            finally:
                if name == "upgrade":
                    upgrade_done.set()
            if pending:
                # Not a ceiling: a hang guard. The step is judged on silence and exit, and this start
                # can end PENDING at best.
                r.ceiling_pending = True
                r.ceiling_s = None
                if r.ok:
                    r.reason = UPGRADE_CEILING_PENDING_NOTE
                elif r.status == "ceiling":
                    r.reason = (
                        f"ran past the {UPGRADE_PENDING_HANG_GUARD_S:g}s hang guard; "
                        + UPGRADE_CEILING_PENDING_NOTE
                    )
            stop = not r.ok
            if stop:
                why_not_run = f"{name} {r.status}: {r.reason}"
            elif name == ENGINE_FIRST_STEP and not wait_until_idle(
                lambda: busy_per_product(
                    home / ".local" / "share" / "uv" / "tools" / "conexus" / "bin" / "python", config, cur["env"],
                )
            ):
                findings.append(
                    f"the engine was still busy {IDLE_WAIT_BOUND_S:g}s after {ENGINE_FIRST_STEP}: "
                    "the bundle leg defers while it works, so the leg cannot be judged"
                )
                stop = True
                why_not_run = "the engine did not go idle after the pinned engine started"
            if name == "upgrade":
                if bundle_judged:
                    bundle_after = bundle_has_pg_background(config)
                    try:
                        rows = probe.sql("select count(*) from pg_extension where extname = 'pg_background'")
                        extension_present = bool(rows and int(rows[0][0]) > 0)
                    except (ProbeError, ValueError, IndexError):
                        extension_present = None
                # The "after" readings come right after nx upgrade returns, not after the trigger's join.
                if before is not None:
                    try:
                        write_rate_info = write_rate(
                            before,
                            take_counters(probe.sql),
                            r.wall_s,
                            (prepare or {}).get("data_dir_bytes"),
                        )
                        say(f"[{from_version}] {format_write_rate(write_rate_info)}")
                    except ProbeError as exc:
                        findings.append(
                            f"write-rate probe failed after nx upgrade: {exc}"
                        )
                rows_after: int | None = None
                try:
                    rows_after = count_rows(probe.sql)
                except ProbeError as exc:
                    findings.append(f"row count failed after nx upgrade: {exc}")
                store_rows = {"before": rows_before, "after": rows_after}
                findings.extend(
                    store_rows_findings(rows_before, rows_after, floor=cfg.rows_floor)
                )
            if name == "upgrade" and trigger is not None:
                # A restart that began during nx upgrade is given time to finish before doctor starts.
                if not trigger.join(PCI_RESTART_JOIN_S):
                    findings.append(
                        "the PCI restart was still running long after nx upgrade ended"
                    )
                rec = trigger.record
                if rec is not None and rec.done_clock is not None:
                    upgrade_info = upgrade_after_restart(
                        r,
                        logs / "upgrade.chunks.jsonl",
                        rec.at_clock - upgrade_t0,
                        rec.done_clock - upgrade_t0,
                    )
            if name == "package-upgrade" and not stop:
                v = go(
                    "version-check",
                    [nx, "--version"],
                    silence=None,
                    ceiling=VERSION_CHECK_CEILING_S,
                    judged=False,
                )
                bad = version_findings(texts.get("version-check", ""), cfg.candidate)
                if not v.ok or bad:
                    findings.extend(bad)
                    stop = True
                    why_not_run = (
                        bad[0] if bad else f"nx --version {v.status}: {v.reason}"
                    )
        if pci_on:
            record = trigger.record if trigger is not None else None
            if watcher is None or (stop and record is None):
                steps.append(
                    StepResult(
                        name=PCI_STEP,
                        status="not-run",
                        reason=why_not_run
                        if watcher is not None or stop
                        else "no PG reading before nx upgrade",
                    )
                )
            else:
                rep_ = run_pci_check(
                    watcher=watcher,
                    sql=probe.sql,
                    record=record,
                    engine_log=EngineLog(config),
                    expected=expected_pci_indexes(prepare or {}),
                    end_bound_s=cfg.pci_end_bound_s,
                    note=lambda m: say(f"[{from_version}] {PCI_STEP}: {m}"),
                    upgrade=upgrade_info,
                    key_aware=is_pre_pci(from_version),
                )
                pci_evidence = rep_.evidence
                steps.append(
                    StepResult(
                        name=PCI_STEP,
                        status="ok" if rep_.passed else "failed",
                        wall_s=rep_.wall_s,
                        reason="" if rep_.passed else "see findings",
                    )
                )
                findings.extend(f"{PCI_STEP}: {w}" for w in rep_.findings)
    finally:
        with protected_cleanup():
            upgrade_done.set()
            if trigger is not None:
                trigger.cancel()
                trigger.join(PCI_RESTART_JOIN_S)
            if watcher is not None:
                watcher.stop()
                if pci_evidence is None:
                    # The check did not run (an earlier step failed): the builds the watcher saw are still
                    # evidence of what the upgrade left running.
                    hist = watcher.history()
                    pci_evidence = {
                        "not_run": True,
                        "builders": _builders(hist),
                        "timeline": _timeline(hist),
                    }
            if Path(nx).exists():
                go(
                    "cleanup-service",
                    [nx, "daemon", "service", "stop", "--with-pg"],
                    silence=None,
                    ceiling=CLEANUP_CEILING_S,
                    judged=False,
                )
                go(
                    "cleanup-worker",
                    [
                        nx,
                        "daemon",
                        "aspect-worker",
                        "stop",
                        "--config-dir",
                        str(config),
                    ],
                    silence=None,
                    ceiling=CLEANUP_CEILING_S,
                    judged=False,
                )
            reaped = _reap_postmasters(run_dir)
            findings.extend(n for n in reaped if n.startswith("stray postmaster"))
            for n in reaped:
                say(f"[{from_version}] {n}")
            # one store on disk at a time: freed once nothing is alive over it, unless kept
            if cfg.keep_work:
                say(
                    f"[{from_version}] --keep-work: the store under {run_dir} is kept, not reclaimed"
                )
            elif not reaped:
                for note in reclaim_store(config, run_dir):
                    say(f"[{from_version}] {note}")

    # A setup failure is already in findings; a step breach is in the step. Add non-vacuity only
    # when the prepare produced something to judge.
    if prepare is not None:
        findings.extend(
            nonvacuity_findings(
                prepare,
                steps,
                floor=cfg.rows_floor,
                doctor_text=texts.get("doctor", ""),
                search_text=texts.get("search", ""),
                sentinel_expect=cfg.sentinel_expect,
                upgrade_text=texts.get("upgrade", ""),
                required_steps=JUDGED_STEPS + ((PCI_STEP,) if pci_on else ()),
            )
        )
    upgrade_ok = any(s.name == "upgrade" and s.ok for s in steps)
    if bundle_judged and upgrade_ok:
        findings.extend(
            bundle_refresh_findings(
                before=bundle_before, after=bundle_after, extension=extension_present,
                doctor_text=texts.get("doctor", ""), variant=variant,
            )
        )
    doctor_step = next((s for s in steps if s.name == "doctor"), None)
    findings.extend(
        engine_identity_findings(
            texts.get("doctor", ""),
            expected=cfg.expected_engine,
            doctor_ok=doctor_step is not None and doctor_step.ok,
            engine_jar=cfg.engine_jar,
        )
    )
    verdict = build_verdict(
        from_version=from_version,
        target=cfg.target_label,
        steps=steps,
        findings=findings,
        prepare=prepare,
        floor=cfg.rows_floor,
        write_rate=write_rate_info,
        pci_check=pci_evidence,
        engine_jar=cfg.engine_jar,
        store_rows=store_rows,
        engine=serving_engine_from_doctor(texts.get("doctor", "")),
        setup={k: v for k, v in (("install", setup_install), ("prepare", setup_prepare)) if v is not None} or None,
        pre_pci_rung=pre_pci_rung_report(from_version, texts.get("upgrade", ""), upgrade_ok=upgrade_ok),
        data_move_phases=data_move_phases(texts.get("upgrade", "")),
        data_move_wait_s=data_move_wait_seconds(texts.get("upgrade", "")),
        upgrade_step_seconds=step_rows(texts.get("upgrade", "")),
        data_move_split_check=data_move_split_check(texts.get("upgrade", "")),
    )
    write_verdict(verdict, run_dir / "verdict.json")
    say(format_table(verdict))
    say(verdict_line(verdict))
    return verdict


# --- command line ----------------------------------------------------------------------------


def _wheel_version(path: Path) -> str:
    m = re.match(r"conexus-([^-]+)-", path.name)
    if not m:
        raise RehearsalError(f"cannot read a version from the wheel name {path.name!r}")
    return m.group(1)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--work",
        type=Path,
        required=True,
        help="work dir; one from-<version> subdir per run",
    )
    ap.add_argument("--pg-major", action="store_true", help="measure 8.11.0 PG17 migration and validation rollback separately")
    tgt = ap.add_mutually_exclusive_group(required=True)
    tgt.add_argument(
        "--target-wheel", type=Path, help="the candidate: a built conexus wheel"
    )
    tgt.add_argument(
        "--target-release",
        metavar="X.Y.Z",
        help="the candidate: a published conexus version",
    )
    ap.add_argument(
        "--from-version",
        default="both",
        metavar="X.Y.Z[+engine-first]|both",
        help="previous release to start from, or a comma list of them (a part of the parallel gate: "
        "upgrade_rehearsal_merge.py combines the parts). 'both' (the release-gate default) runs the newest published "
        f"version below the candidate and, for "
        f"a candidate above {OLD_BUNDLE_VERSION}, the two old-bundle starts ({OLD_BUNDLE_VERSION}, then "
        f"{OLD_BUNDLE_VERSION}+{ENGINE_FIRST}: install-binary of the candidate's pinned engine without its "
        "bundle, then nx upgrade), each in its own work dir with its own table and verdict. "
        f"Neither {PRE_PCI_VERSION} (the PCI keep check) nor the last published 7.x is in 'both' (Sam 2026-12-17); name one to run it by hand",
    )
    ap.add_argument(
        "--expect-engine",
        metavar="X.Y.Z",
        help="the engine tag this rehearsal must run (engine-release Step 5b.1): refuse before any start "
        "when the candidate wheel pins another, and check each start's nx doctor names it",
    )
    ap.add_argument(
        "--published-versions",
        help="comma-separated override for the PyPI listing (offline use)",
    )
    ap.add_argument(
        "--prepare-cmd",
        default=None,
        help=f"command that builds the old state; placeholders {{work}} {{prev}} {{json}} "
        f"{{nx}} {{uv}} {{python}}. Default: {REAL_PREPARE_CMD}",
    )
    ap.add_argument(
        "--standin",
        action="store_true",
        help="use the small stand-in prepare (a few hundred documents) instead of the real "
        "seeder, with its own sentinel and a floor of %d rows" % STANDIN_ROWS_FLOOR,
    )
    ap.add_argument(
        "--rows-floor",
        type=int,
        default=None,
        help=f"minimum prepared rows (default {DEFAULT_ROWS_FLOOR})",
    )
    ap.add_argument("--sentinel-query", default=None)
    ap.add_argument(
        "--sentinel-expect", default=None, help="text the search output must contain"
    )
    ap.add_argument("--silence-limit", type=float, default=DEFAULT_SILENCE_LIMIT_S)
    ap.add_argument("--package-ceiling", type=float, default=PACKAGE_UPGRADE_CEILING_S)
    ap.add_argument(
        "--upgrade-ceiling",
        type=float,
        default=None,
        help="one nx upgrade ceiling for every start (default: the per-start table, "
        "UPGRADE_CEILINGS_S; a non-default run is not the release gate)",
    )
    ap.add_argument("--doctor-ceiling", type=float, default=DOCTOR_CEILING_S)
    ap.add_argument("--search-ceiling", type=float, default=SEARCH_CEILING_S)
    ap.add_argument(
        "--engine-jar",
        default=None,
        metavar="PATH",
        help="a built engine jar (NEXUS_SERVICE_JAR) for every step from start-old on, e.g. one "
        "built from the restart fix; default: the NEXUS_SERVICE_JAR of this process, else the "
        "wheel's pinned engine",
    )
    ap.add_argument(
        "--pci-restart-check",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=f"the PCI keep check (restart the engine mid-build, judge by pid); default on for a "
        f"start older than {PCI_FIRST_VERSION}",
    )
    ap.add_argument(
        "--restart-gap",
        type=float,
        default=0.0,
        help="diagnosis only: seconds the PCI check's second-shell restart waits between nx daemon "
        "service stop and start (an outage longer than the client's stale-connection retry)",
    )
    ap.add_argument(
        "--profile-upgrade",
        action="store_true",
        help="diagnosis only: run nx upgrade under py-spy record --idle --format chrometrace, so each "
        "silent stretch can be matched to its stack samples (logs/upgrade.pyspy.json)",
    )
    ap.add_argument(
        "--pci-collections",
        type=int,
        default=PCI_COLLECTIONS_DEFAULT,
        help="large collections the pre-PCI prepare seeds (one pci_ build each, ~30 s; "
        "default %(default)s so a queue exists)",
    )
    ap.add_argument("--pci-end-bound", type=float, default=PCI_END_STATE_BOUND_S)
    ap.add_argument(
        "--no-seed-cache",
        action="store_true",
        help="seed every start in full instead of restoring a cached prepared store (the cache is "
        "on by default; it changes only the preparation, never what is judged, and a run that "
        "turns it off is not the release gate like any other non-default setting)",
    )
    ap.add_argument(
        "--no-install-cache",
        action="store_true",
        help="install each previous client from PyPI with uv's own cache only, instead of from a baked wheel cache "
        "when this host holds one (the cache is on by default; install-prev is a setup step and the same published "
        "version is installed either way, but a run that turns it off is not the release gate like any other "
        "non-default setting, as with --no-seed-cache)",
    )
    ap.add_argument(
        "--keep-work",
        action="store_true",
        help="keep each start's PG store (base, pg_wal) instead of freeing it once the start has "
        "its verdict; changes nothing that is judged, so it is not a non-default setting",
    )
    ap.add_argument(
        "--run-id",
        default=None,
        help="the id the parallel script gives every part of one run; recorded in the verdict, "
        "and the merge refuses parts of different runs (changes nothing that is judged)",
    )
    ap.add_argument(
        "--json-out",
        type=Path,
        help="combined verdict file (default WORK/verdict.json)",
    )
    return ap


#: Options that never change what is judged: where the work goes, what the candidate is, where the
#: combined verdict is written, whether the stores are kept.
_NEUTRAL_DESTS = frozenset(
    {"work", "target_wheel", "target_release", "json_out", "keep_work", "help",
     # --expect-engine only adds a refusal and a check; it relaxes nothing
     "expect_engine", "run_id"}
)


def non_default_flags(
    ap: argparse.ArgumentParser, args: argparse.Namespace
) -> list[str]:
    """The options set to anything but their default: each one can relax or change what the gate
    proves, so a run that used one is not the release gate."""
    out: list[str] = []
    for action in ap._actions:
        if not action.option_strings or action.dest in _NEUTRAL_DESTS:
            continue
        value = getattr(args, action.dest, action.default)
        if value == action.default:
            continue
        negated = isinstance(action, argparse.BooleanOptionalAction) and value is False
        out.append(action.option_strings[1 if negated else 0])
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    install_exit_handlers()
    repo = Path(__file__).resolve().parent.parent
    try:
        if args.target_wheel is not None:
            wheel = args.target_wheel.resolve()
            if not wheel.is_file():
                raise RehearsalError(f"no wheel at {wheel}")
            candidate, spec, label = (
                _wheel_version(wheel),
                str(wheel),
                f"wheel {wheel.name}",
            )
        else:
            candidate, spec, label = (
                args.target_release,
                f"conexus=={args.target_release}",
                f"conexus {args.target_release}",
            )
        engine_jar = resolve_engine_jar(
            args.engine_jar or os.environ.get("NEXUS_SERVICE_JAR")
        )
        published = (
            args.published_versions.split(",")
            if args.published_versions
            else fetch_published_versions()
        )
        if args.target_wheel is not None and candidate in published:
            raise RehearsalError(
                f"candidate {candidate} is already published on PyPI: the version bump was skipped "
                "(the rehearsal would upgrade from a release to itself)"
            )
        versions = resolve_from_versions(
            args.from_version, published, candidate=candidate
        )
        # The engine the candidate's nx upgrade installs; each start checks doctor names it.
        expected_engine = (
            engine_pin_of_wheel(args.target_wheel.resolve()) if args.target_wheel is not None else None
        )
        if args.expect_engine:
            want = re.sub(r"^(engine-service-)?v", "", args.expect_engine.strip())
            if not re.fullmatch(r"\d+\.\d+\.\d+", want):
                raise RehearsalError(f"--expect-engine {args.expect_engine!r} is not X.Y.Z")
            if expected_engine is not None and expected_engine != want:
                raise RehearsalError(
                    f"the candidate wheel pins engine v{expected_engine}, not v{want}: bump "
                    "REQUIRED_ENGINE_VERSION in the tree first (engine-release Step 5b.1)"
                )
            expected_engine = want
        if (draft := os.environ.get("NX_ENGINE_FROM_DRAFT")) and draft != f"engine-service-v{expected_engine}":
            raise RehearsalError(  # a draft of any other tag goes unused, and the line would still name it
                f"NX_ENGINE_FROM_DRAFT names {draft}, but the candidate wheel pins "
                f"{'engine v' + expected_engine if expected_engine else 'no engine this run can read (give --target-wheel)'}"
            )
    except RehearsalError as exc:
        say(f"{GATE_MARK} NOT RUN: {exc}", err=True)
        return EXIT_NOT_RUN

    # what the parallel gate's merge compares across parts (upgrade_rehearsal_merge.py)
    part = _load_sibling("upgrade_rehearsal_merge").part_record(
        repo, args, candidate=candidate, engine_pin=expected_engine, published=published, versions=versions
    )
    flags = non_default_flags(ap, args)
    if engine_jar and "--engine-jar" not in flags:
        flags.append("--engine-jar")  # NEXUS_SERVICE_JAR in the environment counts too
    if args.standin:
        prepare_cmd = args.prepare_cmd or STANDIN_PREPARE_CMD
        floor = args.rows_floor if args.rows_floor is not None else STANDIN_ROWS_FLOOR
        query = args.sentinel_query or STANDIN_SENTINEL_QUERY
        expect = args.sentinel_expect or STANDIN_SENTINEL_EXPECT
    else:
        prepare_cmd = args.prepare_cmd or REAL_PREPARE_CMD
        floor = args.rows_floor if args.rows_floor is not None else DEFAULT_ROWS_FLOOR
        query = args.sentinel_query or SENTINEL_QUERY
        expect = args.sentinel_expect or SENTINEL_EXPECT

    seed_inputs = seed_format.seeder_files(Path(__file__).resolve().parent, standin=args.standin)
    seed_off: str | None = None
    if args.no_seed_cache:
        seed_off = "--no-seed-cache"
    elif args.prepare_cmd:
        seed_off = "a custom --prepare-cmd, whose inputs are not known"
    cfg = Config(
        work=args.work.resolve(),
        repo=repo,
        target_spec=spec,
        target_label=label,
        candidate=candidate,
        prepare_cmd=prepare_cmd,
        rows_floor=floor,
        sentinel_query=query,
        sentinel_expect=expect,
        silence_limit_s=args.silence_limit,
        ceilings={
            "package-upgrade": args.package_ceiling,
            "doctor": args.doctor_ceiling,
            "search": args.search_ceiling,
        },
        upgrade_ceiling_override=args.upgrade_ceiling,
        standin=args.standin,
        engine_jar=engine_jar,
        expected_engine=expected_engine,
        pci_check=args.pci_restart_check,
        pci_collections=args.pci_collections,
        pci_end_bound_s=args.pci_end_bound,
        profile_upgrade=args.profile_upgrade,
        restart_gap_s=args.restart_gap,
        keep_work=args.keep_work,
        seed_cache_dir=None if seed_off else seed_cache.default_cache_root(),
        seed_cache_off=seed_off,
        seed_inputs=seed_inputs,
        install_cache_dir=None if args.no_install_cache else install_cache.default_root(),
        install_cache_off="--no-install-cache" if args.no_install_cache else None,
    )
    cfg.work.mkdir(parents=True, exist_ok=True)
    if args.pg_major:
        major = _load_sibling("upgrade_rehearsal_pg_major")
        if flags != ["--pg-major"] or not args.target_wheel or not expected_engine or draft:
            ap.error("--pg-major requires a candidate wheel, default real seed and automatic starts")
        return major.run_pair(sys.modules[__name__], cfg, args.json_out or cfg.work / "verdict.json", major.Options(False), part=part)
    say(f"upgrade rehearsal: candidate {label}; starting from {', '.join(versions)}")
    if expected_engine:
        say(f"the candidate pins engine v{expected_engine}; each start checks nx doctor names it")
    for v in versions:
        c = upgrade_ceiling_for(v, cfg.upgrade_ceilings, cfg.upgrade_ceiling_override)
        say(
            f"upgrade ceiling for {v} ({start_kind(v)}): "
            + (
                f"{c:g} s"
                if c is not None
                else f"PENDING ({UPGRADE_CEILING_PENDING_NOTE})"
            )
        )
    if flags:
        say(f"NOT THE RELEASE GATE: non-default settings: {', '.join(flags)}")
    if engine_jar:
        say(f"engine jar override (from start-old on): {engine_jar}")
    verdicts = [rehearse(v, cfg) for v in versions]
    word, line, code = gate_result(verdicts, flags)
    write_verdict(
        {
            "passed": word == "PASSED",
            "result": word,
            "exit_code": code,
            "non_default_flags": flags,
            "runs": verdicts,
            "part": part,
        },
        args.json_out or cfg.work / "verdict.json",
    )
    say("== combined ==")
    for v in verdicts:
        say(verdict_line(v))
    say(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
