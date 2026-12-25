"""A task-complete's `id:` is the stem of the file it lands in, and so is unique.

spec-agent reported (20261225T142906) that two completions filed in the same
second lose one, Roman having seen it in practice. **Measured, and the loss does
not happen**: `write_message_exclusive` creates with `open(..., "x")` and falls
back to `<stem>-2` on collision, so both files exist. Nothing in the read path
loses either — core's `filed_complete_by_change` groups by the `change:`
frontmatter and takes newest-per-task, never the filename or the id.

What WAS real is narrower. `id` was built as `f"{now_ts}-complete-{slug}"` from a
second-resolution stamp, so two filings for the SAME change in one second asserted
the SAME identity — and that string was never the filename either, unlike every
other writer in this repo, which sets `id` to the stem.

So this pins both halves: the files survive, and their ids are distinct and equal
to their stems.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from otaman_cli.bus_write import write_message_exclusive

MSG = (
    "---\nid: __OTAMAN_FINAL_STEM__\nfrom: cli-agent\nto: spec-agent\n"
    "priority: normal\ntype: task-complete\nchange: my-change\n"
    "timestamp: 2026-12-25T14:30:12Z\nstatus: pending\n---\n\n## Subject: filing\n"
)
STEM = "20261225T143012-cli-agent-to-spec-agent-my-change-task-complete.md"


def _id_of(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("id:"):
            return line.split(":", 1)[1].strip()
    raise AssertionError(f"no id in {path}")


# ------------------------------------------------- the loss that does not happen


def test_two_same_second_filings_both_survive(tmp_path: Path) -> None:
    """The claim as reported, measured. Neither file is overwritten."""
    p1 = write_message_exclusive(tmp_path / STEM, MSG)
    p2 = write_message_exclusive(tmp_path / STEM, MSG.replace("filing", "second filing"))

    assert p1 != p2
    assert sorted(f.name for f in tmp_path.glob("*.md")) == sorted([p1.name, p2.name])
    assert "second filing" in p2.read_text(encoding="utf-8"), "the second write was lost"
    assert "second filing" not in p1.read_text(encoding="utf-8"), "the first was overwritten"


# --------------------------------------------------------- the id, which was real


def test_the_id_is_the_stem_of_the_file_it_landed_in(tmp_path: Path) -> None:
    p = write_message_exclusive(tmp_path / STEM, lambda stem: MSG.replace(
        "__OTAMAN_FINAL_STEM__", stem
    ))
    assert _id_of(p) == p.stem


def test_colliding_filings_get_DISTINCT_ids(tmp_path: Path) -> None:
    """The defect: two audited records asserting the same identity."""
    render = lambda stem: MSG.replace("__OTAMAN_FINAL_STEM__", stem)  # noqa: E731
    p1 = write_message_exclusive(tmp_path / STEM, render)
    p2 = write_message_exclusive(tmp_path / STEM, render)

    assert _id_of(p1) != _id_of(p2), (
        f"both filings claim id {_id_of(p1)!r} — distinct audited records must not "
        "share an identity"
    )
    assert _id_of(p2) == p2.stem


def test_a_str_content_caller_is_unchanged(tmp_path: Path) -> None:
    """The callable form is opt-in; nine other writers pass a plain string."""
    p = write_message_exclusive(tmp_path / STEM, MSG)
    assert p.read_text(encoding="utf-8") == MSG


def test_a_body_containing_braces_is_not_mangled(tmp_path: Path) -> None:
    """Why a sentinel and `str.replace`, not `str.format`.

    A filing's body carries change names and task text. `.format` on arbitrary
    content raises on the first stray brace — and a JSON block in a task note is
    not hypothetical.
    """
    braced = MSG.replace("## Subject: filing", "## Subject: filing\n\n" + json.dumps({"a": 1}))
    p = write_message_exclusive(
        tmp_path / STEM, lambda stem: braced.replace("__OTAMAN_FINAL_STEM__", stem)
    )
    assert '{"a": 1}' in p.read_text(encoding="utf-8")
    assert _id_of(p) == p.stem


def test_validation_runs_against_the_rendered_body(tmp_path: Path) -> None:
    """The validator must see what is written, not a pre-substitution draft.

    Pinned because the rendering moved INSIDE the collision loop: a validate step
    left outside it would check a body with the placeholder still in the id field.
    """
    from otaman_cli.bus_write import BusMessageValidationError

    bad = MSG.replace("type: task-complete", "type: not-a-real-type")
    with pytest.raises(BusMessageValidationError):
        write_message_exclusive(
            tmp_path / STEM,
            lambda stem: bad.replace("__OTAMAN_FINAL_STEM__", stem),
            validate=True,
        )
    assert not list(tmp_path.glob("*.md")), "a validation failure still wrote a file"


# ----------------------------------------------------------------- the writer


def test_complete_renders_its_id_through_the_placeholder() -> None:
    """Wiring: the command must use the callable form, or the sentinel ships raw.

    A filing whose `id:` literally reads `__OTAMAN_FINAL_STEM__` would be worse
    than the duplicate it replaced.
    """
    import inspect

    from otaman_cli.commands import complete as mod

    src = inspect.getsource(mod)
    assert "_STEM_PLACEHOLDER" in src
    assert src.count("replace(_STEM_PLACEHOLDER, stem)") == 2, (
        "both the primary filing and the fan-out copy must render their own stem"
    )
    assert "id: __OTAMAN_FINAL_STEM__" in src, "the template no longer carries the sentinel"
