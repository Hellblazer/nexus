# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-hwbj (GH #619): what the model reads first at session start.

The preflight's own contract -- silent when ``nx --version`` works, a loud
``## nx Preflight: FAILED`` marker when it does not, always exit 0 -- lives in
``tests/hooks/test_preflight_verb.py``. What this file runs is the registered
SessionStart commands in the order ``hooks.json`` gives them, on a machine whose
``nx`` is broken: the self-upgrade comes first, the FAILED marker next, and the
routing guidance after it, once, so the model sees the counter-signal above the
routing it counters.
"""
from __future__ import annotations


import pytest

from nexus.session_start_guidance import GUIDANCE_IMPERATIVE
from tests.hooks._registered import Box, matching

#: ``nx-hook`` for this box: the preflight and the guidance verbs run this checkout's own implementation, every other verb
#: prints a marker line so the order the entries ran in is in the output.
_NX_HOOK = """import sys
if sys.argv[1] in ("preflight", "session-start"):
    from nexus._hook_runtime.entry import main
    main()
else:
    sys.stdin.read()
    sys.stdout.write("[stub-verb:" + sys.argv[1] + "]\\n")
"""

_FAILED = "## nx Preflight: FAILED"
#: The lead of the routing guidance the ``session-start`` verb emits (taken from the product's own text); it must come once and after the marker.
_GUIDANCE = GUIDANCE_IMPERATIVE.split(":")[0]


@pytest.fixture(scope="module")
def combined_output(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Every command of the SessionStart group that runs on every start source, started in registered order with no ``nx``
    on PATH (so the preflight fails), their stdout joined as Claude Code adds it to the session."""
    box = Box(tmp_path_factory.mktemp("order"))
    box.fake("nx-hook", _NX_HOOK)
    payload = {"hook_event_name": "SessionStart", "source": "clear", "session_id": "order"}
    ran = matching("SessionStart", "clear")
    assert len(ran) >= 5, [r.label for r in ran]
    out = []
    for reg in ran:
        proc = box.run(reg.hook, payload)
        assert proc.returncode == 0, (reg.label, proc.returncode, proc.stderr)
        out.append(proc.stdout)
    return "".join(out)


def test_the_self_upgrade_runs_before_the_preflight_marker(combined_output: str) -> None:
    assert "[stub-verb:upgrade-auto]" in combined_output, combined_output
    assert _FAILED in combined_output, "the preflight did not fail on a box with no nx, so the marker is not in the output"
    assert combined_output.index("[stub-verb:upgrade-auto]") < combined_output.index(_FAILED)


def test_the_preflight_marker_lands_above_the_guidance(combined_output: str) -> None:
    assert _GUIDANCE in combined_output, "the session-start verb printed no guidance"
    assert combined_output.index(_FAILED) < combined_output.index(_GUIDANCE), (
        "the FAILED marker must come before the routing it counter-signals"
    )


def test_the_guidance_is_emitted_once_and_not_through_a_second_channel(combined_output: str) -> None:
    assert combined_output.count(_GUIDANCE) == 1, combined_output.count(_GUIDANCE)
    assert "using-nx-skills" not in combined_output, "the legacy using-nx-skills file is back in the session start"
