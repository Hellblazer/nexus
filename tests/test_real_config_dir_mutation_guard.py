# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-pfuns: tests for the real-config-dir mutation guard hooks added
to ``tests/conftest.py`` (``_check_real_config_dir_mutations`` and its
helpers).

The guard runs at session start (snapshots the REAL ``~/.config/nexus/``)
and session finish (diffs against the baseline; fails on any add/remove/
modify not on the allowlist). Direct testing of ``pytest_sessionfinish``
requires running pytest inside pytest; instead this tests the pure helper
functions directly, matching ``tests/test_fixture_cache_leak_guard.py``'s
approach for the sibling nexus-nifd guard.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from tests.conftest import (
    _REAL_CONFIG_DIR_ALLOWLIST_PREFIXES,
    _diff_config_dir_snapshots,
    _end_snapshot_unusable_reason,
    _is_allowlisted_config_dir_path,
    _snapshot_real_config_dir,
)


class TestSnapshotRealConfigDir:
    def test_returns_empty_when_real_dir_missing(self, tmp_path: Path) -> None:
        with patch.object(Path, "home", return_value=tmp_path):
            assert _snapshot_real_config_dir() == {}

    def test_captures_relative_path_mtime_and_size(self, tmp_path: Path) -> None:
        cfg = tmp_path / ".config" / "nexus"
        (cfg / "sub").mkdir(parents=True)
        f = cfg / "sub" / "state.json"
        f.write_text("hello")

        with patch.object(Path, "home", return_value=tmp_path):
            snap = _snapshot_real_config_dir()

        assert "sub/state.json" in snap
        mtime_ns, size = snap["sub/state.json"]
        st = f.stat()
        assert mtime_ns == st.st_mtime_ns
        assert size == st.st_size == 5

    def test_ignores_directories(self, tmp_path: Path) -> None:
        cfg = tmp_path / ".config" / "nexus"
        (cfg / "empty_dir").mkdir(parents=True)

        with patch.object(Path, "home", return_value=tmp_path):
            snap = _snapshot_real_config_dir()

        assert snap == {}


class TestDiffConfigDirSnapshots:
    """Non-vacuity pin: simulates a mutation (added / modified / removed)
    against a pure in-memory snapshot pair and asserts the guard's diff
    logic actually reports each one -- no real filesystem or pytest
    sub-session required."""

    def test_added_file_reported(self) -> None:
        before: dict[str, tuple[int, int]] = {}
        after = {"new_file.json": (100, 10)}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [("ADDED", "new_file.json")]

    def test_modified_file_reported(self) -> None:
        before = {"backfill_state.json": (100, 20)}
        after = {"backfill_state.json": (200, 25)}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [("MODIFIED", "backfill_state.json")]

    def test_modified_file_same_size_different_mtime_reported(self) -> None:
        """The exact overwrite shape found in the wild (nexus-pfuns): a
        pre-existing file whose content changed but happens to land at
        the same byte size must still be caught via mtime alone."""
        before = {"lockstep.log": (100, 4684)}
        after = {"lockstep.log": (999, 4684)}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [("MODIFIED", "lockstep.log")]

    def test_removed_file_reported(self) -> None:
        before = {"gone.json": (100, 10)}
        after: dict[str, tuple[int, int]] = {}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [("REMOVED", "gone.json")]

    def test_unchanged_file_not_reported(self) -> None:
        before = {"stable.json": (100, 10)}
        after = {"stable.json": (100, 10)}
        assert _diff_config_dir_snapshots(before, after) == []

    def test_multiple_changes_all_reported_sorted(self) -> None:
        before = {"a.json": (1, 1), "b.json": (1, 1)}
        after = {"a.json": (2, 1), "c.json": (1, 1)}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [
            ("ADDED", "c.json"), ("MODIFIED", "a.json"), ("REMOVED", "b.json"),
        ]

    def test_allowlisted_addition_not_reported(self) -> None:
        before: dict[str, tuple[int, int]] = {}
        after = {"aspect_worker_addr.default": (100, 245)}
        assert _diff_config_dir_snapshots(before, after) == []

    def test_allowlisted_modification_not_reported(self) -> None:
        before = {"current_session": (1, 36)}
        after = {"current_session": (2, 36)}
        assert _diff_config_dir_snapshots(before, after) == []

    def test_non_allowlisted_change_alongside_allowlisted_one(self) -> None:
        """An allowlisted path changing must never mask a real,
        non-allowlisted leak reported in the same diff."""
        before = {"aspect_worker_addr.default": (1, 245), "backfill_state.json": (1, 10)}
        after = {"aspect_worker_addr.default": (2, 245), "backfill_state.json": (2, 15)}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [("MODIFIED", "backfill_state.json")]

    def test_index_log_truncation_is_reachable_and_reported(self) -> None:
        """nexus-wjkc7 regression pin: ``index.log`` used to sit in BOTH
        ``_REAL_CONFIG_DIR_ALLOWLIST_PREFIXES`` and
        ``_APPEND_ONLY_REAL_CONFIG_LOGS``. The allowlist match runs first,
        inside this function, so a truncation/rewrite of ``index.log``
        never even reached the diff -- making the append-only set's
        stricter (still-catches-a-truncation) rule for it unreachable.
        Now that ``index.log`` is allowlist-free, a shrink must show up
        here as a real diff entry."""
        before = {"index.log": (1, 500)}
        after = {"index.log": (2, 10)}
        changed = _diff_config_dir_snapshots(before, after)
        assert changed == [("MODIFIED", "index.log")], (
            "a non-append write to index.log must reach the diff, not be "
            "silently absorbed by the allowlist"
        )


class TestAllowlist:
    def test_known_ambient_writers_present(self) -> None:
        """Every writer measured/reasoned during nexus-pfuns must stay on
        the allowlist -- a silent removal would re-trip the guard on
        ambient, non-test-induced activity."""
        expected = {
            "aspect_worker_addr.",
            "logs/aspect_worker_daemon",
            "logs/mcp.log",
            "current_session",
            "t1_session_lease.",
            "context/",
            "mineru.pid",
            "mcp_connect_marker.",
            "mcp_connect_check_state.",
        }
        assert expected.issubset(set(_REAL_CONFIG_DIR_ALLOWLIST_PREFIXES))

    def test_index_log_is_not_on_the_allowlist(self) -> None:
        """nexus-wjkc7: ``index.log`` is governed solely by
        ``_APPEND_ONLY_REAL_CONFIG_LOGS`` now -- it must never come back to
        this allowlist, which would make that stricter rule unreachable
        again (the allowlist's prefix match runs first, inside
        ``_diff_config_dir_snapshots``)."""
        assert "index.log" not in _REAL_CONFIG_DIR_ALLOWLIST_PREFIXES

    def test_dead_t1_addr_carveout_removed(self) -> None:
        """nexus-pfuns round 2 (coordinator directive): `t1_addr.*` was the
        retired RDR-149 P4 Chroma-lease format with zero live writers
        (`grep -rn "t1_addr\\." src/` returns only comments/docstrings
        noting readers were ported OFF it). A dead carve-out is a vacuous
        allowlist entry -- it would mask a real leak of that exact shape.
        Must never be re-added without a demonstrated live writer."""
        assert "t1_addr." not in _REAL_CONFIG_DIR_ALLOWLIST_PREFIXES

    def test_is_allowlisted_matches_prefix(self) -> None:
        assert _is_allowlisted_config_dir_path("t1_session_lease.abc123") is True
        assert _is_allowlisted_config_dir_path("current_session") is True
        assert _is_allowlisted_config_dir_path("logs/mcp.log") is True
        assert _is_allowlisted_config_dir_path("logs/mcp.log.1") is True

    def test_git_integrity_carveout_is_gone(self) -> None:
        """nexus-i93tz: the ``git-integrity/`` entry covered installed plugin
        copies that still ran the removed subagent integrity hook. v7.87.0, the
        conexus ref the marketplace pins, no longer registers it, so nothing
        current writes there and a carve-out would only mask a real leak of
        that shape."""
        assert not any(p.startswith("git-integrity") for p in _REAL_CONFIG_DIR_ALLOWLIST_PREFIXES)
        assert _is_allowlisted_config_dir_path("git-integrity/0c85547d-6e3f/state.json") is False

    def test_context_l1_cache_dir_is_allowlisted(self) -> None:
        """nexus-pfuns follow-up (2026-09-25): ``context/<repo>-<hash>.txt``
        is the RDR-072 per-repo Knowledge Map cache
        (``nexus.context.generate_context_l1`` /
        ``CONTEXT_L1_DIR = _ctx_nexus_config_dir() / "context"``), written by
        any live ``nx index repo`` background dispatch (the post-commit
        hook's ``--on-locked=skip`` run -- the same mechanism already
        covered by ``logs/index-`` and ``locks/`` above; this is a THIRD
        artifact of that one mechanism), by ``nx taxonomy`` rebuilds, and by
        ``nx context refresh``, all run by a live Claude Code session on
        this box independent of pytest. MEASURED 2026-09-25: a full
        ``pytest -n auto`` run (0 failures) exited 1 over exactly
        ``MODIFIED context/tmp-d0f036b9.txt``, coinciding with a real
        session's SessionStart hook picking up a freshly regenerated
        Knowledge Map built from the live cloud store -- no test in this
        repo produces that content (every direct ``generate_context_l1``/
        ``refresh_context_l1`` call in tests/test_context.py passes an
        explicit ``output_path=tmp_path/...``, bypassing this directory
        entirely, and every ``nx`` subprocess invocation in
        tests/test_mineru_cmd.py-adjacent suites and elsewhere isolates
        ``NEXUS_CONFIG_DIR`` -- see ``_isolate_config_dir``). The writer
        itself (``nexus.context._ctx_nexus_config_dir``) honours
        ``NEXUS_CONFIG_DIR`` too, so a test that bypasses isolation would
        still have to reach the real path through the same escape class
        the guard's own docstring already anticipates.
        """
        assert _is_allowlisted_config_dir_path("context/tmp-d0f036b9.txt") is True
        assert _is_allowlisted_config_dir_path("context/nexus-571b8edd.txt") is True
        # legacy global fallback file (CONTEXT_L1_PATH) is NOT under this
        # prefix and stays reported -- narrower than a blanket "context*"
        # match would be.
        assert _is_allowlisted_config_dir_path("context_l1.txt") is False

    def test_mineru_pid_is_allowlisted(self) -> None:
        """``mineru.pid`` (``nexus._mineru_pid._pid_file_path``) is the live
        MinerU server's own PID/port/started_at registration file,
        rewritten whenever the server (re)starts -- including a restart
        triggered by an operator's ``nx`` reinstall on this box, independent
        of any test. Same class as the already-allowlisted
        ``aspect_worker_addr.`` (a live daemon's own state file): every
        test that touches this path isolates ``NEXUS_CONFIG_DIR`` first
        (tests/test_mineru_cmd.py, tests/test_mineru_config_drift.py,
        tests/test_mineru_spawn_logging.py, tests/daemon/
        test_mineru_lifecycle.py -- all `monkeypatch.setenv`, no delenv),
        and the writer itself resolves through `nexus_config_dir()`, so it
        honours the same override. MEASURED 2026-09-25: the same day's
        earlier run tripped on `mineru.pid` alongside `last_seen_version`
        during a peer's operator-driven `nx` reinstall.
        """
        assert _is_allowlisted_config_dir_path("mineru.pid") is True
        # nested is still reported -- only the config-dir-root file is ambient.
        assert _is_allowlisted_config_dir_path("sub/mineru.pid") is False

    def test_lockstep_markers_are_allowlisted(self) -> None:
        """The conexus SessionStart lockstep hook writes ``cli_lockstep_marker``
        (through ``version_lockstep_action.write_marker``) on the first session
        after a plugin update, and ``ref_drift_lockstep_marker`` on a ref drift,
        both under ``Path.home()``. MEASURED 2026-10-07: an engine-substrate run
        failed this guard on ``MODIFIED cli_lockstep_marker``; the marker's mtime
        (11:47:52 PDT, content 7.73.0) is the SessionStart:startup of the only
        Claude Code session born that hour (18:47:51.9Z, cwd the primary,
        entrypoint cli), the first after the 7.73.0 plugin landed (11:37:29).
        Exact names: a sibling file is still reported."""
        assert _is_allowlisted_config_dir_path("cli_lockstep_marker") is True
        assert _is_allowlisted_config_dir_path("ref_drift_lockstep_marker") is True
        assert _is_allowlisted_config_dir_path("sub/cli_lockstep_marker") is False
        assert _is_allowlisted_config_dir_path("lockstep_state.json") is False

    def test_lockstep_log_is_append_only_not_allowlisted(self) -> None:
        """``lockstep.log`` is the same action's append-only record of a real
        upgrade. It belongs to the append-only rule, which still fails a
        truncation, never to the allowlist."""
        from tests.conftest import _APPEND_ONLY_REAL_CONFIG_LOGS

        assert "lockstep.log" in _APPEND_ONLY_REAL_CONFIG_LOGS
        assert _is_allowlisted_config_dir_path("lockstep.log") is False

    def test_rdr_hook_log_is_append_only_not_allowlisted(self) -> None:
        """``rdr_hook.log`` is the live RDR hook's append-only failure record, written by any session on
        the box (nexus-ys8a4). Growth is benign; a truncation or rewrite still fails."""
        from tests.conftest import _APPEND_ONLY_REAL_CONFIG_LOGS

        assert "rdr_hook.log" in _APPEND_ONLY_REAL_CONFIG_LOGS
        assert _is_allowlisted_config_dir_path("rdr_hook.log") is False

    def test_service_registry_election_flocks_are_allowlisted(self) -> None:
        """ServiceRegistry per-scope election flocks churn independently of
        pytest and must not trip the guard.

        `service_registry.py:202` builds them as
        `{tier}_elect.{scope_key}.lock` at the config ROOT, and
        `sweep_dead_t1_elect_locks` (health.py:1641) reaps dead ones, so
        they both APPEAR and VANISH while any live daemon or MCP server is
        running. Observed 2026-08-23: a full local-service-gate run failed
        with `REMOVED aspect_worker_elect.default.lock` as its ONLY finding
        (592 passed, 0 failed) while 14 nx-mcp processes served this box --
        the file was back, mtime three minutes later, before the run
        finished.

        Not a per-tier prefix, because that is whack-a-mole: five such locks
        across four tiers existed on the box that day (aspect_worker,
        mineru, t1 x2, t2). Root level only, and the `_elect.` +
        `.lock` shape together -- a bare `.lock` allowance would mask real
        leaks.
        """
        for tier in ("aspect_worker", "mineru", "t1", "t2", "storage_service"):
            rel = f"{tier}_elect.default.lock"
            assert _is_allowlisted_config_dir_path(rel) is True, rel
        assert _is_allowlisted_config_dir_path(
            "t1_elect.24c01b46-040f-41f3-8d7c-add0293a0ee5.lock"
        ) is True

    def test_election_flock_allowance_stays_narrow(self) -> None:
        """The carve-out must not become a blanket .lock allowance."""
        assert _is_allowlisted_config_dir_path("something.lock") is False
        assert _is_allowlisted_config_dir_path("data_token_mint_lock.abc") is False
        # nested is still reported -- only the root-level registry shape is ambient
        assert _is_allowlisted_config_dir_path("sub/t1_elect.default.lock") is False
        # `_elect.` without the .lock suffix is not the flock
        assert _is_allowlisted_config_dir_path("t1_elect.default.json") is False

    def test_is_allowlisted_rejects_unrelated_path(self) -> None:
        assert _is_allowlisted_config_dir_path("backfill_state.json") is False
        assert _is_allowlisted_config_dir_path("routing_log.jsonl") is False
        assert _is_allowlisted_config_dir_path("lockstep.log") is False
        assert _is_allowlisted_config_dir_path("logs/deferred_labeling.log") is False
        assert _is_allowlisted_config_dir_path("t1_addr.default") is False
        # nexus-wjkc7: index.log is governed by _APPEND_ONLY_REAL_CONFIG_LOGS
        # only -- the allowlist must reject it so a truncation reaches the
        # diff instead of being silently exempted.
        assert _is_allowlisted_config_dir_path("index.log") is False


class TestEndSnapshotUnusableReason:
    """nexus-ys8a4 item 9: a finish-time scan of a different or unreadable
    directory is reported as that, not as every baseline file REMOVED."""

    _BASE = {"a.json": (1, 1), "b.json": (2, 2)}

    def test_same_directory_with_files_is_comparable(self, tmp_path: Path) -> None:
        assert _end_snapshot_unusable_reason(tmp_path, tmp_path, self._BASE, {"a.json": (1, 1)}) is None

    def test_a_moved_directory_names_both_paths(self, tmp_path: Path) -> None:
        start, end = tmp_path / "real", tmp_path / "fence"
        reason = _end_snapshot_unusable_reason(start, end, self._BASE, {})
        assert reason is not None and str(start) in reason and str(end) in reason

    def test_an_empty_end_scan_of_a_populated_directory_is_named(self, tmp_path: Path) -> None:
        reason = _end_snapshot_unusable_reason(tmp_path, tmp_path, self._BASE, {})
        assert reason is not None and "2 watched file(s)" in reason and "(a.json, b.json)" in reason

    def test_allowlisted_files_that_vanish_are_comparable(self, tmp_path: Path) -> None:
        """Only allowlisted files at start (the diff exempts them) is no reason to refuse."""
        allowlisted = _REAL_CONFIG_DIR_ALLOWLIST_PREFIXES[0] + "x"
        assert _is_allowlisted_config_dir_path(allowlisted)
        assert _end_snapshot_unusable_reason(tmp_path, tmp_path, {allowlisted: (1, 1)}, {}) is None

    def test_an_empty_directory_that_stayed_empty_is_comparable(self, tmp_path: Path) -> None:
        assert _end_snapshot_unusable_reason(tmp_path, tmp_path, {}, {}) is None

    def test_no_recorded_start_directory_falls_back_to_the_diff(self, tmp_path: Path) -> None:
        assert _end_snapshot_unusable_reason(None, tmp_path, self._BASE, {"a.json": (1, 1)}) is None


class TestLiveSessionIdentityFilesAreAllowlisted:
    """nexus-hczdo: live sessions renew their RDR-253 identity tokens mid-run (the lease refreshes under 50 minutes
    left), so a long local run saw 12 ``identity/<pid>.<startedAt>.token`` files MODIFIED by other sessions' pids
    (marlowe 2026-11-19). Only the exact names the token writers produce are exempt, never the identity/ dir."""

    def test_the_names_the_token_writers_produce_are_exempt(self) -> None:
        for rel in (
            "identity/8275.1763560000123.token",
            "identity/8275.1763560000123.token.lock",
            "identity/8275.1763560000123.token.8275.0123456789abcdef0123456789abcdef.tmp",
            "identity/delegated/i12.token",
            "identity/delegated/i12.token.lock",
            "identity/pending.8275.1763560000",
        ):
            assert _is_allowlisted_config_dir_path(rel), rel

    def test_anything_else_under_identity_is_still_reported(self) -> None:
        for rel in (
            "identity/",
            "identity/registry.json",
            "identity/8275.token",
            "identity/abc.123.token",
            "identity/8275.1763560000123.token.bak",
            "identity/delegated/alpha.token",
            "identity/delegated/i12.token.tmp",
            "identity/sub/8275.1763560000123.token",
            "identity/pending.8275",
            "xidentity/8275.1763560000123.token",
        ):
            assert not _is_allowlisted_config_dir_path(rel), rel


_OWNER_HASH = "9a175c427422cc1e99464e877b0768b5934e5af66afc0d6e1ffb1de58f85ec58"


class TestLiveSessionStateIsIgnoredButConfigIsNot:
    """nexus-pfuns, 2026-11-28: ``meta_tests.py run`` and a develop push were refused over
    ``identity/work-owners/<hash>.json`` appearing or vanishing mid-run. Every live session's
    ``nx identity work register`` writes it, and a session ending removes it; no test does.
    The same holds for ``auras/loaded-<pid>.<startedAt>.json``, which each live MCP server writes at
    session start and removes at exit. Each case drives the guard's own diff on in-memory snapshots
    (a planted add, modify and remove), and pairs it with a ``config.yml`` change that must still trip."""

    LIVE_STATE = (
        f"identity/work-owners/{_OWNER_HASH}.json",
        f"identity/work-owners/{_OWNER_HASH}.8275.tmp",
        "auras/loaded-8275.1795782918870.json",
        "auras/loaded-8275.1795782918870.json.8275.0123456789abcdef0123456789abcdef.tmp",
        "deferred_labeling.pid",
        "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md",
        "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.injected",
        "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.gnone.md",
        "codex-compact-checkpoints/.019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.k3_9xq0a.tmp",
        "codex-mail-wake-context/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01",
        "codex-mail-wake-context/tmpa1b2_c3d",
    )

    def test_an_add_a_modify_and_a_remove_are_ignored(self) -> None:
        for rel in self.LIVE_STATE:
            assert _diff_config_dir_snapshots({}, {rel: (1, 10)}) == [], f"add {rel}"
            assert _diff_config_dir_snapshots({rel: (1, 10)}, {rel: (2, 12)}) == [], f"modify {rel}"
            assert _diff_config_dir_snapshots({rel: (1, 10)}, {}) == [], f"remove {rel}"

    def test_a_config_change_in_the_same_run_still_trips(self) -> None:
        for rel in self.LIVE_STATE:
            before = {rel: (1, 10), "config.yml": (1, 100)}
            after = {rel: (2, 12), "config.yml": (2, 101)}
            assert _diff_config_dir_snapshots(before, after) == [("MODIFIED", "config.yml")], rel
            assert _diff_config_dir_snapshots({}, {rel: (1, 10), "config.yml": (2, 5)}) == [("ADDED", "config.yml")], rel
            assert _diff_config_dir_snapshots({rel: (1, 10), "config.yml": (1, 5)}, {}) == [
                ("REMOVED", "config.yml")
            ], rel

    def test_the_exemption_is_as_narrow_as_the_writers_path_shape(self) -> None:
        for rel in (
            "identity/work-owners/",
            "identity/work-owners/registry.json",
            f"identity/work-owners/{_OWNER_HASH[:63]}.json",  # a short hash
            f"identity/work-owners/{_OWNER_HASH.upper()}.json",
            f"identity/work-owners/{_OWNER_HASH}.json.bak",
            f"identity/work-owners/{_OWNER_HASH}.tmp",  # the tmp name carries the writer's pid
            f"identity/work-owners/sub/{_OWNER_HASH}.json",
            f"identity/{_OWNER_HASH}.json",
            f"work-owners/{_OWNER_HASH}.json",
            f"xidentity/work-owners/{_OWNER_HASH}.json",
            "identity/registry.json",
            "identity/delegated/alpha.json",
            "auras/",
            "auras/loaded-8275.json",
            "auras/loaded-abc.123.json",
            "auras/loaded-8275.1795782918870.json.bak",
            "auras/loaded-8275.1795782918870.tmp",
            "auras/other.json",
            "auras/sub/loaded-8275.1795782918870.json",
            "loaded-8275.1795782918870.json",
            # the tmp siblings: the writer's pid is digits, the aura suffix is exactly 32 lowercase hex
            f"identity/work-owners/{_OWNER_HASH}.abc.tmp",
            f"identity/work-owners/{_OWNER_HASH}..tmp",
            f"identity/work-owners/{_OWNER_HASH}.8275.8275.tmp",
            "auras/loaded-1.2.json.1." + "a" * 31 + ".tmp",
            "auras/loaded-1.2.json.1." + "a" * 33 + ".tmp",
            "auras/loaded-1.2.json.1." + "A" * 32 + ".tmp",
            "auras/loaded-1.2.json.1." + "a" * 31 + "A.tmp",
            "auras/loaded-1.2.json.abc." + "a" * 32 + ".tmp",
            "auras/loaded-1.2.json.f1." + "a" * 32 + ".tmp",
            "auras/loaded-1.2.json.1." + "g" * 32 + ".tmp",
            "auras/loaded-1.2.json.1.tmp",
            # deferred_labeling.pid is the one root-level name: no suffix, no directory, no sibling
            "deferred_labeling.pid.bak",
            "deferred_labeling.pid.1",
            "deferred_labeling.log",
            "logs/deferred_labeling.pid",
            "sub/deferred_labeling.pid",
            "xdeferred_labeling.pid",
            # nexus-m8fak: the Codex checkpoint and wake receipt, by their writers' exact shapes
            "codex-compact-checkpoints/",
            "codex-compact-checkpoints/config.yml",
            "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.md",
            "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md.bak",
            "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.txt",
            "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.gabc.md",
            "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g.md",
            "codex-compact-checkpoints/../019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md",
            "codex-compact-checkpoints/sub/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md",
            "codex-compact-checkpoints/zz019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md",
            "codex-compact-checkpoints/abc.g12.md",
            "codex-compact-checkpoints/.019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.k3_9xq0.tmp",
            "codex-compact-checkpoints/.019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.K3_9XQ0A.tmp",
            "codex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.k3_9xq0a.tmp",
            "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md",
            "xcodex-compact-checkpoints/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.g12.md",
            "codex-mail-wake-context/",
            "codex-mail-wake-context/019B7C2E-4A10-7C11-8D3E-5F6A7B8C9D01",
            "codex-mail-wake-context/019b7c2e4a107c118d3e5f6a7b8c9d01",
            "codex-mail-wake-context/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01.json",
            "codex-mail-wake-context/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01/x",
            "codex-mail-wake-context/tmpa1b2_c3",
            "codex-mail-wake-context/tmpA1B2_C3D",
            "codex-mail-wake-context/config.yml",
            "codex-mail-wake-context-x/019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01",
            "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01",
        ):
            assert not _is_allowlisted_config_dir_path(rel), rel

    #: Names weighed and kept visible (nexus-pfuns, 2026-11-28): writer, how often it changes, why it stays reported.
    REJECTED = {
        "config.yml": "the user's settings; a test that writes it has leaked, whoever else edits it",
        "config.yml.lock": "taken only around a config.yml write (last mtime 09-28), so a change here means one happened",
        "console.nexus.pid": "console.py:30, written when an operator starts or stops `nx console` (April and October "
        "mtimes); not per session, and a test that starts a console unisolated is the leak to catch",
        "ask-answer.lock": "ask.py:155 opens it O_CREAT and takes a flock, never writes or unlinks, so an existing "
        "file's mtime and size never move; only a first-ever creation shows, and a test must not make it",
        "aspect_validation.jsonl": "enrich.py:1574, an append-only outcomes log from `nx enrich`; no incident, and if "
        "one comes it belongs in _APPEND_ONLY_REAL_CONFIG_LOGS (growth only), not in the allowlist",
        "install_ping.last": "install_ping.py:82, rewritten about once a day by a real CLI; no incident",
    }

    def test_nothing_else_this_tracks_became_ambient(self) -> None:
        for rel, why in self.REJECTED.items():
            assert why, rel
            assert _diff_config_dir_snapshots({}, {rel: (1, 1)}) == [("ADDED", rel)], rel

    def test_the_paths_the_exemptions_cover_resolve_under_the_isolated_config_dir(self, tmp_path: Path) -> None:
        """The shapes above can no longer trip the guard, so a test that reached the REAL files would pass
        silently. With the suite's autouse fixtures active, the three writers' paths resolve under this test's
        isolated config dir (nexus-pfuns)."""
        import os

        from nexus import config
        from nexus.auras.loaded_state import state_dir
        from nexus.daemon.installer import DEFERRED_LABELING_PID_NAME
        from nexus.codex_wake_context import _receipt_path
        from nexus.hooks.codex_checkpoint import checkpoint_dir
        from nexus.identity.work import OWNER_DIR_NAME, default_owner_dir

        isolated = Path(os.environ["NEXUS_CONFIG_DIR"]).resolve()
        real = Path.home().joinpath(".config", "nexus").resolve()
        assert real not in (isolated, *isolated.parents)
        assert tmp_path.resolve() in (isolated, *isolated.parents), "the config dir is this test's own tmp tree"
        assert config.nexus_config_dir().resolve() == isolated
        for p in (
            default_owner_dir() / OWNER_DIR_NAME,
            state_dir(config.nexus_config_dir()),
            config.nexus_config_dir() / DEFERRED_LABELING_PID_NAME,
            checkpoint_dir(),
            _receipt_path("019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"),
        ):
            p = p.resolve()
            assert isolated in (p, *p.parents), p
            assert real not in (p, *p.parents), p

    def test_the_fail_message_names_every_place_an_exemption_lives(self) -> None:
        from tests._real_config_live_state import EXEMPTION_HOMES

        for home in (
            "_REAL_CONFIG_DIR_ALLOWLIST_PREFIXES",
            "_LIVE_SESSION_IDENTITY_FILE",
            "tests/_real_config_live_state.py",
        ):
            assert home in EXEMPTION_HOMES, home
        conftest_src = (Path(__file__).parent / "conftest.py").read_text(encoding="utf-8")
        assert "in {EXEMPTION_HOMES}" in conftest_src, "the guard's FAIL text prints the homes"


class TestLiveCodexWritersCoexistWithTheGuard:
    """nexus-m8fak: a live Codex thread that compacts or restores during a run writes its checkpoint, the restore
    sidecar and the wake receipt into the real config dir. Run the real writers into a stand-in home, scan it the
    way the guard scans the real one, and the guard reports nothing; a config.yml write in the same run still trips."""

    THREAD = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"

    def _live_writes(self, cfg: Path, hours_later: int = 0) -> None:
        """One compaction and restore of the thread; a later call is a later compaction, whose restore injects again."""
        from datetime import datetime, timedelta, timezone

        from nexus import codex_wake_context
        from nexus.hooks import codex_binding, codex_checkpoint

        now = datetime.now(timezone.utc) + timedelta(hours=hours_later)
        binding = codex_binding.Binding("bound", identity="i9", generation="12")
        path = codex_checkpoint.write(
            {"session_id": self.THREAD, "trigger": "auto", "cwd": str(cfg)},
            now=now, probe=lambda argv, cwd, timeout: None, binding=binding,
        )
        assert path == cfg / "codex-compact-checkpoints" / f"{self.THREAD}.g12.md", path
        assert codex_checkpoint.inject_text(self.THREAD, now=now + timedelta(minutes=1), binding=binding) is not None
        assert (cfg / "codex-compact-checkpoints" / f"{self.THREAD}.g12.injected").is_file()
        codex_wake_context.record(self.THREAD, "a" * 64 + "." + "b" * 64 + "." + "c" * 64)
        assert (cfg / "codex-mail-wake-context" / self.THREAD).is_file()

    def test_the_real_writers_leave_nothing_for_the_guard_to_report(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        cfg = tmp_path / ".config" / "nexus"
        cfg.mkdir(parents=True)
        (cfg / "config.yml").write_text("a: 1\n")
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
        with patch.object(Path, "home", return_value=tmp_path):
            before = _snapshot_real_config_dir()
            self._live_writes(cfg)
            after = _snapshot_real_config_dir()
            assert {rel for rel in after if rel.startswith("codex-")} == {
                f"codex-compact-checkpoints/{self.THREAD}.g12.md",
                f"codex-compact-checkpoints/{self.THREAD}.g12.injected",
                f"codex-mail-wake-context/{self.THREAD}",
            }, "the scan saw the writers' files (control: it is not blind to them)"
            assert _diff_config_dir_snapshots(before, after) == []

            (cfg / "config.yml").write_text("a: 2, changed\n")
            self._live_writes(cfg, hours_later=1)
            assert _diff_config_dir_snapshots(before, _snapshot_real_config_dir()) == [("MODIFIED", "config.yml")]
