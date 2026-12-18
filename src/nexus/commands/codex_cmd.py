# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx codex``: the Codex side of setup (RDR-268, nexus-hxa24)."""
from __future__ import annotations

import sys
from pathlib import Path
from uuid import UUID

import click

from nexus import codex_agents, codex_review, codex_servers

_HOME = click.option("--home", type=click.Path(file_okay=False, path_type=Path), default=None,
                     help="Codex home (default: $CODEX_HOME, else ~/.codex).")


@click.group("codex")
def codex_group() -> None:
    """Set up Nexus for the Codex CLI and app."""


@codex_group.command("wake")
@click.option("--thread", required=True, type=click.UUID, help="Exact local Desktop thread UUID.")
@click.option("--identity", required=True, help="Bound mailbox identity from tuple_subscriptions, e.g. i123.")
@click.option("--once", is_flag=True, help="Stop after one accepted queue submission.")
@click.option("--idle-only", is_flag=True, help="Required for continuous watching. Read local session log events and defer while busy or unknown.")
@click.option("--catch-up", is_flag=True, help="Include pending mail at startup. Requires --idle-only. Can start paid turns.")
@click.option("--timeout", type=click.IntRange(min=1), help="Stop watching after this many seconds.")
@click.option("--check", is_flag=True, help="Check the installed hooks and the live thread without watching or queueing.")
def wake_cmd(thread: UUID, identity: str, once: bool, timeout: int | None, check: bool, idle_only: bool, catch_up: bool) -> None:
    """Watch new mail in the foreground. A wake can start a paid turn and appears as user input."""
    from nexus import codex_wake  # noqa: PLC0415
    from nexus.identity.board import is_identity_id  # noqa: PLC0415

    if not is_identity_id(identity):
        raise click.BadParameter("Use the identity after mailbox/ in tuple_subscriptions.", param_hint="--identity")
    if catch_up and (not idle_only or check):
        raise click.UsageError("--catch-up requires --idle-only and cannot be combined with --check.")
    if check and (once or timeout is not None):
        raise click.UsageError("--check cannot be combined with --once or --timeout.")
    if not (check or once or idle_only):
        raise click.UsageError(
            "Continuous watching requires --idle-only to prevent queued notices while Desktop is busy. "
            "This reads the target thread's local session log. Use --once for a single signal without log access."
        )
    try:
        if check:
            click.echo(codex_wake.watcher_status(str(thread)))
            target = codex_wake.check(str(thread), identity)
            if idle_only:
                from nexus.codex_doctor import codex_home  # noqa: PLC0415

                state = codex_wake.idle_probe(codex_home().resolve(), str(thread))()
                click.echo("Desktop turn state: idle." if state is not None else "Desktop turn state: busy or unknown.")
            click.echo(f"Mailbox {target.identity}, generation {target.generation}, thread {target.thread}: the SessionStart hook "
                       "ran for this thread from the installed plugin and nx, and the live binding matches. This does not show "
                       "the model follows the procedure: confirm with a one-shot watcher test.")
            return
        sent = codex_wake.run(str(thread), identity, once=once, timeout=timeout, emit=click.echo, idle_only=idle_only, catch_up=catch_up)
    except codex_wake.WakeError as exc:
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 -- never echo credentials or a subprocess command
        raise click.ClickException(f"Wake stopped ({type(exc).__name__}). Check the thread before retrying.") from exc
    if not sent:
        raise click.ClickException("Timed out without queueing a wake.")


def _say_agents(result: codex_agents.AgentsResult, *, remove: bool) -> None:
    where = result.directory
    if result.status == "removed":
        click.echo(f"Removed {len(result.removed)} agent profiles from {where}")
    elif result.status == "would-write":
        click.echo(f"Would {'remove' if remove else 'write'} {len(result.removed if remove else result.written)} agent "
                   f"profiles {'from' if remove else 'to'} {where}"
                   + (f" and remove {len(result.removed)} dropped ones" if result.written and result.removed else ""))
    elif result.status == "written":
        click.echo(f"Wrote {len(result.written)} agent profiles to {where}"
                   + (f" and removed {len(result.removed)} dropped ones" if result.removed else ""))
    elif result.status == "unchanged":
        click.echo(f"Already up to date: {where} (agent profiles)")
    for note in result.notes:
        click.echo(f"Note: {note}")


@codex_group.command("install-servers")
@_HOME
@click.option("--dry-run", is_flag=True, help="Say what would change and write nothing.")
@click.option("--remove", is_flag=True, help="Take the Nexus block out of config.toml and the agent profiles out of agents/.")
@click.option("--no-agents", is_flag=True, help="Leave the agent profiles alone (see nx codex install-agents).")
def install_servers_cmd(home: Path | None, dry_run: bool, remove: bool, no_agents: bool) -> None:
    """Write the Nexus MCP servers and agent profiles into Codex's user config.

    Adds [mcp_servers.nexus] and nexus-catalog (and serena when the sn plugin is
    enabled) between two marker lines in config.toml. Same names as the plugin's
    servers, so they replace it and escape Codex's 64,000-byte tool budget; nexus gets a
    600 s tool timeout. Nothing outside the markers changes, the file is backed up first, and
    a file that does not parse is refused. Run it again after nx upgrade changes the install
    paths (nx upgrade does that for you once the block exists).

    Also copies the plugin's agent profiles (the two reviewers and the rest)
    into $CODEX_HOME/agents, because a Codex plugin cannot ship agents.
    A profile file carries a marker line; a file of yours without it is never
    touched. --no-agents skips them.
    """
    try:
        result = codex_servers.sync_servers(home, dry_run=dry_run, remove=remove)
        profiles = None if no_agents else codex_agents.sync_agents(home, dry_run=dry_run, remove=remove)
    except codex_servers.CodexConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    verb = {"written": "Wrote", "unchanged": "Already up to date:", "would-write": "Would write",
            "removed": "Removed the Nexus servers from"}[result.status]
    click.echo(f"{verb} {result.path}" + (f" ({', '.join(result.servers)})" if result.servers and not remove else ""))
    if result.backup:
        click.echo(f"Previous file kept as {result.backup}")
    for note in result.notes:
        click.echo(f"Note: {note}")
    if profiles is not None:
        _say_agents(profiles, remove=remove)
    if not remove and not dry_run:
        from nexus.codex_doctor import review_notice  # noqa: PLC0415

        if review := review_notice(result.path.parent):
            click.echo(review)
    if result.status in {"written", "would-write"} or (profiles is not None and profiles.status in {"written", "would-write"}):
        click.echo("Start a new Codex session to load them.")


@codex_group.command("install-agents")
@_HOME
@click.option("--project", type=click.Path(file_okay=False, exists=True, path_type=Path), default=None,
              help="Install into <project>/.codex/agents instead of the Codex home's agents directory.")
@click.option("--dry-run", is_flag=True, help="Say what would change and write nothing.")
@click.option("--remove", is_flag=True, help="Take the managed profiles out.")
def install_agents_cmd(home: Path | None, project: Path | None, dry_run: bool, remove: bool) -> None:
    """Install the Nexus agent profiles into Codex's agents directory.

    Copies the conexus plugin's cached agent profiles (the code reviewer, the
    critic, the developer and the rest, each named nexus-<role>) to $CODEX_HOME/agents,
    or to <project>/.codex/agents with --project (Codex reads a project's agents
    only when it trusts the project). The plugin must be enabled. Each file
    starts with a marker line; a file of yours without it is never overwritten,
    pruned or removed. A second run with nothing changed writes nothing.
    """
    try:
        result = codex_agents.sync_agents(home, project=project, dry_run=dry_run, remove=remove)
    except codex_servers.CodexConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if result.status == "none":
        raise click.ClickException(" ".join(result.notes))
    _say_agents(result, remove=remove)
    if result.status == "written":
        click.echo("Start a new Codex session to load them."
                   + (" Codex reads a project's .codex/agents only when it trusts the project." if project else ""))


@codex_group.command("review-brief")
@click.option("--role", type=click.Choice(codex_review.ROLES), required=True, help="The reviewer to brief.")
@click.option("--task", required=True, help="The active task, in a sentence or two.")
@click.option("--ship-when", "ship_when", required=True, help="The acceptance condition.")
@click.option("--worktree", required=True, type=click.Path(file_okay=False, exists=True, path_type=Path),
              help="The work tree under review. Required: the current directory is the parent's own and may be another checkout.")
@click.option("--pin", "pins", multiple=True, help="An uncommitted file, relative to the work tree, to pin by SHA-256 (repeatable). A tracked file deleted in the work tree "
                   "is pinned as DELETED.")
@click.option("--committed-only", is_flag=True,
              help="Review the committed tree alone: uncommitted changes in the work tree are not part of the target.")
def review_brief_cmd(role: str, task: str, ship_when: str, worktree: Path, pins: tuple[str, ...], committed_only: bool) -> None:
    """Print the brief for one named reviewer, for the parent's spawn_agent message.

    The brief names the task, the physical worktree, the full revision and the SHA-256
    of each pinned uncommitted file, and gives the reviewer the nx codex review-check
    command to run before it reads code. A changed or untracked file that is not pinned
    is refused (pin it, or pass --committed-only). Dispatch with fork_turns set to none.
    """
    try:
        target = codex_review.make_target(worktree, list(pins), committed_only=committed_only)
        click.echo(codex_review.build_brief(role, task=task, target=target, ship_when=ship_when), nl=False)
    except codex_review.ReviewError as exc:
        raise click.ClickException(str(exc)) from exc


@codex_group.command("review-check")
@click.option("--worktree", required=True, help="The physical worktree path the brief names.")
@click.option("--head", "revision", required=True, help="The full revision the brief names.")
@click.option("--pin", "pins", multiple=True, help="PATH=SHA256 of a pinned uncommitted file (repeatable).")
@click.option("--committed-only", is_flag=True, help="The brief reviews the committed tree alone: ignore uncommitted changes.")
def review_check_cmd(worktree: str, revision: str, pins: tuple[str, ...], committed_only: bool) -> None:
    """Check, from the current directory, that this is the target the brief names.

    Prints TARGET_OK and exits 0 only when the work tree's physical path, its full
    HEAD and every pinned file's name and SHA-256 equal the brief's, compared whole,
    and no changed or untracked file is left unpinned (unless --committed-only).
    Anything else prints TARGET_MISMATCH with each difference and exits 1.
    """
    pinned = tuple(tuple(item.rsplit("=", 1)) for item in pins if "=" in item)
    if len(pinned) != len(pins):
        raise click.UsageError("--pin takes PATH=SHA256")
    expected = codex_review.Target(worktree, revision, pinned, committed_only)  # type: ignore[arg-type]
    try:
        seen = codex_review.observe(Path.cwd(), [name for name, _ in pinned])
    except codex_review.ReviewError as exc:
        click.echo(f"{codex_review.MISMATCH} worktree: {exc}")
        raise SystemExit(1) from exc
    problems = codex_review.check_target(expected, seen)
    if problems:
        click.echo(f"{codex_review.MISMATCH} {problems[0]}")
        for line in problems[1:]:
            click.echo(f"  {line}")
        raise SystemExit(1)
    click.echo(f"{codex_review.OK} worktree={seen.worktree} head={seen.revision} pins={len(pinned)}")


@codex_group.command("review-collect")
@click.option("--state", default=None, type=click.Path(dir_okay=False, path_type=Path),
              help="Keep the collector in this JSON file between calls (put it outside the reviewed work tree). Without it the "
                   "command is stateless: every message arrives on standard input in one call.")
@click.option("--revision", required=True,
              help="The full revision the briefs name (the `head=` of the line review-check printed). A verdict counts as checked "
                   "only if it carries `TARGET_OK worktree=<path> head=<this revision> pins=<n>` exactly, at the start of a line.")
@click.option("--child", "children", multiple=True, help="A dispatched child's task name (repeat; needed on the first call).")
@click.option("--sent", "sent", multiple=True,
              help="Without --state: a child whose message is on standard input (repeat; none on a first call with nothing yet). "
                   "The headers in the input must be exactly these children's.")
@click.option("--record", default=None, help="With --state: the child whose final message is on standard input.")
@click.option("--failed", default=None, help="With --state: a child that closed or errored with no verdict.")
def review_collect_cmd(state: Path | None, revision: str, children: tuple[str, ...], sent: tuple[str, ...], record: str | None,
                       failed: str | None) -> None:
    """Say what the parent does next, given the reviewers' final messages.

    The first word printed is the instruction: HOLD (a child printed TARGET_MISMATCH, or its
    message lacks the exact `TARGET_OK worktree=<path> head=<--revision> pins=<n>` line that
    review-check prints for that revision, so its check never finished or ran against another
    target: triage nothing; fix the target or rerun the check, and dispatch a new reviewer
    for that child only), FAILED (a child ended with no
    verdict, or its message has no '## Verdict' block), WAIT (call wait_agent again for
    the children named) or DONE (every verdict is in; they follow). Exit status 0 is
    DONE and 1 is anything else.

    Stateless form (no --state; works in a read-only parent): name every child with
    --child, name each child whose message you pipe in with --sent, and put all the
    messages received so far on standard input, each after a header line
    '=== verdict <child> ===' (or '=== failed <child> ===' for a child that ended with no
    verdict). The headers must be exactly the --sent children: a line in a message that
    looks like a header for another child is refused, not believed. Call it again with
    the messages then known; nothing is written.

    The collector trusts its children's output: a child that knows the revision can print
    the check line without running the check, so --revision closes a stale or wrong-target
    check and is advisory beyond that.
    """
    if not codex_review.REVISION_RE.fullmatch(revision):
        raise click.UsageError(f"--revision must be the full 40- or 64-digit lowercase hex revision the brief names, not {revision!r}")
    try:
        if state is not None and sent:
            raise click.UsageError("--sent is for the stateless form; with --state, name the child with --record or --failed")
        if state is None:
            if record is not None or failed is not None:
                raise click.UsageError("--record and --failed need --state; without it, send '=== verdict <child> ===' headers on standard input")
            if len(set(sent)) != len(sent):
                raise click.UsageError("--sent names a child twice")
            if not children:
                raise click.UsageError("name every dispatched child with --child")
            collector = codex_review.Collector(list(children), revision)
            verdicts, dead = codex_review.parse_messages(sys.stdin.read())
            codex_review.require_sent(sent, [*verdicts, *dead])
            for child, text in verdicts.items():
                collector.record(child, text)
            for child in dead:
                collector.fail(child)
        else:
            collector = _load_or_start(state, children, revision)
            if record is not None:
                collector.record(record, sys.stdin.read())
            if failed is not None:
                collector.fail(failed)
            _save(state, collector)
        kind, detail = collector.next_step()
    except codex_review.ReviewError as exc:
        raise click.ClickException(str(exc)) from exc
    if kind == "done":
        click.echo("DONE")
        for child, verdict in detail.items():  # type: ignore[union-attr]
            first = next((line.strip() for line in verdict.splitlines() if line.strip() and not collector.is_check_line(line)), "(empty)")
            click.echo(f"{child}: {first[:160]}")
        return
    click.echo(f"{kind.upper()} {' '.join(detail)}")  # type: ignore[arg-type]
    if unchecked := collector.unchecked():
        click.echo(f"{' '.join(unchecked)}: unchecked. The final message has no {codex_review.MISMATCH} line and no line "
                   f"`{codex_review.OK} worktree=<path> head={revision} pins=<n>`, exactly as `nx codex review-check` prints it for this "
                   f"revision, so its check never finished or ran against another target, and the review is not a clean pass. "
                   f"That child has ended and a second verdict from it is refused: dispatch a new reviewer (a new task name) for "
                   f"this child only ({' '.join(unchecked)}), with the brief unchanged, and resend the sibling's verdict as it stands. Then call "
                   f"review-collect again naming the new reviewer in --child (and --sent) in place of the ended one: keeping the ended "
                   f"child in the roster holds on it for good. With --state, start a new state file, because the old one tracks the old "
                   f"roster and refuses another.")
    raise SystemExit(1)


def _load_or_start(state: Path, children: tuple[str, ...], revision: str) -> codex_review.Collector:
    if state.exists():
        collector = codex_review.Collector.load(state.read_text(encoding="utf-8"))
        if collector.revision != revision:
            raise click.UsageError(f"{state} already tracks revision {collector.revision}, not {revision}")
        if children and sorted(children) != sorted(collector.children):
            raise click.UsageError(f"{state} already tracks {', '.join(collector.children)}")
        return collector
    if not children:
        raise click.UsageError("the first call needs the --child options")
    return codex_review.Collector(list(children), revision)


def _save(state: Path, collector: codex_review.Collector) -> None:
    scratch = state.with_name(state.name + ".tmp")
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        if codex_review.inside_work_tree(state.parent):
            click.echo(f"Note: {state} is inside a git work tree; a reviewer's check reports it as an uncommitted change "
                       f"unless it is ignored. Keep the state file outside the reviewed work tree.", err=True)
        scratch.write_text(collector.dump(), encoding="utf-8")
        scratch.replace(state)
    except OSError as exc:
        raise click.ClickException(f"cannot write the state file {state}: {exc.strerror or exc} (use a path your sandbox lets you write, "
                                   f"or call without --state and send every message on standard input)") from exc
