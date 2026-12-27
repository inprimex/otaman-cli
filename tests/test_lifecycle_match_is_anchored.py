"""An approved SCR vanished from the stalled-work report because its title
mentioned a different change.

`derive_lifecycle` closes an approval when its title names a change folder. The
test was a bidirectional substring match:

    s == e or s in e or e in s

so any approval whose title MENTIONS another change was closed as that change.
Measured on this program's bus — 120 approved titles against 179 change slugs —
the offset at which the match begins separates the two populations cleanly:

    segment offset 0 : 59   `<change-name> <description>`
    segment offset 1 : 3    `SCR: <change-name> ...`
    segment offset 2 : 9    `JTBD-57 — <change-name> ...`
    segment offset 3 : 1    `Spec amendment request: <change-name> ...`
    offsets 4-8      : 0    <- nothing
    segment offset 9+: 4    the title mentioning a change in its BODY

A prefix is short; a mention is deep. The gap at 4-8 is why the bound can be a
number rather than a guess.

The three deep matches, each a different change closed as the one it referenced:

    blind-check decay ... extend NO-SILENT-SUCCESS ...        offset 18
    structural guard ... independent of POLICY-ENGINE          offset 11
    JS/TS lint standard ... (companion to CE-LINT-STANDARD)    offset  9

Two of those were closed anyway by other clauses — one cited in a change's
`approved_by`, one in the disposition ledger — so the loose match was REDUNDANT
for them and uniquely wrong for `blind-check decay`, which it hid completely.

Why hiding it completely is the harm: an approved change that is never authored
has no surface anywhere else. It is not in a queue file, and `otaman check`
renders it under a heading that explicitly says those rows are "not work awaiting
anyone". spec-agent confirmed the cost directly (20261227T124705) — two SCRs
"fell out of my working set — not queued, lost", and four days passed before
anyone read the list closely enough to notice.

The oracle is a TITLE THAT MENTIONS ANOTHER CHANGE still being reported, with a
control that ordinary title prefixes are still matched — a fix that simply
required an exact match would pass the first and break 13 real closures.
"""

from __future__ import annotations

import pytest

from otaman_cli.lifecycle import _MAX_TITLE_PREFIX_SEGMENTS, _names_the_change

# --------------------------------------------------------------- the defect


@pytest.mark.parametrize(
    "slug, mentioned",
    [
        (
            "blind-check-decay-a-guard-verified-at-admission-can-stop-covering-its-target-"
            "later-and-nothing-notices-extend-no-silent-success-to-make-verification-a-"
            "standing-property",
            "no-silent-success",
        ),
        (
            "structural-hook-based-guard-on-destructive-git-gh-operations-independent-of-"
            "policy-engine-covers-delete-force-push",
            "policy-engine",
        ),
        (
            "js-ts-lint-standard-for-otaman-web-companion-to-ce-lint-standard",
            "ce-lint-standard",
        ),
    ],
)
def test_a_title_that_merely_mentions_a_change_does_not_name_it(slug, mentioned) -> None:
    assert not _names_the_change(slug, mentioned), (
        f"a title mentioning {mentioned!r} in its body is still being read as naming "
        "that change, so the approval is closed and disappears from the only report "
        "that would have shown it"
    )


# -------------------------------------------------------------- the controls


@pytest.mark.parametrize(
    "slug, change",
    [
        # offset 0 — the dominant form
        ("check-sort-otaman-check-and-the-console-each-order", "check-sort"),
        # offset 1 — `SCR: ...`
        ("scr-unattended-agent-launch-init-provisions-the-two-dialogs", "unattended-agent-launch"),
        # offset 2 — `JTBD-57 — ...`
        ("jtbd-57-spec-proposal-constitutional-gate-hook-a", "spec-proposal-constitutional-gate"),
        # offset 3 — `Spec amendment request: ...`
        ("spec-amendment-request-ce-org-agent-bootstrap-task-4-1", "ce-org-agent-bootstrap"),
        # exact
        ("harness-credential-cascade", "harness-credential-cascade"),
    ],
)
def test_a_real_title_prefix_still_names_its_change(slug, change) -> None:
    """Without this, "require an exact match" would pass the defect tests above
    and silently reopen 13 approvals that are correctly closed."""
    assert _names_the_change(slug, change), (
        f"a legitimate title prefix no longer matches: {slug!r} should name {change!r}"
    )


def test_a_truncated_title_still_names_its_change() -> None:
    """`slug in existing` is kept deliberately: a title cut short by a subject
    limit is an ABBREVIATION of its change name, not a mention of a different
    one, and the containment runs the other way."""
    assert _names_the_change("harness-credential", "harness-credential-cascade")


def test_the_bound_matches_the_measurement() -> None:
    """The constant is a measurement, not a preference — offsets 0-3 occur in the
    corpus and 4-8 do not. If someone widens it, the deep matches come back."""
    assert _MAX_TITLE_PREFIX_SEGMENTS == 3, (
        "the prefix bound changed. Offsets 0-3 are real title prefixes and 9+ are "
        "body mentions, with nothing between; widening past 3 starts re-admitting "
        "mentions and narrowing below 3 drops `Spec amendment request: <change>`."
    )
    deep = (
        "blind-check-decay-a-guard-verified-at-admission-can-stop-covering-its-target-"
        "later-and-nothing-notices-extend-no-silent-success-to-make-verification-a-"
        "standing-property"
    )
    assert not _names_the_change(deep, "no-silent-success")


@pytest.mark.parametrize("slug, change", [("", "x"), ("x", ""), ("", "")])
def test_empty_inputs_name_nothing(slug, change) -> None:
    """A blank slug must not match everything — `"" in anything` is True, which is
    how a permissive containment test silently closes every approval."""
    assert not _names_the_change(slug, change)
