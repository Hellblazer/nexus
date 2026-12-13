# SPDX-License-Identifier: AGPL-3.0-or-later
"""The report of tests/e2e/rdr229-p3r-mvv.sh (RDR-229 P3.R, nexus-p2m1x.39). Stdlib only.

``report RESULTS GUARD``  reads the checks' results file and the guard's, prints the per-check table (checks 1 to 7, each
with the RDR clause it judges and the mutation that proved it can go red), and exits

* 0 when every check passed and every check was proved able to go red,
* 1 when a check FAILed or did not run: the finding, named with the Phase 3 step it waits on,
* 2 when a check recorded ERROR (its own fixture or a dependency is wrong), or the guard could not turn a check red for
  the reason its mutation gives (a gate that cannot fail on that check says nothing about the code), or the report itself
  crashed.

A check that FAILed and whose guard run was not green either (the product is red and so is the guard's fixture) is a
FAIL, not a gate error: the guard could not run green on a red product, and the FAIL is the finding.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

#: The RDR clause each check judges (Minimum Viable Validation, last sentence), and what a FAIL of it waits on.
CLAUSES = {
    1: ("the same fixture is renamed", "P3.7 the one-row rename and the name-key drop move: the registry row keeps its id"),
    2: ("and searched", "P3.5 readers by id, P3.7: the renamed label resolves and the old one is gone"),
    3: ("the rename touches one registry row", "P3.7 the one-row rename: it rewrites the registry row alone"),
    4: ("its chunks are unchanged", "P3.7 the one-row rename: the chunk and manifest rows are not rewritten, they follow the id"),
    5: ("its per-collection index is unchanged", "P3.4 and P3.7: the engine's index on the collection's id survives a rename"),
    6: ("a put to a new subject registers a collection with a minted label",
        "P3.8 minting: the engine mints c<id> and the client registers the subject by attributes"),
    7: ("that nx search --corpus knowledge__<subject> finds", "P3.8 and P2.8: a subject is found by its registry row, not by a rendered name"),
}


def _load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def report(results: Path, guard: Path) -> int:
    rows = {rec["n"]: rec for rec in _load(results)}
    proofs: dict[int, list[dict]] = {}   # a check may carry several mutations, one guard row each; every one must be RED
    for rec in _load(guard):
        proofs.setdefault(rec["n"], []).append(rec)
    out: list[str] = ["", "RDR-229 P3.R MVV, post-Phase 3 half", "=" * 36]
    ok_all = True
    gate_error = False
    failures: list[tuple[str, str]] = []
    if (fixture := rows.get(0)):
        f = fixture["evidence"]
        out.append(f"fixture: {f['name']} (id {f['collection_id']}, {f['chunks']} chunks, {f['manifest']} manifest rows) renamed to {f['new']}")
        out.append(f"         row owner/model: {f['row']['owner_id']} / {f['row']['embedding_model']}  name owner/model: {f['name_owner']} / {f['name_model']}"
                   f"  tree: {f.get('tree') or '?'}")
    for n in range(1, 8):
        clause, waits = CLAUSES[n]
        rec, proof_list = rows.get(n), proofs.get(n, [])
        if rec is None:
            out.append(f"check {n}  NOT RUN  [{clause}]")
            failures.append((f"check {n} did not run", waits))
            ok_all = False
            continue
        ev = rec["evidence"]
        out.append(f"check {n}  {rec['status']}  {rec['name']}  [examined={ev.get('examined', 0)}]  clause: {clause}")
        brief = {k: v for k, v in ev.items() if k not in ("cli_tail", "search_tail", "rename")}
        out.append("          evidence: " + json.dumps(brief, sort_keys=True, default=str)[:900])
        if rec["status"] == "ERROR":
            ok_all = False
            gate_error = True
            out.append("          GATE ERROR (not a finding about the code under test): " + rec["error"].strip()[:500])
        elif rec["status"] != "PASS":
            ok_all = False
            out.append("          error: " + rec["error"].strip().splitlines()[0][:1200])
            failures.append((f"check {n} ({clause})", waits))
        if not proof_list:
            out.append("          guard: NOT RECORDED")
            gate_error = True
            ok_all = False
        for proof in proof_list:
            if proof["status"] == "RED":
                out.append(f"          guard: RED as required, with {proof['mutation']}")
            elif rec["status"] == "FAIL" and not proof.get("green_before"):
                out.append("          guard: not run green (the product is red on this check, so is the guard's fixture); the FAIL above is the finding")
            else:
                gate_error = True
                ok_all = False
                out.append(f"          guard: NOT RED for the reason its mutation gives (green first: {proof.get('green_before')}; "
                           f"mutated: {proof.get('mutated_status')}; wanted the failure to say {proof.get('expected_failure')!r}): "
                           f"{(proof.get('mutated_error') or proof.get('green_error') or '').strip()[:300]}")
    if (rec1 := rows.get(1)) and rec1["status"] == "PASS":
        out.append("NOTE (check 1): the fixture is renamed to a conformant four-segment name, which the verb accepts without a force flag. "
                   "A rename to a plain unparseable label (--force-prefix-change) is not run.")
    if (rec7 := rows.get(7)) and rec7["status"] == "PASS" and rec7["evidence"].get("bare_subject_hits") == 0:
        ev = rec7["evidence"]
        out.append(f"NOTE (check 7): `nx search --corpus {ev.get('bare_subject_search')}` (the bare subject) found {ev['bare_subject_hits']} chunks "
                   f"(exit {ev.get('bare_subject_exit')}), by design: a bare word is a label prefix (resolve_corpus stage 3b) and never resolved "
                   "a subject. The check types knowledge__<subject>, the form the RDR names, which resolves through the registry row.")
    out.append("")
    if failures:
        out.append("FAIL, and what each waits on:")
        for what, waits in failures:
            out.append(f"  - {what}: {waits}")
    out.append("RESULT: " + ("GATE ERROR" if gate_error else ("PASS" if ok_all else "FAIL")))
    sys.stdout.write("\n".join(out) + "\n")
    return 2 if gate_error else (0 if ok_all else 1)


def _main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "report":
        return report(Path(argv[2]), Path(argv[3]))
    sys.stderr.write("usage: rdr229_p3r_report.py report RESULTS GUARD\n")
    return 2


if __name__ == "__main__":
    try:
        code = _main(sys.argv)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 -- the gate's own tooling failed: exit 2, never read as a finding
        sys.stderr.write(f"rdr229_p3r_report.py: GATE ERROR: {type(exc).__name__}: {exc}\n")
        code = 2
    sys.exit(code)
