# SPDX-License-Identifier: AGPL-3.0-or-later
"""tests/scripts — isolate the release-gate LOGIC tests from live repo state.

``check_engine_release_floor.py`` consults the checked-in wire-contract ledger
(``docs/wire-contract-pending.md``, via ``check_wire_contract_pairing
.DEFAULT_LEDGER_PATH``) on its real deploy paths. A non-empty
``## Unshipped`` section is a LEGITIMATE repo state (an engine-side wire
change whose client half is not yet in a published release) and makes that
gate return BLOCKED by design — but the logic tests here exercise the
paired-deploy / precondition branches with mocks and expect the ledger leg
to be quiet. Without isolation, the first real Unshipped entry
(2c95bae17, 2026-08-15: RDR-191 Phase 6 declared) turned 24 unrelated logic
tests red.

So every test in this directory runs against an EMPTY, tmp ledger unless it
opts out with ``@pytest.mark.real_ledger`` — the marker the
``TestWireContractLedgerNonVacuitySelfTest`` class carries precisely because
its job is to prove the production import reaches the real checked-in file
(an autouse fixture must not vacuate that contract). Tests that patch the
path themselves (``_write_ledger`` helpers) still win: their inner patch
shadows this one.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import check_wire_contract_pairing as _wire_ledger

_EMPTY_LEDGER = "## Unshipped\n\n(none)\n\n## Shipped\n"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "real_ledger: this test must see the REAL checked-in wire-contract "
        "ledger (opts out of tests/scripts/conftest.py's empty-ledger isolation)",
    )


@pytest.fixture(autouse=True)
def _isolate_wire_contract_ledger(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.node.get_closest_marker("real_ledger") is not None:
        return
    ledger = tmp_path / "wire-contract-pending.md"
    ledger.write_text(_EMPTY_LEDGER, encoding="utf-8")
    monkeypatch.setattr(_wire_ledger, "DEFAULT_LEDGER_PATH", ledger)


@pytest.fixture(autouse=True)
def _restart_prune_never_touches_the_real_tmp(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """scripts/claude-restart-sessions prunes old handoff files at write time (nexus-2v7da). Any test here
    that reaches _roll or main would otherwise prune the operator's real /tmp; point the prune at a scratch
    dir for every test. A test that sets or clears NX_RESTART_PRUNE_DIR itself still wins."""
    monkeypatch.setenv("NX_RESTART_PRUNE_DIR", str(tmp_path_factory.mktemp("restart-prune")))


@pytest.fixture(autouse=True)
def _push_script_is_no_codex_shell_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """``scripts/git-push-develop.sh`` commits to a claim code when CODEX_THREAD_ID is set (nexus-o5x5r), which a test run from inside a
    Codex shell would inherit and then see an extra record option. The claim tests set it on purpose (``test_git_push_develop_sh_claim.py``)."""
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)


@pytest.fixture(autouse=True)
def _stage0_reads_no_github_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stage 0 prints the develop Service CI livelock line from a ``gh api`` read (nexus-zzbtl.5). A test that runs stage 0 must not reach
    GitHub: the line says it was not read. A test of the line itself passes its own listing to ``livelock_line(ctx, fetch=...)``."""
    monkeypatch.setenv("NX_STAGE0_NO_LIVELOCK_READ", "1")


@pytest.fixture(autouse=True)
def _push_script_reads_no_live_board_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """After ``nx ci check-hold`` refuses, ``scripts/git-push-develop.sh`` asks this checkout's ``nexus.ci_red_superseded``, which reads the
    board of whatever service the environment names. A test that drives the script must not reach one: the switch is off. A test of the
    step itself turns it on and stubs the interpreter (``test_git_push_develop_sh_superseded.py``); the harness env builder passes it through."""
    monkeypatch.setenv("NX_PUSH_SUPERSEDED_CHECK", "0")


@pytest.fixture(autouse=True)
def _stage0_runs_heavy_work_here_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off a lab host stage 0's meta-tests (the inline leg and the detached job) and its Java leg go through lab-remote (nexus-zzbtl.5), which would
    send a test's scratch tree to a pool host. The tests of the legs themselves run their stubs here; the tests of the route clear this."""
    monkeypatch.setenv("NX_LOCAL_HEAVY", "1")


@pytest.fixture
def push_record_nx_stub(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A no-op ``nx`` (it prints the status line of ``nx ci record-push``) first on PATH, for the git-push-develop.sh tests that predate its push record (RDR-252
    Step 2, nexus-igea9.2). After PUSH_OK the script writes one record through the installed ``nx`` it
    resolves, ``--skip-lock`` included, so without this every such test would reach the operator's real
    ``nx`` and tuple space (2026-11-18: 53 setup errors from the storage-touch guard). A test that puts its
    own ``nx`` ahead of this one on PATH (TestPushLock's per-test engine stand-in) still wins."""
    d = tmp_path_factory.mktemp("push-record-nx-stub")
    stub = d / "nx"
    stub.write_text("#!/usr/bin/env bash\n[[ \"${1:-} ${2:-}\" == \"ci record-push\" ]] && echo \"PUSH_RECORD_OK stub\"\nexit 0\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ.get('PATH', '')}")
    return d
