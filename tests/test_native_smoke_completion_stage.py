"""native-smoke.sh's completion stage, run for real against a fake engine (nexus-clfse.4).

``NATIVE_SMOKE_ONLY=completion`` is what ci.yml's PR trip-wire runs on the quick-build native binary: boot, the
migration check and RDR-229's completion assert, then stop. These tests drive the script with the stub ``docker``
and short ``sleep`` and the fake engine of ``tests/test_native_smoke_script_paths.py`` (its ``completion-*`` modes
answer /version and /v1/status as an engine that started, or did not start, the completion work). They are a
module of their own because the sibling file is at the test-size cap.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from tests._child_process import kill_if_identity
from tests.test_native_smoke_script_paths import _container, _gone, _run

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("curl") is None,
    reason="the smoke script is bash and curls the engine",
)


def test_completion_only_stops_after_the_completion_check_when_the_engine_started_it(tmp_path: Path) -> None:
    """nexus-clfse.4: ci.yml's PR trip-wire runs NATIVE_SMOKE_ONLY=completion on the quick-build binary. An engine
    that reports rdr229_completion in /v1/status and logs no start failure passes, and the script stops before the
    jOOQ runtime path (which needs the real client, the models and minutes more)."""
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion")
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 0, out
        assert "ok   /v1/status reports rdr229_completion" in out
        assert "ok   svc.log has no ExceptionInInitializerError" in out
        assert "native-smoke (completion only): ok" in out and "jOOQ runtime path:" not in out, out
        assert calls[-1] == f"rm -f {_container(calls)}", calls
        assert len(started) == 1 and _gone(started[0]), "the cleanup trap killed the engine"
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_completion_only_fails_on_an_engine_whose_completion_work_never_started(tmp_path: Path) -> None:
    """The v0.1.200 to v0.1.202 shape: the engine boots and migrates, FkTwins' static holder throws "is not on the
    classpath", the log carries rdr229_completion_not_started and /v1/status never names rdr229_completion. Both
    halves of the assert see it; the run exits 1 and does not go on to the jOOQ path. This is the check proven red."""
    proc, calls, started = _run(tmp_path, mode="completion-not-started", only="completion", wait_s=3)
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 1, out
        assert "FAIL svc.log has 1 RDR-229 completion start failure line(s)" in out, out
        assert "FAIL /v1/status has no rdr229_completion field after 3 s" in out, out
        assert "native-smoke (completion only): FAILED" in out and "jOOQ runtime path:" not in out, out
        assert calls[-1] == f"rm -f {_container(calls)}", calls
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def _engine_envs(tmp_path: Path) -> list[dict[str, str | None]]:
    log = tmp_path / "engine.env"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_the_completion_stage_boots_the_cloud_shape_with_no_embedder_provisioned(tmp_path: Path) -> None:
    """nexus-clfse.4 review: the trip-wire job has no bge model and no Voyage key, and an engine with neither exits at
    boot (event=no_embedder_available, Main.java), so the stage hands the engine a dummy key, an EMPTY model directory
    and a proxy on a dead port, in the engine's own environment only."""
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion")
    out = proc.stdout + proc.stderr
    try:
        assert proc.returncode == 0, out
        (env,) = _engine_envs(tmp_path)
        assert env["NX_VOYAGE_API_KEY"] == "dummy-smoke-key", env
        model_dir = Path(env["NX_ONNX_MODEL_DIR"] or "")
        assert model_dir.name == "no-onnx-models" and model_dir.parent.parent == tmp_path / "tmp", env
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+", env["HTTPS_PROXY"] or ""), env
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_the_completion_stage_keeps_a_voyage_key_the_caller_set(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion", env_extra={"NX_VOYAGE_API_KEY": "caller-key"})
    try:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert [e["NX_VOYAGE_API_KEY"] for e in _engine_envs(tmp_path)] == ["caller-key"]
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_full_smoke_boots_the_local_shape_and_leaves_the_embedder_environment_alone(tmp_path: Path) -> None:
    """Only the completion stage is the cloud shape; the whole smoke's first boot is still the local onnx one."""
    proc, calls, started = _run(tmp_path, mode="health")
    try:
        assert proc.returncode == 1 and "FAIL: migration did not apply" in proc.stdout + proc.stderr
        assert _engine_envs(tmp_path) == [{"NX_VOYAGE_API_KEY": None, "NX_ONNX_MODEL_DIR": None, "HTTPS_PROXY": None}]
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_a_completion_wait_that_is_not_a_number_is_refused(tmp_path: Path) -> None:
    proc, calls, started = _run(tmp_path, mode="completion-ok", only="completion", env_extra={"NATIVE_SMOKE_COMPLETION_WAIT_S": "soon"})
    try:
        assert proc.returncode == 2 and "NATIVE_SMOKE_COMPLETION_WAIT_S='soon' is not a whole number" in proc.stdout + proc.stderr
    finally:
        for pid in started:
            kill_if_identity(pid, str(tmp_path / "nexus-service"))


def test_an_unknown_native_smoke_stage_is_refused_before_anything_starts(tmp_path: Path) -> None:
    """A typo in NATIVE_SMOKE_ONLY must not quietly run (or skip) the whole smoke."""
    proc, calls, started = _run(tmp_path, mode="exit", only="completon")
    assert proc.returncode == 2 and "NATIVE_SMOKE_ONLY='completon' is not a stage" in proc.stdout + proc.stderr
    assert calls == [] and started == []
