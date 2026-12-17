# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only snapshot of the operator's real ``nexus-service`` unit as its service manager reports it, and the
diff the end-of-run guard uses (moved out of ``tests/conftest.py``, nexus-zzbtl).

``tests/conftest.py`` keeps ``_snapshot_manager_state`` and ``_diff_manager_state`` as thin names over these.
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Mapping

from tests._bounded_ps import bounded_run

#: Seconds each manager read may take before the probe reports it ``unavailable``. Read at call time.
MANAGER_PROBE_TIMEOUT_S = 10.0


def snapshot_manager_state(*, real_env: Mapping[str, str], opted_out: bool) -> dict[str, str]:
    """Read-only state of the operator's real ``nexus-service`` unit, as the
    service MANAGER reports it, which a file hash cannot see: ``bootout`` and
    ``disable --now`` leave the unit file intact.

    systemd: ``systemctl --user show nexus-service.service -p
    NRestarts,UnitFileState,FragmentPath``. launchd: ``launchctl print
    gui/<uid>/com.nexus.service`` (loaded or not, and its ``state``). Both are
    read-only verbs. Absence (no manager, no user bus, label not loaded) is a
    value, not an error: ``{"systemd": "unavailable"}`` before and after is no
    change, and "tolerated if absent" is the contract.

    *real_env* is the manager-locating environment captured before the fence; *opted_out* is
    ``NX_NO_MANAGER_STATE_PROBE``. Each read goes through :func:`tests._bounded_ps.bounded_run`: a manager
    that does not answer in time, or whose command cannot be started, reads ``timeout`` (nexus-zzbtl); a command that
    ran and exited non-zero keeps its old mapping (``unavailable`` for systemd, ``absent`` for launchd)."""
    if opted_out:
        return {}
    env = dict(os.environ)
    env.update(real_env)
    state: dict[str, str] = {}
    # bounded_run never raises; None is a give-up (timeout or spawn failure), which reads "timeout".
    if shutil.which("systemctl", path=env.get("PATH")):
        r = bounded_run(
            ["systemctl", "--user", "show", "nexus-service.service",
             "-p", "NRestarts,UnitFileState,FragmentPath"],
            timeout=MANAGER_PROBE_TIMEOUT_S, env=env,
        )
        if r is None:
            state["systemd"] = "timeout"
        else:
            if r[0] == 0:
                for line in r[1].splitlines():
                    key, _, value = line.partition("=")
                    if key in ("NRestarts", "UnitFileState", "FragmentPath"):
                        state[f"systemd:{key}"] = value
            if not any(k.startswith("systemd:") for k in state):
                state["systemd"] = "unavailable"
    if shutil.which("launchctl", path=env.get("PATH")):
        r = bounded_run(
            ["launchctl", "print", f"gui/{os.getuid()}/com.nexus.service"], timeout=MANAGER_PROBE_TIMEOUT_S, env=env,
        )
        if r is None:
            state["launchd"] = "timeout"
        elif r[0] != 0:
            state["launchd"] = "absent"
        else:
            state["launchd"] = "loaded"
            for line in r[1].splitlines():
                stripped = line.strip()
                if stripped.startswith("state = "):
                    state["launchd:state"] = stripped[len("state = "):]
                    break
    return state


def diff_manager_state(
    before: dict[str, str], after: dict[str, str],
) -> tuple[list[str], list[str]]:
    """``(changes, notes)``. A changed ``UnitFileState`` / ``FragmentPath`` /
    loaded-or-not / launchd ``state`` is a CHANGE. A rising ``NRestarts`` is only
    a NOTE: a unit that was already crash-looping when the session started (the
    qwentescence unit, restarting every 5 s) keeps counting for reasons that are
    not this session's, so failing the run on it would be wrong, but the
    number is exactly what pointed at the hijacked unit and is worth printing.

    Every key of a manager (``systemd*`` or ``launchd*``) is skipped when either snapshot reads that manager
    ``"timeout"``: the probe gave up on that side, so a reading on the other side proves nothing changed. A
    manager that answered "unavailable" or "absent" is a value like any other."""
    changes: list[str] = []
    notes: list[str] = []
    gave_up = {m for m in ("systemd", "launchd") if "timeout" in (before.get(m), after.get(m))}
    for key in sorted(before.keys() | after.keys()):
        b, a = before.get(key), after.get(key)
        if b == a:
            continue
        if key.partition(":")[0] in gave_up:
            continue  # a manager the probe gave up on, on one side, is no verdict on its keys (nexus-zzbtl)
        if key == "systemd:NRestarts":
            notes.append(f"{key} {b} -> {a}")
        else:
            changes.append(f"{key} {b!r} -> {a!r}")
    return changes, notes
