#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a pass/fail pytest check in report mode (RDR-258 Phase 1, nexus-2jomg.2).

    python3 scripts/class_a_report.py --name <check> --min-tests <n> [--require PREFIX=N ...] [--require-from-ci] [--items-out FILE]
        [--summary FILE] [--surefire DIR] -- <pytest command...>

A class-A check with no value and no alarm line (the docs-reference-rot test, module_seam) never fails develop. This wraps
the pytest command that runs it: the command's output streams as usual, then every failing test is listed with its node id
and its message (a census names its offenders in the message), once as an Actions ``::warning::`` annotation and once in the job
summary, and the exit is 0.

Failure text. After the item lines, a ``CLASS_A_FAIL_BLOCK <n>`` line and ``n`` ``CLASS_A_FAIL <node id><TAB><its assertion text on one line, at most 4000
characters, control characters turned to spaces><TAB><the distinct path-like tokens of the WHOLE text>`` lines (prefixes that ``CLASS_A_ITEM `` readers do not
match). This is how a reader learns which files a failure names when the item is the test's own node id: the push job (``scripts/class_a_bg.py``) marks such an
item ``[in a file you changed]`` when a path the push changed is one of the tokens. A reader takes the lines after the LAST block marker only: a failing test's
own output cannot inject one.

Items. Each failing test yields one ``CLASS_A_ITEM <check> <id>[<TAB><detail>]`` line on stdout and one row of the
``--items-out`` JSON (the job uploads it: the 2-week review and the 60-day guard-catch rule read it). ``<check>`` is
the test file's stem. ``<id>`` is what the test's message lists, one line each: a ``CLASS_A_ITEM <id>[<TAB><detail>]`` line the
test wrote itself (the census lists every offender this way, uncapped), else a ``path:line: detail`` line (the
docs-reference-rot and module_seam messages); a failing test whose message lists none is its own item, by node id.

It exits 1 only when the report examined too little to mean anything: pytest crashed or was interrupted (a
collection error, a usage error), exited 1 with no failing test (a crash is not a report), the command could not
start, the junit file is missing, fewer than ``--min-tests`` tests passed or failed, or a ``--require PREFIX=N``
is not met: at least N tests whose node id starts with PREFIX must have passed or failed. A PREFIX is written without the ``.py``
(``tests/test_x::test_name``): a CI step that names ``tests/test_x.py`` reads as a script the step runs, to the lab-entry sweep. ``--require`` is the
floor of one check, so a check that vanishes cannot hide behind another's tests. A pass over nothing is not a
report (the nexus-moht0 doctrine); a skipped test and a test that errored at setup examined nothing, so neither
counts. The first line of the report always says how many tests passed, failed and skipped (and errored).

Java gates. ``--surefire DIR`` reads a JUnit run the same way: the command (``./mvnw -q test -Dgroups=class_a ...``) runs as given, with no
``--junitxml`` added, then every ``TEST-*.xml`` surefire wrote into DIR is read (a directory with none is a crash, not a report). A test's node id
is ``<fully qualified class>::<method>``, so a ``--require`` PREFIX is a class name (``dev.nexus.service.db.TenantKeyedStateGateTest=4``), and the
check an item belongs to is the class's simple name. Everything else, the listing, the summary and the exit codes, is as for pytest; the run's
own exit code is mvn's (1 for a red test or a build failure).

``--require-from-ci`` adds the floors of the ``test-class-a-report`` step of the current directory's ci.yml for the class_a test files the command
names (``_push_check_class_a.floors_for_args``): the push job's hand-run line uses it, where the floors written out would not fit in a mail.

The summary goes to ``--summary``, else to ``$GITHUB_STEP_SUMMARY`` when set, else nowhere.

STANDARD LIBRARY ONLY, python3 >= 3.11: it runs before any project environment exists.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

#: Lines of one item's message kept in the log and the summary; the rest is counted ("... N more lines").
MAX_MESSAGE_LINES = 60
MAX_MESSAGE_CHARS = 6000
#: One annotation: the Actions UI cuts a longer message anyway, and the full text is in the log and the summary.
ANNOTATION_CHARS = 1200
ITEM_TOKEN = "CLASS_A_ITEM"
#: ``CLASS_A_FAIL <node id><TAB><the assertion text on one line>``: one per failing test, after the item lines, so a reader can see which files the
#: failure names even when an item is the test's own node id (the push job marks an item by the changed paths it finds there). Not an item line.
FAIL_TOKEN = "CLASS_A_FAIL"
#: ``CLASS_A_FAIL_BLOCK <n>``, printed once right before the ``n`` ``CLASS_A_FAIL`` lines, so a reader takes those lines and no others: a failing test's own output
#: can start a line with ``CLASS_A_FAIL``, but it is printed before this block, and the reader uses the LAST marker.
FAIL_BLOCK_TOKEN = "CLASS_A_FAIL_BLOCK"
MAX_FAIL_CHARS = 4000
_PATHISH = re.compile(r"[A-Za-z0-9_./\-]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def path_tokens(text: str) -> list[str]:
    """The distinct path-like tokens of the WHOLE *text* (no clip), in order: runs of ``[A-Za-z0-9_./-]`` that hold a ``/`` or a ``.``."""
    return list(dict.fromkeys(t for t in _PATHISH.findall(text) if "/" in t or "." in t))
#: A line the test wrote for the reporter: ``CLASS_A_ITEM <id>`` or ``CLASS_A_ITEM <id><TAB><detail>`` (an id may hold spaces:
#: a parametrized node id does).
_EXPLICIT = re.compile(rf"^\s*{ITEM_TOKEN} ([^\t]+?)(?:\t(.*))?$")
#: The exception name pytest puts in front of a message's first line (``AssertionError: ...``, ``Failed: ...``).
_EXCEPTION_PREFIX = re.compile(r"^[\w.]+: ")
#: ``path:line: detail``, the shape of the docs-reference-rot and module_seam messages.
_LOCATION = re.compile(r"^\s*([\w./-]+\.\w+:\d+): (.+)$")


@dataclass(frozen=True)
class Item:
    nodeid: str
    kind: str       # "failure" or "error"
    message: str    # the failure text shown to a reader
    summary: str = ""   # junit's message attribute: the assertion message alone, which items are read from


@dataclass(frozen=True)
class Counts:
    passed: int
    failed: int
    skipped: int
    errored: int = 0


def node_id(classname: str, name: str) -> str:
    """A pytest node id from a junit ``classname`` and ``name``: the dotted module path up to its ``test_*`` segment
    is a file, what follows is a class chain. A classname with no such segment is kept dotted."""
    if not classname:
        return name
    parts = classname.split(".")
    for i, part in enumerate(parts):
        if part.startswith("test_") or part.endswith("_test"):
            path = "/".join(parts[: i + 1]) + ".py"
            return "::".join([path, *parts[i + 1:], name])
    return f"{classname}::{name}"


def java_node_id(classname: str, name: str) -> str:
    """A surefire test's node id: ``<fully qualified class>::<method>``."""
    return f"{classname}::{name}" if classname else name


def parse_junit(path: Path, node=node_id) -> tuple[Counts, list[Item], list[str]]:
    """The counts, the failing or erroring items, and the node ids of the tests that were examined (passed or failed).
    *node* turns a ``classname`` and a ``name`` into a node id (:func:`node_id` for pytest, :func:`java_node_id` for surefire).

    A test that errored (at setup, in a fixture, at teardown) is an item and is not examined. Raises ``ValueError`` (or
    ``OSError``) when the file cannot be read. Streamed, one test case at a time: the census job's file holds about
    63,000 skipped cases."""
    passed = failed = skipped = errored = 0
    items: list[Item] = []
    examined: list[str] = []
    try:
        for _event, case in ET.iterparse(path, events=("end",)):
            if case.tag != "testcase":
                continue
            nodeid = node(case.get("classname", ""), case.get("name", ""))
            bad = next((child for child in case if child.tag in ("failure", "error")), None)
            if bad is not None:
                if bad.tag == "failure":
                    failed += 1
                    examined.append(nodeid)
                else:
                    errored += 1
                text = (bad.text or "").strip() or bad.get("message", "")
                # The message attribute is the line pytest prints in its own summary; the body repeats it with the traceback.
                message = bad.get("message", "")
                if message and message not in text:
                    text = f"{message}\n{text}"
                items.append(Item(nodeid, bad.tag, text, message))
            elif any(child.tag == "skipped" for child in case):
                skipped += 1
            else:
                passed += 1
                examined.append(nodeid)
            case.clear()
    except ET.ParseError as exc:
        raise ValueError(f"cannot parse {path}: {exc}") from exc
    return Counts(passed, failed, skipped, errored), items, examined


def parse_surefire(directory: Path) -> tuple[Counts, list[Item], list[str]]:
    """:func:`parse_junit` over every ``TEST-*.xml`` in *directory*, summed. Raises ``ValueError`` when there is none or one cannot be parsed."""
    files = sorted(directory.glob("TEST-*.xml")) if directory.is_dir() else []
    if not files:
        raise ValueError(f"no TEST-*.xml in {directory}")
    totals = [0, 0, 0, 0]
    items: list[Item] = []
    examined: list[str] = []
    for path in files:
        counts, more, seen = parse_junit(path, java_node_id)
        totals = [a + b for a, b in zip(totals, (counts.passed, counts.failed, counts.skipped, counts.errored))]
        items += more
        examined += seen
    return Counts(*totals), items, examined


#: A Java class name used as a node id head (``pkg.Class``, ``pkg.Outer$Inner``): lower-case package segments, an upper-case class.
_JAVA_HEAD = re.compile(r"[a-z]\w*(?:\.[a-z]\w*)*\.([A-Z][\w$]*)")


def check_of(nodeid: str) -> str:
    """The check a node id belongs to: its test file's stem; for a Java test (``pkg.Class::method``, ``pkg.Outer$Inner::method``) the outer
    class's simple name."""
    head = nodeid.split("::", 1)[0]
    java = _JAVA_HEAD.fullmatch(head)
    return java.group(1).split("$", 1)[0] if java else Path(head).stem


def item_rows(item: Item) -> list[tuple[str, str]]:
    """``(id, detail)`` of what a failing test lists in its message; the test's own node id when it lists nothing."""
    rows: list[tuple[str, str]] = []
    for n, line in enumerate(item.summary.splitlines()):
        if n == 0:
            line = _EXCEPTION_PREFIX.sub("", line, count=1)
        m = _EXPLICIT.match(line) or _LOCATION.match(line)
        if m:
            rows.append((m.group(1), (m.group(2) or "").strip()))
    return rows or [(item.nodeid, "")]


def _cut(message: str) -> tuple[str, int]:
    """*message* limited to :data:`MAX_MESSAGE_LINES` lines and :data:`MAX_MESSAGE_CHARS` characters, and how many lines it lost."""
    lines = message.splitlines()
    kept = lines[:MAX_MESSAGE_LINES]
    text = "\n".join(kept)
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[:MAX_MESSAGE_CHARS]
        kept = text.splitlines()
    return text, len(lines) - len(kept)


def _say(line: str = "") -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _annotation(text: str) -> str:
    """One workflow-command line: percent, CR and LF are escaped as the Actions runner reads them."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _counts_text(counts: Counts) -> str:
    text = f"{counts.passed} passed, {counts.failed} failed, {counts.skipped} skipped"
    return text + (f", {counts.errored} errored" if counts.errored else "")


def render(name: str, counts: Counts, items: list[Item]) -> tuple[str, str]:
    """(the log text, the markdown summary) of one report. The item lines come last in the log, one per listed item."""
    head = f"class-A report [{name}]: {_counts_text(counts)}"
    log = [head]
    md = [f"### {name}", "", f"{_counts_text(counts)}. Report mode: nothing here fails develop."]
    for item in items:
        text, lost = _cut(item.message)
        more = f"\n... {lost} more line{'s' if lost != 1 else ''}" if lost else ""
        log += ["", f"::warning title=class-A {name}::" + _annotation(f"{item.nodeid} ({item.kind})\n{text[:ANNOTATION_CHARS]}"),
                f"{item.nodeid} ({item.kind})", *(f"  {ln}" for ln in (text + more).splitlines())]
        md += ["", f"#### `{item.nodeid}` ({item.kind})", "", "```text", text + more, "```"]
    if not items:
        md += ["", "No failing items."]
    return "\n".join(log), "\n".join(md) + "\n"


def item_lines(items: list[Item]) -> list[str]:
    """The fixed-format lines, ``CLASS_A_ITEM <check> <id> [<detail>]``, for every item of every failing test."""
    out = []
    for item in items:
        check = check_of(item.nodeid)
        out += [f"{ITEM_TOKEN} {check} {i}" + (f"\t{d}" if d else "") for i, d in item_rows(item)]
    return out


def _under(item: str, prefix: str) -> bool:
    """For a Java floor (``--surefire``): True when *item* is *prefix* or goes on from it at a boundary, a method (``::``), a nested class (``$``)
    or a parameter id (``[``). A class whose name only starts with the prefix (``FooGateTestHelper`` under ``FooGateTest``) is not under it.
    A pytest floor goes through ``_pytest_under``."""
    return item == prefix or (item.startswith(prefix) and item[len(prefix):].startswith(("::", "$", "[")))


def _pytest_under(item: str, prefix: str) -> bool:
    """For a pytest floor: a prefix that names a test stays a plain prefix (``test_x::test_alpha`` counts ``test_alpha_one``), since
    its checks name test families that way. A prefix that names only a module counts that module's tests and no others:
    ``tests/test_foo_lint`` does not count ``tests/test_foo_lint_report_mode``."""
    if "::" in prefix:
        return item.startswith(prefix)
    return item == prefix or item.startswith(prefix + "::")


def parse_require(text: str) -> tuple[str, int]:
    prefix, sep, number = text.rpartition("=")
    if not sep or not prefix or not number.isdigit() or int(number) < 1:
        raise argparse.ArgumentTypeError(f"--require takes PREFIX=N with N a whole number >= 1, got {text!r}")
    return prefix, int(number)


def run_report(name: str, min_tests: int, command: list[str], summary: Path | None,
               require: Sequence[tuple[str, int]] = (), items_out: Path | None = None, surefire: Path | None = None) -> int:
    tool = "pytest" if surefire is None else "the surefire run"
    with tempfile.TemporaryDirectory(prefix="class-a-report.") as tmp:
        junit = Path(tmp) / "junit.xml"
        try:
            returncode = subprocess.run(command if surefire else [*command, f"--junitxml={junit}"], check=False).returncode
        except OSError as exc:
            _say(f"::error title=class-A {name}::the check could not start ({type(exc).__name__}: {exc})")
            _say(f"class-A report [{name}]: could not start {command[0]}: {exc}")
            return 1
        try:
            counts, items, examined_ids = parse_surefire(surefire) if surefire else parse_junit(junit)
        except (OSError, ValueError) as exc:
            what = "no readable surefire report" if surefire else "no readable junit file"
            _say(f"::error title=class-A {name}::{what} after the run ({tool} exit {returncode}): {exc}")
            return 1
    log, md = render(name, counts, items)
    lines = item_lines(items)
    _say()
    _say(log)
    for line in lines:
        _say(line)
    fails = [(it.nodeid, it.summary or it.message) for it in items if (it.summary or it.message).strip()]
    if fails:
        _say(f"{FAIL_BLOCK_TOKEN} {len(fails)}")
        for nodeid, text in fails:
            human = " ".join(_CONTROL.sub(" ", text).split())[:MAX_FAIL_CHARS]     # the clip is for the human text only; the tokens below read all of it
            _say(f"{FAIL_TOKEN} {nodeid}\t{human}\t{' '.join(path_tokens(text))}")
    if summary is not None:
        try:
            with summary.open("a", encoding="utf-8") as fh:
                fh.write(md)
        except OSError as exc:
            _say(f"class-A report [{name}]: could not write the summary {summary}: {exc}")
    plain = [i.replace(".py::", "::", 1) if ".py::" in i else (i[:-3] if i.endswith(".py") else i) for i in examined_ids]
    required = [{"prefix": p, "min": n, "examined": sum(1 for i in plain if (_under(i, p) if surefire else _pytest_under(i, p)))} for p, n in require]
    if items_out is not None:
        rows = [{"check": check_of(it.nodeid), "test": it.nodeid, "kind": it.kind, "id": i, "detail": d}
                for it in items for i, d in item_rows(it)]
        payload = {"name": name, "pytest_exit": returncode, "passed": counts.passed, "failed": counts.failed,
                   "skipped": counts.skipped, "errored": counts.errored, "required": required, "items": rows}
        try:
            items_out.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        except OSError as exc:
            _say(f"class-A report [{name}]: could not write the items file {items_out}: {exc}")
    examined = counts.passed + counts.failed
    if examined == 0:
        _say(f"::error title=class-A {name}::examined 0 tests ({counts.skipped} skipped, {counts.errored} errored, {tool} exit {returncode}): a report over nothing is not a report")
        return 1
    if returncode not in (0, 1):
        _say(f"::error title=class-A {name}::{tool} exited {returncode} (not a pass or a test failure): the check did not run to the end, so this report is partial")
        return 1
    if returncode == 1 and counts.failed + counts.errored == 0:
        _say(f"::error title=class-A {name}::{tool} exited 1 although no test failed or errored: a session-level failure of the run (a plugin's verdict, a fence), and a crash is not a report")
        return 1
    if examined < min_tests:
        _say(f"::error title=class-A {name}::examined {examined} tests, under the floor of {min_tests}: the selection or the tests moved")
        return 1
    unmet = [r for r in required if r["examined"] < r["min"]]
    for r in unmet:
        _say(f"::error title=class-A {name}::examined {r['examined']} test(s) under {r['prefix']}, under its floor of {r['min']}: that check's tests are skipped, errored or gone")
    return 1 if unmet else 0


#: Printed first, so a caller that streams the output (``scripts/class_a_bg.py``) can tell the run has started from time it spent queued for a host.
START_LINE = "CLASS_A_REPORT_START"


def main(argv: list[str] | None = None) -> int:
    _say(START_LINE)
    sys.stdout.flush()
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0],
                                     usage="%(prog)s --name NAME --min-tests N [--require PREFIX=N ...] [--require-from-ci] [--items-out FILE] [--summary FILE] "
                                           "[--surefire DIR] -- COMMAND...")
    parser.add_argument("--name", required=True, help="the report's name, as the log and the annotations print it")
    parser.add_argument("--min-tests", required=True, type=int, help="fewer tests than this passing or failing is a failed report, not a pass")
    parser.add_argument("--require", action="append", default=[], type=parse_require, metavar="PREFIX=N",
                        help="at least N examined tests whose node id starts with PREFIX (one check's floor; repeatable)")
    parser.add_argument("--require-from-ci", action="store_true",
                        help="also require the floors ci.yml's test-class-a-report step has for the class_a test files the command names")
    parser.add_argument("--items-out", type=Path, default=None, help="write the failing items, counts and floors as JSON here")
    parser.add_argument("--summary", type=Path, default=None, help="append the markdown summary here (default: $GITHUB_STEP_SUMMARY)")
    parser.add_argument("--surefire", type=Path, default=None, metavar="DIR",
                        help="a JUnit run: run the command as given and read DIR/TEST-*.xml (no --junitxml is added)")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="the pytest command, after --; --junitxml is added to it (with --surefire, the mvn command, as given)")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no pytest command after --")
    summary = args.summary or (Path(os.environ["GITHUB_STEP_SUMMARY"]) if os.environ.get("GITHUB_STEP_SUMMARY") else None)
    require = list(args.require)
    if args.require_from_ci:
        import _push_check_class_a as push_leg  # noqa: PLC0415 -- beside this script, stdlib only; needed for this flag alone
        try:
            require += push_leg.floors_for_args(Path.cwd(), command)
        except ValueError as exc:       # as the push job: said, and the run goes on with --min-tests alone
            _say(f"::warning title=class-A {args.name}::the --require floors cannot be read ({exc}); no floor from ci.yml applies")
    return run_report(args.name, args.min_tests, command, summary, require, args.items_out, args.surefire)


if __name__ == "__main__":
    sys.exit(main())
