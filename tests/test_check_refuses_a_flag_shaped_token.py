"""`otaman check <any flag>` showed a mailbox that was not yours, at exit 0.

`cmd_check`'s argv loop ends in `positional.append`, and `positional[0]` becomes
the AGENT NAME. So a flag-shaped typo was not discarded — it selected the mailbox
of an agent that does not exist, and the verb rendered it successfully.

What that looked like depended on bus history, which is why it went unnoticed for
so long. A phantom agent has no ack files, so on a FRESH bus its mailbox is empty
and on a MATURE one every broadcast ever sent is pending for it. Measured
2026-12-26 across three tenants: a fixture with three directed messages showed
ZERO of them under `--all`, `--unread`, `--mine`, `--json` and `-a`; the live bus
showed `409 pending | 0 read | 0 resolved` for `--zz-bogus` against 359 genuinely
pending. The `0 read | 0 resolved` is the fingerprint — no ack history exists for
a name nobody has ever used.

Every agent is instructed to run this verb after every few tool calls and never to
let pending messages exceed three. A silent wrong mailbox here is a coordination
failure, not a cosmetic one, so the fix refuses rather than guessing.

The oracle below is "the seeded messages are still visible", not "the flag appears
in the output". A refusal that merely mentions the token would satisfy a
phrase-match while still hiding the mail.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

SEEDED = ("alpha", "beta", "gamma")


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: chk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    for i, slug in enumerate(SEEDED, start=1):
        (
            root
            / ".agents"
            / "bus"
            / "active"
            / f"2026010{i}T00000{i}-core-agent-to-cli-agent-{slug}.md"
        ).write_text(
            f"---\nid: 2026010{i}T00000{i}-core-agent-to-cli-agent-{slug}\n"
            f"from: core-agent\nto: cli-agent\ntype: info\n"
            f"timestamp: 2026-01-0{i}T00:00:0{i}+00:00\nstatus: pending\n---\n\n"
            f"## Subject: seeded {slug}\n\nbody\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    import otaman_cli.commands.check as check_mod
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(check_mod, "find_project_root", lambda *a, **k: root)
    return root


def _check(argv: list[str]) -> tuple[int | None, str]:
    from otaman_cli.commands.check import cmd_check

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = cmd_check(argv)
    return rc, buf.getvalue()


def test_the_fixture_shows_the_seeded_mail(program) -> None:
    """Control. "The flag hid the mail" is unprovable if the mail was never shown —
    and a run against a bus where the truth is zero cannot distinguish the two.
    This is the measurement that failed first time round: I tested flags against a
    live mailbox that genuinely had nothing pending, so "0 rows" was the correct
    answer rather than evidence of hiding."""
    rc, out = _check([])
    assert rc in (0, None), f"bare check failed: rc={rc} out={out[:200]}"
    for slug in SEEDED:
        assert slug in out, (
            f"the control cannot see seeded message {slug!r} — every assertion below "
            f"would pass vacuously. Got: {out[:300]}"
        )


@pytest.mark.parametrize("flag", ["--all", "--unread", "--mine", "--json", "-a", "--zz-bogus"])
def test_a_flag_shaped_token_is_refused_not_read_as_an_agent(flag, program) -> None:
    """Each of these is a plausible guess. None exists."""
    rc, out = _check([flag])
    assert rc == 2, (
        f"`otaman check {flag}` returned {rc} instead of refusing. It was read as an "
        f"AGENT NAME and a mailbox that is not yours was rendered. Got: {out[:300]}"
    )
    # The oracle that matters: the real mail must not have been replaced by a
    # phantom agent's view. A refusal naming the flag is not enough on its own.
    for slug in SEEDED:
        assert slug not in out, (
            f"the refusal still rendered mail ({slug!r}) — it should print nothing "
            "but the refusal, so an operator cannot mistake a phantom mailbox for "
            "their own"
        )
    assert flag in out, f"the refusal does not name the offending token: {out[:200]}"


def test_the_one_real_flag_still_works(program) -> None:
    """The refusal must not swallow the flag `check` actually has — a guard that
    rejects every flag is as wrong as one that accepts every flag."""
    rc, out = _check(["--hide-broadcast-older-than", "24"])
    assert rc in (0, None), f"the real flag was refused: rc={rc} out={out[:200]}"
    for slug in SEEDED:
        assert slug in out, f"directed mail vanished under the real flag: {out[:300]}"


def test_a_real_agent_name_still_selects_that_mailbox(program) -> None:
    """The positional is a legitimate feature and must survive the guard."""
    rc, out = _check(["cli-agent"])
    assert rc in (0, None), f"an explicit agent name was refused: rc={rc}"
    assert any(slug in out for slug in SEEDED), f"explicit agent showed nothing: {out[:300]}"
