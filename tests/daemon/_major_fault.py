# SPDX-License-Identifier: AGPL-3.0-or-later
"""Crash barriers installed only in the test CLI child. Recovery runs uninstrumented."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


def barrier(marker: Path) -> None:
    pending = marker.with_suffix(".pending")
    pending.write_text(str(os.getpid()), encoding="utf-8")
    pending.replace(marker)
    signal.pause()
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
        assert proc.returncode == -signal.SIGKILL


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
    return isinstance(argv, (tuple, list)) and Path(argv[0]).name == "pg_upgrade" and "--check" not in argv


def _at_recorded_copy(config: Path, marker: Path, act: Callable[[subprocess.Popen], bool]) -> None:
    """Run *act* on pg_upgrade mid copy, once the job has recorded it, then stop at the barrier when it says it did
    its work. After the record, so the recovery and the test can both name the process group."""
    from nexus.db.pg_upgrade import start_fence  # noqa: PLC0415

    original = subprocess.Popen
    record = start_fence.record_job_process
    copies: dict[int, subprocess.Popen] = {}

    def launch(*args: Any, **kwargs: Any) -> subprocess.Popen:
        proc = original(*args, **kwargs)
        if _is_pg_upgrade_copy(proc.args):
            copies[proc.pid] = proc
        return proc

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

    subprocess.Popen = launch  # type: ignore[misc,assignment]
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
