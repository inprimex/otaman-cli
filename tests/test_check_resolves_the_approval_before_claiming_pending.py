"""`otaman check` must not report an APPROVED proposal as awaiting approval.

`otaman propose` enqueues a `spec-approval-pending` item and nothing ever removes
it when the decision lands, so the item's PRESENCE only records that a proposal
was once filed. `cmd_check` read presence as "still awaiting" and printed
"Approval pending: <title>" forever.

Measured on the live bus 2026-12-25: three of cli-agent's SCRs were listed as
awaiting approval two days after `20261223T134936` / `...T135014` / `...T135030`
approved all three — and the agent kept treating one of them (launcher-config)
as blocked because of it.

That is the exact ghost `approval_link.decided_stems` was written to kill
(deploy-agent, 2026-10-06, three of theirs listed for two days). The fix was
wired into `check`'s BLOCKED section and never into this one, so the two halves
of the same surface disagreed about whether an approval had landed.

The reverse direction matters just as much and is pinned below: an item with no
readable back-link stays in the awaiting list. "No link found" is not evidence of
approval, and clearing a genuinely pending change off the human's mandatory
review queue is a worse failure than a ghost, because a ghost is visible.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

AGENT = "cli-agent"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (tmp_path / ".agents" / "bus" / "archive").mkdir(parents=True)
    (tmp_path / ".agents" / "blocked").mkdir(parents=True)
    (tmp_path / ".agents" / "current-agent").write_text(f"{AGENT}\n")
    (tmp_path / "platform.yaml").write_text("project: p\nrepos: []\n", encoding="utf-8")
    return tmp_path


def _active(project_root: Path) -> Path:
    return project_root / ".agents" / "bus" / "active"


def _pending_item(project_root: Path, stem_ts: str, scr_stem: str | None, title: str) -> str:
    """Write a `spec-approval-pending` item, optionally naming the SCR it waits on."""
    stem = f"{stem_ts}-{AGENT}-to-human-spec-approval-pending"
    body = f"## Subject: Approval pending: {title}\n\n"
    if scr_stem is not None:
        # Rendered by the ONE writer, so a change to the spelling breaks this
        # fixture instead of silently making the test vacuous.
        from otaman_cli import approval_link

        body += approval_link.render_awaiting_scr(scr_stem, AGENT)
    else:
        body += "Awaiting a decision. (no back-link — hand-minted)\n"
    (_active(project_root) / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: {AGENT}\nto: human\npriority: normal\n"
        f"type: spec-approval-pending\ntimestamp: 2026-12-10T11:09:35Z\nstatus: pending\n---\n\n"
        + body,
        encoding="utf-8",
    )
    return stem


def _approval(project_root: Path, stem_ts: str, scr_stem: str, *, archived: bool = False) -> None:
    from otaman_cli import approval_link

    stem = f"{stem_ts}-human-to-all-scr-spec-change-approved"
    target = _active(project_root)
    if archived:
        target = project_root / ".agents" / "bus" / "archive" / "2026-12"
        target.mkdir(parents=True, exist_ok=True)
    (target / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: human\nto: all\npriority: high\n"
        f"type: spec-change-approved\ntimestamp: 2026-12-23T13:49:36Z\nstatus: pending\n---\n\n"
        f"## Subject: Approved: something\n\n"
        f"The spec-change-request from **{AGENT}** has been **approved**.\n\n"
        + approval_link.render_original_proposal(scr_stem)
        + "\n",
        encoding="utf-8",
    )


def _run_check(project_root: Path) -> str:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    for _var in ("OTAMAN_ROOT", "MAESTRO_ROOT"):
        env.pop(_var, None)
    result = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", "check", AGENT],
        capture_output=True,
        text=True,
        cwd=str(project_root),
        env=env,
    )
    return result.stdout + result.stderr


def _awaiting_block(out: str) -> str:
    """Just the 'awaiting approval/ratification' section, to its next header."""
    marker = "awaiting approval/ratification"
    if marker not in out:
        return ""
    tail = out.split(marker, 1)[1]
    # The next UI.header is preceded by a blank line; stop at the DECIDED section
    # or anything else that follows.
    for stop in ("already DECIDED", "BLOCKED TASKS", "Awaiting tick"):
        tail = tail.split(stop, 1)[0]
    return tail


def test_an_approved_proposal_is_not_reported_as_awaiting_approval(project: Path) -> None:
    scr = f"20261223T110024-{AGENT}-to-human-spec-change-request"
    _pending_item(project, "20261223T110024", scr, "launcher config has no runtime effect")
    _approval(project, "20261223T134936", scr)

    out = _run_check(project)

    assert "launcher config has no runtime effect" in out, out
    # The claim that must be gone: it is NOT awaiting approval.
    assert "launcher config has no runtime effect" not in _awaiting_block(out), out
    assert "[APPROVED]" in out, out


def test_an_archived_approval_still_counts(project: Path) -> None:
    """The historical bug: a decision that aged into archive/<month>/ went unseen."""
    scr = f"20261210T110935-{AGENT}-to-human-spec-change-request"
    _pending_item(project, "20261210T110935", scr, "check-sort ordering contract")
    _approval(project, "20261223T135030", scr, archived=True)

    out = _run_check(project)

    assert "check-sort ordering contract" not in _awaiting_block(out), out
    assert "[APPROVED]" in out, out


def test_an_undecided_proposal_is_still_reported_as_awaiting(project: Path) -> None:
    scr = f"20261224T090000-{AGENT}-to-human-spec-change-request"
    _pending_item(project, "20261224T090000", scr, "a genuinely undecided proposal")

    out = _run_check(project)

    assert "a genuinely undecided proposal" in _awaiting_block(out), out
    assert "[APPROVED]" not in out, out


def test_an_unreadable_back_link_keeps_the_item_awaiting(project: Path) -> None:
    """No link found is not evidence of approval — over-report, never clear."""
    _pending_item(project, "20261224T091500", None, "hand-minted with no back-link")
    # An approval exists on the bus, but it decides a DIFFERENT proposal. Nothing
    # may connect it to this item.
    _approval(project, "20261224T093000", f"20260101T000000-{AGENT}-to-human-spec-change-request")

    out = _run_check(project)

    assert "hand-minted with no back-link" in _awaiting_block(out), out


def test_a_rejection_also_settles_the_item(project: Path) -> None:
    """A rejected proposal is decided too — the human should not re-review it."""
    from otaman_cli import approval_link

    scr = f"20261224T100000-{AGENT}-to-human-spec-change-request"
    _pending_item(project, "20261224T100000", scr, "a rejected proposal")
    stem = "20261224T101500-human-to-all-scr-spec-change-rejected"
    (_active(project) / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: human\nto: all\npriority: high\n"
        f"type: spec-change-rejected\ntimestamp: 2026-12-24T10:15:00Z\nstatus: pending\n---\n\n"
        f"## Subject: Rejected: something\n\n" + approval_link.render_original_proposal(scr) + "\n",
        encoding="utf-8",
    )

    out = _run_check(project)

    assert "a rejected proposal" not in _awaiting_block(out), out
    assert "[REJECTED]" in out, out


def test_the_decided_rows_do_not_prescribe_an_ack_the_reader_cannot_perform(
    project: Path,
) -> None:
    """The remedy named must be one the READING agent can actually run.

    #331 shipped "Clear these with `otaman ack <stem>`". Measured against the live
    bus minutes later: `otaman ack` refuses, because the item is addressed to
    `human` — "1 match(es) ... but none are addressed to cli-agent". Prescribing a
    remedy the reader cannot perform is the same unverified-surface class this
    section exists to fix, so the advice is pinned to the ownership predicate that
    decides it rather than to a string someone believed.
    """
    import yaml

    from otaman_cli.commands.bus_messaging import _file_is_for_agent

    scr = f"20261223T110024-{AGENT}-to-human-spec-change-request"
    stem = _pending_item(project, "20261223T110024", scr, "a decided proposal")
    _approval(project, "20261223T134936", scr)

    # The premise: this item is NOT the reading agent's copy, so ack WILL refuse.
    content = (_active(project) / f"{stem}.md").read_text(encoding="utf-8")
    fm = yaml.safe_load(content.split("---")[1])
    assert not _file_is_for_agent(stem, fm, AGENT), (
        "premise broken: the item became ack-able by the agent, so this guard "
        "no longer measures anything — re-derive the remedy before relaxing it"
    )

    out = _run_check(project)
    # Bound the slice: `check`'s global footer legitimately says
    # "Use `otaman ack <msg-stem>` to acknowledge a message", and running past
    # the section into it would make this guard fail on correct output.
    decided = out.split("already DECIDED", 1)[1] if "already DECIDED" in out else ""
    for _stop in ("Use `otaman ack", "BLOCKED TASKS", "Awaiting tick"):
        decided = decided.split(_stop, 1)[0]
    assert decided, out
    assert "otaman ack" not in decided, (
        "the decided section tells the agent to `otaman ack` an item addressed to "
        "`human`; ack refuses that, so the advice cannot be followed:\n" + decided
    )
    assert "human" in decided, decided
