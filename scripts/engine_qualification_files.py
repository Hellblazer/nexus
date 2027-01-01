# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification_evidence.py
# class: U
"""What each qualification evidence file has to say (RDR-272).

The file names, markers and formats are those of the v1.0.4 linux-arm64 harness (its ``report.py`` and
``build_manifest.py``). A harness that renames a file or a marker has to change them here, or the check
refuses. The pass conditions the other layouts share are in ``engine_qualification_claims``.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import lzma
import re
import tarfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import engine_qualification_claims as claims
from engine_qualification import _unique, require
from engine_qualification_claims import (
    BACKEND_RSS_MIB,
    ENGINE_RSS_MIB,
    LATENCY_MS,
    RECALL,
    SYSTEM_LIBRARIES,
    refuse_unknown,
)

__all__ = ["BACKEND_RSS_MIB", "ENGINE_RSS_MIB", "LATENCY_MS", "RECALL", "SYSTEM_LIBRARIES", "refuse_unknown"]

# What unreadable or misshapen input raises; each is a refusal, not a traceback.
MALFORMED = (AttributeError, EOFError, IndexError, KeyError, TypeError, ValueError, OSError, csv.Error,
             tarfile.TarError, lzma.LZMAError)
# A line of the index census the harness prints: method|count|all-valid.
CENSUS = r"^(?:btree|gin|hnsw|brin|gist|hash|spgist)\|\d+\|"
# An executable mapping in /proc/PID/maps: any permissions with x.
MAPPING = re.compile(r"^[0-9a-f]+-[0-9a-f]+ +[r-][w-]x[ps] +\S+ +\S+ +\d+ +(\S.*)$", re.M)
FAILURE = re.compile(r"\bFAIL(?:ED)?\b|^Traceback \(most recent call last\)", re.M)
# Bundle modules a published listing may name that the row does not record: pgaudit is preloaded container-wide
# (EXTRA_PRELOAD) and plpgsql is PostgreSQL's own language, recorded only by inventories after v1.0.4.
UNRECORDED = frozenset({"pgaudit", "plpgsql"})

# The pg_background half of the upgrade trial: the worker answers 42 on the upgraded cluster. Every platform
# proves it; the AUDIT line of the linux marker set needs pgaudit, which no released bundle ships.
UPGRADED_WORKER = (r"^42$", r"^\*Clusters are compatible\*$")
# A line of cases.log: stage, cohort, queries, percentiles, recall, VmHWM in KiB.
CASE_LINE = re.compile(r"(\w+) (-?\d+) (\d+) \[([^\]]*)\] (\S+) (\d+)")

INDEX_PROOF = (r"^\d+\|[0-9a-f]{32}$", r"Bitmap Index Scan on migrated_text", r"Index Scan using migrated_vec")
EXPLAIN = (r"Index Scan using arm_probe", r"^Execution Time: ")

# File name -> regexes that must each match a line of it. ``^...$`` asks for the whole line.
MARKERS: dict[str, tuple[str, ...]] = {
    "database.log": (r"^nexus\|C\|C\|UTF8\|", r"^on$"),
    "recovery.log": INDEX_PROOF,
    "backup.log": (r"^backup successfully verified$",),
    "databases.txt": (r"^nexus\|t\|", r"^postgres\|t\|", r"^template1\|t\|"),
    "audit-move.log": (r"AUDIT:.*signedcheck", *UPGRADED_WORKER),
    "modules.log": (r"^pg_background\|2\.0$", r"^pg_trgm\|1\.6$"),
    "align.log": (r"^\d+\|signed_audit_check1\|42\|1$", r"^\d+\|signed_audit_check2\|42\|1$",
                  r"AUDIT:.*'signed_audit_check1'", r"AUDIT:.*'signed_audit_check2'"),
    "indexes.log": INDEX_PROOF,
    "worker.log": (r"^fixed cookie replay PASS$", r"^fixed missing replay PASS$", r"^service automatic retry PASS$"),
    "exit.log": (r"^exactly-once\|4$", r"^service CALLs before old worker exit=1$"),
    "late.log": (r"57014", r"^finalize PASS$", r"^replay PASS$"),
    "pause.log": (r"overlap returned success while paused and worker still blocked", r"57014", r"^replay PASS$"),
    "success.log": (r"is paused",),
    "sibling.log": (r"^fixed cookie replay PASS$", r"^fixed missing replay PASS$"),
    "busy.log": (r"PgSleep", r"^archive deferred PASS$", r"^archive resumed PASS$"),
    "archive.log": (r"^archive deferred PASS$", r"^archive resumed PASS$"),
    "finish.log": (r"^incomplete recovery stopped PASS$", r"investigate before resuming", r"^2\|t$"),
    "unknown.log": (r"^100 worker PID matches$", r"^unknown blocked before call$", r"^unknown resumed four rows$"),
    "contracts.log": (r"^tenant PASS$", r"^registry PASS$", r"^trigger PASS$", r"^scope PASS$",
                      r"dangling insert 23503"),
    "pool.log": (r"^first read PASS$", r"^first write PASS$", r"^first health PASS$", r"^first version PASS$",
                 r"^one visible write PASS$"),
    "supplement.log": (r"^reconnect-PASS$", *(
        rf"^{mode} {case} 12 1(?:\.0)?$" for mode in ("inherited", "strict_order", "relaxed_order", "off")
        for case in ("sparse", "filtered", "threshold", "empty"))),
    "dangling.log": (r"^dangling FK rollback and successful control PASS$",),
    "grace.log": (r"^grace and quarantine PASS$", r"^binary copy and locale PASS$"),
    "cases.log": (r"^exact PASS$",),
    "initial.explain": EXPLAIN,
    "changed.explain": EXPLAIN,
    "rebuilt.explain": EXPLAIN,
    "plans.txt": (r"Execution Time: ",),
}

# File name -> (how a drill's result line starts, what every such line has to read).
RESULTS: dict[str, tuple[tuple[str, str], ...]] = {
    "worker.log": (("automatic=", r"automatic=done seen=1"),),
    "exit.log": (("first status ", r"first status 1\|0\|0"), ("before|", r"before\|0\|0\|t"),
                 ("after|", r"after\|4\|4\|t"), ("exactly-once|", r"exactly-once\|4"),
                 ("service CALLs before old worker exit=", r"service CALLs before old worker exit=1")),
    "sibling.log": (("matched ", r"matched \d+ 5 boundaries 4 completed 4 rows"),),
    # one row per pg_database row, each the service database's own settings
    "database.log": (("nexus|", r"nexus\|C\|C\|UTF8\|c\|"),),
}

# The predeclared pass line of the search matrix (predeclared.json), and the arms the harness judges by it.
PLAIN_ARMS = ("default", "off", "churned")
ACTIVATION_ARMS = ("upgraded_default", "upgraded_off", "written_default", "written_off", "reindexed")
SUMMARY_ARMS = (*PLAIN_ARMS, "forced", *ACTIVATION_ARMS, "upgraded_forced", "written_forced")
FORCED_ARMS = ("forced", "upgraded_forced", "written_forced")  # recall, counts and index use only


@dataclass(frozen=True)
class Row:
    """What one platform and pair recorded, for the files to agree with."""

    label: str
    version: str  # 17.12
    vector: str
    engine: str  # sha256:...
    release: str  # 1.0.4
    loaded: dict[str, str]
    predeclared: frozenset[str]
    arch: str
    examined_nothing: list[str] = field(default_factory=list)

    @property
    def directory(self) -> str:
        return f"{self.version.split('.')[0]}-{self.vector}"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inside(root: Path, relative: str, what: str) -> Path:
    path = (root / relative).resolve()
    require(path.is_relative_to(root.resolve()), f"{relative} leaves {what}")
    return path


def digest_list(listing: Path) -> dict[str, str]:
    """A ``sha256sum`` list as path -> digest; a bad or repeated line refuses."""
    listed: dict[str, str] = {}
    for line in listing.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        require(match is not None and match[2] not in listed, f"bad or repeated evidence list line: {line[:120]}")
        listed[match[2]] = match[1]
    return listed


def verify_listed(root: Path, name: str, digest: str) -> None:
    path = inside(root, name, "the evidence root")
    require(path.is_file(), f"listed file is missing: {name}")
    require(sha(path) == digest, f"digest mismatch: {name}")


def archive_members(path: Path, wanted: dict[str, str]) -> dict[str, str]:
    """Digests of the named members of a released PostgreSQL archive, keyed by ``wanted``'s values."""
    found = {}
    with tarfile.open(path, "r:xz") as archive:
        for member in archive:
            if name := wanted.get(member.name.removeprefix("./")):
                found[name] = "sha256:" + hashlib.sha256(archive.extractfile(member).read()).hexdigest()
    return found


def clean(where: str, text: str) -> None:
    require(not FAILURE.search(text), f"{where} reports a failure")


def has_line(where: str, text: str, pattern: str, what: str) -> None:
    require(re.search(pattern, text, re.M) is not None, f"{where} lacks {what}")


def _mapped(where: str, text: str, row: Row, run: str) -> set[str]:
    """Check every executable mapping; return the module names mapped from the run's own bundle."""
    # A whole /proc/PID/maps always maps the C library; a listing without it was filtered by name.
    return claims.mapped_modules(where, MAPPING.findall(text), _bundle(row, run), claims.linux_rules(),
                                 set(row.loaded) | UNRECORDED, row.examined_nothing)


def _bundle(row: Row, run: str) -> str:
    return f"/tmp/work/{run}/{row.directory}/bundle/"


def _mapping_line(line: str) -> tuple[str, None] | None:
    found = MAPPING.match(line)
    return (found[1], None) if found else None


def _loaded(where: str, text: str, row: Row, run: str = "") -> None:
    claims.loaded_digests(where, json.loads(text, object_pairs_hook=_unique), row.loaded)


def _modules_log(where: str, text: str, row: Row, run: str) -> None:
    claims.all_mapped(where, _mapped(where, text, row, run), row.loaded)
    has_line(where, text, rf"\|PostgreSQL {re.escape(row.version)} ", f"version {row.version}")
    has_line(where, text, rf"^vector\|{re.escape(row.vector)}$", f"vector {row.vector}")
    if row.version.startswith("19."):
        has_line(where, text, r"^gin_index_check passed$", "gin_index_check passed")
    _loaded(where, [line for line in text.splitlines() if line.strip()][-1], row)


def _align_log(where: str, text: str, row: Row, run: str) -> None:
    seen = _mapped(where, text, row, run)
    require({"pgaudit", "pg_background"} <= seen, f"{where} lacks the pgaudit and pg_background mappings")
    claims.worker_in_each_backend(where, claims.sessions(text, _mapping_line),
                                  _bundle(row, run) + claims.linux_rules().module("pg_background"))
    digest = row.loaded["pg_background"].removeprefix("sha256:")
    require(f"{digest}  bundle/lib/postgresql/pg_background.so" in text.splitlines(),
            f"{where} lacks the recorded pg_background digest")


def _census(where: str, text: str) -> None:
    require(not re.search(CENSUS + r"f$", text, re.M), f"{where} reports an invalid index")


def _recovery_log(where: str, text: str, row: Row, run: str) -> None:
    _census(where, text)
    has_line(where, text, rf"^\d+\|{re.escape(row.vector)}$", f"vector {row.vector}")


def _indexes_log(where: str, text: str, row: Row, run: str) -> None:
    _census(where, text)
    claims.census(where, re.findall(r"^(\w+)\|\d+\|t$", text, re.M))


def _database_log(where: str, text: str, row: Row, run: str) -> None:
    require("off" not in text.splitlines(), f"{where} reports a setting off")


def _sibling_log(where: str, text: str, row: Row, run: str) -> None:
    claims.sibling_replays(where, text)


def _late(where: str, text: str, row: Row, run: str) -> None:
    seen = [line.split("|")[1:] for line in text.splitlines() if line.startswith("late-commit|")]
    claims.late_rows(where, [claims.LateRow({"t": True, "f": False}.get(cells[0]), tuple(cells[1:]))
                             for cells in seen])


def _engine(where: str, text: str, row: Row, run: str) -> None:
    found = re.fullmatch(r"([0-9a-f]{64})  /proc/\d+/exe\n?", text)
    claims.booted_engine(where, f"sha256:{found[1]}" if found else None, row.engine, "is not the row's engine")


def _version(where: str, text: str, row: Row, run: str) -> None:
    claims.booted_release(where, json.loads(text)["release_version"], row.release)


def csv_indexes(text: str) -> list[dict[str, str]]:
    return [line for line in csv.DictReader(io.StringIO(text)) if line.get("kind") == "i"]


def _csv(where: str, text: str, row: Row, run: str) -> None:
    claims.indexes_sound(where, [claims.Index(i["database"], i.get("method", ""),
                                              i["indisvalid"] == "t" and i["indisready"] == "t",
                                              "bpchar" in i["operators"])
                                 for i in csv_indexes(text)], Path(where).stem)


def _cases(where: str, text: str, row: Row, run: str) -> None:
    for stage in ("initial", "changed", "rebuilt"):
        lines = [CASE_LINE.fullmatch(line) for line in text.splitlines() if line.startswith(stage + " ")]
        require([line and line[2] for line in lines] == ["-1", "2", "99"], f"{where} lacks the three {stage} cases")
        require(all(line[5] == "1.0" for line in lines), f"{where} has {stage} recall below 1")
        claims.recall_over_queries(f"{where} {stage}", {line[2]: claims.Recall(int(line[3]), float(line[5]))
                                                        for line in lines}, [line[2] for line in lines])
        for line in lines:
            where_case = f"{where} {stage} cohort {line[2]}"
            claims.latency_budget(where_case, [float(value) for value in line[4].split(",")])
            claims.backend_peak(where_case, int(line[6]) * 1024, "VmHWM", row.arch)


def _timings(where: str, text: str, row: Row, run: str) -> None:
    samples = [line.split(" ", 5) for line in text.splitlines()]
    cohorts = ("-1", "2", "99")
    require(sorted((s[0], s[1]) for s in samples)
            == sorted((str(q), c) for q in range(1, claims.QUERIES + 1) for c in cohorts)
            and all(float(s[3]) == 1 for s in samples), f"{where}: a timing sample is missing or below recall 1")
    for sample in samples:
        claims.backend_peak(f"{where}: a timing sample", int(sample[4]) * 1024, "VmHWM", row.arch)
    for cohort in cohorts:
        claims.search_latency(f"{where}: a timing sample of cohort {cohort}",
                              [float(s[2]) for s in samples if s[1] == cohort])


def _http(where: str, text: str, row: Row, run: str) -> None:
    result = json.loads(text)
    require(result["requests"] == 60 and result["recall"] == 1 and result["timeout"] == 0
            and len(result["ordered"]) == 64, f"{where}: http run is incomplete or lost recall")
    require(result["engine_rss_MiB"] < ENGINE_RSS_MIB, f"{where}: http run is over the predeclared budget")
    if claims.full_set(row.release, row.arch):
        claims.engine_peak_source(where, result.get("engine_rss_source"), row.arch)
    claims.latency_budget(f"{where}:", result["ms"], "http run is over the predeclared budget")


def _cohort(where: str, text: str, row: Row, run: str) -> None:
    runs = [json.loads(line) for line in text.splitlines()]
    require(len(runs) == 10 and len({(r["tenant"], r["scope"]) for r in runs}) == 10
            and all(len(r["times"]) == 12 for r in runs), f"{where}: cohort run is incomplete")


def matrix_summary(cell: dict) -> dict:
    """The summary ``build_manifest.py`` wrote into the manifest from a cell."""
    out: dict = {"completed": cell["completed"], "failures": cell["failures"],
                 "engine_sha256": cell["boots"]["load"]["engine_sha256"]}
    for arm in (a for a in SUMMARY_ARMS if a in cell):
        scopes = cell[arm]["scopes"]
        out[arm] = {"min_recall_mean": min(s["recall_mean"] for s in scopes.values()),
                    "max_p50_ms": max(s["ms"]["p50"] for s in scopes.values()),
                    "max_p95_ms": max(s["ms"]["p95"] for s in scopes.values()),
                    "max_p99_ms": max(s["ms"]["p99"] for s in scopes.values()),
                    "unfiltered_hnsw_scans": {n: s["hnsw_scan_total"] for n, s in scopes.items() if s["unfiltered"]},
                    "scopes_without_hnsw_scan": sorted(n for n, s in scopes.items() if not s["hnsw_scan_total"])}
    out["oracle_hnsw_scans"] = cell["oracle"]["hnsw_scan_total"]
    out["oracle_sql_mismatch_queries"] = sum(cell["oracle"]["sql_set_mismatch_queries"].values())
    return out


def check_cell(where: str, cell: dict, engine: str, predeclared: frozenset[str], *, judged: bool,
               arch: str, release: str) -> None:
    """A search matrix cell: finished clean on this engine (the digest of the executable that ran) and, when
    ``judged``, inside its predeclared line. A mac or windows cell names the sources of its memory peaks; the
    linux harness reads ``VmHWM``."""
    require(cell["completed"] is True and cell["failures"] == [], f"{where} did not complete cleanly")
    boots = cell["boots"].values()
    require(bool(boots) and all(b["engine_sha256"] == engine and b["live_sha256"] == engine for b in boots),
            f"{where} ran a different engine")
    if not judged:
        return
    require(cell["predeclared_sha256"].removeprefix("sha256:") in predeclared,
            f"{where} names no predeclared line in the evidence list")
    for arm in ACTIVATION_ARMS if "upgraded_default" in cell else PLAIN_ARMS:
        result = cell[arm]
        require(result["engine_rss_MiB"] < ENGINE_RSS_MIB, f"{where} {arm} is over the memory budget")
        source = claims.PEAK_SOURCE[arch] if arch.startswith("linux-") else result.get("backend_peak_source")
        claims.backend_peak(f"{where} {arm}", int(result["backend_peak_rss_MiB"] * 1024**2), source, arch)
        if not arch.startswith("linux-"):  # linux's matrix harness records no source
            claims.engine_peak_source(f"{where} {arm}", result.get("engine_rss_source"), arch)
        if claims.full_set(release, arch):
            claims.same_scopes(f"{where} {arm}", result["scopes"])
        for name, s in result["scopes"].items():
            require(s["recall_mean"] >= RECALL and s["count_mismatches"] == 0 and s["timeouts"] == 0
                    and all(s["ms"][p] < bound for p, bound in zip(("p50", "p95", "p99"), LATENCY_MS))
                    and (s["hnsw_scan_total"] > 0 or not s["unfiltered"]),
                    f"{where} {arm}/{name} is outside its predeclared budget")
    claims.forced_arms(where, cell)
    for arm in (a for a in FORCED_ARMS if a in cell):
        if claims.full_set(release, arch):
            claims.same_scopes(f"{where} {arm}", cell[arm]["scopes"])
        for name, s in cell[arm]["scopes"].items():
            require(s["recall_mean"] >= RECALL and s["count_mismatches"] == 0 and s["hnsw_scan_total"] > 0,
                    f"{where} {arm}/{name} is outside its predeclared budget")


def _cell(where: str, text: str, row: Row, run: str) -> None:
    cell = json.loads(text)
    require(cell["pair"] == f"{row.version}/{row.vector}", f"{where} is for another pair")
    check_cell(where, cell, row.engine, row.predeclared, judged=True, arch=row.arch, release=row.release)


CHECKS: dict[str, Callable[[str, str, Row, str], None]] = {
    "database.log": _database_log,
    "sibling.log": _sibling_log,
    "loaded.json": _loaded,
    "modules.log": _modules_log,
    "align.log": _align_log,
    "recovery.log": _recovery_log,
    "indexes.log": _indexes_log,
    "late.log": _late,
    "pause.log": _late,
    "engine.loaded": _engine,
    "version.json": _version,
    "nexus.csv": _csv,
    "postgres.csv": _csv,
    "template1.csv": _csv,
    "cases.log": _cases,
    "initial.timings": _timings,
    "changed.timings": _timings,
    "rebuilt.timings": _timings,
    "http.log": _http,
    "cohort.log": _cohort,
    "cell.json": _cell,
}


def check_file(name: str, where: str, text: str, row: Row, run: str) -> None:
    """``name``'s verdict: no failure line, its pass markers, and its own content rule."""
    if not name.endswith(".csv"):  # index definitions are SQL, not results
        clean(where, text)
    for marker in MARKERS.get(name, ()):
        require(re.search(marker, text, re.M) is not None, f"{where} lacks its pass marker {marker!r}")
    claims.result_lines(where, text, RESULTS.get(name, ()))
    if extra := CHECKS.get(name):
        extra(where, text, row, run)
