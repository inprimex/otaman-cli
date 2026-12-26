"""A missing `SECTION_KEYS` must be REPORTED, not silently absorbed.

core-agent audited this seam from their side (core #170, 20261226T002519) after I
mentioned `propose`'s derive-don't-list pattern, and found that cli's consumer
degrades silently:

    spec_gate_surface.py   sections = tuple(getattr(core, "SECTION_KEYS", ()) or ())

They were right about the shape — `or ()` is defensive in the direction that
hides the loss — and the CONSEQUENCE is sharper than "section handling goes
vacuous". Measured 2026-12-26 by deleting the export:

    pre-rubric SCR, export present   PREDATES_TEMPLATE  (correctly exempt)
    pre-rubric SCR, export deleted   0/100              <- a hard zero
    modern SCR,     export deleted   75/100             <- unaffected

So the loss is confined to the predates-template EXEMPTION, which is also why it
would go unnoticed: every row that still scores looks right. The comment on that
branch records what a false zero costs — 19 legitimate pre-rubric items in red is
how a reviewer learns to ignore the number.

The fix keeps the score and reports the arm that could not run. My first attempt
returned NOT_SCORED for everything, which discarded a correct 75: the SCORE never
depended on SECTION_KEYS, only the exemption did.
"""

from __future__ import annotations

import pytest

from otaman_cli import spec_gate_surface as sgs

PRE_RUBRIC = "## Subject: Spec change request: a pre-rubric proposal\n\nProse, no sections.\n"
MODERN = (
    "## Subject: Spec change request: a modern one\n\n"
    "### Problem as observed\np\n\n### Evidence\ne\n\n### Impact\ni\n\n"
    "### Proposed direction\nd\n\n### Scope boundary\ns\n\n### Routing\notaman-cli\n\n"
    "### Workaround in use\nw\n"
)


@pytest.fixture
def without_section_keys():
    """Delete core's export for the duration, restoring it after."""
    from otaman_core import spec_gate

    assert hasattr(spec_gate, "SECTION_KEYS"), (
        "core no longer exports SECTION_KEYS at all — this fixture simulates that "
        "state, so if it is already the real one the test below proves nothing"
    )
    saved = spec_gate.SECTION_KEYS
    delattr(spec_gate, "SECTION_KEYS")
    try:
        yield
    finally:
        spec_gate.SECTION_KEYS = saved


def _findings(score) -> list[str]:
    return [f[0] for f in score.findings]


def test_the_exemption_works_while_the_export_is_there() -> None:
    """The control. Without this, the test below cannot tell a fixed consumer from
    a core that never exported the keys."""
    assert sgs.score_for_scr(PRE_RUBRIC, platform_repos=()).error == sgs.PREDATES_TEMPLATE
    assert sgs.score_for_scr(MODERN, platform_repos=()).value == 75


def test_a_missing_export_is_REPORTED_as_a_finding(without_section_keys) -> None:
    score = sgs.score_for_scr(MODERN, platform_repos=())
    assert "section-keys-unavailable" in _findings(score), (
        f"the unchecked arm is not reported: {_findings(score)}"
    )


def test_a_correct_SCORE_survives_the_missing_export(without_section_keys) -> None:
    """The score never depended on SECTION_KEYS. Returning NOT_SCORED here — my
    first fix — threw away a correct 75 to report a gap in a different arm."""
    assert sgs.score_for_scr(MODERN, platform_repos=()).value == 75


def test_a_pre_rubric_proposal_carries_the_reason_its_zero_may_be_wrong(
    without_section_keys,
) -> None:
    """It still scores 0 — the ambiguity between "pre-template" and "unfilled" is
    not resolvable without the keys, and this surface does not pretend otherwise.
    What it must not do is present that 0 unqualified."""
    score = sgs.score_for_scr(PRE_RUBRIC, platform_repos=())
    assert "section-keys-unavailable" in _findings(score), _findings(score)
