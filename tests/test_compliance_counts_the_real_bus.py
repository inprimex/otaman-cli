"""`otaman compliance` reported an empty bus, then would have reported it all pending.

TWO defects in one audit, and fixing only the first swaps one wrong answer for
another.

1. WRONG DIRECTORY. `bus_path` is `.agents/bus` (platform.yaml's
   `communication.bus_path`), whose children are `active/`, `archive/` and
   `quarantine/` — zero `*.md` sit directly in it. `bus_path.glob("*.md")`
   therefore matched NOTHING. Measured 2026-12-27 on a bus holding 7220 active
   messages: `otaman compliance` printed

       - Pending: 0
       - Read: 0
       - Resolved: 0

   and nothing said it had looked in the wrong place. A clean report is
   indistinguishable from an empty bus.

2. FRONTMATTER `status:` IS NEVER UPDATED. It is written once at send time:
   7209 of 7218 active messages read `pending`, and 3534 of those have ack-ledger
   entries saying otherwise (2024 resolved, 979 read, 500 both, 29 approved). So
   fixing the glob alone would have produced "7209 pending, 0 read, 0 resolved" —
   equally false, and more convincing.

The ledger is the truth and is NOT rewritten to match: `hash_message` hashes the
final rendered on-disk bytes, and the four PRIVILEGED_TYPES carry ledger-recorded
hashes, so editing `status:` in place would invalidate them.

THE ORACLE IS THE COUNTS AGAINST A KNOWN FIXTURE, not that a key exists. A report
that found the directory but read frontmatter passes any "total > 0" assertion
while every breakdown is wrong.
"""

from __future__ import annotations

import pytest

from otaman_cli.compliance_report import audit_communication

CFG = {"communication": {"bus_path": ".agents/bus"}}


def _msg(d, stem: str, *, mtype: str = "info", frm: str = "core-agent") -> None:
    (d / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: {frm}\nto: cli-agent\ntype: {mtype}\n"
        f"timestamp: 2026-06-01T00:00:01+00:00\nstatus: pending\n---\n\n"
        f"## Subject: s {stem[:10]}\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def bus(tmp_path):
    """Three messages, every one with `status: pending` in frontmatter — and a
    ledger that says one is resolved and one is read."""
    active = tmp_path / ".agents" / "bus" / "active"
    acks = active / "acks"
    acks.mkdir(parents=True)
    (tmp_path / ".agents" / "bus" / "archive").mkdir(parents=True)

    _msg(active, "20260601T000001-core-agent-to-cli-agent-still-pending")
    _msg(active, "20260601T000002-core-agent-to-cli-agent-was-resolved")
    _msg(active, "20260601T000003-core-agent-to-cli-agent-was-read")
    (acks / "20260601T000002-core-agent-to-cli-agent-was-resolved.cli-agent.ack").write_text(
        "resolved", encoding="utf-8"
    )
    (acks / "20260601T000003-core-agent-to-cli-agent-was-read.cli-agent.ack").write_text(
        "read", encoding="utf-8"
    )
    return tmp_path


def test_the_fixture_says_pending_in_every_frontmatter(bus) -> None:
    """Control. If the fixture's frontmatter already carried real statuses, a
    report reading frontmatter would pass the assertions below and prove nothing
    about where the status came from."""
    active = bus / ".agents" / "bus" / "active"
    for f in active.glob("*.md"):
        assert "status: pending" in f.read_text(encoding="utf-8"), f"{f.name} is not pending"


def test_it_finds_the_messages_at_all(bus) -> None:
    """Defect 1. This was 0 on a 7220-message bus."""
    r = audit_communication(bus, CFG)
    assert r["total_messages"] == 3, (
        f"the audit found {r['total_messages']} of 3 messages — it is globbing the "
        f"bus ROOT, where no *.md live. Looked in: {r.get('messages_dir')}"
    )


def test_status_comes_from_the_LEDGER_not_frontmatter(bus) -> None:
    """Defect 2, and the reason fixing defect 1 alone is not enough."""
    r = audit_communication(bus, CFG)
    by = r["by_status"]
    assert by == {"pending": 1, "read": 1, "resolved": 1}, (
        "the breakdown does not match the ack ledger. Every frontmatter in this "
        f"fixture says `pending`, so {by} means the audit is reading the field "
        "that is never updated."
    )


def test_resolved_wins_over_read_across_recipients(bus) -> None:
    """A message one recipient resolved and another merely read is done, from the
    bus's point of view. Without a rule the count depends on glob order."""
    acks = bus / ".agents" / "bus" / "active" / "acks"
    stem = "20260601T000003-core-agent-to-cli-agent-was-read"
    (acks / f"{stem}.core-agent.ack").write_text("resolved", encoding="utf-8")

    r = audit_communication(bus, CFG)
    assert r["by_status"]["resolved"] == 2, (
        f"read+resolved on one message did not resolve to `resolved`: {r['by_status']}"
    )


def test_the_legacy_flat_layout_still_works(tmp_path) -> None:
    """Control for the directory fix. otaman-plugin's launch-agents.sh passes a
    root-shaped bus, and a fix that ONLY looks in `active/` would silently report
    zero there — the same defect moved, not removed."""
    flat = tmp_path / ".agents" / "bus"
    flat.mkdir(parents=True)
    _msg(flat, "20260601T000009-core-agent-to-cli-agent-flat-layout")

    r = audit_communication(tmp_path, CFG)
    assert r["total_messages"] == 1, (
        f"a flat bus layout reports {r['total_messages']} messages: {r.get('messages_dir')}"
    )


def test_an_absent_bus_is_still_zero_and_says_so(tmp_path) -> None:
    """The one case where zero is the truth."""
    r = audit_communication(tmp_path, CFG)
    assert r["total_messages"] == 0
    assert r["bus_exists"] is False, "an absent bus must not report as existing"


def test_archive_is_not_counted(bus) -> None:
    """Scope. This audit's vocabulary is pending/read/resolved, which describes
    LIVE mail; folding in history would change what the numbers mean."""
    archived = bus / ".agents" / "bus" / "archive"
    _msg(archived, "20250101T000001-core-agent-to-cli-agent-ancient-history")

    r = audit_communication(bus, CFG)
    assert r["total_messages"] == 3, f"archive is being counted as live mail: {r['total_messages']}"
