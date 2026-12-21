# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/claude-restart-sessions reads a session's real argument list (`_process_argv`): the two byte parses on
stubbed buffers, so neither OS's layout is covered only by the real-process test on the OS the suite runs on, the
sysctl read when the buffer is too small, and real processes that rewrite their title or start with an empty argv[0]."""
from __future__ import annotations

import ctypes
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
from tests._module_seam import setattr_in

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-restart-sessions"
PERL = shutil.which("perl")


@pytest.fixture(scope="module")
def crs():
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_argv", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _procargs2(args: list[bytes], path: bytes = b"/usr/bin/claude", *, argc: int | None = None,
               env: tuple[bytes, ...] = (b"HOME=/h", b"FOO=bar"), pad: int | None = None,
               tail: bytes = b"executable_file=0x1\0\0\0") -> bytes:
    """A KERN_PROCARGS2 buffer as macOS gives it. The padding after the path ends the path's NUL on a byte that
    is a multiple of 8 past the byte after argc (measured for every path length mod 8 on macOS 27); *pad* overrides
    it, as the NULs counted from the path's own NUL."""
    path_end = 4 + len(path)
    nuls = pad if pad is not None else 1 + (3 - path_end) % 8
    body = b"".join(a + b"\0" for a in (*args, *env))
    return (len(args) if argc is None else argc).to_bytes(4, sys.byteorder) + path + b"\0" * nuls + body + tail


# The buffer of `perl -e 'sleep 30'` read on macOS 27: argc 3, the path, three NULs, then the arguments.
CAPTURED = (3).to_bytes(4, sys.byteorder) + b"/usr/bin/perl\0\0\0perl\0-e\0sleep 30\0"


# ---- the Linux /proc/<pid>/cmdline parse ----

@pytest.mark.parametrize(("raw", "want"), [
    (b"claude\0--resume\0sid\0", ["claude", "--resume", "sid"]),
    (b"claude\0--resume\0sid", ["claude", "--resume", "sid"]),  # no final NUL
    (b"claude\0--settings\0\0", ["claude", "--settings", ""]),  # a real trailing empty argument
    (b"claude\0--settings\0\0--model\0m\0", ["claude", "--settings", "", "--model", "m"]),
    (b"claude\0Bash(git *)\0it's two\nlines\0", ["claude", "Bash(git *)", "it's two\nlines"]),
    (b"", None),
    (b"\0", None),
    (b"\0-e\0code\0", None),  # an empty argv[0]
    (b"claude\0\0\0\0", None),  # a title rewritten in place: the rest is padding
    (b"claude\0\0FOO=bar\0", None),
    (b"claude\0--settings\0 \0A_1=b\0", ["claude", "--settings", " ", "A_1=b"]),  # a blank value is no title
    (b"claude\0", ["claude"]),  # one argument only
    (b"claude --resume sid\0", None),  # argv[0] with spaces: a title, not a program
])
def test_the_linux_cmdline_parse(crs, raw: bytes, want: list[str] | None) -> None:
    assert crs._parse_cmdline(raw) == want


def test_a_program_whose_path_has_a_space_is_read(crs, tmp_path) -> None:
    """Claude Desktop's own claude lives under "Application Support"; a path that exists is a program, not a title."""
    program = tmp_path / "Application Support" / "claude"
    program.parent.mkdir()
    program.write_bytes(b"")
    raw = os.fsencode(program) + b"\0--resume\0sid\0"
    assert crs._parse_cmdline(raw) == [str(program), "--resume", "sid"]
    assert crs._parse_procargs2(_procargs2([os.fsencode(program), b"--resume", b"sid"])) == [str(program), "--resume", "sid"]


# ---- the macOS KERN_PROCARGS2 parse ----

def test_the_darwin_parse_reads_a_captured_buffer(crs) -> None:
    assert crs._parse_procargs2(CAPTURED) == ["perl", "-e", "sleep 30"]


@pytest.mark.parametrize("path_len", range(1, 18))
def test_the_darwin_parse_finds_argv0_after_every_padding_length(crs, path_len: int) -> None:
    path = b"/" + b"p" * (path_len - 1)
    args = [b"claude", b"--resume", b"sid-1"]
    assert crs._parse_procargs2(_procargs2(args, path)) == ["claude", "--resume", "sid-1"]
    assert crs._parse_procargs2(_procargs2(args, path, env=())) == ["claude", "--resume", "sid-1"]  # no environment


def test_the_darwin_parse_keeps_a_trailing_empty_argument_and_stops_at_argc(crs) -> None:
    args = [b"claude", b"--settings", b""]
    assert crs._parse_procargs2(_procargs2(args)) == ["claude", "--settings", ""]
    assert crs._parse_procargs2(_procargs2([b"claude", b"-n", b"x"], env=(b"-n=1",))) == ["claude", "-n", "x"]


@pytest.mark.parametrize(("name", "raw"), [
    ("empty argv0, one more NUL", _procargs2([b"", b"-e", b"sleep 30"])),
    ("empty argv0 borrowing an environment string", _procargs2([b"", b"-e"], argc=3)),
    ("padding short of the alignment", _procargs2([b"claude", b"-n", b"x"], b"/usr/bin/perl", pad=1)),
    ("padding past the alignment", _procargs2([b"claude", b"-n", b"x"], pad=12)),
    ("argc larger than the arguments", _procargs2([b"claude", b"-n"], argc=9, env=())),
    ("argc zero", _procargs2([b"claude"], argc=0)),
    ("buffer cut inside the environment", _procargs2([b"claude", b"-n"], tail=b"")[:-3]),
    ("buffer cut inside an argument", _procargs2([b"claude", b"--resume", b"sid"], env=(), tail=b"")[:-2]),
    ("only the count", (3).to_bytes(4, sys.byteorder)),
    ("argc one more than the arguments, cut on a NUL", _procargs2([b"claude", b"-n"], argc=3, env=(), tail=b"")),
    ("buffer ends right after the padding", _procargs2([], argc=1, env=(), tail=b"")),
    ("no NUL after the path", (1).to_bytes(4, sys.byteorder) + b"/usr/bin/claude"),
    ("title rewritten, padded with spaces", _procargs2([b"claude", b" " * 22], argc=3, env=(b"FOO=bar",))),
    ("title rewritten, spaces in argv0", _procargs2([b"claude --resume abc", b" " * 22, b"FOO=bar"])),
])
def test_the_darwin_parse_gives_up_when_it_cannot_be_sure(crs, name: str, raw: bytes) -> None:
    assert crs._parse_procargs2(raw) is None, name


# ---- the sysctl read ----

def _fake_libc(monkeypatch, crs, data: bytes, *, first_size: int | None = None) -> list[int]:
    """A libc whose KERN_PROCARGS2 sysctl hands out *data*, cut to the buffer given it without an error, as the
    kernel does; the size query says *first_size* (default the real size). Returns the buffer sizes it was given."""
    given: list[int] = []

    def sysctl(mib, n, oldp, oldlenp, newp, newlen) -> int:
        assert list(mib) == [1, 49, 4242] and n == 3 and newp is None and newlen == 0
        length = oldlenp._obj
        if oldp is None:
            length.value = len(data) if first_size is None else first_size
            return 0
        given.append(length.value)
        cut = data[:length.value]
        ctypes.memmove(oldp, cut, len(cut))
        length.value = len(cut)
        return 0

    setattr_in(monkeypatch, crs, "ctypes.CDLL", lambda *_a, **_k: types.SimpleNamespace(sysctl=sysctl))
    return given


def test_the_sysctl_read_sets_the_ctypes_signature(crs, monkeypatch) -> None:
    libc = types.SimpleNamespace(sysctl=lambda *_a: 1)
    setattr_in(monkeypatch, crs, "ctypes.CDLL", lambda *_a, **_k: libc)
    assert crs._sysctl_procargs2(4242) is None  # the size query failed
    assert libc.sysctl.restype is ctypes.c_int and len(libc.sysctl.argtypes) == 6


def test_the_sysctl_read_returns_what_the_kernel_gave(crs, monkeypatch) -> None:
    _fake_libc(monkeypatch, crs, CAPTURED)
    assert crs._sysctl_procargs2(4242) == CAPTURED


def test_a_process_that_grew_between_the_two_reads_is_read_whole_or_not_at_all(crs, monkeypatch) -> None:
    big = _procargs2([b"claude", b"--append-system-prompt", b"x" * 6000])
    given = _fake_libc(monkeypatch, crs, big, first_size=len(CAPTURED))  # the size query saw a small process
    assert crs._sysctl_procargs2(4242) == big and len(given) == 2 and given[1] > given[0]
    huge = _procargs2([b"claude", b"--append-system-prompt", b"x" * 30000])
    _fake_libc(monkeypatch, crs, huge, first_size=len(CAPTURED))
    assert crs._sysctl_procargs2(4242) is None, "a buffer filled twice is a cut-short read, not an argument list"


def test_process_argv_on_darwin_goes_through_the_sysctl_and_the_darwin_parse(crs, monkeypatch) -> None:
    setattr_in(monkeypatch, crs, "sys.platform", "darwin")
    monkeypatch.setattr(crs, "_sysctl_procargs2", lambda pid: CAPTURED if pid == 4242 else None)
    assert crs._process_argv(4242) == ["perl", "-e", "sleep 30"] and crs._process_argv(1) is None


# ---- real processes ----

def _argv_of_a_perl_that(crs, program: str) -> list[str] | None:
    """What `_process_argv` reads from a perl running *program* (which must print `up` once it is set), and then
    the child is ended."""
    child = subprocess.Popen([PERL, "-e", program], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={"PATH": "/usr/bin:/bin", "FOO": "bar", "BAZ": "q"})
    try:
        assert child.stdout.readline().strip() == b"up"
        return crs._process_argv(child.pid)
    finally:
        child.kill()
        child.communicate()


@pytest.mark.skipif(PERL is None, reason="needs perl")
def test_a_process_started_with_an_empty_argv0_gives_no_argument_list(crs) -> None:
    """The parse used to read the NULs of an empty argv[0] as padding, and returned `-e`, the code and an
    environment string."""
    program = r'exec {$^X} "", "-e", q{$| = 1; print "up\n"; <STDIN>}'
    assert _argv_of_a_perl_that(crs, program) is None


@pytest.mark.skipif(PERL is None, reason="needs perl")
@pytest.mark.parametrize("title", ["claude", "claude --resume abc --model opus"])
def test_a_process_that_rewrote_its_title_gives_no_argument_list(crs, title: str) -> None:
    """`$0 = ...` overwrites the argument area. macOS then reports the title, spaces and an environment string,
    which the read refuses. Linux rewrites the whole command line: a title with a space is refused (whitespace in
    an argv[0] that is no file), and a one-word title reads as that word alone, which no rule here can tell from a
    session started with no arguments. That is a known gap, not a safe case: a relaunch from it drops every flag,
    --disallowed-tools and --permission-mode among them, so it can change permissions either way. No Claude Code
    session has been seen to rewrite its title."""
    got = _argv_of_a_perl_that(crs, f'$0 = "{title}"; $| = 1; print "up\\n"; <STDIN>')
    if sys.platform.startswith("linux") and " " not in title:
        assert got == [title]
    else:
        assert got is None


@pytest.mark.skipif(PERL is None, reason="needs perl")
def test_a_plain_process_still_gives_its_argument_list(crs) -> None:
    got = _argv_of_a_perl_that(crs, '$| = 1; print "up\\n"; <STDIN>')
    assert got is not None and got[1:3] == ["-e", '$| = 1; print "up\\n"; <STDIN>']


def test_perl_is_there_on_macos() -> None:
    """The real-process tests skip without perl; macOS ships it, so there a skip would hide a missing check."""
    if sys.platform == "darwin":
        assert PERL is not None


@pytest.mark.skipif(sys.platform != "darwin" or PERL is None, reason="the padding is a macOS layout")
def test_the_padding_rule_matches_the_kernel_for_every_path_length(crs, tmp_path) -> None:
    """The padding tests build buffers with the script's own formula; this one asks the kernel, through symlinks
    to perl whose paths cover every length mod 8."""
    for extra in range(8):
        link = tmp_path / ("p" * (1 + extra))
        link.symlink_to(PERL)
        child = subprocess.Popen([str(link), "-e", '$| = 1; print "up\\n"; <STDIN>'], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE)
        try:
            assert child.stdout.readline().strip() == b"up"
            assert crs._process_argv(child.pid) == [str(link), "-e", '$| = 1; print "up\\n"; <STDIN>'], extra
        finally:
            child.kill()
            child.communicate()
