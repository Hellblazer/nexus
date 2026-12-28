# SPDX-License-Identifier: AGPL-3.0-or-later
"""Crash barriers installed only in the test CLI child. Recovery runs uninstrumented."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


def barrier(marker: Path) -> None:
    pending = marker.with_suffix(".pending")
    pending.write_text(str(os.getpid()), encoding="utf-8")
    pending.replace(marker)
    threading.Event().wait()
    raise AssertionError("fault child resumed")


def crash_at(
    argv: list[str],
    env: dict[str, str],
    marker: Path,
    before_kill: Callable[[], None],
    *,
    timeout: float = 600,
) -> None:
    assert not marker.exists()
    deadline = time.monotonic() + timeout
    log = marker.with_suffix(".log")
    # Like multiprocessing on Windows, bypass the venv redirector so that
    # the process we kill is the interpreter waiting at the barrier.
    if sys.platform == "win32" and argv[0] == sys.executable and sys.prefix != sys.base_prefix:
        env = {**env, "__PYVENV_LAUNCHER__": sys.executable}
        argv = [sys._base_executable, *argv[1:]]
    with (
        log.open("wb") as output,
        subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as proc,
    ):
        try:
            while not marker.exists():
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise AssertionError(
                        f"did not reach {marker.name} barrier: {log.read_text(errors='replace', encoding='utf-8')[-1200:]}"
                    )
                time.sleep(0.05)
            assert int(marker.read_text(encoding="utf-8")) == proc.pid
            before_kill()
            assert proc.poll() is None
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=15)
        assert proc.returncode == (1 if sys.platform == "win32" else -signal.SIGKILL)


def copy_started(config: Path) -> bool:
    """Detect user data, not the catalogs and empty files initdb leaves."""
    for relation in (config / "postgres.next/base").glob("*/*"):
        if not relation.name.isdecimal():
            continue
        try:
            if relation.stat().st_size >= 16 << 20:
                return True
        except FileNotFoundError:
            # pg_upgrade can replace a catalog file between readdir and stat.
            continue
    return False


def _is_pg_upgrade_copy(argv: object) -> bool:
    if not isinstance(argv, (tuple, list)) or "--check" in argv:
        return False
    # The Windows job contains a launcher, then the actual command.
    return any(Path(arg).name in {"pg_upgrade", "pg_upgrade.exe"} for arg in argv)


def _copy_worker(
    launcher: int, exe: Path, processes: list[tuple[int, int]], image: Callable[[int], Path | None],
) -> int:
    matches = [pid for pid, parent in processes if parent == launcher and image(pid) == exe]
    assert len(matches) == 1, f"expected one pg_upgrade child of {launcher}, found {matches}"
    # pg_upgrade.exe may re-exec itself with a restricted token on Windows.
    # Its original process waits for the second one to do the actual copy.
    leader = matches[0]
    children = [pid for pid, parent in processes if parent == leader and image(pid) == exe]
    assert len(children) <= 1, f"ambiguous pg_upgrade workers of {leader}: {children}"
    return children[0] if children else leader


def _windows_copy(marker: Path, *, kill_leader: bool) -> Callable[[subprocess.Popen], bool]:
    """Suspend the real pg_upgrade inside the CLI's kill-on-close job. Windows
    copies with threads, so the process pair is the recorded Python launcher
    and its pg_upgrade child. Killing only the launcher must leave the copy
    alive until we kill the CLI and the kernel closes its job handle.
    """
    import _winapi  # noqa: PLC0415
    import ctypes  # noqa: PLC0415

    from nexus._install import winproc_core  # noqa: PLC0415

    api = winproc_core.ctypes_win_info_api()
    suspend = ctypes.WinDLL("ntdll").NtSuspendProcess
    suspend.argtypes = [ctypes.c_void_p]
    suspend.restype = ctypes.c_long

    def freeze(proc: subprocess.Popen) -> bool:
        exe = next(Path(arg).with_suffix(".exe") for arg in proc.args if Path(arg).stem == "pg_upgrade")
        processes = api.snapshot()
        assert processes is not None
        worker = _copy_worker(
            proc.pid, exe, processes, lambda pid: Path(winproc_core.process_image_path(pid, api)),
        )
        parent = dict(processes)[worker]
        if parent != proc.pid:
            assert winproc_core.parent_pid(parent, api) == proc.pid
            assert Path(winproc_core.process_image_path(parent, api)) == exe
        # Check identity on the same handle used to suspend the child.
        # PROCESS_SUSPEND_RESUME | PROCESS_QUERY_INFORMATION
        handle = _winapi.OpenProcess(0x0800 | 0x0400, False, worker)
        try:
            assert api.parent_pid(handle) == parent and Path(api.image_path(handle) or "") == exe
            status = suspend(handle)
            assert status == 0, f"could not suspend pg_upgrade pid {worker}: {status:#x}"
        finally:
            _winapi.CloseHandle(handle)
        if kill_leader:
            proc.kill()
            assert proc.wait(timeout=15) == 1
        chain = [worker] if parent == proc.pid else [parent, worker]
        marker.with_suffix(".worker").write_text(json.dumps(chain), encoding="ascii")
        return True

    return freeze


def _at_recorded_copy(config: Path, marker: Path, act: Callable[[subprocess.Popen], bool]) -> None:
    """Run *act* on pg_upgrade mid copy, once the job has recorded it, then stop at the barrier when it says it did
    its work. After the record, so the recovery and the test can both name the process group."""
    from nexus.db.pg_upgrade import runner, start_fence  # noqa: PLC0415

    original = runner.spawn_program
    record = start_fence.record_job_process
    copies: dict[int, subprocess.Popen] = {}

    def launch(*args: Any, **kwargs: Any) -> tuple[subprocess.Popen, int | None]:
        proc, job = original(*args, **kwargs)
        if _is_pg_upgrade_copy(proc.args):
            copies[proc.pid] = proc
        return proc, job

    def recorded(root: Path, pid: int, cwd: Path) -> None:
        record(root, pid, cwd)
        if (proc := copies.get(pid)) is None:
            return
        deadline = time.monotonic() + 480
        while proc.poll() is None and time.monotonic() < deadline:
            if copy_started(config) and act(proc):
                barrier(marker)
            time.sleep(0.01)
        raise AssertionError("missed pg_upgrade copy")

    runner.spawn_program = launch
    start_fence.record_job_process = recorded


def _has_worker(leader: int) -> bool:
    from nexus.daemon.service_registry import pid_running  # noqa: PLC0415
    from nexus.util.process_group import group_member_pids  # noqa: PLC0415

    return any(pid != leader and pid_running(pid) for pid in group_member_pids(leader) or ())


def _group_states(pgid: int) -> list[str]:
    """The ``ps`` state of every member of group *pgid* that has not exited."""
    out = subprocess.run(
        ["ps", "-A", "-o", "pgid=", "-o", "stat="], capture_output=True, text=True, check=True, timeout=30,
        encoding="utf-8",
    ).stdout
    rows = (line.split() for line in out.splitlines())
    return [state for group, state, *_ in rows if int(group) == pgid and not state.startswith("Z")]


def _freeze(proc: subprocess.Popen) -> bool:
    """Stop *proc*'s whole group and wait until every member is stopped; ``False`` when it ended first. One SIGSTOP
    can miss a child that is still exec'ing (seen on macOS), so it is sent again until none is left running."""
    from tests._child_process import signal_group  # noqa: PLC0415

    deadline = time.monotonic() + 30
    while proc.poll() is None:
        signal_group(proc, signal.SIGSTOP)
        time.sleep(0.02)
        states = _group_states(proc.pid)
        if states and all(state.startswith("T") for state in states):
            return True
        assert time.monotonic() < deadline, f"the group would not stop: {states}"
    return False


def _interrupt_copy(config: Path, marker: Path) -> None:
    """Kill pg_upgrade's leader mid copy and leave a copy worker behind, frozen: it cannot finish by itself, so it
    is gone afterwards only if the recovery stopped it."""
    from tests._child_process import signal_group  # noqa: PLC0415

    def kill(proc: subprocess.Popen) -> bool:
        if not _freeze(proc):
            return False
        if not _has_worker(proc.pid):
            signal_group(proc, signal.SIGCONT)  # between workers: look again
            return False
        proc.kill()
        assert proc.wait(timeout=15) == -signal.SIGKILL
        return True

    _at_recorded_copy(config, marker, kill)


def _hold_copy(config: Path, marker: Path) -> None:
    """Freeze pg_upgrade and its copy workers mid copy: the job is then killed while its pg_upgrade is still
    running. Frozen, so that it cannot finish or die on the closed output pipe before the recovery looks for it."""
    _at_recorded_copy(config, marker, _freeze)


def at_boundary(point: str, phase: str, renames: tuple[str, ...]) -> bool:
    """Whether the state write about to happen is the one the *point* barrier stops before."""
    match point:
        case "between":
            return phase == "swapping" and renames == ("retire_data", "promote_data")
        case "reverse":
            # The rollback has moved the 19 tree and data out and has not put the 17 data back.
            return phase == "rolling_back" and renames[-1:] == ("undo_retire_data",)
        case _:
            return phase == {"last": "swapped", "swapped": "admitted", "admitted": "retained"}.get(point)


def observe_live(engine: Any, point: str, marker: Path) -> Callable[..., Any]:
    """Observe the groups actually sent to the live engine after loading persisted state."""
    live = engine.smoke_live

    def observe(major: int, **kwargs: Any) -> Any:
        if major != 19:
            return live(major, **kwargs)
        if point == "omitted":
            barrier(marker)
        check = engine.check_engine
        groups: list[list[str]] = []

        def capture(*args: Any, **options: Any) -> Any:
            groups.append(sorted(options["sql_groups"]))
            return check(*args, **options)

        engine.check_engine = capture
        try:
            result = live(major, **kwargs)
        finally:
            engine.check_engine = check
        provided, = groups
        marker.write_text(json.dumps({"provided": provided, "omitted": list(result.omitted)}), encoding="utf-8")
        return result

    return observe


def main() -> None:
    point, marker_path = sys.argv[1:]
    marker = Path(marker_path)
    config = Path(os.environ["NEXUS_CONFIG_DIR"])
    if point in {"private", "omitted", "resume"}:
        from nexus.db.pg_upgrade import engine_smoke  # noqa: PLC0415

        if point == "private":
            # PrivateServer has started but Java has not been spawned.
            def interrupt(*args: Any, **kwargs: Any) -> Any:
                barrier(marker)

            engine_smoke.verified_sql_groups = interrupt
        else:
            engine_smoke.smoke_live = observe_live(engine_smoke, point, marker)
    elif sys.platform == "win32" and point in {"copy", "copy_alive"}:
        _at_recorded_copy(config, marker, _windows_copy(marker, kill_leader=point == "copy"))
    elif point == "copy":
        _interrupt_copy(config, marker)
    elif point == "copy_alive":
        _hold_copy(config, marker)
    else:
        from nexus.db.pg_upgrade import state  # noqa: PLC0415

        write = state._write

        def checkpoint(root: Path, record: Any) -> Any:
            # record_rename writes the intent before moving the directory.
            if root == config and at_boundary(point, record.phase.value, record.renames):
                barrier(marker)
            return write(root, record)

        state._write = checkpoint

    from nexus.cli import main as cli  # noqa: PLC0415

    command = ["--rollback", "--discard-writes-since-upgrade"] if point == "reverse" else ["--apply"]
    cli(args=["daemon", "service", "pg-upgrade", *command], prog_name="nx")


if __name__ == "__main__":
    main()
