#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-270 Step 3b: project the measured PCI build seconds and bytes onto the 2026-11-20 production collection sizes.

Reads results.jsonl (pci_build.py) and the two sizing CSVs in rdr229_p32/prod_sizes (sizing_03_collections.csv, sizing_02_leaf_rows.csv;
sizing_05_hnsw.csv for the PCIs that existed). Seconds per collection come from the engine builds' median seconds at each measured size,
interpolated linearly in log-log between sizes and extrapolated past the largest with the last segment's slope. Bytes per row is the median
of the measured sizes of at least 10,000 rows, per dim. Production's leaves are 1024-d (voyage-code-3, voyage-context-3); the 1024-d
measurement drives the projection and the 768-d one is printed beside it.

usage: project.py --results pci-results/results.jsonl [--prod <prod_sizes dir>] [--dim 1024]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

DEFAULT_PROD = Path("/Users/hal.hildebrand/git/nexus-wt/wren-p32/scripts/bench/rdr229_p32/prod_sizes")


def curve(results: list[dict], dim: int, mwm: str | None = None) -> tuple[list[tuple[int, float]], float]:
    """(rows, median build_s) points and the median bytes/row. With mwm, the points of 10,000 rows and up are the direct CIC builds at that
    maintenance_work_mem (the memory sweep); the 1,000-row point is always the engine's."""
    by: dict[int, list[float]] = {}
    byt: dict[int, list[float]] = {}
    for r in results:
        if r["dim"] != dim:
            continue
        if r["kind"] == "engine" and (mwm is None or r["rows"] < 10_000):
            by.setdefault(r["rows"], []).append(r["build_s"])
            byt.setdefault(r["rows"], []).append(r["bytes_per_row"])
        elif mwm is not None and r["kind"] == "direct" and r["variant"] == f"cic_parallel_mwm{mwm}":
            by.setdefault(r["rows"], []).append(r["build_s"])
            byt.setdefault(r["rows"], []).append(r["bytes_per_row"])
    pts = sorted((n, statistics.median(v)) for n, v in by.items())
    big = [statistics.median(v) for n, v in byt.items() if n >= 10_000]
    return pts, statistics.median(big) if big else statistics.median(x for v in byt.values() for x in v)


def seconds(pts: list[tuple[int, float]], n: int) -> float:
    if n <= 0:
        return 0.0
    if len(pts) == 1:
        return pts[0][1] * n / pts[0][0]
    if n <= pts[0][0]:
        return pts[0][1]   # a build below the smallest measured size costs that size's seconds (the parallel start-up is most of it)
    if n >= pts[-1][0]:
        (n0, s0), (n1, s1) = pts[-2], pts[-1]
    else:
        i = next(i for i in range(len(pts) - 1) if pts[i][0] <= n <= pts[i + 1][0])
        (n0, s0), (n1, s1) = pts[i], pts[i + 1]
    slope = (math.log(s1) - math.log(s0)) / (math.log(n1) - math.log(n0))
    return math.exp(math.log(s0) + slope * (math.log(n) - math.log(n0)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--prod", type=Path, default=DEFAULT_PROD)
    ap.add_argument("--dim", type=int, default=1024)
    ap.add_argument("--mwm", default=None, help="use the memory sweep's direct builds at this maintenance_work_mem (MB) for 10k rows and up")
    a = ap.parse_args()
    results = [json.loads(x) for x in a.results.read_text().splitlines() if x.strip()]
    pts, bpr = curve(results, a.dim, a.mwm)
    print(f"dim {a.dim}: measured medians (rows, build_s) = {pts}; bytes/row (sizes >= 10k) = {bpr:.0f}")

    leaf_of = {}
    for r in csv.DictReader(open(a.prod / "sizing_02_leaf_rows.csv")):
        leaf_of[r["leaf"]] = (r["tenant_id"], r["embedding_model"])
    have = set()
    for r in csv.DictReader(open(a.prod / "sizing_05_hnsw.csv")):
        if r["index_name"].startswith("pci_") and r["is_valid"] == "t" and r["leaf"] in leaf_of:
            have.add((*leaf_of[r["leaf"]], r["collection"]))
    print(f"PCIs present in sizing_05_hnsw.csv: {len(have)}")
    for h in sorted(have):
        print("  has PCI:", h)

    colls = []
    for r in csv.DictReader(open(a.prod / "sizing_03_collections.csv")):
        if r["root"] == "chunks" and int(r["exact_rows"]) > 0:
            colls.append((r["tenant_id"], r["embedding_model"], r["collection"], int(r["exact_rows"]), r["lifecycle_state"]))
    print(f"chunk collections with rows: {len(colls)} (live {sum(1 for c in colls if c[4] == 'live')})")

    def line(label: str, sel: list) -> None:
        secs = sum(seconds(pts, c[3]) for c in sel)
        rows = sum(c[3] for c in sel)
        print(f"{label}: collections={len(sel)} rows={rows} build_s={secs:.0f} ({secs / 60:.1f} min) bytes={rows * bpr / 1e9:.2f} GB "
              f"(excluding any that already have a PCI: {sum(seconds(pts, c[3]) for c in sel if (c[0], c[1], c[2]) not in have):.0f} s)")

    for floor in (1000, 5000, 10000, 20000):
        line(f"live, rows >= {floor}", [c for c in colls if c[4] == "live" and c[3] >= floor])
    line("every collection with rows (live and quarantine), any size", colls)
    big = max(colls, key=lambda c: c[3])
    print(f"largest collection: {big[:4]}: {seconds(pts, big[3]):.0f} s, {big[3] * bpr / 1e6:.0f} MB")

    print("\nper leaf (tenant, model): collections with rows, rows, largest, and how many are >= each floor (feeds NX_SEARCH_PCI_MAX_PER_LEAF)")
    leaves: dict[tuple, list] = {}
    for c in colls:
        leaves.setdefault((c[0], c[1]), []).append(c)
    for k, cs in sorted(leaves.items(), key=lambda kv: -sum(c[3] for c in kv[1])):
        live = [c for c in cs if c[4] == "live"]
        ge = {f: sum(1 for c in live if c[3] >= f) for f in (1000, 5000, 10000, 20000)}
        print(f"  {k}: n_collections={len(cs)} (live {len(live)}) rows={sum(c[3] for c in cs)} max={max(c[3] for c in cs)} ge={ge} "
              f"all-live build_s={sum(seconds(pts, c[3]) for c in live):.0f}")
    print("\ncollections >= 20000 rows (the default B) without a PCI in sizing_05:")
    for c in sorted(colls, key=lambda c: -c[3]):
        if c[3] >= 20000 and (c[0], c[1], c[2]) not in have:
            print(f"  {c[:4]} {c[4]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
