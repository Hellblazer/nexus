# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.1.9; src/nexus/codex_doctor.py
# class: U
"""What ``nx doctor`` and ``setup_status`` say about Codex: its version against the floor, the conexus hooks' trust, context7's login.

Codex runs a hook only after the user trusts its hash, and a trusted hook that changes is distrusted again (``trustStatus`` is
``untrusted``, ``modified``, ``trusted`` or ``managed`` in the ``hooks/list`` answer of ``codex app-server``;
``codex-rs/hooks/src/engine/plugin_trust.rs``), so a package that declares hooks Codex then skips looks installed and does nothing.
The login of an HTTP server is ``auth_status`` in ``codex mcp list --json``. The report only reads: nothing here trusts a hook or
logs in.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from nexus import codex_doctor as cd

FLOOR = "0.177.4"


def _hook(event: str, status: str, plugin: str = "conexus@nexus-plugins") -> dict:
    return {"key": f"{plugin}:hooks/hooks.json:{event}:0:0", "eventName": event, "trustStatus": status, "pluginId": plugin,
            "source": "plugin"}


class Fake:
    """Stands in for the Codex binary: answers by command, and records what was asked."""

    def __init__(self, version: str = "codex-cli 0.177.4", hooks: list[dict] | None = None, mcp: list[dict] | None = None,
                 errors: list[str] | None = None, listing_fails: bool = False, mcp_fails: bool = False) -> None:
        self.version, self.hooks, self.mcp = version, hooks or [], mcp or []
        self.errors, self.listing_fails, self.mcp_fails = errors or [], listing_fails, mcp_fails
        self.asked: list[tuple[str, ...]] = []

    def run(self, argv: list[str], timeout: float) -> str | None:
        self.asked.append(tuple(argv[1:]))
        if argv[1:] == ["--version"]:
            return self.version
        if argv[1:3] == ["mcp", "list"]:
            return None if self.mcp_fails else json.dumps(self.mcp)
        return None

    def listing(self, codex: Path, cwd: Path, timeout: float) -> dict | None:
        self.asked.append(("hooks/list",))
        return None if self.listing_fails else {"data": [{"cwd": str(cwd), "hooks": self.hooks, "warnings": [], "errors": self.errors}]}


def _check(fake: Fake, *, tmp_path: Path) -> list[cd.Row]:
    return cd.check(codex=tmp_path / "codex", run=fake.run, listing=fake.listing, cwd=tmp_path)


def _texts(rows: list[cd.Row], level: str | None = None) -> str:
    return "\n".join(r.text for r in rows if level is None or r.level == level)


def test_the_floor_is_the_version_the_package_was_verified_on() -> None:
    assert cd.FLOOR == (0, 177, 4)


@pytest.mark.parametrize(("text", "parsed"), [("codex-cli 0.177.4", (0, 177, 4)), ("codex 0.180.0-alpha.2\n", (0, 180, 0)),
                                              ("codex-cli 1.2.3", (1, 2, 3)), ("nonsense", None), ("", None)])
def test_a_version_is_read_from_the_cli_line(text: str, parsed: tuple | None) -> None:
    assert cd.parse_version(text) == parsed


@pytest.mark.parametrize(("version", "level"), [("codex-cli 0.177.4", "ok"), ("codex-cli 0.178.0", "ok"), ("codex-cli 0.177.3", "warn"),
                                                ("codex-cli 0.100.0", "warn"), ("garbled", "warn")])
def test_a_version_below_the_floor_warns_and_names_the_floor(tmp_path: Path, version: str, level: str) -> None:
    rows = _check(Fake(version=version), tmp_path=tmp_path)
    first = rows[0]
    assert first.level == level
    if level == "warn":
        assert FLOOR in first.text


def test_no_codex_says_nothing(tmp_path: Path) -> None:
    assert cd.check(codex=None, cwd=tmp_path) == []


def test_untrusted_and_modified_hooks_warn_with_their_events(tmp_path: Path) -> None:
    fake = Fake(hooks=[_hook("sessionStart", "trusted"), _hook("stop", "untrusted"), _hook("preCompact", "modified"),
                       _hook("sessionEnd", "untrusted"), _hook("userPromptSubmit", "managed")])
    rows = _check(fake, tmp_path=tmp_path)
    warned = _texts(rows, "warn")
    assert "2 untrusted" in warned and "stop" in warned and "sessionEnd" in warned
    assert "1 changed since trusted" in warned and "preCompact" in warned
    assert "skips" in warned, "the row says what an untrusted hook costs"


def test_all_hooks_trusted_is_one_ok_row(tmp_path: Path) -> None:
    fake = Fake(hooks=[_hook(e, "trusted") for e in ("sessionStart", "stop")])
    rows = _check(fake, tmp_path=tmp_path)
    assert "2 conexus hooks trusted" in _texts(rows, "ok") and not [r for r in rows if r.level == "warn"]


def test_other_plugins_and_other_sources_are_not_counted(tmp_path: Path) -> None:
    other = _hook("stop", "untrusted", plugin="someone@else")
    user = {"key": "k", "eventName": "stop", "trustStatus": "untrusted", "source": "user"}
    rows = _check(Fake(hooks=[other, user, _hook("stop", "trusted")]), tmp_path=tmp_path)
    assert not [r for r in rows if r.level == "warn"]


def test_no_conexus_hooks_loaded_is_reported_as_such(tmp_path: Path) -> None:
    rows = _check(Fake(hooks=[]), tmp_path=tmp_path)
    assert "no conexus hooks" in _texts(rows).lower()


def test_a_hooks_error_from_codex_is_shown(tmp_path: Path) -> None:
    rows = _check(Fake(hooks=[_hook("stop", "trusted")], errors=["bad hooks file"]), tmp_path=tmp_path)
    assert "bad hooks file" in _texts(rows, "warn")


def test_a_listing_that_fails_is_a_warning_not_a_crash(tmp_path: Path) -> None:
    rows = _check(Fake(listing_fails=True), tmp_path=tmp_path)
    assert "could not read" in _texts(rows, "warn")


def test_context7_not_logged_in_is_reported_with_the_command_and_never_run(tmp_path: Path) -> None:
    mcp = [{"name": "context7", "auth_status": "not_logged_in"}, {"name": "nexus", "auth_status": "unsupported"}]
    fake = Fake(mcp=mcp)
    rows = _check(fake, tmp_path=tmp_path)
    assert "context7" in _texts(rows, "warn") and "codex mcp login context7" in _texts(rows, "warn")
    assert not [a for a in fake.asked if "login" in a], "the report never logs in"


def test_context7_logged_in_or_absent(tmp_path: Path) -> None:
    ok = _check(Fake(mcp=[{"name": "context7", "auth_status": "o_auth"}]), tmp_path=tmp_path)
    assert "context7" in _texts(ok, "ok")
    absent = _check(Fake(mcp=[{"name": "nexus", "auth_status": "unsupported"}]), tmp_path=tmp_path)
    assert "context7" not in _texts(absent), "no sn plugin, nothing to say"


def test_the_checks_are_bounded_by_a_total_deadline(tmp_path: Path) -> None:
    assert cd.TOTAL_DEADLINE_S <= 20


def test_find_codex_prefers_the_environment_then_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "mycodex"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("NX_CODEX_BIN", str(fake))
    assert cd.find_codex() == fake
    monkeypatch.setenv("NX_CODEX_BIN", str(tmp_path / "missing"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(cd, "MAC_APP_CODEX", (tmp_path / "no-app",))
    assert cd.find_codex() is None


def test_the_rows_render_as_doctor_lines() -> None:
    text = cd.render([cd.Row("ok", "fine"), cd.Row("warn", "bad")])
    assert text.splitlines() == ["[✓] fine", "[!] bad"]


# --- the real binary ------------------------------------------------------------------------------------------------------


def _real_codex() -> Path | None:
    value = os.environ.get("NX_CODEX_BIN")
    if value and Path(value).exists():
        return Path(value)
    return cd.find_codex()


@pytest.mark.skipif(_real_codex() is None, reason="no Codex CLI")
def test_the_real_codex_answers_version_mcp_list_and_hooks_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex = _real_codex()
    assert codex is not None
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    version = cd.parse_version(cd._run([str(codex), "--version"], 15) or "")
    assert version is not None
    listing: Any = cd._hooks_listing(codex, work, 20)
    assert listing is not None and listing["data"][0]["hooks"] == [], "an empty home has no hooks"
    rows = cd.check(codex=codex, cwd=work)
    assert rows and rows[0].text.startswith("Codex ")
