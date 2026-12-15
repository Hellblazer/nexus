# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl.4 (Sam, 2026-12-15, rule 4): Service CI for the cut never queues behind an older develop run, and a develop
push after the engine freeze cannot cancel the cut's run.

What this pins, in ``.github/workflows/service-ci.yml``:

* the exact ``cancel-in-progress`` expression: a pull request cancels, a develop push cancels only when the repository variable
  ``NX_SERVICE_CI_DEVELOP_CANCEL`` is ``on`` (unset, or anything else, keeps develop's no-cancel: GitHub fires a dispatch only
  when the workflow file on the default branch declares it, so the switch stays off until this change is on main), and nothing
  else does (main pushes, any other ref, a dispatched run);
* a ``workflow_dispatch`` run has its own per-sha group, distinct from the develop group, and never cancels. The cut
  dispatches Service CI on ``TAG_SHA``; develop pushes landing after the freeze cannot reach that run;
* a dispatched run tests the tree (the paths filter is not consulted) and refuses to run on a sha other than the one it
  was asked for;
* ``ci.yml`` keeps its develop slots with no cancel (cancelling on develop livelocked it under continuous pushes).

The group and cancel expressions are evaluated by a small Actions-expression evaluator below (the grammar these two
expressions use: ``&&``, ``||``, ``==``, ``!=``, ``!``, string literals, ``format``, ``endsWith``, context reads), so the
test shows what Actions would decide for a push, a dispatch and a later push, not only what the text says.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SERVICE_CI = ROOT / ".github" / "workflows" / "service-ci.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"

CANCEL = ("${{ github.event_name == 'pull_request' || (github.event_name == 'push' && github.ref == 'refs/heads/develop' "
          "&& vars.NX_SERVICE_CI_DEVELOP_CANCEL == 'on') }}")
GROUP = ("${{ github.event_name == 'workflow_dispatch' && format('service-ci-cut-{0}', github.sha) "
         "|| format('service-ci-{0}', github.ref) }}")


# ---- a small evaluator of GitHub Actions expressions -------------------------------------------------------------------

_TOKEN = re.compile(r"\s*(?:(&&|\|\||==|!=|[()!,])|'((?:[^']|'')*)'|(\d+)|([A-Za-z_][\w.]*))")


def _tokens(src: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    pos = 0
    src = src.strip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        assert m, f"cannot tokenize {src[pos:]!r}"
        op, text, num, name = m.groups()
        out.append(("op", op) if op else ("str", text.replace("''", "'")) if text is not None else ("num", int(num)) if num else ("name", name))
        pos = m.end()
    return out


def _truthy(v: Any) -> bool:
    return v not in ("", 0, None, False)


class _Eval:
    def __init__(self, src: str, ctx: dict[str, Any]) -> None:
        self.t, self.i, self.ctx = _tokens(src), 0, ctx

    def _peek(self) -> tuple[str, Any] | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def _eat(self, op: str | None = None) -> tuple[str, Any]:
        tok = self.t[self.i]
        assert op is None or tok == ("op", op), f"expected {op}, got {tok}"
        self.i += 1
        return tok

    def run(self) -> Any:
        v = self._or()
        assert self.i == len(self.t), f"trailing tokens {self.t[self.i:]}"
        return v

    def _or(self) -> Any:
        v = self._and()
        while self._peek() == ("op", "||"):
            self._eat()
            rhs = self._and()
            v = v if _truthy(v) else rhs  # Actions: || yields the first truthy operand, else the last
        return v

    def _and(self) -> Any:
        v = self._cmp()
        while self._peek() == ("op", "&&"):
            self._eat()
            rhs = self._cmp()
            v = rhs if _truthy(v) else v  # && yields the first falsy operand, else the last
        return v

    def _cmp(self) -> Any:
        v = self._unary()
        while self._peek() in (("op", "=="), ("op", "!=")):
            op = self._eat()[1]
            rhs = self._unary()
            same = (v.lower() == rhs.lower()) if isinstance(v, str) and isinstance(rhs, str) else v == rhs  # string compare ignores case
            v = same if op == "==" else not same
        return v

    def _unary(self) -> Any:
        if self._peek() == ("op", "!"):
            self._eat()
            return not _truthy(self._unary())
        return self._atom()

    def _atom(self) -> Any:
        kind, val = self._eat()
        if kind == "op":
            assert val == "(", f"unexpected {val}"
            v = self._or()
            self._eat(")")
            return v
        if kind in ("str", "num"):
            return val
        if self._peek() == ("op", "("):
            self._eat()
            args: list[Any] = []
            while self._peek() != ("op", ")"):
                args.append(self._or())
                if self._peek() == ("op", ","):
                    self._eat()
            self._eat(")")
            return self._call(val, args)
        return self.ctx.get(val, "")  # an unset variable or missing context key reads as the empty string

    @staticmethod
    def _call(name: str, args: list[Any]) -> Any:
        if name == "format":
            return re.sub(r"\{(\d+)\}", lambda m: str(args[1 + int(m.group(1))]), args[0])
        if name == "endsWith":
            return str(args[0]).lower().endswith(str(args[1]).lower())
        raise AssertionError(f"function {name} is not in this evaluator")


def evaluate(expr: str, **ctx: Any) -> Any:
    """A single ``${{ }}`` expression yields its value; text around expressions is a template and yields a string."""
    m = re.fullmatch(r"\s*\$\{\{(.*)\}\}\s*", expr, re.S)
    if m and "${{" not in m.group(1):
        return _Eval(m.group(1), ctx).run()
    return re.sub(r"\$\{\{(.*?)\}\}", lambda mm: str(_Eval(mm.group(1), ctx).run()), expr, flags=re.S)


def _ctx(event: str, ref: str, sha: str, **variables: str) -> dict[str, Any]:
    ctx: dict[str, Any] = {"github.event_name": event, "github.ref": ref, "github.sha": sha, "github.run_number": 7}
    ctx.update({f"vars.{k}": v for k, v in variables.items()})
    return ctx


# ---- the workflow ----------------------------------------------------------------------------------------------------------

def _workflow(path: Path) -> dict[str, Any]:
    doc = yaml.safe_load(path.read_text())
    doc["on"] = doc.pop(True, doc.get("on"))  # PyYAML reads the bare key `on` as the boolean True
    return doc


@pytest.fixture(scope="module")
def svc() -> dict[str, Any]:
    return _workflow(SERVICE_CI)


def test_the_cancel_expression_is_pinned_with_its_kill_switch(svc: dict[str, Any]) -> None:
    assert svc["concurrency"]["cancel-in-progress"] == CANCEL
    assert "NX_SERVICE_CI_DEVELOP_CANCEL" in CANCEL and "== 'on'" in CANCEL and "!= 'off'" not in CANCEL


def test_the_group_expression_is_pinned(svc: dict[str, Any]) -> None:
    assert svc["concurrency"]["group"] == GROUP


@pytest.mark.parametrize(("event", "ref", "variables", "cancels"), [
    ("pull_request", "refs/pull/12/merge", {}, True),
    ("pull_request", "refs/pull/12/merge", {"NX_SERVICE_CI_DEVELOP_CANCEL": "off"}, True),   # the switch is a develop switch only
    ("push", "refs/heads/develop", {}, False),         # unset: develop keeps its no-cancel (the default)
    ("push", "refs/heads/develop", {"NX_SERVICE_CI_DEVELOP_CANCEL": ""}, False),
    ("push", "refs/heads/develop", {"NX_SERVICE_CI_DEVELOP_CANCEL": "off"}, False),
    ("push", "refs/heads/develop", {"NX_SERVICE_CI_DEVELOP_CANCEL": "true"}, False),         # only the word `on` turns it on
    ("push", "refs/heads/develop", {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}, True),
    ("push", "refs/heads/develop", {"NX_SERVICE_CI_DEVELOP_CANCEL": "ON"}, True),            # Actions compares strings without case
    ("push", "refs/heads/main", {}, False),            # a main push is never cancelled
    ("push", "refs/heads/main", {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}, False),
    ("push", "refs/tags/engine-service-v0.1.213", {}, False),   # a tag run is never cancelled
    ("push", "refs/tags/engine-service-v0.1.213", {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}, False),
    ("push", "refs/heads/release/8.9.1", {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}, False),   # nor is a release-branch run
    ("workflow_dispatch", "refs/heads/develop", {}, False),
    ("workflow_dispatch", "refs/heads/cut/engine-service-v0.1.213", {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}, False),
    ("workflow_dispatch", "refs/heads/develop", {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}, False),
])
def test_what_cancels_what(svc: dict[str, Any], event: str, ref: str, variables: dict[str, str], cancels: bool) -> None:
    got = evaluate(svc["concurrency"]["cancel-in-progress"], **_ctx(event, ref, "s" * 40, **variables))
    assert got is cancels


def test_a_develop_push_after_the_freeze_cannot_cancel_the_cut_run(svc: dict[str, Any]) -> None:
    """Three runs: develop push at sha A, the cut's dispatch on the frozen sha T, a later develop push at sha B."""
    group, cancel = svc["concurrency"]["group"], svc["concurrency"]["cancel-in-progress"]
    on = {"NX_SERVICE_CI_DEVELOP_CANCEL": "on"}   # the worst case: develop cancels
    a = _ctx("push", "refs/heads/develop", "a" * 40, **on)
    t = _ctx("workflow_dispatch", "refs/heads/cut/engine-service-v0.1.213", "t" * 40, **on)
    b = _ctx("push", "refs/heads/develop", "b" * 40, **on)
    g_a, g_t, g_b = (evaluate(group, **c) for c in (a, t, b))
    assert g_a == g_b, "develop pushes still share one group, so a newer push supersedes an older one"
    assert g_t != g_b and g_t != g_a, "the cut's run is in no develop group: B's run cannot cancel it"
    assert g_t == "service-ci-cut-" + "t" * 40, "the cut's group is per sha"
    assert evaluate(cancel, **t) is False, "and a dispatched run never cancels anything in its own group"
    assert evaluate(cancel, **b) is True and g_b == g_a, "B does cancel A, which is the point of the change"
    other = _ctx("workflow_dispatch", "refs/heads/cut/engine-service-v0.1.214", "u" * 40, **on)
    assert evaluate(group, **other) != g_t, "two cuts never share a group"


def test_a_dispatch_on_the_same_sha_twice_queues_it_never_cancels_it(svc: dict[str, Any]) -> None:
    t = _ctx("workflow_dispatch", "refs/heads/cut/x", "t" * 40)
    assert evaluate(svc["concurrency"]["group"], **t) == evaluate(svc["concurrency"]["group"], **t)
    assert evaluate(svc["concurrency"]["cancel-in-progress"], **t) is False


def test_the_other_refs_keep_the_old_group_text(svc: dict[str, Any]) -> None:
    for event, ref in (("push", "refs/heads/develop"), ("push", "refs/heads/main"), ("pull_request", "refs/pull/3/merge")):
        assert evaluate(svc["concurrency"]["group"], **_ctx(event, ref, "x" * 40)) == f"service-ci-{ref}"


def test_the_workflow_accepts_a_dispatch_pinned_to_a_sha(svc: dict[str, Any]) -> None:
    on = svc["on"]
    assert "workflow_dispatch" in on
    sha_input = on["workflow_dispatch"]["inputs"]["sha"]
    assert sha_input["required"] is True
    assert on["push"]["branches"] == ["main", "develop"], "the push trigger is unchanged"
    assert on["push"]["paths"], "and keeps its paths filter"


def _step(job: dict[str, Any], *, name: str | None = None, id: str | None = None) -> dict[str, Any]:
    hits = [s for s in job["steps"] if (name and s.get("name", "").startswith(name)) or (id and s.get("id") == id)]
    assert len(hits) == 1, (name, id, hits)
    return hits[0]


def _run(step: dict[str, Any], tmp_path: Path, env: dict[str, str], subs: dict[str, str]) -> tuple[int, str]:
    """Run a step's shell with its ``${{ }}`` reads replaced by *subs*, as Actions would hand them over."""
    script = step["run"]
    for expr, value in subs.items():
        script = script.replace("${{ " + expr + " }}", value)
    assert "${{" not in script, script
    out = tmp_path / "gh_output"
    out.write_text("")
    proc = subprocess.run(["bash", "-c", script], env={**os.environ, **env, "GITHUB_OUTPUT": str(out)}, capture_output=True, text=True)
    return proc.returncode, out.read_text()


def test_a_dispatched_run_tests_the_tree_the_paths_filter_is_not_consulted(svc: dict[str, Any], tmp_path: Path) -> None:
    changes = svc["jobs"]["changes"]
    assert _step(changes, id="filter")["if"] == "github.event_name != 'workflow_dispatch'"
    decide = _step(changes, id="decide")

    def decided(event: str, service: str, same: str) -> tuple[int, str]:
        return _run(decide, tmp_path, {}, {"steps.filter.outputs.service": service, "steps.release_tag.outputs.same": same,
                                           "github.event_name": event})

    code, out = decided("workflow_dispatch", "", "false")      # the filter step did not run: its output is empty
    assert code == 0 and "service=true" in out
    # the other events decide as before: the filter's answer stands, and an empty answer still fails loud
    assert decided("push", "false", "false")[1].strip().endswith("service=false")
    assert decided("push", "true", "false")[1].strip().endswith("service=true")
    assert decided("push", "", "false")[0] != 0
    # the java job still keys on that output, so a dispatch runs it and a skipped job still reads as success on a PR
    assert svc["jobs"]["java-test-and-drift-guard"]["if"] == "needs.changes.outputs.service == 'true'"


def test_a_dispatched_run_refuses_a_sha_other_than_the_one_asked_for(svc: dict[str, Any], tmp_path: Path) -> None:
    guard = svc["jobs"]["changes"]["steps"][0]
    assert guard["if"] == "github.event_name == 'workflow_dispatch'"
    ok = subprocess.run(["bash", "-c", guard["run"]], env={**os.environ, "EXPECT": "t" * 40, "ACTUAL": "t" * 40}, capture_output=True, text=True)
    moved = subprocess.run(["bash", "-c", guard["run"]], env={**os.environ, "EXPECT": "t" * 40, "ACTUAL": "b" * 40}, capture_output=True, text=True)
    assert ok.returncode == 0
    assert moved.returncode != 0 and "::error::" in moved.stdout
    assert guard["env"] == {"EXPECT": "${{ inputs.sha }}", "ACTUAL": "${{ github.sha }}"}


def test_the_guard_runs_before_any_checkout(svc: dict[str, Any]) -> None:
    steps = svc["jobs"]["changes"]["steps"]
    assert steps[0].get("run") and "checkout" in steps[1]["uses"]


# ---- ci.yml is unchanged ---------------------------------------------------------------------------------------------------

def test_ci_yml_keeps_its_develop_slots_and_no_cancel_on_develop() -> None:
    ci = _workflow(CI)["concurrency"]
    assert ci["cancel-in-progress"] == "${{ github.ref != 'refs/heads/develop' }}"
    assert ci["group"].startswith("ci-${{ github.ref }}${{ github.ref == 'refs/heads/develop' && ")
    assert "'-slot0'" in ci["group"] and "'-slot1'" in ci["group"]
    for run_number in (10, 11, 12, 13):
        ctx = _ctx("push", "refs/heads/develop", "d" * 40)
        ctx["github.run_number"] = run_number
        assert evaluate(ci["cancel-in-progress"], **ctx) is False
        assert evaluate(ci["group"], **ctx) == "ci-refs/heads/develop" + ("-slot0" if run_number % 2 == 0 else "-slot1")
    pr = _ctx("pull_request", "refs/pull/9/merge", "p" * 40)
    assert evaluate(ci["cancel-in-progress"], **pr) is True
