# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small stateful fake of the engine's catalog routes the link generators touch.

Shared by ``test_link_generator_service_mode.py`` and
``test_link_generator_scoped_reads.py`` (RDR-193 Step 7, nexus-u5m5g.8). Both drive a REAL
``HttpCatalogClient`` over this fake server, so a request count is a count of HTTP requests, not
of calls into a mock.

Routes (wire-faithful to ``CatalogHandler.java`` / ``CatalogLinksHandler.java`` /
``CatalogLinksRepository.java``): GET ``/list`` (the plain content_type and unfiltered branches and
the combined owner / content_type / source_uri_prefix branch), ``/show``, ``/owners/show``,
``/owners/list``, ``/link_query``; POST ``/link``, ``/unlink``, ``/resolve_many``,
``/links/upsert_many``, ``/links/same_content`` and ``/import/link``; any other POST is the engine's 404.

Every request is recorded in ``State.requests`` as ``(method, op, params-or-body)``, so a test can
count requests per route.

The fake holds the engine's ``catalog_links`` schema (nexus-clfse.3): every link it stores goes through
``State.insert_link``, which refuses what the table refuses (a NULL in a NOT NULL column, an endpoint no document names,
``ConstraintViolation``) and answers a repeated (from, to, link_type) as ``ON CONFLICT`` does. ``LINK_CONSTRAINTS`` ledgers
each constraint the changelogs put on the table, and ``tests/db/test_fake_engine_constraint_parity.py`` fails when the
engine gains one the ledger does not name. ``/link`` answers the engine's 400 ``dangling_endpoint`` and 409 class-23 bodies.
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from nexus.db.fake_engine.constraints import FOREIGN_KEY, UNIQUE, ConstraintLedger, ConstraintViolation, key, require_not_null

MAX_BATCH = 1000

LINK_TABLE = "catalog_links"
#: The columns ``catalog_links`` declares NOT NULL that a link row carries here (``tenant_id`` and ``created_at`` are waived below).
_LINK_NOT_NULL = ("from_tumbler", "to_tumbler", "link_type", "created_by")
_FK_FROM = "fk_catalog_links_from_document"
_FK_TO = "fk_catalog_links_to_document"
_UNIQUE = "catalog_links_unique"


def _link_ledger() -> ConstraintLedger:
    enforced = {key(LINK_TABLE, "notnull", c): "a row with None in the column is refused 23502" for c in _LINK_NOT_NULL}
    waived = {
        key(LINK_TABLE, "notnull", "tenant_id"): "the fake is one tenant: rows carry no tenant_id",
        key(LINK_TABLE, "notnull", "created_at"): (
            "a caller may send created_at, but the engine's INSERT stores createdAtOrNow(...) (the parsed value, else now), "
            "never NULL, and an unparseable value is no NULL either (the handler maps no 400 for it); the fake stores no created_at"),
        key(LINK_TABLE, "pk", "catalog_links_pk"): (
            "(tenant_id, id): id is a BIGSERIAL the engine assigns and no route takes one from a caller; "
            "the fake keeps links in a list with no id"),
    }
    defines: dict[str, str] = {}

    def enforce(kind: str, name: str, does: str, definition: str) -> None:
        enforced[key(LINK_TABLE, kind, name)] = does
        defines[key(LINK_TABLE, kind, name)] = definition

    enforce("unique", _UNIQUE,
            "one row per (from, to, link_type): a plain INSERT of a second is refused 23505, /link upserts it "
            "(ON CONFLICT DO UPDATE: spans replaced, created_by kept, metadata folded) and import/link, upsert_many and "
            "same_content leave it (DO NOTHING)",
            "UNIQUE (tenant_id, from_tumbler, to_tumbler, link_type)")
    for name, column in ((_FK_FROM, "from_tumbler"), (_FK_TO, "to_tumbler")):
        enforce("fk", name,
                f"a link whose {column} names no document is refused 23503; State.remove_document cascades (ON DELETE CASCADE). "
                "No route renames a tumbler, so ON UPDATE CASCADE has nothing to cascade; a tombstoned document is not modelled",
                f"FOREIGN KEY (tenant_id, {column}) REFERENCES nexus.catalog_documents (tenant_id, tumbler) "
                "ON DELETE CASCADE ON UPDATE CASCADE")
    return ConstraintLedger("tests/catalog/_link_engine_fake.py State", (LINK_TABLE,), enforced, waived, defines)


#: What this fake owes the engine's ``catalog_links`` table (nexus-clfse.3).
LINK_CONSTRAINTS: ConstraintLedger = _link_ledger()


class State:
    """Server-side fixture state (documents, links, owners) and the request log, reset per test."""

    documents: dict[str, dict[str, Any]] = {}
    links: list[dict[str, Any]] = []
    owners: dict[str, dict[str, Any]] = {}
    #: every request, in order: (method, op, query params as a dict of lists, or the JSON body)
    requests: list[tuple[str, str, Any]] = []

    @classmethod
    def reset(cls) -> None:
        cls.documents = {}
        cls.links = []
        cls.requests = []
        # Default repo owner for the "1.1" prefix every fixture tumbler sits under. ``repo_root`` is
        # empty because most documents in the service-mode file carry an ABSOLUTE file_path, which
        # resolve_path returns before consulting repo_root; a test needing the relative-path
        # recombination (or the engine's path-endpoint identity arm) calls set_owner() with one.
        cls.owners = {
            "1.1": {
                "tumbler_prefix": "1.1", "owner_type": "repo", "name": "fake-repo",
                "repo_root": "", "repo_hash": "", "head_hash": "",
            },
        }

    @classmethod
    def set_owner(cls, tumbler_prefix: str, **fields: Any) -> None:
        base = dict(cls.owners.get(tumbler_prefix) or {})
        base.setdefault("tumbler_prefix", tumbler_prefix)
        base.setdefault("owner_type", "repo")
        base.setdefault("repo_root", "")
        base.update(fields)
        cls.owners[tumbler_prefix] = base

    @classmethod
    def add_document(cls, tumbler: str, **fields: Any) -> str:
        base: dict[str, Any] = {
            "tumbler": tumbler, "title": tumbler, "content_type": "", "file_path": "",
            "source_uri": "", "chunk_count": 0, "head_hash": "", "metadata": {},
            "source_mtime": 0.0, "bib_year": 0, "bib_authors": "", "bib_venue": "",
            "bib_citation_count": 0,
        }
        base.update(fields)
        cls.documents[tumbler] = base
        return tumbler

    @classmethod
    def remove_document(cls, tumbler: str) -> None:
        """Delete a document; its links on either side go with it (``ON DELETE CASCADE`` on both foreign keys)."""
        cls.documents.pop(tumbler, None)
        cls.links = [lnk for lnk in cls.links if tumbler not in (lnk["from_tumbler"], lnk["to_tumbler"])]

    @classmethod
    def insert_link(cls, row: dict[str, Any], *, on_conflict: str | None = "update") -> bool:
        """``INSERT INTO catalog_links``: ``True`` when a row was added, ``False`` when the key was there.

        Postgres order: NOT NULL first, then the unique key, then the foreign keys (a row that conflicts is never inserted, so
        its foreign keys are not read). *on_conflict* is the statement's clause: ``"update"`` (``/link``: the spans are
        replaced, ``created_by`` is not, and ``metadata`` is folded as ``LNK_META_FOLD`` does), ``"nothing"`` (``upsert_many``, ``same_content``), or ``None`` for a plain INSERT,
        which refuses a second row for the key ``catalog_links_unique``. Raises
        :class:`~nexus.db.fake_engine.constraints.ConstraintViolation`."""
        require_not_null(LINK_TABLE, row, _LINK_NOT_NULL)
        existing = next(
            (lnk for lnk in cls.links
             if (lnk["from_tumbler"], lnk["to_tumbler"], lnk["link_type"]) == (row["from_tumbler"], row["to_tumbler"], row["link_type"])),
            None,
        )
        if existing is not None:
            if on_conflict is None:
                raise ConstraintViolation(UNIQUE, constraint=_UNIQUE, table=LINK_TABLE)
            if on_conflict == "update":
                # LNK_META_FOLD: the stored metadata merged with the new (the new wins, jsonb ||), and a second, differing,
                # non-empty creator is appended once to metadata.co_discovered_by (a non-array there is replaced)
                base = {**(existing.get("metadata") or {}), **(row.get("metadata") or {})}
                co = list(base["co_discovered_by"]) if isinstance(base.get("co_discovered_by"), list) else []
                creator = row["created_by"]
                if creator and creator != existing["created_by"] and creator not in co:
                    co.append(creator)
                existing.update({
                    "from_span": row.get("from_span", ""), "to_span": row.get("to_span", ""),
                    "metadata": {**base, "co_discovered_by": co},
                })
            return False
        for name, column in ((_FK_FROM, "from_tumbler"), (_FK_TO, "to_tumbler")):
            if row[column] not in cls.documents:
                raise ConstraintViolation(FOREIGN_KEY, constraint=name, table=LINK_TABLE)
        new = {
            "from_tumbler": row["from_tumbler"], "to_tumbler": row["to_tumbler"], "link_type": row["link_type"],
            "created_by": row["created_by"], "from_span": row.get("from_span", ""), "to_span": row.get("to_span", ""),
        }
        if row.get("metadata") is not None:
            new["metadata"] = row["metadata"]
        cls.links.append(new)
        return True

    @classmethod
    def seed_link(cls, row: dict[str, Any]) -> None:
        """Put a link in the table before a test runs: a plain INSERT, so a link the engine's schema refuses (an endpoint
        with no document, a repeat of the key, a NULL column) is refused here too and the test fails at its setup, not
        later on a fixture the engine could never hold. ``metadata`` is kept as given."""
        cls.insert_link({"from_span": "", "to_span": "", **row}, on_conflict=None)

    @classmethod
    def links_matching(cls, from_t: str, to_t: str, link_type: str) -> list[dict[str, Any]]:
        return [
            lnk for lnk in cls.links
            if (not from_t or lnk["from_tumbler"] == from_t)
            and (not to_t or lnk["to_tumbler"] == to_t)
            and (not link_type or lnk["link_type"] == link_type)
        ]

    @classmethod
    def count(cls, method: str, op: str, pred: Any = None) -> int:
        return sum(
            1 for m, o, p in cls.requests
            if m == method and o == op and (pred is None or pred(p))
        )

    @classmethod
    def lists(cls) -> list[dict[str, list[str]]]:
        return [p for m, o, p in cls.requests if m == "GET" and o == "/list"]

    @classmethod
    def posts(cls, op: str) -> list[dict[str, Any]]:
        return [p for m, o, p in cls.requests if m == "POST" and o == op]


def _doc_key(d: dict[str, Any]) -> str:
    """The same-content key: index_content_hash, else metadata.content_hash, never head_hash."""
    return d.get("index_content_hash") or (d.get("metadata") or {}).get("content_hash") or ""


def _settled_key(d: dict[str, Any]) -> str:
    meta_key = (d.get("metadata") or {}).get("content_hash") or ""
    idx = d.get("index_content_hash") or ""
    if idx and meta_key and idx != meta_key:
        return ""
    return _doc_key(d)


def _is_live_pdf(t: str) -> bool:
    d = State.documents.get(t)
    return d is not None and d.get("content_type") in ("pdf", "paper")


def _repo_uri(owner_prefix: str, file_path: str) -> str | None:
    """The source_uri the engine derives for a path under the owner's repo_root, or None when the
    owner has no root or the path leaves it (the reconcile commit's containment rule)."""
    root = (State.owners.get(owner_prefix) or {}).get("repo_root") or ""
    if not root:
        return None
    joined = os.path.normpath(os.path.join(root, file_path))
    root_n = os.path.normpath(root)
    if joined != root_n and not joined.startswith(root_n + os.sep):
        return None
    return f"file://{joined}"


def _resolve_endpoint(end: dict[str, Any]) -> tuple[str | None, str]:
    """``(tumbler, reason)``: the live document an edge endpoint names, or ``(None, reason)``.

    A path endpoint resolves by identity first (the row whose source_uri is the URI derived from the
    named owner's repo_root and the path, whichever owner registered it), then to the named owner's
    row with that file_path. An absolute path under an owner with no root, or a path that leaves the
    root, is ``no_path``."""
    if end.get("tumbler"):
        t = end["tumbler"]
        return (t, "") if t in State.documents else (None, "dangling")
    owner, file_path = end["owner"], end["file_path"]
    root = (State.owners.get(owner) or {}).get("repo_root") or ""
    if os.path.isabs(file_path) and not root:
        return None, "no_path"
    if root:
        uri = _repo_uri(owner, file_path)
        if uri is None:
            return None, "no_path"
        by_uri = [d["tumbler"] for d in State.documents.values() if d.get("source_uri") == uri]
        if by_uri:
            return sorted(by_uri)[-1], ""
    own = [
        d["tumbler"] for d in State.documents.values()
        if d["tumbler"].startswith(owner + ".") and d.get("file_path") == file_path
    ]
    if own:
        return sorted(own)[-1], ""
    return None, "no_path"


def _link_row(body: dict[str, Any]) -> dict[str, Any]:
    """The values ``upsertLink`` / ``insertImportLinkChunkUnchecked`` bind from a request row: ``CatalogRepository.s`` reads a
    non-string as null; the spans and ``created_by`` go through ``nne`` (absent is ""); ``metadata`` is a JSON object or null."""
    def text(field: str) -> str | None:
        v = body.get(field)
        return v if isinstance(v, str) else None

    meta = body.get("metadata")
    return {
        "from_tumbler": text("from_tumbler"), "to_tumbler": text("to_tumbler"), "link_type": text("link_type"),
        "created_by": text("created_by") or "", "from_span": text("from_span") or "", "to_span": text("to_span") or "",
        "metadata": meta if isinstance(meta, dict) else None,
    }


def _jnull(v: Any) -> str:
    """Java's string concatenation prints a null as ``null``."""
    return "null" if v is None else str(v)


def _edge_problem(edge: Any) -> str | None:
    """``CatalogLinksHandler.edgeProblem``: why *edge* is not a link edge, or None."""
    if not isinstance(edge, dict):
        return "must be an object"
    for side in ("from", "to"):
        end = edge.get(side)
        if not isinstance(end, dict):
            return f"'{side}' must be an object"
        by_tumbler = isinstance(end.get("tumbler"), str) and end["tumbler"].strip() != ""
        by_path = all(isinstance(end.get(k), str) and end[k].strip() != "" for k in ("owner", "file_path"))
        if end.get("tumbler") is not None and not isinstance(end["tumbler"], str):
            return f"'{side}.tumbler' must be a string"
        if not by_tumbler and not by_path:
            return f"'{side}' must be {{tumbler}} or {{owner, file_path}}"
    if not isinstance(edge.get("link_type"), str) or edge["link_type"].strip() == "":
        return "'link_type' must be a non-blank string"
    for k in ("created_by", "from_span", "to_span"):
        if edge.get(k) is not None and not isinstance(edge[k], str):
            return f"'{k}' must be a string"
    return None


class FakeLinkEngineHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def _send_json(self, body: Any, code: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length)) if length else {}

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler contract
        parsed = urlparse(self.path)
        op = parsed.path.removeprefix("/v1/catalog")
        multi = parse_qs(parsed.query)
        State.requests.append(("GET", op, multi))
        params = {k: v[0] for k, v in multi.items()}

        if op == "/list":
            self._list(multi, params)
        elif op == "/show":
            doc = State.documents.get(params.get("tumbler", ""))
            if doc is None:
                self.send_response(404)
                self.end_headers()
                return
            self._send_json(doc)
        elif op == "/owners/show":
            owner = State.owners.get(params.get("tumbler_prefix", ""))
            if owner is None:
                self.send_response(404)
                self.end_headers()
                return
            self._send_json(owner)
        elif op == "/owners/list":
            self._send_json({"owners": list(State.owners.values())})
        elif op == "/link_query":
            matches = State.links_matching(
                params.get("from_tumbler", ""), params.get("to_tumbler", ""), params.get("link_type", ""),
            )
            created_by = params.get("created_by", "")
            if created_by:
                matches = [m for m in matches if m.get("created_by") == created_by]
            offset = int(params.get("offset", 0))
            limit = int(params.get("limit", 0)) or len(matches) or 1
            matches = matches[offset:offset + limit]
            self._send_json({"links": matches, "count": len(matches)})
        else:
            self._send_json({"error": f"unknown GET op: {op}"}, 404)

    def _list(self, multi: dict[str, list[str]], params: dict[str, str]) -> None:
        docs = sorted(State.documents.values(), key=lambda d: d["tumbler"])
        owner = params.get("owner", "")
        types = [t for t in multi.get("content_type", []) if t]
        uri_prefix = params.get("source_uri_prefix", "")
        combined = bool(uri_prefix) or (bool(owner) and bool(types))
        if combined:
            out = docs
            if owner:
                out = [d for d in out if d["tumbler"].startswith(owner + ".")]
            if types:
                out = [d for d in out if d.get("content_type") in types]
            if uri_prefix:
                out = [d for d in out if d.get("source_uri", "").startswith(uri_prefix)]
            self._send_json({"documents": out, "count": len(out)})
            return
        if types:
            matched = [d for d in docs if d.get("content_type") == types[0]]
            self._send_json({"documents": matched, "count": len(matched)})
            return
        if owner:
            matched = [d for d in docs if d["tumbler"].startswith(owner + ".")]
            self._send_json({"documents": matched, "count": len(matched)})
            return
        limit = int(params.get("limit", 0)) or (len(docs) or 1)
        offset = int(params.get("offset", 0))
        page = docs[offset:offset + limit]
        self._send_json({"documents": page, "count": len(page)})

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler contract
        op = urlparse(self.path).path.removeprefix("/v1/catalog")
        body = self._read_body()
        State.requests.append(("POST", op, body))

        if op == "/link":
            self._link(body)
        elif op == "/resolve_many":
            entries = {d: State.documents[d] for d in body.get("doc_ids", []) if d in State.documents}
            self._send_json({"entries": entries})
        elif op == "/list_by_file_paths":
            # CatalogHandler.handleListByFilePaths: owner-agnostic, exact file_path, a path with no
            # live document is absent from the map
            wanted = [fp for fp in body.get("file_paths", []) if isinstance(fp, str)]
            found = {
                fp: sorted(
                    (d for d in State.documents.values() if d.get("file_path") == fp), key=lambda d: d["tumbler"],
                )
                for fp in wanted
            }
            self._send_json({"documents": {fp: docs for fp, docs in found.items() if docs}})
        elif op == "/unlink":
            gone = State.links_matching(
                body.get("from_tumbler", ""), body.get("to_tumbler", ""), body.get("link_type", ""),
            )
            State.links = [lnk for lnk in State.links if lnk not in gone]
            self._send_json({"deleted": len(gone)})
        elif op == "/links/upsert_many":
            self._upsert_many(body)
        elif op == "/links/same_content":
            self._same_content(body)
        elif op == "/import/link":
            self._import_link(body)
        else:
            # CatalogHandler's dispatch default: 404 {"error": "not found: <op>"}
            self._send_json({"error": f"not found: {op}"}, 404)

    def _import_link(self, body: dict) -> None:
        """``CatalogHandler.handleImportLink`` over ``importLinksBatch``: a body is ``{rows: [...]}`` or one row; any row with
        an endpoint that names no document refuses the WHOLE batch (400 ``dangling_endpoint`` naming the first such row's
        sides, ``requireImportLinkEndpointsExist``); the rows then insert ``ON CONFLICT DO NOTHING`` in one transaction, so
        a NOT NULL refusal (409) also leaves nothing written. Answers ``{"imported": n}`` with n the rows sent, repeats included."""
        if not body:
            self._send_json({"error": 'request body required: either {"rows": [...]} or a single row object'}, 400)
            return
        rows = body["rows"] if "rows" in body else [body]
        staged = [_link_row(r) for r in rows]
        for row in staged:
            missing = [side + "_tumbler" for side in ("from", "to") if row[side + "_tumbler"] not in State.documents]
            if missing:
                self._send_json({
                    "error": f"dangling link endpoint in import batch: {', '.join(missing)} does not resolve to any catalog "
                             f"document (from_tumbler={_jnull(row['from_tumbler'])} to_tumbler={_jnull(row['to_tumbler'])} "
                             f"link_type={_jnull(row['link_type'])}).",
                    "code": "dangling_endpoint", "missing": missing,
                }, 400)
                return
        saved = [{k: (dict(v) if isinstance(v, dict) else v) for k, v in lnk.items()} for lnk in State.links]
        try:
            for row in staged:
                State.insert_link(row, on_conflict="nothing")
        except ConstraintViolation as violation:
            State.links = saved
            self._send_json(violation.body(), 409)
            return
        self._send_json({"imported": len(rows)})

    def _link(self, body: dict) -> None:
        """``CatalogHandler.handleLink`` over ``CatalogRepository.upsertLink``: an endpoint that is no live document is the 400
        ``dangling_endpoint`` unless ``allow_dangling``; the INSERT then meets the table's constraints (a foreign key is the
        same 400, any other class-23 refusal the 409). The fake has no alias chain to resolve and no tombstone, so a live
        document is a stored one."""
        row = _link_row(body)
        allow_dangling = body.get("allow_dangling") is True or str(body.get("allow_dangling")).lower() == "true"
        if not allow_dangling:
            missing = [
                side + "_tumbler" for side in ("from", "to")
                if not (row[side + "_tumbler"] or "").strip() or row[side + "_tumbler"] not in State.documents
            ]
            if missing:
                self._dangling(missing, "does not resolve to a live catalog document", row,
                               " Pass allow_dangling=true to write the edge anyway.")
                return
        try:
            created = State.insert_link(row)
        except ConstraintViolation as violation:
            if violation.sqlstate == FOREIGN_KEY and violation.constraint in (_FK_FROM, _FK_TO):
                self._dangling(["from_tumbler" if violation.constraint == _FK_FROM else "to_tumbler"],
                               "does not resolve to any catalog document", row)
            else:
                self._send_json(violation.body(), 409)
            return
        self._send_json({"ok": True, "created": created})

    def _dangling(self, missing: list[str], what: str, row: dict[str, Any], tail: str = "") -> None:
        self._send_json({
            "error": f"dangling link endpoint: {', '.join(missing)} {what} "
                     f"(from_tumbler={_jnull(row['from_tumbler'])} to_tumbler={_jnull(row['to_tumbler'])}).{tail}",
            "code": "dangling_endpoint", "missing": missing,
        }, 400)

    def _upsert_many(self, body: dict) -> None:
        edges = body.get("edges")
        if not isinstance(edges, list):
            self._send_json({"error": "'edges' must be a list"}, 400)
            return
        if len(edges) > MAX_BATCH:
            self._send_json({"error": f"too many edges (max {MAX_BATCH})"}, 400)
            return
        for i, edge in enumerate(edges):  # every edge is checked before any is read (a bad one names its index)
            if (problem := _edge_problem(edge)) is not None:
                self._send_json({"error": f"edge {i}: {problem}"}, 400)
                return
        created = skipped = 0
        unresolved: list[dict[str, Any]] = []
        for i, edge in enumerate(edges):
            ends: dict[str, str] = {}
            for side in ("from", "to"):
                t, reason = _resolve_endpoint(edge[side])
                if t is None:
                    unresolved.append({"index": i, "side": side, "reason": reason})
                    break
                ends[side] = t
            else:
                if State.insert_link({
                    "from_tumbler": ends["from"], "to_tumbler": ends["to"], "link_type": edge["link_type"],
                    "created_by": edge.get("created_by", ""),
                    "from_span": edge.get("from_span", ""), "to_span": edge.get("to_span", ""),
                }, on_conflict="nothing"):
                    created += 1
                else:
                    skipped += 1
        self._send_json({"created": created, "skipped": skipped, "unresolved": unresolved})

    def _same_content(self, body: dict) -> None:
        tumblers = body.get("tumblers")
        if not isinstance(tumblers, list):
            self._send_json({"error": "'tumblers' must be a list"}, 400)
            return
        if any(not isinstance(t, str) or not t.strip() for t in tumblers):
            self._send_json({"error": "every 'tumblers' element must be a non-blank string"}, 400)
            return
        if len(tumblers) > MAX_BATCH:
            self._send_json({"error": f"too many tumblers (max {MAX_BATCH})"}, 400)
            return
        if body.get("prune") is not None and not isinstance(body["prune"], bool):
            self._send_json({"error": "'prune' must be a boolean"}, 400)
            return
        prune = bool(body.get("prune"))
        given = set(tumblers)
        retracted = 0
        if prune:
            candidates = [
                lnk for lnk in State.links
                if lnk["link_type"] == "same-as" and lnk["created_by"] == "content_hash_dedup"
                and (lnk["from_tumbler"] in given or lnk["to_tumbler"] in given)
                and not (lnk.get("metadata") or {}).get("co_discovered_by")
            ]
            live_pdfs = [t for t in State.documents if _is_live_pdf(t)]
            if candidates and not live_pdfs:
                self._send_json({"created": 0, "retracted": 0, "refused": "empty_fetch"})
                return
            for lnk in candidates:
                a, b = lnk["from_tumbler"], lnk["to_tumbler"]
                stale = not (_is_live_pdf(a) and _is_live_pdf(b))
                if not stale:
                    ka, kb = _settled_key(State.documents[a]), _settled_key(State.documents[b])
                    stale = bool(ka) and bool(kb) and ka != kb
                if stale:
                    State.links.remove(lnk)
                    retracted += 1
                    given.add(a)
        groups: dict[str, list[str]] = {}
        for t, d in State.documents.items():
            if d.get("content_type") in ("pdf", "paper") and _doc_key(d):
                groups.setdefault(_doc_key(d), []).append(t)
        created = 0
        for members in groups.values():
            if len(members) < 2:
                continue
            anchor = min(members)
            anchor_given = anchor in given
            for m in members:
                if m == anchor or not (anchor_given or m in given):
                    continue
                created += State.insert_link({
                    "from_tumbler": m, "to_tumbler": anchor, "link_type": "same-as",
                    "created_by": "content_hash_dedup", "from_span": "", "to_span": "",
                }, on_conflict="nothing")
        self._send_json({"created": created, "retracted": retracted})


def start_server() -> tuple[HTTPServer, str]:
    server = HTTPServer(("127.0.0.1", 0), FakeLinkEngineHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.05)
    return server, f"http://127.0.0.1:{port}"
