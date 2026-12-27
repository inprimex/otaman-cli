"""The refusal stops the bus record. It cannot stop the command — say so.

`subject_refusal` fires on a subject carrying another command's output. By the
time it fires, bash has ALREADY evaluated the substitution and run that command:
the expansion happens in the shell, before `otaman` is executed at all. The
refusal is therefore able to protect exactly one thing — the bus record — and
nothing about the shell.

The old remedy ended on `Nothing was sent.`, which is true of the message and
reads as "no harm done". In this program's history the harm was in the shell
every time: a stray `otaman scan` that left an otaman folder inside otaman-cli
(cli-agent, 2026-12-23), plus a stray `git pull` and a stray `otaman init`. An
operator who reads "nothing was sent" retries; one who reads "the command already
ran" checks first.

core owns WHY a subject is refused (`validate_message.subject_refusal`); cli owns
what to type instead. core-agent shipped the fourth refusal class — the indented
`[!]` splice — in core #179 and left this half here explicitly
(20261227T003016). So the property below is asserted over EVERY class core can
produce, not over one example: a new reason added upstream must inherit the
warning, and parametrising on one subject would not notice if it did not.
"""

from __future__ import annotations

import pytest
from otaman_core.validate_message import SUBJECT_MAX_LEN, subject_refusal

#: One subject per refusal class in core's `subject_refusal`, newest first.
#: The indented `[!]` is core #179; the two-space indent is the discriminator
#: (`ui.py:82` prints `"  [!] ..."`), not the marker, so prose quoting `[!]`
#: inline is deliberately absent here — it is not refused and must not be.
BY_CLASS = {
    "indented-cli-error": "step 2/2 blocked on two premises:   [!] Unknown runner subcommand",
    "usage-banner": 'Usage: otaman complete <change-name> [--tasks "1.1"]',
    "newline": "Two change-name required\nUsage: otaman complete --help",
    "over-long": "x" * (SUBJECT_MAX_LEN + 1),
}

ALREADY_RAN = "ALREADY RAN"


def _send(tmp_path, monkeypatch, subject: str, capsys) -> tuple[int, str, list]:
    from otaman_cli.commands import bus_messaging as mod

    active = tmp_path / ".agents" / "bus" / "active"
    active.mkdir(parents=True, exist_ok=True)
    (tmp_path / "platform.yaml").write_text("project: p\nrepos: []\n", encoding="utf-8")
    monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: tmp_path, raising=False)
    rc = mod.cmd_send(["spec-agent", "--subject", subject, "--body", "anything"])
    return rc, capsys.readouterr().out, list(active.glob("*.md"))


def test_the_fixture_reaches_the_refusal_branch(tmp_path, monkeypatch, capsys) -> None:
    """Control #1. Every assertion below reads stdout, so a fixture that failed
    earlier — on identity, on the project root — would print no warning and look
    exactly like a regression."""
    rc, out, _ = _send(tmp_path, monkeypatch, BY_CLASS["newline"], capsys)
    assert rc == 2, f"the send did not refuse at all: rc={rc}\n{out}"
    assert "Refusing to send" in out, f"this is not the refusal branch's output:\n{out}"


def test_an_accepted_subject_does_NOT_carry_the_warning(tmp_path, monkeypatch, capsys) -> None:
    """Control #2, and the one that makes the rest mean something.

    If the warning were printed unconditionally, every assertion below would pass
    while telling an operator with a perfectly good subject that a command ran.
    The warning must be bound to the refusal, so an ordinary subject — one that
    merely NAMES a command in correctly single-quoted backticks — must reach
    neither.
    """
    ordinary = "see `otaman check` for the list"
    assert subject_refusal(ordinary) is None, "the fixture subject is itself refused"
    _, out, _ = _send(tmp_path, monkeypatch, ordinary, capsys)
    assert "Refusing to send" not in out, f"an ordinary subject was refused:\n{out}"
    assert ALREADY_RAN not in out, (
        "the already-ran warning is printed on a send that was NOT refused — it is "
        f"unconditional, so it says nothing about the refusal path:\n{out}"
    )


@pytest.mark.parametrize("klass", sorted(BY_CLASS))
def test_every_refusal_class_says_the_command_already_ran(
    klass, tmp_path, monkeypatch, capsys
) -> None:
    """The defect: the remedy named only the message, never the shell."""
    subject = BY_CLASS[klass]
    assert subject_refusal(subject) is not None, (
        f"core no longer refuses the {klass!r} class, so this row is testing nothing — "
        "either the rule narrowed upstream or this subject drifted out of it"
    )
    rc, out, written = _send(tmp_path, monkeypatch, subject, capsys)
    assert rc == 2, f"{klass}: not refused (rc={rc})\n{out}"
    assert ALREADY_RAN in out, (
        f"{klass}: the refusal does not tell the operator the substituted command "
        "already ran. bash expands it before otaman is executed, so a retry without "
        f"checking is the actual risk here, not the blocked message:\n{out}"
    )
    assert not written, (
        f"{klass}: the refusal claims nothing was sent and a message was written — "
        "the honest half has to be true, not only present"
    )


@pytest.mark.parametrize("klass", sorted(BY_CLASS))
def test_every_refusal_class_still_says_what_to_type(klass, tmp_path, monkeypatch, capsys) -> None:
    """Honesty must not cost the fix. A refusal that explains the cause and omits
    the remedy is the shape operators route around."""
    _, out, _ = _send(tmp_path, monkeypatch, BY_CLASS[klass], capsys)
    assert "SINGLE quotes" in out, f"{klass}: the refusal no longer says how to fix it:\n{out}"
