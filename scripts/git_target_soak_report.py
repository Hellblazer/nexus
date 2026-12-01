#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RDR-260 Phase 2 soak query (nexus-h0krx.2): what the routing log says about the subagent-git guard under ``target``.

    git_target_soak_report.py [--since DATE] [--until DATE] [--seed N] [--sample-size 50] [--tz ZONE]
                              [--limit N] [--rows-json FILE] [--oracle-log FILE]

Reads the engine's ``routing_events`` table through ``HttpTelemetryStore.list_routing_events`` (the read half behind
``nx hook routing-stats --from-store``); ``--rows-json`` reads a saved list of such rows instead. The window defaults to
the last 14 days. Only rows of the rule ``subagent_git_write_requires_orchestrator`` whose outcome carries the mode
``target`` (``target:target_deny_<row>``, ``target:oracle_candidate``, ``target:oracle_skipped``) are counted: a session
on an older plugin, or a strict or seatbelt copy of the file, writes ``strict:...``, ``seatbelt:...`` or the unprefixed
``deny`` / ``allow*`` outcomes, and none of those reach a count.

It prints, for the Done-when of RDR-260 Phase 2 (Step 3):

* the days covered and the days that carry a target-mode line (so a soak shorter than the window shows);
* target-mode guard denials per day and their average against the bar of fewer than 10 a day;
* every target-mode oracle line (ts, session, command, what changed, the old scan's verdict as logged);
* a seeded sample of the denials (50 by default) for hand classification, with the seed printed.

Telemetry is opt-in and the routing row carries no cwd, so the oracle's "where" is the ``changed`` parts and the command.
``escape_reason`` is cut at 300 characters by the writer, so a long candidate command can leave the oracle's JSON cut off;
such a line is shown with what could be read and marked ``(truncated)``.
"""
from __future__ import annotations

import argparse
import json
import math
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
BAR_PER_DAY = 10.0
DEFAULT_DAYS = 14
DEFAULT_SAMPLE = 50
STOP_COMMAND = "(subagent stop)"  # the command the SubagentStop comparison stores (_git_target_oracle.at_stop)
FETCH_START = 20_000
FETCH_CAP = 1_280_000


def parse_ts(value: Any) -> datetime | None:
    """A row's ``ts`` (ISO-8601 text, a naive one read as UTC) or an epoch number, as an aware UTC datetime; None when unreadable."""
    try:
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


def in_window(rows: Iterable[dict], since: datetime, until: datetime) -> list[dict]:
    """The rows with a readable ts in [since, until), each given a ``_dt`` key (aware UTC); a row without a readable ts is dropped."""
    out = []
    for row in rows:
        dt = parse_ts(row.get("ts"))
        if dt is not None and since <= dt < until:
            out.append({**row, "_dt": dt})
    return out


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


def _order(row: dict) -> tuple:
    return (row["_dt"], str(row.get("session_id") or ""), str(row.get("command_fragment") or ""), str(row.get("outcome") or ""))


def deny_row(outcome: str) -> str:
    """The table row a denial names: ``target:target_deny_A`` is ``A``."""
    return outcome[len(DENY_PREFIX):] or "?"


def day_of(row: dict, zone: tzinfo) -> str:
    return row["_dt"].astimezone(zone).date().isoformat()


def window_days(since: datetime, until: datetime) -> int:
    """Whole days the window covers, at least 1 (a 14-day window is 14)."""
    return max(1, math.ceil((until - since) / timedelta(days=1)))


def daily_counts(rows: Iterable[dict], since: datetime, until: datetime, zone: tzinfo) -> list[tuple[str, int]]:
    """One (date, count) for every calendar day the window touches, days with none included, so an average is over the whole window."""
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


_CHANGED_RE = re.compile(r'"changed":\s*\[([^\]]*)\]')
_OLD_SCAN_RE = re.compile(r'"old_scan":\s*(null|"[^"]*")')
_EVENT_RE = re.compile(r'"event":\s*"([^"]*)"')
_CAND_RE = re.compile(r'"candidate_command":\s*"((?:[^"\\]|\\.)*)')


def parse_oracle(detail: Any) -> dict:
    """The oracle line's JSON as the guard logged it: event, changed, candidate_command, old_scan. A reason cut at the writer's
    300 characters is not valid JSON: the fields that are whole are read by pattern and the result says ``truncated``."""
    text = detail if isinstance(detail, str) else ""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {"event": data.get("event"), "changed": list(data.get("changed") or []),
                    "candidate_command": data.get("candidate_command") or "", "old_scan": data.get("old_scan"), "truncated": False}
    except ValueError:
        pass
    event, changed, old, cand = _EVENT_RE.search(text), _CHANGED_RE.search(text), _OLD_SCAN_RE.search(text), _CAND_RE.search(text)
    return {
        "event": event.group(1) if event else None,
        "changed": re.findall(r'"([^"]*)"', changed.group(1)) if changed else [],
        "candidate_command": cand.group(1) if cand else "",
        "old_scan": (None if old.group(1) == "null" else old.group(1).strip('"')) if old else None,
        "truncated": True,
    }


def local_oracle_rows(lines: Iterable[str]) -> list[dict]:
    """Rows shaped like routing rows from the local ``oracle.log`` (the account's ``.config/nexus/git-oracle/oracle.log``). The
    SubagentStop comparison writes there and not to the routing log, so these lines are the stop-time half; each carries its
    own ``mode`` and only ``target`` ones are kept. A guard call writes its candidate to both the log and the routing table, so
    only the stop-time lines (``seen_by`` is ``(subagent stop)``) are taken, or every candidate would count twice."""
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("mode") != MODE or rec.get("seen_by") != STOP_COMMAND:
            continue
        detail = {k: rec.get(k) for k in ("event", "changed", "candidate_command", "old_scan")}
        out.append({"ts": rec.get("ts"), "rule": RULE, "outcome": ORACLE_CANDIDATE, "session_id": rec.get("session") or "",
                    "command_fragment": rec.get("seen_by") or "", "escape_reason": json.dumps(detail), "source": "oracle.log"})
    return out


def build_report(rows: Iterable[dict], since: datetime, until: datetime, *, seed: int | None = None,
                 sample_size: int = DEFAULT_SAMPLE, zone: tzinfo = timezone.utc) -> dict:
    """Everything the Done-when needs, from rows already read. Pure: no engine, no clock."""
    windowed = in_window(rows, since, until)
    tgt = target_rows(windowed)
    deny = denials(windowed)
    per_day = daily_counts(deny, since, until, zone)
    n_days = window_days(since, until)
    first = min((r["_dt"] for r in tgt), default=None)
    days_with = sorted({day_of(r, zone) for r in tgt})
    on_target_days = n_days if first is None or first <= since else max(1, math.ceil((until - first) / timedelta(days=1)))
    report: dict[str, Any] = {
        "since": since, "until": until, "tz": str(zone), "window_days": n_days, "rows_in_window": len(windowed),
        "target_rows": len(tgt), "days_with_target_lines": days_with, "first_target_line": first,
        "days_on_target": on_target_days if first is not None else 0,
        "denials": len(deny), "per_day": per_day, "average_per_day": len(deny) / n_days, "bar": BAR_PER_DAY,
        "average_since_first_target_line": (len(deny) / on_target_days) if first is not None else None,
        "by_row": dict(sorted(Counter(deny_row(r["outcome"]) for r in deny).items())),
        "oracle": [{**parse_oracle(r.get("escape_reason")), "ts": r["_dt"], "session": r.get("session_id") or "",
                    "command": r.get("command_fragment") or "", "source": r.get("source", "routing_events")} for r in oracle_lines(windowed)],
        "oracle_skips": len(oracle_skips(windowed)), "seed": seed, "sample_size": sample_size, "sample": None,
    }
    if seed is not None:
        report["sample"] = [{"ts": r["_dt"], "session": r.get("session_id") or "", "row": deny_row(r["outcome"]),
                             "command": r.get("command_fragment") or "", "reason": r.get("escape_reason") or ""}
                            for r in sample(deny, seed, sample_size)]
    return report


def _fmt(dt: datetime, zone: tzinfo) -> str:
    return dt.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def render(rep: dict) -> str:
    zone = ZoneInfo(rep["tz"]) if rep["tz"] != "UTC" else timezone.utc
    out = [f"RDR-260 Phase 2 soak, mode `{MODE}` only (rule {RULE})",
           f"window: {_fmt(rep['since'], zone)} to {_fmt(rep['until'], zone)}  ({rep['window_days']} days, days bucketed in {rep['tz']})",
           f"rows read in window: {rep['rows_in_window']}, of which target-mode lines of this rule: {rep['target_rows']}"]
    first = rep["first_target_line"]
    out.append(f"days with a target-mode line: {len(rep['days_with_target_lines'])} of {rep['window_days']}; first target-mode line: "
               + (_fmt(first, zone) if first else "none"))
    if first is None:
        out.append("WARNING: no target-mode line in the window; nothing here says the guard ran under target (telemetry off, the flip not "
                   "made, or the window precedes it).")
    elif rep["days_on_target"] < rep["window_days"]:
        out.append(f"WARNING: only {rep['days_on_target']} of the {rep['window_days']} days follow the first target-mode line; "
                   "the 14 days are not complete.")
    out += ["", f"== guard denials under target: {rep['denials']} (by row: {rep['by_row'] or 'none'}) =="]
    out += [f"  {day}  {n}" for day, n in rep["per_day"]]
    avg = rep["average_per_day"]
    out.append(f"average over the window: {avg:.2f} a day against the bar of < {rep['bar']:g}: " + ("NO DATA (no target-mode line in the window)" if first is None else "MEETS the bar" if avg < rep["bar"] else "FAILS the bar"))
    if rep["average_since_first_target_line"] is not None:
        out.append(f"average over the {rep['days_on_target']} days since the first target-mode line: {rep['average_since_first_target_line']:.2f} a day")
    out += ["", f"== oracle lines under target: {len(rep['oracle'])} (skipped for lack of time: {rep['oracle_skips']}) =="]
    for i, o in enumerate(rep["oracle"], 1):
        out.append(f"[{i}] {_fmt(o['ts'], zone)}  session {o['session'] or '-'}  source {o['source']}"
                   + ("  (truncated)" if o["truncated"] else ""))
        out.append(f"    event: {o['event']}  changed: {', '.join(o['changed']) or '-'}  old scan: {o['old_scan']}")
        out.append(f"    seen by: {o['command']}")
        out.append(f"    candidate: {o['candidate_command']}")
    out.append("")
    if rep["seed"] is None:
        out.append("== denial sample: not drawn; pass --seed N (record N on the bead) ==")
    else:
        out.append(f"== denial sample: {len(rep['sample'])} of {rep['denials']} (seed {rep['seed']}, size {rep['sample_size']}) ==")
        for i, s in enumerate(rep["sample"], 1):
            out.append(f"[{i}] {_fmt(s['ts'], zone)}  session {s['session'] or '-'}  row {s['row']}")
            out.append(f"    command: {s['command']}")
            out.append(f"    reason: {s['reason']}")
    return "\n".join(out)


def fetch_rows(since: datetime, limit: int | None = None) -> list[dict]:
    """The routing_events rows at or after *since*, newest first. The endpoint takes ``since`` and ``limit`` and no offset, so a page
    that comes back full is asked again with twice the limit until it is not (or the cap is reached, which raises: a window cut short
    would undercount)."""
    from nexus.db.t2.http_telemetry_store import HttpTelemetryStore  # noqa: PLC0415 -- the engine client, only needed when reading live

    store = HttpTelemetryStore()
    try:
        size = limit or FETCH_START
        while True:
            rows = store.list_routing_events(since=since.isoformat(), limit=size)
            if len(rows) < size or limit:
                return rows
            if size >= FETCH_CAP:
                raise RuntimeError(f"routing_events has at least {len(rows)} rows since {since.isoformat()}; the read cap is {FETCH_CAP}")
            size *= 2
    finally:
        store.close()


def _bound(text: str | None, default: datetime, zone: tzinfo) -> datetime:
    if not text:
        return default
    dt = datetime.fromisoformat(text.strip())
    return (dt if dt.tzinfo else dt.replace(tzinfo=zone)).astimezone(timezone.utc)


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", help="window start, ISO date or datetime (default: 14 days before --until)")
    ap.add_argument("--until", help="window end, exclusive (default: now)")
    ap.add_argument("--seed", type=int, help="seed for the denial sample; required to draw one, and printed in the output")
    ap.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE)
    ap.add_argument("--tz", default="UTC", help="zone for day buckets and printed times (default UTC; e.g. America/Los_Angeles)")
    ap.add_argument("--limit", type=int, help="fixed page size for the engine read (default: grow until the window fits)")
    ap.add_argument("--rows-json", help="read routing_events rows from this JSON list instead of the engine")
    ap.add_argument("--oracle-log", help="also read target-mode lines from this local oracle.log (the SubagentStop comparison writes only there)")
    args = ap.parse_args(argv)
    zone: tzinfo = timezone.utc if args.tz == "UTC" else ZoneInfo(args.tz)
    try:
        until = _bound(args.until, now or datetime.now(timezone.utc), zone)
        since = _bound(args.since, until - timedelta(days=DEFAULT_DAYS), zone)
    except ValueError as exc:
        print(f"bad window: {exc}", file=sys.stderr)  # noqa: T201 -- the report is the output
        return 2
    if since >= until:
        print("bad window: --since is not before --until", file=sys.stderr)  # noqa: T201 -- the report is the output
        return 2
    try:
        if args.rows_json:
            with open(args.rows_json, encoding="utf-8") as handle:
                rows = json.load(handle)
        else:
            rows = fetch_rows(since, args.limit)
        if args.oracle_log:
            with open(args.oracle_log, encoding="utf-8") as handle:
                rows = list(rows) + local_oracle_rows(handle)
    except Exception as exc:  # noqa: BLE001 -- a read that failed must say so, never print a zero
        print(f"UNAVAILABLE: could not read the routing log: {exc}", file=sys.stderr)  # noqa: T201 -- the report is the output
        return 1
    print(render(build_report(rows, since, until, seed=args.seed, sample_size=args.sample_size, zone=zone)))  # noqa: T201 -- the report is the output
    return 0


if __name__ == "__main__":
    sys.exit(main())
