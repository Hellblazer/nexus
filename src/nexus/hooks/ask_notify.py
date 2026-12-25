# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send a blocking ask on the threads board to the user's own notification URL, once per ask id and version.

Off unless the user's ``conexus.json`` sets ``ask_notify_url``. It is not a hook registration: the T2 client calls
:func:`board_written` after every write it lands (``HttpMemoryStore.put`` and ``put_replacing``), so the MCP tool, the
CLI and Codex are all covered and the writing session has nothing to remember.

Two processes. The writer only parses what it wrote and, when the ``threads`` entry holds a blocking ask with no
``after:`` line, starts ``python -m nexus.hooks.ask_notify <title>`` detached: the URL is never on a command line, and
the board write never waits and never fails because of this. The child reads the entry back, and for each such ask that
has no notice record (and no sent answer) it writes the record to the T2 project ``ask-notices``, titled
``<ask id>/<version>``, then sends. A send that fails removes the record, so the next write of the entry tries again,
and logs ``ask_notify_failed`` to ``hook.log``. The URL is never logged: an ntfy topic is a secret.

An ask block the board cannot read as written (a bad id, lines split off by a thread field, a ``blocking:`` that is
neither yes nor no) is not sent; the writer's process logs ``ask_notify_unreadable`` for it.

The record is what makes it once: an unchanged rewrite, a retitled entry and a rewrite from another machine all find it.
Two writes of the same new ask within the second the child takes to start can send twice.

The URL forms: ``ntfy://host/topic?title=..&click=..`` publishes text with ntfy's headers over HTTPS; any other URL
gets the notification as a JSON POST.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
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
#: The delays before the second and third attempts, in seconds.
RETRY_DELAYS_S: "tuple[float, ...]" = (5.0, 15.0)
SEND_TIMEOUT_S = 10.0
_MAX_QUESTION = 400


def _log() -> Any:
    import structlog  # noqa: PLC0415 -- the writer imports this module on a board write only

    return structlog.get_logger("nexus.hooks.ask_notify")


def blocking_asks(title: str, content: str) -> "list[Any]":
    """The asks of a threads entry that wait on the user now: ``blocking: yes`` and no ``after:`` condition."""
    from nexus.console.threads import parse_session  # noqa: PLC0415 -- a board write only

    return [a for t in parse_session(title, content).threads for a in t.asks if a.blocking and not a.conditional]


def _log_unreadable(title: str, content: str) -> None:
    """Log each ask block that may have meant to block and cannot be read so: nothing is sent for it."""
    from nexus.console.threads import parse_session  # noqa: PLC0415 -- a board write only

    for thread in parse_session(title, content).threads:
        rejected = [(u.id, u.reason) for u in thread.unopened]
        rejected += [
            (a.id, "its blocking: line holds neither yes nor no")
            for a in thread.asks if "blocking" in a.bad_values and not a.conditional
        ]
        for ask_id, reason in rejected:
            _log().warning("ask_notify_unreadable", entry=title, ask=ask_id, reason=reason)


def board_written(project: str, title: str, content: str) -> bool:
    """Called after a T2 write landed: start the sender when the write holds an ask to send. Never raises, never waits."""
    if project != BOARD_PROJECT:
        return False
    try:
        if ask_notify_url() is None:
            return False
        _log_unreadable(title, content)
        return bool(blocking_asks(title, content)) and _spawn(title)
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


def _send(request: urllib.request.Request, sleep: Callable[[float], None]) -> "str | None":
    """None when the sink took it, else why not (never the URL). A connection error, a 429 and a 5xx are tried again."""
    opener = urllib.request.build_opener(_NoRedirect)
    why = ""
    for attempt, delay in enumerate((0.0, *RETRY_DELAYS_S)):
        if attempt:
            sleep(delay)
        try:
            with opener.open(request, timeout=SEND_TIMEOUT_S):  # noqa: S310 -- the user's own configured URL
                return None
        except urllib.error.HTTPError as exc:
            why = f"HTTP {exc.code}"
            if exc.code != 429 and exc.code < 500:
                break
        except Exception as exc:  # noqa: BLE001 -- the message can name the URL; the type cannot
            why = type(exc).__name__
    return why


def _answered(memory: Any, ask: Any) -> bool:
    from nexus.console.threads import answer_titles, record_status  # noqa: PLC0415

    return any(record_status(memory.get(project="asks", title=t) or {}) == "sent" for t in answer_titles(ask))


def deliver(title: str, *, url: str, memory: Any, sleep: Callable[[float], None] = time.sleep) -> None:
    """Send each waiting ask of the entry titled *title* that has no notice record. *memory* is the T2 memory store."""
    row = memory.get(project=BOARD_PROJECT, title=title)
    if row is None:
        _log().warning("ask_notify_entry_gone", entry=title)
        return
    for ask in blocking_asks(title, str(row.get("content", ""))):
        record = f"{ask.id}/{ask.version}"
        fields = {"entry": title, "ask": ask.id, "version": ask.version}
        claimed = False
        try:
            if memory.get(project=NOTICE_PROJECT, title=record) is not None or _answered(memory, ask):
                continue
            memory.put(
                project=NOTICE_PROJECT, title=record, content=f"blocking ask {ask.id} of {title}: notification sent",
                ttl=NOTICE_TTL_DAYS, agent="ask-notify",
            )
            claimed = True
        except Exception as exc:  # noqa: BLE001 -- a second notification is better than none
            _log().warning("ask_notify_record_failed", error=f"{type(exc).__name__}: {exc}", **fields)
        why = _send(build_request(url, title, ask), sleep)
        if why is None:
            _log().info("ask_notify_sent", **fields)
            continue
        _log().error("ask_notify_failed", error=why, **fields)
        if claimed:
            try:
                memory.delete(project=NOTICE_PROJECT, title=record)
            except Exception as exc:  # noqa: BLE001 -- the ask then stays unsent until its record expires
                _log().error("ask_notify_record_kept", error=f"{type(exc).__name__}: {exc}", **fields)


def main(argv: "list[str]") -> int:
    """The detached child: ``argv`` is the entry's title. Exit 0 unless the arguments are wrong."""
    if len(argv) != 1:
        return 2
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
