"""captured-items 1.1 — the store, its schema, and its load/list helpers.

A captured item is PRE-ARTIFACT: a thought parked before it is an outcome, a
solution or a proposal, or a pointer back to a task someone stepped away from. It
has no approval semantics and never appears in the artifact tree (design D5).

Design D2 fixes the schema and makes two things conditional on `kind`: `ref` is
required for a `suspend-ref` and `target_type` belongs to an `idea`. Both are
enforced in the model rather than at each reader — a model that accepted either
field on either kind would let the console render a suspend-ref with no task to
resume, which is the one thing resume needs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("yaml")

from otaman_cli.captured import (  # noqa: E402
    CapturedItem,
    CapturedKind,
    CapturedStatus,
    TargetType,
    captured_dir,
    list_items,
    load_item,
    new_stem,
    write_item,
)

BASE = {"created": "2026-12-25T15:40:00Z", "created_by": "cli-agent"}


def _idea(**over) -> CapturedItem:
    return CapturedItem(
        id=over.pop("id", "20261225T154000-an-idea"),
        kind="idea",
        title=over.pop("title", "an idea"),
        **{**BASE, **over},
    )


def _suspend(**over) -> CapturedItem:
    return CapturedItem(
        id=over.pop("id", "20261225T154001-resume-dfs"),
        kind="suspend-ref",
        title=over.pop("title", "resume dfs 2.1"),
        ref=over.pop(
            "ref", {"agent": "cli-agent", "change": "destructive-flag-safety", "task": "2.1"}
        ),
        **{**BASE, **over},
    )


# ------------------------------------------------- D2: kind-conditional fields


def test_a_suspend_ref_requires_its_ref() -> None:
    """Without it, resume has no task to point at — and D4 says the ref IS the
    pointer, since the task never left the owner's queue."""
    with pytest.raises(ValueError, match="requires a `ref`"):
        CapturedItem(id="s", kind="suspend-ref", title="x", **BASE)


def test_an_idea_may_not_carry_a_ref() -> None:
    with pytest.raises(ValueError, match="belongs to a suspend-ref"):
        _idea(ref={"agent": "a", "change": "c", "task": "1.1"})


def test_a_suspend_ref_may_not_carry_a_target_type() -> None:
    with pytest.raises(ValueError, match="belongs to an idea"):
        _suspend(target_type="outcome")


def test_an_idea_may_carry_a_target_type() -> None:
    assert _idea(target_type="outcome").target_type is TargetType.OUTCOME


def test_a_blank_title_is_refused() -> None:
    """`title: <one line, required>`. Whitespace is not a title."""
    with pytest.raises(ValueError, match="cannot be blank"):
        _idea(title="   ")


def test_an_unknown_field_is_refused() -> None:
    """`extra="forbid"` is what makes a typo a refusal instead of a dropped line."""
    with pytest.raises(ValueError):
        _idea(targettype="outcome")


def test_a_ref_with_an_unknown_field_is_refused() -> None:
    with pytest.raises(ValueError):
        _suspend(ref={"agent": "a", "change": "c", "task": "1", "extra": "x"})


def test_status_defaults_to_parked() -> None:
    assert _idea().status is CapturedStatus.PARKED


# ------------------------------------------------------------- the id and stem


def test_the_stem_is_stamp_plus_slug() -> None:
    stem = new_stem("Runner Socket Idea!", now=datetime(2026, 12, 25, 15, 40, tzinfo=timezone.utc))
    assert stem == "20261225T154000-runner-socket-idea"


def test_a_title_that_slugs_to_nothing_still_gets_a_stem() -> None:
    stem = new_stem("!!!", now=datetime(2026, 12, 25, 15, 40, tzinfo=timezone.utc))
    assert stem == "20261225T154000-item"


def test_the_id_comes_from_the_FILENAME_not_the_body(tmp_path: Path) -> None:
    """D2: "id: ... # stem, from filename".

    The body's own `id:` is overridden, not trusted: the stem is what every other
    surface cites, and a copied or renamed file would otherwise carry an id
    pointing at something else. Same lesson as cli #348 — derive once.
    """
    d = captured_dir(tmp_path)
    d.mkdir(parents=True)
    p = d / "20261225T154000-real-stem.yaml"
    p.write_text(
        "id: a-stale-id-from-somewhere-else\nkind: idea\ntitle: t\n"
        "created: '2026-12-25T15:40:00Z'\ncreated_by: cli-agent\nstatus: parked\n",
        encoding="utf-8",
    )
    assert load_item(p).id == "20261225T154000-real-stem"


def test_the_written_file_does_not_duplicate_the_id(tmp_path: Path) -> None:
    """Two copies of one identity can disagree; the filename is the one that counts."""
    p = write_item(tmp_path, _idea())
    assert "id:" not in p.read_text(encoding="utf-8")
    assert load_item(p).id == p.stem


# --------------------------------------------------------------- round trip


def test_an_item_round_trips(tmp_path: Path) -> None:
    original = _suspend(note="stepped away mid-sabotage")
    loaded = load_item(write_item(tmp_path, original))
    assert loaded.kind is CapturedKind.SUSPEND_REF
    assert loaded.title == original.title
    assert loaded.ref is not None and loaded.ref.task == "2.1"
    assert loaded.note == "stepped away mid-sabotage"


def test_optional_fields_are_omitted_not_written_as_null(tmp_path: Path) -> None:
    body = write_item(tmp_path, _idea()).read_text(encoding="utf-8")
    assert "note:" not in body
    assert "null" not in body


def test_write_validates_before_touching_the_disk(tmp_path: Path) -> None:
    """An invalid item must not leave a half-written file behind."""
    bad = _idea()
    object.__setattr__(bad, "kind", CapturedKind.SUSPEND_REF)  # ref now missing
    with pytest.raises(ValueError):
        write_item(tmp_path, bad)
    assert (
        not list(captured_dir(tmp_path).glob("*.yaml")) if captured_dir(tmp_path).is_dir() else True
    )


# ------------------------------------------------------------------- listing


def test_an_absent_store_lists_empty_rather_than_raising(tmp_path: Path) -> None:
    assert list_items(tmp_path) == []


def test_items_list_newest_first(tmp_path: Path) -> None:
    write_item(tmp_path, _idea(id="20261225T154000-older", title="older"))
    write_item(tmp_path, _idea(id="20261225T154500-newer", title="newer"))
    assert [i.title for i in list_items(tmp_path)] == ["newer", "older"]


def test_listing_filters_by_status(tmp_path: Path) -> None:
    write_item(tmp_path, _idea(id="20261225T154000-parked"))
    write_item(tmp_path, _idea(id="20261225T154500-dropped", status="dropped"))
    parked = list_items(tmp_path, statuses={CapturedStatus.PARKED})
    assert [i.id for i in parked] == ["20261225T154000-parked"]


def test_an_unreadable_item_RAISES_rather_than_vanishing(tmp_path: Path) -> None:
    """A parked thought that silently disappears from the list is the ghost-queue
    shape, and not losing thoughts is the entire point of this store."""
    write_item(tmp_path, _idea())
    (captured_dir(tmp_path) / "20261225T160000-broken.yaml").write_text(
        "kind: idea\ntitle: t\n",
        encoding="utf-8",  # missing created/created_by
    )
    with pytest.raises(ValueError):
        list_items(tmp_path)


def test_a_dropped_item_keeps_its_file(tmp_path: Path) -> None:
    """D4: "Files are never deleted (audit)"."""
    p = write_item(tmp_path, _idea(status="dropped", note="not worth doing"))
    assert p.is_file()
    assert load_item(p).status is CapturedStatus.DROPPED
    assert load_item(p).note == "not worth doing"


def test_converted_to_is_recorded(tmp_path: Path) -> None:
    item = _idea(status="converted", converted_to="20261225T160000-cli-agent-to-human-scr")
    assert load_item(write_item(tmp_path, item)).converted_to.endswith("-scr")


# ------------------------------------------------------------------ the store


def test_the_store_sits_under_dot_agents(tmp_path: Path) -> None:
    """A sibling of knowledge/ and bus/, not a child of either: a captured item is
    neither a durable fact nor a message."""
    assert captured_dir(tmp_path) == tmp_path / ".agents" / "captured"
