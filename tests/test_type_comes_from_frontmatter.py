"""A bus message's TYPE comes from its frontmatter, never from its filename.

A stem is built from the SUBJECT, so a message *about* a type carries that type's
name in its filename. `glob("*<type>*.md")` matches both the thing and every
message discussing the thing.

Reported by core-agent (20261225T120454) against cli's own surface, and they were
right on every point. `otaman check`'s awaiting-approval section globbed
`*spec-approval-pending*` and filtered only on `from`, so THREE ordinary
`type: info` messages to cli-agent — discussing a spec-approval-pending item for
core #53 — were counted as core-agent's open proposals.

cli #331 then made that permanent. Those three carry no SCR back-link, because
they are not proposals, so the "no link found stays awaiting" rule — correct for
a real proposal — pinned them to the human's review queue forever. They cannot
even be acked away: they are addressed to cli-agent, not human. Wrong-but-
churning became wrong-and-permanent.

Re-measuring the live bus with the frontmatter predicate also corrected the
number I had broadcast to the fleet: not "33 decided, 3 genuinely pending" but
**34 decided and ZERO genuinely pending**, plus 3 files that were never proposals.
The section was not 92% false. It was entirely false.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_cli import bus_message_kind as bk

AGENT = "cli-agent"


# --------------------------------------------------------------- the predicate


def test_a_declared_type_is_read_from_the_frontmatter() -> None:
    assert bk.declared_type("---\nid: x\ntype: spec-approval-pending\n---\n\nbody\n") == (
        "spec-approval-pending"
    )


def test_a_type_mentioned_in_the_BODY_is_not_a_declaration() -> None:
    """The whole point: discussing a type is not being one."""
    text = (
        "---\nid: x\ntype: info\n---\n\n"
        "## Subject: Re: spec-approval-pending — adding to VALID_TYPES (PR #53)\n\n"
        "type: spec-approval-pending is what the other message declares.\n"
    )
    assert bk.declared_type(text) == "info"
    assert not bk.is_declared_type(text, "spec-approval-pending")


@pytest.mark.parametrize("text", ["", None, "no frontmatter here\n", "---\nid: x\n"])
def test_absent_or_unreadable_frontmatter_declares_nothing(text) -> None:
    """None is a real answer; it must not be mistaken for any particular type."""
    assert bk.declared_type(text) is None
    assert not bk.is_declared_type(text, "spec-approval-pending")


def test_a_body_mention_is_not_read_when_the_frontmatter_declares_nothing() -> None:
    """The case that actually discriminates.

    The earlier body-mention test cannot catch a reader that scans the whole file:
    the frontmatter `type:` comes FIRST, so a first-match-wins scan returns the
    right answer by accident. Caught by sabotage — a version of `declared_type`
    that ignored the frontmatter boundary passed every other test here.

    With no `type:` in the frontmatter, the correct answer is None. A whole-file
    scan returns the body's mention, which is how a message ABOUT a type becomes
    that type.
    """
    text = (
        "---\nid: x\nfrom: core-agent\nto: cli-agent\n---\n\n"
        "## Subject: Re: the pending item\n\n"
        "type: spec-approval-pending is what the OTHER message declares, not this one.\n"
    )
    assert bk.declared_type(text) is None, (
        "a `type:` line in the BODY was read as the declaration; a message about a "
        "type is not that type"
    )
    assert not bk.is_declared_type(text, "spec-approval-pending")


def test_the_frontmatter_must_open_the_file() -> None:
    """A `---` further down is not a frontmatter block."""
    assert bk.declared_type("preamble\n---\ntype: info\n---\n") is None


def test_a_quoted_type_value_is_still_read() -> None:
    assert bk.declared_type("---\ntype: 'announce'\n---\n") == "announce"


# ------------------------------------------------------------ `otaman check`


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (tmp_path / ".agents" / "bus" / "archive").mkdir(parents=True)
    (tmp_path / ".agents" / "blocked").mkdir(parents=True)
    (tmp_path / ".agents" / "current-agent").write_text(f"{AGENT}\n")
    (tmp_path / "platform.yaml").write_text("project: p\nrepos: []\n", encoding="utf-8")
    return tmp_path


def _write(project_root: Path, stem: str, msg_type: str, subject: str, body: str = "") -> None:
    (project_root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: {AGENT}\nto: human\npriority: normal\n"
        f"type: {msg_type}\ntimestamp: 2026-12-10T11:09:35Z\nstatus: pending\n---\n\n"
        f"## Subject: {subject}\n\n{body}",
        encoding="utf-8",
    )


def _run_check(project_root: Path) -> str:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    for _var in ("OTAMAN_ROOT", "MAESTRO_ROOT"):
        env.pop(_var, None)
    r = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", "check", AGENT],
        capture_output=True,
        text=True,
        cwd=str(project_root),
        env=env,
    )
    return r.stdout + r.stderr


def _proposal_sections(out: str) -> str:
    """Only the two proposal sections.

    Scoped deliberately: an info message addressed to cli-agent SHOULD appear in
    the ordinary pending list — it is a real message. What must not happen is its
    appearing as a PROPOSAL. A whole-output assertion would demand it be invisible,
    which is a different and wrong claim.
    """
    chunks = []
    for marker in ("awaiting approval/ratification", "already DECIDED"):
        if marker not in out:
            continue
        tail = out.split(marker, 1)[1]
        for stop in ("Use `otaman ack", "BLOCKED TASKS", "Awaiting tick", "already DECIDED"):
            tail = tail.split(stop, 1)[0]
        chunks.append(tail)
    return "\n".join(chunks)


def test_an_info_message_about_a_proposal_is_not_counted_as_one(project: Path) -> None:
    """core-agent's exact case, reproduced.

    The stem carries the phrase because the SUBJECT does. Before the type test
    this was listed as an open proposal — and after #331, permanently.
    """
    _write(
        project,
        f"20260911T132646-{AGENT}-to-cli-agent-re-spec-approval-pending-adding-to-valid",
        "info",
        "Re: spec-approval-pending — adding to VALID_TYPES now (PR #53)",
        "Nothing here is a proposal.\n",
    )
    out = _run_check(project)
    assert "VALID_TYPES" not in _proposal_sections(out), (
        "an ordinary info message was counted as a proposal because its FILENAME "
        "contains the type's name:\n" + out
    )
    # It is still delivered as the ordinary message it is.
    assert "VALID_TYPES" in out, out


def test_a_real_spec_approval_pending_item_is_still_counted(project: Path) -> None:
    """The guard must narrow by type, not stop reading the section altogether."""
    from otaman_cli import approval_link

    scr = f"20261223T110024-{AGENT}-to-human-spec-change-request"
    _write(
        project,
        f"20261223T110024-{AGENT}-to-human-spec-approval-pending",
        "spec-approval-pending",
        "Approval pending: a genuinely open proposal",
        approval_link.render_awaiting_scr(scr, AGENT),
    )
    out = _run_check(project)
    assert "a genuinely open proposal" in out, out


def test_the_two_are_distinguished_in_the_same_run(project: Path) -> None:
    """Both files present: one counted, one not. The discrimination is the fix."""
    from otaman_cli import approval_link

    _write(
        project,
        f"20260911T132930-{AGENT}-to-cli-agent-spec-approval-pending-merged-core-53",
        "info",
        "spec-approval-pending MERGED (core #53)",
        "An update, not a request.\n",
    )
    scr = f"20261223T110024-{AGENT}-to-human-spec-change-request"
    _write(
        project,
        f"20261223T110024-{AGENT}-to-human-spec-approval-pending",
        "spec-approval-pending",
        "Approval pending: the real one",
        approval_link.render_awaiting_scr(scr, AGENT),
    )
    out = _run_check(project)
    sections = _proposal_sections(out)
    assert "the real one" in sections, out
    assert "MERGED (core #53)" not in sections, out


# ------------------------------------------------------------- `spec` scoring


def test_an_approval_broadcast_is_not_scored_as_the_proposal_it_quotes() -> None:
    """The sibling instance: `_scores_by_change` globbed the same way.

    Counted by glob the SCR corpus was 172 files; by frontmatter type, 139 — the
    33 extra being `spec-change-approved` broadcasts quoting the request title
    (core-agent, 2026-12-10). Scoring one of those scores the BROADCAST's body as
    though it were the proposal.
    """
    broadcast = (
        "---\nid: x\nfrom: human\nto: all\ntype: spec-change-approved\n---\n\n"
        "## Subject: Approved: my-change — something\n\nThe request has been approved.\n"
    )
    assert not bk.is_declared_type(broadcast, "spec-change-request")
    assert bk.declared_type(broadcast) == "spec-change-approved"


def test_the_scorer_consults_the_predicate() -> None:
    """Wiring, not presence — the grep-guard lesson.

    Asserted against the source because `_scores_by_change` needs a specs tree, a
    platform config and a scoring backend to run; what can regress here is the
    call being dropped, and that is what this catches.
    """
    import inspect

    from otaman_cli.commands import spec as spec_mod

    src = inspect.getsource(spec_mod._scores_by_change)
    assert "is_declared_type" in src, (
        "the SCR scorer no longer tests the frontmatter type, so it will score "
        "approval broadcasts as the proposals they quote"
    )
