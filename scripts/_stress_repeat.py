# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run every test of one pytest session N times, so the session's fixtures are set up once (nexus-zzbtl.26).

``scripts/stress_new_tests.py`` stresses an integration file 25 times under load. Each separate pytest process booted the engine
substrate (about 80 s under load, 18 s unloaded), 25 times. ``-p _stress_repeat --stress-repeat 25`` (the script copies this file to a directory it puts on ``PYTHONPATH``, so the checkout under test need not hold it) boots it once and repeats
the tests inside that one session.

The repetition is a session-scoped parameter on every test, so pytest orders the items run by run (every test once, then every test a
second time) and keeps session fixtures alive across the runs. The id of each item gains ``stressrun<N>``, so repeated tests do not
share a node id and the JUnit file says which run each case belongs to (:func:`run_of` reads it back). Without ``--stress-repeat``
the plugin does nothing. A module-scoped fixture is set up once per module per run, as it would be in a fresh process. A test that skips ``pytest_generate_tests`` (a
``unittest.TestCase``, a doctest) is not repeated; the script reads the shortfall as a case-count gap.
"""
from __future__ import annotations

import re

import pytest

#: The id part of the repetition: ``test_x[stressrun3]``, or ``test_x[arg-stressrun3]`` on a test that is parametrized already.
RUN_ID = "stressrun"
_RUN = re.compile(rf"(?<=[\[-]){RUN_ID}(\d+)(?=[\]-])")


def run_of(name: str) -> int | None:
    """The run (from 1) a JUnit case name belongs to, or None when it carries no repetition id."""
    found = _RUN.search(name)
    return int(found.group(1)) if found else None


def without_run(name: str) -> str:
    """*name* as the test is called without the repetition: ``test_x[stressrun3]`` is ``test_x``, ``test_x[a-stressrun3]`` is ``test_x[a]``."""
    return re.sub(r"\[\]$", "", re.sub(rf"(?<=\[){RUN_ID}\d+-|-?{RUN_ID}\d+(?=[\]-])", "", name))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--stress-repeat", type=int, default=0, metavar="N",
                     help="run every test N times in this session (scripts/stress_new_tests.py: one engine boot, N runs)")


@pytest.fixture(scope="session", name="_stress_run")
def stress_run(request: pytest.FixtureRequest) -> int:
    return request.param


@pytest.hookimpl(trylast=True)
def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    count = int(metafunc.config.getoption("--stress-repeat") or 0)
    if count < 1:
        return
    metafunc.fixturenames.append("_stress_run")
    metafunc.parametrize("_stress_run", range(1, count + 1), indirect=True, scope="session",
                         ids=[f"{RUN_ID}{n}" for n in range(1, count + 1)])
