# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-session state that live sessions write into the REAL ``~/.config/nexus/`` while a test run is going.

The real-config-dir mutation guard (``tests/conftest.py``, nexus-pfuns) fails a run on any file added, changed or
removed under the real config dir that is not exempt. The paths here are written by OTHER sessions on the box, at
their start, mid-run and end, so a run overlapping any session's start or end failed on them with no test involved.
Each is matched by the exact shape its writer produces, never by directory: a ``config.yml`` or any other file a test
could write by accident is still reported. ``tests/test_real_config_dir_mutation_guard.py``
(``TestLiveSessionStateIsIgnoredButConfigIsNot``) pins each shape and its narrowness.

``identity/work-owners/<sha256 hex>.json`` (and its ``<sha256 hex>.<pid>.tmp`` sibling).
    Writer: ``nexus.identity.work.record_owner`` (``src/nexus/identity/work.py:550`` calls it from
    ``register_own``; ``clear_owner`` at ``:544`` removes it; ``prune_owner_records`` unlinks dead ones on every
    registration). It runs for every ``nx identity work register``/``run``, ``nx ci wait`` and ``nx tuple wait`` of any
    live session, and the file is the sha256 of ``identity\\0kind\\0ref``, so a session ending or a new wait adds or
    removes one. The ``.tmp`` is ``path.with_suffix(f".{os.getpid()}.tmp")`` (``work.py:244``).
    Why no test writes it: every test that records an owner passes its own ``tmp_path`` identity directory
    (``tests/identity/test_work_stale_probe.py``, ``test_reap.py``), and the writers that default to
    ``default_owner_dir()`` resolve it through ``nexus_config_dir()``, which the autouse ``_isolate_config_dir``
    fixture points at tmp.
    Incident: 2026-11-28, a ``scripts/meta_tests.py run`` and a develop push (``push_check_gate.py``) were refused over
    exactly one ``identity/work-owners/<hash>.json`` change.

``auras/loaded-<claude pid>.<startedAt>.json`` (and its ``.json.<pid>.<hex32>.tmp`` sibling).
    Writer: ``nexus.auras.loaded_state.write_state`` (``src/nexus/auras/loaded_state.py``), called by the live MCP
    server's ``_StateWriter`` (``src/nexus/auras/session.py:621``) when a session's auras load, and removed by
    ``remove_own_state_files`` (``session.py:570``, run from ``mcp/core.py:_remove_aura_state_files`` at server exit).
    One per live session, so a session starting or ending during a run adds or removes one.
    Why no test writes it: ``tests/auras/*`` and ``tests/mcp/test_exit_removes_aura_state.py`` give the writer a
    ``tmp_path`` directory, and the server path resolves through the isolated ``nexus_config_dir()``.
    Incident: the same class as the identity token files exempted for nexus-hczdo; found beside work-owners on
    2026-11-28 (sessions on this box wrote 14 of them on 11-27).

``deferred_labeling.pid`` (exact name, config root).
    Writer: ``_spawn_deferred_labeling`` (``src/nexus/commands/index.py:2652``; the write is at ``:2714``, name from
    ``nexus.daemon.installer.DEFERRED_LABELING_PID_NAME``), which a real ``nx index repo`` runs after indexing. Any
    session's post-commit hook starts one, so it is the fourth artifact of that dispatch beside the already-exempt
    ``logs/index-``, ``locks/`` and ``context/``. Its pid is read only by ``nx uninstall``.
    Why no test writes it: ``tests/test_deferred_labeling.py`` sets ``NEXUS_CONFIG_DIR`` to ``tmp_path`` and asserts the
    file lands there; the writer resolves through ``nexus_config_dir()``.
    Incident: a peer session rewrote it at 02:46 on 2026-11-28 (``logs/deferred_labeling.log``: "Relabeled 67/67
    topics" against the real catalog, which no test does).
"""
from __future__ import annotations

import re

#: Where an exemption can live. The guard's FAIL line prints this, so a reader adding one finds all three homes.
EXEMPTION_HOMES = (
    "_REAL_CONFIG_DIR_ALLOWLIST_PREFIXES and _LIVE_SESSION_IDENTITY_FILE (tests/conftest.py), "
    "or LIVE_SESSION_STATE_FILE (tests/_real_config_live_state.py)"
)

LIVE_SESSION_STATE_FILE = re.compile(
    r"deferred_labeling\.pid"
    r"|identity/work-owners/[0-9a-f]{64}\.(?:json|[0-9]+\.tmp)"
    r"|auras/loaded-[0-9]+\.[0-9]+\.json(?:\.[0-9]+\.[0-9a-f]{32}\.tmp)?"
)


def is_live_session_state(rel_path: str) -> bool:
    """Whether *rel_path* (posix, relative to the config dir) is one of the per-session files above."""
    return LIVE_SESSION_STATE_FILE.fullmatch(rel_path) is not None
