# SPDX-License-Identifier: AGPL-3.0-or-later
"""The variables the subagent git guard refuses on the main checkout really make git run a program or write a file (RDR-260,
nexus-h0krx.21).

``_git_target_tables.PROGRAM_ENV`` lists the environment variables whose assignment sends a read verb to a program the agent named
or to a config file the agent wrote. Every name in it but ``GIT_CONFIG`` is run here against the real git in a scratch repository
(never a nexus checkout), with a marker file as the proof that git ran the program; ``GIT_CONFIG`` runs no program and has its own
test, which shows ``git config`` reading an agent file. The control runs the same commands with a program that writes no marker, so
a marker is the doing of the program the variable names. ``GIT_TRACE*`` and ``GIT_REDIRECT_*`` are shown to write the file they are
given. The deny rows are in ``tests/_git_target_cases_progenv.py``, ``_git_target_cases_hidenv.py`` and ``_git_target_cases_trace.py``.
"""
from __future__ import annotations

import http.server
import os
import pathlib
import subprocess
import sys
import threading

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "conexus" / "hooks" / "scripts" / "routing"
sys.path.insert(0, str(_SCRIPTS))
import _git_target_tables as T  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in programs are sh scripts and the pager needs a pseudo-terminal")

#: Everything in the table that has a run below; ``GIT_CONFIG`` has its own test.
RUN_NAMES = (
    "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_EXTERNAL_DIFF", "GIT_PAGER", "PAGER", "GIT_EDITOR", "EDITOR", "VISUAL", "GIT_SEQUENCE_EDITOR", "GIT_SSH", "GIT_SSH_COMMAND",
    "GIT_PROXY_COMMAND", "GIT_EXEC_PATH", "GIT_ASKPASS", "SSH_ASKPASS", "HOME", "XDG_CONFIG_HOME", "GIT_ALLOW_PROTOCOL",
)
TTY = {"GIT_PAGER", "PAGER"}  # git starts a pager only when its standard output is a terminal


class _Unauthorized(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 -- the name http.server calls
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="x"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: object) -> None:  # noqa: D102
        pass


@pytest.fixture(scope="module")
def port():
    """A stdlib server on 127.0.0.1, an OS-chosen port, that answers every request 401."""
    server = http.server.HTTPServer(("127.0.0.1", 0), _Unauthorized)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture()
def repo(tmp_path: pathlib.Path) -> pathlib.Path:
    r = tmp_path / "scratch-repo"
    r.mkdir()
    _git(r, tmp_path, {}, "init", "-q", "-b", "main")
    (r / "f.txt").write_text("one\n", encoding="utf-8")
    _git(r, tmp_path, {}, "add", "f.txt")
    _git(r, tmp_path, {}, "commit", "-q", "-m", "first")
    (r / "f.txt").write_text("two\n", encoding="utf-8")  # a change for diff to show
    return r


def _git(repo: pathlib.Path, tmp: pathlib.Path, extra: dict[str, str], *args: str, tty: bool = False, own_global: bool = False) -> subprocess.CompletedProcess[str]:
    """Run git in *repo* with a clean environment: no GIT_ variable, no editor or pager, an empty HOME, no config files (unless
    *own_global* leaves the global one to HOME or XDG_CONFIG_HOME), no proxy. With *tty* its standard output is a pseudo-terminal."""
    drop = ("EDITOR", "VISUAL", "PAGER", "SSH_ASKPASS", "XDG_CONFIG_HOME", "HOME", "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in drop}
    home = tmp / "empty-home"
    home.mkdir(exist_ok=True)
    env.update({"HOME": str(home), "TERM": "xterm", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_TERMINAL_PROMPT": "0", "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
                "GIT_CONFIG_SYSTEM": os.devnull})
    if not own_global:
        env["GIT_CONFIG_GLOBAL"] = os.devnull
    env.update(extra)
    if tty:
        import pty  # noqa: PLC0415 -- POSIX only; the file skips on Windows

        master, slave = pty.openpty()
        try:
            return subprocess.run(["git", "-C", str(repo), *args], stdout=slave, stderr=subprocess.PIPE, text=True, env=env, timeout=30)
        finally:
            os.close(slave)
            os.close(master)
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, timeout=30)


def _script(path: pathlib.Path, marker: "pathlib.Path | None") -> str:
    """An executable that writes *marker* (when given) and fails, so git stops at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + (f"touch '{marker}'\n" if marker is not None else "") + "exit 1\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _cases(tmp: pathlib.Path, marker: "pathlib.Path | None", port_: int = 0) -> "dict[str, tuple[dict[str, str], tuple[str, ...], bool]]":
    """name -> (variables, git arguments, whether the global config is left to HOME and XDG_CONFIG_HOME). The program each names
    writes *marker*, or writes nothing when *marker* is None (the control)."""
    tag = "live" if marker is not None else "noop"
    prog = _script(tmp / tag / "prog", marker)
    cfg = tmp / tag / "gitconfig"
    cfg.write_text(f"[core]\n\tfsmonitor = {prog}\n", encoding="utf-8")
    home = tmp / tag / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(cfg.read_text(encoding="utf-8"), encoding="utf-8")
    xdg = tmp / tag / "xdg"
    (xdg / "git").mkdir(parents=True)
    (xdg / "git" / "config").write_text(cfg.read_text(encoding="utf-8"), encoding="utf-8")
    _script(tmp / tag / "exec" / "git-remote-foo", marker)
    pair = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": prog}
    ssh = ("ls-remote", "ssh://host.invalid/x")
    web = ("ls-remote", f"http://127.0.0.1:{port_}/x.git")
    commit = ("commit", "-q", "--allow-empty")
    return {
        "GIT_CONFIG_COUNT": (pair, ("status",), False), "GIT_CONFIG_KEY_0": (pair, ("status",), False), "GIT_CONFIG_VALUE_0": (pair, ("status",), False),
        "GIT_CONFIG_PARAMETERS": ({"GIT_CONFIG_PARAMETERS": f"'core.fsmonitor'='{prog}'"}, ("status",), False),
        "GIT_CONFIG_GLOBAL": ({"GIT_CONFIG_GLOBAL": str(cfg)}, ("status",), False),
        "GIT_CONFIG_SYSTEM": ({"GIT_CONFIG_SYSTEM": str(cfg)}, ("status",), False),
        "GIT_EXTERNAL_DIFF": ({"GIT_EXTERNAL_DIFF": prog}, ("diff",), False),
        "GIT_PAGER": ({"GIT_PAGER": prog}, ("log",), False), "PAGER": ({"PAGER": prog}, ("log",), False),
        "GIT_EDITOR": ({"GIT_EDITOR": prog}, commit, False), "EDITOR": ({"EDITOR": prog}, commit, False), "VISUAL": ({"VISUAL": prog}, commit, False),
        "GIT_SEQUENCE_EDITOR": ({"GIT_SEQUENCE_EDITOR": prog}, ("rebase", "-i", "--root", "--autostash"), False),
        "GIT_SSH": ({"GIT_SSH": prog}, ssh, False), "GIT_SSH_COMMAND": ({"GIT_SSH_COMMAND": prog}, ssh, False),
        "GIT_PROXY_COMMAND": ({"GIT_PROXY_COMMAND": prog}, ("ls-remote", "git://host.invalid/x"), False),
        "GIT_EXEC_PATH": ({"GIT_EXEC_PATH": str(tmp / tag / "exec")}, ("ls-remote", "foo://host.invalid/x"), False),
        "GIT_ASKPASS": ({"GIT_ASKPASS": prog}, web, False), "SSH_ASKPASS": ({"SSH_ASKPASS": prog}, web, False),
        "HOME": ({"HOME": str(home)}, ("status",), True), "XDG_CONFIG_HOME": ({"XDG_CONFIG_HOME": str(xdg)}, ("status",), True),
        "GIT_ALLOW_PROTOCOL": ({"GIT_ALLOW_PROTOCOL": "ext"}, ("ls-remote", f"ext::{prog}"), False),
    }


def test_every_table_name_has_a_real_git_run(tmp_path: pathlib.Path) -> None:
    runs = set(_cases(tmp_path, tmp_path / "m"))
    assert runs == set(RUN_NAMES)
    missing = set(T.PROGRAM_ENV) - {"GIT_CONFIG"} - runs
    assert not missing, f"names in the table with no real-git run: {sorted(missing)}"
    assert not (runs - set(T.PROGRAM_ENV) - {"GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"}), "a run for a name the table does not carry"
    assert all(any(n.startswith(p) for n in runs) for p in T.PROGRAM_ENV_PREFIXES), "each prefix has a run"


@pytest.mark.parametrize("name", RUN_NAMES)
def test_the_variable_makes_real_git_run_the_program(name: str, repo: pathlib.Path, tmp_path: pathlib.Path, port: int) -> None:
    marker = tmp_path / "ran"
    extra, argv, own_global = _cases(tmp_path, marker, port)[name]
    done = _git(repo, tmp_path, extra, *argv, tty=name in TTY, own_global=own_global)
    assert marker.exists(), f"{name}: git did not run the program (exit {done.returncode}): {done.stderr[:300]}"
    assert T.is_program_env(name), f"{name} makes git run a program and the table does not carry it"


@pytest.mark.parametrize("name", RUN_NAMES)
def test_a_program_that_writes_no_marker_leaves_none(name: str, repo: pathlib.Path, tmp_path: pathlib.Path, port: int) -> None:
    """The control: the same variable and command with a program that writes nothing leaves no marker, so the marker above is the
    doing of the program the variable names, not of git or the harness."""
    marker = tmp_path / "ran"
    extra, argv, own_global = _cases(tmp_path, None, port)[name]
    _git(repo, tmp_path, extra, *argv, tty=name in TTY, own_global=own_global)
    assert not marker.exists(), name


def _bash_has_namerefs() -> bool:
    return subprocess.run(["bash", "-c", "declare -n r=x"], capture_output=True).returncode == 0


def _env_runs_an_attached_cluster() -> bool:
    """Does this ``env`` take ``-iS"NAME=value ..."`` (a cluster whose valued letter has its operand attached)? GNU coreutils and the BSD env
    do; uutils coreutils 0.10 (chas) runs nothing for it, so there the cluster form cannot run a program and is skipped."""
    done = subprocess.run(["bash", "-c", f'env -iS"A=1 PATH={os.environ["PATH"]}" env'], capture_output=True, text=True)
    return "A=1" in done.stdout.splitlines()


@pytest.mark.skipif(not _bash_has_namerefs(), reason="needs a bash with `declare -n` (4.3 or later)")
@pytest.mark.parametrize("form", ["nameref", "env-S-attached", "env-S-cluster"])
@pytest.mark.parametrize("live", [True, False], ids=["program", "control"])
def test_a_name_set_through_a_reference_or_env_dash_s_really_runs_the_program(form: str, live: bool, repo: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """The two forms the text scan alone would miss: ``declare -n r=HOME; r=<dir>`` and ``env -S"HOME=<dir>"`` set HOME, and git reads
    the config file under it. The control runs the same with a program that writes no marker."""
    if form == "env-S-cluster" and not _env_runs_an_attached_cluster():
        pytest.skip("this env (uutils coreutils on chas) runs nothing for `env -iS\"A=1\"`: the form cannot run a program here; the deny rows stand")
    marker = tmp_path / "ran"
    prog = _script(tmp_path / "prog", marker if live else None)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f"[core]\n\tfsmonitor = {prog}\n", encoding="utf-8")
    git = f"git -C '{repo}' status"
    script = {"nameref": f"declare -n r=HOME; r='{home}'; {git}", "env-S-attached": f'env -S"HOME={home}" {git}',
              "env-S-cluster": f'env -iS"HOME={home} PATH={os.environ["PATH"]}" {git}'}[form]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "HOME"}
    env.update({"HOME": str(tmp_path / "empty-home"), "GIT_CONFIG_SYSTEM": os.devnull})
    subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)
    assert marker.exists() is live, f"{form}: marker {'missing' if live else 'present'}"


def test_git_config_reads_the_file_the_variable_names(repo: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """``GIT_CONFIG`` runs no program: ``git config`` (a read on the allowlist) reads an agent-written file instead of the repository's,
    so the guard lists it with the family for what that file can say."""
    cfg = tmp_path / "agent-config"
    cfg.write_text("[x]\n\ty = from-the-agent\n", encoding="utf-8")
    done = _git(repo, tmp_path, {"GIT_CONFIG": str(cfg)}, "config", "--get", "x.y")
    assert done.stdout.strip() == "from-the-agent", (done.stdout, done.stderr)
    assert _git(repo, tmp_path, {}, "config", "--get", "x.y").stdout.strip() == ""
    assert T.is_program_env("GIT_CONFIG")


TRACES = {  # name -> arguments that make git write to it
    "GIT_TRACE": ("status",), "GIT_TRACE2": ("status",), "GIT_TRACE2_EVENT": ("status",), "GIT_TRACE2_PERF": ("status",),
    "GIT_TRACE_SETUP": ("status",), "GIT_TRACE_PERFORMANCE": ("status",),
}
# GIT_REDIRECT_STDERR and GIT_REDIRECT_STDOUT have no run: git(1) says they take effect on Windows only. The guard treats them as traces
# (a path into the main checkout denies) so a Windows agent cannot use them; the case table has the rows.


@pytest.mark.parametrize("name", sorted(TRACES))
def test_the_trace_variable_makes_real_git_write_the_file(name: str, repo: pathlib.Path, tmp_path: pathlib.Path) -> None:
    out = tmp_path / "trace.out"
    _git(repo, tmp_path, {name: str(out)}, *TRACES[name])
    assert out.exists() and out.stat().st_size > 0, f"{name}: git wrote no file"
    assert T.is_trace_env(name) and not T.is_program_env(name)


def test_the_redirect_variables_are_placed_like_traces() -> None:
    assert T.is_trace_env("GIT_REDIRECT_STDERR") and T.is_trace_env("GIT_REDIRECT_STDOUT") and not T.is_trace_env("GIT_REDIRECT")


def test_the_unrelated_variables_are_not_in_the_table() -> None:
    for name in ("LC_ALL", "GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS", "GIT_AUTHOR_NAME", "TZ", "GIT_CONFIG_NOSYSTEM", "PATH", "LD_PRELOAD", "DYLD_LIBRARY_PATH"):
        assert not T.is_program_env(name) and not T.is_trace_env(name), name


def test_the_text_scan_reads_a_name_where_it_is_set_and_not_where_it_is_read() -> None:
    for text in ("export GIT_CONFIG_COUNT", "n=GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_12=x", "HOME=/x git log", "export HOME", "read -r PAGER", "${EDITOR:=vi}", "ssh_askpass=x"):
        assert T.env_name_in(text) is not None, text
    for text in ("echo $HOME", "cd ${HOME}/x", "git grep EDITOR", "git log --grep=PAGER", "MYPAGER=1 ls", "GIT_CONFIG_NOSYSTEM=1", "export LC_ALL=C"):
        assert T.env_name_in(text) is None, text
