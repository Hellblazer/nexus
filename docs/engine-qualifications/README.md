# Hold an RDR-272 engine candidate

Register the exact engine-service-vX.Y.Z tag on its own line in
`scripts/engine_qualification_tags.txt` in the reviewed tree **before**
the operator authorizes a candidate tag. Verify the policy step returns
`held` for that tag. Unlisted tags follow the ordinary process. A manual
dispatch produces no candidate. Tag authority and release authority are
separate decisions.

The original tag run stamps and signs the native binaries. The four
upload paths refuse to overwrite a held asset. Once all builds and
smokes pass, expect the promotion job to fail closed until the evidence
exists. The promotion job summary contains an unqualified inventory with
the tag, source commit, draft ID and all 96 asset digests. Use it to start
the evidence record. Keep the draft private. Fetch the local archives and sidecars with
`uv run python scripts/fetch_draft_engine.py "$tag" --platform linux-arm64`.
Fetch the separate raw executable into a fresh directory. Set `tag` to
the reviewed tag and run from the repository root.

```bash
set -euo pipefail
raw=$(mktemp -d)
asset=nexus-service-linux-arm64
gh release download "$tag" --dir "$raw" --pattern "$asset" --pattern "$asset.sha256" \
  --pattern "$asset.sigstore.json" --pattern "$asset.cosign.bundle"
identity="https://github.com/Hellblazer/nexus/.github/workflows/engine-service-release.yml@refs/tags/$tag"
issuer=https://token.actions.githubusercontent.com
archive=".engine-draft/$tag/$asset.txz"
for file in "$raw/$asset" "$archive"; do
  cosign verify-blob "$file" --new-bundle-format --bundle "$file.sigstore.json" \
    --certificate-identity "$identity" --certificate-oidc-issuer "$issuer"
done
shasum -a 256 "$raw/$asset" "$archive"
test "$(tar -tf "$archive")" = nexus-service
tar -xOf "$archive" nexus-service > "$raw/from-archive"
cmp "$raw/$asset" "$raw/from-archive"
```

Check both hashes against the draft and sidecars before using the raw
binary digest for all three pairs. Stop on any mismatch.

On develop, review and record two files under
`docs/engine-qualifications/<tag>/`. Neither belongs on the tag itself.

1. Save `manifest.json` with `tag`, the full source SHA in `commit`,
   the numeric GitHub release ID in `draft`, and `assets`, an object
   mapping **every** release asset filename to its GitHub
   `sha256:<lowercase hex>` digest. Include every signature and sidecar.
   Each platform object (`linux-arm64`, `linux-amd64`, `mac-arm64`,
   `windows-x64`) has exactly three keys, `17/0.8.7`,
   `17/1.0.0` and `19/1.0.0`. Each value records `engine` (the same
   prefixed binary digest, or the Windows engine archive digest),
   `inventory` (the parsed signed JSON for this pair), `loaded` (one independently measured hash for the server
   and each module of that pair, described below) and `result` (`pass` only on full success).
   Each row needs an `evidence` object with nonempty references for
   `database`, `modules`, `recovery`, `service`, `indexes` and `search`.
   Use immutable records or pinned artifacts. Reviewers verify the references. The top-level keys `nexus-qouqu.1.1` and
   `nexus-qouqu.1.9` must both record `pass` after matrix and phase
   validation. The startup diagnostics alone never qualify.

2. After the operator explicitly authorizes **publication** of those
   exact bytes, record the decision separately in `approval.json`.
   Use the same `tag`, `decision` of `release`, a `record` pointing to
   Sam's decision on the cut bead, and `manifest_sha256` with the raw
   lowercase SHA-256 hex of the committed manifest including its final
   newline. The gate trusts reviewed changes to develop as attestations.
   Reviewers must check that the cited decision exists and covers this
   manifest. A tag go alone never supplies this approval.

Rerun **only the failed promotion job** on the original tag run. Never
rerun successful builds to promote. The job reads both records at one
develop SHA and checks the live tag, draft ID and complete asset set
immediately before publication. Leave the draft alone during that step.
GitHub does not give this script a transactional compare-and-publish.
The existing canary follows successful publication. A changed artifact
invalidates the evidence. For a partial upload or a rebuild after
qualification evidence exists, or an expired rerun window, obtain approval
for a fresh tag and repeat qualification. Before qualification starts, a
build job that failed before uploading anything may be rerun with
`gh run rerun --failed`, provided that no asset is replaced and every asset
is verified before any test.

## Check what a record's evidence files say

```bash
uv run python scripts/engine_qualification.py evidence \
  docs/engine-qualifications/<tag>/manifest.json <evidence-root> \
  [--addendum <addendum-root>]
```

Run it when reviewing a record. The promotion job has only the two committed
JSON records, so it does not run it. It reads the published record: the
manifest, `approval.json` beside it and the files under the evidence root that
the manifest's digest list pins. Runs made after publication are read only
with `--addendum`.

A linux platform whose serving step was run again keeps the rerun under
`<arch>/evidence/http-rerun/`, and the rerun supersedes the first run's
`http.log` for all three pairs: each pair has one
`http-rerun/[<dir>/]run.X/<major>-<vector>/` with `http.log`, `loaded.json`,
`engine.loaded` and `version.json`, the row's search references name that
`http.log`, and a log outside the run directories names `run.X` on an `OUT=`
line and, before the next one, says `serving PASS` and `extra PASS <pair>`. A
rerun on disk that the digest list leaves out is refused.

A record of more than one platform keeps each platform's matrix cells, the
`matrix_extra` ones included, under `hnsw-matrix/results/<arch>/cell-.../`; a
record of one platform keeps them at `hnsw-matrix/results/cell-.../`.

It prints a JSON summary. The published record is refused on the first of
these that does not hold:

- every file on the list is present with its digest;
- the tag and commit agree with the release record and the release workflow
  runs, and `approval.json` covers the manifest's digest;
- each pair has all nine harness stages with status `pass`, their `extra PASS`
  line and no failure line, plus its baseline and inventory PASS lines;
- every engine-booting run loaded the row's engine, release and module digests;
- each per-area reference (`file <path> sha256:<hex>`, joined by ` ; `) is the
  file its stage wrote, matches its digest and carries that file's pass markers
  and counts;
- module digests equal the signed inventory, or the release archive's where the
  pair has none. `measured-only` is accepted for 19/1.0.0 only, with null
  inventory and known finding K1;
- every expected module is mapped from the run's own bundle, nothing is mapped
  deleted and no other module is mapped;
- row matrix summaries equal their cells, and the cells and `matrix_extra`
  entries finished without failures on the release's engine, inside the
  predeclared recall, latency and memory lines; a 1024-d cell has its `forced`
  arm and a 1024-d activation its `upgraded_forced` and `written_forced` ones
  (the 768-d cells run none);
- on PostgreSQL 19, every GIN index of the inventories has a passing check
  under its own name.

`examined_nothing` lists checks that had nothing to look at. A mapping log in
which the harness printed only the expected module names (no C library line)
is one: the unknown-module check cannot fail on it, so the command exits
non-zero. `not_checked` lists what the command does not attempt, among them
inventory signature bundles, the digests of `plpgsql.so` and `pgaudit.so` in
the published listings, system-library and anonymous mappings, latency where
none was predeclared, and the budgets of a `matrix_extra` entry marked
`superseded_by`.

Each platform's `ci-checks.json` under the evidence root holds `runs`: each
workflow run's `path`, `event`, `head_sha`, `head_branch`, `status` and
`conclusion` from `gh api repos/Hellblazer/nexus/actions/runs/<id>`, with its
`jobs` (`name`, `conclusion`) from `.../jobs?per_page=100`, taken for a held tag
before the promotion job is rerun. A held tag's record must hold exactly one
push run of `engine-service-release.yml`, completed with conclusion `failure` on
the tag at the manifest commit, with exactly one promotion job, failed, every
build, sign and smoke job succeeded, no other failure and nothing skipped but
the rehearsal jobs and the bundle canary; every other run in it, and every run
of an ordinary tag, must have succeeded at the manifest commit.

### The addendum

`addendum.json`, committed beside the record's `manifest.json`, pins the runs
made after publication. `<addendum-root>` holds only the files; an
`addendum.json` there is not read. The addendum names the published manifest's
digest, the platform, the excluded directories with a reason each, and one item
per directory of later runs: its digest lists and their digests, the engine,
the pairs and the published check it supplements. A key it does not define is
held. Every file a list names is verified. Files in an item that its lists do
not name are not read; an unlisted result file holds, and so does an unlisted
`.log` or `.status` in a `job` item.
Every problem is collected into `held`, and the command exits non-zero while
one remains.

- Every directory under `<addendum-root>` is an item or is under `excluded`
  with a reason. An exclusion may not hold or lie within an item.
- `results` items: the newest result file of each pair and harness (the file
  name without its round number, so `chain3.json` supersedes `chain.json`)
  completed and passed on the record's engine and release. `runs_used` names
  them. An older run is not held: `superseded_red` lists each one that was no
  pass, and for an older `chain` run whatever its mappings show. A run declared
  in `controls` is left out only if it ran other engine bytes. A result for a
  pair the item does not name is held. A result file is any `out/*.json` or `chain*.json`,
  and one that is empty or lacks `pair` or `started` is held. The logs and
  status files of `results` items, and of `maps` items, are not judged.
- `maps` items must have a `chain` run for each pair, and each must have mapped
  `vector` and `pg_background`, the latter outside the stages that replace it.
  Every `chain` run the checker judges, in any item, has unfiltered maps that
  hold only modules the row records, or ones the checker accepts by name, with
  those digests, from one bundle, plus system libraries.
  `pg_background` may be deleted or differ in the stages that replace it on
  purpose. A row whose maps run passes leaves `examined_nothing`;
  `modules_never_mapped` names the recorded modules no sampled process loaded.
- `job` items: `job.rc` is 0; the named verdict lines are present; each pair is
  named by one that `baseline.log` did not print; no listed log has a `FAIL` or
  `Traceback` line and every listed status file reads `pass`; and every listed
  `engine.loaded`, `version.json`, `loaded.json` and result-file `boots` entry
  matches the row. Every run directory with an engine log or `version.json` has
  an `engine.loaded`, or a result file there whose `boots` names each of its
  engine logs. A run's release is checked only where `version.json` or `boots`
  record it, and its modules only where `loaded.json` records them. A pair
  a run directory names is one of the item's `pairs`, or one of
  `baseline_only`, which `baseline.log` must have passed and no other listed log
  may have passed. Result and `chain`
  files that carry a verdict are judged as in the other kinds. A job whose files
  record no engine is held unless its item says `"engine_bound": false`; the
  summary then names it in `no_engine_binding`, and its run directories that
  booted an engine in `unbound_runs`.

`plpgsql.so` is in no inventory or row of v1.0.4. The checker accepts its two
release-archive digests by name, for that tag only
(`ACCEPTED_ARCHIVE_MEMBERS`, T2
`nexus/sam-ruling-rdr272-f16-deadline-plpgsql-2026-12-29`), and lists what it
accepted in `accepted_by_rule`. The addendum cannot accept a module. From
engine-service-v1.0.5 the signed inventory binds `plpgsql` and `dict_snowball`.

`scripts/q4_addendum/make_addendum.py <manifest> <addendum-root>` rewrites the
v1.0.4 file from the digest lists on disk. Review its diff: it pins whatever is
there.

### What the check rests on, and where it is weak

The trust root is the three committed files of the record: `manifest.json`,
`approval.json` and `addendum.json`. Git review is their only protection; the
checker verifies no signature on any of them, nor the sigstore bundle of an
inventory. Whoever can change them can:

- exclude a directory with any reason, red runs and all (an excluded directory
  is never read);
- re-pin changed files, choose which pairs and verdict lines a job item
  names, or declare it unbound;
- declare as a control any run of other engine bytes, whether or not it failed
  as a control should.

The checker also does not:

- recompute what a result file or a job measured, or judge a job's result file
  that carries no verdict field (`no_verdict_field`);
- judge the logs and status files of `maps` and `results` items;
- read files an item's lists do not name (an unlisted result file holds, and so
  does an unlisted `.log` or `.status` in a `job` item), or files beside item
  directories;
- check a job run's release or modules where it recorded no `version.json`,
  `boots` or `loaded.json`;
- hold `ERROR` lines in job logs, which it counts (`error_lines`): the refusals
  the harnesses expect print them;
- see a run that wrote no result file (a run's age is its own `started` field);
- inventory the published stages' processes (only those the addendum's harness
  sampled), or anonymous and system-library mappings;
- require a recorded module other than `vector` and `pg_background` to have
  been mapped before it supplements a row (`modules_never_mapped`).

`not_checked` prints this list.

A newer green run or a re-pinned file shows in the `addendum.json` diff only as
a changed digest. Whoever reviews a change to that file runs the checker and
reads `superseded_red`, `excluded` and `no_engine_binding` in its output.

### The native layouts

The file names, markers and formats above are those of the v1.0.4 linux-arm64
harness, and `linux-amd64` is read the same way. `mac-arm64` and `windows-x64`
are read in their 1.0.5 harness's layout:

- `mac-arm64`: each pair's files in `mac-arm64/evidence/<full>-<vector>/`
  (`17.12-0.8.7`), with the run logs in `mac-arm64/` and `lsof` lines as the
  mapping listing;
- `windows-x64`: `windows-x64/<full>-<vector>.json`, `supplement/`, `pause/`,
  `startup.json`, `backup1.json` and the run logs, with a few more files per
  pair in `windows-x64/<full>-<vector>/`.

On all three layouts every row of `database.log` that begins `nexus|` reads
`nexus|C|C|UTF8|c|`, and a line reading `off` is refused. A drill's pass line
is not enough where the drill also prints what it read: `automatic=done seen=1` in `worker.log`; `first status
1|0|0`, `before|0|0|t`, `after|4|4|t`, `exactly-once|4` and `service CALLs
before old worker exit=1` in `exit.log`; and `matched <run> 5 boundaries 4
completed 4 rows` in `sibling.log`. A line of one of these that reads anything
else is refused, and each `replay PASS` in `sibling.log` has its own `matched`
line.

There the checker lists every gap instead of stopping at the first. A claim has
one pass condition for all three layouts
(`scripts/engine_qualification_claims.py`); a layout only reads its files into
the facts that condition takes. Claims a linux harness proves by printing a
line are that line, which a native drill prints too, under the linux file name
in the pair's directory.

#### What each native harness writes

`<pair>` is `17.12/0.8.7`, `17.12/1.0.0` or `19.0/1.0.0`; `<dir>` is
`17.12-0.8.7` and so on.

Per run, in the pair's directory:

A pair's modules are mapped from that pair's own bundle (`b0`, `b1`, `b2` on
mac, in the order above; `<dir>\relocated\bundle` on windows), and a library
the bundle ships outside `lib/postgresql` is a file of the release's PostgreSQL
archive for the pair, which is among the platform's `assets/` and has the
digest the pair's signed inventory names. The record that lists the library
also gives the digest of the file it mapped, `"shipped": {"<path as listed>":
"sha256:..."}`, which has to be the archive member's: in `<run>-loaded.json`,
mac `modules.json` and the `modules` section of the windows report.
`align.log` has no room for it and is held to the digests the pair's other
records took.

- `<run>-loaded.json`: `{"pid": <backend pid>, "mapped": [...], "loaded":
  {<module>: "sha256:..."}}`, measured in one backend of that run's own server.
  `mapped` holds every mapped file of that backend: on mac the `txt` lines of
  `lsof -nP -p PID`, unfiltered, `/usr/lib/dyld` included; on windows the full
  paths of the process's modules, `ntdll.dll` included. A listing without its
  pid, a pid the probe or another run of the pair already used, or a module
  mapped from a bundle that is not the pair's own, is refused.
- `<run>-service.json`: `{"engine": "sha256:<the booted executable>",
  "release_version": "<release>", "pid": <engine pid>}`, read from the engine
  that run booted. On windows that is `nexus-service.exe`, not the archive.

| | mac runs | windows runs |
|---|---|---|
| both files | `cohorts`, `supp`, `writes`, `paused`, `drills` | `service`, `hs1`, `ws1`, `ss1`, `ss2`, `pause`, `extra19`, `drills` |
| `-loaded.json` only | `controls`, `main`, `startup`, `sibling` | `startup`, `backup` |

The mac `main` engine is named by `engine-mapped.txt` and `service.json`, and
the windows `service` engine also by the `service` section of the pair's
report, which names the executable and gives each boot its release and `pid`.
The probe is mac `modules.json` and the `modules` section of the windows report
(`backend_pid`, `paths`, `mapped`, `loaded`). The mac `controls` run is the one
that ran the search cases, the supplement and the three plans.

Mac runs each drill on a cluster of its own, so each is a run too, named
`drills-<drill>`, with its own `drills-<drill>-loaded.json` and, in
`drills.log`, the line `drill <drill> PASS <pair>`:

| drill | records |
|---|---|
| `exit`, `busy`, `archive`, `finish`, `worker` | `-loaded`, `-service`, `-backend-rss` |
| `database`, `indexes`, `recovery`, `align`, `baseline`, and `audit-move` on 19 | `-loaded` |

Windows runs each drill on a cluster of its own in the same way, with no
worker drill:

| drill | records |
|---|---|
| `database`, `exit`, `busy`, `archive`, `finish`, `contracts`, `grace`, and `audit-move` on 19 | `-loaded`, `-service` |
| `indexes`, `recovery`, `baseline`, `align` | `-loaded` |

Each engine drill's own log (`database.log`, `exit.log`, `busy.log`,
`archive.log`, `finish.log`, `contracts.log`, `grace.log`, `pool.log` for the
pool, and `audit-move-run.log` on 19) names every engine it booted
(`engine.loaded sha256:<executable>`) and its backends' lifetime peaks, one
line each:

```
backend <pid> peak <bytes> source PeakWorkingSet64 read at engine boot
backend <pid> peak <bytes> source PeakWorkingSet64 read after the drill
```

Every reading is under the backend memory budget, and each log has at least one
read after the drill. A lifetime peak only rises, so what is judged is a
backend's reading after the drill, or its boot reading where the drill ended
it. `recovery.log` and `indexes.log` of the pair's directory are the
`recovery` and `indexes` drills' own logs.

The pool drill's records are those of the `drills` run. A `-backend-rss.json`
holds `"peak_source": "ri_lifetime_max_phys_footprint"` and `peak_bytes` under
the backend memory budget; so do the pair's `backend-rss.json` (the `main`
run's HTTP search), `cohorts-cohort-rss.json` and `drills-pool-backend-rss.json`.

Each run's log, in the platform's directory, holds the whole line
`<run> complete <pair>`; the drills' is `extra PASS <pair>` in the pair's
`drills.log`. One pair's line never counts for another. A harness prints the
line after its assertions.

| mac run | log | windows run | log |
|---|---|---|---|
| `probe`, `controls` (both `probe complete`) | `probe.log` | `database` | `database.log` |
| `main` | `matrix.log` | `service` | `service.log` |
| `cohorts` | `cohorts.log` | `startup` | `startup.log` |
| `supp` | `supp.log` | `backup` | `backup1.log` |
| `writes` | `writes.log` | `hs1`, `ws1`, `ss1`, `ss2` | `<run>.log` |
| `paused` | `paused.log` | `pause` | `pause/<dir>-pause.log` |
| `startup`, `sibling` | `<run>.log` | `extra19` | `<dir>-worker.log` |

Search and memory:

- every recall record carries `"queries": 12` and recall 1, windows
  `supplement/ss2-<dir>.json` (the selective threshold case of each mode)
  included;
- mac's `<stage>-strict_order-all.plan` and `-filtered.plan` both use
  `arm_probe`, the filtered one on `cohort = 2`;
- the sparse case of every mode records the twelve statements it ran
  (`statements`), which are linux's: mac `sql-search.json`
  `rebuilt-<mode>.sparse`, windows `supplement/ss1-<dir>.json` `<mode>.sparse`;
- the HTTP search run names the source of the engine's peak
  (`engine_rss_source`: `sampled_rss` on mac, `PeakWorkingSet64` on windows, and
  `VmHWM` on linux from release 1.0.5) and ran with `"partition": "off"`, in mac
  `service.json` and the windows `service` section;
- every case record of the mac `sql-search.json` strict-order and rebuilt modes
  carries the `pid` of the backend that ran it, one per mode and no two modes
  the same;
- the mac `sql-search.json` strict-order cases carry twelve `latencies` in ms,
  held to 100 ms p50, 500 ms p95 and 1000 ms p99, and `peak_bytes` with
  `"peak_source": "ri_lifetime_max_phys_footprint"`;
- the windows cohorts carry twelve `ms` samples, held to the same budget, and
  `"budget_met": true`; each phase records `peak_rss` and its `peak_source`,
  `PeakWorkingSet64`;
- a matrix cell's judged arms carry `"backend_peak_source"`:
  `"ri_lifetime_max_phys_footprint"` on mac, `"PeakWorkingSet64"` on windows.
  A point-in-time reading is refused. They also carry `"engine_rss_source"`, as
  the HTTP run does;
- a matrix cell's `boots` name the executable that ran (on windows
  `nexus-service.exe`, not the release asset), and every arm has linux's eleven
  scopes.

A record also carries, for each native platform, the three `matrix_extra` cells
linux has: the 1024-d one and the 1024-d and 768-d activations. A superseded
entry names a judged one.

The signed module trial and the upgrade:

- `align.log`: `<pid>|signed_audit_check1|42|1`, that backend's whole mapping
  listing, the same for a second backend with `signed_audit_check2`, and
  `<sha256>  bundle/lib/postgresql/pg_background.<dylib|dll>`. The server
  preloads `pg_background`.
- `audit-move.log`: `42` from a background worker after `pg_upgrade`, and its
  `*Clusters are compatible*` line.

The pgaudit `AUDIT` half of both is claimed on linux-arm64 and linux-amd64
only, which released mac and windows bundles carry no pgaudit for (Sam,
2026-12-31).

Windows failure keys are present and empty: `pool.py_failure`,
`access.py_failure` and `runcohort.py_failure` in the `hs1` report,
`unknown_failure`, `engine_late_failure`, `cookie_failure` and
`missing_failure` in the report's `recovery.workers`. Any non-empty key ending
`_failure` in a report is refused. A key can be empty after a bare assert, so
a `Traceback` or `FAIL` line in any run log is refused too, and the
`<dir>-worker.log` says `unknown passed`, `engine_late passed`, `cookie passed`
and `missing passed`. `recovery.workers.unknown_after` is the
`arm-unknown` report row after its run completed.

Mac's cold restart is read from the pair's `cold-immediate.json` (the
terminated connections and two answers after them), `cold-service.json` (the
engine it booted, as `<run>-service.json`) and `cold.log`'s `cold complete
<pair>`; that run records no modules of its own.

The windows `recovery.workers` section counts what happened while the unknown
worker was blocked (`unknown_calls`, `unknown_writes`, both 0).

The mac registry control has no log: `tenant.json`, which the harness saves
after its assertions, is its record.

The clusters are initialised with data checksums, and the database record says
so with collation `C`. GIN checks on PostgreSQL 19 cover every GIN index of the
`nexus`, `postgres` and `template1` inventories, one `<name>|` row each for
`nexus` and `<database>|<name>|` (windows) or `<database>:<name>|` (mac) for
another database, the name as `regclass` prints it (`<schema>.<index>` outside
`public`). The rows are matched to the inventories by name; any other line is a
failed check.

The three platforms' serving runs rank the same queries, so a native
platform's ordered-result digest has to equal each linux platform's in the
record.

`not_checked` adds, for these layouts: that a result file a harness writes
after its own assertions is taken as their pass record; that the server
preloaded `pg_background`; and that the statements a harness ran are not
compared with linux's, except the sparse case's. It says that mac engine memory
is the largest of the sampled sizes, that a windows backend a drill ended is
judged at its boot reading, and, for a record with no linux platform, that the
ordered results were compared with nothing. Every native record and any record
from 1.0.5 on also says that the engine memory of the cohort runs is reported
and not judged, and that the forced startup races, the cross-pair comparison of
the generated schema and the requalification assertion cells are not checked.

Another layout, including the T2 record references of v1.0.2, is refused. A
record with no `evidence_sha256` list is refused.

## A candidate that fails qualification

A held tag is never moved or rebuilt. Leave its draft unpublished, do not
rerun its promotion job and commit no `manifest.json` or `approval.json`
for it. Keep its line in the policy file, with a comment giving the reason,
the evidence records and the successor.

The fixes go into a new commit under a new tag. Register that tag in the
reviewed tree before the operator authorizes it, and authorize it
separately. Everything is per tag. The successor needs its own draft, its
own full qualification under `docs/engine-qualifications/<tag>/` and its own
release decision. Records from the failed tag cannot promote it. GitHub
allows a failed job to be rerun for up to 30 days after the run's first
start, and each tag's run has its own 30 days.

| Tag | State |
|---|---|
| `engine-service-v1.0.0` | Failed qualification on engine bugs (T2 `nexus` memory 64692 and 64670; negative manifest 64696). Draft 495265374 stays unpublished. Superseded by `engine-service-v1.0.1`. |
| `engine-service-v1.0.1` | Failed qualification: the session-token mint replayed an upsert after a lost commit acknowledgement (nexus-lyfv5). Draft 495715358 stays unpublished. Superseded by `engine-service-v1.0.2`. |
| `engine-service-v1.0.2` | Held, in qualification. Draft 496200722. |
| `engine-service-v1.0.4` | Published 2026-12-26 without a held draft, so the promotion gate never read it. Qualified afterwards on linux-arm64 only; Sam accepted known findings K1 to K20 on 2026-12-28 (nexus-bif8p). Record: `engine-service-v1.0.4/`. |
| `engine-service-v1.0.5` | Registered as a held candidate, successor of v1.0.4, which stays held on the deadline defect nexus-qouqu.1.18 and .1.19 fix (T2 `nexus/sam-ruling-rdr272-f16-deadline-plpgsql-2026-12-29`). |

When the successor changes, also move `PG17_SOURCE_TAG` in
`src/nexus/daemon/pg_bundle_source.py` and the test that pins its signing
identity to that tag (`tests/daemon/test_pg_bundle_source.py`).

`check_engine_release_floor.py` counts an engine tag as published only when
its GitHub release exists and is not a draft, so its pin check passes over an
unpublished tag. The previous engine tag for v1.0.2's DATA EFFECT attestation
is `engine-service-v0.1.218`, and the release skills' range commands start
there too. The pairing check (`check_engine_release_pairing.py`) reads git
tags, so for v1.0.2 it starts at `engine-service-v1.0.1`. The ranges it leaves
out, v0.1.218 to v1.0.0 and v1.0.0 to v1.0.1, were each checked clean by the
pairing check when those tags were cut: no commit changes both halves of the
wire contract.

## Candidate archives and runtime evidence (RDR-272)

Before tagging, enable the Windows release legs. A held release needs all four
platforms. Each platform builds three pairs from source without using the ordinary cache.
The PG 19 job copies the verified archive and its detached signature to the
installer filenames and writes a checksum naming the installer download.
For every held tag the release gate requires the installer digest on
every platform to equal the corresponding PG 19 inventory digest. The tag workflow signs and
verifies the archives and separate inventories. The complete draft has 96
assets, including the 36 ordinary assets and five files for each added pair.
Verify the default download as well as the versioned archives. Download each group
from the same draft with `gh release download "$tag" --dir "$dir" --pattern "nexus-pg-$arch-pg*"`
into a new directory. Check the archive signature with the same tag identity
and issuer shown above, verify the checksum and match all five GitHub digests
before extracting. Keep the downloaded signed inventory intact.

For a separate local rehearsal, use an isolated directory for each platform
(`linux-arm64`, `linux-amd64`, `mac-arm64`, `windows-x64`). Supply the
expected tag and full source commit from the reviewed build record.

Run `uv run python scripts/pg_candidate_manifest.py DIR --arch ARCH --tag TAG --commit SHA --inventory PAIR`
once per pair (`17.12/0.8.7`, `17.12/1.0.0`, `19.0/1.0.0`). The input
name follows `nexus-pg-ARCH-pgVERSION-vectorVECTOR-pgbg2.0.5.txz`.
The command creates an adjacent `.txz.manifest.json` exclusively. It records
the archive, server and module hashes. Each manifest requires a detached
`.txz.manifest.json.sigstore.json` bundle from the engine release workflow
on that exact tag. Promotion compares the digest of the canonical inventory reconstructed from
measurements with the GitHub digest of that signed file. Reviewers must
confirm the signature checks and the fresh-session measurement provenance.

After relocation, use a fresh backend for each pair. Verify the runtime
versions and identify its mapped files before hashing them. Keep the
measurements independent of the manifests. In a JSON object keyed by pair,
give both PG 17 pairs the keys `postgres`, `vector`, `pg_background` and
`pg_trgm`, and no others. PG 19 also requires `amcheck`. For tags after
engine-service-v1.0.4 every pair also requires `plpgsql` and `dict_snowball`:
in the measured backend run `DO 'BEGIN NULL; END';` and
`SELECT to_tsvector('english', 'running');`, then hash the mapped modules.
In a disposable PG 19
backend with `pg_trgm` installed, run `scripts/pg19_gin_probe.sql` with
`psql -X -v ON_ERROR_STOP=1`. Measure the mapped library in that same
backend before disconnecting. The probe must print `gin_index_check passed`
and rolls back its fixture. Exercise a vector operator, trigram similarity
and a background worker in that backend too. Installing extensions through
a different connection does not load their modules in the measured session. Record the
physical checks for every migrated GIN index separately in the indexes
evidence. A synthetic index alone cannot qualify a migration.

Use values of the form `sha256:<64 lowercase hex digits>`.
Replace `--inventory PAIR` with `--check-loaded measurements.json` to verify
all three signatures with cosign and compare each inventory and measurement.
This comparison relies on the operator to establish probe provenance.
Local fixture signatures cannot qualify a release.


## Pre-tag checks for a held candidate

These apply to engine-service-v1.0.2. The PostgreSQL 19 default is on
develop (18bc9af71b), so any tag cut from develop carries it.

Until a held tag is published, cut no ordinary engine tag from develop: any
develop tag builds PG 19 as the default without qualification. A 0.1.x hotfix
is cut from a commit before 18bc9af71b. RDR-272 line 37: a new install can use
19 once its platform qualifies.

Run the hold and wire checks again at the freeze SHA. A tag push must resolve to `held`. Stop if it resolves to `ordinary`.

- Provision a new configuration and verify PG 19.0, vector 1.0.0 and the
  pg_background worker. Test relocation and physical GIN integrity.
- Start with an 8.10.11 configuration on PG 17.5 and vector 0.8.7. Record
  a test row, shut down, then exercise install and refresh with the new
  client. After a cold start check the row, major, extension, archive digest,
  provenance and extraction marker. Refuse a mismatched server before
  changing configuration. Preserve the original package for recovery.
  A major upgrade still requires a separate migration.
- Exercise both servers locally. Verify the candidate Linux ARM64 image
  against an isolated external PG 17 database and verify schema recovery.
  Record results separately from the live managed-service checks. The
  latter require a separately authorized window.

Tag authorization, verification of the signed draft, publication approval
and managed deployment are separate steps. Keep the existing client pin
until the corresponding engine is published.
