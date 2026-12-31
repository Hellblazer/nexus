# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.21, RDR-272; scripts/engine_qualification_evidence.py
# class: U
"""Read a native platform's evidence layout for the claims the linux-arm64 layout proves (RDR-272).

A claim keeps the name of the linux-arm64 file that carries it (``late.log``, ``cases.log``, ...). A layout
gives each name its checks: what in the native harness's files bears the claim, and, for what that harness
records nothing for, the linux-named file in the pair's directory, held to the linux rules. Every check names
the run that wrote its files; a run must record the engine it booted (engine digest and release), if it booted
one, the module digests measured in it, and logs without a failure line that report the pair's run complete.

Unlike the linux path, this one does not stop at the first refusal: it collects every gap of a platform.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Protocol

import pg_candidate_manifest as pg

import engine_qualification_files as files
from engine_qualification import _unique, require

MODES = ("inherited", "strict_order", "relaxed_order", "off")
CASES = ("sparse", "filtered", "threshold", "empty")
NOT_CHECKED = (
    "native layouts: a result file a harness writes after its own assertions is taken as their pass record",
    "native layouts: no stage status files exist; each claim is read from its own file and its run's log",
)
EXACT_STAGES = ("initial", "changed", "rebuilt")


class Listed(Protocol):
    """The pinned evidence, as ``engine_qualification_evidence.Evidence`` reads it."""

    listed: dict[str, str]

    def read(self, relative: str) -> str: ...


@dataclass
class Pair:
    """One platform and database pair, as its checks see it. A path is relative to the evidence root."""

    evidence: Listed
    arch: str
    row: files.Row
    directory: str  # the pair's own directory
    cells: str  # the pair's matrix cell directory
    ordered: str = ""
    assets: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.row.version}-{self.row.vector}"

    @property
    def nineteen(self) -> bool:
        return self.row.version.startswith("19.")

    def own(self, name: str) -> str:
        return f"{self.directory}/{name}"

    def top(self, name: str) -> str:
        return f"{self.arch}/{name}"

    def done(self, relative: str, line: str) -> None:
        """``relative`` is free of failures and has the pair's completion line: a regex that may name the pair
        as ``{key}`` (17.12-0.8.7), ``{pair}`` (17.12/0.8.7) or ``{index}`` (its place in the matrix)."""
        version = f"{self.row.version}/{self.row.vector}"
        wanted = line.replace("{key}", re.escape(self.key)).replace("{pair}", re.escape(version))
        wanted = wanted.replace("{index}", str(pg.PAIRS.index(version)))
        files.has_line(relative, self.clean(relative), wanted, "this pair's completion line")

    def read(self, relative: str) -> str:
        return self.evidence.read(relative)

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

    def modules(self, where: str, measured: object) -> None:
        require(measured == self.row.loaded, f"{where} differs from the recorded module digests")

    def engine(self, where: str, record: dict) -> None:
        require(record.get("engine") == self.row.engine, f"{where} booted another engine")
        # A record without a version names its release by the engine's digest, which is the release's asset.
        require(record.get("version") in (None, self.row.release), f"{where} is not release {self.row.release}")


Check = Callable[[Pair], list[str]]  # returns the files the claim was read from


@dataclass(frozen=True)
class Run:
    """One process set of a harness: what proves its engine and modules, and its logs, each with the line
    (``Pair.done``) that reports the pair's run complete."""

    modules: Callable[[Pair], None]
    engine: Callable[[Pair], None] | None = None
    logs: Callable[[Pair], list[tuple[str, str]]] = lambda pair: []


@dataclass(frozen=True)
class Layout:
    directory: Callable[[str, str, str], str]  # (arch, full version, vector) -> the pair's own directory
    runs: dict[str, Run]
    claims: dict[str, tuple[tuple[str | None, Check], ...]]  # claim name -> (run, check), None for no run


def loaded_file(run: str) -> Callable[[Pair], None]:
    """A run's measured module digests, in the form the linux harness writes them."""
    def check(pair: Pair) -> None:
        relative = pair.own(f"{run}-loaded.json")
        pair.modules(relative, pair.json(relative))
    return check


def service_file(run: str) -> Callable[[Pair], None]:
    """A run's engine record, ``{"engine": digest, "version": release}``."""
    def check(pair: Pair) -> None:
        relative = pair.own(f"{run}-service.json")
        record = pair.json(relative)
        require("version" in record, f"{relative} records no release")
        pair.engine(relative, record)
    return check


def own_file(name: str) -> tuple[str, Check]:
    """A claim the harness records nothing for: the linux-named file in the pair's directory."""
    def check(pair: Pair) -> list[str]:
        pair.check(name, pair.own(name))
        return [pair.own(name)]
    return "drills", check


def align_log(pair: Pair) -> list[str]:
    """The signed audit claim: its markers, pgaudit mapped from a bundle and the loaded pg_background."""
    relative = pair.own("align.log")
    text = pair.clean(relative)
    for marker in files.MARKERS["align.log"]:
        files.has_line(relative, text, marker, f"its pass marker {marker!r}")
    files.has_line(relative, text, r"[\\/]bundle[\\/]lib[\\/]postgresql[\\/]pgaudit\.(?:dylib|dll)",
                   "a pgaudit mapping from the bundle")
    suffix = pg.SUFFIX[pair.arch]
    line = f"{pair.row.loaded['pg_background'].removeprefix('sha256:')}  bundle/lib/postgresql/pg_background{suffix}"
    require(line in text.splitlines(), f"{relative} lacks the recorded pg_background digest")
    return [relative]


def audit_move(pair: Pair) -> list[str]:
    relative = pair.top("audit-move.log")
    pair.check("audit-move.log", relative)
    return [relative]


def cell(name: str) -> tuple[None, Check]:
    def check(pair: Pair) -> list[str]:
        relative = f"{pair.cells}/{name}"
        pair.check(name, relative)
        return [relative]
    return None, check


def cohort(pair: Pair, where: str, runs: list) -> None:
    pair.check("cohort.log", where, "\n".join(json.dumps(run) for run in runs))


def recalls(results: dict[str, dict], wanted: list[tuple[str, str]]) -> None:
    """Every (mode, case) of ``wanted`` present at recall 1; all the failures in one refusal."""
    bad = []
    for mode, case in wanted:
        found = results.get(mode, {}).get(case)
        if found is None:
            bad.append(f"no {mode} {case} case")
        elif found.get("recall") != 1:
            bad.append(f"{mode} {case} recall is {found.get('recall')}")
    require(not bad, ", ".join(bad))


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

        def identify(run: str) -> None:
            identified.add(run)
            definition = self.layout.runs[run]
            where = f"{label} {run} run"
            self.attempt(where, lambda: definition.modules(pair))
            if definition.engine is not None:
                self.attempt(where, lambda: definition.engine(pair))
            self.attempt(where, lambda: [pair.done(log, line) for log, line in definition.logs(pair)])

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
