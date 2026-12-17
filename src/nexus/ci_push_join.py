# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx ci record-push --join-group NAME``: a seat that pushes joins the group that serves the push's base.

The owner of a red is the pusher of the earliest suspect only when that pusher is on the roster of the live group serving the
base (RDR-252, ``owner_not_member`` otherwise: the leader takes the red and the pusher's own ``nx ci ack`` is refused).
Pushing joined no one, so a seat that never ran ``nx group join`` lost its own reds. The push script passes the group's name
(the engine has no lookup from a base to its group), and the command joins the caller after the record is written.

Rules, each a test in ``tests/test_ci_record_push_join.py``:

* Only the caller itself, a seat, and only a live group that serves the base. An ephemeral or delegated identity, no identity
  and a caller already on the roster are silent. A group that is missing, disbanded or does not serve the base is a
  configuration fault, not a case to pass over: one ``PUSH_GROUP_NOT_JOINED`` line for standard error, so a renamed group does
  not turn the join off unseen.
* One status line when it joins (``PUSH_GROUP_JOINED``), when it could not (``PUSH_GROUP_JOIN_FAILED``, which a bad group name
  also is) and when it did not try for want of time (``PUSH_GROUP_JOIN_SKIPPED``). Nothing here raises and nothing here holds
  the push: the push has landed and its record is already written.
* Bounded, against the push script's own stop of the whole command (``NX_PUSH_RECORD_TIMEOUT_S``, 20 s by default, after which
  it reports a record that was written as failed): the join starts only when the command has run at most
  :data:`START_LATEST_S` (5 s), is cut to what is left of :data:`COMMAND_BUDGET_S` (14 s, so the command ends well inside the
  script's 20 s) and to :data:`JOIN_BUDGET_S` (6 s) at most, checked before each of its calls, and each call has a
  :data:`CLIENT_TIMEOUT_S` (3 s) timeout on the client (httpx applies it to each phase of a call and the fenced join may resend
  once on a 401, so the budget is not a hard wall: the worst case past it is one call in flight).
"""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, NamedTuple

from nexus import ci_push_record

__all__ = ["CLIENT_TIMEOUT_S", "COMMAND_BUDGET_S", "JOIN_BUDGET_S", "START_LATEST_S", "JoinResult", "join_push_group"]

#: The seconds one engine call of the join may take.
CLIENT_TIMEOUT_S = 3.0
#: The seconds the whole join may take (read the roster, the kind, the group, then join), checked between the calls.
JOIN_BUDGET_S = 6.0
#: The join is not started when the command has already run longer than this, in seconds.
START_LATEST_S = 5.0
#: The seconds the whole command (record and join) should stay inside; the script stops it at 20 by default.
COMMAND_BUDGET_S = 14.0
#: The longest failure reason a warning line carries.
_REASON_MAX = 200


class JoinResult(NamedTuple):
    """What the join has to say: *line* for standard output (a status line, or empty) and *note* for standard error (or empty)."""

    line: str = ""
    note: str = ""


def _failed(group: str, reason: str) -> JoinResult:
    text = ci_push_record.clean_reason(reason)[:_REASON_MAX].rstrip() or "unknown error"
    return JoinResult(f"PUSH_GROUP_JOIN_FAILED {clean_name(group)}: {text} (the push stands)")


def clean_name(group: str) -> str:
    """*group* as one short printable token for a status line (a bad name is echoed cut and cleaned, never raw)."""
    return ci_push_record.clean_reason(group)[:64].replace(" ", "_") or "(empty)"


def join_push_group(make_client: Callable[[], Any], group: str, base: str, identity: str, *, elapsed: float = 0.0,
                    clock: Callable[[], float] = time.monotonic) -> JoinResult:
    """What to say about joining *identity* to *group* as the group serving *base*; empty when there is nothing to say.

    *make_client* builds the engine client (a ``GroupsClient``; it is called only when *identity* is not empty and the name and
    the time are right, and the client is closed here). *identity* is the caller's own id: the engine fences the join to the
    caller's own token, so no other identity can be joined through this. *elapsed* is how long the command has run so far.
    Never raises."""
    if not identity:
        return JoinResult()
    from nexus.groups import GROUP_NAME  # noqa: PLC0415 -- deferred: the HTTP client module is not needed to import this one

    if not GROUP_NAME.fullmatch(group):
        return _failed(group, "not a group name (a letter or digit, then letters, digits, '.', '_' or '-', at most 64)")
    if elapsed > START_LATEST_S:
        return JoinResult(f"PUSH_GROUP_JOIN_SKIPPED {group}: the record took {elapsed:.0f}s, and the join starts only inside "
                          f"{START_LATEST_S:g}s so the push script's own limit is not reached (the push stands)")
    client: Any = None
    try:
        budget = max(0.0, min(JOIN_BUDGET_S, COMMAND_BUDGET_S - elapsed))
        deadline = clock() + budget

        def step() -> None:
            if clock() > deadline:
                raise TimeoutError(f"the join ran past its {budget:g}s budget")

        client = make_client()
        step()
        if any(row.get("group") == group for row in client.memberships(identity)):
            return JoinResult()
        step()
        if client.identity(identity).get("kind") != "seat":
            return JoinResult()   # the engine refuses anything but a seat (seat_required); there is nothing to try
        step()
        from nexus.auras.load_gate import group_is_live  # noqa: PLC0415 -- deferred: leaf import cost on the push path

        record = client.record(group)   # a nexus.groups.GroupRecord: it has the fields group_is_live reads
        why = ""
        if record is None:
            why = "there is no such group"
        elif not group_is_live(record, datetime.now(timezone.utc)):
            why = "the group is disbanded"
        elif base not in record.serves:
            why = f"the group serves {', '.join(record.serves) or 'nothing'}, not {base}"
        if why:
            return JoinResult(note=f"PUSH_GROUP_NOT_JOINED {group}: {why} (no group joins this push)")
        step()
        client.join(identity, group)
        return JoinResult(f"PUSH_GROUP_JOINED {group} {identity} (on the roster: a red whose earliest suspect is yours comes to you; "
                          "reconnect /mcp to load the group's aura)")
    except Exception as exc:  # noqa: BLE001 -- the push has landed: whatever went wrong is one warning line
        return _failed(group, f"{type(exc).__name__}: {exc}")
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001, S110 -- closing a client that failed to open
                pass
