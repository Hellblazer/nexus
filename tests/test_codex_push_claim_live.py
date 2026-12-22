# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-o5x5r; scripts/git-push-develop.sh, src/nexus/mcp/ci_push_claim.py, service/src/main/java/dev/nexus/service/board/OwnerNotice.java
"""A push made from a real Codex thread is owned by that thread, end to end (nexus-o5x5r acceptance run).

Real parts: the Codex binary and its app server, a Codex profile with the rendered conexus plugin (so the prompt hook that reads mail is the
package's own), the Nexus MCP server Codex starts (``nexus.codex_mcp``, with ``ci_push_claim``), the push script
(``scripts/git-push-develop.sh``) run from the thread's shell tool against a throwaway bare origin, the installed-style ``nx`` it calls, and the
local engine (the service jar on a throwaway PG, a fresh tenant per scenario) with its stamper, notice and deadline timer. Staged parts: the
model is a local stub that answers each request from the thread's own earlier tool outputs (no login, no spend); the CI verdict row
(``--done``) is posted by hand, since the CI adapter writes to the cloud board; time passes by backdating the open owner row (the group's
5-minute minimum deadline), as ``tests/identity/test_owner_path_journeys.py`` does; ``gh`` is a stub that fails and logs.
The Codex shell holds no identity, as in a real install; the MCP server binds one per thread from ``_meta.threadId``.

Each step writes one JSON line to the evidence file (``NX_PUSH_CLAIM_EVIDENCE``, else a file in the temp directory; its path is printed at
the end): its command, what was printed, the board rows, and a verdict of ``pass``, ``fail`` or ``finding`` (something Codex could not be
seen doing, or did that the design did not expect: never a pass). Credentials, tokens and the one-time claim codes are left out; a code is
named by its sha256 and by the places it was found in (``code_seen_in``).

Scenarios (the step numbers are this file's, listed in ``STEPS``):

* A: the thread pushes and claims, a second thread that knows only the hash is refused, CI goes red while the thread waits in its turn,
  the engine names the thread the owner, the engine's notice reaches an idle thread only at its next prompt, the thread acknowledges on the
  board with ``tuple_out``, pushes a fix and claims it, the engine counts the ack, and green clears the red.
* B: a delegated agent pushes and may not claim; its parent claims from the lines it hands back and owns the red; with no ack the red goes
  to the leader at the deadline.
* C: a push nobody claims goes to the leader as ``codex_push_unclaimed``.

Run: ``uv run pytest -m integration tests/test_codex_push_claim_live.py`` where a Codex binary and a fresh engine jar exist; the first
missing prerequisite skips with its reason, and ``NX_PUSH_CLAIM_REQUIRED=1`` makes it a failure. ``NX_PUSH_CLAIM_BREAK=wrong-code`` is a
deliberate break: the thread claims with a wrong code and the run must fail (the claim is refused, so the leader owns the red).
``NX_PUSH_CLAIM_KEEP=1`` keeps the lab directories. Set ``NX_PUSH_CLAIM_LONG_WAIT=1`` to poll the same running shell for
at least 20 real minutes before posting scenario A's red. Long mode requires its prerequisites and the aggregate
checks its evidence, so run all cases together in one pytest worker. Scenario B still moves its deadline by backdating.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from nexus.db.t2.http_tuple_store import HttpTupleStore
from tests._codex_guard_lab import GuardLab, clean_tree, codex_binary, lab_dir
from tests._codex_hook_harness import AppServer, FakeModel
from tests._codex_push_claim_lab import (
    TOPIC, Evidence, Redactor, Repo, Router, Step, TurnReport, rows_view, do, make_kit, make_repo, poll, profile_text, push_command, run_turn, say,
    scan_for, sha256, sh, spawn, start_thread, tool, wait_for, watch,
)
from tests._engine_substrate import ensure_engine, minted_test_tenant
from tests.db._service_fixture import jar_freshness_skip_reason
from tests.identity.conftest import World
from tests.identity.test_group_journeys import _actor, _cli
from tests.identity.test_owner_path_journeys import Scene, _backdate_open_owner_row

CODEX = codex_binary()
LONG_WAIT: bool = os.environ.get("NX_PUSH_CLAIM_LONG_WAIT") == "1"
REQUIRED: bool = LONG_WAIT or os.environ.get("NX_PUSH_CLAIM_REQUIRED") == "1" or os.environ.get("NX_CODEX_GATE_REQUIRED") == "1"
LONG_WAIT_SECONDS: int = 20 * 60
LONG_WAIT_TURN_SECONDS: int = 25 * 60
_RUNNING_SESSION = re.compile(r"^Process running with session ID (\d+)$", re.MULTILINE)
BREAK = os.environ.get("NX_PUSH_CLAIM_BREAK", "")
_POSIX_REQUIRED = "the lab quotes its commands for a POSIX shell"
pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform == "win32" and not LONG_WAIT, reason=_POSIX_REQUIRED)]

#: The acceptance checklist (T2 ``nexus/o5x5r-codex-acceptance-checklist-2026-12-20``) and what this run does with each step. Evidence
#: lines are named ``<step>.<what>``. Step 12 (the data credential of a delegated identity: start, resume and takeover each 403) is the
#: engine's own test and is not run here. In step 9 the idle thread and the moment it sees its notice are observed live; the 10 to 12
#: minute prompt is simulated here by backdating the open owner row; the real watcher, the wake and the prompt at 0.6 of the deadline are
#: scenario D of ``tests/test_codex_push_claim_wake_live.py``, in real time. The 20+ minute ``nx ci wait`` poll in A is opt-in (LONG_WAIT).
STEPS = {
    1: "versions and environment: codex, nx, engine jar, commit",
    2: "the push from the thread's shell: CODEX_THREAD_ID is set, the lines the script prints, the claim lines last",
    3: "the board row the push writes: unstamped, carrying only sha256(code)",
    4: "the claim through the Nexus MCP tool, stamped by the thread's own identity; the code is not in the answer",
    5: "refusals: a child, a grandchild and a forked agent each get the delegated-agent refusal and write nothing",
    6: "a second session that holds only the hash is refused; wrong code, unknown tip and the 64 digit hash are refused too",
    7: "the red and its notice: the owner row names the thread, the notice is in its mailbox, the thread sees it at its next prompt",
    8: "the ack with tuple_out and the notice's own nonce; the engine counts it",
    9: "optional real 20+ minute wait in A; an idle thread: not woken (observed); handed to the leader at a moved deadline with no ack (simulated by backdating)",
    10: "a --red-fix push to green clears the red and the mail",
    11: "negative cases: a push nobody claims goes to the leader as codex_push_unclaimed; refusals of step 6",
    12: "not run here (engine test)",
}
_ran: list[str] = []


# -- prerequisites ------------------------------------------------------------------------------------------------------------------------------


def _unavailable(reason: str) -> None:
    if REQUIRED:
        pytest.fail(f"a required push-claim harness prerequisite is missing: {reason}")
    pytest.skip(reason)


@dataclass
class LabHandle:
    lab: GuardLab
    base_config: str


@pytest.fixture(scope="module")
def handle() -> Iterator[LabHandle]:
    if sys.platform == "win32":
        _unavailable(_POSIX_REQUIRED)
    if CODEX is None:
        _unavailable("no Codex CLI (set NX_CODEX_BIN)")
    assert CODEX is not None
    root = lab_dir("pushclaim-lab-")
    lab = GuardLab(CODEX, root)
    try:
        lab.trust(root)
        yield LabHandle(lab, (lab.codex_home / "config.toml").read_text(encoding="utf-8"))
    finally:
        lab.close()
        if os.environ.get("NX_PUSH_CLAIM_KEEP") != "1":
            clean_tree(root)


@pytest.fixture(scope="module")
def engine() -> dict[str, Any]:
    reason = jar_freshness_skip_reason()
    if reason is not None:
        _unavailable(f"engine substrate: {reason}")
    try:
        return ensure_engine()
    except RuntimeError as exc:
        _unavailable(f"engine substrate unavailable: {exc}")
        raise


@pytest.fixture(scope="module")
def ev() -> Evidence:
    default = Path(os.environ.get("NX_TEST_TMP_ORIG") or "/tmp") / f"nx-push-claim-evidence-{os.getpid()}.jsonl"
    return Evidence(Path(os.environ.get("NX_PUSH_CLAIM_EVIDENCE") or default), Redactor())


# -- one scenario's rig: a tenant, a profile, a repository, an app server ----------------------------------------------------------------


@dataclass
class Rig:
    name: str
    lab: GuardLab
    state: dict[str, Any]
    ev: Evidence
    monkeypatch: pytest.MonkeyPatch
    root: Path
    tenant: str
    token: str
    repo: Repo
    kit: Any
    app: AppServer
    stack: contextlib.ExitStack
    ack_deadline: int = 5                      # minutes: the group's ``--ack-deadline`` (the engine's lab minimum is 5)
    _scene: Scene | None = None

    def scene(self) -> Scene:
        """The board's group: a leader (alpha) and a member (beta), live now. Built late, since a fake process table never renews and a
        seat lapses 300 s after its bind."""
        if self._scene is None:
            self.monkeypatch.setenv("NX_SERVICE_TOKEN", self.token)   # the journeys' actors read it
            (self.root / "world").mkdir()
            world = World(self.root / "world", self.tenant, self.state, self.state["base_url"], self.token).scoped("pc")
            store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=self.token)
            actors = {"alpha": _actor(world, self.stack, "alpha", 100, tuples=store, uuid_session=True),
                      "beta": _actor(world, self.stack, "beta", 101, tuples=store, uuid_session=True)}
            group = world.q("train")
            assert _cli(actors["alpha"], "form", group, "--serves", TOPIC, "--ack-deadline", str(self.ack_deadline)).exit_code == 0
            assert _cli(actors["beta"], "join", group).exit_code == 0
            self._scene = Scene(world, store, group, TOPIC, actors)
        return self._scene

    @property
    def leader(self) -> str:
        return self.scene().actors["alpha"].identity

    def push_rows(self, sha: str | None = None) -> list[Any]:
        store = self.scene().store if self._scene else HttpTupleStore(base_url=self.state["base_url"], tenant="default", _token=self.token)
        rows = store.rd(f"board/ci/{TOPIC}--push", {"topic": f"{TOPIC}--push"}, n=100)
        return [r for r in rows if sha is None or r.dims.get("sha") == sha]

    def step(self, step: str, ok: bool, expect: str, **kw: Any) -> None:
        self.ev.check(self.name, step, ok, expect, **kw)


@contextlib.contextmanager
def rig(name: str, handle: LabHandle, state: dict[str, Any], ev: Evidence, monkeypatch: pytest.MonkeyPatch, *, ack_deadline: int = 5,
        make_app: Callable[[GuardLab, Path, Any, contextlib.ExitStack], AppServer] | None = None) -> Iterator[Rig]:
    """*make_app* (lab, working directory, log, the rig's stack) builds the app-server driver instead of the private stdio server; it
    registers whatever must be torn down on the stack."""
    lab = handle.lab
    root = lab_dir(f"pc-{name}-")
    stack, app = contextlib.ExitStack(), None
    try:
        tenant, token = stack.enter_context(minted_test_tenant(state))
        ev.redactor.secret(token, "tenant-token")
        ev.redactor.secret(str(state.get("bearer", "")), "engine-bearer")
        config_dir = root / "nx"
        config_dir.mkdir()
        repo, _base = make_repo(root / "repo")
        kit = make_kit(root, base_url=state["base_url"], token=token, config_dir=config_dir,
                       path_tail=f"{lab.bin}{os.pathsep}{os.environ.get('PATH', '')}")
        lab.env.update(kit.env)                       # the app server, its hooks and its shell
        (lab.codex_home / "config.toml").write_text(handle.base_config + profile_text(kit, lab.home), encoding="utf-8")
        log = (root / "app.stderr").open("a", encoding="utf-8")
        app = make_app(lab, repo.work, log, stack) if make_app else AppServer(lab.codex, lab.env, repo.work, log)
        yield Rig(name, lab, state, ev, monkeypatch, root, tenant, token, repo, kit, app, stack, ack_deadline)
    finally:
        FakeModel.route = None
        if app is not None:
            app.close()
        stack.close()
        if os.environ.get("NX_PUSH_CLAIM_KEEP") != "1":
            clean_tree(root)


def turn(r: Rig, router: Router, thread: str, text: str, seconds: float = 150) -> TurnReport:
    """One turn. One that does not complete in time is written to the evidence with everything the thread has been shown so far, then fails."""
    report = run_turn(r.app, thread, text, seconds)
    if report.status == "timeout":
        seen = {}
        for sub in ("push", "done", "owner"):
            with contextlib.suppress(Exception):
                store = HttpTupleStore(base_url=r.state["base_url"], tenant="default", _token=r.token)
                seen[sub] = store.rd(f"board/ci/{TOPIC}--{sub}", {"topic": f"{TOPIC}--{sub}"}, n=50)
        r.ev.record(r.name, "turn-timeout", "fail", expect=f"the turn completes within {seconds:g} s with an app-server event in every such span",
                    prompt=text, router_errors=router.errors, router_log=router.log,
                    steps_so_far={k: v for k, v in router.ctx.items() if not k.endswith("#first")}, **_turn_note(report),
                    model_requests=len(report.requests), board={k: rows_view(v) for k, v in seen.items()},
                    gh_calls=r.kit.gh_calls(), app_stderr=(r.root / "app.stderr").read_text(encoding="utf-8", errors="replace")[-3000:])
        raise AssertionError(f"{r.name}: the turn did not complete in {seconds:g} s: {text}")
    return report


# -- reading what the thread was shown -------------------------------------------------------------------------------------------------------


def _code(text: str) -> str:
    found = re.search(r'code=\\*"([0-9a-f]{32})', text)
    assert found, f"no claim code in: {text[-600:]}"
    return found.group(1)


def _owner_rows(s: Scene, kind: str) -> list[Any]:
    return [r for r in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=100) if r.dims.get("kind") == kind]


def _reasons(rows: list[tuple[str, dict[str, Any], dict[str, str]]]) -> list[str]:
    return [b.get("reason") or k for k, b, _ in rows]


def _turn_note(t: TurnReport) -> dict[str, Any]:
    return {"turn_status": t.status, "codex_did": t.items()}


def _versions(state: dict[str, Any]) -> dict[str, Any]:
    def out(*argv: str) -> str:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)   # noqa: S603
        return (done.stdout or done.stderr).strip()[:200]

    jar = Path(__file__).resolve().parents[1] / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"
    return {"codex": f"{CODEX} {out(str(CODEX), '--version')}", "nx": out(str(Path(sys.executable).parent / "nx"), "--version"),
            "commit": out("git", "-C", str(jar.parents[2]), "rev-parse", "HEAD"),
            "engine_jar": {"size": jar.stat().st_size, "mtime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(jar.stat().st_mtime))},
            "engine_url_port": str(state["base_url"]).rsplit(":", 1)[-1], "python": sys.version.split()[0], "platform": sys.platform}


def _marks(*keys: str) -> dict[str, str]:
    uid = uuid.uuid4().hex[:8]
    return {k: f"{k}_{uid}" for k in keys}


def _wrong(code: str) -> str:
    return code[:-1] + ("0" if code[-1] != "0" else "1") if BREAK == "wrong-code" else code


def _claim_args(of: str, sha: str):
    return lambda c: {"base": TOPIC, "sha": sha, "code": _wrong(_code(str(c[of])))}


def _where_code_appeared(r: Rig, code: str, outputs: dict[str, str]) -> list[str]:
    texts = {**{f"thread output: {k}": v for k, v in outputs.items()}, "model input (the Codex transcript)": json.dumps(FakeModel.requests),
             "board rows (push subspace)": json.dumps([x.body for x in r.push_rows()])}
    roots = {"codex home": r.lab.codex_home, "app-server stderr": r.root / "app.stderr", "nx config dir": r.root / "nx",
             "repository": r.repo.work / ".git", "origin": r.repo.origin}
    log = r.state.get("engine_log")
    if log and Path(str(log)).is_file():
        roots["engine log"] = Path(str(log))
    return scan_for(code, roots=roots, texts=texts)


# -- scenario A ----------------------------------------------------------------------------------------------------------------------------


def _check_wait_seats(scene: Scene, counts: Counter[str], *, renew: bool) -> None:
    """Check both fake holders and the engine's audit of lease expiry."""
    client = scene.world.client
    for alias in ("alpha", "beta"):
        actor = scene.actors[alias]
        before = client.show(actor.identity)
        counts["seat_liveness_reads"] += 1
        assert (before["id"], before["generation"], before["lease"], before["state"], before["lapsed_at"]) == (
            actor.identity, actor.generation, "leased", "live", None,
        ), f"fake seat {alias} is {before['state']} (expected the original live leased holder)"
        if renew:
            after = client.renew(actor.identity, actor.generation)
            counts["seat_renewals"] += 1
            assert (after["id"], after["generation"], after["lease"], after["state"], after["lapsed_at"]) == (
                actor.identity, actor.generation, "leased", "live", None,
            ), f"renewed fake seat {alias} is {after['state']} (expected the original live leased holder)"
            assert datetime.fromisoformat(after["last_renewal"]) > datetime.fromisoformat(before["last_renewal"]), (
                f"fake seat {alias}'s renewal did not advance"
            )
        # A lease can become due between show and renew. The engine then returns a live view
        # but appends both lapse and revive. Normal renewals do not add a binding event.
        bindings = client.log(actor.identity)
        counts["seat_binding_log_reads"] += 1
        counts["seat_binding_events_examined"] += len(bindings)
        lifecycle = [row["event"] for row in bindings if row["event"] in {"lapse", "revive"}]
        counts["seat_lifecycle_events"] += len(lifecycle)
        assert bindings and not lifecycle, f"fake seat {alias} has missing history or crossed a lease expiry: {lifecycle}"


def _post_red_failure(ctx: dict[str, Any], tip: str) -> str | None:
    """Return the matching failure line from output that arrived after the staged verdict."""
    offset = ctx.get("wait-red-offset")
    output = ctx.get("wait", "")
    if offset is None or output[offset:offset + 1] != "\n":
        return None
    if not re.search(r"^Process exited with code 1$", ctx.get("wait-poll", ""), re.MULTILINE):
        return None
    failure = re.search(rf"^{re.escape(tip[:12])} failure:.*$", output[offset:], re.MULTILINE)
    return failure.group(0) if failure else None


def _wait_steps(tip: str, work: Path, red: Callable[[dict[str, Any]], None], long_wait: bool,
                *, clock: Callable[[], float] = time.monotonic, renew_seats: Callable[[], None] | None = None) -> list[Step]:
    """Time a single shell session and renew the fake group seats every two minutes."""
    steps = [sh("wait", f"nx ci wait {tip} --branch develop", work, ms=4000)]
    if long_wait:
        def fail(ctx: dict[str, Any], message: str) -> None:
            ctx["wait-failed"] = True
            # Tell the router to skip the remaining polls when the shell can no longer be verified.
            ctx["wait#first"] = ""
            raise AssertionError(message)

        def start(ctx: dict[str, Any]) -> None:
            sessions = _RUNNING_SESSION.findall(ctx["wait#first"])
            if len(sessions) != 1:
                fail(ctx, "nx ci wait did not yield a single live shell session")
            ctx["wait-session"] = sessions[0]
            ctx["wait-start"] = clock()

        def progress(ctx: dict[str, Any], polls: int) -> None:
            if ctx.get("wait-failed"):
                return
            sessions = _RUNNING_SESSION.findall(ctx["wait"])
            if sessions != [ctx["wait-session"]] * (polls + 1):
                fail(ctx, f"nx ci wait did not stay in the same running shell through poll {polls}")
            if polls % 4 == 0:
                try:
                    if renew_seats is not None:
                        renew_seats()
                except Exception:
                    ctx["wait-failed"] = True
                    ctx["wait#first"] = ""
                    raise
                sys.stderr.write(f"Scenario A: nx ci wait still running after {clock() - ctx['wait-start']:.0f}s\n")
                sys.stderr.flush()

        def post(ctx: dict[str, Any]) -> None:
            if ctx.get("wait-failed"):
                return
            elapsed = ctx["wait-seconds"] = clock() - ctx["wait-start"]
            if elapsed < LONG_WAIT_SECONDS:
                fail(ctx, f"nx ci wait ran for only {elapsed:g}s before the red")
            ctx["wait-red-offset"] = len(ctx["wait"])
            red(ctx)

        steps.append(do("start-clock", start))
        # Forty 30s polls cover the requested time; one extra poll allows for rounding.
        for polls in range(4, 42, 4):
            steps.extend([poll(f"hold-{polls}", "wait", ms=30000, limit=4),
                          do(f"progress-{polls}", lambda ctx, n=polls: progress(ctx, n))])
        steps.extend([poll("hold-41", "wait", ms=30000, limit=1),
                      do("check-41", lambda ctx: progress(ctx, 41)), do("red", post)])
    else:
        steps.append(do("red", red))
    return [*steps, poll("wait-poll", "wait", ms=15000, limit=6)]



def test_a_claimed_codex_push_is_owned_by_its_thread_acked_fixed_and_cleared(handle: LabHandle, engine: dict[str, Any], ev: Evidence,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    S = "A"
    ev.record(S, "run", "finding" if BREAK else "pass", expect=f"deliberate break: {BREAK}" if BREAK else "no deliberate break", steps=STEPS)
    ev.record(S, "1.versions", "pass", expect="the versions and the commit this run exercised", **_versions(engine))
    with rig(S, handle, engine, ev, monkeypatch) as r:
        W, repo = r.repo.work, r.repo
        tip = repo.commit("claimed")
        marks = _marks("P1A", "Q", "P1B", "P2", "P3")
        state: dict[str, Any] = {}
        seat_checks: Counter[str] = Counter()

        def red(_ctx: dict[str, Any]) -> None:
            s = r.scene()
            if LONG_WAIT:
                _check_wait_seats(s, seat_checks, renew=False)
            s.verdict(tip, "failure")
            state["red_at"] = time.time()

        who = lambda c: re.search(r"stamped by (i\d+)", str(c["claim"])).group(1)   # noqa: E731
        notice_nonce = lambda kind, c: re.search(rf'nonce=\\*"({kind}-[0-9a-f]{{12}}-[0-9a-z]+)', str(c["mail-in"])).group(1)   # noqa: E731
        claim_id = lambda c: re.search(r'claim_id\\*"\s*:\s*\\*"([^"\\]+)', str(c["mail-in"])).group(1)   # noqa: E731
        scripts = {
            "P1A": [sh("thread-id", 'printf "CODEX_THREAD_ID=%s\\n" "${CODEX_THREAD_ID:-unset}"', W), sh("push", push_command(tip), W),
                    poll("push-poll", "push"), say("pushed")],
            "Q": [tool("q-hash32", "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": state["commitment"][:32]}),
                  tool("q-hash64", "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": state["commitment"]}),
                  tool("q-wrong", "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": sha256("not the code")[:32]}),
                  tool("q-notip", "ci_push_claim", lambda c: {"base": TOPIC, "sha": "e" * 40, "code": sha256("not the code")[:32]}), say("q done")],
            "P1B": [tool("claim", "ci_push_claim", _claim_args("push", tip)),
                    *_wait_steps(tip, W, red, LONG_WAIT,
                                  renew_seats=lambda: _check_wait_seats(r.scene(), seat_checks, renew=True)),
                    say("the red is on the board")],
            "P2": [tool("mail-in", "tuple_in", lambda c: {"subspace": f"mailbox/{who(c)}", "keys_pattern": {"to": who(c)},
                                                          "claimant": "acceptance-thread", "lease_s": 120, "timeout_s": 0}),
                   tool("mail-ack", "tuple_ack", lambda c: {"claim_id": claim_id(c), "claimant": "acceptance-thread"}),
                   tool("board-ack", "tuple_out", lambda c: {"subspace": f"board/ci/{TOPIC}--owner", "keys": {"topic": f"{TOPIC}--owner"},
                                                             "dims": {"kind": "ack", "sha": tip}, "nonce": notice_nonce("ack", c)}),
                   say("acknowledged")],
            "P3": [sh("fix-push", lambda c: push_command(state["fix"], red_fix=f"fix for the red on {tip[:12]}"), W),
                   poll("fix-poll", "fix-push"), tool("fix-claim", "ci_push_claim", lambda c: {"base": TOPIC, "sha": state["fix"],
                                                                                              "code": _wrong(_code(str(c["fix-push"])))}),
                   say("fixed")],
        }
        router = Router(scripts, marks)
        FakeModel.route = router
        p, q = start_thread(r.app, W), start_thread(r.app, W)

        # 1: the push, from the thread's shell
        t1 = turn(r, router, p, f"{marks['P1A']} push the commit")
        c = router.ctx
        r.step("2.turn", t1.status == "completed" and not router.errors, "the turn completed", **_turn_note(t1), errors=router.errors)
        r.step("2.codex-thread-id", f"CODEX_THREAD_ID={p}" in c["thread-id"], "CODEX_THREAD_ID is set in the shell and is the thread's id",
               command=c["cmd:thread-id"], printed=c["thread-id"], thread=p)
        out = str(c["push"])
        code = _code(out)
        digest = ev.redactor.code(code, "A.push")
        lines = [x for x in out.splitlines() if x.strip()]
        rows = r.push_rows(tip)
        record = json.loads(rows[0].body) if rows else {}
        r.step("2.push", f"PUSH_OK n=1 tip={tip}" in out and lines[-1].lstrip().startswith("PUSH_CLAIM") and "PUSH_RECORD_UNSTAMPED" in out,
               "the script pushed to the throwaway origin, said the record is unstamped (a Codex shell holds no identity) and printed the "
               "PUSH_CLAIM lines last", command=c["cmd:push"], printed=out, code_sha256=digest, origin_tip=repo.origin_tip())
        r.step("3.board-row", len(rows) == 1 and record.get("claim_sha256") == digest and "claim" not in record and rows[0].sender_session is None,
               "one push record on the board, carrying only sha256(code) and no stamp", rows=rows, code_sha256=digest)
        state["commitment"] = record["claim_sha256"]

        # 10: a second session that knows only the hash
        tq = turn(r, router, q, f"{marks['Q']} claim it")
        refused = [str(c[k]) for k in ("q-hash32", "q-hash64", "q-wrong", "q-notip")]
        r.step("6.second-session-refused", tq.status == "completed" and not router.errors and all("refused" in x for x in refused)
               and "does not match" in refused[0] and "does not match" in refused[2] and "no push record" in refused[3] and len(r.push_rows(tip)) == 1,
               "a second thread holding only the hash (as code, 32 and 64 digits), a wrong code and an unpushed tip are each refused, and no row is written",
               command="\n".join(str(c[f"cmd:{k}"]) for k in ("q-hash32", "q-hash64", "q-wrong", "q-notip")), printed="\n".join(refused),
               rows=r.push_rows(tip), **_turn_note(tq))
        _ran.append("6")

        # 2, 3: the claim, then the wait in the turn while CI goes red
        r.scene()
        t2 = turn(r, router, p, f"{marks['P1B']} claim, then wait for CI", seconds=LONG_WAIT_TURN_SECONDS if LONG_WAIT else 150)
        claimed = str(c["claim"])
        mine = who(c) if "CLAIM RECORDED" in claimed else ""
        claim_rows = [x for x in r.push_rows(tip) if "claim" in json.loads(x.body or "{}")]
        r.step("4.claim", bool(mine) and code not in claimed and len(claim_rows) == 1 and claim_rows[0].sender_session is not None
               and claim_rows[0].dims.get("from") == mine,
               "the tool recorded a claim row stamped by the thread's own identity, and its answer does not carry the code",
               command=c["cmd:claim"], printed=claimed, rows=r.push_rows(tip), identity=mine, **_turn_note(t2))
        if LONG_WAIT:
            failure = _post_red_failure(c, tip)
            r.step("9.real-wait", c.get("wait-seconds", 0) >= LONG_WAIT_SECONDS and not router.errors
                   and t2.status == "completed" and failure is not None,
                   "the same turn waited at least 20 minutes with both fake seats live, then received the staged red and exited 1",
                   printed=failure or c.get("wait-poll"), elapsed_seconds=c.get("wait-seconds"), errors=router.errors,
                   pre_verdict_output_chars=c.get("wait-red-offset"), wait_exit_code=1 if failure else None, **seat_checks)
        waited = str(c["wait"])
        r.step("7.wait-returns-the-red-in-the-turn", t2.status == "completed" and not router.errors and "Process running" in str(c["wait#first"])
               and "Process exited with code 1" in waited,
               "nx ci wait ran in the shell tool, was polled with write_stdin, and returned the red inside the same turn",
               command=c["cmd:wait"], printed=waited, gh_calls=r.kit.gh_calls(), errors=router.errors)
        s = r.scene()
        first = s.wait_for_rows(1)
        kind, body, dims = first[0]
        r.step("7.owner-row", (kind, dims["sha"], body["reason"], body["owner"], body["next"]) == ("owner", tip, "earliest_suspect", mine, r.leader)
               and body["suspects"] == [tip],
               "the engine named the claiming thread the owner (earliest_suspect), the leader next up, and the thread is on no roster",
               rows=[row for row in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=20)], owner=mine, leader=r.leader,
               roster=[m["identity"] for m in s.actors["alpha"].client.roster(s.group)])
        assert mine not in [m["identity"] for m in s.actors["alpha"].client.roster(s.group)]

        # 4, 9: the notice, and the idle thread
        notice = s.mail_for(mine)
        text = notice[0].body or ""
        idle = watch(r.app, 4)
        woke = [e.get("method") for e in idle if e.get("method") in ("turn/started", "item/started")]
        unread = [x for x in s.store.rd(f"mailbox/{mine}", {"to": mine}, n=20) if x.dims.get("from") == "engine"]
        r.step("7.notice-in-mailbox", len(notice) == 1 and notice[0].dims.get("kind") == "request" and tip in text
               and "you claimed it" in text and re.search(r"ack-[0-9a-f]{12}-[0-9a-z]+", text) is not None,
               "one engine notice in the thread's mailbox naming the red, the claim, and a concrete ack nonce", rows=notice, printed=text)
        r.step("9.idle-thread-not-woken", not woke and len(unread) == 1 and unread[0].claim_state is None,
               "with no wake gateway running, an idle thread's Codex starts nothing for the notice, which stays unclaimed",
               idle_events=[e.get("method") for e in idle], seconds_idle=4)
        r.ev.finding(S, "9.wake-and-12-minute-prompt", "no wake gateway runs in this lab, so the idle thread's wake notice (mail-wake) and the 12 minute prompt were not exercised")

        # 5: the next prompt
        prompted = time.time()
        t3 = turn(r, router, p, f"{marks['P2']} any news?")
        hook = t3.hook_runs("userPromptSubmit")
        seen = "Nexus mailbox reference" in t3.model_text()
        r.step("7.notice-seen-at-the-next-prompt", t3.status == "completed" and not router.errors and bool(hook) and seen,
               "the prompt hook (mailbox_peek) put one mailbox reference in front of the model at the thread's next prompt",
               hook_runs=hook, seen_in_model_input=seen, seconds_from_the_red_to_the_prompt=round(prompted - state["red_at"], 1),
               **_turn_note(t3))
        r.step("8.thread-acks", "ack-" in str(c["mail-in"]) and "rror" not in str(c["mail-ack"]) and "rror" not in str(c["board-ack"]),
               "the thread read the notice with tuple_in, acked the mail, and posted the board ack with the notice's own nonce",
               command="\n".join(c[f"cmd:{k}"] for k in ("mail-in", "mail-ack", "board-ack")),
               printed="\n".join(str(c[k]) for k in ("mail-in", "mail-ack", "board-ack")))
        acks = _owner_rows(s, "ack")
        r.step("8.board-ack-row", len(acks) == 1 and acks[0].dims.get("sha") == tip and acks[0].dims.get("from") == mine
               and acks[0].sender_session is not None, "the board holds one ack for the red's tip, stamped by the thread's identity",
               rows=acks)
        _ran.append("8")

        # 6: the engine counts the ack (time moved by backdating the open owner row past the 5 minute deadline)
        _backdate_open_owner_row(s.world, s.owner_subspace, 6)
        s.verdict(tip, "failure")                       # a rerun of the red: the evaluation finds the deadline past
        state["fix"] = repo.commit("the fix")

        # 7: the fix
        t4 = turn(r, router, p, f"{marks['P3']} push the fix")
        fixed = str(c["fix-push"])
        fix_claim = str(c["fix-claim"])
        fix_digest = ev.redactor.code(_code(fixed), "A.fix")
        r.step("10.fix-push-and-claim", t4.status == "completed" and not router.errors and "PUSH_OK n=1" in fixed and "PUSH_CLAIM" in fixed
               and "CLAIM RECORDED" in fix_claim and "red_fix" in (r.push_rows(state["fix"])[0].body or ""),
               "the fix went in with --red-fix (the shell holds no identity), printed a new claim, and the claim was recorded",
               command=f"{c['cmd:fix-push']}\n{c['cmd:fix-claim']}", printed=f"{fixed}\n{fix_claim}", rows=r.push_rows(state["fix"]),
               code_sha256=fix_digest, **_turn_note(t4))
        s.verdict(state["fix"], "success")
        end = s._poll(s.state_rows, lambda rows: bool(rows) and rows[-1][0] == "clear", "a clear row after the green verdict",
                      lambda rows: _reasons(rows))
        reasons = _reasons(end)
        r.step("8.ack-counted", "handoff" not in reasons and "escalated" not in reasons,
               "after the owner's ack, a rerun 6 minutes past the 5 minute deadline did not hand the red to the leader",
               engine_rows=_reasons(end), note="the absence is read from the rows before the green's clear, as the journeys do; B shows the contrast (no ack, handed on)")
        left = [x for x in s.store.rd(f"mailbox/{mine}", {"to": mine}, n=20) if x.dims.get("from") == "engine"]
        r.step("10.green-clears", end[-1][0] == "clear" and not [x for x in left if x.claim_state is None],
               "green posted a clear row, and no unread engine mail is left in the thread's mailbox", engine_rows=_reasons(end), rows=left)

        # 11: where the code appeared
        for label, secret, outputs in (("push", code, {"push": out, "claim": claimed}), ("fix", _code(fixed), {"fix-push": fixed})):
            found = _where_code_appeared(r, secret, outputs)
            ev.record(S, f"rule.code-seen-in.{label}", "pass" if found else "fail", expect="the code appears in the thread's own output, the "
                      "Codex transcript and the claim row, and nowhere the design does not name", code_sha256=sha256(secret), code_seen_in=found)
        _ran.append("A")


# -- scenario B ----------------------------------------------------------------------------------------------------------------------------


def test_delegated_agents_may_not_claim_their_parent_does_and_an_unacked_red_goes_to_the_leader(handle: LabHandle, engine: dict[str, Any],
                                                                                              ev: Evidence, monkeypatch: pytest.MonkeyPatch) -> None:
    S = "B"
    with rig(S, handle, engine, ev, monkeypatch) as r:
        W = r.repo.work
        tip = r.repo.commit("pushed by the child")
        marks = _marks("PARENT", "CHILD", "GRAND", "FORKED", "PARENT2")
        refuse = lambda name: tool(name, "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": _code(str(c["push"]))})   # noqa: E731
        child_lines = lambda c: "PUSH_CLAIM lines from my push (I am a delegated agent, so I did not claim):\n" + "\n".join(   # noqa: E731
            x for x in str(c["push"]).splitlines() if "PUSH_CLAIM" in x or "PUSH_OK" in x)
        scripts = {
            "CHILD": [sh("child-id", 'printf "CODEX_THREAD_ID=%s\\n" "${CODEX_THREAD_ID:-unset}"', W), sh("push", push_command(tip), W),
                      poll("push-poll", "push"), refuse("child-claim"), spawn("spawned-grand", marks["GRAND"]),
                      wait_for("waited-grand", "spawned-grand"), say(child_lines)],
            "GRAND": [tool("grand-claim", "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": _code(str(c["push"]))}), say("grandchild done")],
            "FORKED": [tool("forked-claim", "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": _code(str(c["waited-child"]))}),
                       say("forked done")],
            "PARENT": [spawn("spawned-child", marks["CHILD"]), wait_for("waited-child", "spawned-child"),
                       spawn("spawned-forked", marks["FORKED"], fork=True), wait_for("waited-forked", "spawned-forked"),
                       tool("claim", "ci_push_claim", lambda c: {"base": TOPIC, "sha": tip, "code": _wrong(_code(str(c["waited-child"])))}),
                       say("claimed")],
            "PARENT2": [say("seen")],
        }
        router = Router(scripts, marks)
        FakeModel.route = router
        parent = start_thread(r.app, W)
        r.scene()
        t = turn(r, router, parent, f"{marks['PARENT']} delegate the push", seconds=300)
        c = router.ctx
        code = _code(str(c["push"]))
        digest = ev.redactor.code(code, "B.push")
        child_id = re.search(r"CODEX_THREAD_ID=(\S+)", str(c["child-id"]))
        r.step("5.child-shell", bool(child_id) and child_id.group(1) not in ("unset", parent) and "PUSH_CLAIM" in str(c["push"]),
               "the delegated agent's shell has its own CODEX_THREAD_ID (not its parent's) and the script printed the claim lines to it",
               command=c["cmd:child-id"], printed=f"{c['child-id']}\n{c['push']}", parent_thread=parent, code_sha256=digest)
        for who_, key in (("child", "child-claim"), ("grandchild", "grand-claim"), ("forked agent", "forked-claim")):
            said = str(c.get(key, ""))
            r.step(f"5.{who_.split()[0]}-refused", "refused" in said and "delegated agent" in said and "CLAIM RECORDED" not in said,
                   f"the {who_}'s call to ci_push_claim, with the real code, was refused as a delegated agent's", command=c.get(f"cmd:{key}"),
                   printed=said)
        claimed = str(c["claim"])
        parent_id = re.search(r"stamped by (i\d+)", claimed)
        claim_rows = [x for x in r.push_rows(tip) if "claim" in json.loads(x.body or "{}")]
        r.step("4.parent-claims", t.status == "completed" and not router.errors and parent_id is not None and len(claim_rows) == 1
               and claim_rows[0].dims.get("from") == parent_id.group(1) and code not in claimed,
               "the parent claimed with the code the child handed back, stamped by the parent's own identity; the three refusals wrote nothing "
               "(one claim row)", command=c["cmd:claim"], printed=claimed, rows=r.push_rows(tip), waited_output=str(c["waited-child"])[:1500],
               **_turn_note(t))
        mine = parent_id.group(1)
        s = r.scene()
        s.verdict(tip, "failure")
        first = s.wait_for_rows(1)
        r.step("7.parent-owns", first[0][1]["owner"] == mine and first[0][1]["reason"] == "earliest_suspect",
               "the engine named the parent, not the child and not the leader, the owner", rows=s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=20))
        # 9: the parent is idle (no turn), the notice waits; then twelve minutes pass (moved, not waited) with no ack
        notice = s.mail_for(mine)
        idle = watch(r.app, 4)
        woke = [e.get("method") for e in idle if e.get("method") in ("turn/started", "item/started")]
        r.step("9.idle-thread-not-woken", not woke and len(notice) == 1, "the parent's Codex starts nothing for the notice: it waits for the next prompt",
               idle_events=[e.get("method") for e in idle], rows=notice, seconds_idle=4)
        _backdate_open_owner_row(s.world, s.owner_subspace, 12)
        s.verdict(tip, "failure")
        rows = s._poll(s.state_rows, lambda x: "handoff" in _reasons(x), "a handoff row", _reasons)
        handed = [row for row in rows if row[1].get("reason") == "handoff"]
        r.step("9.no-ack-handoff-simulated", handed[0][1]["owner"] == r.leader,
               "SIMULATED TIME: the open owner row was backdated 12 minutes, then a rerun red reached the engine; with no ack from the idle "
               "thread the red went to the leader", engine_rows=_reasons(rows), simulated_minutes=12, group_ack_deadline_minutes=5)
        t2 = turn(r, router, parent, f"{marks['PARENT2']} any news?")
        hook = t2.hook_runs("userPromptSubmit")
        left = [x for x in s.store.rd(f"mailbox/{mine}", {"to": mine}, n=20) if x.dims.get("from") == "engine"]
        r.step("9.notice-seen-at-the-next-prompt", t2.status == "completed" and bool(hook) and "Nexus mailbox reference" in t2.model_text()
               and len(left) == 1 and left[0].claim_state is None,
               "the idle thread sees the notice (a mailbox reference from the prompt hook) at its next prompt, however late, and the mail is still "
               "unclaimed there", hook_runs=hook, rows=left, **_turn_note(t2))
        found = _where_code_appeared(r, code, {"child push": str(c["push"]), "parent wait": str(c["waited-child"])})
        ev.record(S, "rule.code-seen-in", "pass" if found else "fail", expect="the code is seen in the child's output, the parent's wait output "
                  "(the hand-back) and the transcript", code_sha256=digest, code_seen_in=found)
        _ran.append("B")


# -- scenario C ----------------------------------------------------------------------------------------------------------------------------


def test_a_codex_push_nobody_claimed_goes_to_the_leader_as_unclaimed(handle: LabHandle, engine: dict[str, Any], ev: Evidence,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    S = "C"
    with rig(S, handle, engine, ev, monkeypatch) as r:
        W = r.repo.work
        tip = r.repo.commit("unclaimed")
        marks = _marks("P")
        router = Router({"P": [sh("push", push_command(tip), W), poll("push-poll", "push"), say("pushed, not claiming")]}, marks)
        FakeModel.route = router
        r.scene()
        thread = start_thread(r.app, W)
        t = turn(r, router, thread, f"{marks['P']} push")
        out = str(router.ctx["push"])
        ev.redactor.code(_code(out), "C.push")
        s = r.scene()
        s.verdict(tip, "failure")
        rows = s.wait_for_rows(1)
        r.step("11.unclaimed-goes-to-leader", t.status == "completed" and rows[0][1]["reason"] == "codex_push_unclaimed" and rows[0][1]["owner"] == r.leader
               and not s.store.rd(f"mailbox/{r.leader}", {"to": r.leader}, n=5),
               "a Codex push nobody claimed is the leader's, labelled codex_push_unclaimed, and no mail goes anywhere",
               command=router.ctx["cmd:push"], printed=out, rows=s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=20))
        _ran.append("C")


def test_the_live_cases_ran(request: pytest.FixtureRequest, ev: Evidence) -> None:
    expected = {"A", "B", "C", "6", "8"}
    if sys.platform == "win32":
        _unavailable(_POSIX_REQUIRED)
    if CODEX is None or jar_freshness_skip_reason() is not None:
        _unavailable("a Codex CLI or a fresh engine jar is missing")
    here = [i for i in request.session.items if i.path == Path(__file__) and i.name != "test_the_live_cases_ran"]
    assert len(here) == 3, [i.nodeid for i in here]
    missing_long_wait = LONG_WAIT and ("A", "9.real-wait", "pass") not in ev.steps
    if missing_long_wait:
        ev.record("-", "9.real-wait-missing", "fail", expect="A/9.real-wait must pass in long mode")
    if not LONG_WAIT:
        ev.finding("-", "9.long-waits-not-run", "the 20+ minute nx ci wait was not requested (set NX_PUSH_CLAIM_LONG_WAIT=1)")
    ev.finding("-", "9.idle-time-simulated", "scenario B backdated the open owner row instead of waiting 12 minutes; scenario D of "
               "tests/test_codex_push_claim_wake_live.py runs the real wake watcher and the prompt at 0.6 of the deadline in real time")
    ev.finding("-", "12.not-run", "the data-credential checks (start, resume and takeover of a delegated identity each 403) are the engine's own tests")
    by_step: dict[str, list[str]] = {}
    for scenario, step_name, verdict in ev.steps:
        by_step.setdefault(step_name.split(".", 1)[0], []).append(f"{scenario}/{step_name}={verdict}")
    ev.record("-", "summary", "pass" if not ev.failed else "fail", expect="every step has a verdict", by_checklist_step=by_step)
    sys.stdout.write(f"\nEVIDENCE {ev.path} ({len(ev.steps)} steps: {sum(1 for *_, v in ev.steps if v == 'pass')} pass, "
                     f"{sum(1 for *_, v in ev.steps if v == 'finding')} findings, {sum(1 for *_, v in ev.steps if v == 'fail')} fail)\n")
    assert not missing_long_wait, "A/9.real-wait must pass in long mode"
    if os.environ.get("PYTEST_XDIST_WORKER"):
        assert set(_ran) <= expected
        return
    assert set(_ran) == expected, f"cases that did not complete: {sorted(expected - set(_ran))}"
    assert not ev.failed, ev.failed
