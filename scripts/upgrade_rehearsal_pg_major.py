# SPDX-License-Identifier: AGPL-3.0-or-later
"""6e PG19 supplement. Run upgrade_rehearsal.py --pg-major --target-wheel PATH --work NEW_DIR.

Use separate restores of the 8.10.11 seed. A clean 8.11.0 init would
already install 19. Refresh each install to 8.11.0 before testing the wheel.
This measurement does not replace the ordinary release verdict.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import math
import os
import re
import select
import subprocess
import time
import struct

if os.name == "posix":
    import fcntl
    import pty
    import termios
from collections.abc import Callable
from pathlib import Path
from typing import Any

# D8, 86,000 knowledge rows. T2 asks [68604]. Planned through retained.
JOB_CEILING_S: int = 150
FAULT: str = "NX_TEST_PG_MAJOR_FAIL_VALIDATION"
MARKER: str = "NX_TEST_PG_MAJOR_VALIDATION_FAILED"
PROMPT: str = r"(?im)^\s*(?:upgrade|migrate) (?:postgresql|pg)\s*17 to (?:postgresql |pg)?19\?\s*\[y/n\]"


@dataclasses.dataclass(frozen=True)
class Options:
    fault: bool
    prompt: str = PROMPT


def attend(
    argv: list[str], env: dict[str, str], cwd: Path, options: Options, *, timeout: float, log: Path | None = None
) -> float:
    """Answer only the migration prompt. Bound the process, never grade elapsed time."""

    if os.name != "posix":
        raise RuntimeError("PG major rehearsal needs a POSIX terminal")
    pattern = re.compile(options.prompt)
    child_env = env.copy()
    child_env.pop(FAULT, None)
    if options.fault:
        child_env[FAULT] = "1"
    master, slave = pty.openpty()
    deadline = time.monotonic() + timeout
    answered_at = 0
    consent = None
    transcript = bytearray()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 240, 0, 0))
        with subprocess.Popen(
            argv, stdin=slave, stdout=slave, stderr=slave, env=child_env, cwd=cwd
        ) as proc:
            os.close(slave)
            slave = -1
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("attended upgrade timed out")
                    if not select.select([master], [], [], min(0.25, remaining))[0]:
                        if proc.poll() is not None:
                            break
                        continue
                    try:
                        chunk = os.read(master, 8192)
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        break
                    if not chunk:
                        break
                    transcript.extend(chunk)
                    tail = re.sub(
                        r"\x1b\[[0-9;]*m",
                        "",
                        transcript[max(answered_at, len(transcript) - 4096) :].decode(
                            errors="replace"
                        ),
                    )
                    if consent is None and pattern.search(tail):
                        consent = time.monotonic()
                        answered_at = len(transcript)
                        os.write(master, b"y\n")
                    elif re.search(r"(?i)\[y/n\]", tail):
                        raise RuntimeError("unexpected consent prompt")
                code = proc.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                if proc.poll() is None:
                    proc.kill()
    finally:
        os.close(master)
        if slave >= 0:
            os.close(slave)
        (log or cwd / "pg-major.log").write_bytes(transcript)
    if consent is None:
        raise RuntimeError("no PostgreSQL migration offer")
    if options.fault:
        if code <= 0 or MARKER.encode() not in transcript:
            raise RuntimeError("expected the injected private validation failure")
    elif code or MARKER.encode() in transcript or b"DEFERRED" in transcript:
        raise RuntimeError(f"upgrade did not complete (exit {code})")
    return time.monotonic() - consent


def run_pair(driver: Any, cfg: Any, output: Path, options: Options, *, part: dict | None = None) -> int:
    """Run both legs even if one fails. Publish a passing verdict only after both legs succeed."""
    runs = []
    for fault, target in ((False, 19), (True, 17)):
        leg = "rollback" if fault else "forward"
        work = cfg.work / f"from-8.11.0-{leg}"
        try:
            work.mkdir(exist_ok=False)
            case = dataclasses.replace(
                cfg, work=work, pg_major=dataclasses.replace(options, fault=fault)
            )
            row = driver.rehearse("8.10.11", case)
            if (
                not row.get("pg_major")
                or row.get("major") != target
                or row.get("findings")
            ):
                raise RuntimeError(
                    f"missing PG{target} evidence: {row.get('findings', [])}"
                )
            if not fault:
                seconds = row.get("job_seconds")
                if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds <= 0:
                    raise RuntimeError("missing or invalid migration job time")
                if seconds > JOB_CEILING_S:
                    row["error"] = f"migration took {seconds} s, above {JOB_CEILING_S} s"
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            row = {"error": str(exc)}
        runs.append({"leg": leg, **row})
        driver.say(f"PG major {leg}: {row}")
        complete = len(runs) == 2
        passed = complete and all("error" not in item for item in runs)
        driver.write_verdict(
            {"runs": runs, "ceiling_s": JOB_CEILING_S, "complete": complete,
             "passed": passed, "candidate": cfg.candidate, "engine": cfg.expected_engine,
             "source": {k: (part or {}).get(k) for k in ("tree_sha", "tree_diff", "wheel_content_sha256", "host")}},
            output,
        )
    word = "PASSED" if passed else "FAILED"
    driver.say(f"UPGRADE REHEARSAL GATE: {word}: PG major supplement from 8.11.0 to {cfg.candidate}")
    return int(not passed)


def record_setup(
    run_dir: Path, install: dict | None, seed: dict | None, prepare: dict | None, failure: str | None
) -> dict:
    """Keep the ordinary 6e setup evidence even if the old service failed to start."""
    setup = {k: v for k, v in (("install", install), ("prepare", seed)) if v is not None}
    evidence = {"setup": setup, "prepare": prepare}
    if failure is not None:
        evidence["error"] = f"PG17 setup failed: {failure}"
    (run_dir / "verdict.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    if failure is not None:
        raise RuntimeError(evidence["error"])
    return setup


def check_files(config: Path, options: Options) -> None:
    if options.fault:
        state = json.loads((config / "service/pg-major-migration.json").read_text())
        if state.get("phase") != "rolled_back":
            raise RuntimeError("restart did not reach rolled_back")
        for name in ("postgres.next", "pg-bundle.next", "postgres.pg17", "pg-bundle.pg17"):
            if (config / name).exists() or (config / name).is_symlink():
                raise RuntimeError(f"unexpected {name} after rollback")
    else:
        if (config / "postgres.pg17/PG_VERSION").read_text().strip() != "17":
            raise RuntimeError("PG17 cluster not retained")
        if not (config / "pg-bundle.pg17/bundle/bin/postgres").is_file():
            raise RuntimeError("PG17 binaries not retained")
        state = json.loads((config / "service/pg-major-migration.json").read_text())
        if state.get("phase") != "retained":
            raise RuntimeError("migration did not reach retained")


def job_seconds(config: Path, original: str) -> float:
    """Exclude package installation, interactive wait and unrelated upgrade work."""
    state = json.loads((config / "service/pg-major-migration.json").read_text())
    if (
        state.get("system_identifier"),
        state.get("source_major"),
        state.get("target_major"),
    ) != (original, 17, 19):
        raise RuntimeError("job does not match the PG17 source")
    times = state.get("phase_times", {})
    stamps = [times.get(phase) for phase in ("planned", "admitted", "retained")]
    if not all(type(t) in (int, float) and math.isfinite(t) for t in stamps) or not (
        0 <= stamps[0] <= stamps[1] <= stamps[2] and stamps[0] < stamps[2]
    ):
        raise RuntimeError("missing or invalid migration timing")
    return stamps[2] - stamps[0]


def exercise(
    driver: Any,
    cfg: Any,
    env: dict[str, str],
    cwd: Path,
    config: Path,
    nx: str,
    probe: Any,
) -> dict:
    """Inside the driver's protected service cleanup after the old install starts."""
    options = cfg.pg_major

    def sql(query: str) -> str:
        try:
            rows = probe.sql(query)
        except driver.ProbeError as exc:
            raise RuntimeError(str(exc)) from exc
        if rows is None:
            raise RuntimeError("seed database unavailable")
        return "\n".join("\t".join(row) for row in rows)

    def command(*args: str) -> str:
        result = subprocess.run(
            args,
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=driver.PREPARE_CEILING_S,
        )
        if result.returncode:
            raise RuntimeError(f"{args[:3]} failed: {result.stderr[-400:]}")
        return driver.strip_ansi(result.stdout + result.stderr)

    def install(spec: str, version: str) -> None:
        command("uv", "tool", "install", "--force", "--python", cfg.python, spec)
        if errors := driver.version_findings(command(nx, "--version"), version):
            raise RuntimeError(errors[0])

    install("conexus==8.11.0", "8.11.0")
    if "DEFERRED" in command(nx, "upgrade"):
        raise RuntimeError("8.11.0 refresh deferred")
    before = capture_pg(sql, 17)
    identity = "SELECT system_identifier FROM pg_control_system()"
    original = sql(identity)
    if not original.isdigit():
        raise RuntimeError("missing PG17 system identifier")
    install(cfg.target_spec, cfg.candidate)
    elapsed = attend(
        [nx, "upgrade"], env, cwd, options, timeout=driver.PREPARE_CEILING_S,
        log=cwd.parent / "logs/pg-major.log",
    )
    if options.fault:
        # Service startup can repair a partial rollback. Judge the job before allowing that.
        status = json.loads((config / "pg-upgrade-status.json").read_text())
        if (status.get("phase"), status.get("source_major"), status.get("target_major")) != ("restored", 17, 19):
            raise RuntimeError(f"automatic rollback not restored: {status.get('phase')}")
        check_files(config, options)
        record = json.loads((config / "service/pg-major-migration.json").read_text())
        if record.get("system_identifier") != original or f"forced by {FAULT}" not in (record.get("check_failure") or ""):
            raise RuntimeError("rollback did not record the forced validation failure for this cluster")
        if sql(identity) != original or before != capture_pg(sql, 17):
            raise RuntimeError("rollback did not restore the live PG17 cluster and seed")
    command(nx, "daemon", "service", "stop", "--with-pg")
    command(nx, "daemon", "service", "start")
    target = 17 if options.fault else 19
    current = sql(identity)
    if not current.isdigit() or (current == original) != options.fault:
        raise RuntimeError("unexpected PostgreSQL cluster identity")
    if before != capture_pg(sql, target):
        raise RuntimeError("seed data or PCI anchors changed")
    check_files(config, options)
    doctor = command(nx, "doctor")
    if not doctor.strip() or "✗" in doctor:
        raise RuntimeError("doctor did not report a clean install")
    if errors := driver.engine_identity_findings(
        doctor, expected=cfg.expected_engine, doctor_ok=True, engine_jar=None
    ):
        raise RuntimeError(errors[0])
    if cfg.sentinel_expect not in command(nx, "search", cfg.sentinel_query, "-m", "5"):
        raise RuntimeError("missing sentinel search result")
    return {
        "pg_major": True,
        "from_version": "8.11.0",
        "major": target,
        "upgrade_after_consent_s": elapsed,
        "job_seconds": None if options.fault else job_seconds(config, original),
        "before_id": original,
        "after_id": current,
        "evidence": before,
    }


_PG_MAJOR_VERSION_NUM: dict[int, str] = {17: "170012", 19: "190000"}
_PG_MAJOR_VERSION: dict[int, str] = {17: "17.12", 19: "19.0"}
_PG_KNOWLEDGE_ROWS: dict[str, int] = {"c1": 27000, "c3": 27000, "c5": 27000, "c7": 5000}
_PG_LARGE_COLLECTIONS: frozenset[str] = frozenset({"c1", "c3", "c5"})

_PG_KNOWLEDGE_SQL: str = """
/* prospero:knowledge */
WITH seed AS (
    SELECT r.name, c.chash,
           c.chunk_text LIKE 'Sentinel note for the upgrade-boot fixture in %' AS sentinel
    FROM nexus.chunks c
    JOIN nexus.catalog_collections r
      ON r.tenant_id = c.tenant_id AND r.collection_id = c.collection_id
    WHERE r.content_type = 'knowledge' AND r.name IN ('c1', 'c3', 'c5', 'c7')
), scoped AS (
    SELECT name, count(*) FILTER (WHERE sentinel IS NOT TRUE) AS bulk,
           count(*) FILTER (WHERE sentinel IS TRUE) AS sentinels,
           md5(string_agg(encode(chash, 'hex'), '' ORDER BY chash)) AS fingerprint
    FROM seed
    GROUP BY name
)
SELECT coalesce(jsonb_object_agg(name, jsonb_build_array(bulk, sentinels, fingerprint)), '{}')
FROM scoped
"""

_PG_REPO_SQL: str = """
/* prospero:repo */
WITH repo AS (
    SELECT r.content_type, count(*) AS rows,
           md5(string_agg(encode(c.chash, 'hex'), '' ORDER BY c.chash)) AS fingerprint
    FROM nexus.chunks c
    JOIN nexus.catalog_collections r
      ON r.tenant_id = c.tenant_id AND r.collection_id = c.collection_id
    WHERE r.content_type IN ('code', 'docs')
    GROUP BY r.content_type
)
SELECT coalesce(jsonb_object_agg(content_type, jsonb_build_array(rows, fingerprint)), '{}')
FROM repo
"""

_PG_PCI_ANCHORS_SQL: str = """
/* prospero:pci_anchors */
SELECT coalesce(jsonb_object_agg(r.name, jsonb_build_array(
    idx.relname, obj_description(idx.oid, 'pg_class')::jsonb
)), '{}')
FROM pg_index i
JOIN pg_class idx ON idx.oid = i.indexrelid
JOIN pg_am am ON am.oid = idx.relam
JOIN pg_partition_tree('nexus.chunks'::regclass) leaf ON leaf.relid = i.indrelid
JOIN nexus.catalog_collections r
  ON pg_get_expr(i.indpred, i.indrelid) = format('(collection_id = %L::bigint)', r.collection_id)
WHERE leaf.isleaf AND am.amname = 'hnsw' AND i.indisvalid AND i.indisready
  AND idx.relname ~ '^pci_[0-9a-f]{24}$'
  AND r.content_type = 'knowledge' AND r.name IN ('c1', 'c3', 'c5')
"""

_PG_PCI_SCOPE_SQL: str = """
/* prospero:pci_scope */
SELECT format('tenant_id = %L AND embedding_model = %L AND collection_id = %L',
              tenant_id, embedding_model, collection_id)
FROM nexus.catalog_collections
WHERE content_type = 'knowledge' AND name = 'c1'
"""

_PG_GIN_SQL: str = """
/* prospero:gin */
BEGIN;
CREATE EXTENSION IF NOT EXISTS amcheck WITH SCHEMA public VERSION '1.5';
SET LOCAL search_path = pg_catalog, nexus, public;
WITH physical_gin AS MATERIALIZED (
    SELECT idx.oid, ns.nspname, idx.relname
    FROM pg_class idx
    JOIN pg_namespace ns ON ns.oid = idx.relnamespace
    JOIN pg_am am ON am.oid = idx.relam
    WHERE ns.nspname = 'nexus' AND idx.relkind = 'i' AND am.amname = 'gin'
)
SELECT format('gin_index_check passed: %I.%I', idx.nspname, idx.relname)
FROM physical_gin idx
CROSS JOIN LATERAL gin_index_check(idx.oid::regclass)
ORDER BY idx.relname;
ROLLBACK;
"""


def capture_pg(sql: Callable[[str], str], major: int) -> dict[str, str]:
    """Judge the live database and return seed evidence comparable across the upgrade."""
    if major not in _PG_MAJOR_VERSION_NUM:
        raise RuntimeError(f"unsupported PostgreSQL major {major}")
    version = sql("/* prospero:server_version_num */ SHOW server_version_num")
    if version != _PG_MAJOR_VERSION_NUM[major]:
        raise RuntimeError(
            f"expected PostgreSQL {_PG_MAJOR_VERSION[major]}, got server_version_num {version!r}"
        )
    if major == 19:
        vector = sql(
            "/* prospero:vector_version */ SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        if vector != "1.0.0":
            raise RuntimeError(
                f"expected vector 1.0.0 on PostgreSQL 19, got {vector!r}"
            )

    knowledge = sql(_PG_KNOWLEDGE_SQL)
    scoped = json.loads(knowledge)
    counts = {name: record[0] for name, record in scoped.items()}
    if counts != _PG_KNOWLEDGE_ROWS:
        raise RuntimeError(
            f"expected 86000 scoped knowledge rows {_PG_KNOWLEDGE_ROWS}, got {counts}"
        )
    if any(record[1] != 1 for record in scoped.values()):
        raise RuntimeError(
            f"expected one first-note sentinel per knowledge collection, got {knowledge}"
        )

    repo = sql(_PG_REPO_SQL)
    repo_counts = json.loads(repo)
    if set(repo_counts) != {"code", "docs"} or any(
        record[0] <= 0 for record in repo_counts.values()
    ):
        raise RuntimeError(
            f"expected separate seeded repo code and docs chunks, got {repo}"
        )

    pci_anchors = sql(_PG_PCI_ANCHORS_SQL)
    anchors = json.loads(pci_anchors)
    if set(anchors) != _PG_LARGE_COLLECTIONS or any(
        not record[1] for record in anchors.values()
    ):
        raise RuntimeError(
            f"expected valid PCI anchors for c1, c3, and c5, got {pci_anchors}"
        )

    if major == 19:
        scope = sql(_PG_PCI_SCOPE_SQL)
        if not scope or len(scope.splitlines()) != 1:
            raise RuntimeError(f"could not scope the PCI plan to c1, got {scope!r}")
        pci_plan = sql(f"""
/* prospero:pci_plan */
BEGIN;
SET LOCAL enable_seqscan = off;
EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF)
SELECT chash
FROM nexus.chunks
WHERE {scope}
ORDER BY embedding_768 OPERATOR(nexus.<=>)
         (ARRAY[1::real] || array_fill(0::real, ARRAY[767]))::nexus.vector(768)
LIMIT 1;
ROLLBACK;
""")
        index_name = anchors["c1"][0]
        if not any(
            f"Index Scan using {index_name} on " in line
            and "never executed" not in line
            for line in pci_plan.splitlines()
        ):
            raise RuntimeError(
                f"PostgreSQL 19 PCI plan did not use c1's index {index_name}: {pci_plan}"
            )
        try:
            gin_results = sql(_PG_GIN_SQL).splitlines()
        except (RuntimeError, ValueError) as exc:
            raise RuntimeError(f"PostgreSQL 19 gin_index_check failed: {exc}") from exc
        if not gin_results or any(
            not line.startswith("gin_index_check passed: ") for line in gin_results
        ):
            raise RuntimeError(
                f"PostgreSQL 19 gin_index_check produced no complete physical checks: {gin_results}"
            )

    return {"knowledge": knowledge, "repo": repo, "pci_anchors": pci_anchors}
