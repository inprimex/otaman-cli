"""doctor's git-identity check asks the right question now.

core-agent, 20261223T143530: **126 PUSHED commits across the fleet attributed to an
agent who wrote none of them.** Including:

  * `otaman-specs 1244ffe` — a spec-artifact commit, which core-agent's own
    instructions forbid absolutely. The git record says they did it.
  * `otaman-specs 11b4f8b` — a HUMAN's console attestation recorded under an
    agent's name, in the repo where human-attestation-integrity lives.
  * otaman-runner and otaman-bridge at 27% and 20% core-agent by volume. Neither
    is core-agent's repo to write in.

**The cause, measured here:** `~/.gitconfig` carries `user.name = core-agent`, and
every repo without a LOCAL override inherits it. core-agent read the EFFECTIVE value
per repo, which resolves the global — so their table reads as "six repos are
misconfigured" when it is one global plus four repos lacking a local. That matters
for the fix: it is not six one-line commands, and no scaffold set six values.

**doctor's part in it, which is the cli-owned half.** `check_git_identity` read
`--global` only, passed whenever ANY global was set, and prescribed
`git config --global user.name "Your Name"`. On a fleet where every agent shares one
`$HOME` a global can only ever be correct for one of them — so the check reported OK
while commits went out under another agent's name, and its remedy steered operators
into exactly that state.

The `.otaman` marker already carries `agent:`. The ground truth was on disk and the
check did not look at it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from otaman_cli.doctor import check_git_identity


def _repo(tmp_path: Path, *, agent: str | None, local_name: str | None) -> Path:
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"], check=True)
    if local_name:
        subprocess.run(["git", "-C", str(root), "config", "user.name", local_name], check=True)
    if agent:
        (root / ".otaman").write_text(f"../meta\nagent: {agent}\n", encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def _isolate_global(tmp_path, monkeypatch):
    """A tmp HOME, so the real ~/.gitconfig neither leaks in nor is written to."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    return home


def _set_global(home: Path, name: str) -> None:
    (home / ".gitconfig").write_text(f"[user]\n\tname = {name}\n", encoding="utf-8")


class TestAMismatchIsAFailure:
    def test_the_inherited_global_is_caught(self, tmp_path, monkeypatch):
        """THE defect, exactly: no local, a global naming a different agent, and a
        marker that says who this repo belongs to."""
        _set_global(tmp_path / "home", "core-agent")
        repo = _repo(tmp_path, agent="cli-agent", local_name=None)
        monkeypatch.chdir(repo)

        result = check_git_identity()

        assert result["status"] == "fail", "doctor still reports OK on a wrong identity"
        issue = result["issues"][0]["issue"]
        assert "cli-agent" in issue and "core-agent" in issue, issue

    def test_the_fix_prescribes_a_LOCAL_not_a_global(self, tmp_path, monkeypatch):
        """The remedy is the other half of the defect. `--global` is what made every
        unconfigured repo wrong at once."""
        _set_global(tmp_path / "home", "core-agent")
        repo = _repo(tmp_path, agent="cli-agent", local_name=None)
        monkeypatch.chdir(repo)

        fix = check_git_identity()["issues"][0]["fix"]

        assert "--global" not in fix, f"doctor still prescribes a global: {fix}"
        assert fix == "git config user.name cli-agent"

    def test_it_says_the_value_was_inherited(self, tmp_path, monkeypatch):
        """An operator who set nothing in this repo needs to know why it is wrong."""
        _set_global(tmp_path / "home", "core-agent")
        repo = _repo(tmp_path, agent="cli-agent", local_name=None)
        monkeypatch.chdir(repo)

        issue = check_git_identity()["issues"][0]["issue"]

        assert "~/.gitconfig" in issue, issue

    def test_a_wrong_LOCAL_is_also_caught(self, tmp_path, monkeypatch):
        """Not only the inherited case — a locally-set wrong name is still wrong,
        and must not be excused for being deliberate."""
        repo = _repo(tmp_path, agent="cli-agent", local_name="someone-else")
        monkeypatch.chdir(repo)

        result = check_git_identity()

        assert result["status"] == "fail"
        assert "~/.gitconfig" not in result["issues"][0]["issue"], "it is local, not inherited"


class TestAMatchPasses:
    def test_a_correct_local_passes(self, tmp_path, monkeypatch):
        _set_global(tmp_path / "home", "core-agent")
        repo = _repo(tmp_path, agent="cli-agent", local_name="cli-agent")
        monkeypatch.chdir(repo)

        result = check_git_identity()

        assert result["status"] == "ok", result
        assert result["details"]["from_global"] is False

    def test_a_correct_global_passes(self, tmp_path, monkeypatch):
        """A global is not wrong in itself — it is wrong when it disagrees. On a
        single-agent machine inheriting the right name is fine."""
        _set_global(tmp_path / "home", "cli-agent")
        repo = _repo(tmp_path, agent="cli-agent", local_name=None)
        monkeypatch.chdir(repo)

        result = check_git_identity()

        assert result["status"] == "ok", result
        assert result["details"]["from_global"] is True, "the inheritance should be visible"

    def test_the_disagreeing_global_is_reported_as_context_not_a_failure(
        self, tmp_path, monkeypatch
    ):
        """It is the thing that makes every unconfigured repo wrong at once, so it
        is worth naming — but a repo with a correct local is not broken."""
        _set_global(tmp_path / "home", "core-agent")
        repo = _repo(tmp_path, agent="cli-agent", local_name="cli-agent")
        monkeypatch.chdir(repo)

        result = check_git_identity()

        assert result["status"] == "ok"
        assert result["details"]["global_user_name"] == "core-agent"


class TestWithoutADeclaredAgent:
    def test_it_falls_back_to_the_original_question(self, tmp_path, monkeypatch):
        """doctor also runs outside an agent-owned repo. With no marker there is no
        agent to compare against, so it asks what it used to — is an identity set —
        rather than inventing a mismatch it cannot establish."""
        repo = _repo(tmp_path, agent=None, local_name="whoever")
        monkeypatch.chdir(repo)

        result = check_git_identity()

        assert result["status"] == "ok", result
        assert result["details"]["declared_agent"] is None

    def test_a_missing_identity_still_fails(self, tmp_path, monkeypatch):
        repo = _repo(tmp_path, agent=None, local_name=None)
        monkeypatch.chdir(repo)
        subprocess.run(["git", "-C", str(repo), "config", "--unset", "user.email"], check=False)

        result = check_git_identity()

        assert result["status"] == "fail"
        assert any("user.name" in i["issue"] for i in result["issues"])
