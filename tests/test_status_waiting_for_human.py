"""session-watchdog 4.1 — a wait for a human is not STALE.

A night of waiting is the main case of the feature and must not look like a dead
agent. Records are written as the otaman-plugin hook writes them, and the
surfaces are run for real.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from otaman_cli.commands.doctor import _check_stale_presence
from otaman_cli.console.home import _fleet

AGES = {"fresh": (timedelta(minutes=1), "1m"), "night": (timedelta(hours=9), "9h")}
REASONS = [None, "usage limit"]


def _record(
    root: Path,
    agent: str,
    age: timedelta,
    *,
    state: str = "waiting",
    blocked_by: str | None = "human",
    reason: str | None = None,
) -> None:
    stamp = (datetime.now(timezone.utc) - age).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = (
        f"agent: {agent}\nstate: {state}\ntask: the same task\nchange: null\noutcome: null\n"
        f"blocked_by: {blocked_by or 'null'}\nsince: '{stamp}'\nupdated_at: '{stamp}'\n"
    )
    if reason:
        text += f"reason: {reason}\n"
    (root / ".agents" / "status" / f"{agent}.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    program = tmp_path / "program"
    (program / ".agents" / "status").mkdir(parents=True)
    (program / ".agents" / "bus" / "active").mkdir(parents=True)
    (program / "platform.yaml").write_text(
        "project: demo\nrepos:\n  - {name: web, path: ./web, owner: web-agent}\n",
        encoding="utf-8",
    )
    return program


def _otaman(root: Path, *args: str) -> str:
    home = root.parent / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        OTAMAN_ROOT=str(root),
        OTAMAN_TEST_MODE="1",
        OTAMAN_AGENT="web-agent",
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
        PYTHONIOENCODING="utf-8",
        NO_COLOR="1",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def _line(out: str, needle: str) -> str:
    found = [line for line in out.splitlines() if needle in line]
    assert found, out
    return found[0]


@pytest.mark.parametrize("age", AGES, ids=list(AGES))
@pytest.mark.parametrize("reason", REASONS, ids=["no-reason", "reason"])
def test_status_shows_who_is_awaited_and_why(root: Path, age: str, reason: str | None):
    _record(root, "web-agent", AGES[age][0], reason=reason)
    out = _otaman(root, "status")
    row = _line(out, "web-agent ")
    assert " waiting " in row
    assert f" {AGES[age][1]} " in row
    assert "blocked by human" in row
    assert "the same task" in row
    assert ("usage limit" in row) is bool(reason)
    assert "STALE" not in out
    assert "Waiting: 1" in out


@pytest.mark.parametrize("age", AGES, ids=list(AGES))
@pytest.mark.parametrize("reason", REASONS, ids=["no-reason", "reason"])
def test_status_json(root: Path, age: str, reason: str | None):
    _record(root, "web-agent", AGES[age][0], reason=reason)
    row = json.loads(_otaman(root, "status", "--json"))["agents"][0]
    assert row["stale"] is False
    assert row["rendered_state"] == "waiting"
    assert row["blocked_by"] == "human"
    assert row.get("reason") == reason


@pytest.mark.parametrize("age", AGES, ids=list(AGES))
@pytest.mark.parametrize("reason", REASONS, ids=["no-reason", "reason"])
def test_check_shows_who_is_awaited_and_why(root: Path, age: str, reason: str | None):
    _record(root, "web-agent", AGES[age][0], reason=reason)
    row = _line(_otaman(root, "check"), "Fleet:")
    assert "web-agent waiting" in row
    assert AGES[age][1] in row
    assert "blocked by human" in row
    assert "the same task" in row
    assert ("usage limit" in row) is bool(reason)
    assert "STALE" not in row


@pytest.mark.parametrize("age", AGES, ids=list(AGES))
@pytest.mark.parametrize("reason", REASONS, ids=["no-reason", "reason"])
def test_doctor_and_console_do_not_call_it_stale(root: Path, age: str, reason: str | None):
    _record(root, "web-agent", AGES[age][0], reason=reason)
    assert _check_stale_presence(root)["stale"] == []
    assert _fleet(SimpleNamespace(root=root)) == ({"waiting": 1}, True)


@pytest.mark.parametrize(
    "state,blocked_by",
    [("waiting", None), ("waiting", "core-agent"), ("working", "human")],
)
def test_other_old_records_are_still_stale(root: Path, state: str, blocked_by: str | None):
    _record(root, "web-agent", AGES["night"][0], state=state, blocked_by=blocked_by)
    assert "STALE: 1" in _otaman(root, "status")
    assert "web-agent STALE" in _otaman(root, "check")
    assert [s["agent"] for s in _check_stale_presence(root)["stale"]] == ["web-agent"]
    assert _fleet(SimpleNamespace(root=root)) == ({"STALE": 1}, True)


def test_reason_cannot_drive_the_terminal(root: Path):
    _record(root, "web-agent", AGES["fresh"][0], reason='"boom\\e[2J"')
    for command in ("status", "check"):
        out = _otaman(root, command)
        assert "boom [2J" in out
        assert "\x1b[2J" not in out


def test_the_reason_ends_with_the_wait(root: Path):
    _record(root, "web-agent", AGES["fresh"][0], reason="usage limit")
    _otaman(root, "set-status", "working", "--task", "next")
    record = (root / ".agents" / "status" / "web-agent.yaml").read_text(encoding="utf-8")
    assert "reason" not in record
    assert "usage limit" not in _otaman(root, "status")
