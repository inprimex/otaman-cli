"""dispatch-idempotency-and-terminal-clear 3.1-3.3 — the pending-request filter.

A tracking row leaves the human's queue for two reasons that are NOT the same
reason: a human decided it, or the lifecycle retired it by derivation because
its change reached a terminal or satisfied stage. Before this, five cli surfaces
each hardcoded ``f"{stem}.human.ack"`` and knew only the first, so a row stayed
up after its change was archived — most of the 86% noise measured on the live
queue 2026-12-09.

Every suffix and precedence rule here comes from ``otaman_core.tracker_resolution``
(seam 4.1); the guard at the bottom asserts cli restates neither suffix.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest
from otaman_core.tracker_resolution import (
    HUMAN_ACK_SUFFIX,
    SYSTEM_RESOLUTION_SUFFIX,
    TrackerResolution,
    render_system_resolution,
)

from otaman_cli import retired_requests
from otaman_cli.retired_requests import (
    HUMAN,
    SYSTEM,
    describe,
    retired_stems,
    retirement_detail,
    retirement_of,
)

STEM = "20261209T212513-cli-agent-to-human-spec-change-request"


@pytest.fixture
def acks(tmp_path: Path) -> Path:
    d = tmp_path / "acks"
    d.mkdir()
    return d


def _human(acks: Path, stem: str = STEM, verdict: str = "approved") -> Path:
    p = acks / f"{stem}{HUMAN_ACK_SUFFIX}"
    p.write_text(f"{verdict}\n", encoding="utf-8")
    return p


def _system(
    acks: Path,
    stem: str = STEM,
    *,
    change: str = "check-sort",
    verdict: str = "terminal",
    evidence: str = "archive/2026-12-01-check-sort",
) -> Path:
    p = acks / f"{stem}{SYSTEM_RESOLUTION_SUFFIX}"
    p.write_text(
        render_system_resolution(
            TrackerResolution(change=change, verdict=verdict, evidence=evidence)
        ),
        encoding="utf-8",
    )
    return p


# ---------------------------------------------------------------------------
# 3.1 — hidden for either reason, and it can say which


def test_a_live_row_is_not_retired(acks: Path):
    assert retired_stems(acks) == {}
    assert retirement_of(acks, STEM) is None
    assert retirement_detail(acks, STEM) is None


def test_a_human_decision_retires_the_row(acks: Path):
    _human(acks)

    assert retired_stems(acks) == {STEM: HUMAN}
    assert retirement_of(acks, STEM) == HUMAN


def test_a_lifecycle_derivation_also_retires_the_row(acks: Path):
    """The half the old filter could not see."""
    _system(acks)

    assert retired_stems(acks) == {STEM: SYSTEM}
    assert retirement_of(acks, STEM) == SYSTEM


def test_the_human_record_wins_when_both_exist(acks: Path):
    """A real decision is not a tidy-up, and the queue must never report it as
    one. Asserted for BOTH entry points, because a listing and a single lookup
    that disagree about precedence is the drift this module exists to prevent."""
    _system(acks)
    _human(acks)

    assert retired_stems(acks)[STEM] == HUMAN
    assert retirement_of(acks, STEM) == HUMAN


def test_an_absent_acks_dir_hides_nothing(tmp_path: Path):
    """Degrade by SHOWING rows, never by hiding a live decision behind IO."""
    assert retired_stems(tmp_path / "nope") == {}
    assert retirement_of(tmp_path / "nope", STEM) is None


def test_unrelated_files_in_the_acks_dir_are_not_retirements(acks: Path):
    (acks / "notes.txt").write_text("x\n", encoding="utf-8")
    (acks / f"{STEM}.something-else").write_text("x\n", encoding="utf-8")

    assert retired_stems(acks) == {}


# ---------------------------------------------------------------------------
# 3.3 — an already-decided target reports its verdict and WHERE


def test_a_human_decision_reports_its_verdict_and_path(acks: Path):
    path = _human(acks, verdict="rejected")

    detail = retirement_detail(acks, STEM)

    assert detail["retired_by"] == HUMAN
    assert detail["verdict"] == "rejected"
    assert detail["recorded_at"] == str(path)


def test_a_system_resolution_reports_its_verdict_evidence_and_path(acks: Path):
    path = _system(acks, verdict="satisfied", evidence="changes/check-sort")

    detail = retirement_detail(acks, STEM)

    assert detail["retired_by"] == SYSTEM
    assert detail["verdict"] == "satisfied"
    assert detail["evidence"] == "changes/check-sort"
    assert detail["recorded_at"] == str(path)


def test_an_unreadable_record_still_reports_the_retirement(acks: Path):
    """ "Decided, and here is the file" beats "not found" — the whole point of
    3.3 is that the operator stops hunting."""
    (acks / f"{STEM}{HUMAN_ACK_SUFFIX}").write_text("", encoding="utf-8")

    detail = retirement_detail(acks, STEM)

    assert detail["retired_by"] == HUMAN
    assert detail["verdict"] == "decided"
    assert HUMAN_ACK_SUFFIX in detail["recorded_at"]


def test_describe_names_what_happened_and_where(acks: Path):
    _system(acks, evidence="archive/2026-12-01-check-sort")

    line = describe(retirement_detail(acks, STEM))

    assert "lifecycle derivation" in line
    assert "archive/2026-12-01-check-sort" in line
    assert "recorded at" in line


def test_describe_distinguishes_a_human_from_a_derivation(acks: Path):
    _human(acks)
    human_line = describe(retirement_detail(acks, STEM))

    other = "20261011T102747-x-to-human-spec-change-request"
    _system(acks, stem=other)
    system_line = describe(retirement_detail(acks, other))

    assert "by a human" in human_line
    assert "by a human" not in system_line
    assert human_line != system_line


# ---------------------------------------------------------------------------
# 3.2 — no path writes a human ack on behalf of a derivation (D5)


def test_reading_a_retirement_never_writes_anything(acks: Path):
    """A derivation must not become recordable as a human's decision, and the
    cheapest way that happens is a read path that "normalises" one into the
    other. Asserted as: the directory is byte-identical afterwards."""
    _system(acks)
    before = {p.name: p.read_bytes() for p in acks.iterdir()}

    retired_stems(acks)
    retirement_of(acks, STEM)
    describe(retirement_detail(acks, STEM))

    after = {p.name: p.read_bytes() for p in acks.iterdir()}
    assert after == before
    assert not list(acks.glob(f"*{HUMAN_ACK_SUFFIX}"))


def test_this_module_writes_no_files_at_all():
    """Structural, not incidental: a writer added here would be a derivation
    with filesystem authority over the human's record."""
    src = inspect.getsource(retired_requests)
    for forbidden in ("write_text(", "write_bytes(", "open(", "unlink(", "mkdir("):
        assert forbidden not in src, f"{forbidden} appeared in a read-only module"


# ---------------------------------------------------------------------------
# Seam — cli restates neither suffix


def test_cli_does_not_restate_the_retirement_suffixes():
    """The suffixes are core's. A cli-local ".human.ack" literal is how five
    surfaces came to disagree in the first place.

    Walks the AST rather than grepping, and skips DOCSTRINGS. A line-based grep
    was tried first and failed on this module's own docstring, which names the
    suffix as prose — the same false positive that forced `ast` on two earlier
    guards in this repo. Prose describing the rule is not a restatement of it;
    an f-string building the path is, and only the AST tells them apart.
    """
    import ast

    root = Path(retired_requests.__file__).resolve().parent
    offenders: list[str] = []

    for path in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - not our concern here
            continue

        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        }

        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docstrings:
                continue
            for suffix in (HUMAN_ACK_SUFFIX, SYSTEM_RESOLUTION_SUFFIX):
                if suffix in node.value:
                    offenders.append(f"{path.name}:{node.lineno}: {suffix}")

    assert not offenders, (
        "these cli modules restate a retirement suffix instead of reading it "
        f"from otaman_core.tracker_resolution: {offenders}"
    )
