"""Ctrl-C through ``_bounded`` and its INT trap, in the four native smoke scripts.

Each script carries the same ``_bounded`` functions and a top-level INT trap that stops the script. These
tests run that text exactly as the script has it, under a bash caller as mac-signed-binary-gate.sh runs
native-smoke.sh, with a 60 s bounded command. A run that ends inside ``proc.wait(timeout=20)`` was stopped
by the signal.

Where the signal lands, and which test covers it:

* ``group`` once the command prints ``ready``: the whole process group, as a terminal's Ctrl-C sends it. The
  shell, the timeout and the command all get it.
* ``lone`` once the command prints ``ready``: the script's shell and its bash caller, not the command or its
  timeout. Bash is then blocked on its child, the state in which the old foreground ``_bounded`` held the trap
  until the command ended (measured on macOS: 2 of 40 runs with 0 to 3 ms of jitter after a ready line; a 60 s
  sleep ran its 60 s). This is that deferral, reproduced from outside. It is not the fork gap itself, which no
  outside signal can be timed into.
* The gaps inside ``_bounded`` are driven from the inside. A ``perl`` first on PATH that prints ``starting``
  and swallows SIGINT until it has seen as many as the test says stands for the child before perl has reset
  its ignored SIGINT (``slowperl``); the signal goes out on that line, as ``group`` or ``lone``. A bash DEBUG
  trap that signals the script just before ``_BOUNDED_PID=$!`` runs stands for the signal after the fork and
  before the pid is stored.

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
import time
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
ON_CI = bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))

# Off CI a box without perl skips; on CI the tests run and fail, so a runner that lost perl is not a pass.
pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or (shutil.which("perl") is None and not ON_CI),
    reason="the smoke scripts are bash and _bounded restores its signals with perl",
)

# uutils timeout: forward the signal to the command, wait for it, exit 2 on SIGINT (GNU re-raises it) and
# 143 on SIGTERM. Real uutils coreutils timeout 0.10.0 was checked on chas: a TERM sent to timeout is forwarded
# and the command ends, rc 143 with the child gone, both without and with --foreground, the latter with an
# INT-ignoring ``sh -c`` child. It does not pass KILL on, as no process can.
_UUTILS_SHIM = """#!{python}
import os, signal, subprocess, sys

child = None
early = None


def stop(signum, *_):
    global early
    if child is None:  # the command is being forked: stop it once it is known
        early = signum
        return
    child.send_signal(signum)
    os.waitpid(child.pid, 0)  # not child.wait(): the interrupted wait holds its lock
    os._exit(2 if signum == signal.SIGINT else 143)


signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)
args = sys.argv[1:]
if args[0] == "--foreground":
    args = args[1:]
child = subprocess.Popen(args[1:])
if early:
    stop(early)
sys.exit(child.wait())
"""

# A perl that is still in the stretch where the real one has SIGINT ignored: it says so, takes SIGINT
# $SLOW_PERL_INTS times without acting on it, then becomes the real perl (which resets SIGINT and execs).
_SLOW_PERL = """#!{python}
import os, signal, sys

signal.signal(signal.SIGINT, lambda *_: None)  # a signal ignored at entry is discarded, never pending
signal.pthread_sigmask(signal.SIG_BLOCK, {{signal.SIGINT}})
sys.stdout.write("starting\\n")
sys.stdout.flush()
for _ in range(int(os.environ["SLOW_PERL_INTS"])):
    signal.sigwait({{signal.SIGINT}})
signal.pthread_sigmask(signal.SIG_UNBLOCK, {{signal.SIGINT}})
os.execv(os.environ["REAL_PERL"], [os.environ["REAL_PERL"], *sys.argv[1:]])
"""


def _bounded_fn(script: str) -> str:
    # The functions and the top-level INT trap that follows them.
    m = re.search(r"^(?:_bounded_tree|_bounded_stop|_bounded)\(\) \{\n.*?^trap [^\n]* INT\n", (SERVICE / script).read_text(), re.MULTILINE | re.DOTALL)
    assert m, f"{script} defines no _bounded followed by its INT trap"
    return m.group(0)


def _distinct_shells() -> list[str]:
    """The shell on PATH, and on a Mac /bin/bash (3.2), which cannot reset a signal ignored on entry.
    One entry per real file: on a merged-/usr Linux the two names are one shell."""
    seen: dict[str, str] = {}
    for b in (shutil.which("bash"), "/bin/bash"):
        if b and os.access(b, os.X_OK):
            seen.setdefault(os.path.realpath(b), b)
    return sorted(seen.values())


BASHES = _distinct_shells()


def _farm(tmp_path: Path, tools: list[str]) -> dict[str, str]:
    """An env whose PATH holds links to exactly *tools* (and cat and true, which the return-status test runs)."""
    bin_dir = tmp_path / "farm"
    bin_dir.mkdir()
    for tool in [*tools, "cat", "true"]:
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


def _with_slow_perl(env: dict[str, str], tmp_path: Path, ints: int) -> dict[str, str]:
    real = shutil.which("perl", path=env["PATH"])
    assert real, "no perl to hand over to"
    slow = tmp_path / "slowperl"
    slow.mkdir()
    shim = slow / "perl"
    shim.write_text(_SLOW_PERL.format(python=sys.executable))
    shim.chmod(0o755)
    return {**env, "PATH": f"{slow}{os.pathsep}{env['PATH']}", "REAL_PERL": real, "SLOW_PERL_INTS": str(ints)}


def _holders(token: str) -> list[int]:
    """Pids whose command line names *token* (a path only this test uses). A read of ps, not a kill."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
    return [int(line.split(None, 1)[0]) for line in out.splitlines() if token in line and int(line.split(None, 1)[0]) != os.getpid()]


def _no_holders(token: str, within: float = 5.0) -> list[int]:
    """The pids still naming *token*; the poll covers a process that is exiting, not one that was left running."""
    deadline = time.monotonic() + within
    found = _holders(token)
    while found and time.monotonic() < deadline:
        time.sleep(0.05)
        found = _holders(token)
    return found


def _start(bash: str, inner: str, env: dict[str, str], marker: str) -> tuple[subprocess.Popen, list[str], threading.Event, threading.Thread]:
    """Start *inner* under a bash caller in its own group; the event is set on the first output line that starts with *marker*."""
    with terminal_signals_default():
        proc = popen_in_group([bash, "-c", '"$0" -c "$1"\necho caller-continues', bash, inner], stdout=subprocess.PIPE, text=True, env=env)
    lines: list[str] = []
    seen = threading.Event()

    def read_stdout() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            if line.startswith(marker):
                seen.set()
        seen.set()  # EOF: wake the waiter at once if the script died before printing it

    reader = threading.Thread(target=read_stdout, daemon=True)
    reader.start()
    return proc, lines, seen, reader


def _field(lines: list[str], prefix: str, sep: str) -> int:
    return int(next(line for line in lines if line.startswith(prefix)).split(sep)[1])


def _finish(proc: subprocess.Popen, lines: list[str], reader: threading.Thread, sleeper: Path) -> None:
    # The bounded sleep is 60 s, so a run that ends inside this wait was stopped by the signal.
    proc.wait(timeout=20)
    reader.join(timeout=20)
    stdout = "".join(lines)
    assert "after" not in stdout, "Ctrl-C did not stop the bounded command"
    assert "cleaned" in stdout, "the EXIT cleanup did not run"
    assert "caller-continues" not in stdout and proc.returncode == -signal.SIGINT, (proc.returncode, stdout)
    assert _no_holders(str(sleeper)) == [], "the bounded command outlived the script"


def _cleanup(proc: subprocess.Popen, sleeper: Path) -> None:
    if proc.poll() is None:
        kill_group(proc)
        proc.wait()
    for pid in _holders(str(sleeper)):
        kill_if_identity(pid, str(sleeper))
    if proc.stdout is not None:
        proc.stdout.close()


# The bounded command. A script, not a link to sleep(1): a multicall coreutils (uutils on Ubuntu) refuses to run
# under a name that is not one of its utilities, so a link made the "command" exit at once and the test pass
# without testing anything. The script's command line names a path only this test has. It says it is running,
# with its pid and whether INT and TERM reach it, then sleeps; it keeps whatever disposition it inherited.
_SLEEPER = """#!{perl}
$| = 1;
sub state {{ return (($SIG{{$_[0]}} // "") eq "IGNORE") ? "ignored" : "default"; }}
printf "ready %d int=%s term=%s\\n", $$, state("INT"), state("TERM");
sleep $ARGV[0];
"""


def _sleeper(tmp_path: Path) -> Path:
    script = tmp_path / "bounded-sleep"
    perl = shutil.which("perl")
    assert perl, "no perl for the bounded command"
    script.write_text(_SLEEPER.format(perl=perl))
    script.chmod(0o755)
    return script


def _assert_running(lines: list[str], *, deaf: bool) -> None:
    """The bounded command was alive, and as deaf as the test says, when the signal went out. Without this a
    command that died at once would let every assertion after the signal pass."""
    ready = next(line for line in lines if line.startswith("ready ")).split()
    pid = int(ready[1])
    assert pid_alive(pid), f"the bounded command (pid {pid}) was not running when the signal went out: {lines!r}"
    expected = ["int=ignored", "term=ignored"] if deaf else ["int=default", "term=default"]
    assert ready[2:] == expected, f"the bounded command sees its signals as {ready[2:]}, not {expected}"


def _run_ctrl_c(
    fn: str, env: dict[str, str], delivery: str, bash: str, tmp_path: Path, *, on: str = "ready", deaf: bool = False, old_call: bool = False
) -> None:
    # SIGINT at its default in the child: a run started with & from a script inherits it ignored.
    # The script runs under a bash caller: it must die by SIGINT, not exit 130, or the caller carries on.
    # The signal goes out on the line *on* (``ready <pid> ...`` from the bounded command, or ``starting`` from
    # the slow perl), not after a guessed delay.
    # deaf: the command ignores INT and TERM, so only KILL stops it. old_call: the call counts as 1000 s old
    # (a DEBUG trap sets SECONDS once the pid is stored), so the trap sends one INT, as it does for a call
    # that has been running for a while.
    sleeper = _sleeper(tmp_path)
    ignore = 'trap "" INT TERM; ' if deaf else ""
    age = "set -T\ntrap 'case \"$BASH_COMMAND\" in _BOUNDED_PID=*) trap - DEBUG; SECONDS=1000;; esac' DEBUG\n" if old_call else ""
    inner = fn + f"trap 'echo cleaned' EXIT\necho script=$$\n{age}_bounded 60 sh -c '{ignore}exec {sleeper} 60'\necho after"
    proc, lines, seen, reader = _start(bash, inner, env, on)
    try:
        assert seen.wait(timeout=30) and any(line.startswith(on) for line in lines), f"the script never printed {on}: {lines!r}"
        script_pid = _field(lines, "script=", "=")
        if on == "ready":
            _assert_running(lines, deaf=deaf)
        assert proc.poll() is None, f"the script ended before the signal: {lines!r}"
        if delivery == "group":
            signal_group(proc, signal.SIGINT)
        else:  # the shells, and not the command or its timeout
            os.kill(proc.pid, signal.SIGINT)
            os.kill(script_pid, signal.SIGINT)
        _finish(proc, lines, reader, sleeper)
    finally:
        _cleanup(proc, sleeper)


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("flavour", ["path", "uutils", "bare", "noperl"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_terminal_ctrl_c_stops_the_script_and_its_bounded_command(script: str, flavour: str, bash: str, tmp_path: Path) -> None:
    _run_ctrl_c(_bounded_fn(script), _env(flavour, tmp_path), "group", bash, tmp_path)


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("flavour", ["path", "uutils", "bare"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_sigint_that_reaches_only_the_shells_stops_the_script_and_its_bounded_command(script: str, flavour: str, bash: str, tmp_path: Path) -> None:
    _run_ctrl_c(_bounded_fn(script), _env(flavour, tmp_path), "lone", bash, tmp_path)


@pytest.mark.parametrize("delivery, ints", [("group", 2), ("lone", 1)])
@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("flavour", ["path", "uutils", "bare"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_sigint_while_perl_still_ignores_it_stops_the_script_and_its_bounded_command(
    script: str, flavour: str, bash: str, delivery: str, ints: int, tmp_path: Path
) -> None:
    """The child is perl, which has SIGINT ignored until it has reset it. The trap's first INT is lost there; the
    stand-in perl takes it (a ``group`` signal is one INT, the trap's the next, so it waits for two) and only then
    becomes the real one. A trap that sends one INT and waits never frees the script."""
    env = _with_slow_perl(_env(flavour, tmp_path), tmp_path, ints)
    _run_ctrl_c(_bounded_fn(script), env, delivery, bash, tmp_path, on="starting")


def _deaf_cases() -> list:
    """Every script once, young and with the PATH timeout; the full flavour, age and delivery cross on one script
    (the four copies are one text). Each case takes about 4 s: 2 s of INT, 2 s of TERM, then KILL."""
    cases = [(script, "path", "young", delivery) for script in SCRIPTS for delivery in ("group", "lone")]
    cases += [
        ("native-smoke.sh", flavour, age, delivery)
        for flavour in ("path", "uutils", "bare")
        for age in ("young", "old")
        for delivery in ("group", "lone")
        if (flavour, age) != ("path", "young")
    ]
    return [pytest.param(*c, id="-".join(c)) for c in cases]


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("script, flavour, age, delivery", _deaf_cases())
def test_a_command_that_ignores_int_and_term_is_killed_and_not_left_running(
    script: str, flavour: str, age: str, delivery: str, bash: str, tmp_path: Path
) -> None:
    """KILL goes to the child and every process under it. KILL to timeout alone would leave the command running:
    timeout does not pass it on. Known limit, kept on purpose: the tree is read when KILL is due, so a
    wrapper that dies at TERM and leaves a descendant behind is not in it. Reading the tree before TERM
    would close that, at the cost of a KILL sent 2 s later to pids that may by then be reused."""
    _run_ctrl_c(_bounded_fn(script), _env(flavour, tmp_path), delivery, bash, tmp_path, deaf=True, old_call=age == "old")


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_sigint_between_the_fork_and_the_stored_pid_stops_the_bounded_command(script: str, bash: str, tmp_path: Path) -> None:
    """A DEBUG trap sends the script SIGINT just before ``_BOUNDED_PID=$!`` runs: the command is forked and the
    trap has no pid for it. The script must still stop the command before it dies."""
    sleeper = _sleeper(tmp_path)
    debug = "trap 'case \"$BASH_COMMAND\" in _BOUNDED_PID=*) trap - DEBUG; kill -INT $$;; esac' DEBUG\n"
    inner = _bounded_fn(script) + f"set -T\ntrap 'echo cleaned' EXIT\n{debug}_bounded 60 {sleeper} 60\necho after"
    out_file = tmp_path / "stdout"  # a file, not a pipe: a command left running would hold a pipe open
    with terminal_signals_default(), out_file.open("w") as sink:
        proc = popen_in_group([bash, "-c", inner], stdout=sink, text=True)
    try:
        proc.wait(timeout=20)
        stdout = out_file.read_text()
        assert "after" not in stdout and "cleaned" in stdout and proc.returncode == -signal.SIGINT, (proc.returncode, stdout)
        assert _no_holders(str(sleeper)) == [], "the bounded command outlived the script"
    finally:
        _cleanup(proc, sleeper)


@pytest.mark.skipif(not ON_CI, reason="off CI a missing perl skips the file")
def test_ci_has_perl() -> None:
    assert shutil.which("perl"), "_bounded needs perl; a runner without it would run these tests against the foreground fallback"


@pytest.mark.parametrize("bash", BASHES)
@pytest.mark.parametrize("flavour", ["path", "bare", "noperl"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_bounded_returns_what_its_command_returns(script: str, flavour: str, bash: str, tmp_path: Path) -> None:
    fn = _bounded_fn(script)
    body = (
        "_bounded 5 sh -c 'exit 7'; echo exit=$?\n"
        "_bounded 5 true; echo ok=$?\n"
        "_bounded 5 no-such-command-xyz >/dev/null 2>&1; echo missing=$?\n"
        "echo piped | _bounded 5 cat; echo stdin=$?\n"
        "echo captured=$(_bounded 5 sh -c 'echo inside; exit 3') rc=$?\n"
    )
    env = _env(flavour, tmp_path)
    out = subprocess.run([bash, "-c", fn + body], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env)
    assert out.stdout.split() == ["exit=7", "ok=0", "missing=127", "piped", "stdin=0", "captured=inside", "rc=3"], out
    if flavour != "bare" and (shutil.which("timeout", path=env["PATH"]) or shutil.which("gtimeout", path=env["PATH"])):
        out = subprocess.run([bash, "-c", fn + "_bounded 1 sleep 30; echo expired=$?"], capture_output=True, text=True, timeout=30, env=env)
        assert out.stdout.strip() == "expired=124", out
