"""CLAUDE.md must not contradict the build it describes.

It said "Python 3.10+" while `pyproject.toml` has declared `>=3.11` — with a
five-line comment explaining that 3.10 "could never resolve" and that the old
floor "cost a real workaround ... protecting an interpreter this package cannot
run on". So the contributor doc told newcomers the exact thing the build had
already been fixed to reject.

Found on 2026-12-25 when core-agent cited cli's pyproject as the precedent for
raising their own floor — citing the code while the prose beside it said the
opposite.

It also led with `uv sync --extra test` and `uv run pytest` as the primary path.
Both are unsatisfiable here: `otaman-core` and `otaman-adapters` are declared
dependencies published to no index, and there is no `[tool.uv.sources]` mapping
them to the sibling checkouts. Measured twice — here, and independently by
core-agent the same day, which is what makes it worth a guard rather than a note.

These are cheap, textual assertions on purpose. The expensive version would parse
the prose; what actually recurs is a VERSION NUMBER drifting out of a sentence.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLAUDE_MD = REPO / "CLAUDE.md"
PYPROJECT = REPO / "pyproject.toml"


@pytest.fixture(scope="module")
def declared_floor() -> str:
    m = re.search(r'^requires-python\s*=\s*"([^"]+)"', PYPROJECT.read_text(encoding="utf-8"), re.M)
    assert m, "pyproject has no requires-python"
    return m.group(1)


def test_the_floor_pyproject_declares_is_3_11_or_higher(declared_floor: str) -> None:
    """Guard the premise: if the floor moves, the assertions below must be re-read
    rather than quietly comparing against a number nobody checked."""
    m = re.match(r">=(\d+)\.(\d+)", declared_floor)
    assert m, f"unexpected requires-python form: {declared_floor}"
    assert (int(m.group(1)), int(m.group(2))) >= (3, 11), declared_floor


def test_claude_md_states_the_same_python_floor(declared_floor: str) -> None:
    major_minor = declared_floor.lstrip(">=")
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert f"Python {major_minor}+" in text, (
        f"CLAUDE.md does not state the declared floor (`{declared_floor}`). It said "
        '"Python 3.10+" for long enough that core-agent cited the pyproject comment '
        "while the prose beside it said the opposite."
    )


def test_claude_md_does_not_state_a_lower_floor() -> None:
    """The specific drift: a stale "3.10+" surviving beside a corrected one."""
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert "Python 3.10+" not in text, (
        "CLAUDE.md still claims Python 3.10+, which `pyproject.toml:9-14` records as "
        "a floor nothing could stand on"
    )


def test_claude_md_does_not_present_uv_run_as_the_way_to_test() -> None:
    """`uv run pytest` cannot resolve here, so advertising it sends the reader into
    a failure whose cause is two repos away."""
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert "Tests: `uv run pytest`" not in text, (
        "CLAUDE.md presents `uv run pytest` as the test command; it is unsatisfiable "
        "while otaman-core/otaman-adapters are declared but unpublished and no "
        "[tool.uv.sources] maps them"
    )


def test_the_uv_claim_is_still_true() -> None:
    """Guard the guard. If someone adds `[tool.uv.sources]`, `uv run` starts
    working and CLAUDE.md's warning becomes the stale thing — so this fails and
    forces the doc to be rewritten rather than left scaring people off a path that
    now works."""
    pyproject = PYPROJECT.read_text(encoding="utf-8")
    assert "[tool.uv.sources]" not in pyproject, (
        "pyproject now maps the sibling checkouts, so `uv run` may resolve — "
        "re-measure and update CLAUDE.md's 'not from uv' paragraph"
    )


def test_claude_md_names_the_working_command() -> None:
    """Saying what is broken without saying what works is half an instruction."""
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert "What works locally" in text
    assert "-o pythonpath=" in text, (
        "the ini-overrides-PYTHONPATH gotcha is not recorded; it cost a session once"
    )
