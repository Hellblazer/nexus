# SPDX-License-Identifier: AGPL-3.0-or-later
"""Private, offline observations. Never use this file to select a cluster or authorize a restart."""
from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import tempfile
import threading
import time
import uuid
from pathlib import Path

import structlog

from nexus import _winsec
from nexus.daemon import service_registry
from nexus.daemon.replace_guard import replace_with_retry

_FILE: str = "pg-upgrade-status.json"
_INTERVAL: int = 10
#: A command in progress. The second line is what only the 17 to 19 job publishes.
_PHASES: set[str] = {
    "moving", "initdb", "check", "copy", "rollback", "starting_service", "extensions", "analyze",
    "staging", "prechecks", "stopping", "manifest", "validating", "smoke", "swapping", "finalizing",
}
#: How a command ended. ``refused``, ``checked`` and ``finalized`` are the job's.
_DONE: set[str] = {
    "restored", "rollback_incomplete", "followup_failed", "complete", "interrupted", "refused", "checked", "finalized",
}
#: The next action of a 17 to 19 command that has ended, by how it ended.
_MAJOR_NEXT: dict[str, str] = {
    "complete": "PostgreSQL 19 is serving. Take a backup with `nx backup`, then `nx daemon service pg-upgrade "
                "--finalize` removes the PostgreSQL 17 copy.",
    "restored": "PostgreSQL 17 is in place. `nx daemon service pg-upgrade --apply` upgrades again.",
    "refused": "The command refused and its output says why. `nx daemon service pg-upgrade` shows the plan.",
    "checked": "Nothing was changed. `nx daemon service pg-upgrade --apply` upgrades.",
    "finalized": "Nothing to do: the PostgreSQL 17 copy is removed.",
    "followup_failed": "The storage service is down or did not pass its check. Fix the cause; `nx daemon service "
                       "pg-upgrade` shows what is next.",
}
_MAJOR_UNFINISHED: str = (
    "The command did not finish. `nx daemon service pg-upgrade` shows what is next: `--apply` resumes it, "
    "`--rollback` reverses it."
)
_RECONCILE: str = "Keep both roots. Check server state and reconcile the selected cluster and any writes before restart."
_LOG = structlog.get_logger(__name__)


class Observation:
    """One apply invocation. A heartbeat means only that the reporting thread ran."""

    def __init__(self, directory: Path, source: int, target: int | None) -> None:
        self.path = directory / _FILE
        self.fields: dict = dict(operation=uuid.uuid4().hex, source_major=source, target_major=target)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._lock = threading.Lock()
        self._warned = False

    @property
    def operation(self) -> str:
        return self.fields["operation"]

    @property
    def unavailable(self) -> bool:
        return self._warned

    def start(self, phase: str = "moving", *, evidence: Path | None = None) -> None:
        self.publish(phase, evidence=evidence)
        try:
            self._thread.start()
        except RuntimeError:
            _LOG.warning("pg_upgrade_heartbeat_unavailable")

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()
        if self.fields.get("phase") in _PHASES:
            self.publish("interrupted")

    def _run(self) -> None:
        while not self._stop.wait(_INTERVAL):
            self.pulse()

    def publish(self, phase: str, *, target: int | None = None, evidence: Path | None = None, now: int | None = None) -> None:
        with self._lock:
            stamp = int(time.time()) if now is None else now
            self.fields.setdefault("started", stamp)
            if phase in {"interrupted", "followup_failed"}:
                self.fields["last_phase"] = self.fields.get("phase")
            self.fields.update(phase=phase, changed=stamp, heartbeat=stamp)
            if target is not None:
                self.fields["target_major"] = target
            if phase == "complete":
                self.fields.pop("evidence", None)
            if evidence is not None:
                self.fields["evidence"] = str(evidence)
            self._write()

    def pulse(self, *, now: int | None = None) -> None:
        with self._lock:
            if self.fields.get("phase") in _PHASES:
                self.fields["heartbeat"] = int(time.time()) if now is None else now
                self._write()

    def _write(self) -> None:
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
                try:
                    _winsec.restrict_to_owner(temp)
                    stream.write(json.dumps(self.fields).encode())
                    stream.close()
                    replace_with_retry(temp, self.path, replace=os.replace, raise_original=True)
                finally:
                    with contextlib.suppress(OSError):
                        temp.unlink()
        except OSError:
            # Do not leave an older operation looking successful on a full volume.
            with contextlib.suppress(OSError):
                self.path.unlink()
            if not self._warned:
                _LOG.warning("pg_upgrade_observation_unavailable")
                self._warned = True


def read_status(directory: Path, *, now: int | None = None) -> dict:
    """Read a bounded local snapshot without credentials, a service or a valid data directory."""
    unknown = dict(state="unknown", writer_fence="unknown", selection="unknown", next_action=_RECONCILE)
    try:
        path = directory / _FILE
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or path.is_junction():
            return unknown
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not os.path.samestat(before, info) or _winsec.owner_only_problem(path, info.st_mode):
                return unknown
            if os.name == "nt":
                # Windows reports a synthetic uid and mode. Check the ACL and file identity instead.
                if not os.path.samestat(path.lstat(), info):
                    return unknown
            elif str(info.st_uid) != service_registry.service_identity():
                return unknown
            row = json.loads(stream.read(16385)) if info.st_size <= 16384 else None
        if not isinstance(row, dict) or not re.fullmatch("[0-9a-f]{32}", row["operation"]):
            return unknown
        phase = row["phase"]
        if phase not in _PHASES | _DONE or row.get("last_phase") not in _PHASES | {None}:
            return unknown
        if any(type(row[k]) is not int for k in ("started", "changed", "heartbeat", "source_major")):
            return unknown
        if row["target_major"] is not None and type(row["target_major"]) is not int:
            return unknown
        if "evidence" in row and not isinstance(row["evidence"], str):
            return unknown
        stamp = int(time.time()) if now is None else now
        if not 0 <= row["started"] <= row["changed"] <= row["heartbeat"] <= stamp:
            return unknown
    except (OSError, KeyError, TypeError, ValueError, RecursionError, AttributeError):
        return unknown
    done = phase in _DONE
    age = stamp - row["heartbeat"]
    state = "finished" if done else "stale" if age > 3 * _INTERVAL else "active"
    action = _RECONCILE
    if state == "active":
        action = "Wait. Check private upgrade logs for actual progress."
    elif row["target_major"] == 19:
        action = _MAJOR_NEXT.get(phase, _MAJOR_UNFINISHED)
    elif phase == "complete":
        action = "Match the operation ID to the apply output and verify service health and data. Keep both roots."
    elif row.get("last_phase") in {"extensions", "analyze", "starting_service"}:
        action = "Check service state and reconcile writes and extension updates before resuming maintenance."
    end = row["heartbeat"] if done else stamp
    return dict(unknown, state=state, operation=row["operation"], phase=phase, last_phase=row.get("last_phase"), next_action=action,
                source_major=row["source_major"], target_major=row["target_major"], evidence=row.get("evidence"),
                elapsed_s=end - row["started"], phase_age_s=end - row["changed"], heartbeat_age_s=age,
                progress="unmeasured")
