"""A message whose body was destroyed in transit must say so to its reader.

`otaman send --body -` on installed v0.5.24 writes a literal hyphen instead of
reading stdin and still prints `[+] Sent`. core-agent measured the corpus
(20261225T181902): 34 of 11,055 messages carry no body, 30 of them in one day.

The surface exists because of their framing — the subject survives, so these are
"not invisible, they are confidently wrong". Fixing the send path leaves all 34
on disk and readable for as long as the bus is.

CALIBRATED AGAINST THE LIVE CORPUS, not guessed. Re-measured here with the
shipped detector over 11,081 messages:

    literal-hyphen (fingerprint)  34
    empty body (ambiguous)         0
    false positives                0     (11,047 healthy messages, all silent)
    by day     20261225 30, 20261223 4
    by sender  spec-agent 16, cli-agent 14, fswatch-agent 2, bridge-agent 2

Those reproduce core-agent's counts exactly, and sharpen one point: they allowed
that the four older ones might be legitimately-empty bodies. None of the 34 is —
every one carries the hyphen fingerprint.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

from otaman_cli.bus_body_loss import body_after_subject, body_loss

FM = """---
id: 20261225T180802-cli-agent-to-all-mitigation
from: cli-agent
to: all
type: contract-change
---
"""

#: The real shape, from my own lost mitigation broadcast.
REAL_LOST = FM + "\n## Subject: do NOT run `otaman human remove --help`\n\n-\n"
HEALTHY = FM + "\n## Subject: a subject\n\n## What\n\nSeveral paragraphs here.\n"


# --------------------------------------------------------------- the two tiers


def test_the_literal_hyphen_is_reported_as_LOST_not_merely_absent() -> None:
    """The fingerprint tier. Nobody types a lone hyphen as their message."""
    loss = body_loss(REAL_LOST)
    assert loss is not None
    verdict, why = loss
    assert "LOST IN TRANSIT" in verdict
    assert "not omitted" in verdict, "the reader must be told this was destruction"
    assert "--body -" in why and "v0.5.24" in why, "the notice must name the cause"
    assert "resend" in why, "a notice with no remedy leaves the reader stuck"


def test_an_empty_body_is_reported_WITHOUT_claiming_the_cause() -> None:
    """The ambiguous tier. core-agent matched on the artifact, not the command
    line, so a deliberately empty body is in the corpus too — overclaiming here
    would be the same error in the other direction."""
    loss = body_loss(FM + "\n## Subject: a subject\n\n")
    assert loss is not None
    verdict, why = loss
    assert verdict == "THIS MESSAGE HAS NO BODY"
    assert "can also be deliberate" in why
    assert "not proof" in why
    assert "LOST IN TRANSIT" not in verdict, "an empty body is not evidence of the bug"


def test_the_two_tiers_say_DIFFERENT_things() -> None:
    """If both tiers rendered the same text the distinction would be decorative."""
    a = body_loss(REAL_LOST)
    b = body_loss(FM + "\n## Subject: s\n\n")
    assert a and b and a[0] != b[0] and a[1] != b[1]


# ------------------------------------------------------- no false positives


def test_a_healthy_message_is_SILENT() -> None:
    """The notice only means something while the common case stays quiet."""
    assert body_loss(HEALTHY) is None


def test_a_body_that_merely_CONTAINS_a_hyphen_line_is_not_flagged() -> None:
    """A bulleted list starts its lines with hyphens; only a body that IS one
    hyphen is the fingerprint."""
    assert body_loss(FM + "\n## Subject: s\n\n- one\n- two\n") is None
    assert body_loss(FM + "\n## Subject: s\n\nsee the table\n\n---\n\nmore\n") is None


def test_frontmatter_and_the_subject_are_both_stripped_before_judging() -> None:
    """Both survive the defect. Judging against the raw file would call every lost
    message healthy, which is the whole failure this guard exists to prevent."""
    assert body_after_subject(REAL_LOST) == "-"
    assert "id:" not in body_after_subject(HEALTHY)
    assert "## Subject:" not in body_after_subject(HEALTHY)
    # a file that is frontmatter + subject and NOTHING else
    assert body_loss(FM + "\n## Subject: only a subject\n") is not None


def test_a_message_with_no_frontmatter_still_parses() -> None:
    """Not every reachable file is well-formed; the detector must not crash the
    reader it was added to help."""
    assert body_loss("## Subject: s\n\nreal body\n") is None
    assert body_loss("## Subject: s\n\n-\n") is not None
    assert body_loss("") is not None


# ------------------------------------------------- wired into `otaman read`


@pytest.fixture
def program(tmp_path, monkeypatch):
    """A bus holding one lost message and one healthy one."""
    root = tmp_path / "meta"
    active = root / ".agents" / "bus" / "active"
    (active / "acks").mkdir(parents=True)
    (root / "platform.yaml").write_text("project: t\nversion: '1.0'\nrepos: []\n", encoding="utf-8")
    (active / "20261225T180802-cli-agent-to-all-lost.md").write_text(REAL_LOST, encoding="utf-8")
    (active / "20261225T182621-cli-agent-to-all-fine.md").write_text(HEALTHY, encoding="utf-8")
    from otaman_cli.commands import bus_messaging as mod

    monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: root, raising=False)
    return root


def _read(stem: str) -> tuple[int, str]:
    from otaman_cli.commands.bus_messaging import cmd_read

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = cmd_read([stem])
    return rc, buf.getvalue()


def test_otaman_read_PRINTS_the_notice_before_the_content(program) -> None:
    """The module deciding correctly proves nothing about the verb a human runs.

    Ordering matters as much as presence: by the time a reader has scrolled past a
    hyphen they have already formed an impression, which is why STOP-AT is
    surfaced the same way.
    """
    rc, out = _read("20261225T180802-cli-agent-to-all-lost")
    assert rc == 0, out
    assert "LOST IN TRANSIT" in out, f"`otaman read` did not warn:\n{out[:300]}"
    assert out.index("LOST IN TRANSIT") < out.index("## Subject:"), (
        "the notice came after the content it is warning about"
    )


def test_otaman_read_stays_silent_on_a_healthy_message(program) -> None:
    rc, out = _read("20261225T182621-cli-agent-to-all-fine")
    assert rc == 0
    assert "LOST" not in out and "NO BODY" not in out, out[:300]


# ------------------------------- the one category the fingerprint cannot see

#: bridge-agent's real probe shape (20261223T142135), handed to me as an
#: off-by-one rather than left for someone else to find and use to discount the
#: number (20261225T194617).
SELF_PROBE = (
    "---\nid: 20261223T142135-bridge-agent-to-bridge-agent-self-probe-stdin-body\n"
    "from: bridge-agent\nto: bridge-agent\ntype: info\n---\n"
    "\n## Subject: self-probe: stdin body\n\n-\n"
)


def test_a_self_addressed_PROBE_is_not_called_a_loss() -> None:
    """An intentional reproduction looks exactly like an accidental loss.

    The strong notice asserts "it was not omitted" — an intent this module cannot
    see. Of the 34 fingerprints on the live bus, 33 are losses and this one is a
    deliberate measurement: the literal `-` IS the result bridge-agent wanted.
    Asserting loss there is the overclaiming I asked core-agent not to do.
    """
    loss = body_loss(SELF_PROBE)
    assert loss is not None, "a hyphen body must still be surfaced, deliberate or not"
    verdict, why = loss
    assert "DELIBERATE" in verdict
    assert "LOST IN TRANSIT" not in verdict, "a probe is not a casualty"
    assert "Nothing was necessarily lost" in why
    assert "did not send this to" in why, "the reader must be told how to tell"


def test_a_probe_from_SOMEONE_ELSE_is_still_a_loss() -> None:
    """Self-addressed is the discriminator. The same subject from another sender
    is an ordinary casualty, and must not inherit the softer notice."""
    other = SELF_PROBE.replace("to: bridge-agent", "to: cli-agent")
    verdict, _ = body_loss(other)
    assert "LOST IN TRANSIT" in verdict, verdict


def test_a_self_addressed_message_WITHOUT_probe_in_the_subject_is_a_loss() -> None:
    """Both halves are required — agents do send themselves real notes."""
    note = SELF_PROBE.replace("## Subject: self-probe: stdin body", "## Subject: a real note")
    verdict, _ = body_loss(note)
    assert "LOST IN TRANSIT" in verdict, verdict
