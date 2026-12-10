"""no-silent-success conformance for `otaman status` — a zero over rows nobody
wrote is not a census.

`.agents/status/` stopped being tracked (ruling 20261210T080017, otaman-meta
#27). While it was tracked every registered identity always had a row — a
seven-week-old one if nothing else — so the table was complete by accident and
`Blocked: 0` was a true statement about the fleet. With rows absent until an
agent calls set-status, a roster of 17 renders as 3 rows and a rollup that reads
as a census of all 17.

Measured on the live program at 2026-12-10T12:53Z before the fix: 3 rows,
17 registered, footer `Blocked: 0   Waiting: 0   Working: 1   Idle: 2`, and the
14 silent identities rendered as nothing at all.

The requirement being conformed to names this surface: "A health or status
surface (doctor, status, check, CI summaries) SHALL render OK only for checks it
actually performed... never as OK and never as silence."
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from otaman_cli.commands.status_cluster import cmd_status

ROSTER = ["cli-agent", "core-agent", "plugin-agent", "spec-agent", "deploy-agent"]


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "prog"
    (root / ".agents" / "status").mkdir(parents=True)
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    (root / ".agents" / "agents.yaml").write_text(
        yaml.safe_dump({"agents": [{"name": a} for a in ROSTER]}), encoding="utf-8"
    )
    monkeypatch.chdir(root)
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.delenv("OTAMAN_SESSION_MODE", raising=False)
    return root


def _row(root: Path, agent: str, state: str = "idle") -> None:
    (root / ".agents" / "status" / f"{agent}.yaml").write_text(
        yaml.safe_dump(
            {
                "agent": agent,
                "state": state,
                "task": None,
                "change": None,
                "outcome": None,
                "blocked_by": None,
                "since": "2026-12-10T12:00:00Z",
                "updated_at": "2026-12-10T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )


def test_a_silent_identity_is_counted_as_unknown_not_omitted(program: Path, capsys):
    _row(program, "cli-agent")

    cmd_status([])

    out = capsys.readouterr().out
    assert "UNKNOWN: 4" in out, "the rollup read as a census of the whole roster"
    assert "4 of 5 in .agents/agents.yaml have no status row" in out


def test_the_silent_identities_are_named(program: Path, capsys):
    """A count alone tells the operator something is missing without telling
    them what — the same gap the STALE row text already closes for records."""
    _row(program, "cli-agent")

    cmd_status([])

    out = capsys.readouterr().out
    for agent in ("core-agent", "plugin-agent", "spec-agent", "deploy-agent"):
        assert agent in out


def test_unknown_is_never_folded_into_idle(program: Path, capsys):
    """The defect's precise shape: an unmeasured identity must not inflate a
    state nobody reported."""
    _row(program, "cli-agent", state="idle")

    cmd_status([])

    out = capsys.readouterr().out
    assert "Idle: 1" in out
    assert "Idle: 5" not in out


def test_a_complete_roster_says_nothing_extra(program: Path, capsys):
    """No nagging when the fleet is fully reported — the line exists to mark an
    absence, so with no absence there is nothing to mark."""
    for agent in ROSTER:
        _row(program, agent)

    cmd_status([])

    out = capsys.readouterr().out
    assert "UNKNOWN" not in out
    assert "no status row" not in out


def test_an_unreadable_roster_says_so_instead_of_claiming_zero(
    program: Path, capsys, monkeypatch: pytest.MonkeyPatch
):
    """no-silent-success clause 2 at the second level: "0 are silent" and "we
    could not read the roster" are different facts, and the second must not
    render as the first."""
    _row(program, "cli-agent")
    (program / ".agents" / "agents.yaml").write_text("", encoding="utf-8")

    cmd_status([])

    out = capsys.readouterr().out
    assert "UNKNOWN" not in out, "claimed a census it could not compute"
    assert "agents.yaml" in out
    assert "cover only the rows on disk" in out


def test_an_empty_status_dir_reports_the_roster_size(program: Path, capsys):
    """The extreme case of the same defect: "No agents reporting status yet" is
    true and tells the reader nothing about how many that is."""
    cmd_status([])

    out = capsys.readouterr().out
    assert "No agents reporting status yet." in out
    assert "All 5 of 5 in .agents/agents.yaml have no status row" in out


def test_the_json_surface_carries_the_same_fact(program: Path, capsys):
    """A consumer reading only `agents` would recompute the same false census —
    the reason the stale rule was given a `rendered_state` field rather than
    being left to the table."""
    _row(program, "cli-agent")

    cmd_status(["--json"])

    payload = json.loads(capsys.readouterr().out)
    assert payload["registered_total"] == 5
    assert sorted(payload["registered_without_status"]) == [
        "core-agent",
        "deploy-agent",
        "plugin-agent",
        "spec-agent",
    ]
    assert payload["registry_unavailable"] is None
