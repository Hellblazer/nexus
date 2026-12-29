# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification_evidence.py
# class: U
"""What each qualification evidence file has to say (RDR-272).

The file names, markers and formats are those of the v1.0.4 linux-arm64 harness (its ``report.py`` and
``build_manifest.py``). A harness that renames a file or a marker has to change them here, or the check
refuses.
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

from engine_qualification import _unique, require

# What unreadable or misshapen input raises; each is a refusal, not a traceback.
MALFORMED = (AttributeError, EOFError, IndexError, KeyError, TypeError, ValueError, OSError, csv.Error,
             tarfile.TarError, lzma.LZMAError)
# A line of the index census the harness prints: method|count|all-valid.
CENSUS = r"^(?:btree|gin|hnsw|brin|gist|hash|spgist)\|\d+\|"
# An executable mapping in /proc/PID/maps: any permissions with x.
MAPPING = re.compile(r"^[0-9a-f]+-[0-9a-f]+ +[r-][w-]x[ps] +\S+ +\S+ +\d+ +(\S.*)$", re.M)
FAILURE = re.compile(r"\bFAIL(?:ED)?\b|^Traceback \(most recent call last\)", re.M)
LATE = ("t|0|0|0|0", "t|3|3|3|3", "t|4|4|4|4", "f|4|4|4|4", "f|4|4|4|4")
# Bundle modules a published listing may name that the row does not record: pgaudit is preloaded container-wide
# (EXTRA_PRELOAD) and plpgsql is PostgreSQL's own language, recorded only by inventories after v1.0.4.
UNRECORDED = frozenset({"pgaudit", "plpgsql"})
SYSTEM_LIBRARIES = ("/lib/", "/lib64/", "/usr/lib/", "/usr/lib64/")

INDEX_PROOF = (r"^\d+\|[0-9a-f]{32}$", r"Bitmap Index Scan on migrated_text", r"Index Scan using migrated_vec")
EXPLAIN = (r"Index Scan using arm_probe", r"^Execution Time: ")

# File name -> regexes that must each match a line of it. ``^...$`` asks for the whole line.
MARKERS: dict[str, tuple[str, ...]] = {
    "database.log": (r"^nexus\|C\|C\|UTF8\|", r"^on$"),
    "recovery.log": INDEX_PROOF,
    "backup.log": (r"^backup successfully verified$",),
    "databases.txt": (r"^nexus\|t\|", r"^postgres\|t\|", r"^template1\|t\|"),
    "audit-move.log": (r"AUDIT:.*signedcheck", r"^42$", r"^\*Clusters are compatible\*$"),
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

# The predeclared pass line of the search matrix (predeclared.json), and the arms the harness judges by it.
PLAIN_ARMS = ("default", "off", "churned")
ACTIVATION_ARMS = ("upgraded_default", "upgraded_off", "written_default", "written_off", "reindexed")
SUMMARY_ARMS = (*PLAIN_ARMS, "forced", *ACTIVATION_ARMS, "upgraded_forced", "written_forced")
FORCED_ARMS = ("forced", "upgraded_forced", "written_forced")  # recall, counts and index use only
LATENCY_MS = (100, 500, 1000)  # p50, p95, p99
ENGINE_RSS_MIB, BACKEND_RSS_MIB, RECALL = 2048, 512, 0.95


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


def refuse_unknown(where: str, names: set[str], known: set[str]) -> None:
    unknown = sorted(names - known)
    require(not unknown, f"{where}: unknown loaded module {', '.join(unknown)}")


def _mapped(where: str, text: str, row: Row, run: str) -> set[str]:
    """Check every executable mapping; return the module names mapped from the run's own bundle."""
    bundle = f"/tmp/work/{run}/{row.directory}/bundle/"
    known = set(row.loaded) | UNRECORDED
    seen: set[str] = set()
    paths = MAPPING.findall(text)
    for path in paths:
        require(not path.endswith(" (deleted)"), f"{where} maps a deleted file: {path}")
        stem = Path(path).name.removesuffix(".so")
        if stem in known:
            wanted = bundle + ("bin/postgres" if stem == "postgres" else f"lib/postgresql/{stem}.so")
            require(path == wanted, f"{where}: {stem} is mapped outside the run's bundle: {path}")
            seen.add(stem)
            continue
        system = path.startswith(SYSTEM_LIBRARIES) and "/postgresql/" not in path
        require(system or path.startswith("["), f"{where}: unknown loaded module {path}")
    # A whole /proc/PID/maps always maps the C library; a listing without it was filtered by name.
    if not any(re.search(r"/libc(\.so|-)", path) for path in paths):
        row.examined_nothing.append(
            f"{where}: the unknown loaded module check examined nothing, the harness printed only the expected names")
    return seen


def _loaded(where: str, text: str, row: Row, run: str = "") -> None:
    measured = json.loads(text, object_pairs_hook=_unique)
    refuse_unknown(where, set(measured), set(row.loaded))
    require(measured == row.loaded, f"{where} differs from the recorded module digests")


def _modules_log(where: str, text: str, row: Row, run: str) -> None:
    missing = sorted(set(row.loaded) - _mapped(where, text, row, run))
    require(not missing, f"{where} lacks a mapping for {', '.join(missing)}")
    has_line(where, text, rf"\|PostgreSQL {re.escape(row.version)} ", f"version {row.version}")
    has_line(where, text, rf"^vector\|{re.escape(row.vector)}$", f"vector {row.vector}")
    if row.version.startswith("19."):
        has_line(where, text, r"^gin_index_check passed$", "gin_index_check passed")
    _loaded(where, [line for line in text.splitlines() if line.strip()][-1], row)


def _align_log(where: str, text: str, row: Row, run: str) -> None:
    seen = _mapped(where, text, row, run)
    require({"pgaudit", "pg_background"} <= seen, f"{where} lacks the pgaudit and pg_background mappings")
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
    for method in ("btree", "gin", "hnsw"):
        has_line(where, text, rf"^{method}\|\d+\|t$", f"the {method} census")


def _late(where: str, text: str, row: Row, run: str) -> None:
    seen = tuple(line.removeprefix("late-commit|") for line in text.splitlines() if line.startswith("late-commit|"))
    require(seen == LATE, f"{where} late-commit rows differ from the passing sequence")


def _engine(where: str, text: str, row: Row, run: str) -> None:
    digest = row.engine.removeprefix("sha256:")
    require(re.fullmatch(rf"{digest}  /proc/\d+/exe\n?", text) is not None, f"{where} is not the row's engine")


def _version(where: str, text: str, row: Row, run: str) -> None:
    require(json.loads(text)["release_version"] == row.release, f"{where} is not release {row.release}")


def csv_indexes(text: str) -> list[dict[str, str]]:
    return [line for line in csv.DictReader(io.StringIO(text)) if line.get("kind") == "i"]


def _csv(where: str, text: str, row: Row, run: str) -> None:
    database = Path(where).stem
    indexes = csv_indexes(text)
    require(bool(indexes), f"{where} lists no index")
    require(all(i["database"] == database for i in indexes), f"{where} lists another database")
    require(all(i["indisvalid"] == "t" and i["indisready"] == "t" for i in indexes), f"{where} reports an invalid index")
    require(not any("bpchar" in i["operators"] for i in indexes), f"{where} has a bpchar index")


def _cases(where: str, text: str, row: Row, run: str) -> None:
    for stage in ("initial", "changed", "rebuilt"):
        lines = [line.split() for line in text.splitlines() if line.startswith(stage + " ")]
        require([line[1] for line in lines] == ["-1", "2", "99"], f"{where} lacks the three {stage} cases")
        require(all(line[-2] == "1.0" for line in lines), f"{where} has {stage} recall below 1")


def _timings(where: str, text: str, row: Row, run: str) -> None:
    samples = [line.split(" ", 5) for line in text.splitlines()]
    require(sorted((s[0], s[1]) for s in samples)
            == sorted((str(q), c) for q in range(1, 13) for c in ("-1", "2", "99"))
            and all(float(s[3]) == 1 and int(s[4]) < BACKEND_RSS_MIB * 1024 for s in samples),
            f"{where}: a timing sample is missing, below recall 1 or over the backend memory line")


def _http(where: str, text: str, row: Row, run: str) -> None:
    result = json.loads(text)
    require(result["requests"] == 60 and result["recall"] == 1 and result["timeout"] == 0
            and len(result["ordered"]) == 64, f"{where}: http run is incomplete or lost recall")
    require(len(result["ms"]) == 3 and all(a < b for a, b in zip(result["ms"], LATENCY_MS))
            and result["engine_rss_MiB"] < ENGINE_RSS_MIB, f"{where}: http run is over the predeclared budget")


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


def check_cell(where: str, cell: dict, engine: str, predeclared: frozenset[str], *, judged: bool) -> None:
    """A search matrix cell: finished clean on this engine and, when ``judged``, inside its predeclared line."""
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
        require(result["engine_rss_MiB"] < ENGINE_RSS_MIB and result["backend_peak_rss_MiB"] < BACKEND_RSS_MIB,
                f"{where} {arm} is over the memory budget")
        for name, s in result["scopes"].items():
            require(s["recall_mean"] >= RECALL and s["count_mismatches"] == 0 and s["timeouts"] == 0
                    and all(s["ms"][p] < bound for p, bound in zip(("p50", "p95", "p99"), LATENCY_MS))
                    and (s["hnsw_scan_total"] > 0 or not s["unfiltered"]),
                    f"{where} {arm}/{name} is outside its predeclared budget")
    for arm in (a for a in FORCED_ARMS if a in cell):
        for name, s in cell[arm]["scopes"].items():
            require(s["recall_mean"] >= RECALL and s["count_mismatches"] == 0 and s["hnsw_scan_total"] > 0,
                    f"{where} {arm}/{name} is outside its predeclared budget")


def _cell(where: str, text: str, row: Row, run: str) -> None:
    cell = json.loads(text)
    require(cell["pair"] == f"{row.version}/{row.vector}", f"{where} is for another pair")
    check_cell(where, cell, row.engine, row.predeclared, judged=True)


CHECKS: dict[str, Callable[[str, str, Row, str], None]] = {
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
    if extra := CHECKS.get(name):
        extra(where, text, row, run)
