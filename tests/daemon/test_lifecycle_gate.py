# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: RDR-149; src/nexus/daemon
# class: A
"""RDR-149 P6: the daemon-lifecycle standing gate, mechanically enforced.

The standing gate (``src/nexus/daemon/AGENTS.md``) says any future lifecycle
fix lands in the shared primitive plus the conformance suite, never in one
tier's bespoke copy. A docs rule alone degrades to "hope" for a fast-moving
or context-compressed agent, so this test is the tripwire -- the lifecycle
analogue of ``test_storage_boundary_lint.py`` (RDR-120/146 boundary-lint
discipline). It fails CI if a deleted bespoke pattern is reintroduced or if
the lease record is reimplemented outside the primitive.

It does NOT try to ban lifecycle *verbs* in tier consumers (they legitimately
orchestrate publish/heartbeat/relinquish by CALLING the primitive); it bans
the specific dead-code shapes P5 removed and pins the primitive's single
source of truth.
"""
from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
SRC_ROOT = REPO_ROOT / "src" / "nexus"
PRIMITIVE = SRC_ROOT / "daemon" / "service_registry.py"

# The bespoke T1 addr-file lifecycle functions deleted in RDR-149 P5. None may
# be redefined anywhere in the package: liveness is lease freshness (TTL), not
# a pid-keyed addr file. (RDR-149 §Validation: "no per-tier orphan sweep".)
_BANNED_DEFS = (
    "write_t1_addr",
    "read_t1_addr_for",
    "unlink_t1_addr",
    "t1_addr_path",
    "sweep_orphan_t1_addr_files",
)

_ALLOW_TOKEN = "# lifecycle-gate-allow:"


def _py_files() -> list[pathlib.Path]:
    return [p for p in SRC_ROOT.rglob("*.py") if "__pycache__" not in p.parts]


def test_deleted_addr_file_functions_stay_deleted() -> None:
    """No bespoke pid-keyed T1 addr-file function is redefined (P5 deletion
    stays at zero). Reintroducing one is the exact recurrence the gate stops."""
    offenders: list[str] = []
    for path in _py_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.lstrip()
            for name in _BANNED_DEFS:
                if stripped.startswith(f"def {name}(") and _ALLOW_TOKEN not in line:
                    rel = path.relative_to(REPO_ROOT)
                    offenders.append(f"{rel}:{lineno}: def {name}")
    assert not offenders, (
        "RDR-149 lifecycle gate: a deleted bespoke addr-file function was "
        "reintroduced. Lifecycle ownership/liveness lives in the leased "
        "registry (daemon/service_registry.py), not a pid-keyed addr file. "
        "Offenders:\n  " + "\n  ".join(offenders)
    )


def test_lease_record_defined_only_in_primitive() -> None:
    """``LeaseRecord`` -- the on-disk lease shape -- is defined exactly once,
    in the primitive. A tier defining its own lease record is reimplementing
    the substrate (the bug class the gate exists to prevent)."""
    definitions: list[pathlib.Path] = []
    for path in _py_files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("class LeaseRecord") and _ALLOW_TOKEN not in line:
                definitions.append(path)
    assert definitions == [PRIMITIVE], (
        "RDR-149 lifecycle gate: LeaseRecord must be defined ONLY in "
        "daemon/service_registry.py (the single substrate). Found: "
        f"{[str(p.relative_to(REPO_ROOT)) for p in definitions]}"
    )


def test_election_flock_only_in_primitive() -> None:
    """The per-scope election flock (``_elect``) is a method of the primitive's
    ``ServiceRegistry`` only. A tier opening its own per-scope election lock is
    bespoke election outside the substrate (RDR-149 §Validation)."""
    offenders: list[str] = []
    for path in _py_files():
        if path == PRIMITIVE:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("def _elect(") and _ALLOW_TOKEN not in line:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}")
    assert not offenders, (
        "RDR-149 lifecycle gate: a per-scope election flock was defined "
        "outside the primitive. Election lives in ServiceRegistry._elect; "
        "tiers consume publish()/heartbeat(). Offenders:\n  "
        + "\n  ".join(offenders)
    )


# nexus-9nv1d Part B: behaviour-based companion to the name-based bans above.
# The name-bans catch the SPECIFIC dead shapes P5 deleted; this catches a NEW
# bespoke election lock under ANY name by allowlisting the modules that may
# acquire an advisory flock and tripping on any new one.
#
# Why a MODULE allowlist and not "flock only in the primitive": fcntl.flock is
# used legitimately across the tree for distinct, non-election purposes — the
# general _locking primitive, per-tier SPAWN locks (t2/t3/storage daemons), the
# migration serializer, the daemon CLI lock. A "flock => election" test would be
# false-positive-ridden (the vacuous-gate trap nexus-9nv1d itself warns of).
# The defensible signal is: a flock acquire in a module NOT on this vetted list
# is an unreviewed lock — possibly a bespoke election — and must be justified
# (route election through ServiceRegistry._elect, or add the module here with a
# reason). Acquires WITHIN an allowed module are already vetted.
_FLOCK_ALLOWED_MODULES = frozenset({
    "_locking.py",                       # the general advisory-lock primitive
    "daemon/service_registry.py",        # the ONLY election flock (_elect)
    "daemon/storage_service_daemon.py",  # storage-daemon spawn lock
    # db/migrations.py entry removed — RDR-158 P4 Stage 4 (nexus-i711w):
    # the migration serialization flock died with the file. DOWNWARD-only.
    "commands/daemon.py",                # daemon CLI single-instance lock
    # The generation lease (T2 nexus/design-install-generation-lease-2026-11-24): a SHARED flock
    # an interpreter holds on <generation>/.nx-lease for its life (the hook), and gc's exclusive
    # try-lock on it. Not daemon-scope election: no lifecycle, lease renewal or heartbeat; the
    # kernel drops it when the process dies. Both modules are stdlib-only and cannot use _locking.
    "_install/_nx_lease.py",
    "_install/lease_core.py",
    # verify-fill watermark file lock (nexus-te885.10, review c0e4493e f4):
    # serializes read-modify-write of migration/verify_fill_watermarks.json
    # across concurrent verify-fill runs. NOT daemon-scope election — no
    # lifecycle, no lease, no heartbeat; a plain critical-section around one
    # JSON file.
    "migration/verify_fill_watermark.py",
    # Surfaced by widening the scan to the nexus._locking spellings — both
    # predate this gate and were invisible to the old fcntl-literal match,
    # not newly introduced. Neither is daemon-scope election.
    "indexer.py",                        # per-repo index PID lock
    # The former CLI mailbox-watch module's entry (its per-address flock)
    # was removed — RDR-211 nexus-rplay.14 deleted that module outright.
    # The UserPromptSubmit drain's per-address pending-file lock (nexus-t9klx
    # moved it into the wheel from the plugin, where this scan never looked).
    # It serializes two drain passes on one mailbox so a consumed row is
    # never delivered twice; non-blocking with a budgeted wait, no lease, no
    # heartbeat, no election.
    "hooks/mailbox_drain.py",
    # The identity token file's sibling ``<file>.lock`` (RDR-253 Step 3, nexus-hczdo.1.4):
    # serializes the hook's and the MCP server's read-modify-write of one token file so
    # a cross-seat switch is never overwritten. A critical section around one file;
    # no lease, no election.
    "identity/token_file.py",
    # The aspect validation files' sibling ``<file>.lock`` (nexus-z1d0l.1.6): serializes append and the
    # end-of-run prune of aspect_validation.jsonl / aspect_validation_failures.jsonl across concurrent
    # `nx enrich aspects --validate-sample` runs. A critical section around one file, no lease, no
    # heartbeat, no election.
    "commands/enrich.py",
    # config.py's _config_write_lock (nexus-cd1k0.16 finding (8)): serializes
    # read-modify-write of ~/.config/nexus/config.yml across set_config_value
    # / set_credential / unset_credential, cross-process. Same shape as
    # verify_fill_watermark.py above -- a plain critical-section flock on a
    # sentinel file beside the JSON/YAML it protects, no lease, no
    # heartbeat, no generation fencing, no daemon-scope election.
    "config.py",
    # RDR-192 manifest-backfill rung's converge lock (nexus-wbfpw.41): a
    # non-blocking critical section so concurrent session-start `nx upgrade
    # --auto` runs do not stack backfills on one tenant. A holder that loses
    # the race defers; no lease, no heartbeat, no daemon-scope election.
    "upgrade_ladder/rungs/rdr192_manifest_backfill.py",
    # The MinerU pipeline weights root lock (F35, nexus-7t3w1): a critical section around filling
    # <cache>/nexus/mineru/pipeline-<rev> so two runs never download the same file twice or race a
    # rename into place. Blocking for interactive runs, non-blocking for refuse-policy runs (which fall
    # back instead of waiting); no lease, no heartbeat, no daemon-scope election.
    "mineru_weights.py",
    # MiniLM ONNX first-use provisioning lock (nexus-ccre5): a blocking
    # critical section on <cache>/.ensure.lock so concurrent cold-cache callers
    # (eight xdist workers, several nx processes) download and publish the
    # model once. Waiters re-check and take the holder's result; no lease, no
    # heartbeat, no daemon-scope election.
    "db/minilm_direct.py",
    # Shared gateway-hold read-modify-write (nexus-v1929): a critical section
    # on <config>/gateway-hold.json.lock around one JSON record, polled
    # non-blocking for at most 0.5 s, then the caller falls back to its own
    # retry schedule. No lease, no heartbeat, no daemon-scope election.
    "db/gateway_hold.py",
    # PDF-stack install lock (nexus-2k66t.4.2): a blocking critical section on
    # <tools>/.pdf-stack.lock so two commands that both need the [pdf] extra
    # build one generation. The waiter re-checks the current generation and
    # skips the install; no lease, no heartbeat, no daemon-scope election.
    "pdf_stack.py",
    # `nx upgrade --auto` single-instance lock (nexus-75w5d): a non-blocking
    # try-lock on <config>/upgrade-auto.lock so a burst of session starts runs
    # one unattended upgrade, not nineteen. The loser exits 0. The kernel drops
    # it with the holder; no lease, no heartbeat, no daemon-scope election.
    "util/upgrade_auto_lock.py",
})


def test_flock_acquire_sites_are_allowlisted() -> None:
    """A flock acquire in a module not on the vetted list is an unreviewed lock
    (possibly a bespoke election) — route election through the primitive or
    justify the lock by adding the module to ``_FLOCK_ALLOWED_MODULES``."""
    offenders: list[str] = []
    for path in _py_files():
        rel = path.relative_to(SRC_ROOT).as_posix()
        if rel in _FLOCK_ALLOWED_MODULES:
            continue
        for lineno, line in _flock_acquire_lines(path.read_text(encoding="utf-8")):
            if _ALLOW_TOKEN not in line:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}")
    assert not offenders, (
        "RDR-149 lifecycle gate (nexus-9nv1d): a flock acquire appeared in a "
        "module not on _FLOCK_ALLOWED_MODULES. If this is daemon-scope election, "
        "it MUST go through ServiceRegistry._elect, not a bespoke lock. If it is "
        "a different, legitimate lock, add the module to the allowlist with a "
        "reason. Offenders:\n  " + "\n  ".join(offenders)
    )


def _flock_acquire_lines(text: str) -> list[tuple[int, str]]:
    """Yield (lineno, line) for every advisory-lock ACQUIRE in *text*.

    Matches ``fcntl.flock(`` anywhere on the line (not just at line start, so an
    assignment form ``x = fcntl.flock(...)`` is caught — HIGH-2) and excludes
    ``LOCK_UN`` release calls. Gate tests prefer over-matching (a false positive
    is a visible review prompt) to under-matching (a silent miss).

    ALSO matches the :mod:`nexus._locking` spellings. The Windows-portability
    port moved every raw ``fcntl.flock`` acquire behind ``lock_fd`` /
    ``lock_file``; had this scan kept looking only for the literal
    ``fcntl.flock(``, it would have gone quiet across the whole tree and
    reported a clean sweep while detecting nothing — the exact vacuous-gate
    failure (nexus-moht0) these gates exist to prevent. Releases
    (``unlock_fd`` / ``unlock_file``) are excluded, matching the ``LOCK_UN``
    exclusion above.
    """
    acquire_markers = ("fcntl.flock(", "lock_fd(", "lock_file(")
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if "LOCK_UN" in line or "unlock_fd(" in line or "unlock_file(" in line:
            continue
        if any(marker in line for marker in acquire_markers):
            out.append((lineno, line))
    return out


def test_flock_acquire_allowlist_is_non_vacuous(tmp_path: pathlib.Path) -> None:
    """Prove the scan actually FIRES on a bespoke flock acquire under a novel
    name (the bead's explicit non-vacuity requirement). A synthetic offender in
    a non-allowlisted module must be detected by the scan logic."""
    synthetic = "import fcntl\n\ndef _my_bespoke_election(fd):\n    fcntl.flock(fd, fcntl.LOCK_EX)\n"
    hits = _flock_acquire_lines(synthetic)
    assert len(hits) == 1, "the scan must detect a bespoke flock acquire"
    assert "LOCK_EX" in hits[0][1]
    # And the release form must NOT be flagged.
    assert _flock_acquire_lines("    fcntl.flock(fd, fcntl.LOCK_UN)\n") == []

    # The nexus._locking spellings the Windows port introduced must be
    # detected too — otherwise the port would have emptied this gate while
    # leaving it green.
    for acquire in (
        "    _locking.lock_fd(fd, blocking=True)\n",
        "    lock_file(handle, blocking=False)\n",
    ):
        assert len(_flock_acquire_lines(acquire)) == 1, (
            f"the scan must detect the primitive's acquire form: {acquire!r}"
        )
    for release in (
        "    _locking.unlock_fd(fd)\n",
        "    unlock_file(handle)\n",
    ):
        assert _flock_acquire_lines(release) == [], (
            f"a release must not be flagged as an acquire: {release!r}"
        )


def test_gate_doc_exists() -> None:
    """The standing-gate doc itself must exist and name the primitive + the
    conformance suite -- the two artifacts every lifecycle fix must touch."""
    gate = SRC_ROOT / "daemon" / "AGENTS.md"
    assert gate.exists(), "daemon/AGENTS.md (the standing gate) is missing"
    text = gate.read_text(encoding="utf-8")
    assert "service_registry.py" in text
    assert "test_rdr149_lifecycle_conformance.py" in text


# nexus-w771r / GH #1369: "does my supervisor own the process I'm about to
# heartbeat" is a shared run-loop invariant (exit_if_process_unowned in the
# primitive), not a per-tier copy. A tier reimplementing its own
# "if not X.owns_process: ... return 0" prelude instead of calling the shared
# helper is exactly the drift class this gate exists to catch.
_OWNS_PROCESS_CONSUMER_MODULES = frozenset({
    "daemon/storage_service_daemon.py",
})


def _defines_exit_if_process_unowned(tree: ast.AST) -> bool:
    """AST-based (not substring) check for a top-level ``def
    exit_if_process_unowned(...)`` / ``async def`` in ``tree``. AST-based so
    a comment or docstring merely mentioning the name can never count as a
    definition, and an ``async def`` redefinition is caught the same as a
    plain ``def`` (a gap a prior substring-based version of this check had)."""
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "exit_if_process_unowned"
        for node in ast.walk(tree)
    )


def _defines_owns_process_property(tree: ast.AST) -> bool:
    """AST-based check for an ``@property def owns_process(self)``."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "owns_process":
            if any(
                isinstance(d, ast.Name) and d.id == "property"
                for d in node.decorator_list
            ):
                return True
    return False


def _calls_exit_if_process_unowned(tree: ast.AST) -> bool:
    """AST-based check for a real call to ``exit_if_process_unowned(...)``,
    as a bare name or an attribute (``module.exit_if_process_unowned(...)``).
    A comment or docstring mentioning the name is NOT an ``ast.Call`` node,
    so it can never produce a false match -- unlike the substring check
    (``"exit_if_process_unowned(" in text``) this replaces, which a stray
    comment like ``# TODO: call exit_if_process_unowned(sup)`` would have
    silently satisfied without any real call existing."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "exit_if_process_unowned":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "exit_if_process_unowned":
            return True
    return False


def test_owns_process_short_circuit_defined_only_in_primitive() -> None:
    """``exit_if_process_unowned`` -- the shared "don't heartbeat what you
    don't own" run-loop prelude -- is defined exactly once, in the
    primitive. A tier defining its own copy is reimplementing it bespoke."""
    definitions: list[pathlib.Path] = []
    for path in _py_files():
        if _defines_exit_if_process_unowned(ast.parse(path.read_text(encoding="utf-8"))):
            definitions.append(path)
    assert definitions == [PRIMITIVE], (
        "RDR-149 lifecycle gate: exit_if_process_unowned must be defined "
        "ONLY in daemon/service_registry.py (the single substrate). Found: "
        f"{[str(p.relative_to(REPO_ROOT)) for p in definitions]}"
    )


def test_every_owns_process_consumer_calls_the_shared_helper() -> None:
    """Every tier that defines an ``owns_process`` property must call the
    shared ``exit_if_process_unowned`` helper from its run loop, not
    hand-roll an equivalent ``if not sup.owns_process: ... return 0``
    prelude (the exact GH #1369 duplication this gate now bans a second
    instance of). AST-based: a comment mentioning the helper's name cannot
    satisfy this check (see test_owns_process_helper_check_is_non_vacuous)."""
    offenders: list[str] = []
    for path in _py_files():
        if path == PRIMITIVE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if _defines_owns_process_property(tree) and not _calls_exit_if_process_unowned(tree):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert not offenders, (
        "RDR-149 lifecycle gate: a module defines owns_process but never "
        "calls the shared exit_if_process_unowned() helper from its run "
        "loop -- it is reimplementing the short-circuit bespoke instead of "
        "sharing it. Offenders:\n  " + "\n  ".join(offenders)
    )


def test_owns_process_consumer_allowlist_is_non_vacuous() -> None:
    """Companion sanity check: at least the two tiers this fix touched must
    actually define owns_process, or the assertion above is vacuously true."""
    for rel in _OWNS_PROCESS_CONSUMER_MODULES:
        path = SRC_ROOT / rel
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert _defines_owns_process_property(tree), (
            f"{rel} was expected to define owns_process; if it no longer "
            "does, update _OWNS_PROCESS_CONSUMER_MODULES and this test"
        )


def test_owns_process_helper_check_is_non_vacuous() -> None:
    """Mirrors test_flock_acquire_allowlist_is_non_vacuous: proves the
    must-call-the-shared-helper detector actually fires on a synthetic
    offender (a module defining owns_process, mentioning the helper's name
    only in a comment, but never calling it) -- not merely passing today
    because no real offender happens to exist. Also proves a genuinely
    compliant module (a real ast.Call, bare-name or attribute form) is NOT
    flagged, so the detector isn't so strict it bans the real call sites."""
    offender_src = (
        "class Foo:\n"
        "    @property\n"
        "    def owns_process(self) -> bool:\n"
        "        return self._proc is not None\n"
        "    def run(self):\n"
        "        # calls exit_if_process_unowned(self, ...) -- except it doesn't, this is a comment\n"
        "        if not self.owns_process:\n"
        "            return 0\n"
    )
    tree = ast.parse(offender_src)
    assert _defines_owns_process_property(tree)
    assert not _calls_exit_if_process_unowned(tree), (
        "the detector must not be fooled by a comment mentioning the helper's name"
    )

    compliant_bare_call_src = (
        "class Foo:\n"
        "    @property\n"
        "    def owns_process(self) -> bool:\n"
        "        return self._proc is not None\n"
        "    def run(self, sup, flush_logging):\n"
        "        if exit_if_process_unowned(sup, flush_logging, log=_log, event='x'):\n"
        "            return 0\n"
    )
    compliant_tree = ast.parse(compliant_bare_call_src)
    assert _defines_owns_process_property(compliant_tree)
    assert _calls_exit_if_process_unowned(compliant_tree)

    compliant_attribute_call_src = (
        "class Foo:\n"
        "    @property\n"
        "    def owns_process(self) -> bool:\n"
        "        return self._proc is not None\n"
        "    def run(self, sup, flush_logging):\n"
        "        if service_registry.exit_if_process_unowned(sup, flush_logging):\n"
        "            return 0\n"
    )
    attribute_tree = ast.parse(compliant_attribute_call_src)
    assert _calls_exit_if_process_unowned(attribute_tree), (
        "the detector must also recognize module.exit_if_process_unowned(...) form"
    )


def test_owns_process_defined_only_in_primitive_detector_is_non_vacuous() -> None:
    """Companion non-vacuity check for the sibling detector: proves
    _defines_exit_if_process_unowned actually fires on a synthetic
    reimplementation, including the async-def form the old substring-based
    check (``line.startswith("def exit_if_process_unowned(")``) would have
    missed entirely."""
    assert _defines_exit_if_process_unowned(
        ast.parse("def exit_if_process_unowned(sup):\n    return True\n")
    )
    assert _defines_exit_if_process_unowned(
        ast.parse("async def exit_if_process_unowned(sup):\n    return True\n")
    )
    assert not _defines_exit_if_process_unowned(
        ast.parse("# def exit_if_process_unowned(sup): return True\n")
    )
