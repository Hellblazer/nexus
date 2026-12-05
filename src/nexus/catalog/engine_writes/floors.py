# SPDX-License-Identifier: AGPL-3.0-or-later
"""Engine capability floors the client checks before a write the engine would otherwise drop or refuse.

Each floor is a hand-kept minimum engine version (``None`` until the engine tag that carries the feature is cut),
an error class, and a ``require_*`` function that asks the cached ``GET /version`` probe first. An UNKNOWN answer
refuses. The module sits in this subpackage because ``nexus/catalog/`` is at its module cap (RDR-254)."""
from __future__ import annotations

from typing import Any

import structlog

_log = structlog.get_logger(__name__)


#: RDR-243: the first engine release that carries the catalog sensitivity changeset and route. HAND-KEPT:
#: ``None`` until the engine tag that carries it is cut (nexus-rfvyy.6.8 records the value to fill in); the
#: refusal text says "not yet released" while it is ``None``. Not a gate: the probe is the gate.
CATALOG_SENSITIVITY_MIN_ENGINE_VERSION: tuple[int, int, int] | None = None


class CatalogSensitivityUnsupportedError(RuntimeError):
    """A ``--sensitive`` write was refused because the engine did not confirm ``catalog_sensitivity_supported``."""


def require_catalog_sensitivity(cat: Any, *, what: str = "a sensitive write") -> None:
    """Refuse *what* unless *cat*'s engine advertises ``catalog_sensitivity_supported`` as a JSON ``true``.

    Called before the register call of every ``--sensitive`` write path and before ``nx catalog sensitive``'s
    route call (RDR-243 Technical Design item 3): an engine without the column would drop the flag without an
    error, so the user would believe a document was protected that is not. An UNKNOWN answer refuses: a probe
    that failed, an edge that trimmed ``/version``, or a handle with no probe at all.
    """
    probe = getattr(cat, "catalog_sensitivity_probe", None)
    supported, version = False, ""
    if callable(probe):
        try:
            supported, version = probe()
        except Exception as exc:  # noqa: BLE001 - an unreadable probe is an unknown answer, which refuses
            _log.warning("http_catalog_client.sensitivity_probe_failed", error=str(exc))
    if supported is True:
        return
    if not version:
        raise CatalogSensitivityUnsupportedError(
            f"{what} refused: could not confirm that the engine supports document sensitivity "
            f"(GET /version gave no answer or no catalog_sensitivity_supported key). Nothing was written."
        )
    floor = (
        ".".join(map(str, CATALOG_SENSITIVITY_MIN_ENGINE_VERSION))
        if CATALOG_SENSITIVITY_MIN_ENGINE_VERSION is not None
        else "not yet released (RDR-243 Phase 1)"
    )
    raise CatalogSensitivityUnsupportedError(
        f"{what} refused: engine {version} does not support document sensitivity; minimum engine version: "
        f"{floor}. An engine without it would drop the flag silently. Nothing was written."
    )


#: RDR-254: the first engine release that carries ``POST /v1/catalog/documents/move`` and ``/owners/move`` and
#: advertises ``catalog_move_supported`` on ``GET /version``: engine-service-v0.1.199 (254-P5-S1; it carries P1's
#: 5476be38d..60f7d84da). HAND-KEPT; the refusal text says "not yet released" if it is ever ``None`` again.
#: Not a gate: the probe is the gate.
CATALOG_MOVE_MIN_ENGINE_VERSION: tuple[int, int, int] | None = (0, 1, 199)


class CatalogMoveUnsupportedError(RuntimeError):
    """A ``nx catalog owners --execute move`` call was refused because the engine did not confirm ``catalog_move_supported``."""


def require_catalog_move(cat: Any, *, what: str = "a catalog move") -> None:
    """Refuse *what* unless *cat*'s engine advertises ``catalog_move_supported`` as a JSON ``true``.

    Called before any move route call (RDR-254): an engine without the routes answers 404, and a half-confirmed
    engine must not be sent a write. An UNKNOWN answer refuses: a probe that failed, an edge that trimmed
    ``/version``, or a handle with no probe at all.
    """
    probe = getattr(cat, "catalog_move_probe", None)
    supported, version = False, ""
    if callable(probe):
        try:
            supported, version = probe()
        except Exception as exc:  # noqa: BLE001 - an unreadable probe is an unknown answer, which refuses
            _log.warning("engine_floors.move_probe_failed", error=str(exc))
    if supported is True:
        return
    if not version:
        raise CatalogMoveUnsupportedError(
            f"{what} refused: could not confirm that the engine supports catalog moves "
            f"(GET /version gave no answer or no catalog_move_supported key). Nothing was written."
        )
    floor = (
        ".".join(map(str, CATALOG_MOVE_MIN_ENGINE_VERSION))
        if CATALOG_MOVE_MIN_ENGINE_VERSION is not None
        else "not yet released (RDR-254 Phase 1)"
    )
    raise CatalogMoveUnsupportedError(
        f"{what} refused: engine {version} does not support catalog moves; minimum engine version: "
        f"{floor}. Nothing was written."
    )


#: RDR-229 P3.8: the first engine release that registers a collection with no name, minting its ``collection_id``
#: and its label ``c<id>`` and answering the registered row: engine-service-v0.1.201, the provisional Phase 3 cut.
#: HAND-KEPT. Not a gate: the engine lists no ``/version`` flag for it, so a nameless registration is sent and only
#: a 409 asks :func:`explain_mint_refusal` which engine answered it.
COLLECTION_MINT_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 201)


class CollectionMintUnsupportedError(RuntimeError):
    """A nameless collection registration was refused by an engine older than the release that mints labels."""


def explain_mint_refusal(
    cat: Any, exc: BaseException, *, what: str = "registering a collection by its attributes",
) -> None:
    """Raise :class:`CollectionMintUnsupportedError` (from *exc*) when *cat*'s engine is older than the mint, else return.

    An engine that predates the mint answers a nameless registration with an opaque 409, and so does one that mints
    and refuses (a minted label collision past its bound, a sequence behind the data, a live tuple held by another
    row). The caller therefore asks only after a 409, and the answer is the engine's ``release_version`` through *cat*'s
    cached ``GET /version`` probe (``engine_release_version``). Only a release the probe PARSES and finds below
    :data:`COLLECTION_MINT_MIN_ENGINE_VERSION` raises. A tree-built engine carries ``release_version: null`` and is
    newer than any release; a probe that failed says nothing; both return, and the caller re-raises the 409 as it was.
    """
    from nexus.engine_version import parse_engine_version  # noqa: PLC0415 — stdlib-only leaf, deferred with the rest of this module's imports

    probe = getattr(cat, "engine_release_version", None)
    raw = ""
    if callable(probe):
        try:
            raw = probe()
        except Exception as probe_exc:  # noqa: BLE001 - an unreadable probe is an unknown answer, which leaves the 409 as it was
            _log.warning("engine_floors.mint_probe_failed", error=str(probe_exc))
    parsed = parse_engine_version(raw)
    if parsed is None or parsed >= COLLECTION_MINT_MIN_ENGINE_VERSION:
        return
    floor = ".".join(map(str, COLLECTION_MINT_MIN_ENGINE_VERSION))
    raise CollectionMintUnsupportedError(
        f"{what} refused: engine {raw} does not mint collection labels; minimum engine version: {floor}. "
        "Upgrade the engine to that release or newer. Nothing was written."
    ) from exc


#: RDR-229 P4.3 (nexus-p2m1x.37, Sam 2026-12-05): the first engine release whose ``POST /v1/vectors/reembed/plan`` and ``/jobs`` take the optional
#: ``model_version`` field (a positive integer, the version a registered target gets), and whose job row records its source's model. An older engine
#: answers 400 to the field, so ``HttpVectorClient.reembed_plan`` and ``reembed_start`` send it only to an engine whose ``GET /version``
#: ``release_version`` is at or above this; to any other (below it, unreadable, or a tree-built engine with a null release) they send the body they
#: always sent and the engine reads the ``v<n>`` off the target name the client minted. HAND-KEPT and PROVISIONAL: the engine tag is not cut, so this
#: is the next tag after engine-service-v0.1.207 (the wire ledger names it ``engine-service-vNEXT``); set it to the tag that carries the change when the
#: engine is cut. A floor above the carrying tag only withholds the field (the fallback still works); one below it sends a field the engine 400s.
REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 208)
