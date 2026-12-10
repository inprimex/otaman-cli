"""dispatch-idempotency-and-terminal-clear 3.1 at the console and doctor surfaces.

The queue the 86%-noise measurement was taken on IS the console's, so wiring the
new retirement reason into `otaman approve` alone would have fixed the surface
nobody was complaining about. Three more filters read the same records:
`list_human_queue`, `list_pending_proposals` and `list_inbox_messages`, plus the
doctor predicate that reports whether a program has a pending proposal at all.

Each is asserted through its real entry point. A test that only checked
`retired_stems` would pass with any of these four still hardcoding the old
single-reason filter, which is exactly how they came to diverge.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from otaman_core.tracker_resolution import (
    HUMAN_ACK_SUFFIX,
    SYSTEM_RESOLUTION_SUFFIX,
    TrackerResolution,
    render_system_resolution,
)

from otaman_cli.console import bus, inbox

LIVE = "20260101T000000-cli-agent-to-human-spec-change-request"
RESOLVED = "20260103T000000-cli-agent-to-human-spec-change-request"


def _request(active: Path, stem: str, subject: str, msg_type: str = "spec-change-request") -> None:
    (active / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: cli-agent\nto: human\npriority: normal\n"
        f"type: {msg_type}\ntimestamp: 2026-01-01T00:00:00Z\nstatus: pending\n---\n\n"
        f"## Subject: {subject}\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "prog"
    active = root / ".agents" / "bus" / "active"
    (active / "acks").mkdir(parents=True)
    root.joinpath("platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.delenv("OTAMAN_ROOT", raising=False)
    _request(active, LIVE, "still live")
    _request(active, RESOLVED, "lifecycle resolved")
    return bus.Program(name="demo", root=root)


def _acks(program) -> Path:
    _, acks = program.bus_paths()
    return acks


def _resolve(program, stem: str = RESOLVED) -> None:
    (_acks(program) / f"{stem}{SYSTEM_RESOLUTION_SUFFIX}").write_text(
        render_system_resolution(
            TrackerResolution(
                change="check-sort", verdict="terminal", evidence="archive/2026-12-01-check-sort"
            )
        ),
        encoding="utf-8",
    )


def _subjects(rows) -> str:
    return " | ".join(str(getattr(r, "subject", "") or "") for r in rows)


# ---------------------------------------------------------------------------
# the three console filters


def test_the_human_queue_hides_a_lifecycle_resolved_row(program):
    before = _subjects(bus.list_human_queue(program))
    assert "lifecycle resolved" in before, "fixture did not reach the queue at all"

    _resolve(program)

    assert "lifecycle resolved" not in _subjects(bus.list_human_queue(program))
    assert "still live" in _subjects(bus.list_human_queue(program))


def test_pending_proposals_hides_a_lifecycle_resolved_row(program):
    before = _subjects(bus.list_pending_proposals(program))
    assert "lifecycle resolved" in before

    _resolve(program)

    assert "lifecycle resolved" not in _subjects(bus.list_pending_proposals(program))
    assert "still live" in _subjects(bus.list_pending_proposals(program))


def test_the_inbox_hides_a_lifecycle_resolved_row(program):
    """The inbox carries the non-decision messages, so it needs its own fixture
    type — a spec-change-request belongs to the queue and never reaches here."""
    active, _ = program.bus_paths()
    _request(active, "20260104T000000-cli-agent-to-human-info", "fyi row", msg_type="info")

    before = _subjects(inbox.list_inbox_messages(program))
    assert "fyi row" in before

    _resolve(program, "20260104T000000-cli-agent-to-human-info")

    assert "fyi row" not in _subjects(inbox.list_inbox_messages(program))


def test_a_human_decision_still_hides_the_row_everywhere(program):
    """The half that already worked — asserted so the change cannot fix the new
    reason by breaking the old one."""
    (_acks(program) / f"{RESOLVED}{HUMAN_ACK_SUFFIX}").write_text("approved\n", encoding="utf-8")

    assert "lifecycle resolved" not in _subjects(bus.list_human_queue(program))
    assert "lifecycle resolved" not in _subjects(bus.list_pending_proposals(program))


def test_a_live_row_survives_every_filter(program):
    _resolve(program)

    assert "still live" in _subjects(bus.list_human_queue(program))
    assert "still live" in _subjects(bus.list_pending_proposals(program))


# ---------------------------------------------------------------------------
# the doctor predicate


def test_doctor_stops_reporting_a_pending_proposal_once_it_is_resolved(program, monkeypatch):
    from otaman_cli.commands import doctor as cmd_doctor

    fn = cmd_doctor._has_pending_proposals
    assert fn(program.root) is True, "fixture did not register as pending"

    _resolve(program)
    (_acks(program) / f"{LIVE}{SYSTEM_RESOLUTION_SUFFIX}").write_text(
        render_system_resolution(
            TrackerResolution(change="x", verdict="satisfied", evidence="changes/x")
        ),
        encoding="utf-8",
    )

    assert fn(program.root) is False, "an archived change still reports a pending proposal"


def test_doctor_still_reports_a_genuinely_pending_proposal(program):
    from otaman_cli.commands import doctor as cmd_doctor

    _resolve(program)

    assert cmd_doctor._has_pending_proposals(program.root) is True
