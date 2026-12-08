# SPDX-License-Identifier: AGPL-3.0-or-later
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from click.testing import CliRunner

from nexus.cli import main


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("CHROMA_API_KEY", "VOYAGE_API_KEY", "MXBAI_API_KEY",
                "CHROMA_TENANT", "CHROMA_DATABASE",
                "NX_SERVICE_URL", "NX_SERVICE_TOKEN", "NX_MINT_TOKEN", "NX_MINT_TENANT"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def _config_path(fake_home: Path) -> Path:
    return fake_home / ".config" / "nexus" / "config.yml"


def _read_config(fake_home: Path) -> dict:
    return yaml.safe_load(_config_path(fake_home).read_text())


def _write_config(fake_home: Path, data: dict) -> None:
    p = _config_path(fake_home)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.dump(data))


# ── nx config set ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("args,section,key,expected", [
    (["voyage_api_key=abc123"], "credentials", "voyage_api_key", "abc123"),
    (["voyage_api_key", "vk-space"], "credentials", "voyage_api_key", "vk-space"),
    (["pdf.extractor=mineru"], "pdf", "extractor", "mineru"),
    (["pdf.extractor", "mineru"], "pdf", "extractor", "mineru"),
])
def test_config_set_writes(runner, fake_home, args, section, key, expected) -> None:
    result = runner.invoke(main, ["config", "set", *args])
    assert result.exit_code == 0, result.output
    assert _read_config(fake_home)[section][key] == expected


def test_config_set_service_url_and_token_persist(runner, fake_home, monkeypatch) -> None:
    """RDR-166 nexus-v3p0x: the managed-onboarding ergonomics — `nx config set
    service_url/service_token` persist to config.yml and resolve back (with no
    env), so a greenfield managed user reaches a usable endpoint."""
    for k in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert runner.invoke(
        main, ["config", "set", "service_url=https://api.conexus-nexus.com"]
    ).exit_code == 0
    assert runner.invoke(
        main, ["config", "set", "service_token", "tok-abc"]
    ).exit_code == 0
    cfg = _read_config(fake_home)["credentials"]
    assert cfg["service_url"] == "https://api.conexus-nexus.com"
    assert cfg["service_token"] == "tok-abc"
    # get_credential resolves them from config.yml (no env).
    from nexus.config import get_credential
    assert get_credential("service_url") == "https://api.conexus-nexus.com"
    assert get_credential("service_token") == "tok-abc"


def test_config_set_creates_dir(runner, fake_home) -> None:
    assert not _config_path(fake_home).parent.exists()
    runner.invoke(main, ["config", "set", "voyage_api_key=vk-test"])
    assert _config_path(fake_home).parent.exists()


def test_config_set_preserves_existing(runner, fake_home) -> None:
    _write_config(fake_home, {"server": {"port": 9999}})
    runner.invoke(main, ["config", "set", "voyage_api_key=x"])
    data = _read_config(fake_home)
    assert data["server"]["port"] == 9999
    assert data["credentials"]["voyage_api_key"] == "x"


def test_config_set_updates_existing(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "voyage_api_key=first"])
    runner.invoke(main, ["config", "set", "voyage_api_key=second"])
    assert _read_config(fake_home)["credentials"]["voyage_api_key"] == "second"


def test_config_set_dotted_preserves_existing(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "voyage_api_key=abc"])
    runner.invoke(main, ["config", "set", "pdf.extractor=pymupdf"])
    data = _read_config(fake_home)
    assert data["credentials"]["voyage_api_key"] == "abc"
    assert data["pdf"]["extractor"] == "pymupdf"


def test_config_set_dotted_overwrites(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "pdf.extractor=mineru"])
    runner.invoke(main, ["config", "set", "pdf.extractor=auto"])
    assert _read_config(fake_home)["pdf"]["extractor"] == "auto"


# ── get_pdf_extractor ───────────────────────────────────────────────────────


@pytest.mark.parametrize("config_data,repo_root,expected", [
    (None, None, "mineru"),
    ({"pdf": {"extractor": "mineru"}}, None, "mineru"),
    ({"pdf": {"extractor": "pymupdf"}}, None, "pymupdf"),
    ({"pdf": {"extractor": "bogus"}}, None, "mineru"),
])
def test_get_pdf_extractor(fake_home, config_data, repo_root, expected) -> None:
    from nexus.config import get_pdf_extractor
    if config_data:
        _write_config(fake_home, config_data)
    assert get_pdf_extractor() == expected


def test_get_pdf_extractor_repo_overrides_global(fake_home, tmp_path) -> None:
    from nexus.config import get_pdf_extractor
    _write_config(fake_home, {"pdf": {"extractor": "auto"}})
    (tmp_path / ".nexus.yml").write_text(yaml.dump({"pdf": {"extractor": "mineru"}}))
    assert get_pdf_extractor(repo_root=tmp_path) == "mineru"


# ── CLI --extractor reads config default ────────────────────────────────────


@pytest.mark.parametrize("extra_args,expected_extractor", [
    ([], "pymupdf"),
    (["--extractor", "mineru"], "mineru"),
])
def test_index_pdf_extractor(runner, fake_home, extra_args, expected_extractor) -> None:
    _write_config(fake_home, {"pdf": {"extractor": "pymupdf"}})
    pdf = fake_home / "test.pdf"
    pdf.write_bytes(b"dummy")
    with patch("nexus.doc_indexer.index_pdf",
               return_value={"chunks": 1, "pages": [], "title": "", "author": ""}) as mock_index:
        result = runner.invoke(main, ["index", "pdf", str(pdf), *extra_args])
    assert result.exit_code == 0, result.output
    _, kwargs = mock_index.call_args
    assert kwargs["extractor"] == expected_extractor


# ── nx config get ───────────────────────────────────────────────────────────


def test_config_get_returns_value(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "voyage_api_key=vk-123"])
    result = runner.invoke(main, ["config", "get", "--show", "voyage_api_key"])
    assert result.exit_code == 0, result.output
    assert "vk-123" in result.output


def test_config_get_masks_by_default(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "voyage_api_key=secret-voyage-key-xyz"])
    result = runner.invoke(main, ["config", "get", "voyage_api_key"])
    assert result.exit_code == 0
    assert "secret-voyage-key-xyz" not in result.output
    assert "***" in result.output


def test_config_get_prefers_env_var(runner, fake_home, monkeypatch) -> None:
    runner.invoke(main, ["config", "set", "voyage_api_key=file-val"])
    monkeypatch.setenv("VOYAGE_API_KEY", "env-val")
    result = runner.invoke(main, ["config", "get", "--show", "voyage_api_key"])
    assert "env-val" in result.output


@pytest.mark.parametrize("key", ["voyage_api_key", "pdf.nonexistent_key", "ghost.setting"])
def test_config_get_missing_reports_not_set(runner, fake_home, key) -> None:
    result = runner.invoke(main, ["config", "get", key])
    assert result.exit_code == 0
    assert "not set" in result.output.lower()


def test_config_get_dotted_key_returns_value(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "pdf.mineru_server_url=http://10.0.0.1:9000"])
    result = runner.invoke(main, ["config", "get", "pdf.mineru_server_url"])
    assert result.exit_code == 0, result.output
    assert "http://10.0.0.1:9000" in result.output


def test_config_get_dotted_key_returns_default(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "get", "pdf.mineru_server_url"])
    assert result.exit_code == 0
    assert "127.0.0.1" in result.output


def test_config_get_dotted_show_not_masked(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "pdf.extractor=pymupdf"])
    result = runner.invoke(main, ["config", "get", "--show", "pdf.extractor"])
    assert result.exit_code == 0
    assert "pymupdf" in result.output


def test_config_get_mint_tenant_not_masked_without_show(runner, fake_home) -> None:
    """nexus-ssqk9: mint_tenant is a plain tenant slug, not a secret -- it
    must display unmasked even WITHOUT --show, unlike every other
    top-level credential (test_config_get_masks_by_default's contrast)."""
    runner.invoke(main, ["config", "set", "mint_tenant=nexus"])
    result = runner.invoke(main, ["config", "get", "mint_tenant"])
    assert result.exit_code == 0, result.output
    assert "nexus" in result.output
    assert "***" not in result.output


# ── nx config list ──────────────────────────────────────────────────────────


def test_config_list_masks_values(runner, fake_home) -> None:
    runner.invoke(main, ["config", "set", "voyage_api_key=super-secret"])
    result = runner.invoke(main, ["config", "list"])
    assert result.exit_code == 0
    assert "super-secret" not in result.output
    assert "voyage_api_key" in result.output


def test_config_list_shows_credential_names(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "list"])
    assert result.exit_code == 0
    # RDR-155 P4b: the chroma_* credential rows died with the migration
    # machinery; voyage is the surviving registered credential.
    assert "chroma_api_key" not in result.output
    assert "voyage_api_key" in result.output


def test_config_list_shows_non_secret_settings(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "list"])
    assert result.exit_code == 0
    assert "indexing" in result.output.lower()


def test_config_list_shows_mint_tenant_unmasked(runner, fake_home) -> None:
    """nexus-ssqk9: mint_tenant rides the CREDENTIALS (env-wins) machinery
    like service_url, but is not itself a secret -- `nx config list` must
    not mask it the way it masks voyage_api_key (test_config_list_masks_values)."""
    runner.invoke(main, ["config", "set", "mint_tenant=nexus"])
    result = runner.invoke(main, ["config", "list"])
    assert result.exit_code == 0
    assert "mint_tenant" in result.output
    assert "nexus" in result.output
    for line in result.output.splitlines():
        if "mint_tenant" in line:
            assert "***" not in line


# ── nx config init ──────────────────────────────────────────────────────────


def test_config_init_writes_service_credentials(runner, fake_home) -> None:
    # 6.0 managed onboarding: the wizard collects the service endpoint + token
    # (RDR-166), not Chroma credentials.
    result = runner.invoke(main, ["config", "init"], input="https://svc.example.com\nbearer-tok\nstatic\n")
    assert result.exit_code == 0, result.output
    creds = _read_config(fake_home).get("credentials", {})
    assert creds.get("service_url") == "https://svc.example.com"
    assert creds.get("service_token") == "bearer-tok"
    assert "mint_token" not in creds and "mint_tenant" not in creds


def test_config_init_does_not_provision_chroma(runner, fake_home) -> None:
    # 6.0: Chroma is retired from serving. A fresh wizard must NOT provision a
    # ChromaDB Cloud database (the pre-6.0 foot-gun) nor mention it as setup.
    # Assert on output rather than a mock: config_init no longer imports the
    # provisioning helpers, so a patch on them would pass vacuously. The output
    # guards are real tripwires — they fail if provisioning is reintroduced.
    result = runner.invoke(main, ["config", "init"], input="https://svc.example.com\nbearer-tok\nstatic\n")
    assert result.exit_code == 0, result.output
    assert "chromadb" not in result.output.lower()
    assert "provision" not in result.output.lower()
    assert "trychroma.com" not in result.output.lower()


def test_config_init_shows_service_endpoint_hint(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "init"], input="\n\n")
    output = result.output.lower()
    assert "service" in output
    # No stale Chroma/Voyage signup pointers in the managed wizard.
    assert "trychroma.com" not in output


def test_config_init_saves_a_mint_credential_with_its_tenant_and_no_service_token(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "init"], input="https://svc.example.com\nmint-tok\nmint\nacme\n")
    assert result.exit_code == 0, result.output
    creds = _read_config(fake_home).get("credentials", {})
    assert creds == {"service_url": "https://svc.example.com", "mint_token": "mint-tok", "mint_tenant": "acme"}


def test_config_init_hides_the_token_as_it_is_typed(runner, fake_home) -> None:
    """The record's secret-lifecycle line says the terminal prompt has echo off; a visible prompt would echo it here."""
    for kind, extra in (("static", ""), ("mint", "acme\n")):
        result = runner.invoke(main, ["config", "init"], input=f"https://svc.example.com\ntyped-secret-{kind}\n{kind}\n{extra}")
        assert result.exit_code == 0, result.output
        assert f"typed-secret-{kind}" not in result.output
        # ...and the visible answers do echo, so the check above is not blind.
        # (a token match, not a substring test, which CodeQL reads as URL sanitizing)
        assert result.output.split().count("https://svc.example.com") >= 1, result.output


def test_config_init_replaces_the_other_kind_so_the_config_never_holds_both(runner, fake_home) -> None:
    _write_config(fake_home, {"credentials": {"service_url": "https://svc.example.com", "service_token": "old-static"}})
    result = runner.invoke(main, ["config", "init"], input="\nmint-tok\nmint\nacme\n")
    assert result.exit_code == 0, result.output
    creds = _read_config(fake_home)["credentials"]
    assert creds == {"service_url": "https://svc.example.com", "mint_token": "mint-tok", "mint_tenant": "acme"}
    assert "service_token" in result.output, "the wizard says it removed the other kind"
    assert "old-static" not in result.output
    result = runner.invoke(main, ["config", "init"], input="\nnew-static\nstatic\n")
    assert result.exit_code == 0, result.output
    assert _read_config(fake_home)["credentials"] == {"service_url": "https://svc.example.com", "service_token": "new-static"}


def test_config_init_keeps_what_is_saved_when_the_token_is_left_blank_and_asks_no_kind(runner, fake_home) -> None:
    _write_config(fake_home, {"credentials": {"service_url": "https://svc.example.com", "mint_token": "keep-me", "mint_tenant": "acme"}})
    result = runner.invoke(main, ["config", "init"], input="\n\n")
    assert result.exit_code == 0, result.output
    assert _read_config(fake_home)["credentials"] == {"service_url": "https://svc.example.com", "mint_token": "keep-me", "mint_tenant": "acme"}
    assert "keep-me" not in result.output and "mint or static" not in result.output.lower()


def test_config_init_refuses_a_tenant_with_whitespace_or_a_leading_dash_and_asks_again(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "init"], input="https://svc.example.com\nmint-tok\nmint\n-x\na b\nacme\n")
    assert result.exit_code == 0, result.output
    assert _read_config(fake_home)["credentials"]["mint_tenant"] == "acme"


def test_config_init_skips_a_token_the_environment_already_holds(runner, fake_home, monkeypatch) -> None:
    monkeypatch.delenv("NX_MINT_TOKEN", raising=False)
    monkeypatch.delenv("NX_MINT_TENANT", raising=False)
    monkeypatch.setenv("NX_SERVICE_TOKEN", _SECRET)
    result = runner.invoke(main, ["config", "init"], input="https://svc.example.com\n")
    assert result.exit_code == 0, result.output
    assert "NX_SERVICE_TOKEN" in result.output and _SECRET not in result.output
    creds = _read_config(fake_home)["credentials"]
    assert creds == {"service_url": "https://svc.example.com"}, "the environment wins; nothing about the token is saved"


def test_config_init_asks_the_tenant_of_a_mint_token_the_environment_holds(runner, fake_home, monkeypatch) -> None:
    """A mint credential needs its tenant even when the token comes from NX_MINT_TOKEN."""
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("NX_MINT_TENANT", raising=False)
    monkeypatch.setenv("NX_MINT_TOKEN", _SECRET)
    result = runner.invoke(main, ["config", "init"], input="https://svc.example.com\nacme\n")
    assert result.exit_code == 0, result.output
    assert "NX_MINT_TOKEN" in result.output and _SECRET not in result.output
    assert _read_config(fake_home)["credentials"] == {"service_url": "https://svc.example.com", "mint_tenant": "acme"}
    monkeypatch.setenv("NX_MINT_TENANT", "from-env")
    result = runner.invoke(main, ["config", "init"], input="\n")
    assert result.exit_code == 0, result.output
    assert "tenant this mint credential" not in result.output.lower(), "a tenant in the environment is not asked"


def test_config_unset_removes_a_saved_credential_and_is_quiet_when_absent(runner, fake_home, monkeypatch) -> None:
    monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
    _write_config(fake_home, {"credentials": {"service_url": "https://svc.example.com", "service_token": "old-static"}})
    result = runner.invoke(main, ["config", "unset", "service_token"])
    assert result.exit_code == 0, result.output
    assert "Removed service_token" in result.output and "old-static" not in result.output
    assert _read_config(fake_home)["credentials"] == {"service_url": "https://svc.example.com"}
    result = runner.invoke(main, ["config", "unset", "service-token"])
    assert result.exit_code == 0 and "nothing to remove" in result.output


def test_config_unset_refuses_an_unknown_key_and_names_an_environment_override(runner, fake_home, monkeypatch) -> None:
    result = runner.invoke(main, ["config", "unset", "no_such_key"])
    assert result.exit_code == 2 and "Unknown credential" in result.output
    monkeypatch.setenv("NX_MINT_TOKEN", _SECRET)
    _write_config(fake_home, {"credentials": {"mint_token": "saved"}})
    result = runner.invoke(main, ["config", "unset", "mint_token"])
    assert result.exit_code == 0 and "NX_MINT_TOKEN" in result.output and _SECRET not in result.output


def test_config_init_skips_keys_already_in_env(runner, fake_home, monkeypatch) -> None:
    monkeypatch.setenv("NX_SERVICE_URL", "https://env.example.com")
    result = runner.invoke(main, ["config", "init"], input="\n\n")
    assert "already set" in result.output.lower() or "environment" in result.output.lower()


def test_config_init_names_an_env_credential_without_any_of_its_characters(
    runner, fake_home, monkeypatch,
) -> None:
    monkeypatch.setenv("NX_SERVICE_TOKEN", _SECRET)
    result = runner.invoke(main, ["config", "init"], input="\n\n")
    assert "NX_SERVICE_TOKEN" in result.output
    assert _SECRET[:4] not in result.output and _SECRET[-4:] not in result.output


def test_config_set_from_file_off_posix_reads_and_says_it_did_not_check(
    runner, fake_home, tmp_path, monkeypatch,
) -> None:
    import nexus.commands.config_cmd as config_cmd

    secret_file = tmp_path / "voyage.key"
    secret_file.write_text(_SECRET)
    secret_file.chmod(0o644)
    monkeypatch.setattr(config_cmd, "_POSIX_MODES", False)
    result = runner.invoke(main, ["config", "set", "voyage_api_key", "--from-file", str(secret_file)])
    assert result.exit_code == 0, result.output
    assert "not checked" in result.stderr
    assert _read_config(fake_home)["credentials"]["voyage_api_key"] == _SECRET


# ── get_credential() fallback ───────────────────────────────────────────────


def test_get_credential_env_takes_precedence(fake_home, monkeypatch) -> None:
    from nexus.config import get_credential
    _write_config(fake_home, {"credentials": {"chroma_api_key": "file-val"}})
    monkeypatch.setenv("CHROMA_API_KEY", "env-val")
    assert get_credential("chroma_api_key") == "env-val"


def test_get_credential_falls_back_to_file(fake_home) -> None:
    from nexus.config import get_credential
    _write_config(fake_home, {"credentials": {"voyage_api_key": "vk-file"}})
    assert get_credential("voyage_api_key") == "vk-file"


def test_get_credential_returns_empty_when_unset(fake_home) -> None:
    from nexus.config import get_credential
    assert get_credential("chroma_api_key") == ""


# ── nx config set restart hint (RDR-204 P3.4, nexus-ft04v.25) ───────────────
#
# The GH #1461 switch recipe is ``nx config set local.embed_model ...``,
# ``nx config set voyage_api_key ...``, then a service restart, and the
# restart IS the profile write: the engine is the only writer of
# ``nexus.embedding_profile`` and reads the model and key only at spawn.
# Until the restart the engine's profile and the client's intent differ
# invisibly, so ``nx config set`` prints a one-line hint for exactly those
# two keys and no other. The hint and docs/cli-reference.md "Local mode with
# Voyage" must say the same thing;
# ``test_the_restart_command_nx_config_set_prints_is_the_one_the_docs_give`` pins that.

from nexus.commands.config_cmd import (  # noqa: E402
    RESTART_HINT_KEYS,
    SERVICE_RESTART_COMMAND,
    SERVICE_RESTART_HINT,
)

_CLI_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "cli-reference.md"


def _set(runner: CliRunner, *args: str) -> str:
    result = runner.invoke(main, ["config", "set", *args])
    assert result.exit_code == 0, result.output
    return result.output


def test_restart_hint_keys_are_exactly_the_two_profile_inputs() -> None:
    assert RESTART_HINT_KEYS == frozenset({"local.embed_model", "voyage_api_key"})


def test_restart_hint_names_the_restart_and_the_command() -> None:
    assert "restart" in SERVICE_RESTART_HINT.lower()
    assert SERVICE_RESTART_COMMAND in SERVICE_RESTART_HINT
    assert "\n" not in SERVICE_RESTART_HINT, "one line"


def test_set_local_embed_model_prints_the_restart_hint(runner, fake_home) -> None:
    out = _set(runner, "local.embed_model", "voyage-3")
    assert "Set local.embed_model" in out
    assert SERVICE_RESTART_HINT in out


def test_set_local_embed_model_key_equals_value_form_prints_the_restart_hint(runner, fake_home) -> None:
    assert SERVICE_RESTART_HINT in _set(runner, "local.embed_model=voyage-3")


def test_set_voyage_api_key_prints_the_restart_hint(runner, fake_home) -> None:
    out = _set(runner, "voyage_api_key", "pa-test-key")
    assert "Set voyage_api_key" in out
    assert SERVICE_RESTART_HINT in out


@pytest.mark.parametrize(
    ("key", "value"),
    [("pdf.extractor", "mineru"), ("service_url", "https://example.invalid"), ("search.hnsw_ef", "128")],
)
def test_other_keys_print_no_restart_hint(runner, fake_home, key: str, value: str) -> None:
    out = _set(runner, key, value)
    assert f"Set {key}" in out
    assert "restart" not in out.lower()


def test_the_restart_command_nx_config_set_prints_is_the_one_the_docs_give(runner, fake_home) -> None:
    """The user follows what the CLI prints. Run ``nx config set`` for a profile key, take the restart command off
    the hint it printed (the text after the hint's last colon), and require docs/cli-reference.md 'Local mode with
    Voyage' to carry that same command."""
    out = _set(runner, "local.embed_model", "voyage-3")
    hint_line = out.splitlines()[1]  # the line after "Set <key>  ->  <path>"
    printed_command = hint_line.rsplit(": ", 1)[1].strip()
    assert printed_command, hint_line
    text = _CLI_REFERENCE.read_text()
    start = text.index("**Local mode with Voyage")
    section = text[start : text.index("**What happens to a corpus", start)]
    assert printed_command in section, f"the CLI prints {printed_command!r} but the docs section does not carry it"


# ── nexus-6fvwo: credentials never on argv, never partially printed ─────────
#
# Relayed from conexus-fbbj. `nx config list` printed the first and last four
# characters of every secret, and a caller that hand-redacted that output
# leaked 8 characters of a live credential when its sed missed the aligned
# column (2026-08-25, rotated as conexus-g8a6). `nx config set KEY VALUE`
# put the value on argv, where any same-user process can read it with ps.

_SECRET = "sk-live-0123456789abcdefghijklmnopqrstuvwxyz"


def test_config_list_keys_only_prints_no_value_characters(runner, fake_home) -> None:
    _write_config(fake_home, {
        "credentials": {"voyage_api_key": _SECRET},
        "pdf": {"extractor": "mineru-settings-value"},
    })
    result = runner.invoke(main, ["config", "list", "--keys-only"])
    assert result.exit_code == 0, result.output
    # Not even the masked fragments the default listing shows.
    for fragment in (_SECRET, _SECRET[:4], _SECRET[-4:], "mineru-settings-value"):
        assert fragment not in result.output
    assert "voyage_api_key" in result.output
    assert "pdf.extractor" in result.output
    voyage_line = next(line for line in result.output.splitlines() if "voyage_api_key" in line)
    assert "set" in voyage_line and "config.yml" in voyage_line


def test_config_list_keys_only_reports_unset_and_env_sources(runner, fake_home, monkeypatch) -> None:
    monkeypatch.setenv("VOYAGE_API_KEY", _SECRET)
    result = runner.invoke(main, ["config", "list", "--keys-only"])
    assert result.exit_code == 0, result.output
    assert _SECRET[:4] not in result.output
    voyage_line = next(line for line in result.output.splitlines() if "voyage_api_key" in line)
    assert "env:VOYAGE_API_KEY" in voyage_line
    assert any("not set" in line for line in result.output.splitlines() if "service_token" in line)


def test_config_set_stdin_reads_the_value_off_argv(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "set", "voyage_api_key", "--stdin"], input=_SECRET + "\n")
    assert result.exit_code == 0, result.output
    assert _read_config(fake_home)["credentials"]["voyage_api_key"] == _SECRET
    assert _SECRET not in result.output


def test_config_set_from_file_reads_a_private_file(runner, fake_home, tmp_path) -> None:
    secret_file = tmp_path / "voyage.key"
    secret_file.write_text(_SECRET + "\n")
    secret_file.chmod(0o600)
    result = runner.invoke(main, ["config", "set", "voyage_api_key", "--from-file", str(secret_file)])
    assert result.exit_code == 0, result.output
    assert _read_config(fake_home)["credentials"]["voyage_api_key"] == _SECRET


@pytest.mark.skipif(
    os.name != "posix",
    reason="the mode-bit refusal is POSIX only: Windows has no group/other mode bits (os.chmod sets only the "
    "read-only flag) and --from-file does not inspect ACLs; the Windows path, which reads and says it did not "
    "check, is test_config_set_from_file_off_posix_reads_and_says_it_did_not_check",
)
def test_config_set_from_file_refuses_a_group_or_world_readable_file(runner, fake_home, tmp_path) -> None:
    secret_file = tmp_path / "voyage.key"
    secret_file.write_text(_SECRET)
    secret_file.chmod(0o640)
    result = runner.invoke(main, ["config", "set", "voyage_api_key", "--from-file", str(secret_file)])
    assert result.exit_code != 0
    assert "0600" in result.output or "chmod" in result.output
    assert not _config_path(fake_home).exists()


@pytest.mark.parametrize(
    "args",
    [
        ["voyage_api_key", "inline", "--stdin"],
        ["voyage_api_key=inline", "--stdin"],
        ["voyage_api_key", "--stdin", "--from-file", "{FILE}"],
    ],
    ids=["value-and-stdin", "key-equals-and-stdin", "stdin-and-file"],
)
def test_config_set_refuses_two_value_sources(runner, fake_home, tmp_path, args) -> None:
    # A real file, not /dev/null: click's exists/dir_okay check runs before the refusal,
    # and Windows has no /dev/null.
    value_file = tmp_path / "value.txt"
    value_file.write_text("x\n")
    args = [str(value_file) if a == "{FILE}" else a for a in args]
    result = runner.invoke(main, ["config", "set", *args], input="x\n")
    assert result.exit_code != 0
    assert "Give the value one way" in result.output  # our refusal, not an unknown option
    assert not _config_path(fake_home).exists()


def test_config_set_stdin_refuses_an_empty_value(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "set", "voyage_api_key", "--stdin"], input="\n")
    assert result.exit_code != 0
    assert not _config_path(fake_home).exists()


def test_config_set_secret_on_argv_points_at_stdin(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "set", "voyage_api_key", _SECRET])
    assert result.exit_code == 0, result.output
    # On stderr, so a caller capturing stdout gets only the "Set ..." line.
    assert "--stdin" in result.stderr
    assert "--stdin" not in result.stdout
    assert _SECRET not in result.stderr


def test_config_set_inline_empty_value_clears_without_a_hint(runner, fake_home) -> None:
    # KEY= is the existing way to blank a credential; nothing secret was
    # typed, so there is nothing to warn about.
    result = runner.invoke(main, ["config", "set", "voyage_api_key="])
    assert result.exit_code == 0, result.output
    assert "--stdin" not in result.output


def test_config_set_non_secret_on_argv_gets_no_hint(runner, fake_home) -> None:
    result = runner.invoke(main, ["config", "set", "pdf.extractor", "mineru"])
    assert result.exit_code == 0, result.output
    assert "--stdin" not in result.output


# ── the re-embed hint (RDR-210 Phase 6 Step 3, nexus-cnxjk) ──────────────────
#
# When a change to one of the two profile inputs flips ``local_embed_profile()``'s answer, ``nx config set``
# and ``nx config unset`` print a second line naming ``nx collection re-embed --all``. A change that leaves
# the answer alone prints nothing: no collection became stale. Model tokens are inert; only the prefix counts.

from nexus.reembed_job import REEMBED_HINT  # noqa: E402


def _unset(runner: CliRunner, key: str) -> str:
    result = runner.invoke(main, ["config", "unset", key])
    assert result.exit_code == 0, result.output
    return result.output


def test_reembed_hint_is_one_line_naming_the_verb() -> None:
    assert "nx collection re-embed --all" in REEMBED_HINT
    assert "\n" not in REEMBED_HINT


def test_set_choice_from_bge_to_a_voyage_model_prints_the_reembed_hint(runner, fake_home) -> None:
    out = _set(runner, "local.embed_model", "voyage-model-a")
    assert SERVICE_RESTART_HINT in out
    assert REEMBED_HINT in out
    assert out.index(SERVICE_RESTART_HINT) < out.index(REEMBED_HINT), "the second line follows the restart line"


def test_set_choice_from_voyage_to_bge_prints_the_reembed_hint(runner, fake_home) -> None:
    _write_config(fake_home, {"local": {"embed_model": "voyage-model-a"}})
    assert REEMBED_HINT in _set(runner, "local.embed_model", "bge-base-en-v15-768")


def test_set_choice_that_leaves_the_profile_alone_prints_no_reembed_hint(runner, fake_home) -> None:
    _write_config(fake_home, {"local": {"embed_model": "voyage-model-a"}})
    out = _set(runner, "local.embed_model", "voyage-model-b")
    assert SERVICE_RESTART_HINT in out
    assert REEMBED_HINT not in out


def test_set_choice_bge_when_already_bge_prints_no_reembed_hint(runner, fake_home) -> None:
    out = _set(runner, "local.embed_model", "bge-base-en-v15-768")
    assert SERVICE_RESTART_HINT in out
    assert REEMBED_HINT not in out


def test_set_voyage_key_with_no_choice_recorded_flips_the_profile_and_prints_the_hint(runner, fake_home) -> None:
    assert REEMBED_HINT in _set(runner, "voyage_api_key", "pa-test-key")


def test_set_voyage_key_beside_a_recorded_bge_choice_prints_no_reembed_hint(runner, fake_home) -> None:
    _write_config(fake_home, {"local": {"embed_model": "bge-base-en-v15-768"}})
    out = _set(runner, "voyage_api_key", "pa-test-key")
    assert SERVICE_RESTART_HINT in out
    assert REEMBED_HINT not in out


def test_unset_voyage_key_with_no_choice_recorded_prints_the_hint(runner, fake_home) -> None:
    _write_config(fake_home, {"credentials": {"voyage_api_key": "pa-test-key"}})
    out = _unset(runner, "voyage_api_key")
    assert SERVICE_RESTART_HINT in out
    assert REEMBED_HINT in out


def test_unset_voyage_key_with_a_choice_recorded_prints_no_reembed_hint(runner, fake_home) -> None:
    _write_config(fake_home, {
        "local": {"embed_model": "voyage-model-a"}, "credentials": {"voyage_api_key": "pa-test-key"},
    })
    out = _unset(runner, "voyage_api_key")
    assert SERVICE_RESTART_HINT in out
    assert REEMBED_HINT not in out


def test_unset_of_a_key_that_was_not_saved_prints_no_hint(runner, fake_home) -> None:
    out = _unset(runner, "voyage_api_key")
    assert REEMBED_HINT not in out and SERVICE_RESTART_HINT not in out
