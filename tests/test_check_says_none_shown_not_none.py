"""`otaman check` said "No pending messages." while its own Summary said N pending.

`total['pending']` counts EVERY pending message. The rendered list is narrowed to
PRIMARY recipients and then filtered by `--hide-broadcast-older-than`. When the
narrowing emptied it, the verb printed "No pending messages." three lines above a
Summary reading `N pending` — two numbers for one population.

Reproduced 2026-12-27 before the fix: one pending item, an old broadcast, hidden
by `--hide-broadcast-older-than 1`:

    No pending messages.
    Summary: 1 pending | 0 read | 0 resolved

"None" and "none shown" are different claims. Same rule as the NOT-CHECKED verdict
one layer up — a surface that withheld something must not report nothing.

THE ORACLE IS THE PAIR, not the phrase. Each test reads the rendered output and
asserts the claim and the Summary AGREE; asserting only that some new sentence
appears would pass over a version that prints the sentence and still contradicts
itself.
"""

from __future__ import annotations

import io
import re
from contextlib import redirect_stderr, redirect_stdout

import pytest

OLD_BROADCAST = "20260101T000001-core-agent-to-all-ancient-broadcast"
DIRECTED = "20260601T000002-core-agent-to-cli-agent-a-real-one"


def _msg(root, stem: str, to: str, ts: str) -> None:
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: core-agent\nto: {to}\ntype: info\n"
        f"timestamp: {ts}\nstatus: pending\n---\n\n## Subject: subj {stem[:8]}\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: chk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    import otaman_cli.commands.check as check_mod
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(check_mod, "find_project_root", lambda *a, **k: root)
    return root


def _check(argv=None) -> str:
    from otaman_cli.commands.check import cmd_check

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        cmd_check(argv or [])
    return buf.getvalue()


def _summary_pending(out: str) -> int:
    m = re.search(r"Summary:\s*(\d+) pending", out)
    assert m, f"no Summary line in the output: {out[-300:]}"
    return int(m.group(1))


def test_the_fixture_can_produce_the_contradiction(program) -> None:
    """Control. If the filter did not actually hide anything, every assertion
    below would be about a code path nobody reaches."""
    _msg(program, OLD_BROADCAST, "all", "2026-01-01T00:00:01+00:00")
    out = _check(["--hide-broadcast-older-than", "1"])
    assert _summary_pending(out) == 1, f"the fixture's message is not counted: {out[-300:]}"
    assert OLD_BROADCAST not in out, "the broadcast was not hidden, so nothing was withheld"


def test_it_does_not_claim_NONE_while_counting_SOME(program) -> None:
    """The defect itself, stated as the pair."""
    _msg(program, OLD_BROADCAST, "all", "2026-01-01T00:00:01+00:00")
    out = _check(["--hide-broadcast-older-than", "1"])

    counted = _summary_pending(out)
    claims_none = bool(re.search(r"No pending messages\.", out))
    assert not (claims_none and counted), (
        f'the verb printed "No pending messages." while its Summary counted '
        f"{counted} pending — two numbers for one population:\n{out}"
    )


def test_it_says_what_it_withheld_and_how_to_see_it(program) -> None:
    """Honesty is not enough on its own — a reader who cannot recover the hidden
    rows is no better off than one who was told nothing."""
    _msg(program, OLD_BROADCAST, "all", "2026-01-01T00:00:01+00:00")
    out = _check(["--hide-broadcast-older-than", "1"])

    assert "1 old broadcast" in out, f"the count of withheld messages is not stated: {out}"
    assert "--hide-broadcast-older-than" in out, (
        f"the output does not name the flag that hid them: {out}"
    )


def test_a_genuinely_empty_mailbox_still_says_so(program) -> None:
    """THE CONTROL THAT MATTERS. With nothing pending at all, the plain sentence
    must survive — a fix that always reports withholding would be as wrong as one
    that never does, and would make an empty mailbox look like a filtered one."""
    out = _check()
    assert _summary_pending(out) == 0
    assert "No pending messages." in out, f"an empty mailbox no longer says so: {out}"
    assert "hidden by" not in out, f"an empty mailbox claims something was withheld: {out}"


def test_no_withholding_notice_when_nothing_was_filtered(program) -> None:
    """A directed pending message with the flag set hides nothing, so the notice
    must not appear even though the flag was passed."""
    _msg(program, DIRECTED, "cli-agent", "2026-06-01T00:00:02+00:00")
    out = _check(["--hide-broadcast-older-than", "1"])
    assert DIRECTED in out, "the directed message was not rendered at all"
    assert "No pending messages" not in out
    assert "hidden by" not in out, f"claimed a withholding that did not happen: {out}"


def test_the_flag_hiding_only_SOME_leaves_the_rest_rendered(program) -> None:
    """Mixed case: the list is non-empty, so the else-branch is not reached and the
    rendered rows carry the truth themselves."""
    _msg(program, OLD_BROADCAST, "all", "2026-01-01T00:00:01+00:00")
    _msg(program, DIRECTED, "cli-agent", "2026-06-01T00:00:02+00:00")
    out = _check(["--hide-broadcast-older-than", "1"])
    assert DIRECTED in out and OLD_BROADCAST not in out
    assert _summary_pending(out) == 2, "both are still counted, which is correct"
