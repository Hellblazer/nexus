# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 (nexus-2jomg.2): the one detector for ``@Tag("class_a")`` in a Java gate, run on the REAL gate sources.

Surefire excludes a class_a test whatever the spelling (``@org.junit.jupiter.api.Tag("class_a")``, ``@Tag( "class_a" )``,
``@Tag(value = "class_a")``, ``@Tags({@Tag("class_a")})``), so a detector that misses a spelling leaves a gate that runs nowhere. The
real gate files carry javadoc that says "class" and braces and strings with parentheses; a fixture cleaner than them hid exactly
that, so the class-level cases below insert the tag into every file in ``JAVA_GATE_MODULES``.
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import _check_review_java as jv
import pytest
import yaml
from _check_review_fixture import UNTIL, commit_many, git, load

cr = load("check_review_detector")
ROOT = Path(__file__).resolve().parents[2]
_CLASS_LINE = re.compile(r"(?m)^((?:public |final |abstract )*class \w+)")

BASE = '''package dev.nexus.service.db;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Tags;
import org.junit.jupiter.api.Test;

/**
 * This class pins the shape {@code {a (b) c}} of the thing; a class here is a unit.
 */
%s
class FooGateTest {
    private static final String NOTE = "a class { with (parens) and a @Tag(\\"class_a\\") quoted";

    @Test
    @DisplayName("a (b) c")
    void one() {}

    %s
    @Test
    void two() {}
}
'''

SPELLINGS = [
    '@Tag("class_a")',
    '@org.junit.jupiter.api.Tag("class_a")',
    '@Tag( "class_a" )',
    '@Tag(value = "class_a")',
    '@Tag(value="class_a")',
    '@Tags({@Tag("class_a")})',
    '@Tags(@Tag("class_a"))',
    '@Tags({@Tag("slow"), @org.junit.jupiter.api.Tag(value = "class_a")})',
]


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_every_spelling_junit_honours_tags_the_class_when_it_sits_above_the_class_line(spelling):
    text = BASE % (spelling, "")
    assert cr.applies_class_a(text)
    assert cr.java_class_a_tests(text) == (["one", "two"], [])


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_every_spelling_tags_one_method_when_it_sits_above_that_method(spelling):
    text = BASE % ("", spelling)
    assert cr.applies_class_a(text)
    assert cr.java_class_a_tests(text) == (["two"], ["one"])


@pytest.mark.parametrize("text", [
    BASE % ("", ""),
    BASE % ('// @Tag("class_a")', ""),
    BASE % ('@Tag("class_b")', ""),
    BASE % ('@Tag("class_a_not")', ""),
    BASE % ("", '/* @Tag("class_a") */'),
])
def test_a_comment_a_string_or_another_tag_does_not_demote(text):
    assert cr.java_class_a_tests(text) == ([], ["one", "two"])
    assert not cr.applies_class_a(text) or "class_b" in text


def test_an_annotation_argument_with_a_closing_parenthesis_in_a_string_does_not_hide_the_method():
    assert cr.java_test_methods(BASE % ("", "")) == ["one", "two"]


def _real(name: str) -> tuple[str, str]:
    rel = cr.JAVA_GATE_MODULES[name]
    # A gate already in report mode (batch 5) carries its own class tag; these tests read the source as it was before the tag.
    return rel, re.sub(r'(?m)^@Tag\("class_a"\)\n', "", (ROOT / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(cr.JAVA_GATE_MODULES))
def test_a_class_tag_inserted_above_the_class_line_of_every_real_gate_marks_every_test(name):
    rel, text = _real(name)
    methods = cr.java_test_methods(text)
    assert methods, f"{rel}: no test method found, so the detector would examine nothing"
    assert cr.java_class_a_tests(text) == ([], methods), f"{rel}: with no tag nothing is marked"
    tagged, n = _CLASS_LINE.subn(lambda m: '@Tag("class_a")\n' + m.group(1), text, count=1)
    assert n == 1, f"{rel}: the class line was not found at a line start"
    assert cr.applies_class_a(tagged)
    marked, unmarked = cr.java_class_a_tests(tagged)
    assert marked == methods and unmarked == [], f"{rel}: a class-level tag must mark all {len(methods)} test(s), got {marked}"


def test_a_method_tag_inserted_on_a_real_gate_marks_that_method_only():
    rel, text = _real("TenantKeyedStateGateTest")
    methods = cr.java_test_methods(text)
    first = re.search(r"(?m)^(\s*)@Test\b", text)
    assert first is not None
    tagged = text[:first.start()] + f'{first.group(1)}@Tag("class_a")' + text[first.start():]
    marked, unmarked = cr.java_class_a_tests(tagged)
    assert marked == methods[:1] and unmarked == methods[1:], rel


def test_a_class_tagged_class_a_and_integration_is_found_and_refused_in_the_batch_text(tmp_path):
    both = BASE % ('@Tag("class_a")\n@Tag("integration")', "")
    assert jv.class_a_integration_conflicts(both) == ["class"]
    assert jv.class_a_integration_conflicts(BASE % ('@Tag("class_a")', '@Tag("integration")')) == ["method two"]
    assert jv.class_a_integration_conflicts(BASE % ('@Tag("class_a")', "")) == []
    path = tmp_path / "service/src/test/java/dev/nexus/service/db/FooGateTest.java"
    path.parent.mkdir(parents=True)
    path.write_text(BASE % ("", ""), encoding="utf-8")
    assert "carries @Tag(\"integration\")" not in " ".join(cr.java_changes(tmp_path, "service/src/test/java/dev/nexus/service/db/FooGateTest.java", []))
    path.write_text(BASE % ('@Tag("integration")', ""), encoding="utf-8")
    (line,) = cr.java_changes(tmp_path, "service/src/test/java/dev/nexus/service/db/FooGateTest.java", [])
    assert "not proposed" in line and "@Tag(\"integration\")" in line and "--require" not in line


def test_a_nested_class_item_maps_to_the_outer_class_and_its_file():
    inner = "dev.nexus.service.db.FooGateTest$Inner"
    assert cr._item_path(f"{inner}::one") == "service/src/test/java/dev/nexus/service/db/FooGateTest.java"
    snap = cr.Snap("a" * 40, cr.date(2026, 11, 28), required={"dev.nexus.service.db.FooGateTest": 1})
    assert snap.examined("service/src/test/java/dev/nexus/service/db/FooGateTest.java") == 1


def test_the_reporter_names_a_nested_java_class_by_its_outer_class_and_keeps_the_python_fallback():
    spec = __import__("importlib.util").util.spec_from_file_location("class_a_report_det", ROOT / "scripts" / "class_a_report.py")
    assert spec is not None and spec.loader is not None
    mod = __import__("importlib.util").util.module_from_spec(spec)
    sys.modules["class_a_report_det"] = mod
    spec.loader.exec_module(mod)
    assert mod.check_of("dev.nexus.service.db.FooGateTest$Inner::one") == "FooGateTest"
    assert mod.check_of("dev.nexus.service.db.FooGateTest::one") == "FooGateTest"
    assert mod.check_of("tests/test_x.py::t") == "test_x" and mod.check_of("test_x.py::t") == "test_x"
    assert mod.check_of("pkg.sub.test_mod::t") == "pkg.sub", "a dotted Python head keeps the old Path stem"


def test_record_reports_a_java_source_that_names_class_a_in_code_with_no_tag_it_reads_and_one_tagged_both_groups(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    d = "service/src/test/java/dev/nexus/service/db/"
    odd = (BASE % ("", "")).replace("FooGateTest", "OddGateTest").replace("private static final String NOTE", 'static final String G = "class_a";\n    @Tag(G)\n    private static final String NOTE')
    both = (BASE % ('@Tag("class_a")\n@Tag("integration")', "")).replace("FooGateTest", "BothGateTest")
    quoted = (BASE % ("", "")).replace("FooGateTest", "QuotedGateTest").replace("{@code {a (b) c}}", '{@code @Tag("class_a")}')
    commit_many(repo, [("c", {d + "OddGateTest.java": odd, d + "BothGateTest.java": both, d + "QuotedGateTest.java": quoted, d + "FooGateTest.java": BASE % ("", ""), "tests/quarantine.toml": ""}, 3, "x")])
    rec = cr.build_record(repo, "HEAD", UNTIL - timedelta(days=14), UNTIL, tmp_path / "none", priors=())
    tag = {f["module"].rsplit("/", 1)[-1]: f["detail"] for f in rec["findings"] if f["kind"] == "tag"}
    assert "carries no @Tag" in tag["OddGateTest.java"], "class_a in code that no tag the detector reads carries"
    assert "tagged class_a and integration (class)" in tag["BothGateTest.java"]
    assert set(tag) == {"OddGateTest.java", "BothGateTest.java"}, "a comment that names the tag, and an untouched gate, raise nothing"


# -- the workflow's guard, run as shell against a temp tree ------------------------------------------------------------------


def _guard_script() -> str:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "service-ci.yml").read_text(encoding="utf-8"))
    step = next(s for s in doc["jobs"]["java-test-and-drift-guard"]["steps"] if "class_a_report.py" in str(s.get("run", "")))
    run = step["run"]
    head = run[:run.index("excl=")]
    return head + "echo PROCEEDS\n"


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_workflow_guard_lets_every_tag_spelling_through(tmp_path, spelling):
    src = tmp_path / "service" / "src" / "test" / "java" / "X.java"
    src.parent.mkdir(parents=True)
    src.write_text(BASE % (spelling, ""), encoding="utf-8")
    done = subprocess.run(["bash", "-c", _guard_script()], cwd=tmp_path / "service", capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "PROCEEDS" in done.stdout, done.stdout + done.stderr


def test_the_workflow_guard_stops_cheaply_when_no_test_mentions_the_tag(tmp_path):
    src = tmp_path / "service" / "src" / "test" / "java" / "X.java"
    src.parent.mkdir(parents=True)
    src.write_text("class X {}\n", encoding="utf-8")
    done = subprocess.run(["bash", "-c", _guard_script()], cwd=tmp_path / "service", capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "PROCEEDS" not in done.stdout, done.stdout + done.stderr
