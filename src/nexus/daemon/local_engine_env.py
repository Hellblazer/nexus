# SPDX-License-Identifier: AGPL-3.0-or-later
"""The environment every LOCAL engine is launched with.

Two launchers start a local engine: the storage-service supervisor
(:mod:`nexus.daemon.storage_service_daemon`) and the PostgreSQL upgrade's private
pre-admission engine (:mod:`nexus.db.pg_upgrade.engine_smoke`). Both apply
:func:`apply_local_engine_env`, so a setting added here reaches both.
"""
from __future__ import annotations

from nexus.db.onnx_model_root import (
    ENV_DJL_CACHE_DIR,
    ENV_DJL_ENGINE_CACHE_DIR,
    ENV_MODEL_DIR,
    ENV_ORT_NATIVE_DIR,
    apply_djl_cache_env,
    apply_ort_native_env,
    service_onnx_models_root,
)

#: The engine setting that decides whether an ownerless chunk write is refused or only logged
#: (RDR-223 Phase 3 Step 2). An unset value means log-only on the engine; the local launch sets enforce.
OWNERLESS_WRITE_MODE_ENV = "NX_OWNERLESS_WRITE_MODE"
#: RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the engine's chunk-metadata allow-list mode, the same
#: shape as the ownerless-write mode: unset or blank is log-only on the engine, ``enforce`` refuses
#: a chunk write that names a key outside the CHUNK set with the typed 422 ``chunk_metadata_key_refused``.
CHUNK_KEY_CHECK_MODE_ENV = "NX_CHUNK_KEY_CHECK_MODE"
#: The engine setting that overrides every registered data move's ``sleep_ms``, the pause between a move's
#: chunks (``DataMoveWorker.SLEEP_ENV``; 0 to 60000, read at engine boot, unset or blank means each move keeps
#: its own). The local launch sets 0 (nexus-880-upgrade-floor-wait, Sam 2026-12-14 "Fast moves on local").
DATA_MOVE_SLEEP_ENV = "NX_DATA_MOVE_SLEEP_MS"
#: The engine setting for how many dml_utils workers run one data move's chunks at once
#: (``DataMoveWorker.THREADS_ENV``; the engine clamps it to 1-4 and reads it only when ``NX_ENGINE_LOCAL`` is ``1``,
#: so a managed engine keeps one worker). The local launch sets 3 (nexus-zzbtl): the rdr229-stamp-chunks move is
#: 96% HNSW inserts, and four parallel sessions measured 2.8x faster than one.
DATA_MOVE_THREADS_ENV = "NX_DATA_MOVE_THREADS"
DATA_MOVE_THREADS_DEFAULT = "3"

#: The engine's per-collection index settings (RDR-227, ``PgSession``). No local launch sets one; an operator may.
SEARCH_PCI_ENVS: tuple[str, ...] = (
    "NX_SEARCH_PCI",
    "NX_SEARCH_PCI_BUILD_MEM_MB",
    "NX_SEARCH_PCI_BUILD_MIN_ROWS",
    "NX_SEARCH_PCI_MAX_PER_LEAF",
    "NX_SEARCH_PCI_REINDEX",
    "NX_SEARCH_PCI_SWEEP_SECONDS",
)

#: The variables :func:`apply_local_engine_env` leaves alone when an operator has set them. A launcher that
#: builds its environment from scratch copies these from its own environment first.
LOCAL_ENGINE_OPERATOR_ENVS: tuple[str, ...] = (
    OWNERLESS_WRITE_MODE_ENV,
    CHUNK_KEY_CHECK_MODE_ENV,
    DATA_MOVE_SLEEP_ENV,
    DATA_MOVE_THREADS_ENV,
    ENV_DJL_CACHE_DIR,
    ENV_DJL_ENGINE_CACHE_DIR,
    ENV_ORT_NATIVE_DIR,
    *SEARCH_PCI_ENVS,
)


def apply_local_engine_env(env: dict[str, str]) -> None:
    """Set on *env* what a local engine is launched with. Credentials, database URLs, the listener, the token and
    the embedder settings are the launcher's own."""
    # nexus-03bcg: arm the Java-side parent-death watchdog so the JVM exits if
    # its launcher dies — the portable (Linux + macOS) orphan-prevention
    # complement to the Linux-only PR_SET_PDEATHSIG preexec. Only a launched
    # JVM gets this (standalone binary runs do not), so a dead launcher never
    # leaves an orphaned-but-serving service. NX_SERVICE_BIND (container bind
    # override, default loopback) passes through via env inheritance.
    env["NX_SERVICE_PARENT_DEATH_EXIT"] = "1"
    # RDR-210 Phase 6 Step 2 (nexus-f98bg): these launchers start the LOCAL engine, the only one that
    # runs the cross-model re-embed job runner and answers its control routes. The managed (cloud) engine
    # is not started here and never sees the variable, so it has no runner. Forced, not setdefault: an
    # operator's inherited value must not turn a local engine's runner off by accident or a managed
    # one's on. The engine reads the value 1, ignoring surrounding whitespace.
    env["NX_ENGINE_LOCAL"] = "1"
    # RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the engine treats an UNSET
    # NX_OWNERLESS_WRITE_MODE as log-only (the first production deploy must not refuse
    # anything until the would-refuse log has been read). A LOCAL install has no such
    # soak: it runs the engine this client was built and gated with, so it enforces. Set
    # explicitly, but never over an operator's own value (a log-only census run sets it).
    # An EMPTY or blank value is "unset", not an operator's choice: the engine parses blank
    # as log-only (OwnerlessWriteMode.parse), so setdefault, which keeps an empty string,
    # would hand a local install a silently log-only engine.
    if not env.get(OWNERLESS_WRITE_MODE_ENV, "").strip():
        env[OWNERLESS_WRITE_MODE_ENV] = "enforce"
    # RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the chunk-metadata allow-list runs log-only on a local
    # launch (the 0.1.205 / 8.5.10 release posture, as on the managed service), set explicitly so the
    # posture does not hang on the engine's own default. Enforce is opt-in: an operator's own non-blank
    # value passes through. A blank value is "unset", not a choice. The enforce default flips later.
    if not env.get(CHUNK_KEY_CHECK_MODE_ENV, "").strip():
        env[CHUNK_KEY_CHECK_MODE_ENV] = "log-only"
    # nexus-880-upgrade-floor-wait (Sam 2026-12-14, "Fast moves on local"): the RDR-229 stamp moves are
    # registered at production pacing (the chunks move pauses 20 s per 100 rows, about 4.8 h on 86k rows),
    # which is right for the shared cloud engine and far too slow for a one-user local store, where it holds
    # the boot floor and every search behind it for hours. A local launch runs the moves without the pause;
    # the cost is a burst of WAL while they run (about 2 GB on a store that size). Only a local launcher
    # applies this, so the managed engine keeps each move's own pacing. An operator's own value wins
    # (a throttled run sets one); a blank value is "unset", as for the two settings above.
    if not env.get(DATA_MOVE_SLEEP_ENV, "").strip():
        env[DATA_MOVE_SLEEP_ENV] = "0"
    # nexus-zzbtl: the chunk moves run on three dml_utils workers on a local store, not one (the stamp of
    # nexus.chunks is about 615 s of a 728 s upgrade on 86k rows, 96% of it HNSW inserts that parallelise: 2.8x with
    # four sessions). Three leaves max_worker_processes (8) room for the index builds' parallel workers. The engine
    # clamps the value to 1-4 and reads it only beside the NX_ENGINE_LOCAL=1 set above, so a managed engine, which
    # no local launcher starts, keeps one worker. An operator's own value wins; a blank value is "unset".
    if not env.get(DATA_MOVE_THREADS_ENV, "").strip():
        env[DATA_MOVE_THREADS_ENV] = DATA_MOVE_THREADS_DEFAULT

    # nexus-ogccs: pass the provisioner's resolved onnx_models root
    # explicitly so launcher and engine agree by construction. The
    # engine's own fallback is user.home (the passwd entry), which
    # diverges from the $HOME-derived path the provisioner writes under
    # whenever HOME is overridden (containers, sandbox harnesses, CI) —
    # green "model ready" then an engine crash at boot. Idempotent when
    # the caller already set it: service_onnx_models_root() returns that
    # same value.
    env[ENV_MODEL_DIR] = str(service_onnx_models_root())
    # RDR-224 guest walk: DJL extracts its tokenizer library under
    # ~/.djl.ai by default, a directory nothing of ours removes. Point it
    # under ~/.cache/nexus so `nx uninstall --remove-data` covers it.
    apply_djl_cache_env(env)
    # nexus-8ool4: ONNX Runtime's native libraries extract once into one
    # per-version directory instead of ~16 MB into /tmp per start. The
    # same root the engine would resolve, passed explicitly like the two
    # above so a HOME override cannot split launcher and engine.
    apply_ort_native_env(env)
