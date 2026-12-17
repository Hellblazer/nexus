# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx ci record-push --join-group NAME``: a seat that pushes joins the group that serves the push's base.

The owner of a red is the pusher of the earliest suspect only when that pusher is on the roster of the live group serving the
base (RDR-252, ``owner_not_member`` otherwise: the leader takes the red and the pusher's own ``nx ci ack`` is refused).
Pushing joined no one, so a seat that never ran ``nx group join`` lost its own reds. The push script passes the group's name
(the engine has no lookup from a base to its group), and the command joins the caller after the record is written.

Rules, each a test in ``tests/test_ci_record_push_join.py``:

* Only the caller itself, a seat, and only a live group that serves the base. An ephemeral or delegated identity, no identity,
  a group that is gone or serves something else, and a caller already on the roster are all silent: nothing is asked of the
  engine that the answer does not need, and no line is printed.
* One line when it joins (``PUSH_GROUP_JOINED``) and one when it could not (``PUSH_GROUP_JOIN_FAILED``). Nothing here raises
  and nothing here holds the push: the push has landed and its record is already written.
* Bounded: a short per-call timeout on the client and one budget for the whole join (:data:`JOIN_BUDGET_S`), checked between
  calls, because the push script stops the whole command at ``NX_PUSH_RECORD_TIMEOUT_S`` and would report a record that was
  written as failed.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from nexus import ci_push_record

__all__ = ["CLIENT_TIMEOUT_S", "JOIN_BUDGET_S", "join_push_group"]

#: The seconds one engine call of the join may take.
CLIENT_TIMEOUT_S = 3.0
#: The seconds the whole join may take (read the roster, the kind, the group, then join), checked between the calls.
JOIN_BUDGET_S = 6.0
#: The longest failure reason a warning line carries.
_REASON_MAX = 200


def _failed(group: str, reason: str) -> str:
    text = ci_push_record.clean_reason(reason)[:_REASON_MAX].rstrip() or "unknown error"
    return f"PUSH_GROUP_JOIN_FAILED {group}: {text} (the push stands)"


def join_push_group(make_client: Callable[[], Any], group: str, base: str, identity: str, *,
                    clock: Callable[[], float] = time.monotonic) -> str:
    """The status line for joining *identity* to *group* as the group serving *base*, or "" when there is nothing to say.

    *make_client* builds the engine client (a ``GroupsClient``; it is called only when *identity* is not empty, and the client
    is closed here). *identity* is the caller's own id: the engine fences the join to the caller's own token, so no other
    identity can be joined through this. Never raises."""
    if not identity:
        return ""
    client: Any = None
    try:
        deadline = clock() + JOIN_BUDGET_S

        def step() -> None:
            if clock() > deadline:
                raise TimeoutError(f"the join ran past its {JOIN_BUDGET_S:g}s budget")

        client = make_client()
        step()
        if any(row.get("group") == group for row in client.memberships(identity)):
            return ""
        step()
        if client.identity(identity).get("kind") != "seat":
            return ""   # the engine refuses anything but a seat (seat_required); there is nothing to try
        step()
        from nexus.auras.load_gate import group_is_live  # noqa: PLC0415 -- deferred: leaf import cost on the push path

        record = client.record(group)   # a nexus.groups.GroupRecord: it has the fields group_is_live reads
        if record is None or base not in record.serves or not group_is_live(record, datetime.now(timezone.utc)):
            return ""
        step()
        client.join(identity, group)
        return (f"PUSH_GROUP_JOINED {group} {identity} (the next red on a suspect of yours is yours; "
                "the group's aura loads after /mcp reconnect)")
    except Exception as exc:  # noqa: BLE001 -- the push has landed: whatever went wrong is one warning line
        return _failed(group, f"{type(exc).__name__}: {exc}")
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001, S110 -- closing a client that failed to open
                pass
