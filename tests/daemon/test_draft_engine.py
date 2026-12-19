# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: emergency-client-legs-draft-assets; src/nexus/daemon/draft_engine.py
# class: A
"""The gate-only draft-engine opt-in (``NX_ENGINE_FROM_DRAFT``): behaviour of the real download seam.

The release legs of an emergency patch release install the engine from the draft release's fetched
assets. These tests run ``install_binary`` and ``_download`` for real against a local HTTP server that
stands in for the published release (its base URL is the module's one constant), with the sigstore
check injected as everywhere else in this family (the signature gate's own wiring is
``test_binary_install_verify.py``). What they pin: the drafted tag is served from the directory with the
network untouched, every other tag and the unset default go to the server as before, a missing asset is
named and never falls back to the single file, and the sha256 and signature gates still judge the
directory's bytes.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from nexus.daemon import binary_install as b
from nexus.daemon import draft_engine as de

_TAG = "engine-service-v0.1.777"
_OTHER = "engine-service-v0.1.700"
_PLATFORM = "linux-amd64"
_DRAFT_BIN = b"\x7fELF-DRAFT-engine\n" * 32
_PUBLISHED_BIN = b"\x7fELF-PUBLISHED-engine\n" * 32


def _txz(payload: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        info = tarfile.TarInfo("nexus-service")
        info.size = len(payload)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


class _OkChecker:
    def __init__(self) -> None:
        self.asset_bytes: list[bytes] = []

    def check(self, *, asset_bytes: bytes, **_kw) -> None:
        self.asset_bytes.append(asset_bytes)


class _RefusingChecker:
    def check(self, **_kw) -> None:
        raise b.BinaryVerificationError("identity mismatch")


def _write_release(directory: Path, files: dict[str, bytes], *, skip: tuple[str, ...] = ()) -> None:
    """*files* (asset name -> bytes) plus each one's .sha256 and .sigstore.json, minus *skip*."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        for fname, content in (
            (name, data),
            (f"{name}.sha256", f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()),
            (f"{name}.sigstore.json", b'{"protobuf":"bundle"}'),
        ):
            if fname not in skip:
                (directory / fname).write_bytes(content)


def _engine_files(payload: bytes) -> dict[str, bytes]:
    return {
        b.archive_asset_name(_PLATFORM): _txz(payload),
        b.pg_bundle_asset_name(_PLATFORM): b"pg-bundle-bytes",
    }


@pytest.fixture
def published(tmp_path, monkeypatch):
    """A local server standing in for the published release download host. Returns the list of paths it was asked for."""
    root = tmp_path / "published"
    _write_release(root / _TAG, _engine_files(_PUBLISHED_BIN))
    _write_release(root / _OTHER, _engine_files(_PUBLISHED_BIN))
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)
            target = root / self.path.lstrip("/")
            if not target.is_file():
                self.send_error(404)
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(b, "_RELEASE_DOWNLOAD_BASE", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(b, "_RETRY_DELAYS_S", ())
    yield seen
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def draft(tmp_path, monkeypatch):
    """A fetched draft directory for _TAG, opted in through the environment."""
    d = tmp_path / "draft"
    _write_release(d, _engine_files(_DRAFT_BIN))
    (d / de.DRAFT_MARKER).write_text(_TAG + "\n", encoding="utf-8")
    monkeypatch.setenv(de.ENGINE_FROM_DRAFT_ENV, _TAG)
    monkeypatch.setenv(de.ENGINE_DRAFT_DIR_ENV, str(d))
    monkeypatch.setattr(de, "_announced", set())
    return d


def _install(tmp_path, tag=_TAG, checker=None):
    return b.install_binary(
        tag, tmp_path / "cfg", checker=checker or _OkChecker(), download_dir=tmp_path,
        platform_tag=_PLATFORM, quiesce=contextlib.nullcontext(),
    )


def _installed_bytes(dest: Path) -> bytes:
    return dest.read_bytes()


# ── default unchanged ─────────────────────────────────────────────────────


def test_unset_the_published_release_is_what_installs(tmp_path, published, monkeypatch):
    d = tmp_path / "draft"
    _write_release(d, _engine_files(_DRAFT_BIN))
    (d / de.DRAFT_MARKER).write_text(_TAG + "\n", encoding="utf-8")
    monkeypatch.delenv(de.ENGINE_FROM_DRAFT_ENV, raising=False)
    monkeypatch.setenv(de.ENGINE_DRAFT_DIR_ENV, str(d))  # a directory alone does nothing

    dest, _prov = _install(tmp_path)

    assert _PUBLISHED_BIN in _installed_bytes(dest)
    assert any(p.endswith(b.archive_asset_name(_PLATFORM)) for p in published)


def test_another_tag_than_the_drafted_one_still_comes_from_the_published_release(tmp_path, published, draft):
    dest, _prov = _install(tmp_path, tag=_OTHER)

    assert _PUBLISHED_BIN in _installed_bytes(dest)
    assert published, "the other release was downloaded"
    assert all(p.startswith(f"/{_OTHER}/") for p in published)


# ── the opt-in ────────────────────────────────────────────────────────────


def test_the_drafted_tag_installs_from_the_directory_and_the_network_is_untouched(tmp_path, published, draft, capsys):
    checker = _OkChecker()

    dest, prov = _install(tmp_path, checker=checker)

    assert _DRAFT_BIN in _installed_bytes(dest)
    assert published == [], "no request left the machine for the drafted tag"
    assert prov["sha256"] == hashlib.sha256((draft / b.archive_asset_name(_PLATFORM)).read_bytes()).hexdigest()
    assert len(checker.asset_bytes) == 1, "the signature gate ran on the draft's bytes"
    err = capsys.readouterr().err
    assert f"ENGINE FROM DRAFT RELEASE {_TAG}" in err and "gate-only" in err
    assert err.count("ENGINE FROM DRAFT RELEASE") == 1


def test_the_pg_bundle_comes_from_the_draft_too_and_is_verified(tmp_path, published, draft):
    dest, _prov = b.install_pg_bundle(
        _TAG, tmp_path / "cfg", checker=_OkChecker(), download_dir=tmp_path, platform_tag=_PLATFORM
    )

    assert dest.read_bytes() == b"pg-bundle-bytes"
    assert published == []


def test_the_banner_is_said_once_per_process_not_per_asset(tmp_path, published, draft, capsys):
    _install(tmp_path)
    b.install_pg_bundle(_TAG, tmp_path / "cfg", checker=_OkChecker(), download_dir=tmp_path, platform_tag=_PLATFORM)

    assert capsys.readouterr().err.count("ENGINE FROM DRAFT RELEASE") == 1


# ── verification still enforced ───────────────────────────────────────────


def test_an_altered_archive_fails_the_sha256_gate(tmp_path, published, draft):
    archive = draft / b.archive_asset_name(_PLATFORM)
    archive.write_bytes(archive.read_bytes() + b"tampered")

    with pytest.raises(b.BinaryVerificationError, match="sha256 mismatch"):
        _install(tmp_path)

    assert not (tmp_path / "cfg" / "service").exists() or not any((tmp_path / "cfg" / "service").iterdir())


def test_a_refused_signature_fails_closed_on_the_drafts_bytes(tmp_path, published, draft):
    with pytest.raises(b.BinaryVerificationError, match="identity mismatch"):
        _install(tmp_path, checker=_RefusingChecker())

    assert published == []


# ── what is missing is named ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "missing",
    [
        pytest.param(b.archive_asset_name(_PLATFORM) + ".sha256", id="archive-sha256"),
        pytest.param(b.archive_asset_name(_PLATFORM), id="archive"),
        pytest.param(b.archive_asset_name(_PLATFORM) + ".sigstore.json", id="archive-signature"),
    ],
)
def test_an_asset_not_attached_yet_fails_naming_it_and_never_falls_back_to_the_single_file(
    tmp_path, published, draft, missing
):
    (draft / missing).unlink()

    with pytest.raises(de.DraftEngineError) as exc:
        _install(tmp_path)

    assert missing in str(exc.value)
    assert "fetch again once" in str(exc.value) and "--platform" in str(exc.value)
    assert not isinstance(exc.value, b.BinaryAssetAbsentError), "that type selects the pre-archive single file"
    assert published == []


def test_the_pg_bundle_missing_is_named(tmp_path, published, draft):
    name = b.pg_bundle_asset_name(_PLATFORM)
    (draft / name).unlink()

    with pytest.raises(de.DraftEngineError, match=name):
        b.install_pg_bundle(_TAG, tmp_path / "cfg", checker=_OkChecker(), download_dir=tmp_path, platform_tag=_PLATFORM)


def test_a_directory_fetched_for_another_release_is_refused(tmp_path, published, draft):
    (draft / de.DRAFT_MARKER).write_text(_OTHER + "\n", encoding="utf-8")

    with pytest.raises(de.DraftEngineError, match="not a fetched copy"):
        _install(tmp_path)


def test_the_opt_in_without_a_directory_is_refused(tmp_path, published, draft, monkeypatch):
    monkeypatch.delenv(de.ENGINE_DRAFT_DIR_ENV)

    with pytest.raises(de.DraftEngineError, match=de.ENGINE_DRAFT_DIR_ENV):
        _install(tmp_path)

    assert published == []


@pytest.mark.parametrize("platform_tag", ["linux-amd64", "linux-arm64", "mac-arm64", "windows-x64"])
def test_the_required_assets_are_the_engine_archive_and_the_pg_bundle_with_their_sidecars(platform_tag):
    names = de.required_assets(platform_tag)

    assert len(names) == 6 and len(set(names)) == 6
    assert b.archive_asset_name(platform_tag) in names and b.pg_bundle_asset_name(platform_tag) in names
    for base in (b.archive_asset_name(platform_tag), b.pg_bundle_asset_name(platform_tag)):
        assert {f"{base}.sha256", f"{base}.sigstore.json"} <= set(names)


# ── gate-only: nothing an end user runs reads it ──────────────────────────


@pytest.mark.lint
def test_only_the_draft_module_reads_the_opt_in_variables_in_the_product():
    src = Path(de.__file__).resolve().parents[1]
    readers = sorted(
        str(p.relative_to(src))
        for p in src.rglob("*.py")
        if any(name in p.read_text(encoding="utf-8", errors="replace") for name in ("NX_ENGINE_FROM_DRAFT", "NX_ENGINE_DRAFT_DIR"))
    )
    assert readers == ["daemon/draft_engine.py"], readers
