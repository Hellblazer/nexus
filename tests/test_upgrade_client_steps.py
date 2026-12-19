# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx upgrade --client-steps``: the interactive upgrade's local steps, with nothing that restarts a service.

8.8.0 shakedown: a coordinated rollout (``scripts/claude-restart-sessions``) reinstalls nx, updates the plugins and
restarts the Claude sessions, and never runs ``nx upgrade``, so it skipped the git-hook refresh, the beads PRIME
install, the retired-plugin check and the generated-agent refresh. Plain ``nx upgrade`` cannot be the fix: it can
install the engine, run data rungs and cycle the storage service, which a rollout does in its own order.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import nexus.beads_prime as bp
import nexus.commands.agents_cmd as agents_cmd
import nexus.commands.upgrade as up
import nexus.plugin_lockstep as pl
import nexus.upgrade_finish as uf
from nexus.cli import main
from nexus.upgrade_finish import SkewReport, StaleProcess, check_version_transition, upgrade_invocation
from nexus.daemon.service_registry import ServiceRegistry, service_identity, mint_owner_token

#: Everything `nx upgrade` can do that restarts, stops or installs the service, runs a data step, or fetches plugins.
_FORBIDDEN = (
    "_cycle_supervised_daemons_to_current",
    "_cycle_storage_service_to_current",
    "_restart",
    "_restart_engine_for_moves",
    "_converge_preconditions",
    "_run_upgrade",
    "_run_ladder",
    "_wait_for_engine_data_moves",
    "_converge_plugins",
)

_STEP_NAMES = ("hooks", "retired", "agents", "prime")


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("NX_UPGRADE_UNATTENDED", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # `agents_cmd` reads its two paths from HOME when it is imported: point them at the temp home, or the agent step
    # of every test below would compare and rewrite the real ~/.claude/agents/worktree-developer.md.
    monkeypatch.setattr(agents_cmd, "AGENTS_DIR", home / ".claude" / "agents")
    monkeypatch.setattr(agents_cmd, "INSTALLED_PLUGINS", home / ".claude" / "plugins" / "installed_plugins.json")
    return {"cfg": cfg, "home": home}


def _record_steps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(up, "_refresh_all_git_hooks", lambda: seen.append("hooks"))
    monkeypatch.setattr(up, "_check_retired_plugins", lambda: seen.append("retired"))
    monkeypatch.setattr(up, "_refresh_generated_agents", lambda **kw: seen.append("agents"))
    monkeypatch.setattr(up, "_install_beads_prime_best_effort", lambda **kw: seen.append("prime"))
    return seen


def _forbid_the_rest(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace every restart/install/data-step function of the module with a recorder that fails the run."""
    entered: list[str] = []

    def make(name: str):
        def _entered(*a, **kw):
            entered.append(name)
            raise AssertionError(f"nx upgrade --client-steps entered {name}")

        return _entered

    for name in _FORBIDDEN:
        assert hasattr(up, name), f"{name} no longer exists: update this guard to the function that replaced it"
        monkeypatch.setattr(up, name, make(name))
    return entered


def test_it_runs_exactly_the_four_local_steps_in_order(box, monkeypatch) -> None:
    seen = _record_steps(monkeypatch)
    entered = _forbid_the_rest(monkeypatch)
    result = CliRunner().invoke(main, ["upgrade", "--client-steps"])
    assert result.exit_code == 0, result.output
    assert seen == list(_STEP_NAMES), seen
    assert entered == []
    assert "Step 4 of 4" in result.output and "Step 5" not in result.output, result.output


def test_it_declares_no_other_step(box) -> None:
    steps = up._client_steps(no_beads_prime=False)
    assert [what for what, _detail, _run in steps] == [
        "Refresh the nexus git hooks in registered repos",
        "Check for retired plugin installs",
        "Refresh the generated agents",
        "Install the beads PRIME file",
    ]


def test_the_beads_prime_step_is_a_persons_step_and_is_left_out_of_an_unattended_run(box, monkeypatch) -> None:
    """nexus-sby49.4 D3: a file under the user's home is never written by an unattended run, even in this mode."""
    monkeypatch.setenv("NX_UPGRADE_UNATTENDED", "1")
    assert [what for what, _d, _r in up._client_steps(no_beads_prime=False)] == [
        "Refresh the nexus git hooks in registered repos",
        "Check for retired plugin installs",
        "Refresh the generated agents",
    ]


def test_no_beads_prime_reaches_the_prime_step(box, monkeypatch) -> None:
    received: list[bool] = []
    monkeypatch.setattr(up, "_refresh_all_git_hooks", lambda: None)
    monkeypatch.setattr(up, "_check_retired_plugins", lambda: None)
    monkeypatch.setattr(up, "_refresh_generated_agents", lambda **kw: None)
    monkeypatch.setattr(up, "_install_beads_prime_best_effort", lambda *, no_beads_prime=False: received.append(no_beads_prime))
    assert CliRunner().invoke(main, ["upgrade", "--client-steps", "--no-beads-prime"]).exit_code == 0
    assert CliRunner().invoke(main, ["upgrade", "--client-steps"]).exit_code == 0
    assert received == [True, False]


def test_a_persisted_beads_prime_manage_false_is_honoured(box, monkeypatch) -> None:
    monkeypatch.setattr(up, "_refresh_all_git_hooks", lambda: None)
    monkeypatch.setattr(up, "_check_retired_plugins", lambda: None)
    monkeypatch.setattr(up, "_refresh_generated_agents", lambda **kw: None)
    monkeypatch.setattr("nexus.config.load_config", lambda: {"beads_prime": {"manage": False}})
    wrote: list[object] = []
    monkeypatch.setattr(bp, "install", lambda *a, **kw: wrote.append(a))
    result = CliRunner().invoke(main, ["upgrade", "--client-steps"])
    assert result.exit_code == 0, result.output
    assert "skipped (beads_prime.manage is set to false)" in result.output
    assert wrote == []


@pytest.mark.parametrize("other", ["--auto", "--dry-run", "--skip-t3"])
def test_it_refuses_to_combine_with_the_modes_it_would_contradict(box, monkeypatch, other) -> None:
    seen = _record_steps(monkeypatch)
    result = CliRunner().invoke(main, ["upgrade", "--client-steps", other])
    assert result.exit_code == 2, result.output
    assert "--client-steps" in result.output and other in result.output
    assert seen == []


def test_the_retired_plugin_check_runs_alone_and_is_still_part_of_the_plugin_step(box, monkeypatch) -> None:
    monkeypatch.setattr(pl, "retired_plugin_installs", lambda: ["nx@nexus-plugins"])
    monkeypatch.setattr(pl, "converge_plugins", lambda **kw: (_ for _ in ()).throw(AssertionError("marketplace fetch")))
    said: list[str] = []
    monkeypatch.setattr(up.click, "echo", lambda msg="", **kw: said.append(str(msg)))
    up._check_retired_plugins()
    assert any("Retired plugin nx@nexus-plugins is still installed" in line for line in said), said
    # the plugin step still reports it after the lockstep (nexus-qocnk), through the same function
    said.clear()
    monkeypatch.setattr(pl, "converge_plugins", lambda **kw: object())
    monkeypatch.setattr(pl, "render", lambda report, echo: None)
    up._converge_plugins(dry_run=False)
    assert any("Retired plugin nx@nexus-plugins" in line for line in said), said


# -- the pid test: a real long-lived process stands in for the storage service ----------------------------------

def _spawn_dummy_service() -> subprocess.Popen:
    # Bounded: it exits by itself even if the test's cleanup never runs.
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


#: Outlives the subprocess test's 180 s timeout. Nothing heartbeats this lease, and its endpoint (port 1) never answers
#: /health, so once the TTL passes any reader reaps it as an orphan. At the 3 s default a `nx upgrade` child that took
#: longer than that to reach discover() on a loaded CI shard deleted the record, and the test reported "the
#: service's lease record changed" (develop run 50073038962, shard 2/6).
_STALE_LEASE_TTL_S = 600.0


def _register_stale_service(cfg: Path, pid: int):
    """A live lease for the storage service whose version is behind this client: the exact state in which
    `nx upgrade` cycles it (`_cycle_storage_service_to_current`)."""
    registry = ServiceRegistry(dir=cfg, tier="storage_service", ttl=_STALE_LEASE_TTL_S)
    scope = service_identity()
    record = registry.publish(
        scope, endpoint={"host": "127.0.0.1", "port": 1}, version="0.0.1-stale",
        owner_token=mint_owner_token(), payload={"supervisor_pid": pid, "pid": pid},
    )
    return registry, scope, record


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.fixture
def service(box):
    proc = _spawn_dummy_service()
    try:
        registry, scope, record = _register_stale_service(box["cfg"], proc.pid)
        yield {"proc": proc, "registry": registry, "scope": scope, "record": record}
    finally:
        proc.terminate()  # our own child
        proc.wait(timeout=10)


def test_client_steps_leave_a_running_stale_service_untouched(box, service, monkeypatch) -> None:
    """The stale lease is what makes plain `nx upgrade` stop and start the service. Here the real restart functions
    are replaced by recorders that fail the run, the signalling calls and every spawned argv are recorded, and
    the process whose pid the registry holds must be the same live process afterwards."""
    pid = service["proc"].pid
    entered = _forbid_the_rest(monkeypatch)
    # The hooks step reads the registered repos from the catalog, which needs a tenant this in-process test does not
    # set up; the subprocess test below runs that step for real.
    monkeypatch.setattr(up, "_refresh_all_git_hooks", lambda: None)
    signals: list[tuple[int, int]] = []
    real_kill = os.kill

    def kill(p: int, sig: int) -> None:
        if sig != 0:
            signals.append((p, sig))
        real_kill(p, sig)

    monkeypatch.setattr(os, "kill", kill)
    spawned: list[list[str]] = []
    real_init = subprocess.Popen.__init__

    def init(self, args, *a, **kw):
        spawned.append([str(x) for x in (args if isinstance(args, (list, tuple)) else [args])])
        real_init(self, args, *a, **kw)

    monkeypatch.setattr(subprocess.Popen, "__init__", init)

    result = CliRunner().invoke(main, ["upgrade", "--client-steps"])

    assert result.exit_code == 0, result.output
    assert entered == []
    assert signals == [], f"a signal was sent: {signals}"
    assert not [argv for argv in spawned if "service" in argv or "daemon" in argv or "launchctl" in argv], spawned
    assert _alive(pid) and service["proc"].poll() is None
    now = service["registry"].discover(service["scope"])
    assert now is not None and now.payload["supervisor_pid"] == pid
    assert now.generation == service["record"].generation and now.version == service["record"].version


def test_a_real_client_steps_process_leaves_the_registered_service_running(box, service, tmp_path) -> None:
    """The same, end to end: a fresh `nx upgrade --client-steps` process with the lease on disk where the CLI reads
    it, and the service's lease record byte-for-byte as it was. (The root group's finish pass returns early in a
    development checkout, so what it would do on an installed box is `test_the_finish_pass_...` below.)"""
    pid = service["proc"].pid
    lease_files = sorted(p for p in box["cfg"].iterdir() if p.is_file())
    before = {p.name: p.read_bytes() for p in lease_files}
    assert before, "the registry wrote no lease file under the config dir"
    keep = {"NX_TEST_T2_SUBSTRATE"}
    env = {
        k: v for k, v in os.environ.items()
        if not (k.startswith(("NX_", "NEXUS_")) or k == "CLAUDE_CONFIG_DIR") or k in keep
    }
    env.update(NEXUS_CONFIG_DIR=str(box["cfg"]), HOME=str(box["home"]), NX_TEST_T2_SUBSTRATE="none")
    proc = subprocess.run(
        [sys.executable, "-c", "from nexus.cli import main; main()", "upgrade", "--client-steps"],
        env=env, capture_output=True, text=True, timeout=180, cwd=str(tmp_path),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Step 4 of 4" in proc.stdout, proc.stdout
    assert _alive(pid) and service["proc"].poll() is None
    after = {p.name: p.read_bytes() for p in lease_files if p.exists()}
    lease = next(n for n in before if n.startswith("storage_service") and not n.endswith(".lock"))
    assert after.get(lease) == before[lease], "the service's lease record changed"
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        assert _alive(pid)
        time.sleep(0.1)


# -- the root group's finish pass --------------------------------------------------------------------------------

def test_the_finish_pass_of_a_client_steps_run_only_reports_the_engine(box, monkeypatch) -> None:
    """The root group's version-transition pass runs before the subcommand. Like `--auto`, this mode asks it to
    report a stale engine and not to install one."""
    calls: list[dict] = []
    monkeypatch.setattr(uf, "check_version_transition", lambda config_dir, **kw: calls.append(kw))
    _record_steps(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["nx", "upgrade", "--client-steps"])
    assert CliRunner().invoke(main, ["upgrade", "--client-steps"]).exit_code == 0
    assert calls and calls[0]["engine_report_only"] is True, calls


def test_the_finish_pass_does_not_promise_work_this_mode_does_not_do() -> None:
    """`nx upgrade` makes the finish pass say "the next step performs this" about the ladder and the service cycle;
    this mode does neither, so it must not borrow that wording."""
    plain = upgrade_invocation(["upgrade"])
    assert plain is not None and plain.walks_ladder and plain.cycles_service
    mode = upgrade_invocation(["upgrade", "--client-steps"])
    assert mode is not None and not mode.walks_ladder and not mode.cycles_service


def _finish_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str]):
    """Run the root group's version-transition pass for *argv* on a box that has just changed version and holds a
    stale aspect-worker and a stale MinerU, with every signalling or spawning seam replaced by a recorder.
    Returns ``(summary line, what was touched, rung-detect calls)``."""
    touched: list[str] = []
    callouts: list[bool] = []
    (tmp_path / "last_seen_version").write_text("8.7.0\n")
    report = SkewReport(installed_version="8.8.0")
    report.stale = [
        StaleProcess(pid=4242, kind="aspect-worker", command="nx aspect-worker", age_s=900),
        StaleProcess(pid=4343, kind="mineru", command="mineru-api", age_s=900),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(uf, "install_mtime_and_version", lambda: (0.0, "8.8.0"))
    monkeypatch.setattr(uf, "running_from_tool_install", lambda: True)
    monkeypatch.setattr(uf, "detect_stale_processes", lambda: report)
    monkeypatch.setattr(uf, "converge_engine", lambda *a, **kw: [])
    monkeypatch.setattr(uf, "converge_service_autostart_unit", lambda *a, **kw: [])
    monkeypatch.setattr(uf, "heal_diag_view", lambda *a, **kw: [])
    monkeypatch.setattr(uf, "unload_stale_t2_launchagent", lambda *a, **kw: [])
    monkeypatch.setattr(uf, "unload_stale_service_launchagent", lambda *a, **kw: [])
    monkeypatch.setattr(uf, "process_command", lambda pid: "nexus aspect-worker")
    monkeypatch.setattr(uf, "_process_markers", lambda: ("nexus",))
    monkeypatch.setattr(uf, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(uf, "_classify_pid", lambda pid, command: "mineru")
    monkeypatch.setattr(uf, "_pdf_stack_available_for_restart", lambda: True)
    monkeypatch.setattr("nexus.daemon.mineru_lifecycle.spawn_policy_allows", lambda: True)

    def stop(pid):
        touched.append(f"request_graceful_stop({pid})")
        return SimpleNamespace(refused=False, gone=False, sent=True, error=None)

    def ensure(**kw):
        touched.append("ensure_aspect_worker_daemon")
        return True

    def spawn(argv, *a, **kw):
        touched.append("spawn " + " ".join(map(str, argv)))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(uf, "request_graceful_stop", stop)
    monkeypatch.setattr("nexus.daemon.aspect_worker_daemon.ensure_aspect_worker_daemon", ensure)
    monkeypatch.setattr(uf, "run_bounded", spawn)
    monkeypatch.setattr(uf, "pending_data_rung_callout", lambda **kw: callouts.append(True) or [])
    line = check_version_transition(tmp_path)
    return line, touched, callouts


def test_the_finish_pass_of_a_client_steps_run_restarts_and_signals_nothing(monkeypatch, tmp_path) -> None:
    """The root group runs this pass before the subcommand, on the first nx call after a version change. For a
    plain `nx upgrade` it cycles a stale aspect-worker and MinerU. For `--client-steps` it names them and touches
    neither, and it detects no data rung (the rollout around it has a timeout)."""
    line, touched, callouts = _finish_pass(monkeypatch, tmp_path, ["nx", "upgrade", "--client-steps"])
    assert touched == [], touched
    assert callouts == [], "no rung's detect() runs in the root group"
    assert line is not None
    assert "aspect-worker (pid 4242) is stale and was left running" in line
    assert "mineru (pid 4343) is stale and was left running" in line
    assert "would restart" not in line, "this is a real pass, not a preview"
    assert (tmp_path / "last_seen_version").read_text().strip() == "8.8.0", "the stamp is consumed as for any pass"


def test_the_same_finish_pass_without_the_flag_does_cycle_them(monkeypatch, tmp_path) -> None:
    """The non-vacuity half: with the flag dropped, the same stale processes are signalled, respawned and cycled,
    so the test above fails if the flag stops reaching `restart_stale`."""
    line, touched, callouts = _finish_pass(monkeypatch, tmp_path, ["nx", "upgrade"])
    assert "request_graceful_stop(4242)" in touched
    assert "ensure_aspect_worker_daemon" in touched
    assert any(t.startswith("spawn ") and "mineru" in t for t in touched), touched
    assert callouts == [True]


# -- an unattended agent refresh keeps a hand-written agent -------------------------------------------------------

_REPO = Path(__file__).resolve().parent.parent
_HAND_WRITTEN = "---\nname: worktree-developer\n---\nMy own agent; the refresh must not replace it.\n"


def _hand_written_agent(box, monkeypatch: pytest.MonkeyPatch) -> Path:
    dest = agents_cmd.AGENTS_DIR / "worktree-developer.md"
    dest.parent.mkdir(parents=True)
    dest.write_text(_HAND_WRITTEN, encoding="utf-8")
    monkeypatch.setattr(
        agents_cmd, "refresh_worktree_developer",
        partial(agents_cmd.refresh_worktree_developer, sn_dir=_REPO / "sn", conexus_dir=_REPO / "conexus"),
    )
    return dest


def test_the_client_steps_agent_step_leaves_an_unmarked_agent_alone(box, monkeypatch) -> None:
    """The real agent step of the real mode, with the real refresh, on a file without the generated marker."""
    dest = _hand_written_agent(box, monkeypatch)
    monkeypatch.setattr(up, "_refresh_all_git_hooks", lambda: None)
    monkeypatch.setattr(up, "_install_beads_prime_best_effort", lambda **kw: None)
    result = CliRunner().invoke(main, ["upgrade", "--client-steps"])
    assert result.exit_code == 0, result.output
    assert dest.read_text(encoding="utf-8") == _HAND_WRITTEN
    assert "not marked as generated" in result.output and str(dest) in result.output


def test_the_lockstep_childs_plain_upgrade_agent_step_leaves_an_unmarked_agent_alone(box, monkeypatch) -> None:
    """The detached plain `nx upgrade` the lockstep hook starts sets NX_UPGRADE_UNATTENDED and is not `--auto`."""
    dest = _hand_written_agent(box, monkeypatch)
    monkeypatch.setenv("NX_UPGRADE_UNATTENDED", "1")
    steps = up._upgrade_steps(dry_run=False, auto_mode=False, skip_t3=True, assume_yes=False, no_beads_prime=True)
    next(run for what, _d, run in steps if what == "Refresh the generated agents")()
    assert dest.read_text(encoding="utf-8") == _HAND_WRITTEN


def test_an_attended_plain_upgrade_still_replaces_it(box, monkeypatch) -> None:
    dest = _hand_written_agent(box, monkeypatch)
    steps = up._upgrade_steps(dry_run=False, auto_mode=False, skip_t3=True, assume_yes=False, no_beads_prime=True)
    next(run for what, _d, run in steps if what == "Refresh the generated agents")()
    assert dest.read_text(encoding="utf-8") != _HAND_WRITTEN
