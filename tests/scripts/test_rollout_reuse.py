# SPDX-License-Identifier: AGPL-3.0-or-later
"""A repeated release rollout must keep the live Codex watcher on current."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from _generation_harness import SAFE_BASE_PATH, fabricate_generation, make_executable, stub_uv
from nexus import codex_wake, install_layout, upgrade_finish

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reinstall-tool.sh"
PIN = "conexus==8.10.7"


@pytest.fixture
def rollout(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub_uv(bin_dir, marker=tmp_path / "built")
    monkeypatch.setenv("NX_TOOLS_DIR", str(tools))
    gen = fabricate_generation(tools, "old", version="8.10.7", source_kind="registry", extras="pdf")
    (tools / "current").symlink_to(gen)
    monkeypatch.setattr(upgrade_finish, "running_generation", lambda: gen)
    receipt = gen / "nexus-install.json"
    info = json.loads(receipt.read_text(encoding="utf-8"))
    info.update(source="conexus", spec="conexus[pdf]==8.10.7", constraints="applied",
                installer_schema=install_layout.INSTALLER_SCHEMA)
    receipt.write_text(json.dumps(info), encoding="utf-8")
    for command in ("nx", "nx-hook", "nx-mcp", "nx-mcp-codex", "nx-mcp-catalog", "nx-session-end-launcher"):
        if not (gen / "bin" / command).exists():
            make_executable(gen / "bin" / command, "#!/bin/sh\nexit 0\n")
        make_executable(bin_dir / command, install_layout.render_shim(command, tools=tools))

    def invoke(*flags, pin=PIN, extras="", unpinned=False, backend=""):
        env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:{SAFE_BASE_PATH}", "NX_BIN_DIR": str(bin_dir),
               "NX_TOOLS_DIR": str(tools), "NX_REINSTALL_EXTRAS": extras, "NX_NO_TELEMETRY": "1"}
        if backend:
            make_executable(bin_dir / "uname", "#!/bin/sh\necho Linux\n")
            env["NX_TORCH_BACKEND"] = backend
        if unpinned:
            env["NX_INSTALL_UNPINNED"] = "1"
        r = subprocess.run(["bash", str(SCRIPT), pin, "--allow-registry-over-dev", *flags],
                           cwd=tmp_path, env=env, capture_output=True, text=True)
        assert r.returncode == 0, (r.stdout, r.stderr)
    return gen, invoke


@pytest.mark.parametrize("python", ["3.12", "3.12.8"])
def test_matching_rollout_keeps_the_watcher_generation(rollout, tmp_path, python):
    gen, invoke = rollout
    path = gen / "nexus-install.json"
    info = json.loads(path.read_text(encoding="utf-8"))
    info["python"] = python
    path.write_text(json.dumps(info), encoding="utf-8")
    current = gen.parent / "current"
    before = current.lstat()
    codex_wake._check_install()
    invoke("--reuse-current")
    assert os.path.samestat(before, current.lstat())
    assert not (tmp_path / "built").exists()
    codex_wake._check_install()


@pytest.mark.parametrize("case", ["repair", "dev", "version", "extras", "missing", "wrong_cli", "schema", "constraints", "shim", "unpinned", "python", "backend", "dependency"])
def test_reuse_only_for_matching_healthy_release(rollout, tmp_path, case):
    gen, invoke = rollout
    path = gen / "nexus-install.json"
    info = json.loads(path.read_text(encoding="utf-8"))
    if case == "dev":
        info.update(source_kind="directory", source="/src/nexus", spec="/src/nexus[pdf]")
    elif case == "python":
        info["python"] = "3.11.9"
    elif case == "missing":
        (gen / "bin/nx-hook").unlink()
    elif case == "dependency":
        make_executable(gen / "bin/mineru", "#!/bin/sh\nexit 0\n")
    elif case == "shim":
        make_executable(tmp_path / "bin/nx-mcp-codex", "#!/bin/sh\nexit 1\n")
    elif case == "wrong_cli":
        make_executable(gen / "bin/nx", "#!/bin/sh\necho 'nx, version 8.10.70'\n")
    elif case == "schema":
        info["installer_schema"] -= 1
    elif case == "constraints":
        info["constraints"] = "unpinned"
    path.write_text(json.dumps(info), encoding="utf-8")
    invoke(*([] if case == "repair" else ["--reuse-current"]),
           unpinned=case == "unpinned", backend="cu130" if case == "backend" else "",
           pin="conexus==8.10.8" if case == "version" else PIN, extras="local" if case == "extras" else "")
    assert (tmp_path / "built").exists()
    with pytest.raises(codex_wake.WakeError):
        codex_wake._check_install()
