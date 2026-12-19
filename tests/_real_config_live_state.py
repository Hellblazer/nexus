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

``codex-compact-checkpoints/<thread>.g<generation>.md`` and ``.injected`` (and the ``.<thread>.<8 chars>.tmp`` sibling).
    Writer: ``nexus.hooks.codex_checkpoint``. A live Codex thread's PreCompact hook runs ``write``, which makes the
    ``.tmp`` with ``tempfile.mkstemp(prefix=".<thread>.", suffix=".tmp")``, renames it to the ``.md`` and prunes old
    generations and stale files. The restore after compaction runs ``inject_text``, which writes the ``.injected``
    sidecar. ``<thread>`` is the module's ``_SESSION`` shape and ``<generation>`` its ``_GENERATION`` shape (digits,
    ``none`` or ``unknown``).
    Why no test writes it: ``checkpoint_dir()`` resolves through ``nexus_config_dir()``, which the autouse fixture
    points at tmp, and ``tests/hooks/test_codex_session_hooks.py`` runs the hooks under its own ``home`` fixture.
    Incident: nexus-m8fak, 2026-12-18 16:23 PST. Astra's 524 Phase 3 tests all passed, and pytest returned 1 because
    the active Desktop thread compacted mid-run and wrote its ``.g12.md``, then ``.g12.injected`` at 16:25.

``codex-mail-wake-context/<thread uuid>`` (and the ``tmp<8 chars>`` sibling).
    Writer: ``nexus.codex_wake_context.record``, from a live Codex thread's SessionStart (a start, resume or restore).
    The name is the thread id in canonical lowercase UUID form. The temporary file is a ``NamedTemporaryFile`` in the
    same directory, which is then renamed over the receipt.
    Why no test writes it: the module's own ``nexus_config_dir()`` reads ``NEXUS_CONFIG_DIR``, which the autouse
    fixture sets, and ``tests/test_codex_wake_context.py`` pins it to the same answer as ``nexus.config``.
    Incident: nexus-m8fak, the same restore at 16:25:22.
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
    r"|codex-compact-checkpoints/(?:"
    r"[0-9a-fA-F][0-9a-fA-F-]{7,63}\.g(?:[0-9]+|none|unknown)\.(?:md|injected)"
    r"|\.[0-9a-fA-F][0-9a-fA-F-]{7,63}\.[a-z0-9_]{8}\.tmp"
    r")"
    r"|codex-mail-wake-context/(?:"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|tmp[a-z0-9_]{8}"
    r")"
)


def is_live_session_state(rel_path: str) -> bool:
    """Whether *rel_path* (posix, relative to the config dir) is one of the per-session files above."""
    return LIVE_SESSION_STATE_FILE.fullmatch(rel_path) is not None
