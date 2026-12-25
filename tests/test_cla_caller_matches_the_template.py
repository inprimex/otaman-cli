"""This repo's CLA caller must not drift from the template that declares itself its source.

`otaman-deploy/docs/cla/caller-template.yml` is declared "the single source" by
the CLA runbook. otaman-cli's caller had drifted: `issues: write` was missing,
and a called workflow cannot exceed the caller's token, so the comment path was
short a permission the template says it needs.

Found by router-agent (20261225T132257), who diffed the template before adopting
it rather than copying from this repo as I had suggested. The drift postdates the
advice.

The uncomfortable shape, in their words: every CE repo is private today and the
caller no-ops pre-flip, so nobody discovers the difference until the public flip,
when external contributors exist and the comment path is first exercised for
real. The divergence is invisible for exactly as long as the feature is dormant.

The expectation is pinned as a LITERAL here rather than read from the template,
because CI checks out otaman-core, bridge, plugin and adapters — not
otaman-deploy. A test that could only ever say NOT CHECKED in CI is not coverage.
The template is cross-checked opportunistically when it is present, and says so
when it is not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parent.parent
CALLER = REPO / ".github" / "workflows" / "cla.yml"
TEMPLATE = REPO.parent / "otaman-deploy" / "docs" / "cla" / "caller-template.yml"

#: Source: otaman-deploy/docs/cla/caller-template.yml, 2026-12-25.
EXPECTED_PERMISSIONS = {
    "actions": "write",
    "contents": "read",
    "issues": "write",
    "pull-requests": "write",
    "statuses": "write",
}


@pytest.fixture(scope="module")
def caller() -> dict:
    assert CALLER.is_file(), f"{CALLER} is missing"
    return yaml.safe_load(CALLER.read_text(encoding="utf-8")) or {}


def test_the_caller_declares_the_expected_permissions(caller: dict) -> None:
    got = caller.get("permissions")
    assert got == EXPECTED_PERMISSIONS, (
        "the CLA caller's permissions differ from the template's. A called "
        "workflow cannot exceed the caller's token, so a missing key silently "
        "disables whatever rides on it.\n"
        f"  expected: {sorted(EXPECTED_PERMISSIONS)}\n"
        f"  got:      {sorted(got or {})}"
    )


def test_issues_write_specifically_is_present(caller: dict) -> None:
    """The key that was actually missing, named so a regression is unambiguous."""
    assert (caller.get("permissions") or {}).get("issues") == "write", (
        "`issues: write` is gone again — the comment path on PRs rides the issues "
        "API, and this repo was short that permission until 2026-12-25"
    )


def test_the_template_still_agrees_or_says_it_could_not_be_read() -> None:
    """Cross-check the declared source when it is available.

    NOT CHECKED is reported explicitly rather than passing quietly: CI does not
    check out otaman-deploy, so a silent pass here would be indistinguishable
    from agreement, which is the failure class this repo keeps fixing elsewhere.
    """
    if not TEMPLATE.is_file():
        pytest.skip(
            f"NOT CHECKED — the declared source {TEMPLATE} is absent (CI does not "
            "check out otaman-deploy). EXPECTED_PERMISSIONS is a pinned copy; if "
            "the template changed, this test cannot tell you."
        )
    template = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8")) or {}
    assert template.get("permissions") == EXPECTED_PERMISSIONS, (
        "the template has changed and EXPECTED_PERMISSIONS here has not. Update "
        "this literal AND every caller — the template declaring itself 'the single "
        "source' is what makes a stale copy a drift rather than a choice.\n"
        f"  template: {sorted(template.get('permissions') or {})}\n"
        f"  pinned:   {sorted(EXPECTED_PERMISSIONS)}"
    )
