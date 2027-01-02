# SPDX-License-Identifier: AGPL-3.0-or-later
"""The restart legs' pass rules: what a mid-queue restart did to the PCI queue as the progress view sampled it (``resume_analysis``,
moved here from ``upgrade_boot_writes.py``), and the build count read from the engine log (``count_builds``; engine-release Step 3h,
leg B; nexus-hnpy4).

Sam, 2027-01-01 (T2 ``nexus/sam-ruling-v107-real-restart-fix-and-legb-log-count-2027-01-01``): "leg B counts index builds
from the engine log (pci_build_start / pci_ddl_failed) per collection, and fails when any collection's index is built more
than once or when no id-family index is built before idle. It replaces the progress-view sampling, which missed short
rebuilds (qwent-amp-2 passed with pci_310fcb6a built twice; B.json ended with no id index)."

A build is an ``event=pci_build_start`` line of ``PciReconciler``. It names the ``collection`` whichever family it builds
(``by_id=false`` the name family, ``by_id=true`` the id family), so the count is kept per collection across both names. A
collection is expected to start at most one build in each family: a healthy leg B builds a collection's name-family
index before gate 2 and its id-family index after it (qwent-fix2-1, 2027-01-01: bootw-a, -b and -c one of each, -d to -g
id only), and that pair is not a rebuild. A second build in one family is a build thrown away (qwent-amp-2: bootw-g's
name index twice, after the chunks swap ended the first with 57P01). An ``event=pci_ddl_failed op=build`` line names
only the index; it is credited to the collection whose build named that index. The lines are the boots' own
(``LogWatch`` starts each boot at the log's end), up to each boot's idle or restart.

A build that started and then ended without completing is a red too, whatever family comes next (halcyon, 2027-01-01,
on the critic's chas-pre-2 finding: bootw-e's name build pci_020222f5 was ended by the chunks swap with 57P01 and its
work redone as the id build pci_5e0a, so each family started once and the per-family count alone passed it). Ended means
an ``event=pci_ddl_failed op=build`` line (any SQLSTATE), an ``event=pci_index_build_not_done outcome=CONNECTION_LOST``
line, or an ``event=pci_builders_terminated`` line with a count above 0 (a completion or a migration ending builder
sessions). Under the wait-don't-end rule none of these happens on a leg B upgrade; the green graceful runs of 2027-01-01
(qwent-fix2-1, qwent-pre-1, qwent-amp-1, chas-fix2amp-1) log none.

With PostgreSQL restarted (``--restart-mode with-pg``) no build survives, and the restart rule expects each index in
flight at the restart to be built once more: that family of that collection may start twice, and an ended line naming
that index is not counted.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

#: The engine's build line (``PciReconciler``) and its failed-DDL line (``PciBuilderSession``).
BUILD_START = "event=pci_build_start"
DDL_FAILED = "event=pci_ddl_failed"
#: A build whose backend was ended or lost (``PciReconciler``), and builder sessions ended by a completion or a migration.
NOT_DONE = "event=pci_index_build_not_done"
TERMINATED = "event=pci_builders_terminated"
#: Every engine log line the count reads; the harness collects these per boot.
NEEDLES: tuple[str, ...] = (BUILD_START, DDL_FAILED, NOT_DONE, TERMINATED)
#: The rule as applied, written into the report with the count.
RULE = ("per collection, at most one build started in each family (name, id), by the engine log's pci_build_start lines "
        "over both boots; and no build ended without completing (pci_ddl_failed op=build, pci_index_build_not_done "
        "outcome=CONNECTION_LOST, pci_builders_terminated count>0); and at least one id-family build before idle "
        "(Sam 2027-01-01; ended-build clause halcyon 2027-01-01)")

_FIELD = re.compile(r"(\w+)=(\S+)")


def _fields(line: str, marker: str) -> dict[str, str]:
    """The ``key=value`` fields after ``marker`` in one log line."""
    return dict(_FIELD.findall(line[line.index(marker) + len(marker):]))


def count_builds(lines: Iterable[str], in_flight_rebuilt_ok: Iterable[str] = ()) -> dict:
    """Per collection, the builds the log records, and the verdict of the rule.

    ``in_flight_rebuilt_ok``: index names in flight at a restart that took PostgreSQL down; the family that started one
    of them may start one build more. Returns ``collections`` (per collection: ``builds``, ``by_name``, ``by_id``,
    ``ddl_failed`` and the ``indexes`` it started, in order), ``built_more_than_once``, ``ended_without_completing``,
    ``id_family_builds``, ``rule``, ``ok`` and ``why``.
    """
    lines = list(lines)
    per: dict[str, dict] = {}
    collection_of: dict[str, str] = {}
    family_of: dict[str, str] = {}

    def entry(collection: str) -> dict:
        return per.setdefault(collection, {"builds": 0, "by_name": 0, "by_id": 0, "ddl_failed": 0, "indexes": []})

    for ln in lines:
        if BUILD_START not in ln:
            continue
        f = _fields(ln, BUILD_START)
        collection = f.get("collection") or f"index:{f.get('index', '?')}"
        family = "by_id" if f.get("by_id") == "true" else "by_name"
        e = entry(collection)
        e["builds"] += 1
        e[family] += 1
        if (index := f.get("index")) is not None:
            e["indexes"].append(index)
            collection_of[index] = collection
            family_of[index] = family
    for ln in lines:
        if DDL_FAILED not in ln:
            continue
        f = _fields(ln, DDL_FAILED)
        if f.get("op", "build") != "build":
            continue
        index = f.get("index", "?")
        entry(collection_of.get(index, f"index:{index}"))["ddl_failed"] += 1
    exempt = set(in_flight_rebuilt_ok)
    ended: list[dict] = []
    for ln in lines:
        if DDL_FAILED in ln and (f := _fields(ln, DDL_FAILED)).get("op", "build") == "build":
            ended.append({"index": f.get("index", "?"), "how": f"pci_ddl_failed sqlstate={f.get('sqlstate', '?')}"})
        elif NOT_DONE in ln and (f := _fields(ln, NOT_DONE)).get("outcome") == "CONNECTION_LOST":
            ended.append({"index": f.get("index", "?"), "how": "pci_index_build_not_done outcome=CONNECTION_LOST"})
        elif TERMINATED in ln and (f := _fields(ln, TERMINATED)).get("count", "0") not in ("0", ""):
            ended.append({"index": None, "how": f"pci_builders_terminated count={f.get('count')} reason={f.get('reason', '?')}"
                                                + (f" move={f['move']}" if "move" in f else "")})
    ended = [e for e in ended if e["index"] not in exempt]
    allowed = {(collection_of[i], family_of[i]) for i in in_flight_rebuilt_ok if i in collection_of}
    more = sorted(c for c, e in per.items()
                  if any(e[fam] > 1 + ((c, fam) in allowed) for fam in ("by_name", "by_id")))
    id_builds = sum(e["by_id"] for e in per.values())
    why: list[str] = []
    if more:
        why.append("built more than once (engine log): " + ", ".join(
            f"{c} name x{per[c]['by_name']} id x{per[c]['by_id']} {per[c]['indexes']}" for c in more))
    if ended:
        why.append("builds ended without completing (engine log): " + "; ".join(
            f"{e['index']} ({collection_of.get(e['index'], '?')}) {e['how']}" if e["index"] else e["how"] for e in ended))
    if id_builds == 0:
        why.append("no id-family index was built before idle (engine log: no pci_build_start by_id=true)")
    return {"rule": RULE, "collections": per, "built_more_than_once": more, "ended_without_completing": ended,
            "id_family_builds": id_builds, "ok": not why, "why": why}


def resume_analysis(first: list[dict], second: list[dict], adopted_lines: list[str], mode: str,
                    after_stop_pids: set[int] | None = None, second_measured: bool = True) -> dict:
    """What a mid-queue restart did to the PCI queue. A build is identified by (index, backend pid): the
    same pid on both sides of the restart means the CREATE INDEX CONCURRENTLY kept running through it (it
    cannot be resumed, only kept); a new pid for an index the first boot finished or lost is a rebuild.
    ``after_stop_pids`` are the CREATE INDEX backends pg_stat_activity still showed after the stop: a build
    whose pid is among them was kept even when it finished before the second boot's first sample, as long
    as no other pid built that index afterwards.

    ``second_measured`` is False when the second boot's measurement did not finish: it raised a harness error
    (exit 2) or a stuck data move (exit 1), or it ended without reaching ready (``boot-failed``, exit 1). It gave
    no builds and no adoption lines, so only the upgrade boot's figures are returned and ``resume_ok`` is None."""
    after_stop_pids = after_stop_pids or set()
    done = {b["index"] for b in first if b["left_progress"]}
    lost = {(b["index"], b["pid"]) for b in first if not b["left_progress"]}
    in_flight = sorted({n for n, _ in lost})
    if not second_measured:
        # Every rule below would read the second boot's missing records as findings.
        return {"finished_before_restart": sorted(done), "in_flight_at_restart": in_flight,
                "resume_ok": None, "resume_why": ["second boot did not finish being measured; adoption not measured"]}
    first_pids = {(b["index"], b["pid"]) for b in first}
    new_builds = [b for b in second if (b["index"], b["pid"]) not in first_pids]
    survived = sorted({n for n, pid in lost
                       if any(b["index"] == n and b["pid"] == pid for b in second)
                       or (pid in after_stop_pids and not any(b["index"] == n for b in new_builds))})
    rebuilt = sorted({b["index"] for b in new_builds if b["index"] in done or b["index"] in {n for n, _ in lost}})
    pids: dict[str, set[int]] = {}
    for b in first + second:
        pids.setdefault(b["index"], set()).add(b["pid"])
    killed = sorted(set(in_flight) - set(survived))
    built_twice = sorted(n for n, ps in pids.items() if len(ps) > 1)
    adopted = {n for n in survived if any(f"index={n}" in ln or n in ln for ln in adopted_lines)}
    rebuild_counts = {n: sum(1 for b in new_builds if b["index"] == n) for n in in_flight}
    return {"finished_before_restart": sorted(done),
            "in_flight_at_restart": in_flight,
            "survived_restart": survived,
            "killed_at_restart": killed,
            "rebuilt_after_restart": rebuilt,
            "finished_rebuilt": sorted(set(rebuilt) & done),
            "built_twice": built_twice,
            "adopted": sorted(adopted),
            "builds_after_restart": [b["index"] for b in second]} | _resume_verdict(
                mode, survived, killed, rebuilt, sorted(set(rebuilt) & done), built_twice, in_flight, adopted,
                rebuild_counts)


def _resume_verdict(mode: str, survived: list[str], killed: list[str], rebuilt: list[str], finished_rebuilt: list[str],
                    built_twice: list[str], in_flight: list[str], adopted: set[str],
                    rebuild_counts: dict[str, int] | None = None) -> dict:
    """The restart leg's pass rule (wren, nexus-f3yqd.1). PG kept up (graceful, kill): the in-flight build is
    KEPT, so nothing is killed, rebuilt or built twice, and every survivor is adopted (adoption writes the
    anchor; an unadopted survivor reads as unanchored on the next restart). PG restarted (with-pg): no build
    survives, each in-flight index is rebuilt exactly once, and nothing that had finished is rebuilt."""
    why: list[str] = []
    if not in_flight:
        # Vacuous otherwise: with nothing in flight every rule below holds, and the leg tested nothing.
        why.append("no pci_ build was in flight at the restart, so the leg tested nothing")
    if finished_rebuilt:
        why.append(f"finished indexes rebuilt: {finished_rebuilt}")
    if mode == "with-pg":
        if survived:
            why.append(f"builds survived a PG restart: {survived}")
        if sorted(rebuilt) != sorted(in_flight):
            why.append(f"rebuilt {rebuilt}, expected exactly the in-flight {in_flight}")
        more = sorted(n for n, c in (rebuild_counts or {}).items() if c > 1)
        if more:
            why.append(f"in-flight index rebuilt more than once: {more}")
        if set(built_twice) - set(in_flight):
            why.append(f"built twice outside the in-flight set: {sorted(set(built_twice) - set(in_flight))}")
    else:
        if killed:
            why.append(f"in-flight builds killed: {killed}")
        if rebuilt:
            why.append(f"rebuilt after the restart: {rebuilt}")
        if built_twice:
            why.append(f"built twice: {built_twice}")
        if set(survived) - adopted:
            why.append(f"survived but never adopted: {sorted(set(survived) - adopted)}")
    return {"resume_ok": not why, "resume_why": why}
