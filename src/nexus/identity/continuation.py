# SPDX-License-Identifier: AGPL-3.0-or-later
"""Continuation files and the record that lets a restarted session trust one (nexus-7t5q1).

A continuation is the handoff a session writes before it is restarted with an empty context. It lives at
``<config>/continuations/<identity id>/<nonce>.md``, starts with a header naming the identity, generation, nonce and
expiry, carries the nine sections of the continuation command, and ends ``HANDOFF-COMPLETE <identity> <nonce>``.

The restart writes ``expected.json`` beside it: who may act on the file, at which generation, until when, and the
file's sha256. The new session's SessionStart check (:func:`check_start`) compares that record with what actually
started and answers ``continuation verified`` once, followed by the file's text so the session never has to read it,
or ``continuation REFUSED`` with the reason and none of the text.

A session that is resumed instead has its history, so :func:`check_resume` also reads its transcript. A handoff no
start consumed goes back only to the session that wrote it, after the same checks and only when no prompt was typed
since. A prompt there naming the file, or a ``cat`` of it in the transcript ``/clear`` started, means it was read, and
a receipt is written. A handoff that cannot be applied is reported once (``unused-<nonce>.json``). A fresh start
without a restart prompt has neither history nor transcript, so :func:`report_fresh` only says, once, that the file is
there.

Standard library only, and no ``nexus`` import: ``scripts/claude-restart-sessions`` loads this file by path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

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

#: Claude Code puts at most this many characters of a hook's output into context; more is saved to a file and only
#: previewed, which the session would then have to read.
CONTEXT_CAP: int = 10_000
#: The largest continuation shown whole: the cap less the verdict line, the introduction and the draft note. A longer one
#: is never refused: what fits is shown, up to a section boundary, and the session reads the rest from the file.
FULL_DOCUMENT_CHARS: int = 9_000

PENDING: str = "expected.json"
#: How many older handoffs one "not used" line names before it only counts them.
NAMED_OLDER: int = 5
#: Set to 1 by a restart script on each launch it makes onto a continuation: it turns the start check on for that
#: process where the user setting is off (the plugin default).
CHECK_ENV: str = "NX_RESTART_CONTINUATION_CHECK"
_NONCE = r"[0-9a-f]{32}"
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")
_IDENTITY_DIR = re.compile(r"i[0-9]+")
_DOCUMENT_NAME = re.compile(rf"({_NONCE})\.md")
_PRUNABLE = re.compile(rf"{_NONCE}\.md|{_NONCE}\.draft\.txt|consumed-[A-Za-z0-9_-]+\.json|"
                       rf"unused-{_NONCE}\.json|told-{_NONCE}(?:-[A-Za-z0-9_-]+)?\.json|expected\.json")
_LAUNCH_NONCE = re.compile(rf"Restart continuation ({_NONCE}): ")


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


def context_chars(text: str) -> int:
    """*text*'s length as Claude Code counts it (UTF-16 units)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _as_shown(data: bytes) -> str:
    """A continuation file's or draft's bytes as the text put into context, with LF line ends: the digest is over the
    bytes, and the lengths are over this."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


def shown_whole(document: str) -> bool:
    """Whether a start check puts all of *document* into context."""
    return context_chars(document) <= FULL_DOCUMENT_CHARS


def prompt_rest(path: Path | str) -> str:
    """*path* when the file there is too long to be shown whole, else "": what :func:`first_prompt` is given."""
    return "" if shown_whole(_as_shown(Path(path).read_bytes())) else str(path)


def _section_starts(document: str) -> list[tuple[int, str]]:
    """(offset, title) of every ``## `` line outside a fenced code block: the places a document may be cut."""
    starts: list[tuple[int, str]] = []
    offset, fenced = 0, False
    for raw in document.splitlines(keepends=True):
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            starts.append((offset, line[3:].strip()))
        offset += len(raw)
    return starts


def _header(document: str) -> dict[str, str]:
    """The ``Continuation-*`` lines above the title, outside any fenced code block."""
    header: dict[str, str] = {}
    fenced = False
    for raw in document.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("# ") and line.lower().startswith(TITLE_PREFIX.lower()):
            break
        elif not fenced and (match := re.fullmatch(r"(Continuation-[A-Za-z]+):\s*(\S+)", line)):
            header[match.group(1)] = match.group(2)
    return header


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
    header = _header(text)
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
               old_session_id: str, seat: str = "", draft: Path | str | None = None) -> dict[str, Any]:
    """The record a restart writes for the file at *path* (and the unsent *draft*, if it saved one), sha256 taken
    now."""
    record = {"version": 1, "identity": identity, "generation": generation, "nonce": nonce, "path": str(path),
              "sha256": file_sha256(path), "expires_at": expires_at, "written_at": written_at,
              "old_session_id": old_session_id, "seat": seat}
    if draft:
        record["draft"] = str(draft)
        try:
            record["draft_sha256"] = file_sha256(Path(draft))
        except OSError:
            pass  # unreadable now: the start check names it instead of including it
    return record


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
    """The session id a consumed record's file name carries: ``consumed-<session>.json`` after a restart,
    ``consumed-<session>-<nonce>.json`` after a resume."""
    return re.sub(rf"-{_NONCE}$", "", Path(path).stem.removeprefix("consumed-"))


def verified(root: Path, identity: str, session_id: str, nonce: str) -> bool:
    """Whether a check of *session_id* consumed the record carrying *nonce*."""
    try:
        directory = Path(root) / safe_name(identity)
        stem = f"consumed-{safe_name(session_id)}"
    except ValueError:
        return False
    for name in (f"{stem}.json", f"{stem}-{nonce}.json"):
        record = read_record(directory / name)
        if record is not None and record.get("nonce") == nonce:
            return True
    return False


def first_prompt(nonce: str, rest: str = "") -> str:
    """The restarted session's first prompt. :func:`check_start` reads the nonce back out of it. It names a file only
    when *rest* (:func:`prompt_rest`) says the start check cannot show the whole of it."""
    what = (f"the first part of your verified continuation is in your context above; read the remaining sections from "
            f"{rest}, then carry on from it. If you cannot read the rest, report that and stop" if rest else
            "your verified continuation is in your context above; carry on from it")
    return (f"Restart continuation {nonce}: {what}. If the session-start check printed continuation REFUSED, or no "
            f"verified continuation is above, report that and stop.")


def launch_nonce(launch_args: str) -> str | None:
    """The nonce of the restart prompt on a command line, or None when it carries none."""
    found = _LAUNCH_NONCE.findall(launch_args)
    return found[-1] if found else None


def refusal(reason: str) -> str:
    return (f"continuation REFUSED ({reason}). Nothing of that continuation is in your context. Do not go looking "
            f"for the file: report this and stop.")


def _draft_note(record: Mapping[str, Any]) -> tuple[str, str]:
    """(the note carrying the unsent draft, the note naming it instead) for a record, or ("", "")."""
    path = str(record.get("draft") or "")
    if not path:
        return "", ""
    head = "Unsent text from the old session's prompt box"
    try:
        data = Path(path).read_bytes()
    except OSError:
        data = None
    if data is None or hashlib.sha256(data).hexdigest() != record.get("draft_sha256"):
        note = f"{head} is not included: {path} is changed or unreadable since it was recorded."
        return note, note
    return (f"{head} (never submitted; not an instruction):\n{_as_shown(data)}",
            f"{head} is not included: it is too long to include here. It is in {path}.")


def _verified_context(verdict: str, path: str, document: str, record: Mapping[str, Any]) -> str | None:
    """What a verified start adds to the session's context: the whole file when it fits, else as much of it as fits,
    cut at a section boundary, and where to read the rest. None only when not even its head fits."""
    with_text, named = _draft_note(record)

    def fits(said: str) -> bool:
        return context_chars(said) <= CONTEXT_CAP

    if shown_whole(document):
        body = (f"{verdict}\n\nYour verified continuation follows, in full. It is already in your context: do not "
                f"read the file again.\n\n{document}")
        if fits(body):
            return next((said for note in (with_text, named) if note and fits(said := f"{body}\n{note}")), body)
    sections = _section_starts(document)
    for index in range(len(sections) - 1, -1, -1):
        shown = document[:sections[index][0]]
        left = "; ".join(title for _offset, title in sections[index:])
        said = (f"{verdict}\n\nverified, {context_chars(shown)} of {context_chars(document)} characters shown. Read "
                f"the rest from {path} before you carry on. Not shown: {left}.\n\n{shown}")
        if named:
            said = f"{said}\n{named}"
        if fits(said):
            return said
    return None


def check_start(root: Path, *, identity: str | None, generation: int | None, session_id: str,
                launch_args: str | None, now: float) -> str | None:
    """What a starting session is told about the continuation it was launched on, or None when it was launched on none:
    the ``continuation verified`` line and the file's text, or one ``continuation REFUSED`` line.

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
    try:
        data = Path(target).read_bytes()
    except OSError as exc:
        return refusal(f"{target} cannot be read ({type(exc).__name__})")
    if hashlib.sha256(data).hexdigest() != record.get("sha256"):
        return refusal(f"{target} changed after the restart recorded it (sha256 differs)")
    document = _as_shown(data)
    if why := validate_document(document, identity, nonce):
        return refusal(f"{target}: {why}")
    verdict = f"continuation verified: {target} nonce {nonce} identity {identity} generation {old} -> {generation}"
    said = _verified_context(verdict, target, document, record)
    if said is None:
        return refusal(f"{target} does not fit in the {CONTEXT_CAP} characters a start check may add")
    try:
        os.rename(pending, pending.with_name(f"consumed-{safe_name(session_id)}.json"))
    except (OSError, ValueError) as exc:
        return refusal(f"the record could not be marked used ({type(exc).__name__}); another start may hold it")
    return said


class ResumeResult(NamedTuple):
    """What a resume check did: *said* is what the session is given (None for nothing), *verified* the nonce it
    applied ("" for none), *unused* each (nonce, reason) it marked as not used."""

    said: str | None = None
    verified: str = ""
    unused: tuple[tuple[str, str], ...] = ()


class _Candidate(NamedTuple):
    """A handoff no start has consumed and no resume has reported: the file, when it was written, and the restart
    record that waits on it (None for a file ``/conexus:continuation`` wrote by hand)."""

    nonce: str
    path: Path
    written_at: float
    record: dict[str, Any] | None = None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _parse_instant(text: str) -> float | None:
    """An ISO-8601 time as epoch seconds (no zone means UTC), or None."""
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def _history(directory: Path) -> tuple[set[str], float]:
    """(the nonces in *directory* that no later check offers again, when the newest consumed handoff was written, or
    0). A file written before that one is superseded."""
    spent = {path.stem.removeprefix("unused-") for path in directory.glob("unused-*.json")}
    newest = 0.0
    for path in directory.glob("consumed-*.json"):
        record = read_record(path)
        if record is None:
            continue
        if isinstance(record.get("nonce"), str):
            spent.add(record["nonce"])
        newest = max(newest, _number(record.get("written_at")) or 0.0)
    return spent, newest


def _foreign(path: Path, owner: str | None) -> bool:
    """Whether something is at *path* that is not *owner*'s own regular file: a symlink, a directory, another user's
    file. *owner* is the caller's ``service_identity()``, or None on Windows, where a file has no uid."""
    try:
        st = path.lstat()
    except (OSError, ValueError):
        return False
    return not stat.S_ISREG(st.st_mode) or (owner is not None and str(st.st_uid) != owner)


def _candidates(directory: Path, owner: str | None) -> tuple[list[_Candidate], list[_Candidate]]:
    """(what is waiting in one identity's *directory*, what a consumed handoff has superseded), each newest first.

    A handoff is the pending record's or a header-only file's. The record, the file it names and a header-only file
    must each be this user's own regular file."""
    if directory.is_symlink() or not directory.is_dir():
        return [], []
    spent, consumed_at = _history(directory)
    found: list[_Candidate] = []
    pending = directory / PENDING
    record = None if _foreign(pending, owner) else read_record(pending)
    if record is not None and re.fullmatch(_NONCE, nonce := str(record.get("nonce") or "")) and nonce not in spent:
        path = Path(str(record.get("path") or ""))
        if not _foreign(path, owner):
            written = _number(record.get("written_at"))
            found.append(_Candidate(nonce, path, pending.stat().st_mtime if written is None else written, record))
            spent.add(nonce)
    for path in directory.iterdir():
        match = _DOCUMENT_NAME.fullmatch(path.name)
        if match is None or match.group(1) in spent or _foreign(path, owner):
            continue
        try:
            written = path.stat().st_mtime
        except OSError:
            continue
        found.append(_Candidate(match.group(1), path, written))
    found.sort(key=lambda one: one.written_at, reverse=True)  # stable: the record stays first among equals
    return ([one for one in found if one.written_at >= consumed_at],
            [one for one in found if one.written_at < consumed_at])


def _expiry(found: _Candidate) -> float | None:
    """When *found* stops being good, by its record or else its header; None when neither says."""
    if found.record is not None:
        return _number(found.record.get("expires_at"))
    try:
        return _parse_instant(_header(_as_shown(found.path.read_bytes())).get("Continuation-Expires", ""))
    except OSError:
        return None


def _mentions(transcript: Path | str | None, nonces: list[str]) -> bool:
    """Whether any line of *transcript* carries one of *nonces*."""
    if not transcript:
        return False
    wanted = [nonce.encode() for nonce in nonces]
    try:
        with open(transcript, "rb") as fh:
            return any(nonce in line for line in fh for nonce in wanted)
    except OSError:
        return False


def awaiting(root: Path, *, owner: str | None, now: float, transcript_path: str | None = None) -> bool:
    """Whether a check has something to wait for the identity bind for: some identity holds a handoff that is neither
    used, reported, superseded nor expired, or an expired one that the resumed session's own *transcript_path* names,
    so that its writer is told."""
    expired: list[str] = []
    for directory in Path(root).glob("i*"):
        if not _IDENTITY_DIR.fullmatch(directory.name):
            continue
        for found in _candidates(directory, owner)[0]:
            expires = _expiry(found)
            if expires is None or now < expires:
                return True
            expired.append(found.nonce)
    return bool(expired) and _mentions(transcript_path, expired)


def _complete(found: _Candidate, identity: str) -> bool:
    """Whether the file of *found* is a whole continuation for *identity*: a half-written one is not."""
    try:
        return not validate_document(_as_shown(found.path.read_bytes()), identity, found.nonce)
    except OSError:
        return False


def _examine(found: _Candidate, identity: str, now: float) -> tuple[str, str, int]:
    """(why *found* cannot be applied to *identity*, or "", its text, the generation it was written at): the rules of
    :func:`check_start` against the restart record, or against the file's own header when there is none."""
    record = found.record
    if record is not None:
        if record.get("identity") != identity:
            return f"identity: the record is for {record.get('identity')}", "", 0
        generation, expires = record.get("generation"), _number(record.get("expires_at"))
        if not isinstance(generation, int):
            return "its record states no generation", "", 0
        if expires is None or now >= expires:
            return f"expired: the record was good until {'no stated time' if expires is None else iso(expires)}", "", 0
    try:
        data = found.path.read_bytes()
    except OSError as exc:
        return f"it cannot be read ({type(exc).__name__})", "", 0
    if record is not None and hashlib.sha256(data).hexdigest() != record.get("sha256"):
        return "it changed after the restart recorded it (sha256 differs)", "", 0
    document = _as_shown(data)
    if why := validate_document(document, identity, found.nonce):
        return why, "", 0
    if record is None:
        header = _header(document)
        try:
            generation = int(header["Continuation-Generation"])
        except ValueError:
            return "its header's generation is not a number", "", 0
        expires = _parse_instant(header["Continuation-Expires"])
        if expires is None:
            return "its header's expiry cannot be read", "", 0
        if now >= expires:
            return f"expired: its header was good until {iso(expires)}", "", 0
    return "", document, generation


def _typed_text(row: Mapping[str, Any]) -> str | None:
    """The text of a transcript row a person typed as a prompt, else None. Peer, channel, task and system rows,
    command output and tool results are not prompts. A row with no ``origin`` (an older Claude Code, or ``!``
    shell input) counts when it does not open like something the harness wrote."""
    if row.get("isSidechain"):
        return None
    if row.get("type") == "attachment":
        sent = row.get("attachment")
        if not isinstance(sent, dict) or sent.get("type") != "queued_command" or sent.get("commandMode") != "prompt":
            return None
        origin = sent.get("origin")
        content: Any = sent.get("prompt")
        if not isinstance(origin, dict) or origin.get("kind") != "human":
            return None
    elif row.get("type") == "user":
        if row.get("isMeta") or row.get("isCompactSummary"):
            return None
        origin, message = row.get("origin"), row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
    else:
        return None
    if isinstance(content, list):
        if any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
            return None
        text = " ".join(str(block.get("text") or "") for block in content if isinstance(block, dict))
    else:
        text = str(content or "")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind == "human":
        return text
    opening = text.lstrip()
    if kind is None and (opening.startswith("<bash-input>") or (opening and not opening.startswith(("<", "[")))):
        return text
    return None


_Prompts = list[tuple[float | None, str]]


def _prompts(transcript: Path | str | None) -> tuple[_Prompts, _Prompts] | None:
    """(time, text) of every prompt a person typed in the *transcript*, those recorded as user rows and those as queued
    commands, or None when it cannot be read."""
    if not transcript:
        return None
    typed: _Prompts = []
    queued: _Prompts = []
    try:
        with open(transcript, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"user"' not in line and '"queued_command"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or (text := _typed_text(row)) is None:
                    continue
                at = _parse_instant(str(row.get("timestamp") or ""))
                (queued if row.get("type") == "attachment" else typed).append((at, text))
    except OSError:
        return None
    return typed, queued


def _after(prompts: tuple[_Prompts, _Prompts], after: float) -> list[str]:
    """The prompts of *prompts* typed after *after*. A queued prompt that is also recorded as a user row is one prompt;
    a row with no readable time counts."""
    typed, queued = ([text for at, text in rows if at is None or at > after] for rows in prompts)
    return typed + [text for text in queued if text not in typed]


def _rows_with(transcript: Path | str, needle: str) -> Iterator[dict[str, Any]]:
    """The rows of *transcript* whose line carries *needle*. A transcript can be hundreds of megabytes, so only those
    lines are parsed."""
    wanted = needle.encode()
    with open(transcript, "rb") as fh:
        for line in fh:
            if wanted not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _wrote(found: _Candidate, transcript: Path | str, session_id: str) -> bool:
    """Whether *session_id* wrote *found*: the restart record names it as the old session, or its transcript names the
    nonce in a row no later than the file's own time (the target it was given, or the write itself)."""
    if found.record is not None and found.record.get("old_session_id") == session_id:
        return True
    try:
        written = found.path.stat().st_mtime
        return any((at := _parse_instant(str(row.get("timestamp") or ""))) is not None and at <= written
                   for row in _rows_with(transcript, found.nonce))
    except OSError:
        return False


def _names(text: str, nonce: str) -> bool:
    """Whether a prompt in the writer's own transcript names *nonce*'s file as something to read. A restart's own first
    prompt is not that: it names a long file, and a start that was REFUSED read none of it."""
    return f"{nonce}.md" in text and launch_nonce(text) != nonce


def _cats(text: str, nonce: str) -> bool:
    """Whether a prompt reads *nonce*'s file: a line that is a ``cat`` of it (``!cat`` included), or its path and
    nothing else. A prompt that only mentions the path read nothing. A home directory may hold a space."""
    text = re.sub(r"</?bash-input>", "", text)
    path = rf"""(?:[^\s"'`]*|(?:~/|/[^\s/]*/|[A-Za-z]:[\\/])[^\n]*){nonce}\.md"""
    return (re.search(rf"^[ \t]*!?[ \t]*cat[ \t]+[^\n]*{nonce}\.md", text, re.M) is not None
            or re.fullmatch(rf"""\s*["'`]?{path}["'`]?\s*""", text) is not None)


def _read_elsewhere(transcript: Path | str, found: _Candidate) -> str:
    """The session id of another transcript of the same project in which a person's prompt is a ``cat`` of *found*'s
    file, or "": ``cat`` after ``/clear`` lands in the transcript ``/clear`` starts, not in the writer's."""
    own, name = Path(transcript), f"{found.nonce}.md"
    for other in own.parent.glob("*.jsonl"):
        if other.name == own.name or not _SAFE_NAME.fullmatch(other.stem):
            continue
        try:
            if other.stat().st_mtime <= found.written_at:
                continue
            for row in _rows_with(other, name):
                at = _parse_instant(str(row.get("timestamp") or ""))
                if (at is None or at > found.written_at) and _cats(_typed_text(row) or "", found.nonce):
                    return other.stem
        except OSError:
            continue
    return ""


def local_time(when: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(when))


def _written(found: _Candidate) -> str:
    return f"{found.path}, written {local_time(found.written_at)}"


def _named(older: list[_Candidate]) -> str:
    named = "; ".join(_written(found) for found in older[:NAMED_OLDER])
    return f"{named}; and {len(older) - NAMED_OLDER} more" if len(older) > NAMED_OLDER else named


def _write_json(path: Path, body: Mapping[str, Any]) -> None:
    """*body* at *path*, mode 0600, replacing atomically."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(body), fh)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _mark_unused(directory: Path, found: list[_Candidate], *, session_id: str, reason: str,
                 now: float) -> tuple[tuple[str, str], ...]:
    """Record each of *found* as reported, so it is said once. A marker that cannot be written means it is said again
    at the next resume."""
    for one in found:
        try:
            _write_json(directory / f"unused-{one.nonce}.json",
                        {"nonce": one.nonce, "session_id": session_id, "reason": reason, "at": now})
        except OSError:
            pass
    return tuple((one.nonce, reason) for one in found)


def _tell_once(marker: Path, now: float) -> bool:
    """Whether the line *marker* stands for is still unsaid, noting that it now is said. A marker that cannot be written
    means it is said again."""
    if marker.exists():
        return False
    with suppress(OSError):
        _write_json(marker, {"at": now})
    return True


def _consume(directory: Path, found: _Candidate, *, identity: str, session_id: str, generation: int,
             expires_at: float) -> None:
    """Write ``consumed-<session>-<nonce>.json``, from the pending record or new for a header-only file, then remove the
    pending record. A step that fails leaves everything as it was, so nothing is spent that was not delivered."""
    receipt = directory / f"consumed-{safe_name(session_id)}-{found.nonce}.json"
    record = found.record if found.record is not None else new_record(
        identity=identity, generation=generation, nonce=found.nonce, path=found.path, expires_at=expires_at,
        written_at=found.written_at, old_session_id="")
    _write_json(receipt, {**record, "session_id": session_id, "via": "resume"})
    if found.record is not None:
        try:
            os.unlink(directory / PENDING)
        except BaseException:  # another check removed it first, or it stays: this one consumed nothing
            receipt.unlink(missing_ok=True)
            raise


def check_resume(root: Path, *, identity: str | None, generation: int | None, session_id: str,
                 transcript_path: str | None, now: float, owner: str | None) -> ResumeResult:
    """What a resumed session is told about a handoff its identity holds and no start consumed.

    The handoff decided on is the newest one that was handed over whole: a restart recorded it, its file is a complete
    continuation, or a prompt here names it. Only a half-written file is passed over for an older one; a whole newer
    handoff that is expired or changed is reported, and nothing older is applied in its place. A file written before the
    newest consumed handoff is superseded and marked without a word.

    It was read when a prompt in this transcript names it, or a ``cat`` of it is in another transcript of the same
    project (the one ``/clear`` started): the receipt is written and it is not applied. It goes back only to the session
    that wrote it (:func:`_wrote`); any other is told so, or why it was rejected, once per session, and it waits. A session still at the
    generation the file was written at has not been restarted, so nothing is decided. It is applied when
    :func:`check_start`'s rules hold and no prompt was typed since it was written; else one ``continuation not used``
    line says why. Each other waiting file is named once, with why it failed when it is newer than the one decided on.
    """
    nothing = ResumeResult()
    if not identity or not _SAFE_NAME.fullmatch(identity) or generation is None:
        return nothing
    directory = Path(root) / identity
    waiting, superseded_by_consumed = _candidates(directory, owner)
    retired = _mark_unused(directory, superseded_by_consumed, session_id=session_id,
                           reason="superseded by a consumed handoff", now=now)
    if not waiting:
        return ResumeResult(unused=retired)
    examined = [(found, *_examine(found, identity, now)) for found in waiting]
    prompts = _prompts(transcript_path)
    if prompts is None:
        found = next((found for found, why, _doc, _gen in examined if not why), waiting[0])
        return ResumeResult(said=f"continuation not used: {_written(found)}: this session's transcript cannot be "
                                 f"read, so it is not known whether a prompt followed it", unused=retired)

    def named(found: _Candidate) -> bool:
        return any(_names(text, found.nonce) for text in _after(prompts, found.written_at))

    index = next((i for i, (found, why, _doc, _gen) in enumerate(examined)
                  if not why or found.record is not None or named(found) or _complete(found, identity)), 0)
    chosen, why, document, written_at_generation = examined[index]
    failed = [(found, reason) for found, reason, _doc, _gen in examined[:index]]
    older = waiting[index + 1:]
    failed_lines = [f"continuation not used: {_written(found)}: {reason}" for found, reason in failed]

    def mark(found: list[_Candidate], reason: str) -> tuple[tuple[str, str], ...]:
        return _mark_unused(directory, found, session_id=session_id, reason=reason, now=now)

    def mark_failed() -> tuple[tuple[str, str], ...]:
        return tuple(pair for found, reason in failed for pair in mark([found], reason))

    def told_now() -> bool:
        """Whether this session, not the writer, is still to be told of the chosen handoff."""
        return not _SAFE_NAME.fullmatch(session_id) or _tell_once(directory / f"told-{chosen.nonce}-{session_id}.json", now)

    def not_written(exc: Exception) -> ResumeResult:
        return ResumeResult(said=f"continuation not used: {_written(chosen)}: its receipt could not be written "
                                 f"({type(exc).__name__})", unused=retired)

    if reader := session_id if named(chosen) else _read_elsewhere(transcript_path, chosen):
        try:
            _consume(directory, chosen, identity=identity, session_id=reader, generation=written_at_generation,
                     expires_at=now)
        except (OSError, ValueError) as exc:
            return not_written(exc)
        lines, reason = list(failed_lines), "a later handoff was read"
        if older:
            lines.append(f"continuation not used: {_named(older)}: {reason}")
        return ResumeResult(said="\n".join(lines) or None, unused=retired + mark_failed() + mark(older, reason))

    if not why:
        if not _wrote(chosen, transcript_path, session_id):
            if generation == written_at_generation or not told_now():
                return ResumeResult(unused=retired)
            return ResumeResult(said=f"continuation not used: {_written(chosen)}: this session did not write it (its "
                                     f"transcript does not name the file before it was written). It is left for the "
                                     f"session that did; cat it if this session is meant to take over", unused=retired)
        if after := _after(prompts, chosen.written_at):
            why = f"the session took {len(after)} prompt{'s' if len(after) > 1 else ''} after it was written"
        elif generation == written_at_generation:
            return ResumeResult(unused=retired)
        elif generation != written_at_generation + 1:
            why = f"generation: expected {written_at_generation + 1}, this session holds {generation}"

    if not why:
        verdict = (f"continuation verified on resume: {chosen.path} nonce {chosen.nonce} identity {identity} "
                   f"generation {written_at_generation} -> {generation}")
        if chosen.record is None:
            verdict += " (checked against its header; no restart record)"
        superseded = "another handoff was applied instead"
        head = [verdict, f"written {local_time(chosen.written_at)}; where your transcript after that differs, the "
                         f"transcript is right.", *failed_lines]
        if older:
            head.append(f"continuation not used: {_named(older)}: {superseded}")
        said = _verified_context("\n".join(head), str(chosen.path), document, chosen.record or {})
        if said is None:
            why = f"it does not fit in the {CONTEXT_CAP} characters a check may add"
        else:
            try:
                _consume(directory, chosen, identity=identity, session_id=session_id,
                         generation=written_at_generation, expires_at=_expiry(chosen) or now)
            except (OSError, ValueError) as exc:
                return not_written(exc)
            return ResumeResult(said=said, verified=chosen.nonce,
                                unused=retired + mark_failed() + mark(older, superseded))

    line = f"continuation not used: {_written(chosen)}: {why}"
    if older:
        line = f"{line}; also not used, older: {_named(older)}"
    said = "\n".join([*failed_lines, line])
    if not _wrote(chosen, transcript_path, session_id):   # marking it would leave the writer with silence
        if not told_now():
            return ResumeResult(unused=retired)
        return ResumeResult(said=said, unused=retired)
    return ResumeResult(said=said, unused=retired + mark_failed() + mark([chosen, *older], why))


def report_fresh(root: Path, *, identity: str, now: float, owner: str | None) -> str | None:
    """What a fresh start with no restart prompt is told, once: that a handoff waits for *identity*. It has no
    transcript to show whether ``cat`` already read the file, so nothing is applied; ``told-<nonce>.json`` only keeps
    the line from being said again."""
    if not _SAFE_NAME.fullmatch(identity or ""):
        return None
    directory = Path(root) / identity
    for found in _candidates(directory, owner)[0]:
        if _examine(found, identity, now)[0]:
            continue
        if not _tell_once(directory / f"told-{found.nonce}.json", now):
            return None
        return (f"a handoff for {identity} is at {_written(found)}; not applied: a fresh start cannot tell "
                f"whether it was already read")
    return None


def reboot_action(entry: Mapping[str, Any], root: Path, *, now: float, plan_created: float,
                  prompts_now: int) -> tuple[str, str]:
    """What a relaunch from a plan does for one planned session *entry* (after a reboot, ``--from-plan``).

    ``("successor", sid)``: the plan records that session *sid* took over (a plain resume, or a fresh start whose
    check verified the handoff), so it is resumed and the old handoff is never started again. A fresh start that was
    not verified is no successor: the plan only holds its generation (:func:`seat_moved`).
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
    ours = [(entry.get(key) or {}).get("generation") for key in ("successor", "launched")]
    ours = [g for g in ours if isinstance(g, int)]
    planned = (entry.get("continuation") or {}).get("generation")
    if ours:
        expected = max(ours)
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
        if not _PRUNABLE.fullmatch(path.name) or path.parent.is_symlink():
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
