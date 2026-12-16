#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: engine
# guards: nexus-1vogq, RDR-191, 2026-12-06-duplicate-A8-entry, a407cbc45a; service/src/main/java/dev/nexus/service/http,src/nexus/db,src/nexus/catalog
# class: U
"""Both-halves wire-contract tripwire (nexus-1vogq).

THE BUG CLASS. ``498c92953`` (RDR-191 GATE-2: manifest ``collection`` became
NOT NULL at the store) changed both the engine's request validation AND every
``src/nexus`` client caller in the same commit -- except the raw
``cat._post("/import/chunk", ...)`` envelopes hand-built in one test file,
which carry no client-method signature for a contract change to reconcile
against and were therefore structurally invisible to a signature-diff review.
The engine tag (``engine-service-v0.1.73``) deployed to the managed service
before any client release carried the fix, so every released client (up to
and including v7.6.1) 400'd on manifest writes -- full forensic trace in T2
``nexus/rdr-191-manifest-400-caller-trace-2026-08-14`` [22490]. Sibling bead
nexus-86mx2 adds a gate leg that runs the CURRENTLY PUBLISHED client against a
candidate engine before deploy; this module is the complementary STATIC
tripwire that flags the commit class at review/release time, before a gate run
is even needed, and covers the hand-built-test-envelope blind spot the 2026-
08-14 bead comment called out explicitly.

WHAT COUNTS AS "BOTH HALVES". A commit is flagged when it touches:

    (a) the engine tree -- any path under ``service/``, and
    (b) the client wire surface -- either
        (b1) a ``src/nexus/**/*.py`` file whose name STARTS WITH ``http_``
             (the stable naming convention for every T1/T2/T3 wire client in
             this tree -- catalog, vector, pipeline, scratch, aspect queue,
             taxonomy, telemetry, ... -- see :func:`_is_client_module_path`),
             or contains one of :data:`_CLIENT_FILE_SUBSTRINGS` (the non-
             ``http_``-named modules that still own wire-contract calls:
             ``mcp_infra``, ``store_hook``, the ``indexer`` family), or
        (b2) a ``tests/**/*.py`` file whose content (AT THAT COMMIT) contains
             a raw ``_post("/manifest...`` or ``_post("/import...`` envelope
             -- the class the 2026-08-14 bead comment added: a hand-built test
             body has no method signature to diff against, so path-only
             detection on client MODULES is structurally blind to it.

RECURSIVE-GAP GUARD (2026-08-14 consolidated review, T2 [22513]). (b1)'s
coverage rule is itself just a list/pattern -- and a coverage rule that only
knows about TODAY's client modules silently escapes its own lint the moment a
NEW one starts issuing wire calls. :func:`live_client_modules_missing_coverage`
closes this by scanning the LIVE ``src/nexus/**/*.py`` tree (not a commit
diff) for the same raw-envelope idiom used in (b2), and failing loudly if any
match is NOT covered by (b1) -- see its docstring. This is why (b1) prefers
the structural ``http_`` prefix over an enumerated list: an enumerated list
of "modules that today own wire calls" is exactly the shape that reopens this
gap on the next new module; a naming CONVENTION does not.

(a) is deliberately the FULL ``service/`` tree, not the narrower
``service/src/main/java/**/http/**`` / ``changelog/**`` surface one might
reach for first. ``8c75a61a3`` (F8c indexer guard, one of the three known
members this module's non-vacuity test pins) touches ONLY a
``service/src/test/java/**`` regression test on the engine side -- no
main-code, no changelog. The T2 [22490] Q3b census already validated the
full-``service/``-tree intersection as the right methodology ("exhaustive for
single-commit pairs"); narrowing to main/http+changelog would silently drop
this exact known member. A tripwire's failure mode should be over-flagging
(cheap: write one ledger line) never under-flagging (expensive: the outage
this module exists to prevent), so the broader surface is the correct choice.

THE LEDGER CONTRACT (mirrors ``conexus/PENDING_RELEASE.md``'s shape and
``tests/test_plugin_release_drift_ledger.py``'s enforcement pattern). A
checked-in ledger (default :data:`DEFAULT_LEDGER_PATH`) declares every flagged
commit under an ``## Unshipped`` section, naming the owning bead and the
engine tag that carries its engine half. Two failure modes, symmetric with the
plugin drift ledger:

    - UNDECLARED: a flagged commit in ``<newest v* tag>..HEAD`` absent from
      the ledger's Unshipped section.
    - STALE: an Unshipped entry whose commit is now an ancestor of the newest
      published ``v*`` tag -- the client half shipped; the entry must move to
      the ``## Shipped`` history section (or be deleted), never linger.

Usage::

    uv run python scripts/check_wire_contract_pairing.py
    uv run python scripts/check_wire_contract_pairing.py --rev-range v7.6.1..HEAD

Release-tree mode (nexus-mm3u5), the release preflight's ``wire-ledger-shipped`` leg::

    uv run python scripts/check_wire_contract_pairing.py --release-tree

On a RELEASE tree (``pyproject.toml``'s version newer than the newest published
``v*`` tag) it fails if ``## Unshipped`` still holds an entry whose commit is an
ancestor of HEAD: those entries ship in this release and go STALE the moment the
tag exists. On any other tree it prints NOT-APPLICABLE and exits 0.

Report-only duplicate check (RDR-258 rule (h), incident 2026-12-06): a sha that
appears on two bullets of ``## Unshipped`` prints a ``WARNING`` line naming the
sha and its line numbers on stderr. It never changes the exit code. ``## Shipped``
is not checked: it is append-at-release and multi-bullet by design, while
Unshipped is where a rewrite leaves a stale copy.

Exit codes: ``0`` ledger and detected state agree (nothing undeclared, nothing
stale); ``1`` undeclared and/or stale entries found; ``2`` git state could not
be interrogated ("could not verify" is never "must be fine").
"""
from __future__ import annotations

import argparse
import pathlib
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

#: House-consistent home for this ledger: alongside the other durable
#: process docs in docs/, not conexus/ (that PENDING_RELEASE.md ledger is
#: plugin-pin-specific machinery; this one is a repo-wide release-process
#: artifact with no plugin-pin dependency).
DEFAULT_LEDGER_PATH = _REPO_ROOT / "docs" / "wire-contract-pending.md"

#: The engine-side surface. Deliberately the whole service/ tree -- see the
#: module docstring's "WHAT COUNTS AS BOTH HALVES" section for why the
#: narrower main/http + changelog surface would miss a known member.
_ENGINE_PREFIX = "service/"

#: Client modules that own wire-contract method signatures beyond the
#: structural ``http_*`` naming convention (see :func:`_is_client_module_path`)
#: -- RDR-191 census, T2 [22490] Q3: the manifest/collection glue, and the
#: indexer family that drives batched manifest writes (doc_indexer.py,
#: code_indexer.py, prose_indexer.py, indexer.py, indexer_utils.py all match
#: via the "indexer" substring -- confirmed grep, all are real manifest-write
#: producers per [22490] Q2(b)).
#:
#: DELIBERATELY DOES NOT list the http_* clients (http_catalog_client,
#: http_vector_client, ...) -- 2026-08-14 consolidated review (T2 [22513]):
#: an enumerated list here is the SAME recursive gap the module docstring's
#: over-flag/never-under-flag principle exists to avoid. A NEW http_*_store.py
#: (there are ten: http_aspect_queue, http_centroid_store, http_chash_index,
#: http_document_aspects_store, http_document_highlights_store,
#: http_memory_store, http_pipeline_client, http_plan_library,
#: http_scratch_store, http_taxonomy_store, http_telemetry_store,
#: http_token_store, plus catalog/vector) would silently escape an enumerated
#: list every time one is added. ``http_`` is a STABLE, load-bearing naming
#: convention across every T1/T2/T3 wire client in src/nexus/ -- see
#: :func:`_is_client_module_path`, which recognizes it structurally.
_CLIENT_FILE_SUBSTRINGS = (
    "mcp_infra",
    "store_hook",
    "indexer",
)

#: Hand-built test envelope shape (2026-08-14 bead comment): a raw
#: ``cat._post("/manifest/...")`` or ``cat._post("/import/...")`` call has no
#: client-method signature to diff, so a commit that only edits a client
#: METHOD is structurally blind to a test file carrying one of these. Matches
#: `_post("/manifest...` and `_post('/import...` etc.
_TEST_POST_RE = re.compile(r"""_post\(\s*["']/(?:manifest|import)""")

#: Sentinel for "could not read from git" -- distinct from "read cleanly and
#: found nothing empty", same idiom as the sibling release-gate scripts.
GIT_UNAVAILABLE = object()


def _git(
    *args: str, repo_root: pathlib.Path | None = None, timeout: int = 30
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root or _REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def newest_client_tag(repo_root: pathlib.Path | None = None) -> str | object:
    """Newest published ``vX.Y.Z`` client tag, or :data:`GIT_UNAVAILABLE`."""
    proc = _git("tag", "-l", "v[0-9]*", "--sort=-v:refname", repo_root=repo_root)
    if proc.returncode != 0:
        return GIT_UNAVAILABLE
    tags = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return tags[0] if tags else None


def is_ancestor(
    commit: str, ref: str, repo_root: pathlib.Path | None = None
) -> object:
    """``True``/``False``, or :data:`GIT_UNAVAILABLE` if git could not answer."""
    proc = _git(
        "merge-base", "--is-ancestor", commit, ref, repo_root=repo_root
    )
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    return GIT_UNAVAILABLE


def _is_engine_path(path: str) -> bool:
    return path.startswith(_ENGINE_PREFIX)


#: Client files that put a request body on the wire without being named ``http_*``: the key table the chunk-key plan
#: (``bypass_prefixes``, ``allowed_keys``) is rendered from, and the ``nx t3`` verbs that send it and read the engine's
#: reasons back. Named, not a whole directory: ``src/nexus/tables/`` holds tables the engine never sees. Found by
#: nexus-p2m1x.39, where a commit changing the engine's accepted plan and the client's rendered one was classified as
#: engine-only and the ledger was never asked.
_CLIENT_WIRE_FILES = (
    "src/nexus/tables/chunk_metadata_keys.py",
    "src/nexus/tables/chunk-metadata-keys.toml",
)
_CLIENT_WIRE_PREFIXES = ("src/nexus/commands/t3_cmds/",)


def _is_client_module_path(path: str) -> bool:
    if path in _CLIENT_WIRE_FILES:
        return True
    if not (path.startswith("src/nexus/") and path.endswith(".py")):
        return False
    if path.startswith(_CLIENT_WIRE_PREFIXES):
        return True
    name = pathlib.PurePosixPath(path).name
    # ``http_*`` is the stable naming convention for every T1/T2/T3 wire
    # client in this tree (catalog, vector, pipeline, scratch, aspect queue,
    # taxonomy, telemetry, token, memory, plan library, ... -- verified
    # exhaustively: every src/nexus/**/http_*.py IS a wire client, by grep).
    # Structural, not enumerated -- a NEW http_*_store.py is covered on day
    # one, closing the recursive gap an enumerated list would reopen.
    if name.startswith("http_"):
        return True
    return any(substr in name for substr in _CLIENT_FILE_SUBSTRINGS)


def _touched_paths(
    commit: str, repo_root: pathlib.Path | None = None
) -> list[str]:
    proc = _git("show", "--name-only", "--format=", commit, repo_root=repo_root)
    if proc.returncode != 0:
        raise RuntimeError(
            f"git show --name-only {commit}: {proc.stderr.strip()}"
        )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _file_content_at(
    commit: str, path: str, repo_root: pathlib.Path | None = None
) -> str | None:
    """File content at ``commit``, or ``None`` if unreadable (deleted, binary).

    A read failure here is a soft "not a test envelope match", not a hard
    error -- a commit that DELETES the only offending test file, for example,
    should not crash the detector.
    """
    proc = _git("show", f"{commit}:{path}", repo_root=repo_root)
    if proc.returncode != 0:
        return None
    return proc.stdout


def _is_client_test_envelope(
    commit: str, path: str, repo_root: pathlib.Path | None = None
) -> bool:
    if not (path.startswith("tests/") and path.endswith(".py")):
        return False
    content = _file_content_at(commit, path, repo_root=repo_root)
    if content is None:
        return False
    return bool(_TEST_POST_RE.search(content))


def live_client_modules_missing_coverage(
    repo_root: pathlib.Path | None = None,
) -> list[str]:
    """Drift guard for :data:`_CLIENT_FILE_SUBSTRINGS` / :func:`_is_client_module_path`
    (2026-08-14 consolidated review, T2 [22513] -- "the recursive gap"): a
    substring/naming list that only covers TODAY's known client modules
    silently escapes its own lint the moment a new module starts issuing
    wire calls. This scans the LIVE ``src/nexus/**/*.py`` tree (not a single
    commit's diff) with the same ``_TEST_POST_RE`` envelope idiom used for
    test-file detection, and returns every file that issues a raw
    ``_post("/manifest...`` / ``_post("/import...`` wire call but whose path
    :func:`_is_client_module_path` does NOT recognize as a client module --
    i.e. a module :func:`flagged_commits` would silently fail to credit as
    the client half of a both-halves commit.

    Empty list is the passing state. A non-empty return names real gaps in
    the coverage rule -- fix by widening :func:`_is_client_module_path`
    (prefer a structural rule, like the ``http_`` naming convention it
    already recognizes, over appending to the enumerated
    :data:`_CLIENT_FILE_SUBSTRINGS` list, which is exactly how this gap
    recurs).
    """
    root = repo_root or _REPO_ROOT
    src_dir = root / "src" / "nexus"
    offenders: list[str] = []
    if not src_dir.is_dir():
        return offenders
    for file_path in sorted(src_dir.rglob("*.py")):
        try:
            content = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not _TEST_POST_RE.search(content):
            continue
        rel = file_path.relative_to(root).as_posix()
        if not _is_client_module_path(rel):
            offenders.append(rel)
    return offenders


@dataclass(frozen=True)
class FlaggedCommit:
    sha: str
    subject: str
    engine_paths: tuple[str, ...]
    client_paths: tuple[str, ...]


def flagged_commits(
    rev_range: str, repo_root: pathlib.Path | None = None
) -> list[FlaggedCommit]:
    """Commits in ``rev_range`` that touch both the engine and client wire
    surfaces. Raises :class:`RuntimeError` on unreadable git state -- callers
    that want a soft failure should catch it (the CLI does, turning it into
    exit code 2).

    Merge (two-parent) commits are skipped: ``git show --name-only`` of a merge
    prints the COMBINED diff, the files that differ from EVERY parent, so a
    merge of ``develop`` that auto-merges ``service/`` on one side of history
    and an ``http_*`` client on the other lists both without any commit having
    changed both halves together (a ``wbfpw.18`` round-2 merge was flagged
    exactly that way, T2 ``nexus/review-wbfpw18-19-round2-code`` M3). Every
    constituent commit of the merged lines is still in the range and still
    scanned, so a real both-halves commit is not hidden by merging it."""
    proc = _git("log", "--no-merges", "--format=%H\x01%s", rev_range, repo_root=repo_root)
    if proc.returncode != 0:
        raise RuntimeError(f"git log {rev_range}: {proc.stderr.strip()}")
    out: list[FlaggedCommit] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition("\x01")
        paths = _touched_paths(sha, repo_root=repo_root)
        engine_paths = tuple(p for p in paths if _is_engine_path(p))
        if not engine_paths:
            continue
        client_paths = tuple(
            p
            for p in paths
            if _is_client_module_path(p)
            or _is_client_test_envelope(sha, p, repo_root=repo_root)
        )
        if client_paths:
            out.append(
                FlaggedCommit(
                    sha=sha,
                    subject=subject,
                    engine_paths=engine_paths,
                    client_paths=client_paths,
                )
            )
    return out


@dataclass(frozen=True)
class LedgerEntry:
    sha: str
    bead: str
    note: str
    engine_tag: str | None = None
    shipped_in: str | None = None
    #: Direction-safety token (nexus-1emxn choreography (a)): ``True`` when the
    #: note carries ``[additive]`` — OLD client + NEW engine is safe, so the
    #: engine may deploy BEFORE the client tag and no refusal window can open.
    #: ``False`` for an explicit ``[not-additive]``; ``None`` when the entry
    #: carries neither token. Consumers MUST treat ``None`` as not-additive
    #: (fail-safe: an unmarked entry blocks exactly as every entry did before
    #: the token existed).
    additive: bool | None = None


@dataclass
class Ledger:
    unshipped: dict[str, LedgerEntry] = field(default_factory=dict)
    shipped: dict[str, LedgerEntry] = field(default_factory=dict)
    #: Every parsed ``## Shipped`` bullet in file order. ``shipped`` keeps one per sha (the last), but the section is
    #: multi-bullet by design, so a gate that must judge each bullet reads this (nexus-zzbtl.22).
    shipped_entries: list[LedgerEntry] = field(default_factory=list)


@dataclass(frozen=True)
class UnshippedVerdict:
    """One classification of a ledger's ``## Unshipped`` section, shared by
    every gate that reads it (nexus-hcdk3).

    ``blocking`` -- not ``[additive]``: the engine must not deploy ahead of
    the client half. ``additive`` -- ``[additive]``: old client + new engine
    is safe, deploy authorized (nexus-1emxn choreography (a)). The two lists
    partition ``ledger.unshipped``.
    """

    blocking: tuple[LedgerEntry, ...]
    additive: tuple[LedgerEntry, ...]


def classify_unshipped(ledger: Ledger) -> UnshippedVerdict:
    """The ONE place the ``[additive]`` token is interpreted for deploy gates.

    Before nexus-hcdk3 the precondition gate honored the token and the floor
    gate did not, so the same checked-in ledger got exit 0 from one mode and
    exit 1 from the other. Every mode now calls this and cannot disagree.
    ``additive is None`` is fail-safe not-additive, exactly as
    :class:`LedgerEntry` documents.
    """
    return classify_entries(ledger.unshipped.values())


def classify_entries(entries: Iterable[LedgerEntry]) -> UnshippedVerdict:
    """:func:`classify_unshipped`'s rule over any entries: ``additive is True`` is additive, everything else blocks.
    The release-tree read (nexus-zzbtl.22) feeds it the ``## Shipped`` entries tagged with the release as well."""
    blocking: list[LedgerEntry] = []
    additive: list[LedgerEntry] = []
    for entry in entries:
        if entry.additive is True:
            additive.append(entry)
        else:
            blocking.append(entry)
    return UnshippedVerdict(tuple(blocking), tuple(additive))


#: Bullet shape mirrors tests/test_plugin_release_drift_ledger.py's
#: backtick-span idiom: exact spans, one canonical parser feeds both the
#: undeclared and stale checks so they can never drift apart.
_UNSHIPPED_RE = re.compile(
    r"^- `([0-9a-f]{7,40})` -- bead (\S+) -- engine tag `([^`]+)` -- (.+)$"
)
_SHIPPED_RE = re.compile(
    r"^- `([0-9a-f]{7,40})` -- bead (\S+) -- shipped in `([^`]+)` -- (.+)$"
)

#: Where the `## Shipped` section's structural convention BEGINS (bead
#: nexus-h0fo3). A positive declaration, not an inference from absence.
#:
#: Census, 2026-09-12, over all 48 shipped entries: every one names its
#: engine tag, and the direction-safety token is present from
#: engine-service-v0.1.92 onward without a gap. The 16 entries carrying no
#: token at all span v0.1.73 to v0.1.91. Those cannot be backfilled
#: mechanically -- there is no token to move, so giving them one would mean
#: retroactively ADJUDICATING the additivity of pairings that are long gone,
#: a judgment per entry that nobody can now check. Declaring the floor keeps
#: that judgment off the critical path.
#:
#: Safe with enormous margin: engine tags are monotonic and the live engine
#: is well past this, so no future pairing can name a tag below the floor.
#: An entry below it parses with ``additive=None``, which consumers already
#: read as not-additive -- a conservative answer on an unreachable input,
#: never a silent pass.
SHIPPED_CONVENTION_FLOOR = (0, 1, 92)

#: The engine tag inside a shipped entry's note. ANCHORED on the literal
#: "engine half " phrase rather than finding any engine-service-v* string in
#: the note: one in-scope entry (14c97916a) legitimately mentions a second
#: tag in its prose, and an unanchored search would pick between them by
#: accident. Every in-scope entry carries exactly one occurrence of this
#: phrase (measured); the colon variant appears only below the floor.
_SHIPPED_ENGINE_TAG_RE = re.compile(r"engine half:? (engine-service-v\d+\.\d+\.\d+)")

#: Engine-tag version inside a shipped note, for floor comparison only.
_SHIPPED_TAG_VERSION_RE = re.compile(r"engine-service-v(\d+)\.(\d+)\.(\d+)")


def shipped_engine_tag(note: str) -> str | None:
    """The engine tag a shipped entry names, or ``None``."""
    m = _SHIPPED_ENGINE_TAG_RE.search(note)
    return m.group(1) if m else None


def shipped_is_in_convention_scope(note: str) -> bool:
    """Is this shipped entry at or above :data:`SHIPPED_CONVENTION_FLOOR`?

    Keyed on the HIGHEST engine version the note mentions, so an in-scope
    entry that also references an older tag in prose stays in scope.
    """
    versions = [
        tuple(int(x) for x in m) for m in _SHIPPED_TAG_VERSION_RE.findall(note)
    ]
    return bool(versions) and max(versions) >= SHIPPED_CONVENTION_FLOOR


def _shipped_additive_token(note: str) -> bool | None:
    """:func:`_additive_token`'s counterpart for a shipped entry.

    A shipped line carries one field more than an unshipped one -- the
    engine-half clause sits between ``shipped in `vX.Y.Z` `` and the note
    proper -- so the token leads a LATER ``" -- "`` segment rather than the
    note's first character. Segment-anchored, for the same reason
    :func:`_additive_token` is start-anchored: a token that merely appears
    mid-sentence is a mention, not a statement, and reading it as one would
    false-positive into the UNSAFE direction (authorizing an unarmed
    non-additive pairing). A ``[not-additive]`` ANYWHERE still wins, exactly
    as it does for an unshipped entry.
    """
    if "[not-additive]" in note:
        return False
    return True if any(
        seg.startswith("[additive]") for seg in note.split(" -- ")
    ) else None


def _additive_token(note: str) -> bool | None:
    """Direction-safety token LEADING an Unshipped entry's note (nexus-1emxn).

    ``[additive]`` asserts OLD client + NEW engine is safe (the entry's own
    direction-safety prose must back it); ``[not-additive]`` asserts the
    engine half must NOT deploy ahead of the client tag. Absent is ``None``
    (consumers treat as not-additive; pre-token entries keep today's
    blocking behaviour unchanged).

    ANCHORED at the start of the note, deliberately (round-2 review,
    T2 [23829] Important-1): an unanchored substring match would let an
    entry's PROSE that merely mentions "[additive]" — contrasting itself
    with a tagged sibling, say — false-positive into the UNSAFE direction
    (authorizing an early engine deploy). A leading token is a statement;
    a mid-sentence mention is not.
    """
    if note.startswith("[not-additive]"):
        return False
    if note.startswith("[additive]"):
        # A [not-additive] appearing ANYWHERE later contradicts the leading
        # assertion — fail safe (the lint flags the mid-note token so the
        # author resolves it; until then the entry blocks).
        return "[not-additive]" not in note
    return None


def parse_ledger(path: pathlib.Path) -> Ledger:
    ledger = Ledger()
    if not path.is_file():
        return ledger
    section: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## Unshipped"):
            section = "unshipped"
            continue
        if line.startswith("## Shipped"):
            section = "shipped"
            continue
        if line.startswith("## "):
            section = None
            continue
        if section == "unshipped":
            m = _UNSHIPPED_RE.match(line)
            if m:
                sha, bead, tag, note = m.groups()
                ledger.unshipped[sha] = LedgerEntry(
                    sha=sha, bead=bead, note=note, engine_tag=tag,
                    additive=_additive_token(note),
                )
        elif section == "shipped":
            m = _SHIPPED_RE.match(line)
            if m:
                sha, bead, tag, note = m.groups()
                # nexus-h0fo3: populate engine_tag and additive here too.
                # Until then the shipped branch dropped BOTH -- the text
                # carried them, the parsed model did not -- so a gate reading
                # additivity after a release found nothing and silently
                # answered "additive".
                entry = LedgerEntry(
                    sha=sha, bead=bead, note=note, shipped_in=tag,
                    engine_tag=shipped_engine_tag(note),
                    additive=_shipped_additive_token(note),
                )
                ledger.shipped[sha] = entry
                ledger.shipped_entries.append(entry)
    return ledger


def duplicate_unshipped_entries(
    path: pathlib.Path,
) -> list[tuple[str, tuple[int, ...]]]:
    """Report-only accounting check: ``(sha, line numbers)`` for every sha that
    appears on more than one bullet of the ``## Unshipped`` section.

    :func:`parse_ledger` keys entries by sha, so a second bullet for one commit
    silently replaces the first and no other gate sees it. The 2026-12-06
    incident: a407cbc45a rewrote the P4.3 line and re-added a stale older copy
    of the 8777703c6c entry beside the current one. Exact sha match only; the
    same commit under an abbreviated and a full sha is not caught.

    ``## Shipped`` is not checked: it is append-at-release and multi-bullet by
    design (one bullet per route or change of one commit), while Unshipped is
    where a rewrite leaves a stale copy.
    """
    if not path.is_file():
        return []
    seen: dict[str, list[int]] = {}
    in_unshipped = False
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("## "):
            in_unshipped = line.startswith("## Unshipped")
        elif in_unshipped:
            m = _UNSHIPPED_RE.match(line)
            if m:
                seen.setdefault(m.group(1), []).append(lineno)
    return [(sha, tuple(linenos)) for sha, linenos in seen.items() if len(linenos) > 1]


def _sha_declared(sha: str, ledger: Ledger) -> bool:
    """A flagged full 40-char sha is declared if any ledger key -- Unshipped
    OR Shipped -- is a prefix of it (ledger entries may use abbreviated shas).

    Shipped counts as declared (nexus-55r6o follow-up, v7.11.0 release PR):
    a release PR that carries a both-halves commit's client half moves its
    entry Unshipped -> Shipped BEFORE the tag exists -- the exact remedy
    ci.yml's release-ledger-gate comment prescribes, since that gate blocks
    on any non-additive Unshipped entry. Until
    the tag publishes, the commit stays inside the scanned
    ``<newest published tag>..HEAD`` range, so counting only Unshipped here
    made the two checks contradictory for every release-PR window. Counting
    a Shipped declaration is sound because both halves live in ONE commit:
    any flagged commit is reachable from HEAD, so its client half is in the
    tree by construction -- there is no state where a Shipped claim can hide
    a missing client half. The STALE check below still forces Unshipped
    entries over to Shipped once the tag publishes."""
    return any(
        sha.startswith(key) for key in (*ledger.unshipped, *ledger.shipped)
    )


@dataclass(frozen=True)
class EvalResult:
    undeclared: tuple[FlaggedCommit, ...]
    stale: tuple[LedgerEntry, ...]

    @property
    def ok(self) -> bool:
        return not self.undeclared and not self.stale


def evaluate(
    flagged: list[FlaggedCommit],
    ledger: Ledger,
    newest_tag: str | object,
    repo_root: pathlib.Path | None = None,
) -> EvalResult | object:
    """Compare detected flagged commits against the ledger.

    Returns :data:`GIT_UNAVAILABLE` if staleness could not be verified (a
    ledger entry's ``is_ancestor`` check failed to answer) -- never silently
    treats "could not verify" as "must be clean".
    """
    undeclared = tuple(
        c for c in flagged if not _sha_declared(c.sha, ledger)
    )
    stale: list[LedgerEntry] = []
    if newest_tag not in (None, GIT_UNAVAILABLE):
        for entry in ledger.unshipped.values():
            ancestor = is_ancestor(entry.sha, str(newest_tag), repo_root=repo_root)
            if ancestor is GIT_UNAVAILABLE:
                return GIT_UNAVAILABLE
            if ancestor:
                stale.append(entry)
    return EvalResult(undeclared=undeclared, stale=tuple(stale))


def _format_report(
    result: EvalResult, scanned_range: str, newest_tag: str, ledger_path: pathlib.Path
) -> str:
    lines: list[str] = []
    if result.undeclared:
        lines.append(
            f"UNDECLARED ({len(result.undeclared)}): commit(s) in "
            f"{scanned_range} touch both the engine tree (service/) and the "
            f"client wire surface but are absent from {ledger_path}'s "
            "## Unshipped section:"
        )
        for c in result.undeclared:
            lines.append(f"  {c.sha}  {c.subject}")
            lines.append(f"    engine: {', '.join(c.engine_paths[:3])}"
                          f"{' ...' if len(c.engine_paths) > 3 else ''}")
            lines.append(f"    client: {', '.join(c.client_paths[:3])}"
                          f"{' ...' if len(c.client_paths) > 3 else ''}")
        lines.append(
            "Add a line to the ## Unshipped section naming the owning bead "
            "and the engine tag carrying this commit's engine half."
        )
    if result.stale:
        if lines:
            lines.append("")
        lines.append(
            f"STALE ({len(result.stale)}): ## Unshipped entries whose commit "
            f"is now an ancestor of {newest_tag} -- the client half shipped, "
            f"move these to ## Shipped in {ledger_path}:"
        )
        for e in result.stale:
            lines.append(f"  {e.sha}  bead {e.bead}  ({e.note})")
    return "\n".join(lines)


def check(
    rev_range: str | None = None,
    ledger_path: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> int:
    root = repo_root or _REPO_ROOT
    path = ledger_path or DEFAULT_LEDGER_PATH

    newest = newest_client_tag(repo_root=root)
    if newest is GIT_UNAVAILABLE:
        print(
            "WIRE-CONTRACT CHECK FAILED: could not read v* tags from git. "
            "Cannot verify -- treat as a failed gate, not a pass.",
            file=sys.stderr,
        )
        return 2
    if newest is None and rev_range is None:
        print(
            "WIRE-CONTRACT CHECK FAILED: zero v* tags visible. Either the "
            "checkout has no tags (CI: fetch-tags: true) or the tag "
            "namespace changed.",
            file=sys.stderr,
        )
        return 2

    resolved_range = rev_range or f"{newest}..HEAD"
    try:
        flagged = flagged_commits(resolved_range, repo_root=root)
    except RuntimeError as exc:
        print(f"WIRE-CONTRACT CHECK FAILED: {exc}", file=sys.stderr)
        return 2

    ledger = parse_ledger(path)
    # Report mode (RDR-258 rule (h)): a warning line, never an exit-code change.
    for sha, linenos in duplicate_unshipped_entries(path):
        print(
            f"WARNING (report only, exit status unchanged): duplicate ledger "
            f"entry for {sha} in ## Unshipped of {path}, lines "
            f"{', '.join(map(str, linenos))}; keep the current one and delete "
            "the stale copy.",
            file=sys.stderr,
        )
    result = evaluate(flagged, ledger, newest, repo_root=root)
    if result is GIT_UNAVAILABLE:
        print(
            "WIRE-CONTRACT CHECK FAILED: could not verify ledger-entry "
            "staleness against git. Treat as a failed gate, not a pass.",
            file=sys.stderr,
        )
        return 2

    if not result.ok:
        print(
            _format_report(result, resolved_range, str(newest), path),
            file=sys.stderr,
        )
        return 1

    print(
        f"wire-contract ledger clean: {len(flagged)} both-halves commit(s) "
        f"in {resolved_range}, all declared and current against {path}"
    )
    return 0


# ---------------------------------------------------------------------------
# --release-tree (nexus-mm3u5): the release preflight's wire-ledger-shipped leg.
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def _version_tuple(text: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.match(text.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def pyproject_version(repo_root: pathlib.Path | None = None) -> str | None:
    """``[project].version`` of the tree's ``pyproject.toml``, or ``None`` if unreadable."""
    path = (repo_root or _REPO_ROOT) / "pyproject.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    version = data.get("project", {}).get("version")
    return version if isinstance(version, str) else None


@dataclass(frozen=True)
class ReleaseTreeVerdict:
    #: ``True`` when pyproject's version is newer than the newest published ``v*`` tag.
    applicable: bool
    #: Names the version and the tag compared, so a verdict is never an unexplained boolean.
    reason: str


def release_tree_verdict(
    repo_root: pathlib.Path | None = None,
) -> ReleaseTreeVerdict | object:
    """Is this a release tree? :data:`GIT_UNAVAILABLE` when that cannot be established
    (no readable tag, no readable pyproject version): never read as "not a release"."""
    newest = newest_client_tag(repo_root=repo_root)
    if newest is GIT_UNAVAILABLE or newest is None:
        return GIT_UNAVAILABLE
    tree_version = pyproject_version(repo_root)
    tree = _version_tuple(tree_version) if tree_version else None
    tag = _version_tuple(str(newest))
    if tree is None or tag is None:
        return GIT_UNAVAILABLE
    applicable = tree > tag
    relation = "newer than" if applicable else "not newer than"
    return ReleaseTreeVerdict(
        applicable=applicable,
        reason=f"pyproject version {tree_version} is {relation} the newest tag {newest}",
    )


def check_release_tree(
    ledger_path: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> int:
    """Exit code for ``--release-tree``: 0 pass or NOT-APPLICABLE, 1 shipping entries left in
    ``## Unshipped``, 2 repository state could not answer."""
    root = repo_root or _REPO_ROOT
    path = ledger_path or DEFAULT_LEDGER_PATH
    verdict = release_tree_verdict(repo_root=root)
    if verdict is GIT_UNAVAILABLE:
        print(
            "WIRE-LEDGER-SHIPPED CHECK FAILED: could not establish whether this is a release "
            "tree (need a readable pyproject version and at least one v* tag). Cannot verify -- "
            "treat as a failed gate, not a pass.",
            file=sys.stderr,
        )
        return 2
    assert isinstance(verdict, ReleaseTreeVerdict)
    if not verdict.applicable:
        print(f"wire-ledger-shipped NOT-APPLICABLE: not a release tree ({verdict.reason})")
        return 0

    shipping: list[LedgerEntry] = []
    for entry in parse_ledger(path).unshipped.values():
        ancestor = is_ancestor(entry.sha, "HEAD", repo_root=root)
        if ancestor is GIT_UNAVAILABLE:
            print(
                f"WIRE-LEDGER-SHIPPED CHECK FAILED: could not verify whether {entry.sha} "
                f"(bead {entry.bead}) is an ancestor of HEAD. Treat as a failed gate, not a pass.",
                file=sys.stderr,
            )
            return 2
        if ancestor:
            shipping.append(entry)
    if shipping:
        names = ", ".join(f"{e.sha[:9]} ({e.bead})" for e in shipping)
        noun = "entry" if len(shipping) == 1 else "entries"
        lines = [
            f"WIRE-LEDGER-SHIPPED FAILED: {len(shipping)} ## Unshipped {noun} in {path.name} "
            f"ship in this release ({verdict.reason}): {names}"
        ]
        lines += [f"  {e.sha}  bead {e.bead}" for e in shipping]
        lines.append(
            "Remedy: release skill Step 4b. Move each to ## Shipped in the release commit, in the "
            "Shipped form: - `<sha>` -- bead <id> -- shipped in `vX.Y.Z` -- engine half "
            "engine-service-vA.B.C (<when it deployed>) -- [additive] <note>. Left in ## Unshipped "
            "they go STALE when the tag exists and turn develop's -m lint red."
        )
        print("\n".join(lines), file=sys.stderr)
        return 1
    print(f"wire-ledger-shipped clean: release tree ({verdict.reason}), no ## Unshipped entry ships in it")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rev-range",
        default=None,
        help="Commit range to scan (default: <newest published v* tag>..HEAD).",
    )
    parser.add_argument(
        "--ledger",
        type=pathlib.Path,
        default=None,
        help=f"Ledger path (default: {DEFAULT_LEDGER_PATH}).",
    )
    parser.add_argument(
        "--release-tree",
        action="store_true",
        help="Release-preflight mode: on a release tree, fail if ## Unshipped holds an entry "
        "whose commit is an ancestor of HEAD; NOT-APPLICABLE elsewhere.",
    )
    parser.add_argument(
        "--repo-root",
        type=pathlib.Path,
        default=None,
        help="Repository to interrogate (default: this script's repository).",
    )
    args = parser.parse_args(argv)
    if args.release_tree:
        return check_release_tree(ledger_path=args.ledger, repo_root=args.repo_root)
    return check(rev_range=args.rev_range, ledger_path=args.ledger, repo_root=args.repo_root)


if __name__ == "__main__":
    sys.exit(main())
