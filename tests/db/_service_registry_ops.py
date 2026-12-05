# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registry operations for the T2 store integration tests that run against a service (RDR-229 P4.0, nexus-p2m1x.34).

A fresh service has latched gate 3, so a T2 store's collection must be registered before a row is written for it, and a rename
starts in the registry. Kept out of ``_service_fixture.py``, which is over its size cap."""
from __future__ import annotations

import os


def register_collections(base_url: str, token: str, *names: str) -> None:
    """Register *names* in the registry of the service at *base_url*, under *token*'s tenant (the engine registers nothing on a write).

    ``NX_LOCAL=1`` is pinned for the derivation window so the attributes are the local ONNX engine's bge-768 profile."""
    saved = {k: os.environ.get(k) for k in ("NX_LOCAL", "NX_SERVICE_URL", "NX_SERVICE_TOKEN")}
    os.environ.update(NX_LOCAL="1", NX_SERVICE_URL=base_url, NX_SERVICE_TOKEN=token)
    try:
        from nexus.corpus import ensure_collection_registered  # noqa: PLC0415 — deferred: heavy import

        for name in names:
            ensure_collection_registered(name)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def rename_in_registry(base_url: str, token: str, old: str, new: str, tenant: str = "default") -> dict[str, int]:
    """Rename *old* to *new* in the registry (RDR-229 P3.7 / P4.0: a fresh service has latched gate 3, so the registry's one-row
    rename is where a rename starts, and a T2 store's own ``rename_collection`` after it is the no-op that checks the label moved)."""
    from nexus.catalog.http_catalog_client import HttpCatalogClient  # noqa: PLC0415 — deferred: heavy import

    with HttpCatalogClient(base_url=base_url, tenant=tenant, _token=token) as cat:
        return cat.rename_collection_cascade(old, new)
