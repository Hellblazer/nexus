# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.24, RDR-272; scripts/engine_qualification_files.py, scripts/engine_qualification_native.py
# class: U
"""One predicate per qualification claim, over facts each evidence layout adapts its files into (RDR-272).

``engine_qualification_files`` (the linux layout) and ``_mac`` and ``_windows`` read files and build the facts;
the pass condition is here. A claim the linux harness only prints a verdict for is its marker set in
``engine_qualification_files.MARKERS``, which a native drill has to reprint.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from engine_qualification import require

# The predeclared pass lines: p50, p95, p99 in milliseconds; MiB; recall; queries per case.
LATENCY_MS = (100, 500, 1000)
ENGINE_RSS_MIB, BACKEND_RSS_MIB, RECALL = 2048, 512, 0.95
QUERIES = 12
# Where each platform's lifetime peak of a backend's memory comes from. A reading taken at a point in time
# (``ps``, a working set) is not a peak.
PEAK_SOURCE = {"linux-amd64": "VmHWM", "linux-arm64": "VmHWM",
               "mac-arm64": "ri_lifetime_max_phys_footprint", "windows-x64": "PeakWorkingSet64"}
# The same for the engine's resident size; macOS keeps no resident high-water mark for another process, so there it
# is the largest of the samples taken while the run went on.
ENGINE_PEAK_SOURCE = {"linux-amd64": "VmHWM", "linux-arm64": "VmHWM", "mac-arm64": "sampled_rss",
                      "windows-x64": "PeakWorkingSet64"}
# The release from which a record carries the full set of cells and scopes (Sam, 2026-12-31). The native layouts
# are that release's harnesses, so they are always held to it.
FULL_SET_FROM = (1, 0, 5)
# The search scopes of a matrix cell, as the linux harness declares them.
SCOPES = frozenset({"u_L1", "u_L2", "u_multi", "f10_L1", "f1_L1", "f01_L1", "f10_multi", "f1_multi", "absent_L1",
                    "pc_u_multi", "pc_f1_multi"})
# The matrix cells a platform carries beside its three pairs': the 1024-d one and the two in-place activations.
EXTRA_KINDS = ("1024-d", "1024-d activation", "768-d activation")
# The forced search arms each kind of cell runs. The 768-d cells, the pairs' own included, run none.
FORCED = {"1024-d": ("forced",), "1024-d activation": ("upgraded_forced", "written_forced")}
SYSTEM_LIBRARIES = ("/lib/", "/lib64/", "/usr/lib/", "/usr/lib64/")
MAC_SYSTEM = ("/usr/lib/", "/usr/share/", "/System/Library/", "/private/var/db/", "/Library/Preferences/Logging/")
# The line a signed background worker trial prints: the backend's pid, the trial's number, 42 back from the worker.
SESSION = re.compile(r"^(\d+)\|signed_audit_check(\d)\|42\|1$")


# -- mapped libraries -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MapRules:
    """How one platform's mapping listing is read."""

    module: Callable[[str], str]  # a module's name -> its path under the bundle
    name: Callable[[str], str]  # a mapped path -> the module name it would be
    system: Callable[[str], bool]  # a file of the operating system's own
    ships: Callable[[str, str], bool]  # (path, bundle): a library the bundle carries beside its PostgreSQL modules
    loader: Callable[[str], bool]  # a file every unfiltered listing names


def linux_rules() -> MapRules:
    return MapRules(
        module=lambda name: "bin/postgres" if name == "postgres" else f"lib/postgresql/{name}.so",
        name=lambda path: Path(path).name.removesuffix(".so"),
        # An anonymous mapping is listed in brackets.
        system=lambda path: (path.startswith(SYSTEM_LIBRARIES) and "/postgresql/" not in path) or path.startswith("["),
        ships=lambda path, bundle: False,
        loader=lambda path: re.search(r"/libc(\.so|-)", path) is not None,
    )


def mac_rules() -> MapRules:
    return MapRules(
        module=lambda name: "bin/postgres" if name == "postgres" else f"lib/postgresql/{name}.dylib",
        name=lambda path: path.rsplit("/", 1)[-1].removesuffix(".dylib"),
        system=lambda path: path.startswith(MAC_SYSTEM),
        ships=lambda path, bundle: path.startswith(bundle) and not path.startswith(bundle + "lib/postgresql/"),
        loader=lambda path: path == "/usr/lib/dyld",
    )


def windows_rules() -> MapRules:
    """Windows paths are compared lower-cased."""
    return MapRules(
        module=lambda name: "bin\\postgres.exe" if name == "postgres" else f"lib\\postgresql\\{name}.dll",
        name=lambda path: path.rsplit("\\", 1)[-1].removesuffix(".dll").removesuffix(".exe"),
        system=lambda path: path.startswith("c:\\windows\\"),
        ships=lambda path, bundle: path.startswith(bundle) and not path.startswith(bundle + "lib\\postgresql\\"),
        loader=lambda path: path.endswith("\\windows\\system32\\ntdll.dll"),
    )


def bundle_of(where: str, paths: Sequence[str], rules: MapRules, name: str) -> str:
    """The one bundle directory ``name`` is mapped from, with its trailing separator."""
    tail = rules.module(name)
    separator = "\\" if "\\" in tail else "/"
    found = {path[:-len(tail)] for path in paths if path.endswith(f"bundle{separator}{tail}")}
    require(len(found) == 1, f"{where} maps no {name} from a bundle, or several")
    return found.pop()


def mapped_modules(where: str, paths: Sequence[str], bundle: str, rules: MapRules, known: Collection[str],
                   examined: list[str]) -> set[str]:
    """Every mapped file is a recorded module at its place in ``bundle``, a library of the bundle or of the
    system; nothing is mapped deleted. Returns the recorded names mapped. A filtered listing (no loader) is
    noted in ``examined``: the unknown module check had nothing to look at."""
    seen: set[str] = set()
    for path in paths:
        require(not path.endswith(" (deleted)"), f"{where} maps a deleted file: {path}")
        name = rules.name(path)
        if name in known:
            require(path == bundle + rules.module(name), f"{where}: {name} is mapped outside the run's bundle: {path}")
            seen.add(name)
            continue
        require(rules.system(path) or rules.ships(path, bundle), f"{where}: unknown loaded module {path}")
    if not any(rules.loader(path) for path in paths):
        examined.append(
            f"{where}: the unknown loaded module check examined nothing, the harness printed only the expected names")
    return seen


def all_mapped(where: str, seen: set[str], required: Iterable[str]) -> None:
    missing = sorted(set(required) - seen)
    require(not missing, f"{where} lacks a mapping for {', '.join(missing)}")


# A listing line as (mapped path, the process it names or None), or None for a line that is no listing line.
ListingLine = Callable[[str], tuple[str, int | None] | None]


@dataclass(frozen=True)
class Session:
    """One backend of the signed background worker trial and the files it had mapped."""

    pid: int
    number: int
    paths: tuple[str, ...]
    listed_pids: frozenset[int]


def sessions(text: str, listed: ListingLine) -> list[Session]:
    """``text`` cut at each trial line: the listing lines that follow a line are that backend's."""
    found: list[tuple[int, int, list[tuple[str, int | None]]]] = []
    for line in text.splitlines():
        if match := SESSION.match(line):
            found.append((int(match[1]), int(match[2]), []))
        elif found and (entry := listed(line)) is not None:
            found[-1][2].append(entry)
    return [Session(pid, number, tuple(path for path, _ in entries),
                    frozenset(other for _, other in entries if other is not None))
            for pid, number, entries in found]


def worker_in_each_backend(where: str, trials: Sequence[Session], library: str) -> None:
    """``library`` (the bundle's pg_background) is mapped in two backends, one replacing the other."""
    require([trial.number for trial in trials] == [1, 2] and len({trial.pid for trial in trials}) == 2,
            f"{where} lacks the two trials of the worker, each in its own backend")
    for trial in trials:
        require(trial.listed_pids <= {trial.pid}, f"{where}: the listing under backend {trial.pid} is another's")
        require(library in trial.paths, f"{where}: backend {trial.pid} lacks the pg_background mapping")


def pair_bundle(where: str, bundle: str, tail: str) -> None:
    """The bundle a listing maps from is the one the harness installed for this pair."""
    require(bundle.endswith(tail), f"{where} maps another pair's bundle: {bundle} is not under {tail}")


def shipped(where: str, path: str, bundle: str, members: Mapping[str, str | None], recorded: object) -> None:
    """A library the bundle carries beside its PostgreSQL modules is the released archive's file: ``recorded`` is the
    digest the run took of the file it mapped. ``members``: the archive's files, lower-cased path -> digest."""
    member = ("bundle/" + path[len(bundle):].replace("\\", "/")).lower()
    require(member in members, f"{where}: {path} is mapped from the bundle and is not in its archive")
    require(recorded is not None, f"{where}: no digest of {path} was recorded")
    require(recorded == members[member], f"{where}: {path} is not the archive's file")


# -- module digests, engine and release -------------------------------------------------------------------------
def refuse_unknown(where: str, names: set[str], known: set[str]) -> None:
    unknown = sorted(names - known)
    require(not unknown, f"{where}: unknown loaded module {', '.join(unknown)}")


def loaded_digests(where: str, measured: object, recorded: Mapping[str, str]) -> None:
    refuse_unknown(where, set(measured), set(recorded))
    require(measured == recorded, f"{where} differs from the recorded module digests")


def booted_engine(where: str, found: object, engine: str, otherwise: str = "booted another engine") -> None:
    require(found == engine, f"{where} {otherwise}")


def booted_release(where: str, found: object, release: str) -> None:
    require(found == release, f"{where} is not release {release}")


@dataclass(frozen=True)
class Boot:
    """An engine as the run that booted it names it."""

    engine: object
    release: object
    pid: object


def booted(where: str, boot: Boot, engine: str, release: str) -> None:
    booted_engine(where, boot.engine, engine)
    booted_release(where, boot.release, release)
    require(type(boot.pid) is int and boot.pid > 0, f"{where} records no booted engine process")


PEAK_LINE = re.compile(r"backend \d+ peak (\d+) source (\S+) read (?:at engine boot|after the drill)")


def engine_log(where: str, text: str, engine: str, arch: str) -> None:
    """A log that names every engine its run booted (``engine.loaded <digest>``) and its backends' lifetime peaks:
    ``backend <pid> peak <bytes> source <source> read at engine boot`` or ``... read after the drill``. A lifetime
    peak only rises, so a backend's last reading is its peak, and holding every reading to the line judges that one:
    the reading after the drill, or the boot one of a backend the drill ended. Some backend has to have been read
    after the drill, or nothing covers the drill's work."""
    lines = text.splitlines()
    loaded = [line.removeprefix("engine.loaded ") for line in lines if line.startswith("engine.loaded ")]
    require(bool(loaded), f"{where} names no engine.loaded")
    for digest in loaded:
        booted_engine(where, digest, engine)
    peaks = [line for line in lines if line.startswith("backend ")]
    require(bool(peaks), f"{where} records no backend peak")
    for line in peaks:
        found = PEAK_LINE.fullmatch(line)
        require(found is not None, f"{where}: not a backend peak line: {line[:160]!r}")
        backend_peak(where, int(found[1]), found[2], arch)
    require(any(line.endswith(" read after the drill") for line in peaks),
            f"{where} records no backend peak read after the drill")


def engine_peak_source(where: str, source: object, arch: str) -> None:
    require(source == ENGINE_PEAK_SOURCE[arch],
            f"{where}: the engine memory is {source!r}, not the peak {ENGINE_PEAK_SOURCE[arch]}")


def partition_off(where: str, value: object) -> None:
    """The serving run whose ordered results are compared with linux's ran without the partitioned search."""
    require(value == "off", f"{where}: NX_SEARCH_PARTITION is {value!r}, not 'off'")


def ordered_results(where: str, found: str, against: str, expected: str) -> None:
    """The serving run ranked as linux's did: one digest over the same queries."""
    require(found == expected, f"{where}: the ordered results differ from {against}'s")


# -- per-run identity -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Measurement:
    """What one run measured in a backend of its own."""

    pid: object
    paths: tuple[str, ...]
    listed_pids: frozenset[int]  # the processes the listing's lines name; empty where lines name none


def own_backend(where: str, measured: Measurement, earlier: Mapping[str, object]) -> None:
    """The run measured a backend of its own: digests without one restate the record, and a backend another run
    (``earlier``: run -> pid) measured is that run's measurement copied."""
    require(type(measured.pid) is int and measured.pid > 0 and bool(measured.paths),
            f"{where} restates digests without the backend they were measured in")
    require(measured.listed_pids <= {measured.pid}, f"{where}: the listing is another process's")
    copied = [run for run, pid in earlier.items() if pid == measured.pid]
    require(not copied, f"{where} records the same backend as the {', '.join(copied)} run: a copy")


# -- completion and failure -------------------------------------------------------------------------------------
def completion(run: str, pair: str) -> str:
    """The line that says ``pair`` (``17.12/0.8.7``) finished ``run``; the drills print linux's own line, and a
    drill on a cluster of its own (``drills-exit``) prints a line for itself."""
    if run == "drills":
        return f"extra PASS {pair}"
    drill = run.removeprefix("drills-")
    return f"drill {drill} PASS {pair}" if drill != run else f"{run} complete {pair}"


def completed_run(where: str, text: str, line: str, lacks: str) -> None:
    require(line in text.splitlines(), f"{where} lacks {lacks}")


def _failed(value: object) -> list[str]:
    """The ``*_failure`` keys, at any depth, that say something."""
    if isinstance(value, Mapping):
        own = [key for key, item in value.items() if key.endswith("_failure") and item not in ("", None)]
        return own + [key for item in value.values() for key in _failed(item)]
    if isinstance(value, list):
        return [key for item in value for key in _failed(item)]
    return []


def no_failures(where: str, record: Mapping, expected: Sequence[str] = ()) -> None:
    """Every ``expected`` failure key is there, and no ``*_failure`` key in the record says anything."""
    absent = sorted(key for key in expected if key not in record)
    require(not absent, f"{where} lacks {', '.join(absent)}")
    failed = sorted(set(_failed(record)))
    require(not failed, f"{where} records {', '.join(failed)}")


# -- recall, latency and memory ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Recall:
    queries: object
    recall: object


def case_backends(where: str, sessions: Mapping[str, Sequence[object]],
                  owners: dict[object, str] | None = None) -> None:
    """Each session of search cases ran in one backend of its own, which every one of its records names.
    ``owners`` (backend -> session) carries that from one claim of a pair to the next."""
    owner = {} if owners is None else owners
    for session, pids in sessions.items():
        require(all(type(pid) is int and pid > 0 for pid in pids) and len(set(pids)) == 1,
                f"{where} {session}: the cases name no one backend")
        require(all(pid == pids[0] for pid, name in owner.items() if name == session),
                f"{where}: {session} names another backend than it did before")
        other = owner.setdefault(pids[0], session)
        require(other == session, f"{where}: {other} and {session} name one backend")


def recall_over_queries(where: str, found: Mapping[str, Recall | None], wanted: Iterable[str]) -> None:
    """Every wanted case present, over the twelve queries, at recall 1; all the failures in one refusal."""
    bad = []
    for label in wanted:
        case = found.get(label)
        if case is None:
            bad.append(f"no {label} case")
        elif case.queries != QUERIES:
            bad.append(f"{label} ran {case.queries} queries, not {QUERIES}")
        elif case.recall != 1:
            bad.append(f"{label} recall is {case.recall}")
    require(not bad, f"{where}: {', '.join(bad)}")


def linux_sparse_statement(query: int) -> str:
    """The statement linux's ``extra/scan.py`` runs for the sparse case's ``query`` (1..12)."""
    distance = f"v <=> ARRAY[{query},3,7,11,13,{query}+1,19,23]::vector"
    nearest = f"SELECT id,{distance} AS d FROM public.arm_search WHERE id IN (4,76,1473) ORDER BY {distance} LIMIT 10"
    return f"WITH nearest AS MATERIALIZED ({nearest}) SELECT id FROM nearest WHERE true ORDER BY d+0,id"


def sparse_statements(where: str, statements: object) -> None:
    """Every platform runs linux's sparse statement verbatim (Sam, 2026-12-31)."""
    require(statements == [linux_sparse_statement(q) for q in range(1, QUERIES + 1)],
            f"{where}: the statements run are not linux's twelve")


def same_scopes(where: str, names: Collection[str]) -> None:
    missing, extra = sorted(SCOPES - set(names)), sorted(set(names) - SCOPES)
    require(not missing and not extra, f"{where}: not linux's scopes (missing {missing}, extra {extra})")


def full_set(release: str, arch: str) -> bool:
    return not arch.startswith("linux-") or tuple(int(part) for part in release.split(".")) >= FULL_SET_FROM


def cell_kind(cell: Mapping) -> str | None:
    """Which extra cell this is, from what its engine reported and what the run did; None for a pair's cell."""
    stub = "voyage-context-3" in cell["boots"]["load"].get("version", {}).get("embedding_models", ())
    if "upgraded_default" in cell:
        return "1024-d activation" if stub else "768-d activation"
    return "1024-d" if stub else None


def forced_arms(where: str, cell: Mapping) -> None:
    for arm in FORCED.get(cell_kind(cell), ()):
        require(arm in cell, f"{where} ran no {arm} arm")


def extra_kinds(where: str, found: Collection[str | None]) -> None:
    missing = [kind for kind in EXTRA_KINDS if kind not in found]
    require(not missing, f"{where} lacks the matrix_extra cells: {', '.join(missing)}")


def superseded(where: str, by: object, judged: Collection[str]) -> None:
    require(by in judged, f"{where} is superseded by {by!r}, which names no judged matrix_extra entry")


def percentiles(ms: Sequence[float]) -> tuple[float, ...]:
    """p50, p95 and p99 as the harness takes them."""
    ordered = sorted(ms)
    return tuple(ordered[math.ceil(len(ordered) * p) - 1] for p in (.5, .95, .99))


def latency_budget(where: str, found: Sequence[float], otherwise: str = "is over the latency budget") -> None:
    require(len(found) == len(LATENCY_MS) and all(0 <= value < bound for value, bound in zip(found, LATENCY_MS)),
            f"{where} {otherwise}: {list(found)} ms")


def harness_budget(where: str, met: object) -> None:
    """A harness that records its own budget verdict has to record that it was met."""
    require(met is True, f"{where}: the harness's own budget verdict is {met!r}, not met")


def search_latency(where: str, ms: Sequence[float]) -> None:
    require(bool(ms) and all(isinstance(value, (int, float)) and 0 <= value < math.inf for value in ms),
            f"{where}: latency samples are missing or not times")
    latency_budget(where, percentiles(ms))


def backend_peak(where: str, peak_bytes: object, source: object, arch: str) -> None:
    """A backend's lifetime peak, from the platform's own source, under the memory line."""
    require(source == PEAK_SOURCE[arch],
            f"{where}: the backend memory is {source!r}, not the lifetime peak {PEAK_SOURCE[arch]}")
    require(isinstance(peak_bytes, int) and 0 < peak_bytes < BACKEND_RSS_MIB * 1024**2,
            f"{where}: the backend peak is missing or over the memory budget ({peak_bytes!r} bytes)")


# -- data moves -------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class LateRow:
    """A late commit report row: whether the run is pending, and its four counts."""

    pending: bool | None
    counts: tuple[str, ...]


# Before the late worker commits, after the retry, before the release, after it, and after a replay.
LATE = tuple(LateRow(pending, (count,) * 4)
             for pending, count in ((True, "0"), (True, "3"), (True, "4"), (False, "4"), (False, "4")))


def result_lines(where: str, text: str, results: Sequence[tuple[str, str]]) -> None:
    """The lines a drill prints its results on: each is there and every one of it reads as passed. A pass line
    beside another value proves nothing; an assertion that printed it may not have run."""
    for start, required in results:
        found = [line for line in text.splitlines() if line.startswith(start)]
        require(bool(found), f"{where} lacks its {start.strip()!r} result line")
        for line in found:
            require(re.fullmatch(required, line) is not None,
                    f"{where} reports {line[:120]!r} beside its pass line")


def late_rows(where: str, rows: Sequence[LateRow]) -> None:
    require(tuple(rows) == LATE, f"{where} late-commit rows differ from the passing sequence")


def finished(where: str, initial: Sequence, *finals: Sequence) -> None:
    """A run that was pending, then complete with four chunks and rows, and unchanged when replayed."""
    require(initial[1] == "pending" and all(final == finals[0] for final in finals) and finals[0][0] == initial[0]
            and finals[0][1] != "pending" and list(finals[0][2:]) == ["4"] * 5,
            f"{where} did not resume and replay to four rows")


def pid_matches(where: str, rows: Sequence[str]) -> None:
    """A hundred launches, each worker's pid the one the launch returned."""
    split = [row.split("|") for row in rows]
    require([row[0] for row in split] == [str(n) for n in range(1, 101)] and all(row[1] == row[2] for row in split),
            f"{where} lacks 100 worker PID matches")


def unknown_blocked(where: str, blocked: str, calls: object, writes: object) -> None:
    """The call waited, and nothing was called or written meanwhile."""
    require(type(calls) is int and type(writes) is int,
            f"{where}: no count of the calls and writes made while the call was blocked")
    require(blocked == "data-move:arm-unknown" and calls == 0 and writes == 0,
            f"{where}: the unknown worker did not block the call")


def sibling_replays(where: str, text: str) -> None:
    """Each replay that passed printed its own ``matched`` line, not only the resume before it."""
    matched = 0
    for line in text.splitlines():
        if line.startswith("matched "):
            matched += 1
        elif line.endswith(" PASS"):
            require(matched > 0 or not line.endswith(" replay PASS"), f"{where}: {line!r} printed no matched line")
            matched = 0


def resumed_four_rows(where: str, resumed: object, rows: object) -> None:
    require(resumed is True and rows == 4, f"{where}: the move did not resume and write four rows")


# -- database and indexes ---------------------------------------------------------------------------------------
def cluster_settings(where: str, checksums: str, collation: str) -> None:
    require(checksums == "on", f"{where}: data checksums are {checksums}, not on")
    require(collation == "C", f"{where}: the collation is {collation}, not C")


def backup_verified(where: str, verified: str) -> None:
    require(verified.strip() == "backup successfully verified", f"{where}: the backup did not verify")


def rows_recovered(where: str, source: object, restored: object) -> None:
    require(restored == source, f"{where}: the recovered rows differ from the source's")


def indexed_after_restore(where: str, plan: str, scan: str, indexed: object, exact: object) -> None:
    require(scan in plan and indexed == exact, f"{where} was not answered through its index")


def databases_present(where: str, found: Collection[str]) -> None:
    absent = [name for name in ("nexus", "postgres", "template1") if name not in found]
    require(not absent, f"{where} lacks {', '.join(absent)}")


@dataclass(frozen=True)
class Index:
    database: str
    method: str
    valid: bool
    bpchar: bool
    collation_changed: bool = False  # linux's inventory does not report it


def indexes_sound(where: str, rows: Sequence[Index], database: str) -> None:
    require(bool(rows), f"{where} lists no index")
    require(all(row.database == database for row in rows), f"{where} lists another database")
    require(all(row.valid for row in rows), f"{where} reports an invalid index")
    require(not any(row.bpchar for row in rows), f"{where} has a bpchar index")
    require(not any(row.collation_changed for row in rows), f"{where} has a collation of another version")


def census(where: str, methods: Collection[str]) -> None:
    for method in ("btree", "gin", "hnsw"):
        require(method in methods, f"{where} lacks the {method} census")


# A passing ``gin_index_check``: the index's name and an empty result after it. An index of another database than
# nexus has that name first, separated by ``|`` (windows) or ``:`` (mac).
GIN_CHECKED = re.compile(r"(?:([^\s|:]+)[|:])?([^\s|:]+)\|")


def gin_checked(where: str, lines: Iterable[str], inventoried: Iterable[tuple[str, str, str]]) -> None:
    """Every GIN index of the inventories (database, schema, index) has its own passing check, matched by name:
    ``lines`` are the checks' result rows, the name as ``regclass`` prints it, with its schema outside ``public``.
    Any other non-blank line is a check that failed."""
    expected = {(database, index if schema == "public" else f"{schema}.{index}")
                for database, schema, index in inventoried}
    found: set[tuple[str, str]] = set()
    for line in lines:
        if not line.strip():
            continue
        match = GIN_CHECKED.fullmatch(line)
        require(match is not None, f"{where}: not a passing index check: {line[:120]!r}")
        found.add((match[1] or "nexus", match[2]))
    wrong = [f"{what}: {', '.join(' '.join(index) for index in sorted(indexes))}"
             for what, indexes in (("unchecked", expected - found), ("not in the inventory", found - expected))
             if indexes]
    require(bool(expected) and not wrong,
            "; ".join([f"{where}: {len(expected & found)} of {len(expected)} GIN indexes checked", *wrong]))


def cold_restart(where: str, terminated: object, statuses: Sequence[object], body: str) -> None:
    """A stopped copy of the cluster started, its pool was ended, and both requests after that were answered."""
    require(type(terminated) is int and terminated > 0 and list(statuses) == [200, 200] and json.loads(body) == [],
            f"{where}: the service did not answer from the cold copy")


# -- the service ------------------------------------------------------------------------------------------------
def tenant_isolation(where: str, isolated: object, restricted: bool, dangling: object) -> None:
    require(isolated is True and restricted, f"{where}: tenant isolation or the restricted delete did not hold")
    require(dangling == "23503", f"{where} lacks dangling insert 23503")


def first_call_reconnects(where: str, attempts: Sequence[object], terminated: bool, replaced: bool) -> None:
    """The pool's connections were ended, and the first call after that was answered by a new one."""
    require(bool(attempts) and all(attempt == 1 for attempt in attempts) and terminated and replaced,
            f"{where}: the first read or write after pool loss failed")


def dangling_rolled_back(where: str, sqlstate: object, rolled_back: bool, control: bool) -> None:
    require(sqlstate == "23503" and rolled_back is True and control is True,
            f"{where}: the dangling FK did not roll back")
