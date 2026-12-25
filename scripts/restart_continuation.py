# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: T201 -- part of a CLI script: print() is its output
"""The continuation half of ``claude-restart-sessions`` (nexus-7t5q1): the handoff a fresh session starts on, the
record its start check reads, the verdict, and the relaunch from a plan after a reboot.

The script loads this file by path and passes a :class:`Host` over its own globals to each function that needs the
script, as that function's first argument. The file format and the verify-or-refuse rules are
``nexus.identity.continuation``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol


class Host(Protocol):
    """What ``claude-restart-sessions`` provides to this half. Each member is read when it is used, so one the script
    or a test replaces is the one used; PLAN_PATH is also written."""

    EXIT_REFUSED: int
    IDENTITIES: dict[str, tuple[str, str]]
    INSTALLED: Path
    MARKETPLACE: str
    PARTIAL: set[str]
    PLAN_PATH: str
    PlanError: type[Exception]
    SESSIONS: Path
    TO_WAKE: list[dict]
    VERIFIED: set[str]
    VIEWS: dict[str, dict]
    _IDENTITY_ID: re.Pattern[str]
    _SESSION_ENV: tuple[str, ...]
    _cont: Callable[..., Any]
    _drop_plan: Callable[..., Any]
    _identity_error: Callable[..., Any]
    _live_session_ids: Callable[..., Any]
    _nx_binary: Callable[..., Any]
    _nx_identity: Callable[..., Any]
    _resumed: Callable[..., Any]
    _viewed: Callable[..., Any]
    alive: Callable[..., Any]
    check_unavailable: Callable[..., Any]
    continuation_owner: Callable[..., Any]
    continuation_plan: Callable[..., Any]
    continuations: Callable[..., Any]
    ensure_seat: Callable[..., Any]
    handoff_marker: Callable[..., Any]
    handoff_path: Callable[..., Any]
    has_channel: Callable[..., Any]
    identity_generation: Callable[..., Any]
    identity_lookup: Callable[..., Any]
    label: Callable[..., Any]
    load_plan: Callable[..., Any]
    log: Callable[..., Any]
    mail_ask: Callable[..., Any]
    note_verification: Callable[..., Any]
    origin_note: Callable[..., Any]
    prompt_count: Callable[..., Any]
    read: Callable[..., Any]
    record_continuation: Callable[..., Any]
    record_in_plan: Callable[..., Any]
    record_launch: Callable[..., Any]
    record_successor: Callable[..., Any]
    relaunch_command: Callable[..., Any]
    skipped: Callable[..., Any]
    start_verdict: Callable[..., Any]
    status: Callable[..., Any]
    subprocess: ModuleType
    tell_rejected: Callable[..., Any]
    time: ModuleType
    tmux: Callable[..., Any]
    tmux_run: Callable[..., Any]
    transcript_has: Callable[..., Any]
    typed_ask: Callable[..., Any]
    typed_note: Callable[..., Any]
    verification: Callable[..., Any]
    verified_tally: Callable[..., Any]
    wake_resumed: Callable[..., Any]
    went_busy: Callable[..., Any]
    withdraw_ask: Callable[..., Any]


class ScriptHost:
    """A :class:`Host` over the script's global namespace."""

    def __init__(self, namespace: dict[str, Any]) -> None:
        object.__setattr__(self, "_namespace", namespace)

    def __getattr__(self, name: str) -> Any:
        try:
            return self._namespace[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        self._namespace[name] = value


#: The keys of a session entry a reboot needs to relaunch it on its continuation.
_PLANNED_KEYS = ("continuation", "handoff_prompts", "nx_seat", "launched", "successor")
#: How long a fresh session gets to make its first tool call before the restart stops waiting to see it.
VERIFY_WAIT = 120


def identity_lookup(host: Host, sid: str) -> tuple[dict, str]:
    """(view, "") for the identity session *sid* holds, ({}, "") when no identity has held it, ({}, why) when nx
    could not say. A failed call is never read as "holds no identity": such a session would be handed its file
    unverified."""
    try:
        r = host._nx_identity("show", "--session", sid, "--json")
    except (OSError, host.subprocess.SubprocessError) as e:
        return {}, f"nx identity show failed ({type(e).__name__})"
    if r.returncode != 0:
        if "unknown_session" in (r.stdout or "") + (r.stderr or ""):
            return {}, ""
        return {}, f"nx identity show failed: {host._identity_error(r)}"
    try:
        body = json.loads(r.stdout)
    except ValueError:
        body = None
    if not isinstance(body, dict) or not host._IDENTITY_ID.fullmatch(str(body.get("id") or "")):
        return {}, "nx identity show named no identity id"
    host.VIEWS[sid], host.IDENTITIES[sid] = body, (str(body["id"]), "")
    return body, ""


def identity_now(host: Host, sid: str) -> dict:
    """The identity a session holds now, or {} when it has none or nx could not say."""
    return host.identity_lookup(sid)[0]


def _viewed(host: Host, sid: str) -> tuple[dict, str]:
    """The identity view this run already read for *sid* (the ask's address came from it), else looked up now."""
    view = host.VIEWS.get(sid) or {}
    if view and host.IDENTITIES.get(sid, ("", ""))[0] == view.get("id"):
        return view, ""
    return host.identity_lookup(sid)


def continuation_plan(host: Host, s: dict) -> dict:
    """The identity, generation, nonce and path of *s*'s continuation, made once per session and run and kept in
    `s["continuation"]`. With no identity the file still goes under the continuations directory, in one named for
    the session; the fresh session cannot verify that one."""
    if not s.get("continuation"):
        held, failed = host._viewed(s["sessionId"])
        nonce = host._cont().new_nonce()
        ident = str(held.get("id") or "")
        generation = held.get("generation")
        path = host._cont().continuation_path(host.continuations(), ident or f"session-{s['sessionId'][:8]}", nonce)
        s["continuation"] = {"identity": ident, "generation": generation if type(generation) is int else None,
                             "nonce": nonce, "path": str(path)}
        if failed:
            s["continuation"]["lookup_failed"] = failed
    return s["continuation"]


def continuation_owner(plan: dict) -> str:
    """The name the file's header and last line carry: its directory's (the identity id, else the session)."""
    return Path(plan["path"]).parent.name


def handoff_path(host: Host, s: dict) -> str:
    return host.continuation_plan(s)["path"]


def record_in_plan(host: Host, s: dict) -> None:
    """Copy *s*'s continuation (identity, generation, sha256, nonce, expiry) into this run's plan, so --from-plan can
    relaunch it after a reboot. A plan that cannot be rewritten is logged and the restart goes on."""
    if not host.PLAN_PATH:
        return
    try:
        body = json.loads(Path(host.PLAN_PATH).read_text(encoding="utf-8"))
        for entry in body["sessions"]:
            if entry.get("sessionId") == s["sessionId"]:
                entry.update({k: s[k] for k in _PLANNED_KEYS if k in s})
        tmp = f"{host.PLAN_PATH}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(body, fh, default=str)
        os.replace(tmp, host.PLAN_PATH)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        host.log(f"WARN {host.label(s)}: could not record its continuation in the plan {host.PLAN_PATH} ({e})")


def _note_in_plan(host: Host, s: dict, key: str, session_id: str, generation: int | None, **marks: bool) -> None:
    plan = s.get("continuation")
    if not plan:
        return
    if generation is None and type(plan.get("generation")) is int:
        generation = plan["generation"] + 1
    s[key] = {"sessionId": session_id, "generation": generation, **marks}
    host.record_in_plan(s)


def record_launch(host: Host, s: dict, session_id: str, generation: int | None = None) -> None:
    """Note that a launch onto *s*'s handoff was made ("" for one that has not registered), and the generation its
    identity is at with it: by default one past the recorded one. It is not a takeover (:func:`record_successor`), so
    --from-plan never resumes it; it only keeps that launch from reading as someone else having held the seat."""
    _note_in_plan(host, s, "launched", session_id, generation)


def record_successor(host: Host, s: dict, session_id: str, generation: int | None = None, *,
                     unverified: bool = False) -> None:
    """Note in this run's plan that *session_id* took over from *s*, so --from-plan resumes that one and never starts
    the old handoff again. Called for a plain resume, and for a fresh start only once its start check verified the
    handoff and used the record. A session with no identity or seat is handed its file with no check to run: it is
    recorded too, as *unverified*, since it is the one that works on from here. *generation* is what its identity is
    at; by default one past the recorded one."""
    _note_in_plan(host, s, "successor", session_id, generation, **({"unverified": True} if unverified else {}))


def identity_generation(host: Host, identity: str) -> tuple[int | None, str]:
    """(generation, "") that *identity* is at now, or (None, why) when nx could not say."""
    try:
        r = host._nx_identity("show", identity, "--json")
    except (OSError, host.subprocess.SubprocessError) as e:
        return None, f"nx identity show failed ({type(e).__name__})"
    if r.returncode != 0:
        return None, f"nx identity show failed: {host._identity_error(r)}"
    try:
        generation = json.loads(r.stdout)["generation"]
    except (ValueError, KeyError, TypeError):
        return None, "nx identity show named no generation"
    return (generation, "") if type(generation) is int else (None, "nx identity show named no generation")


def finish_plan(host: Host, path: str) -> None:
    """Drop this run's plan, unless it records continuations: those are what --from-plan relaunches from after a
    reboot, and prune_plans removes the file after a day."""
    try:
        keep = any("continuation" in e for e in json.loads(Path(path).read_text(encoding="utf-8"))["sessions"])
    except (OSError, ValueError, KeyError, TypeError):
        keep = False
    if keep:
        host.log(f"plan kept for a relaunch after a reboot (within 24 h): claude-restart-sessions --from-plan {path}")
    else:
        host._drop_plan(path)


def record_continuation(host: Host, s: dict, handoff: str, ttl: float, draft: str = "") -> tuple[str, bool]:
    """:func:`_write_record`, and where no record was written the accepted hash is dropped from this run's plan, so
    --from-plan resumes the session, as the log says it will, and does not start it fresh on a file nothing can
    verify."""
    why, refused = _write_record(host, s, handoff, ttl, draft)
    plan = s.get("continuation") or {}
    if why and "sha256" in plan:
        for key in ("sha256", "expires_at", "armed"):
            plan.pop(key, None)
        host.record_in_plan(s)
    return why, refused


def _write_record(host: Host, s: dict, handoff: str, ttl: float, draft: str) -> tuple[str, bool]:
    """Write the restart record the fresh session's start check reads (`expected.json`, and this run's plan).

    ``("", False)`` when written; else ``(why, refused)``. *refused* is False only for a session that holds no
    identity, or no seat: it has nothing to verify against and may be handed its file unverified. Every other
    failure refuses the handoff."""
    plan = s.get("continuation") or {}
    if plan.get("path") != handoff:
        return "this run did not ask for that file", True
    if plan.get("lookup_failed"):
        return f"{plan['lookup_failed']} when it was asked", True
    held, failed = host.identity_lookup(s["sessionId"])
    if failed:
        return failed, True
    if not plan.get("identity"):
        if held:
            return f"it held no identity when it was asked and holds {held['id']} now", True
        return "it holds no identity", False
    if held.get("id") != plan["identity"]:
        return f"it holds {held.get('id') or 'no identity'} now, not {plan['identity']}", True
    if type(held.get("generation")) is not int:
        return "its identity's generation is unknown", True
    if held.get("kind") == "seat" and held.get("name"):
        s.setdefault("nx_seat", held["name"])
    if not s.get("nx_seat"):
        if held.get("kind") == "seat":
            return "its identity is a seat whose name is unknown", True
        return "it holds no seat, and a fresh process does not keep an ephemeral identity", False
    now = host.time.time()
    if draft:
        plan["draft"] = draft
    try:
        record = host._cont().new_record(identity=plan["identity"], generation=held["generation"], nonce=plan["nonce"],
                                      path=Path(handoff), expires_at=now + ttl, written_at=now,
                                      old_session_id=s["sessionId"], seat=s["nx_seat"], draft=plan.get("draft"))
        if plan.get("sha256") and record["sha256"] != plan["sha256"]:
            return "the file changed after it was accepted", True
        host._cont().write_record(host.continuations(), record)
    except (OSError, ValueError) as e:
        return f"the record could not be written ({type(e).__name__}: {e})", True
    plan.update(generation=record["generation"], sha256=record["sha256"], expires_at=record["expires_at"], armed=True)
    if host._cont().prompt_rest(handoff):
        plan["partial"] = True  # too long to be shown whole: the fresh session is told to read the rest
    host.record_in_plan(s)
    return "", False


def arm_continuation(host: Host, s: dict, handoff: str, draft: str) -> tuple[str, str]:
    """Record *s*'s continuation: ``(first prompt, "")`` for the fresh session, or ``("", why)`` when the handoff is
    refused. Only a session with no identity or no seat is handed its file unverified, on `cat <file>`."""
    why, refused = host.record_continuation(s, handoff, host._cont().TTL_S, draft)
    if refused:
        return "", why
    if why:
        host.log(f"{host.label(s)}: no restart record ({why}); the fresh session reads its handoff unverified")
        return f"cat {handoff}" + (f" {draft}" if draft else ""), ""
    rest = host._cont().prompt_rest(handoff)
    return host._cont().first_prompt(s["continuation"]["nonce"], rest), ""


def handoff_marker(host: Host, s: dict) -> str:
    plan = host.continuation_plan(s)
    return host._cont().completion_line(host.continuation_owner(plan), plan["nonce"])


def handoff_prompt(host: Host, s: dict, path: str, mailed: bool = False) -> str:
    origin = host.origin_note(s, path) if mailed else ""
    plan = host.continuation_plan(s)
    cont = host._cont()
    header = cont.header_lines(host.continuation_owner(plan), plan["generation"] or 0, plan["nonce"],
                               host.time.time() + cont.TTL_S)
    return (origin + f"Restart handoff for {host.label(s)} (coordinated restart; this session restarts with a fresh "
            f"context and is given the file you write). Write your continuation handoff now as the conexus continuation "
            f"command does (run `nx command-context continuation --target {path}` for the working state, and if nx "
            f"refuses --target, run it without that flag; do its session-retro audits), save it to {path}, and do not "
            f"invoke the conexus:continuation skill or command: it names another file, and every session is writing one "
            f"at once. Keep the whole file under {cont.FULL_DOCUMENT_CHARS - 500} characters, so the new session gets "
            f"all of it without reading the file. The file starts with these four lines exactly:\n"
            + "\n".join(header) + "\n"
            f"then a `{cont.TITLE_PREFIX} <topic>` title, then these `## ` headings, each with something under it: "
            + "; ".join(cont.HEADINGS) + ". "
            f"Do not ask questions; if the working state has no repository or beads, write the handoff from this "
            f"conversation. Also list peers you are mid-conversation with (name and what each is waiting on), "
            f"board topics you subscribe to, and your threads board entry title so the fresh session keeps it. "
            f"Start no other work. The file's last line must be exactly: {host.handoff_marker(s)} . "
            f"When the file is complete, reply with only: cat {path}")


def tell_rejected(host: Host, s: dict, path: str, why: str, sender: str, ttl: int) -> str:
    """Tell *s* why its handoff at *path* was not accepted, so it can rewrite it: "mail" or "typed" for how it was
    told, "" when it could not be. Mailed like the ask, typed where the session has no channel or the mail started
    no turn, and never typed over unsent text."""
    notice = (f"claude-restart-sessions has not accepted your restart handoff at {path}: {why}. Nothing has been "
              f"restarted. Rewrite that file so it passes: keep its four header lines and its title, give each of "
              f"these `## ` headings something under it: {'; '.join(host._cont().HEADINGS)}; and end it with exactly: "
              f"{host.handoff_marker(s)} . Then reply with only: cat {path}")
    sid = s["sessionId"]
    if host.has_channel(s):
        before = host.prompt_count(sid)
        host.withdraw_ask(sid)
        if (host.mail_ask(s, path, sender, ttl=ttl, body=host.origin_note(s, path) + notice,
                       note=f"mailing {host.label(s)} why its handoff was not accepted")
                and host.went_busy(s, before)):
            return "mail"
        host.withdraw_ask(sid)
    if host.typed_note(s, notice):
        return "typed"
    host.log(f"WARN {host.label(s)}: not told why its handoff was not accepted: unsent text in its prompt")
    return ""


def relaunch_hint(host: Host, s: dict) -> str:
    """How the operator brings back a fresh start that did not take, without handing the file over by hand: the
    plan's relaunch, which goes through the start check. A session no check can run for, or a run with no plan, has
    only its old session to go back to."""
    name = s.get("name")
    if (s.get("continuation") or {}).get("armed") and host.PLAN_PATH:
        return (f"claude-restart-sessions --from-plan {host.PLAN_PATH}"
                + (f" --only {shlex.quote(name)}" if name else ""))
    cwd = s.get("cwd")
    return (f"cd {shlex.quote(cwd)} && " if cwd else "") + f"claude --resume {s['sessionId']}"


def start_verdict(session_id: str, nonce: str) -> str | None:
    """"verified" or "refused" as the session's own SessionStart hook output says, or None when its transcript shows
    neither. Only a hook attachment counts: the same words in a prompt or a tool call are not the check's."""
    for f in (Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if '"attachment"' not in line or "continuation " not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            said = d.get("attachment") if d.get("type") == "attachment" else None
            if not isinstance(said, dict) or said.get("hookEvent") != "SessionStart":
                continue
            content = said.get("content")
            for part in content if isinstance(content, list) else [content]:
                first = str(part).split("\n", 1)[0]
                if first.startswith("continuation verified: ") and f" nonce {nonce} " in first:
                    return "verified"
                if first.startswith("continuation REFUSED ("):
                    return "refused"
    return None


def verification(host: Host, plan: dict, session_id: str, wait: float = VERIFY_WAIT) -> str:
    """"" once the new session's start check used up the restart record and said so for this nonce; else why not."""
    deadline = host.time.time() + wait
    while True:
        used = host._cont().verified(host.continuations(), plan["identity"], session_id, plan["nonce"])
        said = host.start_verdict(session_id, plan["nonce"])
        if said == "refused":
            return "its start check refused it"
        if used and said == "verified":
            return ""
        if host.time.time() > deadline:
            if not used:
                return "the start check never used its record (it is off, or did not run)"
            return "its transcript shows no 'continuation verified' from the start check"
        host.time.sleep(2)


def note_verification(host: Host, name: str, s: dict, session_id: str) -> None:
    plan = s.get("continuation") or {}
    if not plan.get("armed"):
        return
    why = host.verification(plan, session_id)
    if why:
        host.log(f"WARN {name}: continuation NOT verified: {why}")
    else:
        host.VERIFIED.add(s["sessionId"])
        host.record_successor(s, session_id, (s.get("launched") or {}).get("generation"))
        if plan.get("partial"):
            host.PARTIAL.add(s["sessionId"])
            host.log(f"OK {name}: continuation verified for the part shown; the first part of {plan['path']} is in its "
                  f"context and it was told to read the rest, which is not checked")
        else:
            host.log(f"OK {name}: continuation verified; the text of {plan['path']} is in its context")


def verified_tally(host: Host) -> str:
    """The done line's "M verified", with how many of them were shown only part of their file."""
    return f"{len(host.VERIFIED)} verified" + (f" ({len(host.PARTIAL)} partial)" if host.PARTIAL else "")


def check_unavailable(host: Host) -> str:
    """"" when a restarted session's start check can run here; else why not.

    It takes the installed conexus plugin's ``continuation-check`` hook and an nx that has that verb. Without both, a
    fresh session is given nothing and left with a prompt about text it never got."""
    try:
        data = json.loads(host.INSTALLED.read_text(encoding="utf-8"))
        entries = data.get("plugins", data).get(f"conexus@{host.MARKETPLACE}") or []
        roots = [Path(e["installPath"]) for e in (entries if isinstance(entries, list) else [entries])]
    except FileNotFoundError:
        roots = []
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return f"the installed plugins could not be read ({type(e).__name__})"
    roots = [r for r in roots if r.is_dir()]
    if not roots:
        return "the conexus plugin is not installed"
    for root in roots:
        try:
            hooks = (root / "hooks" / "hooks.json").read_text(encoding="utf-8")
        except OSError:
            return f"{root}/hooks/hooks.json could not be read"
        if '"continuation-check"' not in hooks:
            return f"the installed conexus plugin ({root}) has no continuation-check hook"
    nx = Path(host._nx_binary())
    hook = str(nx.with_name("nx-hook")) if nx.parent != Path(".") else "nx-hook"
    env = {k: v for k, v in os.environ.items() if k not in host._SESSION_ENV}
    try:  # an empty payload is not a `startup`: the verb, where it exists, reads and says nothing
        r = host.subprocess.run([hook, "continuation-check"], input="{}", capture_output=True, text=True, encoding="utf-8",
                             timeout=60, env=env)
    except (OSError, host.subprocess.SubprocessError) as e:
        return f"{hook} could not be run ({type(e).__name__})"
    if r.returncode != 0 or "unknown verb" in r.stderr:
        return f"the installed nx ({nx}) has no continuation-check hook"
    return ""


def _live_session_ids(host: Host) -> set[str]:
    records = [host.read(p) or {} for p in host.SESSIONS.glob("*.json")]
    return {d.get("sessionId") for d in records if host.alive(int(d.get("pid", 0) or 0))}


def revive_plan(host: Host, a: argparse.Namespace) -> int:
    """After a reboot (--from-plan): relaunch one plan's sessions, each in a new window of --tmux-session. One whose
    continuation is still good starts fresh on it with NX_SEAT; one whose continuation was already read resumes the
    session that read it; any other is resumed, and the log says why."""
    try:
        _server, planned, _skipped = host.load_plan(a.from_plan)
        created = float(json.loads(Path(a.from_plan).read_text(encoding="utf-8"))["created"])
    except (host.PlanError, OSError, ValueError, KeyError) as e:
        host.log(f"ABORT: {e}")
        print(f"ABORT: {e}")
        return host.EXIT_REFUSED
    host.PLAN_PATH = "" if a.dry_run else a.from_plan
    found = [s for s in planned
             if (not a.only or s.get("name") in a.only) and not host.skipped(s.get("name"), s["sessionId"], a.skip)]
    live = host._live_session_ids()
    if not a.dry_run:
        host.log(f"=== relaunch from plan {a.from_plan}: {len(found)} session(s)")
        if host.tmux_run("has-session", "-t", a.tmux_session).returncode != 0:
            host.tmux("new-session", "-d", "-s", a.tmux_session)
    before = {p.name for p in host.SESSIONS.glob("*.json")}
    running = 0  # sessions of the plan that are already live: a rerun has nothing to do for them
    generations: dict[str, int] = {}  # old session id -> the generation its identity was at before the launch
    launched: list[tuple[dict, str, str, str]] = []  # (planned entry, "fresh"|"resume", session id to resume, pane)
    for s in found:
        action, value = host._cont().reboot_action(s, host.continuations(), now=host.time.time(), plan_created=created,
                                              prompts_now=host.prompt_count(s["sessionId"]))
        if action == "fresh" and (why := host.check_unavailable()):
            action, value = "resume", why
        target = value if action in ("consumed", "successor") else s["sessionId"]
        unverified = "" if action in ("consumed", "successor") else str((s.get("launched") or {}).get("sessionId") or "")
        if unverified and unverified in live:
            host.log(f"SKIP {host.label(s)}: session {unverified[:8]}, launched from its handoff and not verified, is still "
                  f"running; check its window")
            continue
        if target in live or s["sessionId"] in live:
            host.log(f"SKIP {host.label(s)}: session {target[:8]} is already live")
            running += 1
            continue
        if not Path(s.get("cwd") or "/nonexistent").is_dir():
            host.log(f"SKIP {host.label(s)}: cwd {s.get('cwd')} no longer exists")
            continue
        if identity := str((s.get("continuation") or {}).get("identity") or ""):
            current, why = host.identity_generation(identity)
            if current is None:
                host.log(f"SKIP {host.label(s)}: could not check whether {identity} was held again ({why}); run "
                      f"--from-plan again")
                continue
            if moved := host._cont().seat_moved(s, action, current):
                host.log(f"SKIP {host.label(s)}: {identity} {moved}; not relaunched")
                continue
            generations[s["sessionId"]] = current
        if unverified:
            instead = "starting fresh on it again" if action == "fresh" else "resuming the old session instead"
            host.log(f"{host.label(s)}: session {unverified[:8]} was launched from its handoff and not verified; {instead}")
        first = ""
        if action == "fresh":
            plan = s["continuation"]
            first = host._cont().first_prompt(plan["nonce"], plan["path"] if plan.get("partial") else "")
            if not a.dry_run:
                now = host.time.time()
                held = generations[s["sessionId"]]  # a launch that was not verified has moved it past the plan's
                record = host._cont().new_record(
                    identity=plan["identity"], generation=held, nonce=plan["nonce"],
                    path=Path(plan["path"]), expires_at=min(now + host._cont().TTL_S, created + host._cont().REBOOT_TTL_S),
                    written_at=now, old_session_id=s["sessionId"], seat=s["nx_seat"], draft=plan.get("draft"))
                host._cont().write_record(host.continuations(), record)
        elif action == "resume":
            host.log(f"{host.label(s)}: resuming, not fresh: {value}")
        elif action == "successor" and s["successor"].get("unverified"):
            host.log(f"{host.label(s)}: resuming {value[:8]} (started unverified: no identity/seat)")
        elif action == "successor":
            host.log(f"{host.label(s)}: session {value[:8]} took over from it; resuming that one")
        else:
            host.log(f"{host.label(s)}: its continuation was already read by session {value[:8]}; resuming that one")
        cmd = host.relaunch_command({**s, "sessionId": target}, fresh=action == "fresh", first_prompt=first)
        if a.dry_run:
            print(f"{host.label(s)}  {'fresh' if action == 'fresh' else 'resume'}\n    {cmd}")
            continue
        if action == "fresh":
            host.record_launch(s, "", generations[s["sessionId"]] + 1)
        out = host.tmux_run("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", a.tmux_session, "-n", host.label(s),
                       "-c", s["cwd"], f"{cmd}; exec $SHELL -l")
        pane = out.stdout.strip()
        if out.returncode != 0 or not pane:
            host.log(f"FAIL {host.label(s)}: could not open a window in {a.tmux_session} ({out.stderr.strip()[:160]})")
            continue
        host.log(f"launched {host.label(s)} in {pane}: {'fresh on ' + s['continuation']['path'] if first else 'resume ' + target[:8]}")
        launched.append((s, "fresh" if first else "resume", target, pane))
    if a.dry_run:
        print(f"{len(found)} session(s) in the plan")
        return 0
    pending, deadline = list(launched), host.time.time() + a.verify_timeout
    back: list[tuple[dict, str, dict]] = []
    woken: list[dict] = []
    while pending and host.time.time() < deadline:
        for path in host.SESSIONS.glob("*.json"):
            d = host.read(path) or {}
            if not host.alive(int(d.get("pid", 0) or 0)):
                continue
            pane = str(d.get("tmux", "")).rsplit(".", 1)[-1]
            for entry in list(pending):
                s, kind, target, window = entry
                if kind == "resume" and d.get("sessionId") == target:
                    woken.append(host._resumed(d, path, window))
                elif not (kind == "fresh" and path.name not in before and pane == window):
                    continue
                pending.remove(entry)
                back.append((s, kind, d))
                host.log(f"OK {host.label(s)}: back as pid {d.get('pid')} ({str(d.get('sessionId'))[:8]})")
                now_at = generations.get(s["sessionId"])
                generation = None if now_at is None else now_at + 1
                sid = str(d.get("sessionId"))
                if kind == "fresh":
                    host.record_launch(s, sid, generation)
                else:  # a resumed session that had started unverified stays marked so
                    was = s.get("successor") or {}
                    host.record_successor(s, sid, generation,
                                       unverified=bool(was.get("unverified")) and was.get("sessionId") == sid)
        if pending:
            host.time.sleep(1)
    host.TO_WAKE.extend(woken)
    host.wake_resumed()
    fresh = 0
    for s, kind, d in back:
        if kind == "fresh":
            sid = str(d.get("sessionId"))
            deadline = host.time.time() + a.verify_timeout
            nonce = s["continuation"]["nonce"]
            while not host.transcript_has(sid, nonce) and host.time.time() < deadline:
                host.time.sleep(1)
            if not host.transcript_has(sid, nonce):
                host.log(f"WARN {host.label(s)}: fresh, but its transcript never recorded the first prompt; check its window")
                continue
            fresh += 1
            host.note_verification(host.label(s), {**s, "continuation": {**s["continuation"], "armed": True}}, sid)
    for s, _kind, _target, _pane in pending:
        host.log(f"FAIL {host.label(s)}: no live session after {a.verify_timeout}s; check its {a.tmux_session} window")
    resumed = sum(1 for _s, kind, _d in back if kind == "resume")
    unchecked = [host.label(s) for s, _kind, _d in back if (s.get("successor") or {}).get("unverified")]
    host.log(f"=== relaunch from plan done: {len(back)} of {len(found)} back ({fresh} fresh, {host.verified_tally()}, "
        f"{resumed} resumed)" + (f"; started unverified: {', '.join(unchecked)}" if unchecked else "")
        + (f"; {running} already live" if running else ""))
    return 0 if len(back) + running == len(found) else 1


def hold_for_reboot(host: Host, found: list[dict], handoffs: dict[str, str]) -> int:
    """--handoffs-only: write each continuation's record for a day and restart nothing."""
    held = 0
    for s in found:
        handoff = handoffs.get(s["sessionId"], "")
        if not handoff:
            continue
        if seat := host.ensure_seat(s):
            host.log(f"{host.label(s)}: {seat}")
        why, refused = host.record_continuation(s, handoff, host._cont().REBOOT_TTL_S)
        if why:
            host.log(f"{host.label(s)}: {'REFUSED: ' if refused else ''}no restart record ({why}); after a reboot it is "
                  f"resumed, not started fresh")
        else:
            held += 1
    host.log(f"=== handoffs only: {held} of {len(found)} session(s) recorded for a fresh start; nothing restarted. "
        f"After the reboot: claude-restart-sessions --from-plan {host.PLAN_PATH}")
    return 0 if held == len(found) else 1

def _write_handoffs(host: Host, found: list[dict], ready: set[str], wait: int, timeout: int, sender: str) -> dict[str, str]:
    asked: dict[str, tuple[dict, str, float]] = {}
    refused: set[str] = set()  # sessions whose file has been said to be incomplete
    told: set[str] = set()  # and those told why, once each
    mailed: dict[str, int] = {}  # sessionId -> consecutive idle reads with no handoff file yet
    done: dict[str, str] = {}
    waiting = list(found)
    start = host.time.time()
    while True:
        for s in list(waiting):
            if not host.alive(s["pid"]):
                host.log(f"SKIP {host.label(s)}: pid {s['pid']} already gone")
                waiting.remove(s)
            elif host.status(s) in ready:
                waiting.remove(s)
                path = host.handoff_path(s)
                if Path(path).exists():
                    host.log(f"SKIP {host.label(s)}: {path} already exists; no handoff asked, not restarted")
                    continue
                if host.continuations() in Path(path).parents:
                    try:
                        host._cont().ensure_dir(Path(path).parent)
                    except OSError as e:
                        host.log(f"SKIP {host.label(s)}: cannot create {Path(path).parent} ({e}); no handoff asked, not restarted")
                        continue
                t0 = host.time.time()
                how = "mail"
                n0 = host.prompt_count(s["sessionId"])
                if not host.has_channel(s):
                    how = "typed (launched without the conexus channel)"
                elif not host.mail_ask(s, path, sender, ttl=timeout + 300):
                    how = "typed (not mailed: no identity, or the send failed; the log says which)"
                elif not host.went_busy(s, n0):
                    # The flag is on the command line but the channel may not be live, or the
                    # model may not act on the mail: fall back rather than wait out the timeout.
                    how = "typed (the mail started no turn within 60s)"
                if how != "mail":
                    host.withdraw_ask(s["sessionId"])  # a mailed ask the typed one replaces (no-op if none was sent)
                    if not host.typed_ask(s, path):
                        continue
                asked[s["sessionId"]] = (s, path, t0)
                if how == "mail":
                    mailed[s["sessionId"]] = 0
                host.log(f"handoff asked of {host.label(s)} by {how} -> {path}")
            elif host.time.time() - start > wait:
                host.log(f"SKIP {host.label(s)}: still {host.status(s)} after {wait}s; no handoff asked, not restarted")
                waiting.remove(s)
        for sid, (s, path, t0) in asked.items():
            if sid in done:
                continue
            if sid in mailed and not Path(path).exists() and host.status(s) in ready:
                # The mail turn ended and no handoff was started: the model declined the mail
                # (it reads as unattested) or did something else. Two idle reads 5 s apart, then
                # ask once by typing, which the session takes as its user's prompt.
                mailed[sid] += 1
                if mailed[sid] >= 2:
                    del mailed[sid]
                    host.withdraw_ask(sid)  # declined: the typed ask replaces it
                    t1 = host.time.time()  # before typing: submit waits for busy, and the file may land first
                    if host.typed_ask(s, path):
                        asked[sid] = (s, path, t1)
                        host.log(f"handoff asked of {host.label(s)} by typed (its mail turn ended with no handoff) -> {path}")
                    else:
                        done[sid] = ""
                    continue
            elif sid in mailed:
                mailed[sid] = 0
            plan = host.continuation_plan(s)
            try:
                st = Path(path).stat()
                text = Path(path).read_text(encoding="utf-8", errors="replace")
                # The whole document is the completeness proof: header, every section filled, the marker last
                # (nexus-cmqe8 refused a byte floor that rejected a complete short handoff; nexus-7t5q1 replaced it).
                why = host._cont().validate_document(text, host.continuation_owner(plan), plan["nonce"])
                settled = st.st_mtime >= t0 and host.time.time() - st.st_mtime > 10
                if settled and why and sid not in refused:
                    refused.add(sid)
                    host.log(f"handoff of {host.label(s)} not accepted yet: {why}")
                # Idle with a file that does not pass: the session believes it is done. Tell it once, and give the
                # rewrite a whole timeout; a later mtime than this is what counts as the rewrite.
                if settled and why and sid not in told and host.status(s) in ready:
                    told.add(sid)
                    since = host.time.time()
                    if how := host.tell_rejected(s, path, why, sender, timeout + 300):
                        host.log(f"told {host.label(s)} why, by {how}; waiting up to {timeout}s for a rewrite")
                        asked[sid] = (s, path, since)
                        mailed.pop(sid, None)
                        continue
                written = settled and not why
            except OSError:
                written = False
            if written and host.status(s) in ready:
                done[sid] = path
                s["handoff_prompts"] = host.prompt_count(sid)
                try:
                    os.chmod(path, 0o600)
                    plan.update(sha256=host._cont().file_sha256(path), expires_at=host.time.time() + host._cont().TTL_S)
                    host.record_in_plan(s)
                except OSError as e:
                    host.log(f"WARN {host.label(s)}: could not secure and hash {path} ({e})")
                host.log(f"handoff written by {host.label(s)}: {path} ({st.st_size} bytes)")
            elif not host.alive(s["pid"]):
                done[sid] = ""
                host.log(f"SKIP {host.label(s)}: pid {s['pid']} exited before its handoff was written")
            elif host.time.time() - t0 > timeout:
                done[sid] = ""
                host.log(f"SKIP {host.label(s)}: no handoff at {path} after {timeout}s; left running, not restarted")
            if sid in done:
                host.withdraw_ask(sid)  # written or given up: either way the mailed ask has done its work
        if not waiting and all(sid in done for sid in asked):
            break
        host.time.sleep(5)
    return {sid: p for sid, p in done.items() if p}
