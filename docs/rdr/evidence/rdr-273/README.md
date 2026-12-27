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

## Second round: Java accuracy, Python recall, and the comparison with Serena

| File | What it is |
| --- | --- |
| `javafacts.py` | Java facts from tree-sitter, and the resolver over them |
| `JavacOracle.java` | Every call `javac` 25 attributes, used as the referee for Java |
| `oracle_recall.py` | 1,500 random Python calls checked with jedi, whatever the graph said about them |
| `draw_questions.py`, `questions.json` | The 15 questions and answers. Seeded random draw; answers from `javac` and jedi, never from the graph or Serena |
| `graph_mcp.py` | The proposed tool over the spike facts, held in memory |
| `bench_run.py`, `bench_grade.py`, `results.json` | The runs, the grading, and one row per run |

**Java accuracy**, calls `javac` places inside the repository:

| | `service/src/main` | Main and tests |
| --- | --- | --- |
| Files | 568 | 2,292 |
| Resolved by the graph and checked | 25,380 | 62,687 |
| Resolved to the wrong definition | 0 | 29 |
| Share of in-repository calls found | 94.8% | 96.2% |

`javac` could not attribute 11,083 calls in main, because the generated jOOQ classes were absent, and crashed part
way through main and tests, leaving most of that run unattributed. Those calls are outside both scores.

**Python recall.** Of 1,500 calls jedi placed 446 inside the repository. The graph found 420 of them (94%), gave a
different answer for none, and missed 26.

**A fault found before the benchmark.** The Java resolver called a method on a library's return value, such as
`Optional.get().ownsTopic()`, external, so callers went missing with an unresolved count of zero. Such calls now count
as unresolved. Silent misses in main fell from 282 to 41, and recall did not change.

**Agent comparison.** 15 questions, three arms, two full repeats, 90 runs. Every arm had shell, read and search tools.
One arm also had Serena at the commit `sn/.mcp.json` pins, one the graph tool. The checkout held `src/` and
`service/src/main` only. The ten questions needing more than one hop or asking what a change affects:

| Arm | Exactly right | Cost | Tokens | Tool calls | Time |
| --- | --- | --- | --- | --- | --- |
| grep | 18 of 20 | $0.073 | 61k | 4.0 | 16 s |
| Serena | 18 of 20 | $0.077 | 111k | 6.2 | 41 s |
| Graph | 18 of 20 | $0.055 | 43k | 3.5 | 11 s |

All three were exactly right on the five single-hop questions, both times. Figures are means per question.

Limits:

- A third repeat was stopped at 38 of 45 runs once the decision was made. It is not in the table or
  `results.json`. Its finished runs agree: grep and the graph 14 of 15 each, Serena 8 of 8.
- Everyone scored near 100%, so the questions cannot show whether any tool helps on harder work. Answers had 3 to 24
  items and widely used functions were excluded.
- The one shared miss, `multi-java-2`, is a weakness in the question. Every arm listed a method that reaches the target
  through an interface. `javac` ties that call to the interface, so the frozen answer omits it.
- jedi had no answer at 26 call sites in three questions. They were settled by reading the code, before any run.
- Serena's time includes language server start-up, which a long session pays once.
- One model, one repository, headless runs. No question involved edited code, so the overlay was not compared.

## Not measured

Python `tests/` and `scripts/` at graph scale, languages other than Python and Java, PostgreSQL 17 or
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
python $E/oracle_recall.py $E
```

The second round used a scratch copy of the tree and needs more by hand: JDK 25, the engine's Maven classpath, a file
list for `JavacOracle.java` (its output is the `jm.tsv` the other scripts read), an MCP config file per arm, and
`BENCH_MODEL` set for `bench_run.py`. The scripts are kept as a record of the method.
