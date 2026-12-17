# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration package (RDR-155) — post-P4b survivor state.

The Chroma→pgvector ETL machinery (chroma_read, driver, sequencer,
vector_etl, orchestrator, verify_fill, wire re-id, ...) was deleted at
RDR-155 P4b together with the chroma substrate; installs needing the
migration install the last migration-capable release, conexus==6.18.1.

What remains:

- ``state``  — the cross-process migration sentinel (RDR-159); the
  hidden ``nx migration`` verb reads/clears it.
- ``banner`` — the read-surface warning while a sentinel is present.

(``pg_read``, the PG-source read adapter for the verify-fill tooling, was
deleted with that tooling's last caller, nexus-nhym2.)
"""
