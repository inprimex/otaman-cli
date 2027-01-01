"""`project add` then `project remove` leaves no trace (project-add-and-delete-remote 2.1)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_cli.project._platform import append_repo_in_file, remove_repo_from_file

_PATH = os.pathsep.join(p for p in sys.path if p)

_LONG = (
    "source ~/.nvm/nvm.sh && OTAMAN_AGENT=app-agent claude --continue --plugin-dir "
    "~/.otaman/otaman-plugin-tree || OTAMAN_AGENT=app-agent claude /otaman:check"
)

PLATFORM = f"""# a comment at the top
project: demo
version: "1.0"

repos:
  # the application
  - name: app
    path: ../app
    owner: app-agent
    description: "A description long enough that a default dump would fold it on to a second line"
    launch:
      commands:
        - "{_LONG}"

  - name: web
    path: ../web
    owner: web-agent

# what follows the list
standards:
  lint: true
"""


def _write(root: Path, text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "platform.yaml"
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_add_then_remove_restores_the_file_byte_for_byte(tmp_path, newline):
    original = PLATFORM.replace("\n", newline)
    path = _write(tmp_path, original)
    append_repo_in_file(tmp_path, {"name": "scratch", "path": "../scratch", "owner": "app-agent"})
    added = path.read_bytes().decode()
    assert "name: scratch" in added and added.replace("\r\n", "").count("\r") == 0
    assert remove_repo_from_file(tmp_path, "scratch")
    assert path.read_bytes().decode() == original


def test_remove_takes_only_that_entry(tmp_path):
    path = _write(tmp_path, PLATFORM)
    assert remove_repo_from_file(tmp_path, "app")
    start = PLATFORM.index("  - name: app")
    end = PLATFORM.index("\n  - name: web")
    assert path.read_text(encoding="utf-8") == PLATFORM[:start] + PLATFORM[end:]


def test_removing_the_last_entry_keeps_the_next_section_comment(tmp_path):
    path = _write(tmp_path, PLATFORM)
    assert remove_repo_from_file(tmp_path, "web")
    assert "\n\n# what follows the list\nstandards:" in path.read_text(encoding="utf-8")


def test_an_empty_list_round_trips(tmp_path):
    path = _write(tmp_path, "project: demo\nrepos: []\n")
    append_repo_in_file(tmp_path, {"name": "a", "path": "../a", "owner": "x"})
    assert remove_repo_from_file(tmp_path, "a")
    assert path.read_text(encoding="utf-8") == "project: demo\nrepos: []\n"


def test_real_commands_leave_no_trace(tmp_path):
    meta = tmp_path / "demo-meta"
    (meta / ".agents" / "bus" / "active").mkdir(parents=True)
    (meta / ".agents" / "agents.yaml").write_text(
        "agents:\n  - name: app-agent\n  - name: web-agent\n", encoding="utf-8"
    )
    _write(meta, PLATFORM)
    for repo in ("app", "web"):
        (tmp_path / repo / ".git").mkdir(parents=True)
    env = dict(os.environ) | {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "OTAMAN_ROOT": str(meta),
        "OTAMAN_TEST_MODE": "1",
        "PYTHONPATH": _PATH,
        "PYTHONIOENCODING": "utf-8",
    }

    def run(*argv):
        result = subprocess.run(
            [sys.executable, "-m", "otaman_cli.main", *argv],
            cwd=meta,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def naming_it():
        return sorted(
            p.relative_to(tmp_path).as_posix()
            for p in tmp_path.rglob("*")
            if p.name in ("platform.yaml", "agents.yaml", "ownership.json", "CLAUDE.local.md")
            and p.parent.name != "gate-scratch"
            and "gate-scratch" in p.read_text(encoding="utf-8")
        )

    run("init", "--update")
    before = (meta / "platform.yaml").read_bytes()
    run("project", "add", "gate-scratch", "--owner", "app-agent")
    assert naming_it(), "control: add must name the repo somewhere"
    run("project", "remove", "gate-scratch")
    assert (meta / "platform.yaml").read_bytes() == before
    assert naming_it() == []
