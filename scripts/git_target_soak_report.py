#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RDR-260 Phase 2 soak query (nexus-h0krx.2): what the routing log and the local oracle log say about the subagent-git guard under ``target``.

    git_target_soak_report.py --since DATE [--until DATE] [--seed N] [--sample-size 50] [--tz ZONE] [--limit N]
                              [--rows-json FILE] [--oracle-log FILE] [--primary PATH]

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
* the soak's live-ness: the first target-mode line's delay after ``--since`` and the days with no line (a first line more than a day
  late withholds MEETS), the lines of ``canary-`` sessions (counted, and left out of every other number), the guard's crash
  lines (``target_crash_allow`` and ``target_deny_CRASH``, warned, MEETS not withheld by them), the oracle_error and oracle_skipped
  days to review by hand, the routing-only oracle lines (no ``oracle.log`` match: a warning that withholds MEETS), and the routing-event
  drop meter (``$NX_DROPPED_WRITES_LOG_PATH``, else ``$NEXUS_CONFIG_DIR/dropped_writes.jsonl``, else the account's
  ``.config/nexus/dropped_writes.jsonl``): a drop of this rule in the window, or an unreadable meter line, warns and withholds MEETS; a missing meter is "not found".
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
from datetime import datetime, timedelta, timezone, tzinfo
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
ERROR_DAY_SHARE = 0.10 # oracle_error lines on more than this share of the days that carry a target-mode line: the oracle is blind
TARGET_MARK = " [target: "  # a row A denial's reason is "<verb> [target: <label>]" (the writer cuts reasons at 300 characters)
REASON_CUT = 300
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


def drop_meter_path(env: Any = None) -> tuple[str | None, str]:
    """(path, why-not): the routing-event drop meter, resolved as ``_record_dropped_routing_event`` writes it: ``$NX_DROPPED_WRITES_LOG_PATH``,
    else ``$NEXUS_CONFIG_DIR/dropped_writes.jsonl``, else ``<account home>/.config/nexus/dropped_writes.jsonl``."""
    env = os.environ if env is None else env
    override = str(env.get(DROP_ENV, "") or "").strip()
    if override:
        return override, ""
    cfg = str(env.get("NEXUS_CONFIG_DIR", "") or "").strip()
    if cfg:
        return os.path.join(cfg, DROP_NAME), ""
    home = account_home()
    if home is None:
        return None, "no account home"
    return os.path.join(home, ".config", "nexus", DROP_NAME), ""


def read_drop_meter(path: str | None, why: str = "") -> dict:
    """The drop meter's records. ``status`` is ``read`` or ``not found`` (a missing or unreadable file is not an error: the meter exists
    only once a drop has been written). ``bad`` counts non-empty lines that are not a JSON object or carry no readable ts."""
    base: dict[str, Any] = {"path": path, "status": "not found", "why": why or "no path", "lines": 0, "bad": 0, "records": []}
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
        dt = parse_ts(rec.get("ts")) if isinstance(rec, dict) else None
        if dt is None:
            bad += 1
            continue
        records.append({"_dt": dt, "hook": rec.get("hook"), "rule": rec.get("rule") or "", "outcome": rec.get("outcome") or "",
                        "cause": rec.get("cause") or ""})
    return {**base, "status": "read", "why": "", "lines": lines, "bad": bad, "records": records}


def drops_in_window(meter: dict, since: datetime, until: datetime) -> tuple[list[dict], list[dict]]:
    """(drops of the guard's rule, drops with no rule) among the meter's records in [since, until). A no-rule record counts only when it
    came from the routing writer (hook ``routing_events``, or no hook named): another producer's drop is not a lost guard line."""
    inside = [r for r in meter["records"] if since <= r["_dt"] < until]
    return ([r for r in inside if r["rule"] == RULE],
            [r for r in inside if not r["rule"] and r["hook"] in (None, "", "routing_events")])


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
    (session, changed, candidate[:150]); a log line serves one routing row at most, so two identical commands count twice. The merged
    item is the log's (full candidate, ``primary``) with ``source`` ``both``; the rest keep their own source."""
    unmatched = sorted(log, key=lambda i: i["_dt"])
    merged = []
    for item in sorted(routing, key=lambda i: i["_dt"]):
        hit = next((o for o in unmatched if o["session"] == item["session"] and (o["changed"] == item["changed"] or (item["truncated"] and not item["changed"]))
                    and _same_candidate(item, o)), None)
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
                 rerun: str | None = None, drop_meter: dict | None = None) -> dict:
    """Everything the Done-when needs, from rows already read. Pure: no engine, no clock. Every count is of target-mode lines at or
    after *since*; lines before it are only counted as a warning. Lines of a canary session (``canary-...``) count nowhere but their
    own count line: not the first line, the days with a line, nor the denial, oracle, skip, error or crash totals."""
    stamped, unreadable = stamp(rows)
    windowed = in_window(stamped, since, until)
    canary_routing = [r for r in target_rows(windowed) if is_canary(r.get("session_id"))]
    real = [r for r in windowed if not is_canary(r.get("session_id"))]
    tgt = target_rows(real)
    deny = denials(real)
    before = [r for r in target_rows(stamped) if r["_dt"] < since and not is_canary(r.get("session_id"))]
    n_days = window_days(since, until, zone)
    first = min((r["_dt"] for r in tgt), default=None)
    first_delay = None if first is None else first - since
    no_line_days = [day for day, n in daily_counts(tgt, since, until, zone) if n == 0]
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
    meter = drop_meter if drop_meter is not None else read_drop_meter(None, "not asked for")
    drops_rule, drops_norule = drops_in_window(meter, since, until)
    report: dict[str, Any] = {
        "since": since, "until": until, "tz": str(zone), "window_days": n_days, "rows_in_window": len(real),
        "target_rows": len(tgt), "days_with_target_lines": days_with, "first_target_line": first,
        "first_line_delay": first_delay, "late_start": first_delay is not None and first_delay > LATE_START, "days_without_target_lines": no_line_days,
        "canary_excluded": len(canary_routing) + len(canary_log), "canary_routing": len(canary_routing), "canary_log": len(canary_log),
        "crash_allow": sum(1 for r in real if r.get("outcome") == CRASH_ALLOW and r.get("rule") == RULE),
        "crash_deny": sum(1 for r in deny if r["outcome"] == CRASH_DENY),
        "oracle_counts_all": {"log_only": by_source_all["oracle.log"], "routing_only": by_source_all["routing"], "both": by_source_all["both"]},
        "oracle_all": len(merged_all), "routing_rows_all": by_source_all["routing"] + by_source_all["both"],
        "routing_rows": by_source["routing"] + by_source["both"], "primary_spellings": sorted(spellings.items(), key=lambda kv: (-kv[1], kv[0])),
        "primary_matched_nothing": primary is not None and not merged and bool(merged_all),
        "oracle_skips_per_day": daily_counts(skips, since, until, zone), "review_days": sorted(set(error_days) | set(skip_days)),
        "drop_meter": {k: meter[k] for k in ("path", "status", "why", "lines", "bad")},
        "drops_rule": len(drops_rule), "drops_rule_outcomes": sorted(Counter(r["outcome"] or "?" for r in drops_rule).items()),
        "drops_no_rule": len(drops_norule),
        "target_before_since": len(before), "earliest_before_since": min((r["_dt"] for r in before), default=None),
        "soak_complete": complete, "soak_label": soak_label(since, until), "unreadable": unreadable + log["bad"], "unreadable_rows": unreadable,
        "read_cut": read_cut, "denials": len(deny), "per_day": daily_counts(deny, since, until, zone), "average_per_day": avg,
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
    withheld = []
    if rep["late_start"]:
        withheld.append(f"the first target-mode line came {rep['first_line_delay'] / timedelta(days=1):.1f} days after --since (the flip was not live)")
    if rep["oracle_counts_all"]["routing_only"]:
        withheld.append(f"{rep['oracle_counts_all']['routing_only']} routing oracle lines have no oracle.log line (oracle.log on this host is missing lines)")
    if rep["drops_rule"]:
        withheld.append(f"{rep['drops_rule']} guard routing events were dropped before the engine (drop meter)")
    if rep["drop_meter"]["bad"]:
        withheld.append(f"{rep['drop_meter']['bad']} drop meter lines could not be read (a drop of the rule may hide in them)")
    if withheld:
        return head + "the denial bar is met but " + "; ".join(withheld) + ": not a pass"
    return head + "MEETS the bar"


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
    if rep["days_without_target_lines"]:
        out.append(f"days with no target-mode line ({len(rep['days_without_target_lines'])}): " + ", ".join(rep["days_without_target_lines"]))
    out.append(f"canary lines (session {CANARY_PREFIX}...) excluded from the denial and oracle totals: {rep['canary_excluded']} "
               f"(routing {rep['canary_routing']}, oracle.log {rep['canary_log']})")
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
    out.append(f"guard crashes: {CRASH_DENY} {rep['crash_deny']} (counted above as a denial), {CRASH_ALLOW} {rep['crash_allow']} (not a denial)")
    if rep["crash_deny"] or rep["crash_allow"]:
        out.append("WARNING: the guard crashed under target in this window: each crash needs an explanation on the bead (this does not by "
                   "itself withhold the pass).")
    meter = rep["drop_meter"]
    if meter["status"] != "read":
        out.append(f"drop meter: not found ({meter['path'] or meter['why']})")
    else:
        out.append(f"drop meter: {meter['lines']} lines read ({meter['path']}); drops of {RULE} in the window: {rep['drops_rule']}"
                   + (f" (by outcome: {dict(rep['drops_rule_outcomes'])})" if rep["drops_rule"] else "")
                   + f"; drops with no rule in the window: {rep['drops_no_rule']}")
        if meter["bad"]:
            out.append(f"WARNING: {meter['bad']} drop meter lines could not be read (not JSON, or no ts); a drop of the rule may hide in them; the pass is withheld.")
    if rep["drops_rule"]:
        out.append(f"WARNING: {rep['drops_rule']} routing events of {RULE} were dropped before the engine in this window: the routing table is "
                   "missing lines; the pass is withheld.")
    out.append(rep["verdict"])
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
    if rep["review_days"]:
        out.append("review by hand (a day with oracle_error or oracle_skipped): " + ", ".join(rep["review_days"]))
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
                        ("--oracle-log", args.oracle_log), ("--primary", args.primary)):
        if value is not None:
            parts.append(f"{flag} {value}")
    return " ".join(parts)


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", required=True, help="soak start, ISO date or datetime: the flip, or the restart after a false allow")
    ap.add_argument("--until", help="window end, exclusive (default: now; the rerun command printed first pins it)")
    ap.add_argument("--seed", type=int, help="seed for the denial sample; required to draw one, and printed in the output")
    ap.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE)
    ap.add_argument("--tz", default="UTC", help="zone for day buckets and printed times (default UTC; e.g. America/Los_Angeles)")
    ap.add_argument("--limit", type=int, help="fixed page size for the engine read (default: grow until the window fits); a full page warns")
    ap.add_argument("--rows-json", help="read routing_events rows from this JSON list instead of the engine")
    ap.add_argument("--oracle-log", help="the local oracle.log (default: the account's .config/nexus/git-oracle/oracle.log)")
    ap.add_argument("--primary", help="keep only oracle lines of this primary checkout (a routing line that names none, an older or cut one, is left out and counted)")
    args = ap.parse_args(argv)
    try:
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
    meter = read_drop_meter(*drop_meter_path())  # a missing meter is "not found", never an error
    rep = build_report(rows, since, until, seed=args.seed, sample_size=args.sample_size, zone=zone, oracle_log=log, primary=args.primary,
                       read_cut=cut, rerun=rerun_command(since, until, args), drop_meter=meter)
    print(render(rep))  # noqa: T201 -- the report is the output
    return 3 if rep["unreadable"] else 0


if __name__ == "__main__":
    sys.exit(main())
