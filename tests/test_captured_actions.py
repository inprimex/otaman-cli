"""captured-items 1.3 — resume / convert / drop, design D4.

Each clause of D4 rules out an obvious wrong implementation, so each is asserted:

  resume (suspend-ref): marks `resumed`, sends the owning agent an info nudge
  naming the task. "It does not reorder queues — the ref points at the real task,
  which never left the owner's queue."

  convert (idea): pre-fills the existing formal path and on send marks
  `converted` with `converted_to`. "No new approval semantics."

  drop: marks `dropped` with the reason in `note`. "Files are never deleted
  (audit)."

So resume must not touch a queue, convert must not approve anything, and drop
must not unlink. Separated from the screen so all three are testable without
Textual — a console action asserted only through a pilot is asserted once.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("yaml")

from otaman_cli.captured import (  # noqa: E402
    CapturedItem,
    CapturedStatus,
    captured_dir,
    item_path,
    load_item,
    write_item,
)
from otaman_cli.console.captured_actions import (  # noqa: E402
    convert_item,
    drop_item,
    nudge_body,
    resume_item,
)

BASE = {"created": "2026-12-25T16:00:00Z", "created_by": "roman"}


@pytest.fixture
def program(tmp_path: Path) -> Path:
    (tmp_path / ".agents").mkdir()
    return tmp_path


def _suspend(program: Path, **over) -> CapturedItem:
    item = CapturedItem(
        id=over.pop("id", "20261225T160000-resume-dfs"),
        kind="suspend-ref",
        title="resume dfs 2.1",
        ref={"agent": "cli-agent", "change": "destructive-flag-safety", "task": "2.1"},
        **{**BASE, **over},
    )
    write_item(program, item)
    return item


def _idea(program: Path, **over) -> CapturedItem:
    item = CapturedItem(
        id=over.pop("id", "20261225T160001-an-idea"),
        kind="idea",
        title="an idea",
        **{**BASE, **over},
    )
    write_item(program, item)
    return item


def _bus(program: Path) -> Path:
    return program / ".agents" / "bus" / "active"


# -------------------------------------------------------------------- resume


def test_resume_marks_resumed_and_persists(program: Path) -> None:
    item = _suspend(program)
    updated, _ = resume_item(program, item, by="roman")
    assert updated.status is CapturedStatus.RESUMED
    assert load_item(item_path(program, item.id)).status is CapturedStatus.RESUMED


def test_resume_nudges_the_OWNING_agent(program: Path) -> None:
    item = _suspend(program)
    _, stem = resume_item(program, item, by="roman")
    msg = (_bus(program) / f"{stem}.md").read_text(encoding="utf-8")
    assert "to: cli-agent" in msg, "the nudge did not go to the ref's agent"
    assert "destructive-flag-safety" in msg and "2.1" in msg, "the nudge does not name the task"


def test_the_nudge_is_an_info_not_a_task_assignment(program: Path) -> None:
    """D4: resume "does not reorder queues".

    A `task-assignment` would put it in the owner's assigned list, which IS
    reordering their queue — the one thing this action must not do.
    """
    item = _suspend(program)
    _, stem = resume_item(program, item, by="roman")
    msg = (_bus(program) / f"{stem}.md").read_text(encoding="utf-8")
    assert "type: info" in msg
    assert "task-assignment" not in msg


def test_the_nudge_says_it_is_not_an_assignment(program: Path) -> None:
    """The recipient is an agent whose instructions tell it to act on assignments.

    If the text does not say otherwise, a diligent agent treats a nudge as new
    work — so the body states that the task never left their queue.
    """
    item = _suspend(program)
    subject, body = nudge_body(item, by="roman")
    assert "destructive-flag-safety" in subject
    assert "NUDGE, not a new assignment" in body
    assert "never left your" in body


def test_resume_does_not_touch_any_queue_file(program: Path) -> None:
    """Asserted by absence: the only thing written is the item and the nudge."""
    queue = program / ".agents" / "queue"
    queue.mkdir()
    (queue / "cli-agent.md").write_text("## Active\n- nothing\n", encoding="utf-8")
    before = (queue / "cli-agent.md").read_bytes()

    item = _suspend(program)
    resume_item(program, item, by="roman")

    assert (queue / "cli-agent.md").read_bytes() == before, "resume edited the owner's queue"


def test_resume_can_skip_the_send(program: Path) -> None:
    item = _suspend(program)
    updated, stem = resume_item(program, item, by="roman", send=False)
    assert updated.status is CapturedStatus.RESUMED
    assert stem is None
    assert not _bus(program).exists() or not list(_bus(program).glob("*.md"))


def test_only_a_suspend_ref_can_be_resumed(program: Path) -> None:
    """An idea has no task to return to; offering resume would promise nothing."""
    with pytest.raises(ValueError, match="only a suspend-ref"):
        resume_item(program, _idea(program), by="roman")


# ------------------------------------------------------------------- convert


def test_convert_records_what_it_became(program: Path) -> None:
    item = _idea(program)
    updated = convert_item(program, item, converted_to="20261225T160500-cli-agent-to-human-scr")
    assert updated.status is CapturedStatus.CONVERTED
    assert updated.converted_to == "20261225T160500-cli-agent-to-human-scr"
    assert load_item(item_path(program, item.id)).converted_to.endswith("-scr")


def test_convert_grants_no_approval(program: Path) -> None:
    """D4: "No new approval semantics."

    A converted item is a parked thought with a forwarding address. If this ever
    wrote an approval field, the capture store would become a way to approve
    something without the gate.
    """
    updated = convert_item(program, _idea(program), converted_to="some-scr-stem")
    dumped = updated.model_dump()
    for forbidden in ("approved_by", "spec_approved_by", "scr_approved_by", "ratified_at"):
        assert forbidden not in dumped


def test_convert_requires_what_it_became(program: Path) -> None:
    """Without it, `converted` is a status with no forwarding address."""
    with pytest.raises(ValueError, match="requires what it became"):
        convert_item(program, _idea(program), converted_to="   ")


def test_only_an_idea_can_be_converted(program: Path) -> None:
    with pytest.raises(ValueError, match="only an idea"):
        convert_item(program, _suspend(program), converted_to="x")


# ---------------------------------------------------------------------- drop


def test_drop_keeps_the_file(program: Path) -> None:
    """D4: "Files are never deleted (audit)."

    A dropped thought is a DECISION about that thought; deleting the record would
    lose the decision with it.
    """
    item = _idea(program)
    drop_item(program, item, reason="not worth doing")
    path = item_path(program, item.id)
    assert path.is_file()
    assert load_item(path).status is CapturedStatus.DROPPED


def test_drop_records_the_reason_in_note(program: Path) -> None:
    updated = drop_item(program, _idea(program), reason="superseded by JTBD-95")
    assert updated.note == "superseded by JTBD-95"


def test_drop_requires_a_reason(program: Path) -> None:
    with pytest.raises(ValueError, match="requires a reason"):
        drop_item(program, _idea(program), reason="  ")


def test_a_suspend_ref_can_also_be_dropped(program: Path) -> None:
    """Drop is the one action both kinds share — any parked thing can be let go."""
    updated = drop_item(program, _suspend(program), reason="the task was cancelled")
    assert updated.status is CapturedStatus.DROPPED


# ------------------------------------------------------------- re-validation


def test_a_status_change_is_re_validated_by_the_model(program: Path) -> None:
    """Mutating in place would skip the kind-conditional validator.

    That validator is the one thing standing between a status change and an item
    the console cannot render — a suspend-ref whose `ref` went missing.
    """
    item = _suspend(program)
    updated = drop_item(program, item, reason="cancelled")
    assert updated.ref is not None, "the ref did not survive the status change"
    assert updated.ref.task == "2.1"


def test_actions_do_not_create_a_second_file(program: Path) -> None:
    """One item, one file — a status change is an edit, not a new record."""
    item = _idea(program)
    convert_item(program, item, converted_to="x")
    drop_item(program, item, reason="y")
    assert len(list(captured_dir(program).glob("*.yaml"))) == 1
