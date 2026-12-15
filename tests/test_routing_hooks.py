# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-121 Phase 1: routing-hook framework tests.

Validates the contract every routing hook must honor:

* JSON envelope shape on allow / deny / warn paths
* ``exit 0`` on every path including unexpected exceptions
* fail-closed opt-in semantics
* ``# routing-allow: <reason>=8 chars>`` escape parsing
* JSONL telemetry append
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import textwrap
import time as _time
import urllib.error
import urllib.parse

import pytest

from nexus.daemon.service_registry import service_identity
from tests.hooks._drain_opener import swap_opener
from tests.hooks.audience_harness import plain_repo, write_user_settings

PROJECT_ROOT = pathlib.Path(__file__).parent.parent
#: The plugin-resident library both live routing guards import. The wheel
#: copy (`src/nexus/hooks/_routing_lib.py`) had no importer left after
#: cleanup step A4 and was deleted at step A5.
LIB_PATH = PROJECT_ROOT / "conexus" / "hooks" / "scripts" / "routing" / "_lib.py"


@pytest.fixture(autouse=True)
def _an_account_with_telemetry_on(plugin_account):
    """``log_routing_event`` records only when the user's ``telemetry`` setting is true (opt-in, off by default), and these
    in-process cases exercise the recorder itself, so they run on an account that turned it on. The default's case is
    tests/test_routing_telemetry_audience.py."""
    plugin_account(telemetry=True)


def _telemetry_home(tmp_path) -> str:
    """An account home whose ``conexus.json`` turns telemetry on, for the cases that run the recorder in a child process."""
    return str(write_user_settings(tmp_path / "acct-telemetry", telemetry=True))


def _seam(home: str) -> str:
    """Stub source that points the child's audience helper at *home* (the helper is importable once ``_lib`` is)."""
    return f"import _audience; _audience._ACCOUNT_HOME_OVERRIDE = {home!r}\n"


def _load_lib(*, detached: bool = False):
    """Load the routing library fresh.

    By default the poster runs INLINE: ``_spawn_poster`` is replaced by a function that hands the event to
    ``_poster_main`` in this process, so the many tests that fake the poster's request (``_post_through``) or read the drop
    meter right after ``log_routing_event`` keep exercising endpoint discovery, cause classification and the
    metered drop. ``detached=True`` keeps the real seam (a detached child process; nexus-njn1a.1), for the
    tests of that contract.
    """
    spec = importlib.util.spec_from_file_location("nx_routing_lib", LIB_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    if not detached:
        def _inline(record, base_url, token):
            module._poster_main(json.dumps({"record": record, "base_url": base_url, "token": token}).encode())
            return True

        module._spawn_poster = _inline
    return module


def _post_through(monkeypatch, lib, fake_urlopen) -> list[str]:
    """Send the poster's request to *fake_urlopen* through its bearer-opener seam, the one the poster opens with.

    Not a patch of ``urllib.request.urlopen``: the poster never calls the process-wide opener (a no-redirect
    opener installed there broke the binary download fallback in the same worker)."""

    class _Opener:
        def open(self, req, timeout=None):
            return fake_urlopen(req, timeout=timeout)

    return swap_opener(monkeypatch, lib, _Opener)  # the base URLs the poster asked an opener for


# ---------------------------------------------------------------------------
# nexus-cnzei.2 (S8): a deny that offers the `# routing-allow:` escape must not hand it to
# the gated subagent as its own move.
# ---------------------------------------------------------------------------

#: The phrase every live deny message that offers the `# routing-allow:` escape carries, so the
#: escape reads as the user's to use and never the subagent's.
_ROUTING_ALLOW_OWNERSHIP_PHRASE = "not yours to reach for"

#: Live guards whose deny message offers the `# routing-allow:` escape and
#: must therefore carry the ownership phrase. They stay in ONE list rather than being
#: checked by each guard's own test file: S8 shipped inconsistently in the first place
#: precisely because each site was looked at on its own.
_LIVE_HOOKS_WITH_ROUTING_ALLOW_ESCAPE = (
    PROJECT_ROOT / "conexus" / "hooks" / "scripts" / "routing"
    / "subagent_git_write_requires_orchestrator.py",
)


def test_the_escape_offering_guards_are_still_enumerated() -> None:
    """Non-vacuity floor for the parametrize below.

    The list names files by path, and a path that stops resolving makes
    the check below pass by examining nothing — which is exactly what a
    port does to a list of filenames. The guards moved once already.
    """
    assert len(_LIVE_HOOKS_WITH_ROUTING_ALLOW_ESCAPE) == 1, (
        "the routing framework has one guard offering the escape; if one "
        "was added or removed, say so here rather than letting the parity "
        "check below quietly cover less"
    )


#: A command a subagent's guard denies in a strict project, and the same shape with an expansion spliced into the verb: the two
#: deny messages that carry the escape clause.
_SUBAGENT_DENIED_COMMANDS = ("git checkout -- f.py", "git re${x}set --hard")


@pytest.mark.parametrize("command", _SUBAGENT_DENIED_COMMANDS)
@pytest.mark.parametrize("hook_path", _LIVE_HOOKS_WITH_ROUTING_ALLOW_ESCAPE, ids=lambda p: p.name)
def test_live_hook_deny_for_a_subagent_does_not_hand_it_the_escape(hook_path, command, tmp_path) -> None:
    """Run each live guard that offers the escape on a payload it denies for a subagent and read the deny's reason: it names the
    escape and says whose it is."""
    from tests.hooks.audience_harness import mark_strict, plain_home  # noqa: PLC0415 -- fixtures used by this one test

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    mark_strict(repo)
    home = plain_home(tmp_path / "home")
    payload = {
        "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo),
        "agent_id": "a-routing-parity", "agent_type": "worker-x",
    }
    # The escape clause is in the old scan's deny wording; the target rule's own deny (RDR-260) offers no escape, so the case asks
    # for the old scan alone, as the guard's other tests do.
    env = {**os.environ, "NX_HOOK_PYTHON": sys.executable, "NEXUS_CONFIG_DIR": str(tmp_path / "cfg"), "NX_TEST_STRICT_LEGACY_ONLY": "1"}
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "tests" / "hooks" / "audience_harness.py"), str(home), str(hook_path)],
        input=json.dumps(payload), capture_output=True, text=True, timeout=30, env=env, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny", (hook_path.name, command, proc.stdout)
    reason = out["permissionDecisionReason"]
    assert "routing-allow" in reason and _ROUTING_ALLOW_OWNERSHIP_PHRASE in reason, (
        f"{hook_path.name}: the deny offers the escape without saying it is not the subagent's to reach for: {reason}"
    )


# ---------------------------------------------------------------------------
# JSON envelope shape — allow / deny / warn
# ---------------------------------------------------------------------------


def test_allow_envelope_shape():
    lib = _load_lib()
    env = json.loads(lib.allow_envelope())
    assert env["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert env["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_allow_envelope_with_context():
    lib = _load_lib()
    env = json.loads(lib.allow_envelope("extra context"))
    assert env["hookSpecificOutput"]["additionalContext"] == "extra context"


def test_deny_envelope_shape():
    lib = _load_lib()
    env = json.loads(lib.deny_envelope("blocked because"))
    assert env["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert env["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert env["hookSpecificOutput"]["reason"] == "blocked because"
    # Current Claude Code reads permissionDecisionReason on a deny; the
    # legacy "reason"-only envelope arrived as a bare "denied" with no
    # cause or remediation. systemMessage surfaces it in the transcript.
    assert env["hookSpecificOutput"]["permissionDecisionReason"] == "blocked because"
    assert env["systemMessage"] == "blocked because"


def test_deny_envelope_summary_decouples_banner_from_model_reason():
    """A multi-line reason reaches the model in full; the transcript
    banner carries only the short summary (or the first line by default)."""
    lib = _load_lib()
    full = "Blocked: do X.\n\nWhy: long remediation essay\nwith many lines."

    # Default: systemMessage is the first line, not the whole essay.
    env = json.loads(lib.deny_envelope(full))
    assert env["hookSpecificOutput"]["permissionDecisionReason"] == full
    assert env["systemMessage"] == "Blocked: do X."

    # Explicit summary overrides the banner; model still gets the full reason.
    env = json.loads(lib.deny_envelope(full, summary="one-line banner"))
    assert env["hookSpecificOutput"]["permissionDecisionReason"] == full
    assert env["systemMessage"] == "one-line banner"


def test_deny_envelope_whitespace_or_empty_reason_does_not_crash():
    """deny_envelope is on every routing hook's deny path — it must never raise.
    A whitespace-only reason is truthy, so the first-line slice would IndexError
    unless reason is stripped before the default-guard."""
    lib = _load_lib()
    for raw in ("   ", "\n\n", "", "\t"):
        env = json.loads(lib.deny_envelope(raw))
        assert env["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert env["systemMessage"], f"empty systemMessage for {raw!r}"
        assert env["hookSpecificOutput"]["permissionDecisionReason"]


def test_warn_envelope_carries_no_permission_decision():
    """nexus-452oy: warn is advisory-only, never an explicit allow.

    An explicit ``permissionDecision: allow`` on a warn bypasses both
    Claude Code's own permission prompt and its auto-mode classifier for
    the command (cc-validation scenario 28) — so warn must carry NO
    decision at all, only ``additionalContext``.
    """
    lib = _load_lib()
    env = json.loads(lib.warn_envelope("just a warning"))
    assert "permissionDecision" not in env["hookSpecificOutput"]
    assert env["hookSpecificOutput"]["additionalContext"] == "just a warning"


def test_warn_envelope_is_semantic_alias_for_pass_envelope():
    lib = _load_lib()
    assert lib.warn_envelope("a note") == lib.pass_envelope("a note")


def test_pass_envelope_bare_is_empty_string():
    """No opinion at all: nothing to write to stdout."""
    lib = _load_lib()
    assert lib.pass_envelope() == ""


def test_pass_envelope_with_context_carries_no_permission_decision():
    lib = _load_lib()
    env = json.loads(lib.pass_envelope("advisory text"))
    assert env["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert "permissionDecision" not in env["hookSpecificOutput"]
    assert env["hookSpecificOutput"]["additionalContext"] == "advisory text"


def test_allow_envelope_is_reserved_and_unaffected_by_the_pass_helper():
    """allow_envelope keeps its own (unchanged) shape -- it is reserved for
    a deliberate override of the prompt, e.g. auto_approve.py's conexus
    MCP-tool allowlist, and pass_envelope must not have touched it."""
    lib = _load_lib()
    env = json.loads(lib.allow_envelope("still explicit"))
    assert env["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert env["hookSpecificOutput"]["additionalContext"] == "still explicit"


# ---------------------------------------------------------------------------
# ask -- a real PreToolUse decision (nexus-nmzsg)
# ---------------------------------------------------------------------------

def test_ask_envelope_shape():
    """``ask`` forces a permission prompt even in auto mode (the classifier
    can still deny but cannot approve silently); the reason is what the USER
    reads in that prompt. Shape per the Claude Code hooks docs."""
    lib = _load_lib()
    env = json.loads(lib.ask_envelope("cannot verify this close"))
    assert env == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": "cannot verify this close",
        }
    }


def test_ask_envelope_carries_optional_model_context():
    lib = _load_lib()
    env = json.loads(lib.ask_envelope("why", context="for the model"))
    assert env["hookSpecificOutput"]["additionalContext"] == "for the model"
    assert env["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_ask_envelope_blank_reason_does_not_crash_or_go_empty():
    """A prompt with no reason is worse than none: it must never be blank."""
    lib = _load_lib()
    for raw in ("", "   ", "\n"):
        env = json.loads(lib.ask_envelope(raw))
        assert env["hookSpecificOutput"]["permissionDecisionReason"].strip()


def test_ask_exits_zero_with_json():
    proc = _run_stub("_lib.ask('needs a human')")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert payload["hookSpecificOutput"]["permissionDecisionReason"] == "needs a human"


# ---------------------------------------------------------------------------
# allow() / deny() emit JSON to stdout and exit 0
# ---------------------------------------------------------------------------


def _run_stub(body: str, stdin: str = "") -> subprocess.CompletedProcess:
    """Run a Python stub that imports _lib and exercises a code path.

    nexus-mzvwa.9: the stub subprocess MUST NOT inherit the default
    routing-log path — pre-fix, every suite run deposited a
    test_rule/unknown fail-ladder pair into the LIVE
    ~/.config/nexus/routing_log.jsonl (312 pairs over the 48-day soak).
    """
    stub = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(LIB_PATH.parent)!r})
        import _lib
        {body}
        """
    )
    import os as _os
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        env = {**_os.environ, "NX_ROUTING_LOG_PATH": str(pathlib.Path(td) / "routing_log.jsonl")}
        return subprocess.run(
            [sys.executable, "-c", stub],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )


def test_allow_exits_zero_with_json():
    proc = _run_stub("_lib.allow()")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_deny_exits_zero_with_json():
    proc = _run_stub("_lib.deny('because reasons')")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert payload["hookSpecificOutput"]["reason"] == "because reasons"


# ---------------------------------------------------------------------------
# fail-open default / fail-closed opt-in
# ---------------------------------------------------------------------------


def test_fail_open_on_exception_default():
    """nexus-452oy: run_hook with fail_closed=False emits NO decision on
    exception, exits 0 -- empty stdout, not an explicit allow.

    An explicit ``permissionDecision: allow`` on fail-open bypasses both
    Claude Code's own permission prompt and its auto-mode classifier for
    the command (cc-validation scenario 28), so a crashed rule must defer
    to the ordinary permission flow instead of silently approving it.
    """
    proc = _run_stub(
        "_lib.run_hook(lambda stdin: 1/0, fail_closed=False, rule_name='selftest_fail_open')",
        stdin="{}",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "", f"expected empty (no-decision) stdout, got: {proc.stdout!r}"


def test_run_hook_body_returns_without_emitting_is_no_decision():
    """A body that decides nothing (no allow()/deny()/warn() call) is "no
    opinion", not "allow" (nexus-452oy)."""
    proc = _run_stub(
        "_lib.run_hook(lambda stdin: None, fail_closed=False, rule_name='selftest_no_emit')",
        stdin="{}",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "", f"expected empty (no-decision) stdout, got: {proc.stdout!r}"


def test_fail_closed_on_exception_denies():
    """run_hook with fail_closed=True emits deny on exception, still exits 0."""
    proc = _run_stub(
        "_lib.run_hook(lambda stdin: 1/0, fail_closed=True, rule_name='selftest_fail_closed')",
        stdin="{}",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "cannot verify" in payload["hookSpecificOutput"]["reason"]
    assert "fail-closed" in payload["hookSpecificOutput"]["reason"]


# ---------------------------------------------------------------------------
# Escape token parsing
# ---------------------------------------------------------------------------


def test_escape_token_recognized_with_long_reason():
    lib = _load_lib()
    cmd = "grep MyClass src/foo.py  # routing-allow: legitimate text search here"
    assert lib.should_skip_for_reason(cmd) is True


def test_escape_token_rejected_when_reason_too_short():
    lib = _load_lib()
    cmd = "grep MyClass src/foo.py  # routing-allow: short"
    assert lib.should_skip_for_reason(cmd) is False


def test_escape_token_rejected_when_absent():
    lib = _load_lib()
    cmd = "grep MyClass src/foo.py"
    assert lib.should_skip_for_reason(cmd) is False


def test_escape_token_rejected_when_no_colon_payload():
    lib = _load_lib()
    cmd = "grep MyClass src/foo.py  # routing-allow:"
    assert lib.should_skip_for_reason(cmd) is False


# ---------------------------------------------------------------------------
# Telemetry JSONL append
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# log_routing_event writer swap (nexus-gjv9b PART 2): best-effort HTTP POST
# to the engine's routing_events table, metered-drop fallback -- never a
# JSONL append any more (that machinery was deleted at PART 3, 2026-09-05).
# ---------------------------------------------------------------------------


def _drop_records(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def _isolate_endpoint_discovery(tmp_path, monkeypatch):
    """The account's config directory, ``<account home>/.config/nexus``: where telemetry resolves its endpoint
    (RDR-259 Decision 9, nexus-sby49.10: the routing poster reads nothing from the environment, so a test steers it by
    what it writes there). The autouse account fixture pins the account home to a tmp directory, so nothing here sees what
    is really configured on the box running the tests. ``NEXUS_CONFIG_DIR`` points at an empty decoy: it must change
    nothing."""
    cfg_dir = pathlib.Path(sys.modules["_audience"]._ACCOUNT_HOME_OVERRIDE) / ".config" / "nexus"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "decoy-nexus-config"))
    monkeypatch.delenv("NX_SERVICE_URL", raising=False)
    return cfg_dir


def _configure_engine(cfg_dir: pathlib.Path, url: str, token: str) -> None:
    """Name the engine telemetry sends to, in the account's ``config.yml``."""
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yml").write_text(
        f"credentials:\n  service_url: {url}\n  service_token: {token}\n", encoding="utf-8",
    )


def test_log_routing_event_no_engine_env_drops_to_meter(tmp_path, monkeypatch):
    """The common case: NX_SERVICE_HOST/PORT/TOKEN unset, no lease file,
    no config.yml -- no network attempt at all, straight to the metered
    drop, and the JSONL log is never touched."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    log_path = tmp_path / "routing_log.jsonl"
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_ROUTING_LOG_PATH", str(log_path))
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    lib = _load_lib()

    lib.log_routing_event(rule="rule_a", outcome="allow")

    assert not log_path.exists(), "log_routing_event must never fall back to the JSONL log"
    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["hook"] == "routing_events"
    assert drops[0]["rows"] == 1


def test_log_routing_event_drop_record_preserves_rule_outcome_and_escape_reason(
    tmp_path, monkeypatch,
):
    """nexus-gjv9b review fold-in round 6, found via a full-suite red on
    tests/test_routing_subagent_git_write.py: the drop-meter record must
    carry the ORIGINAL event's rule/outcome/escape_reason, not just a
    generic error/cause -- an escape-token fire (nexus-mzvwa.9's
    over-use-visibility concern) that hits an engine-down window must
    stay auditable, exactly as it was when routing_log.jsonl carried it
    directly (before the PART 2 writer swap)."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    lib = _load_lib()

    lib.log_routing_event(
        rule="subagent_git_write_requires_orchestrator",
        outcome="escape",
        escape_reason="orchestrator sanctioned",
    )

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["rule"] == "subagent_git_write_requires_orchestrator"
    assert drops[0]["outcome"] == "escape"
    assert drops[0]["escape_reason"] == "orchestrator sanctioned"


def test_log_routing_event_drop_record_omits_absent_optional_fields(tmp_path, monkeypatch):
    """No tool_name/command_fragment/escape_reason given -> none of those
    keys appear in the drop record (never empty-string padding)."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    lib = _load_lib()

    lib.log_routing_event(rule="rule_bare", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["rule"] == "rule_bare"
    assert drops[0]["outcome"] == "allow"
    assert "escape_reason" not in drops[0]


def test_log_routing_event_http_success_no_drop(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    log_path = tmp_path / "routing_log.jsonl"
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_ROUTING_LOG_PATH", str(log_path))
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:9999", "test-token")
    lib = _load_lib()

    sent: list[dict] = []

    class _FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        sent.append({
            "url": req.full_url,
            "body": json.loads(req.data.decode("utf-8")),
            "headers": dict(req.header_items()),
        })
        return _FakeResponse()

    asked = _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_b", outcome="deny", tool_name="Bash", session_id="sess-1")

    assert asked == ["http://127.0.0.1:9999"]
    assert len(sent) == 1
    assert sent[0]["url"] == "http://127.0.0.1:9999/v1/telemetry/routing_events/record"
    assert sent[0]["body"]["rule"] == "rule_b"
    assert sent[0]["body"]["outcome"] == "deny"
    assert sent[0]["body"]["session_id"] == "sess-1"
    assert sent[0]["headers"]["Authorization"] == "Bearer test-token"
    assert not log_path.exists()
    assert _drop_records(drop_path) == []


def test_log_routing_event_resolves_from_lease_file_with_no_env_set(tmp_path, monkeypatch):
    """nexus-gjv9b PART 2 CRITICAL review fix: the routing hook must be
    able to reach a normal local install's engine WITHOUT any
    NX_SERVICE_* env exported -- nothing sets those into an interactive
    Claude Code process (.mcp.json, storage_service_daemon._spawn_service,
    and the install scripts all checked by the reviewer carry no such
    export). A live ServiceRegistry lease file is what every OTHER T2/T3
    client actually resolves through; this proves the routing hook does
    too now, mirroring t2_prefix_scan.py's identical discovery."""
    import time as _time

    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    from nexus.daemon.service_registry import LeaseRecord

    # A whole record, as ServiceRegistry writes it — see _write_lease below
    # for why a hand-written partial is not a lease file (nexus-t9klx).
    (cfg_dir / f"storage_service_addr.{service_identity()}").write_text(
        LeaseRecord(
            scope_key="storage_service",
            generation=1,
            owner_token="owner-fixture",
            heartbeat_epoch=_time.time(),
            ttl=60.0,
            endpoint={"host": "127.0.0.1", "port": 4242, "token": "lease-bearer-token"},
            version="0.0.0-fixture",
        ).to_json()
    )
    lib = _load_lib()

    sent: list[dict] = []

    class _FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        sent.append({"url": req.full_url, "headers": dict(req.header_items())})
        return _FakeResponse()

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_lease", outcome="allow")

    assert len(sent) == 1
    assert sent[0]["url"] == "http://127.0.0.1:4242/v1/telemetry/routing_events/record"
    assert sent[0]["headers"]["Authorization"] == "Bearer lease-bearer-token"


def test_log_routing_event_expired_lease_is_ignored(tmp_path, monkeypatch):
    """A heartbeat older than its own TTL must not be trusted -- same
    stale-lease-is-absent contract as
    nexus.db.service_endpoint.discover_lease's local-supervisor leg."""
    import time as _time

    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    lease_path = cfg_dir / f"storage_service_addr.{service_identity()}"
    lease_path.write_text(json.dumps({
        "status": "live",
        "heartbeat_epoch": _time.time() - 120.0,
        "ttl": 60.0,
        "endpoint": {"host": "127.0.0.1", "port": 4242, "token": "stale-bearer-token"},
    }))
    lib = _load_lib()

    lib.log_routing_event(rule="rule_stale", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1, "an expired lease must be treated as absent -- no attempt, straight to the drop meter"


def test_log_routing_event_resolves_from_config_yml_service_url(tmp_path, monkeypatch):
    """nexus-gjv9b PART 2 CRITICAL review fix: the managed-cloud onboarding
    path (`nx config set service_url/service_token`) persists ONLY to
    config.yml, never an env var -- a Desktop .mcpb install has no other
    credential source at all. The routing hook must read it."""
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    (cfg_dir / "config.yml").write_text(
        "credentials:\n"
        "  service_url: https://api.example-managed.test\n"
        "  service_token: managed-bearer-token\n"
    )
    lib = _load_lib()

    sent: list[dict] = []

    class _FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        sent.append({"url": req.full_url, "headers": dict(req.header_items())})
        return _FakeResponse()

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_cfg", outcome="allow")

    assert len(sent) == 1
    assert sent[0]["url"] == "https://api.example-managed.test/v1/telemetry/routing_events/record"
    assert sent[0]["headers"]["Authorization"] == "Bearer managed-bearer-token"


def test_log_routing_event_http_failure_drops_to_meter(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:9999", "test-token")
    lib = _load_lib()

    def _boom(req, timeout=None):  # noqa: ARG001
        raise TimeoutError("simulated: engine unreachable")

    _post_through(monkeypatch, lib, _boom)

    lib.log_routing_event(rule="rule_c", outcome="allow")  # must not raise

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["hook"] == "routing_events"


def test_log_routing_event_swallows_errors(tmp_path, monkeypatch):
    """Telemetry must never crash the hook, even when the metered-drop
    fallback's own log path is unwritable."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    unwritable = tmp_path / "does-not-exist" / "dropped.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(unwritable))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    lib = _load_lib()
    # If this raises, the test fails — log helper must be defensive.
    lib.log_routing_event(rule="x", outcome="allow")


# ---------------------------------------------------------------------------
# parse_stdin helper — defensive against malformed input
# ---------------------------------------------------------------------------


def test_parse_stdin_returns_empty_on_malformed():
    lib = _load_lib()
    data = lib.parse_stdin("{not valid json")
    assert data == {}


def test_parse_stdin_returns_dict_on_valid():
    lib = _load_lib()
    payload = '{"tool_name": "Bash", "tool_input": {"command": "ls"}}'
    data = lib.parse_stdin(payload)
    assert data["tool_name"] == "Bash"
    assert data["tool_input"]["command"] == "ls"


def test_parse_stdin_empty_string_is_empty_dict():
    lib = _load_lib()
    assert lib.parse_stdin("") == {}


# ---------------------------------------------------------------------------
# Registry shape (empty initially but parseable)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tool short-circuit helpers
# ---------------------------------------------------------------------------
# Data-token lease branch (nexus-gjv9b review fold-in round 3, critique
# CRITICAL 1): a fresh data-token lease must win over ANY static token
# (config.yml service_token, NX_SERVICE_TOKEN, or the ServiceRegistry
# lease's own token) once the base URL is known -- the RDR-005-armed-box
# case, where the static config.yml service_token is a scope=mint-locked
# credential that gets a real 401 if ever sent to a data path. Before
# this test, `_read_data_token_lease`'s own return value was exercised
# only indirectly through the endpoint-resolution unit tests -- nothing
# proved `log_routing_event`'s FULL path (resolve -> POST) actually sends
# the data token over the wire, which is the exact case the critique
# named as unverified.
# ---------------------------------------------------------------------------


def _write_data_token_lease(cfg_dir, *, base_url, tenant, token, expires_in=3600.0, ttl_seconds=None):
    host = urllib.parse.urlsplit(base_url).netloc or base_url
    digest = hashlib.sha256(f"{host}\x00{tenant}".encode("utf-8")).hexdigest()
    lease_path = cfg_dir / f"data_token_lease.{digest}"
    lease_path.write_text(json.dumps({
        "format_version": 1,
        "token": token,
        "tenant": tenant,
        "base_url_digest": digest,
        "expires_at": _time.time() + expires_in,
        "ttl_seconds": expires_in if ttl_seconds is None else ttl_seconds,
        "minted_by_pid": os.getpid(),
    }))
    return lease_path


def test_log_routing_event_prefers_data_token_lease_over_config_yml_static_token(tmp_path, monkeypatch):
    """The RDR-005-armed-box case the critique named: a static
    config.yml service_token exists (the mint-locked credential) AND a
    fresh data-token lease exists for the same host -- the wire request
    must carry the DATA token, never the static one."""
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    (cfg_dir / "config.yml").write_text(
        "credentials:\n"
        "  service_url: https://api.example-managed.test\n"
        "  service_token: mint-locked-static-token\n"
    )
    _write_data_token_lease(
        cfg_dir,
        base_url="https://api.example-managed.test",
        tenant="default",
        token="fresh-data-token",
    )
    lib = _load_lib()

    sent: list[dict] = []

    class _FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        sent.append({"url": req.full_url, "headers": dict(req.header_items())})
        return _FakeResponse()

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_data_token", outcome="allow")

    assert len(sent) == 1
    assert sent[0]["headers"]["Authorization"] == "Bearer fresh-data-token", (
        "a fresh data-token lease must win over the static config.yml "
        "service_token -- sending the static (mint-locked) token here is "
        "the exact 401-swallowed-into-a-generic-drop the critique named"
    )


def test_log_routing_event_expired_data_token_lease_falls_back_to_static_token(tmp_path, monkeypatch):
    """The converse: an EXPIRED data-token lease must not be used at all
    -- falls back to the static config.yml token, same as no lease
    existing (never a mint attempt; this hook never mints)."""
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    (cfg_dir / "config.yml").write_text(
        "credentials:\n"
        "  service_url: https://api.example-managed.test\n"
        "  service_token: static-fallback-token\n"
    )
    _write_data_token_lease(
        cfg_dir,
        base_url="https://api.example-managed.test",
        tenant="default",
        token="stale-data-token",
        expires_in=-60.0,
    )
    lib = _load_lib()

    sent: list[dict] = []

    class _FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        sent.append({"headers": dict(req.header_items())})
        return _FakeResponse()

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_expired_data_token", outcome="allow")

    assert len(sent) == 1
    assert sent[0]["headers"]["Authorization"] == "Bearer static-fallback-token"


# ---------------------------------------------------------------------------
# Non-2xx cause classification (nexus-gjv9b review fold-in round 3,
# critique CRITICAL 1/2): a real auth or server failure must be metered
# with a distinguishing cause, not a generic "POST failed" the doctor
# check cannot tell apart from a transient connection blip.
# ---------------------------------------------------------------------------


def test_log_routing_event_401_response_meters_with_cause_401(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    _configure_engine(cfg_dir, "http://127.0.0.1:4242", "wrong-scope-token")
    lib = _load_lib()

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_401", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "401"


def test_log_routing_event_404_response_meters_with_cause_route_absent(tmp_path, monkeypatch):
    """nexus-gjv9b review fold-in round 4: a plugin cut can ship this
    hook ahead of the paired engine tag -- the cloud engine has no
    routing_events route yet, so every hook decision 404s until the
    engine catches up. Must classify as route_absent (version skew),
    never a generic failure."""
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:4242", "some-token")
    lib = _load_lib()

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_404", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "route_absent"


def test_log_routing_event_405_response_meters_with_cause_route_absent(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:4242", "some-token")
    lib = _load_lib()

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 405, "Method Not Allowed", {}, None)

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_405", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "route_absent"


def test_log_routing_event_5xx_response_meters_with_cause_5xx(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:4242", "some-token")
    lib = _load_lib()

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_5xx", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "5xx"


def test_log_routing_event_connect_failure_meters_with_cause_connect(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:4242", "some-token")
    lib = _load_lib()

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.URLError(ConnectionRefusedError("Connection refused"))

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_connect", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "connect"


def test_log_routing_event_timeout_meters_with_cause_timeout(tmp_path, monkeypatch):
    cfg_dir = _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    _configure_engine(cfg_dir, "http://127.0.0.1:4242", "some-token")
    lib = _load_lib()

    def _fake_urlopen(req, timeout=None):  # noqa: ARG001
        raise TimeoutError("timed out")

    _post_through(monkeypatch, lib, _fake_urlopen)

    lib.log_routing_event(rule="rule_timeout", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "timeout"


def test_log_routing_event_unresolvable_endpoint_meters_with_cause_unresolvable(tmp_path, monkeypatch):
    """No env, no lease, no config.yml -- the pre-existing 'common case'
    test above already proves the drop; this pins the CAUSE label on it."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drop_path = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drop_path))
    monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
    monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    lib = _load_lib()

    lib.log_routing_event(rule="rule_unresolvable", outcome="allow")

    drops = _drop_records(drop_path)
    assert len(drops) == 1
    assert drops[0]["cause"] == "unresolvable"


# ---------------------------------------------------------------------------
# The three discovery readers, called directly (nexus-gjv9b review fold-in
# round 3, code-review item 2). These ran as a parity suite against
# t2_prefix_scan.py's copies until that plugin script was deleted
# (nexus-z9cz2); what remains pins each wheel reader's own return value
# across every branch it documents (fresh, expired, malformed, truncated,
# missing, wrong digest).
# ---------------------------------------------------------------------------


def _write_lease(config_dir, *, age: float = 0.0, ttl: float = 60.0) -> None:
    """A lease file of the shape ``ServiceRegistry`` actually writes.

    nexus-t9klx: built from ``LeaseRecord.to_json``, the file format, rather
    than a hand-written partial of the fields one reader happens to look at.
    """
    from nexus.daemon.service_registry import LeaseRecord

    record = LeaseRecord(
        scope_key="storage_service",
        generation=1,
        owner_token="owner-fixture",
        heartbeat_epoch=_time.time() - age,
        ttl=ttl,
        endpoint={"host": "127.0.0.1", "port": 4242, "token": "tok"},
        version="0.0.0-fixture",
    )
    (config_dir / f"storage_service_addr.{service_identity()}").write_text(record.to_json())


def test_read_service_lease_fresh(tmp_path):
    _write_lease(tmp_path)
    assert _load_lib()._read_service_lease(tmp_path) == {
        "host": "127.0.0.1", "port": 4242, "token": "tok",
    }


def test_read_service_lease_expired(tmp_path):
    _write_lease(tmp_path, age=120.0)
    assert _load_lib()._read_service_lease(tmp_path) is None


def test_read_service_lease_malformed(tmp_path):
    (tmp_path / f"storage_service_addr.{service_identity()}").write_text("not json")
    assert _load_lib()._read_service_lease(tmp_path) is None


def test_read_service_lease_missing(tmp_path):
    assert _load_lib()._read_service_lease(tmp_path) is None


def test_read_data_token_lease_fresh_match(tmp_path):
    base_url = "http://127.0.0.1:4242"
    _write_data_token_lease(tmp_path, base_url=base_url, tenant="default", token="tok")
    assert _load_lib()._read_data_token_lease(tmp_path, base_url) == "tok"


def test_read_data_token_lease_wrong_digest(tmp_path):
    _write_data_token_lease(tmp_path, base_url="http://127.0.0.1:4242", tenant="default", token="tok")
    assert _load_lib()._read_data_token_lease(tmp_path, "http://127.0.0.1:9999") is None


def test_read_data_token_lease_expired(tmp_path):
    base_url = "http://127.0.0.1:4242"
    _write_data_token_lease(tmp_path, base_url=base_url, tenant="default", token="tok", expires_in=-1.0)
    assert _load_lib()._read_data_token_lease(tmp_path, base_url) is None


def test_read_data_token_lease_in_its_last_fifth_is_still_used(tmp_path):
    """The plugin mirror accepted any unexpired lease; the client's own
    reader refuses one within 20% of expiry because a minting caller would
    refresh it. This reader never mints, so it keeps the mirror's reading
    (nexus-t9klx review): 60s left of a 3600s lease is still a token."""
    base_url = "http://127.0.0.1:4242"
    _write_data_token_lease(
        tmp_path, base_url=base_url, tenant="default", token="tok",
        expires_in=60.0, ttl_seconds=3600.0,
    )
    assert _load_lib()._read_data_token_lease(tmp_path, base_url) == "tok"


def test_read_data_token_lease_missing(tmp_path):
    assert _load_lib()._read_data_token_lease(tmp_path, "http://127.0.0.1:4242") is None


def test_read_config_yml_credentials_present(tmp_path):
    (tmp_path / "config.yml").write_text(
        "credentials:\n"
        "  service_url: https://api.example.test\n"
        "  service_token: tok-123\n"
    )
    assert _load_lib()._read_config_yml_credentials(tmp_path) == {
        "service_url": "https://api.example.test",
        "service_token": "tok-123",
    }


def test_read_config_yml_credentials_absent(tmp_path):
    assert _load_lib()._read_config_yml_credentials(tmp_path) == {}


def test_read_config_yml_credentials_no_credentials_block(tmp_path):
    (tmp_path / "config.yml").write_text("install:\n  mode: managed\n")
    assert _load_lib()._read_config_yml_credentials(tmp_path) == {}


# ---------------------------------------------------------------------------
# Cause-vocabulary parity with nexus.dropped_writes (nexus-gjv9b review
# fold-in round 5, code-review non-blocking item 1): the drop-cause
# vocabulary was two hand-maintained string-literal sets -- this hook's
# own transport-layer classification, and dropped_writes.classify_drop_
# cause's pattern table. The hook is stdlib-only (no `nexus` import) and
# cannot share the literals via a common import, so this is the "honest
# tool" the code review asked for: read both files' literal sets and
# assert equality.
# ---------------------------------------------------------------------------


def test_parity_cause_vocabulary_matches_dropped_writes():
    from nexus import dropped_writes

    lib = _load_lib()
    assert lib._STATIC_CAUSE_NAMES == dropped_writes.NAMED_DROP_CAUSES, (
        "the routing hook's mirror of the drop-cause vocabulary "
        "(_lib._STATIC_CAUSE_NAMES) has drifted from the canonical "
        "registry (nexus.dropped_writes.NAMED_DROP_CAUSES) -- update "
        "whichever side is missing the other's causes"
    )
