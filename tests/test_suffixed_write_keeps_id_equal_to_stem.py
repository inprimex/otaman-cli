"""A collision-suffixed write left `id:` pointing at a file that does not exist.

`write_message_exclusive` never overwrites: on collision it writes `<stem>-2`,
`<stem>-3`, … The convention is that `id:` EQUALS the written file's stem — the
ack ledger keys on the stem (`acks/<stem>.<agent>.ack`) and the confirmation
ledger keys on the id (`confirmations.py:34`), so a message whose two keys
disagree is reliably addressable by neither.

The callable form of *content* solves this for callers that adopt it. MEASURED
2026-12-27: 15 of cli's 20 call sites pass a pre-rendered STRING, so each produced
`id != stem` the moment it collided. One actually had —
`20261227T011649-spec-agent-to-human-spec-approval-pending-2`, written 01:16 that
morning — and every other was one same-second collision away.

Fixed in the WRITER rather than in 15 callers, which is the argument plugin-agent
made to me about doctor's crash guard: one hardened path is auditable, fifteen
hand-rolled ones are fifteen chances to forget, and a caller added next year
cannot opt out by not knowing.

THE ORACLE IS THE FILE ON DISK — what `id:` says in the bytes that landed, read
back. Asserting the function returned a suffixed Path proves only that the
collision happened, which was never in doubt.
"""

from __future__ import annotations

import re

import pytest

from otaman_cli.bus_write import write_message_exclusive

STEM = "20260601T000001-core-agent-to-cli-agent-a-message"


def _body(stem: str, *, extra: str = "") -> str:
    return (
        f"---\nid: {stem}\nfrom: core-agent\nto: cli-agent\ntype: info\n"
        f"timestamp: 2026-06-01T00:00:01+00:00\nstatus: pending\n{extra}---\n\n"
        f"## Subject: a subject\n\nbody text\n"
    )


def _id_of(path) -> str:
    m = re.search(r"^id:\s*(\S+)", path.read_text(encoding="utf-8"), re.M)
    assert m, f"no id in {path.name}"
    return m.group(1)


def test_the_uncollided_write_is_byte_identical(tmp_path) -> None:
    """CONTROL, and the one that bounds the change. 99.99% of writes do not
    collide and must get the caller's bytes back unchanged."""
    body = _body(STEM)
    p = write_message_exclusive(tmp_path / f"{STEM}.md", body)
    assert p.stem == STEM
    assert p.read_text(encoding="utf-8") == body, "an uncollided write was modified"


def test_a_suffixed_write_retargets_the_id(tmp_path) -> None:
    """The defect: the id named a file that does not exist."""
    write_message_exclusive(tmp_path / f"{STEM}.md", _body(STEM))
    second = write_message_exclusive(tmp_path / f"{STEM}.md", _body(STEM))

    assert second.stem == f"{STEM}-2", f"the collision did not suffix: {second.name}"
    assert _id_of(second) == f"{STEM}-2", (
        f"the suffixed file's id is {_id_of(second)!r} but it lives at "
        f"{second.stem!r} — the ack ledger keys on the stem and the confirmation "
        "ledger on the id, so the two disagree"
    )


def test_the_first_file_is_untouched_by_the_second_write(tmp_path) -> None:
    """A retarget must not reach back into the file that was already there."""
    first = write_message_exclusive(tmp_path / f"{STEM}.md", _body(STEM))
    write_message_exclusive(tmp_path / f"{STEM}.md", _body(STEM))
    assert _id_of(first) == STEM, "the original file's id was rewritten"


def test_a_third_collision_keeps_counting(tmp_path) -> None:
    for _ in range(3):
        write_message_exclusive(tmp_path / f"{STEM}.md", _body(STEM))
    third = tmp_path / f"{STEM}-3.md"
    assert third.is_file(), "no third file was written"
    assert _id_of(third) == f"{STEM}-3"


def test_a_DELIBERATELY_different_id_is_left_alone(tmp_path) -> None:
    """CONTROL that scopes the rewrite. Callers legitimately use a non-stem id —
    the short commit-hash form, or a confirmation-ledger key. Only an id that
    exactly equals the original stem is retargeted."""
    deliberate = "20260601T000001-454248d"
    body = _body(STEM).replace(f"id: {STEM}\n", f"id: {deliberate}\n", 1)
    write_message_exclusive(tmp_path / f"{STEM}.md", body)
    second = write_message_exclusive(tmp_path / f"{STEM}.md", body)

    assert second.stem == f"{STEM}-2"
    assert _id_of(second) == deliberate, (
        "a caller's deliberately-chosen id was rewritten to the stem"
    )


def test_body_prose_mentioning_an_id_is_not_rewritten(tmp_path) -> None:
    """Only the frontmatter line, first occurrence. A message whose BODY quotes
    `id: <stem>` — a report about this very defect would — must keep its prose."""
    quoted = f"\nSomeone wrote `id: {STEM}` in the body.\n"
    body = _body(STEM) + quoted
    write_message_exclusive(tmp_path / f"{STEM}.md", body)
    second = write_message_exclusive(tmp_path / f"{STEM}.md", body)

    text = second.read_text(encoding="utf-8")
    assert _id_of(second) == f"{STEM}-2", "the frontmatter id was not retargeted"
    assert f"`id: {STEM}`" in text, "the body prose was rewritten too"


def test_the_callable_form_still_wins(tmp_path) -> None:
    """Callers that already adopted the callable must be unaffected — it receives
    the final stem and renders itself, so the retarget must not double-handle it."""
    write_message_exclusive(tmp_path / f"{STEM}.md", lambda s: _body(s))
    second = write_message_exclusive(tmp_path / f"{STEM}.md", lambda s: _body(s))
    assert _id_of(second) == f"{STEM}-2"


def test_a_body_with_no_id_line_is_unchanged(tmp_path) -> None:
    """Not every writer emits frontmatter. Absence must be a no-op, not a crash."""
    plain = "no frontmatter here\n"
    write_message_exclusive(tmp_path / f"{STEM}.md", plain)
    second = write_message_exclusive(tmp_path / f"{STEM}.md", plain)
    assert second.read_text(encoding="utf-8") == plain


@pytest.mark.parametrize("site", ["approve", "emergency_halt", "notify_change"])
def test_the_exposed_callers_are_covered_by_construction(site) -> None:
    """The point of fixing it in the writer: these callers pass a pre-rendered
    string and were each one collision from `id != stem`. They need no change, so
    this asserts they still route through the hardened writer rather than having
    grown a private write."""
    import inspect

    mod = {
        "approve": "otaman_cli.commands.approve",
        "emergency_halt": "otaman_cli.commands.emergency_halt",
        "notify_change": "otaman_cli.notify_change",
    }[site]
    src = inspect.getsource(__import__(mod, fromlist=["x"]))
    assert "write_message_exclusive" in src, f"{site} no longer uses the hardened writer"
