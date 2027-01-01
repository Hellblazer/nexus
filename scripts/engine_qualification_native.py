# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.21, nexus-qouqu.1.24, RDR-272; scripts/engine_qualification_evidence.py
# class: U
"""Read a native platform's evidence layout for the claims the linux-arm64 layout proves (RDR-272).

A claim keeps the name of the linux-arm64 file that carries it (``late.log``, ``cases.log``, ...). A layout
gives each name its checks: what in the native harness's files bears the claim, and, for what that harness
records only part of or nothing for, the linux-named file in the pair's directory, held to the linux rules
(``align.log`` and ``audit-move.log`` without their pgaudit half, which is claimed on linux alone). The
pass conditions are ``engine_qualification_claims``'s; a layout only reads its files into their facts.

Every check names the run that wrote its files. A run must record the module digests it measured in a backend
of its own, the engine it booted (executable digest and release, read from that process), if it booted one, and
logs without a failure line that say this pair's run completed.

Unlike the linux path, this one does not stop at the first refusal: it collects every gap of a platform.
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import json
import posixpath
import re
import tarfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Protocol

import pg_candidate_manifest as pg

import engine_qualification_claims as claims
import engine_qualification_files as files
from engine_qualification import _unique, require

MODES = ("inherited", "strict_order", "relaxed_order", "off")
CASES = ("sparse", "filtered", "threshold", "empty")
NOT_CHECKED = (
    "native layouts: a result file a harness writes after its own assertions is taken as their pass record",
    "native layouts: no stage status files exist; each claim is read from its own file and its run's log",
    "native layouts: that the server preloaded pg_background is taken from the harness",
    "native layouts: the statements a harness ran are not compared with linux's, except the sparse case's",
    "native layouts: the pgaudit AUDIT lines of align.log and audit-move.log are claimed on linux only",
)
EXACT_STAGES = ("initial", "changed", "rebuilt")


class Listed(Protocol):
    """The pinned evidence, as ``engine_qualification_evidence.Evidence`` reads it."""

    root: Path
    listed: dict[str, str]

    def read(self, relative: str) -> str: ...


@functools.lru_cache(maxsize=16)
def _archive_files(archive: Path, digest: str) -> dict[str, str | None]:
    """The files of a released PostgreSQL archive, lower-cased, each under ``bundle/bin`` or ``bundle/lib`` with its
    digest (a link with its target's); ``digest`` keys the cache."""
    found: dict[str, str | None] = {}
    links: dict[str, str] = {}
    with tarfile.open(archive, "r:xz") as members:
        for member in members:  # in the archive's own order: an xz stream is not read backwards
            name = member.name.removeprefix("./").lower()
            found[name] = None
            if member.issym():  # the target is relative to the link's directory
                links[name] = posixpath.normpath(posixpath.join(posixpath.dirname(name), member.linkname.lower()))
            elif member.islnk():  # the target is a member's name
                links[name] = member.linkname.removeprefix("./").lower()
            elif member.isfile() and name.startswith(("bundle/bin/", "bundle/lib/")):
                found[name] = "sha256:" + hashlib.sha256(members.extractfile(member).read()).hexdigest()
    for name in links:
        target, seen = name, set()
        while target in links and target not in seen:
            seen.add(target)
            target = links[target]
        found[name] = found.get(target)
    return found


@dataclass
class Pair:
    """One platform and database pair, as its checks see it. A path is relative to the evidence root."""

    evidence: Listed
    arch: str
    row: files.Row
    directory: str  # the pair's own directory
    cells: str  # the pair's matrix cell directory
    layout: Layout
    ordered: str = ""
    assets: dict[str, str] = field(default_factory=dict)
    signed: dict | None = None  # the row's signed inventory, where the pair has one
    backends: dict[str, object] = field(default_factory=dict)  # run -> the backend it measured
    searched: dict[object, str] = field(default_factory=dict)  # backend -> the search session that ran in it
    shipped: dict[str, object] = field(default_factory=dict)  # shipped library's path -> the digest a run recorded

    @property
    def key(self) -> str:
        return f"{self.row.version}-{self.row.vector}"

    @property
    def name(self) -> str:
        return f"{self.row.version}/{self.row.vector}"

    @property
    def nineteen(self) -> bool:
        return self.row.version.startswith("19.")

    def own(self, name: str) -> str:
        return f"{self.directory}/{name}"

    def top(self, name: str) -> str:
        return f"{self.arch}/{name}"

    def read(self, relative: str) -> str:
        return self.evidence.read(relative)

    def executable(self) -> str:
        """The digest of the engine executable this pair's runs have to be running."""
        return self.layout.executable(self.evidence.root, self.arch, self.assets)

    def archive(self) -> dict[str, str | None]:
        """The files of the release's PostgreSQL archive for this pair, as its signed inventory names it."""
        full, vector = self.row.version, self.row.vector
        name = f"nexus-pg-{self.arch}-pg{full}-vector{vector}-pgbg2.0.5.txz"
        archive = self.evidence.root / self.arch / "assets" / name
        digest = "sha256:" + files.sha(archive) if archive.is_file() else None
        require(digest is not None and digest == self.assets.get(name),
                f"the PostgreSQL archive {name} is missing or not the release's")
        require(self.signed is None or self.signed.get("digest") == digest,
                f"the PostgreSQL archive {name} is not the one the signed inventory names")
        return _archive_files(archive, digest)

    def json(self, relative: str):
        return json.loads(self.read(relative), object_pairs_hook=_unique)

    def clean(self, relative: str) -> str:
        text = self.read(relative)
        files.clean(relative, text)
        return text

    def check(self, name: str, relative: str, text: str | None = None) -> str:
        """Hold ``relative`` (or ``text`` taken from it) to the linux rules for the claim ``name``."""
        text = self.read(relative) if text is None else text
        files.check_file(name, f"{self.row.label} {relative}", text, self.row, "")
        return text

    def one(self, pattern: str) -> str:
        """The one listed file of the pair's directory matching the glob ``pattern``, a harness's temporary name."""
        found = sorted(name for name in self.evidence.listed
                       if name.rpartition("/")[0] == self.directory and fnmatchcase(name.rpartition("/")[2], pattern))
        require(len(found) == 1, f"{self.directory}/{pattern} names {len(found)} listed files, not one")
        return found[0]

    def listing(self, where: str, lines: Sequence[str]) -> tuple[tuple[str, ...], frozenset[int]]:
        """The paths a mapping listing names, and the processes its lines name; every line has to be one."""
        paths, pids = [], set()
        for line in lines:
            found = self.layout.listed(line)
            require(found is not None, f"{where}: not a mapped file: {line[:120]}")
            paths.append(found[0])
            if found[1] is not None:
                pids.add(found[1])
        return tuple(paths), frozenset(pids)

    def mapped(self, where: str, paths: Sequence[str], anchor: str, required: Sequence[str],
               recorded: object) -> str:
        """Hold a listing to the mapping predicate; the bundle is where ``anchor`` is mapped from. Returns it.
        ``recorded`` is the record's ``shipped``: a listed path -> the digest of that file."""
        rules = self.layout.rules
        bundle = claims.bundle_of(where, paths, rules, anchor)
        claims.pair_bundle(where, bundle, self.layout.bundle_tail(self))
        taken = {self.layout.path_key(path): digest for path, digest in dict(recorded).items()}
        self.shipped.update(taken)
        for path in paths:
            if rules.name(path) not in self.row.loaded and rules.ships(path, bundle):
                claims.shipped(where, path, bundle, self.archive(), taken.get(path))
        unexamined: list[str] = []
        seen = claims.mapped_modules(where, paths, bundle, rules, set(self.row.loaded), unexamined)
        self.row.examined_nothing.extend(f"{self.row.label} {line}" for line in unexamined)
        claims.all_mapped(where, seen, required)
        return bundle


Check = Callable[[Pair], list[str]]  # returns the files the claim was read from


@dataclass(frozen=True)
class Run:
    """One process set of a harness: what proves its modules and engine, and the log that says the pair's run
    completed."""

    modules: Callable[[Pair], None]
    log: Callable[[Pair], str]
    engine: Callable[[Pair], None] | None = None
    memory: Callable[[Pair], None] | None = None  # the run's recorded backend peak, where its harness writes one
    nineteen_only: bool = False
    completes: str | None = None  # the name its completion line gives, where that is not the run's


@dataclass(frozen=True)
class Layout:
    directory: Callable[[str, str, str], str]  # (arch, full version, vector) -> the pair's own directory
    rules: claims.MapRules
    listed: claims.ListingLine
    # (evidence root, arch, release assets) -> the digest of the executable an engine boot has to run
    executable: Callable[[Path, str, dict[str, str]], str]
    bundle_tail: Callable[[Pair], str]  # how the path of this pair's own bundle directory ends
    path_key: Callable[[str], str]  # a path as a record wrote it -> the path as ``listed`` returns it
    probe: Callable[[Pair], object]  # the backend the probe measured
    runs: dict[str, Run]
    claims: dict[str, tuple[tuple[str | None, Check], ...]]  # claim name -> (run, check), None for no run


def own_record(run: str) -> Callable[[Pair], None]:
    """A run's own measurement: ``{"pid": backend, "mapped": [listing lines], "loaded": digests}``."""
    def check(pair: Pair) -> None:
        relative = pair.own(f"{run}-loaded.json")
        record = pair.json(relative)
        paths, pids = pair.listing(relative, record.get("mapped", ()))
        measured = claims.Measurement(record.get("pid"), paths, pids)
        claims.own_backend(relative, measured, pair.backends)
        pair.backends[run] = measured.pid
        claims.loaded_digests(relative, record.get("loaded", {}), pair.row.loaded)
        pair.mapped(relative, paths, "postgres", list(pair.row.loaded), record.get("shipped", {}))
    return check


def booted_run(run: str) -> Callable[[Pair], None]:
    """A run's engine, read from the process it booted:
    ``{"engine": executable digest, "release_version": release, "pid": engine process}``."""
    def check(pair: Pair) -> None:
        relative = pair.own(f"{run}-service.json")
        record = pair.json(relative)
        boot = claims.Boot(record.get("engine"), record.get("release_version"), record.get("pid"))
        claims.booted(relative, boot, pair.executable(), pair.row.release)
    return check


def peak_record(name: str) -> Callable[[Pair], None]:
    """The highest lifetime peak of a run's backends: ``{"peak_source": source, "peak_bytes": bytes}``."""
    def check(pair: Pair) -> None:
        relative = pair.own(name)
        record = pair.json(relative)
        claims.backend_peak(relative, record.get("peak_bytes"), record.get("peak_source"), pair.arch)
    return check


def own_file(name: str, run: str = "drills") -> tuple[str, Check]:
    """A claim the harness records only part of, or nothing for: the linux-named file in the pair's directory."""
    def check(pair: Pair) -> list[str]:
        pair.check(name, pair.own(name))
        return [pair.own(name)]
    return run, check


def align_log(pair: Pair) -> list[str]:
    """The pg_background half of the signed module claim: two backends, each with the bundle's pg_background
    mapped, no other module mapped from elsewhere, and the recorded digest."""
    relative = pair.own("align.log")
    text = pair.clean(relative)
    suffix = pg.SUFFIX[pair.arch]
    line = f"{pair.row.loaded['pg_background'].removeprefix('sha256:')}  bundle/lib/postgresql/pg_background{suffix}"

    paths = []
    for found in text.splitlines():  # every line is one of the three: a skipped one would hide a mapped file
        if entry := pair.layout.listed(found):
            paths.append(entry[0])
        else:
            require(not found.strip() or found == line or claims.SESSION.match(found) is not None,
                    f"{relative}: not a trial, a mapped file or the module's digest: {found[:120]!r}")
    # align.log has no room for a shipped library's digest; it holds to those the pair's other records took
    bundle = pair.mapped(relative, paths, "pg_background", ["pg_background"], pair.shipped)
    claims.worker_in_each_backend(relative, claims.sessions(text, pair.layout.listed),
                                  bundle + pair.layout.rules.module("pg_background"))
    require(line in text.splitlines(), f"{relative} lacks the recorded pg_background digest")
    return [relative]


def audit_move(pair: Pair) -> list[str]:
    """pg_background answers on the upgraded cluster; the AUDIT line is linux's alone."""
    relative = pair.top("audit-move.log")
    text = pair.clean(relative)
    for marker in files.UPGRADED_WORKER:
        files.has_line(relative, text, marker, f"its pass marker {marker!r}")
    return [relative]


def cell(name: str) -> tuple[None, Check]:
    def check(pair: Pair) -> list[str]:
        relative = f"{pair.cells}/{name}"
        # a cell records the executable that ran, which a windows asset only carries
        row = dataclasses.replace(pair.row, engine=pair.executable())
        files.check_file(name, f"{row.label} {relative}", pair.read(relative), row, "")
        return [relative]
    return None, check


def cohort(pair: Pair, where: str, runs: list) -> None:
    pair.check("cohort.log", where, "\n".join(json.dumps(run) for run in runs))


class Platform:
    """The gaps of one platform, gathered pair by pair."""

    def __init__(self, layout: Layout) -> None:
        self.layout = layout
        self.gaps: dict[str, None] = {}  # ordered, without repeats

    def attempt(self, label: str, action: Callable[[], object]) -> tuple[bool, object]:
        try:
            return True, action()
        except SystemExit as error:
            self.gaps[f"{label}: {str(error).removeprefix('Release held: ')}"] = None
        except files.MALFORMED as error:
            self.gaps[f"{label}: malformed or unreadable input: {type(error).__name__}: {error}"] = None
        return False, None

    def pair(self, pair: Pair, recorded: dict, areas: dict[str, tuple[tuple[str, str], ...]]) -> int:
        """Run every claim of a pair; returns the number of references checked."""
        label = pair.row.label
        identified: set[str] = set()
        # A probe without a backend is refused by its own claim; the runs are then compared with each other only.
        with contextlib.suppress(SystemExit, *files.MALFORMED):
            pair.backends["probe"] = self.layout.probe(pair)

        def identify(run: str) -> None:
            identified.add(run)
            definition = self.layout.runs[run]
            if definition.nineteen_only and not pair.nineteen:
                return
            where = f"{label} {run} run"
            self.attempt(where, lambda: definition.modules(pair))
            if definition.engine is not None:
                self.attempt(where, lambda: definition.engine(pair))
            if definition.memory is not None:
                self.attempt(where, lambda: definition.memory(pair))
            self.attempt(where, lambda: completed(pair, definition.completes or run, definition.log(pair)))

        references = 0
        for area, members in areas.items():
            expected: set[str] = set()
            complete = True
            for _, name in members:
                for run, check in self.layout.claims[name]:
                    if run is not None and run not in identified:
                        identify(run)
                    done, paths = self.attempt(f"{label} {area} {name}", lambda: check(pair))
                    complete &= done
                    expected.update(paths or ())
            ref = recorded.get("evidence", {}).get(area)
            if not isinstance(ref, str) or not ref.strip():
                self.gaps[f"{label} missing {area} evidence"] = None
                continue
            done, count = self.attempt(f"{label} {area}",
                                       lambda: _references(pair, area, ref, expected, complete=complete))
            references += count if done else 0
        self.attempt(f"{label} matrix", lambda: require(
            recorded["matrix"] == files.matrix_summary(json.loads(pair.read(f"{pair.cells}/cell.json"))),
            "the matrix summary differs from its cell"))
        return references


def completed(pair: Pair, run: str, log: str) -> None:
    line = claims.completion(run, pair.name)
    claims.completed_run(log, pair.clean(log), line, f"this pair's completion line {line!r}")


def _references(pair: Pair, area: str, ref: str, expected: set[str], *, complete: bool) -> int:
    """A row's references name exactly the files the area's claims were read from, each with its digest."""
    given: set[str] = set()
    for part in ref.split(" ; "):
        match = re.fullmatch(r"file (\S+) sha256:([0-9a-f]{64})", part.strip())
        require(match is not None, f"not a file reference with a digest: {part[:120]}")
        relative, digest = match[1], match[2]
        require(relative not in given, f"{relative} is referenced twice")
        given.add(relative)
        # A failed claim leaves its files out of ``expected``; its own gap already names it.
        require(not complete or relative in expected, f"{relative} is not {area} evidence for this pair")
        require(relative not in pair.evidence.listed or pair.evidence.listed[relative] == digest,
                f"digest mismatch: {relative}")
    missing = sorted(expected - given)
    require(not missing, f"the references are missing {', '.join(missing)}")
    return len(given)
