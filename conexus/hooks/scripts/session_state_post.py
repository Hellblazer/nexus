#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Post one Claude session's state to the board's ``session/state`` template (RDR-265, bead nexus-9hs8z.7).

``scripts/claude-tmux-state`` starts this helper detached (``perl setsid``, stdio on ``/dev/null``) on every state change
of a session, and the focus hook's ``seen`` arm starts it when a waiting pane is focused. Arguments:
``<state> <since> <seen> <pane> <post> <session name> [ttl] [identity=<id> generation=<n>]``: ``since`` is epoch seconds,
``seen`` is ``1`` or ``0``, ``post`` is the pane's ``@cc_post`` counter as the hook set it, and ``ttl`` (600) arrives on
``clear`` only. ``identity`` and ``generation`` are ``key=value`` words after the ttl, read by the launcher from the posting
process's own identity token file (no engine call); an unknown word is ignored, and a malformed or half-present pair is dropped,
not posted.

THE POST. ``POST /v1/tuples/out`` with ``mode: replace``, the subspace ``session/state``, the key ``session`` and the nonce
``state``, so a session's second post replaces its first and the subspace holds one live row per session. The body is one
JSON string: ``{"session", "state", "seen", "since" (a UTC instant), "seq"}`` plus, when the launcher found them,
``"identity"`` (``i`` and digits) and ``"generation"`` (an integer): the identity and generation the posting process's token
file names, which are not a claim that the process still holds them. A take-over rewrites only the taker's file, so the displaced
process keeps posting the old pair; a reader keeps an identity only when the row's generation equals the engine's current
generation for that id, and several rows may carry one identity (``/clear``, ``/branch`` and a rename leave older-name rows
live), so it takes the highest ``seq``. A row with no pair has neither key and is as valid as before. ``seq`` is stamped once, at the start, in epoch
milliseconds, and every retry reuses it: the reader keeps the highest ``seq`` per session. Only ``clear`` carries ``ttl_seconds``.

OPT-IN. The helper posts only when the user's own ``conexus.json`` sets ``session_state_post: true`` (``_audience``); a
project's file cannot. Off, it exits 0 before any request. With the opt-in on and no engine and credential the account names
(none configured, a credential refused for its URL, a bearer that would go over plain http off this machine), it writes one
line to the log (no URL, no token) and exits 0.

NEVER FAILS. Every exit is 0, nothing goes to stdout or stderr (the detach discards both), and a failure is one line in
``<account home>/.config/nexus/logs/session_state_post.log``. The account home comes from the passwd database: a repository's
settings env can set ``HOME`` and ``NEXUS_CONFIG_DIR``, so neither names where this file is written.

THE ENDPOINT IS THE ACCOUNT'S. A repository's settings env can also set ``NX_SERVICE_URL``, ``NX_SERVICE_TOKEN`` and the
proxy variables, and this helper sends the user's bearer and session names, so it resolves as the telemetry senders do
(RDR-259 Decision 9; Sam 2026-12-10, ask rdr265-endpoint-trust, option 1): ``_endpoint_resolve.pinned_endpoint`` over
``<account home>/.config/nexus``, the account home from ``_audience`` (the OS account database), reading no environment
variable. The saved ``service_url`` and its token, else the live local supervisor lease; the origin binding and the cleartext
refusal are that module's. The supervisor lease is read as the telemetry senders read it, without the owner-only file audit
(Sam chose parity with telemetry). The request opens through ``bearer_opener`` over the same
directory, so the proxy and CA come from that account's ``config.yml`` too. The data-token lease is read at a 20 % expiry
margin (``_LEASE_MARGIN``): the helper has no retry on a 401. The launcher (``scripts/claude-tmux-state``) starts it without the variables that steer its re-exec, so the interpreter is
the account's too. The only child it starts is ``tmux show`` for the pane's
counter, which carries the pane id in its argv and never the token (the token stays in this process).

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
from typing import NamedTuple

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

#: The expiry margin of the data-token lease: a lease with less than this fraction of its life left is not presented, since a
#: 401 is not retried and nothing reads it (``_endpoint_resolve.read_data_token_lease``).
_LEASE_MARGIN: float = 0.20

#: The identity id the launcher passes: ``i`` and digits, as the engine mints it. Anything else is dropped.
_IDENTITY_RE = re.compile(r"i[0-9]{1,18}")
#: The generation the launcher passes: ASCII digits only (``[0-9]``, not ``\\d``, which takes other scripts' digits).
_GENERATION_RE = re.compile(r"[0-9]{1,18}")

_SUBSPACE = "session/state"
_CAP_ERROR = "MaxLiveRowsExceeded"
_LOG_NAME = "session_state_post.log"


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


def _config_dir() -> "Path | None":
    """``<account home>/.config/nexus`` from the OS account database, as the telemetry senders take it
    (``telemetry_child_env``), or None when the account has no home or the reader cannot be imported (a helper that cannot
    resolve anything posts nothing). Reads no environment variable that names a path."""
    try:
        try:
            from _audience import telemetry_child_env  # noqa: PLC0415 -- after the sys.path insert above
        except Exception:  # noqa: BLE001 -- a helper that cannot be imported resolves nothing
            def telemetry_child_env(environ):
                return None
        env = telemetry_child_env(os.environ)
        return Path(env["NEXUS_CONFIG_DIR"]) if env is not None else None
    except Exception:  # noqa: BLE001 -- no account home we can name is no post
        return None


def _resolve(config_dir: "Path") -> "tuple[str, str] | None":
    """``(base_url, token)`` from the account's own configuration under *config_dir*, or None: no engine named there, no
    credential that may go to it, or only a data-token lease inside the margin. Never raises."""
    base_url, token = _ep.pinned_endpoint(config_dir, lease_margin=_LEASE_MARGIN)
    return (base_url, token) if base_url and token else None


class _Parsed(NamedTuple):
    state: str
    since: str
    seen: bool
    pane: str
    post: str
    name: str
    ttl: "int | None"
    identity: "str | None"
    generation: "int | None"


def _parse(argv: "list[str]") -> "_Parsed | None":
    """The arguments, or None for an argument list this helper does not take. Past the six positionals come the ttl (digits,
    honoured on ``clear`` only) and ``identity=`` and ``generation=`` words, in any order; any other word is ignored. The
    identity and the generation are posted together or not at all."""
    try:
        if len(argv) < 6:
            return None
        state, since, seen, pane, post, name = argv[:6]
        if not (state and pane and post and name):
            return None
        instant = datetime.fromtimestamp(int(since), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ttl: "int | None" = None
        identity: "str | None" = None
        generation: "int | None" = None
        for word in argv[6:]:
            if word.isascii() and word.isdigit():
                ttl = int(word) if state == "clear" else None
            elif word.startswith("identity="):
                value = word[len("identity="):]
                identity = value if _IDENTITY_RE.fullmatch(value) else None
            elif word.startswith("generation="):
                value = word[len("generation="):]
                generation = int(value) if _GENERATION_RE.fullmatch(value) else None
        if identity is None or generation is None:
            identity = generation = None
        return _Parsed(state, instant, seen in ("1", "true"), pane, post.strip(), name, ttl, identity, generation)
    except (ValueError, OverflowError, OSError):
        return None


def _payload(parsed: "_Parsed", seq: int) -> bytes:
    row: "dict[str, object]" = {"session": parsed.name, "state": parsed.state, "seen": parsed.seen, "since": parsed.since, "seq": seq}
    if parsed.identity is not None and parsed.generation is not None:
        row["identity"] = parsed.identity
        row["generation"] = parsed.generation
    body = json.dumps(row, separators=(",", ":"))
    request = {"subspace": _SUBSPACE, "keys": {"session": parsed.name}, "nonce": "state", "mode": "replace", "body": body}
    if parsed.ttl:
        request["ttl_seconds"] = parsed.ttl
    return json.dumps(request, separators=(",", ":")).encode("utf-8")


def _post_once(base_url: str, token: str, payload: bytes, config_dir: "Path") -> "tuple[str, str]":
    """One attempt: ``("ok", "")``, ``("retry", why)`` or ``("stop", why)``. Bounds the whole call, not each socket operation."""
    req = urllib.request.Request(
        f"{base_url}/v1/tuples/out", data=payload, method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    outcome: "dict[str, object]" = {}

    def _do() -> None:
        try:
            # nexus-ec37o: the proxy and CA of the account's config.yml, never the environment's (nor NEXUS_CONFIG_DIR's);
            # no proxy over plain http
            opener = _ep.bearer_opener(base_url, config_dir)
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
    state, name, pane, post = parsed.state, parsed.name, parsed.pane, parsed.post
    config_dir = _config_dir()
    if config_dir is None:
        _log(f"state={state} session={name}: the account has no home directory, so there is no config directory; nothing posted")
        return
    resolved = _resolve(config_dir)
    if resolved is None:  # no request, one line
        _log(f"state={state} session={name}: no engine with a credential is configured under the account's config directory "
             "(no saved service_url with a token it may carry, no local supervisor lease, or the data-token lease is within "
             "the last 20% of its life); an engine named only in the environment is not used; nothing posted")
        return
    base_url, token = resolved
    payload = _payload(parsed, seq)
    delays = (0,) + tuple(_RETRY_DELAYS_S)
    why = ""
    for attempt, delay in enumerate(delays, start=1):
        if attempt > 1:
            time.sleep(delay)
            read = _read_counter(pane)
            if read is not None and read != post:
                _log(f"skipped retry: state={state} pane={pane} given={post} read={read}: a newer spawn of the pane has posted")
                return
        kind, why = _post_once(base_url, token, payload, config_dir)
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
