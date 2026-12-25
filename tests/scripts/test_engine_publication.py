# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``scripts/check_engine_release_floor.py`` counts as a published engine (nexus-lyfv5).

A git tag says a cut was attempted. Publication is a GitHub release that exists and is not a draft: a held
candidate keeps a draft, a burned tag has no release at all. These run real git repositories and a ``gh`` stub
on PATH, so the gate's own subprocess calls are what is exercised.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import check_engine_release_floor as gate
from nexus.engine_version import REQUIRED_ENGINE_VERSION
from tests._module_seam import setattr_in

needs_sh = pytest.mark.skipif(sys.platform == "win32", reason="the gh stub is a POSIX shell script")


def _tag(version: tuple[int, ...]) -> str:
    return "engine-service-v" + ".".join(str(p) for p in version)


PINNED = _tag(REQUIRED_ENGINE_VERSION)
NEWER = _tag((*REQUIRED_ENGINE_VERSION[:2], REQUIRED_ENGINE_VERSION[2] + 1))
NEWEST = _tag((*REQUIRED_ENGINE_VERSION[:2], REQUIRED_ENGINE_VERSION[2] + 2))


class GhStub:
    """``gh release view <tag>``: a recorded release, a recorded failure, or gh's own "release not found"."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def publish(self, *tags: str) -> None:
        for tag in tags:
            (self.root / f"{tag}.json").write_text(json.dumps({"isDraft": False, "assets": []}))

    def draft(self, tag: str) -> None:
        (self.root / f"{tag}.json").write_text(json.dumps({"isDraft": True, "assets": []}))

    def answer(self, tag: str, text: str) -> None:
        (self.root / f"{tag}.json").write_text(text)

    def fail(self, tag: str, message: str) -> None:
        (self.root / f"{tag}.err").write_text(message + "\n")

    def asked(self) -> list[str]:
        log = self.root / "calls"
        return log.read_text().split() if log.exists() else []


@pytest.fixture
def gh_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GhStub:
    bindir, store = tmp_path / "bin", tmp_path / "releases"
    bindir.mkdir()
    store.mkdir()
    script = bindir / "gh"
    script.write_text("""#!/bin/sh
[ "$1 $2" = "release view" ] || { echo "unexpected: $*" >&2; exit 9; }
echo "$3" >> "$GH_STUB/calls"
if [ -f "$GH_STUB/$3.err" ]; then cat "$GH_STUB/$3.err" >&2; exit 1; fi
if [ -f "$GH_STUB/$3.json" ]; then cat "$GH_STUB/$3.json"; exit 0; fi
echo "release not found" >&2; exit 1
""")
    script.chmod(0o755)
    monkeypatch.setenv("GH_STUB", str(store))
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return GhStub(store)


def _repo(tmp_path: Path, *tags: str) -> Path:
    repo = tmp_path / "tagged"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.email=t@t.invalid", "-c", "user.name=t",
           "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false"]
    for args in (["init", "-q"], ["commit", "--allow-empty", "-q", "-m", "i"], *(["tag", t] for t in tags)):
        subprocess.run([*git, *args], check=True, capture_output=True, text=True, timeout=30)
    return repo


@needs_sh
def test_a_draft_newer_than_the_pin_is_not_published(tmp_path: Path, gh_stub: GhStub) -> None:
    gh_stub.publish(PINNED)
    gh_stub.draft(NEWER)
    newest = gate.newest_published_engine(_repo(tmp_path, PINNED, NEWER))
    assert newest == REQUIRED_ENGINE_VERSION
    assert gate.check_pin_currency(newest) == 0
    assert gh_stub.asked() == [NEWER, PINNED]  # newest first, and it stops at the first published one


@needs_sh
def test_a_published_unpinned_tag_still_blocks(tmp_path: Path, gh_stub: GhStub) -> None:
    gh_stub.publish(PINNED, NEWER)
    gh_stub.draft(NEWEST)
    assert gate.check_pin_currency(gate.newest_published_engine(_repo(tmp_path, PINNED, NEWER, NEWEST))) == 1


@needs_sh
def test_a_tag_with_no_release_is_not_published(tmp_path: Path, gh_stub: GhStub) -> None:
    """A tag burned before its release was created has nothing to publish. gh says "release not found"."""
    gh_stub.publish(PINNED)
    assert gate.newest_published_engine(_repo(tmp_path, PINNED, NEWER)) == REQUIRED_ENGINE_VERSION


@needs_sh
@pytest.mark.parametrize(
    ("break_gh", "needle"),
    [
        (lambda stub: stub.fail(NEWER, "HTTP 401: Bad credentials"), "Bad credentials"),
        (lambda stub: stub.answer(NEWER, "not json"), "unparseable"),
        (lambda stub: stub.answer(NEWER, "{}"), "isDraft"),
    ],
    ids=["auth-failure", "not-json", "no-isdraft"],
)
def test_a_gh_failure_keeps_the_gate_red(tmp_path: Path, gh_stub: GhStub, capsys, break_gh, needle: str) -> None:
    """The older published pin must not stand in for an answer gh never gave."""
    gh_stub.publish(PINNED)
    break_gh(gh_stub)
    newest = gate.newest_published_engine(_repo(tmp_path, PINNED, NEWER))
    assert newest is gate._TAGS_UNAVAILABLE
    assert gate.check_pin_currency(newest) == 2
    err = capsys.readouterr().err
    assert needle in err and NEWER in err and "failed gate" in err


def test_a_missing_gh_keeps_the_gate_red(tmp_path: Path, monkeypatch, capsys) -> None:
    repo = _repo(tmp_path, PINNED)
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if cmd[0] == "gh":
            raise FileNotFoundError("gh")
        return real_run(cmd, *args, **kwargs)

    setattr_in(monkeypatch, gate, "subprocess.run", run)
    assert gate.check_pin_currency(gate.newest_published_engine(repo)) == 2
    assert "could not invoke" in capsys.readouterr().err


@needs_sh
def test_a_run_of_unpublished_tags_is_unverifiable(tmp_path: Path, gh_stub: GhStub, capsys) -> None:
    """A wrong repository answers "release not found" for every tag; the walk must not reach an old one."""
    tags = [f"engine-service-v0.2.{n}" for n in range(gate._PUBLICATION_WALK_LIMIT + 1)]
    gh_stub.publish(tags[0])
    gh_stub.draft(tags[-1])
    newest = gate.newest_published_engine(_repo(tmp_path, *tags))
    assert newest is gate._TAGS_UNAVAILABLE
    assert len(gh_stub.asked()) == gate._PUBLICATION_WALK_LIMIT
    limit = gate._PUBLICATION_WALK_LIMIT
    assert f"none of the {limit} tags from {tags[-1]} down is published: 1 draft, {limit - 1} with no release" in (
        capsys.readouterr().err
    )


@needs_sh
def test_the_walk_names_each_newer_tag_it_passed_over(tmp_path: Path, gh_stub: GhStub, capsys) -> None:
    """A green pin check over a newer tag says so: the operator may expect that tag to be out."""
    gh_stub.publish(PINNED)
    gh_stub.draft(NEWER)
    assert gate.newest_published_engine(_repo(tmp_path, PINNED, NEWER, NEWEST)) == REQUIRED_ENGINE_VERSION
    err = capsys.readouterr().err
    assert f"passed over {NEWEST} (no release)" in err and f"passed over {NEWER} (draft)" in err
    assert f"passed over {PINNED}" not in err


@needs_sh
def test_no_published_tag_at_all_fails_closed(tmp_path: Path, gh_stub: GhStub, capsys) -> None:
    gh_stub.draft(PINNED)
    newest = gate.newest_published_engine(_repo(tmp_path, PINNED))
    assert newest is None
    assert gate.check_pin_currency(newest) == 2
    assert "published" in capsys.readouterr().err


@needs_sh
def test_newest_published_engine_parses_the_tag_namespace(tmp_path: Path, gh_stub: GhStub) -> None:
    """Hermetic: the parser takes "0.1.56", not "engine-service-v0.1.56"; a shallow
    CI clone has no tags, so this builds its own repo (nexus-dhs30)."""
    tags = ("engine-service-v0.1.9", "engine-service-v0.1.56", "engine-service-v0.1.7")
    gh_stub.publish(*tags)
    repo = _repo(tmp_path, *tags, "v9.9.9", "not-an-engine-tag")
    assert gate.newest_published_engine(repo_root=repo) == (0, 1, 56)  # numeric max, non-engine tags ignored
    assert gate.newest_engine_tag(repo_root=repo) == (0, 1, 56)


@needs_sh
def test_newest_engine_tag_reads_git_only(tmp_path: Path, gh_stub: GhStub) -> None:
    """Existence, not publication: a draft's tag counts and gh is never asked."""
    gh_stub.draft(NEWER)
    assert gate.newest_engine_tag(_repo(tmp_path, PINNED, NEWER))[2] == REQUIRED_ENGINE_VERSION[2] + 1
    assert gh_stub.asked() == []


def test_newest_engine_tag_reads_real_tags() -> None:
    """Reads THIS repo's tags. A shallow CI clone has none, and must then answer ``None``, not a version."""
    listed = subprocess.run(["git", "-C", str(Path(__file__).resolve().parents[2]), "tag", "-l", "engine-service-v*"],
                            check=True, capture_output=True, text=True, timeout=30).stdout.split()
    newest = gate.newest_engine_tag()
    assert newest >= (0, 1, 52) if listed else newest is None


# ── The previous published engine: the DATA EFFECT range (nexus-iu43o) ──────


@needs_sh
def test_the_previous_engine_is_the_previous_published_one(tmp_path: Path, gh_stub: GhStub) -> None:
    """The cloud runs a published engine, so a successor of a failed candidate ranges from the last published tag."""
    gh_stub.publish("engine-service-v0.1.218")
    gh_stub.draft("engine-service-v1.0.0")
    repo = _repo(tmp_path, "engine-service-v0.1.218", "engine-service-v1.0.0", "engine-service-v1.0.1")
    assert gate._previous_engine_tag("engine-service-v1.0.1", repo) == "engine-service-v0.1.218"


def test_git_unable_to_list_the_tags_is_cannot_verify(tmp_path: Path, monkeypatch, capsys) -> None:
    """No repository, so ``git tag -l`` fails. NOT-APPLICABLE here would be a pass."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    bare = tmp_path / "not-a-checkout"
    bare.mkdir()
    assert gate.check_data_effect_relay(NEWER, bare) == 2
    captured = capsys.readouterr()
    assert "CANNOT VERIFY: git could not list the engine tags" in captured.err
    assert "NOT-APPLICABLE" not in captured.out


@needs_sh
def test_an_unreadable_previous_engine_is_cannot_verify(tmp_path: Path, gh_stub: GhStub, capsys) -> None:
    """Never NOT-APPLICABLE: that is a pass."""
    gh_stub.fail("engine-service-v0.1.1", "HTTP 502: Bad Gateway")
    repo = _repo(tmp_path, "engine-service-v0.1.1", "engine-service-v0.1.2")
    assert gate.check_data_effect_relay("engine-service-v0.1.2", repo) == 2
    captured = capsys.readouterr()
    assert "CANNOT VERIFY" in captured.err and "Bad Gateway" in captured.err
    assert "NOT-APPLICABLE" not in captured.out


class TestCheckDataEffectRelay:
    """Direct tests for check_data_effect_relay / _previous_engine_tag
    against a REAL, small, synthetic git repo (never this checkout) --
    the same fixture shape list_data_effects' own tests use."""

    @pytest.fixture(autouse=True)
    def _every_tag_is_published(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The relay cases are about the range: answer at the publication seam, so they need no shell."""
        monkeypatch.setattr(gate, "_release_view", lambda tag, fields, root: ({"isDraft": False}, ""))

    @staticmethod
    def _git(repo, *args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    @pytest.fixture
    def two_tag_repo(self, tmp_path):
        """v1 = engine-service-v0.1.1 (one additive changeset), v2 =
        engine-service-v0.1.2 (gains one data-effecting DELETE, no DATA
        EFFECT: line yet -- the fixture's job is to give the relay check
        something real to refuse, pass, or skip on)."""
        repo = tmp_path / "repo"
        changelog_dir = repo / "service" / "src" / "main" / "resources" / "db" / "changelog"
        changelog_dir.mkdir(parents=True)
        self._git(repo, "init", "-q")
        self._git(repo, "config", "user.email", "t@t")
        self._git(repo, "config", "user.name", "t")

        master_tmpl = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<databaseChangeLog\n'
            '    xmlns="http://www.liquibase.org/xml/ns/dbchangelog"\n'
            '    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
            '    xsi:schemaLocation="http://www.liquibase.org/xml/ns/dbchangelog '
            'http://www.liquibase.org/xml/ns/dbchangelog/dbchangelog-4.4.xsd">\n'
            '{includes}\n</databaseChangeLog>\n'
        )

        def _cs(body: str) -> str:
            return (
                '<?xml version="1.0" encoding="UTF-8"?>\n<databaseChangeLog\n'
                '    xmlns="http://www.liquibase.org/xml/ns/dbchangelog"\n'
                '    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
                '    xsi:schemaLocation="http://www.liquibase.org/xml/ns/dbchangelog '
                'http://www.liquibase.org/xml/ns/dbchangelog/dbchangelog-4.4.xsd">\n'
                f"{body}\n</databaseChangeLog>\n"
            )

        (changelog_dir / "a.xml").write_text(_cs(
            '    <changeSet id="a-1" author="t"><comment>Additive.</comment>\n'
            '        <sql splitStatements="true">CREATE TABLE nexus.widgets (id int);</sql>\n'
            "    </changeSet>"
        ))
        (changelog_dir / "db.changelog-master.xml").write_text(
            master_tmpl.format(includes='    <include file="a.xml"/>')
        )
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-q", "-m", "v1")
        self._git(repo, "tag", "engine-service-v0.1.1")

        (changelog_dir / "a.xml").write_text(_cs(
            '    <changeSet id="a-1" author="t"><comment>Additive.</comment>\n'
            '        <sql splitStatements="true">CREATE TABLE nexus.widgets (id int);</sql>\n'
            "    </changeSet>\n"
            '    <changeSet id="a-2" author="t"><comment>Deletes stale widgets.</comment>\n'
            '        <sql splitStatements="true">DELETE FROM nexus.widgets WHERE stale = true;</sql>\n'
            "    </changeSet>"
        ))
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-q", "-m", "v2")
        self._git(repo, "tag", "engine-service-v0.1.2")
        return repo

    def test_previous_engine_tag_finds_the_immediately_older_tag(self, two_tag_repo) -> None:
        assert gate._previous_engine_tag("engine-service-v0.1.2", two_tag_repo) == "engine-service-v0.1.1"

    def test_previous_engine_tag_is_none_for_the_oldest_tag(self, two_tag_repo) -> None:
        assert gate._previous_engine_tag("engine-service-v0.1.1", two_tag_repo) is None

    def test_refuses_when_never_recorded(self, two_tag_repo, capsys) -> None:
        rc = gate.check_data_effect_relay("engine-service-v0.1.2", two_tag_repo)
        assert rc == 1
        assert "REFUSED" in capsys.readouterr().err

    def test_passes_once_recorded(self, two_tag_repo, capsys) -> None:
        _data_effects_module = gate._data_effects
        _data_effects_module.record_relay_attestation(
            "engine-service-v0.1.1", "engine-service-v0.1.2", repo_root=two_tag_repo
        )
        rc = gate.check_data_effect_relay("engine-service-v0.1.2", two_tag_repo)
        assert rc == 0
        assert "RELAY ATTESTATION OK" in capsys.readouterr().out

    def test_not_applicable_for_the_oldest_tag(self, two_tag_repo, capsys) -> None:
        rc = gate.check_data_effect_relay("engine-service-v0.1.1", two_tag_repo)
        assert rc == 0
        assert "NOT-APPLICABLE" in capsys.readouterr().out

    def test_a_tag_not_cut_yet_is_cannot_verify_not_a_traceback(self, two_tag_repo, capsys) -> None:
        """Run before the tag exists (the engine-release skill's pre-tag pass), the range's
        upper end resolves to nothing; that is exit 2 with the reason, never a RuntimeError."""
        rc = gate.check_data_effect_relay("engine-service-v0.1.3", two_tag_repo)
        assert rc == 2
        err = capsys.readouterr().err
        assert "CANNOT VERIFY" in err and "engine-service-v0.1.3" in err and "not a tag" in err
