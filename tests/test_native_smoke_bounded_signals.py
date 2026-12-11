"""Ctrl-C through ``_bounded`` and its INT trap, in the four native smoke scripts.

Each script carries the same ``_bounded`` function and a top-level INT trap that stops it. These
tests run the function text exactly as the script has it, under a bash caller as
mac-signed-binary-gate.sh runs native-smoke.sh, with a 60 s bounded command and a ready line the
test waits for. A run that ends inside ``proc.wait(timeout=20)`` was stopped by the signal.

Two ways a SIGINT arrives:

* ``group``: to the whole process group, as a terminal's Ctrl-C sends it. The shell, the timeout
  and the command all get it.
* ``lone``: to the script's shell and its bash caller, not to the bounded command or its timeout.
  That is the state of a Ctrl-C that lands after the INT trap is set and before the command has
  forked: the command does not exist to receive it. It is also the state of a signal a supervisor
  sends to the shell alone. Bash holds a trap until a foreground command
  returns, so the old foreground ``_bounded`` ran its command to the end (measured on macOS: 2 of
  40 runs with 0 to 3 ms of jitter after a ready line; a 60 s sleep ran its 60 s).

The timeout flavours: ``path`` is whatever the machine has (GNU timeout, or none on a vanilla Mac);
``uutils`` is a stand-in for uutils timeout (Ubuntu's default, chas), which forwards the signal and
exits 2 where GNU re-raises it; ``bare`` has neither timeout nor gtimeout; ``noperl`` has no perl,
so the command runs in the foreground as before (only a group signal stops that one).
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests._child_process import (
    kill_group,
    kill_if_identity,
    pid_alive,
    popen_in_group,
    signal_group,
    terminal_signals_default,
)

SERVICE = Path(__file__).resolve().parent.parent / "service"
SCRIPTS = ["native-smoke.sh", "native-boot-shapes-smoke.sh", "linux-native-verify.sh", "trace-native.sh"]

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("perl") is None,
    reason="the smoke scripts are bash and _bounded restores its signals with perl",
)

# uutils timeout: forward SIGINT to the command, wait for it, exit 2 (GNU re-raises the signal).
_UUTILS_SHIM = """#!{python}
import os, signal, subprocess, sys

child = None


def on_int(*_):
    if child is not None:
        child.send_signal(signal.SIGINT)
        os.waitpid(child.pid, 0)  # not child.wait(): the interrupted wait holds its lock
    os._exit(2)


signal.signal(signal.SIGINT, on_int)
args = sys.argv[1:]
if args[0] == "--foreground":
    args = args[1:]
child = subprocess.Popen(args[1:])
sys.exit(child.wait())
"""


# The shell on PATH, and on a Mac /bin/bash (3.2), which cannot reset a signal ignored on entry.
BASHES = sorted({b for b in (shutil.which("bash"), "/bin/bash") if b and os.access(b, os.X_OK)})


def _bounded_fn(script: str) -> str:
    # The function and the top-level INT trap that follows it.
    m = re.search(r"^_bounded\(\) \{\n.*?^\}\ntrap [^\n]* INT\n", (SERVICE / script).read_text(), re.MULTILINE | re.DOTALL)
    assert m, f"{script} defines no _bounded followed by its INT trap"
    return m.group(0)


def _farm(tmp_path: Path, tools: list[str]) -> dict[str, str]:
    """An env whose PATH holds links to exactly *tools*."""
    bin_dir = tmp_path / "farm"
    bin_dir.mkdir()
    for tool in tools:
        found = shutil.which(tool)
        assert found, f"{tool} is not installed"
        (bin_dir / tool).symlink_to(found)
    return {**os.environ, "PATH": str(bin_dir)}


def _env(flavour: str, tmp_path: Path) -> dict[str, str]:
    if flavour == "path":
        return os.environ.copy()
    if flavour == "uutils":
        shim = tmp_path / "timeout"
        shim.write_text(_UUTILS_SHIM.format(python=sys.executable))
        shim.chmod(0o755)
        return {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    if flavour == "bare":
        return _farm(tmp_path, ["sh", "sleep", "perl"])
    if flavour == "noperl":
        timeout = "timeout" if shutil.which("timeout") else "gtimeout"
        if shutil.which(timeout) is None:
            pytest.skip("no GNU timeout: the no-perl run would be the bare one")
        return _farm(tmp_path, ["sh", "sleep", timeout])
    raise AssertionError(flavour)


def _run_ctrl_c(fn: str, env: dict[str, str], delivery: str, bash: str, tmp_path: Path) -> None:
    # SIGINT at its default in the child: a run started with & from a script inherits it ignored.
    # The script runs under a bash caller: it must die by SIGINT, not exit 130, or the caller carries on.
    # The bounded command prints ``ready <pid>`` once it runs (its pid is the sleep's, by exec), and the
    # signal goes out on that line, not after a guessed delay.
    # The sleep is reached through a link under tmp_path, so its command line names a path only this test has.
    sleeper = tmp_path / "bounded-sleep"
    sleeper.symlink_to(shutil.which("sleep") or "sleep")
    inner = fn + f"trap 'echo cleaned' EXIT\necho script=$$\n_bounded 60 sh -c 'echo ready $$; exec {sleeper} 60'\necho after"
    with terminal_signals_default():
        proc = popen_in_group([bash, "-c", '"$0" -c "$1"\necho caller-continues', bash, inner], stdout=subprocess.PIPE, text=True, env=env)
    lines: list[str] = []
    ready = threading.Event()

    def read_stdout() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            if line.startswith("ready "):
                ready.set()
        ready.set()  # EOF: wake the waiter at once if the script died before printing ready

    reader = threading.Thread(target=read_stdout, daemon=True)
    reader.start()
    sleep_pid = 0
    try:
        assert ready.wait(timeout=30) and any(line.startswith("ready ") for line in lines), f"the script never printed ready: {lines!r}"
        script_pid = int(next(line for line in lines if line.startswith("script=")).split("=")[1])
        sleep_pid = int(next(line for line in lines if line.startswith("ready ")).split()[1])
        if delivery == "group":
            signal_group(proc, signal.SIGINT)
        else:  # the shells, as a terminal reaches them in the gap, and not the command or its timeout
            os.kill(proc.pid, signal.SIGINT)
            os.kill(script_pid, signal.SIGINT)
        # The bounded sleep is 60 s, so a run that ends inside this wait was stopped by the signal.
        proc.wait(timeout=20)
        reader.join(timeout=20)
        stdout = "".join(lines)
        assert "after" not in stdout, "Ctrl-C did not stop the bounded command"
        assert "cleaned" in stdout, "the EXIT cleanup did not run"
        assert "caller-continues" not in stdout and proc.returncode == -signal.SIGINT, (proc.returncode, stdout)
        assert not pid_alive(sleep_pid), f"the bounded command (pid {sleep_pid}) outlived the script"
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()
        if sleep_pid:
            kill_if_identity(sleep_pid, str(sleeper))
        if proc.stdout is not None:
            proc.stdout.close()


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("flavour", ["path", "uutils", "bare", "noperl"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_terminal_ctrl_c_stops_the_script_and_its_bounded_command(script: str, flavour: str, bash: str, tmp_path: Path) -> None:
    _run_ctrl_c(_bounded_fn(script), _env(flavour, tmp_path), "group", bash, tmp_path)


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("flavour", ["path", "uutils", "bare"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_sigint_that_reaches_only_the_shell_stops_the_script_and_its_bounded_command(script: str, flavour: str, bash: str, tmp_path: Path) -> None:
    _run_ctrl_c(_bounded_fn(script), _env(flavour, tmp_path), "lone", bash, tmp_path)


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("script", SCRIPTS)
def test_bounded_returns_what_its_command_returns(script: str, bash: str) -> None:
    fn = _bounded_fn(script)
    body = (
        "_bounded 5 sh -c 'exit 7'; echo exit=$?\n"
        "_bounded 5 true; echo ok=$?\n"
        "_bounded 5 no-such-command-xyz >/dev/null 2>&1; echo missing=$?\n"
        "echo piped | _bounded 5 cat; echo stdin=$?\n"
        "echo captured=$(_bounded 5 sh -c 'echo inside; exit 3') rc=$?\n"
    )
    out = subprocess.run([bash, "-c", fn + body], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert out.stdout.split() == ["exit=7", "ok=0", "missing=127", "piped", "stdin=0", "captured=inside", "rc=3"], out
    if shutil.which("timeout") or shutil.which("gtimeout"):
        out = subprocess.run([bash, "-c", fn + "_bounded 1 sleep 30; echo expired=$?"], capture_output=True, text=True, timeout=30)
        assert out.stdout.strip() == "expired=124", out
