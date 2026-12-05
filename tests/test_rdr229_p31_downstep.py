# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P3.1 (nexus-p2m1x.17, residual R5, nexus-p2m1x.44): the operator down-step and the conexus rollback runbook.

A pre-P3.1 engine cannot write a row the P3.1 CHECKs guard (a NOT VALID CHECK applies to every new row version): its chunk
INSERT, its supersede UPDATE and its carrier INSERTs fail with SQLSTATE 23514. So the rollback after P3.1 is the down-step
(DROP CONSTRAINT IF EXISTS on every listed constraint) FIRST and the tag flip second, never the tag flip alone.

The down-step is generated from the one list, ``service/src/main/resources/db/rdr229/p31-checks.tsv``, by
``scripts/rdr229_p31_downstep.py``; the committed SQL file and the runbook's embedded copies must equal a fresh run. The
engine test (``Rdr229P31DownStepIntegrationTest``) runs the SQL against a real PostgreSQL and asserts no listed constraint
remains, on the partitioned ``chunks`` parent and its leaves included.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rdr229_p31_downstep.py"
LIST = ROOT / "service" / "src" / "main" / "resources" / "db" / "rdr229" / "p31-checks.tsv"
P41_LIST = ROOT / "service" / "src" / "main" / "resources" / "db" / "rdr229" / "p41-idnn-checks.tsv"
CHANGELOG_088 = ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog" / "vectors-088-rdr229-p41-id-not-null.xml"
SQL = ROOT / "service" / "src" / "main" / "resources" / "db" / "rdr229" / "p31-downstep.sql"
RUNBOOK = ROOT / "docs" / "runbooks" / "rdr-229-p31-rollback.md"


def _load():
    spec = importlib.util.spec_from_file_location("rdr229_p31_downstep", SCRIPT)
    assert spec and spec.loader, f"{SCRIPT} is missing"
    module = importlib.util.module_from_spec(spec)
    sys.modules["rdr229_p31_downstep"] = module
    spec.loader.exec_module(module)
    return module


def _p41_constraints() -> list[str]:
    """The vectors-088 id NOT NULL constraint names, read here directly (RDR-229 P4.1 step 0, A1)."""
    return [line.split("\t")[3] for line in P41_LIST.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#") and not line.startswith("table\t")]


def _constraints() -> list[str]:
    """The listed constraint names, read here directly so the test does not use the generator to check the generator."""
    out = []
    for line in LIST.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("table\t"):
            continue
        f = line.split("\t")
        if f[3] != "-":
            out.append(f[3])
    return out


def test_the_list_has_the_constraints_the_down_step_must_drop():
    names = _constraints()
    assert len(names) == 20, "non-vacuity: 20 CHECKs on the list (chunks and taxonomy_centroids carry two each)"
    assert len(set(names)) == 20


def test_the_generated_down_step_drops_every_listed_constraint_once_and_only_those():
    mod = _load()
    sql = mod.generate_down_step(LIST.read_text(encoding="utf-8"))
    drops = re.findall(r"^ALTER TABLE IF EXISTS nexus\.(\w+) DROP CONSTRAINT IF EXISTS (\w+);$", sql, re.M)
    assert [name for _, name in drops] == _constraints() + _p41_constraints()
    assert len(re.findall(r"DROP CONSTRAINT", sql)) == 31
    # The statements the operator relies on: a bounded lock wait and a safe re-run (IF EXISTS on table and constraint).
    assert "SET LOCAL lock_timeout = '5s';" in sql
    for forbidden in ("DROP COLUMN", "DROP TABLE", "DELETE", "UPDATE ", "INSERT ", "TRUNCATE"):
        assert forbidden not in sql, f"the down-step must leave the id columns, the identity column and data_moves alone: {forbidden}"
    # data_moves is read once, by the P4.1 refusal (below), and never written
    assert len(re.findall(r"data_moves", sql)) == 2 and "FROM nexus.data_moves WHERE label = 'rdr229-p41-drop'" in sql


def test_the_down_step_follows_the_list_not_a_copy_of_it():
    """Mutation: add a row to the list and the generated SQL gains its constraint; remove one and it loses it."""
    mod = _load()
    text = LIST.read_text(encoding="utf-8")
    plus = text + "new_table\tcollection\tcollection_id\tnew_table_collection_id_check\tNAME_ID\n"
    assert "DROP CONSTRAINT IF EXISTS new_table_collection_id_check;" in mod.generate_down_step(plus)
    minus = "\n".join(line for line in text.splitlines() if "topics_collection_id_check" not in line) + "\n"
    assert "topics_collection_id_check" not in mod.generate_down_step(minus)
    # A history row (constraint '-') never produces a statement.
    assert "DROP CONSTRAINT IF EXISTS -;" not in mod.generate_down_step(text)


def test_an_empty_or_malformed_list_is_refused_not_turned_into_an_empty_down_step():
    mod = _load()
    for bad in ("", "# only a comment\n", "table\tname_column\tid_column\tconstraint\tkind\n", "a\tb\tc\n"):
        try:
            mod.generate_down_step(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted a list it cannot generate from: {bad!r}")


def test_the_committed_sql_equals_a_fresh_run():
    mod = _load()
    assert SQL.exists(), f"{SQL} is missing: run scripts/rdr229_p31_downstep.py --write"
    assert SQL.read_text(encoding="utf-8") == mod.generate_down_step(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))


def test_the_check_command_passes_on_the_tree_and_fails_on_a_doctored_sql_file(tmp_path: Path):
    ok = subprocess.run([sys.executable, str(SCRIPT), "--root", str(ROOT), "--check"], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    # A tree whose committed SQL has lost a statement and whose runbook still embeds the full text.
    for rel in (LIST, P41_LIST, SQL, RUNBOOK):
        target = tmp_path / rel.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rel.read_text(encoding="utf-8"), encoding="utf-8")
    doctored = tmp_path / SQL.relative_to(ROOT)
    doctored.write_text(
        doctored.read_text(encoding="utf-8").replace("DROP CONSTRAINT IF EXISTS chunks_collection_id_not_null;", ""),
        encoding="utf-8",
    )
    bad = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--check"], capture_output=True, text=True)
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "p31-downstep.sql" in bad.stdout + bad.stderr


def test_the_runbook_embeds_the_generated_sql_and_the_check_catches_drift(tmp_path: Path):
    mod = _load()
    text = RUNBOOK.read_text(encoding="utf-8")
    assert mod.runbook_problems(text, LIST.read_text(encoding="utf-8")) == []
    drifted = text.replace("chunks_collection_id_not_null", "chunks_collection_id_not_nul", 1)
    problems = mod.runbook_problems(drifted, LIST.read_text(encoding="utf-8"))
    assert problems, "a runbook whose SQL no longer matches the list must be reported"
    # A runbook without the markers is a problem, not a pass.
    assert mod.runbook_problems("no markers here", LIST.read_text(encoding="utf-8"))


def test_the_runbook_says_down_step_first_then_the_tag_flip_and_the_symptom_without_it():
    text = RUNBOOK.read_text(encoding="utf-8")
    # The order, and that the tag flip alone is wrong.
    down = text.index("Run the down-step")
    flip = text.index("Flip the tag")
    assert down < flip, "the down-step comes before the tag flip"
    assert "never the tag flip alone" in text.lower() or "never the tag flip by itself" in text.lower()
    # The symptom an operator sees if they skip it: SQLSTATE 23514 naming a constraint of the list.
    assert "23514" in text
    assert "new row for relation" in text and "violates check constraint" in text
    assert "p31-checks.tsv" in text
    for example in ("chunks_collection_id_check", "catalog_collections_superseded_by_id_check", "topics_collection_id_check"):
        assert example in text, f"the symptom names a constraint such as {example}"
    # The window (Sam, 2026-11-20): only before a stamp completes, and in any case before P3.7's name-key drop move.
    assert "completed_at" in text and "rdr229-stamp-" in text
    assert "P3.7" in text and "PITR" in text
    # Who runs it and what it does not do.
    assert "conexus" in text.lower()
    assert "id columns" in text and "data_moves" in text
    # Local installs have no rollback (rdr-225-cloud-deploy.md section 8).
    assert "local" in text.lower() and "no rollback" in text.lower()


def test_the_runbook_pauses_the_open_stamp_moves_before_the_down_step_and_says_why():
    text = RUNBOOK.read_text(encoding="utf-8")
    pause = text.index("Pause the open stamp moves")
    down = text.index("Run the down-step")
    flip = text.index("Flip the tag")
    assert pause < down < flip, "pause, then the down-step, then the tag flip"
    # why: the previous engine's move worker runs moves whose on_complete fails once the CHECKs are gone
    assert "move worker" in text and "on_complete" in text and "VALIDATE CONSTRAINT" in text
    # on the cloud the pause is a data write under the same go as the down-step
    flat = " ".join(text.split())
    assert "data write" in flat and "same go as the down-step" in flat
    # the pause and its release are the generated, pinned statements, and the release touches only what the pause held
    mod = _load()
    assert mod.runbook_problems(text, LIST.read_text(encoding="utf-8")) == []
    assert "paused_by = 'rdr229 down-step'" in mod.generate_pause() + mod.generate_unpause()
    # one pattern, not a list: the previous engine's worker runs every open data_moves row, so the pause and its release match every rdr229 move
    old_form = "(label LIKE 'rdr229-stamp-%' OR label LIKE 'rdr229-fkvalidate-%' OR label LIKE 'rdr229-swap-%')"
    for statement in (mod.generate_pause(), mod.generate_unpause()):
        assert "label LIKE 'rdr229-%'" in statement
        assert old_form not in statement
        assert "rdr229-stamp-%" not in statement and "rdr229-fkvalidate-%" not in statement and "rdr229-swap-%" not in statement
    # the window query stays stamp-only (plus the validation moves it names)
    window = text[text.index("Check the window first"):text.index("Zero rows means")]
    assert "label LIKE 'rdr229-stamp-%'" in window
    assert "label LIKE 'rdr229-fkvalidate-%'" in window
    drifted = text.replace("paused_at IS NULL;", "paused_at IS NOT NULL;", 1)
    assert mod.runbook_problems(drifted, LIST.read_text(encoding="utf-8")), "a drifted pause statement is reported"


# ── the re-add (fix round C, code review F3) ─────────────────────────────────────────────────────────────────────────

READD_SQL = ROOT / "docs" / "runbooks" / "rdr-229-p31-readd.sql"
READD_DB_SQL = ROOT / "service" / "src" / "main" / "resources" / "db" / "rdr229" / "p31-readd.sql"
CHANGELOG_068 = ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog" / "vectors-068-collection-id-expand.xml"


def _changeset_checks() -> dict[str, str]:
    """constraint name -> the expression vectors-068 adds it with, read from the changeset text itself."""
    text = CHANGELOG_068.read_text(encoding="utf-8")
    found = re.findall(r"ADD CONSTRAINT (\w+)\s+CHECK \((.+?)\) NOT VALID;", text, re.S)
    return {name: " ".join(expr.split()) for name, expr in found}


def _readd_statements(sql: str) -> dict[str, str]:
    """constraint name -> the expression one statement of the re-add adds it with."""
    found = re.findall(r"ADD CONSTRAINT (\w+) CHECK \((.+?)\) NOT VALID", sql, re.S)
    return {name: " ".join(expr.split()) for name, expr in found}


def test_the_readd_recreates_every_listed_constraint_with_the_expression_the_changeset_added_it_with():
    """The down-step dropped the CHECKs but DATABASECHANGELOG still records vectors-068-3..19 as run, so a redeploy does not
    add them again: the re-add does, and it must say what the changesets said, so it is compared with the changeset text and
    not with the generator's own table of expressions."""
    mod = _load()
    sql = mod.generate_readd(LIST.read_text(encoding="utf-8"))
    readd = _readd_statements(sql)
    assert list(readd) == _constraints() + _p41_constraints(), "one statement per listed constraint, in list order, the P4.1 ones last"
    changeset = _changeset_checks()
    assert len(changeset) >= 20, "non-vacuity: the changeset text yields every CHECK it adds"
    for name in _constraints():
        assert readd[name] == changeset[name], f"{name}: the re-add differs from vectors-068's expression"
    # RDR-229 P4.1 step 0, A1: the vectors-088 CHECKs, against vectors-088's own text (the queue's is in a DO block, one line)
    text = CHANGELOG_088.read_text(encoding="utf-8")
    p41 = {n: " ".join(e.split()) for n, e in re.findall(r"ADD CONSTRAINT (\w+)\s+CHECK \((.+?)\) NOT VALID;", text, re.S)}
    assert len(p41) == 11, "non-vacuity: vectors-088 adds eleven CHECKs"
    for name in _p41_constraints():
        assert readd[name] == p41[name], f"{name}: the re-add differs from vectors-088's expression"


def test_the_readd_is_not_valid_guarded_and_touches_no_row():
    mod = _load()
    sql = mod.generate_readd(LIST.read_text(encoding="utf-8"))
    assert "SET LOCAL lock_timeout = '5s';" in sql
    for forbidden in ("VALIDATE", "UPDATE ", "DELETE", "TRUNCATE", "DROP "):
        assert forbidden not in sql, f"the re-add only adds NOT VALID CHECKs: {forbidden}"
    # data_moves is only read, by the P4.1 refusal (S4): the one reference is a SELECT under the guard
    assert sql.count("data_moves") == 2 and "SELECT 1 FROM nexus.data_moves WHERE label" in sql
    # Safe to run twice and on an install that lacks a table or a column: each statement is guarded.
    assert sql.count("NOT VALID") >= 20
    assert sql.count("to_regclass(") >= 20 and sql.count("pg_catalog.pg_constraint") >= 20
    assert sql.count("pg_catalog.pg_attribute") >= 20, "the id column must exist before a CHECK names it"


def _068_19_precondition() -> str:
    """The data condition vectors-068-19's precondition holds the CHECK back on, read from the changeset text (entities decoded)."""
    text = CHANGELOG_068.read_text(encoding="utf-8")
    m = re.search(r'<changeSet id="vectors-068-19".*?<sqlCheck expectedResult="0">(.*?)</sqlCheck>', text, re.S)
    assert m, "vectors-068-19's precondition is not found"
    return " ".join(m.group(1).replace("&lt;", "<").replace("&gt;", ">").split())


def test_the_readd_holds_back_the_superseded_by_check_exactly_where_068_19_does_and_says_so():
    """Confirmation review N4. vectors-068-19 does not add catalog_collections_superseded_by_id_check while a tombstone with a blank
    model_version has no superseded_by_id (D2's repair move UPDATEs exactly those rows and a NOT VALID CHECK would refuse it with
    23514). The re-add must not bypass that: it SKIPS the one CHECK on the same data condition (taken from the changeset text) and
    says so with a NOTICE; every other CHECK is added as before. The operator runs the re-add again once D2's move has finished."""
    mod = _load()
    sql = mod.generate_readd(LIST.read_text(encoding="utf-8"))
    condition = _068_19_precondition().split("SELECT count(*) FROM ", 1)[1]
    block = sql[sql.index("catalog_collections_superseded_by_id_check") - 600:]
    block = block[: block.index("$q$;", block.index("ADD CONSTRAINT")) + 4]
    flat = " ".join(block.split())
    where = condition.split(" WHERE ", 1)[1]
    assert where in flat, "the re-add's guard is the precondition of vectors-068-19, word for word"
    assert "RAISE NOTICE" in flat and "skipped" in flat and "repair-catalog-collection-model-version" in flat
    # the other nineteen P3.1 CHECKs and the eleven vectors-088 ones are not held back by it
    others = [b for b in sql.split("DO $q$") if "ADD CONSTRAINT" in b and "catalog_collections_superseded_by_id_check" not in b]
    assert len(others) == 30 and not any("RAISE NOTICE" in b for b in others), "only the superseded_by CHECK has the precondition"


def test_the_readd_follows_the_list_not_a_copy_of_it():
    mod = _load()
    text = LIST.read_text(encoding="utf-8")
    plus = text + "new_table\tcollection\tcollection_id\tnew_table_collection_id_check\tNAME_ID\n"
    assert "new_table_collection_id_check" in mod.generate_readd(plus)
    minus = "\n".join(line for line in text.splitlines() if "topics_collection_id_check" not in line) + "\n"
    assert "topics_collection_id_check" not in mod.generate_readd(minus)
    assert "ADD CONSTRAINT - " not in mod.generate_readd(text), "a history row never produces a statement"


def test_the_committed_readd_equals_a_fresh_run_and_the_check_command_covers_it(tmp_path: Path):
    mod = _load()
    assert READD_SQL.exists(), f"{READD_SQL} is missing: run scripts/rdr229_p31_downstep.py --write"
    assert READD_SQL.read_text(encoding="utf-8") == mod.generate_readd(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))
    assert READD_DB_SQL.read_text(encoding="utf-8") == READD_SQL.read_text(encoding="utf-8"), "the classpath copy the engine test runs"
    for rel in (LIST, P41_LIST, SQL, RUNBOOK, READD_SQL, READD_DB_SQL):
        target = tmp_path / rel.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rel.read_text(encoding="utf-8"), encoding="utf-8")
    doctored = tmp_path / READD_SQL.relative_to(ROOT)
    doctored.write_text(doctored.read_text(encoding="utf-8").replace("chunks_collection_id_not_null", "chunks_collection_id_not_nul", 1), encoding="utf-8")
    bad = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--check"], capture_output=True, text=True)
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "p31-readd.sql" in bad.stdout + bad.stderr
    doctored.write_text(READD_SQL.read_text(encoding="utf-8"), encoding="utf-8")
    copy = tmp_path / READD_DB_SQL.relative_to(ROOT)
    copy.write_text(copy.read_text(encoding="utf-8") + "-- drift\n", encoding="utf-8")
    bad = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--check"], capture_output=True, text=True)
    assert bad.returncode == 1 and "db/rdr229/p31-readd.sql differs" in bad.stdout, bad.stdout + bad.stderr


def test_the_runbook_embeds_the_readd_and_the_check_catches_drift():
    mod = _load()
    text = RUNBOOK.read_text(encoding="utf-8")
    assert mod.runbook_problems(text, LIST.read_text(encoding="utf-8")) == []
    drifted = text.replace("chunks_collection_id_not_null", "chunks_collection_id_not_nul")
    assert mod.runbook_problems(drifted, LIST.read_text(encoding="utf-8")), "a runbook whose re-add SQL drifted must be reported"
    no_block = text.replace("<!-- p31-readd:begin -->", "").replace("<!-- p31-readd:end -->", "")
    assert any("re-add" in p for p in mod.runbook_problems(no_block, LIST.read_text(encoding="utf-8")))


def test_the_runbook_re_adds_the_checks_after_the_redeploy_and_before_it_releases_the_pause():
    text = RUNBOOK.read_text(encoding="utf-8")
    flip = text.index("Flip the tag")
    readd = text.index("Re-add the CHECKs")
    unpause = text.index("release the pause")
    assert flip < readd < unpause, "tag flip, then the re-add, then the release of the pause"
    flat = " ".join(text.split())
    # why: the changelog records the CHECKs as run, so a redeploy does not add them, and a stamp's on_complete would fail
    assert "DATABASECHANGELOG" in text and "42704" in text
    assert "p31-readd.sql" in text


def _ledger_entries(ledger) -> list:
    """Every ledger entry, Unshipped and Shipped: the release moves an entry from one section to the other, and what the entry
    says (its direction-safety token, the old-client failure) is the same in both."""
    return [*ledger.unshipped.values(), *ledger.shipped.values()]


def test_the_client_lag_ledger_names_the_older_client_failure_against_the_p31_engine():
    """A client from before P3.1 registers a document before its collection, and the P3.1 engine answers 422 for a document under
    an unregistered collection: its first put into a new collection fails. The engine cut reads this ledger
    (scripts/check_engine_release_floor.py check_client_lag_ledger), so the entry must lead with the direction-safety token and
    say both directions."""
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    wire = importlib.import_module("check_wire_contract_pairing")
    ledger = wire.parse_ledger(ROOT / "docs" / "wire-contract-pending.md")
    entries = [e for e in _ledger_entries(ledger) if e.bead == "nexus-p2m1x.17"]
    assert entries, "no ledger entry (Unshipped or Shipped) for the P3.1 engine half: an older client's first put into a new collection is not named"
    note = " ".join(" ".join(e.note for e in entries).split())
    assert any(e.additive is False for e in entries), "old client + new engine is NOT safe: the entry must lead with [not-additive]"
    low = note.lower()
    assert "old client + new engine" in low and "new client + old engine" in low
    assert "unregistered_collection" in note and "422" in note
    assert "first put into a new collection" in low
    assert "register_collection_for_write" in note or "registers the collection first" in low, "names the client half"
    assert "ships" in low, "the entry says when it moves to Shipped: when the client release carrying the half ships"


def test_the_client_lag_ledger_has_an_additive_entry_for_the_completion_status_field():
    """``/v1/status`` gains a top-level ``rdr229_completion`` object: an old client ignores it, and a new client against an old
    engine sees it absent and reports "not known"."""
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    wire = importlib.import_module("check_wire_contract_pairing")
    ledger = wire.parse_ledger(ROOT / "docs" / "wire-contract-pending.md")
    # The entries about the field. The boot floor's entry (RDR-229 P4.0) names it only as the neighbour of its own
    # `boot_floor` object and is deliberately not additive (an old client against the new engine on a store below the
    # floor gets 503s); its direction-safety is judged by the pairing lint, so it is left out here by what it is about.
    entries = [e for e in _ledger_entries(ledger) if "rdr229_completion" in e.note and "boot_floor" not in e.note]
    assert entries, "no ledger entry (Unshipped or Shipped) names the rdr229_completion status field"
    for e in entries:
        assert e.additive is True, "an optional status field is additive"
        low = " ".join(e.note.split()).lower()
        assert "old client + new engine" in low and "new client + old engine" in low
        assert "not known" in low


def test_the_runbook_says_a_completed_stamp_needs_its_restamp_after_the_pause_is_released():
    """The registry stamp completes within about a minute; rows the previous engine writes after it stay unstamped and the re-add
    adds the CHECK back NOT VALID, so the way to finish is the restamp (verified by Rdr229P31RegistryStampRoundTripIntegrationTest)."""
    text = RUNBOOK.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    release = text.index("After the re-add, release the pause")
    restamp = text.index("restamp its table")
    assert release < restamp < text.index("## If the tag was flipped without the down-step")
    step = flat[flat.index("restamp its table"):]
    assert "SELECT nexus.rdr229_restamp('catalog_collections');" in step
    assert "registered: rdr229-stamp-catalog_collections-rerun-1" in step
    assert "Rdr229P31RegistryStampRoundTripIntegrationTest" in step
    assert "blank `model_version`" in step and "run the re-add again" in step


# ── RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35): the vectors-088 id NOT NULL CHECKs ride the same down-step and re-add ───────────────────

def test_a_pre_p31_engine_writes_no_id_so_the_p41_id_not_null_checks_are_on_the_down_step_and_the_readd():
    """A pre-P3.1 engine writes the name and no id, which `CHECK (<id> IS NOT NULL)` refuses (23514) as the P3.1 CHECKs do; the down-step
    must therefore drop the eleven vectors-088 CHECKs and the re-add must put them back NOT VALID. The list is a second file, not rows of
    p31-checks.tsv: the completion check and the censuses pin that one."""
    mod = _load()
    names = _p41_constraints()
    assert len(names) == 11 and len(set(names)) == 11, "non-vacuity: the eleven tables vectors-088-1 to -10 and -22 guard"
    assert not set(names) & set(_constraints()), "a constraint is on one list only"
    down = mod.generate_down_step(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))
    readd = mod.generate_readd(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))
    verify = mod.generate_verification(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))
    for name in names:
        assert f"DROP CONSTRAINT IF EXISTS {name};" in down
        assert f"ADD CONSTRAINT {name} CHECK" in readd
        assert f"'{name}'" in verify
    # a constraint on both lists is refused, not generated twice
    import pytest
    with pytest.raises(ValueError):
        mod.generate_down_step(LIST.read_text(encoding="utf-8") + "chunks\t-\tcollection_id\t" + names[0] + "\tNOT_NULL\n",
                               P41_LIST.read_text(encoding="utf-8"))
    # the list names exactly the constraints vectors-088 adds
    added = re.findall(r"ADD CONSTRAINT (\w+)\s+CHECK", CHANGELOG_088.read_text(encoding="utf-8"))
    assert sorted(added) == sorted(names)


def test_the_check_command_reads_the_p41_list_and_the_runbook_embeds_its_constraints(tmp_path: Path):
    mod = _load()
    text = RUNBOOK.read_text(encoding="utf-8")
    for name in _p41_constraints():
        assert name in text, f"the runbook's embedded down-step, re-add and verification carry {name}"
    assert mod.runbook_problems(text, LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8")) == []
    # a list file that drops a P4.1 row makes the committed SQL stale
    for rel in (LIST, P41_LIST, SQL, RUNBOOK, READD_SQL, READD_DB_SQL):
        target = tmp_path / rel.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rel.read_text(encoding="utf-8"), encoding="utf-8")
    shorter = tmp_path / P41_LIST.relative_to(ROOT)
    shorter.write_text("\n".join(l for l in shorter.read_text(encoding="utf-8").splitlines() if "topics_collection_id_not_null" not in l) + "\n",
                       encoding="utf-8")
    bad = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--check"], capture_output=True, text=True)
    assert bad.returncode == 1 and "p31-downstep.sql" in bad.stdout, bad.stdout + bad.stderr


def test_the_runbook_revalidate_query_is_generated_from_the_p41_list_and_drift_is_reported():
    """A1 round 2: the hand-written IN-list of the re-validate query is replaced by a generated block, so a row added to p41-idnn-checks.tsv
    cannot be missing from it."""
    mod = _load()
    text = RUNBOOK.read_text(encoding="utf-8")
    p41 = P41_LIST.read_text(encoding="utf-8")
    block = mod._embedded(text, mod.REVALIDATE_BEGIN, mod.REVALIDATE_END)
    assert block == mod.generate_revalidate(p41)
    for name in _p41_constraints():
        assert f"'{name}'" in block
    assert not set(_constraints()) & set(re.findall(r"'(\w+)'", block)), "only the vectors-088 CHECKs are listed, not the P3.1 ones"
    stale_block = block.replace("'topic_assignments_source_collection_id_not_null', ", "", 1)
    assert stale_block != block, "non-vacuity: the name was in the block"
    stale = text.replace(block, stale_block, 1)
    problems = mod.runbook_problems(stale, LIST.read_text(encoding="utf-8"), p41)
    assert any("re-validate" in p for p in problems), problems


# ── P4.1 refusal (RDR-229 P4.1, P41-A7, nexus-p2m1x.35; plan K5 stricter than D13) ──────────────────────────────────────────────────

P41_LABEL = "rdr229-p41-drop"
CHANGELOG_DIR = ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog"


def test_the_down_step_refuses_from_the_registration_of_the_p41_drop_move_and_before_any_statement_that_changes_a_constraint():
    """Once nexus.data_moves holds a row labelled rdr229-p41-drop (from registration: a down-step between registration and completion
    removes the CHECKs the move's on_complete relies on, and after completion the name columns the CHECKs name are gone) the SQL raises
    before its first DROP CONSTRAINT, so a psql --single-transaction run changes nothing."""
    mod = _load()
    sql = mod.generate_down_step(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))
    guard_at = sql.index(f"label = '{P41_LABEL}'")
    first_drop = sql.index("DROP CONSTRAINT")
    assert guard_at < first_drop, "the refusal comes before the first statement that changes a constraint"
    block = sql[sql.rindex("DO $", 0, guard_at): sql.index("$refuse$;", guard_at) + len("$refuse$;")]
    flat = " ".join(block.split())
    assert "RAISE EXCEPTION" in flat and "USING ERRCODE = '55000'" in flat
    # any row of that label refuses, whatever its state (registered, paused, failed or completed): no state column is read
    for column in ("completed_at", "failed_at", "paused_at"):
        assert column not in flat, f"the refusal must not wait on {column}"
    # a store with no registry of moves has nothing to refuse on (the nested IF: a missing table is not planned)
    assert "to_regclass('nexus.data_moves') IS NOT NULL" in flat
    # the operator is told what to do instead
    assert "PITR" in flat, "the refusal tells the operator the way back is the PITR point taken before the arm"
    # the lock is taken first, before the data_moves check, so a registration cannot land between the check and the commit
    assert flat.index(mod.P41_LOCK_CALL) < flat.index("to_regclass('nexus.data_moves')"), "the lock comes before the check"


def test_the_refusal_is_in_the_script_and_the_committed_sql_and_the_runbook_copy():
    mod = _load()
    assert mod.P41_DROP_LABEL == P41_LABEL
    assert f"label = '{P41_LABEL}'" in SQL.read_text(encoding="utf-8")
    text = RUNBOOK.read_text(encoding="utf-8")
    assert f"label = '{P41_LABEL}'" in text, "the runbook's embedded down-step carries the refusal"
    assert mod.runbook_problems(text, LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8")) == []
    flat = " ".join(text.split())
    assert "refuses" in flat and P41_LABEL in flat, "the runbook says the down-step refuses once the drop move is registered"


def test_the_readd_refuses_when_the_drop_move_is_registered_or_a_name_column_is_gone_and_the_pause_is_unchanged():
    """S4 of the A6/A7 critique: the re-add adds P3.1 CHECKs back, and a store past the drop has neither the move's precondition nor the name
    columns they compare. It refuses (55000) before it adds anything, under the registration's lock, on the label and on an absent name column
    of a table that exists; the pause is the stamp-move hold and stays one UPDATE."""
    mod = _load()
    sql = mod.generate_readd(LIST.read_text(encoding="utf-8"), P41_LIST.read_text(encoding="utf-8"))
    first_add = sql.index("ADD CONSTRAINT")
    label_at = sql.index(f"label = '{P41_LABEL}'")
    assert sql.index(mod.P41_LOCK_CALL) < sql.index("to_regclass('nexus.data_moves')") < label_at < first_add
    assert "RDR229 RE-ADD REFUSED".lower() in sql.lower() and "55000" in sql
    # every table-and-name-column pair of the list has an absence check ahead of the first add, and it raises 55000
    absent = sql[sql.index("DO $absent$"): sql.index("$absent$;")]
    assert absent.count("RAISE EXCEPTION") >= 17, "non-vacuity: one refusal per name column of the list"
    assert absent.count("RAISE EXCEPTION") == absent.count("USING ERRCODE = '55000'")
    checked = 0
    for table, name_column, _id, _constraint, kind in mod.parse_rows(LIST.read_text(encoding="utf-8")):
        if name_column == "-":
            continue
        checked += 1
        assert f"attname = '{name_column}' AND NOT attisdropped" in absent
        assert f"nexus.{table}.{name_column} is absent" in absent
    assert checked >= 17, "non-vacuity: name columns checked"
    assert sql.index("$absent$;") < first_add, "the absence checks come before the first add"
    assert P41_LABEL not in mod.generate_pause()


def test_the_readd_and_the_downstep_and_every_vectors_068_guard_take_the_same_lock_key_the_engine_names():
    """Linda agreed (nexus-p2m1x.35): registration of the drop move and every guard serialise on one advisory xact lock. The engine's copy,
    P41DropGuard.LOCK_KEY_NAME, is the one text; this pins the generator's text to it by reading the Java source."""
    mod = _load()
    java = (ROOT / "service" / "src" / "main" / "java" / "dev" / "nexus" / "service" / "db" / "P41DropGuard.java").read_text(encoding="utf-8")
    assert f'LOCK_KEY_NAME = "{mod.P41_LOCK_KEY_NAME}"' in java
    assert f'LABEL = "{mod.P41_DROP_LABEL}"' in java
    call = mod.P41_LOCK_CALL
    assert call in mod.generate_down_step(LIST.read_text(encoding="utf-8"))
    assert call in mod.generate_readd(LIST.read_text(encoding="utf-8"))
    rollbacks = {k: v for k, v in _vectors_068_rollbacks().items() if "DROP CONSTRAINT" in v}
    assert len(rollbacks) == 17
    for changeset, body in rollbacks.items():
        assert call in body, f"{changeset}: its guard does not take the registration lock"
        assert body.index(call) < body.index("to_regclass('nexus.data_moves')"), f"{changeset}: the lock comes after the check"
        assert body.index("to_regclass('nexus.data_moves')") < body.index("DROP CONSTRAINT")


def _vectors_068_rollbacks() -> dict[str, str]:
    """changeset id -> the text of its <rollback> element, read from the changelog file."""
    text = (CHANGELOG_DIR / "vectors-068-collection-id-expand.xml").read_text(encoding="utf-8")
    out = {}
    for m in re.finditer(r'<changeSet id="(vectors-068-\d+)".*?</changeSet>', text, re.S):
        r = re.search(r"<rollback>(.*?)</rollback>", m.group(0), re.S)
        out[m.group(1)] = r.group(1) if r else ""
    return out


def test_every_vectors_068_rollback_that_drops_something_refuses_first_once_the_p41_drop_move_exists():
    rollbacks = _vectors_068_rollbacks()
    assert len(rollbacks) == 19, "non-vacuity: the 19 changesets of vectors-068 were read"
    with_body = {k: v for k, v in rollbacks.items() if "DROP CONSTRAINT" in v}
    assert len(with_body) == 17, "non-vacuity: 17 rollbacks drop constraints (068-2 and 068-17 have an empty rollback)"
    for changeset, body in with_body.items():
        guard_at = body.find(f"label = '{P41_LABEL}'")
        assert guard_at >= 0, f"{changeset}: its rollback does not refuse once the P4.1 drop move exists"
        assert guard_at < body.index("DROP CONSTRAINT"), f"{changeset}: the refusal comes after a DROP"
        assert "RAISE EXCEPTION" in body and "55000" in body
        assert "to_regclass('nexus.data_moves') IS NOT NULL" in body
    for changeset in ("vectors-068-2", "vectors-068-17"):
        assert not rollbacks[changeset].strip(), f"{changeset} has nothing to roll back and must stay empty"


def test_the_runbook_names_p41_registration_as_a_closing_condition_with_a_check_query_before_the_pause():
    """F4 of the A6/A7 review: an operator who pauses first and meets the refusal at the down-step has paused for nothing. The window section
    and step 1 name the registration of rdr229-p41-drop as a condition, with the query, ahead of the pause (step 2)."""
    text = RUNBOOK.read_text(encoding="utf-8")
    window = text[text.index("## The window"): text.index("## Procedure")]
    flat = " ".join(window.split())
    assert "registration" in flat and P41_LABEL in flat and "55000" in flat
    assert f"WHERE label = '{P41_LABEL}'" in window, "the check query is in the window section"
    assert "before you pause anything" in flat
    procedure = text[text.index("## Procedure"):]
    step1 = procedure[procedure.index("1. **Check the window**"): procedure.index("2. **Pause")]
    assert P41_LABEL in step1, "step 1 names the P4.1 row"
    assert procedure.index(P41_LABEL) < procedure.index("2. **Pause"), "named before the pause step"
