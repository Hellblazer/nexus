#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-igea9; scripts/git-push-develop.sh
# class: A
"""The push-time check gate of ``scripts/git-push-develop.sh`` (nexus-igea9, Sam 2026-11-22).

Five develop reds in one day (a write-seam 422, the wire ledger, the cloud-leg routes, the plugin ledger, a size
ceiling) each came from a check that was not run, or was run against the working tree instead of the pushed tree. This
runs the checks a push's diff reaches, against the TIP's tree, and refuses the push on a red.

The tip's tree is materialised as a detached git worktree (so ``git tag`` and history work for the ledger checks, which
read both) and removed on every exit path. The outbound diff selects the checks:

==============  ====================================================================  ===========================
check           selected by                                                           runs
==============  ====================================================================  ===========================
file-size       always                                                                scripts/file_size_ratchet.py check --report-exit
changelog       always                                                                scripts/changelog_fold.py check
changelog-      always (report only)                                                  scripts/changelog_coverage.py over the
coverage                                                                              outbound range base..tip
context-budget  always (under a second); a path context_budgets.py covers (.md           scripts/context_budgets.py check --report-exit
                under <plugin>/skills|agents|commands|resources of conexus, sn,
                prose-edit, tool-spill, its ceilings file, the script) is named
wire-ledger     what check_wire_contract_pairing.py treats as wire (service/, the    scripts/check_wire_contract_pairing.py
                client http_* and indexer modules, tests with a raw envelope), or
                the ledger docs/wire-contract-pending.md itself
cloud-leg       docs/ (the ledger is under it)                                       tests/scripts/test_cloud_leg.py
pg-cluster      the throwaway-cluster setup: tests/_engine_substrate.py,              tests/test_integration_pg_cluster.py
                _tenant_drop.py, _child_process.py, _ddl_cluster_sites.py,            (-m "not slow": the integration marker
                _tmp_root.py, that test file, or any changed tests/ .py that          is not excluded; no engine needed)
                names pg_data_tempdir( / integration_pg_conf( / THROWAWAY_FSYNC_CONF
ruff            a .py file under src/ (CI's ruff job lints src/ and nothing else),   uvx ruff@<the pin in ci.yml> check over the
                or pyproject.toml / .github/workflows/ci.yml (the config and pin)     changed src .py files the tip still has, or
                                                                                      all of src/ when the config or the pin changed
plugin-ledger   conexus/, sn/, tool-spill/, prose-edit/, marketplace.json             tests/test_plugin_release_drift_ledger.py
                                                                                      (NX_REQUIRE_PLUGIN_DRIFT_CHECK=1: a tagless
                                                                                      tree fails instead of skipping)
docs-readers    docs/ (heavy: a PROOF, never a live run)                             proof of scripts/select_docs_reader_tests.py
write-seam      ci.yml's write-seam-gate path filter (heavy: a PROOF)                 proof of the write-seam pytest
==============  ====================================================================  ===========================

ruff (Sam, 2026-11-28; the develop red on 608cd7f0fe was a PLC0415 at src/nexus/_install/_nx_dispatch.py:101 that only CI's ruff job caught) ENFORCES:
any ruff finding refuses. It lints the changed ``src/**/*.py`` files the tip's tree still has, from inside that tree, so the pushed
pyproject ``[tool.ruff]`` applies (``--force-exclude`` keeps its excludes), with the ruff version CI pins: read from the tip's
``.github/workflows/ci.yml`` (``uvx ruff@X.Y.Z check src/``), and a tip with no such line is a refusal, not a guess. tests/ and scripts/
stay out, as in CI. A ruff CRASH refuses too, and says so: a missing uvx, a ruff that cannot fetch or start, a bad config (exit 2), and any
nonzero exit without a finding. A diff that only deletes src files passes with a ``PUSH_CHECK_NOTE ruff examined nothing`` line.
A push that changes ``pyproject.toml`` or ``.github/workflows/ci.yml`` (the rules and the pin) selects ruff even with no src file, and then
lints all of ``src/`` as CI does, because CI lints all of it under the new rules. Ruff prints ``All checks passed!`` and exits 0 after
``warning: Failed to lint <file>`` (a dangling symlink named ``*.py``): that refuses. After ``warning: No Python files found`` (every named
file excluded by the pushed config) it passes, and the note says the config excluded them, never that they were linted.

stress-new-tests (nexus-zzbtl.8) is REPORT MODE only and is not in ORDER (so it has no ``--skip`` key: nothing in it refuses): a push that
adds or changes ``test_*.py`` files with no ``--proof`` from ``scripts/stress_new_tests.py`` for the tip's tree prints
``PUSH_CHECK_REPORT stress-new-tests ...`` with the lab-remote commands that make one, and ``reported=stress-new-tests`` (``scripts/_push_check_stress.py``,
imported inside ``run_stress_leg`` so a fault loading it is a ``PUSH_CHECK_NOTE``, never a gate failure). An accepted proof prints ``PUSH_PROOF_ACCEPTED``.

A heavy leg needs ``--proof <status file>``: the JSON ``scripts/watched_pytest.py --status`` writes, which now carries the
tree sha it ran on (``tree``), whether the checkout was clean (``tree_dirty``) and pytest's summary line. A proof counts
only when its tree is the tip's tree (a docs-readers proof of another tree: below), the run was clean, its command is the leg's command (every selected file, the
markers CI uses, no option that narrows the run, exactly one ``-m``), the state is ``passed`` and the summary shows enough
tests passing and none failed, erroring or (for the write-seam, whose prerequisite skip is how it goes vacuous) skipped. An
accepted proof is printed (tree, start, duration, host) and its particulars go into the push record.

A docs-readers proof of ANOTHER tree is carried across a rebase (Sam, 2026-12-16; the rule is ``scripts/_push_proof_carry.py``)
when the proof carries ``head`` (the commit ``watched_pytest.py`` ran on) and: the proof's ``tree`` is that commit's tree; every
other check of the proof holds for its own tree (clean, passed, whole command, counts, floor); the proof's base (merge-base of
``head`` and ``--base``) is an ancestor of the tip's base (merge-base of ``--tip`` and ``--base``); and the commits from each base
to its end are non-empty, hold no merge and have the same ``git patch-id --verbatim`` sequence (same patches, same order,
whitespace counted). Then ``PUSH_PROOF_CARRIED docs-readers from tree X to tree Y, N upstream commits`` is printed before the
``PUSH_PROOF_ACCEPTED`` line (and the push record names it), and a proof of the tip's own tree outranks a carried one whatever the
``--proof`` order. A refusal appends ``not carried across the rebase: <the condition that failed>``. A proof without ``head`` and
the write-seam proof keep the exact-tree rule.
A carried proof does not show that the docs readers pass over the new upstream commits, from any upstream commit (code included,
since the readers read src, tests and service); a clash then shows up as a develop CI red, in the shard matrix on a code push or in
test-docs-readers on a docs-only push. That is the risk Sam took on. What still forces a rerun: a changed own patch (whitespace
included), an extra, missing or reordered own commit, a merge among the own commits, an upstream edit within a hunk's context
lines (the patch id hashes context), a new docs-reader test file upstream (the proof must name every file the tip's selector
picks), and a proof made before the head stamp.

wire-ledger REPORTS and does not refuse (RDR-258 Phase 2, nexus-2jomg.3): its exit 1 (an undeclared both-halves commit, or a stale
ledger entry) prints ``PUSH_CHECK_REPORT wire-ledger ...`` with the script's output and the push goes on, ``PUSH_CHECKS_PASSED`` carrying
``reported=wire-ledger``. The release PR into main (the lint bucket's pairing test, ``NX_WIRE_PAIRING_MODE``) and the engine release
(``scripts/check_engine_release_pairing.py``) still block it. Only an exit 1 whose output carries the check's own finding header
(``UNDECLARED (n)`` or ``STALE (n)`` at the start of a line) is a finding: any other exit 1 (a traceback from a crashed script), its exit
2 ("could not read git"), a missing script, a timeout and a pass without its marker are refusals, as for every other check.

file-size and context-budget are REPORT MODE with an alarm line (RDR-258 Phase 3, nexus-2jomg.4, Sam 2026-11-28: option B). Each runs
with ``--report-exit``: every item (a listed file that grew, shrank or went stale, a context file that grew) is printed as a
``PUSH_CHECK_REPORT`` block with the check's value line and the push goes on, ``PUSH_CHECKS_PASSED`` carrying ``reported=file-size`` or
``reported=context-budget``. The push is refused (exit 10, no header) only for a total above the alarm line or a NEW file (an over-cap
file with no exceptions entry, a context file with no entry). Same rule as the wire ledger: only an exit 1 whose output carries the
check's own header (``FILE_SIZE_REPORT (n)`` or ``CONTEXT_BUDGET_REPORT (n)`` at the start of a line) is a report; a traceback's exit 1
refuses. Both scripts import ``tests/_report_mode.py``, so it is a needed file (a tip without it is refused: the gate cannot load the context script, or finds the helper missing).

A selected check whose script is missing from the tip, or whose run passes without the marker a real run prints (a
vacuous pass), or a pytest check that skips any test (except the one named opt-in skip of the cloud-leg file), is a refusal,
never a skip. ``--skip NAME=REASON`` overrides one check, on the record: the reason is
printed as ``PUSH_CHECK_SKIPPED NAME reason=...`` (the push script hands those lines to ``nx ci record-push``).

changelog-coverage lists each outbound commit that changes shipped code and has no changelog fragment naming its bead (Sam, 2026-11-28,
RDR-258 Phase 4 step 2): its ``default_mode`` is ``report``, so a finding is relayed as ``PUSH_CHECK_REPORT`` lines and the push goes on.
On the release PR into main the fragment FORMAT check (``changelog_fold.py check``) blocks and the coverage listing reports (ci.yml's
release-ledger-gate). A crash, its exit 2 ("could not read git"), a missing script, a timeout, a pass without its marker, and an exit 10
that is not the script's own "examined nothing" (a ``LEDGER-VACUOUS`` line) on a range of merge commits only, all refuse, as for every other
check. Two ranges that examined nothing pass with a ``PUSH_CHECK_NOTE changelog-coverage examined nothing: ...`` line: a range of merge
commits only (a release back-merge: the script exits 10 and the gate checks the range itself with git) and a range of release-preparation
or revert commits only (the script exits 0 and says so in its summary line).

The changelog, changelog-coverage, cloud-leg and plugin-ledger checks also take a MODE (RDR-258 Phase 4, scripts/ledger_mode.py): block, or report
(a finding is listed as ``PUSH_CHECK_REPORT`` lines, at most eight per check and then a ``+N more`` line, and not refused). The mode is the
spec's ``default_mode`` (report for all four, since RDR-258 Phase 4 step 2) or, with ``--ledger-report REASON``, report on the record: each selected ledger check prints
``PUSH_CHECK_LEDGER_MODE NAME mode=... source=default|flag [reason=...]`` and the push script records a ``source=flag`` one as
``NAME-report=REASON``. ``NX_LEDGER_MODE`` in the environment is ignored (``PUSH_CHECK_NOTE`` says so): a variable left exported
demotes nothing. A check that reports, by either route above, is named on ``PUSH_CHECKS_PASSED`` as ``reported=NAME`` (one path,
``_print_report``).

STAGE 0 (nexus-zzbtl.1): ``scripts/stage0_checks.py`` runs the light legs above (file-size, changelog, context-budget, ruff, wire-ledger)
before the push script's scope audit, hold and lock, and hands what it did over in a file keyed by the tip commit, its tree and the base
(``--stage0-results FILE``, ``scripts/stage0_handover.py``). A leg green in it for this tip, tree and base is not run again: ``ran=`` names
it as ``NAME(stage0)``. Any other key, an untrusted file (a link, another owner, group- or world-writable) or no file hands over nothing,
and every leg runs as before.

Exit codes: 0 every selected check passed (or was skipped by name, or reported), 14 a refusal (``PUSH_REFUSED_<CHECK>`` lines on standard
output, each with the command to reproduce it), 15 the gate could not run (``PUSH_REFUSED_CHECK_GATE_ERROR``). Nothing
here passes silently on a fault. A checkout whose remote branch has no ``scripts/file_size_ratchet.py`` is not armed:
one ``PUSH_CHECKS_SKIPPED`` line on stderr and exit 0 (the base decides, so a push cannot disarm the gate by deleting it).

Stdlib only, Python 3.11 or newer (the wire check reads ``tomllib``): the push script picks the interpreter.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import ledger_mode
import stage0_handover

EXIT_OK = 0
EXIT_REFUSED = 14
EXIT_GATE_ERROR = 15

#: The check a branch must carry for the gate to be armed on it.
ARMING_SCRIPT = "scripts/file_size_ratchet.py"
LEDGER_PATH = "docs/wire-contract-pending.md"
PLUGIN_ROOTS = ("conexus/", "sn/", "tool-spill/", "prose-edit/", "codex/")
PLUGIN_FILES = (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json")

#: ci.yml's write-seam-gate ``seam`` path filter (the dorny/paths-filter list). tests/scripts/test_push_check_gate.py parses
#: ci.yml and fails when this drifts from it.
WRITE_SEAM_EXACT = (
    "src/nexus/db/http_vector_client.py",
    "service/src/main/java/dev/nexus/service/http/VectorHandler.java",
    "service/src/main/java/dev/nexus/service/http/AuthFilter.java",
    "service/src/main/java/dev/nexus/service/vectors/PgVectorRepository.java",
    "service/src/main/java/dev/nexus/service/db/CatalogRepository.java",
    "service/src/main/java/dev/nexus/service/http/CatalogHandler.java",
    "src/nexus/catalog/http_catalog_client.py",
    "src/nexus/corpus.py",
    "src/nexus/chunk_identity.py",
    "tests/db/test_write_seam_gate_integration.py",
    "tests/db/test_http_combined_query_integration.py",
    "scripts/assert_write_seam_ran.py",
    "tests/db/conftest.py",
    "tests/db/_service_fixture.py",
    ".github/workflows/ci.yml",
    "uv.lock",
    "pyproject.toml",
    "service/pom.xml",
)
WRITE_SEAM_PREFIXES = (
    "service/src/main/resources/db/changelog/",
    ".github/actions/maven-cache/",
)
WRITE_SEAM_TESTS = (
    "tests/db/test_write_seam_gate_integration.py",
    "tests/db/test_http_combined_query_integration.py",
)

PYTEST_BASE = ("-m", "pytest", "-p", "no:cacheprovider", "-q", "-rs", "-o", "addopts=")
FAST_MARKERS = "not integration and not slow"
#: The docs-readers marker CI runs: a selected file's class-A tests (RDR-258 report mode) run in test-class-a-report instead.
DOCS_READERS_MARKERS = f"{FAST_MARKERS} and not class_a"
DEFAULT_CHECK_TIMEOUT_S = 300
#: pg-cluster (halcyon, after the develop red on 2776c549e3): tests/test_integration_pg_cluster.py pins the exact lines of the
#: throwaway clusters' postgresql.conf and the census of every file that makes one. 96 of its 99 tests run in the default loop
#: and 3 in the lint bucket, so a push that changed the conf (a new line in THROWAWAY_FSYNC_CONF) reached develop red. It needs no
#: engine and no PG bundle (injected mount tables, fake process trees), so it runs live (99 tests, about 20 s), with the
#: integration marker NOT excluded (``-m "not slow"``): if a test there ever needs an engine, it is a proof leg instead.
CLUSTER_CENSUS = "tests/test_integration_pg_cluster.py"
CLUSTER_MARKERS = "not slow"
CLUSTER_PATHS = frozenset({
    "tests/_engine_substrate.py", "tests/_tenant_drop.py", "tests/_child_process.py", "tests/_ddl_cluster_sites.py",
    "tests/_tmp_root.py", CLUSTER_CENSUS,
})
#: A changed test that makes a throwaway cluster, applies its conf or names the conf constant selects the census too.
CLUSTER_CONTENT = r"pg_data_tempdir\(|integration_pg_conf\(|apply_reloadable_throwaway_conf\(|THROWAWAY_FSYNC_CONF"
#: What scripts/context_budgets.py covers when the tip's copy cannot be read (the script itself is reported missing then).
CONTEXT_PLUGINS = ("conexus", "sn", "prose-edit", "tool-spill")
CONTEXT_CEILINGS = "tests/fixtures/context-budgets.txt"
CONTEXT_SCRIPT = "scripts/context_budgets.py"
#: The stdlib-only report-mode helper both scripts import (RDR-258 Phase 3); a tip without it cannot run either check.
REPORT_HELPER = "tests/_report_mode.py"
LEDGER_MODE_SCRIPT = "scripts/ledger_mode.py"
#: Findings a passing report-mode check relays, per check; the rest are a "+N more" line (the plugin ledger can list hundreds).
MAX_REPORT_FINDINGS = 8
MAX_REPORT_LINES = 40
MAX_REPORT_CHARS = 3500
#: ruff: CI's ruff job (ci.yml, job ``lint``) runs ``uvx ruff@<pin> check src/``; the pin is read from the tip's copy of that file.
RUFF_WORKFLOW = ".github/workflows/ci.yml"
RUFF_PIN = re.compile(r"\buvx\s+ruff@(\d+\.\d+\.\d+)\s+check\s+src/")
RUFF_FINDING = re.compile(r"^Found \d+ errors?\.", re.M)
#: What ruff reports with exit 0 and "All checks passed!" when it did NOT lint what it was given: a file it could not read (a dangling
#: symlink named *.py) and a file list the pushed config excludes entirely.
RUFF_FAILED_TO_LINT = re.compile(r"^warning: Failed to lint ", re.M)
RUFF_NO_FILES = re.compile(r"^warning: No Python files found", re.M)
#: A push that changes the ruff config (pyproject.toml) or the pin (ci.yml) changes what CI lints under: it lints all of src/, as CI does.
RUFF_CONFIG_PATHS = ("pyproject.toml", RUFF_WORKFLOW)
#: The files a config-only (or config-and-src) push hands the ruff check: ``src/`` as a whole, then the config paths the push changed,
#: which the notes and refusals name (they are not ruff targets).
RUFF_ALL_OF_SRC = ("src/",)


@dataclass(frozen=True)
class Spec:
    """One check: its name (the ``--skip`` key), the refusal token, the files it needs, what a real pass prints."""

    name: str
    token: str
    kind: str                       # "run" or "proof"
    needs: tuple[str, ...]
    reproduce: str                  # the command to reproduce it, run at the tip's tree
    fix: str
    marker: str = ""                # a regex a passing run's output must match (a vacuous pass has none)
    min_passed: int = 0             # pytest checks: at least this many tests must pass
    skip_ok: str = ""               # pytest checks: the one skip reason (a substring) that is known and legitimate
    env: tuple[tuple[str, str], ...] = ()   # extra environment the check runs with
    report_header: str = ""         # a regex (multiline): an exit 1 whose output has a line matching it is a finding the push
                                    # reports (PUSH_CHECK_REPORT); any other exit 1, a crash's traceback among them, refuses
    report_note: str = ""           # the sentence a report carries after its heading: what still blocks the finding, and where
    report_marker: str = ""         # a regex a ledger check's pass may match INSTEAD of marker, in report mode only
    ledger: str = ""                # a class-A ledger check: it runs in block or report mode (scripts/ledger_mode.py)
    default_mode: str = "block"     # a ledger check's mode without --ledger-report (a spec sets "report" for a check that only lists)
    merge_only_ok: bool = False     # a ledger check that may pass having examined nothing, with a loud PUSH_CHECK_NOTE line: its exit 10 with a
                                    # LEDGER-VACUOUS line on a range git says is merge commits only (a release back-merge), or its report-mode
                                    # summary naming a range of release-preparation and revert commits only (only changelog-coverage: tests pin it)
    timeout_s: int = 0              # this check's own time limit; 0 is DEFAULT_CHECK_TIMEOUT_S (NX_PUSH_CHECK_TIMEOUT_S overrides both)


SPECS: dict[str, Spec] = {s.name: s for s in (
    Spec("file-size", "PUSH_REFUSED_FILE_SIZE", "run", ("scripts/file_size_ratchet.py", REPORT_HELPER),
         "uv run python scripts/file_size_ratchet.py check",
         "split the file, or (a new over-cap file, which the check exists to refuse) record it with "
         "`scripts/file_size_ratchet.py update-exceptions --allow-raise` and the reason in the commit message; a total above the alarm "
         "line is Sam's to move",
         marker=r"file_size_ratchet: 0 errors",
         # The header scripts/file_size_ratchet.py prints before its items when it reports (check --report-exit exits 1 then).
         report_header=r"^FILE_SIZE_REPORT \(\d+\)",
         report_note="Reported, not refused: develop reports the growth of a listed file; only a total above the alarm line or a new "
                     "over-cap file refuses (RDR-258 Phase 3)."),
    Spec("changelog", "PUSH_REFUSED_CHANGELOG", "run", ("scripts/changelog_fold.py", LEDGER_MODE_SCRIPT),
         "uv run python scripts/changelog_fold.py check",
         "fix the fragment under changelog/unreleased/ the report names (one fragment per bead, never CHANGELOG.md)",
         # In report mode a finding exits 0 with the summary line instead of "ok" (a run that examined nothing still exits 10);
         # in block mode only "ok" is a pass, so a LEDGER-REPORT line cannot stand in for it.
         marker=r"changelog_fold check: ok", report_marker=r"LEDGER-REPORT changelog:", ledger="changelog",
         default_mode="report"),
    Spec("changelog-coverage", "PUSH_REFUSED_CHANGELOG_COVERAGE", "run", ("scripts/changelog_coverage.py", LEDGER_MODE_SCRIPT),
         "uv run python scripts/changelog_coverage.py --base <origin/develop> --head <tip> --mode report",
         "add changelog/unreleased/<bead-id>.md for each commit the report names, or cite the bead in another entry, or add a "
         "'Changelog: none' trailer if no behaviour changed (the fragment format check blocks on the release PR into main; the coverage listing reports there)",
         # Block mode prints "changelog_coverage: ok"; report mode prints the LEDGER-REPORT summary (and exits 10, a refusal, for a
         # range that examined no commit, which merge_only_ok lets pass when the range is merge commits only).
         marker=r"changelog_coverage: ok", report_marker=r"LEDGER-REPORT changelog-coverage:", ledger="changelog-coverage",
         default_mode="report", merge_only_ok=True),
    Spec("context-budget", "PUSH_REFUSED_CONTEXT_BUDGET", "run", (CONTEXT_SCRIPT, REPORT_HELPER),
         "uv run python scripts/context_budgets.py check",
         "cut a file or move detail into one loaded on demand, or (a new context file, which the check exists to refuse) record it with "
         "`scripts/context_budgets.py update-exceptions --allow-raise` (the reason goes in the commit message); a total above the "
         "alarm line is Sam's to move",
         marker=r"context_budgets: [1-9]\d* files, \d+ bytes, 0 errors",
         # The header scripts/context_budgets.py prints before its items when it reports (check --report-exit exits 1 then).
         report_header=r"^CONTEXT_BUDGET_REPORT \(\d+\)",
         report_note="Reported, not refused: develop reports the growth of a listed context file; only a total above the alarm line "
                     "or a new context file refuses (RDR-258 Phase 3)."),
    Spec("wire-ledger", "PUSH_REFUSED_WIRE_LEDGER", "run", ("scripts/check_wire_contract_pairing.py", LEDGER_PATH),
         "uv run python scripts/check_wire_contract_pairing.py",
         f"declare each flagged commit under `## Unshipped` in {LEDGER_PATH} (or move a shipped entry to `## Shipped`)",
         # The header check_wire_contract_pairing.py's _format_report writes for each finding it returns exit 1 for.
         marker=r"wire-contract ledger clean", report_header=r"^(UNDECLARED|STALE) \(\d+\)",
         report_note="Reported, not refused: develop reports a both-halves wire change; the release PR into main and the engine "
                     "release still block it (RDR-258 Phase 2)."),
    Spec("cloud-leg", "PUSH_REFUSED_CLOUD_LEG", "run", ("tests/scripts/test_cloud_leg.py", LEDGER_MODE_SCRIPT),
         "uv run pytest -o addopts= -m 'not integration and not slow' tests/scripts/test_cloud_leg.py",
         f"map every route of {LEDGER_PATH} in tests/e2e/lib/cloud_leg.py (the failing test names the unmapped one)",
         # Collected 2026-11-22: 102 tests, 101 pass and 1 is the opt-in real run (NX_CLOUDLEG_REAL_RUN), the one skip allowed.
         min_passed=80, skip_ok="NX_CLOUDLEG_REAL_RUN", ledger="cloud-leg-routes",
         default_mode="report",
         # A stopgap, cause not established (nexus-zzbtl): the file boots no engine (the gate pins NX_TEST_T2_SUBSTRATE=none) and runs in
         # 22-25 s warm; two runs on a busy laptop passed 300 s (one took 342 s) and the next push took 27 s. A fresh tip worktree
         # measured 44 s then 25 s at load average 300. The check's own time is noted above 70% of the limit (PUSH_CHECK_NOTE).
         timeout_s=600),
    Spec("ruff", "PUSH_REFUSED_RUFF", "run", (RUFF_WORKFLOW,),
         "uvx ruff@<the pin in .github/workflows/ci.yml> check <the changed src .py files>   (CI runs it over all of src/)",
         "fix the finding, or give a deliberate lazy import or blind except a justified per-line `# noqa: <code> -- reason` "
         "(the [tool.ruff] config in pyproject.toml is the pushed one)",
         marker=r"All checks passed!"),
    Spec("plugin-ledger", "PUSH_REFUSED_PLUGIN_LEDGER", "run", ("tests/test_plugin_release_drift_ledger.py", LEDGER_MODE_SCRIPT),
         "uv run pytest -o addopts= -m 'not integration and not slow' tests/test_plugin_release_drift_ledger.py",
         "add every changed plugin file to conexus/PENDING_RELEASE.md (one path per bullet), or drop a shipped entry",
         # Collected 2026-11-22: 30 tests, all pass, none skips. NX_REQUIRE_PLUGIN_DRIFT_CHECK=1 turns the tagless-checkout skip
         # (9 tests) into a failure, so a pass cannot be a tagless one.
         min_passed=20, env=(("NX_REQUIRE_PLUGIN_DRIFT_CHECK", "1"),), ledger="plugin-ledger",
         default_mode="report"),
    # Collected 2026-11-22: 67 files, 2790 tests (1061 on 2026-10-05, when ci.yml's floor of 600 was set).
    Spec("pg-cluster", "PUSH_REFUSED_PG_CLUSTER", "run", (CLUSTER_CENSUS,),
         "uv run pytest -o addopts= -m 'not slow' tests/test_integration_pg_cluster.py",
         "update the pinned conf lines in tests/test_integration_pg_cluster.py with the change to the throwaway cluster conf "
         "(tests/_engine_substrate.py THROWAWAY_FSYNC_CONF, WAL_CAP_CONF, apply_reloadable_throwaway_conf), in the same push",
         # Collected 2026-11-22: 99 tests (96 default loop, 3 lint), all pass, none skip.
         min_passed=80),
    Spec("docs-readers", "PUSH_REFUSED_DOCS_READERS", "proof", ("scripts/select_docs_reader_tests.py",),
         "", "", min_passed=1500),
    Spec("write-seam", "PUSH_REFUSED_WRITE_SEAM", "proof", (), "", "", min_passed=8),
)}
#: The command every refusal and the stress report end by naming (``--plan``, scripts/_push_check_plan.py).
PLAN_COMMAND = "scripts/git-push-develop.sh --plan"
REPORT_TOKEN = "PUSH_CHECK_REPORT"
GATE_ERROR_TOKEN = "PUSH_REFUSED_CHECK_GATE_ERROR"
_GATE_ERROR_ESCAPE = "  override, on the record: --skip-check-gate '<reason>'"
ORDER = ("file-size", "changelog", "changelog-coverage", "wire-ledger", "context-budget", "ruff", "cloud-leg", "plugin-ledger", "pg-cluster", "docs-readers", "write-seam")
SKIPPABLE = (*ORDER, "check-gate")


class GateError(Exception):
    """The gate could not run: it refuses (PUSH_REFUSED_CHECK_GATE_ERROR), it never passes."""


# ── selection ───────────────────────────────────────────────────────────────

def write_seam_path(path: str) -> bool:
    return path in WRITE_SEAM_EXACT or path.startswith(WRITE_SEAM_PREFIXES)


def cluster_path(path: str) -> bool:
    return path in CLUSTER_PATHS


def ruff_path(path: str) -> bool:
    """What selects ruff: a Python file under ``src/`` (what CI's ruff job lints, ``ruff check src/``, so tests/ and scripts/ stay out),
    or the config and the pin it lints by (``pyproject.toml``, ``.github/workflows/ci.yml``): a change there moves what CI finds in
    src files the push did not touch."""
    return (path.startswith("src/") and path.endswith(".py")) or path in RUFF_CONFIG_PATHS


def select(paths: set[str], is_wire: Callable[[str], bool], is_context: Callable[[str], bool],
           is_cluster: Callable[[str], bool] = cluster_path) -> dict[str, str]:
    """The checks the outbound *paths* reach, each with the path that selected it (or ``always``)."""
    chosen: dict[str, str] = {"file-size": "always", "changelog": "always", "changelog-coverage": "always"}

    def first(pred: Callable[[str], bool]) -> str | None:
        return next((p for p in sorted(paths) if pred(p)), None)

    # Always on, because it takes under a second: a tree already over a ceiling is caught on any push, not only on one that
    # touches a plugin file. A path the check covers is still named.
    chosen["context-budget"] = first(is_context) or "always"

    if (hit := first(ruff_path)) is not None:
        chosen["ruff"] = hit
    if (hit := first(lambda p: p == LEDGER_PATH or is_wire(p))) is not None:
        chosen["wire-ledger"] = hit
    if (hit := first(lambda p: p.startswith("docs/"))) is not None:
        chosen["cloud-leg"] = hit
        chosen["docs-readers"] = hit
    if (hit := first(lambda p: p.startswith(PLUGIN_ROOTS) or p in PLUGIN_FILES)) is not None:
        chosen["plugin-ledger"] = hit
    if (hit := first(is_cluster)) is not None:
        chosen["pg-cluster"] = hit
    if (hit := first(write_seam_path)) is not None:
        chosen["write-seam"] = hit
    return {name: chosen[name] for name in ORDER if name in chosen}


# ── git ─────────────────────────────────────────────────────────────────────

#: Variables that change what git or pytest does and so what a check examines: the tip's tree is what is judged, not a
#: caller's ambient environment (PYTEST_ADDOPTS=-k nothing would deselect every test and still exit 0 under a floor-less check).
_SCRUBBED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "PYTEST_ADDOPTS", "PYTEST_PLUGINS",
             "PYTEST_DISABLE_PLUGIN_AUTOLOAD")


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    return env


def _git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args], capture_output=True, text=True,
                          env=_env(), check=False)
    if check and proc.returncode != 0:
        raise GateError(f"git {' '.join(args[:3])} failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
    return proc.stdout


def outbound_paths(repo: Path, base: str, tip: str) -> set[str]:
    """Every path the outbound range touches: the net diff of the two trees, plus each non-merge commit's own diff (so a path
    touched and reverted inside the range still selects its checks), plus what each merge brings to the base side.

    A merge contributes ONE diff, against the parent already in *base* (the first such parent; one not in the range is in base),
    else the parent carrying fewer range commits (the develop side of a merge of develop into a stale branch, when develop has
    unpushed commits too). ``git log -m`` diffs a merge against every parent, so merging a stale branch counted everything
    develop had changed since the branch's base, files the push never changes relative to develop."""
    paths: set[str] = set()
    chunks = [_git(repo, "diff", "--name-only", "--no-renames", "-z", base, tip),
              _git(repo, "log", "--no-merges", "--name-only", "--no-renames", "--format=", "-z", f"{base}..{tip}")]
    merges = _git(repo, "rev-list", "--merges", "--parents", f"{base}..{tip}").splitlines()
    if merges:
        outbound = set(_git(repo, "rev-list", f"{base}..{tip}").split())
        for line in merges:
            merge, *parents = line.split()
            side = next((p for p in parents if p not in outbound), None)
            if side is None:
                side = min(parents, key=lambda p: int(_git(repo, "rev-list", "--count", f"{base}..{p}").strip()))
            chunks.append(_git(repo, "diff", "--name-only", "--no-renames", "-z", side, merge))
    for chunk in chunks:
        paths.update(p for p in chunk.split("\0") if p.strip())
    return paths


def cluster_content_paths(repo: Path, tip: str, paths: set[str]) -> set[str]:
    """The changed ``tests/**/*.py`` among *paths* whose content at *tip* names the throwaway-cluster setup (``pg_data_tempdir(``,
    ``integration_pg_conf(``, ``apply_reloadable_throwaway_conf(``, ``THROWAWAY_FSYNC_CONF``)."""
    candidates = sorted(p for p in paths if p.startswith("tests/") and p.endswith(".py") and has_in_tree(repo, tip, p))
    found: set[str] = set()
    for i in range(0, len(candidates), 100):
        out = _git(repo, "grep", "-l", "-E", CLUSTER_CONTENT, tip, "--", *candidates[i:i + 100], check=False)
        found.update(line.split(":", 1)[1] for line in out.splitlines() if ":" in line)
    return found


def has_in_tree(repo: Path, rev: str, path: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{rev}:{path}"], capture_output=True, env=_env(),
                          check=False).returncode == 0


class Tree:
    """The tip's tree as a detached worktree under *workdir*, removed on every exit path."""

    def __init__(self, repo: Path, tip: str, workdir: Path) -> None:
        self.repo, self.tip, self.workdir = repo, tip, workdir
        self.path = Path(tempfile.mkdtemp(prefix="pc-", dir=workdir)) / "tree"

    def __enter__(self) -> Path:
        try:
            _git(self.repo, "worktree", "add", "-q", "--detach", str(self.path), self.tip)
        except GateError:
            self._remove()
            raise
        return self.path

    def __exit__(self, *exc: object) -> None:
        self._remove()

    def _remove(self) -> None:
        subprocess.run(["git", "-C", str(self.repo), "worktree", "remove", "--force", str(self.path)], capture_output=True,
                       env=_env(), check=False)
        if self.path.exists():
            gitdir = self._linked_gitdir()
            shutil.rmtree(self.path, ignore_errors=True)
            if gitdir is not None:
                shutil.rmtree(gitdir, ignore_errors=True)
        shutil.rmtree(self.path.parent, ignore_errors=True)

    def _linked_gitdir(self) -> Path | None:
        try:
            text = (self.path / ".git").read_text(encoding="utf-8")
        except OSError:
            return None
        match = re.match(r"gitdir:\s*(.+)", text.strip())
        return Path(match.group(1)) if match else None


# ── running a check ─────────────────────────────────────────────────────────

_SUMMARY = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)")


def summary_counts(text: str) -> dict[str, int]:
    """pytest's counts from a summary line (``131 passed, 1 skipped in 12.6s``); ``error`` and ``errors`` are one key."""
    counts: dict[str, int] = {}
    for number, word in _SUMMARY.findall(text or ""):
        key = "error" if word.startswith("error") else word
        counts[key] = counts.get(key, 0) + int(number)
    return counts


@dataclass
class Outcome:
    name: str
    ok: bool
    detail: str = ""                # why it is red: the excerpt of its output, or the vacuity reason
    seconds: float = 0.0
    lines: list[str] = field(default_factory=list)
    note: str = ""                  # ok, with one loud line the gate prints (PUSH_CHECK_NOTE): a check that examined nothing and says so
    reported: bool = False          # ok, and the check found something the push reports (PUSH_CHECK_REPORT) instead of refusing: its own
                                    # exit 1 with the finding header Spec.report_header names (detail holds that output), or a
                                    # report-mode ledger's LEDGER-FINDING lines (lines)


_NOISE = re.compile(r"^(nexus test tmp:|tenant pool:|-+ posix_spawn census|\d+ spawns:|NOTE: nexus-)")
_WARNINGS = re.compile(r"=+ warnings summary =+.*?(?==+ short test summary info =+|\Z)", re.S)


def _excerpt(text: str) -> str:
    """The tail of a check's output that says why it is red: pytest's warnings block and this suite's own footer lines are
    dropped, then the last :data:`MAX_REPORT_LINES` lines are kept."""
    text = _WARNINGS.sub("", text)
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip() and not _NOISE.match(ln)]
    kept = lines[-MAX_REPORT_LINES:]
    out = "\n".join(kept)
    return out[-MAX_REPORT_CHARS:]


#: Run by a candidate interpreter (``-c``, the declared requirement strings as arguments). It prints sentinel lines on stderr and
#: exits 1 when anything is wrong: ``NX-MISSING: a b`` (``pytest`` included), one ``NX-VERSION: <name> <found> (needs <spec>)`` per
#: installed distribution outside its specifier, and ``NX-NOPACKAGING`` (any exit) when ``packaging`` cannot be imported, in which
#: case it checks presence by name only and leaves out requirements with a marker. It reads installed metadata and imports none of
#: the project's code.
_DEPS_PROBE = (
    "import re, sys\n"
    "from importlib import metadata\n"
    "missing, wrong = [], []\n"
    "try:\n"
    "    import pytest\n"
    "except ImportError:\n"
    "    missing.append('pytest')\n"
    "try:\n"
    "    from packaging.requirements import Requirement\n"
    "except ImportError:\n"
    "    Requirement = None\n"
    "    print('NX-NOPACKAGING', file=sys.stderr)\n"
    "for text in sys.argv[1:]:\n"
    "    if Requirement is not None:\n"
    "        req = Requirement(text)\n"
    "        if req.marker is not None and not req.marker.evaluate({'extra': ''}):\n"
    "            continue\n"
    "        name, spec = req.name, req.specifier\n"
    "    else:\n"
    "        if ';' in text:\n"
    "            continue\n"
    "        name, spec = re.match(r'\\s*([A-Za-z0-9][A-Za-z0-9._-]*)', text).group(1), None\n"
    "    try:\n"
    "        found = metadata.version(name)\n"
    "    except metadata.PackageNotFoundError:\n"
    "        missing.append(name)\n"
    "        continue\n"
    "    if spec is not None and not spec.contains(found, prereleases=True):\n"
    "        wrong.append(f'{name} {found} (needs {spec})')\n"
    "if missing:\n"
    "    print('NX-MISSING: ' + ' '.join(missing), file=sys.stderr)\n"
    "for item in wrong:\n"
    "    print('NX-VERSION: ' + item, file=sys.stderr)\n"
    "sys.exit(1 if missing or wrong else 0)\n"
)
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def declared_requirements(tree: Path) -> list[str]:
    """The requirement strings ``[project].dependencies`` of *tree*'s pyproject.toml declares, in order. A file that is missing,
    unreadable or malformed, or that declares none (dynamic dependencies), is a GateError: with no list to hold an interpreter
    to, the probe would check pytest alone, which is the hole this exists to close."""
    path = tree / "pyproject.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise GateError(f"the tip's pyproject.toml cannot be read ({exc}), so the dependencies its tests need are unknown") from exc
    except tomllib.TOMLDecodeError as exc:
        raise GateError(f"the tip's pyproject.toml is not valid TOML ({exc}), so the dependencies its tests need are unknown") from exc
    reqs = data.get("project", {}).get("dependencies")
    if not isinstance(reqs, list) or not reqs:
        raise GateError("the tip's pyproject.toml declares no [project].dependencies (dynamic dependencies?), so the gate cannot "
                        "tell which interpreter holds what its tests need")
    return [str(r) for r in reqs]


def declared_dependencies(tree: Path) -> list[str]:
    """The distribution names of :func:`declared_requirements`, markers and all."""
    return [m.group(1) for r in declared_requirements(tree) if (m := _REQ_NAME.match(r))]


def _probe(cmd: list[str], requirements: list[str]) -> tuple[str | None, bool]:
    """``(why, no_packaging)``: *why* is None when *cmd*'s interpreter holds pytest and satisfies every requirement (version and
    marker), else a few words saying what it lacks; *no_packaging* is True when it could not check versions and markers. A
    probe that fails without a sentinel line is reported as such, with the last line it wrote. It runs from a neutral directory,
    so the checkout's own files cannot satisfy an import. Dev-group plugins (pytest-asyncio, syrupy, xdist, ...) are not probed:
    the legs that need an interpreter (cloud-leg, plugin-ledger, pg-cluster) use none of them, and a leg that came to need one
    would turn red on its own import, loudly."""
    argv = [*cmd, "-c", _DEPS_PROBE, *requirements]
    if os.sep in argv[0] and not os.path.isabs(argv[0]):
        argv[0] = os.path.abspath(argv[0])
    try:
        with tempfile.TemporaryDirectory() as neutral:
            proc = subprocess.run(argv, capture_output=True, text=True, env=_env(), cwd=neutral, check=False)
    except OSError as exc:
        return f"could not start ({exc})", False
    lines = proc.stderr.splitlines()
    no_packaging = "NX-NOPACKAGING" in lines
    if proc.returncode == 0:
        return None, no_packaging
    missing = [w for ln in lines if ln.startswith("NX-MISSING:") for w in ln.split()[1:]]
    wrong = [ln.removeprefix("NX-VERSION: ") for ln in lines if ln.startswith("NX-VERSION: ")]
    if missing == ["pytest"] and not wrong:
        return "has no pytest", no_packaging
    if missing or wrong:
        return "; ".join(filter(None, [f"lacks {', '.join(missing)}" if missing else "", f"has {', '.join(wrong)}" if wrong else ""])), no_packaging
    last = next((ln for ln in reversed(lines) if ln.strip() and ln != "NX-NOPACKAGING"), "no output")
    return f"probe failed (rc {proc.returncode}): {last}", no_packaging


def _primary_checkout(repo: Path) -> Path | None:
    """The primary checkout when *repo* is a linked worktree of it, else None (the git common dir's parent)."""
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False).strip()
    if not common or Path(common).name != ".git":
        return None
    main = Path(common).parent
    return None if main.resolve() == repo.resolve() else main


def _uv_environment(repo: Path) -> Path:
    """Where ``uv run --project <repo>`` keeps the environment: ``$UV_PROJECT_ENVIRONMENT`` (a relative path is the project's),
    else ``<repo>/.venv``."""
    target = os.environ.get("UV_PROJECT_ENVIRONMENT", "").strip()
    if target:
        return Path(target) if Path(target).is_absolute() else repo / target
    return repo / ".venv"


#: The checks that need an interpreter with the project's dependencies: the narrow skips a refusal names.
PYTEST_CHECKS = tuple(n for n in ORDER if SPECS[n].kind == "run" and SPECS[n].min_passed)


def pytest_python(repo: Path, python: str, tree: Path | None = None, err=sys.stderr) -> list[str]:
    """The interpreter command that can run *tree*'s tests (default *repo*): one holding pytest AND every requirement the tree's
    pyproject declares, version and marker included, never pytest alone (a system python with pytest died on ``import
    structlog`` in tests/conftest.py, and that reported as the check's own red). With ``NX_PUSH_CHECK_PYTHON`` set the named
    interpreter is the only candidate, with no fallback (the contract git-push-develop.sh states for it). Otherwise, in order:
    *python*; the primary checkout's .venv when *repo* is a linked worktree; ``uv run --frozen --no-sync --project <repo>
    python``, admitted only where the project's environment has a ``pyvenv.cfg`` (``--no-sync`` creates an empty one where there
    is none). Any other choice than *python* is announced with a ``PUSH_CHECK_NOTE`` line on *err*. A GateError naming each
    candidate's reason when none will serve: the gate cannot run, which is a refusal with its escapes, not a verdict on the
    tree."""
    requirements = declared_requirements(tree if tree is not None else repo)

    def chosen(cmd: list[str], no_packaging: bool) -> list[str]:
        if cmd != [python]:
            print(f"PUSH_CHECK_NOTE pytest checks run under {shlex.join(cmd)}: {python} did not hold the project's dependencies", file=err)
        if no_packaging:
            print(f"PUSH_CHECK_NOTE versions and markers of the declared dependencies are not checked: `packaging` cannot be imported "
                  f"in {shlex.join(cmd)}", file=err)
        return cmd

    skips = " ".join(f"--skip-{n}" for n in PYTEST_CHECKS)
    escapes = f"Narrow escapes, on the record: {skips} '<reason>'; the whole gate: --skip-check-gate '<reason>'"
    why, no_packaging = _probe([python], requirements)
    if why is None:
        return chosen([python], no_packaging)
    if os.environ.get("NX_PUSH_CHECK_PYTHON", "").strip():
        raise GateError(f"NX_PUSH_CHECK_PYTHON ({python}) {why}, and a named interpreter is used with no fallback: install the "
                        f"project's dependencies in it, or name one that has them. {escapes}")
    failures = [f"{python} {why}"]
    primary = _primary_checkout(repo)
    if primary is not None:
        main_python = next((str(primary / rel) for rel in (".venv/bin/python", ".venv/Scripts/python.exe") if (primary / rel).is_file()), None)
        if main_python is None:
            failures.append(f"the primary checkout {primary} has no .venv")
        elif main_python != python:
            why, no_packaging = _probe([main_python], requirements)
            if why is None:
                return chosen([main_python], no_packaging)
            failures.append(f"{main_python} {why}")
    uv = shutil.which("uv")
    env_dir = _uv_environment(repo)
    if uv is None:
        failures.append("uv is not on PATH")
    elif not (env_dir / "pyvenv.cfg").is_file():
        failures.append(f"{env_dir} is not a virtual environment (no pyvenv.cfg), and `uv run --no-sync` would create an empty one")
    else:
        via_uv = [uv, "run", "--frozen", "--no-sync", "--project", str(repo), "python"]
        why, no_packaging = _probe(via_uv, requirements)
        if why is None:
            return chosen(via_uv, no_packaging)
        failures.append(f"{repo}'s environment (uv run --frozen --no-sync) {why}")
    raise GateError("no interpreter can run this tree's tests: " + "; ".join(failures) + f". Run `uv sync` in {primary or repo}"
                    " (a linked worktree uses the primary checkout's environment), or set NX_PUSH_CHECK_PYTHON to an interpreter that "
                    f"has pytest and the project's dependencies. {escapes}")


def command_for(name: str, python: list[str], pytest_cmd: list[str], base: str = "", tip: str = "") -> list[str]:
    if name == "changelog-coverage":
        # The outbound range, as the gate names it: the remote branch the push replaces to the tip (the tip's worktree shares this
        # repository's refs and objects). --mode is not passed: run_check pins it in the child's environment from the spec.
        return [*python, "scripts/changelog_coverage.py", "--base", base, "--head", tip]
    if name == "file-size":
        return [*python, "scripts/file_size_ratchet.py", "check", "--report-exit"]
    if name == "changelog":
        return [*python, "scripts/changelog_fold.py", "check"]
    if name == "wire-ledger":
        return [*python, "scripts/check_wire_contract_pairing.py"]
    if name == "context-budget":
        return [*python, "scripts/context_budgets.py", "check", "--report-exit"]
    if name == "cloud-leg":
        return [*pytest_cmd, *PYTEST_BASE, "-m", FAST_MARKERS, "tests/scripts/test_cloud_leg.py"]
    if name == "plugin-ledger":
        return [*pytest_cmd, *PYTEST_BASE, "-m", FAST_MARKERS, "tests/test_plugin_release_drift_ledger.py"]
    if name == "pg-cluster":
        return [*pytest_cmd, *PYTEST_BASE, "-m", CLUSTER_MARKERS, CLUSTER_CENSUS]
    raise GateError(f"no command for check {name}")


_CHILDREN: set[subprocess.Popen] = set()


def check_timeout_s(spec: Spec | None = None) -> int:
    """How long one check may run: ``NX_PUSH_CHECK_TIMEOUT_S`` (a positive whole number, for every check), else the spec's own
    ``timeout_s``, else 300."""
    text = os.environ.get("NX_PUSH_CHECK_TIMEOUT_S", "")
    return int(text) if text.isdigit() and int(text) > 0 else (spec.timeout_s if spec else 0) or DEFAULT_CHECK_TIMEOUT_S


#: A passing check this close to its limit is noted: the next slower box stops it.
LIMIT_NOTE_FRACTION = 0.7


def limit_note(name: str, spec: Spec, seconds: float) -> str:
    """The ``PUSH_CHECK_NOTE`` text for a check that passed above 70% of its time limit, or "" (an override limit counts too)."""
    limit = check_timeout_s(spec)
    if seconds <= LIMIT_NOTE_FRACTION * limit:
        return ""
    return (f"{name} took {seconds:.0f}s of its {limit}s limit ({seconds / limit:.0%}): a slower or busier box stops it; raise Spec.timeout_s "
            "(or NX_PUSH_CHECK_TIMEOUT_S for one push) or find what is slow")


def kill_children() -> None:
    """Kill every check still running, with whatever it started (each runs in its own session). Never raises. For the gate
    being stopped; a check that merely ran past its time kills only itself."""
    for child in list(_CHILDREN):
        _kill_group(child)


#: Set by :func:`stop_children`; one element so a signal handler reads it without a lock. Nothing resets it in production: the process is ending.
_STOPPING = [False]


def stop_children() -> None:
    """Kill every running check and refuse to start another (``_run_child`` raises once this has run). For a caller that runs checks on
    several threads and is being stopped: a check a thread had not started yet must not start after the kill."""
    _STOPPING[0] = True
    kill_children()


def _kill_group(child: subprocess.Popen) -> None:
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except OSError:
        pass


def _run_child(command: list[str], cwd: Path, env: dict[str, str], timeout: int | None = None) -> tuple[int, str]:
    """Run *command* in its own session, registered so a TERM to the gate stops it; its exit code and (stdout + stderr).
    Raises ``subprocess.TimeoutExpired`` past *timeout* (default :func:`check_timeout_s`), after killing THIS command and what
    it started, and nothing else: a sibling check is not stopped by another's timeout."""
    limit = timeout or check_timeout_s()
    if _STOPPING[0]:
        raise RuntimeError("stopping: no new check is started")
    child = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             start_new_session=True)
    _CHILDREN.add(child)
    if _STOPPING[0]:                          # stop_children ran between Popen and add: its kill did not see this child
        _kill_group(child)
    try:
        out, _ = child.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_group(child)
        child.communicate()
        raise
    finally:
        _CHILDREN.discard(child)
    return child.returncode, out or ""


#: What report mode prints (scripts/ledger_mode.py): a passing ledger check's findings and summary, which the gate relays.
_LEDGER_LINE = re.compile(r"^((?:LEDGER-FINDING|LEDGER-REPORT|LEDGER-VACUOUS) .*)$", re.M)
_SKIPPED_LINE = re.compile(r"^SKIPPED \[(\d+)\] (.*)$", re.M)


def skip_problem(name: str, out: str) -> str | None:
    """Why the skips in a pytest check's *out* make a pass vacuous, or None. A skipped test examined nothing, so none is
    allowed except the check's one named, known opt-in skip (``Spec.skip_ok``, matched on the skip reason)."""
    spec = SPECS[name]
    summary = next((ln for ln in reversed(out.splitlines()) if _SUMMARY.search(ln) and " in " in ln), "")
    skipped = summary_counts(summary).get("skipped", 0)
    lines = [(int(n), reason) for n, reason in _SKIPPED_LINE.findall(out)]
    allowed = sum(n for n, reason in lines if spec.skip_ok and spec.skip_ok in reason)
    other = [reason for n, reason in lines if not (spec.skip_ok and spec.skip_ok in reason)]
    if skipped == allowed and not other:
        return None
    what = f"; the one allowed skip is the {spec.skip_ok} opt-in" if spec.skip_ok else ""
    return (f"{skipped} test(s) skipped{what}: a skipped test examined nothing, so a pass with skips is vacuous, not green "
            f"(skip reasons: {'; '.join(other)[:300] or 'not printed'})")


#: The exit code a ledger script uses for "could not examine" (scripts/changelog_coverage.py EXIT_BAD).
EXIT_EXAMINED_NOTHING = 10


def merge_only_range(repo: Path, base: str, tip: str) -> int:
    """How many merge commits ``base..tip`` holds when it holds nothing else, else 0 (an empty range, a range with a non-merge commit,
    or a range git cannot read is not a merge-only range)."""
    counts = []
    for flag in ("--merges", "--no-merges"):
        proc = subprocess.run(["git", "-C", str(repo), "rev-list", "--count", flag, f"{base}..{tip}"], capture_output=True, text=True,
                              env=_env(), check=False)
        if proc.returncode != 0 or not proc.stdout.strip().isdigit():
            return 0
        counts.append(int(proc.stdout.strip()))
    return counts[0] if counts[1] == 0 else 0


def ledger_mode_for(spec: Spec, ledger_reason: str = "") -> tuple[str, str]:
    """(mode, source) a class-A ledger check runs in: ``report`` with source ``flag`` when ``--ledger-report`` gave a reason,
    else the spec's own ``default_mode`` with source ``default``."""
    return (ledger_mode.REPORT, "flag") if ledger_reason else (spec.default_mode, "default")


def ruff_pin(tree: Path) -> tuple[str | None, str]:
    """(version, "") that the tip's ci.yml pins for its ruff job, else (None, why not): no such line, or lines that disagree."""
    try:
        text = (tree / RUFF_WORKFLOW).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read the tip's {RUFF_WORKFLOW}: {exc}"
    pins = sorted(set(RUFF_PIN.findall(text)))
    if len(pins) != 1:
        return None, (f"the tip's {RUFF_WORKFLOW} must carry exactly one `uvx ruff@X.Y.Z check src/` pin (CI's ruff job), found "
                      f"{len(pins)}{': ' + ', '.join(pins) if pins else ''}; with no pin there is no CI ruff to match")
    return pins[0], ""


def _run_ruff(spec: Spec, tree: Path, files: list[str], started: float) -> Outcome:
    """The ruff check: *files* (the changed src .py files the tip still has) linted from inside the tip's tree with CI's pinned
    ruff. Any finding refuses, and so does a crash, which the detail says in words (a ruff that did not reach a verdict is
    not a green one)."""
    def refuse(detail: str) -> Outcome:
        return Outcome(spec.name, False, detail, time.monotonic() - started)

    pin, problem = ruff_pin(tree)
    if pin is None:
        return refuse(problem)
    whole = RUFF_ALL_OF_SRC[0] in files
    changed_config = [f for f in files if f in RUFF_CONFIG_PATHS]
    targets = list(RUFF_ALL_OF_SRC) if whole else list(files)
    via = f" ({' and '.join(changed_config)} changed)" if changed_config else ""
    if not files:
        return Outcome(spec.name, True, "", time.monotonic() - started,
                       note="ruff examined nothing: every changed src .py file is deleted at the tip, so there is nothing to lint")
    env = _env()
    uvx = shutil.which("uvx", path=env.get("PATH"))
    if uvx is None:
        return refuse("uvx is not on PATH, so ruff could not run: a ruff that cannot run refuses, it never passes. Install uv "
                      "(https://docs.astral.sh/uv/), or override on the record")
    command = [uvx, f"ruff@{pin}", "check", "--no-cache", "--output-format", "concise", "--force-exclude", "--", *targets]
    shown = f"cd <the tip's tree> && uvx ruff@{pin} check --force-exclude -- {' '.join(targets[:6])}{' ...' if len(targets) > 6 else ''}"
    try:
        returncode, out = _run_child(command, tree, env)
    except subprocess.TimeoutExpired as exc:
        return refuse(f"ruff ran past {exc.timeout:.0f}s and was stopped; a ruff that did not finish refuses (only this check was stopped)")
    except OSError as exc:
        return refuse(f"ruff could not start: {exc}; a ruff that cannot run refuses, it never passes")
    if returncode == 1 and RUFF_FINDING.search(out):
        what = f"all of src/{via}" if whole else f"{len(files)} changed src file(s)"
        return refuse(f"{_excerpt(out)}\n  ({what} linted with ruff {pin}, the version ci.yml pins; {shown})")
    if returncode != 0:
        return refuse(f"ruff crashed or could not reach a verdict (exit {returncode}, no finding count): a crash refuses, it never "
                      f"passes. A bad pyproject [tool.ruff], a ruff that could not be fetched (uvx needs the network the first time) "
                      f"or a ruff bug all look like this. Last lines:\n{_excerpt(out)}\n  ({shown})")
    if not re.search(spec.marker, out):
        return refuse(f"exit 0 but its output has no /{spec.marker}/: a pass that examined nothing is vacuous, not green. "
                      f"Last lines:\n{_excerpt(out)}")
    if RUFF_FAILED_TO_LINT.search(out):
        return refuse("ruff printed `warning: Failed to lint` and still exited 0 with `All checks passed!`: a file it could not read "
                      "(a dangling symlink named *.py, or a file it could not open) was not linted, so the pass is vacuous for it "
                      f"and refuses. Last lines:\n{_excerpt(out)}\n  ({shown})")
    if RUFF_NO_FILES.search(out):
        # Exit 0 with "All checks passed!" is how ruff says every named file is excluded by the pushed [tool.ruff] config.
        return Outcome(spec.name, True, "", time.monotonic() - started,
                       note=f"ruff {pin} (ci.yml's pin) linted nothing: the pushed [tool.ruff] config excludes "
                            f"{'src/' if whole else 'every changed src file'}, as CI's `ruff check src/` would")
    if whole:
        return Outcome(spec.name, True, "", time.monotonic() - started,
                       note=f"ruff {pin} (ci.yml's pin) linted all of src/, all clean{via}")
    listed = ", ".join(targets[:5]) + (f", +{len(targets) - 5} more" if len(targets) > 5 else "")
    return Outcome(spec.name, True, "", time.monotonic() - started,
                   note=f"ruff {pin} (ci.yml's pin) linted {len(targets)} changed src file(s), all clean: {listed}")


def ruff_targets(repo: Path, tip: str, paths: set[str]) -> tuple[str, ...]:
    """What ruff lints: the changed src .py files the tip still has (a deleted one is selected but has nothing to lint). A change to
    the ruff config or the pin lints all of src/, as CI does, whatever else changed. Stage 0 (scripts/stage0_checks.py) asks the same."""
    changed_config = tuple(c for c in RUFF_CONFIG_PATHS if c in paths)
    if changed_config:
        return (*RUFF_ALL_OF_SRC, *changed_config)
    return tuple(sorted(p for p in paths if ruff_path(p) and has_in_tree(repo, tip, p)))


def run_check(spec: Spec, tree: Path, python: list[str], pytest_cmd: list[str], ledger_reason: str = "", base: str = "",
              tip: str = "", files: tuple[str, ...] = ()) -> Outcome:
    """*files* are the paths a path-driven check examines (ruff's changed src files); the others ignore them."""
    started = time.monotonic()
    missing = [n for n in spec.needs if not (tree / n).exists()]
    if missing:
        return Outcome(spec.name, False, f"the tip's tree has no {', '.join(missing)}: a selected check that is missing is a "
                       "refusal, not a skip", time.monotonic() - started)
    if spec.name == "ruff":
        return _run_ruff(spec, tree, list(files), started)
    env = _env()
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(tree / "src"), env.get("PYTHONPATH", "")) if p)
    env["NX_TEST_T2_SUBSTRATE"] = "none"
    env.update(dict(spec.env))
    if spec.ledger:
        # The class-A ledgers' mode is pinned into the child and comes from the spec or the --ledger-report flag, never from
        # NX_LEDGER_MODE in the caller's environment: an override on this gate is a flag, on the record, and a variable left
        # exported by an earlier session demotes nothing.
        env[ledger_mode.ENV] = ledger_mode_for(spec, ledger_reason)[0]
    try:
        returncode, out = _run_child(command_for(spec.name, python, pytest_cmd, base, tip), tree, env, check_timeout_s(spec))
    except subprocess.TimeoutExpired as exc:
        return Outcome(spec.name, False, f"ran past {exc.timeout:.0f}s and was stopped (only this check was stopped)",
                       time.monotonic() - started)
    except OSError as exc:
        return Outcome(spec.name, False, f"could not start: {exc}", time.monotonic() - started)
    seconds = time.monotonic() - started
    if returncode == EXIT_EXAMINED_NOTHING and spec.merge_only_ok and spec.ledger and re.search(rf"^{ledger_mode.VACUOUS_PREFIX} ", out, re.M):
        merges = merge_only_range(tree, base, tip)
        if merges:
            return Outcome(spec.name, True, "", seconds, note=f"{spec.name} examined nothing: {merges} merge commit(s), no fragment check ran")
    if returncode == 1 and spec.report_header and re.search(spec.report_header, out, re.MULTILINE):
        return Outcome(spec.name, True, _excerpt(out), seconds, reported=True)
    if returncode != 0:
        return Outcome(spec.name, False, _excerpt(out), seconds)
    lines = _LEDGER_LINE.findall(out) if spec.ledger else []
    findings = [ln for ln in lines if ln.startswith(ledger_mode.FINDING_PREFIX)]
    if spec.ledger:
        # The gate pinned the mode, so it holds the child's output to it: a child that exits 0 and prints what its mode forbids
        # (a finding in block mode, a vacuous run in either, report-mode findings with no tree-level summary) is not a pass.
        mode = ledger_mode_for(spec, ledger_reason)[0]
        problem = None
        if any(ln.startswith(ledger_mode.VACUOUS_PREFIX) for ln in lines):
            problem = f"it printed a {ledger_mode.VACUOUS_PREFIX} line: a run that examined nothing is vacuous, not green"
        elif mode == ledger_mode.BLOCK and findings:
            problem = f"it ran in block mode and printed {len(findings)} {ledger_mode.FINDING_PREFIX} line(s): a finding is a refusal there"
        elif mode == ledger_mode.REPORT and findings and not any(ln.startswith(ledger_mode.SUMMARY_PREFIX) for ln in lines):
            problem = (f"it printed {len(findings)} {ledger_mode.FINDING_PREFIX} line(s) and no {ledger_mode.SUMMARY_PREFIX} summary: "
                       "findings the tree's own check did not settle are not relayed")
        if problem:
            return Outcome(spec.name, False, f"exit 0 but {problem}. Last lines:\n{_excerpt(out)}", seconds)
    marker = spec.marker
    if marker and spec.ledger and spec.report_marker and ledger_mode_for(spec, ledger_reason)[0] == ledger_mode.REPORT:
        marker = f"(?:{spec.marker})|(?:{spec.report_marker})"
    if marker and not re.search(marker, out):
        return Outcome(spec.name, False, f"exit 0 but its output has no /{marker}/: a pass that examined nothing is "
                       f"vacuous, not green. Last lines:\n{_excerpt(out)}", seconds)
    if spec.min_passed:
        counts = summary_counts(next((ln for ln in reversed(out.splitlines()) if _SUMMARY.search(ln) and " in " in ln), ""))
        if counts.get("passed", 0) < spec.min_passed:
            return Outcome(spec.name, False, f"exit 0 but only {counts.get('passed', 0)} test(s) passed (floor "
                           f"{spec.min_passed}): a run that skipped its corpus is vacuous, not green. Last lines:\n"
                           f"{_excerpt(out)}", seconds)
        if (problem := skip_problem(spec.name, out)) is not None:
            return Outcome(spec.name, False, f"exit 0 but {problem}. Last lines:\n{_excerpt(out)}", seconds)
    note = ""
    if spec.merge_only_ok and (prep := re.search(rf"^{ledger_mode.SUMMARY_PREFIX} {re.escape(spec.ledger)}: 0 finding\(s\), 0 item\(s\) examined "
                                                  r"\(mode=report\): the range holds only (\d+) release-preparation or revert commit", out, re.M)):
        # The script's own words for a range it had nothing to check in (exit 0, no finding, so nothing else on this push says so).
        note = f"{spec.name} examined nothing: {prep.group(1)} release-preparation or revert commit(s), no fragment check ran"
    return Outcome(spec.name, True, "", seconds, lines, note=note, reported=bool(findings))


# ── proofs ──────────────────────────────────────────────────────────────────

def _pytest_args(command: list[str]) -> list[str]:
    """The arguments after the ``pytest`` word (``uv run pytest ...`` or ``python -m pytest ...``), so a leading ``python -m``
    is not mistaken for a marker option."""
    for i, arg in enumerate(command):
        if arg == "pytest" or arg.endswith(("/pytest", "\\pytest")):
            return command[i + 1:]
    return []


def _opt_value(args: list[str], flag: str) -> str | None:
    for i, arg in enumerate(args[:-1]):
        if arg == flag:
            return args[i + 1]
    return None


#: pytest options that narrow, stop early or only list a run, matched as a PREFIX (``-kEXPR``, ``--ignore=x``, ``-xvs``), so
#: a proof of the whole leg carries none. ``--co`` is matched exactly: ``--color`` is not narrowing.
_NARROWING_PREFIXES = ("-k", "--keyword", "--ignore", "--ignore-glob", "--deselect", "--lf", "--last-failed", "--sw",
                       "--stepwise", "--maxfail", "-x", "--exitfirst", "--collect-only")
_NARROWING_EXACT = ("--co",)


def _narrowing(args: list[str]) -> str | None:
    return next((a for a in args if a.startswith(_NARROWING_PREFIXES) or a in _NARROWING_EXACT), None)


def _config_problem(args: list[str]) -> str | None:
    """Why *args* change the configuration pytest reads, or None. Allowed: ``-o addopts=`` and the ``-o faulthandler_timeout=N``
    that scripts/watched_pytest.py appends. Refused, spaced or attached: any other ``-o`` / ``--override-ini``, ``-c`` /
    ``--config-file``, ``--rootdir`` and ``-p`` (they swap the ini file, the root, the cache or the plugins a run loads)."""
    def short(a: str, letter: str) -> bool:           # -X or -Xvalue, never a --long option
        return a.startswith(f"-{letter}") and not a.startswith("--")

    for i, a in enumerate(args):
        if a in ("-o", "--override-ini"):
            value = args[i + 1] if i + 1 < len(args) else ""
            if value != "addopts=" and not re.fullmatch(r"faulthandler_timeout=\d+", value):
                return (f"its command passes {a} {value!r}: only -o addopts= (and watched_pytest's faulthandler_timeout) may change "
                        "the configuration, so a smuggled option could narrow the run (addopts, cache_dir, ...)")
        elif short(a, "o") or a.startswith("--override-ini="):
            return f"its command passes {a!r}: -o must be the spaced -o addopts= (an attached override can change the configuration)"
        elif a in ("-c", "--config-file", "--rootdir", "-p") or short(a, "c") or short(a, "p") or a.startswith(("--config-file=", "--rootdir=")):
            return f"its command passes {a!r}, which swaps the configuration, root or plugins a run loads (-c, --config-file, --rootdir, -p)"
    return None


def proof_problem(proof: dict, leg: str, tree_sha: str, expected_files: list[str]) -> str | None:
    """Why *proof* (a parsed status file) does not prove *leg* on the tree *tree_sha*, or None when it does."""
    spec = SPECS[leg]
    command = [str(a) for a in proof.get("command") or []]
    if proof.get("state") != "passed" or proof.get("exit_code") != 0:
        return f"state {proof.get('state')!r}, exit {proof.get('exit_code')!r}: the run did not pass"
    if not proof.get("tree"):
        return "it carries no tree sha: produce it with this checkout's scripts/watched_pytest.py, which stamps it"
    if proof["tree"] != tree_sha:
        return f"it ran on tree {str(proof['tree'])[:12]}, the tip's tree is {tree_sha[:12]}"
    if proof.get("tree_dirty") is not False:
        return "the checkout it ran on was not clean (tree_dirty is not false): commit first, then run"
    args = _pytest_args(command)
    if not args:
        return "its command is not a pytest run"
    missing = [f for f in expected_files if f not in command]
    if missing:
        return f"its command does not name {len(missing)} of the {len(expected_files)} files of the leg (first: {missing[0]})"
    if (narrowing := _narrowing(args)) is not None:
        return f"its command narrows or cuts short the run ({narrowing}; -k, --ignore, --deselect, --lf, --sw, --maxfail, -x, --co)"
    addopts = [a for a in args if a.startswith("addopts=")]
    if not addopts or any(a != "addopts=" for a in addopts):
        return "its command does not clear addopts exactly (-o addopts=), so tests were deselected or options were smuggled in"
    if (config := _config_problem(args)) is not None:
        return config
    expected = DOCS_READERS_MARKERS if leg == "docs-readers" else "integration"
    markers = [a for a in args if a == "-m" or (a.startswith("-m") and not a.startswith("--"))]
    if len(markers) != 1 or markers[0] != "-m":
        return f"its command must carry exactly one -m {expected!r}, spaced (found {markers or 'none'})"
    marker = _opt_value(args, "-m")
    if marker != expected:
        return f"its marker is {marker!r}, CI runs -m {expected!r}"
    counts = summary_counts(str(proof.get("summary") or ""))
    if not counts:
        return "it carries no pytest summary line (rerun with this checkout's scripts/watched_pytest.py)"
    if counts.get("failed") or counts.get("error"):
        return f"the summary shows failures or errors: {proof.get('summary')}"
    if leg == "write-seam" and counts.get("skipped"):
        return ("the summary shows skipped tests: a skip here is the missing jar, java or docker prerequisite, which makes "
                f"the gate vacuous ({proof.get('summary')})")
    if counts.get("passed", 0) < spec.min_passed:
        return f"only {counts.get('passed', 0)} test(s) passed, the floor is {spec.min_passed}"
    return None


#: Legs whose proof may be carried across a rebase (Sam, 2026-12-16). The write-seam stays on the exact-tree rule.
CARRIED_LEGS = ("docs-readers",)


def judge_proof(proof: object, leg: str, repo: Path, base: str, tip: str, tree_sha: str, files: list[str]) -> tuple[str | None, str]:
    """``(problem, carried)``: why *proof* does not prove *leg* at the tip, or None and, when it is a proof of another tree that
    the carry rule (``scripts/_push_proof_carry.py``) accepts, the ``PUSH_PROOF_CARRIED`` line to print ("" for a proof of the tip's
    own tree). The module is imported here, so a fault loading it leaves the exact-tree rule and says so."""
    if not isinstance(proof, dict):
        return str(proof), ""
    problem = proof_problem(proof, leg, tree_sha, files)
    ran_on = proof.get("tree")
    if problem is None or not ran_on or ran_on == tree_sha or not proof.get("head"):
        return problem, ""                                             # no head: an older proof, the exact-tree rule as ever
    if leg not in CARRIED_LEGS:                                        # the write-seam never carries: no import, no carry text
        return problem, ""
    try:
        import _push_proof_carry as carry  # noqa: PLC0415 -- the guarded import is the point
    except Exception as exc:  # noqa: BLE001
        return f"{problem}; not carried: scripts/_push_proof_carry.py did not load ({type(exc).__name__}: {exc})", ""
    if (other := proof_problem(proof, leg, str(ran_on), files)) is not None:   # wrong in more than its tree: say what
        return other, ""
    why, upstream, own = carry.carry_problem(proof, repo, base, tip)
    if why is not None:
        return f"{problem}; not carried across the rebase: {why}", ""
    return None, (f"PUSH_PROOF_CARRIED {leg} from tree {str(ran_on)[:12]} to tree {tree_sha[:12]}, {upstream} upstream "
                  f"commit{'' if upstream == 1 else 's'} (proof head {str(proof['head'])[:12]}; {own} own patch(es) identical, in order; "
                  "not shown over upstream)")


def docs_reader_files(tree: Path, python: str) -> list[str]:
    proc = subprocess.run([python, "scripts/select_docs_reader_tests.py", "--repo", "."], cwd=tree, capture_output=True,
                          text=True, env=_env(), check=False)
    if proc.returncode != 0:
        raise GateError(f"scripts/select_docs_reader_tests.py failed at the tip: {(proc.stderr or proc.stdout).strip()[-300:]}")
    return proc.stdout.split()


def proof_steps(leg: str, files: list[str], tip: str) -> list[tuple[str, str, str]]:
    """How to produce the proof of *leg*, as ``(where, command, note)`` for each of three steps: (a) warms lab-remote's copy of the
    clean worktree on chas, (b) builds the jar in that very copy over ssh, (c) runs pytest through lab-remote against the same copy,
    which keeps the jar. Both legs need the jar: the write-seam boots it, the docs readers use the engine substrate. AGENTS.md rule 13:
    only the engine build runs unwrapped, as ``scripts/build-gate-jar.sh --lab-run <class>``; the Python run goes through lab-remote,
    under lab-run. The docs readers run in parallel (``-n auto``, which a lab-run grant caps; the proof accepts it); the write-seam
    boots one engine and stays serial."""
    if leg == "docs-readers":
        status, env, pytest = "docs.json", "", f"-n auto -o addopts= -m \"{DOCS_READERS_MARKERS}\" {' '.join(files)}"
    else:
        status, env, pytest = "seam.json", "env NX_REQUIRE_SERVICE_JAR=1 ", f"-o addopts= -m integration {' '.join(WRITE_SEAM_TESTS)}"
    return [
        (f"from a clean worktree at {tip[:12]}", "lab-remote --host chas! -c lab-s -- true",
         "it warms the copy; it prints the copy's path as `lab-remote: chas lab-s in <path>`, under nxtest's home"),
        ("ssh nxtest@chas, cd into that copy (the path the first step printed), then", "scripts/build-gate-jar.sh --lab-run lab-m", ""),
        ("from the laptop, in the same worktree",
         f"lab-remote --host chas! -c lab-m --fetch {status} -- {env}python3 scripts/watched_pytest.py --status {status} -- uv run pytest {pytest}", ""),
    ]


def proof_commands(leg: str, files: list[str], tip: str) -> str:
    """The three steps of :func:`proof_steps` as the one paragraph a refusal prints."""
    steps = "   ".join(f"({letter}) {where}: {command}{f'   ({note})' if note else ''}"
                      for letter, (where, command, note) in zip("abc", proof_steps(leg, files, tip)))
    return ("three steps on chas (AGENTS.md rule 13: only the engine build runs unwrapped; the pytest run goes through lab-remote). "
            + steps)


_PROOF_FILES = {"docs-readers": "docs.json", "write-seam": "seam.json", "stress-new-tests": "stress.json"}


def repush_line(prefix: str, suffix: str, legs: list[str]) -> str:
    """The push command again with a ``--proof`` for each leg in *legs*, between the flags (*prefix*) and the shas (*suffix*)."""
    proofs = " ".join(f"--proof {_PROOF_FILES[leg]}" for leg in legs)
    return " ".join(part for part in (prefix, proofs, suffix) if part)


def proof_line(leg: str, proof: dict, path: Path) -> str:
    """The summary line of an accepted proof: its tree, when it started, how long it ran and where, which the push record
    carries too. A field the status file does not have is ``unknown``, never invented."""
    started, elapsed = proof.get("started_at"), proof.get("elapsed_s")
    when = (datetime.fromtimestamp(float(started), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if isinstance(started, (int, float)) else "unknown")
    seconds = str(round(float(elapsed))) if isinstance(elapsed, (int, float)) else "unknown"
    host = re.sub(r"\s+", "_", str(proof.get("host") or "unknown").strip()) or "unknown"
    return (f"PUSH_PROOF_ACCEPTED {leg} tree={str(proof.get('tree', ''))[:12]} started_at={when} elapsed_s={seconds} "
            f"host={host} file={path.name}")


# ── the gate ────────────────────────────────────────────────────────────────

def _load_module(script: Path, name: str):  # noqa: ANN202 -- a module object
    spec = importlib.util.spec_from_file_location(name, script)
    if spec is None or spec.loader is None:
        raise GateError(f"cannot load the tip's {script.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module          # its dataclasses resolve their field types through sys.modules
    try:
        spec.loader.exec_module(module)
    except (ImportError, SyntaxError) as exc:
        raise GateError(f"cannot load the tip's {script.name}: {exc}") from exc
    finally:
        sys.modules.pop(spec.name, None)
    return module


def _load_wire_predicates(tree: Path, repo: Path, tip: str) -> Callable[[str], bool]:
    """What the TIP's check_wire_contract_pairing.py treats as wire: the engine tree, the client modules, and a test
    carrying a raw envelope. Read from the tip's own copy, so the gate selects by the rule the check runs by."""
    script = tree / "scripts" / "check_wire_contract_pairing.py"
    if not script.exists():
        # The wire check itself is reported missing when it is selected; with no script to read the rule from, select on
        # the engine tree, the one part that is the same by definition.
        return lambda p: p.startswith("service/")
    module = _load_module(script, "_push_gate_wire_pairing")
    try:
        engine, client, envelope = module._is_engine_path, module._is_client_module_path, module._is_client_test_envelope
    except AttributeError as exc:
        raise GateError("the tip's scripts/check_wire_contract_pairing.py no longer has the predicates this gate reads "
                        f"(_is_engine_path, _is_client_module_path, _is_client_test_envelope): {exc}") from exc
    return lambda p: bool(engine(p) or client(p) or envelope(tip, p, repo_root=repo))


def _load_context_predicate(tree: Path) -> Callable[[str], bool]:
    """What the TIP's context_budgets.py covers: a ``.md`` under ``<plugin>/<kind>/``, its ceilings file, and itself. Read from
    the tip's own copy (PLUGINS, KINDS, CEILINGS); with no copy to read, every path under a plugin selects the check, which
    is then reported missing."""
    script = tree / CONTEXT_SCRIPT
    if not script.exists():
        return lambda p: p.startswith(tuple(f"{plugin}/" for plugin in CONTEXT_PLUGINS)) or p in (CONTEXT_CEILINGS, CONTEXT_SCRIPT)
    module = _load_module(script, "_push_gate_context_budgets")
    try:
        prefixes = tuple(f"{plugin}/{kind}/" for plugin in module.PLUGINS for kind in module.KINDS)
        ceilings = module.CEILINGS
    except AttributeError as exc:
        raise GateError(f"the tip's {CONTEXT_SCRIPT} no longer has PLUGINS, KINDS and CEILINGS, which this gate reads: {exc}") from exc
    return lambda p: (p.endswith(".md") and p.startswith(prefixes)) or p in (ceilings, CONTEXT_SCRIPT)


def _reproduce_note(tip: str) -> str:
    return (f"to reproduce at the tip: git worktree add --detach ../pc-{tip[:12]} {tip} && cd ../pc-{tip[:12]} && uv sync")


def _print_report(name: str, spec: Spec, outcome: Outcome, tip: str, selected_by: str, out, err) -> None:
    """The one place a passing check's findings are printed (``PUSH_CHECK_REPORT``), whichever way the check reported them: the
    wire-ledger's own exit 1 (``Outcome.detail`` holds its output; Phase 2) or a class-A ledger's report-mode lines
    (``Outcome.lines``; Phase 4, at most MAX_REPORT_FINDINGS findings and then a ``+N more`` line, then the tree's summary line).
    A check that reported nothing prints nothing, a report-mode ledger with zero findings included."""
    if not outcome.reported:
        return
    if spec.report_header:
        print(f"{REPORT_TOKEN} {name} is red at the tip's tree ({tip[:12]}); selected by {selected_by}. {spec.report_note}", file=out)
        print(outcome.detail, file=out)
        print(f"  reproduce: {spec.reproduce}   ({_reproduce_note(tip)})", file=out)
        if spec.fix:
            print(f"  fix: {spec.fix}", file=out)
        return
    findings = [ln for ln in outcome.lines if ln.startswith(ledger_mode.FINDING_PREFIX)]
    for line in findings[:MAX_REPORT_FINDINGS]:
        print(f"{REPORT_TOKEN} {name}: {line}", file=err)
    if len(findings) > MAX_REPORT_FINDINGS:
        print(f"{REPORT_TOKEN} {name}: +{len(findings) - MAX_REPORT_FINDINGS} more finding(s); reproduce: {spec.reproduce}", file=err)
    for line in outcome.lines:
        if line.startswith(ledger_mode.SUMMARY_PREFIX):
            print(f"{REPORT_TOKEN} {name}: {line}", file=err)


def select_checks(repo: Path, base: str, tip: str, tree: Path) -> tuple[set[str], dict[str, str]]:
    """``(paths, selected)``: the outbound paths of ``base..tip`` and the checks they reach, each with the path that selected it.
    The one selection ``run_gate`` runs and ``--plan`` prints."""
    paths = outbound_paths(repo, base, tip)
    by_content = cluster_content_paths(repo, tip, paths)
    return paths, select(paths, _load_wire_predicates(tree, repo, tip), _load_context_predicate(tree),
                         lambda p: cluster_path(p) or p in by_content)


def run_stress_leg(repo: Path, base: str, tip: str, tree_sha: str, proofs: list, out, err, plan: bool = False,
                   plan_command: str = PLAN_COMMAND) -> bool:
    """The report-mode ``stress-new-tests`` leg (``scripts/_push_check_stress.py``), imported here and not at the top so that a fault
    loading it (a syntax error, a missing module) is a note and never takes the gate down. True when it reported."""
    try:
        import _push_check_stress  # noqa: PLC0415 -- the guarded import is the point
    except Exception as exc:  # noqa: BLE001
        print(f"PUSH_CHECK_NOTE stress-new-tests could not load: {type(exc).__name__}: {exc}", file=err)
        return False
    return _push_check_stress.report(repo, base, tip, tree_sha, proofs, out, err, plan=plan, pointer=plan_command)


def run_gate(repo: Path, base: str, tip: str, proofs: list[Path], skips: dict[str, str], workdir: Path, python: str,
             out=sys.stdout, err=sys.stderr, repush: tuple[str, str] = ("", ""), ledger_report: str = "",
             stage0_results: Path | None = None, plan_command: str = PLAN_COMMAND) -> int:
    if "check-gate" in skips:
        print(f"PUSH_CHECK_SKIPPED check-gate reason={skips['check-gate']}", file=out)
        return EXIT_OK
    if not has_in_tree(repo, base, ARMING_SCRIPT):
        print(f"PUSH_CHECKS_SKIPPED reason=the remote branch has no {ARMING_SCRIPT}, so the check gate is not armed here",
              file=err)
        return EXIT_OK
    started = time.monotonic()
    tree_sha = _git(repo, "rev-parse", f"{tip}^{{tree}}").strip()
    # Stage 0 (scripts/stage0_checks.py) ran the light legs first: one it ran green for this tree and this base is not run again.
    handed = stage0_handover.green(stage0_results, tree_sha, _git(repo, "rev-parse", f"{base}^{{commit}}").strip(),
                                   _git(repo, "rev-parse", f"{tip}^{{commit}}").strip(), stage0_handover.HANDOVER_LEGS)
    refusals: list[str] = []
    skipped: list[str] = []
    reported: list[str] = []
    ran: list[str] = []
    missing_proofs: list[str] = []
    with Tree(repo, tip, workdir) as tree:
        paths, selected = select_checks(repo, base, tip, tree)
        runnable = [n for n in selected if SPECS[n].kind == "run"]
        proof_legs = [n for n in selected if SPECS[n].kind == "proof"]
        pytest_cmd = [python]
        if any(SPECS[n].min_passed and n not in skips for n in runnable):
            pytest_cmd = pytest_python(repo, python, tree, err)
        specs = {n: SPECS[n] for n in selected}
        ruff_files = ruff_targets(repo, tip, paths)

        def one(name: str) -> Outcome:
            return run_check(specs[name], tree, [python], pytest_cmd, ledger_report, base, tip, ruff_files)

        outcomes: dict[str, Outcome] = {}
        live = [n for n in runnable if n not in skips and n not in handed]
        if os.environ.get(ledger_mode.ENV, "").strip():
            print(f"PUSH_CHECK_NOTE {ledger_mode.ENV}={os.environ[ledger_mode.ENV]!r} in the environment is ignored here: the "
                  "ledger checks run in the mode their spec names, and --ledger-report '<reason>' is the override, on the record",
                  file=err)
        for name in (n for n in runnable if n not in skips):          # handed-over legs too: the push record reads the mode line
            if SPECS[name].ledger:
                mode, source = ledger_mode_for(SPECS[name], ledger_report)
                # The line the push script records when the mode is an override (source=flag): "<check>-report=<reason>".
                reason = f" reason={ledger_report}" if source == "flag" else ""
                print(f"PUSH_CHECK_LEDGER_MODE {name} mode={mode} source={source}{reason}", file=out)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(live))) as pool:
            for name, outcome in zip(live, pool.map(one, live)):
                outcomes[name] = outcome
        for name in runnable:
            if name in skips:
                skipped.append(name)
                print(f"PUSH_CHECK_SKIPPED {name} reason={skips[name]}", file=out)
                continue
            if name in handed:
                ran.append(f"{name}(stage0)")
                if handed[name].get("reported"):
                    reported.append(name)
                print(f"PUSH_CHECK_NOTE {name} was not run again: stage 0 ran it green on this tree ({float(handed[name].get('seconds', 0)):.1f}s)"
                      f"{'; its report is in the stage 0 block above' if handed[name].get('reported') else ''}", file=err)
                continue
            outcome = outcomes[name]
            spec = SPECS[name]
            if outcome.ok:
                ran.append(f"{name}({outcome.seconds:.1f}s)")
                if slow := limit_note(name, spec, outcome.seconds):
                    print(f"PUSH_CHECK_NOTE {slow}", file=err)
                if outcome.reported:
                    reported.append(name)
                if outcome.note:
                    print(f"PUSH_CHECK_NOTE {outcome.note}", file=err)
                _print_report(name, spec, outcome, tip, selected[name], out, err)
                continue
            refusals.append(name)
            print(f"{spec.token} {name} is red at the tip's tree ({tip[:12]}); selected by {selected[name]}.", file=out)
            print(outcome.detail, file=out)
            print(f"  reproduce: {spec.reproduce}   ({_reproduce_note(tip)})", file=out)
            if spec.fix:
                print(f"  fix: {spec.fix}", file=out)
            print(f"  override, on the record: --skip-{name} '<reason>'", file=out)
        loaded_proofs = _load_proofs(proofs)
        if run_stress_leg(repo, base, tip, tree_sha, loaded_proofs, out, err, plan_command=plan_command):      # report mode, never a refusal
            reported.append("stress-new-tests")
        for name in proof_legs:
            if name in skips:
                skipped.append(name)
                print(f"PUSH_CHECK_SKIPPED {name} reason={skips[name]}", file=out)
                continue
            if name == "docs-readers" and not (tree / "scripts" / "select_docs_reader_tests.py").exists():
                refusals.append(name)
                print(f"{SPECS[name].token} {name} is selected by {selected[name]} but the tip's tree has no "
                      "scripts/select_docs_reader_tests.py: a selected check that is missing is a refusal, not a skip.",
                      file=out)
                print(f"  override, on the record: --skip-{name} '<reason>'", file=out)
                continue
            files = docs_reader_files(tree, python) if name == "docs-readers" else list(WRITE_SEAM_TESTS)
            problems: list[str] = []
            accepted: tuple[Path, dict] | None = None
            carried = ""
            for path, proof in loaded_proofs:
                problem, line = judge_proof(proof, name, repo, base, tip, tree_sha, files)
                if problem is not None:
                    problems.append(f"{path.name}: {problem}")
                    continue
                if accepted is None or carried:                         # a proof of the tip's own tree outranks a carried one
                    accepted, carried = (path, proof), line
                if not carried:
                    break
            if accepted is not None:
                if carried:
                    print(carried, file=out)
                print(proof_line(name, accepted[1], accepted[0]), file=out)
                ran.append(f"{name}(proof)")
                continue
            refusals.append(name)
            missing_proofs.append(name)
            print(f"{SPECS[name].token} {name} needs a proof of a green run on this tree and has none: selected by "
                  f"{selected[name]}; tree {tree_sha[:12]}.", file=out)
            for line in problems:
                print(f"  rejected proof {line}", file=out)
            print(f"  produce it: {proof_commands(name, files, tip)}", file=out)
            print(f"  override, on the record: --skip-{name} '<reason>'", file=out)
    elapsed = time.monotonic() - started
    if missing_proofs and repush[0]:
        print(f"then re-push: {repush_line(repush[0], repush[1], missing_proofs)}", file=out)
    if refusals:
        print(f"  everything this push needs, listed without running anything: {plan_command}", file=out)
        print(f"PUSH_CHECKS_REFUSED refused={','.join(refusals)} ran={','.join(ran) or 'none'} in {elapsed:.1f}s", file=err)
        return EXIT_REFUSED
    print(f"PUSH_CHECKS_PASSED tree={tree_sha[:12]} ran={','.join(ran) or 'none'} skipped={','.join(skipped) or 'none'} "
          f"reported={','.join(reported) or 'none'} in {elapsed:.1f}s", file=err)
    return EXIT_OK


def _load_proofs(paths: list[Path]) -> list[tuple[Path, object]]:
    loaded: list[tuple[Path, object]] = []
    for path in paths:
        try:
            loaded.append((path, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            loaded.append((path, f"cannot read it as JSON: {exc}"))
    return loaded


def parse_skip(text: str) -> tuple[str, str]:
    name, sep, reason = text.partition("=")
    if not sep or name not in SKIPPABLE or not reason.strip():
        raise argparse.ArgumentTypeError(f"--skip takes NAME=REASON with NAME one of {', '.join(SKIPPABLE)} and a reason")
    return name, " ".join(reason.split())


def _plan_hint(args: argparse.Namespace) -> str:
    """The line a gate error ends with (not a plan's own error, which would point at itself)."""
    return "" if args.plan else f"  what this push needs, without running anything: {args.plan_command}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", type=Path, required=True, help="the checkout (any worktree of the repository)")
    parser.add_argument("--base", required=True, help="the remote branch the push replaces, e.g. refs/remotes/origin/develop")
    parser.add_argument("--tip", required=True, help="the commit to push; its tree is what the checks read")
    parser.add_argument("--proof", action="append", default=[], type=Path, help="a watched_pytest.py --status file (repeatable)")
    parser.add_argument("--skip", action="append", default=[], type=parse_skip, help="NAME=REASON (repeatable)")
    parser.add_argument("--ledger-report", default=None, metavar="REASON",
                        help="run the changelog, changelog-coverage, cloud-leg and plugin-ledger checks in report mode (a finding is listed, not "
                             "refused), on the record; NX_LEDGER_MODE in the environment changes nothing here")
    parser.add_argument("--repush-prefix", default="", help="the push command up to its shas, for the re-push line of a refusal")
    parser.add_argument("--repush-suffix", default="", help="the shas of the push command, for the re-push line of a refusal")
    parser.add_argument("--stage0-results", type=Path, default=None, metavar="FILE",
                        help="the hand-over file scripts/stage0_checks.py wrote: a light leg green in it for this tree and base is not run again")
    parser.add_argument("--plan-command", default=PLAN_COMMAND, help="the --plan command, with this push's --source, --remote and --branch, that a refusal names")
    parser.add_argument("--plan", action="store_true",
                        help="print every proof and check the range needs, with the command for each, and run nothing (exit 0)")
    parser.add_argument("--workdir", type=Path, default=None, help="a directory for the tip's tree (default: a temp dir)")
    parser.add_argument("--python", default=sys.executable, help="the interpreter the checks run under")
    args = parser.parse_args(argv)
    if args.ledger_report is not None and not args.ledger_report.strip():
        parser.error("--ledger-report needs a reason, not blank space: it goes on the push record")

    def _term(_signum: int, _frame: object) -> None:
        stop_children()                       # the checks first, so the worktree they read can be removed
        raise SystemExit(EXIT_GATE_ERROR)

    signal.signal(signal.SIGTERM, _term)
    own_workdir = args.workdir is None
    try:
        workdir = args.workdir or Path(tempfile.mkdtemp(prefix="push-check-gate."))
        if not workdir.is_dir():
            raise GateError(f"the work directory {workdir} does not exist")
        try:
            if args.plan:
                try:
                    import _push_check_plan  # noqa: PLC0415 -- the guarded import is the point
                except Exception as exc:  # noqa: BLE001
                    raise GateError(f"scripts/_push_check_plan.py did not load ({type(exc).__name__}: {exc})") from exc
                return _push_check_plan.run_plan(sys.modules[__name__], args.repo, args.base, args.tip, workdir, args.python, sys.stdout,
                                                 sys.stderr, repush=(args.repush_prefix, args.repush_suffix))
            return run_gate(args.repo, args.base, args.tip, args.proof, dict(args.skip), workdir, args.python,
                            repush=(args.repush_prefix, args.repush_suffix), ledger_report=" ".join((args.ledger_report or "").split()),
                            stage0_results=args.stage0_results, plan_command=args.plan_command)
        finally:
            if own_workdir:
                shutil.rmtree(workdir, ignore_errors=True)
    except GateError as exc:
        sys.stdout.write(f"{GATE_ERROR_TOKEN} the check gate could not run: {exc}\n{_GATE_ERROR_ESCAPE}\n{_plan_hint(args)}")
        return EXIT_GATE_ERROR
    except OSError as exc:
        sys.stdout.write(f"{GATE_ERROR_TOKEN} the check gate could not run: {type(exc).__name__}: {exc}\n{_GATE_ERROR_ESCAPE}\n{_plan_hint(args)}")
        return EXIT_GATE_ERROR


if __name__ == "__main__":
    sys.exit(main())
