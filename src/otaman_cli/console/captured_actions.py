"""resume / convert / drop for a captured item — captured-items 1.3, design D4.

The three lifecycle actions, separated from the screen that offers them so they
are testable without Textual and so the verb could reach them too.

D4, quoted because each clause rules out an obvious wrong implementation:

  **resume** (suspend-ref): marks `resumed`, sends the owning agent an info nudge
  naming the task. "It does not reorder queues — the ref points at the real task,
  which never left the owner's queue."

  **convert** (idea): pre-fills the existing formal path — an SCR or an
  outcome-proposal send — and on send marks `converted` with `converted_to`.
  "No new approval semantics."

  **drop**: marks `dropped` with the reason in `note`. "Files are never deleted
  (audit)."

So: resume does not touch a queue, convert does not approve anything, and drop
does not unlink. Each of those is asserted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from otaman_cli.captured import (
    CapturedItem,
    CapturedKind,
    CapturedStatus,
    item_path,
    load_item,
    write_item,
)

__all__ = ["convert_item", "drop_item", "nudge_body", "resume_item"]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _restated(item: CapturedItem, **changes) -> CapturedItem:
    """A new item with *changes* applied, re-validated by the model.

    Mutating in place would skip the kind-conditional validator, which is the one
    thing standing between a status change and an item the console cannot render.
    """
    data = item.model_dump(mode="python")
    data.update(changes)
    return CapturedItem.model_validate(data)


def nudge_body(item: CapturedItem, *, by: str) -> tuple[str, str]:
    """(subject, body) for the resume nudge. One home, so the test reads what ships."""
    assert item.ref is not None  # guaranteed by the model for a suspend-ref
    subject = f"Resumed: {item.ref.change} {item.ref.task}"
    body = (
        f"**{by}** resumed a parked reference to your task.\n\n"
        f"- change: `{item.ref.change}`\n"
        f"- task: `{item.ref.task}`\n"
        f"- parked as: `{item.id}`"
        + (f"\n- note: {item.note}" if item.note else "")
        + "\n\nThis is a NUDGE, not a new assignment. The task never left your "
        "queue and nothing has been reordered — the parked item only pointed at "
        "it, and it is now marked resumed.\n"
    )
    return subject, body


def resume_item(
    root: Path, item: CapturedItem, *, by: str, send: bool = True
) -> tuple[CapturedItem, str | None]:
    """Mark *item* resumed and nudge the owning agent. Returns (item, nudge stem).

    Only a suspend-ref can be resumed: an idea has no task to return to, and
    offering resume on one would promise something the ref cannot deliver.
    """
    if item.kind is not CapturedKind.SUSPEND_REF:
        raise ValueError("only a suspend-ref can be resumed — an idea has no task to return to")
    if item.ref is None:  # pragma: no cover - the model forbids it
        raise ValueError("a suspend-ref with no ref cannot be resumed")

    updated = _restated(item, status=CapturedStatus.RESUMED)
    write_item(root, updated)

    stem: str | None = None
    if send:
        from otaman_cli.bus_stem_gate import bus_stem
        from otaman_cli.bus_write import write_message_exclusive

        subject, body = nudge_body(updated, by=by)
        now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        _stem = bus_stem()
        name = _stem.build_filename(
            timestamp=now, sender="human", recipient=item.ref.agent, slug="resumed-captured-ref"
        )
        active = root / ".agents" / "bus" / "active"
        active.mkdir(parents=True, exist_ok=True)
        # `info`, per D4 — a nudge is not an assignment, and `task-assignment`
        # would put it in the owner's assigned list, which is exactly the
        # queue-reordering D4 forbids.
        content = (
            "---\nid: __OTAMAN_FINAL_STEM__\nfrom: human\n"
            f"to: {item.ref.agent}\npriority: normal\ntype: info\n"
            f"timestamp: {_now_iso()}\nstatus: pending\n---\n\n"
            f"## Subject: {subject}\n\n{body}"
        )
        stem = write_message_exclusive(
            active / name,
            lambda s: content.replace("__OTAMAN_FINAL_STEM__", s),
        ).stem
    return updated, stem


def convert_item(root: Path, item: CapturedItem, *, converted_to: str) -> CapturedItem:
    """Mark *item* converted, recording WHAT it became.

    Called after the formal path has produced something — an SCR stem or an
    artifact path. It does not create that thing and grants it nothing: D4 says
    "no new approval semantics", so a converted item is a parked thought with a
    forwarding address, not an approved one.

    Only an idea converts. A suspend-ref points at work that already exists in a
    change; there is nothing to convert it INTO.
    """
    if item.kind is not CapturedKind.IDEA:
        raise ValueError("only an idea can be converted — a suspend-ref already points at work")
    if not converted_to.strip():
        raise ValueError("convert requires what it became (an SCR stem or artifact path)")
    updated = _restated(item, status=CapturedStatus.CONVERTED, converted_to=converted_to.strip())
    write_item(root, updated)
    return updated


def drop_item(root: Path, item: CapturedItem, *, reason: str) -> CapturedItem:
    """Mark *item* dropped, with the reason in `note`. The FILE SURVIVES.

    D4: "Files are never deleted (audit)." A dropped thought is a decision about
    that thought, and deleting the record would lose the decision along with it.
    """
    if not reason.strip():
        raise ValueError("drop requires a reason — it is recorded in `note` for the audit")
    updated = _restated(item, status=CapturedStatus.DROPPED, note=reason.strip())
    write_item(root, updated)
    return updated


def reload_item(root: Path, item_id: str) -> CapturedItem:
    """Re-read one item from disk, by id."""
    return load_item(item_path(root, item_id))
