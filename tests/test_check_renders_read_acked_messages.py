"""`ack --read` removed a message from every surface. A count is not a list.

The generated orchestration rules tell every agent that `--read` "keeps it
visible", and prescribe it as the busy-handling workflow: "ack as `read`, add to
queue, finish current task first". Until this change the message left the pending
section and nothing rendered it back — the only trace was the aggregate
`Also: N read, M resolved` line and the ack file on disk.

The cost is measured. bridge-agent traced two dispatches from 2026-05-27 that
were acked `read`, never queued, and stayed invisible for SEVEN MONTHS — 31 open
tasks across 11 changes, with bridge the only non-spec agent still blocking
`multi-tenant-org-runtime` (20261226T082202). The two halves were found
independently: bridge reported the orphaned tasks without the mechanism, cli
reported the mechanism without knowing it had already fired. Across two tenants,
186 read-acked messages for core-agent and 294 for cli-agent rendered NOWHERE.

The oracle here is the STEM appearing in rendered output. Asserting that the
counter moved proves nothing — the counter was always correct, and being correct
is precisely what made the loss invisible.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

PENDING_SLUG = "still-pending"
READ_SLUG = "acked-read"
RESOLVED_SLUG = "acked-resolved"


def _msg(root, stem: str, slug: str) -> None:
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: core-agent\nto: cli-agent\ntype: task-assignment\n"
        f"timestamp: 2026-01-01T00:00:01+00:00\nstatus: pending\n---\n\n"
        f"## Subject: seeded {slug}\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    acks = root / ".agents" / "bus" / "active" / "acks"
    acks.mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: chk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    stems = {
        PENDING_SLUG: f"20260101T000001-core-agent-to-cli-agent-{PENDING_SLUG}",
        READ_SLUG: f"20260102T000002-core-agent-to-cli-agent-{READ_SLUG}",
        RESOLVED_SLUG: f"20260103T000003-core-agent-to-cli-agent-{RESOLVED_SLUG}",
    }
    for slug, stem in stems.items():
        _msg(root, stem, slug)
    (acks / f"{stems[READ_SLUG]}.cli-agent.ack").write_text("read", encoding="utf-8")
    (acks / f"{stems[RESOLVED_SLUG]}.cli-agent.ack").write_text("resolved", encoding="utf-8")

    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    import otaman_cli.commands.check as check_mod
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(check_mod, "find_project_root", lambda *a, **k: root)
    return root, stems


def _check(argv: list[str] | None = None) -> str:
    from otaman_cli.commands.check import cmd_check

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        cmd_check(argv or [])
    return buf.getvalue()


def test_the_fixture_distinguishes_the_three_states(program) -> None:
    """Control. The pending message must render and the RESOLVED one must not —
    otherwise "the read one renders" could be satisfied by a surface that simply
    prints everything, which would prove nothing about ack state being read at
    all."""
    _, stems = program
    out = _check()
    assert stems[PENDING_SLUG] in out, f"the pending message is missing: {out[:400]}"
    assert stems[RESOLVED_SLUG] not in out, (
        "a RESOLVED message is being rendered — this surface is not filtering on ack "
        f"state, so nothing below is evidence about `read`. Got: {out[:400]}"
    )


def test_a_read_acked_message_is_rendered_by_stem(program) -> None:
    """The defect itself: the stem must appear, not merely be counted."""
    _, stems = program
    out = _check()
    assert stems[READ_SLUG] in out, (
        "a message acked `read` renders nowhere. The orchestration rules say "
        "`--read` keeps it visible and prescribe it as the busy-handling workflow, "
        "so this state silently drops work — bridge-agent lost 31 tasks for seven "
        f"months to it. Got: {out[:400]}"
    )


def test_the_read_section_is_labelled_as_unfinished_work(program) -> None:
    """Rendering it is not enough if the reader cannot tell it apart from pending
    mail or from resolved history."""
    out = _check()
    low = out.lower()
    assert "read, not resolved" in low, (
        f"the read-acked messages are rendered without a label saying what they are: {out[:400]}"
    )


def test_the_aggregate_count_still_agrees_with_the_list(program) -> None:
    """The count was always right; it is the list that was missing. They must not
    now disagree — two numbers for one population is the `check` self-contradiction
    this verb already had once."""
    _, stems = program
    out = _check()
    assert "1 read" in out, f"the aggregate count no longer reports the read message: {out[:400]}"
    assert out.count(stems[READ_SLUG]) >= 1, "the list and the count disagree"
