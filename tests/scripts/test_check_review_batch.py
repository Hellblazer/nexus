# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7 (nexus-2jomg.2): ``scripts/check_review.py batch`` proposes the next review batch.

The review demotes the class-A remainder in batches, largest baseline red-run count first, each batch one decision for
Sam (T2 nexus/sam-ruling-rdr258-accept-2026-11-27). The batch stops when the projected accounting share of red runs falls
under the 30% target: with the baseline's other red runs held constant, accounting red runs must stay under 3/7 of them
(the RDR's "about 122 per 60 days" from 286 others; this extraction's 318 others give 136; both are printed). These tests pin:

* order by baseline red-run count, with each numeric check's alarm line labelled as a proposal;
* the stop at the target, counted per run (a run that also fails a still-blocking check stays red), exactly (30% is not
  under 30%);
* an unclassified check (no ``class:`` header) never enters a batch, nor does a class-U one, one already demoted, or one
  another phase owns (an explicit list: ``cloud_leg`` is Phase 4, ``middleware`` is not Phase 3);
* the change text works at the level of tests: a module that is not wholly the check gets only its tests marked;
* the real committed extraction loads, and on this tree (no ``class:`` headers yet) it proposes nothing.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest
from _check_review_fixture import load

cr = load("check_review_b")
ROOT = Path(__file__).resolve().parents[2]
HEAD = "# owner: ci\n# guards: nexus-1; src/x/\n# class: A\n"


def _tree(tmp_path: Path, classes: dict[str, str | None], owner: str = "ci") -> Path:
    """A repo tree whose check module ``tests/test_<name>.py`` carries the given class (None: no header at all)."""
    for name, klass in classes.items():
        path = tmp_path / "tests" / f"test_{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        head = f"# owner: {owner}\n# guards: nexus-1; src/{name}/\n# class: {klass}\n" if klass else ""
        path.write_text(head + "def test_x():\n    pass\n", encoding="utf-8")
        if not klass:
            _list_as_check_module(tmp_path, f"tests/test_{name}.py")
    return tmp_path


def _list_as_check_module(tree: Path, rel: str) -> None:
    """A check module whose header is missing: listed in scripts/check-modules.txt, as the inventory does for a gate no marker finds."""
    listing = tree / "scripts" / "check-modules.txt"
    listing.parent.mkdir(parents=True, exist_ok=True)
    listing.write_text((listing.read_text(encoding="utf-8") if listing.exists() else "") + rel + "\n", encoding="utf-8")


def _baseline(reds: dict[str, int], other: int = 100, shared: dict[str, list[str]] | None = None, tests: dict[str, list[str]] | None = None) -> dict:
    """Accounting runs: ``reds[name]`` runs that fail only that check, plus ``shared`` runs failing several at once."""
    runs: dict[str, list[str]] = {}
    for name, n in reds.items():
        for i in range(n):
            runs[f"{name}-{i}"] = [name]
    for i, (_label, names) in enumerate((shared or {}).items()):
        runs[f"shared-{i}"] = list(names)
    modules = {name: [f"tests/test_{name}.py"] for name in {*reds, *(n for v in (shared or {}).values() for n in v)}}
    return {"other_runs": other, "accounting_runs": runs, "check_modules": modules, "check_tests": tests or {}}


def _batch(tmp_path, reds, classes, *, other=100, shared=None, size=10, **kw):
    base = cr.baseline_from_json(_baseline(reds, other, shared))
    return cr.build_batch(base, _tree(tmp_path, classes), size=size, **kw)


def test_the_batch_is_ordered_by_baseline_red_runs_largest_first(tmp_path):
    out = _batch(tmp_path, {"small": 3, "big": 30, "mid": 12}, {"small": "A", "big": "A", "mid": "A"}, other=1)
    assert [c["check"] for c in out["batch"]] == ["big", "mid", "small"]
    assert [c["red_runs"] for c in out["batch"]] == [30, 12, 3]


def test_the_batch_stops_when_the_projected_share_falls_under_the_target(tmp_path):
    # 100 other runs: accounting must fall under 3/7 * 100 = 42.8, so 42 or fewer still-blocking accounting runs.
    reds = {"a": 40, "b": 30, "c": 20, "d": 10}
    out = _batch(tmp_path, reds, dict.fromkeys(reds, "A"), other=100)
    assert out["before"]["accounting_runs"] == 100 and out["before"]["share"] == pytest.approx(0.5)
    assert [c["check"] for c in out["batch"]] == ["a", "b"]
    assert out["after"]["accounting_runs"] == 30 and out["after"]["share"] < 0.30
    assert out["target_reached"] is True and out["bound_from_this_extraction"]["accounting_runs_max"] == 42


def test_exactly_30_percent_is_not_under_the_target_and_29_is(tmp_path):
    t = Fraction(3, 10)
    assert cr.under_target(30, 70, t) is False and cr.under_target(29, 70, t) is True
    assert cr.max_accounting(70, t) == 29 and cr.max_accounting(286, t) == 122 and cr.max_accounting(318, t) == 136 and cr.max_accounting(7, t) == 2
    # demoting "big" leaves 30 accounting runs against 70 others: exactly 30%, so not yet under; "rest" is needed too
    out = _batch(tmp_path, {"big": 30, "rest": 30}, {"big": "A", "rest": "A"}, other=70, size=1)
    assert [c["check"] for c in out["batch"]] == ["big"] and out["after"]["accounting_runs"] == 30
    assert out["after"]["share"] == pytest.approx(0.30) and out["after"]["under_target"] is False
    assert out["target_reached"] is False and out["checks_to_target"] == 2


def test_a_target_never_reached_says_so_and_proposes_what_it_can(tmp_path):
    out = _batch(tmp_path, {"a": 40, "b": 30}, {"a": "A", "b": None}, other=40)
    assert [c["check"] for c in out["batch"]] == ["a"] and out["target_reached"] is False and out["checks_to_target"] is None
    assert [c["check"] for c in out["unclassified"]] == ["b"]
    assert out["floor_runs_still_blocking_after_all_candidates"]["unclassified"] == 30 and "No prefix" in out["unmet"]


def test_the_proposal_says_how_far_down_the_order_the_target_is_whatever_the_batch_size(tmp_path):
    reds = {"a": 40, "b": 30, "c": 20, "d": 10}
    out = _batch(tmp_path, reds, dict.fromkeys(reds, "A"), other=100, size=1)
    assert [c["check"] for c in out["batch"]] == ["a"] and out["target_reached"] is False and out["checks_to_target"] == 2


def test_an_unclassified_check_is_listed_and_never_put_in_a_batch(tmp_path):
    out = _batch(tmp_path, {"a": 40, "b": 50, "c": 5}, {"a": "A", "b": None, "c": "A"}, other=10, size=5)
    assert "b" not in [c["check"] for c in out["batch"]]
    assert [c["check"] for c in out["unclassified"]] == ["b"] and out["unclassified"][0]["red_runs"] == 50


def test_a_check_with_no_module_resolved_is_unclassified_too(tmp_path):
    base = cr.baseline_from_json({"other_runs": 10, "accounting_runs": {"1": ["mystery"], "2": ["mystery"]}, "check_modules": {}})
    out = cr.build_batch(base, _tree(tmp_path, {}), size=5)
    assert out["batch"] == [] and [c["check"] for c in out["unclassified"]] == ["mystery"]


def _plant(tree: Path, rel: str, klass: str | None) -> None:
    path = tree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text((f"# owner: ci\n# guards: nexus-1; src/x/\n# class: {klass}\n" if klass else "") + "def test_x():\n    pass\n", encoding="utf-8")
    if not klass:
        _list_as_check_module(tree, rel)


def test_a_step_check_with_two_modules_is_classed_only_when_both_agree(tmp_path):
    """The red-run report names a floor by its step, not a file; ``STEP_CHECK_MODULES`` says which modules hold it (the Windows
    conformance floor and the affected-integration floor are two scripts under one name)."""
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["non-vacuity floor"], "2": ["shard split check"]}, "check_modules": {}})
    floor_a, floor_b = cr.STEP_CHECK_MODULES["non-vacuity floor"]
    assert isinstance(floor_a, str) and isinstance(floor_b, str)
    _plant(tmp_path, floor_a, "A")
    _plant(tmp_path, floor_b, "U")
    _plant(tmp_path, cr.STEP_CHECK_MODULES["shard split check"], "A")
    out = cr.build_batch(base, tmp_path, size=5)
    assert [c["check"] for c in out["unclassified"]] == ["non-vacuity floor"], "one module of two disagrees: not classed"
    assert [c["check"] for c in out["batch"]] == ["shard split check"]
    _plant(tmp_path, floor_b, "A")
    again = cr.build_batch(base, tmp_path, size=5)
    assert again["unclassified"] == [] and [c["check"] for c in again["batch"]] == ["shard split check"]
    assert {c["check"]: c["why"] for c in again["excluded"]} == {"non-vacuity floor": "floor of a class U gate"}, "both modules agree on A, and the floor stays out"


def test_a_check_whose_tests_moved_reads_the_module_that_holds_them_now(tmp_path):
    """A check failed in one module in the window and its scans moved to another (the names are spelled in two parts: the
    no-automatic-trigger scan of the key-retirement routes fails on any script or test that names them)."""
    name, old, now = "retire_" + "keys", "tests/test_retire_" + "keys.py", "tests/test_retire_" + "keys_no_trigger.py"
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": [name]}, "check_modules": {name: [old]}})
    assert cr.MOVED_CHECK_MODULES[name] == (now,)
    _plant(tmp_path, old, None)
    _plant(tmp_path, now, "U")
    out = cr.build_batch(base, tmp_path, size=5)
    assert out["unclassified"] == [] and [(c["check"], c["why"]) for c in out["excluded"]] == [(name, "class U")]


def test_class_u_demoted_and_owned_checks_stay_out_of_the_batch_by_an_explicit_list(tmp_path):
    reds = {"user_facing": 50, "already": 40, "file_size_ratchet": 30, "plugin_ledger": 20, "cloud_leg": 15, "middleware_lint": 12, "ddl_ratchet": 11, "plain": 10}
    classes = dict.fromkeys(reds, "A") | {"user_facing": "U"}
    out = _batch(tmp_path, reds, classes, other=10, demoted={"already"})
    assert [c["check"] for c in out["batch"]] == ["middleware_lint", "plain"], "ddl in middleware is not the DDL ratchet"
    skipped = {c["check"]: c["why"] for c in out["excluded"]}
    assert skipped == {"user_facing": "class U", "already": "already demoted", "file_size_ratchet": "owned by Phase 3 (ceilings and budgets)",
                       "plugin_ledger": "owned by Phase 4 (ledgers)", "cloud_leg": "owned by Phase 4 (ledgers)", "ddl_ratchet": "owned by Phase 3 (ceilings and budgets)"}


def test_wire_pairing_is_phase_2_and_a_header_owner_of_release_is_noted_not_excluded(tmp_path):
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["wire pairing"], "2": ["relcheck"]},
                                  "check_modules": {"wire pairing": ["tests/test_wire_contract_pairing_lint.py"], "relcheck": ["tests/test_relcheck.py"]}})
    tree = _tree(tmp_path, {"relcheck": "A"}, owner="release")
    out = cr.build_batch(base, tree, size=3)
    assert {c["check"]: c["why"] for c in out["excluded"]}["wire pairing"] == "owned by Phase 2 (wire pairing)"
    assert "header owner release" in out["batch"][0]["ownership_note"]


def test_a_run_that_also_fails_a_still_blocking_check_stays_red(tmp_path):
    base = _baseline({"a": 2, "b": 1}, other=5, shared={"s": ["a", "b"]})
    out = cr.build_batch(cr.baseline_from_json(base), _tree(tmp_path, {"a": "A", "b": None}), size=1)
    assert [c["check"] for c in out["batch"]] == ["a"]
    assert out["before"]["accounting_runs"] == 4          # a-0, a-1, b-0, shared
    assert out["after"]["accounting_runs"] == 2           # b-0 and shared (b is still blocking there)


def test_the_floor_names_what_stays_blocking_class_u_and_phase_2_included(tmp_path):
    base = cr.baseline_from_json({"other_runs": 5, "accounting_runs": {"1": ["wire pairing"], "2": ["uonly"], "3": ["cloud_leg"], "4": ["mystery"], "5": ["plain"]},
                                  "check_modules": {"uonly": ["tests/test_uonly.py"], "plain": ["tests/test_plain.py"], "wire pairing": [], "cloud_leg": [], "mystery": []}})
    out = cr.build_batch(base, _tree(tmp_path, {"uonly": "U", "plain": "A"}), size=3)
    assert out["floor_runs_still_blocking_after_all_candidates"] == {"unclassified": 1, "class_u": 1, "phase_2": 1, "phase_3": 0, "phase_4": 1, "not_a_check": 0, "u_gate_floor": 0, "windows_set": 0}
    text = cr.render_batch_markdown(out)
    assert "class U 1" in text and "Phase 2 1" in text and "Phase 4 1" in text


def test_a_numeric_checks_alarm_line_is_a_labelled_proposal_from_its_value(tmp_path):
    out = _batch(tmp_path, {"budget_thing": 9}, {"budget_thing": "A"}, other=2, values={"budget_thing": 2000})
    (c,) = out["batch"]
    prop = c["alarm_line"]
    assert prop["label"] == "proposal" and prop["value"] == 2000 and prop["proposed"] > 2000 and prop["rule"].startswith("value +")


def test_the_advisory_job_and_push_gate_changes_come_from_the_consumers_of_the_module(tmp_path):
    tree = _tree(tmp_path, {"a": "A"})
    (tree / "scripts").mkdir()
    (tree / "scripts" / "push_check_gate.py").write_text("# runs test_a\n")
    (tree / ".github" / "workflows").mkdir(parents=True)
    (tree / ".github" / "workflows" / "ci.yml").write_text("jobs:\n  test-lint:\n    steps:\n      - run: pytest tests/test_a.py\n")
    out = cr.build_batch(cr.baseline_from_json(_baseline({"a": 5}, other=1, tests={"a": ["test_x"]})), tree, size=3)
    (c,) = out["batch"]
    text = "\n".join(c["changes"])
    assert "pytest.mark.class_a" in text and "scripts/push_check_gate.py" in text and "test-lint" in text


def test_a_module_that_is_not_wholly_the_check_gets_only_its_tests_marked(tmp_path):
    tree = tmp_path
    (tree / "tests").mkdir()
    (tree / "tests" / "test_mixed.py").write_text(HEAD + "import pytest\n\ndef test_the_check():\n    pass\n\ndef test_b():\n    pass\n\ndef test_c():\n    pass\n\ndef test_d():\n    pass\n")
    base = cr.baseline_from_json(_baseline({"mixed": 5}, other=1, tests={"mixed": ["test_the_check"]}))
    (c,) = cr.build_batch(base, tree, size=2)["batch"]
    text = "\n".join(c["changes"])
    assert "add pytest.mark.class_a to ONLY these test(s) (test_the_check)" in text and "--require tests/test_mixed::test_the_check=1" in text
    assert "the other 3 test(s) in the module stay blocking" in text and "pytestmark" not in text


def test_a_module_that_is_the_check_by_its_lint_pytestmark_is_marked_as_a_whole(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_whole.py").write_text(HEAD + "import pytest\npytestmark = pytest.mark.lint\n\ndef test_a():\n    pass\n\ndef test_b():\n    pass\n")
    base = cr.baseline_from_json(_baseline({"whole": 5}, other=1, tests={"whole": ["test_a"]}))
    (c,) = cr.build_batch(base, tmp_path, size=2)["batch"]
    text = "\n".join(c["changes"])
    assert "every test is the check" in text and "--require tests/test_whole=2" in text and "ONLY" not in text
    assert "collected node ids" in text and "-m class_a" in text, "the floor is the collect-only count, not the function count"


def test_the_markdown_names_every_check_its_count_and_both_bounds(tmp_path):
    out = _batch(tmp_path, {"a": 40, "b": 30}, {"a": "A", "b": "A"}, other=100, values={"a": 100})
    text = cr.render_batch_markdown(out)
    assert "`a`" in text and "proposal" in text and "40" in text and "30%" in text
    assert "this extraction: at most 42" in text and "the RDR's own figure: about 122" in text and "286 others" in text


def test_a_headed_class_a_check_is_batched_and_a_headed_class_u_check_is_not(tmp_path):
    out = _batch(tmp_path, {"movable": 20, "protects": 30}, {"movable": "A", "protects": "U"}, other=100)
    assert [c["check"] for c in out["batch"]] == ["movable"] and out["batch"][0]["class"] == "A"
    assert {c["check"]: c["why"] for c in out["excluded"]} == {"protects": "class U"}
    assert out["unclassified"] == [], "both modules carry a header"


def test_a_floor_of_a_class_u_gate_stays_out_of_the_batch_under_its_own_label(tmp_path):
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["non-vacuity floor"], "2": ["plain"]},
                                  "check_modules": {"plain": ["tests/test_plain.py"]}})
    for rel in cr.STEP_CHECK_MODULES["non-vacuity floor"]:
        _plant(tmp_path, rel, "A")
    _plant(tmp_path, "tests/test_plain.py", "A")
    out = cr.build_batch(base, tmp_path, size=5)
    assert [c["check"] for c in out["batch"]] == ["plain"]
    assert {c["check"]: c["why"] for c in out["excluded"]} == {"non-vacuity floor": "floor of a class U gate"}
    floor = out["floor_runs_still_blocking_after_all_candidates"]
    assert floor["u_gate_floor"] == 1 and floor["class_u"] == 0, "its runs are counted, under their own key"


def test_the_real_extraction_never_batches_the_non_vacuity_floor():
    out = cr.build_batch(cr.load_baseline(ROOT / "scripts/red-run-data/red-run-extraction-2026-09-23_2026-11-23.jsonl.gz"), ROOT, size=500)
    assert "non-vacuity floor" not in [c["check"] for c in out["batch"]]
    assert {c["check"]: c["why"] for c in out["excluded"]}["non-vacuity floor"] == "floor of a class U gate"


def test_a_check_with_no_header_is_decided_from_the_tree(tmp_path):
    """Deleted files, product tests, a retired check and an inline step are four different answers; only a check module without a header is unclassified."""
    _plant(tmp_path, "tests/test_headless.py", None)                 # a check module (listed) whose header is missing
    _plant(tmp_path, "tests/test_product.py", "A")                   # then made a plain product test below
    (tmp_path / "tests/test_product.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts/check-modules.txt").write_text("tests/test_headless.py\n", encoding="utf-8")
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["headless"], "2": ["product"], "3": ["gone"], "4": ["commit coverage audit"], "5": ["inline step"]},
                                  "check_modules": {"headless": ["tests/test_headless.py"], "product": ["tests/test_product.py"], "gone": ["tests/test_gone.py"]}})
    out = cr.build_batch(base, tmp_path, size=5)
    assert sorted(c["check"] for c in out["unclassified"]) == ["headless", "inline step"]
    assert {c["check"]: c["why"] for c in out["excluded"]} == {"product": "product test: no header by rule", "gone": "module deleted", "commit coverage audit": "retired"}
    assert out["floor_runs_still_blocking_after_all_candidates"]["not_a_check"] == 3


def test_a_moved_checks_failing_tests_are_those_its_new_module_defines(tmp_path):
    name, now = "retire_" + "keys", "tests/test_retire_" + "keys_no_trigger.py"
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": [name]}, "check_modules": {}, "check_tests": {name: ["test_stays_behind", "Cls.test_moved"]}})
    _plant(tmp_path, now, "A")
    (tmp_path / now).write_text(HEAD + "def test_other():\n    pass\n\nclass Cls:\n    def test_moved(self):\n        pass\n", encoding="utf-8")
    assert cr._moved_tests(tmp_path, name, base.check_tests[name]) == ["Cls.test_moved"]


def test_every_mapped_step_and_moved_module_exists_and_carries_a_header():
    """A wrong path in either map would classify nothing and fail no other test."""
    paths = [p for v in cr.STEP_CHECK_MODULES.values() for p in ((v,) if isinstance(v, str) else v)]
    paths += [p for v in cr.MOVED_CHECK_MODULES.values() for p in v]
    assert paths, "the maps are not empty"
    for rel in paths:
        assert cr.read_header_file(ROOT / rel) is not None, f"{rel} is missing or has no complete owner/guards/class header"


def test_every_java_gate_the_red_run_report_names_is_mapped_headed_and_in_the_check_inventory():
    """A Java gate reports as its class name and no extraction module maps it: the file must be in the map, carry a header and be
    listed in scripts/check-modules.txt (rule 2 of check_headers; the Java tree is outside the marker and ``class:`` walk)."""
    assert len(cr.JAVA_GATE_MODULES) == 12
    inventory = set(cr.check_headers.check_modules(ROOT))
    for name, rel in cr.JAVA_GATE_MODULES.items():
        assert cr.STEP_CHECK_MODULES[name] == rel
        assert Path(rel).stem == name and rel.endswith(f"/{name}.java")
        head = cr.read_header_file(ROOT / rel)
        assert head is not None, f"{rel} has no complete owner/guards/class header"
        assert head.klass in {"U", "A"} and head.guard_paths
        assert rel in inventory, f"{rel} is not in scripts/check-modules.txt"


_JAVA_BODY = """package dev.nexus.service.db;

import org.junit.jupiter.api.Test;

class RawSqlGateTest {
    @Test
    void mainTreeHasNoRawSql() {}

    @Test
    @org.junit.jupiter.api.DisplayName("the test tree only shrinks")
    void testTreeCountsOnlyShrink() {}

    @ParameterizedTest
    void everyRuleIsNamed(String rule) {}
}
"""


def _plant_java(tree: Path, name: str, klass: str, body: str = _JAVA_BODY, *, tagged: bool = False) -> None:
    rel = cr.JAVA_GATE_MODULES[name]
    path = tree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = f"// SPDX-License-Identifier: AGPL-3.0-or-later\n// owner: ci\n// guards: nexus-1; service/src/main/java\n// class: {klass}\n"
    text = head + body.replace("class RawSqlGateTest", ("@Tag(\"class_a\")\nclass RawSqlGateTest" if tagged else "class RawSqlGateTest"))
    path.write_text(text, encoding="utf-8")


def test_a_headed_class_a_java_gate_is_batched_with_the_java_mechanics_a_class_u_one_stays_class_u(tmp_path):
    """A JUnit gate is demoted by ``@Tag("class_a")`` (service/pom.xml excludes the group from the blocking run; service-ci.yml's report step
    runs it behind class_a_report.py --surefire), so it is proposed like a pytest check, with the Java steps in its changes."""
    gate = cr.JAVA_GATE_MODULES["RawSqlGateTest"]
    u_gate = cr.JAVA_GATE_MODULES["EgressGuardCensusTest"]
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["RawSqlGateTest", "EgressGuardCensusTest"], "2": ["RawSqlGateTest"], "3": ["plain"]},
                                  "check_modules": {"plain": ["tests/test_plain.py"]}})
    _plant_java(tmp_path, "RawSqlGateTest", "A")
    _plant_java(tmp_path, "EgressGuardCensusTest", "U", _JAVA_BODY.replace("RawSqlGateTest", "EgressGuardCensusTest"))
    _plant(tmp_path, "tests/test_plain.py", "A")
    out = cr.build_batch(base, tmp_path, size=5)
    assert [c["check"] for c in out["batch"]] == ["RawSqlGateTest", "plain"], "the Java gate is proposed, largest red-run count first"
    assert {c["check"]: (c["red_runs"], c["why"]) for c in out["excluded"]} == {"EgressGuardCensusTest": (1, "class U")}, "a class U Java gate stays class U"
    assert "java_gate" not in out["floor_runs_still_blocking_after_all_candidates"]
    java = next(c for c in out["batch"] if c["check"] == "RawSqlGateTest")
    text = "\n".join(java["changes"])
    fqcn = "dev.nexus.service.db.RawSqlGateTest"
    assert f"{gate}: add @Tag(\"class_a\") (org.junit.jupiter.api.Tag) to the class" in text
    assert f"`--require {fqcn}=3`" in text, "the floor is the class's three test methods, counted from the source"
    assert "Report the class-A Java gates" in text and "service-ci.yml" in text and "java-test-and-drift-guard" in text
    assert "no pytest.mark" not in text and "pytest.mark.class_a" not in text, "no pytest advice for a Java gate"
    md = cr.render_batch_markdown(out)
    assert "`RawSqlGateTest`: 2 baseline red runs" in md and f"`--require {fqcn}=3`" in md and "Java gate: no report mode yet" not in md


def test_a_java_gate_whose_baseline_names_some_of_its_tests_tags_only_those_methods(tmp_path):
    gate = cr.JAVA_GATE_MODULES["RawSqlGateTest"]
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["RawSqlGateTest"]}, "check_modules": {},
                                  "check_tests": {"RawSqlGateTest": ["dev.nexus.service.db.RawSqlGateTest.testTreeCountsOnlyShrink", "everyRuleIsNamed[1]"]}})
    _plant_java(tmp_path, "RawSqlGateTest", "A")
    (java,) = cr.build_batch(base, tmp_path, size=5)["batch"]
    text = "\n".join(java["changes"])
    fqcn = "dev.nexus.service.db.RawSqlGateTest"
    assert f"{gate}: add @Tag(\"class_a\") to ONLY these method(s) (testTreeCountsOnlyShrink, everyRuleIsNamed)" in text
    assert f"`--require {fqcn}::testTreeCountsOnlyShrink=1`" in text and f"`--require {fqcn}::everyRuleIsNamed=1`" in text
    assert "the other 1 test(s) in the class stay blocking" in text and f"{fqcn}=3" not in text


def test_a_java_gate_that_already_carries_the_tag_is_already_demoted_not_proposed_again(tmp_path):
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["RawSqlGateTest"]}, "check_modules": {}})
    _plant_java(tmp_path, "RawSqlGateTest", "A", tagged=True)
    out = cr.build_batch(base, tmp_path, size=5)
    assert out["batch"] == [] and [(c["check"], c["why"]) for c in out["excluded"]] == [("RawSqlGateTest", "already demoted")]


def test_a_class_a_check_with_a_python_and_a_java_module_gets_both_kinds_of_change(tmp_path):
    gate = cr.JAVA_GATE_MODULES["RawSqlGateTest"]
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["mixed"]}, "check_modules": {"mixed": ["tests/test_mixed.py", gate]}})
    _plant(tmp_path, "tests/test_mixed.py", "A")
    _plant_java(tmp_path, "RawSqlGateTest", "A")
    out = cr.build_batch(base, tmp_path, size=5)
    assert [c["check"] for c in out["batch"]] == ["mixed"] and out["excluded"] == []
    text = "\n".join(out["batch"][0]["changes"])
    assert "tests/test_mixed.py: " in text and f"{gate}: add @Tag" in text, "the pytest module gets its pytest change, the Java module the Java one"


def test_the_java_class_a_detection_reads_the_annotation_not_a_comment_or_a_string():
    assert cr.applies_class_a('@Tag("class_a")\nclass X {}\n')
    assert cr.applies_class_a('class X {\n    @Test @Tag("class_a")\n    void a() {}\n}\n')
    assert not cr.applies_class_a('// @Tag("class_a") is how a gate is demoted\n/**\n * @Tag("class_a")\n */\nclass X {}\n')
    assert not cr.applies_class_a("class X {}\n")
    assert cr.java_test_methods(_JAVA_BODY) == ["mainTreeHasNoRawSql", "testTreeCountsOnlyShrink", "everyRuleIsNamed"]


def test_the_windows_set_is_read_from_the_workflow_not_listed_here():
    paths, ignored = cr.windows_set_paths()
    assert "tests/daemon/" in paths and "tests/hooks/" in paths
    assert not any(p.startswith("-") or p == "no:cacheprovider" for p in paths), "option values are not paths"
    assert ignored and all(i.startswith("tests/") for i in ignored)
    assert cr.in_windows_set("tests/daemon/test_lifecycle_gate.py", paths, ignored)
    assert not cr.in_windows_set(ignored[0], paths, ignored), "an --ignore entry leaves the set"
    assert not cr.in_windows_set("tests/test_hooks.py", paths, ignored)


def test_a_class_a_check_the_windows_leg_runs_is_not_batched_a_re_mark_would_deselect_it(tmp_path):
    paths, ignored = cr.windows_set_paths()
    outside = next(i for i in ignored if i.startswith("tests/daemon/"))   # ignored by the set, so a re-mark is safe
    reds = {"inset": 9, "outside": 5, "plain": 3}
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {f"{n}-{i}": [n] for n, k in reds.items() for i in range(k)},
                                  "check_modules": {"inset": ["tests/daemon/test_lifecycle_gate.py"], "outside": [outside], "plain": ["tests/test_plain.py"]}})
    for rel in ("tests/daemon/test_lifecycle_gate.py", outside, "tests/test_plain.py"):
        _plant(tmp_path, rel, "A")
    out = cr.build_batch(base, tmp_path, size=10)
    assert [c["check"] for c in out["batch"]] == ["outside", "plain"]
    assert {c["check"]: c["why"] for c in out["excluded"]} == {"inset": cr.WINDOWS_SET_WHY}
    assert out["floor_runs_still_blocking_after_all_candidates"]["windows_set"] == 9


def test_the_real_extraction_batches_nothing_the_windows_set_runs():
    out = cr.build_batch(cr.load_baseline(ROOT / "scripts/red-run-data/red-run-extraction-2026-09-23_2026-11-23.jsonl.gz"), ROOT, size=500)
    batched = {c["check"] for c in out["batch"]}
    assert not batched & {"lifecycle_gate", "session_start_combined_budget", "t2_prefix_scan"}
    assert {c["check"] for c in out["excluded"] if c["why"] == cr.WINDOWS_SET_WHY} >= {"lifecycle_gate", "session_start_combined_budget", "t2_prefix_scan"}


def test_a_check_with_one_module_deleted_is_classed_by_the_module_that_is_left(tmp_path):
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": ["half"], "2": ["half"]},
                                  "check_modules": {"half": ["tests/test_half_gone.py", "tests/test_half.py"]}})
    _plant(tmp_path, "tests/test_half.py", "A")
    out = cr.build_batch(base, tmp_path, size=5)
    assert out["unclassified"] == [] and [c["check"] for c in out["batch"]] == ["half"]


def test_a_moved_check_batches_only_the_failing_tests_its_new_module_defines(tmp_path):
    name, now = "retire_" + "keys", "tests/test_retire_" + "keys_no_trigger.py"
    base = cr.baseline_from_json({"other_runs": 1, "accounting_runs": {"1": [name]}, "check_modules": {}, "check_tests": {name: ["test_stays_behind"]}})
    _plant(tmp_path, now, "A")
    (tmp_path / now).write_text(HEAD + "def test_a():\n    pass\n\ndef test_b():\n    pass\n", encoding="utf-8")
    changes = cr.build_batch(base, tmp_path, size=5)["batch"][0]["changes"]
    assert any("names no failing test" in c for c in changes) and not any("test_stays_behind" in c for c in changes)


def test_a_method_check_test_is_named_with_its_class_in_the_mark_and_the_floor_line(tmp_path):
    """The baseline names a test by its leaf; a method of a class is ``Class::test`` in the floor's node id prefix."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_cls.py").write_text(
        HEAD + "class TestSites:\n    def test_the_scan(self):\n        pass\n\n    def test_behaviour(self):\n        pass\n\ndef test_other():\n    pass\n")
    base = cr.baseline_from_json(_baseline({"cls": 5}, other=1, tests={"cls": ["test_the_scan"]}))
    (c,) = cr.build_batch(base, tmp_path, size=2)["batch"]
    text = "\n".join(c["changes"])
    assert "ONLY these test(s) (TestSites::test_the_scan)" in text and "--require tests/test_cls::TestSites::test_the_scan=1" in text
    assert "the other 2 test(s) in the module stay blocking" in text


def test_a_leaf_two_classes_share_lists_every_match_and_says_so(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_dup.py").write_text(
        HEAD + "class TestA:\n    def test_scan(self):\n        pass\n\nclass TestB:\n    def test_scan(self):\n        pass\n\n    def test_other(self):\n        pass\n")
    base = cr.baseline_from_json(_baseline({"dup": 5}, other=1, tests={"dup": ["test_scan"]}))
    (c,) = cr.build_batch(base, tmp_path, size=2)["batch"]
    text = "\n".join(c["changes"])
    assert "(TestA::test_scan, TestB::test_scan)" in text and "--require tests/test_dup::TestB::test_scan=1" in text
    assert "more than one class defines test_scan" in text and "the other 1 test(s)" in text


def test_a_full_class_test_name_from_the_baseline_matches_exactly_and_is_not_flagged_shared(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_dup.py").write_text(
        HEAD + "class TestA:\n    def test_scan(self):\n        pass\n\nclass TestB:\n    def test_scan(self):\n        pass\n")
    base = cr.baseline_from_json(_baseline({"dup": 5}, other=1, tests={"dup": ["TestB::test_scan"]}))
    (c,) = cr.build_batch(base, tmp_path, size=2)["batch"]
    text = "\n".join(c["changes"])
    assert "ONLY these test(s) (TestB::test_scan)" in text and "more than one class" not in text


def test_every_listed_check_test_is_a_test_function_of_its_module():
    base = cr.load_baseline(ROOT / "scripts/red-run-data/red-run-extraction-2026-09-23_2026-11-23.jsonl.gz")
    for check, names in cr.CHECK_TESTS.items():
        text = "".join((ROOT / m).read_text(encoding="utf-8") for m in base.modules[check])
        for name in names:
            assert f"def {name}(" in text, f"{check}: {name} is not a test function of {base.modules[check]}"


def test_the_real_extraction_loads_and_batches_only_class_a_checks_on_a_tree_with_class_headers():
    extraction = ROOT / "scripts/red-run-data/red-run-extraction-2026-09-23_2026-11-23.jsonl.gz"
    base = cr.load_baseline(extraction)
    assert base.total_runs == 788 and base.accounting_runs == 470, "the Phase 0 baseline"
    out = cr.build_batch(base, ROOT, size=50)
    assert out["bound_from_this_extraction"]["accounting_runs_max"] == 136 and out["bound_from_this_extraction"]["other_runs"] == 318
    assert out["bound_from_rdr"]["accounting_runs_max"] == 122 and out["before"]["other_runs"] == 318
    # The class headers (scripts/check_headers.py) have landed: a check whose modules all say class A may be batched, nothing else.
    assert len(out["batch"]) <= 50, "at most the batch size"
    assert all(c["class"] == "A" for c in out["batch"])
    for c in out["batch"]:
        heads = [cr.read_header_file(ROOT / m) for m in c["modules"]]
        assert heads and all(h is not None and h.klass == "A" for h in heads), c["check"]
    assert sum(out["other_breakdown"].values()) == 318
