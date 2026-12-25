"""`otaman init --update` gives each repo a LOCAL git identity.

Routed to cli on 2026-12-23 (deploy-agent's direction (a)); re-raised by core-agent
20261225T082310 after #325 shipped only the DETECTION half.

The record this closes: **126 pushed commits across the fleet attributed to an agent
who wrote none of them**, because `~/.gitconfig` carries one `user.name` and every
repo without a LOCAL override inherits it. Among them a spec-artifact commit
core-agent's instructions forbid absolutely, and a human's console attestation
recorded under an agent's name.

Self-fixes do not scale — the next scaffolded repo starts wrong again, which is why
the fix belongs in init rather than in seven pairs of hands.

**Only when absent.** An explicit local is a DECISION and init must not overturn it:
otaman-core deliberately carries `inprimex`, a human account identity, and rewriting
that to `core-agent` would be this fix causing the very class it exists to close. An
absent local is a default, and a default inherited from a shared `$HOME` is the
defect. That distinction is the whole design, so most of this file is about it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from otaman_cli.commands.init import _set_local_git_identity


@pytest.fixture(autouse=True)
def _isolate_global(tmp_path, monkeypatch):
    """A tmp HOME so the real ~/.gitconfig is neither read nor written."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = core-agent\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    return home


def _repo(tmp_path: Path, *, local: str | None = None) -> Path:
    d = tmp_path / "repo-a"
    d.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    if local:
        subprocess.run(["git", "-C", str(d), "config", "user.name", local], check=True)
    return d


def _local(d: Path) -> str:
    r = subprocess.run(
        ["git", "-C", str(d), "config", "--local", "--get", "user.name"],
        capture_output=True,
        text=True,
    )
    return r.stdout.strip()


def _effective(d: Path) -> str:
    r = subprocess.run(["git", "-C", str(d), "config", "user.name"], capture_output=True, text=True)
    return r.stdout.strip()


class TestAnInheritedIdentityIsReplaced:
    def test_an_absent_local_is_set_from_the_marker_agent(self, tmp_path, capsys):
        """THE fix. Before: the repo inherits `core-agent` from the shared HOME."""
        repo = _repo(tmp_path)
        assert _effective(repo) == "core-agent", "fixture must start in the broken state"

        _set_local_git_identity(repo, "repo-a", "cli-agent", dry_run=False)

        assert _local(repo) == "cli-agent"
        assert "set to cli-agent" in capsys.readouterr().out

    def test_it_says_the_value_was_inherited(self, tmp_path, capsys):
        """An operator needs to know the repo was wrong, not merely that it changed."""
        repo = _repo(tmp_path)

        _set_local_git_identity(repo, "repo-a", "cli-agent", dry_run=False)

        assert "inherited" in capsys.readouterr().out


class TestAnExplicitLocalIsNeverOverturned:
    def test_a_differing_local_is_left_alone(self, tmp_path):
        """otaman-core's real case: a deliberate human account identity. Rewriting it
        would be this fix committing the class it exists to close."""
        repo = _repo(tmp_path, local="inprimex")

        _set_local_git_identity(repo, "otaman-core", "core-agent", dry_run=False)

        assert _local(repo) == "inprimex", "init overwrote a deliberate local identity"

    def test_the_mismatch_is_named_rather_than_silently_kept(self, tmp_path, capsys):
        """Left as set, but not unmentioned — and it points at doctor for the
        verdict, because a generator is not a judge."""
        repo = _repo(tmp_path, local="inprimex")

        _set_local_git_identity(repo, "otaman-core", "core-agent", dry_run=False)

        out = capsys.readouterr().out
        assert "inprimex" in out and "core-agent" in out, out
        assert "doctor" in out, "the reader is not told where the verdict lives"

    def test_a_matching_local_is_a_no_op(self, tmp_path, capsys):
        repo = _repo(tmp_path, local="cli-agent")

        _set_local_git_identity(repo, "repo-a", "cli-agent", dry_run=False)

        assert _local(repo) == "cli-agent"
        assert capsys.readouterr().out.strip() == "", "a correct repo should be quiet"


class TestItRefusesToActWhereItShouldNot:
    def test_dry_run_writes_nothing(self, tmp_path, capsys):
        repo = _repo(tmp_path)

        _set_local_git_identity(repo, "repo-a", "cli-agent", dry_run=True)

        assert _local(repo) == "", "a dry run set the identity"
        assert "would set" in capsys.readouterr().out

    def test_a_repo_with_no_agent_is_skipped(self, tmp_path):
        """No `agent:` in the marker means no ground truth to write from."""
        repo = _repo(tmp_path)

        _set_local_git_identity(repo, "repo-a", None, dry_run=False)

        assert _local(repo) == ""

    def test_a_non_git_directory_is_skipped(self, tmp_path):
        """init walks declared repos; one may not be a checkout yet."""
        plain = tmp_path / "not-a-repo"
        plain.mkdir()

        _set_local_git_identity(plain, "not-a-repo", "cli-agent", dry_run=False)  # must not raise

        assert not (plain / ".git").exists()


class TestTheWiringNotJustTheHelper:
    """`_cmd_init_update` must actually CALL it.

    Every test above passed with the call removed from init's repo loop — they
    exercise the helper directly, so they prove the behaviour exists and say nothing
    about whether anything invokes it. That is the presence-not-wiring gap this
    suite has been bitten by before, so this drives `--update` end to end.
    """

    @pytest.fixture
    def workspace(self, tmp_path, monkeypatch):
        meta = tmp_path / "meta"
        (meta / ".agents").mkdir(parents=True)
        repo = tmp_path / "repo-a"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (meta / "platform.yaml").write_text(
            "project: demo\nversion: '1.0'\nrepos:\n"
            "  - name: repo-a\n    path: ../repo-a\n    owner: cli-agent\n",
            encoding="utf-8",
        )
        from otaman_cli.commands import init as mod

        monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: meta, raising=False)
        monkeypatch.chdir(meta)
        return meta, repo

    def test_init_update_sets_the_local_identity(self, workspace):
        meta, repo = workspace
        assert _local(repo) == "", "fixture must start with no local"

        from otaman_cli.commands.init import _cmd_init_update

        _cmd_init_update(dry_run=False)

        assert _local(repo) == "cli-agent", (
            "`init --update` wrote the marker but never set the git identity"
        )

    def test_init_update_dry_run_sets_nothing(self, workspace):
        meta, repo = workspace

        from otaman_cli.commands.init import _cmd_init_update

        _cmd_init_update(dry_run=True)

        assert _local(repo) == "", "a dry-run --update set the identity"
