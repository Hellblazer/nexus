#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parallel form of the 6e upgrade rehearsal (nexus-6e-parallel).

Sam's ruling of 2026-12-14: the gate may be per-start runs on different hosts whose verdicts a merge
step combines, under the same requirements as the serial run. A *part* is an ordinary
``tests/e2e/upgrade-rehearsal.sh --from-version A,B --json-out part.json --run-id ID`` run: it is not the
gate by itself (``--from-version`` is a non-default option, so it ends NOT THE RELEASE GATE, exit 2), and
its verdict file carries a ``part`` record (tree sha, uncommitted-change digest, candidate, wheel content
digest, engine pin, run id, the starts it ran, the starts the serial run would run, the host) next to
``non_default_flags``. Beside ``part-N.json`` the parallel script leaves ``part-N.out`` (the part's whole
output) and ``part-N.rc`` (its lab-remote exit code): the wrapper's own verdict, which the merge reads,
because the serial wrapper fails a run (a surviving postmaster, a failed wheel build, a driver with no gate
line) that its verdict.json does not show.

    upgrade_rehearsal_merge.py plan --parts 2 [--candidate X.Y.Z] [--published-versions CSV]
    upgrade_rehearsal_merge.py plan --per-start --hosts 3 [--slots 3,1,1] [--candidate X.Y.Z] [--published-versions CSV]
    upgrade_rehearsal_merge.py merge [--run-id ID] [--expect-starts CSV] [--worktree DIR] [--json-out FILE] part-1.json ...

``plan`` prints one comma list per part for ``--from-version``; with ``--per-start`` it prints one
``<host index> <start> <seconds>`` line per start (one part per start, ``seconds`` the weight the placement used;
``--slots 3,1,1`` is how many parts the plan puts on each host: longest start first, each to the first host with
a free slot, and a second round by the same rule when the starts outnumber the slots, said on one ``#`` line).
Slots are placement only: every part is dispatched at once. ``merge`` prints every start's step
table and the usual ``UPGRADE REHEARSAL GATE: <word> ...`` last line, and exits with its code. PASSED,
exit 0, only when all of these hold:

* every part ended with lab-remote exit exactly 2 and a last gate line of NOT THE RELEASE GATE (a clean
  part: its starts passed under ``--from-version`` alone);
* every start the serial run would run for this candidate is present exactly once (and, with
  ``--expect-starts``, that list is the one the caller planned);
* every part has the same tree sha, uncommitted changes, candidate, wheel content digest, engine pin and
  run id (and ``--run-id``, when given, is that run id);
* no part used a non-default option other than ``--from-version`` (the same rule as the serial run);
* every start's state is PASSED;
* with ``--worktree``, that worktree's tree (HEAD and uncommitted changes) is the tree every part ran: a
  code change after the run voids it.

FAILED (exit 1): a start FAILED, or a part ended with exit 1 or a FAILED gate line, whatever its
verdict.json says (exit 1 with no verdict is FAILED). NOT RUN (exit 2): a missing, duplicated, unexpected
or unknown-state start, a pending ceiling, a part that left no exit code or no verdict (exit 98, 137, an
ssh drop 255, a failed fetch), a mismatch: nothing about the candidate was judged on the combination,
rerun the part. A non-default option on parts that otherwise pass is NOT THE RELEASE GATE (exit 2), as in
the serial run. The last line and the exit code always name the same word.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.util
import json
import re
import socket
import subprocess
import sys
import tomllib
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path

_DRIVER_NAME = "upgrade_rehearsal"
#: The option that makes a part a part: it is the split, never a relaxation of what is judged.
SPLIT_FLAGS: frozenset[str] = frozenset({"--from-version"})
#: What every part must agree on, with the words the NOT RUN line uses for it.
_AGREE: tuple[tuple[str, str], ...] = (
    ("run_id", "run id"),
    ("tree_sha", "tree sha"),
    ("tree_diff", "uncommitted changes (digest of git diff HEAD)"),
    ("candidate", "candidate version"),
    ("target_kind", "candidate kind (built wheel or published release)"),
    ("wheel_content_sha256", "wheel contents (sha256 over the files in the wheel)"),
    ("engine_pin", "engine pin"),
    ("expected_starts", "list of starts the serial run would run"),
)
#: A part is clean only with this wrapper exit and this last gate word: the starts passed under
#: ``--from-version`` alone, so the wrapper called the run not the gate.
CLEAN_RC, CLEAN_WORD = 2, "NOT THE RELEASE GATE"
_GATE_LINE = re.compile(
    r"^UPGRADE REHEARSAL GATE: (PASSED|FAILED|NOT RUN|NOT THE RELEASE GATE)\b.*$", re.M
)
#: Relative cost of a start, for splitting them over hosts: the 7.76.0 start prepares five large
#: collections and waits for every pci_ build, about twice the others (release skill, Step 6e). It is no longer a
#: default start (nexus-uy54u) and only weighs a part someone names with ``--from-version 7.76.0``; the last 7.x is not one either.
PRE_PCI_WEIGHT, DEFAULT_WEIGHT = 2, 1


def _driver():
    """The driver module beside this script, loaded by path (``scripts/`` is not on ``sys.path``)."""
    if _DRIVER_NAME in sys.modules and hasattr(sys.modules[_DRIVER_NAME], "gate_result"):
        return sys.modules[_DRIVER_NAME]
    main = sys.modules.get("__main__")
    if main is not None and hasattr(main, "gate_result") and hasattr(main, "resolve_from_versions"):
        return main
    spec = importlib.util.spec_from_file_location(
        _DRIVER_NAME, Path(__file__).resolve().with_name(f"{_DRIVER_NAME}.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_DRIVER_NAME] = module
    spec.loader.exec_module(module)
    return module


# --- what a part records -----------------------------------------------------------------------


def git_identity(repo: Path) -> tuple[str | None, str | None]:
    """(HEAD sha, sha256 of ``git diff HEAD`` or "" when the tracked files are clean) of the tree the run
    was built from; (None, None) when git cannot say (no ``.git`` in the copy). Untracked files are not
    part of it: the wheel is built from what git lists."""

    def git(*args: str) -> str | None:
        try:
            cp = subprocess.run(
                ["git", "-C", str(repo), *args], capture_output=True, check=False, timeout=60
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return cp.stdout.decode("utf-8", "replace") if cp.returncode == 0 else None

    sha = git("rev-parse", "HEAD")
    diff = git("diff", "HEAD", "--no-ext-diff")
    if sha is None or not sha.strip() or diff is None:
        return None, None
    return sha.strip(), hashlib.sha256(diff.encode()).hexdigest() if diff else ""


def wheel_content_sha256(wheel: Path) -> str | None:
    """sha256 over the names, mode bits and contents of the files in the wheel, in name order. Two builds of one
    tree on two hosts differ in zip timestamps and compression, so the bytes of the wheel itself are
    not compared; None when the wheel cannot be read."""
    try:
        with zipfile.ZipFile(wheel) as z:
            h = hashlib.sha256()
            for info in sorted(z.infolist(), key=lambda i: i.filename):
                mode = (info.external_attr >> 16).to_bytes(4, "big")
                h.update(info.filename.encode() + b"\0" + mode + hashlib.sha256(z.read(info)).digest())
            return h.hexdigest()
    except (OSError, zipfile.BadZipFile):
        return None


def part_record(
    repo: Path,
    args: argparse.Namespace,
    *,
    candidate: str,
    engine_pin: str | None,
    published: Sequence[str],
    versions: Sequence[str],
) -> dict:
    """The ``part`` key of a verdict file: what ``merge`` compares across parts. ``args`` is the driver's
    parsed command line (``target_wheel``, ``run_id``); ``versions`` the starts this run ran."""
    drv = _driver()
    sha, diff = git_identity(repo)
    try:
        serial: list[str] | None = drv.resolve_from_versions("both", published, candidate=candidate)
    except drv.RehearsalError:
        serial = None
    wheel = args.target_wheel
    return {
        "run_id": args.run_id,
        "tree_sha": sha,
        "tree_diff": diff,
        "candidate": candidate,
        "target_kind": "wheel" if wheel is not None else "release",
        "wheel_content_sha256": wheel_content_sha256(wheel.resolve()) if wheel is not None else None,
        "engine_pin": engine_pin,
        "expected_starts": serial,
        "starts": list(versions),
        "host": socket.gethostname().split(".")[0],
    }


# --- the split ---------------------------------------------------------------------------------


def start_weight(start: str) -> int:
    return PRE_PCI_WEIGHT if _driver().start_kind(start) == "pre-pci" else DEFAULT_WEIGHT


#: Approximate seconds of one start on a lab-m host, for placing one part per start (``pre-pci`` only for a named 7.76.0): the totals of the five starts of
#: run 144dd14eb722-20261216-170726 with the seed restored from cache (T2 ``nexus/upgrade-rehearsal-time-breakdown-
#: 2026-12-16``): 7.76.0 927 s, the last 7.x (7.99.0) 823 s, 8.2.0 541 s, 8.2.0+engine-first 484 s, and the newest-below
#: start (8.10.1, with ``nx upgrade`` at 6 s) about 100 s once its seed is a hit. Only the order and rough ratios matter.
PLAN_SECONDS: dict[str, int] = {"pre-pci": 930, "last-7x": 820, "old-bundle": 540, "old-bundle+engine-first": 485, "newest-below": 100}


def plan_weight(start: str) -> int:
    drv = _driver()
    kind = drv.start_kind(start)
    if kind in ("pre-pci", "last-7x"):
        return PLAN_SECONDS[kind]
    base, variant = drv.split_start(start)
    if base == drv.OLD_BUNDLE_VERSION:
        return PLAN_SECONDS["old-bundle+engine-first" if variant else "old-bundle"]
    return PLAN_SECONDS["newest-below"]


def rounds(starts: int, slots: Sequence[int]) -> int:
    """How many passes over the slots ``starts`` parts take."""
    return -(-starts // sum(slots))


def assign(
    starts: Sequence[str], slots: Sequence[int], weight: Callable[[str], int] | None = None
) -> list[int]:
    """The host index of each start (in the order given). ``slots[i]`` is how many parts the plan puts on host ``i``
    before it uses a later host: it is placement only, and every part is dispatched at once. Longest start first,
    each to the first host, in the order given, that has a free slot; when every slot is taken a second round starts
    with the slots free again, by the same rule. The first hosts are the preferred ones, so the longest starts land
    there."""
    weight = weight or plan_weight
    if not slots or min(slots) < 1:
        raise ValueError("every host needs at least one slot")
    used = [0] * len(slots)
    got = [0] * len(starts)
    for pos in sorted(range(len(starts)), key=lambda p: -weight(starts[p])):
        if all(u >= c for u, c in zip(used, slots, strict=True)):
            used = [0] * len(slots)
        i = next(i for i, (u, c) in enumerate(zip(used, slots, strict=True)) if u < c)
        got[pos] = i
        used[i] += 1
    return got


def partition(
    starts: Sequence[str], parts: int, weight: Callable[[str], int] | None = None
) -> list[list[str]]:
    """``starts`` over ``parts`` hosts, balanced by time: longest first, each to the least loaded part
    (the lowest index on a tie). Every start lands in exactly one part, none is empty, each part keeps
    the serial order."""
    weight = weight or start_weight
    n = max(1, min(parts, len(starts)))
    loads = [0] * n
    got: list[list[str]] = [[] for _ in range(n)]
    for start in sorted(starts, key=lambda s: -weight(s)):
        i = loads.index(min(loads))
        got[i].append(start)
        loads[i] += weight(start)
    order = {s: i for i, s in enumerate(starts)}
    return [sorted(p, key=order.__getitem__) for p in got]


# --- the wrapper's own outcome for a part ----------------------------------------------------------


@dataclasses.dataclass
class Outcome:
    rc: int | None
    line: str | None  # the last "UPGRADE REHEARSAL GATE:" line of the part's output

    @property
    def word(self) -> str | None:
        m = _GATE_LINE.match(self.line or "")
        return m.group(1) if m else None


def read_outcome(verdict: Path) -> Outcome:
    """``part-N.rc`` (the lab-remote exit code) and the last gate line of ``part-N.out``, beside
    ``part-N.json``. Either may be absent."""
    rc: int | None = None
    try:
        rc = int(verdict.with_suffix(".rc").read_text().strip())
    except (OSError, ValueError):
        pass
    line: str | None = None
    try:
        text = verdict.with_suffix(".out").read_text(errors="replace")
        lines = [m.group(0) for m in _GATE_LINE.finditer(text)]
        line = lines[-1] if lines else None
    except OSError:
        pass
    return Outcome(rc, line)


def classify(outcome: Outcome, label: str) -> tuple[str, str]:
    """("clean" | "failed" | "notrun", why). FAILED is the wrapper's own: exit 1 or a FAILED line fails the
    part whatever its verdict file says, a verdict or not. Anything that is not exit 2 with a
    NOT THE RELEASE GATE line is not a judgement of the candidate (98, 137, 255, a failed fetch)."""
    said = outcome.line or "no gate line"
    if outcome.rc == 1 or outcome.word == "FAILED":
        return "failed", f"{label} ended with exit {outcome.rc}: {said}"
    if outcome.rc is None:
        return "notrun", f"{label}: no exit code recorded ({Path(label).with_suffix('.rc').name})"
    if outcome.rc == CLEAN_RC and outcome.word == CLEAN_WORD:
        return "clean", said
    return "notrun", (
        f"{label} ended with exit {outcome.rc}, last gate line: {said} "
        "(an infrastructure outcome, not a judgement: rerun the part)"
    )


# --- the merge -----------------------------------------------------------------------------------


@dataclasses.dataclass
class Merged:
    word: str
    code: int
    text: str
    combined: dict


def _short(value: object) -> str:
    return str(value)[:12] if isinstance(value, str) and len(value) > 24 else json.dumps(value)


def _changes(diff: object) -> str:
    return "no uncommitted changes" if diff == "" else f"uncommitted changes {_short(diff)[:12]}"


def _load_part(path: Path) -> tuple[dict | None, str | None]:
    if not path.is_file():
        return None, f"{path.name}: no verdict file"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return None, f"{path.name}: unreadable verdict ({exc})"
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        return None, f"{path.name}: not a rehearsal verdict"
    if not isinstance(data.get("part"), dict):
        return None, (
            f"{path.name}: no part record (written by a driver that predates the parallel form: "
            "rerun the part)"
        )
    try:
        _check_shape(data)
    except Exception as exc:  # noqa: BLE001 - any shape the merge cannot read is a malformed part, never a traceback
        return None, f"{MALFORMED}{path.name}: {type(exc).__name__}: {exc}"
    return data, None


MALFORMED = "malformed part "


def _check_shape(data: dict) -> None:
    """Raise on a verdict file the merge cannot read: a run that is not a dict, with no from_version or
    state, that the driver's own table and line cannot print, or a part record of the wrong types."""
    drv = _driver()
    for run in data["runs"]:
        if not isinstance(run, dict) or not isinstance(run.get("from_version"), str) or not run["from_version"]:
            raise ValueError("a run without a from_version")
        if not isinstance(run.get("state"), str):
            raise ValueError(f"run {run['from_version']} has no state")
        drv.format_table(run)
        drv.verdict_line(run)
    part = data["part"]
    for key in ("expected_starts", "starts"):
        value = part.get(key)
        if value is not None and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ValueError(f"part.{key} is not a list of strings")
    flags = data.get("non_default_flags")
    if flags is not None and not (isinstance(flags, list) and all(isinstance(f, str) for f in flags)):
        raise ValueError("non_default_flags is not a list of strings")


def merge(
    paths: Sequence[Path],
    *,
    run_id: str | None = None,
    expect_starts: Sequence[str] | None = None,
    worktree: Path | None = None,
) -> Merged:
    """Combine the verdict files of the parts into one gate answer."""
    drv = _driver()
    problems: list[str] = []  # NOT RUN reasons
    failures: list[str] = []  # FAILED reasons that are not a start's own
    parts: list[tuple[str, dict, Outcome]] = []
    summary: list[dict] = []
    malformed: list[str] = []  # a verdict file the merge could not read
    for path in map(Path, paths):
        outcome = read_outcome(path)
        kind, why = classify(outcome, path.name)
        data, problem = _load_part(path)
        if problem and problem.startswith(MALFORMED):
            malformed.append(problem)
        entry = {"part": path.name, "rc": outcome.rc, "outcome": kind, "gate_line": outcome.line}
        summary.append(entry)
        if kind == "failed":
            failures.append(why)
        elif kind == "notrun":
            problems.append(why)
        if data is None:
            if problem and problem.startswith(MALFORMED):
                problems.append(problem)
            elif kind == "clean":  # the part ended well and its verdict never arrived: a failed fetch
                problems.append(f"{problem} (the part ended cleanly: its fetch failed)")
            continue
        if SPLIT_FLAGS - set(data.get("non_default_flags") or []):
            problems.append(
                f"{path.name}: its non_default_flags lack --from-version (a part runs with it; "
                "a full or hand-made run is not a part)"
            )
        entry.update(
            host=data["part"].get("host"),
            starts=data["part"].get("starts"),
            tree_sha=data["part"].get("tree_sha"),
            wheel_content_sha256=data["part"].get("wheel_content_sha256"),
        )
        parts.append((path.name, data, outcome))

    # what the parts must agree on
    seen: dict[str, dict[str, list[str]]] = {key: {} for key, _ in _AGREE}
    for label, data, _ in parts:
        for key, _ in _AGREE:
            seen[key].setdefault(json.dumps(data["part"].get(key)), []).append(label)
    for key, words in _AGREE:
        values = seen[key]
        # the identity of the run and of the tree is always needed; the wheel and engine pin are for a built wheel
        needed = key in ("run_id", "tree_sha", "candidate") or (
            key in ("wheel_content_sha256", "engine_pin")
            and any(d["part"].get("target_kind") == "wheel" for _, d, _ in parts)
        )
        if needed and "null" in values:
            problems.append(f"{', '.join(values['null'])}: no {words} recorded")
        if len(values) > 1:
            shown = "; ".join(f"{_short(json.loads(v))} in {', '.join(who)}" for v, who in values.items())
            problems.append(f"the parts differ in {words}: {shown}")
    if run_id is not None:
        for label, data, _ in parts:
            if data["part"].get("run_id") != run_id:
                problems.append(
                    f"{label} belongs to run {_short(data['part'].get('run_id'))}, not {_short(run_id)} (a stale file)"
                )

    # the tree the parts ran must still be this worktree's: a code change after the run voids it
    if worktree is not None and parts:
        now = git_identity(worktree)
        ran = (parts[0][1]["part"].get("tree_sha"), parts[0][1]["part"].get("tree_diff"))
        if now == (None, None):
            problems.append(f"cannot read the tree of {worktree}: the run cannot be tied to it")
        elif now != ran:
            problems.append(
                f"the parts ran tree {_short(ran[0])} ({_changes(ran[1])}) and this worktree is now at "
                f"{_short(now[0])} ({_changes(now[1])}): a code change after the run voids it"
            )

    # which starts, each exactly once
    expected: list[str] = []
    for _, data, _ in parts:
        if isinstance(data["part"].get("expected_starts"), list):
            expected = data["part"]["expected_starts"]
            break
    if parts and not expected:
        problems.append("no part recorded the starts the serial run would run for this candidate")
    if expect_starts is not None and sorted(expect_starts) != sorted(expected):
        problems.append(
            f"the starts planned ({', '.join(expect_starts)}) are not the starts the parts say the serial "
            f"run would run ({', '.join(expected) or 'none'})"
        )
    runs: dict[str, list[tuple[str, dict]]] = {}
    for label, data, _ in parts:
        for run in data["runs"]:
            runs.setdefault(str(run.get("from_version")), []).append((label, run))
    missing = [s for s in expected if s not in runs]
    if parts and missing:
        problems.append(f"missing start(s) {', '.join(missing)}")
    for start, found in runs.items():
        if len(found) > 1:
            problems.append(f"start {start} ran twice ({', '.join(label for label, _ in found)})")
        if expected and start not in expected:
            problems.append(f"start {start} is not a start of this candidate's gate ({', '.join(expected)})")
    every = [r for s in expected for _, r in runs.get(s, [])]
    every += [r for s, found in runs.items() if s not in expected for _, r in found]
    for r in every:
        if r.get("state") not in ("PASSED", "FAILED", "PENDING"):
            problems.append(f"start {r.get('from_version')} has state {r.get('state')!r}, not PASSED")

    ordered: list[dict] = [runs[s][0][1] for s in expected if s in runs]
    ordered += [found[0][1] for s, found in runs.items() if s not in expected]
    flags: list[str] = []
    for _, data, _ in parts:
        for flag in data.get("non_default_flags") or []:
            if flag not in SPLIT_FLAGS and flag not in flags:
                flags.append(flag)
    run_failed = any(r.get("state") == "FAILED" for r in every)

    if run_failed or failures:
        # a candidate that failed is FAILED whatever else is wrong with the combination; the line is built
        # from every run (a duplicate's failed copy too) and from the parts the wrapper failed
        if run_failed:
            line = drv.gate_result(every, flags)[1]
            if failures:
                line += f"; {'; '.join(failures)}"
        else:
            line = f"{drv.GATE_MARK} FAILED: {'; '.join(failures)}"
        if problems:
            line += f" (merge: {'; '.join(problems)})"
        word, code = "FAILED", drv.EXIT_FAILED
    elif problems:
        word, code = "NOT RUN", drv.EXIT_NOT_RUN
        line = f"{drv.GATE_MARK} NOT RUN: the parts do not make one gate run: {'; '.join(problems)}"
        if malformed:
            others = [p for p in problems if p not in malformed]
            line = f"{drv.GATE_MARK} NOT RUN: {malformed[0]}" + (f" (also: {'; '.join(others)})" if others else "")
    else:
        word, line, code = drv.gate_result(ordered, flags)
    if word == "PASSED" and any(r.get("state") != "PASSED" for r in every):  # cannot happen; never print it
        word, code = "FAILED", drv.EXIT_FAILED
        line = f"{drv.GATE_MARK} FAILED: a start that did not pass reached the PASSED line"

    lines: list[str] = []
    for run in ordered:
        lines.append(drv.format_table(run))
        lines.append("")
    lines.append("== combined ==")
    lines.extend(drv.verdict_line(r) for r in ordered)
    for e in summary:
        lines.append(
            f"part {e['part']}: host {e.get('host')}, tree {_short(e.get('tree_sha'))}, "
            f"lab-remote exit {e['rc']} ({e['outcome']}), "
            f"starts {', '.join(e.get('starts') or []) or 'none'}, wheel {_short(e.get('wheel_content_sha256'))}"
        )
    first = parts[0][1]["part"] if parts else {}
    lines.append(
        f"tree {_short(first.get('tree_sha'))} ({_changes(first.get('tree_diff'))}), run {_short(first.get('run_id'))}"
    )
    lines.append(line)
    combined = {
        "passed": word == "PASSED",
        "result": word,
        "exit_code": code,
        "non_default_flags": flags,
        "runs": ordered,
        "parallel": {
            "parts": summary,
            "problems": problems + failures,
            "run_id": first.get("run_id"),
            "tree_sha": first.get("tree_sha"),
            "tree_diff": first.get("tree_diff"),
            "candidate": first.get("candidate"),
            "expected_starts": expected,
        },
    }
    return Merged(word=word, code=code, text="\n".join(lines) + "\n", combined=combined)


# --- command line --------------------------------------------------------------------------------


def _candidate_from_tree() -> str:
    with (Path(__file__).resolve().parent.parent / "pyproject.toml").open("rb") as f:
        return str(tomllib.load(f)["project"]["version"])


def _plan(args: argparse.Namespace) -> int:
    drv = _driver()
    candidate = args.candidate or _candidate_from_tree()
    try:
        published = (
            args.published_versions.split(",")
            if args.published_versions
            else drv.fetch_published_versions()
        )
        starts = drv.resolve_from_versions("both", published, candidate=candidate)
    except drv.RehearsalError as exc:
        sys.stderr.write(f"upgrade rehearsal plan: {exc}\n")
        return 2
    if args.per_start:
        if not args.hosts:
            sys.stderr.write("upgrade rehearsal plan: --per-start needs --hosts N\n")
            return 2
        try:
            slots = [int(x) for x in args.slots.split(",")] if args.slots else [1] * args.hosts
            if len(slots) != args.hosts or min(slots) < 1:
                raise ValueError
        except ValueError:
            sys.stderr.write(f"upgrade rehearsal plan: --slots needs {args.hosts} positive numbers, one per host\n")
            return 2
        for start, host in zip(starts, assign(starts, slots), strict=True):
            sys.stdout.write(f"{host} {start} {plan_weight(start)}\n")
        if rounds(len(starts), slots) > 1:
            sys.stdout.write(
                f"# {len(starts)} starts over {sum(slots)} slots: a second round of placement put more parts on a "
                f"host than it has slots\n"
            )
        return 0
    for part in partition(starts, args.parts):
        sys.stdout.write(",".join(part) + "\n")
    return 0


def _merge(args: argparse.Namespace) -> int:
    drv = _driver()
    expect = args.expect_starts.split(",") if args.expect_starts else None
    try:
        result = merge(args.verdicts, run_id=args.run_id, expect_starts=expect, worktree=args.worktree)
    except Exception as exc:  # noqa: BLE001 - an input the merge did not foresee is a NOT RUN, never a traceback
        sys.stdout.write(f"{drv.GATE_MARK} NOT RUN: malformed part: {type(exc).__name__}: {exc}\n")
        return drv.EXIT_NOT_RUN
    if args.json_out:
        # the combined verdict is written before the gate line is printed; a write that fails is not a pass
        try:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(result.combined, indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            why = f"could not write the combined verdict {args.json_out}: {exc}"
            body = result.text.rstrip("\n").splitlines()
            if result.word == "FAILED":  # a failure is never softened by a write error
                line = f"{body[-1]} (merge: {why})"
                code = result.code
            else:
                line = f"{drv.GATE_MARK} NOT RUN: {why}"
                code = drv.EXIT_NOT_RUN
            sys.stdout.write("\n".join([*body[:-1], line]) + "\n")
            return code
    sys.stdout.write(result.text)
    return result.code


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    plan = sub.add_parser("plan", help="print one --from-version list per part")
    plan.add_argument("--parts", type=int, default=2, help="how many hosts (default 2)")
    plan.add_argument(
        "--per-start", action="store_true",
        help="one part per start: print '<host index> <start> <seconds>' per start, in the serial order (needs --hosts)",
    )
    plan.add_argument("--hosts", type=int, help="with --per-start: how many hosts the parts are spread over")
    plan.add_argument("--slots", help="with --per-start: how many parts the plan puts on each host before a later one, a comma list of --hosts numbers (default 1 each)")
    plan.add_argument("--candidate", help="candidate version (default: this tree's pyproject version)")
    plan.add_argument("--published-versions", help="comma-separated override for the PyPI listing (offline)")
    plan.set_defaults(run=_plan)
    mrg = sub.add_parser("merge", help="combine the parts' verdict files into the gate's answer")
    mrg.add_argument("verdicts", nargs="+", type=Path, help="each part's --json-out file (part-N.rc and part-N.out beside it)")
    mrg.add_argument("--run-id", help="the run id every part was given; a part of another run is refused")
    mrg.add_argument("--expect-starts", help="comma list of the starts planned; the parts must name the same list")
    mrg.add_argument(
        "--worktree", type=Path, help="the worktree the run was started from; NOT RUN unless its tree "
        "(HEAD and uncommitted changes) is the one every part ran"
    )
    mrg.add_argument("--json-out", type=Path, help="write the combined verdict here")
    mrg.set_defaults(run=_merge)
    args = ap.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
