# SPDX-License-Identifier: AGPL-3.0-or-later
"""cloud_leg.ROUTE_MAP: a wire-ledger route -> the client Step that exercises it. Kept beside cloud_leg.py to hold it
under its file-size cap; cloud_leg loads this module by path and passes in its Step class and the snippets module."""

from __future__ import annotations

from typing import Any


def build(Step: Any, _routes: Any) -> dict[str, Any]:
    """The route map, built from cloud_leg's Step and the cloud_leg_route_snippets module."""
    return {
        # nexus-hczdo.2.1: the data credential's `gone`, probed with a verdict for an identity that does not exist (nothing is recorded).
        "POST /v1/identity/{id}/gone": Step("route-identity-gone", "py", ["-c", _routes.IDENTITY_GONE_PROBE], identity=True,
                                             needs=["identity"], expect_stdout='"unknown_identity"',
                                             expect_route="/v1/identity/{id}/gone"),
        # nexus-gs54o: the data credential's own-seat rename, probed on a name no seat holds (nothing is renamed).
        "POST /v1/identity/rename": Step("route-identity-rename", "py", ["-c", _routes.IDENTITY_RENAME_PROBE], identity=True,
                                         needs=["identity"], expect_stdout='"unknown_name"',
                                         expect_route="/v1/identity/rename"),
        # RDR-229 P4.1 A8 (nexus-p2m1x.35): `nx collection list` reads the stats rows, which now carry collection_id and superseded_by_id.
        "GET /v1/vectors/stats": Step("route-vectors-stats", "nx", ["collection", "list"], expect_route="/v1/vectors/stats"),
        "GET /v1/catalog/docs/by-scheme": Step("route-docs-by-scheme", "nx", ["doctor", "--check-references"],
                                               expect_route="/v1/catalog/docs/by-scheme"),
        "GET /v1/catalog/docs/by-meta": Step("route-docs-by-meta", "nx", ["catalog", "list", "--meta", "cloudleg=@run@", "--json"],
                                             expect_route="/v1/catalog/docs/by-meta"),
        "GET /v1/catalog/docs/by-author": Step("route-docs-by-author", "py", ["-c", _routes.BY_AUTHOR],
                                               expect_route="/v1/catalog/docs/by-author"),
        "GET /v1/catalog/sensitive/locators": Step("route-sensitive-locators", "py", ["-c", _routes.LOCATORS],
                                                   expect_route="/v1/catalog/sensitive/locators"),
        "GET /v1/catalog/collections/for_tuple": Step("route-collections-for-tuple", "py", ["-c", _routes.FOR_TUPLE],
                                                      expect_route="/v1/catalog/collections/for_tuple"),
        # nexus-k5dzn: the any-word, tag-filtered T1 search; the core scratch-put entry carries the label and the tag `cloudleg`.
        "POST /v1/t1/search": Step("route-t1-search-tags", "nx", ["scratch", "search", "@label@ scratch", "--tags", "cloudleg", "--n", "5"],
                                   needs=["scratch_id"], expect_stdout="@label@", expect_route="/v1/t1/search"),
        # RDR-252 (nexus-igea9): /v1/tuples/out refuses a client write of from=engine on board/ci (403 reserved_dim);
        # the probe is an ordinary client write, which must still land.
        "POST /v1/tuples/out": Step("route-tuples-out", "nx", ["tuple", "out", "mailbox/@identity@", "--key", "to=@identity@",
                                                               "--dim", "from=@identity@", "--dim", "kind=cloudleg",
                                                               "--nonce", "@label@-out", "--body", "@label@"],
                                    identity=True, needs=["identity"], expect_route="/v1/tuples/out"),
        "POST /v1/tuples/ack": Step("route-tuples-ack", "py", ["-c", _routes.TUPLE_ACK], identity=True, needs=["identity"],
                                    expect_route="/v1/tuples/ack"),
        # RDR-268 Step 3 (nexus-c6t9v.1.8): the owner-only mailbox read; the probe is the owner's own read and a refused aim at another mailbox.
        "POST /v1/tuples/mailbox_peek": Step("route-tuples-mailbox-peek", "py", ["-c", _routes.MAILBOX_PEEK], identity=True,
                                             needs=["identity"], expect_stdout="subspace in the body refused 400",
                                             expect_route="/v1/tuples/mailbox_peek"),
        # RDR-252 (nexus-igea9.4): the registry listing names a template's retention_by_suffix (board-ci's --owner, 35 days).
        "GET /v1/tuples/registry": Step("route-tuples-registry", "nx", ["tuple", "templates"],
                                        expect_route="/v1/tuples/registry"),
        "GET /v1/catalog/uri_segment_census": Step("route-uri-segment-census", "py", ["-c", _routes.URI_SEGMENTS],
                                                   expect_route="/v1/catalog/uri_segment_census"),
        "GET /v1/catalog/rdr229_completion_counts": Step("route-rdr229-completion-counts", "py", ["-c", _routes.COMPLETION_COUNTS],
                                                         expect_route="/v1/catalog/rdr229_completion_counts"),
        "POST /v1/catalog/collections/upsert": Step("route-collections-upsert", "py", ["-c", _routes.COLLECTION_UPSERT],
                                                    expect_route="/v1/catalog/collections/upsert"),
        # RDR-229 P3.1 (nexus-p2m1x.17): the completion check's report and the typed 422 of the dual write; P3.11 (nexus-p2m1x.31): the restore marker's relabel keys.
        "GET /v1/tenant/import-marker": Step("route-tenant-import-marker", "py", ["-c", _routes.IMPORT_MARKER],
                                             expect_route="/v1/tenant/import-marker"),
        "GET /v1/admin/storage": Step("route-admin-storage", "py", ["-c", _routes.ADMIN_STORAGE], expect_route="/v1/admin/storage"),
        # nexus-enew7: the doctor's held-canary read of `canary_indexes` (operator-only; a tenant credential's refusal still counts).
        "GET /v1/admin/chunks-leaves": Step("route-admin-chunks-leaves", "py", ["-c", _routes.CHUNKS_LEAVES],
                                            expect_route="/v1/admin/chunks-leaves"),
        "GET /v1/status": Step("route-engine-status", "py", ["-c", _routes.ENGINE_STATUS], expect_route="/v1/status"),
        "POST /v1/catalog/doc/register": Step("route-doc-register-unregistered", "py", ["-c", _routes.DOC_REGISTER_UNREGISTERED],
                                              expect_route="/v1/catalog/doc/register",
                                              expect_stdout="refused the unregistered collection with 422"),
        "GET /v1/catalog/collections/list": Step("route-collections-list", "py", ["-c", _routes.COLLECTIONS_LIST],
                                                 expect_route="/v1/catalog/collections/list"),
        "GET /v1/catalog/collections/get": Step("route-collections-get", "py", ["-c", _routes.COLLECTIONS_GET],
                                                expect_route="/v1/catalog/collections/get"),
        "POST /v1/catalog/import/collection": Step("route-import-collection", "py", ["-c", _routes.IMPORT_COLLECTION_REFUSES_AN_ID],
                                                   expect_route="/v1/catalog/import/collection",
                                                   expect_stdout="collection_id refused 400"),
        "POST /v1/taxonomy/assignments/prune_projection": Step("route-prune-projection", "py", ["-c", _routes.PRUNE_PROJECTION],
                                                               expect_route="/v1/taxonomy/assignments/prune_projection",
                                                               expect_stdout="match=bogus refused 400"),
        **{route: Step(name, "py", ["-c", code], expect_route=route.split(" ", 1)[1], expect_stdout=stdout)
           for route, (name, code, stdout) in {**_routes.LABEL_RULE_RENAME_PROBES, **_routes.GC_PROBES, **_routes.RETIRING_BY_ID_PROBES, **_routes.MOVE_ROUTE_PROBES, **_routes.ROW14_PROBES, **_routes.REEMBED_PROBES, **_routes.R7_READ_PROBES, **_routes.NOTICE_PROBES}.items()},  # nexus-n3hhc, its class; P3.5a gc; rows 15-16 by id; P3.5c moves; row 14
    }
