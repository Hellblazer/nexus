# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade-boot write harness installs the old client under a pinned interpreter.

``uvx --from conexus==<prev>`` with no ``--python`` takes the host's default interpreter. On chas that is 3.14, and
conexus 7.76.0 (legs B and C) pins torch 2.8, which has no cp314 wheels, so the old ``nx init`` failed to resolve and
the leg ended exit 2 with no measurement (engine-service-v1.0.6 leg B run 1, 2027-01-01). Every conexus release
supports 3.12, so the harness pins it by default and records it in the report; ``--prev-python`` names another.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from tests._module_seam import setattr_in

_REPO = Path(__file__).parent.parent.parent
_SCRIPT = _REPO / "scripts" / "upgrade_boot_writes.py"

spec = importlib.util.spec_from_file_location("upgrade_boot_writes_old_python_under_test", _SCRIPT)
_mod = importlib.util.module_from_spec(spec)
sys.modules["upgrade_boot_writes_old_python_under_test"] = _mod
spec.loader.exec_module(_mod)


def _old_state_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, a: argparse.Namespace) -> list[list[str]]:
    seen: list[list[str]] = []

    def fake_run(cmd, env, *, cwd=None, input_text=None, what):  # noqa: ANN001, ARG001
        seen.append(list(cmd))
        return json.dumps({"collections": {}}) + "\n" if what == "old seed" else ""

    monkeypatch.setattr(_mod, "run", fake_run)
    monkeypatch.setattr(_mod, "make_synthetic_repo", lambda work: work / "synthetic-repo")
    # the interrupted-build variant returns right after the old client's commands, before any wait on the old engine
    monkeypatch.setattr(_mod, "interrupt_pci_build", lambda *_a, **_k: None)
    rep = _mod.Report(prev_client=a.prev_client, new_jar="", rows_per_collection=a.rows)
    _mod.build_old_state(None, a, {}, rep, tmp_path)
    return seen


def _args(**over) -> argparse.Namespace:  # noqa: ANN003
    base = {"prev_client": "7.76.0", "prev_python": _mod.OLD_CLIENT_PYTHON, "collections": 1, "rows": 10,
            "control_rows": 5, "seed": 1, "interrupt_build": True}
    return argparse.Namespace(**(base | over))


def test_every_old_client_command_runs_under_the_pinned_interpreter(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    cmds = _old_state_commands(monkeypatch, tmp_path, _args())
    uvx = [c for c in cmds if c and c[0] == "uvx"]
    assert len(uvx) == 3, cmds   # nx init, the seed, nx index repo
    for c in uvx:
        assert c[c.index("--python") + 1] == "3.12", c
        assert c[c.index("--from") + 1] == "conexus==7.76.0", c


def test_the_default_is_3_12_the_oldest_interpreter_every_release_supports() -> None:
    assert _mod.OLD_CLIENT_PYTHON == "3.12"


def test_prev_python_names_another_interpreter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cmds = _old_state_commands(monkeypatch, tmp_path, _args(prev_python="3.13"))
    assert all(c[c.index("--python") + 1] == "3.13" for c in cmds if c and c[0] == "uvx")


def test_the_flag_parses_and_the_report_records_the_interpreter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    jar = tmp_path / "nexus-service.jar"
    jar.write_bytes(b"x")
    seen: list[str] = []
    monkeypatch.setattr(_mod, "build_old_state", lambda inst, a, env, rep, work: seen.append(a.prev_python))
    monkeypatch.setattr(_mod, "refresh_old_bundle", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod, "boot_new", lambda inst, a, env, rep: setattr(rep, "boots", [{"label": "upgrade", "reached_ready": True}]))
    monkeypatch.setattr(_mod, "jar_identity", lambda _j: "sha")
    setattr_in(monkeypatch, _mod, "subprocess.run", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod.Install, "pgdata", property(lambda self: tmp_path / "pgdata"))
    base = ["--new-jar", str(jar), "--no-second-boot"]
    out1, out2 = tmp_path / "r1.json", tmp_path / "r2.json"
    _mod.main([*base, "--work", str(tmp_path / "w1"), "--json", str(out1)])
    _mod.main([*base, "--work", str(tmp_path / "w2"), "--json", str(out2), "--prev-python", "3.13"])
    assert seen == ["3.12", "3.13"]
    assert json.loads(out1.read_text(encoding="utf-8"))["prev_python"] == "3.12"
    assert json.loads(out2.read_text(encoding="utf-8"))["prev_python"] == "3.13"
