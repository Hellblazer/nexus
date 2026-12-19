# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.3.5, nexus-c6t9v.3.7; scripts/codex/phase3_runs.py, scripts/codex/phase3_engine.py
# class: U
"""RDR-268 Step 16 and the reload checks against the fixture server (split from test_codex_phase3_fixture.py for the file cap)."""

from __future__ import annotations

import re
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_engine as engine_mod  # noqa: E402
import phase3_fixture as fixture  # noqa: E402
import phase3_runs as runs  # noqa: E402
from phase3_model import Status  # noqa: E402
from tests._settle import settle  # noqa: E402
from tests.test_codex_phase3_fixture import STUB, _codex, run_checks  # noqa: E402

CREATED_AT = re.compile(r"[0-9T:.+\-Z]{10,40}")


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """This process's own config dir is a temp dir, so product code run in-process cannot write the real ~/.config/nexus."""
    config = tmp_path_factory.mktemp("nexus-config")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
    return config


REAL_WAKE_RECEIPTS = Path.home() / ".config" / "nexus" / "codex-mail-wake-context"


@pytest.mark.slow
def test_a_run_writes_nothing_under_the_real_config_dir(tmp_path: Path, peek_market: Path) -> None:
    """A phase3 run leaves the real wake-context directory as it found it. A new receipt there means a child process wrote through
    the live plugin: live Desktop threads write there too, so a failure is a leak to find, or live activity to rule out."""
    before = set(REAL_WAKE_RECEIPTS.iterdir()) if REAL_WAKE_RECEIPTS.is_dir() else set()
    run_checks(tmp_path, peek_market, (runs.check_mcp_reload, runs.check_resume))
    after = set(REAL_WAKE_RECEIPTS.iterdir()) if REAL_WAKE_RECEIPTS.is_dir() else set()
    assert after - before == set(), f"receipts written under the real config dir: {sorted(p.name for p in after - before)}"


@pytest.fixture(scope="module")
def peek_market(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return fixture.write_peek_marketplace(tmp_path_factory.mktemp("peek-market") / "market", STUB)


# -- RDR-268 Step 16 (nexus-c6t9v.3.7): resume, second thread, fork, stale binding, interrupt, child under a read-only parent ------


STEP16_PARTS = ("resume-compact-fork:resume", "resume-compact-fork:fork-second-thread", "resume-compact-fork:stale-binding",
                "resume-compact-fork:stale-revoked", "resume-compact-fork:interrupt", "resume-compact-fork:child-read-only")


@pytest.fixture(scope="module")
def step16_run(tmp_path_factory: pytest.TempPathFactory, peek_market: Path) -> dict[str, Any]:
    return run_checks(tmp_path_factory.mktemp("step16-run"), peek_market, (runs.check_resume,))


@pytest.mark.slow
@pytest.mark.skipif(_codex() is None, reason="needs a codex binary")
class TestStep16AgainstTheFixture:
    @pytest.mark.parametrize("part", STEP16_PARTS)
    def test_every_step16_part_passes_on_a_correct_fixture(self, step16_run: dict[str, Any], part: str) -> None:
        result = step16_run["results"][part]
        assert result.status == Status.PASS, f"{part}: {result.status.value}: {result.reason}"

    def test_the_resume_part_says_it_checked_a_loaded_and_an_unloaded_thread(self, step16_run: dict[str, Any]) -> None:
        reason = step16_run["results"]["resume-compact-fork:resume"].reason
        assert "loaded: thread/resume in place" in reason and "unloaded:" in reason and "new App Server" in reason

    def test_the_child_under_a_read_only_parent_is_read_only_and_reads_its_own_identity(self, step16_run: dict[str, Any]) -> None:
        by_thread = {p["thread"]: p for p in step16_run["policies"]}
        assert by_thread["child"]["applied_sandbox"] == "readOnly" and by_thread["child-parent"]["applied_sandbox"] == "readOnly"

    def test_a_second_thread_that_reads_the_owners_mailbox_fails_the_denial(self, tmp_path: Path, peek_market: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
        def window_for_anyone(self: Any, owner: str | None, body: Any) -> list[dict[str, Any]]:
            return [{"id": m.id, "created_at": m.created_at, "from": m.sender, "sender_session": None}
                    for m in self.mail if not m.consumed and m.state == "pending"][:engine_mod.MAX_REFERENCES]

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "_window", window_for_anyone)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:fork-second-thread"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"

    def test_a_stale_binding_whose_final_check_still_serves_rows_fails(self, tmp_path: Path, peek_market: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
        def finish_ignoring_supersession(self: Any, token: str, body: Any) -> tuple[int, dict[str, Any]]:
            # the refusal is recorded as the fence's 409, but the rows are served anyway: only the rows can fail the check
            self.finished.append((token, 409))
            self.finished_errors.append("generation_superseded")
            return 200, {"messages": self._window(self.token_identity(token), body)}

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "finish_read", finish_ignoring_supersession)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:stale-binding"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"
        assert "returned the mail" in result.reason, result.reason

    def test_an_ended_identity_whose_final_check_still_serves_rows_fails_the_revoked_part(self, tmp_path: Path, peek_market: Path,
                                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
        def finish_ignoring_end(self: Any, token: str, body: Any) -> tuple[int, dict[str, Any]]:
            self.finished.append((token, 409))
            self.finished_errors.append("identity_not_held")
            return 200, {"messages": self._window(self.token_identity(token), body)}

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "finish_read", finish_ignoring_end)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:stale-revoked"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"
        assert "returned the mail" in result.reason, result.reason

    def test_an_ended_identity_answered_401_instead_of_409_fails_the_revoked_part_by_its_status(self, tmp_path: Path, peek_market: Path,
                                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
        def finish_as_expiry(self: Any, token: str, body: Any) -> tuple[int, dict[str, Any]]:
            self.finished.append((token, 401))
            self.finished_errors.append("unauthorized")
            return 401, {"error": "unauthorized"}

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "finish_read", finish_as_expiry)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:stale-revoked"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"
        assert "answered [401], not 409" in result.reason, result.reason

    def test_an_interrupt_whose_read_consumes_the_mail_fails(self, tmp_path: Path, peek_market: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
        real_window = engine_mod.StubIdentityEngine._window

        def window_and_consume(self: Any, owner: str | None, body: Any) -> list[dict[str, Any]]:
            rows = real_window(self, owner, body)
            for m in self.mail:
                if m.id in {r["id"] for r in rows}:
                    m.state, m.claimant = "claimed", "phase3-broken"
            return rows

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "_window", window_and_consume)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:interrupt"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"


class TestFixtureModelHold:
    def test_a_held_reply_is_recorded_on_arrival_and_answered_only_after_release(self) -> None:
        with fixture.FixtureModel() as model:
            model.hold()
            got: list[int] = []

            def call() -> None:
                req = urllib.request.Request(f"http://127.0.0.1:{model.port}/v1/responses", data=b'{"model": "x", "input": []}',
                                             headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=20) as resp:
                    got.append(resp.status)

            thread = threading.Thread(target=call)
            thread.start()
            settle(lambda: len(model) == 0, what="the held request recorded by the fixture model")
            thread.join(0.2)  # the held call must still be blocked: a reply would end the thread
            assert thread.is_alive() and len(model) == 1 and not got, "the request is recorded when it arrives and not answered while held"
            model.release()
            thread.join(10)
            assert got == [200]


@pytest.mark.slow
@pytest.mark.skipif(_codex() is None, reason="needs a codex binary")
class TestReloadSenderAndGeneration:
    """RDR-268 Step 14 (nexus-c6t9v.3.5): the reference that reaches the prompt after an unchanged-config reload names a confirmed
    sender (no ``unverified`` or ``unattested`` suffix), and the identity's generation is the same before and after the reload."""

    def test_the_reload_part_reports_a_confirmed_sender_and_the_same_generation(self, tmp_path: Path, peek_market: Path) -> None:
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
        assert "confirmed sender" in result.reason and "generation matched before and after the reload" in result.reason, result.reason

    def test_an_unverified_sender_after_the_reload_fails_the_part(self, tmp_path: Path, peek_market: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
        """The reference's writer stamp names a session the engine has no record of (a UUID no identity ever bound), so the
        sender cannot be confirmed: the label is unverified, and the part must fail rather than call the reference delivered."""
        monkeypatch.setattr(engine_mod.StubIdentityEngine, "_session_of", lambda self, identity: "00000000-0000-5000-8000-00000000dead")
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.FAIL and "confirmed sender" in result.reason, f"{result.status.value}: {result.reason}"

    def test_a_forced_re_mint_after_the_reload_fails_the_unchanged_generation_assert(self, tmp_path: Path, peek_market: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
        """A re-mint of the thread's identity after the reload (another holder takes it over, so the stand-in moves it to a new
        generation) must fail the unchanged-generation assert: the generation read after the prompt is the one the engine now holds."""
        engines: list[Any] = []

        class Recording(engine_mod.StubIdentityEngine):
            def __init__(self, **kw: Any) -> None:
                super().__init__(**kw)
                engines.append(self)

        real_generation = runs.identity_generation
        reads: list[int] = []

        def forced(engine: Any, who: str) -> int:
            reads.append(1)
            if len(reads) == 2:  # the read after the reload: the identity has been re-minted under another holder
                engine.supersede(who)
            return real_generation(engine, who)

        monkeypatch.setattr(runs, "StubIdentityEngine", Recording)
        monkeypatch.setattr(runs, "identity_generation", forced)
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.FAIL and "generation changed across the reload" in result.reason and "1 before" in result.reason, (
            f"{result.status.value}: {result.reason[:300]}")


@pytest.mark.slow
@pytest.mark.skipif(_codex() is None, reason="needs a codex binary")
class TestReMintAfterTheReload:
    def test_a_server_that_loses_its_identity_after_the_reload_fails_the_reload_part_with_the_reason(self, tmp_path: Path,
                                                                                                    peek_market: Path) -> None:
        # STUB_REMINT_AFTER=2: the server mints a new identity after its first peek, as a server that restarted would
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,), STUB_REMINT_AFTER="2")["results"]["mcp-reload:turn"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"
        # the re-minted identity's mail never reaches the prompt after the reload: the failure names that stage and its reason
        assert "after the reload" in result.reason and "never reached the model" in result.reason, result.reason
