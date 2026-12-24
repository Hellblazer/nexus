# SPDX-License-Identifier: AGPL-3.0-or-later
# ruff: noqa: T201 -- part of a CLI script: print() is its output
"""The continuation half of ``claude-restart-sessions`` (nexus-7t5q1): the handoff a fresh session starts on, the
record its start check reads, the verdict, and the relaunch from a plan after a reboot.

The script loads this file by path, hands it its own globals (:func:`bind`) and aliases the public names. ``S`` reads
and writes those globals at call time, so a name a test replaces on the script is the name used here. The file
format and the verify-or-refuse rules are ``nexus.identity.continuation``.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
from pathlib import Path


class _Script:
    """The script's globals as attributes, live."""

    def __init__(self) -> None:
        self.__dict__["_names"] = {}

    def __getattr__(self, name: str):
        try:
            return self.__dict__["_names"][name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value) -> None:
        self.__dict__["_names"][name] = value


S = _Script()


def bind(names: dict) -> None:
    S.__dict__["_names"] = names


#: The keys of a session entry a reboot needs to relaunch it on its continuation.
_PLANNED_KEYS = ("continuation", "handoff_prompts", "nx_seat", "launched", "successor")
#: How long a fresh session gets to make its first tool call before the restart stops waiting to see it.
VERIFY_WAIT = 120

def identity_lookup(sid: str) -> tuple[dict, str]:
    """(view, "") for the identity session *sid* holds, ({}, "") when no identity has held it, ({}, why) when nx
    could not say. A failed call is never read as "holds no identity": such a session would be handed its file
    unverified."""
    try:
        r = S._nx_identity("show", "--session", sid, "--json")
    except (OSError, S.subprocess.SubprocessError) as e:
        return {}, f"nx identity show failed ({type(e).__name__})"
    if r.returncode != 0:
        if "unknown_session" in (r.stdout or "") + (r.stderr or ""):
            return {}, ""
        return {}, f"nx identity show failed: {S._identity_error(r)}"
    try:
        body = json.loads(r.stdout)
    except ValueError:
        body = None
    if not isinstance(body, dict) or not S._IDENTITY_ID.fullmatch(str(body.get("id") or "")):
        return {}, "nx identity show named no identity id"
    S.VIEWS[sid], S.IDENTITIES[sid] = body, (str(body["id"]), "")
    return body, ""


def identity_now(sid: str) -> dict:
    """The identity a session holds now, or {} when it has none or nx could not say."""
    return S.identity_lookup(sid)[0]


def _viewed(sid: str) -> tuple[dict, str]:
    """The identity view this run already read for *sid* (the ask's address came from it), else looked up now."""
    view = S.VIEWS.get(sid) or {}
    if view and S.IDENTITIES.get(sid, ("", ""))[0] == view.get("id"):
        return view, ""
    return S.identity_lookup(sid)


def continuation_plan(s: dict) -> dict:
    """The identity, generation, nonce and path of *s*'s continuation, made once per session and run and kept in
    `s["continuation"]`. With no identity the file still goes under the continuations directory, in one named for
    the session; the fresh session cannot verify that one."""
    if not s.get("continuation"):
        held, failed = S._viewed(s["sessionId"])
        nonce = S._cont().new_nonce()
        ident = str(held.get("id") or "")
        generation = held.get("generation")
        path = S._cont().continuation_path(S.continuations(), ident or f"session-{s['sessionId'][:8]}", nonce)
        s["continuation"] = {"identity": ident, "generation": generation if type(generation) is int else None,
                             "nonce": nonce, "path": str(path)}
        if failed:
            s["continuation"]["lookup_failed"] = failed
    return s["continuation"]


def continuation_owner(plan: dict) -> str:
    """The name the file's header and last line carry: its directory's (the identity id, else the session)."""
    return Path(plan["path"]).parent.name


def handoff_path(s: dict) -> str:
    return S.continuation_plan(s)["path"]


def record_in_plan(s: dict) -> None:
    """Copy *s*'s continuation (identity, generation, sha256, nonce, expiry) into this run's plan, so --from-plan can
    relaunch it after a reboot. A plan that cannot be rewritten is logged and the restart goes on."""
    if not S.PLAN_PATH:
        return
    try:
        body = json.loads(Path(S.PLAN_PATH).read_text(encoding="utf-8"))
        for entry in body["sessions"]:
            if entry.get("sessionId") == s["sessionId"]:
                entry.update({k: s[k] for k in _PLANNED_KEYS if k in s})
        tmp = f"{S.PLAN_PATH}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(body, fh, default=str)
        os.replace(tmp, S.PLAN_PATH)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        S.log(f"WARN {S.label(s)}: could not record its continuation in the plan {S.PLAN_PATH} ({e})")


def _note_in_plan(s: dict, key: str, session_id: str, generation: int | None, **marks: bool) -> None:
    plan = s.get("continuation")
    if not plan:
        return
    if generation is None and type(plan.get("generation")) is int:
        generation = plan["generation"] + 1
    s[key] = {"sessionId": session_id, "generation": generation, **marks}
    S.record_in_plan(s)


def record_launch(s: dict, session_id: str, generation: int | None = None) -> None:
    """Note that a launch onto *s*'s handoff was made ("" for one that has not registered), and the generation its
    identity is at with it: by default one past the recorded one. It is not a takeover (:func:`record_successor`), so
    --from-plan never resumes it; it only keeps that launch from reading as someone else having held the seat."""
    _note_in_plan(s, "launched", session_id, generation)


def record_successor(s: dict, session_id: str, generation: int | None = None, *, unverified: bool = False) -> None:
    """Note in this run's plan that *session_id* took over from *s*, so --from-plan resumes that one and never starts
    the old handoff again. Called for a plain resume, and for a fresh start only once its start check verified the
    handoff and used the record. A session with no identity or seat is handed its file with no check to run: it is
    recorded too, as *unverified*, since it is the one that works on from here. *generation* is what its identity is
    at; by default one past the recorded one."""
    _note_in_plan(s, "successor", session_id, generation, **({"unverified": True} if unverified else {}))


def identity_generation(identity: str) -> tuple[int | None, str]:
    """(generation, "") that *identity* is at now, or (None, why) when nx could not say."""
    try:
        r = S._nx_identity("show", identity, "--json")
    except (OSError, S.subprocess.SubprocessError) as e:
        return None, f"nx identity show failed ({type(e).__name__})"
    if r.returncode != 0:
        return None, f"nx identity show failed: {S._identity_error(r)}"
    try:
        generation = json.loads(r.stdout)["generation"]
    except (ValueError, KeyError, TypeError):
        return None, "nx identity show named no generation"
    return (generation, "") if type(generation) is int else (None, "nx identity show named no generation")


def finish_plan(path: str) -> None:
    """Drop this run's plan, unless it records continuations: those are what --from-plan relaunches from after a
    reboot, and prune_plans removes the file after a day."""
    try:
        keep = any("continuation" in e for e in json.loads(Path(path).read_text(encoding="utf-8"))["sessions"])
    except (OSError, ValueError, KeyError, TypeError):
        keep = False
    if keep:
        S.log(f"plan kept for a relaunch after a reboot (within 24 h): claude-restart-sessions --from-plan {path}")
    else:
        S._drop_plan(path)


def record_continuation(s: dict, handoff: str, ttl: float, draft: str = "") -> tuple[str, bool]:
    """:func:`_write_record`, and where no record was written the accepted hash is dropped from this run's plan, so
    --from-plan resumes the session, as the log says it will, and does not start it fresh on a file nothing can
    verify."""
    why, refused = _write_record(s, handoff, ttl, draft)
    plan = s.get("continuation") or {}
    if why and "sha256" in plan:
        for key in ("sha256", "expires_at", "armed"):
            plan.pop(key, None)
        S.record_in_plan(s)
    return why, refused


def _write_record(s: dict, handoff: str, ttl: float, draft: str) -> tuple[str, bool]:
    """Write the restart record the fresh session's start check reads (`expected.json`, and this run's plan).

    ``("", False)`` when written; else ``(why, refused)``. *refused* is False only for a session that holds no
    identity, or no seat: it has nothing to verify against and may be handed its file unverified. Every other
    failure refuses the handoff."""
    plan = s.get("continuation") or {}
    if plan.get("path") != handoff:
        return "this run did not ask for that file", True
    if plan.get("lookup_failed"):
        return f"{plan['lookup_failed']} when it was asked", True
    held, failed = S.identity_lookup(s["sessionId"])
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
    now = S.time.time()
    if draft:
        plan["draft"] = draft
    try:
        record = S._cont().new_record(identity=plan["identity"], generation=held["generation"], nonce=plan["nonce"],
                                      path=Path(handoff), expires_at=now + ttl, written_at=now,
                                      old_session_id=s["sessionId"], seat=s["nx_seat"], draft=plan.get("draft"))
        if plan.get("sha256") and record["sha256"] != plan["sha256"]:
            return "the file changed after it was accepted", True
        S._cont().write_record(S.continuations(), record)
    except (OSError, ValueError) as e:
        return f"the record could not be written ({type(e).__name__}: {e})", True
    plan.update(generation=record["generation"], sha256=record["sha256"], expires_at=record["expires_at"], armed=True)
    if S._cont().prompt_rest(handoff):
        plan["partial"] = True  # too long to be shown whole: the fresh session is told to read the rest
    S.record_in_plan(s)
    return "", False


def arm_continuation(s: dict, handoff: str, draft: str) -> tuple[str, str]:
    """Record *s*'s continuation: ``(first prompt, "")`` for the fresh session, or ``("", why)`` when the handoff is
    refused. Only a session with no identity or no seat is handed its file unverified, on `cat <file>`."""
    why, refused = S.record_continuation(s, handoff, S._cont().TTL_S, draft)
    if refused:
        return "", why
    if why:
        S.log(f"{S.label(s)}: no restart record ({why}); the fresh session reads its handoff unverified")
        return f"cat {handoff}" + (f" {draft}" if draft else ""), ""
    rest = S._cont().prompt_rest(handoff)
    return S._cont().first_prompt(s["continuation"]["nonce"], rest), ""


def handoff_marker(s: dict) -> str:
    plan = S.continuation_plan(s)
    return S._cont().completion_line(S.continuation_owner(plan), plan["nonce"])


def handoff_prompt(s: dict, path: str, mailed: bool = False) -> str:
    origin = S.origin_note(s, path) if mailed else ""
    plan = S.continuation_plan(s)
    header = S._cont().header_lines(S.continuation_owner(plan), plan["generation"] or 0, plan["nonce"],
                                  S.time.time() + S._cont().TTL_S)
    return (origin + f"Restart handoff for {S.label(s)} (coordinated restart; this session restarts with a fresh context "
            f"and is given the file you write). Write your continuation handoff now as the conexus continuation "
            f"command does (run `nx command-context continuation --target {path}` for the working state, and if nx "
            f"refuses --target, run it without that flag; do its session-retro audits), save it to {path}, and do not invoke the conexus:continuation skill or command: "
            f"it names another file, and every session is writing one at once. Keep the whole file under {S._cont().FULL_DOCUMENT_CHARS - 500} "
            f"characters, so the new session gets all of it without reading the file. The file starts with these four lines exactly:\n"
            + "\n".join(header) + "\n"
            f"then a `{S._cont().TITLE_PREFIX} <topic>` title, then these `## ` headings, each with something under it: "
            + "; ".join(S._cont().HEADINGS) + ". "
            f"Do not ask questions; if the working state has no repository or beads, write the handoff from this "
            f"conversation. Also list peers you are mid-conversation with (name and what each is waiting on), "
            f"board topics you subscribe to, and your threads board entry title so the fresh session keeps it. "
            f"Start no other work. The file's last line must be exactly: {S.handoff_marker(s)} . "
            f"When the file is complete, reply with only: cat {path}")


def tell_rejected(s: dict, path: str, why: str, sender: str, ttl: int) -> str:
    """Tell *s* why its handoff at *path* was not accepted, so it can rewrite it: "mail" or "typed" for how it was
    told, "" when it could not be. Mailed like the ask, typed where the session has no channel or the mail started
    no turn, and never typed over unsent text."""
    notice = (f"claude-restart-sessions has not accepted your restart handoff at {path}: {why}. Nothing has been "
              f"restarted. Rewrite that file so it passes: keep its four header lines and its title, give each of "
              f"these `## ` headings something under it: {'; '.join(S._cont().HEADINGS)}; and end it with exactly: "
              f"{S.handoff_marker(s)} . Then reply with only: cat {path}")
    sid = s["sessionId"]
    if S.has_channel(s):
        before = S.prompt_count(sid)
        S.withdraw_ask(sid)
        if (S.mail_ask(s, path, sender, ttl=ttl, body=S.origin_note(s, path) + notice,
                       note=f"mailing {S.label(s)} why its handoff was not accepted")
                and S.went_busy(s, before)):
            return "mail"
        S.withdraw_ask(sid)
    if S.typed_note(s, notice):
        return "typed"
    S.log(f"WARN {S.label(s)}: not told why its handoff was not accepted: unsent text in its prompt")
    return ""


def relaunch_hint(s: dict) -> str:
    """How the operator brings back a fresh start that did not take, without handing the file over by hand: the
    plan's relaunch, which goes through the start check. A session no check can run for, or a run with no plan, has
    only its old session to go back to."""
    name = s.get("name")
    if (s.get("continuation") or {}).get("armed") and S.PLAN_PATH:
        return (f"claude-restart-sessions --from-plan {S.PLAN_PATH}"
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


def verification(plan: dict, session_id: str, wait: float = VERIFY_WAIT) -> str:
    """"" once the new session's start check used up the restart record and said so for this nonce; else why not."""
    deadline = S.time.time() + wait
    while True:
        used = S._cont().verified(S.continuations(), plan["identity"], session_id, plan["nonce"])
        said = S.start_verdict(session_id, plan["nonce"])
        if said == "refused":
            return "its start check refused it"
        if used and said == "verified":
            return ""
        if S.time.time() > deadline:
            if not used:
                return "the start check never used its record (it is off, or did not run)"
            return "its transcript shows no 'continuation verified' from the start check"
        S.time.sleep(2)


def note_verification(name: str, s: dict, session_id: str) -> None:
    plan = s.get("continuation") or {}
    if not plan.get("armed"):
        return
    why = S.verification(plan, session_id)
    if why:
        S.log(f"WARN {name}: continuation NOT verified: {why}")
    else:
        S.VERIFIED.add(s["sessionId"])
        S.record_successor(s, session_id, (s.get("launched") or {}).get("generation"))
        if plan.get("partial"):
            S.PARTIAL.add(s["sessionId"])
            S.log(f"OK {name}: continuation verified for the part shown; the first part of {plan['path']} is in its "
                  f"context and it was told to read the rest, which is not checked")
        else:
            S.log(f"OK {name}: continuation verified; the text of {plan['path']} is in its context")


def verified_tally() -> str:
    """The done line's "M verified", with how many of them were shown only part of their file."""
    return f"{len(S.VERIFIED)} verified" + (f" ({len(S.PARTIAL)} partial)" if S.PARTIAL else "")


def check_unavailable() -> str:
    """"" when a restarted session's start check can run here; else why not.

    It takes the installed conexus plugin's ``continuation-check`` hook and an nx that has that verb. Without both, a
    fresh session is given nothing and left with a prompt about text it never got."""
    try:
        data = json.loads(S.INSTALLED.read_text(encoding="utf-8"))
        entries = data.get("plugins", data).get(f"conexus@{S.MARKETPLACE}") or []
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
    nx = Path(S._nx_binary())
    hook = str(nx.with_name("nx-hook")) if nx.parent != Path(".") else "nx-hook"
    env = {k: v for k, v in os.environ.items() if k not in S._SESSION_ENV}
    try:  # an empty payload is not a `startup`: the verb, where it exists, reads and says nothing
        r = S.subprocess.run([hook, "continuation-check"], input="{}", capture_output=True, text=True, encoding="utf-8",
                             timeout=60, env=env)
    except (OSError, S.subprocess.SubprocessError) as e:
        return f"{hook} could not be run ({type(e).__name__})"
    if r.returncode != 0 or "unknown verb" in r.stderr:
        return f"the installed nx ({nx}) has no continuation-check hook"
    return ""


def _live_session_ids() -> set[str]:
    records = [S.read(p) or {} for p in S.SESSIONS.glob("*.json")]
    return {d.get("sessionId") for d in records if S.alive(int(d.get("pid", 0) or 0))}


def revive_plan(a: argparse.Namespace) -> int:
    """After a reboot (--from-plan): relaunch one plan's sessions, each in a new window of --tmux-session. One whose
    continuation is still good starts fresh on it with NX_SEAT; one whose continuation was already read resumes the
    session that read it; any other is resumed, and the log says why."""
    try:
        _server, planned, _skipped = S.load_plan(a.from_plan)
        created = float(json.loads(Path(a.from_plan).read_text(encoding="utf-8"))["created"])
    except (S.PlanError, OSError, ValueError, KeyError) as e:
        S.log(f"ABORT: {e}")
        print(f"ABORT: {e}")
        return S.EXIT_REFUSED
    S.PLAN_PATH = "" if a.dry_run else a.from_plan
    found = [s for s in planned
             if (not a.only or s.get("name") in a.only) and not S.skipped(s.get("name"), s["sessionId"], a.skip)]
    live = S._live_session_ids()
    if not a.dry_run:
        S.log(f"=== relaunch from plan {a.from_plan}: {len(found)} session(s)")
        if S.tmux_run("has-session", "-t", a.tmux_session).returncode != 0:
            S.tmux("new-session", "-d", "-s", a.tmux_session)
    before = {p.name for p in S.SESSIONS.glob("*.json")}
    running = 0  # sessions of the plan that are already live: a rerun has nothing to do for them
    generations: dict[str, int] = {}  # old session id -> the generation its identity was at before the launch
    launched: list[tuple[dict, str, str, str]] = []  # (planned entry, "fresh"|"resume", session id to resume, pane)
    for s in found:
        action, value = S._cont().reboot_action(s, S.continuations(), now=S.time.time(), plan_created=created,
                                              prompts_now=S.prompt_count(s["sessionId"]))
        if action == "fresh" and (why := S.check_unavailable()):
            action, value = "resume", why
        target = value if action in ("consumed", "successor") else s["sessionId"]
        unverified = "" if action in ("consumed", "successor") else str((s.get("launched") or {}).get("sessionId") or "")
        if unverified and unverified in live:
            S.log(f"SKIP {S.label(s)}: session {unverified[:8]}, launched from its handoff and not verified, is still "
                  f"running; check its window")
            continue
        if target in live or s["sessionId"] in live:
            S.log(f"SKIP {S.label(s)}: session {target[:8]} is already live")
            running += 1
            continue
        if not Path(s.get("cwd") or "/nonexistent").is_dir():
            S.log(f"SKIP {S.label(s)}: cwd {s.get('cwd')} no longer exists")
            continue
        if identity := str((s.get("continuation") or {}).get("identity") or ""):
            current, why = S.identity_generation(identity)
            if current is None:
                S.log(f"SKIP {S.label(s)}: could not check whether {identity} was held again ({why}); run "
                      f"--from-plan again")
                continue
            if moved := S._cont().seat_moved(s, action, current):
                S.log(f"SKIP {S.label(s)}: {identity} {moved}; not relaunched")
                continue
            generations[s["sessionId"]] = current
        if unverified:
            instead = "starting fresh on it again" if action == "fresh" else "resuming the old session instead"
            S.log(f"{S.label(s)}: session {unverified[:8]} was launched from its handoff and not verified; {instead}")
        first = ""
        if action == "fresh":
            plan = s["continuation"]
            first = S._cont().first_prompt(plan["nonce"], plan["path"] if plan.get("partial") else "")
            if not a.dry_run:
                now = S.time.time()
                held = generations[s["sessionId"]]  # a launch that was not verified has moved it past the plan's
                record = S._cont().new_record(
                    identity=plan["identity"], generation=held, nonce=plan["nonce"],
                    path=Path(plan["path"]), expires_at=min(now + S._cont().TTL_S, created + S._cont().REBOOT_TTL_S),
                    written_at=now, old_session_id=s["sessionId"], seat=s["nx_seat"], draft=plan.get("draft"))
                S._cont().write_record(S.continuations(), record)
        elif action == "resume":
            S.log(f"{S.label(s)}: resuming, not fresh: {value}")
        elif action == "successor" and s["successor"].get("unverified"):
            S.log(f"{S.label(s)}: resuming {value[:8]} (started unverified: no identity/seat)")
        elif action == "successor":
            S.log(f"{S.label(s)}: session {value[:8]} took over from it; resuming that one")
        else:
            S.log(f"{S.label(s)}: its continuation was already read by session {value[:8]}; resuming that one")
        cmd = S.relaunch_command({**s, "sessionId": target}, fresh=action == "fresh", first_prompt=first)
        if a.dry_run:
            print(f"{S.label(s)}  {'fresh' if action == 'fresh' else 'resume'}\n    {cmd}")
            continue
        if action == "fresh":
            S.record_launch(s, "", generations[s["sessionId"]] + 1)
        out = S.tmux_run("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", a.tmux_session, "-n", S.label(s),
                       "-c", s["cwd"], f"{cmd}; exec $SHELL -l")
        pane = out.stdout.strip()
        if out.returncode != 0 or not pane:
            S.log(f"FAIL {S.label(s)}: could not open a window in {a.tmux_session} ({out.stderr.strip()[:160]})")
            continue
        S.log(f"launched {S.label(s)} in {pane}: {'fresh on ' + s['continuation']['path'] if first else 'resume ' + target[:8]}")
        launched.append((s, "fresh" if first else "resume", target, pane))
    if a.dry_run:
        print(f"{len(found)} session(s) in the plan")
        return 0
    pending, deadline = list(launched), S.time.time() + a.verify_timeout
    back: list[tuple[dict, str, dict]] = []
    woken: list[dict] = []
    while pending and S.time.time() < deadline:
        for path in S.SESSIONS.glob("*.json"):
            d = S.read(path) or {}
            if not S.alive(int(d.get("pid", 0) or 0)):
                continue
            pane = str(d.get("tmux", "")).rsplit(".", 1)[-1]
            for entry in list(pending):
                s, kind, target, window = entry
                if kind == "resume" and d.get("sessionId") == target:
                    woken.append(S._resumed(d, path, window))
                elif not (kind == "fresh" and path.name not in before and pane == window):
                    continue
                pending.remove(entry)
                back.append((s, kind, d))
                S.log(f"OK {S.label(s)}: back as pid {d.get('pid')} ({str(d.get('sessionId'))[:8]})")
                now_at = generations.get(s["sessionId"])
                generation = None if now_at is None else now_at + 1
                sid = str(d.get("sessionId"))
                if kind == "fresh":
                    S.record_launch(s, sid, generation)
                else:  # a resumed session that had started unverified stays marked so
                    was = s.get("successor") or {}
                    S.record_successor(s, sid, generation,
                                       unverified=bool(was.get("unverified")) and was.get("sessionId") == sid)
        if pending:
            S.time.sleep(1)
    S.TO_WAKE.extend(woken)
    S.wake_resumed()
    fresh = 0
    for s, kind, d in back:
        if kind == "fresh":
            sid = str(d.get("sessionId"))
            deadline = S.time.time() + a.verify_timeout
            nonce = s["continuation"]["nonce"]
            while not S.transcript_has(sid, nonce) and S.time.time() < deadline:
                S.time.sleep(1)
            if not S.transcript_has(sid, nonce):
                S.log(f"WARN {S.label(s)}: fresh, but its transcript never recorded the first prompt; check its window")
                continue
            fresh += 1
            S.note_verification(S.label(s), {**s, "continuation": {**s["continuation"], "armed": True}}, sid)
    for s, _kind, _target, _pane in pending:
        S.log(f"FAIL {S.label(s)}: no live session after {a.verify_timeout}s; check its {a.tmux_session} window")
    resumed = sum(1 for _s, kind, _d in back if kind == "resume")
    unchecked = [S.label(s) for s, _kind, _d in back if (s.get("successor") or {}).get("unverified")]
    S.log(f"=== relaunch from plan done: {len(back)} of {len(found)} back ({fresh} fresh, {S.verified_tally()}, "
        f"{resumed} resumed)" + (f"; started unverified: {', '.join(unchecked)}" if unchecked else "")
        + (f"; {running} already live" if running else ""))
    return 0 if len(back) + running == len(found) else 1


def hold_for_reboot(found: list[dict], handoffs: dict[str, str]) -> int:
    """--handoffs-only: write each continuation's record for a day and restart nothing."""
    held = 0
    for s in found:
        handoff = handoffs.get(s["sessionId"], "")
        if not handoff:
            continue
        if seat := S.ensure_seat(s):
            S.log(f"{S.label(s)}: {seat}")
        why, refused = S.record_continuation(s, handoff, S._cont().REBOOT_TTL_S)
        if why:
            S.log(f"{S.label(s)}: {'REFUSED: ' if refused else ''}no restart record ({why}); after a reboot it is "
                  f"resumed, not started fresh")
        else:
            held += 1
    S.log(f"=== handoffs only: {held} of {len(found)} session(s) recorded for a fresh start; nothing restarted. "
        f"After the reboot: claude-restart-sessions --from-plan {S.PLAN_PATH}")
    return 0 if held == len(found) else 1


#: This run's handoff stamp once write_handoffs picks it: the footprint report finds the handoffs by
#: it when the roll is interrupted before write_handoffs returns them.
def _write_handoffs(found: list[dict], ready: set[str], wait: int, timeout: int, sender: str) -> dict[str, str]:
    asked: dict[str, tuple[dict, str, float]] = {}
    refused: set[str] = set()  # sessions whose file has been said to be incomplete
    told: set[str] = set()  # and those told why, once each
    mailed: dict[str, int] = {}  # sessionId -> consecutive idle reads with no handoff file yet
    done: dict[str, str] = {}
    waiting = list(found)
    start = S.time.time()
    while True:
        for s in list(waiting):
            if not S.alive(s["pid"]):
                S.log(f"SKIP {S.label(s)}: pid {s['pid']} already gone")
                waiting.remove(s)
            elif S.status(s) in ready:
                waiting.remove(s)
                path = S.handoff_path(s)
                if Path(path).exists():
                    S.log(f"SKIP {S.label(s)}: {path} already exists; no handoff asked, not restarted")
                    continue
                if S.continuations() in Path(path).parents:
                    try:
                        S._cont().ensure_dir(Path(path).parent)
                    except OSError as e:
                        S.log(f"SKIP {S.label(s)}: cannot create {Path(path).parent} ({e}); no handoff asked, not restarted")
                        continue
                t0 = S.time.time()
                how = "mail"
                n0 = S.prompt_count(s["sessionId"])
                if not S.has_channel(s):
                    how = "typed (launched without the conexus channel)"
                elif not S.mail_ask(s, path, sender, ttl=timeout + 300):
                    how = "typed (not mailed: no identity, or the send failed; the log says which)"
                elif not S.went_busy(s, n0):
                    # The flag is on the command line but the channel may not be live, or the
                    # model may not act on the mail: fall back rather than wait out the timeout.
                    how = "typed (the mail started no turn within 60s)"
                if how != "mail":
                    S.withdraw_ask(s["sessionId"])  # a mailed ask the typed one replaces (no-op if none was sent)
                    if not S.typed_ask(s, path):
                        continue
                asked[s["sessionId"]] = (s, path, t0)
                if how == "mail":
                    mailed[s["sessionId"]] = 0
                S.log(f"handoff asked of {S.label(s)} by {how} -> {path}")
            elif S.time.time() - start > wait:
                S.log(f"SKIP {S.label(s)}: still {S.status(s)} after {wait}s; no handoff asked, not restarted")
                waiting.remove(s)
        for sid, (s, path, t0) in asked.items():
            if sid in done:
                continue
            if sid in mailed and not Path(path).exists() and S.status(s) in ready:
                # The mail turn ended and no handoff was started: the model declined the mail
                # (it reads as unattested) or did something else. Two idle reads 5 s apart, then
                # ask once by typing, which the session takes as its user's prompt.
                mailed[sid] += 1
                if mailed[sid] >= 2:
                    del mailed[sid]
                    S.withdraw_ask(sid)  # declined: the typed ask replaces it
                    t1 = S.time.time()  # before typing: submit waits for busy, and the file may land first
                    if S.typed_ask(s, path):
                        asked[sid] = (s, path, t1)
                        S.log(f"handoff asked of {S.label(s)} by typed (its mail turn ended with no handoff) -> {path}")
                    else:
                        done[sid] = ""
                    continue
            elif sid in mailed:
                mailed[sid] = 0
            plan = S.continuation_plan(s)
            try:
                st = Path(path).stat()
                text = Path(path).read_text(encoding="utf-8", errors="replace")
                # The whole document is the completeness proof: header, every section filled, the marker last
                # (nexus-cmqe8 refused a byte floor that rejected a complete short handoff; nexus-7t5q1 replaced it).
                why = S._cont().validate_document(text, S.continuation_owner(plan), plan["nonce"])
                settled = st.st_mtime >= t0 and S.time.time() - st.st_mtime > 10
                if settled and why and sid not in refused:
                    refused.add(sid)
                    S.log(f"handoff of {S.label(s)} not accepted yet: {why}")
                # Idle with a file that does not pass: the session believes it is done. Tell it once, and give the
                # rewrite a whole timeout; a later mtime than this is what counts as the rewrite.
                if settled and why and sid not in told and S.status(s) in ready:
                    told.add(sid)
                    since = S.time.time()
                    if how := S.tell_rejected(s, path, why, sender, timeout + 300):
                        S.log(f"told {S.label(s)} why, by {how}; waiting up to {timeout}s for a rewrite")
                        asked[sid] = (s, path, since)
                        mailed.pop(sid, None)
                        continue
                written = settled and not why
            except OSError:
                written = False
            if written and S.status(s) in ready:
                done[sid] = path
                s["handoff_prompts"] = S.prompt_count(sid)
                try:
                    os.chmod(path, 0o600)
                    plan.update(sha256=S._cont().file_sha256(path), expires_at=S.time.time() + S._cont().TTL_S)
                    S.record_in_plan(s)
                except OSError as e:
                    S.log(f"WARN {S.label(s)}: could not secure and hash {path} ({e})")
                S.log(f"handoff written by {S.label(s)}: {path} ({st.st_size} bytes)")
            elif not S.alive(s["pid"]):
                done[sid] = ""
                S.log(f"SKIP {S.label(s)}: pid {s['pid']} exited before its handoff was written")
            elif S.time.time() - t0 > timeout:
                done[sid] = ""
                S.log(f"SKIP {S.label(s)}: no handoff at {path} after {timeout}s; left running, not restarted")
            if sid in done:
                S.withdraw_ask(sid)  # written or given up: either way the mailed ask has done its work
        if not waiting and all(sid in done for sid in asked):
            break
        S.time.sleep(5)
    return {sid: p for sid, p in done.items() if p}
