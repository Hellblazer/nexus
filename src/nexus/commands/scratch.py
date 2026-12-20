# SPDX-License-Identifier: AGPL-3.0-or-later
import functools
from typing import Any

import click

from nexus.commands._helpers import read_stdin_utf8
from nexus.db.t1 import T1ServerNotFoundError, get_t1_database


_SCOPE_META = "nx.scratch.scope"


def _identity_scope() -> bool:
    ctx = click.get_current_context(silent=True)
    return ctx is not None and ctx.meta.get(_SCOPE_META) == "identity"


def _clean_service_errors(fn):
    """Convert CALL-time T1 service errors into clean ClickExceptions.

    ``_t1()`` already converts constructor-time failures; operation calls
    (put/search/...) can still raise ``HttpScratchStore`` RuntimeErrors —
    most importantly the 401 from the require-minted session gate
    (nexus-h8rf6 T1-401 finding).

    nexus-rn3wo.1: a bare CLI with no inherited live MCP session no longer
    401s here in the common case — ``get_t1_database()`` mints (and reuses,
    via a persisted CLI-dedicated session id) its own token, and
    self-heals a rotated token once on a 401 before this handler ever sees
    it (see ``nexus.db.t1._CliDedicatedScratchStore``). A 401 that DOES
    reach this handler means either:

      * the CLI-dedicated self-heal retry also failed (persistent auth
        breakage — bad ``NX_SERVICE_TOKEN``, or the service is otherwise
        rejecting the dedicated session), or
      * a LIVE inherited MCP session's token (``NX_T1_SESSION`` env) went
        stale — that path is unchanged and does not self-mint (re-minting
        it would rotate the token out from under the owning MCP server).
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except RuntimeError as exc:
            from nexus.db.http_scratch_store import SESSION_UNAUTHORIZED_MARKER  # noqa: PLC0415 — deferred import (http store must not load on every CLI start)

            msg = str(exc)
            if SESSION_UNAUTHORIZED_MARKER in msg:
                raise click.ClickException(
                    f"{msg}\n\n"
                    "Service-backed T1 scratch requires a valid minted session "
                    "token. A bare CLI mints its own CLI-dedicated session "
                    "automatically (and self-heals once on a rotated-token "
                    "401), so this failure persisted past that retry:\n\n"
                    "  * the service auth is broken (check NX_SERVICE_TOKEN), or\n"
                    "  * a live Claude MCP session's inherited token went stale — "
                    "reconnect the conexus MCP/extension.\n\n"
                    "Remedy: confirm the storage service is running "
                    "(`nx daemon service start`) and a session lease resolves "
                    "(`nx doctor --check-t1`)."
                ) from exc
            raise click.ClickException(msg) from exc
    return wrapper


def _t1():
    """Return the active T1 scratch store for this process.

    ``--scope identity`` returns the identity scope's store and never touches the session's T1 (it needs no session
    lease: nexus-hczdo). Otherwise it routes through :func:`~nexus.db.t1.get_t1_database` so the correct
    backend is selected at runtime:

    * Default (hard default, RDR-152 -- see :mod:`nexus.db.storage_mode`) →
      :class:`~nexus.db.http_scratch_store.HttpScratchStore` (Postgres
      UNLOGGED, RDR-152 bead nexus-gmiaf.13; CLI cutover completed by
      nexus-rn3wo.1 / nexus-1si7z / nexus-lgnjn).
    * ``NX_T1_ISOLATED`` set, or ``sqlite`` opt-out → hard errors (nexus-4lkmz
      / RDR-158 P3 nexus-7bomn). T1 is PG-only; there is no opt-out.

    On ``T1ServerNotFoundError`` (no resolvable T1 session) or a service-endpoint
    ``RuntimeError`` (service path, ``NX_STORAGE_BACKEND=service`` with no
    reachable nexus-service — nexus-0l5ym), surface a clean actionable message
    via ``click.ClickException`` (exit 1, no traceback) rather than a wall of
    traceback (nexus-gff3g).
    """
    try:
        if _identity_scope():
            from nexus.identity.scratch_scope import IdentityScopeError, identity_scratch  # noqa: PLC0415 — deferred: identity scope only

            try:
                # No session base: the identity scope needs no session lease and never creates a session (nexus-hczdo).
                return identity_scratch()
            except IdentityScopeError as exc:
                raise click.ClickException(str(exc)) from exc
        return get_t1_database()
    except T1ServerNotFoundError as exc:
        raise click.ClickException(
            f"{exc}\n\n"
            "Quick fix: start the storage service (`nx daemon service "
            "start`) and confirm a session-id lease resolves (`nx doctor "
            "--check-t1`), or reconnect the conexus MCP/extension so a "
            "session-id lease is published for this session."
        ) from exc
    except RuntimeError as exc:
        # nexus-0l5ym: service-mode T1 (HttpScratchStore) raises a raw
        # RuntimeError from resolve_service_config when no nexus-service
        # endpoint resolves. Convert it to the same clean guidance instead of
        # dumping a traceback on `nx scratch`.
        raise click.ClickException(
            f"{exc}\n\n"
            "Quick fix: start the service with 'nx daemon service start', "
            "or export NX_SERVICE_URL / NX_SERVICE_TOKEN so the "
            "service-backed T1 endpoint resolves (see `nx doctor "
            "--check-t1`)."
        ) from exc


@click.group()
@click.option("--scope", type=click.Choice(["session", "identity"]), default="session", show_default=True,
              help="session: this session's scratch, cleared when it ends. identity: the scratch of this session's "
                   "identity, which survives /clear and restart; a delegated child reads its parent's.")
@click.pass_context
def scratch(ctx: click.Context, scope: str) -> None:
    """Temporary scratch space: this session's (cleared when it ends) or, with --scope identity, the identity's."""
    ctx.meta[_SCOPE_META] = scope


@scratch.command("put")
@click.argument("content")
@click.option("--tags", default="", help="Comma-separated tags")
@click.option("--persist", is_flag=True, help="Flag for auto-flush to T2 on SessionEnd")
@click.option("--project", "-p", default="", help="Explicit T2 destination project")
@click.option("--title", "-t", default="", help="Explicit T2 destination title")
@_clean_service_errors
def put_cmd(content: str, tags: str, persist: bool, project: str, title: str) -> None:
    """Store content in T1 session scratch.

    Use '-' as CONTENT to read from stdin.
    """
    if persist and _identity_scope():
        raise click.UsageError("--persist flags an entry for the session-end flush, and identity scratch never ends with "
                               "a session; promote an entry with `nx scratch --scope identity promote ID -p PROJECT -t TITLE`")
    if content == "-":
        content = read_stdin_utf8()
    t1 = _t1()
    doc_id = t1.put(content=content, tags=tags, persist=persist,
                    flush_project=project, flush_title=title)
    click.echo(f"Stored: {doc_id}")


def _resolve_entry_id(t1: Any, entry_id: str) -> str:
    """Resolve an exact UUID or unique prefix (as printed by ``scratch list``)
    to a full entry id. Raises ClickException on miss / ambiguity."""
    entries = t1.list_entries()
    matches = [e["id"] for e in entries if e["id"].startswith(entry_id)]
    exact = [m for m in matches if m == entry_id]
    if exact:
        return exact[0]
    if not matches:
        raise click.ClickException(f"scratch entry {entry_id!r} not found — use: nx scratch list")
    if len(matches) > 1:
        raise click.ClickException(
            f"ambiguous ID prefix {entry_id!r} — {len(matches)} entries match; be more specific"
        )
    return matches[0]


@scratch.command("get")
@click.argument("entry_ids", metavar="ID...", nargs=-1, required=True)
@_clean_service_errors
def get_cmd(entry_ids: tuple[str, ...]) -> None:
    """Retrieve scratch entries by ID prefix (as shown by 'nx scratch list').

    With several IDs each entry prints under a "=== ID ===" line; an ID that
    is not found is reported after the rest are printed, and the exit status is 1.
    """
    ids = [i.strip() for arg in entry_ids for i in arg.split(",") if i.strip()]
    if not ids:
        raise click.UsageError("give at least one ID")
    t1 = _t1()
    problems: list[str] = []
    for entry_id in ids:
        try:
            full_id = _resolve_entry_id(t1, entry_id)
            result = t1.get(full_id)
            if result is None:
                raise click.ClickException(f"scratch entry {entry_id!r} not found — use: nx scratch list")
        except click.ClickException as exc:
            if len(ids) == 1:
                raise
            problems.append(exc.message)  # an ambiguous prefix keeps its own wording
            continue
        if len(ids) > 1:
            click.echo(f"=== {full_id} ===")
        click.echo(result["content"])
    if problems:
        raise click.ClickException("; ".join(problems))


@scratch.command("search")
@click.argument("query", required=False, default="")
@click.option("--n", default=10, show_default=True, help="Max results")
@click.option("--tags", default="", help="Comma-separated tags: keep only entries carrying every one (QUERY may then be omitted)")
@_clean_service_errors
def search_cmd(query: str, n: int, tags: str) -> None:
    """Search T1 scratch entries.

    An entry holding ANY word of QUERY matches; the ones holding more words
    come first. Semantic (cosine distance) on the vector-backed path; full-text
    (Postgres tsvector, ranked server-side by ts_rank) on the service-backed
    path — the service does not expose that rank score to clients, so no
    score is shown for service-backed results. See ``HttpScratchStore.search``.
    """
    if not query and not tags:
        raise click.UsageError("give a QUERY or --tags")
    results = _t1().search(query, n_results=n, **({"tags": tags} if tags else {}))
    if not results:
        click.echo("No results.")
        return
    for r in results:
        distance = r.get("distance")
        score = f"  dist={distance:.4f}" if distance is not None else ""
        click.echo(f"[{r['id'][:8]}] {r['tags'] or '-'}{score}")
        preview = r["content"][:200].replace("\n", " ")
        click.echo(f"  {preview}")


@scratch.command("list")
@_clean_service_errors
def list_cmd() -> None:
    """List all T1 scratch entries for the current session."""
    entries = _t1().list_entries()
    if not entries:
        click.echo("No scratch entries.")
        return
    for e in entries:
        click.echo(f"[{e['id'][:8]}] {e['tags'] or '-'}  flagged={e['flagged']}")
        click.echo(f"  {e['content'][:120].replace(chr(10), ' ')}")


@scratch.command("flag")
@click.argument("entry_id", metavar="ID")
@click.option("--project", "-p", default="", help="Explicit T2 destination project")
@click.option("--title", "-t", default="", help="Explicit T2 destination title")
@_clean_service_errors
def flag_cmd(entry_id: str, project: str, title: str) -> None:
    """Mark a scratch entry for SessionEnd flush to T2.

    ID accepts the 8-char prefix 'scratch list' prints: resolved
    via ``_resolve_entry_id``, the same helper ``get`` uses, before reaching
    the backend — neither backend's ``flag`` does prefix fallback itself.
    """
    if _identity_scope():
        raise click.UsageError("flag marks an entry for the session-end flush, and identity scratch never ends with a session; "
                               "copy it to T2 with `nx scratch --scope identity promote ID -p PROJECT -t TITLE`")
    t1 = _t1()
    full_id = _resolve_entry_id(t1, entry_id)
    try:
        t1.flag(full_id, project=project, title=title)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Flagged: {full_id}")


@scratch.command("unflag")
@click.argument("entry_id", metavar="ID")
@_clean_service_errors
def unflag_cmd(entry_id: str) -> None:
    """Remove the SessionEnd flush marking from a scratch entry.

    ID accepts the 8-char prefix 'scratch list' prints — see
    ``flag_cmd``.
    """
    t1 = _t1()
    full_id = _resolve_entry_id(t1, entry_id)
    try:
        t1.unflag(full_id)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Unflagged: {full_id}")


@scratch.command("promote")
@click.argument("entry_id", metavar="ID")
@click.option("--project", "-p", required=True, help="Target T2 project")
@click.option("--title", "-t", required=True, help="Target T2 title")
@_clean_service_errors
def promote_cmd(entry_id: str, project: str, title: str) -> None:
    """Copy a scratch entry to T2 immediately."""
    from nexus.mcp_infra import t2_index_write  # noqa: PLC0415 — deliberate function-scoped import (defer heavy/optional dep, avoid circular import)

    t1 = _t1()
    try:
        # RDR-128 P3 (nexus-sbxbe.3) heritage: this used to route through
        # the T2 daemon's T2Client. The daemon died in RDR-158 P4;
        # t2_index_write now yields a service-backed T2Database and
        # T1Database.promote calls ``t2.put(...)`` on it directly.
        report = t2_index_write(
            lambda t2: t1.promote(entry_id, project=project, title=title, t2=t2)
        )
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Promoted {entry_id} -> {project}/{title} (action={report.action})")



@scratch.command("delete")
@click.argument("entry_id", metavar="ID")
@_clean_service_errors
def delete_cmd(entry_id: str) -> None:
    """Delete a scratch entry by ID prefix (as shown by 'nx scratch list')."""
    t1 = _t1()
    entries = t1.list_entries()
    matches = [e["id"] for e in entries if e["id"].startswith(entry_id)]
    # Exact match takes priority over prefix matches
    exact = [m for m in matches if m == entry_id]
    if exact:
        matches = exact
    if not matches:
        raise click.ClickException(f"scratch entry {entry_id!r} not found")
    if len(matches) > 1:
        raise click.ClickException(
            f"ambiguous ID prefix {entry_id!r} — {len(matches)} entries match; be more specific"
        )
    if not t1.delete(matches[0]):
        raise click.ClickException(f"scratch entry {entry_id!r} not found")
    click.echo(f"Deleted: {entry_id}")

@scratch.command("clear")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt")
@_clean_service_errors
def clear_cmd(yes: bool) -> None:
    """Remove all T1 scratch entries for the current session.

    T1 is the multi-agent shared bus — an
    unconfirmed clear destroys every sibling agent's findings, including
    entries flagged for SessionEnd flush to T2. Guarded like every other
    destructive verb (``store delete``, ``memory delete``, the catalog ``gc``
    family): a preview naming the count (and how many are flagged) then
    ``click.confirm(..., abort=True)``, skippable with ``--yes``/``-y``.
    """
    if _identity_scope():
        raise click.UsageError("clear closes a session's scope, and the engine never closes the identity scope, so it would "
                               "report success and delete nothing; delete identity scratch entries one by one with "
                               "`nx scratch --scope identity delete ID`")
    t1 = _t1()
    if not yes:
        entries = t1.list_entries()
        count = len(entries)
        if count == 0:
            click.echo("No scratch entries.")
            return
        flagged = sum(1 for e in entries if e.get("flagged"))
        n = "entry" if count == 1 else "entries"
        preview = f"Found {count} {n} in this session"
        if flagged:
            preview += f" ({flagged} flagged for T2 flush)"
        click.echo(preview + ".")
        click.confirm("Clear all scratch entries?", abort=True)
    count = t1.clear()
    click.echo(f"Cleared {count} {'entry' if count == 1 else 'entries'}.")
