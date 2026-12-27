# RDR-273 evidence: per-file facts and an overlay in place of stored edges

Run on 2026-12-27 against nexus `c07eb71664`, on a 4-core Linux container with PostgreSQL 16.
These are throwaway spikes, not product code. They write only to a scratch database.

| Script | What it measures |
| --- | --- |
| `facts.py` | The extractor: one Python file in, its facts out. Uses the standard `ast` module and reads no other file |
| `resolve.py` | How many call sites in `src/` those facts resolve; writes `refs.json` for the next two |
| `oracle.py` | Accuracy against [jedi](https://github.com/davidhalter/jedi) 0.20.2, an unrelated Python resolver |
| `query_cost.py` | Table size, query times and one-file replace time in PostgreSQL |
| `replay.py` | What each real commit would invalidate if resolved edges were stored |
| `overlay.py` | Whether snapshot plus overlay gives the same answer as a rebuild from scratch |
| `treesitter_counts.py` | Parse time and counts for Java and Python with the pinned `tree-sitter-language-pack` |

## Results

**Resolution** (`resolve.py`), 97,731 call sites in 772 files, extracted in 4.3 s:

| Outcome | Calls | Share |
| --- | --- | --- |
| Outside the repository (standard library, dependencies) | 39,430 | 40.3% |
| Resolved to one definition in the repository | 28,772 | 29.4% |
| Receiver unknown; name has no definition in `src/` | 8,581 | 8.8% |
| Receiver unknown; name has one definition | 4,234 | 4.3% |
| Receiver unknown; name has several definitions | 15,742 | 16.1% |
| Points into the repository, not found | 972 | 1.0% |

**Accuracy** (`oracle.py`). Of 150 sampled resolved calls, jedi agreed on 149 and gave no answer on 1.
Agreement means the last two parts of the qualified name match. Of 100 sampled calls whose receiver is
unknown but whose name is defined in `src/`, jedi placed 69 outside the repository and 6 inside, and gave
no answer on 25.

**Commit replay** (`replay.py`), 104 non-merge commits touching `src/**/*.py`, 2026-12-24 to 2026-12-26
(the clone was shallow, so this is all the history there was):

| Per commit | Median | 90th percentile | Maximum | Commits above zero |
| --- | --- | --- | --- | --- |
| Python files changed | 2 | 6 | 11 | 104 |
| Unchanged files with a resolved edge that changes | 0 | 0 | 4 | 3 |
| Unchanged files whose same-name candidates change | 0 | 24 | 100 | 19 |

**Overlay parity** (`overlay.py`). The snapshot was the oldest commit (746 files). Each of 20 later commits
was expressed only as an overlay of 1 to 74 files. 994 direct-caller queries returned 3,097 edges: none
missing, none extra. Query time was 0.9 ms at the median and 2.5 ms at the 95th percentile.
The rebuild shares the extractor with the overlay, so this tests maintenance and not extraction.

**Cost** (`query_cost.py`), one snapshot of `src/`: 22 MB with indexes. Direct callers 0.5 ms median, 0.7 ms at
the 95th percentile. Three-hop callers 1.6 ms and 2.8 ms, 19.2 ms maximum. Re-extracting and replacing one
file took 3.5 ms at the median and 209 ms for the file with the most calls. This script's earlier query missed 2 of 795
edges, because it followed a package re-export at the first step only; `overlay.py` has the corrected query.

**Tree-sitter** (`treesitter_counts.py`). Java, `service/src/main`: 568 files in 1.7 s, no parse errors, 9,859
definitions (1,323 share a qualified name with an overload), 77,339 calls. Python, `src`: 772 files in 3.2 s,
13,912 definitions, the same count `ast` gives.

**Git delta.** `git diff --name-status --find-renames -z HEAD~60` took 35 ms and `git status --porcelain` 40 ms.

## Not measured

Java resolution, `tests/` and `scripts/` at graph scale, languages other than Python and Java, PostgreSQL 17 or
19, row-level security, and HTTP cost to a local or managed engine.

## Re-running

From the repository root, with `E=docs/rdr/evidence/rdr-273`, a scratch PostgreSQL on port 54399 with its socket
in `$D`, and a virtual environment holding `jedi`, `psycopg[binary]` and the pinned `tree-sitter-language-pack`.
`resolve.py` writes its JSON beside the scripts; copy the directory elsewhere first.

```bash
python $E/resolve.py $E
python $E/oracle.py $E
python $E/query_cost.py $E $D
python $E/replay.py $E 105
python $E/overlay.py $E $D
python $E/treesitter_counts.py
```
