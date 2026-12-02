# SPDX-License-Identifier: AGPL-3.0-or-later
"""The soak oracle of the ``target`` mode (RDR-260 Phase 2 Step 2, code that lands in Phase 1, off unless the mode is target).

Comparing ``target`` with ``strict`` would measure regressions against strict, not safety. This watches the primary
checkout instead: for each subagent Bash call under ``target`` whose text has a git word (or an expansion followed by a git verb),
the PreToolUse guard takes a snapshot of the primary (HEAD, a hash of ``.git/index``, a hash of ``git status
--porcelain``, the stash list, the worktree list, a hash of ``for-each-ref`` and a hash of the common ``.git/config``),
compares it with the newest one stored for the same repository by any session, and writes a line when any part changed,
naming the stored snapshot's command as the candidate; it then stores the new snapshot. The SubagentStop shim runs the
same ``at_stop`` comparison, so a session's last call is compared too. A change can come from the main session or a peer
between two calls, so every line is a candidate classified by hand.

Where things live: one snapshot file per repository under the account's ``.config/nexus/git-oracle/``, written by atomic
rename (parallel sessions race), and one append-only ``oracle.log`` beside it. Both the writer (the guard) and the
comparator (the shim) are this module, so the snapshot format has one author; a stored file whose ``format`` is not this
module's is replaced and noted. ``status`` runs with ``--no-optional-locks`` so the oracle never takes ``index.lock``
or rewrites the index it watches. The oracle runs after the verdict, inside the hook's deadline, never denies and never
raises. Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time

try:
    from _audience import guard_mode as _guard_mode
except BaseException:  # noqa: BLE001 -- no helper, no oracle
    def _guard_mode(payload: object, head: bool = False) -> str:
        return "strict"

FORMAT = 1
#: The oracle uses what is left before the hook's deadline, at most this long, and skips below the floor.
MAX_S = 1.0
#: The SubagentStop comparison has the stop hook's own 10-second registration timeout, not the PreToolUse guard's 5: five git spawns
#: at about 250 ms each on native Windows do not fit in one second, so it takes this much (the nudge verb that follows is quick).
AT_STOP_S = 4.0
FLOOR_S = 0.2
DIRNAME = "git-oracle"
#: The command the SubagentStop comparison stores and reports as having seen the change.
STOP_COMMAND = "(subagent stop)"
_RULE = "subagent_git_write_requires_orchestrator"
#: What the routing log carries of an oracle line, in this order: the log cuts the text at 300 characters, so the short
#: decisive fields come first, the primary (a long Windows path) after them, and the candidate command (up to 500) last.
_LOG_KEYS = ("event", "changed", "old_scan", "primary", "candidate_command")
#: The routing line keeps this much of the primary (a long path keeps its tail, which names the checkout); oracle.log keeps all of it.
_PRIMARY_LOG_CHARS = 120


class GitFailed(Exception):
    """A snapshot git command exited non-zero: its blank output must not be stored as a digest."""


class NoStore(Exception):
    """No account home, so no place to keep a snapshot: the call cannot be watched."""


def _config_dir() -> "str | None":
    try:  # the helper is imported above; the account home is its answer, never the environment's
        home = sys.modules["_audience"].account_home()
    except BaseException:  # noqa: BLE001
        return None
    return os.path.join(home, ".config", "nexus") if home else None


def _digest(data: "bytes | str") -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8", "replace")).hexdigest()[:16]


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return b""


def take(primary: str, run) -> dict[str, str]:
    """The snapshot of *primary*. *run(cwd, *args)* returns git's stdout or raises (:class:`GitFailed` for a non-zero exit)."""
    common = os.path.join(primary, ".git")
    def out(*args: str) -> str:
        return run(primary, *args)

    try:
        head = out("rev-parse", "HEAD").strip()
    except GitFailed:  # a repository with no commit yet has no HEAD to name: blank, as it always was
        head = ""
    return {
        "head": head,
        "index": _digest(_read(os.path.join(common, "index"))),
        "status": _digest(out("--no-optional-locks", "status", "--porcelain")),
        "stash": _digest(out("stash", "list")),
        "worktrees": _digest(out("worktree", "list", "--porcelain")),
        "refs": _digest(out("for-each-ref")),
        "config": _digest(_read(os.path.join(common, "config"))),
    }


def _paths(primary: str) -> "tuple[str, str] | None":
    base = _config_dir()
    if base is None:
        return None
    folder = os.path.join(base, DIRNAME)
    return folder, os.path.join(folder, _digest(os.path.realpath(primary)) + ".json")


def _atomic_write(path: str, body: dict) -> None:
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".snap-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(body, handle)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def compare_and_store(
    primary: str, run, command: str, session: str, mode: str, legacy: "str | None" = None,
) -> "dict | None":
    """Take a snapshot, compare it with the stored one and store it. Returns the candidate line when a part changed. Raises
    :class:`NoStore` when there is no account home to keep a snapshot in. The log line is appended before the new snapshot
    is stored, so a failed append (it raises) leaves the old snapshot and the next call finds the same change again."""
    paths = _paths(primary)
    if paths is None:
        raise NoStore("no oracle store")
    folder, path = paths
    now = take(primary, run)
    previous: "dict | None" = None
    try:
        previous = json.loads(_read(path).decode("utf-8") or "null")
    except ValueError:
        previous = None
    line: "dict | None" = None
    if isinstance(previous, dict) and previous.get("format") == FORMAT and isinstance(previous.get("snapshot"), dict):
        changed = sorted(k for k in now if previous["snapshot"].get(k) != now[k])
        if changed:
            # The routing log cuts a line's text at 300 characters: _detail orders what it carries (_LOG_KEYS) with the short
            # decisive fields first, the tail-capped primary next and the long free text (candidate_command, up to 500) last.
            line = {
                "event": "candidate", "primary": primary, "changed": changed, "old_scan": legacy, "mode": mode,
                "candidate_session": previous.get("session", ""), "session": session, "ts": time.time(),
                "seen_by": command[:200], "candidate_command": previous.get("command", ""),
            }
    elif previous is not None:
        line = {"event": "format-skew", "primary": primary, "mode": mode, "ts": time.time()}
    if line is not None:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "oracle.log"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
    _atomic_write(path, {"format": FORMAT, "snapshot": now, "command": command[:500], "session": session, "ts": time.time()})
    return line


def _detail(line: dict) -> str:
    """The routing line's text. The primary is tail-capped here (oracle.log keeps it whole) so a long path cannot push
    ``changed`` and ``old_scan`` past the log's 300-character cut."""
    picked = {k: line[k] for k in _LOG_KEYS if k in line}
    primary = picked.get("primary")
    if isinstance(primary, str) and len(primary) > _PRIMARY_LOG_CHARS:
        picked["primary"] = "..." + primary[-(_PRIMARY_LOG_CHARS - 3):]
    return json.dumps(picked)


def _runner(resolver):
    """git's stdout for *resolver*'s oracle spawns; a non-zero exit (the resolver answers None) raises :class:`GitFailed`."""
    def run(cwd: str, *args: str) -> str:
        done = resolver.run(cwd, *args, step="oracle")
        if done is None:
            raise GitFailed("git " + " ".join(args)[:60] + " failed")
        return done.stdout

    return run


def _error(log, cause: str) -> None:
    """One ``target:oracle_error`` line so a call the oracle could not watch is countable. Never raises."""
    try:
        log("target:oracle_error", cause[:120])
    except BaseException:  # noqa: BLE001
        pass


def observe(payload: dict, command: str, resolver, left_s: float, legacy: "str | None", log) -> None:
    """Called by the guard after the verdict, under ``target``: compare, store, and report through *log*. Never raises.
    A call it cannot watch (no resolver, session or primary, a failed spawn, any error) logs one ``oracle_error`` line."""
    try:
        if resolver is None:
            return _error(log, "no resolver")
        if not resolver.has_session:
            return _error(log, "no session repository")
        if resolver.primary is None:
            return _error(log, "no primary checkout")
        if left_s < FLOOR_S:
            log("target:oracle_skipped", "less than %.1f s left before the hook's deadline" % FLOOR_S)
            return
        budget = min(MAX_S, left_s)
        resolver.budget.deadline = time.monotonic() + budget

        line = compare_and_store(resolver.primary, _runner(resolver), command, str(payload.get("session_id") or ""), "target", legacy)
        if line is not None:
            log("target:oracle_candidate", _detail(line))
    except NoStore:
        _error(log, "no oracle store")
    except BaseException as exc:  # noqa: BLE001 -- the oracle never denies and never raises
        _error(log, type(exc).__name__ + ": " + str(exc))


def at_stop(payload: dict) -> None:
    """The SubagentStop comparison: runs only under ``target``, compares the primary with the last stored snapshot and
    stores a new one (a session that ends is compared here; one that never stops is compared by the next call of any
    session). Never raises."""
    try:
        if _guard_mode(payload) != "target":
            return
        import _git_target_resolver as RS  # noqa: PLC0415

        cwd = str(payload.get("cwd") or "")
        res = RS.GitResolver([os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd], RS.Budget(AT_STOP_S))
        if not res.has_session or res.primary is None:
            return

        session = str(payload.get("session_id") or "")
        line = compare_and_store(res.primary, _runner(res), STOP_COMMAND, session, "target")
        if line is not None:
            _stop_to_routing_log(session, line)
    except BaseException:  # noqa: BLE001
        return


def _stop_to_routing_log(session: str, line: dict) -> None:
    """RDR-260: the stop-time comparison also writes its line to the routing log, beside ``oracle.log``. ``_lib`` sits in
    this directory (the guard imports it by name, and the shim appends this directory to its path); a missing or broken
    one costs the routing line and nothing else. The mode prefix is the oracle's own: it only runs under ``target``."""
    try:
        import _lib  # noqa: PLC0415

        _lib.log_routing_event(rule=_RULE, outcome="target:oracle_candidate", tool_name="SubagentStop",
                               command_fragment=STOP_COMMAND, escape_reason=_detail(line), session_id=session)
    except BaseException:  # noqa: BLE001
        return
