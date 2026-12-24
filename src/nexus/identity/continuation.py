# SPDX-License-Identifier: AGPL-3.0-or-later
"""Continuation files and the record that lets a restarted session trust one (nexus-7t5q1).

A continuation is the handoff a session writes before it is restarted with an empty context. It lives at
``<config>/continuations/<identity id>/<nonce>.md``, starts with a header naming the identity, generation, nonce and
expiry, carries the nine sections of the continuation command, and ends ``HANDOFF-COMPLETE <identity> <nonce>``.

The restart writes ``expected.json`` beside it: who may act on the file, at which generation, until when, and the
file's sha256. The new session's SessionStart check (:func:`check_start`) compares that record with what actually
started and answers ``continuation verified`` once, or ``continuation REFUSED`` with the reason.

Standard library only, and no ``nexus`` import: ``scripts/claude-restart-sessions`` loads this file by path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: The sections a continuation carries under its ``# Continuation:`` title, in the order the command asks for them.
HEADINGS: tuple[str, ...] = (
    "What just shipped / state at handoff",
    "Where state lives",
    "Literal first actions",
    "Open work / bead graph",
    "Active blockers",
    "Locked contracts / invariants",
    "What you should NOT do",
    "Workflow lessons from this session",
)
TITLE_PREFIX: str = "# Continuation:"
#: How long a record stays good: a planned restart, and one that waits out a reboot.
TTL_S: float = 30 * 60
REBOOT_TTL_S: float = 24 * 3600
#: Continuation files older than this are removed when a new one is about to be written.
KEEP_S: float = 7 * 24 * 3600

PENDING: str = "expected.json"
#: Set to 1 by a restart script on each launch it makes onto a continuation: it turns the start check on for that
#: process where the user setting is off (the plugin default).
CHECK_ENV: str = "NX_RESTART_CONTINUATION_CHECK"
_NONCE = r"[0-9a-f]{32}"
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")
_PRUNABLE = re.compile(rf"{_NONCE}\.md|{_NONCE}\.draft\.txt|consumed-[A-Za-z0-9_-]+\.json|expected\.json")
_LAUNCH_NONCE = re.compile(rf"Restart continuation ({_NONCE}): read ")


def continuations_root(config_dir: Path) -> Path:
    return Path(config_dir) / "continuations"


def new_nonce() -> str:
    return secrets.token_hex(16)


def safe_name(name: str) -> str:
    """*name* when it is one plain path segment, else ValueError: identity and session ids become file names."""
    if not _SAFE_NAME.fullmatch(name or ""):
        raise ValueError(f"not a plain name: {name!r}")
    return name


def continuation_path(root: Path, identity: str, nonce: str) -> Path:
    if not re.fullmatch(_NONCE, nonce or ""):
        raise ValueError(f"not a nonce: {nonce!r}")
    return Path(root) / safe_name(identity) / f"{nonce}.md"


def ensure_dir(directory: Path) -> Path:
    """Create *directory* and the ``continuations`` directory above it, both readable by this user only."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for d in (directory.parent, directory):
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return directory


def iso(when: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def header_lines(identity: str, generation: int, nonce: str, expires_at: float) -> list[str]:
    return [f"Continuation-Identity: {identity}", f"Continuation-Generation: {generation}",
            f"Continuation-Nonce: {nonce}", f"Continuation-Expires: {iso(expires_at)}"]


def completion_line(identity: str, nonce: str) -> str:
    return f"HANDOFF-COMPLETE {identity} {nonce}"


def _section(heading: str) -> str | None:
    """Which of :data:`HEADINGS` a ``## `` line's text is: after an optional ``N.`` or ``N)``, the heading in full or
    either half of a slash title, as sessions write them."""
    name = re.sub(r"^\d+[.)]\s*", "", heading.strip()).lower()
    return next((h for h in HEADINGS
                 if any(name.startswith(form.strip().lower()) for form in (h, *h.split(" / ")))), None)


def validate_document(text: str, identity: str, nonce: str) -> str:
    """"" when *text* is a whole continuation for *identity* and *nonce*, else why it is not.

    The last non-blank line is the completion line, the header above the title names the identity, a generation, the
    nonce and an expiry, and every heading of :data:`HEADINGS` is there with something under it. Lines inside a
    fenced code block are content, never a heading.
    """
    lines = text.splitlines()
    said = [ln.strip() for ln in lines if ln.strip()]
    marker = completion_line(identity, nonce)
    if not said or said[-1] != marker:
        return f"its last line is not {marker!r}"
    header: dict[str, str] = {}
    title = False
    sections: dict[str, bool] = {}
    current: str | None = None
    fenced = False
    for raw in lines:
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("# ") and line.lower().startswith(TITLE_PREFIX.lower()):
            title = True
            continue
        elif not fenced and line.startswith("## "):
            name = line[3:].strip().lower()
            current = _section(name)
            if current is not None:
                sections.setdefault(current, False)
            continue
        elif not title and (match := re.fullmatch(r"(Continuation-[A-Za-z]+):\s*(\S+)", line)):
            header[match.group(1)] = match.group(2)
            continue
        if current is not None and line and line != marker:
            sections[current] = True
    for key, want in (("Continuation-Identity", identity), ("Continuation-Nonce", nonce)):
        if header.get(key) != want:
            return f"its header line {key} is not {want!r}"
    for key in ("Continuation-Generation", "Continuation-Expires"):
        if key not in header:
            return f"its header has no {key} line"
    if not title:
        return f"it has no {TITLE_PREFIX!r} title"
    for heading in HEADINGS:
        if not sections.get(heading):
            return f"its section '## {heading}' is missing or empty"
    return ""


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def new_record(*, identity: str, generation: int, nonce: str, path: Path, expires_at: float, written_at: float,
               old_session_id: str, seat: str = "") -> dict[str, Any]:
    """The record a restart writes for the file at *path*, its sha256 taken now."""
    return {"version": 1, "identity": identity, "generation": generation, "nonce": nonce, "path": str(path),
            "sha256": file_sha256(path), "expires_at": expires_at, "written_at": written_at,
            "old_session_id": old_session_id, "seat": seat}


def write_record(root: Path, record: Mapping[str, Any]) -> Path:
    """Write *record* as its identity's pending record (mode 0600), replacing any earlier one atomically."""
    directory = ensure_dir(Path(root) / safe_name(str(record["identity"])))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".expected-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(record), fh)
        os.replace(tmp, directory / PENDING)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return directory / PENDING


def read_record(path: Path) -> dict[str, Any] | None:
    try:
        body = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def used_record(root: Path, nonce: str) -> tuple[Path, dict[str, Any]] | None:
    """The consumed record carrying *nonce*, if any session has verified it."""
    for path in Path(root).glob("*/consumed-*.json"):
        record = read_record(path)
        if record is not None and record.get("nonce") == nonce:
            return path, record
    return None


def consumed_by(path: Path) -> str:
    """The session id a consumed record's file name carries."""
    return Path(path).stem.removeprefix("consumed-")


def verified(root: Path, identity: str, session_id: str, nonce: str) -> bool:
    """Whether the start check of *session_id* verified the record carrying *nonce* (it then renamed the record)."""
    try:
        path = Path(root) / safe_name(identity) / f"consumed-{safe_name(session_id)}.json"
    except ValueError:
        return False
    record = read_record(path)
    return record is not None and record.get("nonce") == nonce


def first_prompt(nonce: str, path: Path | str, extra: str = "") -> str:
    """The restarted session's first prompt. :func:`check_start` reads the nonce and the path back out of it."""
    return (f"Restart continuation {nonce}: read {path} and resume from it. Act on that file only if the "
            f"session-start check printed continuation verified; if it printed REFUSED or nothing, read your threads "
            f"board entry instead."
            + (f" {extra}" if extra else ""))


def launch_nonce(launch_args: str) -> str | None:
    """The nonce of the restart prompt on a command line, or None when it carries none."""
    found = _LAUNCH_NONCE.findall(launch_args)
    return found[-1] if found else None


def refusal(reason: str) -> str:
    return (f"continuation REFUSED ({reason}). Do not act on the continuation file the first prompt names; "
            f"read your threads board entry instead.")


def check_start(root: Path, *, identity: str | None, generation: int | None, session_id: str,
                launch_args: str | None, now: float) -> str | None:
    """What a starting session is told about the continuation it was launched on, or None when it was launched on none.

    *identity* and *generation* are what the session holds after its bind; *launch_args* is the command line of its
    Claude process, or None when that could not be read. A verified record is used up (renamed to
    ``consumed-<session id>.json``), so the next start on the same nonce is refused.
    """
    root = Path(root)
    own = read_record(root / identity / PENDING) if identity and _SAFE_NAME.fullmatch(identity) else None
    if launch_args is None:
        return refusal("this process's launch arguments could not be read") if own is not None else None
    nonce = launch_nonce(launch_args)
    if nonce is None:
        return None
    found: tuple[Path, dict[str, Any]] | None = None
    for path in root.glob(f"*/{PENDING}"):
        record = read_record(path)
        if record is not None and record.get("nonce") == nonce:
            found = (path, record)
            break
    if found is None:
        if (used := used_record(root, nonce)) is not None:
            return refusal(f"already used: session {consumed_by(used[0])} verified nonce {nonce}")
        if own is not None:
            return refusal(f"nonce mismatch: this launch names {nonce}, the pending record for {identity} "
                            f"names {own.get('nonce')}")
        return refusal(f"no restart record names nonce {nonce}")
    pending, record = found
    if not identity:
        return refusal(f"this session holds no identity at session start; the record is for {record.get('identity')}")
    if record.get("identity") != identity:
        return refusal(f"identity: this session is {identity}, the record is for {record.get('identity')}")
    old = record.get("generation")
    if not isinstance(old, int) or generation != old + 1:
        want = old + 1 if isinstance(old, int) else "a known number"
        return refusal(f"generation: expected {want}, this session holds {generation}")
    expires = record.get("expires_at")
    if not isinstance(expires, (int, float)) or now >= expires:
        return refusal(f"expired: the record was good until "
                        f"{iso(expires) if isinstance(expires, (int, float)) else 'no stated time'}")
    target = str(record.get("path") or "")
    if f"Restart continuation {nonce}: read {target} " not in launch_args:
        return refusal(f"the first prompt names another file than the record's {target}")
    try:
        data = Path(target).read_bytes()
    except OSError as exc:
        return refusal(f"{target} cannot be read ({type(exc).__name__})")
    if hashlib.sha256(data).hexdigest() != record.get("sha256"):
        return refusal(f"{target} changed after the restart recorded it (sha256 differs)")
    if why := validate_document(data.decode("utf-8", "replace"), identity, nonce):
        return refusal(f"{target}: {why}")
    try:
        os.rename(pending, pending.with_name(f"consumed-{safe_name(session_id)}.json"))
    except (OSError, ValueError) as exc:
        return refusal(f"the record could not be marked used ({type(exc).__name__}); another start may hold it")
    return f"continuation verified: {target} nonce {nonce} identity {identity} generation {old} -> {generation}"


def reboot_action(entry: Mapping[str, Any], root: Path, *, now: float, plan_created: float,
                  prompts_now: int) -> tuple[str, str]:
    """What a relaunch from a plan does for one planned session *entry* (after a reboot, ``--from-plan``).

    ``("successor", sid)``: the plan records that session *sid* took over, so it is resumed and the old handoff
    is never started again, whether or not a start check used the record.
    ``("consumed", sid)``: the continuation was already read by session *sid*, which is resumed.
    ``("fresh", "")``: the file is unchanged and the old session took no prompt since, so it starts fresh on it.
    ``("resume", why)``: the old session is resumed.
    """
    if successor := str((entry.get("successor") or {}).get("sessionId") or ""):
        return "successor", successor
    plan = entry.get("continuation") or {}
    nonce = plan.get("nonce")
    if not nonce or not plan.get("sha256"):
        return "resume", "the plan records no continuation for it"
    if (used := used_record(root, nonce)) is not None:
        return "consumed", consumed_by(used[0])
    if not plan.get("identity") or plan.get("generation") is None or not entry.get("nx_seat"):
        return "resume", "its continuation cannot be verified (no identity, generation or seat)"
    if now >= plan_created + REBOOT_TTL_S:
        return "resume", "the plan is over a day old"
    try:
        sha = file_sha256(plan["path"])
    except OSError:
        return "resume", "its continuation file is gone"
    if sha != plan["sha256"]:
        return "resume", "its continuation file changed since it was recorded"
    if "handoff_prompts" not in entry or prompts_now > entry["handoff_prompts"]:
        return "resume", "it took a prompt after writing its continuation, or the plan cannot say"
    return "fresh", ""


def seat_moved(entry: Mapping[str, Any], action: str, current: int) -> str:
    """Why the identity of a planned session is past what its plan knows of, or "" when it is not. *action* is
    :func:`reboot_action`'s; *current* the generation the identity is at now. A later one means someone restarted or
    resumed it since, and relaunching from the plan would put an old conversation back on it."""
    successor = (entry.get("successor") or {}).get("generation")
    planned = (entry.get("continuation") or {}).get("generation")
    if isinstance(successor, int):
        expected = successor
    elif isinstance(planned, int):
        expected = planned + 1 if action in ("consumed", "successor") else planned
    else:
        return ""
    if current <= expected:
        return ""
    return f"was held again since the plan was written: generation {current}, the plan knows of {expected}"


def prune(root: Path, *, now: float) -> list[Path]:
    """Remove continuation files, drafts and records more than :data:`KEEP_S` old, by name, one directory deep.
    Regular files only: a symlink is neither followed nor removed. A missing directory is nothing to do."""
    removed: list[Path] = []
    for path in Path(root).glob("*/*"):
        if not _PRUNABLE.fullmatch(path.name):
            continue
        try:
            st = path.lstat()
            if path.is_symlink() or not path.is_file() or now - st.st_mtime <= KEEP_S:
                continue
            path.unlink()
        except OSError:
            continue
        removed.append(path)
    return removed
