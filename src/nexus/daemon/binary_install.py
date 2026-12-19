# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-161 P1: acquire + verify the signed native ``nexus-service`` binary.

``nx daemon service install-binary TAG`` downloads the per-platform native
binary published by the ``engine-service-release.yml`` workflow, verifies it,
and places it at the well-known location the supervisor execs.

Two independent gates, both fail-closed (RF-161-1, fail-closed matrix in T2
``nexus_rdr/161-research``):

1. **sha256** — the asset's digest must equal the published ``<asset>.sha256``
   sidecar. Catches a corrupt or truncated download before anything else.
2. **signature** — the published ``<asset>.sigstore.json`` (new protobuf
   bundle, emitted by the publisher half nexus-ltjws) is verified with
   sigstore-python, with the OIDC issuer pinned exactly to GitHub Actions and
   the signing-certificate identity matched against the RF-161-1 regexp.

Verification NEVER silently skips. A missing bundle, a bad signature, an
identity that does not match the pin, an unreachable transparency log, or an
absent ``sigstore`` package all raise :class:`BinaryVerificationError` and the
binary is not installed (feedback_no_silent_fallbacks_for_correctness).

This module deliberately consumes NO cosign binary (~130MB/platform); the new
protobuf bundle is verifiable offline by the pure-Python ``sigstore`` package.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import lzma
import os
import re
import shutil
import ssl
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import structlog

from nexus._winsec import grant_user_tree_access
from nexus.daemon.binary_lifecycle import (
    WINDOWS_ENGINE_EXE,  # noqa: F401 - part of this module's asset contract, read by the Windows release leg's tests
    WINDOWS_OPTIONAL_RUNTIME_DLLS,
    WINDOWS_RUNTIME_DLLS,
    well_known_binary_path,
)
from nexus.daemon.replace_guard import place_set_with_rollback, replace_with_retry
from nexus.db.pg_bundle import current_platform_tag
from nexus.engine_version import REQUIRED_ENGINE_VERSION

_log = structlog.get_logger(__name__)

__all__ = [
    "BinaryAssetAbsentError",
    "BinaryDownloadError",
    "BinaryVerificationError",
    "CERT_IDENTITY_REGEXP",
    "CERT_OIDC_ISSUER",
    "TAG_NAMESPACE_PREFIX",
    "archive_asset_name",
    "asset_name",
    "binary_sidecar_path",
    "compute_sha256",
    "identity_matches",
    "install_binary",
    "install_pg_bundle",
    "InstalledBinaryVerdict",
    "verify_installed_binary",
    "pg_bundle_asset_name",
    "pg_bundle_dest",
    "release_asset_api_fallback",
    "release_asset_url",
    "resolve_service_tag",
    "verify_sha256",
    "verify_signature",
    "PINNED_SERVICE_TAG",
    "SERVICE_TAG_ENV",
]

#: Exact OIDC issuer for GitHub Actions keyless signing (RF-161-1 pin).
CERT_OIDC_ISSUER = "https://token.actions.githubusercontent.com"

#: Signing-certificate identity pin (RF-161-1). Anchored to this repo, the exact
#: release workflow file, and the ``engine-service-v<numeric>`` tag namespace.
#: ``Identity`` in sigstore-python is exact-match only, so identity is matched
#: against this regexp by :class:`_RegexpIdentityPolicy` instead.
CERT_IDENTITY_REGEXP = (
    r"https://github\.com/Hellblazer/nexus/\.github/workflows/"
    r"engine-service-release\.yml@refs/tags/engine-service-v[0-9].*"
)

#: The native-binary release tag namespace. Phase 1 requires an EXPLICIT tag in
#: this namespace — no "latest" resolution (RF-161-2). Kept as a constant so the
#: future "latest" helper filters on the same prefix.
TAG_NAMESPACE_PREFIX = "engine-service-v"

#: The ``engine-service-v*`` tag this conexus build is compatible with.
#: DERIVED from :data:`nexus.engine_version.REQUIRED_ENGINE_VERSION` — never
#: an independent literal. Prior to this, the two were separately hand-typed
#: constants that could (and did: pinned at v0.1.36 while the floor had
#: already moved to a verified, cloud-deployed v0.1.39, 2026-07-12) silently
#: drift apart. There is no topology reason for two numbers here: a fresh
#: local install has no existing state to preserve, so it should always get
#: EXACTLY the engine this release verified against — which is precisely
#: what the floor means the moment it's raised (the floor is only ever
#: bumped once a real, deployed, live-verified engine tag satisfies it; see
#: engine_version.py's docstring and the `release` skill's engine-freshness
#: gate). Bump ONE constant (``REQUIRED_ENGINE_VERSION`` in
#: ``engine_version.py``) to raise both the compatibility floor AND the
#: fresh-install pin together — there is no second knob to remember.
#: NOT a "latest" lookup — RF-161-2 forbids resolving "latest" at install
#: time (a supply-chain risk; installs must be reproducible/reviewable).
PINNED_SERVICE_TAG: str | None = (
    TAG_NAMESPACE_PREFIX + ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)
)

#: Env override for the service tag (operator / CI). Takes precedence over the
#: build-time pin. Still an explicit tag — no "latest" semantics.
SERVICE_TAG_ENV = "NEXUS_SERVICE_TAG"

_REPO = "Hellblazer/nexus"
_RELEASE_DOWNLOAD_BASE = f"https://github.com/{_REPO}/releases/download"
#: The REST release API, the fallback when the ``/releases/download/`` redirect
#: fails with a 5xx or a timeout (nexus-h29w1: on 2026-11-08 the redirect
#: returned 504 for assets the asset endpoint served).
_RELEASE_API_BASE = f"https://api.github.com/repos/{_REPO}"
#: Sleeps between attempts on the download path: one first try, then one retry
#: per entry, then the REST fallback.
_RETRY_DELAYS_S: tuple[float, ...] = (2.0, 5.0)
#: tag -> {asset name -> REST asset URL}; one release lookup per tag per process.
_release_assets_cache: dict[str, dict[str, str]] = {}
_BINARY_SIDECAR_NAME = "nexus-service.meta.json"
_PG_SIDECAR_NAME = "nexus-pg.meta.json"
_DOWNLOAD_TIMEOUT_S = 120.0
_HASH_BLOCK = 1 << 20


class BinaryVerificationError(Exception):
    """A verification gate failed. The binary must not be installed."""


class BinaryDownloadError(BinaryVerificationError):
    """An artifact could not be FETCHED — transport or availability, never a
    tamper signal (nexus-v460j).

    Subclass, deliberately: every product caller keeps catching
    :class:`BinaryVerificationError` and stays fail-closed, unchanged. The
    distinction exists for the test substrate's provisioning classifier,
    which must degrade a connectivity-class miss to the documented
    skip-sentinel while still re-raising genuine verification failures — a
    connection reset during the sigstore-attestation download used to
    name-match "Verification" and abort pytest collection with zero tests
    run (PR #1474, 2026-08-23)."""


class BinaryAssetAbsentError(BinaryDownloadError):
    """The release answered HTTP 404 for an asset: it does not carry it.

    The one download failure :func:`install_binary` acts on rather than
    propagates, and only for the first request of a POSIX install (the
    archive's ``.sha256``), where a 404 means the pinned release predates the
    POSIX ``.txz`` assets and the single-file asset is fetched instead. Every
    other caller sees a :class:`BinaryDownloadError` as before.
    """


# ── sha256 gate ─────────────────────────────────────────────────────────────


def compute_sha256(path: Path) -> str:
    """Streaming sha256 hex digest of *path*."""
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(_HASH_BLOCK), b""):
            sha.update(block)
    return sha.hexdigest()


# A ``sha256sum`` / ``shasum -a 256`` line: 64 hex chars, separator, filename.
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\b")


def verify_sha256(asset_path: Path, sha256_sidecar: Path) -> str:
    """Verify *asset_path* against the published ``<asset>.sha256`` sidecar.

    Returns the verified lowercase hex digest. Raises
    :class:`BinaryVerificationError` (fail closed) when the asset is missing,
    the sidecar is missing or malformed, or the digests disagree.
    """
    if not asset_path.is_file():
        raise BinaryVerificationError(
            f"asset {asset_path} is missing; cannot verify its sha256"
        )
    if not sha256_sidecar.is_file():
        raise BinaryVerificationError(
            f"sha256 sidecar {sha256_sidecar} is missing; refusing to install "
            "an unverified binary"
        )
    raw = sha256_sidecar.read_text(errors="replace", encoding="utf-8").strip()
    m = _SHA256_LINE_RE.match(raw)
    if not m:
        raise BinaryVerificationError(
            f"sha256 sidecar {sha256_sidecar} is malformed "
            f"(expected '<64-hex>  <filename>', got {raw[:80]!r})"
        )
    expected = m.group(1).lower()
    actual = compute_sha256(asset_path)
    if actual != expected:
        raise BinaryVerificationError(
            f"sha256 mismatch for {asset_path.name}: published {expected}, "
            f"computed {actual}. The download is corrupt or tampered; not "
            "installing."
        )
    return actual


# ── certificate-identity regexp gate ────────────────────────────────────────

_IDENTITY_RE = re.compile(CERT_IDENTITY_REGEXP)


def identity_matches(san: str, *, pattern: str = CERT_IDENTITY_REGEXP) -> bool:
    """True when a signing-cert SAN matches the pinned release identity.

    Whole-string match (``re.fullmatch``): the pin begins at ``https://github.com``
    so a forked repo, a branch ref, a different workflow file, the PyPI ``v*``
    tag namespace, or a non-numeric version segment all fail. ``fullmatch`` (vs
    ``match``) also rejects a SAN with trailing junk after a newline — ``.*``
    does not cross ``\\n`` — closing a defense-in-depth gap even though the SAN
    is GitHub-OIDC-controlled, not attacker-controlled.
    """
    compiled = _IDENTITY_RE if pattern == CERT_IDENTITY_REGEXP else re.compile(pattern)
    return compiled.fullmatch(san) is not None


# ── signature gate ──────────────────────────────────────────────────────────


class _SignatureChecker(Protocol):
    """Seam for the cryptographic verify (constructor-injected in tests)."""

    def check(
        self, *, asset_bytes: bytes, bundle_bytes: bytes, identity_regexp: str, issuer: str
    ) -> None:
        """Raise on any verification failure; return ``None`` on success."""


class _SigstoreChecker:
    """Default checker: verifies the protobuf bundle with sigstore-python,
    offline, pinning the issuer (exact) and the identity (regexp)."""

    def check(
        self, *, asset_bytes: bytes, bundle_bytes: bytes, identity_regexp: str, issuer: str
    ) -> None:
        try:
            from sigstore.models import Bundle  # noqa: PLC0415 — heavy/optional dep deferred
            from sigstore.verify import Verifier  # noqa: PLC0415 — heavy/optional dep deferred
            from sigstore.verify.policy import AllOf, AnyOf, OIDCIssuer, OIDCIssuerV2  # noqa: PLC0415 — heavy/optional dep deferred
        except ImportError as exc:  # actionable, never a bare ModuleNotFoundError
            raise BinaryVerificationError(
                "signature verification requires the 'sigstore' package "
                "(pip install sigstore). Refusing to install an unverified "
                "binary; do not bypass verification."
            ) from exc

        bundle = Bundle.from_json(bundle_bytes)
        # offline=False: install-binary is inherently online (it just downloaded
        # the asset), so let sigstore fetch/refresh its TUF trust root if the
        # local cache is cold — a fresh `pip install` has no ~/.cache/sigstore.
        # The protobuf bundle still carries the Rekor inclusion PROOF, so
        # verify_artifact needs no Rekor round-trip regardless of this flag.
        verifier = Verifier.production(offline=False)
        # Issuer extension exists as both the v1 OID (1.3.6.1.4.1.57264.1.1) and
        # the DER-encoded v2 (…1.8) in current GitHub Fulcio certs; accept either
        # so a CA rotation that drops v1 does not break every install (CRE H1).
        policy = AllOf(
            [
                AnyOf([OIDCIssuer(issuer), OIDCIssuerV2(issuer)]),
                _RegexpIdentityPolicy(identity_regexp),
            ]
        )
        # Raises sigstore VerificationError on any failure (bad sig, identity
        # mismatch, issuer mismatch, tlog/inclusion-proof failure).
        verifier.verify_artifact(asset_bytes, bundle, policy)


class _RegexpIdentityPolicy:
    """sigstore VerificationPolicy matching the cert SAN against a regexp.

    sigstore-python's stock ``Identity`` policy is exact-match only; the
    RDR-161 contract pins a cert-identity *regexp*, so this custom policy
    extracts the URI SAN and applies :func:`identity_matches`.
    """

    def __init__(self, pattern: str) -> None:
        self._pattern = pattern

    def verify(self, cert) -> None:  # noqa: ANN001 — cryptography x509 cert
        from cryptography import x509  # noqa: PLC0415 — heavy/optional dep deferred
        from sigstore.errors import VerificationError  # noqa: PLC0415 — heavy/optional dep deferred

        try:
            san = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value
            uris = san.get_values_for_type(x509.UniformResourceIdentifier)
        except x509.ExtensionNotFound as exc:
            raise VerificationError(
                "signing certificate has no SubjectAlternativeName"
            ) from exc
        if not any(identity_matches(u, pattern=self._pattern) for u in uris):
            raise VerificationError(
                f"signing-cert identity {uris!r} does not match the pinned "
                f"release identity {self._pattern!r}"
            )


def verify_signature(
    asset_path: Path,
    bundle_path: Path,
    *,
    identity_regexp: str = CERT_IDENTITY_REGEXP,
    issuer: str = CERT_OIDC_ISSUER,
    checker: _SignatureChecker | None = None,
) -> None:
    """Verify *asset_path*'s Sigstore signature from *bundle_path*.

    Fail-closed: a missing bundle/asset is rejected before the checker is even
    consulted, and any exception the checker raises becomes a
    :class:`BinaryVerificationError`.
    """
    if not bundle_path.is_file():
        raise BinaryVerificationError(
            f"signature bundle {bundle_path} is missing; refusing to install "
            "an unverified binary"
        )
    if not asset_path.is_file():
        raise BinaryVerificationError(
            f"asset {asset_path} is missing; cannot verify its signature"
        )
    chk: _SignatureChecker = checker if checker is not None else _SigstoreChecker()
    try:
        chk.check(
            asset_bytes=asset_path.read_bytes(),
            bundle_bytes=bundle_path.read_bytes(),
            identity_regexp=identity_regexp,
            issuer=issuer,
        )
    except BinaryVerificationError:
        raise  # already actionable
    except Exception as exc:  # fail closed on anything else the checker throws
        raise BinaryVerificationError(
            f"signature verification failed for {asset_path.name}: {exc}"
        ) from exc


# ── download + atomic place ─────────────────────────────────────────────────


def _is_windows_tag(platform_tag: str) -> bool:
    return platform_tag.startswith("windows-")


def asset_name(platform_tag: str | None = None) -> str:
    """Native-binary asset name for this host.

    Unix: ``nexus-service-<platform>``, one file. Windows (RDR-224, P0.4): one
    archive, ``nexus-service-windows-x64.txz``, holding ``nexus-service.exe``
    and the four app-local VC++ runtime DLLs.

    Same ``<target>`` tokens as the PG bundle — reuses
    :func:`nexus.db.pg_bundle.current_platform_tag`. *platform_tag* is
    injectable so every branch runs on every host.
    """
    tag = platform_tag if platform_tag is not None else current_platform_tag()
    suffix = ".txz" if _is_windows_tag(tag) else ""
    return f"nexus-service-{tag}{suffix}"


def archive_asset_name(platform_tag: str | None = None) -> str:
    """The compressed engine asset: ``nexus-service-<platform>.txz``.

    The only engine asset on Windows. On Linux and macOS it holds the one file
    ``nexus-service`` (mode 0755), and engine releases carry it beside the
    single-file :func:`asset_name` asset from the first tag that publishes it;
    older releases carry only the single file. :func:`install_binary` takes the
    archive when the release has it (about 41 MB against about 160 MB) and the
    single file otherwise, so one client works against both kinds of release.
    """
    tag = platform_tag if platform_tag is not None else current_platform_tag()
    return f"nexus-service-{tag}.txz"


def release_asset_url(tag: str, name: str) -> str:
    """GitHub release download URL for *name* at *tag*."""
    return f"{_RELEASE_DOWNLOAD_BASE}/{tag}/{name}"


def resolve_service_tag() -> str | None:
    """The explicit ``engine-service-v*`` tag to install, or ``None``.

    Precedence: ``NEXUS_SERVICE_TAG`` env override, then the build-time
    :data:`PINNED_SERVICE_TAG`. Never resolves "latest" (RF-161-2). ``None``
    means no tag is configured and the caller must ask the user for one.
    """
    env = os.environ.get(SERVICE_TAG_ENV, "").strip()
    return env or PINNED_SERVICE_TAG


def binary_sidecar_path(config_dir: Path) -> Path:
    """Provenance sidecar next to the well-known native binary."""
    return config_dir / "service" / _BINARY_SIDECAR_NAME


# ── installed-binary integrity (nexus-8eaeg) ────────────────────────────────


@dataclass(frozen=True)
class InstalledBinaryVerdict:
    """Does the engine binary ON DISK match the receipt that describes it?

    nexus-8eaeg: convergence used to be answered from the provenance sidecar
    ALONE — a receipt claiming v0.1.60 made the box "converged" whether or not
    the bytes it describes were still there, or still those bytes. That is
    fail-SILENT in the one direction that matters (a missing or corrupt engine
    is reported green and never re-acquired), and it is also what makes
    "should we re-acquire?" answerable WITHOUT the network: the installed
    file's digest is compared against the RECEIPT, never against a fresh
    download.

    ``ok`` is True only when the receipt records a sha256 AND the file at the
    well-known location hashes to it. Everything else — no receipt, a receipt
    with no/short digest, an absent file, an unreadable file, a digest
    disagreement — is ``ok=False`` with an operator-facing ``reason``. There
    is deliberately no "probably fine" state: an unverifiable receipt is a
    re-acquisition trigger on a wet run and a PLANNED action on a dry run.
    """

    ok: bool
    reason: str | None = None
    path: Path | None = None
    sha256: str | None = None


def verify_installed_binary(
    config_dir: Path, *, provenance: dict | None = None,
    platform_tag: str | None = None,
) -> InstalledBinaryVerdict:
    """Verify the installed engine binary against its own install receipt.

    Costs one stat + one streaming sha256 of the on-disk binary (~0.1 s for
    the ~190 MB native image on an M-series box) and NO network at all. Never
    raises: an unreadable file is a not-ok verdict, not a traceback.

    ``provenance`` is an injection seam — callers that already read the
    sidecar pass it rather than reading it twice.

    An archive-layout receipt (Windows) records the verified ARCHIVE digest in
    ``sha256`` and the digest of the placed exe in ``installed_sha256``; the
    exe is checked against the latter, and every file in ``support_files``
    (the app-local DLLs, without which the engine cannot start) is checked
    beside it. A receipt without ``installed_sha256`` is the single-file layout
    and compares ``sha256`` directly.
    """
    dest = well_known_binary_path(config_dir, platform_tag=platform_tag)
    if provenance is None:
        from nexus.daemon.binary_lifecycle import read_installed_provenance  # noqa: PLC0415 — deferred to avoid import cycle

        provenance = read_installed_provenance(config_dir)

    if not provenance:
        return InstalledBinaryVerdict(
            ok=False,
            reason=f"no install receipt at {binary_sidecar_path(config_dir)}",
            path=dest,
        )

    recorded = provenance.get("installed_sha256") or provenance.get("sha256")
    _sha_match = (
        _SHA256_LINE_RE.match(recorded.strip())
        if isinstance(recorded, str) else None
    )
    if _sha_match is None:
        return InstalledBinaryVerdict(
            ok=False,
            reason=(
                "install receipt records no usable sha256, so the installed "
                "engine binary cannot be verified against it"
            ),
            path=dest,
        )
    # The regex's captured group, not the whole trimmed string — a
    # sha256sum-style decorated value ("<hex> *file") must compare by its
    # hex alone, same as verify_sha256 (review 2026-08-02 Low).
    expected = _sha_match.group(1).lower()

    if not dest.is_file():
        return InstalledBinaryVerdict(
            ok=False,
            reason=f"installed engine binary is missing at {dest}",
            path=dest,
            sha256=expected,
        )
    try:
        actual = compute_sha256(dest)
    except OSError as exc:
        return InstalledBinaryVerdict(
            ok=False,
            reason=f"installed engine binary at {dest} is unreadable: {exc}",
            path=dest,
            sha256=expected,
        )
    if actual != expected:
        return InstalledBinaryVerdict(
            ok=False,
            reason=(
                f"installed engine binary at {dest} does not match its "
                f"receipt (receipt {expected[:12]}, on disk {actual[:12]})"
            ),
            path=dest,
            sha256=actual,
        )
    support = provenance.get("support_files") or {}
    if not isinstance(support, dict):
        return InstalledBinaryVerdict(
            ok=False,
            reason="install receipt's support_files is not a name-to-digest map",
            path=dest,
            sha256=actual,
        )
    for name, want in support.items():
        if not isinstance(name, str) or Path(name).name != name or not isinstance(want, str):
            return InstalledBinaryVerdict(
                ok=False,
                reason=f"install receipt names an unusable support file {name!r}",
                path=dest,
                sha256=actual,
            )
        path = dest.parent / name
        try:
            got = compute_sha256(path)
        except OSError as exc:
            return InstalledBinaryVerdict(
                ok=False,
                reason=f"installed support file {name} at {path} is missing or unreadable: {exc}",
                path=dest,
                sha256=actual,
            )
        if got != want.strip().lower():
            return InstalledBinaryVerdict(
                ok=False,
                reason=(
                    f"installed support file {name} at {path} does not match "
                    f"its receipt (receipt {want[:12]}, on disk {got[:12]})"
                ),
                path=dest,
                sha256=actual,
            )
    return InstalledBinaryVerdict(ok=True, path=dest, sha256=actual)


def _validate_tag(tag: str) -> None:
    if not tag.startswith(TAG_NAMESPACE_PREFIX):
        raise BinaryVerificationError(
            f"refusing tag {tag!r}: native-binary releases live in the "
            f"{TAG_NAMESPACE_PREFIX!r} namespace. Pass an explicit tag, "
            f"e.g. {TAG_NAMESPACE_PREFIX}0.1.3 (no 'latest' resolution in "
            "this release)."
        )


_USER_AGENT = "conexus-install-binary"
_DOWNLOAD_HINT = "Check the tag exists, the asset was published for this platform, and the network is up."
_API_REFUSED_HINT = (
    "GitHub's API refused the fallback (rate limit or credentials): set GITHUB_TOKEN "
    "to a valid token, or retry later."
)
#: Per-socket-operation timeout for the retries, the release lookup and the REST
#: fallback. The first attempt keeps ``_DOWNLOAD_TIMEOUT_S``; a hung host then
#: costs about 4 minutes in all, not 3 x 120 s plus the fallback's own waits.
_RETRY_TIMEOUT_S = 30.0
#: Tokens the API answered 401 for in this process; later calls go anonymous.
_rejected_api_tokens: set[str] = set()


class _LocalWriteError(Exception):
    """Writing *dest* failed on this machine (disk full, permissions): never retried."""


def _write_body(resp: http.client.HTTPResponse, dest: Path) -> None:
    """Stream *resp* to *dest*, truncating what an earlier attempt left.

    A file of a megabyte or more reports its size, rate and time left on
    stderr while it streams (nexus-mjmjl, :mod:`nexus.progress.download_meter`)."""
    from nexus.progress.download_meter import meter_for  # noqa: PLC0415 — stdlib-only, deferred like the module's other helpers

    try:
        out = dest.open("wb")
    except OSError as exc:
        raise _LocalWriteError(str(exc)) from exc
    declared = resp.headers.get("Content-Length")
    chunked = resp.headers.get("Transfer-Encoding") is not None  # length is the chunks'
    total = int(declared) if declared is not None and declared.isdigit() and not chunked else None
    meter = meter_for(dest.name, total)
    written = 0
    finished = False
    try:
        with out:
            for block in iter(lambda: resp.read(_HASH_BLOCK), b""):
                try:
                    out.write(block)
                except OSError as exc:
                    raise _LocalWriteError(str(exc)) from exc
                written += len(block)
                if meter is not None:
                    meter.update(written)
        # A chunked read() returns what arrived when the peer closes early, with
        # no error; a body shorter than its Content-Length is a transport failure
        # to retry, not bytes for the verifier to reject.
        if total is not None and written < total:
            raise http.client.IncompleteRead(b"", total - written)
        finished = True
    finally:
        if meter is not None:
            meter.finish() if finished else meter.abandon()


def _fetch_once(req: urllib.request.Request, dest: Path, timeout: float) -> None:
    """One GET of *req* streamed to *dest*."""
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        _write_body(resp, dest)


def _api_token() -> str | None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    return token if token and token not in _rejected_api_tokens else None


def _api_headers(url: str, accept: str) -> dict[str, str]:
    """Headers for a REST API GET. The token is added only for a URL under
    ``_RELEASE_API_BASE``, whatever host an API response named."""
    headers = {"User-Agent": _USER_AGENT, "Accept": accept}
    token = _api_token()
    if token and url.startswith(f"{_RELEASE_API_BASE}/"):
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _api_request(url: str, accept: str) -> urllib.request.Request:
    """A REST API request whose token is an unredirected header: it reaches the
    API host and never the storage host an asset download redirects to."""
    headers = _api_headers(url, accept)
    auth = headers.pop("Authorization", None)
    req = urllib.request.Request(url, headers=headers)
    if auth:
        req.add_unredirected_header("Authorization", auth)
    return req


def _api_open(url: str, accept: str, timeout: float) -> http.client.HTTPResponse:
    """Open a REST API GET. A 401 for a token is retried once anonymously and
    the token is not sent again in this process: a stale GITHUB_TOKEN must not
    fail a public download that works without one."""
    try:
        return urllib.request.urlopen(_api_request(url, accept), timeout=timeout)
    except urllib.error.HTTPError as exc:
        token = _api_token()
        if exc.code != 401 or token is None:
            raise
        exc.close()
        _rejected_api_tokens.add(token)
        _log.warning("github_api_token_rejected_retrying_anonymously", url=url)
        return urllib.request.urlopen(_api_request(url, accept), timeout=timeout)


def _split_release_url(url: str) -> tuple[str, str] | None:
    """(tag, asset name) for a URL under ``_RELEASE_DOWNLOAD_BASE``, else None."""
    prefix = f"{_RELEASE_DOWNLOAD_BASE}/"
    if not url.startswith(prefix):
        return None
    tag, _, name = url.removeprefix(prefix).partition("/")
    if not tag or not name or "/" in name:
        return None
    return tag, name


def _rest_asset_url(tag: str, name: str, url: str, timeout: float) -> str:
    """The REST asset URL for *name* in release *tag*, from one cached lookup.

    A cached listing that lacks *name* is fetched again once: it may have been
    taken while the release was still publishing.
    """
    assets = _release_assets_cache.get(tag)
    if assets is not None and name not in assets:
        assets = None
    if assets is None:
        lookup = f"{_RELEASE_API_BASE}/releases/tags/{tag}"
        with _api_open(lookup, "application/vnd.github+json", timeout) as resp:
            data = json.load(resp)
        assets = {
            str(a["name"]): str(a["url"])
            for a in data.get("assets", [])
            if isinstance(a, dict) and "name" in a and "url" in a
        }
        _release_assets_cache[tag] = assets
    try:
        return assets[name]
    except KeyError:
        raise BinaryAssetAbsentError(
            f"failed to download {url}: release {tag} does not list {name}. "
            "Check the tag exists and the asset was published for this platform."
        ) from None


def release_asset_api_fallback(
    url: str, *, timeout: float = _RETRY_TIMEOUT_S
) -> tuple[str, dict[str, str]] | None:
    """The REST asset URL and request headers that serve the same bytes as the
    release download URL *url*, or None when *url* is not one (nexus-h29w1).

    For downloaders outside this module (the bge model). The headers carry the
    token only for the API host; a client following the asset's redirect must
    drop Authorization on the cross-origin hop (httpx does). Raises
    :class:`BinaryAssetAbsentError` when the release does not list the asset;
    transport and HTTP errors of the lookup propagate.
    """
    parsed = _split_release_url(url)
    if parsed is None:
        return None
    api_url = _rest_asset_url(*parsed, url, timeout)
    return api_url, _api_headers(api_url, "application/octet-stream")


def _is_cert_failure(exc: BaseException) -> bool:
    reason = getattr(exc, "reason", None)
    return isinstance(exc, ssl.SSLCertVerificationError) or isinstance(
        reason, ssl.SSLCertVerificationError
    )


def _download(url: str, dest: Path, *, timeout: float = _DOWNLOAD_TIMEOUT_S) -> None:
    """Download *url* to *dest* (stdlib urllib — the repo has no ``requests``).

    A 404 is :class:`BinaryAssetAbsentError` at once. Any other 4xx except 429,
    a certificate failure and a local write failure are
    :class:`BinaryDownloadError` at once. A 429, 5xx, timeout, connection
    failure or short body is retried after each delay in ``_RETRY_DELAYS_S``,
    with ``_RETRY_TIMEOUT_S`` per socket operation. When *url* is a release
    download URL and every attempt failed that way, the same asset is fetched
    once from the REST asset endpoint (nexus-h29w1). The callers verify the
    bytes exactly as before, whichever path served them.
    """
    from nexus.daemon.draft_engine import stage_asset  # noqa: PLC0415 — gate-only opt-in; imports this module

    if stage_asset(url, dest):  # the gate-only draft opt-in names this tag: its fetched assets, same gates after
        return
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    last: Exception | None = None
    delays: tuple[float | None, ...] = (*_RETRY_DELAYS_S, None)
    for attempt, delay in enumerate(delays, start=1):
        try:
            _fetch_once(req, dest, timeout if attempt == 1 else min(timeout, _RETRY_TIMEOUT_S))
            return
        except _LocalWriteError as exc:
            raise BinaryDownloadError(
                f"failed to write {dest} while downloading {url}: {exc}"
            ) from exc
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise BinaryAssetAbsentError(
                    f"failed to download {url}: HTTP 404, the release does not carry "
                    "this asset. Check the tag exists and the asset was published for "
                    "this platform."
                ) from exc
            if exc.code < 500 and exc.code != 429:
                raise BinaryDownloadError(
                    f"failed to download {url}: {exc}. {_DOWNLOAD_HINT}"
                ) from exc
            exc.close()
            last = exc
        except (OSError, http.client.HTTPException) as exc:  # network, timeout, short body
            if _is_cert_failure(exc):
                raise BinaryDownloadError(
                    f"failed to download {url}: {exc}. The TLS certificate did not verify."
                ) from exc
            last = exc
        except Exception as exc:  # anything else is not transient: fail as before
            raise BinaryDownloadError(
                f"failed to download {url}: {exc}. {_DOWNLOAD_HINT}"
            ) from exc
        _log.warning(
            "binary_download_attempt_failed", url=url, attempt=attempt, error=str(last)
        )
        if delay is not None:
            time.sleep(delay)

    parsed = _split_release_url(url)
    if parsed is None:
        raise BinaryDownloadError(
            f"failed to download {url}: {last}. {_DOWNLOAD_HINT}"
        ) from last
    retry_timeout = min(timeout, _RETRY_TIMEOUT_S)
    try:
        api_url = _rest_asset_url(*parsed, url, retry_timeout)
        with _api_open(api_url, "application/octet-stream", retry_timeout) as resp:
            _write_body(resp, dest)
    except BinaryAssetAbsentError:
        raise
    except _LocalWriteError as exc:
        raise BinaryDownloadError(
            f"failed to write {dest} while downloading {url}: {exc}"
        ) from exc
    except Exception as exc:
        _release_assets_cache.pop(parsed[0], None)  # a stale asset id must not stick
        refused = isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 429)
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        raise BinaryDownloadError(
            f"failed to download {url}: {last}; the REST asset fallback failed too: "
            f"{exc}. {_API_REFUSED_HINT if refused else _DOWNLOAD_HINT}"
        ) from exc
    _log.info("binary_download_rest_fallback_used", url=url, tag=parsed[0], asset=parsed[1])


def install_binary(
    tag: str,
    config_dir: Path,
    *,
    installed_by: str = "",
    checker: _SignatureChecker | None = None,
    download_dir: Path | None = None,
    platform_tag: str | None = None,
    quiesce: AbstractContextManager[object] | None = None,
    restart_after: bool = True,
    host_platform: str | None = None,
    skip_if_current: bool = False,
) -> tuple[Path, dict]:
    """Download, verify, and atomically place the native binary for *tag*.

    Returns ``(installed_path, provenance)``. Raises
    :class:`BinaryVerificationError` (fail closed) on any download or
    verification failure — the well-known location is only ever updated with a
    binary that passed BOTH gates.

    On Linux and macOS the asset is ``nexus-service-<platform>.txz`` when the
    release carries it, else the single file ``nexus-service-<platform>`` (every
    release before the POSIX archives, so a client pinned to one keeps working).
    The choice is made by what the release serves: a 404 on the archive's
    ``.sha256``, and nothing else, selects the single file. Either way both gates
    run on the downloaded bytes; an archive's one member ``nexus-service`` is then
    staged, given mode 0755 and moved into place by one rename, and the receipt
    records the archive digest in ``sha256`` and the binary's in ``installed_sha256``.

    On Windows (*platform_tag* ``windows-x64``) the asset is one archive; both
    gates run on the ARCHIVE bytes, then ``nexus-service.exe`` and the four
    runtime DLLs are placed side by side (RDR-224 P0.4).

    The placement runs inside :func:`nexus.daemon.replace_quiesce.quiesced` on
    every platform (nexus-86aaz): the storage service of *config_dir* is stopped
    (Windows will not overwrite a running executable; on macOS and Linux the
    old process would go on serving the old file), the files are placed as one
    unit (a failure puts every file back, see
    :func:`~nexus.daemon.replace_guard.place_set_with_rollback`), and the service
    is started again, only when it was running, or not when *restart_after* is
    False because the caller restarts and verifies it itself. The download and
    the extraction run with the service up. *quiesce* replaces that context
    manager and *host_platform* (default ``sys.platform``) is the platform the
    retry is decided on; both are test seams. A caller that makes other
    replacements in the same run passes the guard of a
    :class:`~nexus.daemon.replace_quiesce.SharedQuiesce` as *quiesce*, so the
    stack is stopped and started once for all of them.

    *skip_if_current* (``install-binary``): after both gates pass, when the
    engine on disk already is this release's asset (the install receipt names this
    tag and asset and records the verified digest, and
    :func:`verify_installed_binary` finds the files matching it), nothing is
    placed, the guard is never entered and so nothing is stopped; the receipt is
    returned with ``"unchanged": True``. The default False places always, which is
    what the upgrade's engine convergence relies on.
    """
    _validate_tag(tag)
    ptag = platform_tag if platform_tag is not None else current_platform_tag()
    windows = _is_windows_tag(ptag)

    with tempfile.TemporaryDirectory(
        dir=str(download_dir) if download_dir else None, prefix="nx_install_binary_"
    ) as td:
        tmp = Path(td)
        if windows:
            name = asset_name(ptag)
            archive_layout = True
            _download(release_asset_url(tag, name), tmp / name)
            _download(f"{release_asset_url(tag, name)}.sha256", tmp / f"{name}.sha256")
        else:
            # Linux and macOS: the .txz when the release carries it, else the single
            # file. The archive's .sha256 is the probe (a few bytes): a 404 on it,
            # and only on it, means a release from before the POSIX archives. Any
            # other failure, and a 404 on a later request, fails closed as before.
            name = archive_asset_name(ptag)
            archive_layout = True
            try:
                _download(f"{release_asset_url(tag, name)}.sha256", tmp / f"{name}.sha256")
            except BinaryAssetAbsentError:
                name = asset_name(ptag)
                archive_layout = False
                _download(f"{release_asset_url(tag, name)}.sha256", tmp / f"{name}.sha256")
            _download(release_asset_url(tag, name), tmp / name)
        asset_url = release_asset_url(tag, name)
        asset = tmp / name
        sha_sidecar = tmp / f"{name}.sha256"
        bundle = tmp / f"{name}.sigstore.json"
        _download(f"{asset_url}.sigstore.json", bundle)

        # Gate 1: cheap integrity check first — a corrupt download fails here
        # before the (heavier) crypto verify. Both gates run on the bytes that were
        # downloaded, the archive itself when the asset is one.
        digest = verify_sha256(asset, sha_sidecar)
        # Gate 2: provenance.
        verify_signature(asset, bundle, checker=checker)

        dest = well_known_binary_path(config_dir, platform_tag=ptag)
        if skip_if_current:
            current = _current_receipt(config_dir, ptag, tag, name, digest)
            if current is not None:
                _log.info("service_binary_already_installed", dest=str(dest), tag=tag, sha256=digest[:12])
                return dest, {**current, "unchanged": True}
        # Every platform replaces the engine with the service stopped and starts it
        # again after (nexus-86aaz; Windows since nexus-f9bgu.20): on POSIX the rename
        # succeeds under a running binary, but the process keeps the old file and a
        # following ``service start`` finds the live lease and starts nothing.
        guard = quiesce if quiesce is not None else _engine_quiesce(
            config_dir, restart_after=restart_after, host_platform=host_platform,
        )
        receipts: list[dict] = []

        def _record(placed: dict) -> None:
            """Write the receipt. Runs INSIDE the stop (the files are in, the service
            is not started yet): the supervisor reads the receipt on start, and a
            receipt over bytes it does not describe reads as no receipt at all."""
            provenance = _provenance(tag, name, digest, asset_url, installed_by)
            provenance.update(placed)
            receipts.append(provenance)
            try:
                _atomic_write_json(binary_sidecar_path(config_dir), provenance)
            except OSError as exc:
                # The binary is already verified AND atomically in place; the sidecar is
                # informational provenance, not a gate. Don't turn a disk-full/perms
                # error into a traceback over a successful install (CRE M1).
                _log.warning("service_binary_sidecar_write_failed", error=str(exc))

        if windows:
            # The archive is verified and extracted with the service still up; only
            # the swap runs inside the stop (nexus-f9bgu.49, as the PG bundle does).
            _place_engine_archive(
                asset, dest, platform=host_platform, guard=guard, after_place=_record,
            )
        elif archive_layout:
            _place_engine_archive(
                asset, dest, support_names=(), platform=host_platform, guard=guard,
                after_place=_record,
            )
        else:
            with guard:
                _atomic_copy(asset, dest, executable=True)
                _record({})
    provenance = receipts[0]

    _log.info(
        "service_binary_installed",
        dest=str(dest),
        tag=tag,
        asset=name,
        sha256=digest[:12],
    )
    return dest, provenance


def _current_receipt(
    config_dir: Path, platform_tag: str, tag: str, asset: str, digest: str,
) -> dict | None:
    """The install receipt when the engine on disk already is this release's asset.

    The receipt must name *tag* and *asset* and record the verified *digest*, and
    the files it describes must be there with the digests it records
    (:func:`verify_installed_binary`, local bytes only). ``None`` otherwise,
    including an absent, unreadable or older-format receipt: those install."""
    from nexus.daemon.binary_lifecycle import read_installed_provenance  # noqa: PLC0415 - deferred to avoid import cycle

    receipt = read_installed_provenance(config_dir)
    if not receipt:
        return None
    recorded = receipt.get("sha256")
    if not (
        receipt.get("tag") == tag
        and receipt.get("asset") == asset
        and isinstance(recorded, str)
        and recorded.strip().lower() == digest
    ):
        return None
    if not verify_installed_binary(config_dir, provenance=receipt, platform_tag=platform_tag).ok:
        return None
    return dict(receipt)


def _flat_member_name(raw: str) -> str | None:
    """The single file name an archive member denotes, or ``None`` for the
    archive-root entry (``.`` / ``./``). Raises
    :class:`BinaryVerificationError` for anything that is not a plain file name
    directly in the archive root: absolute paths, ``..``, nested paths,
    backslashes, drive letters and NTFS stream suffixes (``:``), empty names.
    """
    if raw.startswith("/") or "\\" in raw or ":" in raw or "\x00" in raw:
        raise BinaryVerificationError(f"unsafe archive member name {raw!r}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts:
        if raw in (".", "./"):
            return None
        raise BinaryVerificationError(f"unsafe archive member name {raw!r}")
    if len(parts) != 1 or parts[0] == "..":
        raise BinaryVerificationError(f"unsafe archive member name {raw!r}")
    return parts[0]


def _engine_quiesce(
    config_dir: Path, *, restart_after: bool, host_platform: str | None,
) -> AbstractContextManager[object]:
    """The default stop-replace-restart guard for the engine files."""
    from nexus.daemon.replace_quiesce import quiesced  # noqa: PLC0415 - deferred, keeps CLI startup light

    return quiesced(
        config_dir, replacing="engine", platform=host_platform, restart_after=restart_after,
    )


def _grant_user_ace(path: Path, platform: str | None) -> None:
    """Give the user's own SID an inheritable full-control ACE on *path*: a normal
    token must be able to read and run what an ELEVATED install places here
    (nexus-f9bgu.33, critique S5; see :func:`nexus._winsec.make_user_dir` for the
    measurement). A no-op off Windows; a failure is logged, never the install's."""
    try:
        grant_user_tree_access(path, platform=platform)
    except OSError as exc:
        _log.warning("service_binary_dir_acl_grant_failed", dir=str(path), error=str(exc))


def _place_engine_archive(
    archive: Path,
    exe_dest: Path,
    *,
    support_names: tuple[str, ...] = WINDOWS_RUNTIME_DLLS,
    optional_names: tuple[str, ...] | None = None,
    platform: str | None = None,
    guard: AbstractContextManager[object] | None = None,
    after_place: Callable[[dict], None] | None = None,
) -> dict:
    """Extract an engine archive and place its files beside *exe_dest*.

    The archive is already sha256- and signature-verified; this is defence in
    depth. The layout is FLAT: the engine (named ``exe_dest.name``:
    ``nexus-service.exe`` on Windows, ``nexus-service`` on Linux and macOS) plus
    *support_names* (the four runtime DLLs on Windows, none elsewhere) in the
    archive root. Members stream out of the tar (no ``extractall``), so no
    member name ever reaches the filesystem unless it is a required name. Any
    other regular file (a third-party notice, P0.6) is tolerated and ignored;
    any unsafe member, link, device or nested path fails the whole archive
    before anything is placed. The staged engine gets mode 0755 before it is
    moved, so the executable bit never depends on the archive's own mode.

    Staged beside the destination, then moved into place as one set with the
    DLLs first and the exe last (:func:`~nexus.daemon.replace_guard.
    place_set_with_rollback`): each file by one atomic replace, retried on
    Windows when a scan or a handle holds it, and a failure part way restores
    every file, so the set is never half old and half new. *guard* (the
    service stop) is entered only for that move: reading,
    hashing and extracting the ~190 MB archive happen before it, with the
    service still running (nexus-f9bgu.49). *after_place*, when given, is called
    with the receipt fields inside the guard once the set is in place, so the
    caller can write its receipt before the guard starts the service again
    (nexus-86aaz). Returns the receipt fields
    ``installed_sha256`` (exe), ``support_files`` (DLL digests) and ``layout``.

    *optional_names* (default: :data:`WINDOWS_OPTIONAL_RUNTIME_DLLS` when there are
    *support_names*, none otherwise) are placed when the archive carries them and skipped
    when it does not, so an older pinned archive keeps installing (nexus-vyy65). A placed
    one is recorded in ``support_files`` and verified like the rest.
    """
    exe_name = exe_dest.name
    required = (exe_name, *support_names)
    if optional_names is None:
        optional_names = WINDOWS_OPTIONAL_RUNTIME_DLLS if support_names else ()
    exe_dest.parent.mkdir(parents=True, exist_ok=True)
    _grant_user_ace(exe_dest.parent, platform)
    stage = Path(tempfile.mkdtemp(dir=exe_dest.parent, prefix=".nx_stage_"))
    # ``mkdtemp`` makes the stage directory owner-only (SYSTEM, Administrators, OWNER
    # RIGHTS), and ``os.replace`` keeps the SOURCE's security descriptor: without this
    # grant, every placed file carries that ACL and a normal token cannot read or run the
    # engine an elevated install placed (measured, nexus-f9bgu.33). Granted BEFORE the first
    # staged byte so the files inherit it.
    _grant_user_ace(stage, platform)
    digests: dict[str, str] = {}
    seen: set[str] = set()
    try:
        try:
            with tarfile.open(archive, "r:xz") as tf:
                for member in tf:
                    name = _flat_member_name(member.name)
                    if member.isdir():
                        if name is not None:
                            raise BinaryVerificationError(
                                f"unsafe archive member {member.name!r}: nested directory"
                            )
                        continue
                    if not member.isreg() or name is None:
                        raise BinaryVerificationError(
                            f"unsafe archive member {member.name!r}: not a regular file"
                        )
                    if name in seen:
                        raise BinaryVerificationError(
                            f"unsafe archive: duplicate member {name!r}"
                        )
                    seen.add(name)
                    if name not in required and name not in optional_names:
                        _log.debug("service_binary_archive_extra_member_ignored", member=name)
                        continue
                    src = tf.extractfile(member)
                    if src is None:  # defensive: isreg() members always have data
                        raise BinaryVerificationError(
                            f"unsafe archive member {member.name!r}: no data"
                        )
                    sha = hashlib.sha256()
                    with src, (stage / name).open("wb") as out:
                        for block in iter(lambda: src.read(_HASH_BLOCK), b""):
                            sha.update(block)
                            out.write(block)
                    digests[name] = sha.hexdigest()
        except (tarfile.TarError, lzma.LZMAError, EOFError) as exc:
            raise BinaryVerificationError(
                f"engine archive {archive.name} could not be read: {exc}"
            ) from exc

        missing = [n for n in required if n not in digests]
        if missing:
            raise BinaryVerificationError(
                f"engine archive {archive.name} is missing required file(s): "
                f"{', '.join(missing)}; not installing."
            )

        placed_optional = tuple(n for n in optional_names if n in digests)
        receipt = {
            "layout": "archive",
            "installed_sha256": digests[exe_name],
            "support_files": {name: digests[name] for name in (*support_names, *placed_optional)},
        }
        os.chmod(stage / exe_name, 0o755)
        with guard if guard is not None else contextlib.nullcontext():
            place_set_with_rollback(
                stage, exe_dest.parent, (*support_names, *placed_optional, exe_name),
                platform=platform,
            )
            if after_place is not None:
                after_place(receipt)
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    return receipt


def _provenance(
    tag: str, asset: str, digest: str, source_url: str, installed_by: str
) -> dict:
    """Provenance sidecar payload for an installed native binary."""
    return {
        # _validate_tag guarantees the prefix; strip it to the bare version
        # (engine-service-v0.1.3 -> 0.1.3).
        "version": tag[len(TAG_NAMESPACE_PREFIX) :],
        "tag": tag,
        "asset": asset,
        "sha256": digest,
        "source_url": source_url,
        "installed_at": datetime.now(UTC).isoformat(),
        "installed_by": installed_by,
    }


def _atomic_copy(src: Path, dest: Path, *, executable: bool) -> None:
    """Copy *src* to *dest* atomically (tmp + os.replace), so a crash never
    leaves a half-written file where a consumer would find it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".nx_place_")
    try:
        with os.fdopen(tmp_fd, "wb") as out, src.open("rb") as fh:
            for block in iter(lambda: fh.read(_HASH_BLOCK), b""):
                out.write(block)
        if executable:
            os.chmod(tmp_name, 0o755)
        replace_with_retry(tmp_name, dest, raise_original=True)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(dest: Path, data: dict) -> None:
    """Write *data* as pretty JSON to *dest* atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".nx_meta_")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
        replace_with_retry(tmp_name, dest, raise_original=True)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ── PG bundle acquisition (RDR-161 P2, same verified seam) ──────────────────


def pg_bundle_asset_name(platform_tag: str | None = None) -> str:
    """PG-bundle asset name for this host (``nexus-pg-<platform>.txz``).

    Same ``<target>`` tokens as the binary, and the SAME name
    :func:`nexus.db.pg_bundle.locate_bundle_archive` /
    ``_select_bundled_pg`` look for under ``<config_dir>/service/``.
    """
    tag = platform_tag if platform_tag is not None else current_platform_tag()
    return f"nexus-pg-{tag}.txz"


def pg_bundle_dest(config_dir: Path, *, platform_tag: str | None = None) -> Path:
    """Where the acquired PG bundle is placed — next to the binary, where the
    (RF-161-3-fixed) ``_select_bundled_pg`` default search dir looks."""
    return config_dir / "service" / pg_bundle_asset_name(platform_tag)


def _fetch_verified(
    tag: str, name: str, tmp: Path, checker: _SignatureChecker | None,
) -> tuple[Path, str, str]:
    """Download release asset *name* at *tag* into *tmp* and pass it through BOTH
    fail-closed gates (sha256, then sigstore signature). Returns
    ``(asset_path, sha256_hex, asset_url)``; raises
    :class:`BinaryVerificationError` otherwise. The one verified seam the PG
    bundle install and :func:`ensure_vc_runtime` share (RDR-161 Open Question 2)."""
    asset_url = release_asset_url(tag, name)
    asset = tmp / name
    sha_sidecar = tmp / f"{name}.sha256"
    bundle = tmp / f"{name}.sigstore.json"

    _download(asset_url, asset)
    _download(f"{asset_url}.sha256", sha_sidecar)
    _download(f"{asset_url}.sigstore.json", bundle)

    digest = verify_sha256(asset, sha_sidecar)
    verify_signature(asset, bundle, checker=checker)
    return asset, digest, asset_url


def install_pg_bundle(
    tag: str,
    config_dir: Path,
    *,
    installed_by: str = "",
    checker: _SignatureChecker | None = None,
    download_dir: Path | None = None,
    platform_tag: str | None = None,
) -> tuple[Path, dict]:
    """Download, verify, and atomically place the PG bundle for *tag*.

    Same two fail-closed gates and sigstore pin as :func:`install_binary`
    (one verified seam, RDR-161 Open Question 2). Places
    ``nexus-pg-<platform>.txz`` at ``<config_dir>/service/`` with a provenance
    sidecar. Returns ``(installed_path, provenance)``.

    An archive already in place with the same bytes is left alone (nexus-86aaz):
    a fresh copy of identical bytes would carry a new mtime for no reason. The
    sidecar is written either way.
    """
    _validate_tag(tag)
    name = pg_bundle_asset_name(platform_tag)

    with tempfile.TemporaryDirectory(
        dir=str(download_dir) if download_dir else None, prefix="nx_install_pgbundle_"
    ) as td:
        tmp = Path(td)
        asset, digest, asset_url = _fetch_verified(tag, name, tmp, checker)

        dest = pg_bundle_dest(config_dir, platform_tag=platform_tag)
        if not (dest.is_file() and compute_sha256(dest) == digest):
            _atomic_copy(asset, dest, executable=False)  # a tarball, not an executable

    provenance = _provenance(tag, name, digest, asset_url, installed_by)
    try:
        _atomic_write_json(config_dir / "service" / _PG_SIDECAR_NAME, provenance)
    except OSError as exc:
        # The bundle is verified + atomically placed; the sidecar is informational.
        _log.warning("service_pg_bundle_sidecar_write_failed", error=str(exc))

    _log.info(
        "service_pg_bundle_installed",
        dest=str(dest),
        tag=tag,
        asset=name,
        sha256=digest[:12],
    )
    return dest, provenance


# ── VC++ runtime for the client's extension modules (nexus-lqjll) ───────────

#: Where the two runtime DLLs sit inside the Windows PG bundle archive
#: (``scripts/build_pg_bundle_windows.py``: every member under ``bundle/``).
_PG_BUNDLE_BIN_PREFIX = "bundle/bin/"

_VCRT_SIDECAR_NAME = "vcrt.meta.json"
#: Stamped (empty file, mtime is the signal) when a provisioning attempt fails, so
#: the automatic upgrade path does not repeat the PG bundle download (7.4 MB for
#: windows-x64 at engine v0.1.149) every session.
_VCRT_FAILED_SENTINEL = ".vcrt_provision_failed"
_WINDOWS_PLATFORM_TAG = "windows-x64"


@dataclass(frozen=True)
class VcRuntimeResult:
    """What :func:`ensure_vc_runtime` did. ``status`` is one of
    ``not_applicable`` (not Windows), ``present_system``, ``present_app_local``,
    ``provisioned``, ``deferred`` (a recent attempt failed and the caller asked
    for a backoff) or ``failed``; ``detail`` is a one-line account."""

    status: str
    detail: str = ""
    dir: Path | None = None

    @property
    def ok(self) -> bool:
        return self.status != "failed"


def _extract_vc_runtime(
    archive: Path, dest_dir: Path, names: tuple[str, ...], optional: tuple[str, ...] = (),
) -> dict[str, str]:
    """Copy exactly *names* (and any of *optional* the archive carries) out of the
    verified PG-bundle *archive* into *dest_dir*.

    *optional* names are copied when present and left out when not: a bundle from an
    engine release before the one that ships ``msvcp140_atomic_wait.dll`` (nexus-vyy65)
    is still a valid source for the base pair. The caller reads which came back from the
    returned digests.

    Members stream out of the tar (no ``extractall``): a member's name is only
    compared against ``bundle/bin/<name>`` and never reaches the filesystem, and
    only a regular file with an exact match is taken. Each file lands by
    :func:`_atomic_copy` (temp, then rename), so a crash leaves no half-written
    DLL. Returns ``{name: sha256}``; raises :class:`BinaryVerificationError` when
    the archive is unreadable or lacks a name.
    """
    wanted = {f"{_PG_BUNDLE_BIN_PREFIX}{n}": n for n in (*names, *optional)}
    digests: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="nx_vcrt_") as td:
        stage = Path(td)
        try:
            with tarfile.open(archive, "r:xz") as tf:
                for member in tf:
                    key = member.name[2:] if member.name.startswith("./") else member.name
                    name = wanted.get(key)
                    if name is None or name in digests or not member.isreg():
                        continue
                    src = tf.extractfile(member)
                    if src is None:  # defensive: isreg() members always have data
                        continue
                    sha = hashlib.sha256()
                    with src, (stage / name).open("wb") as out:
                        for block in iter(lambda: src.read(_HASH_BLOCK), b""):
                            sha.update(block)
                            out.write(block)
                    digests[name] = sha.hexdigest()
                    if len(digests) == len(wanted):
                        break  # the rest of the archive is PostgreSQL itself
        except (tarfile.TarError, lzma.LZMAError, EOFError) as exc:
            raise BinaryVerificationError(
                f"PG bundle {archive.name} could not be read: {exc}"
            ) from exc
        missing = [n for n in names if n not in digests]
        if missing:
            raise BinaryVerificationError(
                f"PG bundle {archive.name} has no {_PG_BUNDLE_BIN_PREFIX}"
                f"{', '.join(missing)}; not installing."
            )
        for name in (*names, *(n for n in optional if n in digests)):
            _atomic_copy(stage / name, dest_dir / name, executable=False)
    return digests


#: Provenance key: the pinned engine tag whose PG bundle was last read for the PDF-only
#: DLLs (:data:`nexus._vcrt.PDF_ONLY_DLLS`), whether or not it carried them. An older
#: bundle without the DLL is therefore fetched once per tag, not on every ``nx init`` /
#: ``nx upgrade --auto``; a new pinned tag rechecks (nexus-vyy65).
_PDF_DLL_CHECKED_KEY = "pdf_dll_checked_tag"


def _activate_vc_runtime_dirs(config_dir: Path, platform: str | None, system_dir: str | None) -> None:
    """Put ``<config>/vcrt`` (and any other qualifying app-local directory) on THIS
    process's DLL search path. Later processes pick it up at import regardless."""
    try:
        import nexus  # noqa: PLC0415 - the DLL search path of THIS process

        nexus._add_vc_runtime_dirs(platform=platform, config_dir=str(config_dir), system_dir=system_dir)
    except Exception as exc:  # noqa: BLE001 - later processes pick it up at import regardless
        _log.debug("vc_runtime_activate_failed", error=str(exc))


def _read_vcrt_sidecar(dest_dir: Path) -> dict:
    try:
        data = json.loads((dest_dir / _VCRT_SIDECAR_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _top_up_pdf_runtime(
    config_dir: Path,
    present: VcRuntimeResult,
    *,
    platform: str | None,
    system_dir: str | None,
    tag: str | None,
    installed_by: str,
    checker: _SignatureChecker | None,
    download_dir: Path | None,
    failure_backoff_s: float,
    fetch: Callable[[str, str, Path, _SignatureChecker | None], tuple[Path, str, str]] | None,
) -> VcRuntimeResult:
    """The base pair is reachable (*present*) but ``msvcp140_atomic_wait.dll`` is not
    beside it (nexus-vyy65): fetch the pinned PG bundle and, when it carries the DLL, place
    the PDF stack's whole set that ``<config>/vcrt`` lacks, so an engine release that
    carries the DLL ends the need for the redistributable on every mode.

    Only files ``<config>/vcrt`` does not already hold are written: a base-pair DLL
    already there may be loaded by this very process, and replacing a loaded DLL fails on
    Windows. The tag read is recorded in the vcrt provenance whether or not the bundle had
    the DLL. Returns *present* when there is nothing to do (tag already checked, recent
    failure under a backoff, no pinned tag, bundle without the DLL), ``provisioned`` when
    the DLL was placed, ``failed`` when the fetch or placement failed. Never raises."""
    from nexus import _vcrt  # noqa: PLC0415 - cheap; keeps this module's import graph unchanged

    dest_dir = config_dir / _vcrt.VCRT_SUBDIR
    sentinel = config_dir / _VCRT_FAILED_SENTINEL
    placed: dict[str, str] = {}
    try:
        tag = tag if tag is not None else resolve_service_tag()
        if not tag:
            return present
        _validate_tag(tag)
        sidecar = _read_vcrt_sidecar(dest_dir)
        if sidecar.get(_PDF_DLL_CHECKED_KEY) == tag:
            return present
        if failure_backoff_s > 0:
            try:
                age = time.time() - sentinel.stat().st_mtime
            except OSError:
                age = None
            if age is not None and age < failure_backoff_s:
                return present
        name = pg_bundle_asset_name(_WINDOWS_PLATFORM_TAG)
        from nexus._winsec import make_user_dir  # noqa: PLC0415 - deferred, Windows ACL helper

        make_user_dir(dest_dir)
        with tempfile.TemporaryDirectory(
            dir=str(download_dir) if download_dir else None, prefix="nx_vcrt_dl_"
        ) as td:
            asset, digest, asset_url = (fetch or _fetch_verified)(tag, name, Path(td), checker)
            stage = Path(td) / "stage"
            stage.mkdir()
            digests = _extract_vc_runtime(
                asset, stage, _vcrt.VC_RUNTIME_DLLS, optional=_vcrt.PDF_ONLY_DLLS,
            )
            kept: list[str] = []
            if all(n in digests for n in _vcrt.PDF_ONLY_DLLS):
                for n in _vcrt.PDF_STACK_DLLS:
                    if not (dest_dir / n).is_file():
                        _atomic_copy(stage / n, dest_dir / n, executable=False)
                        placed[n] = digests[n]
                    else:
                        kept.append(n)
            # After the placement, and never able to fail it: a kept DLL that cannot be read (an
            # antivirus lock, an ACL) is left out of the compare rather than failing the top-up.
            differ: list[str] = []
            for n in kept:
                try:
                    if n in digests and compute_sha256(dest_dir / n) != digests[n]:
                        differ.append(n)
                except OSError as exc:
                    _log.info("vc_runtime_mixed_check_skipped", dll=n, error=str(exc))
        if not sidecar.get("tag"):
            sidecar = _provenance(tag, name, digest, asset_url, installed_by)
        sidecar["dlls"] = {**(sidecar.get("dlls") or {}), **placed}
        # nexus-1oexm (1): a DLL already here stays (a loaded one cannot be replaced), so a top-up can
        # leave two redistributable versions in one directory, which Microsoft's app-local rule does
        # not want. Record which tag each placed DLL came from and which kept ones differ from it.
        if placed:
            sidecar["dll_tags"] = {**(sidecar.get("dll_tags") or {}), **{n: tag for n in placed}}
            if differ:
                sidecar["mixed_base"] = {"tag": tag, "differ": sorted(differ)}
                _log.warning("vc_runtime_mixed_versions", tag=tag, differ=sorted(differ), dir=str(dest_dir))
            else:
                sidecar.pop("mixed_base", None)
        sidecar[_PDF_DLL_CHECKED_KEY] = tag
        try:
            _atomic_write_json(dest_dir / _VCRT_SIDECAR_NAME, sidecar)
        except OSError as exc:  # informational, like the other sidecars
            _log.warning("vc_runtime_sidecar_write_failed", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - the contract: never raise to the caller
        _log.warning("vc_runtime_topup_failed", error_type=type(exc).__name__, error=str(exc))
        with contextlib.suppress(OSError):
            sentinel.touch()
        return VcRuntimeResult(
            "failed",
            f"{', '.join(_vcrt.PDF_ONLY_DLLS)} (PDF support needs it) could not be placed: "
            f"{type(exc).__name__}: {exc}",
        )
    with contextlib.suppress(OSError):
        sentinel.unlink(missing_ok=True)
    if not placed:
        # Not an error: the engine release this build pins predates the one that ships it.
        _log.info("vc_runtime_topup_bundle_lacks_dll", tag=tag, dlls=list(_vcrt.PDF_ONLY_DLLS))
        return present
    _activate_vc_runtime_dirs(config_dir, platform, system_dir)
    _log.info("vc_runtime_topped_up", dest=str(dest_dir), tag=tag, placed=sorted(placed))
    return VcRuntimeResult(
        "provisioned", f"{', '.join(placed)} placed in {dest_dir} (PDF support needs it)", dest_dir,
    )


def ensure_vc_runtime(
    config_dir: Path,
    *,
    platform: str | None = None,
    system_dir: str | None = None,
    tag: str | None = None,
    installed_by: str = "",
    checker: _SignatureChecker | None = None,
    download_dir: Path | None = None,
    failure_backoff_s: float = 0.0,
    fetch: Callable[[str, str, Path, _SignatureChecker | None], tuple[Path, str, str]] | None = None,
) -> VcRuntimeResult:
    """Make the client's extension modules importable on a Windows machine that
    lacks Microsoft's VC++ redistributable (nexus-lqjll, RDR-224 Step 0.6).

    Does nothing off Windows, when the system has ``msvcp140.dll`` and
    ``msvcp140_1.dll``, or when the engine dir, the PG bundle's ``bin`` or
    ``<config>/vcrt`` already holds both, with one exception: the PDF stack also needs
    ``msvcp140_atomic_wait.dll`` (nexus-vyy65), and a box that has the base pair but not
    that DLL in System32 or together in one app-local directory gets it topped up into
    ``<config>/vcrt`` from the pinned bundle (:func:`_top_up_pdf_runtime`), at most once per
    pinned engine tag. Otherwise it downloads the PG bundle
    asset for the pinned engine tag through the same sha256 + sigstore gates
    :func:`install_pg_bundle` uses, and copies ONLY those two DLLs, plus
    ``msvcp140_atomic_wait.dll`` when that bundle carries it, into
    ``<config_dir>/vcrt`` (PostgreSQL is not provisioned or started). The bundle
    is the signed asset Sam's licensing reading covers (app-local, unmodified).

    Idempotent, and NEVER raises: a failure comes back as ``status="failed"``
    with a one-line reason the caller reports. When it provisions, the directory
    joins this process's DLL search path too. A failed attempt stamps
    ``<config_dir>/.vcrt_provision_failed``; with *failure_backoff_s* > 0 a later
    call inside that many seconds returns ``deferred`` without touching the
    network (the automatic upgrade path; ``nx init`` retries every time).
    *platform*, *system_dir* and *fetch* (default :func:`_fetch_verified`) are
    test seams.
    """
    from nexus import _vcrt  # noqa: PLC0415 - cheap; keeps this module's import graph unchanged

    dest_dir = config_dir / _vcrt.VCRT_SUBDIR
    try:
        kind, where = _vcrt.runtime_source(platform, str(config_dir), system_dir)
        if kind == _vcrt.NOT_APPLICABLE:
            return VcRuntimeResult("not_applicable")
        if kind in (_vcrt.SYSTEM, _vcrt.APP_LOCAL):
            present = VcRuntimeResult(
                "present_system" if kind == _vcrt.SYSTEM else "present_app_local",
                f"found in {where}",
                Path(where) if where else None,
            )
            pdf_kind, _pdf_where = _vcrt.runtime_source(
                platform, str(config_dir), system_dir, _vcrt.PDF_STACK_DLLS,
            )
            if pdf_kind != _vcrt.MISSING:
                return present
            return _top_up_pdf_runtime(
                config_dir, present,
                platform=platform, system_dir=system_dir, tag=tag, installed_by=installed_by,
                checker=checker, download_dir=download_dir,
                failure_backoff_s=failure_backoff_s, fetch=fetch,
            )

        sentinel = config_dir / _VCRT_FAILED_SENTINEL
        if failure_backoff_s > 0:
            try:
                age = time.time() - sentinel.stat().st_mtime
            except OSError:
                age = None
            if age is not None and age < failure_backoff_s:
                return VcRuntimeResult("deferred", f"the last attempt failed {int(age)}s ago; not retrying yet")

        tag = tag if tag is not None else resolve_service_tag()
        if not tag:
            return VcRuntimeResult("failed", "no engine-service tag is pinned for this build")
        _validate_tag(tag)
        name = pg_bundle_asset_name(_WINDOWS_PLATFORM_TAG)
        # make_user_dir resolves the REAL host platform (ACLs): a faked "win32"
        # on a POSIX box must not reach icacls.
        from nexus._winsec import make_user_dir  # noqa: PLC0415 - deferred, Windows ACL helper

        make_user_dir(dest_dir)
        with tempfile.TemporaryDirectory(
            dir=str(download_dir) if download_dir else None, prefix="nx_vcrt_dl_"
        ) as td:
            asset, digest, asset_url = (fetch or _fetch_verified)(tag, name, Path(td), checker)
            digests = _extract_vc_runtime(
                asset, dest_dir, _vcrt.VC_RUNTIME_DLLS, optional=_vcrt.PDF_ONLY_DLLS,
            )
        provenance = _provenance(tag, name, digest, asset_url, installed_by)
        provenance["dlls"] = digests
        provenance[_PDF_DLL_CHECKED_KEY] = tag  # this bundle was read: no top-up fetch for this tag
        try:
            _atomic_write_json(dest_dir / _VCRT_SIDECAR_NAME, provenance)
        except OSError as exc:  # informational, like the engine and bundle sidecars
            _log.warning("vc_runtime_sidecar_write_failed", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - the contract: never raise to the caller
        _log.warning("vc_runtime_provision_failed", error_type=type(exc).__name__, error=str(exc))
        with contextlib.suppress(OSError):
            (config_dir / _VCRT_FAILED_SENTINEL).touch()
        return VcRuntimeResult("failed", f"{type(exc).__name__}: {exc}")

    with contextlib.suppress(OSError):
        (config_dir / _VCRT_FAILED_SENTINEL).unlink(missing_ok=True)
    _activate_vc_runtime_dirs(config_dir, platform, system_dir)
    _log.info("vc_runtime_provisioned", dest=str(dest_dir), tag=tag, sha256=digest[:12])
    placed = [n for n in (*_vcrt.VC_RUNTIME_DLLS, *_vcrt.PDF_ONLY_DLLS) if n in digests]
    absent = [n for n in _vcrt.PDF_ONLY_DLLS if n not in digests]
    detail = f"{', '.join(placed)} placed in {dest_dir}"
    if absent:
        # Not an error: the engine release this build pins predates the one that ships it.
        # The base pair is enough for everything but the PDF stack (nexus-vyy65).
        detail += f"; {', '.join(absent)} was not in that bundle (PDF support needs it or Microsoft's redistributable)"
    return VcRuntimeResult("provisioned", detail, dest_dir)
