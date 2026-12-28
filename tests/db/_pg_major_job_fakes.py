# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in install for the upgrade job's tests: real directories, record, locks, cutover and quiesce; fake
programs and servers. ``tests/db/test_pg_major_job_crash.py`` runs it in a child process it kills."""
from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from nexus.backup.verify import BackupVerificationError
from nexus.daemon import replace_quiesce
from nexus.daemon.binary_install import pg_bundle_asset_name
from nexus.db.pg_upgrade import job, source_check, start_fence, state
from nexus.db.pg_upgrade.local_steps import LocalSteps, SourceFacts

SOURCE_ID, TARGET_ID = "123", "456"
OMITTED = ("voyage-code-3",)
OLD_ARCHIVE, NEW_ARCHIVE = b"old-bundle", b"new-bundle"
OK = SimpleNamespace(ok=True, failures=(), repaired=(), probes=())


def control(identifier: str) -> str:
    version = "1905" if identifier == TARGET_ID else "1700"
    return f"pg_control version number:            {version}\nDatabase system identifier:           {identifier}\n"


def recovery_pair(directory: Path, archive: bytes) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    asset = pg_bundle_asset_name()
    (directory / asset).write_bytes(archive)
    digest = hashlib.sha256(archive).hexdigest()
    (directory / "nexus-pg.meta.json").write_text(json.dumps({"asset": asset, "sha256": digest}))
    return digest


def make_install(root: Path) -> None:
    """A stopped 17 install: data, bundle tree, credentials and the recovery pair."""
    (root / "postgres/pg_tblspc").mkdir(parents=True)
    (root / "postgres/PG_VERSION").write_text("17\n")
    (root / "pg-bundle").mkdir()
    (root / "pg-bundle/binary").write_text("17")
    (root / "pg_credentials").write_text(f"PG_DATA={root / 'postgres'}\nPG_PORT=1\n")
    recovery_pair(root / "service", OLD_ARCHIVE)


def patch_controldata(setattr_: Callable[..., None]) -> None:
    """No PostgreSQL programs here: the source check and the target identifier read fixed values."""
    def probe(argv: list[str], **_kwargs: Any) -> SimpleNamespace:
        data = Path(argv[-1])
        version = (data / "PG_VERSION").read_text().strip()
        return SimpleNamespace(returncode=0, stderr="", stdout=control(TARGET_ID if version == "19" else SOURCE_ID))

    setattr_(source_check, "run_bounded", probe)
    setattr_(source_check, "verify_source", lambda _root, _record: None)
    from nexus.db.pg_upgrade import cutover  # noqa: PLC0415 - patched where it was imported by name

    setattr_(cutover, "verify_source", lambda _root, _record: None)


class FakeSteps:
    """The job's outside world. ``events`` is ``(name, recorded phase)`` per call; ``hooks[name]`` runs first and
    may raise; ``running`` are the data directories with a server, ``service`` whether the service is up."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.job_dir = root / "service/pg19-job"
        self.events: list[tuple[str, str | None]] = []
        self.hooks: dict[str, Callable[[], object]] = {}
        self.running: set[Path] = set()
        self.service = False
        self.refusals: tuple = ()
        self.tablespaces: tuple = ()
        self.sweeps = 0
        self.engine_refusal: str | None = None
        self.verdict = OK
        self.dropped: list[str] = []
        self.verified: list[Path] = []
        self.rejected: set[str] = set()
        self.backups = root / "backups"
        self.said: list[str] = []
        self.stop_outcome = SimpleNamespace(pids=(1,), refused=(), stubborn=(), unsignalled=())

    def _event(self, name: str) -> None:
        record = state.read_state(self.root)
        self.events.append((name, None if record is None else record.phase.value))
        if hook := self.hooks.get(name):
            hook()

    def names(self) -> list[str]:
        return [name for name, _ in self.events]

    def phase_at(self, name: str) -> str | None:
        return next(phase for event, phase in self.events if event == name)

    # -- install, servers, service ----------------------------------------------

    def data(self) -> Path:
        return self.root / "postgres"

    def tree(self) -> Path:
        return self.root / "pg-bundle"

    def next_tree(self) -> Path:
        return self.root / "pg-bundle.next"

    def engine_version_refusal(self) -> str | None:
        return self.engine_refusal

    def source_running(self) -> bool:
        return self.data() in self.running

    def start_source(self) -> None:
        self._event("start_source")
        with start_fence.pg_start(self.root):
            self.running.add(self.data())

    def stop_server(self, data: Path, _tree: Path) -> None:
        if data in self.running:
            self._event("stop_server")
            self.running.discard(data)

    def stop_service(self) -> None:
        self._event("stop_service")
        self.service = False

    def start_service(self) -> None:
        self._event("start_service")
        with start_fence.pg_start(self.root):
            self.running.add(self.data())
        self.service = True

    def quiesce(self):
        def stop_service() -> SimpleNamespace:
            was = self.service
            self.stop_service()
            return self.stop_outcome if was else SimpleNamespace(pids=(), refused=(), stubborn=(), unsignalled=())

        def stop_pg() -> None:
            self._event("stop_pg")
            self.running.discard(self.data())

        def start_pg() -> None:
            self._event("restart_pg")
            with start_fence.pg_start(self.root):
                self.running.add(self.data())

        ops = replace_quiesce.QuiesceOps(
            stop_service, self.source_running, stop_pg, start_pg, self.start_service, lambda: None,
        )
        return replace_quiesce.quiesced(self.root, replacing="engine", restart_after=False, ops=ops)

    # -- the upgrade --------------------------------------------------------------

    def stage(self) -> SimpleNamespace:
        self._event("stage")
        digest = recovery_pair(self.root / "service/pg19-pending", NEW_ARCHIVE)
        binary = self.next_tree() / "binary"
        reused = binary.is_file() and binary.read_text() == "19"
        if binary.is_file() and not reused:  # a tree of other bytes, moved aside as stage_next does
            self.next_tree().rename(self.root / "pg-bundle.next.replaced")
        self.next_tree().mkdir(exist_ok=True)
        binary.write_text("19")
        (self.next_tree() / ".nx_bundle_extracted").write_text(f"sha256={digest}\n")
        return SimpleNamespace(sha256=digest, reused=reused)

    def discard_staged(self) -> None:
        self._event("discard_staged")
        shutil.rmtree(self.next_tree(), ignore_errors=True)

    def prechecks(self) -> tuple:
        self._event("prechecks")
        return self.refusals

    def plan_checks(self) -> list[tuple[str, bool, str]]:
        self._event("plan_checks")
        return [("platform", True, "ok")]

    def tablespace_refusals(self) -> tuple:
        self._event("tablespaces")
        return self.tablespaces

    def source_facts(self) -> SourceFacts:
        self._event("source_facts")
        return SourceFacts(SOURCE_ID, True, f"sha256={hashlib.sha256(OLD_ARCHIVE).hexdigest()}", "0.8.7")

    def take_manifest(self) -> str:
        self._event("take_manifest")
        return "manifest"

    def init_target(self, target: Path) -> None:
        self._event("init_target")
        target.mkdir()
        (target / "PG_VERSION").write_text("19\n")

    def pg_upgrade(self, _target: Path, *, check: bool) -> str:
        self._event("check" if check else "copy")
        return "*Clusters are compatible*"

    def live_check(self) -> str:
        self._event("live_check")
        return "*Clusters are compatible*"

    def conf_not_carried(self, _target: Path) -> list[str]:
        return self.dropped

    def finish_target(self, _target: Path, *, analyzing: Callable[[], None] | None = None) -> None:
        self._event("finish_target")
        if analyzing is not None:
            analyzing()

    def sweep_leftovers(self) -> None:
        self.sweeps += 1

    def remove_source_manifest(self) -> None:
        (self.job_dir / "source-manifest.json").unlink(missing_ok=True)

    repaired_indexes = LocalSteps.repaired_indexes  # the real readings of validation.json
    low_recall_indexes = LocalSteps.low_recall_indexes
    _from_validation_record = LocalSteps._from_validation_record
    restore_staged = LocalSteps.restore_staged
    drop_replaced_tree = LocalSteps.drop_replaced_tree

    def validate(self, _target: Path, _manifest: object) -> SimpleNamespace:
        self._event("validate")
        self.job_dir.mkdir(parents=True, exist_ok=True)
        repaired = [{"database": r.database, "index": r.index, "error": r.error} for r in self.verdict.repaired]
        probes = [vars(p) for p in self.verdict.probes]
        (self.job_dir / "validation.json").write_text(json.dumps({"repaired": repaired, "probes": probes}))
        return self.verdict

    def smoke(self, _target: Path, _manifest: object, _verdict: object) -> tuple[str, ...]:
        self._event("smoke")
        return OMITTED

    def smoke_live(self) -> Callable[[int], None]:
        def check(major: int) -> None:
            self._event(f"smoke_live_{major}")
            self.start_service()

        return check

    # -- backups ------------------------------------------------------------------

    def backup_dir(self) -> Path:
        return self.backups

    def verify_backup(self, archive: Path) -> SimpleNamespace:
        self.verified.append(archive)
        if archive.name in self.rejected:
            raise BackupVerificationError(archive, [])
        held = json.loads(Path(f"{archive}.manifest.json").read_text())
        return SimpleNamespace(
            major=held["pg_major"], system_identifier=held["system_identifier"],
            created_at=datetime.fromisoformat(held["created_at"]).timestamp(),
        )


def upgrade(root: Path, steps: FakeSteps) -> job.UpgradeJob:
    return job.UpgradeJob(root, steps, say=steps.said.append)  # type: ignore[arg-type]
