#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sample the engine's ``GET /v1/tuples/park_stats`` on an interval and summarise the window (RDR-267 Prerequisites).

    uv run python scripts/park_stats_sample.py --out park.jsonl [--interval 10] [--duration 3600]
        [--target-cap W_t] [--r-field NAME] [--max-samples N]

**One engine process.** ``park_stats`` is per engine process (``TupleRepository``): its gauges and counters live in one JVM. The
script assumes the window sees one engine process. Several replicas behind the edge, or a restart mid-window, make the
counters step down or jump, and a rate taken across them is wrong (two alternating replicas projected a rate 140 times too
high). So every summary carries ``warnings`` (below), and when one fires the verdict (``k_avg``, ``r_t``, ``rule_passes``) is
withheld, not computed. Run it against one engine, or read the JSONL and cut the window at each restart.

Read-only: the tuple request is ``GET /v1/tuples/park_stats`` and no other. The client is a plain ``HttpTupleStore()``, so the
endpoint, tenant and credentials resolve as for any ``nx`` command (a credential mint may POST to the auth endpoint; that is
the client's, not this script's). The script reads and prints no credential. An error line carries the exception's text, which
can include the request URL.

Each sample is one JSONL line, flushed as it is written::

    {"ts": "<UTC ISO>", "elapsed_s": 10.0, "raw": <the whole response>}
    {"ts": "<UTC ISO>", "elapsed_s": 20.0, "error": "ReadTimeout: ..."}     (a failed GET; the run goes on)

``raw`` is the response as the engine sent it. ``HttpTupleStore.park_stats()`` would drop ``board_read_park_cap`` and any
field added later, so this script calls the store's ``_get`` and keeps the dict. Sample k is due at ``k * interval`` after the
start; after a slow GET the missed slots are skipped, not sampled back to back.

The run ends after ``--duration`` seconds, after ``--max-samples``, or on Ctrl-C / SIGTERM. The last line is
``{"summary": {...}}`` and the same line goes to stdout:

* ``samples_ok`` / ``samples_error`` / ``samples_total``, ``elapsed_s`` (of the last sample), ``interrupted``,
  ``max_gap_s`` (the longest gap between ok samples).
* ``w``: ``global_in_use`` over the ok samples: ``n``, ``span_s`` (first to last ok sample), ``mean``, ``p95`` (nearest rank),
  ``max``, and ``mean_first_half`` / ``mean_second_half`` (the ok samples split at ``n // 2``). ``at_max_global_fraction``:
  the share of ok samples with ``global_in_use == max_global``. ``max_global``: first and last.
* ``deltas``: the rise of ``refused_global``, ``refused_claimant`` and ``board_read_park_cap`` over the window, reset-aware (a
  fall is read as a restart: the new value counts from zero), with ``delta_resets`` the number of falls of each.
* ``warnings``: any fall of those three counters or of the ``--r-field`` counter, ``max_global`` taking more than one value,
  ``max_per_claimant`` changing, ``--target-cap`` given without ``--r-field``. Empty on one engine process.
* ``unknown_fields``: response keys outside the known set, so a poll counter shows up once the engine has one.
* ``not_measured`` (``edge long-poll refusals``) and ``note`` (W counts blocking ``rd`` and ``in`` parks as well as waits, since
  8ce93db1e2; the client rollout changes that mix): fixed text, in every summary.
* With ``--r-field NAME`` (the poll counter, a cumulative statement count): ``r_field_present`` says whether any ok sample
  carries NAME as a number. If not, nothing else is computed. If so: ``r_rate_per_s``, the counter's rise per second from its
  first to its last sample, with ``r_n`` samples over ``r_span_s`` seconds and ``r_resets`` falls; ``r_w_mean``, the mean W of
  those same samples; and ``k_avg = r_rate_per_s / r_w_mean`` (null when that mean is 0 or the rate cannot be taken).
* With ``--target-cap W_t`` as well: ``r_t = k_avg * W_t`` and ``rule_passes = r_t >= 100`` (statements per second;
  RDR-267 Steps 2-4 go ahead when it holds). Both are null when ``k_avg`` is null.
* When ``warnings`` is not empty or ``r_resets`` is above 0, ``k_avg``, ``r_t`` and ``rule_passes`` are null and
  ``verdict_withheld`` says why.

Only ``--out`` is required. An ``--out`` that already exists is refused: a run never appends to another run's file.
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: The response keys the route is known to carry (``TupleHandler.handleParkStats``). Anything else is listed in the summary.
KNOWN_FIELDS: frozenset[str] = frozenset(
    {
        "max_global",
        "max_per_claimant",
        "global_in_use",
        "refused_global",
        "refused_claimant",
        "board_read_park_cap",
        "per_claimant",
    }
)
#: Counters whose rise over the window the summary reports.
DELTA_FIELDS: tuple[str, ...] = (
    "refused_global",
    "refused_claimant",
    "board_read_park_cap",
)
#: RDR-267: Steps 2-4 go ahead when the projected poll rate at the target cap is at least this many statements a second.
RULE_THRESHOLD_PER_S: int = 100
#: An error sample's text is cut to this many characters.
_ERROR_MAX_CHARS: int = 200

Fetch = Callable[[], dict[str, Any]]


def store_fetch(store: Any) -> Fetch:
    """One ``GET /v1/tuples/park_stats`` through *store*'s own client, the response kept whole."""

    def fetch() -> dict[str, Any]:
        return store._get("/park_stats")  # noqa: SLF001 -- the typed park_stats() drops fields; this keeps the dict

    return fetch


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _error_text(exc: BaseException) -> str:
    message = str(exc)
    text = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return text[:_ERROR_MAX_CHARS]


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def _accumulate(values: list[float]) -> tuple[float, int]:
    """The rise of a cumulative counter over *values* in order, and the falls seen.

    A value below its predecessor is a restart: the counter began again at zero, so the new value is the rise.
    """
    resets = 0
    total = 0.0
    for before, after in zip(values, values[1:]):
        if after >= before:
            total += after - before
        else:
            total += after
            resets += 1
    return total, resets


def _tidy(x: float) -> float:
    return int(x) if x == int(x) else round(x, 6)


def _counter_rate(points: list[tuple[float, float]]) -> tuple[float | None, int]:
    """Rise per second of a cumulative counter over *points* ``(elapsed_s, value)``, and the resets seen."""
    total, resets = _accumulate([v for _, v in points])
    span = points[-1][0] - points[0][0] if len(points) >= 2 else 0.0
    return (total / span if span > 0 else None), resets


def _series(
    samples: list[tuple[float, dict[str, Any]]], name: str
) -> list[tuple[float, float]]:
    """``(elapsed_s, value)`` of *name* over the samples that carry it as a number."""
    return [(t, raw[name]) for t, raw in samples if _is_number(raw.get(name))]


def _fall_warning(name: str, points: list[tuple[float, float]]) -> str | None:
    falls = [(t, a, b) for (_, a), (t, b) in zip(points, points[1:]) if b < a]
    if not falls:
        return None
    t, before, after = falls[0]
    return f"{name} fell {before} -> {after} at {t} s ({len(falls)} fall(s) in all): a restart or several engine processes"


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


#: Fixed text of every summary (the lines the RDR-267 reader must not lose).
NOT_MEASURED: list[str] = ["edge long-poll refusals"]
NOTE: str = (
    "global_in_use counts blocking rd and in parks as well as waits (a blocking ascending rd rides /wait since 8ce93db1e2); "
    "the client rollout changes that mix, so a W measured before it does not carry over to after it"
)


def summarize(
    samples: list[tuple[float, dict[str, Any]]],
    *,
    errors: int,
    interrupted: bool,
    elapsed_s: float,
    target_cap: int | None,
    r_field: str | None,
) -> dict[str, Any]:
    """The summary of one window. *samples* are the ok ones, ``(elapsed_s, raw)`` in order."""
    summary: dict[str, Any] = {
        "samples_ok": len(samples),
        "samples_error": errors,
        "samples_total": len(samples) + errors,
        "elapsed_s": elapsed_s,
        "interrupted": interrupted,
    }
    times = [t for t, _ in samples]
    summary["max_gap_s"] = (
        round(max(b - a for a, b in zip(times, times[1:])), 3)
        if len(times) >= 2
        else None
    )
    raws = [raw for _, raw in samples]
    w_series = _series(samples, "global_in_use")
    w = [v for _, v in w_series]
    w_mean: float | None = None
    if w:
        w_mean = sum(w) / len(w)
        mid = len(w) // 2
        summary["w"] = {
            "n": len(w),
            "span_s": round(w_series[-1][0] - w_series[0][0], 3),
            "mean": round(w_mean, 6),
            "p95": _p95(w),
            "max": max(w),
            "mean_first_half": _mean(w[:mid]),
            "mean_second_half": _mean(w[mid:]),
        }
    else:
        summary["w"] = None
    both = [
        raw["global_in_use"] == raw["max_global"]
        for raw in raws
        if _is_number(raw.get("global_in_use")) and _is_number(raw.get("max_global"))
    ]
    summary["at_max_global_fraction"] = (
        round(sum(both) / len(both), 6) if both else None
    )
    mg = [v for _, v in _series(samples, "max_global")]
    summary["max_global"] = {"first": mg[0], "last": mg[-1]} if mg else None
    warnings: list[str] = []
    if raws:
        deltas: dict[str, Any] = {}
        delta_resets: dict[str, Any] = {}
        for name in DELTA_FIELDS:
            points = _series(samples, name)
            if points:
                total, resets = _accumulate([v for _, v in points])
                deltas[name], delta_resets[name] = _tidy(total), resets
                if (message := _fall_warning(name, points)) is not None:
                    warnings.append(message)
            else:
                deltas[name], delta_resets[name] = None, None
        summary["deltas"], summary["delta_resets"] = deltas, delta_resets
    else:
        summary["deltas"], summary["delta_resets"] = None, None
    r_points = _series(samples, r_field) if r_field is not None else []
    if r_points and (message := _fall_warning(r_field or "", r_points)) is not None:
        warnings.append(message)
    for name in ("max_global", "max_per_claimant"):
        distinct = sorted({v for _, v in _series(samples, name)})
        if len(distinct) > 1:
            verb = "took more than one value" if name == "max_global" else "changed"
            warnings.append(f"{name} {verb}: {distinct}")
    if target_cap is not None and r_field is None:
        warnings.append("--target-cap given without --r-field: no rule computed")
    summary["warnings"] = warnings
    summary["unknown_fields"] = sorted(
        {key for raw in raws for key in raw} - KNOWN_FIELDS
    )
    summary["not_measured"] = list(NOT_MEASURED)
    summary["note"] = NOTE
    if r_field is None:
        return summary
    summary["r_field"] = r_field
    summary["r_field_present"] = bool(r_points)
    if not r_points:
        return summary
    rate, resets = _counter_rate(r_points)
    r_times = {t for t, _ in r_points}
    carrying = [
        raw["global_in_use"]
        for t, raw in samples
        if t in r_times and _is_number(raw.get("global_in_use"))
    ]
    r_w_mean = sum(carrying) / len(carrying) if carrying else None
    summary["r_n"] = len(r_points)
    summary["r_span_s"] = round(r_points[-1][0] - r_points[0][0], 3)
    summary["r_resets"] = resets
    summary["r_rate_per_s"] = None if rate is None else round(rate, 6)
    summary["r_w_mean"] = None if r_w_mean is None else round(r_w_mean, 6)
    withheld = bool(warnings) or resets > 0
    k_avg = rate / r_w_mean if rate is not None and r_w_mean and not withheld else None
    summary["k_avg"] = None if k_avg is None else round(k_avg, 6)
    if target_cap is not None:
        projected = k_avg * target_cap if k_avg is not None else None
        summary["target_cap"] = target_cap
        summary["rule_threshold_per_s"] = RULE_THRESHOLD_PER_S
        summary["r_t"] = None if projected is None else round(projected, 6)
        summary["rule_passes"] = (
            None if projected is None else projected >= RULE_THRESHOLD_PER_S
        )
    if withheld:
        summary["verdict_withheld"] = (
            "the window may span several engine processes: "
            + "; ".join(warnings or [f"{r_field} fell"])
        )
    return summary


def run(
    fetch: Fetch,
    *,
    out: Path,
    interval: float,
    duration: float,
    target_cap: int | None = None,
    r_field: str | None = None,
    max_samples: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Sample until *duration* seconds, *max_samples* or Ctrl-C; write each line to *out*; return the summary.

    Sample k is due at ``k * interval`` after the start, so a slow GET does not push the grid. A GET that raises an
    ``Exception`` is an error line and the run goes on.
    """
    ok: list[tuple[float, dict[str, Any]]] = []
    errors = 0
    last_elapsed = 0.0
    interrupted = False
    start = clock()
    n = 0
    with out.open("x", encoding="utf-8") as fh:

        def emit(obj: dict[str, Any]) -> None:
            fh.write(json.dumps(obj) + "\n")
            fh.flush()

        try:
            while True:
                elapsed = round(clock() - start, 3)
                if n and elapsed >= duration:
                    break
                ts = now().isoformat()
                last_elapsed = elapsed
                try:
                    raw = fetch()
                    if not isinstance(raw, dict):
                        raise TypeError(
                            f"park_stats answered {type(raw).__name__}, not a JSON object"
                        )
                except Exception as exc:  # noqa: BLE001 -- a transient failure is a sample, never the end of the run
                    errors += 1
                    emit({"ts": ts, "elapsed_s": elapsed, "error": _error_text(exc)})
                else:
                    ok.append((elapsed, raw))
                    emit({"ts": ts, "elapsed_s": elapsed, "raw": raw})
                n += 1
                if max_samples is not None and n >= max_samples:
                    break
                # The next grid slot still ahead: after a slow GET the missed slots are skipped, not sampled back to back.
                slot = max(n, math.floor((clock() - start) / interval) + 1)
                if slot * interval >= duration:
                    break
                delay = start + slot * interval - clock()
                if delay > 0:
                    sleep(delay)
        except KeyboardInterrupt:
            interrupted = True
        summary = summarize(
            ok,
            errors=errors,
            interrupted=interrupted,
            elapsed_s=last_elapsed,
            target_cap=target_cap,
            r_field=r_field,
        )
        emit({"summary": summary})
    return summary


def _positive_float(text: str) -> float:
    value = float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be above 0")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--out", type=Path, required=True, help="JSONL file to write (must not exist)"
    )
    ap.add_argument(
        "--interval",
        type=_positive_float,
        default=10.0,
        help="seconds between samples (default 10)",
    )
    ap.add_argument(
        "--duration",
        type=_positive_float,
        default=3600.0,
        help="seconds to sample for (default 3600)",
    )
    ap.add_argument(
        "--target-cap",
        type=int,
        default=None,
        help="W_t, the target park cap, for the RDR-267 rule",
    )
    ap.add_argument(
        "--r-field",
        default=None,
        help="name of the poll counter in the response, once the engine has one",
    )
    ap.add_argument(
        "--max-samples", type=int, default=None, help="stop after this many samples"
    )
    return ap.parse_args(argv)


def _raise_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def main(
    argv: list[str] | None = None,
    *,
    fetch: Fetch | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = parse_args(argv)
    store: Any = None
    if fetch is None:
        from nexus.db.t2.http_tuple_store import HttpTupleStore  # noqa: PLC0415 -- --help and the tests need no client

        try:
            store = HttpTupleStore()
        except Exception as exc:  # noqa: BLE001 -- say what failed and stop
            sys.stderr.write(
                f"error: could not build the tuple client: {_error_text(exc)}\n"
            )
            return 2
        fetch = store_fetch(store)
        signal.signal(signal.SIGTERM, _raise_interrupt)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        summary = run(
            fetch,
            out=args.out,
            interval=args.interval,
            duration=args.duration,
            target_cap=args.target_cap,
            r_field=args.r_field,
            max_samples=args.max_samples,
            clock=clock,
            now=now,
            sleep=sleep,
        )
    except FileExistsError:
        sys.stderr.write(
            f"error: {args.out} already exists; a run does not append to another run's file\n"
        )
        return 2
    finally:
        if store is not None:
            store.close()
    sys.stdout.write(json.dumps({"summary": summary}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
