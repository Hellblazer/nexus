# SPDX-License-Identifier: AGPL-3.0-or-later
"""A v1.0.4 addendum built from trimmed excerpts of real addendum runs, beside a ``_q4_tree.Tree``.

``fixtures/engine_qualification_q4/addendum`` holds excerpts of the unfiltered-maps chain (both harness
formats), a mint result and its deliberate red run, and a Prospero stage log. Digests are rewritten to the
tree's module bytes.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

import engine_qualification_addendum as supplement
import engine_qualification_evidence as contents
import pg_candidate_manifest as pg
from tests.scripts._q4_tree import ARCH, ENGINE, TAG, Tree, fixture, plpgsql_bytes, sha, short

MAPS = "nexus-qouqu.1.11"
RESULTS = "nexus-qouqu.1.14"
JOB = "nexus-qouqu.1.15/prospero-recovery-02"


def accepted_rule() -> dict[tuple[str, str, str], str]:
    """The checker's accept-by-name rule, restated over this tree's plpgsql bytes."""
    return {(TAG, version.split("/")[0], "plpgsql"): "sha256:" + sha(plpgsql_bytes(version)) for version in pg.PAIRS}


def slug(version: str) -> str:
    return version.replace("/", "-")


def chain_path(version: str) -> str:
    return f"{MAPS}/runs/chain2-{slug(version)}/out/chain.json"


class Addendum:
    def __init__(self, tree: Tree, root: Path) -> None:
        self.tree, self.root = tree, root
        self.doc: dict = {"platform": ARCH, "items": [], "excluded": {}}
        self.file = tree.manifest.parent / "addendum.json"
        common = {"engine": "sha256:" + ENGINE, "pairs": list(pg.PAIRS)}
        for version in pg.PAIRS:
            self.write(chain_path(version), self.chain("chain.json", version))
            self.write(f"{MAPS}/runs/mint-{slug(version)}/out/mint.json", self.result("mint.json", version))
        self.write(f"{MAPS}/runs/mint-red/out/mint.json", self.result("mint-red.json", "17.12/0.8.7"))
        self.doc["items"].append({"dir": MAPS, "kind": "maps", "supplements": "modules", **common,
                                  "sums": {"SHA256SUMS": ""}, "controls": ["runs/mint-red/out/mint.json"]})
        for version in pg.PAIRS:
            race = json.loads(self.result("mint.json", version))
            race.update(passed=True, failures=[])
            self.write(f"{RESULTS}/round2/runs/race2-{slug(version)}/out/race2.json", json.dumps(race))
        self.write(f"{RESULTS}/harness/race.py", "# harness\n")
        self.write(f"{RESULTS}/harness/settings.json", '{"work_mem": "4MB"}')  # not a result
        self.write(f"{RESULTS}/harness/empty.json", "")
        self.doc["items"].append({"dir": RESULTS, "kind": "results", "supplements": "recovery", **common,
                                  "sums": {"SHA256SUMS": "", "round2/SHA256SUMS": ""}})
        verdicts = {}
        self.write(f"{JOB}/job.rc", fixture("addendum/job.rc"))
        for version in pg.PAIRS:
            log = f"retry_sibling-recovery-{slug(version)}.log"
            self.write(f"{JOB}/{log}", fixture("addendum/job-stage.log").replace("19.0/1.0.0", version))
            verdicts[log] = [f"extra PASS {version}"]
            run = f"{JOB}/evidence/run.{sha(version)[:6]}/{version.split('.')[0]}-{version.split('/')[1]}"
            self.write(f"{run}/engine.loaded", fixture("engine.loaded"))
            self.write(f"{run}/version.json", fixture("version.json"))
            self.write(f"{run}/loaded.json", json.dumps(self.loaded(version)))
        self.doc["items"].append({"dir": JOB, "kind": "job", "supplements": "recovery", **common,
                                  "sums": {"SHA256SUMS.evidence": ""}, "verdicts": verdicts})
        self.pin()

    # -- content ------------------------------------------------------------------------------------------
    def loaded(self, version: str) -> dict[str, str]:
        return self.tree.doc[ARCH][short(version)]["loaded"]

    def chain(self, name: str, version: str) -> str:
        """A chain result excerpt re-pointed at ``version``'s bytes, recorded as a clean pass."""
        result = json.loads(fixture(f"addendum/{name}"))
        text = fixture(f"addendum/{name}")
        processes = (result.get("library_inventory") or {s: {"processes": p} for s, p in result["stages"].items()})
        first = next(iter(processes.values()))["processes"]
        real = {Path(lib["path"]).name.removesuffix(".so"): lib["sha256"]
                for process in (*first, *[p for v in processes.values() for p in v["processes"]][::-1])
                for lib in process["libraries"] if lib["origin"] == "bundle" and not lib["deleted"]}
        clean = {**self.loaded(version), "plpgsql": "sha256:" + sha(plpgsql_bytes(version))}
        for stem, digest in real.items():
            text = text.replace(digest, clean[stem])
        result = json.loads(text)
        if name == "chain.json":
            self._map_vector(result, clean["vector"])
        result.update(pair=version, passed=True, completed=True, failures=[])
        return json.dumps(result, indent=1)

    @staticmethod
    def _map_vector(result: dict, digest: str) -> None:
        """The first chain harness never loaded vector.so; splice in the mapping the second one recorded."""
        second = json.loads(fixture("addendum/chain3.json"))
        mapping = next(lib for processes in second["stages"].values() for process in processes
                       for lib in process["libraries"] if lib["path"].endswith("/vector.so"))
        backend = next(p for p in result["library_inventory"]["backends-replaced"]["processes"]
                       if "nexus_svc" in p["kind"])
        server = next(lib["path"] for lib in backend["libraries"] if lib["path"].endswith("/bin/postgres"))
        backend["libraries"].append({**mapping, "sha256": digest, "deleted": False,
                                     "path": server.removesuffix("bin/postgres") + "lib/postgresql/vector.so"})

    def result(self, name: str, version: str) -> str:
        result = json.loads(fixture(f"addendum/{name}"))
        result["pair"] = version
        return json.dumps(result, indent=1)

    # -- signing and mutation -----------------------------------------------------------------------------
    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def pin(self) -> None:
        for item in self.doc["items"]:
            base = self.root / item["dir"]
            nested = [(base / name).parent for name in item["sums"] if "/" in name]
            for name in item["sums"]:
                sums = base / name
                files = sorted(p for p in sums.parent.rglob("*") if p.is_file() and not p.name.startswith("SHA256SUMS")
                               and not any(p.is_relative_to(n) and sums.parent != n for n in nested))
                sums.write_text("".join(f"{sha(p.read_bytes())}  ./{p.relative_to(sums.parent)}\n" for p in files))
                item["sums"][name] = "sha256:" + sha(sums.read_bytes())
        self.save()

    def save(self) -> None:
        self.doc["manifest_sha256"] = sha(self.tree.manifest.read_bytes())
        self.file.write_text(json.dumps(self.doc))

    def item(self, directory: str) -> dict:
        return next(item for item in self.doc["items"] if item["dir"] == directory)

    def change(self, relative: str, change: Callable[[dict], object], *, pin: bool = True) -> None:
        path = self.root / relative
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))
        if pin:
            self.pin()


FIRST = "17.12/0.8.7"
PG19 = "19.0/1.0.0"


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path / "published")


@pytest.fixture
def addendum(tree: Tree, tmp_path: Path) -> Addendum:
    return Addendum(tree, tmp_path / "addendum")


@pytest.fixture(autouse=True)
def rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supplement, "ACCEPTED_ARCHIVE_MEMBERS", accepted_rule(), raising=False)


def _run(add: Addendum) -> dict:
    return contents.verify(add.tree.manifest, add.tree.root, add.root)


def _held(add: Addendum, *needles: str) -> list[str]:
    held = _run(add)["held"]
    for needle in needles:
        assert any(needle in line for line in held), (needle, held)
    return held


def _libs(result: dict, stage: str) -> list[dict]:
    """The library lists of a stage's processes, in either harness format."""
    stages = result.get("library_inventory")
    processes = stages[stage]["processes"] if stages else result["stages"][stage]
    return [p["libraries"] for p in processes]


def _lib(libraries: list[dict], name: str) -> dict:
    return next(lib for lib in libraries if lib["path"].endswith("/" + name))


def _job_log(version: str = FIRST) -> str:
    return f"{JOB}/retry_sibling-recovery-{slug(version)}.log"
