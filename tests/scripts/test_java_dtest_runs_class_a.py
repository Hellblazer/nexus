# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 (nexus-2jomg.2): a Java gate tagged ``class_a`` is out of the blocking surefire run, so a run that names it by
``-Dtest=`` under the pom's default excluded groups runs ZERO of its tests (surefire.failIfNoSpecifiedTests=false hides that). The three
scripts that run a class by name allow the tag, so a demoted gate still runs where it is asked for by name.
"""
from __future__ import annotations

import meta_tests as mt
import select_affected_tests as sat
import stage0_checks as s0

ALLOW = "-Dtest.excluded.groups=integration,measurement"


def test_the_stage_0_walker_run_allows_the_class_a_group():
    argv = s0.java_command(list(s0.JAVA_WALKERS), hand=True, lab_class="")
    assert ALLOW in argv, "a walker tagged class_a would run zero tests and turn the leg red"
    assert not any("class_a" in a for a in argv)


def test_the_meta_test_java_line_allows_the_class_a_group():
    sel = mt.Selection(known={}, java_known=[], java={"service/src/test/java/dev/nexus/service/db/RawSqlGateTest.java": "walks"})
    assert ALLOW in (mt.java_command(sel) or "")


def test_the_service_change_note_allows_the_class_a_group(tmp_path):
    picked = sat.Selection()
    sat._service(tmp_path, sat.Index(files={}), ["service/src/test/java/dev/nexus/service/AFooTest.java"], picked, {}, False, sat.Selection(), sat.Selection())
    (note,) = [n for n in picked.notes if n.startswith("service/ changed: run the touched engine classes")]
    assert ALLOW in note


def test_the_stage_0_reproduce_line_names_the_group_too():
    assert ALLOW in s0._java_reproduce("lab-m")

