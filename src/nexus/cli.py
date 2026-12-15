# SPDX-License-Identifier: AGPL-3.0-or-later
import sys

import click

# Issue #370: line-buffer stdout/stderr at CLI entry so progress lines
# from long-running commands (nx index repo, nx enrich aspects) flush
# immediately when running in non-interactive contexts (background
# process, piped output, subprocess). Python's default stdout buffering
# is line-buffered when attached to a terminal but FULLY buffered
# otherwise, which leaves progress invisible for 10+ minutes on large
# repos. ``reconfigure(line_buffering=True)`` lands the same flush-on-
# newline behaviour regardless of terminal attachment.
#
# nexus-vwu1 (GH #621): also force UTF-8 with replacement on Windows
# where the default cp1252 console can't encode the status glyphs nx
# emits (checkmarks, crosses, ellipses, em-dashes). Without this,
# every ``click.echo`` carrying a non-ASCII char crashes with
# UnicodeEncodeError. ``errors="replace"`` is the conservative tail:
# a console that genuinely can't render a glyph gets a "?" instead of
# a stack trace. POSIX hosts are left untouched (modern Linux/macOS
# default to UTF-8 already).
_IS_WINDOWS = sys.platform == "win32"
for _stream in (sys.stdout, sys.stderr):
    try:
        if _IS_WINDOWS:
            _stream.reconfigure(
                encoding="utf-8", errors="replace", line_buffering=True,
            )
        else:
            _stream.reconfigure(line_buffering=True)
    except (AttributeError, OSError):
        # AttributeError: pre-3.7 ``reconfigure`` is missing (we're 3.12+
        # so this branch is dead, but defensive); OSError: stream is
        # closed or doesn't support reconfigure (e.g. captured by pytest's
        # capsys, which monkey-patches stdout/stderr to non-text streams).
        pass

from nexus.commands.ask import ask_group
from nexus.commands.aura_cmd import aura_group
from nexus.commands.backup_cmd import backup
from nexus.commands.brief import brief_cmd
from nexus.commands.catalog import catalog
from nexus.commands.collection import collection
from nexus.commands.command_context import command_context
from nexus.commands.console import console
from nexus.commands.context_cmd import context
from nexus.commands.config_cmd import config_group
from nexus.commands.uninstall import uninstall_cmd
from nexus.commands.daemon import daemon_group
from nexus.commands.doc import doc
from nexus.commands.doctor import doctor_cmd
from nexus.commands.dt import dt
from nexus.commands.enrich import enrich
from nexus.commands.hook import hook_group
from nexus.commands.hooks import hooks
from nexus.commands.group_cmd import group_group
from nexus.commands.identity_cmd import identity_group
from nexus.commands.index import index
from nexus.commands.init import init_cmd
from nexus.commands.memory import memory
from nexus.memory_curate.gate_cli import gate_rollup_cmd
from nexus.commands.migration_cmd import migration_cmd
from nexus.commands.mineru import mineru_group
from nexus.commands.plan import answer_plan as answer_plan_group, plan as plan_group
from nexus.commands.rdr import rdr as rdr_group
from nexus.commands.run_cmd import run_cmd
from nexus.commands.scratch import scratch
from nexus.commands.self_cmd import self_group
from nexus.commands.search_cmd import search_cmd
from nexus.commands.service_cmd import service
from nexus.commands.settings_cmd import settings_group
from nexus.commands.store import store
from nexus.commands.stranded_cmd import stranded_group
from nexus.commands.t3 import t3 as t3_group
from nexus.commands.taxonomy_cmd import taxonomy
from nexus.commands.tenant_cmd import tenant
from nexus.commands.tuple_cmd import tuple_group
from nexus.commands.ci_cmd import ci_group
from nexus.commands.codex_cmd import codex_group
from nexus.commands.tier_status import tier_status_cmd
from nexus.commands.agents_cmd import agents_group
from nexus.commands.answer_runs import answer_runs_cmd
from nexus.commands.telemetry_cmd import telemetry_group
from nexus.commands.aspects import aspects_group
from nexus.commands.upgrade import upgrade

class _StorageBackendGuardGroup(click.Group):
    """Render the retired-=sqlite hard error as a clean CLI message.

    RDR-158 P3 (nexus-7bomn): ``storage_backend_for`` raises
    ``StorageModeFlagError`` — with the stranded-install redirect — from
    deep inside whatever verb first touches storage. Without this catch the
    redirect reaches the user as a raw Python traceback, defeating the
    message's whole purpose. Caught here (once, at the group boundary)
    rather than per-verb so every entry point renders it identically;
    ``UsageError`` keeps Click's normal "Error: <msg>" + exit-code-2
    contract and never swallows any other exception class.
    """

    def invoke(self, ctx: click.Context):
        import urllib.error  # noqa: PLC0415 — deferred: keep CLI import surface light

        import httpx  # noqa: PLC0415 — deferred: keep CLI import surface light

        from nexus._log_safe_url import ServiceUrlUserinfoError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.collection_errors import BlankModelVersionError, ChunkMetadataKeyRefusedError, EngineBootFloorError, LabelReservedError, RetiredNoSuccessorError, SupersededCollectionWriteError, boot_floor_error_from_exception  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.config import PdfConfigError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.entity_keys import EntityConfigError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.errors import BlankFilterError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.db.service_endpoint import ServiceEndpointUnresolvableError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.db.storage_mode import StorageModeFlagError  # noqa: PLC0415 — deferred: keep CLI import surface light
        from nexus.db.t2.http_token_store import TokenAdminAuthError  # noqa: PLC0415 — deferred: keep CLI import surface light

        try:
            return super().invoke(ctx)
        except StorageModeFlagError as exc:
            raise click.UsageError(str(exc)) from exc
        except BlankFilterError as exc:
            # RDR-241 (nexus-uwggq.1.9): a catalog read was given a blank filter (a blank --collection, a
            # whitespace owner) and refused to widen into a read of the whole catalog. A usage error, not a traceback.
            raise click.UsageError(str(exc)) from exc
        except (SupersededCollectionWriteError, LabelReservedError, RetiredNoSuccessorError) as exc:
            # nexus-wwuzp: a write named a retired collection. The message
            # names the successor; a traceback buried it.
            raise click.ClickException(str(exc)) from exc
        except BlankModelVersionError as exc:
            # nexus-p2m1x.39 (RDR-229 P1.4): a catalog row with a blank model_version and a conformant name is refused. The message
            # names the engine's repair move, `nx upgrade` and the census; a traceback buried them. Raised by `nx catalog
            # collection-name` and `nx index rdr`, and by `nx index repo` only where it resolves a collection from the catalog:
            # the rdr slot, a code or docs slot the registry holds empty or non-conformant, and the `--corpus knowledge` synthesis.
            raise click.ClickException(str(exc)) from exc
        except ChunkMetadataKeyRefusedError as exc:
            # nexus-6pfgb.66 (RDR-236 Phase 4): the engine refused chunk metadata keys. The message names
            # each key and where its value lives instead; a traceback buried them.
            raise click.ClickException(str(exc)) from exc
        except ServiceEndpointUnresolvableError as exc:
            # nexus-sis0m.1: no service to talk to (a stopped local service,
            # no managed endpoint). The message names the remedy; a
            # traceback buried it (shakeout 7.64.1 F6).
            raise click.ClickException(str(exc)) from exc
        except ServiceUrlUserinfoError as exc:
            # nexus-ujbf8: a service_url carrying user:password@ is refused at
            # every read. The message names the source and the repair and
            # never the URL; a traceback buried it.
            raise click.ClickException(str(exc)) from exc
        except EngineBootFloorError as exc:
            # RDR-229 P4.0: the engine serves migration-only and refused a collection route; one message names what it waits for.
            raise click.ClickException(str(exc)) from exc
        except VectorServiceError as exc:
            # RDR-229 P4.0: a 503 boot_floor that outlasted the vector client's gateway retry.
            if (floor := boot_floor_error_from_exception(exc)) is not None:
                raise click.ClickException(str(floor)) from exc
            # nexus-sis0m.1: the service answered with an error mid-run (a 5xx,
            # a refusal); its message already carries any remedy.
            raise click.ClickException(f"the nexus service returned an error: {exc}") from exc
        except (urllib.error.URLError, ConnectionError, httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # nexus-sis0m.1: the other shape of a stopped service, a lease or
            # endpoint naming a port nothing answers on. The vector client
            # re-raises the raw error on purpose (its retry keys on the
            # type), so the process boundary is where it becomes one line. The catalog and T2 clients
            # are httpx, whose connect errors are not ConnectionError: shakedown 7.94.0, `nx index pdf`
            # with the engine stopped ended in a raw httpx.ConnectError traceback.
            notes = "; ".join(getattr(exc, "__notes__", []) or [])
            # The traceback is gone from the screen; keep the cause (which layer raised, which request)
            # recoverable with `nx -v`.
            import structlog  # noqa: PLC0415 — deferred import
            structlog.get_logger(__name__).debug("service_did_not_answer", error=str(exc), exc_info=True)
            raise click.ClickException(
                f"a service this command needs did not answer ({exc}"
                + (f"; {notes}" if notes else "")
                + "). If it is the local nexus service, start it with "
                "'nx daemon service start'; 'nx doctor' checks every endpoint."
            ) from exc
        except TokenAdminAuthError as exc:
            # nexus-xzeml: a refused token-admin call is a credential problem
            # the operator has to act on, not a crash.
            raise click.ClickException("\n".join(exc.lines)) from exc
        except EntityConfigError as exc:
            # RDR-147 Step 1 (nexus-fai28): entity.collections holds a bad regex or a non-map.
            # load_config raises it from every verb that reads the config (nx doctor, nx store
            # list, nx config get); the message names the config file and the key, a traceback
            # buried both.
            raise click.ClickException(str(exc)) from exc
        except PdfConfigError as exc:
            # RDR-237 (nexus-tr1rj.2): a [pdf] integer setting holds no integer. Any verb that
            # reads the pdf config (nx index pdf, nx dt index, nx dt capture) gets here; the
            # message names the setting, a traceback buried it. The default `nx doctor` sweep
            # does not: its "PDF settings" row (health._check_pdf_config) catches the error and
            # names the key itself, and so does `nx doctor --check-mineru` (nexus-tr1rj.27), which
            # prints that row and exits 1, with or without the PDF stack installed.
            raise click.ClickException(
                f"{exc}. Set it with `nx config set pdf.{exc.key}=<integer>`."
            ) from exc
        except httpx.HTTPStatusError as exc:
            # Last, because TokenAdminAuthError and other HTTPStatusError subclasses have handlers above that this one would shadow.
            # RDR-229 P4.0: a 503 boot_floor that outlasted the T2 and catalog clients' gateway retry. Any other status is not ours.
            if (floor := boot_floor_error_from_exception(exc)) is None:
                raise
            raise click.ClickException(str(floor)) from exc
        except click.ClickException as exc:
            # nexus-p2m1x.35: a verb that caught the engine's 503 boot_floor itself and re-raised click.ClickException(str(exc)) from it
            # (nx search, nx doc, nx t3, nx collection and others) carries the bare "HTTP 503" text; the floor behind it is read here, once.
            # Only a plain ClickException is rewritten: a subclass (a usage error, a held-failure with a scripted exit code) and one with no floor
            # behind it go on unchanged.
            if type(exc) is not click.ClickException or (floor := boot_floor_error_from_exception(exc)) is None:
                raise
            raise click.ClickException(str(floor)) from exc


@click.group(cls=_StorageBackendGuardGroup)
@click.version_option(package_name="conexus", prog_name="nx")
@click.option("-v", "--verbose", is_flag=True, default=False, help="Enable debug logging.")
@click.pass_context
def main(ctx: click.Context, verbose: bool) -> None:
    """Nexus — self-hosted semantic search and knowledge management."""
    from nexus.logging_setup import configure_logging  # noqa: PLC0415 — circular-dep avoidance: deferred intra-package import

    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    configure_logging("cli", verbose=verbose)

    # RDR-167 (nexus-dngtz.1.1): one correlation id for this invocation. A try/finally here would not cover the
    # subcommand (click returns from this callback before it runs); call_on_close fires when the context closes,
    # after the subcommand, and resets by token so nothing stays bound.
    from nexus.correlation import bind, new_correlation_id, reset  # noqa: PLC0415 — stdlib-only, deferred like the rest of this callback

    _correlation_token = bind(new_correlation_id())
    ctx.call_on_close(lambda: reset(_correlation_token))

    # nexus-75w5d: an UNATTENDED run is one nobody is watching: `nx upgrade --auto`, or any `nx` run with
    # NX_UPGRADE_UNATTENDED=1 in its environment (the lockstep action's detached PLAIN `nx upgrade` carries
    # it; it has no --auto and binds no deadline). The signal goes up FIRST, before the finish pass below
    # (which asks every rung detect()), so a rung that would walk a managed catalog refuses there too.
    from nexus.util.upgrade_auto_lock import (  # noqa: PLC0415 — stdlib-only, deferred like the rest of this callback
        acquire_auto_lock,
        acquire_auto_lock_waiting,
        argv_is_auto_upgrade,
        argv_is_unattended_upgrade,
        env_unattended,
    )

    if env_unattended() or argv_is_auto_upgrade(sys.argv[1:]):
        from nexus.upgrade_ladder.unattended import unattended_run  # noqa: PLC0415 — only an unattended run pays for the ladder package

        ctx.with_resource(unattended_run())

    # The single-instance lock of an unattended `nx upgrade`, taken before the tripwire, the stranded-install
    # detector and the finish pass below, and so before any rung is asked anything. The hook starts one detached
    # child per session start; on 2026-10-31 nineteen walked the cloud catalog at once because the only lock in
    # the path was a rung's, taken after detect(). A second `--auto` exits 0 here, silently. A PLAIN unattended
    # `nx upgrade` (the lockstep child) does work `--auto` skips, so it WAITS for a holder (PLAIN_WAIT_S) and
    # only then exits 75. Its detached starter wrote the retry sentinel into the marker before it spawned the child
    # (nexus-rcngf) and settles it to the version only on a clean exit, so on that exit the sentinel is there
    # and the child leaves it (nexus-emiky): the next session's hook reads it as skew and the
    # action starts the upgrade again, instead of the plain run's extra work (plugin convergence, agents and
    # hooks refresh, the engine install) waiting for the next version or ref drift. The kernel drops
    # the lock with the process, so a killed holder never wedges the next run.
    if argv_is_unattended_upgrade(sys.argv[1:]):
        _auto_lock = acquire_auto_lock() if argv_is_auto_upgrade(sys.argv[1:]) else acquire_auto_lock_waiting()
        if _auto_lock.held_by_other:
            import structlog  # noqa: PLC0415 — deferred import

            structlog.get_logger(__name__).info(
                "upgrade_auto_already_running", holder_pid=_auto_lock.holder_pid(),
            )
            if argv_is_auto_upgrade(sys.argv[1:]):
                ctx.exit(0)
            click.echo(
                "another unattended `nx upgrade` still holds the lock; this run did not start and is retried later",
                err=True,
            )
            from nexus.lockstep_marker import mark_upgrade_retry, running_version  # noqa: PLC0415 — deferred import, the 75 path only

            mark_upgrade_retry(running_version())
            ctx.exit(75)
        ctx.call_on_close(_auto_lock.release)

    # nexus-utpuw.12 / design point 6: one readlink at spawn. A shim-launched
    # process is silent by construction (the shim execs the generation the
    # pointer names); this fires only when something BYPASSED the shim and
    # bound to a generation that is no longer current. Informational —
    # the tree it is running is intact and converges at the next spawn.
    try:
        from nexus.upgrade_finish import spawn_tripwire  # noqa: PLC0415 — deferred import

        spawn_tripwire()
    except Exception as exc:  # noqa: BLE001 — the tripwire must never break CLI startup
        _reraise_config_error(exc)

    # nexus-gynt2: stranded-install detector. Disarmed (a pure constant
    # check, no filesystem access) on every migration-capable release; at
    # N+1 it trips a LOUD stderr banner on EVERY invocation while pre-PG
    # data sits unmigrated — correctness class, no stamp-once suppression.
    # ORDER MATTERS (critique 21029 Critical 1): this block must run BEFORE
    # the upgrade-finish trigger below — check_version_transition rewrites
    # the last_seen_version stamp to the running version, and the detector
    # reads that stamp as the pre-PG era. Detector first = the first
    # invocation after a direct hop onto N+1 still reports the true era.
    try:
        from nexus.config import detect_stranded_install_default  # noqa: PLC0415 — deferred import

        _stranded = detect_stranded_install_default()
        if _stranded is not None:
            # The leaf cannot ask which layout this box has (its import
            # contract forbids it), and the CLI can — so the banner names the
            # same first hop nx doctor names, rather than the two surfaces
            # printing different commands for one procedure (nexus-utpuw.13).
            from nexus import install_advice  # noqa: PLC0415 — deferred import

            _hop = install_advice.pinned_install_command(
                _stranded.pinned_release,
                legacy=f"uv tool install conexus=={_stranded.pinned_release}",
            )
            click.echo(
                f"[stranded-install] {_stranded.message_for(_hop)}", err=True
            )
    except Exception as exc:  # noqa: BLE001 — the detector must never break CLI startup
        _reraise_config_error(exc)
        import structlog  # noqa: PLC0415 — deferred import
        structlog.get_logger(__name__).warning(
            "stranded_install_check_failed", exc_info=True,
        )

    # nexus-4xgfy: finish-the-upgrade auto-trigger. uv offers no
    # post-install hook, so the first invocation after a version change
    # runs the safe finish pass (restart detached stale daemons; name the
    # session-bound ones) and says so in one line. Same-version runs are a
    # single stat() — effectively free.
    try:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import
        from nexus.upgrade_finish import check_version_transition  # noqa: PLC0415 — deferred import

        from nexus.util.upgrade_auto_lock import argv_is_auto_upgrade, argv_is_client_steps_upgrade  # noqa: PLC0415 — stdlib-only, deferred

        # P0 (nexus-f3yqd): the SessionStart hook's `nx upgrade --auto` reaches this
        # trigger first; it reports a stale engine and never installs or restarts it.
        # `nx upgrade --client-steps` (the rollout's local steps) promises the same.
        _summary = check_version_transition(
            nexus_config_dir(),
            engine_report_only=argv_is_auto_upgrade(sys.argv[1:]) or argv_is_client_steps_upgrade(sys.argv[1:]),
        )
        if _summary:
            click.echo(f"[upgrade-finish] {_summary}", err=True)
    except Exception as exc:  # noqa: BLE001 — the trigger must never break CLI startup
        _reraise_config_error(exc)
        import structlog  # noqa: PLC0415 — deferred import
        structlog.get_logger(__name__).warning(
            "upgrade_finish_trigger_failed", exc_info=True,
        )



def _reraise_config_error(exc: BaseException) -> None:
    """Let a bad user config past the startup checks' catch-alls (nexus-fai28).

    Those checks may never break CLI startup over their own faults, but a bad
    ``entity.collections`` entry in a config file is the user's to fix: it must reach
    the group's one-line error, not be logged as a traceback and then raised again
    by the subcommand."""
    from nexus.entity_keys import EntityConfigError  # noqa: PLC0415 — deferred: keep CLI import surface light

    if isinstance(exc, EntityConfigError):
        raise exc


main.add_command(ask_group, name="ask")
main.add_command(aura_group, name="aura")
main.add_command(backup)
main.add_command(brief_cmd, name="brief")
main.add_command(catalog)
main.add_command(ci_group, name="ci")
main.add_command(codex_group, name="codex")
main.add_command(collection)
main.add_command(command_context, name="command-context")
main.add_command(console)
main.add_command(context)
main.add_command(config_group, name="config")
main.add_command(daemon_group, name="daemon")
main.add_command(doc)
main.add_command(dt)
main.add_command(enrich)
main.add_command(doctor_cmd, name="doctor")
hook_group.hidden = True
main.add_command(hook_group, name="hook")
main.add_command(hooks)
main.add_command(group_group, name="group")
main.add_command(identity_group, name="identity")
main.add_command(index)
main.add_command(init_cmd, name="init")
main.add_command(memory)
memory.add_command(gate_rollup_cmd)  # defined beside its logic, not in commands/memory.py (the size cap)
main.add_command(migration_cmd, name="migration")
main.add_command(mineru_group, name="mineru")
main.add_command(answer_plan_group, name="answer-plan")
main.add_command(plan_group, name="plan")  # deprecated alias of answer-plan, removed one client release after nexus-sby49.4
main.add_command(rdr_group, name="rdr")
main.add_command(run_cmd, name="run")
main.add_command(scratch)
main.add_command(search_cmd, name="search")
main.add_command(self_group, name="self")
main.add_command(settings_group, name="settings")
main.add_command(service, name="service")
main.add_command(store)
main.add_command(stranded_group, name="stranded")
main.add_command(t3_group, name="t3")
main.add_command(taxonomy)
main.add_command(tenant, name="tenant")
main.add_command(tuple_group, name="tuple")
main.add_command(tier_status_cmd, name="tier-status")
main.add_command(agents_group, name="agents")
main.add_command(answer_runs_cmd, name="answer-runs")
main.add_command(telemetry_group, name="telemetry")
main.add_command(aspects_group, name="aspects")
main.add_command(upgrade)
main.add_command(uninstall_cmd, name="uninstall")


if __name__ == "__main__":
    # Enables ``python -m nexus.cli``, the fallback argv that
    # ``nexus.commands.daemon._resolve_nx_bin`` emits when the ``nx``
    # console script is not on PATH (e.g. launchd/systemd autostart
    # environments). Without this guard that fallback ran nothing and
    # exited 0, so daemon autostart silently never started (nexus-n8sbw).
    main()
