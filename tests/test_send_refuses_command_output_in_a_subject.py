"""`otaman send` refuses a subject that carries a command's output.

FOURTH occurrence in two days of a backticked command inside a double-quoted
`--subject` being executed by bash and its stdout substituted into the stem.
Filed by spec-agent (20261225T142906) rather than adding a fifth note to
themselves, and they are right about why:

  cli-agent, 12-23  — a real `otaman scan` ran and left a stray otaman folder
                      inside otaman-cli
  spec-agent, 12-23 — two false task-complete messages on the bus
  spec-agent, today — twice, the second INSIDE a message about this very
                      mistake, whose stem reads "...change-name-required-usage-
                      otaman-co" because `otaman complete` printed its usage
                      into the subject

"An instruction nobody applies is not a control." The stem is already sanitised
for filesystem safety; this is the same sanitiser asking one more question.

CALIBRATED AGAINST THE LIVE CORPUS, not guessed: 10,776 subjects on this
program's bus, longest 291 chars (p99 190, median 78), and the guard refuses
**zero** of them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_core.validate_message import SUBJECT_MAX_LEN as _MAX_SUBJECT_LEN

from otaman_cli.commands.bus_messaging import _subject_refusal

#: spec-agent's ACTUAL garbled subject, from the message that reported the bug.
REAL_GARBLED = """Two change-name required
Usage: otaman complete <change-name> [--tasks "1.1, 1.2"] [--all]
       otaman complete --help"""


# ----------------------------------------------------------------- refusals


def test_the_real_garbled_subject_is_refused() -> None:
    """The exact shape that shipped four times."""
    reason = _subject_refusal(REAL_GARBLED)
    assert reason is not None
    assert "newline" in reason, reason


@pytest.mark.parametrize(
    "subject",
    ["two lines\nsecond line", "carriage\rreturn", "trailing newline\n"],
)
def test_any_newline_is_refused(subject: str) -> None:
    """The signal with no false positives: output is multi-line, a subject is not."""
    assert _subject_refusal(subject) is not None


def test_a_single_line_usage_banner_is_refused() -> None:
    """The newline check alone would miss a one-line banner."""
    reason = _subject_refusal('Usage: otaman complete <change-name> [--tasks "1.1"]')
    assert reason is not None
    assert "usage banner" in reason, reason


def test_an_over_long_subject_is_refused() -> None:
    reason = _subject_refusal("x" * (_MAX_SUBJECT_LEN + 1))
    assert reason is not None
    assert str(_MAX_SUBJECT_LEN) in reason, "the refusal does not name the limit it applied"


# ------------------------------------------------------------- NOT refusals


def test_the_longest_real_subject_on_the_bus_is_allowed() -> None:
    """291 chars, measured. The limit must sit above what people actually send."""
    assert _subject_refusal("L" * 291) is None
    assert _MAX_SUBJECT_LEN > 291, (
        "the limit is at or below the longest real subject, so it would refuse legitimate messages"
    )


def test_a_subject_that_MENTIONS_a_command_in_backticks_is_allowed() -> None:
    """The output is the problem, not naming a command.

    Correctly single-quoted, the backticks survive as text and the subject is
    ordinary prose. Refusing this would make the guard the thing people route
    around, which is how the instruction failed in the first place.
    """
    assert _subject_refusal("see `otaman check` for the list") is None
    assert _subject_refusal("`otaman cleanup` is safe on v0.5.24 — measured") is None


@pytest.mark.parametrize(
    "subject",
    [
        "cleanup HALT LIFTED for v0.5.24 — measured",
        "RESEND with body: 33 already-approved proposals",
        "Ruling: caller-template.yml is correct, core+cli callers are the stale side",
        "pcod 2.4 does not close as written: paths 3->2 but SPELLINGS 3->3",
    ],
)
def test_real_subjects_from_this_bus_are_allowed(subject: str) -> None:
    assert _subject_refusal(subject) is None


def test_the_word_usage_alone_is_not_a_banner() -> None:
    """`usage:` appears in ordinary prose; the banner shape is `Usage: otaman`."""
    assert _subject_refusal("Disk usage: the archive grew 40% this week") is None
    assert _subject_refusal("Token usage is up — worth a look") is None


# ------------------------------------------------------------------- wiring


def test_send_refuses_before_writing_anything(tmp_path, monkeypatch, capsys) -> None:
    """The guard must sit in the send path, not only in a helper.

    `cmd_send` must return non-zero and leave the bus untouched — the message
    whose stem carries another command's output is unciteable for ever after,
    even though the real damage (the command that ran) already happened in the
    shell.
    """
    from otaman_cli.commands import bus_messaging as mod

    active = tmp_path / ".agents" / "bus" / "active"
    active.mkdir(parents=True)
    (tmp_path / "platform.yaml").write_text("project: p\nrepos: []\n", encoding="utf-8")
    monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: tmp_path, raising=False)

    rc = mod.cmd_send(["spec-agent", "--subject", REAL_GARBLED, "--body", "anything"])

    assert rc == 2, "send accepted a subject carrying command output"
    assert not list(active.glob("*.md")), "a refused send still wrote a message"
    out = capsys.readouterr().out
    assert "Nothing was sent" in out, out
    assert "SINGLE quotes" in out, "the refusal does not say how to fix it:\n" + out


# ------------------------------------------------------- the single home


def test_cli_CONSUMES_cores_rule_rather_than_carrying_its_own() -> None:
    """The rule moved to core (a43e3d0) and cli's copy was deleted, not kept beside it.

    Identity, not behaviour: two verbatim copies of this rule pass every
    behavioural test above while being free to drift apart on the next edit — which
    is how there came to be three implementations of it in the first place (cli
    #349, plugin #155, core). If someone re-forks a local copy, this fails even
    though the fork would still refuse the same subjects today.
    """
    from otaman_core.validate_message import subject_refusal as core_rule

    assert _subject_refusal is core_rule, (
        "otaman-cli is no longer consuming core's subject_refusal — a local "
        "reimplementation has come back"
    )


def test_the_threshold_is_cores_too() -> None:
    """A consumer that imports the function but hardcodes the number has kept half
    the duplicate."""
    import otaman_cli.commands.bus_messaging as bm

    src = Path(bm.__file__).read_text(encoding="utf-8")
    assert "= 400" not in src, (
        "a subject threshold is hardcoded in bus_messaging.py again; it belongs to "
        "core's SUBJECT_MAX_LEN"
    )
