#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parallel form of the 6e upgrade rehearsal (nexus-6e-parallel).

Sam's ruling of 2026-12-14: the gate may be per-start runs on different hosts whose verdicts a merge
step combines, under the same requirements as the serial run. A *part* is an ordinary
``tests/e2e/upgrade-rehearsal.sh --from-version A,B --json-out part.json`` run: it is not the gate by
itself (``--from-version`` is a non-default option, so it ends NOT THE RELEASE GATE, exit 2), and its
verdict file carries a ``part`` record (tree sha, uncommitted-change digest, candidate, engine pin, the
starts it ran, the starts the serial run would run, the host) next to ``non_default_flags``.

    upgrade_rehearsal_merge.py plan --parts 2 [--candidate X.Y.Z] [--published-versions CSV]
    upgrade_rehearsal_merge.py merge [--json-out FILE] part-1.json part-2.json ...

``plan`` prints one comma list per part for ``--from-version``. ``merge`` prints every start's step
table and the usual ``UPGRADE REHEARSAL GATE: <word> ...`` last line, and exits with its code. PASSED,
exit 0, only when all four hold:

* every start the serial run would run for this candidate is present exactly once;
* every part has the same tree sha (and the same uncommitted changes), candidate and engine pin;
* no part used a non-default option other than ``--from-version`` (the same rule as the serial run);
* every start PASSED.

A FAILED start is FAILED (exit 1) whatever else is wrong. A missing, duplicated or unexpected start, a
part that did not arrive, a mismatch, or a part from a driver that records no ``part`` is NOT RUN (exit
2): nothing about the candidate was judged on the combination, rerun the part. A non-default option on a
part whose starts all passed is NOT THE RELEASE GATE (exit 2), as in the serial run.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.util
import json
import socket
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

_DRIVER_NAME = "upgrade_rehearsal"
#: The option that makes a part a part: it is the split, never a relaxation of what is judged.
SPLIT_FLAGS: frozenset[str] = frozenset({"--from-version"})
#: What every part must agree on, with the words the NOT RUN line uses for it.
_AGREE: tuple[tuple[str, str], ...] = (
    ("tree_sha", "tree sha"),
    ("tree_diff", "uncommitted changes (digest of git diff HEAD)"),
    ("candidate", "candidate version"),
    ("target_kind", "candidate kind (built wheel or published release)"),
    ("engine_pin", "engine pin"),
    ("expected_starts", "list of starts the serial run would run"),
)
#: Relative cost of a start, for splitting them over hosts: the 7.76.0 start prepares five large
#: collections and waits for every pci_ build, about twice the others (release skill, Step 6e).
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


def part_record(
    repo: Path,
    *,
    candidate: str,
    target_kind: str,
    engine_pin: str | None,
    expected_starts: Sequence[str] | None,
    starts: Sequence[str],
) -> dict:
    """The ``part`` key of a verdict file: what ``merge`` compares across parts."""
    sha, diff = git_identity(repo)
    return {
        "tree_sha": sha,
        "tree_diff": diff,
        "candidate": candidate,
        "target_kind": target_kind,
        "engine_pin": engine_pin,
        "expected_starts": None if expected_starts is None else list(expected_starts),
        "starts": list(starts),
        "host": socket.gethostname().split(".")[0],
    }


# --- the split ---------------------------------------------------------------------------------


def start_weight(start: str) -> int:
    return PRE_PCI_WEIGHT if _driver().start_kind(start) == "pre-pci" else DEFAULT_WEIGHT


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


# --- the merge -----------------------------------------------------------------------------------


@dataclasses.dataclass
class Merged:
    word: str
    code: int
    text: str
    combined: dict


def _short(value: object) -> str:
    return str(value)[:12] if isinstance(value, str) and len(value) > 24 else json.dumps(value)


def _load_part(path: Path) -> tuple[dict | None, str | None]:
    if not path.is_file():
        return None, f"{path.name}: no verdict file (that part's run ended without one: rerun it)"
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
    return data, None


def merge(paths: Sequence[Path]) -> Merged:
    """Combine the verdict files of the parts into one gate answer."""
    drv = _driver()
    problems: list[str] = []
    parts: list[tuple[str, dict]] = []
    for path in paths:
        data, problem = _load_part(Path(path))
        if problem:
            problems.append(problem)
        elif data is not None:
            parts.append((Path(path).name, data))

    # what the parts must agree on
    seen: dict[str, dict[str, list[str]]] = {key: {} for key, _ in _AGREE}
    for label, data in parts:
        for key, _ in _AGREE:
            seen[key].setdefault(json.dumps(data["part"].get(key)), []).append(label)
    for key, words in _AGREE:
        values = seen[key]
        if key in ("tree_sha", "candidate") and "null" in values:
            problems.append(f"{', '.join(values['null'])}: no {words} recorded")
        if len(values) > 1:
            shown = "; ".join(f"{_short(json.loads(v))} in {', '.join(who)}" for v, who in values.items())
            problems.append(f"the parts differ in {words}: {shown}")

    # which starts, each exactly once
    expected: list[str] = []
    for _, data in parts:
        if isinstance(data["part"].get("expected_starts"), list):
            expected = data["part"]["expected_starts"]
            break
    if parts and not expected:
        problems.append("no part recorded the starts the serial run would run for this candidate")
    runs: dict[str, list[tuple[str, dict]]] = {}
    for label, data in parts:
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

    ordered: list[dict] = [runs[s][0][1] for s in expected if s in runs]
    ordered += [found[0][1] for s, found in runs.items() if s not in expected]
    flags: list[str] = []
    for _, data in parts:
        for flag in data.get("non_default_flags") or []:
            if flag not in SPLIT_FLAGS and flag not in flags:
                flags.append(flag)
    failed = any(r.get("state") == "FAILED" for found in runs.values() for _, r in found)

    if failed:
        # a candidate that failed is FAILED whatever else is wrong with the combination
        line = drv.gate_result(ordered, flags)[1]
        if problems:
            line += f" (merge: {'; '.join(problems)})"
        word, code = "FAILED", drv.EXIT_FAILED
    elif problems:
        word, code = "NOT RUN", drv.EXIT_NOT_RUN
        line = f"{drv.GATE_MARK} NOT RUN: the parts do not make one gate run: {'; '.join(problems)}"
    else:
        word, line, code = drv.gate_result(ordered, flags)

    lines: list[str] = []
    for run in ordered:
        lines.append(drv.format_table(run))
        lines.append("")
    lines.append("== combined ==")
    lines.extend(drv.verdict_line(r) for r in ordered)
    for label, data in parts:
        p = data["part"]
        lines.append(
            f"part {label}: host {p.get('host')}, tree {_short(p.get('tree_sha'))}, "
            f"starts {', '.join(p.get('starts') or []) or 'none'}"
        )
    lines.append(line)
    first = parts[0][1]["part"] if parts else {}
    combined = {
        "passed": word == "PASSED",
        "result": word,
        "exit_code": code,
        "non_default_flags": flags,
        "runs": ordered,
        "parallel": {
            "parts": [label for label, _ in parts],
            "problems": problems,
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
    for part in partition(starts, args.parts):
        sys.stdout.write(",".join(part) + "\n")
    return 0


def _merge(args: argparse.Namespace) -> int:
    result = merge(args.verdicts)
    sys.stdout.write(result.text)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result.combined, indent=2, sort_keys=True) + "\n")
    return result.code


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    plan = sub.add_parser("plan", help="print one --from-version list per part")
    plan.add_argument("--parts", type=int, default=2, help="how many hosts (default 2)")
    plan.add_argument("--candidate", help="candidate version (default: this tree's pyproject version)")
    plan.add_argument("--published-versions", help="comma-separated override for the PyPI listing (offline)")
    plan.set_defaults(run=_plan)
    mrg = sub.add_parser("merge", help="combine the parts' verdict files into the gate's answer")
    mrg.add_argument("verdicts", nargs="+", type=Path, help="each part's --json-out file")
    mrg.add_argument("--json-out", type=Path, help="write the combined verdict here")
    mrg.set_defaults(run=_merge)
    args = ap.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
