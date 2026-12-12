# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-6pfgb.44, RDR-236; service/src/main/java/dev/nexus/service/db/CatalogTtlCheckAdmin.java,service/src/main/java/dev/nexus/service/http/CatalogTtlCheckHandler.java
# class: U
"""Nothing calls the catalog TTL CHECK routes on its own (nexus-6pfgb.44, RDR-236).

The census, add-NOT-VALID and VALIDATE of the CHECK on ``nexus.catalog_documents`` go out only when an operator's
request sends them: the add waits for the Phase 4 Step 2c paired cut (a pre-6pfgb.15 client writes ``ttl_days``
without ``put_at`` and a NOT VALID CHECK would refuse its note write) and for the backfill that stamps ``put_at``, and
the VALIDATE waits for an all-tenant zero. So no hook, upgrade rung, doctor row, daemon or schedule may reach them.
Only the engine classes that implement and mount them, and the tests of those, may name them.

Same shape as the no-automatic-trigger class that pins the chunk-table routes.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Where the routes, their classes and the engine binding may be named: the three engine classes, the two places that
#: mount and bind them, and the tests and gate files that classify them.
NAMING_ALLOWED = {
    "service/src/main/java/dev/nexus/service/db/CatalogTtlCheckAdmin.java",
    "service/src/main/java/dev/nexus/service/http/CatalogTtlCheckHandler.java",
    "service/src/main/java/dev/nexus/service/NexusService.java",
    "service/src/main/java/dev/nexus/service/Main.java",
    "service/src/test/java/dev/nexus/service/CatalogTtlCheckRoutesIntegrationTest.java",
    "service/src/test/java/dev/nexus/service/db/CatalogTtlCheckAdminIntegrationTest.java",
    "service/src/test/java/dev/nexus/service/db/TenantKeyedStateTables.java",
    "tests/test_catalog_ttl_check_no_trigger.py",
    # the sibling manifest CHECK step (nexus-6pfgb.42) names this step's classes in its javadoc and borrows
    # its run-lock key in a test; it is reached by no automatic caller either (its own no-trigger test)
    "service/src/main/java/dev/nexus/service/db/ManifestCheckAdmin.java",
    "service/src/main/java/dev/nexus/service/http/ManifestCheckHandler.java",
    "service/src/test/java/dev/nexus/service/db/ManifestCheckAdminIntegrationBase.java",
    "tests/test_manifest_check_no_trigger.py",
    "tests/test_catalog_ttl_check_shapes.py",
    # the RDR-229 P3.5c Java reader census lists every variable-key jsonb read by file and method, this step's admin
    # among them (a read of its own fixed keys); a census names a site and calls nothing (nexus-p2m1x.25)
    "scripts/rdr229_p35c_java_reader_census.py",
    "service/src/test/resources/rdr229/p35c-java-reader-census-excluded.tsv",
    # the per-leaf FK census (nexus-p2m1x.21) lists every engine file that holds an ADD or VALIDATE CONSTRAINT with its exact counts, these classes
    # among them (the boot-time admin validators, kept at their 30 minute bound); it is a test of the engine classes and runs nothing
    "service/src/test/java/dev/nexus/service/datamove/Rdr229ValidationBoundsCensusIntegrationTest.java",
    # the stage B merge gate's read-route table (nexus-p2m1x.34) classifies every route the engine's router dispatches as READ or NOT_READ,
    # these routes among them (NOT_READ, a write); a table of routes names them and calls none, and only the engine's route enumeration test reads it
    "service/src/test/resources/rdr229/p40b-routes.tsv",
    # the chunk routes' own scan lists the one class that borrows its comparison; the file name is spelled in two parts
    # because that scan reads this file too
    "tests/test_retire_" + "keys_no_trigger.py",
}
NAMES = ("catalog-ttl-check", "CatalogTtlCheck", "catalogTtlCheck", "catalog_ttl_check", "catalog_documents_ttl_put_at")
#: Not scanned: version control, environments and build output, and prose that only describes the routes.
#: RDR-258 red-run report data (nexus-2jomg.1). Its committed extracts are compressed, so the scan already skips them; this guards a plain-text CI-log extract committed there later, which would quote route names without calling them.
SKIP_DIRS = {".git", ".venv", "node_modules", "target", "__pycache__", "docs", "web", ".mypy_cache", ".ruff_cache",
             ".pytest_cache", ".beads", ".claude", "build", "dist", "red-run-data"}
#: Directories the brief names; each that exists must have been scanned (a gate that scanned none is vacuous).
NAMED_ROOTS = ("src", "scripts", "conexus", ".github", "deploy")
SERVICE_MAIN = ROOT / "service" / "src" / "main" / "java" / "dev" / "nexus" / "service"


def _files(root: Path) -> list[Path]:
    """The files to scan: only what git tracks, so a run's own output (the selector's list, or a --status file such as
    ``aff.json`` that a lab run writes into the repo root, ignored or not) is not read. An untracked, unstaged new file
    is deliberately not checked here: it is caught once staged, by the push gate's tip worktree, or by CI. Without git
    (no work tree, or git failing) the fallback walk with SKIP_DIRS still reads untracked files. The same listing as
    the chunk routes' no-trigger scan."""
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached"],
            capture_output=True, check=True, timeout=60,
        ).stdout.decode("utf-8", "surrogateescape")
    except (OSError, subprocess.SubprocessError):
        out: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            out.extend(Path(dirpath) / f for f in filenames)
        return out
    return [
        root / rel for rel in listed.split("\0")
        if rel and not set(Path(rel).parts[:-1]) & SKIP_DIRS and (root / rel).is_file()
    ]


def _scan(root: Path = ROOT) -> tuple[dict[str, set[str]], dict[str, int]]:
    seen: dict[str, set[str]] = {}
    scanned: dict[str, int] = {}
    for path in _files(root):
        if path.suffix == ".md":
            continue
        try:
            if path.stat().st_size > 3_000_000:
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(root).as_posix()
        scanned[rel.split("/", 1)[0]] = scanned.get(rel.split("/", 1)[0], 0) + 1
        hits = {n for n in NAMES if n in text}
        if hits:
            seen[rel] = hits
    return seen, scanned


def test_the_scan_lists_tracked_files_only_never_untracked_or_ignored_ones(tmp_path: Path) -> None:
    """A tracked file is scanned. An untracked file that names the route is not, whether or not an ignore rule covers
    it: a lab run's --status file (``aff.json``) or selector list is a run's output, not the repository."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    (tmp_path / ".gitignore").write_text("output/\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "tracked.py").write_text("ROUTE = 'catalog-ttl-" + "check'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", ".gitignore", "src/tracked.py"], check=True, timeout=60)
    (tmp_path / "aff.json").write_text('{"route": "catalog-ttl-' + 'check"}\n', encoding="utf-8")  # untracked, not ignored
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "affected.txt").write_text("tests/test_" + "catalog_ttl_check_shapes.py\n", encoding="utf-8")
    rels = {p.relative_to(tmp_path).as_posix() for p in _files(tmp_path)}
    assert rels == {".gitignore", "src/tracked.py"}
    seen, _ = _scan(tmp_path)
    assert seen == {"src/tracked.py": {"catalog-ttl-check"}}


def test_nothing_in_the_repository_names_the_routes_but_the_engine_classes_and_their_tests() -> None:
    seen, scanned = _scan()

    for top in NAMED_ROOTS:
        if (ROOT / top).is_dir():
            assert scanned.get(top, 0) > 0, f"the scan looked at nothing under {top}/"
    assert sum(scanned.values()) > 1000, "the scan examined too few files to mean anything"
    assert set(seen) <= NAMING_ALLOWED, \
        f"a file other than the engine classes and their tests names the routes: {sorted(set(seen) - NAMING_ALLOWED)}"
    assert {"service/src/main/java/dev/nexus/service/db/CatalogTtlCheckAdmin.java",
            "service/src/main/java/dev/nexus/service/http/CatalogTtlCheckHandler.java"} <= set(seen), \
        "the scan cannot see the files that define the routes: it is not looking where it says"


def test_the_engines_main_sources_name_the_classes_only_where_they_are_built_and_bound() -> None:
    callers = {
        p.name for p in SERVICE_MAIN.rglob("*.java")
        if any(tok in p.read_text(encoding="utf-8") for tok in ("CatalogTtlCheckAdmin", "CatalogTtlCheckHandler"))
    }

    # The two classes, and the two places that mount and bind them.
    # (and the sibling manifest CHECK classes of nexus-6pfgb.42, which name them in a comment)
    assert callers == {"CatalogTtlCheckAdmin.java", "CatalogTtlCheckHandler.java", "NexusService.java", "Main.java",
                       "ManifestCheckAdmin.java", "ManifestCheckHandler.java"}


def test_nexus_service_and_main_never_invoke_the_operations_or_schedule_them() -> None:
    """Not a file whitelist: every line of NexusService and Main that names the admin or the handler (and the two
    lines either side) is read, and none may call an operation on them or sit beside a scheduler."""
    mention = re.compile(r"\b(CatalogTtlCheckAdmin|CatalogTtlCheckHandler|catalogTtlCheckAdmin)\b")
    operations = (".census(", ".add(", ".validate(", ".state(", ".run(", ".submit(", ".execute(", ".schedule")
    forbidden_words = ("schedul", "Executor", "Runnable", "startup", "Timer", "Thread")
    examined = 0
    for name in ("NexusService.java", "Main.java"):
        lines = (SERVICE_MAIN / name).read_text(encoding="utf-8").splitlines()
        hit_lines = [i for i, line in enumerate(lines) if mention.search(line)]
        assert hit_lines, f"{name} no longer builds or binds the routes' classes: the check is looking at nothing"
        for i in hit_lines:
            for j in range(max(0, i - 2), min(len(lines), i + 3)):
                stripped = lines[j].strip()
                if stripped.startswith(("//", "*", "/*")):
                    continue
                examined += 1
                assert not any(op in lines[j] for op in operations), f"{name}:{j + 1} invokes an operation: {stripped}"
                assert not any(w in lines[j] for w in forbidden_words), \
                    f"{name}:{j + 1} sits beside a scheduler or startup hook: {stripped}"
                assert not re.search(r"\bcatalogTtlCheckAdmin\s*\.", lines[j]), \
                    f"{name}:{j + 1} calls on the admin: {stripped}"
    assert examined >= 8, "the check read too few lines to mean anything"

