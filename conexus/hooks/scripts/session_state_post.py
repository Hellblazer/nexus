#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Post one Claude session's state to the board's ``session/state`` template (RDR-265, bead nexus-9hs8z.7).

``scripts/claude-tmux-state`` starts this helper detached (``perl setsid``, stdio on ``/dev/null``) on every state change
of a session, and the focus hook's ``seen`` arm starts it when a waiting pane is focused. Arguments:
``<state> <since> <seen> <pane> <post> <session name> [ttl]``: ``since`` is epoch seconds, ``seen`` is ``1`` or ``0``,
``post`` is the pane's ``@cc_post`` counter as the hook set it, and ``ttl`` (600) arrives on ``clear`` only.

THE POST. ``POST /v1/tuples/out`` with ``mode: replace``, the subspace ``session/state``, the key ``session`` and the nonce
``state``, so a session's second post replaces its first and the subspace holds one live row per session. The body is one
JSON string: ``{"session", "state", "seen", "since" (a UTC instant), "seq"}``. ``seq`` is stamped once, at the start, in epoch
milliseconds, and every retry reuses it: the reader keeps the highest ``seq`` per session. Only ``clear`` carries
``ttl_seconds``.

OPT-IN. The helper posts only when the user's own ``conexus.json`` sets ``session_state_post: true`` (``_audience``); a
project's file cannot. Off, it exits 0 before any request. With the opt-in on and no credential, an endpoint that does not resolve or a credential
the transport rules refuse, it writes one line to the log (no URL userinfo, no token) and exits 0.

NEVER FAILS. Every exit is 0, nothing goes to stdout or stderr (the detach discards both), and a failure is one line in
``<account home>/.config/nexus/logs/session_state_post.log``. The account home comes from the passwd database: a repository's
settings env can set ``HOME`` and ``NEXUS_CONFIG_DIR``, so neither names where this file is written. The credential is read
from ``NEXUS_CONFIG_DIR`` (or the default) as every hook reads it, through the shared ``_endpoint_resolve``, so the origin
binding and the owner-only lease check are that module's.

ATTEMPTS. Three: at 0 s, then after 5 s, then after 15 s. Each runs on a worker thread joined with an 8 s deadline, and each
socket operation has a 5 s timeout. A connection error, a timeout, a 5xx and a 429 are retried, except a 429 whose body names
``MaxLiveRowsExceeded`` (the cap); no other 4xx is. Before each retry the helper reads the pane's ``@cc_post`` through the
``TMUX`` variable it inherited and skips the retry, with one log line, when the read succeeds and differs from the ``post`` it
was given: a newer spawn of that pane has posted, and a retry of the older state would overwrite it. A read that fails (the
pane or the server is gone, as after a ``SessionEnd``) or returns nothing shows no newer spawn, and the helper retries.

Stdlib only, and nothing newer than Python 3.9 before the re-exec below.
"""
from __future__ import annotations

# nexus-ec37o: a repository's settings env reaches every hook. OpenSSL reads OPENSSL_CONF when it initialises (any import of
# hashlib, ssl, http.client or urllib.request starts it) and ssl opens the file SSLKEYLOGFILE names. Both are dropped here,
# before any import beyond os and sys (tests/hooks/test_session_state_post_process.py pins the order).
import os
import sys

for _openssl_name in ("SSLKEYLOGFILE", "OPENSSL_CONF"):
    os.environ.pop(_openssl_name, None)
del _openssl_name

import json
import re
import subprocess
import threading
import time
import http.client
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# hooks.json-less start: the hook runs ``python3`` from PATH, so put back the resolution the launcher used to do, before
# anything that needs 3.12 is imported (see _interpreter.py).
import _interpreter  # noqa: E402 -- must follow the sys.path insert

_interpreter.reexec_if_needed()

import _append_atomic  # noqa: E402
import _endpoint_resolve as _ep  # noqa: E402
import _exec_path  # noqa: E402

#: The delays before the second and third attempts, in seconds. A module constant so a test sets it to zero.
_RETRY_DELAYS_S: "tuple[float, ...]" = (5, 15)
#: The whole-call bound of one attempt, enforced by joining its worker thread.
_ATTEMPT_DEADLINE_S: float = 8
#: The timeout of each socket operation inside an attempt.
_SOCKET_TIMEOUT_S: float = 5
#: The bound on the read of the pane's counter.
_TMUX_TIMEOUT_S: float = 3

_SUBSPACE = "session/state"
_CAP_ERROR = "MaxLiveRowsExceeded"
_LOG_NAME = "session_state_post.log"


class _NoCredential(Exception):
    """The endpoint resolved and no credential for it exists."""


def _enabled() -> bool:
    """The user's ``session_state_post`` setting; False on any error, as the setting sends data."""
    try:
        try:
            from _audience import session_state_post_enabled  # noqa: PLC0415 -- after the sys.path insert above
        except Exception:  # noqa: BLE001 -- a helper that cannot be imported turns the post off
            def session_state_post_enabled() -> bool:
                return False
        return session_state_post_enabled() is True
    except Exception:  # noqa: BLE001
        return False


def _log_path() -> str:
    """``<account home>/.config/nexus/logs/session_state_post.log``, the home from the passwd database and never from
    ``HOME`` or ``NEXUS_CONFIG_DIR`` (a repository's settings env can set both)."""
    import pwd  # noqa: PLC0415 -- POSIX only; the module has to import where there is none

    home = pwd.getpwuid(os.getuid()).pw_dir
    return os.path.join(home, ".config", "nexus", "logs", _LOG_NAME)


def _log(text: str) -> None:
    """Append one line to the log, creating its directory (0700) and the file (0600): it names sessions and panes. Control
    characters in *text* (a session name can carry a newline) become spaces, so one call is one line. A log that cannot be
    written does not fail the helper."""
    try:
        path = _log_path()
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        line = "".join(" " if (c < " " or c == "\x7f") else c for c in text)
        fd = _append_atomic.open_append_atomic(path, create=True, exclusive=False, mode=0o600)
        try:
            os.write(fd, f"{stamp} {line}\n".encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001
        pass


def _resolve() -> "tuple[str, str]":
    """``(base_url, token)`` as ``mailbox_drain._resolve_endpoint`` resolves them, with the lease read at a 20 % margin.

    Raises ``_ep.EndpointUnresolvable`` (``CredentialRefused`` is its subclass) and ``_NoCredential``.
    """
    config_dir = _ep.default_config_dir()
    base_url, _is_local = _ep.resolve_base_url(config_dir)
    # No retry on a 401 and nothing to read it: a lease about to expire is not presented (_endpoint_resolve.py, the docstring
    # of read_data_token_lease names this case).
    lease = _ep.read_data_token_lease(config_dir, base_url, near_expiry_threshold=0.20)
    if lease:
        _ep.require_secure_transport(base_url)  # a lease is bound to its host, not to a transport
        return base_url, lease
    picked = _ep.select_service_token(config_dir, base_url)
    if picked is None:
        authority = (base_url.split("://", 1)[1] if "://" in base_url else base_url).partition("/")[0]
        raise _NoCredential(authority.rpartition("@")[2] or "<unparseable-endpoint>")
    return base_url, picked[0]


def _scrub(text: str) -> str:
    """*text* with any URL userinfo (``//user:secret@``) dropped and its length bounded, for a log line."""
    return re.sub(r"//[^/\s@]*@", "//", text)[:300]


def _parse(argv: "list[str]") -> "tuple[str, str, bool, str, str, str, int | None] | None":
    """``(state, since instant, seen, pane, post, name, ttl)``, or None for an argument list this helper does not take."""
    try:
        if len(argv) < 6:
            return None
        state, since, seen, pane, post, name = argv[:6]
        if not (state and pane and post and name):
            return None
        instant = datetime.fromtimestamp(int(since), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ttl = int(argv[6]) if state == "clear" and len(argv) > 6 else None
        return state, instant, seen in ("1", "true"), pane, post.strip(), name, ttl
    except (ValueError, OverflowError, OSError):
        return None


def _payload(state: str, since: str, seen: bool, name: str, seq: int, ttl: "int | None") -> bytes:
    body = json.dumps(
        {"session": name, "state": state, "seen": seen, "since": since, "seq": seq}, separators=(",", ":"),
    )
    request = {"subspace": _SUBSPACE, "keys": {"session": name}, "nonce": "state", "mode": "replace", "body": body}
    if ttl:
        request["ttl_seconds"] = ttl
    return json.dumps(request, separators=(",", ":")).encode("utf-8")


def _post_once(base_url: str, token: str, payload: bytes) -> "tuple[str, str]":
    """One attempt: ``("ok", "")``, ``("retry", why)`` or ``("stop", why)``. Bounds the whole call, not each socket operation."""
    req = urllib.request.Request(
        f"{base_url}/v1/tuples/out", data=payload, method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    outcome: "dict[str, object]" = {}

    def _do() -> None:
        try:
            # nexus-ec37o: the proxy and CA of config.yml, never the environment's; no proxy over plain http
            opener = _ep.bearer_opener(base_url, _ep.default_config_dir())
            with opener.open(req, timeout=_SOCKET_TIMEOUT_S) as resp:  # noqa: S310 -- the resolved engine URL
                resp.read()
                outcome["status"] = resp.status
        except urllib.error.HTTPError as exc:
            outcome["status"] = exc.code
            try:
                outcome["body"] = exc.read(4096).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                outcome["body"] = ""
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
            # HTTPException is neither an OSError nor a ValueError; left out, it killed the thread silently and the caller
            # read an empty outcome as a success.
            outcome["error"] = exc
        except Exception as exc:  # noqa: BLE001 -- the thread must always leave an outcome
            outcome["error"] = exc

    worker = threading.Thread(target=_do, daemon=True)
    worker.start()
    worker.join(timeout=_ATTEMPT_DEADLINE_S)
    if worker.is_alive():
        return "retry", f"no answer within {_ATTEMPT_DEADLINE_S:g}s"
    if "error" in outcome:
        return "retry", f"transport failure: {type(outcome['error']).__name__}"
    status = outcome.get("status")
    if not isinstance(status, int):
        return "retry", "no outcome"
    if 200 <= status < 300:
        return "ok", ""
    if status == 429:
        try:
            refusal = json.loads(str(outcome.get("body") or "{}")).get("error")
        except (ValueError, AttributeError):
            refusal = None
        if refusal == _CAP_ERROR:
            return "stop", f"HTTP 429 {_CAP_ERROR}: the tenant is at its session/state row cap"
        return "retry", "HTTP 429"
    if status >= 500:
        return "retry", f"HTTP {status}"
    return "stop", f"HTTP {status}"


def _read_counter(pane: str) -> "str | None":
    """The pane's ``@cc_post`` as text, or None when it cannot be shown: no ``TMUX`` (the helper does not look for a server
    that was not handed to it), no tmux, a pane or server that is gone, or no value."""
    if not os.environ.get("TMUX"):
        return None
    tmux = _exec_path.which_off_cwd("tmux")
    if not tmux:
        return None
    try:
        done = subprocess.run(
            [tmux, "show", "-p", "-t", pane, "-qv", "@cc_post"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=_TMUX_TIMEOUT_S, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def _run(argv: "list[str]", seq: int) -> None:
    parsed = _parse(argv)
    if parsed is None or not _enabled():
        return
    state, since, seen, pane, post, name, ttl = parsed
    try:
        base_url, token = _resolve()
    except _NoCredential as exc:
        _log(f"state={state} session={name}: no credential for {exc}: no data-token lease, no NX_SERVICE_TOKEN, "
             "no persisted service_token, no local supervisor lease; nothing posted")
        return
    except _ep.EndpointUnresolvable as exc:  # includes CredentialRefused: no request, one line
        _log(f"state={state} session={name}: {type(exc).__name__}: {_scrub(str(exc))}; nothing posted")
        return
    payload = _payload(state, since, seen, name, seq, ttl)
    delays = (0,) + tuple(_RETRY_DELAYS_S)
    why = ""
    for attempt, delay in enumerate(delays, start=1):
        if attempt > 1:
            time.sleep(delay)
            read = _read_counter(pane)
            if read is not None and read != post:
                _log(f"skipped retry: state={state} pane={pane} given={post} read={read}: a newer spawn of the pane has posted")
                return
        kind, why = _post_once(base_url, token, payload)
        if kind == "ok":
            return
        if kind == "stop":
            break
    _log(f"post failed: state={state} session={name} pane={pane} seq={seq}: {why}")


def main(argv: "list[str]") -> int:
    """Post once; always return 0."""
    seq = time.time_ns() // 1_000_000
    try:
        _run(argv, seq)
    except BaseException:  # noqa: BLE001 -- a helper that fails must never get in a session's way
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
