# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the 17 to 19 job (:mod:`nexus.db.pg_upgrade.job`) does to the programs and processes of one install
(nexus-3rc7t.15).

:class:`LocalSteps` is the job's only way to the outside: the storage service, the PostgreSQL servers, ``initdb``,
``pg_upgrade``, the private server, validation and the engine checks. It decides nothing and writes no migration
record; the job does both.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import structlog

from nexus._winsec import grant_user_tree_access, make_user_dir, open_private, restrict_to_owner
from nexus.backup import verify as backup_verify
from nexus.backup.manifest import BACKUP_DIRNAME
from nexus.backup.verify import VerifiedBackup
from nexus.daemon import binary_install, replace_quiesce
from nexus.daemon.pg_bundle_next import StagedBundle, drop_replaced, next_bundle_root, restore_replaced, stage_next
from nexus.daemon.service_registry import ServiceRegistry, service_identity
from nexus.db import pg_bundle, pg_provision
from nexus.db.pg_upgrade import engine_smoke, prechecks, source_check, start_fence, state, validate
from nexus.db.pg_upgrade.private_server import PrivateServer, PsqlRunner, private_port
from nexus.db.pg_upgrade.runner import ProgramFailed, interrupts_held, run_program, unix_socket_to_tcp
from nexus.engine_version import REQUIRED_ENGINE_VERSION

_log = structlog.get_logger(__name__)

#: Backstops, not budgets: a large cluster's copy and analyze take hours.
_UPGRADE_TIMEOUT_S: float = 6 * 3600.0
_VACUUMDB_TIMEOUT_S: float = 6 * 3600.0
_SCRIPT_TIMEOUT_S: float = 3600.0
_CTL_WAIT_S: int = 120
#: pg_upgrade's worker count.
_UPGRADE_JOBS: int = 4
#: pg_upgrade's sockets live in its working directory, and a socket path has about 100 bytes.
_SHORT_TMP: Path = Path("/tmp")
_UPDATE_SCRIPT = "update_extensions.sql"
_UPGRADE_OUTPUT = "pg_upgrade_output.d"
_VECTOR_SQL = (
    "SELECT e.extversion AS installed, a.default_version AS shipped FROM pg_catalog.pg_extension e "
    "JOIN pg_catalog.pg_available_extensions a ON a.name = e.extname WHERE e.extname = 'vector'"
)
_DATABASES_SQL = "SELECT datname FROM pg_catalog.pg_database WHERE datallowconn ORDER BY 1"
_SETTING_RE = re.compile(r"^\s*([A-Za-z_][\w.]*)\s*=?\s*('(?:[^']|'')*'|[^#\s]+)")
_MANAGED_BEGIN, _MANAGED_END = "# nexus-managed: BEGIN", "# nexus-managed: END"
#: Directives that pull other files into ``postgresql.conf``; those files are not read.
_INCLUDES = frozenset({"include", "include_if_exists", "include_dir"})
#: In the job directory: the source manifest (embeddings of user text), the last validation's verdict, and the
#: settings the upgrade did not carry over.
_MANIFEST_FILE = "source-manifest.json"
VALIDATION_FILE = "validation.json"
_NOT_CARRIED_FILE = "settings-not-carried.txt"
#: The prechecks that ask the running 17 server.
_NEEDS_SERVER = frozenset({"prepared_transactions", "replication_slots", "reembed_jobs"})


@dataclass(frozen=True)
class SourceFacts:
    """What :func:`nexus.db.pg_upgrade.state.begin` records about the running 17 cluster."""

    system_identifier: str
    data_checksums: bool
    tree_digest: str
    vector_version: str


def engine_tag_version(tag: str | None) -> str:
    """The ``release_version`` the engine of *tag* reports; the pinned one when *tag* does not name a version."""
    match = re.fullmatch(r"engine-service-v(\d+\.\d+\.\d+)", tag or "")
    return match[1] if match else ".".join(str(part) for part in REQUIRED_ENGINE_VERSION)


def settings_not_carried(source: Path, target: Path) -> list[str]:
    """The settings the source's ``postgresql.conf`` and ``postgresql.auto.conf`` hold outside the nexus-managed
    block and that the target's ``postgresql.conf`` does not give the same value, every include directive, and the
    ``pg_hba.conf`` rules the target lacks: nothing copies them."""

    def settings(path: Path) -> Iterator[tuple[str, str, str]]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return
        managed = False
        for line in text.splitlines():
            if line == _MANAGED_BEGIN:
                managed = True
            elif line == _MANAGED_END:
                managed = False
            elif not managed and (found := _SETTING_RE.match(line)):
                yield found[1].lower(), found[2], line.strip()

    def rules(path: Path) -> Iterator[tuple[str, str]]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return
        for line in text.splitlines():
            if words := line.split("#", 1)[0].split():
                yield " ".join(words), line.strip()

    carried = {name: value for name, value, _ in settings(target / "postgresql.conf")}
    dropped: list[str] = []
    for name in ("postgresql.conf", "postgresql.auto.conf"):
        for key, value, line in settings(source / name):
            if key in _INCLUDES:
                dropped.append(f"{name}: {line} (the files it names are not read or carried over)")
            elif carried.get(key) != value:
                dropped.append(f"{name}: {line}")
    admitted = {rule for rule, _ in rules(target / "pg_hba.conf")}
    dropped += [f"pg_hba.conf: {line}" for rule, line in rules(source / "pg_hba.conf") if rule not in admitted]
    return dropped


class CheckStopFailed(ProgramFailed):
    """The temporary check cluster and its tools must stay together until a retry stops it."""


class LocalSteps:
    """The effects of one migration of the install under *config_dir*. *say* prints one line of progress."""

    def __init__(self, config_dir: Path, say: Callable[[str], None]) -> None:
        self.root = Path(config_dir).absolute()
        self.say = say
        self.job_dir = self.root / "service" / "pg19-job"

    # -- the install ----------------------------------------------------------

    def credentials(self) -> dict[str, str]:
        return pg_provision._read_credentials(self.root / pg_provision.CREDENTIALS_FILENAME)  # noqa: SLF001

    def data(self) -> Path:
        recorded = self.credentials().get("PG_DATA")
        if not recorded:
            raise ProgramFailed(f"{self.root / pg_provision.CREDENTIALS_FILENAME} records no PG_DATA")
        return Path(recorded)

    def port(self) -> int:
        return int(self.credentials()["PG_PORT"])

    def _password(self) -> str:
        return self.credentials()[pg_provision.SUPERUSER_PASS_KEY]

    def tree(self) -> Path:
        return pg_bundle.bundle_extract_root(self.root)

    def next_tree(self) -> Path:
        return next_bundle_root(self.root)

    def _bins(self, tree: Path) -> pg_provision.PgBinaries:
        return pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(tree))

    def _work_dir(self) -> Path:
        make_user_dir(self.job_dir)
        return self.job_dir

    # -- the engine ------------------------------------------------------------

    def expected_engine_version(self) -> str:
        return engine_tag_version(binary_install.resolve_service_tag())

    def engine_version_refusal(self) -> str | None:
        """Why the engine installed here is not the one the migration will check the copy with, or ``None``. The
        pre-swap check is the gate; this stops a run that cannot pass it before anything is stopped."""
        from nexus.daemon.binary_lifecycle import fetch_service_version, read_installed_provenance  # noqa: PLC0415

        expected = self.expected_engine_version()
        lease = ServiceRegistry(dir=self.root, tier=state.SPAWN_LOCK_TIER).discover(service_identity())
        if lease is not None:
            answer = fetch_service_version(lease.endpoint.get("host", "127.0.0.1"), lease.endpoint.get("port"))
            if answer is not None:
                running = answer.get("release_version")
                if running != expected:
                    return f"the running engine reports version {running or 'none'}, and {expected} is needed"
                return None
        if any(os.environ.get(name, "").strip() for name in ("NEXUS_SERVICE_JAR", "NEXUS_SERVICE_BIN")):
            return None
        receipt = read_installed_provenance(self.root)
        tag = binary_install.resolve_service_tag()
        if receipt and receipt.get("tag") and receipt.get("tag") != tag:
            return f"the installed engine is {receipt.get('tag')}, and {tag} is needed"
        return None

    def service_running(self) -> bool:
        from nexus.daemon.storage_service_daemon import storage_service_running  # noqa: PLC0415 - heavy

        return bool(storage_service_running(self.root))

    def stop_service(self) -> None:
        from nexus.daemon.storage_service_daemon import stop_storage_service  # noqa: PLC0415 - heavy

        outcome = stop_storage_service(config_dir=self.root)
        if blocked := replace_quiesce.blocked_message(outcome, replacing="engine"):
            raise ProgramFailed(blocked)

    def start_service(self) -> None:
        from nexus.commands.daemon import ensure_storage_supervisor  # noqa: PLC0415 - heavy

        ensure_storage_supervisor(self.root)

    def quiesce(self) -> AbstractContextManager[replace_quiesce.QuiesceState]:
        """Stop the storage service and leave PostgreSQL up, restarting after a failure only what was stopped;
        ``stop_pg_if_running`` then stops the 17 server with the 17 tree's own ``pg_ctl``."""
        ops = replace(
            replace_quiesce.default_ops(self.root), stop_pg=lambda: self.stop_server(self.data(), self.tree()),
        )
        return replace_quiesce.quiesced(self.root, replacing="engine", restart_after=False, ops=ops)

    # -- PostgreSQL servers ----------------------------------------------------

    def source_running(self) -> bool:
        return start_fence.live_server(self.data()) is not None

    def start_source(self) -> None:
        replace_quiesce.default_ops(self.root).start_pg()

    def stop_server(self, data: Path, tree: Path) -> None:
        """Stop the PostgreSQL running on *data*, if any, with *tree*'s ``pg_ctl``."""
        if start_fence.live_server(data) is None:
            return
        pg_ctl = self._bins(tree).pg_ctl
        for mode in ("fast", "immediate"):
            argv = [str(pg_ctl), "-D", str(data), "-m", mode, "-w", "-t", str(_CTL_WAIT_S), "stop"]
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                pg_provision._run(argv, check=False, timeout=_CTL_WAIT_S + 30)  # noqa: SLF001
            if start_fence.live_server(data) is None:
                return
        raise ProgramFailed(f"could not stop the PostgreSQL running on {data}")

    # -- the source ------------------------------------------------------------

    def _source_query(self) -> Callable[[str], Sequence[str]]:
        return prechecks.psql_query(
            self._bins(self.tree()).psql, host="127.0.0.1", port=self.port(),
            user=pg_provision.bootstrap_superuser(), password=self._password(),
        )

    def _control_data(self, data: Path) -> dict[str, str]:
        bins = self._bins(self.tree())
        tool = bins.bin_dir / f"pg_controldata{bins.pg_ctl.suffix}"
        with self._short_tmp() as tmp:
            out = run_program([str(tool), str(data)], cwd=tmp, password=None, timeout=60,
                              log_path=tmp / "controldata.log")
        fields = dict(line.split(":", 1) for line in out.splitlines() if ":" in line)
        return {key.strip(): value.strip() for key, value in fields.items()}

    def source_facts(self) -> SourceFacts:
        query = self._source_query()
        served = query("SELECT pg_catalog.current_setting('data_directory')")
        data = self.data()
        if not served or Path(served[0]).resolve() != data.resolve():
            raise ProgramFailed(f"the server on port {self.port()} serves {served}, not {data}")
        control = self._control_data(data)
        digest = pg_bundle._recorded_identity(self.tree())  # noqa: SLF001 - the extractor's marker reader
        if not digest or not digest.startswith("sha256="):
            raise ProgramFailed(f"the bundle at {self.tree()} records no archive digest")
        return SourceFacts(
            system_identifier=control["Database system identifier"],
            data_checksums=control["Data page checksum version"] != "0",
            tree_digest=digest,
            vector_version=source_check.source_vector_version(query),
        )

    def take_manifest(self) -> validate.SourceManifest:
        """The source manifest, also written to the job directory readable by its owner only: it holds the
        embeddings of user text."""
        runner = PsqlRunner(self._bins(self.tree()).psql, port=self.port(),
                            user=pg_provision.bootstrap_superuser(), password=self._password())
        manifest = validate.take_manifest(runner)
        self._write_private(_MANIFEST_FILE, json.dumps(manifest.to_dict()))
        return manifest

    def remove_source_manifest(self) -> None:
        (self.job_dir / _MANIFEST_FILE).unlink(missing_ok=True)

    def _write_private(self, name: str, text: str) -> None:
        descriptor = open_private(self._work_dir() / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)

    # -- what a killed run leaves ----------------------------------------------

    def sweep_leftovers(self) -> None:
        """Remove what a killed run left in the job directory: the temporary targets of ``--check-only``, stopping
        a server still on one, and ``initdb``'s password files. The caller holds the job lock."""
        for stale in self.job_dir.glob("check-*"):
            self.stop_server(stale / "data", self.next_tree() if self.next_tree().is_dir() else self.tree())
            shutil.rmtree(stale, ignore_errors=True)
        for stale in self.job_dir.glob(".pg_pwfile_*"):
            stale.unlink(missing_ok=True)

    def _run_recorded(
        self, argv: Sequence[str], *, cwd: Path, password: str | None, timeout: float, log_path: Path,
        on_line: Callable[[str], None] | None = None,
    ) -> str:
        """:func:`run_program` with the program in the job's process record while it runs: when the job is killed,
        the next start or command stops it."""
        try:
            return run_program(
                argv, cwd=cwd, password=password, timeout=timeout, log_path=log_path, on_line=on_line,
                on_spawn=lambda pid: start_fence.record_job_process(self.root, pid, cwd),
            )
        finally:
            start_fence.clear_job_processes(self.root)

    # -- the target ------------------------------------------------------------

    def stage(self) -> StagedBundle:
        return stage_next(self.root)

    def discard_staged(self) -> None:
        shutil.rmtree(self.next_tree(), ignore_errors=True)

    def restore_staged(self) -> None:
        """Put back the staged tree :meth:`stage` moved aside, if it moved one."""
        restore_replaced(self.root)

    def drop_replaced_tree(self) -> None:
        drop_replaced(self.root)

    def precheck_inputs(self, work_dir: Path | None = None) -> prechecks.PrecheckInputs:
        from nexus.daemon.pg_bundle_refresh import engine_busy_reason  # noqa: PLC0415 - heavy

        return prechecks.PrecheckInputs(
            config_dir=self.root, pgdata=self.data(), next_tree=self.next_tree(),
            work_dir=work_dir if work_dir is not None else self._work_dir(), query=self._source_query(),
            environ=os.environ, euid=os.geteuid() if hasattr(os, "geteuid") else None,
            pinned_tag=binary_install.resolve_service_tag(), platform=sys.platform,
            busy_reason=partial(engine_busy_reason, self.root),
        )

    def prechecks(self) -> tuple[prechecks.Refusal, ...]:
        return prechecks.run_prechecks(self.precheck_inputs())

    def plan_checks(self) -> list[tuple[str, bool, str]]:
        """Every precheck as ``(name, ok, detail)`` for the dry run, which stages nothing and starts nothing: a
        check that needs what the run makes or starts first is reported as not checked, not as failed."""
        service = self.root / "service"
        refusals = {
            r.check: r for r in prechecks.run_prechecks(self.precheck_inputs(service if service.is_dir() else self.root))
        }
        running, staged = self.source_running(), self.next_tree().is_dir()
        rows: list[tuple[str, bool, str]] = []
        for name in prechecks.CHECK_NAMES:
            refusal = refusals.get(name)
            if refusal is None:
                rows.append((name, True, "ok"))
            elif not running and name in _NEEDS_SERVER:
                rows.append((name, True, "not checked: PostgreSQL 17 is not running; --apply starts it and checks"))
            elif not staged and name == "target_tree":
                rows.append((name, True, "the PostgreSQL 19 bundle is staged by the run"))
            else:
                rows.append((name, False, f"{refusal.reason} - {refusal.remedy}"))
        return rows

    def tablespace_refusals(self) -> tuple[prechecks.Refusal, ...]:
        return prechecks.run_prechecks(self.precheck_inputs(), only="tablespaces")

    def init_target(self, target: Path) -> None:
        """``initdb`` a PostgreSQL 19 cluster at *target* with the source's checksum setting, scram
        authentication and the recorded superuser password, then write the managed configuration."""
        checksums = self._control_data(self.data())["Data page checksum version"] != "0"
        bins = self._bins(self.next_tree())
        make_user_dir(target)
        descriptor, pwfile = tempfile.mkstemp(dir=self._work_dir(), prefix=".pg_pwfile_")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                restrict_to_owner(pwfile)
                stream.write(self._password() + "\n")
            argv = pg_provision._initdb_argv(  # noqa: SLF001 - the one place an nx cluster's options live
                bins, target, pg_provision.bootstrap_superuser(), auth="scram-sha-256", pwfile=pwfile,
                data_checksums=checksums,
            )
            with self._short_tmp() as cwd:
                self._run_recorded(
                    argv, cwd=cwd, password=None, timeout=pg_provision._INITDB_TIMEOUT_S,  # noqa: SLF001
                    log_path=self._work_dir() / "initdb.log",
                )
        finally:
            Path(pwfile).unlink(missing_ok=True)
        pg_provision._configure_cluster(target, self.port())  # noqa: SLF001 - 19 gets 256 locks

    @contextlib.contextmanager
    def _short_tmp(self) -> Iterator[Path]:
        base = _SHORT_TMP if sys.platform != "win32" and _SHORT_TMP.is_dir() else None
        path = Path(tempfile.mkdtemp(prefix="nxpg.", dir=base))
        try:
            grant_user_tree_access(path)
            yield path
        finally:
            shutil.rmtree(path, ignore_errors=True)

    def pg_upgrade(self, target: Path, *, check: bool) -> str:
        """``pg_upgrade`` from the stopped 17 cluster into *target*: ``--check``, or the ``--copy``."""
        return self._pg_upgrade(target, check=check, live=False)

    def live_check(self) -> str:
        """``pg_upgrade --check`` with the 17 cluster running, against a temporary 19 target that is removed."""
        self.sweep_leftovers()
        scratch = Path(tempfile.mkdtemp(prefix="check-", dir=self._work_dir()))
        target = scratch / "data"
        try:
            grant_user_tree_access(scratch)
            self.init_target(target)
            if sys.platform == "win32":
                return self._pg_upgrade(target, check=True, live=True)
            with unix_socket_to_tcp(_SHORT_TMP / f".s.PGSQL.{self.port()}", "127.0.0.1", self.port()):
                return self._pg_upgrade(target, check=True, live=True)
        finally:
            # Leave the directory for sweep_leftovers if pg_upgrade's server cannot be stopped.
            with interrupts_held():
                try:
                    self.stop_server(target, self.next_tree())
                except Exception as exc:
                    raise CheckStopFailed(
                        f"Could not confirm shutdown of {target}. Kept its tools at {self.next_tree()}. "
                        f"Retry --check-only to stop it. {exc}"
                    ) from exc
                shutil.rmtree(scratch)

    def _pg_upgrade(self, target: Path, *, check: bool, live: bool) -> str:
        bins = self._bins(self.next_tree())
        old, new = self._bins(self.tree()).bin_dir, bins.bin_dir
        argv = [
            str(new / f"pg_upgrade{bins.pg_ctl.suffix}"), "-b", str(old), "-B", str(new),
            "-d", str(self.data()), "-D", str(target), "-U", pg_provision.bootstrap_superuser(),
            "-j", str(min(_UPGRADE_JOBS, os.cpu_count() or 1)),
        ]
        if sys.platform == "win32":
            # Native pg_upgrade connects over TCP. Keep its servers off the live port and one another.
            reserved = self.port()
            old_port = reserved if live else private_port({reserved})
            new_port = private_port({reserved, old_port})
            argv += ["-p", str(old_port), "-P", str(new_port)]
        elif live:
            argv += ["-p", str(self.port())]  # the running server's port; a stopped one is started on a spare one
        argv.append("--check" if check else "--copy")
        work = self._work_dir()
        name = "pg_upgrade-check.log" if check else "pg_upgrade-copy.log"
        with self._short_tmp() as cwd:
            try:
                out = self._run_recorded(
                    argv, cwd=cwd, password=self._password(), timeout=_UPGRADE_TIMEOUT_S, log_path=work / name,
                    on_line=self.say,
                )
            except BaseException:
                self._keep_output(target, work)
                raise
            if not check:
                for script in (cwd / _UPDATE_SCRIPT, target / _UPGRADE_OUTPUT / _UPDATE_SCRIPT):
                    if script.is_file():
                        shutil.copyfile(script, work / _UPDATE_SCRIPT)
                        break
                else:
                    (work / _UPDATE_SCRIPT).unlink(missing_ok=True)
        return out

    def _keep_output(self, target: Path, work: Path) -> None:
        """Copy pg_upgrade's own logs out of the target, which a failed run discards."""
        output = target / _UPGRADE_OUTPUT
        if output.is_dir():
            kept = work / _UPGRADE_OUTPUT
            shutil.rmtree(kept, ignore_errors=True)
            with contextlib.suppress(OSError, shutil.Error):
                shutil.copytree(output, kept)

    def conf_not_carried(self, target: Path) -> list[str]:
        """:func:`settings_not_carried`, also written to the job directory: ``--finalize`` removes the only other
        copy of the source's configuration."""
        dropped = settings_not_carried(self.data(), target)
        if dropped:
            self._write_private(_NOT_CARRIED_FILE, "".join(f"{line}\n" for line in dropped))
        else:
            (self.job_dir / _NOT_CARRIED_FILE).unlink(missing_ok=True)
        return dropped

    def finish_target(self, target: Path, *, analyzing: Callable[[], None] | None = None) -> None:
        """On a private server: the extension updates ``pg_upgrade`` asks for, the ``vector`` update in every
        database that has it, and the statistics. *analyzing* is called before the statistics."""
        bins = self._bins(self.next_tree())
        work = self._work_dir()
        user, password = pg_provision.bootstrap_superuser(), self._password()
        with PrivateServer(bins, target, work / "private", avoid_ports={self.port()}) as server:
            runner = PsqlRunner(bins.psql, port=server.port, user=user, password=password)
            connect = ["-h", "127.0.0.1", "-p", str(server.port), "-U", user]
            script = work / _UPDATE_SCRIPT
            if script.is_file():
                self.say("running update_extensions.sql")
                with self._short_tmp() as cwd:
                    self._run_recorded(
                        [str(bins.psql), "-X", "-w", "-v", "ON_ERROR_STOP=1", *connect, "-d", "postgres", "-f",
                         str(script)],
                        cwd=cwd, password=password, timeout=_SCRIPT_TIMEOUT_S, log_path=work / "extensions.log",
                    )
            for row in runner.rows("postgres", _DATABASES_SQL):
                database = row["datname"]
                if not (found := runner.rows(database, _VECTOR_SQL)):
                    continue
                if found[0]["installed"] != found[0]["shipped"]:
                    self.say(f"updating the vector extension in {database} to {found[0]['shipped']}")
                    runner.execute(database, "ALTER EXTENSION vector UPDATE")
                after = runner.rows(database, _VECTOR_SQL)[0]
                if after["installed"] != after["shipped"]:
                    raise ProgramFailed(
                        f"the vector extension in {database} is {after['installed']} after the update, "
                        f"not {after['shipped']}"
                    )
            if analyzing is not None:
                analyzing()
            self._analyze(bins, connect, password, work)

    def _analyze(self, bins: pg_provision.PgBinaries, connect: list[str], password: str, work: Path) -> None:
        vacuumdb = str(bins.bin_dir / f"vacuumdb{bins.pg_ctl.suffix}")
        base = [vacuumdb, "-w", *connect, "--all"]
        with self._short_tmp() as cwd:
            def run(extra: list[str]) -> None:
                self._run_recorded([*base, *extra], cwd=cwd, password=password, timeout=_VACUUMDB_TIMEOUT_S,
                                   log_path=work / "vacuumdb.log", on_line=self.say)

            self.say("restoring statistics (vacuumdb --analyze-in-stages)")
            try:
                run(["--analyze-in-stages", "--missing-stats-only"])
            except ProgramFailed as exc:
                if "missing-stats-only" not in str(exc):
                    raise
                run(["--analyze-in-stages"])
            run(["--analyze-only"])

    def validate(self, target: Path, manifest: validate.SourceManifest) -> validate.ValidationVerdict:
        verdict = validate.validate_target(
            self._bins(self.next_tree()), target, manifest, user=pg_provision.bootstrap_superuser(),
            password=self._password(), workdir=self._work_dir() / "validate", avoid_ports={self.port()},
        )
        (self._work_dir() / VALIDATION_FILE).write_text(
            json.dumps(verdict.to_dict(), indent=2, default=str), encoding="utf-8",
        )
        return verdict

    def repaired_indexes(self) -> tuple[tuple[str, str], ...]:
        """``(database, index)`` of each index the last validation rebuilt, from its record on disk, so a run that
        resumes after the swap still reports them."""
        return self._from_validation_record(
            lambda record: tuple((row["database"], row["index"]) for row in record["repaired"]),
        )

    def low_recall_indexes(self) -> tuple[tuple[str, str, float], ...]:
        """``(database, index, recall on the source)`` of each index the last validation found the source answering
        poorly, from its record on disk."""
        return self._from_validation_record(lambda record: tuple(
            (row["database"], row["index"], float(row["baseline"]))
            for row in record["probes"] if validate.low_on_source(row["baseline"])
        ))

    def _from_validation_record[T](self, read: Callable[[dict], tuple[T, ...]]) -> tuple[T, ...]:
        path = self.job_dir / VALIDATION_FILE
        try:
            return read(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return ()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _log.warning("pg_major_validation_record_unreadable", path=str(path), error=str(exc))
            return ()

    def smoke(
        self, target: Path, manifest: validate.SourceManifest, verdict: validate.ValidationVerdict,
    ) -> tuple[str, ...]:
        """Boot the pinned engine against the copy. Returns the model groups it did not search."""
        result = engine_smoke.smoke_private(
            self._bins(self.next_tree()), target, credentials=self.credentials(), config_dir=self.root,
            expected_version=self.expected_engine_version(), workdir=self._work_dir() / "smoke",
            validation=(manifest, verdict), avoid_ports={self.port()},
            on_spawn=lambda pid, cwd: start_fence.record_job_process(self.root, pid, cwd),
        )
        start_fence.clear_job_processes(self.root)
        return tuple(result.omitted)

    def backup_dir(self) -> Path:
        """Where ``nx backup`` writes when it is given no destination."""
        return Path.home() / BACKUP_DIRNAME

    def verify_backup(self, archive: Path) -> VerifiedBackup:
        return backup_verify.verify_backup(archive, config_dir=self.root)

    def smoke_live(self) -> Callable[[int], object]:
        """For :func:`nexus.db.pg_upgrade.cutover.start_and_verify`: starts the service and checks it."""
        return partial(engine_smoke.smoke_live, config_dir=self.root, expected_version=self.expected_engine_version())
