# SPDX-License-Identifier: AGPL-3.0-or-later
import contextlib
import os
import sys
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import click
import httpx
import structlog

from nexus.commands._helpers import default_db_path as _default_db_path
from nexus.commands._helpers import read_stdin_utf8, t2_handle
from nexus.db.t2 import T2Database
from nexus.db.t3 import T3Database
from nexus.ttl import MAX_TTL_DAYS, parse_ttl

_log = structlog.get_logger(__name__)


@contextlib.contextmanager
def _needs_quarantine_routes(verb: str) -> Generator[None, None, None]:
    """Turn a 404 from an engine without the quarantine routes into a clean CLI error.

    The quarantine routes (reap, restore, the quarantined list, summaries) are
    new in the engine that carries them, and an older engine answers
    each with 404. Any other HTTP error propagates unchanged.
    """
    try:
        yield
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            raise click.ClickException(
                f"nx memory {verb}: the engine predates quarantine "
                "(no such route); this verb needs a newer engine."
            ) from exc
        raise


def _mine(project: str | None, mine: bool, *, required: bool = False, write: bool = False) -> str | None:
    """The project a command works in: *project*, or with ``--mine`` the caller's own identity project (RDR-253:
    ``identity/<id>``, keyed by id so a rename moves nothing). Both at once is a usage error, and so is ``--mine`` from a
    process that holds no identity. A delegated child may read its parent's notes (``--mine``) but never write them
    (*write*: RDR-253 Step 6 part 3, nexus-hczdo); the store refuses the same write for an ephemeral identity."""
    if mine and project:
        raise click.UsageError("give --project or --mine, not both")
    if mine:
        from nexus.db.t2.http_memory_store import identity_project  # noqa: PLC0415 — deferred: keeps CLI startup light
        from nexus.identity import token_header  # noqa: PLC0415

        record = token_header.current()
        if record is None:
            from nexus.identity.refusal import lapsed_reason  # noqa: PLC0415 — deferred: only the refusal pays

            raise click.ClickException(f"--mine needs an identity, and {lapsed_reason() or 'no identity is bound to this process'}")
        owner = record.identity
        if os.environ.get("NX_IDENTITY_TOKEN", "").strip():
            if write:
                raise click.ClickException(
                    "--mine is refused for a delegated identity: it keeps no identity notes (they would orphan when "
                    "the child ends); write the note in project T2 with --project")
            # A delegated child (``claude -p``) keeps its notes where identity scratch keeps them: under its parent, so
            # they do not orphan when the child ends.
            from nexus.identity.bind_client import IdentityApiError, IdentityClient, IdentityUnavailableError  # noqa: PLC0415
            from nexus.identity.scratch_scope import scope_owner  # noqa: PLC0415

            try:
                client = IdentityClient.from_config()
                try:
                    owner = scope_owner(client, identity=owner)
                finally:
                    client.close()
            except (IdentityApiError, IdentityUnavailableError) as exc:
                raise click.ClickException(f"--mine could not find this delegated identity's parent: {exc}") from exc
        return identity_project(owner)
    if required and not project:
        raise click.UsageError("provide --project or --mine")
    return project


@click.group()
def memory() -> None:
    """Persistent per-project memory (survives across sessions)."""


@memory.command("put")
@click.argument("content")
@click.option("--project", "-p", default=None, help="Project namespace (e.g. BFDB); required unless --mine")
@click.option("--mine", is_flag=True, default=False,
              help="Work in this identity's own project, identity/<id>: keyed by id, so a rename moves nothing.")
@click.option("--title", "-t", required=True, help="Entry title/filename")
@click.option("--tags", default="", help="Comma-separated tags")
@click.option("--ttl", default="permanent", show_default=True,
              help="TTL: Nd, Nw, or permanent (silence no longer buys a clock)")
@click.option(
    "--merge",
    is_flag=True,
    default=False,
    help="Canonical-fact merge: fold into an existing high-overlap entry "
    "(non-destructive) instead of inserting a near-duplicate.",
)
@click.option(
    "--merge-threshold",
    type=float,
    default=0.5,
    show_default=True,
    help="Word-set Jaccard threshold for --merge.",
)
def put_cmd(
    content: str,
    project: str | None,
    mine: bool,
    title: str,
    tags: str,
    ttl: str,
    merge: bool,
    merge_threshold: float,
) -> None:
    """Write content to the T2 memory bank.

    Use '-' as CONTENT to read from stdin.

    With ``--merge``, the new content is folded into the
    most word-set-overlapping existing entry in the project when overlap is
    at or above ``--merge-threshold`` (non-destructive: both texts are kept),
    instead of inserting a near-duplicate. Without it, the default upsert
    keyed on (project, title) is unchanged.

    Shares one arbitrated state
    across host CLI + Cowork-bridged MCP + dev-container CLI. That
    arbitration was the T2 daemon's job until it was retired; the storage service does it now, so there
    is nothing for the caller to start by hand. ``--help`` advertised
    a deleted T2 daemon start verb until that sub-stage's review.
    """
    project = _mine(project, mine, required=True, write=True)
    if content == "-":
        content = read_stdin_utf8()
    try:
        ttl_days = parse_ttl(ttl)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    from nexus.identity.notes import IdentityNotesRefused  # noqa: PLC0415 — deferred: keeps CLI startup light

    try:
        with t2_handle() as db:
            if merge:
                row_id, action = db.memory.put_or_merge(
                    project=project, title=title, content=content, tags=tags,
                    ttl=ttl_days, min_similarity=merge_threshold,
                )
            else:
                row_id = db.memory.put(
                    project=project, title=title, content=content, tags=tags,
                    ttl=ttl_days,
                )
                action = "inserted"
    except IdentityNotesRefused as exc:
        raise click.ClickException(str(exc)) from exc
    verb = "Merged into" if action == "merged" else "Stored"
    click.echo(f"{verb}: {project}/{title} (id={row_id})")


def _is_terminal(stream: object) -> bool:
    """Whether *stream* is a terminal; a stream that is None, closed or has no ``isatty`` is not one."""
    try:
        return bool(stream.isatty())  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        return False


def _both_streams_are_terminals() -> bool:
    """True when standard input and output are both a terminal, read at call time (a test sets this).

    A Codex tool call can hold a pseudo-terminal on both streams (a probe on 2026-12-19: ``exec_command`` with
    ``tty=true`` reported a terminal on each), so it is not a person; its shell carries ``CODEX_TOOL_CALL_ID`` and a
    person's own terminal does not."""
    if os.environ.get("CODEX_TOOL_CALL_ID"):
        return False
    return _is_terminal(sys.stdin) and _is_terminal(sys.stdout)


@memory.command("get")
@click.argument("entry_id", metavar="ID", required=False, type=int)
@click.option("--project", "-p", default=None, help="Project namespace")
@click.option("--mine", is_flag=True, default=False,
              help="Work in this identity's own project, identity/<id>: keyed by id, so a rename moves nothing.")
@click.option("--title", "-t", default=None, help="Entry title (exact match, or unique prefix)")
@click.option("--chosen", "force_chosen", is_flag=True, default=False,
              help="Count this read as a chosen one, whatever the terminal.")
@click.option("--not-chosen", "force_not_chosen", is_flag=True, default=False,
              help="Do not count this read as a chosen one, even at a terminal.")
def get_cmd(
    entry_id: int | None, project: str | None, mine: bool, title: str | None,
    force_chosen: bool, force_not_chosen: bool,
) -> None:
    """Retrieve a memory entry by ID or by --project + --title.

    Title resolution is exact-then-prefix: if no entry matches
    --title exactly, a unique prefix match is returned. Ambiguous prefixes
    list the candidates and fail rather than picking silently.

    A read counts as a chosen one (the memory heat signal) when
    standard input and output are both a terminal and the shell is not a
    Codex tool call (CODEX_TOOL_CALL_ID is unset); --chosen and --not-chosen
    override that.
    """
    if force_chosen and force_not_chosen:
        raise click.UsageError("--chosen and --not-chosen cannot be used together")
    chosen = True if force_chosen else False if force_not_chosen else _both_streams_are_terminals()
    project = _mine(project, mine)
    if entry_id is None and not (project and title):
        raise click.UsageError("provide an ID or --project (or --mine) and --title")
    with t2_handle() as db:
        if entry_id is not None:
            result = db.memory.get(id=entry_id, chosen=chosen)
            if result is None:
                raise click.ClickException(
                    f"entry not found — id={entry_id}. "
                    "Use: nx memory list to see available entries",
                )
            click.echo(result["content"])
            return
        resolved, candidates = db.memory.resolve_title(project=project, title=title, chosen=chosen)
        hint = "" if resolved is not None or candidates else _quarantined_hint(db, project, title)
    if resolved is not None:
        click.echo(resolved["content"])
        return
    if candidates:
        lines = [
            f"Ambiguous title prefix — {len(candidates)} entries match "
            f"{title!r} in project {project!r}:",
        ]
        for c in candidates:
            lines.append(f"  [{c['id']}] {c['title']}")
        lines.append("Re-run with the full title or pass --id.")
        raise click.ClickException("\n".join(lines))
    raise click.ClickException(
        "entry not found — use: nx memory list to see available entries" + hint,
    )


def _quarantined_hint(db: T2Database, project: str | None, title: str | None) -> str:
    """A not-found title that names a quarantined row: say so, with its id and the restore command.

    Read only and best effort: a failed lookup leaves the plain not-found.
    """
    from nexus.db.t2.http_memory_store import quarantined_row_hint  # noqa: PLC0415 — deferred: keeps CLI startup light
    try:
        row = db.memory.find_quarantined(project=project, title=title)
    except Exception:  # noqa: BLE001 — a hint must not turn a not-found into another error; logged
        _log.debug("memory_get_quarantine_hint_failed", project=project, title=title, exc_info=True)
        return ""
    return "\n" + quarantined_row_hint(row) if row is not None else ""


@memory.command("search")
@click.argument("query")
@click.option("--project", "-p", default=None, help="Scope search to a project")
@click.option("--mine", is_flag=True, default=False,
              help="Work in this identity's own project, identity/<id>: keyed by id, so a rename moves nothing.")
def search_cmd(query: str, project: str | None, mine: bool) -> None:
    """Full-text keyword search across T2 memory entries (engine-side
    PostgreSQL full-text search)."""
    project = _mine(project, mine)
    with t2_handle() as db:
        try:
            results = db.memory.search(query=query, project=project)
        except ValueError as exc:
            # nexus-senub: a query with no searchable terms (e.g. entirely
            # English stopwords) is rejected by the engine rather than
            # silently returning zero results — surface it as a clean error,
            # not a traceback (matches the retired SQLite arm's ValueError
            # contract: a loud message, non-zero exit, no stack trace).
            raise click.ClickException(str(exc)) from exc
    if not results:
        click.echo("No results found.")
        return
    for r in results:
        agent = r["agent"] or "-"
        click.echo(f"[{r['id']}] {r['project']}/{r['title']}  ({agent}, {r['timestamp']})")
        preview = r["content"][:200].replace("\n", " ")
        click.echo(f"  {preview}")


@memory.command("list")
@click.option("--project", "-p", default=None, help="Filter by project")
@click.option("--mine", is_flag=True, default=False,
              help="Work in this identity's own project, identity/<id>: keyed by id, so a rename moves nothing.")
@click.option("--agent", "-a", default=None, help="Filter by agent name")
@click.option(
    "--quarantined",
    is_flag=True,
    default=False,
    help=(
        "List quarantined entries (hidden from every other read) instead: "
        "expired ones, and ones a replace quarantined (never reaped)."
    ),
)
def list_cmd(project: str | None, mine: bool, agent: str | None, quarantined: bool) -> None:
    """List memory entries.

    With ``--quarantined``, list the quarantined entries, hidden from get,
    search and list. Two kinds: an expired entry (past its TTL), kept until
    ``nx memory reap`` deletes it, which it does only once a rollup marks it,
    and an entry a ``memory_put`` with ``replaces`` quarantined (shown as
    "replaced"), which a rollup skips and reap never deletes. ``nx memory
    restore`` brings either back. A "rolled up" stamp means reap will delete
    that entry.
    """
    project = _mine(project, mine)
    if quarantined:
        with t2_handle() as db, _needs_quarantine_routes("list --quarantined"):
            entries = db.memory.list_quarantined(project=project)
        if agent:
            entries = [e for e in entries if e.get("agent") == agent]
        if not entries:
            click.echo("No quarantined entries found.")
            return
        for e in entries:
            mark = f", rolled up {e['rolled_up_at']}" if e.get("rolled_up_at") else ""
            # ttl None on a quarantined row is a replace: expiry stamps only rows that have a ttl.
            kind = "replaced" if "ttl" in e and e["ttl"] is None else "quarantined"
            click.echo(
                f"[{e['id']}] {e['project']}/{e['title']}  "
                f"({kind} {e['quarantined_at']}{mark})"
            )
        return
    with t2_handle() as db:
        entries = db.memory.list_entries(project=project, agent=agent)
    if not entries:
        click.echo("No entries found.")
        return
    for e in entries:
        agent_str = e["agent"] or "-"
        click.echo(f"[{e['id']}] {e['project']}/{e['title']}  ({agent_str}, {e['timestamp']})")


@memory.command("delete")
@click.option("--project", "-p", default=None, help="Project namespace")
@click.option("--title", "-t", default=None, help="Entry title")
@click.option("--id", "entry_id", default=None, type=int, help="Numeric row ID")
@click.option("--all", "all_entries", is_flag=True, default=False, help="Delete all entries in --project")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt")
def delete_cmd(
    project: str | None,
    title: str | None,
    entry_id: int | None,
    all_entries: bool,
    yes: bool,
) -> None:
    """Delete one or more memory entries."""
    # Mutual exclusion — Click has no built-in mechanism; enforce manually.
    if entry_id is not None and (project or title or all_entries):
        raise click.UsageError("--id is mutually exclusive with --project, --title, and --all")
    if all_entries and not project:
        raise click.UsageError("--all requires --project")
    if all_entries and title:
        raise click.UsageError("--all and --title are mutually exclusive")
    if entry_id is None and not all_entries and not (project and title):
        raise click.UsageError("provide --id, or --project and --title, or --project and --all")
    if project and project.startswith("identity/"):
        # RDR-253 Step 6 part 3: a refused identity/<id> delete is one line before any request, never a traceback.
        # Delete by --id carries no project and is not covered (the store's id-keyed paths are documented as unguarded).
        from nexus.identity.notes import IdentityNotesRefused, check_write  # noqa: PLC0415 — deferred: keeps CLI startup light

        try:
            check_write(project)
        except IdentityNotesRefused as exc:
            raise click.ClickException(str(exc)) from exc

    with t2_handle() as db:
        if all_entries:
            entries = db.memory.list_entries(project=project)
            count = len(entries)
            if count == 0:
                raise click.ClickException(f"No entries found in project {project!r}")
            if not yes:
                n = "entry" if count == 1 else "entries"
                click.echo(f"Found {count} {n} in {project!r}.")
                click.confirm(f"Delete {count} {n} from {project!r}?", abort=True)
            for e in entries:
                _delete_with_taxonomy_cascade(
                    db, project=project, title=e["title"],
                )
            click.echo(f"Deleted {count} {'entry' if count == 1 else 'entries'} from {project!r}.")
        else:
            entry = (
                db.memory.get(id=entry_id)
                if entry_id is not None
                else db.memory.get(project=project, title=title)
            )
            quarantined = False
            if entry is None:
                # RDR-207: get hides a quarantined entry, and this verb is the
                # explicit single-row deletion the design names for one
                # (§Day 2 Operations), so look in the quarantined listing.
                entry = db.memory.find_quarantined(project=project, title=title, id=entry_id)
                quarantined = entry is not None
            if entry is None:
                raise click.ClickException("entry not found — use: nx memory list to see available entries")
            name = f"{entry['project']}/{entry['title']}" + (" (quarantined)" if quarantined else "")
            if not yes:
                preview = entry["content"][:120].replace("\n", " ")
                click.echo(name)
                click.echo(f"  {preview}")
                click.confirm("Delete?", abort=True)
            _delete_with_taxonomy_cascade(
                db,
                project=entry["project"],
                title=entry["title"],
                id=entry_id,
            )
            click.echo(f"Deleted: {name}")


def _delete_with_taxonomy_cascade(
    db,
    *,
    project: str | None = None,
    title: str | None = None,
    id: int | None = None,
) -> bool:
    """Memory + taxonomy cascade — replaces the facade-side cascade.

    The pre-RDR-120 ``T2Database.delete`` ran (1) ``memory.delete`` and
    (2) ``taxonomy.purge_assignments_for_doc`` in sequence. The CLI
    drives the cascade itself with two store-level calls (a shape
    inherited from the retired daemon ``T2Client`` era, RDR-158 P4);
    the same two calls hit the facade's HTTP stores and produce
    identical state.
    """
    deleted = db.memory.delete(project=project, title=title, id=id)
    if deleted and project and title:
        db.taxonomy.purge_assignments_for_doc(project=project, title=title)
    return deleted


@memory.command("reap")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt")
def reap_cmd(yes: bool) -> None:
    """Delete quarantined entries that carry a rollup mark.

    Only an entry a rollup summary already covers is deleted. An unmarked
    quarantined entry is never touched, however long it has been quarantined.
    An entry a replace quarantined is never marked, so it is never reaped.
    Each reaped entry's topic assignments are removed too, as ``nx memory
    delete`` does; the engine's reap runs no taxonomy cascade of its own.
    """
    with t2_handle() as db, _needs_quarantine_routes("reap"):
        marked = [e for e in db.memory.list_quarantined() if e.get("rolled_up_at")]
        if not marked:
            click.echo("Nothing to reap: no quarantined entry carries a rollup mark.")
            return
        if not yes:
            for e in marked:
                click.echo(f"[{e['id']}] {e['project']}/{e['title']}")
            n = len(marked)
            click.confirm(f"Reap {n} {'entry' if n == 1 else 'entries'}?", abort=True)
        deleted = db.memory.reap()
        listed = {e["id"]: e for e in marked}
        for row_id in deleted:
            entry = listed.get(row_id)
            if entry is None:
                # Marked after the listing above: never previewed, and there is
                # no (project, title) left to key the cascade on.
                _log.warning("memory_reap_cascade_skipped", id=row_id)
                click.echo(
                    f"  id={row_id} was marked after the listing; its topic "
                    "assignments were not removed",
                    err=True,
                )
                continue
            db.taxonomy.purge_assignments_for_doc(project=entry["project"], title=entry["title"])
    n = len(deleted)
    click.echo(f"Reaped {n} {'entry' if n == 1 else 'entries'}.")


@memory.command("restore")
@click.argument("entry_id", metavar="ID", type=int)
def restore_cmd(entry_id: int) -> None:
    """Bring a quarantined entry back as a permanent entry.

    Restoring is a decision to keep the entry, so it does not re-enter its old
    TTL, and any rollup mark is cleared.
    """
    with t2_handle() as db, _needs_quarantine_routes("restore"):
        entry = db.memory.find_quarantined(id=entry_id)
        restored = db.memory.restore(entry_id)
    if not restored:
        raise click.ClickException(
            f"no quarantined entry with id={entry_id}. "
            "Use: nx memory list --quarantined to see them"
        )
    name = f"{entry['project']}/{entry['title']}" if entry else f"id={entry_id}"
    click.echo(f"Restored: {name} (permanent)")


@memory.command("summaries")
@click.argument("summary_id", metavar="ID", required=False, type=int)
@click.option("--project", "-p", default=None, help="Filter by project")
def summaries_cmd(summary_id: int | None, project: str | None) -> None:
    """List rollup summaries, or show one by ID.

    A summary is provenance for the quarantined entries it covers and is kept
    after ``nx memory reap`` deletes them. No verb deletes a summary.
    """
    with t2_handle() as db, _needs_quarantine_routes("summaries"):
        rows = db.memory.list_summaries(project=project)
    if summary_id is not None:
        row = next((r for r in rows if r["id"] == summary_id), None)
        if row is None:
            raise click.ClickException(
                f"summary not found — id={summary_id}. Use: nx memory summaries to see them"
            )
        click.echo(f"[{row['id']}] {row['project']}  ({row['model']}, {row['produced_at']})")
        click.echo(f"  sources: {', '.join(str(i) for i in row['source_ids'])}")
        click.echo(row["content"])
        return
    if not rows:
        click.echo("No summaries found.")
        return
    for r in rows:
        n = len(r["source_ids"])
        click.echo(
            f"[{r['id']}] {r['project']}  "
            f"({r['model']}, {r['produced_at']}, {n} source{'' if n == 1 else 's'})"
        )


@memory.command("rollup")
@click.option("--project", "-p", required=True, help="Project whose quarantined entries to roll up")
@click.option("--dry-run", is_flag=True, default=False,
              help="Print the groups and their summaries; write nothing")
def rollup_cmd(project: str, dry_run: bool) -> None:
    """Summarize a project's expired entries by month and mark them for reap.

    Entries a replace quarantined are skipped, never marked or reaped; restore
    or delete them by id. Attended: it runs when you run it and costs one summarizer call per group,
    and it prints the groups before making any call. Groups are by the month
    of each entry's timestamp, which is its last write (a put or a merge
    refreshes it); no creation date is kept. A summary must name every source
    entry by title, or that group is left unmarked. Marked entries are deleted
    only by a later ``nx memory reap``; ``nx memory restore`` still works
    until then. A group that fails is reported, the other groups still run,
    and the command exits nonzero.
    """
    from nexus.memory_rollup import (  # noqa: PLC0415 — deferred: operator deps stay off CLI startup
        DEFAULT_MODEL_LABEL,
        dispatch_summarizer,
        plan_groups,
        rollup_model,
        run_groups,
    )

    with t2_handle() as db, _needs_quarantine_routes("rollup"):
        groups = plan_groups(db.memory.list_quarantined(project=project))
        if not groups:
            click.echo(f"Nothing to roll up: no unmarked quarantined entries in {project!r}.")
            return
        entries = sum(len(g.rows) for g in groups)
        click.echo(
            f"{len(groups)} group{'' if len(groups) == 1 else 's'} ({entries} "
            f"{'entry' if entries == 1 else 'entries'}) in {project!r}, "
            "one summarizer call each:"
        )
        for g in groups:
            click.echo(f"  {g.month}: {len(g.rows)} {'entry' if len(g.rows) == 1 else 'entries'}")
        model = rollup_model()
        outcomes = run_groups(
            db.memory, project, groups, dispatch_summarizer(model=model),
            model=model or DEFAULT_MODEL_LABEL, dry_run=dry_run,
        )

    for o in outcomes:
        n = len(o.group.rows)
        noun = "entry" if n == 1 else "entries"
        match o.status:
            case "marked":
                click.echo(f"  {o.group.month}: marked {n} {noun} (summary id={o.summary_id})")
            case "dry_run":
                click.echo(f"  {o.group.month}: would mark {n} {noun}; summary:")
                click.echo("    " + (o.summary or "").replace("\n", "\n    "))
            case "check_failed":
                click.echo(f"  {o.group.month}: NOT marked, the summary omits "
                           + ", ".join(o.missing_titles))
            case "dispatch_failed":
                click.echo(f"  {o.group.month}: NOT marked, the summarizer failed: {o.error}")
            case "source_changed":
                click.echo(f"  {o.group.month}: NOT marked, entries changed while it was "
                           f"being summarized ({o.error})")
            case "refused":
                click.echo(f"  {o.group.month}: NOT marked, the engine refused the summary: {o.error}")
    failed = sum(1 for o in outcomes if not o.ok)
    if failed:
        raise click.ClickException(
            f"{failed} of {len(outcomes)} group{'' if len(outcomes) == 1 else 's'} not marked; "
            "see above. Those entries stay quarantined."
        )


@memory.command("expire")
def expire_cmd() -> None:
    """Quarantine TTL-expired memory entries.

    An entry past its TTL is hidden from every read but kept. See
    ``nx memory list --quarantined``, ``nx memory restore`` and
    ``nx memory reap``.

    Cross-domain operation: also purges the relevance_log table
    older than 90 days. The
    cascade runs client-side via two store-level calls when the CLI
    is talking to the daemon; in direct mode (tests) the same calls
    land on the in-process facade.
    """
    with t2_handle() as db:
        swept = db.memory.expire()
        try:
            from nexus.db.t2.records import RELEVANCE_LOG_RETENTION_DAYS  # noqa: PLC0415 — single-source horizon coupling
            db.telemetry.expire_relevance_log(days=RELEVANCE_LOG_RETENTION_DAYS)
        except Exception:  # noqa: BLE001 — best-effort relevance_log purge; safe default (memory expiry already landed), facade logged the structured error
            # The relevance_log purge is best-effort; the facade
            # logged a structured ``relevance_log_error`` event for
            # this. Without the daemon-side facade we lose that
            # signal, but the memory-side expiry still landed.
            pass
    click.echo(swept.describe())


@memory.command("promote")
@click.argument("entry_id", metavar="ID", type=int)
@click.option("--collection", required=True, help="T3 collection name (e.g. 'knowledge' or 'knowledge__myproject')")
@click.option("--tags", default="", help="Comma-separated tags (overrides T2 tags when provided)")
@click.option("--remove", is_flag=True, default=False, help="Delete the entry from T2 after promoting.")
def promote_cmd(entry_id: int, collection: str, tags: str, remove: bool) -> None:
    """Promote a T2 memory entry to T3 permanent vector storage."""
    from nexus.corpus import t3_collection_name  # noqa: PLC0415 — deliberate function-local import: heavy T3-resolution dep deferred to command invocation

    with t2_handle() as db:
        entry = db.memory.get(id=entry_id)
        if entry is None:
            raise click.ClickException(f"Entry {entry_id} not found in T2 memory.")

        from nexus.db import make_t3  # noqa: PLC0415 — deliberate function-local import: heavy T3 dep deferred to command invocation

        # nexus-hmxi: probe T3 so promote targets land in the same
        # collection that ``nx store list`` / ``nx search`` resolve to.
        # Resolution runs AFTER the credential-missing fail-fast so
        # operators with incomplete config see the actionable message
        # instead of a generic T3 connection error.
        t3_for_probe = make_t3()
        try:
            # for_write=True (nexus-35ok4): promote WRITES the T2 entry
            # into T3 — a genuinely new corpus mints strictly (raises
            # loud if local.embed_model is voyage-shaped with no key).
            collection = t3_collection_name(collection, t3=t3_for_probe, for_write=True)
        finally:
            close = getattr(t3_for_probe, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 — best-effort probe-handle cleanup; close failure must not abort promote
                    pass

        # Translate TTL: T2 ttl=None (permanent) -> T3 ttl_days=None; T2
        # ttl=N -> T3 ttl_days=N. nexus-tk070.p6b fix-pass (nexus-24rof,
        # RDR-194 D5): the permanent branch used to coerce to 0 — T3Database
        # .put (and the since-retired HttpVectorClient.put) REJECT an explicit 0 loudly, so
        # every permanent promote would have raised ValueError had this
        # coercion survived. None is the correct translation, matching T2's
        # own permanent sentinel one-to-one.
        ttl_days: int | None = entry["ttl"]
        merged_tags = tags if tags else (entry.get("tags") or "")

        # Honour the REMAINING TTL rather than resetting it at promote
        # time. Both real T3 substrates compute expiry as
        # ``indexed_at + ttl_days`` and accept NO ``expires_at`` kwarg
        # (nexus-40t: "no separate expires_at field") — the old
        # ``expires_at=`` pass-through was a TypeError against BOTH
        # ``T3Database.put`` and the since-retired ``HttpVectorClient.put``, mock-shielded
        # until the nexus-v4paa fold's integration tests. The remaining
        # window is expressed by shrinking ttl_days instead. Guarded on
        # ``is not None`` first (short-circuit) — ``None > 0`` raises
        # TypeError in Python, unlike the old always-int shape.
        if ttl_days is not None and ttl_days > 0:
            import math  # noqa: PLC0415 — deliberate function-local import: only needed on promote path

            base_ts = datetime.fromisoformat(entry["timestamp"])
            if base_ts.tzinfo is None:
                base_ts = base_ts.replace(tzinfo=timezone.utc)
            try:
                remaining = (
                    base_ts + timedelta(days=ttl_days)
                    - datetime.now(timezone.utc)
                )
                ttl_days = max(1, math.ceil(remaining / timedelta(days=1)))
            except OverflowError:
                # an expiry past year 9999, or a ttl a timedelta cannot hold: far past the cap (nexus-njn1a)
                ttl_days = MAX_TTL_DAYS
            # the MCP memory_put takes any integer ttl; put_note refuses above the 36500-day cap (nexus-njn1a)
            ttl_days = min(ttl_days, MAX_TTL_DAYS)

        # RDR-223 P2.7 (nexus-z0o2p.17): the promoted note goes to the engine
        # as ONE write_manifest_many request through note_write.put_note (the
        # writer MCP ``store_put`` uses), so its chunk and its manifest row
        # land together or not at all. A chunk can no longer be written
        # without its owner, a failed request leaves the document's previous
        # manifest exactly as it was, and this command makes no /store-put (a
        # retired route) or /upsert-chunks call. put_note owns the caller protocol: register the
        # catalog document, begin the index-run fence, write, then settle the
        # outcome (fail the fence; remove the row this call minted, or put back
        # the identity stamp it changed). This command words the result and
        # decides what happens to the T2 entry.
        #
        # The T2 entry is touched ONLY by a STORED outcome (the write landed
        # and the document is stamped complete) and only with --remove. Every
        # other outcome raises before the delete, so a promote that did not
        # verifiably store never deletes its source.
        from nexus.catalog.note_write import (  # noqa: PLC0415 — deliberate function-local import: catalog dep deferred, branch-local
            failure_message,
            fire_note_chains,
            put_note,
            stamp_note,
        )
        from nexus.errors import NoteUriEngineTooOldError, PutOversizedError  # noqa: PLC0415 — deliberate function-local import: only needed on promote path

        try:
            outcome = put_note(
                content=entry["content"], collection=collection, title=entry["title"],
                tags=merged_tags, ttl_days=ttl_days,
            )
        except (PutOversizedError, NoteUriEngineTooOldError) as exc:
            # Raised before any catalog row or chunk exists (an over-quota note; RDR-231: a serving
            # engine below NOTE_URI_MIN_ENGINE_VERSION).
            raise click.ClickException(f"{exc} The T2 entry is unchanged.") from exc

        # One wording of every outcome that did not store (note_write.failure_message), the table
        # the other note producers read. Every such outcome leaves the T2 entry in place.
        message = failure_message(outcome, subject=repr(entry["title"]), check="'nx store list'")
        if message is not None:
            raise click.ClickException(f"{message} The T2 entry was left in place, even with --remove.")

        # nexus-9099: fire post-store chains so the promoted T3 row reaches taxonomy / aspect queue
        # (RDR-095 symmetric-fire). fire_note_chains is the shared firing: the manifest was written
        # by the one request above (the completion stamp follows the chains), so the batch chain
        # runs without the manifest hook, and the document chain carries the CATALOG doc_id, never a chunk id
        # (nexus-w8lg1: the aspect queue's composite FK).
        fire_note_chains(outcome, entry["content"])
        # The completion stamp, LAST (RDR-223, nexus-z0o2p.34): a kill in a chain above leaves the
        # fence 'indexing' and the T2 entry in place. The T2 entry is removed only after the stamp,
        # so a promote the engine would not stamp never deletes its source.
        outcome = stamp_note(outcome)
        message = failure_message(outcome, subject=repr(entry["title"]), check="'nx store list'")
        if message is not None:
            raise click.ClickException(f"{message} The T2 entry was left in place, even with --remove.")
        doc_id = outcome.doc_id

        split_note = f", {len(outcome.pieces)} chunks" if len(outcome.pieces) > 1 else ""
        if remove:
            _delete_with_taxonomy_cascade(
                db, project=entry["project"], title=entry["title"],
            )
            click.echo(
                f"Promoted and removed: {entry['project']}/{entry['title']} -> {collection} (id={doc_id}{split_note})"
            )
        else:
            click.echo(
                f"Promoted: {entry['project']}/{entry['title']} -> {collection} (id={doc_id}{split_note})"
            )


@memory.command("curate")
@click.option("--files", "do_files", is_flag=True, default=False,
              help="Memory-file section: unindexed, oversized, dangling index entries, declared "
                   "replaces still present, likely near-duplicates.")
@click.option("--t2", "do_t2", is_flag=True, default=False,
              help="T2 section: rows a later row names as replaced, and the gate-record census flag.")
@click.option("--agents", "do_agents", is_flag=True, default=False,
              help="Reviewer memory section: index length, entries with no repo, concurrent-write damage.")
@click.option("--cold", "do_cold", is_flag=True, default=False,
              help="Cold-state section: memory files, T2 namespaces, MCP tools, CLI verbs, nested CLAUDE.md/AGENTS.md "
                   "and tuple subspaces (plus templates with no verified writer and no subspace) with no write and "
                   "no use in --days (reads every transcript of the window three times).")
@click.option("--days", type=click.IntRange(min=1), default=30, show_default=True,
              help="Window for the transcript-backed rows (--files read counts, --cold).")
def curate_cmd(do_files: bool, do_t2: bool, do_agents: bool, do_cold: bool, days: int) -> None:
    """Report what to curate: memory files, T2 rows and reviewer memory.

    With no section flag, runs --files, --t2 and --agents. Prints the report and stores
    it in T2 as <repo>/curation-report-<date> with a 90-day TTL; any other run
    (fewer sections, or --cold with any) stores <repo>/curation-report-<date>-<sections>
    instead (-files-t2-agents-cold for all four), so it never replaces the day's default
    report and a default run never replaces a cold one. Report only:
    it deletes and changes nothing, never blocks, and exits 0 whatever it finds; a section
    that cannot run prints one "not available" line and the others still run.
    """
    from nexus import memory_curate as mc  # noqa: PLC0415 — deferred: only this verb pays for the report module
    from nexus._hook_runtime.memory_dir import claude_config_dir, memory_dir  # noqa: PLC0415 — deferred with the report module
    from nexus.repo_identity import _repo_identity  # noqa: PLC0415 — deferred: only this verb needs the repo name

    if not (do_files or do_t2 or do_agents or do_cold):
        do_files = do_t2 = do_agents = True
    try:
        cwd = Path.cwd()
        repo = _repo_identity(cwd)[0]
    except Exception as exc:  # noqa: BLE001 — a deleted working directory or an identity failure: the docstring's exit 0
        click.echo(f"not available: the repository could not be identified: {type(exc).__name__}: {exc}"
                   if str(exc) else f"not available: the repository could not be identified: {type(exc).__name__}")
        click.echo("report not stored: not available: no repository")
        return
    now = datetime.now(timezone.utc)
    lines = [f"Curation report {now:%Y-%m-%d} (repo: {repo}, window: {days} days)", ""]

    if do_files:
        def _files_lines() -> list[str]:
            directory = memory_dir(cwd)
            reads: mc.ReadCounts | mc.ReadsUnavailable | None = None
            if directory is not None:
                try:
                    reads = mc.load_reads(days, now, directory, cwd)
                except Exception as exc:  # noqa: BLE001 — only the read-count rows lose; the file rows need no runtime
                    reads = mc.ReadsUnavailable(mc.read_window(days, now), f"{type(exc).__name__}: {exc}")
            return mc.files_section(directory, reads)

        lines += mc.section("--files", _files_lines)
    if do_t2:
        def _t2_lines() -> list[str]:
            root = mc.repo_toplevel(cwd)
            closed, phases = mc.closed_rdr_numbers(root), mc.closed_phase_numbers(root)
            with t2_handle() as db:
                return mc.t2_section(db, repo, closed_rdrs=closed, closed_phases=phases, now=now)

        lines += mc.section("--t2", _t2_lines)
    if do_agents:
        lines += mc.section("--agents", lambda: mc.agents_section(claude_config_dir() / "agent-memory"))
    if do_cold:
        def _cold_lines() -> list[str]:
            from nexus.memory_curate import cold  # noqa: PLC0415 — deferred: only --cold pays for it

            return cold.cold_lines(days, now, cwd, repo, memory_dir(cwd), mc.repo_toplevel(cwd), t2_handle)

        lines += mc.section("--cold", _cold_lines)

    title = mc.report_title(now, files=do_files, t2=do_t2, agents=do_agents, cold=do_cold)
    report = "\n".join(lines).rstrip("\n") + "\n"
    click.echo(report, nl=False)
    try:
        with t2_handle() as db:
            db.put(project=repo, title=title, content=report, tags="curation-report", ttl=90)
        click.echo(f"report stored: {repo}/{title} (ttl 90 days)")
    except Exception as exc:  # noqa: BLE001 — the report never blocks a release step; the store failing is one line
        _log.warning("curation_report_not_stored", error=str(exc))
        click.echo(f"report not stored: not available: {exc}")

