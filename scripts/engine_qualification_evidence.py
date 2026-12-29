# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification.py
# class: U
"""Check what the files behind a qualification record say (RDR-272).

``engine_qualification.py evidence MANIFEST ROOT`` reads the manifest, the digest list it pins and every
listed file under ROOT. Each per-area reference must name a file this module knows, match its digest and
carry that file's pass markers; a loaded module the record does not name refuses. It is run by hand by
whoever reviews a record: the promotion job has only the two committed JSON records, not the files.

The file names and markers are those of the v1.0.4 linux-arm64 harness. A harness that renames a file or
a marker has to change them here too, or the check refuses.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pg_candidate_manifest as pg

from engine_qualification import PAIRS, _unique, require

LATE = ("t|0|0|0|0", "t|3|3|3|3", "t|4|4|4|4", "f|4|4|4|4", "f|4|4|4|4")
# A line of the index census the harness prints: method|count|all-valid.
CENSUS = r"^(?:btree|gin|hnsw|brin|gist|hash|spgist)\|\d+\|"
MAPPING = re.compile(r"^[0-9a-f]+-[0-9a-f]+ +r-x\S* +\S+ +\S+ +\d+ +(\S.*)$", re.M)
FAILURE = re.compile(r"\bFAIL(?:ED)?\b|^Traceback \(most recent call last\)", re.M)

# File name -> regexes that must each match a line of it. ``^...$`` asks for the whole line.
MARKERS: dict[str, tuple[str, ...]] = {
    "database.log": (r"^nexus\|C\|C\|UTF8\|", r"^on$"),
    "backup.log": (r"^backup successfully verified$",),
    "databases.txt": (r"^nexus\|t\|", r"^postgres\|t\|", r"^template1\|t\|"),
    "audit-move.log": (r"AUDIT:", r"^42$", r"^\*Clusters are compatible\*$"),
    "modules.log": (r"^pg_background\|2\.0$", r"^pg_trgm\|1\.6$"),
    "align.log": (r"^\d+\|signed_audit_check1\|42\|1$", r"^\d+\|signed_audit_check2\|42\|1$", r"AUDIT:"),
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
    "initial.explain": (r"Index Scan using arm_probe", r"^Execution Time: "),
    "changed.explain": (r"Index Scan using arm_probe", r"^Execution Time: "),
    "rebuilt.explain": (r"Index Scan using arm_probe", r"^Execution Time: "),
    "plans.txt": (r"Execution Time: ",),
}

# Every area's files. ``repeat.log`` is the 17/1.0.0 rerun of the exit stage and counts as ``exit.log``.
AREAS: dict[str, tuple[str, ...]] = {
    "database": ("database.log", "recovery.log", "backup.log", "databases.txt", "audit-move.log"),
    "modules": ("loaded.json", "modules.log", "align.log"),
    "recovery": ("worker.log", "exit.log", "late.log", "pause.log", "success.log", "sibling.log", "busy.log",
                 "archive.log", "finish.log", "unknown.log"),
    "service": ("contracts.log", "pool.log", "supplement.log", "dangling.log", "grace.log", "engine.loaded"),
    "indexes": ("indexes.log", "nexus.csv", "postgres.csv", "template1.csv"),
    "search": ("cases.log", "http.log", "cohort.log", "supplement.log", "initial.explain", "changed.explain",
               "rebuilt.explain", "cell.json", "plans.txt"),
}
ALIASES = {"repeat.log": "exit.log"}
SHARED = {"audit-move.log"}  # one upgrade-with-pgAudit run serves all three pairs
REF = re.compile(r"file (\S+) sha256:([0-9a-f]{64})")


@dataclass(frozen=True)
class _Row:
    """What one platform and pair recorded, for the files to agree with."""

    label: str
    version: str  # 17.12
    vector: str
    engine: str  # sha256:...
    loaded: dict[str, str]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    require(path.is_relative_to(root.resolve()), f"{relative} leaves the evidence root")
    return path


def _listing(manifest: dict, root: Path) -> dict[str, str]:
    """The pinned digest list, with every file it names present and unchanged."""
    pinned = manifest.get("evidence_sha256")
    require(isinstance(pinned, dict), "the manifest pins no evidence list")
    listing = _inside(root, pinned["path"])
    require(listing.is_file(), "the evidence list is missing")
    require("sha256:" + _sha(listing) == pinned["sha256"], "evidence list digest mismatch")
    entries: dict[str, str] = {}
    for line in listing.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        require(match is not None and match[2] not in entries, f"bad or repeated evidence list line: {line[:120]}")
        entries[match[2]] = match[1]
    require(bool(entries) and len(entries) == pinned["files"],
            f"evidence list has {len(entries)} files, the manifest says {pinned['files']}")
    for name, digest in entries.items():
        path = _inside(root, name)
        require(path.is_file(), f"listed file is missing: {name}")
        require(_sha(path) == digest, f"digest mismatch: {name}")
    return entries


def _refuse_unknown(where: str, names: set[str], known: set[str]) -> None:
    unknown = sorted(names - known)
    require(not unknown, f"{where}: unknown loaded module {', '.join(unknown)}")


def _mapped(where: str, text: str, known: set[str]) -> set[str]:
    """The modules the file shows mapped executable; one the record does not name refuses."""
    seen = {Path(path).stem for path in MAPPING.findall(text)}
    _refuse_unknown(where, seen, known)
    return seen


def _census_valid(where: str, text: str) -> None:
    require(not re.search(CENSUS + r"f$", text, re.M), f"{where} reports an invalid index")


def _has_line(where: str, text: str, pattern: str, what: str) -> None:
    require(re.search(pattern, text, re.M) is not None, f"{where} lacks {what}")


def _check_loaded(where: str, text: str, row: _Row) -> None:
    measured = json.loads(text, object_pairs_hook=_unique)
    _refuse_unknown(where, set(measured), set(row.loaded))
    require(measured == row.loaded, f"{where} differs from the recorded module digests")


def _check_modules_log(where: str, text: str, row: _Row) -> None:
    missing = sorted(set(row.loaded) - _mapped(where, text, set(row.loaded)))
    require(not missing, f"{where} lacks a mapping for {', '.join(missing)}")
    _has_line(where, text, rf"\|PostgreSQL {re.escape(row.version)} ", f"version {row.version}")
    _has_line(where, text, rf"^vector\|{re.escape(row.vector)}$", f"vector {row.vector}")
    if row.version.startswith("19."):
        _has_line(where, text, r"^gin_index_check passed$", "gin_index_check passed")
    lines = [line for line in text.splitlines() if line.strip()]
    _check_loaded(where, lines[-1], row)


def _check_align_log(where: str, text: str, row: _Row) -> None:
    # pgaudit is loaded for this trial only, so the record's module list does not carry it.
    seen = _mapped(where, text, set(row.loaded) | {"pgaudit"})
    require({"pgaudit", "pg_background"} <= seen, f"{where} lacks the pgaudit and pg_background mappings")
    digest = row.loaded["pg_background"].removeprefix("sha256:")
    require(f"{digest}  bundle/lib/postgresql/pg_background.so" in text.splitlines(),
            f"{where} lacks the recorded pg_background digest")


def _check_recovery_log(where: str, text: str, row: _Row) -> None:
    _census_valid(where, text)
    _has_line(where, text, rf"^\d+\|{re.escape(row.vector)}$", f"vector {row.vector}")
    _has_line(where, text, r"^btree\|\d+\|t$", "the index census")


def _check_indexes_log(where: str, text: str, row: _Row) -> None:
    _census_valid(where, text)
    for method in ("btree", "gin", "hnsw"):
        _has_line(where, text, rf"^{method}\|\d+\|t$", f"the {method} census")


def _check_late(where: str, text: str, row: _Row) -> None:
    seen = tuple(line.removeprefix("late-commit|") for line in text.splitlines() if line.startswith("late-commit|"))
    require(seen == LATE, f"{where} late-commit rows differ from the passing sequence")


def _check_engine(where: str, text: str, row: _Row) -> None:
    digest = row.engine.removeprefix("sha256:")
    _has_line(where, text, rf"^{digest}  /proc/\d+/exe$", "the recorded engine digest")
    require(len(text.splitlines()) == 1, f"{where} hashes more than one executable")


def _indexes(text: str) -> list[dict[str, str]]:
    return [row for row in csv.DictReader(io.StringIO(text)) if row.get("kind") == "i"]


def _check_csv(where: str, text: str, row: _Row) -> None:
    database = Path(where).stem
    indexes = _indexes(text)
    require(bool(indexes), f"{where} lists no index")
    require(all(r.get("database") == database for r in indexes), f"{where} lists another database")
    require(all(r.get("indisvalid") == "t" and r.get("indisready") == "t" for r in indexes),
            f"{where} reports an invalid index")
    require(not any("bpchar" in r.get("operators", "") for r in indexes), f"{where} has a bpchar index")


def _check_cases(where: str, text: str, row: _Row) -> None:
    for stage in ("initial", "changed", "rebuilt"):
        scores = [line.split()[-2] for line in text.splitlines() if line.startswith(stage + " ")]
        require(bool(scores), f"{where} lacks the {stage} cases")
        require(all(score == "1.0" for score in scores), f"{where} has {stage} recall below 1")


def _check_http(where: str, text: str, row: _Row) -> None:
    result = json.loads(text)
    require(result.get("requests") == 60 and result.get("recall") == 1 and result.get("timeout") == 0,
            f"{where}: http run is not 60 requests at recall 1 with no timeout")


def _check_cohort(where: str, text: str, row: _Row) -> None:
    runs = [json.loads(line) for line in text.splitlines()]
    require(len(runs) == 10 and sum(len(run["times"]) for run in runs) == 120, f"{where}: cohort run is incomplete")


def _check_cell(where: str, text: str, row: _Row) -> None:
    cell = json.loads(text)
    require(cell.get("pair") == f"{row.version}/{row.vector}", f"{where} is for another pair")
    require(cell.get("completed") is True and cell.get("failures") == [], f"{where} did not complete cleanly")
    boots = cell.get("boots")
    require(bool(boots) and all(boot.get("engine_sha256") == row.engine and boot.get("live_sha256") == row.engine
                                for boot in boots.values()), f"{where} ran a different engine")


CHECKS: dict[str, Callable[[str, str, _Row], None]] = {
    "loaded.json": _check_loaded,
    "modules.log": _check_modules_log,
    "align.log": _check_align_log,
    "recovery.log": _check_recovery_log,
    "indexes.log": _check_indexes_log,
    "late.log": _check_late,
    "pause.log": _check_late,
    "engine.loaded": _check_engine,
    "nexus.csv": _check_csv,
    "postgres.csv": _check_csv,
    "template1.csv": _check_csv,
    "cases.log": _check_cases,
    "http.log": _check_http,
    "cohort.log": _check_cohort,
    "cell.json": _check_cell,
}


def _check_file(name: str, where: str, text: str, row: _Row) -> None:
    if not name.endswith(".csv"):  # index definitions are SQL, not results
        require(not FAILURE.search(text), f"{where} reports a failure")
    for marker in MARKERS.get(name, ()):
        require(re.search(marker, text, re.M) is not None, f"{where} lacks its pass marker {marker!r}")
    if extra := CHECKS.get(name):
        extra(where, text, row)


def _same_pair(name: str, relative: str, row: _Row) -> bool:
    if name in SHARED:
        return True
    parts = Path(relative).parts[:-1]
    if name in ("cell.json", "plans.txt"):
        return f"cell-{row.version}-{row.vector}" in parts
    return f"{row.version.split('.')[0]}-{row.vector}" in parts


def _check_row(row: _Row, evidence: dict, root: Path, listed: dict[str, str]) -> int:
    """Every area's references; returns how many were checked."""
    texts: dict[str, str] = {}
    count = 0
    for area, expected in AREAS.items():
        ref = evidence.get(area)
        require(isinstance(ref, str) and bool(ref.strip()), f"{row.label} missing {area} evidence")
        names: set[str] = set()
        for part in ref.split(" ; "):
            match = REF.fullmatch(part.strip())
            require(match is not None, f"{row.label} {area}: not a file reference with a digest: {part[:120]}")
            relative, digest = match[1], match[2]
            where = f"{row.label} {relative}"
            base = Path(relative).name
            name = ALIASES.get(base, base)
            require(name in expected, f"{where}: unknown evidence file for {area}")
            require(name not in names, f"{where}: {name} is referenced twice")
            names.add(name)
            require(relative in listed, f"{where} is not in the evidence list")
            require(listed[relative] == digest, f"digest mismatch: {where}")
            require(_same_pair(name, relative, row), f"{where} belongs to another pair")
            texts[name] = _inside(root, relative).read_text(errors="replace")
            _check_file(name, where, texts[name], row)
            count += 1
        missing = [name for name in expected if name not in names]
        require(not missing, f"{row.label} {area} evidence is missing {', '.join(missing)}")
    if row.version.startswith("19."):
        gin = sum(r.get("method") == "gin" for name, text in texts.items() if name.endswith(".csv")
                  for r in _indexes(text))
        checked = texts["indexes.log"].count("||checked")
        require(gin > 0 and checked == gin, f"{row.label}: {checked} of {gin} GIN indexes checked")
    return count


def verify(manifest_path: Path, root: Path) -> dict[str, object]:
    """Refuse (``SystemExit``) unless every file behind the manifest's rows says it passed."""
    manifest = json.loads(manifest_path.read_bytes(), object_pairs_hook=_unique)
    listed = _listing(manifest, root)
    platforms = [arch for arch in pg.SUFFIX if arch in manifest]
    require(bool(platforms), "the manifest records no platform")
    references, results = 0, {}
    for arch in platforms:
        rows = manifest[arch]
        require(set(rows) == PAIRS, f"{arch} missing or unexpected database pair")
        engine = "nexus-service-" + arch + (".txz" if arch == "windows-x64" else "")
        for version in pg.PAIRS:
            full, vector = version.split("/")
            pair = f"{full.split('.')[0]}/{vector}"
            label = f"{arch} {pair}"
            recorded = rows[pair]
            # measured-only (no signed inventory) is a gap a reviewer accepts; the summary reports it.
            require(recorded.get("result") in ("pass", "measured-only"),
                    f"{label} result is {recorded.get('result')!r}")
            require(recorded.get("engine") == manifest["assets"][engine], f"{label} used different engine bytes")
            loaded = recorded.get("loaded")
            require(isinstance(loaded, dict), f"{label} incomplete runtime probes")
            expected = {"postgres", *pg.modules_for(version)}
            _refuse_unknown(label, set(loaded), expected)
            require(set(loaded) == expected
                    and all(re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in loaded.values()),
                    f"{label} incomplete runtime probes")
            row = _Row(label, full, vector, recorded["engine"], loaded)
            references += _check_row(row, recorded.get("evidence") or {}, root, listed)
            results[label] = recorded["result"]
    return {"platforms": platforms, "pairs": len(results), "references": references, "files": len(listed),
            "results": results}
