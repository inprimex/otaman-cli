"""A write is never signed by an agent of another program (reported on cli #431).

The real command runs in a child process with its own HOME and two programs.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_cli import signing

_PATH = os.pathsep.join(p for p in sys.path if p)


def _program(home: Path, name: str) -> Path:
    base = home / "orgs" / "acme" / "programs" / name
    meta = base / f"{name}-meta"
    (meta / ".agents" / "bus" / "active").mkdir(parents=True)
    (meta / "platform.yaml").write_text(
        f"project: {name}\nversion: '1'\nrepos:\n"
        f"  - name: {name}-app\n    path: ../{name}-app\n    owner: {name}-agent\n",
        encoding="utf-8",
    )
    (meta / ".agents" / "agents.yaml").write_text(
        f"agents:\n  - name: {name}-agent\n  - name: shared-agent\n", encoding="utf-8"
    )
    repo = base / f"{name}-app"
    repo.mkdir()
    (repo / ".otaman").write_text(f"../{name}-meta\nagent: {name}-agent\n", encoding="utf-8")
    return meta


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    _program(root, "alpha")
    _program(root, "beta")
    return root


def _send(home: Path, *extra: str, cwd: Path | None = None, **env_extra: str):
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("OTAMAN_ROOT", "MAESTRO_ROOT", "OTAMAN_AGENT", "OTAMAN_WORKSPACE")
    }
    env |= {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "OTAMAN_TEST_MODE": "1",
        "PYTHONPATH": _PATH,
        "PYTHONIOENCODING": "utf-8",
    } | env_extra
    result = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", "send", "beta-agent"]
        + ["--subject", "s", "--body", "b", *extra],
        cwd=cwd or home,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    active = home / "orgs" / "acme" / "programs" / "beta" / "beta-meta" / ".agents" / "bus"
    sent = [p.read_text(encoding="utf-8") for p in (active / "active").glob("*.md")]
    return result, sent


def _repo(home: Path, name: str) -> Path:
    return home / "orgs" / "acme" / "programs" / name / f"{name}-app"


def _refused(result, sent):
    assert result.returncode == 1, result.stdout + result.stderr
    assert "refusing to write" in result.stdout + result.stderr
    assert sent == []


@pytest.mark.parametrize("env", [{}, {"OTAMAN_AGENT": "alpha-agent"}], ids=["marker", "env"])
def test_program_flag_from_another_programs_repo_is_refused(home, env):
    _refused(*_send(home, "--program", "beta", cwd=_repo(home, "alpha"), **env))


def test_a_name_both_programs_have_is_still_the_other_programs_agent(home):
    _refused(
        *_send(home, "--program", "beta", cwd=_repo(home, "alpha"), OTAMAN_AGENT="shared-agent")
    )


def test_inherited_root_and_foreign_agent_are_refused(home):
    meta = home / "orgs" / "acme" / "programs" / "beta" / "beta-meta"
    _refused(*_send(home, OTAMAN_ROOT=str(meta), OTAMAN_AGENT="alpha-agent"))


@pytest.mark.parametrize("name", ["alpha-agent", "shared-agent"])
def test_chosen_from_outside_with_an_unattributable_name_is_refused(home, name):
    _refused(*_send(home, "--program", "beta", OTAMAN_AGENT=name))


def test_naming_a_foreign_agent_outright_is_refused(home):
    _refused(*_send(home, "--program", "beta", "--from", "alpha-agent"))


@pytest.mark.parametrize("who", ["beta-agent", "human"])
def test_the_target_programs_identities_can_write(home, who):
    result, sent = _send(home, "--program", "beta", "--from", who, cwd=_repo(home, "alpha"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"from: {who}\n" in sent[0]


def test_inside_the_target_program_nothing_changes(home):
    result, sent = _send(home, cwd=_repo(home, "beta"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "from: beta-agent\n" in sent[0]


@pytest.mark.parametrize(
    ("command", "args", "expected"),
    [
        ("check", ["alpha-agent"], False),
        ("knowledge", ["list"], False),
        ("knowledge", ["add"], True),
        ("blocked", ["--list"], False),
        ("blocked", ["--clear", "x"], True),
        ("approve", [], False),
        ("approve", ["some-proposal"], True),
        ("send", ["x"], True),
    ],
)
def test_which_invocations_write(command, args, expected):
    assert signing.writes(command, args) is expected
