# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 (nexus-2jomg.2): report mode for class-A Java (JUnit) gates.

A Java gate tagged ``@Tag("class_a")`` leaves the blocking surefire run (the tag is in ``test.excluded.groups``) and runs in
one non-blocking step of the service-ci job, behind ``scripts/class_a_report.py --surefire <dir>``. The reporter runs the
command, reads the ``TEST-*.xml`` files surefire wrote into its own reports directory, lists every failing test (a
``::warning::`` and the job summary) and fails only when it examined too little or a ``--require`` floor is unmet. The
pytest side is pinned by ``test_class_a_report.py`` and is unchanged.
"""
from __future__ import annotations

import importlib.util
import re
import sys
import textwrap
from collections.abc import Sequence
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = ROOT / "scripts" / "class_a_report.py"
_GATE = "dev.nexus.service.db.TenantKeyedStateGateTest"


def _load():
    spec = importlib.util.spec_from_file_location("class_a_report_java", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["class_a_report_java"] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


report = _load()


def _suite_xml(cls: str, cases: Sequence[tuple[str, str | None]]) -> str:
    """A surefire ``TEST-<class>.xml``. A case is ``(name, outcome)``: outcome None passes, else ``failure``, ``error`` or ``skipped``."""
    body = []
    for name, outcome in cases:
        if outcome is None:
            body.append(f'<testcase name="{name}" classname="{cls}" time="0.01"/>')
        elif outcome == "skipped":
            body.append(f'<testcase name="{name}" classname="{cls}" time="0"><skipped message="not here"/></testcase>')
        else:
            body.append(
                f'<testcase name="{name}" classname="{cls}" time="0.02"><{outcome} message="3 tenant-keyed caches have no evictor:&#10;'
                f'CLASS_A_ITEM FooCache&#9;no evictor" type="org.opentest4j.AssertionFailedError">'
                f"org.opentest4j.AssertionFailedError: 3 tenant-keyed caches have no evictor\n\tat {cls}.{name}({cls.rsplit('.', 1)[-1]}.java:42)\n"
                f"</{outcome}></testcase>")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name="{cls}" tests="{len(cases)}">\n' + "\n".join(body) + "\n</testsuite>\n"


def _write_reports(directory: Path, **by_class: Sequence[tuple[str, str | None]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for cls, cases in by_class.items():
        (directory / f"TEST-{cls}.xml").write_text(_suite_xml(cls, cases), encoding="utf-8")


def _fake_mvn(tmp_path: Path, reports: Path, files: dict[str, str], rc: int) -> list[str]:
    """A stand-in for the mvnw command: it writes the given report files, then exits *rc* (mvn exits 1 when a test fails)."""
    script = tmp_path / "fake_mvn.py"
    script.write_text(textwrap.dedent(f'''
        import pathlib, sys
        out = pathlib.Path({str(reports)!r})
        out.mkdir(parents=True, exist_ok=True)
        for name, text in {files!r}.items():
            (out / name).write_text(text, encoding="utf-8")
        sys.exit({rc})
    '''))
    return [sys.executable, str(script)]


def _run(tmp_path: Path, capsys, files: dict[str, str], rc: int, flags: tuple[str, ...] = (), min_tests: int = 1) -> tuple[int, str, str]:
    reports = tmp_path / "surefire-reports-class-a"
    summary = tmp_path / "summary.md"
    code = report.main(["--name", "class-A Java gates", "--min-tests", str(min_tests), "--summary", str(summary),
                        "--surefire", str(reports), *flags, "--", *_fake_mvn(tmp_path, reports, files, rc)])
    return code, capsys.readouterr().out, summary.read_text(encoding="utf-8") if summary.exists() else ""


def _files(**by_class: Sequence[tuple[str, str | None]]) -> dict[str, str]:
    return {f"TEST-{cls}.xml": _suite_xml(cls, cases) for cls, cases in by_class.items()}


# ---- the parser -------------------------------------------------------------------------------------------------------

def test_surefire_reports_are_counted_and_each_failure_is_an_item_named_class_and_method(tmp_path):
    _write_reports(tmp_path, **{
        _GATE: [("everyCacheHasAnEvictor", "failure"), ("theRouteExists", None), ("thirdOne", None), ("parked", "skipped")],
        "dev.nexus.service.TestRoleUniquenessScanTest": [("rolesAreUnique", "error")],
    })
    counts, items, examined = report.parse_surefire(tmp_path)
    assert (counts.passed, counts.failed, counts.skipped, counts.errored) == (2, 1, 1, 1)
    assert sorted(i.nodeid for i in items) == ["dev.nexus.service.TestRoleUniquenessScanTest::rolesAreUnique", f"{_GATE}::everyCacheHasAnEvictor"]
    assert {i.kind for i in items} == {"failure", "error"}
    assert sorted(examined) == [f"{_GATE}::everyCacheHasAnEvictor", f"{_GATE}::theRouteExists", f"{_GATE}::thirdOne"], "a skipped or errored test examined nothing"
    assert report.check_of(f"{_GATE}::everyCacheHasAnEvictor") == "TenantKeyedStateGateTest", "a Java gate reports as its class name"


def test_a_reports_directory_with_no_surefire_file_is_an_error_not_a_zero(tmp_path):
    with pytest.raises(ValueError, match="no TEST-"):
        report.parse_surefire(tmp_path)
    (tmp_path / "TEST-broken.xml").write_text("<testsuite><testcase", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot parse"):
        report.parse_surefire(tmp_path)


# ---- the run ----------------------------------------------------------------------------------------------------------

def test_a_failing_java_gate_is_listed_with_its_message_and_the_run_exits_zero(tmp_path, capsys):
    files = _files(**{_GATE: [("everyCacheHasAnEvictor", "failure"), ("theRouteExists", None)]})
    code, out, summary = _run(tmp_path, capsys, files, rc=1, flags=())
    assert code == 0, out
    assert "1 passed, 1 failed, 0 skipped" in out
    assert "::warning title=class-A class-A Java gates::" in out
    assert f"{_GATE}::everyCacheHasAnEvictor" in out and "3 tenant-keyed caches have no evictor" in out
    assert f"CLASS_A_ITEM TenantKeyedStateGateTest FooCache\tno evictor" in out, "the gate's own listing is the item"
    assert f"{_GATE}::everyCacheHasAnEvictor" in summary and "1 failed" in summary
    assert "CLASS_A_FAIL_BLOCK 1" in out


def test_the_command_is_run_as_given_with_no_junitxml_added(tmp_path, capsys):
    reports = tmp_path / "surefire-reports-class-a"
    marker = tmp_path / "argv.txt"
    script = tmp_path / "argv_mvn.py"
    script.write_text(f"import pathlib, sys\npathlib.Path({str(marker)!r}).write_text(' '.join(sys.argv[1:]))\n"
                      f"p = pathlib.Path({str(reports)!r}); p.mkdir(parents=True, exist_ok=True)\n"
                      f"(p / 'TEST-x.Y.xml').write_text({_suite_xml('x.Y', [('a', None)])!r})\n")
    code = report.main(["--name", "n", "--min-tests", "1", "--surefire", str(reports), "--", sys.executable, str(script), "-q", "test"])
    assert code == 0 and marker.read_text() == "-q test"


def test_a_clean_java_run_reports_what_it_examined_and_skipped(tmp_path, capsys):
    files = _files(**{_GATE: [("a", None), ("b", None), ("c", "skipped")]})
    code, out, summary = _run(tmp_path, capsys, files, rc=0, flags=("--require", f"{_GATE}=2"))
    assert code == 0, out
    assert "2 passed, 0 failed, 1 skipped" in out and "::warning" not in out
    assert "No failing items." in summary


def test_a_unmet_floor_fails_the_report_and_a_met_floor_does_not(tmp_path, capsys):
    files = _files(**{_GATE: [("a", None), ("b", "failure")], "dev.nexus.service.Other": [("x", None)]})
    code, out, _ = _run(tmp_path, capsys, files, rc=1, flags=("--require", f"{_GATE}=2"))
    assert code == 0, out
    code, out, _ = _run(tmp_path, capsys, files, rc=1, flags=("--require", f"{_GATE}=3"))
    assert code == 1 and f"examined 2 test(s) under {_GATE}, under its floor of 3" in out
    # one class cannot hide behind another's tests
    code, out, _ = _run(tmp_path, capsys, files, rc=1, flags=("--require", "dev.nexus.service.db.NoSuchGateTest=1"))
    assert code == 1 and "examined 0 test(s) under dev.nexus.service.db.NoSuchGateTest" in out


def test_a_floor_counts_the_class_and_its_nested_classes_but_not_a_class_whose_name_only_starts_the_same(tmp_path, capsys):
    files = _files(**{_GATE: [("a", None), ("b", None)], f"{_GATE}Helper": [("x", None), ("y", None), ("z", None)], f"{_GATE}$Inner": [("n", None)]})
    code, out, _ = _run(tmp_path, capsys, files, rc=0, flags=("--require", f"{_GATE}=4"))
    assert code == 1 and f"examined 3 test(s) under {_GATE}, under its floor of 4" in out, "the nested class counts (3), the Helper's tests do not"
    code, out, _ = _run(tmp_path, capsys, files, rc=0, flags=("--require", f"{_GATE}=3"))
    assert code == 0, out


def test_a_run_that_wrote_no_report_or_examined_nothing_fails_the_report(tmp_path, capsys):
    code, out, _ = _run(tmp_path, capsys, {}, rc=1)
    assert code == 1 and "no readable surefire report" in out, "a compile failure leaves no report: a crash is not a report"
    files = _files(**{_GATE: [("a", "skipped")]})
    code, out, _ = _run(tmp_path, capsys, files, rc=0)
    assert code == 1 and "examined 0 tests" in out


def test_a_build_failure_with_no_failing_test_fails_the_report(tmp_path, capsys):
    files = _files(**{_GATE: [("a", None), ("b", None)]})
    code, out, _ = _run(tmp_path, capsys, files, rc=1)
    assert code == 1 and "exited 1 although no test failed or errored" in out
    code, out, _ = _run(tmp_path, capsys, files, rc=2)
    assert code == 1 and "exited 2" in out


def test_the_pytest_mode_is_unchanged_when_surefire_is_not_given(tmp_path, capsys):
    """Without --surefire the reporter still appends --junitxml and reads it (the whole of test_class_a_report.py pins this; one probe here)."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_planted.py").write_text("def test_a():\n    pass\n\ndef test_b():\n    raise AssertionError('boom')\n")
    code = report.main(["--name", "p", "--min-tests", "1", "--summary", str(tmp_path / "s.md"), "--",
                        sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "--rootdir", str(suite), str(suite / "test_planted.py")])
    out = capsys.readouterr().out
    assert code == 0 and "1 passed, 1 failed" in out and "test_planted.py::test_b" in out
