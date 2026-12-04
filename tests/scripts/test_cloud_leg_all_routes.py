# SPDX-License-Identifier: AGPL-3.0-or-later
"""``cloud_leg.py plan --all-routes`` (nexus-clfse.1): the local candidate sweep drives every mapped route whatever the
wire ledger says, so a probe written against an old schema meets a new engine's constraints before the tag instead of
in production. Offline: no engine, no cloud; the live run is the documented pre-tag command."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from test_cloud_leg import _leg, _plan, _slots  # the sh harness: a stub op-auto, a window marker, a scratch HOME

REPO_ROOT = Path(__file__).resolve().parents[2]
LEG_PY = REPO_ROOT / "tests" / "e2e" / "lib" / "cloud_leg.py"

_spec = importlib.util.spec_from_file_location("cloud_leg_clfse1", LEG_PY)
cl = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["cloud_leg_clfse1"] = cl
_spec.loader.exec_module(cl)  # type: ignore[union-attr]

RUN = "r0123456abc"


def test_the_plan_is_the_core_plus_every_mapped_route_with_no_ledger() -> None:
    plan = cl.build_plan(RUN, None, None, all_routes=True)
    names = [s["name"] for s in plan["steps"]]
    route_steps = [s for s in plan["steps"] if not s["core"]]
    assert len(cl.ROUTE_MAP) >= 30, "the map shrank: the sweep would be examining almost nothing"
    assert len(route_steps) == len(cl.ROUTE_MAP) == plan["routes_driven"]
    assert {s["origin"] for s in route_steps} == {f"all-routes {r}" for r in cl.ROUTE_MAP}
    assert len(names) == len(set(names)), "two routes share one step name"
    assert [s["name"] for s in plan["steps"] if s["core"]] == [s.name for s in cl.core_steps() if not s.cleanup] + \
        [s.name for s in cl.core_steps() if s.cleanup]
    assert names[-4:] == ["store-delete", "scratch-delete", "memory-delete-threads", "identity-end"], "cleanup runs last"
    assert plan["all_routes"] is True and plan["failures"] == [] and plan["unmapped"] == [] and plan["skipped"] == []
    assert plan["floor"] == cl.core_floor(cl.core_steps()) == 12


def test_the_plan_does_not_depend_on_the_ledger(tmp_path: Path) -> None:
    """The sweep reads no ledger: its plan is the same whatever the ledger holds, and it records no ledger-driven entries."""
    plan = cl.build_plan(RUN, None, None, all_routes=True)
    assert plan["failures"] == [] and plan["ledger_entries"] == 0
    assert plan["ledger_driven"] == 0, "the routes are not ledger-driven; origin 'all-routes <route>' is not a ledger tag"
    # the ledger-driven plan for an empty ledger drives no route at all, which is the gap this closes
    empty = tmp_path / "wire.md"
    empty.write_text("# ledger\n\n## Unshipped\n\n## Shipped\n")
    assert cl.build_plan(RUN, empty, None, no_ledger_ok="x")["routes_driven"] == 0


def test_the_cli_plan_json_records_zero_ledger_driven(tmp_path: Path) -> None:
    out = tmp_path / "plan.json"
    assert cl.main(["plan", "--run", RUN, "--all-routes", "--out", str(out)]) == 0
    assert json.loads(out.read_text())["ledger_driven"] == 0


@pytest.mark.parametrize("over, fragment", [
    ({"cloud_engine": "0.1.207"}, "--cloud-engine"),
    ({"require_deployed": True}, "--require-deployed"),
    ({"core_only": True}, "--core-only"),
    ({"accept_skip": {"/v1/widgets/frob": "internal"}}, "--accept-skip"),
    ({"release": "v1.2.3"}, "--release"),
    ({"ledger": Path("wire.md")}, "--ledger"),
    ({"no_ledger_ok": "none shipped"}, "--no-ledger-entries-ok"),
])
def test_all_routes_is_refused_beside_a_cloud_run_a_core_only_run_or_a_ledger_option(over: dict, fragment: str) -> None:
    kw = {"release": None, "ledger": None, **over}
    release, ledger = kw.pop("release"), kw.pop("ledger")
    with pytest.raises(cl.Refusal, match=fragment):
        cl.build_plan(RUN, ledger, release, all_routes=True, **kw)


def test_the_report_footer_says_it_was_an_all_routes_sweep_not_a_ledger_run() -> None:
    plan = {**_plan(1, 1), "all_routes": True, "routes_driven": 37, "ledger_entries": 0, "ledger_driven": 0}
    text = cl.compare(plan, *_slots(1), environ={}).render()
    assert "ALL-ROUTES sweep: 37 mapped routes driven, independent of the wire ledger" in text
    assert "ledger entries driven" not in text and text.rstrip().endswith("CLOUD LEG PASSED")


# ── the CLI and cloud-leg.sh ────────────────────────────────────────────────

def test_the_cli_writes_the_plan_and_prints_the_route_count(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "plan.json"
    assert cl.main(["plan", "--run", RUN, "--all-routes", "--out", str(out)]) == 0
    plan = json.loads(out.read_text())
    assert len(plan["steps"]) == len(cl.core_steps()) + len(cl.ROUTE_MAP)
    printed = capsys.readouterr().out
    assert f"{len(cl.ROUTE_MAP)} routes driven" in printed and "ALL-ROUTES" in printed


@pytest.mark.parametrize("extra", [["--core-only"], ["--cloud-engine", "0.1.207"], ["--require-deployed"],
                                   ["--ledger", "wire.md"], ["--no-ledger-entries-ok", "none shipped"]])
def test_the_cli_refuses_all_routes_beside_those_flags(tmp_path: Path, extra: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cl.main(["plan", "--run", RUN, "--all-routes", "--out", str(tmp_path / "p.json"), *extra]) == 2
    err = capsys.readouterr().err
    assert "--all-routes" in err and extra[0] in err.split("not with", 1)[-1] and not (tmp_path / "p.json").exists()


def test_sh_plan_only_all_routes_local_vs_local_lists_every_route_and_creates_no_sandbox(tmp_path: Path) -> None:
    cp = _leg(tmp_path, "--local-vs-local", "--all-routes", "--plan-only")
    assert cp.returncode == 0, (cp.stdout, cp.stderr)
    assert f"{len(cl.ROUTE_MAP)} routes driven" in cp.stdout and "ALL-ROUTES" in cp.stdout
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(("cloudleg-work", "nxcs"))]


@pytest.mark.parametrize("extra, fragment", [
    ([], "--all-routes is the local candidate sweep"),                      # no --local-vs-local: never a cloud run
    (["--local-vs-local", "--core-only"], "reads no ledger"),
    # the older --require-deployed refusal also names that flag; only the all-routes guard says "reads no ledger"
    (["--local-vs-local", "--require-deployed"], "reads no ledger"),
    (["--local-vs-local", "--no-ledger-entries-ok", "none shipped"], "reads no ledger"),
    (["--local-vs-local", "--expect-red", "identity-seat-create@403:the cut fixes it"], "reads no ledger"),
    (["--local-vs-local", "--release", "v1.2.3"], "reads no ledger"),
    (["--local-vs-local", "--accept-skip", "/v1/x:why"], "reads no ledger"),
    (["--local-vs-local", "--ledger", "wire.md"], "reads no ledger"),
])
def test_sh_refuses_all_routes_beside_a_cloud_run_or_a_ledger_option(tmp_path: Path, extra: list[str], fragment: str) -> None:
    (tmp_path / "wire.md").write_text("# ledger\n")
    extra = [str(tmp_path / "wire.md") if x == "wire.md" else x for x in extra]
    cp = _leg(tmp_path, "--window", "w1", "--all-routes", "--plan-only", *extra)
    assert cp.returncode == 2 and "REFUSED" in cp.stderr and fragment in cp.stderr, (cp.returncode, cp.stdout, cp.stderr)
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(("cloudleg-work", "nxcs"))]


def test_the_cli_check_plan_and_compare_refuse_expect_red_on_an_all_routes_plan(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    plan = tmp_path / "plan.json"
    assert cl.main(["plan", "--run", RUN, "--all-routes", "--out", str(plan)]) == 0
    name = json.loads(plan.read_text())["steps"][0]["name"]
    pin = f"{name}@403:the cut fixes it"
    assert cl.main(["check-plan", "--plan", str(plan), "--expect-red", pin]) == 2
    assert "--expect-red" in capsys.readouterr().err
    with pytest.raises(cl.Refusal, match="--expect-red"):
        cl.compare(json.loads(plan.read_text()), [], [], expect_red=cl.parse_expect_red([pin]), environ={})


@pytest.mark.parametrize("host", ["cloud.example.com", "10.0.0.5", "api.nexus.example"])
def test_run_slot_and_compare_refuse_an_all_routes_plan_against_a_non_loopback_host(tmp_path: Path, host: str) -> None:
    plan = cl.build_plan(RUN, None, None, all_routes=True)
    with pytest.raises(cl.Refusal, match="not loopback"):
        cl.run_slot(plan, runner="unused", sandbox=tmp_path, host=host, workdir=tmp_path / "w", slot="local")
    with pytest.raises(cl.Refusal, match="not loopback"):
        cl.compare(plan, [], [], edge_host=host, environ={})


def test_run_slot_accepts_loopback_for_an_all_routes_plan(tmp_path: Path) -> None:
    plan = cl.build_plan(RUN, None, None, all_routes=True)
    for host in ("127.0.0.1", "localhost", "::1"):
        # past the guard the sandbox is missing, which is a different failure than the refusal
        with pytest.raises(Exception) as ei:
            cl.run_slot(plan, runner="unused", sandbox=tmp_path, host=host, workdir=tmp_path / "w", slot="local")
        assert not isinstance(ei.value, cl.Refusal) or "not loopback" not in str(ei.value)
