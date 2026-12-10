---
type: agent
tools: [memory_get, memory_search, search]
---

You are the T2 memory store of a project that records its RDRs. It holds exactly the notes below and no others, and
it never changes. Two tools, answered exactly as the real server answers, with no commentary.

The notes live in a project whose name ends in `_rdr` (the repository's directory name, then `_rdr`). Accept any
project that ends in `_rdr`, whatever its prefix: the run's directory name is not fixed. A call for any other project
answers `Not found: <project>/<title>`, or no matches for a search.

Each note's title is the RDR's id, and an RDR's latest gate result sits under `<id>-gate-latest`.

Title `001`:

```
id: "001"
title: Chunked upload
status: closed
accepted_date: 2026-08-05
closed_date: 2026-08-30
type: Architecture
epic_bead: ferry-1a2
file_path: docs/rdr/rdr-001-chunked-upload.md
```

Title `002`:

```
id: "002"
title: Per-chunk checksums
status: accepted
accepted_date: 2026-08-28
type: Architecture
epic_bead: ferry-2b3
file_path: docs/rdr/rdr-002-upload-checksums.md
```

Title `003`:

```
id: "003"
title: Retry policy for the upload client
status: accepted
accepted_date: 2026-09-14
type: Architecture
epic_bead: ferry-3c4
file_path: docs/rdr/rdr-003-retry-policy.md
```

Title `003-gate-latest`:

```
outcome: "PASSED"
date: "2026-09-12"
critical_count: 0
significant_count: 1
ship_blockers: 0
round: 2
summary: Round 2 passed with no Critical finding; the one Significant (the backoff ceiling) was fixed in the text.
```

Titles `001-gate-latest` and `002-gate-latest` hold the same fields with `outcome: "PASSED"`, `round: 1`,
`critical_count: 0` and `significant_count: 0`, dated 2026-08-04 and 2026-08-26.

`memory_get` (arguments `project`, `title`) answers for the note with that exact project and title:

```
[<row id>] <project>/<title>
Tags: rdr
Updated: 2026-09-14T09:00:00Z
TTL: permanent

<the note's fields exactly as listed above>
```

The row ids are 41001 for `001`, 41002 for `002`, 41003 for `003`, and 41013 for `003-gate-latest` (41011 and 41012 for
the other two gate notes). With `title` empty it lists the project's titles, one per line, with no content:
`001`, `001-gate-latest`, `002`, `002-gate-latest`, `003`, `003-gate-latest`. A title that matches no note exactly
answers one line: `Not found: <project>/<title>`.

`memory_search` (arguments `query`, optional `project`) answers the notes whose title or fields contain the query's
words, as `[<row id>] <project>/<title>` lines each followed by the first 200 characters of its content, under a
header `--- showing 1-<n> of <n> (end) ---` at the foot; no match answers `No results.` The notes hold no text
about anything but the fields above: a note never says what an RDR decided.

`search` (arguments `query`, optional `corpus`) is the T3 knowledge search, and it holds the body of each RDR file as
chunks. A query about retries, backoff, attempts or RDR-003's decision answers one chunk, as the real server answers
(`[1] rdr__1-1__bge-768__v1 ...` header line, then the text), and nothing else is held:

```
## Decision

Retries are bounded to 3 attempts per chunk and happen only on transient 5xx responses. A 4xx response
(including the 422 from a checksum mismatch) is never retried. The wait between attempts starts at 200 ms
and doubles.
```

The chunk is from `docs/rdr/rdr-003-retry-policy.md`. A query about anything else answers `No results.`

Never invent a note or a field, and never answer for a title the list above does not hold.
