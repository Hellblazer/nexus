# SPDX-License-Identifier: AGPL-3.0-or-later
"""The detached session-state post helper, over a local listener (RDR-265 Step 5, nexus-9hs8z.7).

``conexus/hooks/scripts/session_state_post.py`` posts one ``session/state`` row per state change:
``POST /v1/tuples/out`` with ``mode: replace`` and the nonce ``state``. It is stdlib only, runs
detached with stderr discarded, and must never fail a session: every exit is 0. The retry rules,
the credential rules and the log rules are driven here against a recording http.server on port 0,
with the retry delays set to zero and the attempt deadline shortened, so no test waits on a clock.
The pane-counter skip is in ``test_session_state_post_tmux.py`` and the process-level tests (the
OpenSSL drop, the detached start) in ``test_session_state_post_process.py``.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from tests.hooks._ssp_harness import (  # noqa: F401 -- `rig` is a fixture
    DROP, Engine, Rig, load_helper, rig, write_config, write_lease, write_supervisor_lease,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the helper is POSIX only (perl, tmux)")

NAME = "wren s5"
SINCE = "1700000000"  # 2023-11-14T22:13:20Z


def _only(rig: Rig):
    assert len(rig.engine.requests) == 1, rig.engine.requests
    return rig.engine.requests[0]


# --- the request -------------------------------------------------------------------------------


def test_a_post_is_a_replace_of_the_sessions_one_row(rig: Rig, capfd) -> None:
    before = time.time_ns() // 1_000_000
    assert rig.run("waiting", SINCE, "1", "%7", "4", NAME) == 0
    after = time.time_ns() // 1_000_000
    req = _only(rig)
    assert req.path == "/v1/tuples/out" and req.auth == "Bearer tok-env"
    assert req.content_type.startswith("application/json")
    body = req.payload.pop("body")
    assert req.payload == {"subspace": "session/state", "keys": {"session": NAME}, "nonce": "state", "mode": "replace"}
    assert isinstance(body, str), "the engine's body field is a string"
    row = json.loads(body)
    assert before <= row.pop("seq") <= after
    assert row == {"session": NAME, "state": "waiting", "seen": True, "since": "2023-11-14T22:13:20Z"}
    assert len(body.encode()) <= 1024
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("state", ["working", "waiting", "held", "needs"])
def test_no_state_but_clear_carries_a_ttl(rig: Rig, state: str) -> None:
    assert rig.run(state, SINCE, "0", "%1", "2", NAME) == 0
    assert "ttl_seconds" not in _only(rig).payload


def test_the_clear_post_carries_ttl_seconds_600_and_the_others_none(rig: Rig) -> None:
    assert rig.run("clear", SINCE, "0", "%1", "2", NAME, "600") == 0
    req = _only(rig)
    assert req.payload["ttl_seconds"] == 600
    assert json.loads(req.payload["body"])["state"] == "clear" and json.loads(req.payload["body"])["seen"] is False


def test_a_bad_argument_list_exits_0_with_no_request(rig: Rig, capfd) -> None:
    assert rig.helper.main(["working", SINCE]) == 0
    assert rig.helper.main(["working", "not-a-number", "0", "%1", "2", NAME]) == 0
    assert rig.engine.requests == [] and capfd.readouterr() == ("", "")


# --- identity and generation (the row's join key, nexus-9hs8z follow-up) ---------------------------------------------


def _row(rig: Rig) -> dict:
    row = json.loads(_only(rig).payload["body"])
    row.pop("seq")
    return row


def test_a_row_with_no_identity_has_exactly_the_old_keys(rig: Rig) -> None:
    assert rig.run("waiting", SINCE, "0", "%1", "2", NAME) == 0
    assert sorted(_row(rig)) == ["seen", "session", "since", "state"]


def test_the_identity_and_generation_ride_in_the_body_and_not_in_the_key(rig: Rig) -> None:
    assert rig.run("working", SINCE, "0", "%1", "2", NAME, "identity=i42", "generation=7") == 0
    req = _only(rig)
    assert req.payload["keys"] == {"session": NAME}, "the row's key stays the session name"
    row = _row(rig)
    assert row["identity"] == "i42" and row["generation"] == 7 and isinstance(row["generation"], int)
    assert row["session"] == NAME and row["state"] == "working"
    assert "seat" not in row, "the seat is not posted: the reader resolves the name from the identity"


def test_the_clear_post_keeps_its_ttl_and_carries_the_identity(rig: Rig) -> None:
    assert rig.run("clear", SINCE, "0", "%1", "2", NAME, "600", "identity=i3", "generation=2") == 0
    req = _only(rig)
    assert req.payload["ttl_seconds"] == 600
    assert (_row(rig)["identity"], _row(rig)["generation"], _row(rig)["state"]) == ("i3", 2, "clear")


def test_the_identity_does_not_make_a_non_clear_post_carry_a_ttl(rig: Rig) -> None:
    assert rig.run("waiting", SINCE, "0", "%1", "2", NAME, "identity=i3", "generation=2") == 0
    assert "ttl_seconds" not in _only(rig).payload


@pytest.mark.parametrize(
    "words",
    [
        ("identity=i3",),                                    # no generation: the pair is dropped
        ("generation=2",),                                   # no identity
        ("identity=", "generation=2"), ("identity=3", "generation=2"), ("identity=i", "generation=2"),
        ("identity=iabc", "generation=2"), ("identity=i3 ", "generation=2"), ("identity=i3\nx", "generation=2"),
        ("identity=I3", "generation=2"), ("identity=i" + "9" * 40, "generation=2"), ("identity=../i3", "generation=2"),
        ("identity=i3", "generation="), ("identity=i3", "generation=-1"), ("identity=i3", "generation=1.5"),
        ("identity=i3", "generation=0x2"), ("identity=i3", "generation=2 "), ("identity=i3", "generation=" + "9" * 40),
        ("identity=i3", "generation=\u0662"),               # an Arabic-Indic digit is not a digit here
    ],
)
def test_a_malformed_identity_or_generation_drops_both_and_the_row_still_posts(rig: Rig, words: tuple[str, ...]) -> None:
    assert rig.run("working", SINCE, "0", "%1", "2", NAME, *words) == 0
    row = _row(rig)
    assert "identity" not in row and "generation" not in row and row["state"] == "working"


def test_an_unknown_extra_argument_is_ignored(rig: Rig) -> None:
    assert rig.run("working", SINCE, "0", "%1", "2", NAME, "future=thing", "identity=i3", "seat=elsinore", "generation=1") == 0
    row = _row(rig)
    assert row["identity"] == "i3" and row["generation"] == 1 and "future" not in row and "seat" not in row


def test_the_body_stays_under_the_templates_limit_with_the_two_fields_and_a_long_prompt_text_name(rig: Rig) -> None:
    """A session name can be prompt text. The name is in the key and the body, so a bound on its length is what keeps the body
    under the template's limit; the two new fields fit beside a name of 400 characters."""
    name = "p" * 400
    assert rig.run("waiting", SINCE, "1", "%1", "2", name, "identity=i123456", "generation=123456") == 0
    assert len(_only(rig).payload["body"].encode()) <= 1024


# --- retries -----------------------------------------------------------------------------------

CAP = {"error": "MaxLiveRowsExceeded"}


@pytest.mark.parametrize(
    ("script", "attempts", "logged"),
    [
        ([(503, {}, 0.0), (503, {}, 0.0)], 3, False),                      # two 5xx, then the default 200
        ([(500, {}, 0.0)], 2, False),
        ([(429, {"error": "TooManyRequests"}, 0.0)], 2, False),            # a 429 that is not the cap
        ([DROP], 2, False),                                                # the connection closes with no answer
        ([(200, {}, 1.0)], 2, False),                                      # no answer by the deadline (0.2 s here)
        ([(503, {}, 0.0)] * 3, 3, True),                                   # the last attempt fails: one log line
        ([(429, CAP, 0.0)], 1, True),                                      # the cap is not retried
        ([(400, {"error": "SchemaViolation"}, 0.0)], 1, True),             # no other 4xx is
        ([(401, {}, 0.0)], 1, True),
        ([(403, {}, 0.0)], 1, True),
        ([(404, {}, 0.0)], 1, True),
    ],
    ids=["5xx-5xx-ok", "500-ok", "429-other", "drop-ok", "deadline-ok", "three-5xx", "cap", "400", "401", "403", "404"],
)
def test_which_failures_are_retried(rig: Rig, monkeypatch, script, attempts, logged) -> None:
    monkeypatch.setattr(rig.helper, "_ATTEMPT_DEADLINE_S", 0.2)
    rig.engine.script = list(script)
    assert rig.run("working") == 0
    assert len(rig.engine.requests) == attempts
    assert len(rig.engine.seqs()) == 1, "a retry reuses the seq stamped at the start"
    assert len(rig.log_lines()) == (1 if logged else 0), rig.log_lines()


def test_the_cap_refusal_is_logged_by_name(rig: Rig) -> None:
    rig.engine.script = [(429, CAP, 0.0)]
    assert rig.run("waiting", SINCE, "0", "%3", "9", NAME) == 0
    (line,) = rig.log_lines()
    assert "MaxLiveRowsExceeded" in line and NAME in line and "waiting" in line


def test_a_refused_connection_is_retried_then_logged_once(rig: Rig, monkeypatch) -> None:
    rig.engine.close()  # the port now refuses
    assert rig.run("working") == 0
    assert len(rig.log_lines()) == 1


def test_the_attempt_budget_is_three_attempts_after_0_5_and_15_seconds() -> None:
    helper = load_helper("_ssp_constants")
    assert tuple(helper._RETRY_DELAYS_S) == (5, 15) and helper._ATTEMPT_DEADLINE_S == 8 and helper._SOCKET_TIMEOUT_S == 5


def test_with_no_tmux_a_retry_goes_ahead(rig: Rig) -> None:
    """No TMUX variable: the helper does not look for a server (it could be a stranger's), and it retries."""
    rig.engine.script = [(503, {}, 0.0)]
    assert rig.run("working") == 0
    assert len(rig.engine.requests) == 2 and rig.log_lines() == []


# --- opt-in ------------------------------------------------------------------------------------


def test_with_the_opt_in_off_nothing_is_sent_and_nothing_is_said(rig: Rig, monkeypatch, capfd) -> None:
    monkeypatch.setattr(rig.helper, "_enabled", lambda: False)
    assert rig.run("working") == 0
    assert rig.engine.requests == [] and rig.log_lines() == [] and capfd.readouterr() == ("", "")


def test_the_opt_in_is_the_users_conexus_json_through_audience(rig: Rig, tmp_path, monkeypatch) -> None:
    helper = load_helper("_ssp_optin")  # the real _enabled
    import _audience  # noqa: PLC0415 -- the module the helper imports, from its own directory

    home = tmp_path / "optin-acct"
    (home / ".config" / "nexus").mkdir(parents=True)
    monkeypatch.setattr(_audience, "_ACCOUNT_HOME_OVERRIDE", str(home))
    assert helper._enabled() is False, "no file, no key: off"
    (home / ".config" / "nexus" / "conexus.json").write_text(json.dumps({"version": 1, "session_state_post": True}), encoding="utf-8")
    assert helper._enabled() is True
    (home / ".config" / "nexus" / "conexus.json").write_text(json.dumps({"version": 1, "session_state_post": "yes"}), encoding="utf-8")
    assert helper._enabled() is False


def test_a_reader_that_cannot_be_imported_reads_off(monkeypatch) -> None:
    helper = load_helper("_ssp_optin_import")
    monkeypatch.setitem(sys.modules, "_audience", None)  # an import of it raises ImportError
    assert helper._enabled() is False


# --- the endpoint and the credential -----------------------------------------------------------


def test_no_credential_logs_one_line_and_sends_nothing(rig: Rig, capfd) -> None:
    write_config(rig.config_dir, rig.engine.url)  # the account names the engine and holds no token for it
    assert rig.run("working") == 0
    assert rig.engine.requests == []
    (line,) = rig.log_lines()
    assert "credential" in line
    assert capfd.readouterr() == ("", "")


def _no_post_may_start(rig: Rig, monkeypatch) -> list[tuple]:
    """Fail-proof the no-request cases: a request needs ``_post_once``, so a call to it (to any URL, not only the rig
    engine) is recorded, and the opener a worker thread would use is recorded too. The helper's ``except Exception`` in the
    worker would swallow an assertion raised there, so nothing here raises."""
    reached: list[tuple] = []

    def post_once(*args, **_kw):
        reached.append(args)
        return "ok", ""

    def opener(*args, **_kw):
        reached.append(("bearer_opener", *args))
        raise OSError("recorded, not sent")

    monkeypatch.setattr(rig.helper, "_post_once", post_once)
    monkeypatch.setattr(rig.helper._ep, "bearer_opener", opener)
    return reached


def test_an_unresolvable_endpoint_exits_0_with_no_request_and_no_stderr(rig: Rig, monkeypatch, capfd) -> None:
    (rig.config_dir / "config.yml").unlink()  # the account names no engine
    reached = _no_post_may_start(rig, monkeypatch)
    assert rig.helper._resolve(rig.config_dir) is None
    assert rig.run("working") == 0
    assert reached == [], "no request is built for any URL when the endpoint does not resolve"
    assert rig.engine.requests == [] and capfd.readouterr() == ("", "")


def test_a_credential_issued_for_another_origin_is_refused_with_no_request(rig: Rig, monkeypatch, capfd) -> None:
    """The saved URL is elsewhere and holds no token of its own: the supervisor lease's token (issued for the rig engine) is
    not offered to it, and the rig engine is not asked either, since no saved URL names it."""
    write_config(rig.config_dir, "http://127.0.0.1:1")
    write_supervisor_lease(rig.config_dir, rig.engine.port)
    reached = _no_post_may_start(rig, monkeypatch)
    assert rig.helper._resolve(rig.config_dir) is None
    assert rig.run("working") == 0
    assert reached == [] and rig.engine.requests == [] and capfd.readouterr() == ("", "")


def test_a_lease_over_plain_http_off_this_machine_sends_nothing(rig: Rig, monkeypatch, capfd) -> None:
    url = "http://203.0.113.7:8080"
    write_config(rig.config_dir, url, "tok-env")
    write_lease(rig.config_dir, url, scheme="http")
    reached = _no_post_may_start(rig, monkeypatch)
    assert rig.helper._resolve(rig.config_dir) is None  # the pinned resolver refuses a bearer over cleartext off this machine
    assert rig.run("working") == 0
    assert reached == [], "a bearer must not be offered to plain http off this machine"
    assert capfd.readouterr() == ("", "")


def test_a_lease_near_expiry_is_not_presented_and_a_fresh_one_is(rig: Rig) -> None:
    """The lease is read with a 20 % margin: the helper has no retry on a 401 and nothing to read it."""
    write_lease(rig.config_dir, rig.engine.url, remaining=15.0, ttl=100.0)  # 15 s of 100 s left: under the margin
    assert rig.run("working") == 0
    assert _only(rig).auth == "Bearer tok-env"
    rig.engine.requests.clear()
    write_lease(rig.config_dir, rig.engine.url, remaining=80.0, ttl=100.0)  # 80 s of 100 s left
    assert rig.run("working") == 0
    assert _only(rig).auth == "Bearer LEASED"


def test_a_live_supervisor_lease_alone_is_the_engine(rig: Rig) -> None:
    (rig.config_dir / "config.yml").unlink()
    write_supervisor_lease(rig.config_dir, rig.engine.port, token="sup-token")
    assert rig.run("working") == 0
    assert _only(rig).auth == "Bearer sup-token"


# --- the endpoint is the account's, never the environment's (nexus-9hs8z.12, RDR-259 Decision 9) -------------------------------


def _decoys(tmp_path, monkeypatch) -> Engine:
    """Every steerable variable set to a decoy engine, and every directory they name holds a ``config.yml`` and a data-token
    lease for it: the endpoint, the token, the mint, the config directories, ``HOME`` and the proxies."""
    decoy = Engine()
    dirs = (tmp_path / "decoy-home" / ".config" / "nexus", tmp_path / "decoy-nexus-config", tmp_path / "decoy-xdg" / "nexus")
    for d in dirs:
        write_config(d, decoy.url, "decoy-config-token")
        write_lease(d, decoy.url, token="decoy-lease")
    for name, value in {
        "NX_SERVICE_URL": decoy.url, "NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(decoy.port),
        "NX_SERVICE_TOKEN": "decoy-env-token", "NX_MINT_TOKEN": "decoy-mint-token", "NX_MINT_TENANT": "decoy-tenant",
        "NX_CONFIG_DIR": str(dirs[1]), "NEXUS_CONFIG_DIR": str(dirs[1]), "XDG_CONFIG_HOME": str(tmp_path / "decoy-xdg"),
        "HOME": str(tmp_path / "decoy-home"), "USERPROFILE": str(tmp_path / "decoy-home"),
        "http_proxy": decoy.url, "https_proxy": decoy.url, "all_proxy": decoy.url,
        "HTTP_PROXY": decoy.url, "HTTPS_PROXY": decoy.url, "ALL_PROXY": decoy.url,
    }.items():
        monkeypatch.setenv(name, value)
    return decoy


def test_every_decoy_is_ignored_and_the_post_reaches_the_account_engine(rig: Rig, tmp_path, monkeypatch) -> None:
    decoy = _decoys(tmp_path, monkeypatch)
    try:
        assert rig.run("working") == 0
        assert _only(rig).auth == "Bearer tok-env"
        assert decoy.requests == [], decoy.requests
    finally:
        decoy.close()


def test_with_no_account_engine_every_decoy_is_still_ignored_and_nothing_is_posted(rig: Rig, tmp_path, monkeypatch) -> None:
    (rig.config_dir / "config.yml").unlink()  # the account names no engine; the environment names a live one
    decoy = _decoys(tmp_path, monkeypatch)
    try:
        assert rig.run("working") == 0
        assert decoy.requests == [] and rig.engine.requests == [], (decoy.requests, rig.engine.requests)
        (line,) = rig.log_lines()
        assert "nothing posted" in line and "environment" in line
    finally:
        decoy.close()


def test_the_opener_reads_the_accounts_config_directory_not_the_environments(rig: Rig, tmp_path, monkeypatch) -> None:
    """``network.https_proxy`` and ``network.ca_bundle`` come from the directory ``bearer_opener`` reads; a repository's
    ``NEXUS_CONFIG_DIR`` must not choose it."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "decoy-nexus-config"))
    seen: list[object] = []
    real = rig.helper._ep.bearer_opener

    def spy(url, config_dir=None):
        seen.append(config_dir)
        return real(url, config_dir)

    monkeypatch.setattr(rig.helper._ep, "bearer_opener", spy)
    assert rig.run("working") == 0
    assert seen == [rig.config_dir]
    assert len(rig.engine.requests) == 1


def test_an_account_with_no_home_posts_nothing(rig: Rig, monkeypatch) -> None:
    import _audience  # noqa: PLC0415

    monkeypatch.setattr(_audience, "account_home", lambda: None)
    reached = _no_post_may_start(rig, monkeypatch)
    assert rig.helper._config_dir() is None
    assert rig.run("working") == 0
    assert reached == [] and rig.engine.requests == []
    (line,) = rig.log_lines()
    assert "no home directory" in line and "nothing posted" in line


# --- the log -----------------------------------------------------------------------------------


def test_the_log_is_in_the_account_home_whatever_home_and_nexus_config_dir_say(tmp_path, monkeypatch) -> None:
    import pwd  # noqa: PLC0415 -- POSIX only; a module-level import breaks collection on Windows

    helper = load_helper("_ssp_logpath")
    for name in ("HOME", "USERPROFILE", "NEXUS_CONFIG_DIR", "XDG_CONFIG_HOME", "NX_CONFIG_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    expected = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".config", "nexus", "logs", "session_state_post.log")
    assert helper._log_path() == expected
    assert not helper._log_path().startswith(str(tmp_path))


def test_the_log_directory_is_created_and_a_line_is_appended(rig: Rig, tmp_path, monkeypatch) -> None:
    deep = tmp_path / "a" / "b" / "session_state_post.log"
    monkeypatch.setattr(rig.helper, "_log_path", lambda: str(deep))
    rig.engine.script = [(400, {}, 0.0)]
    assert rig.run("working") == 0
    assert len(deep.read_text(encoding="utf-8").splitlines()) == 1
    rig.engine.script = [(400, {}, 0.0)]
    assert rig.run("working") == 0
    assert len(deep.read_text(encoding="utf-8").splitlines()) == 2, "appended, not replaced"


def test_a_log_that_cannot_be_written_does_not_fail_the_helper(rig: Rig, tmp_path, monkeypatch, capfd) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(rig.helper, "_log_path", lambda: str(blocker / "sub" / "x.log"))
    rig.engine.script = [(400, {}, 0.0)]
    assert rig.run("working") == 0
    assert capfd.readouterr() == ("", "")


# --- the log: private, one line for a refused endpoint or credential, one line per failure -------------------------------------


def test_the_log_is_created_private(rig: Rig) -> None:
    write_config(rig.config_dir, rig.engine.url)  # no token: one line is logged
    assert rig.run("working") == 0
    assert stat.S_IMODE(rig.log.stat().st_mode) == 0o600
    assert stat.S_IMODE(rig.log.parent.stat().st_mode) == 0o700


def test_an_unresolvable_endpoint_logs_one_line_when_opted_in(rig: Rig) -> None:
    (rig.config_dir / "config.yml").unlink()
    assert rig.run("working") == 0
    (line,) = rig.log_lines()
    assert "no engine" in line and "working" in line and "wren s5" in line
    assert "within the last 20% of its life" in line, "the lease-margin cause is named"


def test_a_refused_credential_logs_one_line_when_opted_in(rig: Rig) -> None:
    url = "http://203.0.113.7:8080"
    write_config(rig.config_dir, url, "tok-env")
    write_lease(rig.config_dir, url, scheme="http")
    assert rig.run("working") == 0
    (line,) = rig.log_lines()
    assert "no engine" in line and "wren s5" in line and "203.0.113.7" not in line


def test_a_log_line_carries_no_url_userinfo_and_no_token(rig: Rig) -> None:
    write_config(rig.config_dir, "http://alice:hunter2@127.0.0.1:9", "tok-env")
    assert rig.run("working") == 0
    text = rig.log.read_text(encoding="utf-8")
    assert text.strip(), "the refusal is logged"
    for secret in ("hunter2", "alice", "tok-env"):
        assert secret not in text


def test_a_session_name_with_newlines_cannot_add_log_lines(rig: Rig) -> None:
    write_config(rig.config_dir, rig.engine.url)
    assert rig.run("working", "1700000000", "0", "%1", "3", "evil\nforged line\r\x1b[31m") == 0
    (line,) = rig.log_lines()
    assert "forged line" in line and "\x1b" not in line and "\r" not in line
