"""dispatch-idempotency-and-terminal-clear 3.1-3.3 at the `otaman approve` surface.

Behavioural, through `cmd_approve`. The helper module has its own unit tests in
`test_retired_requests.py`; these assert the command actually consults it — a
distinction this repo has been bitten by twice, most recently when a wiring test
asserted on text an upstream validator also emitted.

Fixtures are built in-file rather than imported from a sibling test module: a
cross-test import passes locally and fails CI collection.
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

from otaman_cli.commands.approve import cmd_approve

LIVE = "20260101T000000-cli-agent-to-human-spec-change-request"
DECIDED = "20260102T000000-cli-agent-to-human-spec-change-request"
RESOLVED = "20260103T000000-cli-agent-to-human-spec-change-request"


def _write_request(project: Path, stem: str, subject: str, msg_id: str) -> None:
    (project / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {msg_id}\nfrom: cli-agent\nto: human\npriority: normal\n"
        f"type: spec-change-request\ntimestamp: 2026-01-01T00:00:00Z\nstatus: pending\n---\n\n"
        f"## Subject: {subject}\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (tmp_path / "platform.yaml").write_text("project: tst\nrepos: []\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OTAMAN_ROOT", raising=False)
    monkeypatch.delenv("OTAMAN_SESSION_MODE", raising=False)

    _write_request(tmp_path, LIVE, "Spec change request: still live", "req-live")
    _write_request(tmp_path, DECIDED, "Spec change request: human decided", "req-decided")
    _write_request(tmp_path, RESOLVED, "Spec change request: lifecycle resolved", "req-resolved")
    return tmp_path


def _acks(project: Path) -> Path:
    return project / ".agents" / "bus" / "active" / "acks"


def _decide(project: Path, stem: str = DECIDED, verdict: str = "approved") -> None:
    (_acks(project) / f"{stem}{HUMAN_ACK_SUFFIX}").write_text(f"{verdict}\n", encoding="utf-8")


def _resolve(project: Path, stem: str = RESOLVED, *, verdict: str = "terminal") -> None:
    (_acks(project) / f"{stem}{SYSTEM_RESOLUTION_SUFFIX}").write_text(
        render_system_resolution(
            TrackerResolution(
                change="check-sort",
                verdict=verdict,
                evidence="archive/2026-12-01-check-sort",
            )
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 3.1 — both retirement reasons hide the row, and the listing says which


def test_a_lifecycle_resolved_row_is_hidden_from_the_listing(project: Path, capsys):
    _resolve(project)

    assert cmd_approve(["list"]) == 0

    out = capsys.readouterr().out
    assert "still live" in out
    assert "lifecycle resolved" not in out, "an archived change's row is still on the queue"


def test_a_human_decided_row_is_hidden_from_the_listing(project: Path, capsys):
    _decide(project)

    cmd_approve(["list"])

    out = capsys.readouterr().out
    assert "human decided" not in out


def test_the_listing_states_which_of_the_two_retired_the_hidden_rows(project: Path, capsys):
    _decide(project)
    _resolve(project)

    cmd_approve(["list"])

    out = capsys.readouterr().out
    assert "2 retired and not shown" in out
    assert "1 decided by a human" in out
    assert "1 resolved by lifecycle derivation" in out


def test_no_retirement_means_no_retired_line(project: Path, capsys):
    cmd_approve(["list"])

    assert "retired and not shown" not in capsys.readouterr().out


def test_an_empty_queue_still_reports_what_was_hidden(project: Path, capsys):
    """no-silent-success: "none pending" and "none exist" are different states,
    and the operator cannot tell them apart by eye."""
    for stem in (LIVE, DECIDED, RESOLVED):
        _decide(project, stem)

    cmd_approve(["list"])

    out = capsys.readouterr().out
    assert "No pending spec-change-requests." in out
    assert "3 retired and not shown" in out


def test_the_retired_flag_lists_them_individually(project: Path, capsys):
    _decide(project)
    _resolve(project)

    cmd_approve(["list", "--retired"])

    out = capsys.readouterr().out
    assert f"[human] {DECIDED}" in out
    assert f"[system] {RESOLVED}" in out


# ---------------------------------------------------------------------------
# 3.3 — an already-decided target reports its verdict and where


def test_an_already_decided_stem_reports_the_verdict_not_no_match(project: Path, capsys):
    """The 2026-12-09 round-trip: approve in the console, then pass the same
    stem to the CLI and be told no such request exists."""
    _decide(project, verdict="approved")

    rc = cmd_approve(["approve", DECIDED])

    out = capsys.readouterr().out
    assert "No pending request matching" not in out
    assert "is not pending" in out
    assert "already decided by a human: approved" in out
    assert HUMAN_ACK_SUFFIX in out, "the operator is not told where to read it"
    assert rc == 0, "being already decided is not a command failure"


def test_an_already_resolved_stem_reports_the_derivation_and_its_evidence(project: Path, capsys):
    _resolve(project, verdict="terminal")

    rc = cmd_approve(["approve", RESOLVED])

    out = capsys.readouterr().out
    assert "already resolved by lifecycle derivation: terminal" in out
    assert "archive/2026-12-01-check-sort" in out
    assert rc == 0


def test_a_rejected_request_reports_rejected(project: Path, capsys):
    _decide(project, verdict="rejected")

    cmd_approve(["approve", DECIDED])

    assert "already decided by a human: rejected" in capsys.readouterr().out


def test_a_partial_stem_also_finds_the_decided_row(project: Path, capsys):
    """Matched the way the live lookup matches. Exact-filename-only would answer
    3.3 for a string no operator actually pastes."""
    _decide(project)

    cmd_approve(["approve", "20260102T000000"])

    assert "already decided by a human" in capsys.readouterr().out


def test_the_frontmatter_id_also_finds_the_decided_row(project: Path, capsys):
    _decide(project)

    cmd_approve(["approve", "req-decided"])

    assert "already decided by a human" in capsys.readouterr().out


def test_a_genuinely_unknown_pattern_still_says_no_match(project: Path, capsys):
    """The 3.3 path must not swallow the real not-found case."""
    rc = cmd_approve(["approve", "20991231T000000-nope"])

    out = capsys.readouterr().out
    assert "No pending request matching" in out
    assert rc == 1


def test_a_live_stem_is_unaffected_by_the_already_decided_path(project: Path, capsys):
    """Regression guard on 3.2's "unchanged in meaning": the live request must
    still reach the real approval flow, not the already-decided report."""
    _decide(project)
    _resolve(project)

    cmd_approve(["approve", LIVE])

    out = capsys.readouterr().out
    assert "is not pending" not in out


# ---------------------------------------------------------------------------
# 3.2 — no derivation writes a human ack


def test_listing_and_reporting_never_create_a_human_ack(project: Path):
    """D5's floor, at this surface: the 5.2 gate counts `*.human.ack` before and
    after and a single new one fails it outright. So nothing on a read path may
    create one."""
    _resolve(project)
    before = sorted(p.name for p in _acks(project).iterdir())

    cmd_approve(["list"])
    cmd_approve(["list", "--retired"])
    cmd_approve(["approve", RESOLVED])

    after = sorted(p.name for p in _acks(project).iterdir())
    assert after == before
    assert not list(_acks(project).glob(f"*{HUMAN_ACK_SUFFIX}"))
