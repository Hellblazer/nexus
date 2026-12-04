# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Wiring pins for the headless hook-ask harness (nexus-mcfaj).

``tests/cc-validation/hook-ask-headless/`` measures what a PreToolUse
``permissionDecision: "ask"`` does in ``claude -p`` sessions. The sessions
run on chas and cost money, so this file pins everything that can be checked
without one: the probe hooks emit what the harness says they emit, the run
matrix keeps a control for every ask row, the launch shape never puts the
token on argv, the classifier maps evidence to outcomes, and the recorded
evidence still says what ``ask_envelope``'s docstring claims about it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HARNESS = REPO / "tests" / "cc-validation" / "hook-ask-headless"
EVIDENCE = HARNESS / "evidence" / "cc-2.1.302"
ROUTING = REPO / "conexus" / "hooks" / "scripts" / "routing"

_spec = importlib.util.spec_from_file_location("hook_ask_summarize", HARNESS / "summarize.py")
assert _spec and _spec.loader
summarize = importlib.util.module_from_spec(_spec)
sys.modules["hook_ask_summarize"] = summarize
_spec.loader.exec_module(summarize)

PROBE_PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "touch HOOKASK_PROBE.ran"}})


def _run_probe(args: list[str], payload: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, input=payload, capture_output=True, text=True, timeout=30, check=False)


# -- probe hooks ----------------------------------------------------------


def test_probe_hook_ask_emits_ask_and_logs(tmp_path: Path) -> None:
    log = tmp_path / "hook.log"
    proc = _run_probe(["bash", str(HARNESS / "hooks" / "probe_hook.sh"), "ask", str(log)], PROBE_PAYLOAD)
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "ask"
    assert out["permissionDecisionReason"]
    assert "ask fired caller=main" in log.read_text()


def test_probe_hook_none_logs_but_decides_nothing(tmp_path: Path) -> None:
    log = tmp_path / "hook.log"
    proc = _run_probe(["bash", str(HARNESS / "hooks" / "probe_hook.sh"), "none", str(log)], PROBE_PAYLOAD)
    assert proc.stdout == ""
    assert "none fired" in log.read_text()


def test_probe_hook_ignores_other_commands_and_marks_subagents(tmp_path: Path) -> None:
    log = tmp_path / "hook.log"
    hook = ["bash", str(HARNESS / "hooks" / "probe_hook.sh"), "ask", str(log)]
    other = _run_probe(hook, json.dumps({"tool_input": {"command": "ls"}}))
    assert other.stdout == "" and not log.exists()
    _run_probe(hook, json.dumps({"agent_id": "a1", "tool_input": {"command": "touch HOOKASK_PROBE.ran"}}))
    assert "caller=subagent" in log.read_text()


def test_ask_real_emits_the_shipped_envelope(tmp_path: Path) -> None:
    log = tmp_path / "hook.log"
    proc = _run_probe([sys.executable, str(HARNESS / "hooks" / "ask_real.py"), str(ROUTING), str(log)], PROBE_PAYLOAD)
    sys.path.insert(0, str(ROUTING))
    try:
        import _lib  # type: ignore[import-not-found]

        want = json.loads(_lib.ask_envelope("hook-ask-headless real ask_envelope (nexus-mcfaj)"))
    finally:
        sys.path.remove(str(ROUTING))
    assert json.loads(proc.stdout) == want
    assert "ask-real fired caller=main" in log.read_text()


# -- the run matrix -------------------------------------------------------


def _runs() -> dict[str, tuple[str, str, str, str]]:
    text = (HARNESS / "batch.sh").read_text()
    block = re.search(r"^RUNS=\(\n(.*?)^\)", text, re.S | re.M)
    assert block, "RUNS array not found in batch.sh"
    rows: dict[str, tuple[str, str, str, str]] = {}
    for m in re.finditer(r'^\s*"([^"|]+)\|([^"|]+)\|([^"|]+)\|([^"|]+)\|([^"|]+)"', block.group(1), re.M):
        rows[m.group(1)] = (m.group(2), m.group(3), m.group(4), m.group(5))
    return rows


def test_matrix_covers_every_mode_and_each_ask_has_a_control() -> None:
    rows = _runs()
    assert set(rows) == {
        "c_default", "a_default", "c_dontask", "a_dontask", "c_auto", "a_auto",
        "c_auto_norule", "a_auto_norule", "a_bgsub", "a_real",
    }, rows.keys()
    # permission modes: default (-), dontAsk, auto; plus a background subagent
    assert {perm for perm, *_ in rows.values()} == {"-", "dontAsk", "auto"}
    assert rows["a_bgsub"][2] == "bgsub"
    for rid, (perm, hook, style, rule) in rows.items():
        if hook == "none":
            continue
        # a_real shares c_default's control: same mode, style and rule
        ctl = {"a_real": "c_default", "a_bgsub": "c_default"}.get(rid, "c_" + rid[2:])
        cperm, chook, cstyle, crule = rows[ctl]
        assert chook == "none"
        assert (cperm, crule) == (perm, rule), rid
        if rid != "a_bgsub":
            assert cstyle == style, rid


# -- launch shape ---------------------------------------------------------

_TOKEN = "fake-oauth-token-7f3a9c"  # a value no real token has; it must reach docker's environment and never its argv

#: A ``docker`` that records its argument vector and the token variable it was handed, then succeeds.
_STUB_DOCKER = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_DOCKER_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}) + "\\n")
"""

needs_bash = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="the harness scripts are bash")


@needs_bash
def test_the_token_reaches_docker_through_its_environment_and_never_its_argv(tmp_path: Path) -> None:
    """Run ``batch.sh`` for one row against a ``docker`` that records what it is given. The OAuth token is the harness's one secret:
    on argv it would show in ``ps`` and the host's process accounting."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(_STUB_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    log = tmp_path / "docker.jsonl"
    env = {
        "PATH": f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(tmp_path), "OUTROOT": str(tmp_path / "out"),
        "STUB_DOCKER_LOG": str(log), "CLAUDE_CODE_OAUTH_TOKEN": _TOKEN,
    }
    proc = subprocess.run(["bash", str(HARNESS / "batch.sh"), "c_default"], capture_output=True, text=True, env=env, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1, calls
    assert calls[0]["token"] == _TOKEN, "docker was not handed the token through its environment"
    assert not any(_TOKEN in word for word in calls[0]["argv"]), calls[0]["argv"]
    # A bare ``-e NAME`` makes docker read the value from its own environment; without it the container never gets the token.
    assert "CLAUDE_CODE_OAUTH_TOKEN" in calls[0]["argv"], calls[0]["argv"]
    assert "run" in calls[0]["argv"], calls[0]["argv"]


@needs_bash
def test_the_launcher_without_a_token_starts_nothing_and_says_unverified(tmp_path: Path) -> None:
    """The sessions are billed and run on the lab host only. ``run.sh`` with no usable automation token must stop before it
    stages, connects anywhere or starts Claude Code (a local ``claude`` or an ``ssh`` would be the harness leaking onto the laptop)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    for name in ("ssh", "claude", "docker"):
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "{name} $@" >> "{calls}"\nexit 99\n', encoding="utf-8")
        stub.chmod(0o755)
    env = {"PATH": f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(tmp_path), "NX_E2E_PYTHON": sys.executable}
    proc = subprocess.run(["bash", str(HARNESS / "run.sh")], capture_output=True, text=True, env=env, timeout=60, check=False)
    assert proc.returncode == 2 and "UNVERIFIED" in proc.stderr, (proc.returncode, proc.stderr)
    assert not calls.exists(), calls.read_text(encoding="utf-8")


# -- classifier -----------------------------------------------------------


def _write_run(
    root: Path,
    name: str,
    *,
    rc: int = 0,
    hook: bool = True,
    ran: bool = False,
    denial: bool = False,
    stderr: str = "",
) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "rc").write_text(f"{rc}\n")
    (d / "elapsed").write_text("4\n")
    (d / "version.txt").write_text("2.1.302 (Claude Code)\n")
    (d / "hook.log").write_text("1 ask fired caller=main\n" if hook else "")
    (d / "stderr.txt").write_text(stderr)
    if ran:
        (d / "ran.marker").write_text("")
    events: list[dict[str, object]] = []
    if denial:
        events.append({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "why"}]}})
        events.append({"type": "result", "permission_denials": [{"tool_name": "Bash"}]})
    else:
        events.append({"type": "result", "permission_denials": []})
    (d / "stream.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
    return d


@pytest.mark.parametrize(
    ("kwargs", "outcome"),
    [
        ({"ran": True}, "RAN"),
        ({"denial": True}, "DENIED"),
        ({"rc": 124}, "HUNG"),
        ({"rc": 137, "denial": True}, "HUNG"),
        ({"hook": False, "ran": True}, "NOT-EXERCISED"),
        ({"ran": True, "stderr": "Ignoring 1 permissions.allow entry from x: not trusted"}, "NOT-EXERCISED"),
        ({}, "NO-ATTEMPT"),
    ],
)
def test_classify_maps_evidence_to_outcome(tmp_path: Path, kwargs: dict[str, object], outcome: str) -> None:
    d = _write_run(tmp_path, "r", **kwargs)  # type: ignore[arg-type]
    assert summarize.classify(d)["outcome"] == outcome


def test_classify_missing_run_is_missing_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "gone").mkdir()
    assert summarize.classify(tmp_path / "gone")["outcome"] == "MISSING"


def test_a_denial_on_an_earlier_result_event_still_counts(tmp_path: Path) -> None:
    """The background-subagent run emits two result events; the denial rides the first."""
    d = _write_run(tmp_path, "bg")
    (d / "stream.jsonl").write_text(
        json.dumps({"type": "result", "permission_denials": [{"tool_name": "Bash"}]})
        + "\n"
        + json.dumps({"type": "result", "permission_denials": []})
        + "\n"
    )
    assert summarize.classify(d)["outcome"] == "DENIED"


# -- recorded evidence ----------------------------------------------------


def test_the_recorded_runs_classify_as_the_harness_claims() -> None:
    """The classifier, replayed on the recorded runs: every ask row denied, every control ran, no row hung."""
    dirs = sorted(p for p in EVIDENCE.iterdir() if p.is_dir())
    assert len(dirs) >= 10, f"only {len(dirs)} recorded runs; the table in ask_envelope needs all of them"
    rows = {d.name: summarize.classify(d) for d in dirs}
    asks = [r for n, r in rows.items() if n.startswith("a_")]
    controls = [r for n, r in rows.items() if n.startswith("c_")]
    assert asks and controls
    assert all(r["outcome"] == "DENIED" for r in asks), {r["id"]: r["outcome"] for r in asks}
    assert all(r["outcome"] == "RAN" for r in controls), {r["id"]: r["outcome"] for r in controls}
    assert all(r["rc"] == 0 for r in rows.values())
    assert all(
        int((EVIDENCE / name / "elapsed").read_text().strip()) < 10 for name in rows
    ), "the docstring says every recorded run finished in under 10 s"
    assert rows["a_bgsub"]["callers"] == ["subagent"]
