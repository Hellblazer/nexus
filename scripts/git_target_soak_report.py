#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RDR-260 Phase 2 soak query (nexus-h0krx.2): what the routing log and the local oracle log say about the subagent-git guard under ``target``.

    git_target_soak_report.py --since DATE [--until DATE] [--seed N] [--sample-size 50] [--tz ZONE] [--limit N]
                              [--rows-json FILE] [--oracle-log FILE] [--primary PATH] [--crashes-explained] [--reviewed-days DAY[,DAY]]

``--since`` is required and is the soak START: the time the guard went to ``target`` (the flip), or the restart after a false allow.
Nothing is inferred from the data. ``--until`` defaults to now; the exact ``--since``/``--until``/``--seed`` rerun command is printed
first, because a sample drawn over a moving ``--until`` is not reproducible.

Reads the engine's ``routing_events`` table (the read half behind ``nx hook routing-stats --from-store``); ``--rows-json`` reads a
saved list of such rows instead. Only rows of the rule ``subagent_git_write_requires_orchestrator`` whose outcome carries the mode
``target`` (``target:target_deny_<row>``, ``target:oracle_candidate``, ``target:oracle_skipped``) are counted: a session on an older
plugin, or a strict or seatbelt copy of the file, writes ``strict:...``, ``seatbelt:...`` or the unprefixed ``deny`` / ``allow*``
outcomes, and none of those reach a count.

It prints, for the Done-when of RDR-260 Phase 2 (Step 3), every number from target-mode lines at or after ``--since``:

* the soak length against 14 days, exact (a soak of 13.9 days is INCOMPLETE, never rounded up), and the days that carry a line;
* target-mode guard denials per day and their average against the bar of fewer than 10 a day;
* the oracle lines: ALL target-mode lines of the local ``oracle.log`` (the guard writes one for every candidate, at a guard call or at
  SubagentStop) merged with the routing table's ``oracle_candidate`` rows and deduplicated on (session, changed, candidate[:150]),
  with counts of log-only, routing-only and both, a per-day count (zero oracle lines is flagged as a blind oracle) and a summary by
  the ``changed`` set;
* a seeded sample of the denials (50 by default) for hand classification, with the seed printed;
* the soak's live-ness, each a control that withholds MEETS when it fails (the last line of the report names every reason, or says
  "all controls clear"): the first target-mode line more than a day after ``--since``, or the last more than a day before ``--until``;
  a day with rows of the rule in another mode (strict, seatbelt, the unprefixed outcomes, counted per day) and no target-mode line; a
  routing oracle line with no ``oracle.log`` line; a drop of the rule in the routing-event drop meter, a meter file that exists and
  cannot be read, or an unreadable line in it (named by number); a guard crash line (``target_crash_allow``, ``target_deny_CRASH``,
  each listed) unless ``--crashes-explained``; a day with an oracle_error or oracle_skipped line unless it is in ``--reviewed-days``.
  Both flags are named in the verdict and the rerun command. The drop meter is read from the account's
  ``.config/nexus/dropped_writes.jsonl`` always, and from ``$NX_DROPPED_WRITES_LOG_PATH`` and ``$NEXUS_CONFIG_DIR/dropped_writes.jsonl``
  when set; "not found" only when none exists. Lines of ``canary-`` sessions are counted and left out of every other number.
  With ``--primary`` the unfiltered totals and the primary spellings seen in ``oracle.log`` are printed beside the filtered ones.

A read that fails, a page of ``--limit`` rows that came back full, a row whose ``ts`` cannot be read and an ``oracle.log`` line that
cannot be parsed each say so; the first two are not a count, the last two exit 3. Exit codes: 0 report, 1 read failed, 2 bad
arguments, 3 report printed but unreadable rows or lines were seen.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterable
from zoneinfo import ZoneInfo

RULE = "subagent_git_write_requires_orchestrator"
MODE = "target"
DENY_PREFIX = f"{MODE}:target_deny_"
ORACLE_CANDIDATE = f"{MODE}:oracle_candidate"
ORACLE_SKIPPED = f"{MODE}:oracle_skipped"
ORACLE_ERROR = f"{MODE}:oracle_error"  # observe could not watch a call; the reason is a short cause
CRASH_ALLOW = f"{MODE}:target_crash_allow"  # the guard crashed and let the call through (no git word in it)
CRASH_DENY = f"{DENY_PREFIX}CRASH"  # the guard crashed and denied (a git word in it); also counted as a denial
CANARY_PREFIX = "canary-"  # session ids of the soak's own canary lines
DROP_ENV, DROP_NAME = "NX_DROPPED_WRITES_LOG_PATH", "dropped_writes.jsonl"
LATE_START = timedelta(days=1)  # a first target-mode line later than this after --since: the flip was not live
BAD_LINES_SHOWN = 20  # line numbers named per file before "..."
ERROR_DAY_SHARE = 0.10  # oracle_error lines on more than this share of the days that carry a target-mode line: the oracle is blind
TARGET_MARK = " [target: "  # a row A denial's reason is "<verb> [target: <label>]" (the writer cuts reasons at 300 characters)
REASON_CUT = 300
HARNESS_PRIMARY_PREFIXES = ("/private/tmp/rdr268.", "/tmp/rdr268.")  # RDR-268 harness repos, left out of the denial bar (Sam, nexus-h0krx.20); /tmp is /private/tmp on macOS
HARNESS_SHOWN = 20  # harness paths named in the report before "... N more paths"
BAR_PER_DAY = 10.0
SOAK_DAYS = 14
DEFAULT_SAMPLE = 50
FETCH_START = 20_000
FETCH_CAP = 1_280_000
LIST_PATH = "/v1/telemetry/routing_events/list"
LOOKBACK = timedelta(days=14)  # rows are read this far before --since, only to warn about target-mode lines that predate it
ORACLE_DIR = "git-oracle"  # _git_target_oracle.DIRNAME, under <account home>/.config/nexus
KEY_CANDIDATE = 150
CUT = "(cut)"


def parse_ts(value: Any) -> datetime | None:
    """A row's ``ts`` (ISO-8601 text, a naive one read as UTC) or an epoch number, as an aware UTC datetime; None when unreadable."""
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(float(value), timezone.utc)
        dt = datetime.fromisoformat(str(value).strip())
    except (ValueError, OverflowError, OSError):
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def mode_of(outcome: str) -> str | None:
    """The effective mode a guard line carries: the text before the first colon, or None for the older unprefixed outcomes."""
    head, sep, _ = outcome.partition(":")
    return head if sep else None


def stamp(rows: Iterable[Any]) -> tuple[list[dict], int]:
    """Every readable row given a ``_dt`` key (aware UTC), and the count of unreadable ones: a non-dict entry, or a row of the guard's
    rule whose ts cannot be read. Such rows are counted, never silently dropped (a changed ts format would otherwise undercount)."""
    out, unreadable = [], 0
    for row in rows:
        if not isinstance(row, dict):
            unreadable += 1
            continue
        dt = parse_ts(row.get("ts"))
        if dt is None:
            if row.get("rule") == RULE:
                unreadable += 1
            continue
        out.append({**row, "_dt": dt})
    return out, unreadable


def in_window(stamped: Iterable[dict], since: datetime, until: datetime) -> list[dict]:
    """The stamped rows in [since, until): a row at exactly ``since`` is in, one at exactly ``until`` is out."""
    return [r for r in stamped if since <= r["_dt"] < until]


def target_rows(rows: Iterable[dict]) -> list[dict]:
    """Rows of the guard's rule whose outcome carries mode ``target``. This is the one place the mode is decided."""
    out = []
    for row in rows:
        outcome = row.get("outcome")
        if row.get("rule") == RULE and isinstance(outcome, str) and mode_of(outcome) == MODE:
            out.append(row)
    return out


def denials(rows: Iterable[dict]) -> list[dict]:
    return sorted((r for r in target_rows(rows) if r["outcome"].startswith(DENY_PREFIX)), key=_order)


def is_harness_denial(row: dict) -> bool:
    """Is the denial's primary an RDR-268 harness repository: the ``[target: ...]`` label a row A denial logs starts with one of
    ``HARNESS_PRIMARY_PREFIXES``. A denial that logs no target, or a label the writer cut to its tail, cannot be placed and counts."""
    _, target = split_reason(row.get("escape_reason") or "")
    return target is not None and target.startswith(HARNESS_PRIMARY_PREFIXES)


def oracle_lines(rows: Iterable[dict]) -> list[dict]:
    return sorted((r for r in target_rows(rows) if r["outcome"] == ORACLE_CANDIDATE), key=_order)


def oracle_skips(rows: Iterable[dict]) -> list[dict]:
    return sorted((r for r in target_rows(rows) if r["outcome"] == ORACLE_SKIPPED), key=_order)


def oracle_errors(rows: Iterable[dict]) -> list[dict]:
    """The lines where the oracle could not watch a call. Blindness evidence: never an oracle candidate, never a denial."""
    return sorted((r for r in target_rows(rows) if r["outcome"] == ORACLE_ERROR), key=_order)


def split_reason(reason: str) -> tuple[str, str | None]:
    """A denial's logged reason as (verb, target). Row A writes ``<verb> [target: <label>]``; an older line, or another row, has no
    target and gives (reason, None). A reason cut at the writer's 300 characters keeps the label it had (the closing bracket is gone)."""
    head, sep, tail = reason.rpartition(TARGET_MARK)
    if not sep:
        return reason, None
    if tail.endswith("]"):
        return head, tail[:-1]
    return (head, tail) if len(reason) >= REASON_CUT else (reason, None)


def _order(row: dict) -> tuple:
    return (row["_dt"], str(row.get("session_id") or ""), str(row.get("command_fragment") or ""), str(row.get("outcome") or ""))


def deny_row(outcome: str) -> str:
    """The table row a denial names: ``target:target_deny_A`` is ``A``."""
    return outcome[len(DENY_PREFIX):] or "?"


def is_canary(session: Any) -> bool:
    return str(session or "").startswith(CANARY_PREFIX)


def day_of(row: dict, zone: tzinfo) -> str:
    return row["_dt"].astimezone(zone).date().isoformat()


def window_days(since: datetime, until: datetime, zone: tzinfo = timezone.utc) -> float:
    """The window's length in local calendar days, at least 1: the difference of the two wall-clock times in *zone*, so a 25-hour
    fall-back day and a 23-hour spring-forward day each count as one. A window of 14 local days is 14, not ceil(337 h / 24) = 15."""
    local_since, local_until = since.astimezone(zone).replace(tzinfo=None), until.astimezone(zone).replace(tzinfo=None)
    return max(1.0, (local_until - local_since) / timedelta(days=1))


def soak_complete(since: datetime, until: datetime) -> bool:
    """The soak is 14 days or more, exactly. No rounding: 13 days 23 h is not 14 days."""
    return until - since >= timedelta(days=SOAK_DAYS)


def soak_label(since: datetime, until: datetime) -> str:
    """The soak length for INCOMPLETE, floored to a tenth of a day so 13.99 never reads 14.0."""
    return f"{math.floor((until - since) / timedelta(days=1) * 10) / 10:.1f}"


def daily_counts(rows: Iterable[dict], since: datetime, until: datetime, zone: tzinfo) -> list[tuple[str, int]]:
    """One (date, count) for every calendar day the window touches, days with none included."""
    counts = Counter(day_of(r, zone) for r in rows)
    first = since.astimezone(zone).date()
    last = (until - timedelta(microseconds=1)).astimezone(zone).date()
    out, day = [], first
    while day <= last:
        out.append((day.isoformat(), counts.get(day.isoformat(), 0)))
        day += timedelta(days=1)
    return out


def sample(rows: list[dict], seed: int, size: int = DEFAULT_SAMPLE) -> list[dict]:
    """``min(size, n)`` rows drawn with ``random.Random(seed)`` from the rows in their sorted order, so one seed over one window is one sample."""
    ordered = sorted(rows, key=_order)
    return sorted(random.Random(seed).sample(ordered, min(size, len(ordered))), key=_order)


# ---- the oracle lines: routing rows and the local oracle.log ----------------------------------------------------------------------

_CHANGED_RE = re.compile(r'"changed":\s*\[([^\]]*)\]')
_OLD_SCAN_RE = re.compile(r'"old_scan":\s*(null|"[^"]*")')
_EVENT_RE = re.compile(r'"event":\s*"([^"]*)"')
_PRIMARY_RE = re.compile(r'"primary":\s*(null|"(?:[^"\\]|\\.)*")')
_CAND_RE = re.compile(r'"candidate_command":\s*"((?:[^"\\]|\\.)*)')


def _unescape(text: str) -> str:
    """A JSON string body read by pattern (possibly cut mid-escape) as text."""
    text = text[:-1] if text.endswith("\\") and not text.endswith("\\\\") else text
    try:
        return json.loads(f'"{text}"')
    except ValueError:
        return text


def parse_oracle(detail: Any) -> dict:
    """The routing oracle line's JSON as the guard logged it: event, changed, candidate_command, old_scan. A reason cut at the
    writer's 300 characters is not valid JSON: the fields that are whole are read by pattern and the result says ``truncated``; an
    ``old_scan`` that was cut away is ``(cut)``, not None (None is a logged null)."""
    text = detail if isinstance(detail, str) else ""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {"event": data.get("event"), "changed": list(data.get("changed") or []),
                    "candidate_command": data.get("candidate_command") or "", "old_scan": data.get("old_scan"), "truncated": False,
                    "primary": data.get("primary")}
    except ValueError:
        pass
    event, changed, old, cand = _EVENT_RE.search(text), _CHANGED_RE.search(text), _OLD_SCAN_RE.search(text), _CAND_RE.search(text)
    prim = _PRIMARY_RE.search(text)
    primary = None if prim is None or prim.group(1) == "null" else _unescape(prim.group(1)[1:-1])
    if old is None:
        old_scan: Any = CUT
    else:
        old_scan = None if old.group(1) == "null" else old.group(1).strip('"')
    return {
        "event": event.group(1) if event else None,
        "changed": re.findall(r'"([^"]*)"', changed.group(1)) if changed else [],
        "candidate_command": _unescape(cand.group(1)) if cand else "",
        "old_scan": old_scan,
        "truncated": True,
        "primary": primary,
    }


def routing_oracle_items(windowed: Iterable[dict]) -> list[dict]:
    return [{**parse_oracle(r.get("escape_reason")), "ts": r["_dt"], "_dt": r["_dt"], "session": r.get("session_id") or "",
             "seen_by": r.get("command_fragment") or "", "source": "routing"} for r in oracle_lines(windowed)]


def account_home() -> str | None:
    """The account's home: the passwd entry's (as ``_audience.account_home`` has it), not the environment's ``HOME``; None when unknown."""
    home: str | None = None
    if os.name == "nt":
        home = os.path.expanduser("~")
    else:
        try:
            import pwd  # noqa: PLC0415 -- POSIX only

            home = pwd.getpwuid(os.getuid()).pw_dir or None
        except (KeyError, ImportError, OSError):
            home = None
    return None if not home or home == "~" else home


def default_oracle_log() -> tuple[str | None, str]:
    """(path, why-not): the guard's oracle.log, ``<account home>/.config/nexus/git-oracle/oracle.log``."""
    home = account_home()
    if home is None:
        return None, "no account home"
    return os.path.join(home, ".config", "nexus", ORACLE_DIR, "oracle.log"), ""


def drop_meter_paths(env: Any = None) -> tuple[list[str], str]:
    """(paths, why-not): every file a drop of the guard may be in. The writer (``_record_dropped_routing_event``) uses
    ``$NX_DROPPED_WRITES_LOG_PATH``, else ``$NEXUS_CONFIG_DIR/dropped_writes.jsonl``, else the process's home, and the detached poster runs
    with ``NEXUS_CONFIG_DIR`` pinned to the account's ``.config/nexus``, which this reporter's environment need not share. So the
    account-home default is always read, and each of the other two when set; one file by realpath is read once."""
    env = os.environ if env is None else env
    found: list[str] = []
    home = account_home()
    if home is not None:
        found.append(os.path.join(home, ".config", "nexus", DROP_NAME))
    override = str(env.get(DROP_ENV, "") or "").strip()
    if override:
        found.append(override)
    cfg = str(env.get("NEXUS_CONFIG_DIR", "") or "").strip()
    if cfg:
        found.append(os.path.join(cfg, DROP_NAME))
    seen, paths = set(), []
    for path in found:
        real = os.path.realpath(path)
        if real not in seen:
            seen.add(real)
            paths.append(path)
    return paths, "" if home is not None else "no account home"


def read_drop_meter(path: str) -> dict:
    """One drop meter file. ``status`` is ``read``, ``not found`` (the file does not exist: the meter exists only once a drop has been
    written) or ``unreadable`` (it exists and cannot be read: permissions, another OSError, bytes that are not UTF-8; ``why`` names the
    cause). ``bad_lines`` are the 1-based numbers of the non-empty lines that are not a JSON object or carry no readable ts."""
    base: dict[str, Any] = {"path": path, "status": "not found", "why": "", "lines": 0, "bad": 0, "bad_lines": [], "records": []}
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return base
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        cause = getattr(exc, "strerror", None) or str(exc)
        return {**base, "status": "unreadable", "why": f"{type(exc).__name__}: {cause}"}
    records, bad_lines, lines = [], [], 0
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        lines += 1
        try:
            rec = json.loads(line)
        except ValueError:
            bad_lines.append(number)
            continue
        dt = parse_ts(rec.get("ts")) if isinstance(rec, dict) else None
        if dt is None:
            bad_lines.append(number)
            continue
        records.append({"_dt": dt, "hook": rec.get("hook"), "rule": rec.get("rule") or "", "outcome": rec.get("outcome") or "",
                        "cause": rec.get("cause") or "", "session": rec.get("session_id") or ""})
    return {**base, "status": "read", "lines": lines, "bad": len(bad_lines), "bad_lines": bad_lines, "records": records}


def merge_meters(files: list[dict], why: str = "") -> dict:
    """The drop meter files as one meter. ``status`` is ``unreadable`` when any file is, else ``read`` when any is, else ``not found``
    (with *why* when there was no path to try); ``unreadable`` counts the unreadable files."""
    unreadable = sum(1 for f in files if f["status"] == "unreadable")
    status = "unreadable" if unreadable else "read" if any(f["status"] == "read" for f in files) else "not found"
    return {"path": ", ".join(f["path"] for f in files), "status": status, "why": why or ("" if files else "no path"),
            "lines": sum(f["lines"] for f in files), "bad": sum(f["bad"] for f in files), "unreadable": unreadable, "files": files,
            "records": [r for f in files for r in f["records"]]}


def read_drop_meters(paths: list[str], why: str = "") -> dict:
    return merge_meters([read_drop_meter(p) for p in paths], why)


def drops_in_window(meter: dict, since: datetime, until: datetime) -> tuple[list[dict], list[dict], list[dict]]:
    """(drops of the guard's rule, drops with no rule, canary drops) among the meter's records in [since, until). A record of a canary
    session is a canary drop and neither of the others (it is counted apart, and one of the rule still withholds the pass: the
    pipeline lost a line). A no-rule record counts only when it came from the routing writer (hook ``routing_events``, or no hook
    named): another producer's drop is not a lost guard line."""
    inside = [r for r in meter["records"] if since <= r["_dt"] < until]
    canary = [r for r in inside if is_canary(r.get("session"))]
    real = [r for r in inside if not is_canary(r.get("session"))]
    return ([r for r in real if r["rule"] == RULE],
            [r for r in real if not r["rule"] and r["hook"] in (None, "", "routing_events")], canary)


def read_oracle_log(path: str | None, why: str = "") -> dict:
    """The oracle.log's target-mode lines. ``status`` is ``read`` or ``not read`` (with ``why``); ``lines`` counts the non-empty lines
    read and ``bad`` the ones that are not a JSON object or carry no readable ts. A missing file is ``not read``, never zero lines."""
    base: dict[str, Any] = {"path": path, "status": "not read", "why": why or "no path", "lines": 0, "bad": 0, "records": []}
    if not path:
        return base
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        return {**base, "why": f"{type(exc).__name__}: {exc.strerror or exc}"}
    records, bad, lines = [], 0, 0
    for line in text.splitlines():
        if not line.strip():
            continue
        lines += 1
        try:
            rec = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not isinstance(rec, dict):
            bad += 1
            continue
        if rec.get("mode") != MODE:
            continue
        dt = parse_ts(rec.get("ts"))
        if dt is None:
            bad += 1
            continue
        records.append({"event": rec.get("event"), "changed": list(rec.get("changed") or []), "candidate_command": rec.get("candidate_command") or "",
                        "old_scan": rec.get("old_scan"), "truncated": False, "ts": dt, "_dt": dt, "session": rec.get("session") or "",
                        "seen_by": rec.get("seen_by") or "", "primary": rec.get("primary"), "source": "oracle.log"})
    return {**base, "status": "read", "why": "", "lines": lines, "bad": bad, "records": records}


def _same_candidate(routing: dict, log: dict) -> bool:
    key, other = routing["candidate_command"][:KEY_CANDIDATE], log["candidate_command"]
    # a routing line cut at 300 characters can end its candidate early: compare what it has
    return other.startswith(key) if routing["truncated"] else other[:KEY_CANDIDATE] == key


def merge_oracle(routing: list[dict], log: list[dict]) -> list[dict]:
    """The routing items and the oracle.log items as one list, a line seen in both once. Two items are the same line when they share
    (session, changed, candidate[:150]); a log line serves one routing row at most, so two identical commands count twice. Of the log
    lines with a row's key, the row takes the one nearest it in time: the guard writes both within milliseconds, and the earliest
    one can be a line hours older whose own routing row was lost (nexus-h0krx.8). The merged item is the log's (full candidate,
    ``primary``) with ``source`` ``both``; the rest keep their own source."""
    unmatched = sorted(log, key=lambda i: i["_dt"])
    merged = []
    for item in sorted(routing, key=lambda i: i["_dt"]):
        same = [o for o in unmatched if o["session"] == item["session"] and (o["changed"] == item["changed"] or (item["truncated"] and not item["changed"]))
                and _same_candidate(item, o)]
        hit = min(same, key=lambda o: abs((o["_dt"] - item["_dt"]).total_seconds())) if same else None
        if hit is None:
            merged.append(item)
        else:
            unmatched.remove(hit)
            merged.append({**hit, "source": "both"})
    merged += unmatched
    return sorted(merged, key=lambda i: (i["_dt"], i["session"], i["candidate_command"]))


def _norm_primary(value: Any) -> str:
    return str(value or "").rstrip("/")


def _primary_matches(logged: Any, wanted: str) -> bool:
    """Is a line's primary the wanted one. A routing line tail-caps a long primary (``...`` and the last characters); it matches
    when the wanted path ends with that tail."""
    have, want = _norm_primary(logged), _norm_primary(wanted)
    if have.startswith("..."):
        return want.endswith(have[3:])
    return have == want


def build_report(rows: Iterable[Any], since: datetime, until: datetime, *, seed: int | None = None, sample_size: int = DEFAULT_SAMPLE,
                 zone: tzinfo = timezone.utc, oracle_log: dict | None = None, primary: str | None = None, read_cut: bool = False,
                 rerun: str | None = None, drop_meter: dict | None = None, crashes_explained: bool = False,
                 reviewed_days: Iterable[str] = ()) -> dict:
    """Everything the Done-when needs, from rows already read. Pure: no engine, no clock. Every count is of target-mode lines at or
    after *since*; lines before it are only counted as a warning. Lines of a canary session (``canary-...``) count nowhere but their
    own count line: not the first line, the days with a line, nor the denial, oracle, skip, error or crash totals, and a canary
    record in the drop meter is not a drop of the rule.

    A passing verdict is withheld (``rep["withheld"]``) while a hand control would fail: a first target-mode line more than a day
    after *since* or a last one more than a day before *until*; a day with rows of the rule in another mode and no target-mode line;
    a routing oracle line with no oracle.log line; a drop of the rule, an unreadable drop meter or an unreadable line in it; a guard
    crash line unless *crashes_explained*; a day with oracle_error or oracle_skipped unless it is in *reviewed_days*."""
    stamped, unreadable = stamp(rows)
    windowed = in_window(stamped, since, until)
    canary_routing = [r for r in target_rows(windowed) if is_canary(r.get("session_id"))]
    real = [r for r in windowed if not is_canary(r.get("session_id"))]
    tgt = target_rows(real)
    all_deny = denials(real)
    harness = [r for r in all_deny if is_harness_denial(r)]
    deny = [r for r in all_deny if not is_harness_denial(r)]
    harness_paths = sorted(Counter(split_reason(r.get("escape_reason") or "")[1] for r in harness).items(), key=lambda kv: (-kv[1], kv[0]))
    before = [r for r in target_rows(stamped) if r["_dt"] < since and not is_canary(r.get("session_id"))]
    n_days = window_days(since, until, zone)
    first = min((r["_dt"] for r in tgt), default=None)
    last = max((r["_dt"] for r in tgt), default=None)
    first_delay = None if first is None else first - since
    last_gap = None if last is None else until - last
    no_line_days = [day for day, n in daily_counts(tgt, since, until, zone) if n == 0]
    other_mode = [r for r in real if r.get("rule") == RULE and not (isinstance(r.get("outcome"), str) and mode_of(r["outcome"]) == MODE)]
    other_per_day = daily_counts(other_mode, since, until, zone)
    other_days = {day for day, n in other_per_day if n}
    silent_days = [day for day in no_line_days if day in other_days]  # the rule fired in another mode that day, and not in target
    crash_lines = sorted((r for r in real if r.get("rule") == RULE and r.get("outcome") in (CRASH_ALLOW, CRASH_DENY)), key=_order)
    log = oracle_log if oracle_log is not None else read_oracle_log(None, "not asked for")
    log_in = [i for i in log["records"] if since <= i["_dt"] < until]
    canary_log = [i for i in log_in if is_canary(i["session"])]
    log_items = [i for i in log_in if not is_canary(i["session"])]
    merged = merge_oracle(routing_oracle_items(real), log_items)
    merged_all = merged
    unattributed = 0
    if primary is not None:
        kept = [i for i in merged if i["primary"] is not None and _primary_matches(i["primary"], primary)]
        unattributed = sum(1 for i in merged if i["primary"] is None)  # an older or cut routing line carries no primary
        merged = kept
    by_source = Counter(i["source"] for i in merged)
    by_source_all = Counter(i["source"] for i in merged_all)
    spellings = Counter("(none)" if i["primary"] is None else str(i["primary"]) for i in log_items)
    errors = oracle_errors(real)
    skips = oracle_skips(real)
    error_days = sorted({day_of(r, zone) for r in errors})
    skip_days = sorted({day_of(r, zone) for r in skips})
    days_with = sorted({day_of(r, zone) for r in tgt})
    avg = len(deny) / n_days
    complete = soak_complete(since, until)
    meter = drop_meter if drop_meter is not None else merge_meters([], "not asked for")
    drops_rule, drops_norule, canary_drops = drops_in_window(meter, since, until)
    reviewed = sorted({str(d).strip() for d in reviewed_days if str(d).strip()})
    report: dict[str, Any] = {
        "since": since, "until": until, "tz": str(zone), "window_days": n_days, "rows_in_window": len(real),
        "target_rows": len(tgt), "days_with_target_lines": days_with, "first_target_line": first, "last_target_line": last,
        "first_line_delay": first_delay, "late_start": first_delay is not None and first_delay > LATE_START, "days_without_target_lines": no_line_days,
        "last_line_gap": last_gap, "early_end": last_gap is not None and last_gap > LATE_START,
        "other_mode_rows": len(other_mode), "other_mode_per_day": other_per_day, "silent_days": silent_days,
        "canary_excluded": len(canary_routing) + len(canary_log) + len(canary_drops), "canary_routing": len(canary_routing), "canary_log": len(canary_log),
        "canary_drops": len(canary_drops), "canary_drops_rule": sum(1 for r in canary_drops if r["rule"] == RULE),
        "crash_allow": sum(1 for r in crash_lines if r["outcome"] == CRASH_ALLOW), "crash_deny": sum(1 for r in crash_lines if r["outcome"] == CRASH_DENY),
        "crash_lines": [{"ts": r["_dt"], "outcome": r["outcome"], "command": r.get("command_fragment") or "", "reason": r.get("escape_reason") or ""}
                        for r in crash_lines], "crashes_explained": crashes_explained, "reviewed_days": reviewed,
        "oracle_counts_all": {"log_only": by_source_all["oracle.log"], "routing_only": by_source_all["routing"], "both": by_source_all["both"]},
        "oracle_all": len(merged_all), "routing_rows_all": by_source_all["routing"] + by_source_all["both"],
        "routing_rows": by_source["routing"] + by_source["both"], "primary_spellings": sorted(spellings.items(), key=lambda kv: (-kv[1], kv[0])),
        "primary_matched_nothing": primary is not None and not merged and bool(merged_all),
        "oracle_skips_per_day": daily_counts(skips, since, until, zone), "review_days": sorted(set(error_days) | set(skip_days)),
        "drop_meter": {k: meter[k] for k in ("path", "status", "why", "lines", "bad", "unreadable", "files")},
        "drops_rule": len(drops_rule), "drops_rule_outcomes": sorted(Counter(r["outcome"] or "?" for r in drops_rule).items()),
        "drops_no_rule": len(drops_norule),
        "target_before_since": len(before), "earliest_before_since": min((r["_dt"] for r in before), default=None),
        "soak_complete": complete, "soak_label": soak_label(since, until), "unreadable": unreadable + log["bad"], "unreadable_rows": unreadable,
        "read_cut": read_cut, "denials": len(deny), "harness_denials": len(harness), "harness_paths": harness_paths, "per_day": daily_counts(deny, since, until, zone), "average_per_day": avg,
        "bar": BAR_PER_DAY, "by_row": dict(sorted(Counter(deny_row(r["outcome"]) for r in deny).items())),
        "oracle": merged, "oracle_per_day": daily_counts(merged, since, until, zone), "oracle_counts": {
            "log_only": by_source["oracle.log"], "routing_only": by_source["routing"], "both": by_source["both"]},
        "oracle_unattributed": unattributed, "primary": primary,
        "oracle_by_changed": sorted(Counter(", ".join(i["changed"]) or f"({i['event']})" for i in merged).items(), key=lambda kv: (-kv[1], kv[0])),
        "oracle_log": {k: log[k] for k in ("path", "status", "why", "lines", "bad")}, "oracle_skips": len(skips),
        "oracle_errors": len(errors), "oracle_errors_per_day": daily_counts(errors, since, until, zone), "oracle_error_days": len(error_days),
        "oracle_error_causes": sorted(Counter(str(r.get("escape_reason") or "?") for r in errors).items(), key=lambda kv: (-kv[1], kv[0])),
        "oracle_error_blind": bool(days_with) and len(error_days) / len(days_with) > ERROR_DAY_SHARE,
        "seed": seed, "sample_size": sample_size, "sample": None, "rerun": rerun,
    }
    report["review_unacked"] = [d for d in report["review_days"] if d not in reviewed]
    report["withheld"] = withheld_reasons(report)
    report["acks"] = acknowledged(report)
    report["verdict"] = verdict(report)
    if seed is not None:
        report["sample"] = []
        for r in sample(deny, seed, sample_size):
            verb, target = split_reason(r.get("escape_reason") or "")
            report["sample"].append({"ts": r["_dt"], "session": r.get("session_id") or "", "row": deny_row(r["outcome"]),
                                     "command": r.get("command_fragment") or "", "reason": verb, "target": target})
    return report


def verdict(rep: dict) -> str:
    """The one line on the denial bar. A passing line needs a complete soak, a whole read, readable rows and a live oracle."""
    avg, bar = rep["average_per_day"], rep["bar"]
    head = f"average over the window: {avg:.2f} a day against the bar of < {bar:g}: "
    if rep["first_target_line"] is None:
        return head + "NO DATA (no target-mode line at or after --since)"
    if rep["read_cut"]:
        return head + "NOT A VERDICT (the read was cut by --limit; the window is not whole)"
    if rep["unreadable"]:
        return head + f"NOT A VERDICT ({rep['unreadable']} rows or log lines could not be read)"
    if not rep["soak_complete"]:
        return head + f"INCOMPLETE (soak {rep['soak_label']} of {SOAK_DAYS} days)" + (" and already at or over the bar" if avg >= bar else "")
    if avg >= bar:
        return head + "FAILS the bar"
    if not rep["oracle"]:
        return head + "the denial bar is met but the oracle shows zero lines (BLIND?): not a pass"
    if rep["oracle_error_blind"]:
        return head + (f"the denial bar is met but the oracle logged oracle_error on {rep['oracle_error_days']} of "
                       f"{len(rep['days_with_target_lines'])} days with a target-mode line (BLIND): not a pass")
    acks = f" [acknowledged on the command line: {'; '.join(rep['acks'])}]" if rep["acks"] else ""
    if rep["withheld"]:
        return head + "the denial bar is met but " + "; ".join(rep["withheld"]) + ": not a pass" + acks
    return head + "MEETS the bar" + acks


def withheld_reasons(rep: dict) -> list[str]:
    """Why a met denial bar is not a pass: each hand control the report can now check, in the order of the Done-when. An empty list is
    "all controls clear". The oracle-blind rules (zero oracle lines, oracle_error on more than a tenth of the days) sit in the verdict."""
    out = []
    if rep["late_start"]:
        out.append(f"the first target-mode line came {rep['first_line_delay'] / timedelta(days=1):.1f} days after --since (the flip was not live)")
    if rep["early_end"]:
        out.append(f"the last target-mode line was {rep['last_line_gap'] / timedelta(days=1):.1f} days before --until (the guard went quiet)")
    if rep["silent_days"]:
        out.append(f"{len(rep['silent_days'])} days with rows of the rule in another mode and no target-mode line ({', '.join(rep['silent_days'])}): "
                   "the flip was not live those days")
    if rep["oracle_counts_all"]["routing_only"]:
        out.append(f"{rep['oracle_counts_all']['routing_only']} routing oracle lines have no oracle.log line (oracle.log on this host is missing lines)")
    meter = rep["drop_meter"]
    if rep["drops_rule"]:
        out.append(f"{rep['drops_rule']} guard routing events were dropped before the engine (drop meter)")
    if rep["canary_drops_rule"]:
        out.append(f"{rep['canary_drops_rule']} canary routing events of the rule were dropped before the engine (the pipeline lost a line)")
    if meter["unreadable"]:
        out.append(f"{meter['unreadable']} drop meter files unreadable (a drop of the rule may hide in them)")
    if meter["bad"]:
        out.append(f"{meter['bad']} drop meter lines could not be read (a drop of the rule may hide in them)")
    if rep["crash_lines"] and not rep["crashes_explained"]:
        out.append(f"{len(rep['crash_lines'])} guard crash lines not explained (pass --crashes-explained once each is explained on the bead)")
    if rep["review_unacked"]:
        out.append(f"{len(rep['review_unacked'])} days with oracle_error or oracle_skipped not reviewed ({', '.join(rep['review_unacked'])}; "
                   "pass --reviewed-days once each is reviewed by hand)")
    return out


def acknowledged(rep: dict) -> list[str]:
    """What the command line vouched for, named in the verdict."""
    out = []
    if rep["crashes_explained"]:
        out.append(f"--crashes-explained covers {len(rep['crash_lines'])} crash lines")
    if rep["reviewed_days"]:
        out.append(f"--reviewed-days {','.join(rep['reviewed_days'])} covers the days {', '.join(d for d in rep['review_days'] if d in rep['reviewed_days']) or 'none of the review days'}")
    return out


def controls_line(rep: dict) -> str:
    """The report's last line: every reason a pass is withheld, whatever the verdict above says, or that all controls are clear."""
    reasons = list(rep["withheld"])
    if not rep["oracle"]:
        reasons.append("the oracle shows zero lines")
    if rep["oracle_error_blind"]:
        reasons.append(f"oracle_error on {rep['oracle_error_days']} days (BLIND)")
    unfinished = next((label for label in ("NO DATA", "NOT A VERDICT", "INCOMPLETE") if label in rep["verdict"]), None)
    if reasons:
        text = "withheld: " + "; ".join(reasons)
    elif unfinished:
        text = f"no withheld reason, but the verdict is {unfinished}"
    else:
        text = "all controls clear"
    if rep["days_without_target_lines"]:
        text += "; quiet days to read by hand: " + ", ".join(rep["days_without_target_lines"])
    return "controls: " + text


def _fmt(dt: datetime, zone: tzinfo) -> str:
    return dt.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def render(rep: dict) -> str:
    zone = ZoneInfo(rep["tz"]) if rep["tz"] != "UTC" else timezone.utc
    out = []
    if rep["rerun"]:
        out.append(f"rerun: {rep['rerun']}")
    out += [f"RDR-260 Phase 2 soak, mode `{MODE}` only (rule {RULE}), every number from target-mode lines at or after --since",
            f"window: {_fmt(rep['since'], zone)} to {_fmt(rep['until'], zone)}  ({rep['window_days']:g} days, days bucketed in {rep['tz']}); "
            f"soak start is --since, soak so far {rep['soak_label']} of {SOAK_DAYS} days",
            f"rows read in window: {rep['rows_in_window']}, of which target-mode lines of this rule: {rep['target_rows']}"]
    first = rep["first_target_line"]
    out.append(f"days with a target-mode line: {len(rep['days_with_target_lines'])} of {rep['window_days']:g}; first target-mode line: "
               + (_fmt(first, zone) if first else "none"))
    if first is None:
        out.append("WARNING: no target-mode line at or after --since; nothing here says the guard ran under target (telemetry off, the flip "
                   "not made, or --since is wrong).")
    else:
        out.append(f"first target-mode line came {rep['first_line_delay'] / timedelta(days=1):.2f} days after --since")
        if rep["late_start"]:
            out.append(f"WARNING: the first target-mode line is more than {LATE_START / timedelta(days=1):g} day after --since: the flip was not "
                       "live from --since; the pass is withheld (move --since to the first line, or find out why the guard was quiet).")
        if rep["early_end"]:
            out.append(f"WARNING: the last target-mode line ({_fmt(rep['last_target_line'], zone)}) is more than {LATE_START / timedelta(days=1):g} day "
                       "before --until: the guard went quiet; the pass is withheld.")
    if rep["days_without_target_lines"]:
        out.append(f"days with no target-mode line ({len(rep['days_without_target_lines'])}): " + ", ".join(rep["days_without_target_lines"]))
    per_other = ", ".join(f"{day} {n}" for day, n in rep["other_mode_per_day"] if n)
    out.append(f"rows of this rule in another mode (strict, seatbelt, the unprefixed outcomes): {rep['other_mode_rows']}" + (f"; per day: {per_other}" if per_other else ""))
    if rep["silent_days"]:
        out.append(f"WARNING: {len(rep['silent_days'])} days have rows of the rule in another mode and no target-mode line ({', '.join(rep['silent_days'])}): "
                   "the flip was not live those days; the pass is withheld.")
    out.append(f"canary lines (session {CANARY_PREFIX}...) excluded from the denial and oracle totals: {rep['canary_excluded']} "
               f"(routing {rep['canary_routing']}, oracle.log {rep['canary_log']}, drop meter {rep['canary_drops']})")
    if rep["target_before_since"]:
        out.append(f"WARNING: {rep['target_before_since']} target-mode lines predate --since (earliest {_fmt(rep['earliest_before_since'], zone)}); "
                   "right for a restart after a false allow, a wrong --since if this is the first soak. They are not counted.")
    if rep["read_cut"]:
        out.append("WARNING: --limit cut the read: a page came back full, so the oldest rows of the window are missing; no count below is whole.")
    if rep["unreadable_rows"]:
        out.append(f"WARNING: {rep['unreadable_rows']} rows with an unreadable ts or shape were skipped (a format change?); exit 3.")
    if rep["oracle_log"]["bad"]:
        out.append(f"WARNING: {rep['oracle_log']['bad']} oracle.log lines could not be read (not JSON, or no ts); exit 3.")
    out += ["", f"== guard denials under target: {rep['denials']} (by row: {rep['by_row'] or 'none'}) =="]
    out += [f"  {day}  {n}" for day, n in rep["per_day"]]
    out.append(f"denials whose primary is an RDR-268 harness repo ({', '.join(p + '*' for p in HARNESS_PRIMARY_PREFIXES)}), left out of the bar, "
               f"the per-day counts and the sample: {rep['harness_denials']}")
    out += [f"  {path} x{n}" for path, n in rep["harness_paths"][:HARNESS_SHOWN]]
    if len(rep["harness_paths"]) > HARNESS_SHOWN:
        out.append(f"  ... {len(rep['harness_paths']) - HARNESS_SHOWN} more paths")
    out.append(f"guard crashes: {CRASH_DENY} {rep['crash_deny']} (counted above as a denial), {CRASH_ALLOW} {rep['crash_allow']} (not a denial)")
    for crash in rep["crash_lines"]:
        out.append(f"  crash {_fmt(crash['ts'], zone)}  {crash['outcome']}  command: {crash['command']}  reason: {crash['reason']}")
    if rep["crash_lines"]:
        out.append("WARNING: the guard crashed under target in this window: each crash needs an explanation on the bead; "
                   + ("--crashes-explained says they have one." if rep["crashes_explained"] else "the pass is withheld until --crashes-explained is passed."))
    meter = rep["drop_meter"]
    if not meter["files"]:
        out.append(f"drop meter: not found ({meter['why']})")
    elif meter["status"] == "not found":
        out.append("drop meter: not found (tried " + ", ".join(f["path"] for f in meter["files"]) + ")")
    else:
        for f in meter["files"]:
            if f["status"] == "read":
                out.append(f"drop meter {f['path']}: {f['lines']} lines read")
            else:
                out.append(f"drop meter {f['path']}: {f['status']}" + (f" ({f['why']})" if f["why"] else ""))
            if f["bad_lines"]:
                out.append(f"WARNING: {f['path']}: {len(f['bad_lines'])} lines could not be read (not JSON, or no ts), line numbers "
                           + ", ".join(str(n) for n in f["bad_lines"][:BAD_LINES_SHOWN]) + (" ..." if len(f["bad_lines"]) > BAD_LINES_SHOWN else "")
                           + ": a drop of the rule may hide in them; the pass is withheld.")
        if meter["unreadable"]:
            out.append(f"WARNING: {meter['unreadable']} drop meter files exist and cannot be read: a drop of the rule may hide in them; the pass is withheld.")
        out.append(f"drops of {RULE} in the window: {rep['drops_rule']}" + (f" (by outcome: {dict(rep['drops_rule_outcomes'])})" if rep["drops_rule"] else "")
                   + f"; drops with no rule in the window: {rep['drops_no_rule']}")
    if rep["drops_rule"]:
        out.append(f"WARNING: {rep['drops_rule']} routing events of {RULE} were dropped before the engine in this window: the routing table is "
                   "missing lines; the pass is withheld.")
    if rep["canary_drops_rule"]:
        out.append(f"WARNING: {rep['canary_drops_rule']} canary routing events of {RULE} were dropped before the engine in this window: the "
                   "pipeline lost a line; the pass is withheld.")
    out.append(rep["verdict"])
    if rep["review_days"]:
        out.append("review by hand (a day with oracle_error or oracle_skipped): "
                   + ", ".join(f"{d} (reviewed)" if d in rep["reviewed_days"] else d for d in rep["review_days"]))
    log = rep["oracle_log"]
    c = rep["oracle_counts"]
    out += ["", f"== oracle lines under target: {len(rep['oracle'])} (skipped for lack of time: {rep['oracle_skips']}) =="]
    out.append(f"oracle.log: {log['lines']} lines read ({log['path']})" if log["status"] == "read" else f"oracle.log: not read ({log['why']})")
    out.append(f"log-only {c['log_only']}, routing-only {c['routing_only']}, both {c['both']}")
    if rep["oracle_counts_all"]["routing_only"]:
        out.append(f"WARNING: {rep['oracle_counts_all']['routing_only']} routing oracle_candidate rows have no oracle.log line: oracle.log on this "
                   "host is missing lines (written on another host, or an append was lost); the pass is withheld.")
    if rep["primary"] is not None:
        out.append(f"--primary {rep['primary']}: oracle lines of that primary only; {rep['oracle_unattributed']} lines left out because "
                   "a routing line that names no primary cannot be placed")
        out.append(f"  oracle lines: {len(rep['oracle'])} kept, {rep['oracle_all']} unfiltered; routing rows: {rep['routing_rows']} kept, "
                   f"{rep['routing_rows_all']} unfiltered")
        out.append("  primaries seen in oracle.log: " + (", ".join(f"{p} x{n}" for p, n in rep["primary_spellings"]) or "none"))
        if rep["primary_matched_nothing"]:
            out.append(f"WARNING: --primary matched nothing: check its spelling against {', '.join(p for p, _ in rep['primary_spellings']) or 'the lines above (none in oracle.log)'}")
    if not rep["oracle"]:
        out.append("WARNING: zero oracle lines in the window: a busy soak with none means the oracle is blind (or oracle.log was not read).")
    errs = rep["oracle_errors"]
    out.append(f"oracle_error lines (the oracle could not watch a call; not candidates, not denials): {errs} on {rep['oracle_error_days']} days")
    if errs:
        out += [f"  {n}  {cause}" for cause, n in rep["oracle_error_causes"]]
        out += ["  per day: " + ", ".join(f"{day} {n}" for day, n in rep["oracle_errors_per_day"] if n)]
    if rep["oracle_error_blind"]:
        out.append(f"WARNING: oracle_error on {rep['oracle_error_days']} of {len(rep['days_with_target_lines'])} days with a target-mode line "
                   f"(more than {ERROR_DAY_SHARE:.0%}): the oracle was blind on those days.")
    out.append(f"oracle_skipped lines (the oracle ran out of time on a call): {rep['oracle_skips']} on "
               f"{sum(1 for _, n in rep['oracle_skips_per_day'] if n)} days")
    if rep["oracle_skips"]:
        out += ["  per day: " + ", ".join(f"{day} {n}" for day, n in rep["oracle_skips_per_day"] if n)]
    out.append("oracle lines per day:")
    out += [f"  {day}  {n}" for day, n in rep["oracle_per_day"]]
    out.append("by changed set:")
    out += [f"  {label}: {n}" for label, n in rep["oracle_by_changed"]] or ["  none"]
    for i, o in enumerate(rep["oracle"], 1):
        out.append(f"[{i}] {_fmt(o['ts'], zone)}  session {o['session'] or '-'}  source {o['source']}"
                   + ("  (truncated)" if o["truncated"] else "") + (f"  primary {o['primary']}" if o["primary"] else ""))
        out.append(f"    event: {o['event']}  changed: {', '.join(o['changed']) or '-'}  old scan: {'null' if o['old_scan'] is None else o['old_scan']}")
        out.append(f"    seen by: {o['seen_by']}")
        out.append(f"    candidate: {o['candidate_command']}")
    out.append("")
    if rep["seed"] is None:
        out.append("== denial sample: not drawn; pass --seed N (record N on the bead) ==")
    else:
        out.append(f"== denial sample: {len(rep['sample'])} of {rep['denials']} (seed {rep['seed']}, size {rep['sample_size']}) ==")
        for i, s in enumerate(rep["sample"], 1):
            out.append(f"[{i}] {_fmt(s['ts'], zone)}  session {s['session'] or '-'}  row {s['row']}")
            out.append(f"    target: {s['target'] if s['target'] is not None else '(none logged)'}")
            out.append(f"    command: {s['command']}")
            out.append(f"    reason: {s['reason']}")
    out.append(controls_line(rep))
    return "\n".join(out)


def _page(store: Any, since: datetime, size: int) -> list[dict]:
    """One read of the endpoint. A response that is not ``{"rows": [...]}`` is a failed read, not an empty one (the client's own
    ``list_routing_events`` turns a stripped proxy response into ``[]``, which would print NO DATA)."""
    from nexus.db.t2.http_telemetry_store import normalize_since_filter  # noqa: PLC0415 -- the engine client, only needed when reading live

    resp = store._get(LIST_PATH, params={"limit": size, "since": normalize_since_filter(since.isoformat())})
    rows = resp.get("rows") if isinstance(resp, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError(f"unexpected response from {LIST_PATH}: {type(resp).__name__} without a list of rows")
    return rows


def fetch_rows(since: datetime, limit: int | None = None, store: Any = None) -> tuple[list[dict], bool]:
    """(rows, cut): the routing_events rows at or after *since*, newest first. The endpoint takes ``since`` and ``limit`` and no offset,
    so a page that comes back full is asked again with twice the limit until it is not (or the cap is reached, which raises: a window
    cut short would undercount). With a fixed *limit* there is one read, and ``cut`` is True when it came back full."""
    own = store is None
    if own:
        from nexus.db.t2.http_telemetry_store import HttpTelemetryStore  # noqa: PLC0415

        store = HttpTelemetryStore()
    try:
        size = limit or FETCH_START
        while True:
            rows = _page(store, since, size)
            if len(rows) < size:
                return rows, False
            if limit:
                return rows, True
            if size >= FETCH_CAP:
                raise RuntimeError(f"routing_events has at least {len(rows)} rows since {since.isoformat()}; the read cap is {FETCH_CAP}")
            size *= 2
    finally:
        if own:
            store.close()


def _bound(text: str, zone: tzinfo) -> datetime:
    dt = datetime.fromisoformat(text.strip())
    return (dt if dt.tzinfo else dt.replace(tzinfo=zone)).astimezone(timezone.utc)


def rerun_command(since: datetime, until: datetime, args: argparse.Namespace) -> str:
    parts = ["scripts/git_target_soak_report.py", f"--since {since.isoformat()}", f"--until {until.isoformat()}"]
    if args.seed is not None:
        parts.append(f"--seed {args.seed}")
    if args.sample_size != DEFAULT_SAMPLE:
        parts.append(f"--sample-size {args.sample_size}")
    for flag, value in (("--tz", args.tz if args.tz != "UTC" else None), ("--limit", args.limit), ("--rows-json", args.rows_json),
                        ("--oracle-log", args.oracle_log), ("--primary", args.primary), ("--reviewed-days", args.reviewed_days)):
        if value is not None:
            parts.append(f"{flag} {value}")
    if args.crashes_explained:
        parts.append("--crashes-explained")
    return " ".join(parts)


def parse_days(text: str | None) -> list[str]:
    """``--reviewed-days`` as a list of YYYY-MM-DD; ValueError on anything else (a typo would silently leave a day unreviewed)."""
    return [date.fromisoformat(d.strip()).isoformat() for d in (text or "").split(",") if d.strip()]


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--since", required=True, help="soak start, ISO date or datetime: the flip, or the restart after a false allow")
    ap.add_argument("--until", help="window end, exclusive (default: now; the rerun command printed first pins it)")
    ap.add_argument("--seed", type=int, help="seed for the denial sample; required to draw one, and printed in the output")
    ap.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE)
    ap.add_argument("--tz", default="UTC", help="zone for day buckets and printed times (default UTC; e.g. America/Los_Angeles)")
    ap.add_argument("--limit", type=int, help="fixed page size for the engine read (default: grow until the window fits); a full page warns")
    ap.add_argument("--rows-json", help="read routing_events rows from this JSON list instead of the engine")
    ap.add_argument("--oracle-log", help="the local oracle.log (default: the account's .config/nexus/git-oracle/oracle.log)")
    ap.add_argument("--primary", help="keep only oracle lines of this primary checkout (a routing line that names none, an older or cut one, is left out and counted)")
    ap.add_argument("--crashes-explained", action="store_true",
                    help="every target_crash_allow / target_deny_CRASH line listed is explained on the bead; without it a crash line withholds the pass")
    ap.add_argument("--reviewed-days", help="YYYY-MM-DD[,...]: days with oracle_error or oracle_skipped lines already reviewed by hand; without them such a day withholds the pass")
    args = ap.parse_args(argv)
    try:
        reviewed = parse_days(args.reviewed_days)
        zone: tzinfo = timezone.utc if args.tz == "UTC" else ZoneInfo(args.tz)
        until = _bound(args.until, zone) if args.until else (now or datetime.now(timezone.utc))
        since = _bound(args.since, zone)
    except (ValueError, KeyError, OSError) as exc:  # ZoneInfoNotFoundError is a KeyError
        print(f"bad argument: {exc}", file=sys.stderr)  # noqa: T201 -- the report is the output
        return 2
    if since >= until:
        print("bad window: --since is not before --until", file=sys.stderr)  # noqa: T201 -- the report is the output
        return 2
    cut = False
    try:
        if args.rows_json:
            with open(args.rows_json, encoding="utf-8") as handle:
                rows = json.load(handle)
            if not isinstance(rows, list):
                raise ValueError(f"{args.rows_json} is not a JSON list of rows")
        else:
            rows, cut = fetch_rows(since - LOOKBACK, args.limit)
        if args.oracle_log:
            log = read_oracle_log(args.oracle_log)
            if log["status"] != "read":
                raise OSError(f"--oracle-log {args.oracle_log}: {log['why']}")
        else:
            log = read_oracle_log(*default_oracle_log())
    except Exception as exc:  # noqa: BLE001 -- a read that failed must say so, never print a zero
        print(f"UNAVAILABLE: could not read the routing log: {exc}", file=sys.stderr)  # noqa: T201 -- the report is the output
        return 1
    if cut:
        print(f"WARNING: --limit {args.limit}: a page came back full and was cut; the oldest rows are missing", file=sys.stderr)  # noqa: T201
    meter = read_drop_meters(*drop_meter_paths())  # a missing meter is "not found"; one that exists and cannot be read withholds the pass
    rep = build_report(rows, since, until, seed=args.seed, sample_size=args.sample_size, zone=zone, oracle_log=log, primary=args.primary,
                       read_cut=cut, rerun=rerun_command(since, until, args), drop_meter=meter, crashes_explained=args.crashes_explained,
                       reviewed_days=reviewed)
    print(render(rep))  # noqa: T201 -- the report is the output
    return 3 if rep["unreadable"] else 0


if __name__ == "__main__":
    sys.exit(main())
