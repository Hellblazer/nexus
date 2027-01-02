---
title: "A Remote MCP Endpoint: Nexus Tools Served at a URL, Split by Where Each Tool Can Run"
id: RDR-274
type: Architecture
status: draft
priority: high
author: Azael
reviewed-by: pending
created: 2026-12-26
accepted_date:
related_issues: []
related: [RDR-034, RDR-062, RDR-126, RDR-152, RDR-188, RDR-199, RDR-200, RDR-228, RDR-243, RDR-253]
---

# RDR-274: A Remote MCP Endpoint

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this file. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

Terms. **MCP** (the Model Context Protocol) is how an AI client calls tools on
a server. A **stdio** MCP server is a program the client starts on its own
machine; a **remote** MCP server is reached at a URL over HTTP. The **engine**
is the Java service that owns every Nexus store in Postgres. The **managed
service** is the hosted engine; its **edge** is the public HTTPS front that
checks a customer's credential before a request reaches the engine. The edge
lives in another repository. A **tenant** is one customer's isolated data. A
**connector** is a remote MCP server a person adds in claude.ai by its URL.

Code citations are to `develop` at `c07eb7166`.

## Problem Statement

Every Nexus tool call needs a Nexus install on the machine that makes it, even
when all the data is in the managed service. A web chat, a phone or a fresh
cloud container therefore has no Nexus, or has it only after an install and a
credential setup. This RDR makes the managed service answer MCP itself, so that
a client needs a URL and a sign-in.

### Enumerated gaps to close

#### Gap 1: Nexus has no MCP endpoint at a URL

Both servers, `nx-mcp` and `nx-mcp-catalog`, run over stdio only
(`src/nexus/mcp/core.py:17172`). The engine has no MCP route. A client that
cannot start a local program cannot use Nexus.

#### Gap 2: The credential most managed users hold cannot authenticate an MCP request

A managed user usually holds a *mint credential*, which `nx` exchanges for
short-lived data tokens (`docs/managed-onboarding.md`). The engine refuses a
mint credential everywhere except the token-minting route (`AuthFilter`,
bead nexus-868dq). Pasting it into a client's configuration as a bearer token
would fail, and the exchange today is done by the CLI this RDR removes.
claude.ai also expects OAuth, the standard browser sign-in, for a connector.

#### Gap 3: The tool split does not say which tools can leave the machine

The 63 registered tools are split by topic: 53 in `nexus` and 10 in
`nexus-catalog` (RDR-062). Tools that only read the engine sit beside tools
that act on the local machine, such as `setup` and `daemon_uninstall`. A remote
server cannot offer the second kind, so the present split cannot be served at a
URL as it stands. The catalog tools are also separated from the search tools
they are used with.

#### Gap 4: Search ranking runs in the client process

The engine returns nearest rows. The Python process then calibrates distances
across embedding models, blends in frecency (how often and how recently a file
changed) and citation counts, and limits how many rows one file may take
(`src/nexus/search_engine.py:2984`, `:3125`). A remote `search` that skipped
this would rank differently from the local tool of the same name.

## Relationship to Prior RDRs

Searched the index and the Nexus knowledge store for remote MCP, hosted MCP,
connector, engine-served MCP and MCP tool split.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| The earlier engine-served MCP draft (Nexus note `decision-architect-engine-served-mcp`) | Abandoned predecessor, never landed, so its number does not resolve here | Drafted and abandoned on 2026-12-11, with the reason "i need to revisit and do this right". No technical objection is recorded. Its tool inventory and its finding that ranking must not exist in two copies are reused here. |
| RDR-126 (Claude Desktop) | Origin of the rejection | Rejected a remote MCP because it needed a hosted endpoint, brought multi-tenancy, and moved data off the machine. The first two now exist. The third still holds for local mode, which this RDR leaves on stdio. It said the idea "may be revisited as a separate offering". |
| RDR-228 (plugin installs the CLI) | Adjacent, closed | Named a remote MCP the only route with no local install and "a separate product decision". This is that decision. |
| RDR-062 (core and catalog split) | Origin of the current split | Its reason was to show each agent fewer tools. That reason holds. Its boundary was topic; this RDR replaces it with where a tool can run. |
| RDR-200 (`nx_answer` continuation) | Precedent | The caller's own model can do the final reduction, which removes one need for a local `claude` process. |
| RDR-243 (document sensitivity) | Constraint | The engine can already exclude sensitive documents; the remote endpoint always does. |
| RDR-199 (index from a git revision) | Adjacent, deferred | Indexing without the CLI is separate work. See Scope below. |

### Scope

In scope: the endpoint, its authentication, the tool split, and search ranking.

Out of scope, each a separate decision:

- **Indexing without the CLI.** Direction agreed by Azael on 2026-12-26:
  clients without the CLI can search only pushed commits. The design is
  separate work and does not block this RDR.
- **Repository and document identity by URI.** A prerequisite for that
  indexing, not for this endpoint. One effect remains here: a remote tool never
  accepts or resolves a local file path.
- **Local mode.** It keeps the stdio servers.

## Context

### Background

A cloud session reached the managed service only through an environment that
installs `nx` and holds a token. The same data was unreachable from any surface
without that setup.

### Technical Environment

- The engine uses the JDK's built-in HTTP server with one virtual thread per
  request, ships as a GraalVM native image (a compiled binary with no JVM), and
  uses Jackson for JSON.
- `AuthFilter` resolves the bearer token to a tenant on the server and ignores
  any tenant the client claims. Postgres row-level security then confines every
  statement to that tenant.
- The Python servers use the MCP SDK 2.3.0 (`uv.lock`).

## Research Findings

### Investigation

Read: both MCP servers, the search path, the engine's authentication and vector
handlers, the plugin's MCP and hook configuration, the MCP specification of
2026-07-28, and the client documentation for Claude Code and claude.ai.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| MCP specification 2026-07-28 | Docs only | Stateless: see F1 |
| MCP Python SDK | No | Listed among the SDKs that support 2026-07-28 at release |
| MCP Java SDK | No, docs only | Offers a Servlet transport and a stateless variant. The pages read do not mention 2026-07-28, the JDK's HTTP server or native images |
| Claude Code, claude.ai connectors | Docs only | See F2 and F3 |

### Key Discoveries

- **F1. The current MCP specification has no sessions. Documented.** Version
  2026-07-28 removed the `initialize` handshake, the `Mcp-Session-Id` header and
  the GET stream. Each POST carries its own protocol version. A server must
  implement `server/discover` and may answer every POST with one JSON object. A
  server may serve older clients on the same endpoint. This fits the engine,
  where each request already stands alone.
- **F2. claude.ai supports OAuth connectors by default. Documented.** Fixed
  request headers are a beta for a limited set of organizations, so a bearer
  token cannot be the only method.
- **F3. Claude Code accepts a URL with a fixed header, a header produced by a
  command, or OAuth. Documented.** Connectors added in claude.ai also appear in
  Claude Code for a person signed in with that account.
- **F4. The specification sets rules for the token. Documented.** A server must
  publish metadata naming its sign-in server (RFC 9728), must check that a token
  was issued for it, and must not pass a client's token on to another service.
- **F5. The local servers assume one tenant per process. Verified by reading.**
  The session token is written to the process environment
  (`src/nexus/mcp/core.py:879`), and the storage client is one per process
  (`src/nexus/mcp_infra.py:116`).
- **F6. The engine can already rerank and exclude sensitive documents. Verified
  by reading.** The search routes take `rerank: true`, and reads take
  `sensitivity: "exclude"` (`VectorHandler`).
- **F7. Narrow token scopes have a pattern to follow. Verified by reading.** The
  `board-read` scope admits a short list of read requests and nothing else, and
  a scope with no rule is refused (`AuthFilter`).
- **F8. Hooks are mostly local commands. Verified by reading.** Of the plugin's
  25 hook entries, 23 run a command and 2 call MCP tools on the local server by
  the name `plugin:conexus:nexus` (`conexus/hooks/hooks.json`).

### Critical Assumptions

- [ ] **A1.** The Claude clients in use can call a server that keeps no session,
  under the 2026-07-28 rules or the older ones served beside them.
  — **Status**: Unverified — **Method**: Spike
- [ ] **A2.** The ranking steps that `search` needs can run on the engine with
  the same order as the local tool on a fixed query set.
  — **Status**: Unverified — **Method**: Spike
- [ ] **A3.** The edge can act as, or stand in front of, an OAuth sign-in
  server, and can forward the MCP path with a tenant data token of its own.
  — **Status**: Unverified — **Method**: Source search in the edge repository,
  which was not available for this draft
- [ ] **A4.** A small MCP implementation on the engine's existing HTTP server
  passes a conformance check with a client from an official SDK.
  — **Status**: Unverified — **Method**: Spike

## Proposed Solution

### Approach

The engine serves MCP directly, at two URLs, beside its `/v1` routes. The edge
handles sign-in. Tools are split by where they can run: two remote servers and
one local one. Work starts with read tools, and each later group ships only
after the one before it is in use.

### Technical Design

#### The tool split

| Server | Runs | Holds | Tools |
| --- | --- | --- | --- |
| Knowledge, `/mcp/knowledge` | Engine | Search, stored documents and the catalog | 22 |
| Workspace, `/mcp/workspace` | Engine | Notes, scratch, saved answer plans, tuples and outgoing mail | 21 |
| Local | The person's machine, stdio, optional | Tools that need the machine, its session or its `claude` program | 14, plus 3 internal hook tools |

These counts exclude the three deprecated `plan_*` aliases, which do not move.

- **Knowledge**: `search`, `query`, `search_metadata_scoped`,
  `search_topic_scoped`, `search_graph_hop`, `search_aspect_scoped`,
  `store_put`, `store_get`, `store_get_many`, `store_list`, `collection_list`,
  `traverse`, and the ten catalog tools.
- **Workspace**: the five `memory_*` tools, `scratch`, `scratch_manage`, the
  three `answer_plan_*` tools, `mailbox_send`, and `tuple_out`, `tuple_rd`,
  `tuple_in`, `tuple_ack`, `tuple_nack`, `tuple_renew`, `tuple_release`,
  `tuple_registry`, `tuple_list` and `tuple_stats`.
- **Local**: `setup`, `setup_status`, `daemon_uninstall`, `procedure_run`,
  `brief`, `mailbox_peek`, the three subscription tools, `nx_tidy`,
  `nx_enrich_beads`, `nx_plan_audit`, `nx_answer` and `nx_answer_report`.

Why two remote servers rather than one: a person who only wants to look things
up adds one URL and sees 22 tools rather than 43. It also lets a credential
cover knowledge without the workspace.

The catalog tools join the search tools, so their names need a prefix. Today
the catalog server's `search` and `list` would collide with, or be confused
with, the search and store tools. In the knowledge server they are
`catalog_search`, `catalog_list` and so on, which are already their function
names in `src/nexus/mcp/catalog.py`. Every other tool keeps its name.

Merging tools, such as the five search tools into one, would change how agents
call them and needs its own measurement. It is left out.

`nx_answer` stays local for now because planning can start a local `claude`
process. RDR-200's continuation mode is the likely route to a remote version.

#### Protocol

- One POST route per server. Every answer is a single JSON object; no stream.
- Methods: `server/discover`, `tools/list` and `tools/call`. For older clients,
  also `initialize` and `notifications/initialized`, with no session id issued.
  A GET or DELETE returns 405.
- A request whose headers disagree with its body, whose protocol version is
  unknown, or whose `Origin` is not allowed is refused as the specification
  says.
- A failed tool returns a result marked as an error, with the same text the
  local tool gives.
- `tools/list` returns tools in a fixed order. Read tools carry the read-only
  hint they carry today.

#### State between calls

No call depends on an earlier one. A tool that needs continuity takes an
explicit argument. Scratch entries belong to a session, so remote `scratch`
takes a handle that a first call returns. The server checks on every call that
the handle belongs to the caller's tenant; holding a handle grants nothing by
itself. A tuple claim already works this way through its `claim_id`.

#### Calling the stores

The MCP handler calls the engine's repository classes directly, in the same
process and under the same `RequestContext` as the `/v1` handlers. It does not
send HTTP requests to itself. Tenant isolation is therefore the existing one.

#### Authentication

1. The client calls the MCP URL without a token and gets 401 with a pointer to
   the sign-in metadata.
2. The person signs in through the edge. The client receives a short-lived token
   issued for that URL.
3. The edge checks the token, then calls the engine with a tenant data token of
   its own. The client's token is never forwarded.

Two new engine scopes, `mcp-read` and `mcp-write`, follow the `board-read`
pattern: they admit the two MCP routes and nothing under `/v1`. The MCP handler
refuses a write tool to an `mcp-read` caller.

A tenant service token in a fixed header is accepted for testing and for
operators. It is not the documented path for users.

#### Sensitive documents

The remote endpoint always asks the engine to exclude sensitive documents, and
there is no argument to change that. This differs from an interactive local
session, which includes them by default. The tool description says so.

#### Ranking

Calibration, frecency, citation boost and the per-file limit move behind one
engine route. The MCP handler and the Python callers both use it. Until that
route exists, remote `search` does not ship. Weights that the local server reads
from `.nexus.yml` in its launch directory become request parameters with the
built-in defaults; a remote caller has no launch directory.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| MCP routes | `NexusService.java` route table and filter chain | Extend |
| Token scopes | `AuthFilter`, `TokenStore`, `BoardReadGuard` | Extend, same pattern |
| Tool bodies | Repository classes behind the `/v1` handlers | Reuse |
| Text output of tools | `src/nexus/mcp/core.py`, `catalog.py` | Reimplement on the engine for each moved tool, pinned to the Python output by shared fixtures |
| Ranking | `search_engine.py`, `scoring.py` | Replace with an engine route used by both |
| Local servers | `nx-mcp`, `nx-mcp-catalog` | Keep for local mode |

### Decision Rationale

The engine already authenticates each request, isolates tenants in Postgres and
treats requests independently, which is what the current MCP specification asks
for. The cost is that tool text and ranking must exist on the engine. For
ranking that cost buys one shared implementation. For tool text it is real
duplication, limited by shared fixtures and by moving tools in groups.

## Alternatives Considered

### Alternative 1: Host the existing Python servers over HTTP

**Description**: Run `nx-mcp` beside the engine, using the SDK's HTTP support.

**Pros**:

- All tool logic, ranking included, works as it is.
- The SDK supplies the protocol.

**Cons**:

- The servers hold one tenant's token, storage client and caches per process
  (F5). Serving several tenants needs every such global found and removed in a
  module of about 17,000 lines. One missed global shows one tenant's data to
  another.
- One process per tenant avoids that but adds a fleet to run.

**Reason for rejection**: the isolation risk sits in the layer with no
row-level security beneath its caches. If A2 or A4 fails, one process per tenant
is the fallback to reconsider.

### Alternative 2: A thin remote server that forwards to `/v1`

**Description**: A separate small service speaks MCP and calls the engine.

**Pros**:

- The engine does not change.

**Cons**:

- Tool text and ranking must still be written there.
- One more service to deploy and version against the engine.

**Reason for rejection**: it has the costs of the chosen approach and adds a
deployment.

### Briefly Rejected

- **Keep the topic split and serve both servers remotely**: `setup`,
  `daemon_uninstall` and `procedure_run` cannot work from a URL.
- **One remote server with every remote tool**: 43 tools in every session, and
  no way to grant knowledge without the workspace.
- **Fixed bearer tokens as the user path**: ruled out by Gap 2 and F2.

## Trade-offs

### Consequences

- Positive: web, phone and new containers reach Nexus with a URL and a sign-in.
- Positive: local and remote search share one ranking implementation.
- Negative: tool text exists in Python and Java for as long as local mode keeps
  its stdio servers.
- Negative: remote tools have a different name prefix from the plugin's, so
  skills that name `mcp__plugin_conexus_nexus__<tool>` do not match them.
- Negative: the remote surface depends on work in the edge repository.

### Risks and Mitigations

- **Risk**: A person has both the plugin and the connector, and the model sees
  each tool twice.
  **Mitigation**: the plugin's setup check reports it and says which to turn off.
- **Risk**: The two implementations of a tool's text drift apart.
  **Mitigation**: one set of recorded inputs and outputs, run against both.
- **Risk**: Text stored in Nexus reaches a remote model and carries instructions.
  **Mitigation**: the first release is read-only. Write tools need a separate
  scope that the person grants.
- **Risk**: A long wait on a tuple exceeds the edge's request limit.
  **Mitigation**: the engine's existing 25-second cap applies. It is checked
  against the edge's limit before the workspace server ships.

### Failure Modes

- **Visible**: a missing or expired token gives 401 and starts a new sign-in. An
  unknown protocol version names the versions supported.
- **Silent**: a wrong ranking looks like a normal answer. The fixed query set in
  the Test Plan is the detector.
- **Diagnosis**: each request carries the engine's correlation id. The MCP
  handler logs the tool name and outcome under it, never the arguments.

## Implementation Plan

### Prerequisites

- [ ] A1 to A4 verified
- [ ] The edge owner agrees the sign-in flow and the route list

### Minimum Viable Validation

From claude.ai, on a device with no Nexus install, a person adds the knowledge
URL, signs in, and gets a correct answer from `search` followed by `store_get`.
A second tenant running the same query sees none of the first tenant's data.

### Phase 1: Code Implementation

#### Step 1: Protocol and one tool

The knowledge route with `server/discover`, `tools/list`, `tools/call` and
`collection_list`, on a local engine, called by an official SDK client. This
settles A1 and A4.

#### Step 2: Ranking on the engine

The shared ranking route. The Python callers switch to it first, so it is proven
on existing traffic before any remote caller depends on it. This settles A2.

#### Step 3: Knowledge read tools

`search`, the store readers, the catalog readers, the scoped searches,
`traverse`, and `query` last because its body is the largest.

#### Step 4: Read scope

The `mcp-read` scope and its refusal tests.

### Phase 2: Operational Activation

#### Activation Step 1: Sign-in at the edge

Metadata, the sign-in flow and forwarding of the MCP paths, in the edge
repository. This needs an engine release first.

#### Activation Step 2: Run the validation

The Minimum Viable Validation, then documentation of the URL.

### Phase 3: Writes and the workspace

The `mcp-write` scope and the knowledge write tools, then the workspace server.
It starts only after Phase 2 is in use.

### Phase 4: The plugin

The plugin offers the remote servers to a managed user and keeps the local
server for the tools that need it. Skills that name tools by their full plugin
name are updated in the same step, and the hooks keep calling the local server.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| Sign-in grants (edge) | In scope | In scope | In scope, revoke | In scope | N/A |
| `mcp-read` and `mcp-write` tokens (engine) | Existing token routes | Existing | Existing revoke | Existing | N/A |

### New Dependencies

None planned on the engine. If A4 fails, the MCP Java SDK is the candidate; its
license and native-image behaviour must be checked first.

## Test Plan

- **Scenario**: An official SDK client lists and calls each remote tool
  — **Verify**: no protocol error, under both supported protocol versions
- **Scenario**: Two tenants store different text and run the same search
  — **Verify**: neither sees the other's rows
- **Scenario**: A mint credential, an expired token and an `mcp-read` token
  calling a write tool — **Verify**: each is refused with the documented status
- **Scenario**: An `mcp-read` token calls a `/v1` route — **Verify**: refused
- **Scenario**: A sensitive document matches a remote search — **Verify**: it is
  absent from every remote read tool
- **Scenario**: The fixed query set runs through local and remote `search`
  — **Verify**: same rows in the same order
- **Scenario**: Recorded inputs for each moved tool run in Python and on the
  engine — **Verify**: identical text
- **Scenario**: A scratch handle from one tenant is used by another
  — **Verify**: refused

## Validation

### Testing Strategy

1. **Scenario**: Protocol, scope and isolation tests on a local engine with real
   Postgres.
   **Expected**: all pass, and each refusal test is shown to fail when its check
   is removed.
2. **Scenario**: The Minimum Viable Validation on the managed service.
   **Expected**: a correct answer with nothing installed on the device.

### Performance Expectations

A remote call replaces the client process's several requests with one. Time to
answer for `search` is measured for both paths on the fixed query set and
recorded before Phase 2. No target is set in advance.

## Open Questions

1. Should the workspace server be remote at all in the first year, or is
   knowledge enough? Phase 3 can be dropped without changing Phases 1 and 2.
2. Is a sign-in per person, with several people in one tenant, needed at the
   start? The design allows it, but the engine records only the tenant.
3. Should a remote caller ever be allowed to see sensitive documents? This draft
   says no.

## Finalization Gate

Not run. This is a draft: A1 to A4 are unverified, and the edge repository has
not been read.

## References

- `src/nexus/mcp/core.py`, `src/nexus/mcp/catalog.py`,
  `src/nexus/mcp_infra.py`, `src/nexus/search_engine.py`
- `service/src/main/java/dev/nexus/service/NexusService.java` and
  `http/AuthFilter.java`, `http/BoardReadGuard.java`, `http/VectorHandler.java`
- `conexus/.mcp.json`, `conexus/hooks/hooks.json`, `docs/mcp-servers.md`,
  `docs/managed-onboarding.md`
- [MCP 2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md)
- [MCP Streamable HTTP](https://modelcontextprotocol.io/specification/draft/basic/transports/streamable-http.md)
  and [authorization](https://modelcontextprotocol.io/specification/draft/basic/authorization.md)
- [Claude connector authentication](https://claude.com/docs/connectors/building/authentication.md)
- [Claude Code MCP](https://code.claude.com/docs/en/mcp.md)

## Revision History

- 2026-12-26: First draft.
