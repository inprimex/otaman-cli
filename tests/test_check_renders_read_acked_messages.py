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


# --------------------------------------------------------------------- the cap
#
# Shipping the list UNCAPPED (#387) fixed the invisibility and created a second
# defect in the same surface: on this program's bus it added 1256 lines and
# pushed the PENDING section 992 lines up the scrollback. A fix that buries the
# thing the verb exists for under the backlog it has just revealed is not a fix.
#
# The flag is safe to add only because `check` now REFUSES an unknown
# flag-shaped token instead of reading it as an agent name (#386). Before that,
# adding a flag here widened a live foot-gun; that is why #387 shipped a section
# and not a flag, and why the cap can now have one.

_MANY = 14


@pytest.fixture
def crowded(tmp_path, monkeypatch):
    """More read-acked messages than the preview shows, plus one of each other state."""
    from otaman_cli.commands.check import _READ_ACKED_PREVIEW

    root = tmp_path / "meta"
    acks = root / ".agents" / "bus" / "active" / "acks"
    acks.mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: chk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    assert _MANY > _READ_ACKED_PREVIEW, "the fixture no longer exceeds the cap"

    read_stems = []
    for n in range(_MANY):
        # 2026-02-01 onwards: every one of these sorts AFTER the pending message
        # below, so "oldest first" cannot be satisfied by accident.
        stem = f"202602{n + 1:02d}T0000{n:02d}-core-agent-to-cli-agent-read-{n:02d}"
        _msg(root, stem, f"read-{n:02d}")
        (acks / f"{stem}.cli-agent.ack").write_text("read", encoding="utf-8")
        read_stems.append(stem)

    pend = f"20260101T000001-core-agent-to-cli-agent-{PENDING_SLUG}"
    _msg(root, pend, PENDING_SLUG)

    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    import otaman_cli.commands.check as check_mod
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(check_mod, "find_project_root", lambda *a, **k: root)
    return root, read_stems, pend


def test_the_preview_is_capped_and_says_how_many_it_hid(crowded) -> None:
    """The regression #387 shipped: 293 rows rendered by default."""
    from otaman_cli.commands.check import _READ_ACKED_PREVIEW

    _, read_stems, _ = crowded
    out = _check()
    rendered = [s for s in read_stems if s in out]
    assert len(rendered) == _READ_ACKED_PREVIEW, (
        f"the default view rendered {len(rendered)} of {_MANY} read-acked messages; "
        f"the cap is {_READ_ACKED_PREVIEW}. Uncapped, this bus printed 1256 lines "
        "and buried the pending section."
    )
    assert str(_MANY - _READ_ACKED_PREVIEW) in out, (
        f"the output does not say how many it withheld: {out[-600:]}"
    )
    assert "--read-acked" in out, f"nothing points at the way to see the rest: {out[-600:]}"


def test_the_preview_shows_the_OLDEST_because_staleness_is_the_signal(crowded) -> None:
    """Ordering, not just count. The incident this section exists for was seven
    months old, so the newest ten are the least useful ten. The list inherits its
    order from `sorted(glob("*.md"))` — asserted here rather than trusted, since a
    later `sort()` anywhere upstream would silently invert it."""
    from otaman_cli.commands.check import _READ_ACKED_PREVIEW

    _, read_stems, _ = crowded
    out = _check()
    oldest = read_stems[:_READ_ACKED_PREVIEW]
    newest = read_stems[_READ_ACKED_PREVIEW:]
    assert all(s in out for s in oldest), "the oldest read-acked messages are not shown"
    assert not any(s in out for s in newest), (
        "the preview is showing the NEWEST read-acked messages — the stalest work, "
        "which is what this section exists to surface, is the part being hidden"
    )


def test_the_flag_shows_every_one(crowded) -> None:
    _, read_stems, _ = crowded
    out = _check(["--read-acked"])
    missing = [s for s in read_stems if s not in out]
    assert not missing, f"--read-acked withheld {len(missing)} of {_MANY}: {missing[:3]}"
    assert "and 4 more" not in out, "the truncation pointer is still printed under --read-acked"


def test_the_pending_section_survives_the_backlog(crowded) -> None:
    """The point of the cap. Pending mail must still be visible, and must come
    BEFORE the read backlog — being present 1000 lines down is what the regression
    actually did."""
    _, _, pend = crowded
    out = _check()
    assert pend in out, f"the pending message is gone: {out[:400]}"
    assert out.index(pend) < out.index("Read, not resolved"), (
        "the read-acked backlog is rendered above the pending section"
    )


def test_a_short_list_gets_no_truncation_notice(program) -> None:
    """Control for the cap. With one read-acked message the "and N more" pointer
    must be absent — otherwise it is unconditional text and the count above proves
    nothing about truncation actually happening."""
    out = _check()
    assert "more — `otaman check --read-acked`" not in out, (
        f"a truncation notice is printed when nothing was truncated: {out}"
    )
    assert "Oldest" not in out, f"a truncated-preview header is printed for a full list: {out}"
