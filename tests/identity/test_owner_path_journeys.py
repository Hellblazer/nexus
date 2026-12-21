# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner paths RDR-252 never saw live, on a LOCAL THROWAWAY ENGINE (nexus-igea9, post-close audit lane A5).

What this is and is not. The engine is the real service jar on a throwaway tenant of a local Postgres: its stamper, decision
and deadline timer are the production code. Everything around it is staged: the ``--push`` rows are posted by hand through the
tuple client (no push script wrote them), the ``--done`` rows are posted by hand (no CI adapter and no GitHub run), time is
moved by backdating a column (no real clock passed), and the stamper fault is a database trigger. None of this is
production, the cloud engine or a live red. The live check is the first real occurrence of each path on the board; until one
happens, a green row here says the decision and the stamper write what the Java decision says, nothing about the adapter, the
script or the clock.

Every first owner row of the 14 live reds was ``earliest_suspect``; ``no_record``, ``chain_gap``, ``owner_not_live``,
``owner_unleased``, ``stamper_error`` and ``escalated`` rested on Java unit tests that hand the decision its rows (and
``owner_not_member``, the seventh path, too). Each ``row_*``
here forms a real group serving a topic, posts push records on ``board/ci/<topic>--push`` as the pushing sessions do
(each under its own identity token, so the engine stamps the session) and verdicts on ``--done`` as the CI adapter does
(no identity), lets the engine's stamper and deadline timer write, and reads the rows on ``--owner``.

This module holds no test and mints no tenant (the tenant ceiling, tests/storage_touch_ceiling.toml, is Sam's); one
``_journey`` entry in tests/identity/test_identity_engine_journeys.py runs ``ROWS`` (tag ``own``) on its one tenant. Run only
these: ``NX_ROWS=owner_path_journeys uv run pytest tests/identity/test_identity_engine_journeys.py``.

Two things a real engine cannot be told, and what stands in for each (same device as ``World.lapse``):

* **Time.** The engine reads ``Clock.systemUTC()`` with no seam, and the shortest acknowledgement deadline a group allows is
  5 minutes (``GroupInput.MIN_DEADLINE``). The ``escalated`` row backdates the open owner row's ``episode_at`` in PG, then
  posts a rerun red for the same tip (a new ``--done`` row, as a CI rerun is); the engine's own evaluation finds the
  deadline past, arms the timer at once and its timer thread posts the hand-off and then the escalation.
* **A fault in the stamper.** The decision is injectable only from Java (a package-private constructor). The
  ``stamper_error`` row makes the real evaluation throw by installing a BEFORE INSERT trigger that refuses the one row the
  evaluation would post (``earliest_suspect``); the engine's own catch then posts the leader with ``stamper_error``. The
  install drops any trigger a crashed earlier run left (``CREATE OR REPLACE``), and runs inside the ``try`` whose
  ``finally`` drops it again.

The last row, ``check_hold_and_record_push``, is the one that runs the client commands (``nx ci check-hold``,
``nx ci record-push``) against the engine, with an identity token per caller and an open red on the board.

The stamper runs after the ``--done`` write's response has gone out, and the timer on its own thread, so every read of
``--owner`` polls (bounded) for the rows it expects instead of reading once.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from nexus.db.t2.http_tuple_store import HttpTupleStore
from tests import _tenant_pool
from tests.identity.conftest import World
from tests.identity.test_group_journeys import Actor, _actor, _as_actor, _cli

#: How long a read of ``--owner`` waits for the engine's own write (it runs after the ``--done`` response, or on the timer).
OWNER_WAIT_SECONDS = 20.0

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def _b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


def _sha(n: int) -> str:
    return f"{n:x}".rjust(40, "0")


@dataclass
class Scene:
    """One row's group, topic and store. ``push`` and ``verdict`` post what the push script and the CI adapter post."""

    world: World
    store: HttpTupleStore
    group: str
    topic: str
    actors: dict[str, Actor]
    _nonce: int = 0

    @property
    def owner_subspace(self) -> str:
        return f"board/ci/{self.topic}--owner"

    def push(self, who: str, sha: str, base: str) -> None:
        """A push record on ``--push`` signed by *who*'s own token, as ``nx tuple out`` from the push script is."""
        actor = self.actors[who]
        assert actor.token_file is not None
        with _as_actor(actor.token_file):
            self.store.out(f"board/ci/{self.topic}--push", {"topic": f"{self.topic}--push"},
                           {"from": actor.identity, "kind": "push", "sha": sha}, json.dumps({"base": base, "n": 1}),
                           nonce=f"push-{sha}")

    def verdict(self, sha: str, outcome: str) -> None:
        """The CI adapter's ``--done`` row for *sha*: no identity token, ``from=github``, the result as dims, and the body the adapter
        writes (``state``, ``n``, ``runs``, ``sha``, ``url``; ``nx ci wait`` reads the sha from the body).
        Every call is a new row (a rerun of the same tip is one)."""
        self._nonce += 1
        conclusion = "success" if outcome == "success" else "failure"
        with _as_actor(self.world.tmp / "no-such-token"):
            self.store.out(f"board/ci/{self.topic}--done", {"topic": f"{self.topic}--done"},
                           {"from": "github", "kind": "sha", "sha": sha, "outcome": outcome},
                           json.dumps({"state": "completed", "n": 1, "runs": [[1, 1, "CI", conclusion]], "sha": sha,
                                       "url": f"https://github.com/acme/nexus/commit/{sha}"}),
                           nonce=f"done-{sha}-{self._nonce}")

    def state_rows(self) -> list[tuple[str, dict[str, Any], dict[str, str]]]:
        """The engine's own rows on ``--owner``, oldest first: (kind, body, dims). A row a client wrote is not state."""
        rows = self.store.rd(self.owner_subspace, {"topic": f"{self.topic}--owner"}, n=50)
        return [(r.dims["kind"], json.loads(r.body or "{}"), r.dims) for r in rows
                if r.dims.get("from") == "engine" and r.sender_session is None]

    @staticmethod
    def _poll(read: Any, enough: Any, expected: str, found: Any) -> Any:
        """Read until *enough* holds of what it returns, for at most :data:`OWNER_WAIT_SECONDS`; fail naming what is there instead."""
        stop = time.monotonic() + OWNER_WAIT_SECONDS
        while True:
            got = read()
            if enough(got):
                return got
            if time.monotonic() > stop:
                raise AssertionError(f"expected {expected} within {OWNER_WAIT_SECONDS}s, found {found(got)}")
            time.sleep(0.2)

    def wait_for_rows(self, count: int) -> list[tuple[str, dict[str, Any], dict[str, str]]]:
        """Poll, bounded, until the engine has written *count* state rows; fail naming what is there instead."""
        return self._poll(self.state_rows, lambda rows: len(rows) >= count,
                          f"{count} engine rows on {self.owner_subspace}",
                          lambda rows: [(k, b.get("reason"), b.get("owner")) for k, b, _ in rows])

    def mail_for(self, identity: str) -> list[Any]:
        """The engine's notices in *identity*'s mailbox, polled for one (the notice goes out after the owner row's transaction commits)."""
        def read() -> list[Any]:
            rows = self.store.rd(f"mailbox/{identity}", {"to": identity}, n=20)
            return [r for r in rows if r.dims.get("from") == "engine"]
        return self._poll(read, bool, f"an engine notice in mailbox/{identity}", lambda rows: [r.dims for r in rows])

    def expect_row(self, row: tuple[str, dict[str, Any], dict[str, str]], *, sha: str, reason: str, owner: str,
                   next_up: str | None, suspects: list[str], handoffs: int = 0) -> None:
        """One owner row: its kind, tip, reason, who is woken (owner) and who is shown next, the suspects and the hand-offs."""
        kind, body, dims = row
        assert (kind, dims["sha"], dims["from"]) == ("owner", sha, "engine"), (kind, dims)
        assert body["reason"] == reason, body
        assert body["owner"] == owner and body["next"] == next_up, f"wake targets: {body}"
        assert body["suspects"] == suspects and body["suspects_total"] == len(suspects), body
        assert (body["handoffs"], body["refresh"]) == (handoffs, False), body
        by_id = {a.identity: n for n, a in self.actors.items()}
        assert body.get("owner_alias") == self.world.q(by_id[owner]), f"the owner's seat name is stamped beside its id: {body}"
        if next_up is not None:
            assert body.get("next_alias") == self.world.q(by_id[next_up]), body


@contextlib.contextmanager
def _scene(world: World, *, members: tuple[str, ...], desktop: tuple[str, ...] = (), outsiders: tuple[str, ...] = (),
           ephemerals: tuple[str, ...] = (), deadline: int = 20, pid: int = 100, uuid_sessions: bool = False) -> Iterator[Scene]:
    """A real group ``alpha`` leads, serving one topic, with *members* (seats) and *desktop* seats (unleased) joined, and
    *outsiders*: live leased seats that never join the group, and *ephemerals*: identities with no seat (a plain session). *uuid_sessions* binds every seat under a UUID session id, as a
    real Claude session has: the client commands that map a push record's stamp to an identity (``nx ci check-hold``) ask the
    session index only about a UUID."""
    with contextlib.ExitStack() as stack:
        store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
        actors = {"alpha": _actor(world, stack, "alpha", pid, tuples=store, uuid_session=uuid_sessions)}
        for i, name in enumerate(members, start=1):
            actors[name] = _actor(world, stack, name, pid + i, tuples=store, uuid_session=uuid_sessions)
        for j, name in enumerate(desktop, start=1):
            actors[name] = _actor(world, stack, name, pid + 50 + j, entrypoint="claude-desktop", tuples=store, uuid_session=uuid_sessions)
        for k, name in enumerate(outsiders, start=1):
            actors[name] = _actor(world, stack, name, pid + 80 + k, tuples=store, uuid_session=uuid_sessions)
        for m, name in enumerate(ephemerals, start=1):
            actors[name] = _actor(world, stack, None, pid + 90 + m, tuples=store, uuid_session=uuid_sessions)
        group, topic = world.q("train"), world.q("topic")
        formed = _cli(actors["alpha"], "form", group, "--serves", topic, "--ack-deadline", str(deadline))
        assert formed.exit_code == 0, formed.output
        for name in (*members, *desktop):
            joined = _cli(actors[name], "join", group)
            assert joined.exit_code == 0, joined.output
        yield Scene(world, store, group, topic, actors)


def _alpha(scene: Scene) -> str:
    return scene.actors["alpha"].identity


def row_no_record_a_red_tip_with_no_push_record_hands_the_red_to_the_leader_not_the_earliest_suspect(world: World) -> None:
    """Path ``no_record``: the earliest suspect P0 has a record (a live member, beta), the red tip P1 has none (a hand
    push, a record that failed to write: the two unrecorded tips of 2026-11-21). The rule does not trust the chain, so the
    owner is the leader, where ``earliest_suspect`` would have named beta."""
    with _scene(world, members=("beta",)) as s:
        p0, p1 = _sha(0x101), _sha(0x102)
        s.push("beta", p0, base=_sha(0x1))
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(1)
        assert len(rows) == 1, rows
        s.expect_row(rows[0], sha=p1, reason="no_record", owner=_alpha(s), next_up=s.actors["beta"].identity, suspects=[p0, p1])


def row_chain_gap_a_break_in_the_push_chain_gives_the_red_to_the_leader(world: World) -> None:
    """Path ``chain_gap``: both tips are recorded by live members (beta, then gamma) but P1's ``base`` is no tip the chain
    holds (a push that landed while the lock was skipped, a back-merge), so the chain has a gap inside the suspects. The
    owner is the leader; next up is the later suspect's pusher."""
    with _scene(world, members=("beta", "gamma")) as s:
        p0, p1 = _sha(0x201), _sha(0x202)
        s.push("beta", p0, base=_sha(0x1))
        s.push("gamma", p1, base=_sha(0x2))                  # not p0, not any tip: a second segment, gapBefore
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(1)
        assert len(rows) == 1, rows
        s.expect_row(rows[0], sha=p1, reason="chain_gap", owner=_alpha(s), next_up=s.actors["gamma"].identity, suspects=[p0, p1])


def row_owner_not_live_a_lapsed_earliest_suspect_hands_the_red_to_the_leader(world: World) -> None:
    """Path ``owner_not_live``: the earliest suspect's pusher (dozer) pushed, then its lease lapsed (300 s past its last
    renewal, staged by backdating it as ``World.lapse`` does), so the red goes to the live leader. The chain is contiguous."""
    with _scene(world, members=("dozer", "beta")) as s:
        p0, p1 = _sha(0x301), _sha(0x302)
        s.push("dozer", p0, base=_sha(0x1))
        s.push("beta", p1, base=p0)
        world.lapse(s.actors["dozer"].identity)
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(1)
        assert len(rows) == 1, rows
        s.expect_row(rows[0], sha=p1, reason="owner_not_live", owner=_alpha(s), next_up=s.actors["beta"].identity, suspects=[p0, p1])


def row_owner_unleased_a_desktop_earliest_suspect_hands_the_red_to_the_leader(world: World) -> None:
    """Path ``owner_unleased``: the earliest suspect's pusher is a Claude Desktop seat, whose binding is unleased (its MCP
    server cannot renew it, so the engine cannot say it is alive), so the red goes to the leader."""
    with _scene(world, members=("beta",), desktop=("desk",)) as s:
        p0, p1 = _sha(0x401), _sha(0x402)
        s.push("desk", p0, base=_sha(0x1))
        s.push("beta", p1, base=p0)
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(1)
        assert len(rows) == 1, rows
        s.expect_row(rows[0], sha=p1, reason="owner_unleased", owner=_alpha(s), next_up=s.actors["beta"].identity, suspects=[p0, p1])


def _fail_owner_row_trigger(world: World, subspace: str, *, install: bool) -> None:
    """Install (or drop) the fault: a BEFORE INSERT trigger on nexus.tuples that raises for an ``earliest_suspect`` row on
    *subspace*, the row the real evaluation would post. Run as the cluster admin; the trigger fires for the engine's role."""
    assert _SAFE.match(subspace.replace("/", "_")), subspace
    name = "nx_test_fail_owner_row"
    if install:
        # Idempotent: a trigger or function a crashed earlier run left behind is dropped first and the function replaced, so
        # a rerun never fails on "already exists" and never runs with a stale body.
        sql = (f"DROP TRIGGER IF EXISTS {name} ON nexus.tuples; "
               f"CREATE OR REPLACE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
               f"IF NEW.subspace = '{subspace}' AND NEW.body LIKE '%earliest_suspect%' THEN "
               "RAISE EXCEPTION 'nx test fault: the owner row is refused'; END IF; RETURN NEW; END $$; "
               f"CREATE TRIGGER {name} BEFORE INSERT ON nexus.tuples FOR EACH ROW EXECUTE FUNCTION public.{name}();")
    else:
        sql = f"DROP TRIGGER IF EXISTS {name} ON nexus.tuples; DROP FUNCTION IF EXISTS public.{name}();"
    proc = _tenant_pool.psql(world.state, sql, ON_ERROR_STOP="1")
    assert proc.returncode == 0, f"{'installing' if install else 'dropping'} the fault failed: {proc.stderr} {proc.stdout}"


def row_stamper_error_an_evaluation_that_throws_posts_the_leader_with_no_next_up(world: World) -> None:
    """Path ``stamper_error``: a red whose evaluation throws (here: its one row is refused by the database) posts the leader
    with ``reason=stamper_error``, no suspects and no next up, so a stamper fault still names someone. The row the evaluation
    would have posted (``earliest_suspect``, owner beta) is absent."""
    with _scene(world, members=("beta",)) as s:
        p0 = _sha(0x501)
        s.push("beta", p0, base=_sha(0x1))
        try:
            _fail_owner_row_trigger(world, s.owner_subspace, install=True)   # inside the try: a half-installed fault is dropped too
            s.verdict(p0, "failure")
            rows = s.wait_for_rows(1)
        finally:
            _fail_owner_row_trigger(world, s.owner_subspace, install=False)
        assert [b["reason"] for _, b, _ in rows] == ["stamper_error"], "the refused earliest_suspect row must not exist: " + str(rows)
        s.expect_row(rows[0], sha=p0, reason="stamper_error", owner=_alpha(s), next_up=None, suspects=[])


def _backdate_open_owner_row(world: World, subspace: str, minutes: int) -> None:
    """Move the newest engine owner row's ``episode_at`` *minutes* into the past: the engine reads the column, not our clock."""
    proc = _tenant_pool.psql(
        world.state,
        "UPDATE nexus.tuples SET body = jsonb_set(body::jsonb, '{episode_at}', to_jsonb(to_char("
        "(now() - (:'mins' || ' minutes')::interval) AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')))::text "
        "WHERE id = (SELECT id FROM nexus.tuples WHERE tenant_id = :'tenant' AND subspace = :'sub' "
        "AND dims->>'from' = 'engine' AND dims->>'kind' = 'owner' ORDER BY created_at DESC, id DESC LIMIT 1) RETURNING id;",
        mins=str(minutes), tenant=world.tenant, sub=subspace, ON_ERROR_STOP="1")
    assert proc.returncode == 0 and proc.stdout.strip(), f"could not backdate the owner row: {proc.stderr} {proc.stdout}"


def row_escalated_an_unacknowledged_red_is_handed_on_once_and_then_escalated_by_the_deadline_timer(world: World) -> None:
    """Path ``escalated`` (with the ``handoff`` before it): beta owns the red, alpha (the leader) is next up, nobody
    acknowledges. At the first missed deadline the engine's timer hands the red to alpha (``handoff``, handoffs 1, no next
    up); at the second it posts ``escalated`` (handoffs 2) naming the live leader, and arms nothing more. The deadline is the
    group's 5-minute minimum, passed by backdating the open row (see the module docstring), never by waiting."""
    with _scene(world, members=("beta",), deadline=5) as s:
        beta, alpha = s.actors["beta"].identity, _alpha(s)
        p0 = _sha(0x601)
        s.push("beta", p0, base=_sha(0x1))
        s.verdict(p0, "failure")
        first = s.wait_for_rows(1)
        s.expect_row(first[0], sha=p0, reason="earliest_suspect", owner=beta, next_up=alpha, suspects=[p0])

        _backdate_open_owner_row(world, s.owner_subspace, 6)
        s.verdict(p0, "failure")                              # a CI rerun of the same tip: the evaluation finds the deadline past
        second = s.wait_for_rows(2)
        s.expect_row(second[1], sha=p0, reason="handoff", owner=alpha, next_up=None, suspects=[p0], handoffs=1)

        _backdate_open_owner_row(world, s.owner_subspace, 6)
        s.verdict(p0, "failure")
        third = s.wait_for_rows(3)
        s.expect_row(third[2], sha=p0, reason="escalated", owner=alpha, next_up=None, suspects=[p0], handoffs=2)
        assert [b["reason"] for _, b, _ in third] == ["earliest_suspect", "handoff", "escalated"], third
        # An escalated row runs no deadline: another rerun posts nothing more. An absence cannot be polled for, and a fixed
        # sleep proves nothing about a write that has not happened yet, so the check is ordered by something observable
        # instead: after the rerun the newest tip goes green, which the stamper answers with a ``clear`` row. The stamper
        # evaluates one topic at a time under its advisory lock (``BoardTopicLock``), so the clear row appearing is strong
        # evidence the rerun was evaluated before it; the owner rows are still the three and the clear is the fourth state
        # row, found within the bounded wait. (Evidence, not proof: the lock does not promise arrival order, so a rerun
        # evaluated after the green could still write late and go unseen here.)
        p1 = _sha(0x602)
        s.push("beta", p1, base=p0)
        s.verdict(p0, "failure")                              # the rerun of the escalated tip
        s.verdict(p1, "success")                              # the newest tip goes green
        last = s.wait_for_rows(4)
        assert [k for k, _, _ in last] == ["owner", "owner", "owner", "clear"], [(k, b.get("reason")) for k, b, _ in last]


def row_owner_not_member_an_earliest_suspect_who_is_not_in_the_group_hands_the_red_to_the_leader(world: World) -> None:
    """Path ``owner_not_member``: the earliest suspect's pusher (out) is a live, leased seat but never joined the group, so
    the group has no standing to make it the owner and the red goes to the leader. The chain is contiguous and recorded."""
    with _scene(world, members=("beta",), outsiders=("out",)) as s:
        p0, p1 = _sha(0x801), _sha(0x802)
        s.push("out", p0, base=_sha(0x1))
        s.push("beta", p1, base=p0)
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(1)
        assert len(rows) == 1, rows
        s.expect_row(rows[0], sha=p1, reason="owner_not_member", owner=_alpha(s), next_up=s.actors["beta"].identity, suspects=[p0, p1])


def _command(who: Actor | None, world: World, *args: str) -> Any:
    """Run a real ``nx ci`` command as *who* (its identity token, so the engine stamps its session and the command reads its
    identity), or with no identity at all when *who* is None. The tuple store and the identity service are the ambient ones
    the world's engine serves (NX_SERVICE_URL / NX_SERVICE_TOKEN)."""
    from click.testing import CliRunner  # noqa: PLC0415

    from nexus.commands import ci_cmd  # noqa: PLC0415

    token = who.token_file if who is not None else world.tmp / "no-such-token"
    assert token is not None
    with _as_actor(token):
        return CliRunner().invoke(ci_cmd.ci_group, list(args))


def row_check_hold_and_record_push_commands_run_against_the_engine_with_an_open_red(world: World) -> None:
    """The client half on the real engine (review r1): with a red open (beta owns it; gamma pushed the later suspect; delta is a
    stranger), the real ``nx ci check-hold`` lets the owner and the suspect's pusher through, refuses the stranger and a caller
    with no identity with exit 13, and ``--red-fix`` overrides it; then the real ``nx ci record-push`` writes the stranger's
    push record with ``red_fix`` in its body, stamped with the stranger's own session, ``from`` its identity id. Nothing here is
    a fake store or a fake resolver: the commands read ``--owner`` and ``--push`` and the session index as they do in use."""
    with _scene(world, members=("beta", "gamma", "delta"), uuid_sessions=True) as s:
        beta, gamma, delta = s.actors["beta"], s.actors["gamma"], s.actors["delta"]
        p0, p1, p2 = _sha(0x901), _sha(0x902), _sha(0x903)
        s.push("beta", p0, base=_sha(0x1))
        s.push("gamma", p1, base=p0)
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(1)
        s.expect_row(rows[0], sha=p1, reason="earliest_suspect", owner=beta.identity, next_up=gamma.identity, suspects=[p0, p1])
        hold = ("check-hold", "--base", s.topic)

        for who, label in ((beta, "the owner"), (gamma, "the pusher of a later suspect")):
            allowed = _command(who, world, *hold)
            assert allowed.exit_code == 0 and "UNCHECKED" not in allowed.output and "REFUSED" not in allowed.output, (label, allowed.output)

        refused = _command(delta, world, *hold)
        assert refused.exit_code == 13, refused.output
        first = refused.stdout.splitlines()[0]
        assert first.startswith("PUSH_REFUSED_DEVELOP_RED ") and f"red at {p1}" in first and beta.identity in first, first
        assert "unattributed" not in refused.stdout, "both suspects have attributable push records here"

        anonymous = _command(None, world, *hold)
        assert anonymous.exit_code == 13 and "holds no identity" in anonymous.stdout and "nx identity show" in anonymous.stdout, anonymous.output

        reason = "owner away; the fix for the red tip"
        overridden = _command(delta, world, *hold, "--red-fix", reason)
        assert overridden.exit_code == 0 and overridden.stdout.startswith("PUSH_RED_FIX_APPLIED "), overridden.output

        recorded = _command(delta, world, "record-push", "--base", s.topic, "--from-sha", p1, "--to-sha", p2, "--count", "1",
                            "--red-fix", reason)
        # the status line is the command's last: a write may log a guard warning to standard output before it (the throwaway engine's)
        status = recorded.stdout.strip().splitlines()[-1]
        assert recorded.exit_code == 0 and status.startswith("PUSH_RECORD_OK ") and status.endswith(" stamped"), recorded.output
        written = [r for r in s.store.rd(f"board/ci/{s.topic}--push", {"topic": f"{s.topic}--push"}, n=50) if r.dims.get("sha") == p2]
        assert len(written) == 1, written
        row = written[0]
        assert row.dims["kind"] == "push" and row.dims["from"] == delta.identity, row.dims
        assert json.loads(row.body) == {"base": p1, "n": 1, "red_fix": reason}, row.body
        assert row.sender_session is not None, "the engine stamped the stranger's own session on the record"


def _record_push_status(result: Any) -> list[str]:
    """The lines ``nx ci record-push`` printed that are its own status lines (a write may log a guard warning before them)."""
    return [line for line in result.stdout.splitlines() if line.startswith(("PUSH_RECORD_", "PUSH_GROUP_"))]


def _roster(s: Scene) -> list[str]:
    return [m["identity"] for m in s.actors["alpha"].client.roster(s.group)]


def row_record_push_joins_an_outsider_seat_so_its_red_is_its_own_not_the_leaders(world: World) -> None:
    """The inverse of ``owner_not_member`` (the red on e8d27bcc93, 2026-12-17): ``out`` is a live, leased seat that never ran
    ``nx group join``. It pushes through the real ``nx ci record-push --join-group``, which writes the record and then joins it
    to the group serving the base (one ``PUSH_GROUP_JOINED`` line). The tip then goes red and the engine names ``out`` the
    owner (``earliest_suspect``), with the leader next up, where the same push by an outsider who did not join hands the red to
    the leader. A second push by the same seat joins nothing and prints no group line."""
    with _scene(world, members=("beta",), outsiders=("out",), uuid_sessions=True) as s:
        out = s.actors["out"]
        p0, p1 = _sha(0xA01), _sha(0xA02)
        assert out.identity not in _roster(s), "the outsider starts outside the group"

        recorded = _command(out, world, "record-push", "--base", s.topic, "--from-sha", _sha(0x1), "--to-sha", p0, "--count", "1",
                            "--join-group", s.group)
        status = _record_push_status(recorded)
        assert recorded.exit_code == 0 and len(status) == 2, recorded.output
        assert status[0].startswith("PUSH_RECORD_OK ") and status[0].endswith(" stamped"), status
        assert status[1].startswith(f"PUSH_GROUP_JOINED {s.group} {out.identity} "), status
        assert out.identity in _roster(s), f"the roster now holds the pusher: {_roster(s)}"

        s.verdict(p0, "failure")
        rows = s.wait_for_rows(1)
        s.expect_row(rows[0], sha=p0, reason="earliest_suspect", owner=out.identity, next_up=_alpha(s), suspects=[p0])

        again = _command(out, world, "record-push", "--base", s.topic, "--from-sha", p0, "--to-sha", p1, "--count", "1",
                         "--join-group", s.group)
        assert again.exit_code == 0 and [line.split()[0] for line in _record_push_status(again)] == ["PUSH_RECORD_OK"], again.output
        assert _roster(s).count(out.identity) == 1


def row_record_push_does_not_join_an_ephemeral_caller_and_still_writes_the_record(world: World) -> None:
    """An identity with no seat is never joined (the engine refuses it with ``seat_required``): ``nx ci record-push
    --join-group`` says nothing about the group, exits 0, and the push record is on the board, stamped, naming the caller."""
    with _scene(world, members=("beta",), ephemerals=("eph",), uuid_sessions=True) as s:
        eph = s.actors["eph"]
        p0 = _sha(0xB01)
        recorded = _command(eph, world, "record-push", "--base", s.topic, "--from-sha", _sha(0x1), "--to-sha", p0, "--count", "1",
                            "--join-group", s.group)
        status = _record_push_status(recorded)
        assert recorded.exit_code == 0 and len(status) == 1 and status[0].startswith("PUSH_RECORD_OK "), recorded.output
        assert eph.identity not in _roster(s), f"an ephemeral identity is not on the roster: {_roster(s)}"
        written = [r for r in s.store.rd(f"board/ci/{s.topic}--push", {"topic": f"{s.topic}--push"}, n=50) if r.dims.get("sha") == p0]
        assert len(written) == 1 and written[0].dims["from"] == eph.identity, written


CODE = "0123456789abcdef0123456789abcdef"  # the shared vector (tests/test_ci_push_claim.py, OwnerDecisionCodexClaimTest)


def _script_record(s: Scene, sha: str, base: str, commitment: str | None) -> None:
    """The push record a Codex shell's script writes: no identity token (so no stamp the engine maps), ``from=unknown``, and the
    claim commitment in the body, as ``nx ci record-push --claim-sha256`` writes it."""
    body: dict[str, Any] = {"base": base, "n": 1}
    if commitment is not None:
        body["claim_sha256"] = commitment
    with _as_actor(s.world.tmp / "no-such-token"):
        s.store.out(f"board/ci/{s.topic}--push", {"topic": f"{s.topic}--push"}, {"from": "unknown", "kind": "push", "sha": sha},
                    json.dumps(body), nonce=f"push-{sha}")


def _claim(s: Scene, who: Actor, sha: str, code: str) -> str:
    """The real ``ci_push_claim`` tool function as *who*'s thread calls it: its own identity token stamps the row it writes, the
    store and the session index are the world's engine."""
    from nexus import ci_push_gate  # noqa: PLC0415
    from nexus.mcp import ci_push_claim  # noqa: PLC0415

    deps = ci_push_claim.Deps(thread=lambda: "journey-thread", identity=lambda: who.identity, is_child=lambda: False,
                              held_by=lambda: "", store=lambda: s.store, resolver=ci_push_gate.default_resolver)
    assert who.token_file is not None
    with _as_actor(who.token_file):
        return ci_push_claim.claim(s.topic, sha, code, deps)


def _real_script_push(world: World) -> tuple[str, str, str, str]:
    """Runs the real ``scripts/git-push-develop.sh`` as a Codex shell does (``CODEX_THREAD_ID`` set) against a throwaway bare origin,
    with an ``nx`` stand-in that answers ``ci record-push`` as an unstamped record. Returns (tip, base, commitment, code): the tip
    and base the script pushed, the sha256 it passed as ``--claim-sha256``, and the code it printed in its ``ci_push_claim`` line,
    read from its stderr as the thread reads it. Nothing here is chosen by the test."""
    import importlib.util  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    name = "_git_push_develop_record_helpers"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().parents[1] / "scripts" / "test_git_push_develop_sh_record.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    rec = sys.modules[name]
    root = world.tmp / "script-push"
    origin, work, nx_dir = root / "origin", root / "work", root / "installed-nx"
    for d in (origin, work, nx_dir):
        d.mkdir(parents=True)
    rec._git("init", "-q", "--bare", "--initial-branch=develop", cwd=origin)  # noqa: SLF001
    rec._git("init", "-q", "--initial-branch=develop", cwd=work)  # noqa: SLF001
    rec._git("remote", "add", "origin", str(origin), cwd=work)  # noqa: SLF001
    base = rec._commit(work, "base")  # noqa: SLF001
    rec._git("push", "-q", "-u", "origin", "develop", cwd=work)  # noqa: SLF001
    (nx_dir / "nx").write_text(rec.FAKE_NX)
    (nx_dir / "nx").chmod(0o755)
    tip = rec._commit(work, "claimed")  # noqa: SLF001
    log = root / "nx-calls.log"
    proc: subprocess.CompletedProcess[str] = rec._run(  # noqa: SLF001
        work, tip, nx_dir=nx_dir, log=log,
        env={"CODEX_THREAD_ID": "019b0000-0000-7000-8000-0000000000aa", "FAKE_NX_RECORD_STATUS": "PUSH_RECORD_UNSTAMPED no session"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (record,) = rec._records(log)  # noqa: SLF001
    (commitment,) = rec._opt(record, "--claim-sha256")  # noqa: SLF001
    (call,) = [line for line in proc.stderr.splitlines() if "ci_push_claim(base=" in line]
    code = re.search(r'code="([0-9a-f]{32})"', call)
    assert code is not None and f'sha="{tip}"' in call, call
    return tip, base, commitment, code.group(1)


def row_a_claimed_codex_push_makes_its_thread_the_owner_who_is_mailed_acks_and_clears_on_green(world: World) -> None:
    """nexus-o5x5r end to end: the real script's push (no stamp, a commitment, a code on its stderr), the claim the Python tool
    writes and the Java engine parses, a red on the tip, the thread (an ephemeral identity on no roster) named the owner with the
    leader next up, the engine's one notice in its mailbox, and the two answers the notice names: the mail's own ``tuple_ack``, and
    the board ``ack`` posted through ``tuple_out`` with the notice's own nonce, under the thread's in-memory token (the calls a Codex
    thread makes, not ``nx ci ack``); then the clear on green."""
    import hashlib  # noqa: PLC0415

    with _scene(world, members=("beta",), ephemerals=("eph",), uuid_sessions=True) as s:
        eph = s.actors["eph"]
        p0, base, commitment, code = _real_script_push(world)
        assert hashlib.sha256(code.encode()).hexdigest() == commitment, "the printed code is the one the record committed to"
        _script_record(s, p0, base, commitment)
        said = _claim(s, eph, p0, code)
        assert said.startswith("CLAIM RECORDED") and "stamped by " + eph.identity in said and code not in said, said
        s.verdict(p0, "failure")
        (first,) = s.wait_for_rows(1)
        kind, body, dims = first
        assert (kind, dims["sha"], body["reason"], body["owner"], body["next"]) == ("owner", p0, "earliest_suspect", eph.identity, _alpha(s)), first
        assert eph.identity not in _roster(s), "the owner is on no roster: a claimed ephemeral owns without joining"
        (notice,) = s.mail_for(eph.identity)
        text = notice.body or ""
        assert notice.dims["from"] == "engine" and p0 in text and "earliest suspect" in text
        found = re.search(r'nonce="(ack-' + p0[:12] + r'-[0-9a-z]+)"', text), re.search(r'nonce="(disclaim-' + p0[:12] + r'-[0-9a-z]+)"', text)
        assert all(found), f"the notice names a concrete ack and disclaim nonce, the episode in each: {text}"
        ack_nonce, disclaim_nonce = found[0].group(1), found[1].group(1)
        assert ack_nonce != disclaim_nonce
        assert eph.token_file is not None
        with _as_actor(eph.token_file):
            mail = s.store.in_(f"mailbox/{eph.identity}", {"to": eph.identity}, claimant="journey-thread", lease_s=60)
            assert mail is not None, "the notice is claimable from the thread's own mailbox"
            s.store.ack(mail[1], "journey-thread")   # the mail's own tuple_ack: it does not answer the board
            assert not [r for r in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=50) if r.dims.get("kind") == "ack"]
            # nexus-gpuil: the real ci_owner_ack tool, as the mail-woken turn calls it, with the notice's own base, sha and nonce. The nonce the
            # engine's notice names is the one the tool computes from the owner row's episode, or it would refuse here.
            from nexus import ci_push_gate  # noqa: PLC0415
            from nexus.mcp import ci_owner_ack  # noqa: PLC0415

            import httpx  # noqa: PLC0415

            supported = httpx.get(f"{s.world.base_url}/version", timeout=10).json().get("ci_wake_ack_supported") is True
            deps = ci_owner_ack.Deps(thread=lambda: "journey-thread", identity=lambda: eph.identity, is_child=lambda: False,
                                     held_by=lambda: "", store=lambda: s.store, resolver=ci_push_gate.default_resolver,
                                     wake_ack_supported=lambda: supported)
            assert ci_owner_ack.episode_nonce(p0, body["episode_at"]) == ack_nonce, "the tool computes the nonce the engine's notice names"
            stale = ack_nonce.rsplit("-", 1)[0] + "-" + _b36(int(ack_nonce.rsplit("-", 1)[1], 36) - 1000)
            # each control is isolated: the stale nonce is the only wrong thing in the first, the sha (its nonce built from itself) in the second
            refusals = [ci_owner_ack.ack(s.topic, p0, stale, deps), ci_owner_ack.ack(s.topic, _sha(0xDEAD), "ack-" + _sha(0xDEAD)[:12] + "-"
                                                                                       + ack_nonce.rsplit("-", 1)[1], deps)]
            assert "episode" in refusals[0] and "not a tip" in refusals[1] and all(x.startswith("ci_owner_ack refused") for x in refusals), refusals
            assert not [r for r in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=50) if r.dims.get("kind") == "ack"], \
                "a refusal writes nothing"
            said_ack = ci_owner_ack.ack(s.topic, p0, ack_nonce, deps)
            if supported:
                assert said_ack.startswith("ACKED ") and eph.identity in said_ack, said_ack
                assert ci_owner_ack.ack(s.topic, p0, ack_nonce, deps).startswith("ACKED "), "the same nonce again"
                # the hand ack with the notice's own nonce, after the wake ack: the wake ack is under nonce + -wake, so no NonceReuseConflict
                s.store.out(s.owner_subspace, {"topic": f"{s.topic}--owner"}, {"kind": "ack", "sha": p0}, nonce=ack_nonce)
            else:   # this engine predates wake acks: the tool writes nothing, and the owner acks by hand with the notice's own nonce
                assert said_ack == "ci_owner_ack refused: engine predates wake acks", said_ack
                assert not [r for r in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=50) if r.dims.get("kind") == "ack"]
                s.store.out(s.owner_subspace, {"topic": f"{s.topic}--owner"}, {"kind": "ack", "sha": p0}, nonce=ack_nonce)
        acks = [r for r in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=50) if r.dims.get("kind") == "ack"]
        assert len(acks) == (2 if supported else 1) and all(a.dims["sha"] == p0 and a.dims["from"] == eph.identity for a in acks), acks
        assert sorted(str(a.dims.get("via")) for a in acks) == (["None", "wake"] if supported else ["None"]), acks
        # nexus-gpuil: no client can write the engine's own mark on the owner subspace, the row the tool trusts: a peer under its own token,
        # and a tenant token with no identity at all.
        for n, token in enumerate((s.actors["beta"].token_file, s.world.tmp / "no-such-token")):   # a peer; a tenant token with no identity
            assert token is not None
            refused_by = ""
            with _as_actor(token):
                try:
                    s.store.out(s.owner_subspace, {"topic": f"{s.topic}--owner"}, {"kind": "owner", "from": "engine", "sha": p0},
                                json.dumps({"owner": s.actors["beta"].identity, "episode_at": "2026-12-21T00:00:00Z", "reason": "earliest_suspect"}),
                                nonce=f"forged-{n}")
                except Exception as exc:  # noqa: BLE001 -- the engine's refusal is what is asserted
                    refused_by = str(exc)
            assert "reserved_dim" in refused_by or "engine alone" in refused_by, f"a client wrote from=engine on the owner subspace: {refused_by!r}"
        s.verdict(p0, "success")
        rows = s.wait_for_rows(2)
        assert [k for k, _, _ in rows] == ["owner", "clear"], [(k, b.get("reason")) for k, b, _ in rows]
        left = [r for r in s.store.rd(f"mailbox/{eph.identity}", {"to": eph.identity}, n=20) if r.dims.get("from") == "engine"]
        assert left == [], "the one notice was acked, and the clear sent none"


def row_a_codex_push_with_a_commitment_nobody_claimed_goes_to_the_leader_as_unclaimed(world: World) -> None:
    """The unclaimed Codex push: a commitment in the record, no claim row. The leader owns the red with ``codex_push_unclaimed``
    and no mail goes anywhere. A push with no commitment (a record from an older script) is still ``no_record``."""
    import hashlib  # noqa: PLC0415

    with _scene(world, members=("beta",), uuid_sessions=True) as s:
        p0, p1 = _sha(0xC11), _sha(0xC12)
        _script_record(s, p0, _sha(0x1), hashlib.sha256(CODE.encode()).hexdigest())
        s.verdict(p0, "failure")
        (first,) = s.wait_for_rows(1)
        assert (first[1]["reason"], first[1]["owner"]) == ("codex_push_unclaimed", _alpha(s)), first
        s.verdict(p0, "success")
        s.wait_for_rows(2)
        _script_record(s, p1, p0, None)
        s.verdict(p1, "failure")
        rows = s.wait_for_rows(3)
        assert (rows[2][1]["reason"], rows[2][1]["owner"]) == ("no_record", _alpha(s)), rows[2]


ROWS = (
    row_no_record_a_red_tip_with_no_push_record_hands_the_red_to_the_leader_not_the_earliest_suspect,
    row_chain_gap_a_break_in_the_push_chain_gives_the_red_to_the_leader,
    row_owner_not_live_a_lapsed_earliest_suspect_hands_the_red_to_the_leader,
    row_owner_unleased_a_desktop_earliest_suspect_hands_the_red_to_the_leader,
    row_stamper_error_an_evaluation_that_throws_posts_the_leader_with_no_next_up,
    row_escalated_an_unacknowledged_red_is_handed_on_once_and_then_escalated_by_the_deadline_timer,
    row_owner_not_member_an_earliest_suspect_who_is_not_in_the_group_hands_the_red_to_the_leader,
    row_check_hold_and_record_push_commands_run_against_the_engine_with_an_open_red,
    row_record_push_joins_an_outsider_seat_so_its_red_is_its_own_not_the_leaders,
    row_record_push_does_not_join_an_ephemeral_caller_and_still_writes_the_record,
    row_a_claimed_codex_push_makes_its_thread_the_owner_who_is_mailed_acks_and_clears_on_green,
    row_a_codex_push_with_a_commitment_nobody_claimed_goes_to_the_leader_as_unclaimed,
)
