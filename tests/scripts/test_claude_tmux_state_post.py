# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/claude-tmux-state spawns the detached session-state post helper (RDR-265 Step 4).

On each state change the hook starts ``conexus/hooks/scripts/session_state_post.py`` detached
(perl setsid, stdio on /dev/null) from four sites: the bg branch, agentdone, the final block
and the clear branch. These tests copy the hook beside a fake helper that records its argv, its
session id and where fds 0 to 2 point, then blocks until the test releases it. The pane is a
real tmux pane on a private server (``tmux -L``); the hook's registry lookup reads a session
file written for the test process, an ancestor of the hook. No engine and no request.

Argument contract the hook gives the helper (Step 5 reads it):
``state since seen pane post session [600] [identity=<id> generation=<n>]`` with ``seen`` 1 or 0 and ``600`` on clear only;
the identity words come from the process's identity token file, when there is one (the identity section below).
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-tmux-state"
SESSION = "colophon s4"  # a space on purpose: the name is one argument
STARTED = 1797781616988  # the registry's startedAt of the rig's session, and the startedAt of its identity token file

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")

FAKE_HELPER = """\
import json, os, sys, time

null = os.stat("/dev/null")


def on_null(fd):
    st = os.fstat(fd)
    return st.st_rdev == null.st_rdev and (st.st_mode & 0o170000) == 0o020000


line = json.dumps({
    "argv": sys.argv[1:], "pid": os.getpid(), "sid": os.getsid(0),
    "null": [on_null(0), on_null(1), on_null(2)],
}) + "\\n"
fd = os.open(@RECORD@, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
os.write(fd, line.encode())
os.close(fd)
release = @RELEASE@
deadline = time.time() + 40
while not os.path.exists(release) and time.time() < deadline:
    time.sleep(0.05)
"""

# Everything but list-clients and list-panes goes to the real tmux. A private detached server has no
# client, so the final block's focused-client test needs this one answer faked; list-panes with FAKE_NO_PANES
# answers nothing, as a tmux that could not list its panes would; FAKE_PANES_LOG records the process group of each caller of
# list-panes and FAKE_PANES_DELAY sleeps before answering (the sweep is the only caller). FAKE_TMUX_LOG logs every call's
# arguments. FAKE_HOLD_PANE holds a read of that pane's @cc_post (logging to FAKE_HOLD_LOG) until FAKE_HOLD_FILE is removed:
# a test then changes the registry while a sweep is between its judgment and its unset. FAKE_HOLD_STATE holds the first
# command that changes that pane's @cc_state the same way (the board read's change of a pane it has just looked at).
TMUX_WRAPPER = """\
#!/bin/sh
[ -n "${FAKE_TMUX_LOG:-}" ] && echo "$*" >>"$FAKE_TMUX_LOG"
if [ "$1" = show ] && [ -n "${FAKE_HOLD_PANE:-}" ]; then
    case "$*" in
        *"-t $FAKE_HOLD_PANE "*@cc_post*)
            echo held >>"$FAKE_HOLD_LOG"
            n=0
            while [ -e "$FAKE_HOLD_FILE" ] && [ "$n" -lt 400 ]; do sleep 0.05; n=$((n + 1)); done
            ;;
    esac
fi
if [ "$1" != show ] && [ -n "${FAKE_HOLD_STATE:-}" ]; then
    case "$*" in
        *"-t $FAKE_HOLD_STATE "*@cc_state*)
            echo held-state >>"$FAKE_HOLD_LOG"
            n=0
            while [ -e "$FAKE_HOLD_FILE" ] && [ "$n" -lt 400 ]; do sleep 0.05; n=$((n + 1)); done
            ;;
    esac
fi
if [ "$1" = list-clients ] && [ -n "${FAKE_FOCUSED:-}" ]; then
    echo attached,focused
    exit 0
fi
if [ "$1" = list-panes ]; then
    [ -n "${FAKE_PANES_LOG:-}" ] && echo "$(ps -o pgid= -p $$ | tr -d ' ')" >>"$FAKE_PANES_LOG"
    [ -n "${FAKE_PANES_DELAY:-}" ] && sleep "$FAKE_PANES_DELAY"
    [ -n "${FAKE_NO_PANES:-}" ] && exit 0
fi
if [ "$1" = refresh-client ] && [ -n "${FAKE_REFRESH_LOG:-}" ]; then
    echo refresh >>"$FAKE_REFRESH_LOG"
fi
exec @REAL@ "$@"
"""

# Logs each call when FAKE_READLINK_LOG is set: the hook resolves its own path through it, so a log with no call proves a
# run did not resolve the helper path.
READLINK_WRAPPER = """\
#!/bin/sh
[ -n "${FAKE_READLINK_LOG:-}" ] && echo "$@" >>"$FAKE_READLINK_LOG"
exec /usr/bin/readlink "$@"
"""


# The board read (nexus-9hs8z) runs nx under env -i, so the fake cannot read FAKE_* variables: the rig's root is baked in. It
# logs each call's arguments to <root>/nx.log, waits while <root>/nx-hold exists, fails (as a nx that is down would) while
# <root>/nx-fail exists or has no fixture, and otherwise answers from files a test writes: <root>/nx-ask.json for `ask list
# --json` and <root>/nx-threads/<session name> for the threads entries. With no fixture it fails, so a test that never asked
# for a board never sees one.
NX_FAKE = """\
#!/bin/sh
echo "$*" >>@ROOT@/nx.log
pwd >>@ROOT@/nx.cwd
n=0
while [ -e @ROOT@/nx-hold ] && [ "$n" -lt 400 ]; do sleep 0.05; n=$((n + 1)); done
[ -e @ROOT@/nx-fail ] && exit 1
case "$1 $2" in
    "ask list") [ -f @ROOT@/nx-ask.json ] && [ "$3" = --json ] && exec cat @ROOT@/nx-ask.json ;;
    "memory list")
        [ -d @ROOT@/nx-threads ] || exit 1
        [ -n "$(ls @ROOT@/nx-threads)" ] || { echo "No entries found."; exit 0; }
        for f in @ROOT@/nx-threads/*; do [ -f "$f" ] && echo "[1] threads/$(basename "$f")  (-, 2026-12-13T00:00:00Z)"; done
        exit 0
        ;;
    "memory get")
        [ "$3" = --project ] && [ "$4" = threads ] && [ "$5" = --title ] && [ -f "@ROOT@/nx-threads/$6" ] && exec cat "@ROOT@/nx-threads/$6"
        ;;
esac
exit 1
"""


def _missing_tools() -> list[str]:
    return [t for t in ("tmux", "perl", "jq") if shutil.which(t) is None]


@dataclass
class Rig:
    root: Path
    socket: str
    pane: str
    env: dict[str, str]
    runs: list[float] = field(default_factory=list)

    @property
    def hook(self) -> Path:
        return self.root / "scripts" / "claude-tmux-state"

    @property
    def record(self) -> Path:
        return self.root / "record.jsonl"

    @property
    def release_file(self) -> Path:
        return self.root / "release"

    def tmux(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        out = subprocess.run(
            ["tmux", "-L", self.socket, *args], env=env, capture_output=True, text=True, timeout=10
        )
        return out.stdout.strip()

    def get(self, opt: str) -> str:
        return self.tmux("show", "-p", "-t", self.pane, "-qv", opt)

    def put(self, opt: str, value: str) -> None:
        self.tmux("set", "-p", "-t", self.pane, opt, value)

    def unset(self, opt: str) -> None:
        self.tmux("set", "-p", "-t", self.pane, "-u", opt)

    def run(
        self, verb: str, stdin: str = "{}", *, exe: Path | None = None, **env_over: str | None
    ) -> subprocess.CompletedProcess[str]:
        """Run the hook with real pipes on stdout and stderr; a hook that waits on its child fails
        on the timeout."""
        env = dict(self.env)
        for k, v in env_over.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        start = time.monotonic()
        proc = subprocess.run(
            [str(exe or self.hook), verb], input=stdin, env=env, capture_output=True, text=True, timeout=20
        )
        self.runs.append(time.monotonic() - start)
        assert proc.returncode == 0, proc.stderr
        return proc

    def records(self) -> list[dict]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines() if line]

    def wait_records(self, n: int, timeout: float = 15.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            got = self.records()
            if len(got) >= n:
                return got
            time.sleep(0.05)
        raise AssertionError(f"wanted {n} helper records, got {self.records()}")

    def settle(self) -> None:
        """A spawn that should not have happened would record within this window."""
        time.sleep(0.6)

    def write_token(self, body: dict | str, *, pid: int | None = None, started_at: int = STARTED) -> Path:
        """An identity token file as the SessionStart hook leaves it: <identity dir>/<claude pid>.<startedAt>.token."""
        d = self.root / "acct" / ".config" / "nexus" / "identity"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{pid or os.getpid()}.{started_at}.token"
        f.write_text(body if isinstance(body, str) else json.dumps({"generation": 3, "token": "SECRET-TOKEN", **body}))
        return f

    def write_registry(self, body: dict | None) -> None:
        f = self.root / "claude" / "sessions" / f"{os.getpid()}.json"
        if body is None:
            f.unlink(missing_ok=True)
        else:
            f.write_text(json.dumps(body))


@pytest.fixture
def rig(tmp_path: Path):
    missing = _missing_tools()
    if missing:
        # A host without the tools (chas, where CI's pytest shards run, has no tmux) skips these; a laptop runs them.
        pytest.skip(f"{missing} not installed on this host: the claude-tmux-state post tests need a real tmux, perl and jq")
    root = tmp_path
    (root / "scripts").mkdir()
    # The hook reads /proc for a process's start time. The rig's copy reads <root>/proc instead (empty unless a test fills it
    # in), so no test depends on the host's /proc, and production has no hook for another root. The count makes the
    # substitution fail loudly when the script's text changes.
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.count("/proc/$pst_pid/stat") == 2, "the script's /proc reads moved: update this substitution"
    # The board read looks for nx in the account's directories and none other; the rig's fake nx goes first on that path. Its
    # opt-in file and log are under <root>/acct, not the real account's home.
    for seam in ("BOARD_EXTRA_PATH", "BOARD_HOME", "ID_DIR_OVERRIDE"):
        assert text.count(f"\n{seam}=\n") == 1, f"the script's {seam} line moved: update this substitution"
    text = text.replace("\nBOARD_EXTRA_PATH=\n", f"\nBOARD_EXTRA_PATH={root}/tbin\n").replace("\nBOARD_HOME=\n", f"\nBOARD_HOME={root}/acct\n")
    # The identity token files are read from the account's <home>/.config/nexus/identity; the rig's are under <root>/acct.
    text = text.replace("\nID_DIR_OVERRIDE=\n", f"\nID_DIR_OVERRIDE={root}/acct/.config/nexus/identity\n")
    text = text.replace("/proc/$pst_pid/stat", f"{root}/proc/$pst_pid/stat")
    (root / "acct" / ".config" / "nexus").mkdir(parents=True)
    (root / "acct" / ".config" / "nexus" / "conexus.json").write_text('{"version": 1, "session_state_post": true}\n')
    (root / "scripts" / "claude-tmux-state").write_text(text, encoding="utf-8")
    (root / "scripts" / "claude-tmux-state").chmod(0o755)
    helper_dir = root / "conexus" / "hooks" / "scripts"
    helper_dir.mkdir(parents=True)
    # The launcher starts the helper with its own environment (env -i), so the fake helper cannot read FAKE_*: the paths are baked in.
    fake = FAKE_HELPER.replace("@RECORD@", repr(str(root / "record.jsonl"))).replace("@RELEASE@", repr(str(root / "release")))
    (helper_dir / "session_state_post.py").write_text(fake, encoding="utf-8")
    (root / "claude" / "sessions").mkdir(parents=True)
    wrap = root / "tbin"
    wrap.mkdir()
    (wrap / "tmux").write_text(TMUX_WRAPPER.replace("@REAL@", shutil.which("tmux") or "tmux"))
    (wrap / "tmux").chmod(0o755)
    (wrap / "nx").write_text(NX_FAKE.replace("@ROOT@", str(root)))
    (wrap / "nx").chmod(0o755)
    (wrap / "readlink").write_text(READLINK_WRAPPER)
    (wrap / "readlink").chmod(0o755)
    (root / "home").mkdir()

    socket = f"nxs4{uuid.uuid4().hex[:10]}"
    clean = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "HC_TERMINAL_ID")}
    subprocess.run(
        ["tmux", "-L", socket, "-f", "/dev/null", "new-session", "-d", "-s", "s4", "-x", "80", "-y", "24",
         "sleep 3600"],
        env=clean, check=True, timeout=15,
    )
    shown = subprocess.run(
        ["tmux", "-L", socket, "display", "-p", "#{pane_id}|#{socket_path},#{pid},0"],
        env=clean, capture_output=True, text=True, check=True, timeout=10,
    ).stdout.strip()
    pane, tmux_env = shown.split("|", 1)
    env = {
        **clean,
        "PATH": f"{wrap}:{clean['PATH']}",
        "HOME": str(root / "home"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "CLAUDE_CONFIG_DIR": str(root / "claude"),
        "TMUX": tmux_env,
        "TMUX_PANE": pane,
        "FAKE_RECORD": str(root / "record.jsonl"),
        "FAKE_RELEASE": str(root / "release"),
        "FAKE_REFRESH_LOG": str(root / "refresh.log"),
        "FAKE_READLINK_LOG": str(root / "readlink.log"),
    }
    r = Rig(root, socket, pane, env)
    r.write_registry({"name": SESSION, "startedAt": STARTED})
    try:
        yield r
    finally:
        r.release_file.touch()
        subprocess.run(["tmux", "-L", socket, "kill-server"], env=clean, capture_output=True, timeout=10)
        r.write_registry(None)


# --- the four sites -----------------------------------------------------------------------


def _bg(r: Rig) -> dict:
    r.put("@cc_state", "waiting")
    r.run("bg")
    return {"state": "working"}


def _agentdone(r: Rig) -> dict:
    r.put("@cc_state", "held")
    r.put("@cc_jobs", f"a:{int(time.time())}:agent1")
    r.run("agentdone", '{"agent_id": "agent1"}')
    return {"state": "waiting"}


def _final(r: Rig) -> dict:
    r.put("@cc_state", "working")
    r.run("waiting")
    return {"state": "waiting"}


def _clear(r: Rig) -> dict:
    r.run("clear", "")
    return {"state": "clear"}


SITES = {"bg": _bg, "agentdone": _agentdone, "final": _final, "clear": _clear}


@pytest.mark.parametrize("site", SITES)
def test_each_site_spawns_once_per_change(rig: Rig, site: str) -> None:
    want = SITES[site](rig)
    got = rig.wait_records(1)
    rig.settle()
    assert len(rig.records()) == 1, "a change spawns exactly one helper"
    argv = got[0]["argv"]
    assert argv[0] == want["state"]
    assert argv[3] == rig.pane
    assert argv[5] == SESSION
    assert argv[1].isdigit() and argv[2] in ("0", "1")


@pytest.mark.parametrize("site", ["bg", "agentdone", "final"])
def test_since_is_the_pane_value_and_seen_unset(rig: Rig, site: str) -> None:
    SITES[site](rig)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[1] == rig.get("@cc_since")
    assert argv[2] == "0"


def test_clear_carries_state_pane_name_and_600(rig: Rig) -> None:
    before = int(time.time())
    rig.put("@cc_state", "waiting")
    rig.run("clear", "")
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == "clear"
    assert argv[3] == rig.pane
    assert argv[5] == SESSION
    assert argv[6:] == ["600"]
    assert before <= int(argv[1]) <= int(time.time())
    assert argv[2] == "0"


@pytest.mark.parametrize("reason", ["clear", "resume", "logout", "prompt_input_exit", "other"])
def test_session_end_posts_the_clear_for_every_reason(rig: Rig, reason: str) -> None:
    """SessionEnd also fires on /clear and /resume while the pane lives on. The row clears then, as the tmux dot does,
    and the next state change posts it again: the arm does not read the reason (RDR-265, Clear is a value)."""
    rig.put("@cc_state", "waiting")
    rig.run("clear", json.dumps({"hook_event_name": "SessionEnd", "reason": reason}))
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == "clear" and argv[5] == SESSION and argv[6:] == ["600"]


def test_a_post_remembers_the_name_on_the_pane(rig: Rig) -> None:
    _bg(rig)
    rig.wait_records(1)
    assert rig.get("@cc_name") == SESSION
    assert rig.get("@cc_pid") == str(os.getpid())


def test_a_name_left_by_another_claude_is_not_used_for_the_clear(rig: Rig) -> None:
    """A crashed session leaves @cc_name behind; a later session in the pane that never posted must not clear
    under it, because the pid that name was found under is not this hook's ancestor."""
    rig.write_registry(None)
    rig.put("@cc_name", "a-crashed-session")
    rig.put("@cc_pid", "999999")
    rig.put("@cc_state", "waiting")
    rig.run("clear", "")
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_name") == "" and rig.get("@cc_pid") == ""


def test_clear_after_the_registry_is_gone_posts_under_the_remembered_name(rig: Rig) -> None:
    """At SessionEnd the session's registry file is already removed (nexus-9hs8z.12 check (b)): the clear post
    uses the name the pane remembered from the session's last post, then forgets it."""
    _bg(rig)
    rig.wait_records(1)
    rig.write_registry(None)
    rig.run("clear", "")
    argv = rig.wait_records(2)[1]["argv"]
    assert argv[0] == "clear"
    assert argv[5] == SESSION
    assert argv[6:] == ["600"]
    assert rig.get("@cc_name") == ""


def test_clear_prefers_the_registry_name_to_the_remembered_one(rig: Rig) -> None:
    rig.put("@cc_name", "an-older-name")
    rig.put("@cc_state", "waiting")
    rig.run("clear", "")
    assert rig.wait_records(1)[0]["argv"][5] == SESSION
    assert rig.get("@cc_name") == ""


@pytest.mark.parametrize("site", ["bg", "agentdone", "final"])
def test_only_the_clear_spawn_passes_a_seventh_argument(rig: Rig, site: str) -> None:
    SITES[site](rig)
    assert len(rig.wait_records(1)[0]["argv"]) == 6


def test_the_final_block_carries_seen_from_a_focused_pane(rig: Rig) -> None:
    rig.put("@cc_state", "working")
    rig.run("waiting", FAKE_FOCUSED="1")
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == "waiting"
    assert argv[2] == "1"
    assert rig.get("@cc_seen") == "1"


def test_the_final_block_carries_seen_unset_without_a_focused_client(rig: Rig) -> None:
    rig.put("@cc_state", "working")
    rig.run("waiting")
    assert rig.wait_records(1)[0]["argv"][2] == "0"


@pytest.mark.parametrize("verb,pre", [("working", "waiting"), ("need", "waiting"), ("hold", "waiting")])
def test_the_final_block_spawns_for_each_state_it_writes(rig: Rig, verb: str, pre: str) -> None:
    rig.put("@cc_state", pre)
    rig.run(verb)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[0] == {"working": "working", "need": "needs", "hold": "held"}[verb]


# --- no change, no spawn ------------------------------------------------------------------


def test_unchanged_state_spawns_nothing(rig: Rig) -> None:
    """Non-vacuity partner of the change cases above: the same verbs, with the state already
    what the verb sets, post nothing."""
    rig.put("@cc_state", "working")
    rig.run("bg")  # bg runs the transition only when the state is not working
    rig.put("@cc_state", "waiting")
    rig.run("waiting")  # final block: cur == state
    rig.put("@cc_state", "waiting")
    rig.run("agentdone", '{"agent_id": "nobody"}')  # an agent that holds nothing
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_post") == ""


# --- no name, no tmux, no helper -----------------------------------------------------------


@pytest.mark.parametrize("body", [None, {"name": None}, {"name": ""}, {}])
def test_no_session_name_means_no_spawn(rig: Rig, body: dict | None) -> None:
    rig.write_registry(body)
    for site in SITES:
        SITES[site](rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_post") == ""
    assert rig.get("@cc_name") == ""


def test_no_tmux_path_posts_nothing(rig: Rig) -> None:
    for verb in ("working", "waiting", "clear"):
        rig.run(verb, TMUX_PANE=None, TMUX=None)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_post") == ""


@pytest.mark.parametrize("site", SITES)
def test_a_missing_helper_spawns_nothing(rig: Rig, site: str) -> None:
    (rig.root / "conexus" / "hooks" / "scripts" / "session_state_post.py").unlink()
    SITES[site](rig)
    rig.settle()
    assert rig.records() == []
    assert rig.get("@cc_post") == ""


def test_the_registry_is_found_above_the_direct_parent(rig: Rig) -> None:
    """The lookup walks up from $PPID: the hook's parent here is an intermediate shell."""
    rig.put("@cc_state", "waiting")
    env = dict(rig.env)
    subprocess.run(
        ["sh", "-c", f'"{rig.hook}" bg; :'], input="{}", text=True, env=env, capture_output=True, timeout=20,
        check=True,
    )
    assert rig.wait_records(1)[0]["argv"][5] == SESSION


# --- the counter ---------------------------------------------------------------------------


@pytest.mark.parametrize("site", SITES)
def test_post_counter_rises_by_one_per_spawn_and_matches_the_pane(rig: Rig, site: str) -> None:
    rig.put("@cc_post", "41")
    seen = []
    for i in (1, 2):
        SITES[site](rig)
        seen.append(rig.get("@cc_post"))
        rig.wait_records(i)
    posts = [r["argv"][4] for r in rig.wait_records(2)]
    assert seen == ["42", "43"]
    assert sorted(posts) == seen


def test_the_counter_starts_at_one_and_clear_keeps_it(rig: Rig) -> None:
    SITES["bg"](rig)
    assert rig.get("@cc_post") == "1"
    SITES["clear"](rig)
    assert rig.get("@cc_post") == "2"
    assert sorted(r["argv"][4] for r in rig.wait_records(2)) == ["1", "2"]


def test_a_garbled_counter_restarts_at_one(rig: Rig) -> None:
    rig.put("@cc_post", "oops")
    SITES["bg"](rig)
    assert rig.wait_records(1)[0]["argv"][4] == "1"
    assert rig.get("@cc_post") == "1"


# --- detach, symlink, return time ----------------------------------------------------------


def test_the_helper_is_detached_and_the_hook_does_not_wait(rig: Rig) -> None:
    SITES["bg"](rig)  # run() returned with the fake still blocked: it waits on the release file
    rec = rig.wait_records(1)[0]
    assert not rig.release_file.exists()
    os.kill(rec["pid"], 0)  # still alive after the hook exited
    assert rec["sid"] == rec["pid"], "its own session leader"
    assert rec["sid"] != os.getsid(0), "not the hook's session"
    assert rec["null"] == [True, True, True], "fds 0 to 2 are /dev/null"


@pytest.mark.parametrize("target", ["abs", "rel"])
def test_a_symlinked_install_finds_the_helper(rig: Rig, target: str) -> None:
    bin_dir = rig.root / "bin"
    bin_dir.mkdir()
    link = bin_dir / "claude-tmux-state"
    link.symlink_to(rig.hook if target == "abs" else Path("..") / "scripts" / "claude-tmux-state")
    rig.put("@cc_state", "waiting")
    rig.run("bg", exe=link)
    assert rig.wait_records(1)[0]["argv"][5] == SESSION


def test_a_chain_of_links_is_followed(rig: Rig) -> None:
    hop = rig.root / "hop"
    hop.mkdir()
    (hop / "a").symlink_to(rig.hook)
    (rig.root / "bin").mkdir()
    link = rig.root / "bin" / "claude-tmux-state"
    link.symlink_to(hop / "a")
    rig.put("@cc_state", "waiting")
    rig.run("bg", exe=link)
    rig.wait_records(1)


def test_return_time_with_real_pipes_is_recorded(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    """Every hook run here has pipes on stdout and stderr and the fake blocked. The assertion is
    that each run returned (the helper holds no pipe); the median goes to the bead, not a bound."""
    for _ in range(5):
        rig.put("@cc_state", "waiting")
        rig.run("bg")
    rig.wait_records(5)
    assert not rig.release_file.exists()
    with capsys.disabled():
        print(  # noqa: T201
            f"\nclaude-tmux-state spawn path: median {statistics.median(rig.runs) * 1000:.0f} ms "
            f"over {len(rig.runs)} runs ({sys.platform}, {os.uname().nodename})"
        )


# --- the helper path is resolved on the spawn path only, and without perl the post still detaches ----------------------------


def _readlink_calls(rig: Rig) -> list[str]:
    log = rig.root / "readlink.log"
    return log.read_text().splitlines() if log.exists() else []


def _installed_link(rig: Rig) -> Path:
    (rig.root / "bin").mkdir(exist_ok=True)
    link = rig.root / "bin" / "claude-tmux-state"
    link.symlink_to(rig.hook)
    return link


def test_a_run_that_does_not_spawn_does_not_resolve_the_helper_path(rig: Rig) -> None:
    link = _installed_link(rig)
    rig.put("@cc_state", "waiting")
    rig.run("waiting", exe=link)  # the final block with the state unchanged
    rig.run("agentdone", '{"agent_id": "nobody"}', exe=link)
    rig.settle()
    assert rig.records() == []
    assert _readlink_calls(rig) == [], "the symlink loop runs only when a helper is about to be started"


def test_a_run_that_spawns_resolves_the_helper_path_once(rig: Rig) -> None:
    link = _installed_link(rig)
    rig.put("@cc_state", "waiting")
    rig.run("bg", exe=link)
    rig.wait_records(1)
    assert len(_readlink_calls(rig)) == 1


def _without_perl(rig: Rig) -> str:
    """A PATH holding what the hook needs and no perl: a link farm of the commands the script runs."""
    farm = rig.root / "noperl"
    farm.mkdir()
    for name in ("tmux", "jq", "ps", "readlink", "dirname", "date", "tr", "grep", "cat", "pgrep", "sed", "python3", "env"):
        found = shutil.which(name, path=rig.env["PATH"])
        assert found, name
        (farm / name).symlink_to(found)
    assert shutil.which("perl", path=str(farm)) is None
    return str(farm)


def test_without_perl_the_helper_still_starts_detached(rig: Rig) -> None:
    rig.put("@cc_state", "waiting")
    rig.run("bg", PATH=_without_perl(rig))
    rec = rig.wait_records(1)[0]
    assert rec["argv"][0] == "working" and rec["argv"][5] == SESSION
    assert not rig.release_file.exists()
    os.kill(rec["pid"], 0)
    assert rec["sid"] == rec["pid"], "its own session leader, from os.setsid"
    assert rec["sid"] != os.getsid(0)
    assert rec["null"] == [True, True, True]


def test_without_perl_the_clear_spawn_keeps_its_seventh_argument(rig: Rig) -> None:
    rig.put("@cc_state", "waiting")
    rig.run("clear", "", PATH=_without_perl(rig))
    assert rig.wait_records(1)[0]["argv"][6:] == ["600"]


# --- the session's identity, from its token file (no engine call) -----------------------------------------------------


def test_the_identity_and_generation_of_the_token_file_ride_after_the_name(rig: Rig) -> None:
    rig.write_token({"identity": "i7", "generation": 4, "seat": "elsinore"})
    _bg(rig)
    argv = rig.wait_records(1)[0]["argv"]
    assert argv[5] == SESSION and argv[6:] == ["identity=i7", "generation=4"]
    assert "SECRET-TOKEN" not in json.dumps(argv), "only the identity and the generation leave the file"
    assert not any(w.startswith("seat=") for w in argv), "the seat is not posted: the reader resolves the name from the identity"


def test_no_token_file_means_no_extra_words(rig: Rig) -> None:
    _bg(rig)
    assert len(rig.wait_records(1)[0]["argv"]) == 6


def test_the_clear_keeps_the_ttl_before_the_identity(rig: Rig) -> None:
    rig.write_token({"identity": "i7", "generation": 4})
    rig.put("@cc_state", "waiting")
    rig.run("clear", "")
    assert rig.wait_records(1)[0]["argv"][6:] == ["600", "identity=i7", "generation=4"]


def test_the_file_the_registry_names_wins_over_stale_files_of_the_pid(rig: Rig) -> None:
    """The registry's startedAt names the file: <pid>.<startedAt>.token. A leftover of an earlier process with this pid, older or
    newer by startedAt, is not read."""
    rig.write_token({"identity": "i1", "generation": 1}, started_at=STARTED - 1000)
    rig.write_token({"identity": "i2", "generation": 2})
    rig.write_token({"identity": "i3", "generation": 3}, started_at=STARTED + 1000)
    _bg(rig)
    assert rig.wait_records(1)[0]["argv"][6:] == ["identity=i2", "generation=2"]


def test_a_stale_file_alone_gives_no_identity_while_the_registry_is_live(rig: Rig) -> None:
    rig.write_token({"identity": "i1", "generation": 1}, started_at=STARTED - 1000)
    rig.write_token({"identity": "i3", "generation": 3}, started_at=STARTED + 1000)
    _bg(rig)
    assert len(rig.wait_records(1)[0]["argv"]) == 6


@pytest.mark.parametrize("started", [None, "", "abc", "12; touch x", 1.5, -4, "1" * 40], ids=["absent", "empty", "text", "shell", "float", "negative", "huge"])
def test_a_registry_without_a_usable_startedat_gives_no_identity(rig: Rig, started) -> None:
    rig.write_token({"identity": "i7", "generation": 4})
    rig.write_registry({"name": SESSION} if started is None else {"name": SESSION, "startedAt": started})
    _bg(rig)
    assert len(rig.wait_records(1)[0]["argv"]) == 6


def test_the_clear_after_the_registry_is_gone_scans_for_the_newest_start(rig: Rig) -> None:
    """At SessionEnd the registry file is already removed, so there is no startedAt to name the file: the highest startedAt of
    the pid's files is read (the newest process of the pid is the one that just ended)."""
    rig.write_token({"identity": "i7", "generation": 4})
    _bg(rig)
    rig.wait_records(1)
    rig.write_token({"identity": "i1", "generation": 1}, started_at=999)  # a shorter number: a string compare would rank it last by accident
    rig.write_registry(None)
    rig.run("clear", "")
    assert rig.wait_records(2)[1]["argv"][6:] == ["600", "identity=i7", "generation=4"]


def test_an_overlong_or_non_numeric_start_in_a_file_name_is_skipped_by_the_scan(rig: Rig) -> None:
    """With the registry gone the scan compares the numbers in the file names with -gt: a name that overflows it, or is not a
    number, is passed over and the readable file is still found."""
    rig.write_token({"identity": "i7", "generation": 4})
    rig.write_token({"identity": "i1", "generation": 1}, started_at=int("9" * 40))
    rig.write_token({"identity": "i2", "generation": 1}, started_at="12ab")  # type: ignore[arg-type]
    rig.write_registry(None)
    rig.put("@cc_state", "waiting")
    rig.put("@cc_name", SESSION)
    rig.put("@cc_pid", str(os.getpid()))
    rig.run("clear", "")
    assert rig.wait_records(1)[0]["argv"][6:] == ["600", "identity=i7", "generation=4"]


def test_another_pids_file_is_not_used(rig: Rig) -> None:
    """A pid that merely starts with ours (a file named <pid>0.<ms>.token) is another process."""
    rig.write_token({"identity": "i9", "generation": 1}, pid=int(f"{os.getpid()}0"))
    rig.write_token({"identity": "i8", "generation": 1}, pid=os.getpid() + 1)
    rig.write_registry(None)
    rig.put("@cc_state", "waiting")
    rig.put("@cc_name", SESSION)
    rig.put("@cc_pid", str(os.getpid()))
    rig.run("clear", "")
    assert rig.wait_records(1)[0]["argv"][6:] == ["600"]


@pytest.mark.parametrize(
    "body",
    ['{"identity": "x7", "generation": 1}', '{"identity": "i", "generation": 1}', '{"identity": "i7;rm", "generation": 1}',
     '{"identity": 7, "generation": 1}', "not json", "", "[]", '{"seat": "elsinore"}',
     '{"identity": "i7"}', '{"identity": "i7", "generation": "4"}', '{"identity": "i7", "generation": -1}',
     '{"identity": "i7", "generation": 1.5}', '{"identity": "i7", "generation": null}', '{"identity": "i7", "generation": true}',
     '{"identity": "i7", "generation": 1e30}', '{"generation": 4}'],
    ids=["no-i", "bare-i", "junk-suffix", "number", "garbage", "empty", "array", "seat-only", "no-generation", "string-gen",
         "negative-gen", "float-gen", "null-gen", "bool-gen", "huge-gen", "no-identity"],
)
def test_a_token_file_with_no_usable_identity_and_generation_passes_nothing(rig: Rig, body: str) -> None:
    rig.write_token(body)
    _bg(rig)
    assert len(rig.wait_records(1)[0]["argv"]) == 6


def test_a_repositorys_config_dir_does_not_name_the_token_directory(rig: Rig) -> None:
    """A repository's settings env can set NEXUS_CONFIG_DIR; the account's directory is the only one read."""
    decoy = rig.root / "decoy" / "identity"
    decoy.mkdir(parents=True)
    (decoy / f"{os.getpid()}.{STARTED}.token").write_text(json.dumps({"identity": "i99", "generation": 1}))
    rig.write_token({"identity": "i7", "generation": 4})
    rig.put("@cc_state", "waiting")
    rig.run("bg", NEXUS_CONFIG_DIR=str(rig.root / "decoy"))
    assert rig.wait_records(1)[0]["argv"][6:] == ["identity=i7", "generation=4"]


def test_without_perl_the_identity_still_reaches_the_helper(rig: Rig) -> None:
    rig.write_token({"identity": "i7", "generation": 4})
    rig.put("@cc_state", "waiting")
    rig.run("bg", PATH=_without_perl(rig))
    assert rig.wait_records(1)[0]["argv"][6:] == ["identity=i7", "generation=4"]
