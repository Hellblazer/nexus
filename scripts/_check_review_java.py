# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Java gate in report mode, as ``scripts/check_review.py`` reads it (RDR-258 Phase 1, nexus-2jomg.2).

A JUnit gate is demoted by ``@Tag("class_a")`` on its class or on the methods that are the check (``service/pom.xml`` leaves the tag
out of the blocking run; service-ci.yml's report step runs it behind ``scripts/class_a_report.py --surefire``). This module holds
the pure pieces the review needs to tell: whether a source applies the tag, which of its tests are tagged, the class name a
``--require`` floor and an artifact item use, the days Service CI is owed a run, and the change text ``batch`` prints. Kept apart
from ``check_review.py`` to stay under the source size cap.

ONE DETECTOR. Surefire excludes a test whatever the spelling JUnit reads (``@Tag("class_a")``, ``@org.junit.jupiter.api.Tag("class_a")``,
``@Tag( "class_a" )``, ``@Tag(value = "class_a")``, ``@Tags({@Tag("class_a")})``), so every reader here goes through :func:`java_tags`.
A source is read on two blanked copies of itself: one with comments blanked (the tag's argument is a string, so strings stay) and
one with comments and string contents blanked (structure: a class line, a method's annotations; a javadoc that says "class" or a
string with parentheses cannot move it). Both keep every offset.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

Row = dict[str, Any]

#: Where a Java gate lives; a path under it names its class (``service/src/test/java/dev/nexus/service/db/X.java`` is ``dev.nexus.service.db.X``).
JAVA_TEST_ROOT = "service/src/test/java/"
JAVA_REPORT_STEP = "Report the class-A Java gates"
JAVA_REPORT_JOB = "java-test-and-drift-guard"
#: The Java items artifact, and the list of Service CI push runs the fetch writes beside the pytest artifacts.
JAVA_ARTIFACT_PREFIX = "class-a-items-java"
JAVA_RUNS_FILE = "_runs_java.json"
#: The paths whose change starts Service CI on a push (the ``on.push.paths`` of service-ci.yml): a day with a develop commit under them is owed a run.
SERVICE_PUSH_PATHS = ("service/", ".github/workflows/service-ci.yml", ".github/actions/maven-cache/")

_TAG_OPEN = re.compile(r"@(?:[A-Za-z_]\w*\s*\.\s*)*Tag(?=\s*\()")
_TAG_ARG = re.compile(r'\s*\(\s*(?:value\s*=\s*)?"(\w+)"\s*\)')
_TEST_ANNOTATION = re.compile(r"@(?:[A-Za-z_]\w*\s*\.\s*)*(?:Test|ParameterizedTest|RepeatedTest|TestFactory)\b")
_CLASS_A_LITERAL = re.compile(r'(?<!\\)"class_a"')   # the group name as a string literal in code (a constant a tag reads, a custom annotation's argument)
_VOID_METHOD = re.compile(r"void\s+(\w+)\s*\(")
_CLASS = re.compile(r"(?<![.\w])class\s+\w+")
_MODIFIERS = frozenset({"public", "protected", "private", "static", "final", "abstract", "synchronized", "strictfp"})
#: A dotted Java class name used as a report item (``pkg.Class``, ``pkg.Class::method``, ``pkg.Outer$Inner``): lower-case package segments, no slash.
_FQCN = re.compile(r"[a-z]\w*(?:\.[a-z]\w*)*\.[A-Z][\w$]*")


def is_java_module(path: str) -> bool:
    return path.startswith(JAVA_TEST_ROOT) and path.endswith(".java")


def java_fqcn(path: str) -> str:
    """The fully qualified class name a Java test path holds (``--require`` prefixes and report node ids start with it)."""
    return path.removeprefix(JAVA_TEST_ROOT).removesuffix(".java").replace("/", ".")


def item_path(item_id: str) -> str | None:
    """The source file of a report item that names a Java class (``pkg.Class``, ``pkg.Class::method``, ``pkg.Outer$Inner``); None for any other id."""
    head = item_id.split("::", 1)[0]
    return f"{JAVA_TEST_ROOT}{head.split('$', 1)[0].replace('.', '/')}.java" if _FQCN.fullmatch(head) else None


def blank_java(text: str, *, strings: bool) -> str:
    """*text* with every comment turned to spaces and, when ``strings``, every string, text-block and char literal's contents too (the quotes stay).
    Newlines and offsets are kept."""
    out = list(text)
    n = len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    i = 0
    while i < n:
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif text.startswith('"""', i):
            j = i + 3
            while j < n and not text.startswith('"""', j):
                j += 2 if text[j] == "\\" else 1
            if strings:
                blank(i + 3, j)
            i = j + 3
        elif text[i] in "\"'":
            quote, j = text[i], i + 1
            while j < n and text[j] != quote and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            if strings:
                blank(i + 1, j)
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _views(text: str) -> tuple[str, str]:
    """(code, skeleton): comments blanked; comments and string contents blanked."""
    return blank_java(text, strings=False), blank_java(text, strings=True)


def _tags(skel: str, code: str, a: int = 0, b: int | None = None) -> set[str]:
    """The ``@Tag("name")`` values (any spelling JUnit honours, ``@Tags({...})`` included) opened between *a* and *b*."""
    names: set[str] = set()
    for m in _TAG_OPEN.finditer(skel, a, len(skel) if b is None else b):
        arg = _TAG_ARG.match(code, m.end())
        if arg:
            names.add(arg.group(1))
    return names


def java_tags(text: str) -> set[str]:
    """Every tag name the source applies anywhere (class or method): the one detector the review, the lint and the batch text share."""
    code, skel = _views(text)
    return _tags(skel, code)


def applies_java_class_a(text: str) -> bool:
    return "class_a" in java_tags(text)


def _match(skel: str, i: int, step: int) -> int:
    """The index of the parenthesis matching the one at *i* (forward for ``(``, backward for ``)``), or -1."""
    depth, n = 0, len(skel)
    while 0 <= i < n:
        c = skel[i]
        if c == "(":
            depth += step
        elif c == ")":
            depth -= step
        if depth == 0:
            return i
        i += step
    return -1


def _annotations_start(skel: str, pos: int) -> int:
    """*pos* moved back over the annotations (with their arguments) and modifiers that precede it."""
    while True:
        i = pos
        while i > 0 and skel[i - 1].isspace():
            i -= 1
        if i > 0 and skel[i - 1] == ")":
            j = _match(skel, i - 1, -1)
            if j < 0:
                return pos
            k = j
            while k > 0 and skel[k - 1].isspace():
                k -= 1
            e = k
            while k > 0 and (skel[k - 1].isalnum() or skel[k - 1] in "_.$"):
                k -= 1
            if k > 0 and skel[k - 1] == "@" and k < e:
                pos = k - 1
                continue
            return pos
        e = i
        while i > 0 and (skel[i - 1].isalnum() or skel[i - 1] in "_.$"):
            i -= 1
        if i < e:
            if i > 0 and skel[i - 1] == "@":
                pos = i - 1
                continue
            if skel[i:e] in _MODIFIERS:
                pos = i
                continue
        return pos


def _method_after(skel: str, i: int) -> tuple[str, int] | None:
    """From just after a test annotation: skip its arguments, further annotations and modifiers; the method's name and the end of ``void name(``."""
    n = len(skel)

    def ws(k: int) -> int:
        while k < n and skel[k].isspace():
            k += 1
        return k

    i = ws(i)
    if skel[i:i + 1] == "(":
        i = _match(skel, i, 1) + 1
    while 0 < i <= n:
        i = ws(i)
        if skel[i:i + 1] == "@":
            i += 1
            while i < n and (skel[i].isalnum() or skel[i] in "_.$"):
                i += 1
            j = ws(i)
            if skel[j:j + 1] == "(":
                end = _match(skel, j, 1)
                if end < 0:
                    return None
                i = end + 1
            continue
        word = re.match(r"\w+", skel[i:])
        if word and word.group(0) in _MODIFIERS:
            i += word.end()
            continue
        m = _VOID_METHOD.match(skel, i)
        return (m.group(1), m.end()) if m else None
    return None


def _scan(text: str) -> tuple[set[str], list[tuple[str, set[str]]]]:
    """(the class's own tags, [(test method name, the tags on that method)])."""
    code, skel = _views(text)
    cls = _CLASS.search(skel)
    class_tags = _tags(skel, code, _annotations_start(skel, cls.start()), cls.end()) if cls else set()
    methods: list[tuple[str, set[str]]] = []
    for m in _TEST_ANNOTATION.finditer(skel):
        found = _method_after(skel, m.end())
        if found:
            methods.append((found[0], _tags(skel, code, _annotations_start(skel, m.start()), found[1])))
    return class_tags, methods


def java_test_methods(text: str) -> list[str]:
    """The names of the JUnit test methods in a Java source, in order."""
    return [name for name, _ in _scan(text)[1]]


def java_class_a_tests(text: str) -> tuple[list[str], list[str]]:
    """(tagged, untagged) test method names of a Java source: ``@Tag("class_a")`` on the class tags every test, one on a method tags that one."""
    class_tags, methods = _scan(text)
    tagged = "class_a" in class_tags
    marked = [n for n, t in methods if tagged or "class_a" in t]
    return marked, [n for n, t in methods if not (tagged or "class_a" in t)]


def class_a_integration_conflicts(text: str) -> list[str]:
    """What a source tags both ``class_a`` and ``integration``: ``"class"``, or ``"method <name>"``. A test in both groups would run in the
    integration step and in the report step, and the integration group asserts it ran."""
    class_tags, methods = _scan(text)
    both = {"class_a", "integration"}
    if both <= class_tags:
        return ["class"]
    return [f"method {n}" for n, t in methods if both <= (class_tags | t)]


def java_tag_findings(sources: Iterable[tuple[str, str]]) -> list[Row]:
    """Report-mode findings over ``(path, text)`` of the Java test sources that mention ``class_a``: one that spells ``"class_a"`` in code but carries no
    tag the detector reads (surefire might still exclude it, and the gate then runs in no job), and one tagged both ``class_a`` and
    ``integration`` (it would run in the integration step and in the report step)."""
    out: list[Row] = []
    for path, text in sources:
        if not is_java_module(path) or "class_a" not in text:
            continue
        if not applies_java_class_a(text) and _CLASS_A_LITERAL.search(blank_java(text, strings=False)):
            out.append({"module": path, "kind": "tag", "detail": "mentions class_a in code but carries no @Tag(\"class_a\") the review reads: if surefire excludes it, "
                                                                 "no job runs it; spell the tag as JUnit reads it"})
        clash = class_a_integration_conflicts(text)
        if clash:
            out.append({"module": path, "kind": "tag", "detail": f"tagged class_a and integration ({', '.join(clash)}): settle which group it belongs to"})
    return out


def _integration_tagged(text: str, only: Iterable[str] | None) -> list[str]:
    """Where the tests that would be tagged class_a already carry ``@Tag("integration")`` (None: the whole class)."""
    class_tags, methods = _scan(text)
    if "integration" in class_tags:
        return ["class"]
    pick = None if only is None else set(only)
    return [f"method {n}" for n, t in methods if "integration" in t and (pick is None or n in pick)]


def java_coverage(days_with: set[date], owed: set[date], start: date, end: date) -> Row:
    """Coverage of a Java gate's evidence over the days Service CI was owed a run (it runs only when ``service/`` changes, so a day with no
    commit under its push filter is not a hole). ``pct`` is the share of owed days with a usable snapshot; ``max_gap_days`` is the longest
    stretch between two usable days (or an edge) that holds an owed day with none, and 0 when it holds none. A usable day counts as owed."""
    hit = sorted(d for d in days_with if start <= d <= end)
    every = {d for d in owed if start <= d <= end} | set(hit)
    points = [start, *hit, end]
    gap = max((b - a).days if any(a < d < b and d not in days_with for d in every) else 0 for a, b in zip(points, points[1:]))
    pct = round(100 * len(hit) / len(every), 1) if every else 0.0
    return {"usable_days": len(hit), "days": len(every), "pct": pct, "max_gap_days": gap}


def java_changes(repo: Path, path: str, check_tests: Sequence[str]) -> list[str]:
    """What demoting one Java gate means: ``@Tag("class_a")`` on the class, or on only the methods the baseline names, a ``--require`` floor on
    the report step of service-ci.yml, and a look at every consumer that runs the class by name. A class that already carries
    ``@Tag("integration")`` is not proposed."""
    try:
        text = (repo / path).read_text(encoding="utf-8")
    except OSError:
        text = ""
    methods = java_test_methods(text)
    fqcn = java_fqcn(path)
    # The baseline names a test by class and method or by method; a parametrized one carries a ``[1]`` or an argument list.
    named = {re.sub(r"[\[(].*$", "", re.split(r"[.:]+", t)[-1]) for t in check_tests}
    mine = [m for m in dict.fromkeys(methods) if m in named]
    partial = bool(mine) and len(mine) < len(set(methods))
    clash = _integration_tagged(text, mine if partial else None)
    if clash:
        return [f"{path}: not proposed: it carries @Tag(\"integration\") ({', '.join(clash)}); a test in both groups would run in the integration "
                "step and in the report step. Settle which group it belongs to first."]
    step = (f"the {JAVA_REPORT_STEP!r} step of .github/workflows/service-ci.yml (job {JAVA_REPORT_JOB}; the tag takes the gate out of the "
            "blocking run, the step runs it behind scripts/class_a_report.py --surefire)")
    note = ("the demotion touches the file, that floor line and every consumer that names the class (listed below by git grep; "
            "stage0_checks.py, meta_tests.py and select_affected_tests.py run a class by -Dtest with the class_a group allowed, so they still run it); "
            "an edit under service/ moves the gate jar's mtime (scripts/build-gate-jar.sh) and starts engine CI; a Java gate's report item is "
            "its failing test method unless its message lists `CLASS_A_ITEM <id>` lines")
    if partial:
        rest = len(set(methods)) - len(mine)
        return [f"{path}: add @Tag(\"class_a\") to ONLY these method(s) ({', '.join(mine)}) and add "
                + ", ".join(f"`--require {fqcn}::{m}=1`" for m in mine) + f" to {step}; the other {rest} test(s) in the class stay blocking; {note}"]
    count = len(set(methods))
    floor = f"`--require {fqcn}={count}`" if count else f"`--require {fqcn}=<its test count>` (no test method was found in the source: count it)"
    return [f"{path}: add @Tag(\"class_a\") (org.junit.jupiter.api.Tag) to the class and add {floor} to {step}; the floor is the class's test "
            f"methods, lowered by any @Disabled one and raised for a parametrized method's extra cases; {note}"]
