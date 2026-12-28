# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx ci``: CI wakes read from the CI board (nexus-1d6pz.11.4)."""
from __future__ import annotations

import math
import re
import time
import uuid
from typing import Any, NoReturn

import click

from nexus import ci_ack, ci_base, ci_reds, ci_wait

_SHA = re.compile(r"[0-9a-fA-F]{7,40}")
_GH_REPO = re.compile(r"[\w.-]+/[\w.-]+")
#: A board topic's owner post: the base topic, ``--``, ``owner`` (RDR-252).
_OWNER_TOPIC = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*--owner")
#: Rows of the owner subspace one ``nx ci ack`` reads, newest first: far more than one red writes.
_ACK_READ_ROWS = 300
#: The longest note a disclaim carries: one line a threads entry or a terminal shows whole.
_NOTE_MAX = 200
#: The clock the unknown-subspace fallback measures the board wait with (a seam for tests).
_now = time.monotonic
#: The sleep between GitHub reads under --latest-attempt (a seam for tests).
_sleep = time.sleep


def _store():
    from nexus.db.t2.http_tuple_store import HttpTupleStore  # noqa: PLC0415 — deferred: CLI startup cost
    return HttpTupleStore()


def _groups_client():
    """The engine client ``record-push --join-group`` joins through, on a short timeout (a seam for tests)."""
    from nexus import ci_push_join  # noqa: PLC0415 — deferred: CLI startup cost
    from nexus.groups import GroupsClient  # noqa: PLC0415 — deferred: CLI startup cost
    return GroupsClient.from_config(timeout=ci_push_join.CLIENT_TIMEOUT_S)


@click.group(name="ci")
def ci_group() -> None:
    """CI results for a branch: from the CI board where the branch has a topic, otherwise from GitHub's check-runs."""


@ci_group.command(name="wait")
@click.argument("sha")
@click.option("--timeout", "timeout_min", type=click.FloatRange(min=0, max=24 * 60), default=60.0,
              show_default=True, help="Minutes to wait for the sha's --done row, or, in GitHub-only mode, for its "
                   "check-runs to complete (at most a day).")
@click.option("--fresh", is_flag=True,
              help="Count only a row that arrives after the wait starts: for a wait on a rerun, "
                   "while the earlier attempt's row is still on the topic. Ignored in GitHub-only mode.")
@click.option("--latest-attempt", is_flag=True,
              help="Follow a re-run: accept the sha's row only when GitHub shows no newer attempt of any run in "
                   "it, and otherwise wait for the newer attempt's row (GitHub read at most once a minute). A "
                   "green row GitHub could never confirm exits 4. Cannot be combined with --fresh (exit 5). "
                   "Ignored in GitHub-only mode, which reads the latest attempts already.")
@click.option("--repo", default=None,
              help="Repository part of the board topic [default: the repository name of the origin remote; "
                   "the wait refuses when there is none, and when this checkout does not hold SHA].")
@click.option("--branch", default=None,
              help="Branch part of the board topic. Only the branches the board tracks have one; any other branch "
                   "(a release or feature branch) is waited on through GitHub's check-runs, not the board. "
                   "[default: develop when refs/remotes/origin/develop exists, else the branch "
                   "refs/remotes/origin/HEAD points at; the wait refuses when there is neither.]")
@click.option("--gh-repo", default=None,
              help="owner/name for the GitHub reads (a row with no conclusions, a row capped by the "
                   "board's size limit, the one read at the deadline, and every read in GitHub-only mode) "
                   "[default: the origin remote's owner/name, when --repo is its repository; otherwise required].")
@click.option("--park-s", type=click.IntRange(1, ci_wait.PARK_CAP_S), default=ci_wait.PARK_CAP_S,
              hidden=True, help="Seconds per park (tests).")
def ci_wait_cmd(
    sha: str, timeout_min: float, fresh: bool, latest_attempt: bool, repo: str | None, branch: str | None, gh_repo: str | None,
    park_s: int,
) -> None:
    """Wait for SHA's CI runs to complete and print one line with the result.

    Parks on board/ci/<repo>-<branch>--done until the row for SHA (a full sha
    or a prefix of at least 7 hex digits) is there; a row already on the topic
    counts unless --fresh, and when a rerun gave the sha more than one row,
    the newest is used. --latest-attempt follows a re-run instead: a row counts
    only when GitHub's push runs show no newer attempt of any run in it, and
    the wait goes on for the newer attempt's row (GitHub read at most once a
    minute). Meant to run as a background command, so its exit
    wakes the session that pushed. The board wake is best effort, so at the
    deadline a full SHA is looked up on GitHub once: finished runs are
    reported as usual, unfinished ones as a timeout. A row the board capped
    at its size limit is completed from the same GitHub listing, once.

    Exit 0 when every run succeeded (neutral and skipped count), 1 on any
    failure (failure, timed_out, startup_failure, action_required), 3 when
    runs were cancelled or stale and none failed, 2 on timeout, 4 when a
    conclusion could not be read, the board's outcome disagrees with the
    conclusions, or the row lists fewer runs than its count (the board's
    size cap) and GitHub's runs for the sha are not exactly the missing ones,
    and 5 when the wait could not run (a bad SHA, a SHA this checkout does not
    hold while --repo or --gh-repo would come from its origin, a SHA GitHub's
    repository answers 404 or 422 for (board mode), no tuple store, a refused
    board read, or the board unreachable until the deadline).
    Click's own usage errors (a missing SHA, --timeout out of range) exit 2.

    GitHub-only mode: the board has topics for the branches it tracks only. For any
    other --branch (a release or feature branch), or when the engine refuses
    the topic as unknown, the board is skipped and the wait reads SHA's
    check-runs from GitHub (all events, so a pull_request's CI counts), never
    sooner than 60 seconds after the previous read, until every check-run has
    completed or --timeout passes. A finished set that includes a failure is
    reported at once; any other is reported only when two consecutive reads
    (60 s apart) list the same completed check-runs, so a workflow that
    registers within one read interval is not missed. The timeout counts from the start of the
    command, a board wait that fell back included. The result line says
    "GitHub only: the board was not used". Exit codes are the same: 0 all
    passed, 1 any failed, 3 cancelled and none failed, 4 a conclusion this
    table does not know, 2 timeout (check-runs still running or unconfirmed,
    or none yet). Exit 5 when GitHub cannot be read: at once for gh missing,
    HTTP 401, 404 or 422 or a login prompt, after 3 consecutive failed reads
    with the same error, or at the deadline when no read ever worked; the
    line names the last error. --fresh has no meaning without the board and is
    ignored; SHA may be a prefix, which GitHub resolves; --gh-repo must be
    OWNER/NAME (anything else exits 5).
    """
    if fresh and latest_attempt:
        # Exit 5 (unusable), not click's 2, which this command uses for a timeout.
        click.echo(f"{sha} unusable: --fresh and --latest-attempt cannot be combined (--latest-attempt skips a "
                   f"replaced attempt's row once GitHub lists the re-run)")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    if not math.isfinite(timeout_min):
        click.echo(f"{sha} unusable: --timeout must be a number of minutes")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    if not _SHA.fullmatch(sha):
        click.echo(f"{sha} unusable: give a commit sha, 7 to 40 hex digits")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    sha = sha.lower()
    # No default repo and no default owner: the origin remote names both, and when it cannot the flag is named.
    origin = _slug_from_origin(_origin_url())
    # The origin speaks for the sha only when this checkout holds it: run from another repository, the wait parked an
    # hour on a board topic and a GitHub repository that could never list the sha (halcyon, 2026-12-16). The check runs
    # only where the origin would choose: the board's repo when --repo is absent and the wait may use the board (a
    # GitHub-only wait reads no board), and every wait with no --gh-repo. A --repo the user names is taken as named.
    board_repo_from_origin = repo is None and (branch is None or branch in ci_wait.BOARD_BRANCHES)
    if (board_repo_from_origin or (repo is None and gh_repo is None)) and not _has_commit(sha):
        click.echo(f"{sha[:12]} unusable: {sha} is not a commit in this checkout (or is an ambiguous prefix), so its "
                   "origin remote does not say which repository the sha is in; run from a checkout of that repository "
                   "(fetch first), or give --repo NAME --gh-repo OWNER/NAME")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    if repo is None:
        if origin is None:
            click.echo(f"{sha[:12]} unusable: cannot tell which repo's board to wait on: no origin remote with a repo "
                       "name here; give --repo")
            raise SystemExit(ci_wait.EXIT_UNUSABLE)
        repo = origin[1]
    repo = repo.lower()   # the adapter writes the board topic with the repo name lower-cased, however it was named here
    if gh_repo is not None:
        gh = gh_repo
    elif origin is not None and origin[1].lower() == repo.lower():
        gh = f"{origin[0]}/{origin[1]}"
    else:
        click.echo(f"{sha[:12]} unusable: cannot tell the GitHub owner of {repo}: it is not the origin remote's "
                   "repository; give --gh-repo OWNER/NAME")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    if not _GH_REPO.fullmatch(gh) or any(set(part) <= {"."} for part in gh.split("/")):
        click.echo(f"{sha[:12]} unusable: the GitHub repository must be OWNER/NAME, got {gh!r}")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    if branch is None:
        # No default branch either: develop when origin has one, else the branch origin's HEAD names, else the flag is named.
        branch = _default_branch()
        if branch is None:
            click.echo(f"{sha[:12]} unusable: cannot tell which branch to wait on: no refs/remotes/origin/develop and no "
                       "refs/remotes/origin/HEAD here; give --branch")
            raise SystemExit(ci_wait.EXIT_UNUSABLE)
    from nexus.identity.work import Label  # noqa: PLC0415 — deferred: CLI startup cost

    # RDR-253 Step 6 part 1: the wait is background work the session owns, so a checkpoint and the restart report list
    # it by identity (kind wait, ref ci:<branch>@<sha>). A label only: written best effort with a short timeout and
    # ended in the finally below, so it never fails or delays the result. A TERM or HUP ends the row too.
    label = Label("wait", f"ci:{branch}@{sha}")
    label.start()
    try:
        try:
            label.arm_sigterm()
        except Exception:  # noqa: BLE001 — a label never fails the wait it labels (the row still ends in the finally)
            pass
        _wait_for_ci(sha, timeout_min, fresh, latest_attempt, repo, branch, gh, park_s)
    finally:
        label.finish()


def _wait_for_ci(sha: str, timeout_min: float, fresh: bool, latest_attempt: bool, repo: str, branch: str, gh: str,
                 park_s: int) -> NoReturn:
    """The wait itself, after ``nx ci wait`` has checked its arguments: always ends in ``SystemExit``."""
    if branch not in ci_wait.BOARD_BRANCHES:
        _github_only(sha, gh, branch, timeout_min * 60)
    if _gh_commit_absent(gh, sha):
        # The precise check behind the local one: a sha GitHub's repository does not have (a commit never pushed, a
        # fork's origin) gets no CI row on this board, so parking on it could only end at the deadline.
        click.echo(f"{sha[:12]} unusable: GitHub's {gh} has no commit {sha}, so no CI runs for it will reach "
                   f"board/ci/{repo}-{branch}; push it first, or run from a checkout of the sha's repository, or give "
                   "--repo NAME --gh-repo OWNER/NAME")
        raise SystemExit(ci_wait.EXIT_UNUSABLE)
    subspace = ci_wait.done_subspace(repo, branch)
    try:
        store = _store()
    except Exception as exc:  # noqa: BLE001 — no store, no wait: say so, never exit 1 ("a run failed")
        click.echo(f"{sha[:12]} unusable: no tuple store: {type(exc).__name__}: {exc}")
        raise SystemExit(ci_wait.EXIT_UNUSABLE) from None
    started = _now()
    latest: ci_wait.LatestAttempt | None = None
    try:
        if latest_attempt:
            latest = ci_wait.wait_latest_attempt(
                store, subspace, sha, gh, branch, timeout_s=timeout_min * 60, park_s=park_s, clock=_now,
                sleep=_sleep,
            )
            row = latest.row
        else:
            row = ci_wait.find_done_row(
                store, subspace, sha, timeout_s=timeout_min * 60, fresh=fresh, park_s=park_s,
            )
    except ci_wait.BoardSubspaceUnknownError:
        _github_only(sha, gh, branch, max(0.0, timeout_min * 60 - (_now() - started)))
    except ci_wait.BoardUnreadableError as exc:
        click.echo(f"{sha[:12]} unusable: {subspace} could not be read: {exc}")
        raise SystemExit(ci_wait.EXIT_UNUSABLE) from None
    if row is None and latest is not None and latest.stale is not None:
        line, code = _latest_without_row(latest, gh, branch, subspace, timeout_min)
        click.echo(line)
        raise SystemExit(code)
    if row is None:
        if fresh:
            # GitHub cannot tell a rerun that has not started from the earlier
            # attempt it would replace, so a --fresh wait never reads it.
            click.echo(f"{sha[:12]} timeout: no new row on {subspace} after {timeout_min:g} min (--fresh)")
            raise SystemExit(ci_wait.EXIT_TIMEOUT)
        line, code = _at_deadline(sha, gh, branch, subspace, timeout_min)
        click.echo(line)
        raise SystemExit(code)
    line, code = ci_wait.summarize(ci_wait.complete_runs(ci_wait.fill_conclusions(row, gh), gh, branch))
    if latest is not None and latest.unchecked:
        # GitHub was never readable, so a newer attempt cannot be ruled out: never report this row green.
        line += " (latest attempt not checked: GitHub could not be read"
        line += "; not reported as success)" if code == ci_wait.EXIT_SUCCESS else ")"
        code = ci_wait.EXIT_UNKNOWN if code == ci_wait.EXIT_SUCCESS else code
    click.echo(line)
    raise SystemExit(code)


def _latest_without_row(latest: ci_wait.LatestAttempt, gh_repo: str, branch: str, subspace: str,
                        timeout_min: float) -> tuple[str, int]:
    """--latest-attempt with only a replaced attempt's row: report the latest attempts from the last
    GitHub listing when they have finished (the newer row was dropped), else a timeout. The full sha
    is the row's, so a prefix given on the command line works here too."""
    stale = latest.stale
    assert stale is not None
    runs = latest.listed
    if runs is None or not latest.settled:
        # Not settled: the last listing may be older than reads that failed since, so it never decides a
        # result. A fresh deadline read does, as without the flag (unreadable or unfinished: a timeout).
        line, code = _at_deadline(stale.sha, gh_repo, branch, subspace, timeout_min)
        return line.replace(f"no row on {subspace}", f"only a replaced attempt's row on {subspace}", 1), code
    line, code = ci_wait.summarize(
        ci_wait.DoneRow("", stale.sha, tuple(runs), f"https://github.com/{gh_repo}/commit/{stale.sha}"),
    )
    return f"{line} (no board row for the latest attempt: read from GitHub)", code


def _github_only(sha: str, gh_repo: str, branch: str, timeout_s: float) -> NoReturn:
    """Wait on GitHub's check-runs alone, print the one line and exit."""
    line, code = ci_wait.wait_on_github(gh_repo, sha, branch, timeout_s=timeout_s)
    click.echo(line)
    raise SystemExit(code)


def _at_deadline(sha: str, gh_repo: str, branch: str, subspace: str, timeout_min: float) -> tuple[str, int]:
    """No row by the deadline: one GitHub read of the sha's push runs tells a
    dropped board wake (every run finished) from CI still running."""
    head = f"{sha[:12]} timeout: no row on {subspace} after {timeout_min:g} min"
    if len(sha) != 40:
        return f"{head}; give the full sha to check GitHub at the deadline", ci_wait.EXIT_TIMEOUT
    runs = ci_wait.gh_push_runs(gh_repo, sha, branch)
    if runs is None:
        return f"{head}; GitHub could not be read", ci_wait.EXIT_TIMEOUT
    if not runs:
        return f"{head}; GitHub lists no push runs for it", ci_wait.EXIT_TIMEOUT
    unfinished = [r for r in runs if r.conclusion is None]
    if unfinished:
        return f"{head}; {len(unfinished)} of {len(runs)} runs still running", ci_wait.EXIT_TIMEOUT
    line, code = ci_wait.summarize(
        ci_wait.DoneRow("", sha, tuple(runs), f"https://github.com/{gh_repo}/commit/{sha}"),
    )
    return f"{line} (no board row: the wake was dropped; read from GitHub)", code


def _current_red(store: Any, subspace: str, topic: str) -> ci_reds.Episode | None:
    """The red open on *subspace*: the last red the rows split into (:func:`nexus.ci_reds.split`, the split
    ``nx group ack-times`` uses), unless a clear row ended it. A red the newest owner row's ``episode_at`` replaced is
    not open even with no clear row between."""
    rows = store.rd(subspace, {"topic": topic}, n=_ACK_READ_ROWS, order="desc")
    reds, _ = ci_reds.split(list(rows))
    return reds[-1] if reds and reds[-1].cleared is None else None


def _origin_url(cwd: Any = None) -> str:
    """The URL of the ``origin`` remote of the repository *cwd* (default: the current directory) is in, or "" when there
    is none, no git, or no repository. A seam: a test replaces it. Read by :mod:`nexus.ci_base`, which every ``nx ci``
    command shares."""
    return ci_base.remote_url("origin", cwd=cwd)


def _gh_commit_absent(gh_repo: str, sha: str) -> bool:
    """Whether GitHub's *gh_repo* answers that it has no commit *sha* (:func:`nexus.ci_wait.gh_commit_absent`). A seam:
    a test replaces it."""
    return ci_wait.gh_commit_absent(gh_repo, sha)


def _has_commit(sha: str) -> bool:
    """Whether *sha* (full or a prefix) names a commit in the repository the current directory is in. A seam: a test
    replaces it."""
    return ci_base.has_commit(sha)


def _slug_from_origin(url: str) -> tuple[str, str] | None:
    """The ``(owner, repo)`` an origin URL ends in, as written (:func:`nexus.ci_base.slug_from_url`, the one parser)."""
    return ci_base.slug_from_url(url)


def _repo_from_origin(url: str) -> str | None:
    """The repository name an origin URL ends in, as the board names it: lower-cased, as the CI adapter writes the topic
    (:func:`nexus.ci_base.repo_from_url`). The repo part of ``nx ci wait --repo`` and the board of ``nx ci ack``."""
    return ci_base.repo_from_url(url)


def _default_branch() -> str | None:
    """The branch ``nx ci wait`` waits on when it is not given (:func:`nexus.ci_base.default_branch`). A seam: a test
    replaces it."""
    return ci_base.default_branch("origin")


def _board_of_origin(store: Any, repo: str) -> str:
    """The owner post of *repo*'s one board with a red open: ``<repo>-<branch>--owner`` for each branch the CI adapter
    posts boards for (:data:`nexus.ci_wait.BOARD_BRANCHES`). Refuses when no board or more than one has an open red:
    an ack has no push branch to tell them apart, and a guess could acknowledge the wrong red."""
    bases = [ci_base.join(repo, branch) for branch in sorted(ci_wait.BOARD_BRANCHES)]
    open_bases = [b for b in bases if _current_red(store, f"board/ci/{b}--owner", f"{b}--owner") is not None]
    if len(open_bases) == 1:
        return f"{open_bases[0]}--owner"
    checked = ", ".join(bases)
    if open_bases:
        raise click.ClickException(f"the origin repo {repo} has an open red on more than one board ({', '.join(open_bases)}); "
                                   "name the one with --base")
    raise click.ClickException(f"no open red on a board of the origin repo {repo} ({checked}); if the red is on "
                               "another board, name it with --base")


def _disclaim_fate(latest: dict[str, Any], subspace: str, sha: str) -> str:
    """Where the engine sends a red its owner disclaims, read off the current owner row *latest* (OwnerDecision.handOn):
    an `escalated` row is not handed on at all (the engine ignores the disclaim), so it is refused here; a row already
    handed on once, or a `stamper_error` row, escalates; the first hand-on goes to next up, or escalates with none."""
    reason = latest.get("reason")
    try:
        handoffs = int(latest.get("handoffs") or 0)
    except (TypeError, ValueError):
        handoffs = 0
    if reason == "escalated":
        raise click.ClickException(
            f"the red on {subspace} is already escalated, and a disclaim does not hand an escalated red on (the engine "
            f"ignores it); fix it, or acknowledge it with `nx ci ack {sha}`")
    if handoffs >= 1 or reason == "stamper_error":
        return ("the red has been handed on once already (or the stamper could not evaluate it), so this disclaim "
                "escalates it to the group leader if live, else the first live member, which can be a session that "
                "disclaimed it earlier or the original owner")
    return ("the red goes to next up (the pusher of a later suspect commit, else the leader, else the first live "
            "member in join order, never you), or escalates to the leader if live, else the first live member, when "
            "there is no next up")


@ci_group.command(name="ack")
@click.argument("sha")
@click.option("--base", default=None,
              help="The board base whose red this is: the owner post is board/ci/<BASE>--owner, as in "
                   "<repo>-develop. Without --base or --topic the repo is read from the origin remote and its one "
                   "board with an open red is used; with none or several the command refuses and asks for --base.")
@click.option("--topic", default=None,
              help="The whole owner post, board/ci/<TOPIC>: a base, a double dash and `owner` (the same as --base "
                   "with `--owner` added; give one of the two).")
@click.option("--not-mine", "not_mine", is_flag=True,
              help="Say the red is not yours instead of acknowledging it: post a `disclaim` row for SHA. A disclaim "
                   "from the red's current owner hands the red on at once, as a missed deadline does (engine 0.1.201 "
                   "and later; an older engine only records it), and one from anyone else is ignored. The first "
                   "hand-on goes to next up: the pusher of a later suspect commit (a suspect is a push after the last "
                   "green up to and including the red commit; a fix pushed after the red commit does not count), if that pusher is a live member "
                   "other than the owner; else the leader if live and not the owner; else the first live member in "
                   "join order other than the owner. With none, or on a second disclaim, or for a red the stamper "
                   "could not evaluate (reason stamper_error), it escalates to the leader if live, else the first "
                   "live member, which can be you again. A red that is already escalated is not handed on by a "
                   "disclaim, and the command refuses. A red cannot be addressed to a chosen session; --note is "
                   "never used to route it.")
@click.option("--note", default=None,
              help=f"With --not-mine, a line saying why or who has it (at most {_NOTE_MAX} characters, no control "
                   "characters). Shown by `nx group ack-times`.")
def ci_ack_cmd(sha: str, base: str | None, topic: str | None, not_mine: bool, note: str | None) -> None:
    """Acknowledge an open red on a CI board: post the owner's ack for SHA, signed with this session's identity id.

    With --not-mine the row is a `disclaim` instead: "this red is not mine". The engine (0.1.201 and later; an older one
    only records the row) hands the red on at once when its current owner disclaims, without waiting for the
    acknowledgement deadline. The first hand-on goes to next up: the pusher of a later suspect commit (a suspect is a
    push after the last green up to and including the red commit; a fix pushed after the red commit does not make its
    pusher next up), if that
    pusher is a live member other than the owner; else the leader if live and not the owner; else the first live member
    in join order other than the owner. With no next up, on a second disclaim, on a missed deadline after a hand-on, or for a red the
    stamper could not evaluate (reason stamper_error), the red escalates to the leader if live, else the first live
    member, which can be the session that disclaimed it earlier or the original owner. A red that is already
    escalated is not handed on by a disclaim; the command refuses it. A red cannot be addressed to a chosen session:
    the --note text is shown, never used to route it. It takes the same SHA, the same owner check and the same identity
    as an ack. An ack only says "seen", and a disclaim says "someone else should take it".

    SHA is the red's sha or a prefix of at least 7 hex digits; it is resolved against the tips of the CURRENT red on
    board/ci/<TOPIC>: the shas its owner rows carry, since its first row (a red that a newer one replaced, or a clear row
    ended, is not open). The command refuses a sha that is no such tip, an ambiguous prefix, and a caller who is not the
    red's current owner (an ack from anyone else counts for nobody, so posting one would only look like an ack). The row
    is `kind=ack`, `from=<your identity id>` (never a name), the full sha and a fresh nonce. The engine counts an ack by
    the sender-session stamp the board gives the row, which is this session's. With no identity the command refuses;
    `nx identity show` says whether this session holds one.
    """
    if note is not None and not not_mine:
        raise click.ClickException("--note goes with --not-mine: an ack carries no note")
    if note is not None and (len(note) > _NOTE_MAX or not note.isprintable()):
        raise click.ClickException(f"the note must be a single line of printable characters, at most {_NOTE_MAX} long")
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        raise click.ClickException(f"{sha!r} is not a commit sha: give 7 to 40 hex digits")
    if base is not None and topic is not None:
        raise click.ClickException("give --base or --topic, not both: --topic is the base with `--owner` added")
    if base is not None:
        if base.endswith("--owner") or not _OWNER_TOPIC.fullmatch(f"{base}--owner"):
            raise click.ClickException(f"{base!r} is not a board base: give the bare base, as in <repo>-develop")
        topic = f"{base}--owner"
    if topic is not None and not _OWNER_TOPIC.fullmatch(topic):
        raise click.ClickException(f"{topic!r} is not an owner post: name it <base topic>--owner, as in <repo>-develop--owner")
    if topic is not None:
        topic = topic.lower()   # the adapter writes the topic lower-cased: a board named in upper case is the same board
    repo = None
    if topic is None:
        # No board named: the origin remote names the repo, and never anything else does (no default repo).
        repo = _repo_from_origin(_origin_url())
        if repo is None:
            raise click.ClickException("cannot tell which repo's board this is: no origin remote with a repo name here; "
                                       "name the board with --base <repo>-<branch>, as in --base <repo>-develop")
    try:
        identity = ci_ack.counted_identity()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if not identity:
        raise click.ClickException(ci_ack.no_identity_message())
    try:
        store = _store()
        if topic is None:
            assert repo is not None
            topic = _board_of_origin(store, repo)
        subspace = f"board/ci/{topic}"
        red = _current_red(store, subspace, topic)
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001 -- CLI boundary: one line and exit 1
        raise click.ClickException(f"could not read the board: {type(exc).__name__}: {exc}") from exc
    if red is None:
        raise click.ClickException(f"no open red on {subspace}: nothing to {'disclaim' if not_mine else 'acknowledge'}")
    latest = red.rows[-1][2]
    owner = latest.get("owner")
    what, fate = ("a disclaim", "the engine would ignore it") if not_mine else ("an ack", "counts for nobody")
    if not owner:
        raise click.ClickException(f"the red on {subspace} has no owner; {what} from {identity} {fate}")
    if owner != identity:
        named = f"{owner} ({latest['owner_alias']})" if latest.get("owner_alias") else str(owner)
        raise click.ClickException(f"the red is owned by {named}; {what} from {identity} {fate}")
    disclaim_fate = _disclaim_fate(latest, subspace, sha) if not_mine else ""
    tips = {str((row.dims or {}).get("sha") or "").lower() for _, row, _ in red.rows}
    tips = {t for t in tips if re.fullmatch(r"[0-9a-f]{7,64}", t)}
    found = sorted(t for t in tips if t.startswith(sha.lower()))
    if len(found) != 1:
        named = ", ".join(sorted(t[:7] for t in tips))
        raise click.ClickException(
            f"{sha} is {'ambiguous among' if found else 'not one of'} the red tips on {subspace} ({named})")
    full = found[0]
    kind = "disclaim" if not_mine else "ack"
    try:
        row_id = store.out(subspace, {"topic": topic}, {"kind": kind, "from": identity, "sha": full},
                           body=note or None, nonce=uuid.uuid4().hex)
    except Exception as exc:  # noqa: BLE001 -- CLI boundary: one line and exit 1
        raise click.ClickException(f"could not post the {kind}: {type(exc).__name__}: {exc}") from exc
    if not_mine:
        click.echo(f"disclaimed {full[:7]} on {subspace} as {identity} ({row_id[:12]}); {disclaim_fate}. The note does "
                   "not route the red. Once the engine has acted (an engine older than 0.1.201 only records the "
                   f"disclaim), its owner row shows where the red went: `nx tuple rd {subspace} --newest -n 3`")
        return
    click.echo(f"acked {full[:7]} on {subspace} as {identity} ({row_id[:12]})")

#: The exit code ``nx ci check-hold`` refuses with; ``scripts/git-push-develop.sh`` passes it on as its own.
CHECK_HOLD_REFUSED = 13


def _push_base(base: str | None, remote: str, branch: str | None) -> str:
    """The board base of a push: *base* as given, else ``<repo>-<branch>`` from *remote*'s URL (:mod:`nexus.ci_base`); a base
    that cannot be derived is a usage error that names ``--base``."""
    if base:
        if not ci_base.BASE.fullmatch(base):
            raise click.UsageError(f"--base {base!r} is not a board topic base: use <repo>-<branch>, as in <repo>-develop")
        return base.lower()   # the adapter writes the topic lower-cased, so a base typed in upper case is the same board
    try:
        return ci_base.derive(remote, branch)
    except ci_base.BaseUnderivableError as exc:
        raise click.UsageError(str(exc)) from exc


_BASE_OPTIONS = (
    click.option("--base", default=None, help="The board topic base, <repo>-<branch> (as in <repo>-develop): board/ci/<BASE>--owner and "
                 "--push. Without it the base is derived from the --remote URL's repo name and --branch; when that cannot be "
                 "done the command refuses and names this flag."),
    click.option("--remote", default="origin", show_default=True, help="The remote whose URL names the repo when --base is not given."),
    click.option("--branch", default=None, help="The branch being pushed, for the derived base."),
)


def _base_options(fn: Any) -> Any:
    for option in reversed(_BASE_OPTIONS):
        fn = option(fn)
    return fn


#: When this module was imported, which is when ``nx ci check-hold`` starts running: the command's own clock for the budget the
#: push script gives it (``NX_PUSH_GATE_BUDGET_S``), measured by :func:`_report_release_pr_ci`.
_STARTED = time.monotonic()


def _gate_budget() -> float | None:
    """The push script's bound on this whole command, in seconds, from ``NX_PUSH_GATE_BUDGET_S``; None when not given or unusable."""
    import os  # noqa: PLC0415 -- used here only

    from nexus import ci_release_pr  # noqa: PLC0415 -- deferred: CLI startup cost

    try:
        value = float(os.environ.get(ci_release_pr.BUDGET_ENV, ""))
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _report_release_pr_ci() -> None:
    """Print the release-PR CI report lines of ``nx ci check-hold --release-pr-ci``, then one count line (so a quiet pass says
    what it read); a read that fails warns and goes on. The probe gets what is left of the push script's bound on the command, up
    to its own 5 s, so a slow red read before it cannot get the command killed."""
    from nexus import ci_release_pr  # noqa: PLC0415 -- deferred: CLI startup cost

    deadline = ci_release_pr.probe_deadline(_gate_budget(), time.monotonic() - _STARTED)
    if deadline <= 0:
        click.echo("PUSH_GATE_UNCHECKED release-pr-ci no time left in the push gate's bound; the release-PR CI report was not made", err=True)
        return
    try:
        probed = ci_release_pr.probe(deadline_s=deadline)
        for line in ci_release_pr.report_lines(probed.running):
            click.echo(line)
        click.echo(f"{ci_release_pr.REPORT} {ci_release_pr.COUNT_TOPIC} {probed.count_line()}")
    except Exception as exc:  # noqa: BLE001 -- report mode: a probe or a print that fails never holds or breaks a push
        seen = (f"{type(exc).__name__}: {exc}".splitlines() or [""])[0][:300]
        click.echo(f"PUSH_GATE_UNCHECKED release-pr-ci could not be read ({seen}); the release-PR CI report was not made", err=True)


@ci_group.command(name="check-hold")
@_base_options
@click.option("--tip", "tips", multiple=True, help="A commit of the push, or the sha the push ends at (repeatable); named in the refusal.")
@click.option("--red-fix", default=None, help="Push past the hold, on the record: the reason. An override is printed as one "
              "PUSH_RED_FIX_APPLIED line, a flag nothing needed as PUSH_RED_FIX_UNNEEDED.")
@click.option("--release-pr-ci", is_flag=True, default=False, help="Also report an open PR into main from a release/* branch whose "
              "CI is queued or running: one PUSH_HOLD_REPORT release-pr-ci line per run (report mode, the push goes on). Read "
              "through gh in the current repository; a read that fails is one PUSH_GATE_UNCHECKED line on standard error.")
def ci_check_hold_cmd(base: str | None, remote: str, branch: str | None, tips: tuple[str, ...], red_fix: str | None,
                      release_pr_ci: bool) -> None:
    """Whether this session may push now (the push script's hold-your-pushes check).

    While a red is open on board/ci/<BASE>--owner, only its owner and the pusher of one of its suspects may push (a suspect's
    pusher is the identity its push record's sender-session stamp maps to; `from` is never read). Anyone else is refused:
    PUSH_REFUSED_DEVELOP_RED on standard output and exit code 13. A caller that holds no identity is held like any other
    (`nx identity show` says whether it does), and a suspect with no attributable push record is named in the refusal. `--red-fix
    <reason>` pushes past it: one PUSH_RED_FIX_APPLIED line carries the reason, which the push script then writes into the push
    record; a flag nothing needed prints PUSH_RED_FIX_UNNEEDED. A failed read of the red or of the records, or an identity that
    could not be read, warns (PUSH_GATE_UNCHECKED on standard error) and exits 0.

    `--release-pr-ci` also prints a PUSH_HOLD_REPORT release-pr-ci line for each queued or running CI run of an open release/*
    PR into main, whose runners this push would take, then one `PUSH_HOLD_REPORT release-pr-ci-count` line (release PRs, runs
    examined, runs in flight). Report mode, owner release: it never refuses. The verdict's lines are printed before the probe runs,
    and the probe gets at most what is left of `NX_PUSH_GATE_BUDGET_S` (the push script's bound on this command) less a margin.
    """
    from nexus import ci_push_gate, ci_push_record  # noqa: PLC0415 -- deferred: CLI startup cost

    base = _push_base(base, remote, branch)
    # A reason that is blank once cleaned (empty, whitespace, control characters) is no reason: the flag then counts as not
    # given, so the push is held and told to give one, never overridden with nothing on the record.
    reason = ci_push_record.clean_reason(red_fix)
    blank_red_fix = red_fix is not None and not reason
    if blank_red_fix:
        red_fix = None
    identity_error: Exception | None = None
    try:
        identity = ci_ack.counted_identity(strict=True)   # a failed record read is raised, not answered with a delegated child's own id
    except Exception as exc:  # noqa: BLE001 -- an identity that could not be READ is not a caller with none: never a refusal
        identity, identity_error = "", exc
    try:
        verdict = ci_push_gate.check(_store(), base, identity)
    except Exception as exc:  # noqa: BLE001 -- CLI boundary: a read that failed holds nobody
        click.echo(f"PUSH_GATE_UNCHECKED could not read board/ci/{base}--owner: {type(exc).__name__}: {exc}", err=True)
        if release_pr_ci:
            _report_release_pr_ci()
        if red_fix is not None:
            click.echo(f"{ci_push_gate.RED_FIX_UNNEEDED} {reason} (not needed: the red could not be read)")
        return
    # The verdict's lines are printed (click.echo flushes each) before the report's gh calls run, so a probe that runs long
    # cannot take a computed refusal with it when the push script's bound ends the command.
    refused = _emit_hold(verdict, identity, identity_error, base, tips, red_fix, reason, blank_red_fix)
    if release_pr_ci:
        _report_release_pr_ci()
    if refused:
        raise SystemExit(CHECK_HOLD_REFUSED)


def _emit_hold(verdict: Any, identity: str, identity_error: Exception | None, base: str, tips: tuple[str, ...],
               red_fix: str | None, reason: str, blank_red_fix: bool) -> bool:
    """Print what the hold's verdict says; True when the push is refused (the caller exits 13 once it has run the rest)."""
    from nexus import ci_push_gate  # noqa: PLC0415 -- deferred: CLI startup cost

    who = f"{verdict.owner or 'no owner'}" + (f" ({verdict.owner_alias})" if verdict.owner_alias else "")
    if verdict.refuse and identity_error is not None:
        seen = (f"{type(identity_error).__name__}: {identity_error}".splitlines() or [""])[0][:300]
        click.echo(f"PUSH_GATE_UNCHECKED {base} is red at {verdict.sha} (owned by {who}) but the caller's identity could not be read "
                   f"({seen}); the hold was not applied. `nx identity show` says what this process holds", err=True)
        if red_fix is not None:
            click.echo(f"{ci_push_gate.RED_FIX_UNNEEDED} {reason} (not needed: the caller's identity could not be read)")
        return False
    if verdict.refuse and red_fix is not None:
        click.echo(f"{ci_push_gate.RED_FIX_APPLIED} {reason} ({base} is red at {verdict.sha}, owned by {who}; the hold was overridden)")
        return False
    if verdict.refuse:
        ending = f" ({tips[-1][:12]})" if tips else ""
        click.echo(f"PUSH_REFUSED_DEVELOP_RED {base} is red at {verdict.sha} and owned by {who}; this push{ending} is from neither the "
                   "owner nor the pusher of one of its suspects.")
        if not identity:
            click.echo("This process holds no identity, so it cannot be the red's owner or a suspect's pusher: `nx identity show` "
                       "says whether it holds one.")
            from nexus.identity.refusal import lapsed_reason  # noqa: PLC0415 — deferred: only the refusal pays

            if (lapsed := lapsed_reason()) is not None:
                click.echo(f"Here {lapsed}, then push again.")
        if verdict.unattributed:
            shown = ", ".join(s[:12] for s in verdict.unattributed[:5]) + (f" (+{len(verdict.unattributed) - 5} more)" if len(verdict.unattributed) > 5 else "")
            click.echo(f"Suspect(s) unattributed (no push record, or one with no stamp the session index maps): {shown}. Their pusher "
                       "cannot be told, so none of them lets this push through: if this push is the fix, use --red-fix '<reason>'.")
        if blank_red_fix:
            click.echo("--red-fix was given with a blank reason, so it did not override the hold: give a reason, "
                       "--red-fix '<reason>', so the push is on the record.")
        click.echo("Hold your pushes until the red clears, or hand the fix to the owner. A push that is the fix: "
                   "--red-fix '<reason>', on the record.")
        return True
    if verdict.unchecked:
        click.echo(f"PUSH_GATE_UNCHECKED {verdict.detail}", err=True)
    if red_fix is not None:
        click.echo(f"{ci_push_gate.RED_FIX_UNNEEDED} {reason} (not needed: {verdict.detail})")
    return False


_SKIP_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")


def _parse_skips(values: tuple[str, ...]) -> dict[str, str]:
    """``--skip CHECK=REASON`` values as a name to reason map; a name that is not a short lower-case token, or a reason that is
    blank, is a usage error (an override with no reason is not on the record)."""
    from nexus import ci_push_record  # noqa: PLC0415 -- deferred: CLI startup cost

    parsed: dict[str, str] = {}
    for value in values:
        name, sep, reason = value.partition("=")
        if not sep or not _SKIP_NAME.fullmatch(name) or not ci_push_record.clean_reason(reason):
            raise click.BadParameter(f"{value[:60]!r}: expected CHECK=REASON, a lower-case check name and a non-blank reason", param_hint="--skip")
        parsed[name] = reason
    return parsed


_CLAIM_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def _parse_claim_sha256(value: str | None) -> str | None:
    """``--claim-sha256`` as lower-case hex; anything that is not 64 hex digits is a usage error."""
    if value is None:
        return None
    if not _CLAIM_SHA256.fullmatch(value):
        raise click.BadParameter("expected the sha256 of the claim code: 64 hex digits", param_hint="--claim-sha256")
    return value.lower()


def _parse_proofs(values: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """``--proof-info LEG=TREE12,STARTED,SECONDS,HOST`` values as a leg to particulars map; a malformed one is a usage error."""
    parsed: dict[str, dict[str, Any]] = {}
    for value in values:
        leg, sep, rest = value.partition("=")
        fields = rest.split(",", 3)
        if (not sep or not _SKIP_NAME.fullmatch(leg) or len(fields) != 4 or not fields[0] or not fields[1]
                or not fields[2].isdigit() or not fields[3]):
            raise click.BadParameter(f"{value[:60]!r}: expected LEG=TREE12,STARTED,SECONDS,HOST (SECONDS a whole number)", param_hint="--proof-info")
        parsed[leg] = {"tree": fields[0], "at": fields[1], "s": int(fields[2]), "host": fields[3]}
    return parsed


@ci_group.command(name="record-push")
@_base_options
@click.option("--from-sha", required=True, help="The branch tip the push replaced (the record's `base`); may be empty.")
@click.option("--to-sha", required=True, help="The tip the push landed.")
@click.option("--count", type=click.IntRange(min=0), default=None, help="How many commits the push carried (the record's `n`).")
@click.option("--red-fix", default=None, help="The reason a push overrode the open-red hold: written into the record body as red_fix.")
@click.option("--skip", "skips", multiple=True, callback=lambda _ctx, _param, values: _parse_skips(values),
              help="CHECK=REASON (repeatable): a push-time check the push overrode, written into the record body under skips.")
@click.option("--proof-info", "proofs", multiple=True, callback=lambda _ctx, _param, values: _parse_proofs(values),
              help="LEG=TREE12,STARTED,SECONDS,HOST (repeatable): a heavy-leg proof the push relied on, written under proofs.")
@click.option("--release-ci", default=None, help="The release-PR CI count line the push saw (release PRs, runs examined, in flight): "
              "written into the record body as release_ci, report data for a later hold decision.")
@click.option("--claim-sha256", "claim_sha256", default=None, metavar="HEX64",
              callback=lambda _ctx, _param, value: _parse_claim_sha256(value),
              help="The sha256 (64 hex digits) of a one-time claim code the push script printed once: written into the record body as "
              "claim_sha256, so a Codex thread that holds the code can claim the push through the ci_push_claim tool. Only the hash is written.")
@click.option("--join-group", "join_group", default=None, metavar="GROUP",
              help="After the record is written, join the caller to GROUP when GROUP is a live group serving the base, the caller is a "
              "seat and it is not a member yet, so the red of this push is the caller's and not the leader's.")
def ci_record_push_cmd(base: str | None, remote: str, branch: str | None, from_sha: str, to_sha: str, count: int | None,
                       red_fix: str | None, skips: dict[str, str], proofs: dict[str, dict[str, Any]],
                       release_ci: str | None, claim_sha256: str | None, join_group: str | None) -> None:
    """Write the push record of a push that landed: one tuple on board/ci/<BASE>--push.

    The record's dims are from=<your identity id, or unknown>, kind=push, sha=<TO_SHA>; its body {base: FROM_SHA, n, claim_sha256, proofs, skips, release_ci, red_fix} (each only when given).
    The owner stamper links base to tip to order the branch's tips and maps the record's sender-session stamp to the pusher.
    A failed stamped write is retried once as a minimal unstamped record (base, tip, from), so the chain keeps its link. The
    red_fix reason (the push script passes it when --red-fix overrode the hold), each --skip CHECK=REASON (a push-time check
    the push overrode, in the body as skips) and each --proof-info LEG=TREE12,STARTED,SECONDS,HOST (the heavy-leg proof a push
    relied on, in the body as proofs) are cleaned to one line and cut so the whole body fits the template's 1024 bytes. One
    status line on standard output: PUSH_RECORD_OK (stamped), PUSH_RECORD_UNSTAMPED (written with no session stamp),
    PUSH_RECORD_FALLBACK or PUSH_RECORD_FAILED. Exit 0 whatever it says: the push has landed and the
    record never fails it (only a base that cannot be derived is refused).

    With --join-group GROUP, the command then joins the caller to GROUP (nexus.ci_push_join): the owner of a red is the
    earliest suspect's pusher only when it is on the roster of the live group serving the base, and pushing joins no one. It joins
    only the caller itself, a seat, not yet a member, and only when GROUP is live and serves the base; it prints
    PUSH_GROUP_JOINED when it did, PUSH_GROUP_JOIN_FAILED when it could not (a bad GROUP name included: the record is already
    written) and PUSH_GROUP_JOIN_SKIPPED when the command had already run more than 5 s; a GROUP that is missing, disbanded or
    serves something else is one PUSH_GROUP_NOT_JOINED line on standard error; a caller that is already a member, is not a
    seat or holds no identity gets nothing. It runs after the record is written and on a short budget, so a slow or failing
    engine never costs the record.
    """
    from nexus import ci_push_record  # noqa: PLC0415 -- deferred: CLI startup cost

    started = _now()
    base = _push_base(base, remote, branch)
    try:
        label = ci_ack.own_identity() or "unknown"
    except Exception:  # noqa: BLE001 -- a label only
        label = "unknown"
    try:
        store = _store()
    except Exception as exc:  # noqa: BLE001 -- the push landed
        click.echo(f"PUSH_RECORD_FAILED the tuple store could not be opened: {type(exc).__name__}: {exc} (the push stands, no record was written)")
    else:
        click.echo(ci_push_record.write(store, base, from_sha, to_sha, count, label, red_fix, skips, proofs, release_ci,
                                       claim_sha256))
    if join_group is not None:
        _join_push_group(join_group, base, _now() - started)


def _join_push_group(group: str, base: str, elapsed: float) -> None:
    """The ``--join-group`` step of ``record-push``: after the record, so a slow engine never costs it; its line, if any."""
    from nexus import ci_push_join  # noqa: PLC0415 -- deferred: CLI startup cost

    try:
        who = ci_ack.own_identity()   # the token's own id: the join is the caller's, never another identity's
    except Exception:  # noqa: BLE001 -- no identity to join
        who = ""
    result = ci_push_join.join_push_group(_groups_client, group, base, who, elapsed=elapsed)
    if result.line:
        click.echo(result.line)
    if result.note:
        click.echo(result.note, err=True)
