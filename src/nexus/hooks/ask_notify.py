# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send a blocking ask on the threads board to the user's own notification URL.

Off unless the user's ``conexus.json`` sets ``ask_notify_url``. It is not a hook registration: the T2 client calls
:func:`board_written` after each board write it lands (``HttpMemoryStore.put``, ``put_replacing``, ``put_or_merge`` and
``merge_memories``), so the MCP tool, the CLI and Codex are all covered and the writing session has nothing to remember.
Imports and restores of rows are not announced.

Two processes. The writer only parses what it wrote and, when the ``threads`` entry holds a blocking ask with no
``after:`` line, starts ``python -m nexus.hooks.ask_notify <title>`` detached: the URL is never on a command line, and
the board write never waits and never fails because of this. An ask block the board cannot read as written (a bad id,
lines split off by a thread field, a ``blocking:`` that is absent or neither yes nor no) is not sent; the writer's
process logs ``ask_notify_unreadable`` for it.

The child, once per push:

* One push is one **asker, ask id and question** (the asker is the entry's ``identity:``, or its title without one).
  Rewording anything else is the same push, and moves the record to the new wording's version, so that an answer to it is
  seen. An ask that was answered and is written again under the same question is a new one.
* It waits :data:`SETTLE_S` before reading the entry, so writes made close together send their latest wording.
* It claims the ask with a ``pending`` record in the T2 project ``ask-notices`` holding its own token and a lease, reads
  the record back after :data:`CONFIRM_S` (children that woke together all write; the last one holds it), sends, and only
  then marks the record ``sent``.
* A send that fails is retried for about half an hour, reading the entry again each time: an ask that was removed,
  answered or reworded is dropped. A redirect or a 4xx other than 429 is given up at once. A claim whose holder died
  runs out; a child started by a later write takes it over. A holder whose claim was taken over sends nothing more.
* It ends at :data:`DEADLINE_S`. A send given up removes the record, so the next write of the entry tries again, and logs
  ``ask_notify_failed`` to ``hook.log``. The URL is never logged: an ntfy topic is a secret.

The URL forms: ``ntfy://host/topic?title=..&click=..`` publishes text with ntfy's headers over HTTPS; any other URL
gets the notification as a JSON POST.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

try:
    from nexus.hooks._audience import ask_notify_url
except Exception:  # noqa: BLE001 -- a reader that cannot be imported sends nothing
    def ask_notify_url() -> "str | None":  # type: ignore[misc]
        return None

BOARD_PROJECT = "threads"
NOTICE_PROJECT = "ask-notices"
#: A read extends it, and every rewrite of an entry that still holds the ask reads it.
NOTICE_TTL_DAYS = 90
#: The child's wait before it reads the entry, in seconds: writes of one decision made close together are one push.
SETTLE_S = 10.0
#: Between writing a claim and reading it back.
CONFIRM_S = 2.0
#: The waits before the second and later attempts, in seconds; about half an hour in all.
RETRY_DELAYS_S: "tuple[float, ...]" = (5.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0, 600.0)
#: What a claim's lease holds beyond the holder's next wait: the reads and sends of one round.
LEASE_MARGIN_S = 90.0
#: The child's whole life, in seconds.
DEADLINE_S = 2400.0
SEND_TIMEOUT_S = 10.0
_MAX_QUESTION = 400
#: A line the board parser reads as ``ask:``.
_ASK_LINE = re.compile(r"^[ \t]*ask[ \t]*:", re.IGNORECASE | re.MULTILINE)


def _log() -> Any:
    import structlog  # noqa: PLC0415 -- the writer imports this module on a board write only

    return structlog.get_logger("nexus.hooks.ask_notify")


def _asks(title: str, content: str) -> "tuple[list[Any], list[tuple[str, str]]]":
    """``(asks that wait on the user now, (id, why) of each block that cannot be read as written)``.

    Waiting is ``blocking: yes`` with no ``after:`` condition. A ``blocking:`` line that is absent, or whose first value
    is neither yes nor no, is unreadable: it is never sent, whatever a repeated line says.
    """
    from nexus.console.threads import parse_session  # noqa: PLC0415 -- a board write only

    waiting: "list[Any]" = []
    unreadable: "list[tuple[str, str]]" = []
    for thread in parse_session(title, content).threads:
        unreadable += [(u.id, u.reason) for u in thread.unopened]
        for ask in thread.asks:
            if ask.conditional:
                continue
            if "blocking" in ask.bad_values:
                unreadable.append((ask.id, "its blocking: line holds neither yes nor no"))
            elif "blocking" in ask.missing:
                unreadable.append((ask.id, "it has no blocking: line"))
            elif ask.blocking:
                waiting.append(ask)
    return waiting, unreadable


def blocking_asks(title: str, content: str) -> "list[Any]":
    """The asks of a threads entry that wait on the user now."""
    return _asks(title, content)[0]


def record_title(ask: Any) -> str:
    """The notice record of *ask*: ``<asker>/<ask id>/<hash of the question>``; the asker is the entry's ``identity:``,
    or the entry's title when it has none."""
    digest = hashlib.sha256(" ".join(ask.question.split()).encode()).hexdigest()[:16]
    return "/".join((ask.identity or ask.entry, ask.id, digest))


def may_announce(content: str) -> bool:
    """Whether a write that must first read its row back (the merges) is worth that read: *content* holds an ``ask:``
    line and the setting is on."""
    if _ASK_LINE.search(content) is None:
        return False
    try:
        return ask_notify_url() is not None
    except Exception:  # noqa: BLE001 -- a merge that landed never fails on a settings read
        return False


def board_written(project: str, title: str, content: str) -> bool:
    """Called after a T2 write landed: start the sender when the write holds an ask to send. Never raises, never waits."""
    if project != BOARD_PROJECT:
        return False
    try:
        if ask_notify_url() is None:
            return False
        waiting, unreadable = _asks(title, content)
        for ask_id, reason in unreadable:
            _log().warning("ask_notify_unreadable", entry=title, ask=ask_id, reason=reason)
        return bool(waiting) and _spawn(title)
    except Exception as exc:  # noqa: BLE001 -- the board write already landed and must stay a success
        _log().warning("ask_notify_hook_failed", entry=title, error=f"{type(exc).__name__}: {exc}")
        return False


def _spawn(title: str) -> bool:
    from nexus.hooks import work_reap_child  # noqa: PLC0415 -- a board write only

    return work_reap_child.spawn_detached("nexus.hooks.ask_notify", title)


def _clean(text: str, limit: int) -> str:
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 3] + "..."


def build_request(url: str, entry: str, ask: Any) -> urllib.request.Request:
    """The POST for *ask* of the entry titled *entry*. An HTTP header takes no line break and no non-ASCII text."""
    title = _clean(f"Blocking ask from {entry}: {ask.id}", 200)
    message = _clean(ask.question, _MAX_QUESTION) or ask.id
    if ask.thread and ask.thread != entry:
        message += f"\n({_clean(ask.thread, 120)})"
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "ntfy":
        body = {"title": title, "message": message, "entry": entry, "ask": ask.id, "version": ask.version}
        return urllib.request.Request(
            url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST",
        )
    query = dict(urllib.parse.parse_qsl(parsed.query))
    if query.get("title"):
        title = f"{query['title']}: {title}"
    headers = {"Title": title.encode("ascii", "replace").decode(), "Priority": "4", "Tags": "raised_hand"}
    if query.get("click"):
        headers["Click"] = query["click"]
    target = urllib.parse.urlunsplit(("https", parsed.netloc, parsed.path, "", ""))
    return urllib.request.Request(target, data=message.encode(), headers=headers, method="POST")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib follows a redirected POST as a GET, which would read as sent with nothing delivered."""

    def redirect_request(self, *_a: Any, **_kw: Any) -> None:
        return None


def _post(request: urllib.request.Request) -> "tuple[str, bool] | None":
    """None when the sink took it, else ``(why, worth trying again)``; *why* never names the URL."""
    handlers: "list[Any]" = [_NoRedirect]
    if request.type == "http":  # this machine only: a proxy would be handed the topic and the message in the clear
        handlers.append(urllib.request.ProxyHandler({}))
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=SEND_TIMEOUT_S):  # noqa: S310 -- the user's URL
            return None
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}", exc.code == 429 or exc.code >= 500
    except Exception as exc:  # noqa: BLE001 -- the message can name the URL; the type cannot
        return type(exc).__name__, True


def _answered(memory: Any, ask: Any) -> bool:
    from nexus.console.threads import answer_titles, record_status  # noqa: PLC0415

    return any(record_status(memory.get(project="asks", title=t) or {}) == "sent" for t in answer_titles(ask))


def _lease(record: "dict[str, Any]") -> float:
    value = record.get("lease_until")
    return float(value) if isinstance(value, (int, float)) else 0.0


class _Sender:
    """One child's work on one entry. Asks are held by the key :func:`record_title` gives them."""

    def __init__(
        self, title: str, *, url: str, memory: Any, sleep: Callable[[float], None], now: Callable[[], float],
    ) -> None:
        self._title, self._url, self._memory, self._sleep, self._now = title, url, memory, sleep, now
        self._owner = uuid.uuid4().hex
        self._stop_at = now() + DEADLINE_S - 30.0  # the alarm (POSIX) is the hard stop; this bound holds on Windows

    def run(self) -> None:
        self._sleep(SETTLE_S)
        asks = self._waiting()
        for delay in RETRY_DELAYS_S[:3]:
            if asks is not None:
                break
            self._sleep(delay)
            asks = self._waiting()
        if asks is None:
            _log().error("ask_notify_failed", entry=self._title, error="entry unreadable")
        if not asks:
            return
        mine, held = self._claim(asks)
        self._send(mine, asks)
        if held:
            self._take_over(held)

    # -- the entry and the records ----------------------------------------------

    def _waiting(self) -> "dict[str, Any] | None":
        """The waiting asks of the entry as it is now, or None when it cannot be read."""
        try:
            row = self._memory.get(project=BOARD_PROJECT, title=self._title)
        except Exception as exc:  # noqa: BLE001 -- an engine restart, say
            _log().warning("ask_notify_read_failed", entry=self._title, error=type(exc).__name__)
            return None
        if row is None:
            _log().warning("ask_notify_entry_gone", entry=self._title)
            return {}
        return {record_title(a): a for a in blocking_asks(self._title, str(row.get("content", "")))}

    def _record(self, key: str) -> "dict[str, Any] | None":
        row = self._memory.get(project=NOTICE_PROJECT, title=key)
        if row is None:
            return None
        try:
            record = json.loads(row.get("content", ""))
        except ValueError:
            return {}
        return record if isinstance(record, dict) else {}

    def _put(self, key: str, ask: Any, state: str, lease: float) -> None:
        record = {"state": state, "owner": self._owner, "lease_until": self._now() + lease, "version": ask.version}
        self._memory.put(
            project=NOTICE_PROJECT, title=key, content=json.dumps({**record, "entry": self._title}),
            ttl=NOTICE_TTL_DAYS, agent="ask-notify",
        )

    def _fields(self, ask: Any) -> "dict[str, str]":
        return {"entry": self._title, "ask": ask.id, "version": ask.version}

    def _is_answered(self, ask: Any) -> bool:
        try:
            return _answered(self._memory, ask)
        except Exception:  # noqa: BLE001 -- unknown reads as waiting: a second push is better than none
            return False

    # -- claim, send, take over -------------------------------------------------

    def _claim(self, asks: "dict[str, Any]") -> "tuple[list[str], dict[str, float]]":
        """``(keys this child is to send, keys another child holds and until when)``."""
        mine: "list[str]" = []
        held: "dict[str, float]" = {}
        wrote: "list[str]" = []
        for key, ask in asks.items():
            try:
                answered = self._is_answered(ask)
                record = self._record(key)
                if record is not None and record.get("state") == "sent":
                    if not self._raised_again(key, ask, record) or answered:
                        continue
                elif answered:
                    continue
                elif record is not None and record.get("state") == "pending" and _lease(record) > self._now():
                    held[key] = _lease(record)
                    continue
                self._put(key, ask, "pending", CONFIRM_S + LEASE_MARGIN_S)
                wrote.append(key)
            except Exception as exc:  # noqa: BLE001 -- a second notification is better than none
                _log().warning("ask_notify_record_failed", error=type(exc).__name__, **self._fields(ask))
                mine.append(key)
        if wrote:
            self._sleep(CONFIRM_S)
        for key in wrote:
            try:
                record = self._record(key)
            except Exception:  # noqa: BLE001 -- as above
                record = None
            if record is None or record.get("owner") == self._owner:
                mine.append(key)
            else:
                held[key] = _lease(record)  # held by another child, or already sent: looked at again after its lease
        return mine, held

    def _raised_again(self, key: str, ask: Any, record: "dict[str, Any]") -> bool:
        """For a ``sent`` record: True when the wording it holds was answered and *ask* is another one, which is news.
        An unanswered wording that was only reworded moves to *ask*'s version, the one an answer will now be keyed on."""
        old = record.get("version")
        if not old or old == ask.version:
            return False
        if _answered(self._memory, dataclasses.replace(ask, version=old)):
            return True
        self._put(key, ask, "sent", 0.0)
        return False

    def _send(self, mine: "list[str]", asks: "dict[str, Any]") -> None:
        """Send each claimed ask, retrying with backoff while it still waits on the user."""
        left = list(mine)
        known = {key: asks[key] for key in left}
        why: "dict[str, str]" = {}
        for attempt, delay in enumerate((0.0, *RETRY_DELAYS_S)):
            if not left:
                return
            if attempt:
                if self._now() + delay >= self._stop_at:
                    break
                self._drop_taken_over(left)  # before renewing: another child's claim is not written over
                self._renew(left, known, delay)
                self._sleep(delay)
                self._drop_taken_over(left)  # and after: this one may have stalled past its lease
                fresh = self._waiting()
                asks = asks if fresh is None else fresh
            for key in list(left):
                ask = asks.get(key)
                if ask is None or self._is_answered(ask):  # no longer waiting on the user
                    self._release(key)
                    left.remove(key)
                    continue
                known[key] = ask
                try:
                    failed = _post(build_request(self._url, self._title, ask))
                except Exception as exc:  # noqa: BLE001 -- a request that cannot be built will not build later
                    failed = (type(exc).__name__, False)
                if failed is None:
                    self._finish(key, ask)
                    left.remove(key)
                    continue
                why[key], again = failed
                if again:
                    _log().warning("ask_notify_retrying", error=why[key], **self._fields(ask))
                else:
                    self._give_up(key, ask, why[key])
                    left.remove(key)
        for key in left:
            self._give_up(key, known[key], why.get(key, "deadline"))

    def _drop_taken_over(self, left: "list[str]") -> None:
        for key in list(left):
            try:
                record = self._record(key)
            except Exception:  # noqa: BLE001 -- unknown reads as still held: a second push is better than none
                continue
            if record is not None and record.get("owner") != self._owner:
                left.remove(key)

    def _renew(self, left: "list[str]", known: "dict[str, Any]", delay: float) -> None:
        for key in left:
            try:
                self._put(key, known[key], "pending", delay + LEASE_MARGIN_S)
            except Exception as exc:  # noqa: BLE001 -- the lease then runs out early; a second push at worst
                _log().warning("ask_notify_record_failed", error=type(exc).__name__, **self._fields(known[key]))

    def _finish(self, key: str, ask: Any) -> None:
        _log().info("ask_notify_sent", **self._fields(ask))
        try:
            self._put(key, ask, "sent", 0.0)
        except Exception as exc:  # noqa: BLE001 -- the claim runs out and a later write sends again
            _log().warning("ask_notify_record_failed", error=type(exc).__name__, **self._fields(ask))

    def _give_up(self, key: str, ask: Any, why: str) -> None:
        _log().error("ask_notify_failed", error=why, **self._fields(ask))
        self._release(key)

    def _release(self, key: str) -> None:
        """Drop this child's claim, so that a later write sends the ask."""
        try:
            record = self._record(key)
            if record is not None and record.get("owner") == self._owner:
                self._memory.delete(project=NOTICE_PROJECT, title=key)
        except Exception as exc:  # noqa: BLE001 -- the claim's lease runs out by itself
            _log().warning("ask_notify_record_kept", entry=self._title, error=type(exc).__name__)

    def _take_over(self, held: "dict[str, float]") -> None:
        """Another child holds these. If it dies its lease runs out, and no further write may come to start a new one.
        Claiming again settles each: still held is left, abandoned is sent, sent has its record follow the wording."""
        wait = max(0.0, max(held.values()) - self._now()) + 1.0
        if self._now() + wait >= self._stop_at:
            return
        self._sleep(wait)
        asks = self._waiting() or {}
        mine, _held = self._claim({key: ask for key, ask in asks.items() if key in held})
        self._send(mine, asks)


def deliver(
    title: str, *, url: str, memory: Any, sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> None:
    """Send what waits on the user in the entry titled *title*. *memory* is the T2 memory store; *now* is wall-clock time,
    which a lease is compared with across processes and machines."""
    _Sender(title, url=url, memory=memory, sleep=sleep, now=now).run()


def main(argv: "list[str]") -> int:
    """The detached child: ``argv`` is the entry's title. Exit 0 unless the arguments are wrong."""
    if len(argv) != 1:
        return 2
    if hasattr(signal, "alarm"):  # POSIX: the child never outlives its deadline; Windows relies on the loop and timeouts
        signal.alarm(int(DEADLINE_S))
    try:
        from nexus._hook_runtime._io import configure_hook_logging  # noqa: PLC0415 -- child process only

        configure_hook_logging()
    except Exception:  # noqa: BLE001 -- no log file, still send
        pass
    try:
        url = ask_notify_url()
        if url is None:
            return 0
        from nexus.db.t2.http_memory_store import HttpMemoryStore  # noqa: PLC0415 -- child process only

        deliver(argv[0], url=url, memory=HttpMemoryStore())
    except Exception as exc:  # noqa: BLE001 -- a detached child has nobody to raise to
        _log().error("ask_notify_failed", entry=argv[0], error=type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
