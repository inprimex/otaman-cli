"""program-creation-one-door 1.4 — an existing specs checkout is REGISTERED.

"An answer naming an existing specs checkout registers it rather than creating a
new one."

Measured before writing: the four write paths a creation run takes through a specs
directory are each already guarded —

    ensure_git_repo        returns early when `.git` exists          git_init.py:44
    initial_commit         returns early when HEAD resolves          git_init.py:78
    create_gitignore       returns early when the file exists        git_init.py:59
    init_agents_structure  reports "already initialized"             runner.py:783

— so the clause is substantially SATISFIED in the code and entirely UNGUARDED by
tests. That is the gap this file closes: behaviour nobody asserts is behaviour that
regresses, and these four guards are exactly the kind that a refactor drops silently
(destructive-flag-safety #299 was three writes falling out of a guard's coverage
because a receiver shape changed).

The risk being pinned is concrete: a user answers with the path to a real specs repo
that has history, a README and a .gitignore. Creation must add platform.yaml and
.agents/ to it and leave everything else alone — no second `git init`, no "initial"
commit on top of existing history, no overwritten .gitignore.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from otaman_cli.onboard.program_init.git_init import (
    create_gitignore,
    ensure_git_repo,
    initial_commit,
)


def _real_checkout(path: Path) -> str:
    """A git repo with history, a README and its own .gitignore."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)
    (path / "README.md").write_text("the operator's own repo\n", encoding="utf-8")
    (path / ".gitignore").write_text("# theirs\n*.log\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "their work"], check=True)
    head = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    )
    return head.stdout.strip()


class TestAnExistingCheckoutIsNotReCreated:
    def test_git_init_is_not_re_run(self, tmp_path, monkeypatch):
        """Asserted by observing that no git subprocess runs at all.

        Deliberately NOT "history survives": `git init` on an existing repo is
        idempotent in git itself ("Reinitialized existing Git repository") and keeps
        every commit, so a history assertion passes with the early return deleted —
        it did, when I first wrote this. The early return is therefore clarity, not
        safety, and the only thing it actually controls is whether the subprocess is
        attempted. That is what this pins.
        """
        repo = tmp_path / "demo-specs"
        head = _real_checkout(repo)
        calls: list[list[str]] = []
        monkeypatch.setattr(
            "otaman_cli.onboard.program_init.git_init._run_git",
            lambda args, cwd: calls.append(args) or (0, "", ""),
        )

        assert ensure_git_repo(repo) is None
        assert calls == [], f"git was invoked on an existing repo: {calls}"

        # and the history is intact, which git's own idempotence also guarantees
        now = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert now == head

    def test_no_second_initial_commit_on_existing_history(self, tmp_path):
        """The one with teeth: an 'initial commit' landing on top of a real repo's
        history is a write into someone else's work."""
        repo = tmp_path / "demo-specs"
        head = _real_checkout(repo)

        assert initial_commit(repo, "demo", {}) is None
        log = subprocess.run(
            ["git", "-C", str(repo), "log", "--oneline"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert log.count("\n") == 1, f"a commit was added: {log}"
        assert (
            subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            == head
        )

    def test_their_gitignore_is_not_overwritten(self, tmp_path):
        repo = tmp_path / "demo-specs"
        _real_checkout(repo)

        create_gitignore(repo)

        assert (repo / ".gitignore").read_text() == "# theirs\n*.log\n"

    def test_their_files_survive(self, tmp_path):
        repo = tmp_path / "demo-specs"
        _real_checkout(repo)

        ensure_git_repo(repo)
        create_gitignore(repo)
        initial_commit(repo, "demo", {})

        assert (repo / "README.md").read_text() == "the operator's own repo\n"


class TestAFreshDirectoryIsStillCreated:
    """The control. Guards that refuse everything would make creation impossible,
    and the tests above could not tell the difference."""

    def test_a_bare_directory_becomes_a_repo_with_a_first_commit(self, tmp_path):
        fresh = tmp_path / "new-specs"
        fresh.mkdir()
        (fresh / "platform.yaml").write_text("project: demo\nversion: '1.0'\n", encoding="utf-8")

        assert ensure_git_repo(fresh) is None
        assert (fresh / ".git").is_dir(), "git init did not run on a fresh directory"
        create_gitignore(fresh)
        assert (fresh / ".gitignore").is_file()
        subprocess.run(["git", "-C", str(fresh), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(fresh), "config", "user.name", "t"], check=True)

        assert initial_commit(fresh, "demo", {}) is None
        log = subprocess.run(
            ["git", "-C", str(fresh), "log", "--oneline"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert log.strip(), "no initial commit was made on a fresh repo"


pytestmark = pytest.mark.skipif(
    subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
    reason="needs git",
)
