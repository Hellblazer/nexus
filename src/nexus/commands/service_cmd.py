# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx service`` — storage-service administration (RDR-152 bead nexus-gmiaf.32.3).

The ``nx service token`` subgroup manages the bridge token lifecycle: issue, rotate
(zero-downtime overlap), revoke, and list. All SQL runs in the Java service; this is the
thin client surface. Minted tokens are shown ONCE; only their hash is stored.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import click
import httpx
import structlog

from nexus.db.engine_errors.resend_rules import outcome_is_unknown
from nexus.db.t2.http_token_store import HttpTokenStore

_log = structlog.get_logger(__name__)


@click.group()
def service() -> None:
    """Administer the storage service."""


@service.command("probe", epilog="\b\nThe managed service's URL, used when neither --url nor NX_SERVICE_URL is set:\nhttps://api.conexus-nexus.com")
@click.option(
    "--url",
    "url",
    default=None,
    help="Managed service base URL. Defaults to NX_SERVICE_URL, then to the managed service (URL at the end of this help).",
)
def probe(url: str | None) -> None:
    """Probe a managed nexus service for reachability + version compatibility.

    Cloud-mode capability check: GETs the unauthenticated ``/version``
    handshake and FAILS LOUD with a remedy when the service is unreachable or
    incompatible. Performs no Postgres connection — this is the HTTPS client
    contract only.
    """
    from nexus._log_safe_url import ServiceUrlUserinfoError  # noqa: PLC0415 — deferred, same reason
    from nexus.db.managed_endpoint import (  # noqa: PLC0415 — circular-dep avoidance; managed_endpoint imports config
        ManagedServiceError,
        probe_managed_service,
        resolve_managed_endpoint,
    )

    try:
        base = url or resolve_managed_endpoint(require_token=False)[0]
        caps = probe_managed_service(base_url=base)
    except (ManagedServiceError, ServiceUrlUserinfoError) as exc:
        # ServiceUrlUserinfoError (nexus-ujbf8): the message names the source
        # and the repair, never the URL.
        raise click.ClickException(str(exc)) from exc

    click.echo(f"✓ managed nexus service reachable: {caps.base_url}")
    click.echo(f"  release_version: {caps.release_version}")
    click.echo(f"  app_version:     {caps.app_version}")
    click.echo(f"  embedding_mode:  {caps.embedding_mode}")
    if caps.embedding_models:
        click.echo(f"  models:         {', '.join(caps.embedding_models)}")
    if caps.schema_latest_id:
        click.echo(
            f"  schema:         {caps.schema_latest_id} "
            f"({caps.schema_changeset_count} changesets)"
        )


@service.group("token")
def token_group() -> None:
    """Manage service bearer tokens (issue / rotate / revoke / list)."""


def _print_issued(result: dict[str, object]) -> None:
    click.echo(f"Tenant: {result['tenant']}")
    scope = result.get("scope")
    if scope:
        click.echo(f"Scope: {scope}")
    click.echo("Token (shown once — store it now):")
    click.echo(str(result["token"]))


@contextmanager
def token_write(command: str, *, mints: bool = True) -> Iterator[None]:
    """Say what to check when the reply to a token or tenant write was lost. The client does not send it again
    (nexus-lyfv5). *mints*: the command returns a token value, which only that reply carried."""
    try:
        yield
    except httpx.TransportError as exc:
        if not outcome_is_unknown(exc):
            raise
        raise click.ClickException(
            f"{command}: outcome unknown, check nx service token list (the reply was lost: {type(exc).__name__})."
            + (" A new token's value cannot be shown again: revoke it and issue another." if mints else "")
        ) from exc


@token_group.command("issue")
@click.option("--tenant", required=True, help="Tenant to bind the token to.")
@click.option("--label", default=None, help="Optional human-readable label.")
@click.option("--ttl", "ttl_seconds", type=int, default=None,
              help="Optional lifetime in seconds (default: no expiry).")
@click.option("--scope", type=click.Choice(["tenant", "mint", "mint-locked", "board-ci", "board-read"]), default=None,
              help="Token scope: default 'tenant'; 'mint' issues the "
                   "cross-tenant data-token mint credential (operator/root bearer required); "
                   "'mint-locked' issues a tenant-bound mint credential that may only mint "
                   "data tokens for the tenant it is bound to. "
                   "'board-ci' issues a credential that may ONLY call "
                   "POST /v1/tuples/out to write the board/ci/<topic> template — the "
                   "narrow scope CI board-status posting needs instead of a full "
                   "tenant token; issuable by the operator or by a tenant for itself. "
                   "'board-read' issues a read-only credential: it may ONLY GET "
                   "/v1/memory/list, /get and /all for the threads and asks projects "
                   "(what `nx ask list` reads), and POST /v1/tuples/rd and /wait on the "
                   "notice/memory/threads and notice/memory/asks subspaces (the write "
                   "notices of those two projects) and the session/state subspace "
                   "(the session board; two parked calls at a time), "
                   "same issuing rule as board-ci. "
                   "'data' tokens are minted only by POST /v1/data-tokens/mint, never issued here.")
def issue(tenant: str, label: str | None, ttl_seconds: int | None, scope: str | None) -> None:
    """Issue a new bound token for TENANT. Printed once; only the hash is stored."""
    with HttpTokenStore() as store, token_write("token issue"):
        result = store.issue_token(tenant, label, ttl_seconds, scope)
    _log.info("service.token.issue", tenant=tenant, label=label, ttl_seconds=ttl_seconds,
              scope=scope)
    _print_issued(result)


@token_group.command("rotate")
@click.option("--tenant", required=True, help="Tenant whose tokens to rotate.")
@click.option("--grace", "grace_seconds", type=int, default=None,
              help="Overlap window in seconds before old tokens expire (service default: 300).")
@click.option("--scope", type=click.Choice(["tenant", "mint", "mint-locked", "board-ci", "board-read"]), default=None,
              help="Rotate only tokens of this scope, leaving the tenant's other-scoped "
                   "tokens untouched. Required when the tenant holds live "
                   "tokens of more than one scope — the engine refuses (409) rather than "
                   "silently collapsing a mixed set to one arbitrary scope. Omit when the "
                   "tenant holds exactly one scope (or none yet); the rotated scope is "
                   "then whatever that one scope is.")
def rotate(tenant: str, grace_seconds: int | None, scope: str | None) -> None:
    """Rotate TENANT's tokens with zero downtime.

    Issues a new token and sets the previous live tokens to expire after the grace
    window, so both are valid during the overlap. Running clients pick up the new token
    by rediscovering the lease the storage-service supervisor publishes; they do not need
    a restart and will not see 401s during the window.
    """
    with HttpTokenStore() as store, token_write("token rotate"):
        try:
            result = store.rotate_token(tenant, grace_seconds, scope)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                try:
                    body = exc.response.json()
                except ValueError:
                    body = {}
                scopes = body.get("scopes")
                scopes_str = ", ".join(scopes) if scopes else "multiple scopes"
                raise click.ClickException(
                    f"Tenant '{tenant}' holds live tokens of {scopes_str}; pass "
                    "--scope to rotate one scope at a time. Nothing was rotated."
                ) from exc
            raise
    _log.info("service.token.rotate", tenant=tenant, grace_seconds=grace_seconds, scope=scope)
    click.echo(f"Rotated tokens for tenant '{tenant}'. Old tokens remain valid through the grace window.")
    _print_issued(result)


@token_group.command("revoke")
@click.argument("selector")
def revoke(selector: str) -> None:
    """Revoke a token by full hash or a unique hash prefix (SELECTOR).

    Revocation is immediate on the storage service that handles the request (its auth
    cache is invalidated in-process). For any other reader, revocation propagates within
    the AuthFilter token-cache TTL bound (default 30s).
    """
    with HttpTokenStore() as store, token_write("token revoke", mints=False):
        result = store.revoke_token(selector)
    if result.get("revoked"):
        _log.info("service.token.revoke", token_hash=result.get("token_hash"))
        click.echo(f"Revoked token {result.get('token_hash')}.")
    else:
        raise click.ClickException(f"No unique token matched selector: {selector!r}")


@token_group.command("list")
@click.option("--tenant", default=None, help="Filter to one tenant (default: all).")
def list_tokens(tenant: str | None) -> None:
    """List service tokens (id / tenant / label / status / created / expires / revoked).

    Never prints the raw token — only its hash. Use the 12-char id prefix with
    ``nx service token revoke``.
    """
    with HttpTokenStore() as store:
        rows = store.list_tokens(tenant)
    if not rows:
        click.echo("No tokens.")
        return
    click.echo(f"{'ID':<14}{'TENANT':<20}{'STATUS':<10}{'LABEL':<20}{'EXPIRES':<28}REVOKED")
    for row in rows:
        token_hash = str(row.get("token_hash", ""))
        click.echo(
            f"{token_hash[:12]:<14}"
            f"{str(row.get('tenant', '')):<20}"
            f"{str(row.get('status', '')):<10}"
            f"{str(row.get('label') or ''):<20}"
            f"{str(row.get('expires_at') or '-'):<28}"
            f"{row.get('revoked_at') or '-'}"
        )
