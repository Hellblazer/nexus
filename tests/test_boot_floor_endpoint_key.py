# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35: the boot-floor mark is keyed by the endpoint, and every client names the endpoint the same way.

The doctor guard (``gateway_backoff.note_boot_floor_from_status``) resolves the engine with ``resolve_service_endpoint_with_evidence_gate``
and marks that URL; the vector client and the T2 stores read the mark under the URL THEY resolved. A client that spells the URL another way
(a different host, a lease URL where the environment names one) never sees the mark and waits its whole window. These tests drive the three
REAL resolvers (no fake of the resolution) under each environment shape and assert the key is one.
"""
from __future__ import annotations

import pytest

import nexus.db.gateway_backoff as gb
import nexus.db.http_vector_client as hvc
import nexus.db.service_endpoint as se

_LEASE = ("http://127.0.0.1:6001", "lease-token")

#: (id, env, lease) — lease ``None`` is no supervisor lease at all.
_CONFIGS = [
    ("url", {"NX_SERVICE_URL": "http://127.0.0.1:5001", "NX_SERVICE_TOKEN": "t"}, None),
    ("url-trailing-slash", {"NX_SERVICE_URL": "http://127.0.0.1:5001/", "NX_SERVICE_TOKEN": "t"}, None),
    ("https-443-trailing-slash", {"NX_SERVICE_URL": "https://engine.example:443/", "NX_SERVICE_TOKEN": "t"}, None),
    ("host-port-token", {"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": "5002", "NX_SERVICE_TOKEN": "t"}, None),
    ("port-token", {"NX_SERVICE_PORT": "5003", "NX_SERVICE_TOKEN": "t"}, _LEASE),
    ("lease-only", {}, _LEASE),
    ("host-token-port-from-lease", {"NX_SERVICE_HOST": "localhost", "NX_SERVICE_TOKEN": "t"}, _LEASE),
    ("port-token-ipv6-lease-host", {"NX_SERVICE_PORT": "5004", "NX_SERVICE_TOKEN": "t"}, ("http://[::1]:6002", "lease-token")),
]


def _mixin_url() -> str:
    from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin

    class _Store(RefreshableHttpStoreMixin):
        pass

    return _Store()._base_url


@pytest.mark.parametrize(("env", "lease"), [pytest.param(e, l, id=i) for i, e, l in _CONFIGS])
def test_every_resolver_names_the_engine_by_one_key(monkeypatch, env, lease) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(se, "discover_lease", lambda: lease if lease is not None else (None, None))
    monkeypatch.setattr(hvc, "_lease_cache", None)

    gate = se.resolve_service_endpoint_with_evidence_gate()[0]
    vector = hvc._resolve_endpoint()[0]
    t2 = _mixin_url()

    assert gb._key(gate) == gb._key(vector) == gb._key(t2), f"gate={gate!r} vector={vector!r} t2={t2!r}"
    # and the mark the doctor sets under the gate's key is the one each client reads
    assert gb.note_boot_floor_from_status({"boot_floor": {"held": False, "missing": ["gate3_latch"]}}) is True
    assert gb.boot_floor_seen(vector) and gb.boot_floor_seen(t2)
