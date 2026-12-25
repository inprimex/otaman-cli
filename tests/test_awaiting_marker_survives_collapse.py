"""An awaiting-you marker must not be invisible behind a collapsed parent.

Reported by spec-agent, 20261218T122510, from Roman's session:

    Header: `Artifacts · otaman-dev — value lens · 3 awaiting you (:a)`
    Tree:   100+ rows. Exactly ONE carried `◀ you` — captured-items.

The other two — destructive-flag-safety and program-creation-one-door — both
carry `outcome-id: JTBD-95-guardrails-by-default`, and that node renders
collapsed, so their rows and their markers were inside it. Roman found them with
`:a`, from the header hint.

That is the G1 vacuity one level up. A marker the reader cannot see says nothing,
and a header count that disagrees with the visible rows teaches the reader to
distrust the count rather than to look harder.

The instruction came with the report and is honoured literally: **propagate the
marker up, do NOT auto-expand** — collapse-by-default is the tree's own contract.
"""

from __future__ import annotations

import pytest

from otaman_cli.console.tree import TreeNode


def _change(cid: str, *, awaiting: bool = False) -> TreeNode:
    return TreeNode(kind="change", id=cid, title=cid, awaiting=awaiting)


@pytest.fixture
def roman_s_tree() -> tuple[TreeNode, TreeNode]:
    """spec-agent's exact shape: 3 awaiting, 2 of them under a collapsed outcome."""
    parent = TreeNode(
        kind="outcome",
        id="JTBD-95-guardrails-by-default",
        title="guardrails by default",
        collapsed=True,
        children=[
            _change("destructive-flag-safety", awaiting=True),
            _change("program-creation-one-door", awaiting=True),
        ],
    )
    visible = _change("captured-items", awaiting=True)
    return parent, visible


# ------------------------------------------------------------- the defect


def test_a_collapsed_parent_says_how_many_it_hides(roman_s_tree) -> None:
    parent, _ = roman_s_tree
    assert parent.hidden_awaiting == 2
    assert "2 awaiting you inside" in parent.display_label(), parent.display_label()


def test_the_header_count_now_reconciles_with_the_visible_rows(roman_s_tree) -> None:
    """The reader's actual question: the header said 3, the tree showed 1.

    1 visible marker + 2 reported as inside = the 3 the header claims.
    """
    parent, visible = roman_s_tree
    visible_markers = sum("◀ you" in n.display_label() for n in (parent, visible))
    assert visible_markers == 1, "the fixture no longer reproduces the reported shape"
    assert visible_markers + parent.hidden_awaiting == 3


def test_nothing_is_auto_expanded(roman_s_tree) -> None:
    """The instruction that came with the report.

    Expanding on the reader's behalf would contradict collapse-by-default, which
    is the tree's own contract — the summary exists so they do not have to.
    """
    parent, _ = roman_s_tree
    parent.display_label()
    assert parent.collapsed is True, "rendering the summary expanded the node"


# ------------------------------------------------------- no double-counting


def test_an_expanded_parent_adds_no_summary(roman_s_tree) -> None:
    """With the children visible, their own markers speak for themselves."""
    parent, _ = roman_s_tree
    parent.collapsed = False
    assert parent.hidden_awaiting == 0
    assert "awaiting you inside" not in parent.display_label()


def test_a_collapsed_parent_with_nothing_awaiting_stays_quiet(roman_s_tree) -> None:
    """A tree of 100+ rows cannot afford a token on every collapsed node."""
    parent = TreeNode(
        kind="outcome",
        id="JTBD-00",
        title="quiet",
        collapsed=True,
        children=[_change("a"), _change("b")],
    )
    assert parent.hidden_awaiting == 0
    assert "awaiting" not in parent.display_label()


def test_a_leaf_is_unaffected() -> None:
    leaf = _change("captured-items", awaiting=True)
    assert leaf.hidden_awaiting == 0
    assert "◀ you" in leaf.display_label()
    assert "inside" not in leaf.display_label()


# ------------------------------------------------------------- nesting


def test_awaiting_rows_nested_TWO_levels_deep_are_counted() -> None:
    """A collapsed node may contain further collapsed nodes.

    Every row inside is equally hidden, so the count has to be recursive — a
    one-level sum would under-report and reintroduce the same disagreement with
    the header.
    """
    inner = TreeNode(
        kind="solution",
        id="sol",
        title="sol",
        collapsed=True,
        children=[_change("deep-one", awaiting=True)],
    )
    outer = TreeNode(
        kind="outcome",
        id="JTBD-95",
        title="outer",
        collapsed=True,
        children=[_change("shallow", awaiting=True), inner],
    )
    assert outer.hidden_awaiting == 2, (
        "a nested awaiting row was not counted; the header would disagree with the "
        "tree again, one level further down"
    )


def test_a_parent_that_is_itself_awaiting_reports_both() -> None:
    """Its own obligation and the ones it hides are different facts."""
    parent = TreeNode(
        kind="outcome",
        id="JTBD-95",
        title="both",
        collapsed=True,
        awaiting=True,
        children=[_change("inside", awaiting=True)],
    )
    label = parent.display_label()
    assert "◀ you" in label, label
    assert "1 awaiting you inside" in label, label


def test_the_summary_is_styled_like_the_marker_it_stands_for() -> None:
    """It is the one thing a reader scans for; a different shade says it to nobody.

    Same lesson as the dim-row defect in 1.2, which is why the marker is a visible
    TOKEN rather than a colour in the first place.
    """
    parent = TreeNode(
        kind="outcome",
        id="JTBD-95",
        title="t",
        collapsed=True,
        children=[_change("inside", awaiting=True)],
    )
    styles = {style for text, style in parent.row_segments(max_title=48) if "inside" in text}
    assert styles == {"bold yellow"}, styles
