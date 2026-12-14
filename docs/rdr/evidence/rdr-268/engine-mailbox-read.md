# RDR-268 engine mailbox read

On 2026-12-13 a disposable build of Nexus at `f72b493549` passed the
owner and binding checks below. The [experimental route](engine/mailbox-read.patch)
exists only in the copied JAR. The [Codex prompt experiment](prompt-hook-research.md)
tested a separate path through MCP. The [combined experiment](combined-hook-engine.md)
subsequently connected the packaged hook to this route.

## What the engine checked

The test called `POST /v1/tuples/mailbox_peek` directly over loopback HTTP.
The engine's existing authentication filter resolved the tenant, identity and
token generation. The handler derived both the mailbox address and the
recipient key from the identity. An optional `expected_owner` let the test
assert which identity it expected. It could never select another mailbox.

Before querying mail, the engine checked the current binding state and
generation together with the token's tenant, owner, generation, hash and
expiry in a single PostgreSQL statement. A live identity needed a token
even when its binding required no lease renewals. The handler read up to
eight rows without claiming them, buffered only their IDs, and ran the
same check in a fresh database snapshot before sending success.

## Results

| Direct HTTP check | Observed result |
| --- | --- |
| Empty mailbox and ephemeral identity | Empty list before delivery. Nine deliveries to the ephemeral identity produced eight IDs and no bodies. |
| Two named owners in one tenant | Each received only its own ID. Repeating a read returned the same ID. Each direction of an owner mismatch returned 403 `not_owner`. |
| Caller supplies a subspace | 400. The endpoint rejected the selector. |
| Missing identity token | 403 `identity_token_required` on both leased and unleased identities. The unleased holder succeeded with its token. |
| Invalid token or token issued to a different test tenant | 401 `unauthorized`. |
| Pause after fetch with no state change | 200 and the original ID. |
| Rebind after fetch | The new holder read the same ID while the old read was paused. Both the old in-flight read and a subsequent read with its token returned 409 `generation_superseded`. The new holder read the ID again. |
| End binding after fetch | The generation stayed the same. The paused read and a retry returned 409 `identity_not_held`. |
| Expire token after fetch | The paused read and a retry returned 401 `unauthorized`. A separate live identity still read its mail. |

The [driver](engine/fence_probe.py) checked denial status and reason, allowed
only error fields, and rejected message IDs and synthetic body markers in
the error response. It made every request with a fresh fixture tenant or
a second test tenant. No live mailboxes were involved.

## Why the ordering matters

A [test listener](engine/ResearchMain.java) paused the real tuple query
only when jOOQ had fetched the specific synthetic message from PostgreSQL.
The driver waited for that marker, performed the transition, checked the
original request was still pending and released the listener. The rebind
used the normal HTTP resume operation and advanced the generation by one.
The end operation used HTTP too. The expiry test moved the fixture token's
timestamps relative to the database clock. Timeouts fail the run. Sleeps
only space out checks for the marker.

The last database snapshot determines permission to return the buffered
result. A change committed before that snapshot must suppress the result.
A change committed afterwards can overlap the HTTP send. This design
cannot retract a response already authorized.

The existing [generic tuple read test](../../../../service/src/test/java/dev/nexus/service/IdentityFenceTest.java#L287)
preserves tenant-wide reads. The experiment establishes the narrower
contract only for this route. A production hook must always use that route
and omit mail when it is unavailable. The IDs establish reference delivery.
This experiment makes no claim about sender verification, delivery latency,
or whether a reference is ready to claim.

## Repeat the experiment

Use this worktree revision, JDK 25, a current gate JAR, the repository's
Python test environment, local test PostgreSQL bundle and cached Maven
dependencies. Run from the checkout root.

```bash
bash docs/rdr/evidence/rdr-268/engine/run.sh
```

Set `RDR268_TEST_PYTHON` to a repository test interpreter if the checkout
has no `.venv`. Build a missing or stale JAR with
`scripts/build-gate-jar.sh`. The [runner](engine/run.sh) copies three Java
files to a private temporary directory, applies the research patch there,
compiles offline under the build lease and updates a copy of the JAR.
The driver takes the local suite lease and tears down the disposable
database and engine on exit. The build files remain under
`/tmp/rdr268-engine.*`. A successful run prints eight PASS lines and exits
zero. The baseline JAR used here had SHA-256
`40ff0c45945d72873040900b573f1c30539612357e2b4563dbaa9b015657eb06`.
