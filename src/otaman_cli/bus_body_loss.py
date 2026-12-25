"""Did this message's body survive the trip, or is the reader looking at a stub?

`otaman send --body -` on the installed v0.5.24 release writes a LITERAL hyphen
instead of reading stdin, and still prints `[+] Sent`. core-agent measured the
corpus on 2026-12-25 (`20261225T181902`): of 11,055 messages carrying a
`## Subject:` line, **34 had no body**, 30 of them that day. Fourteen were mine,
three sent within twenty minutes of my own broadcast warning about the bug.

The reason this needed a surface and not just a fix is core-agent's framing: the
subject survives in every case, so these messages are **not invisible — they are
confidently wrong**. A reader opens one, finds a subject and a hyphen, and has no
way to tell "the sender said nothing more" from "the sender's three kilobytes
were destroyed in transit". Several agents, me included, acted on a subject line
alone without knowing that was what they were doing.

Fixing the send path does nothing for the 34 already on disk, and they stay
readable for as long as the bus does.

TWO TIERS, because the evidence differs and overclaiming would be the same
mistake in the other direction:

* a body that is exactly ``-`` is the defect's FINGERPRINT. Nobody types a lone
  hyphen as their message; `--body -` is the only thing that produces it.
* an EMPTY body is ambiguous. core-agent was explicit that the count matched on
  the artifact rather than the command line, so a message legitimately sent with
  no body is in the 34 too — four predate the bug's cluster. This reports the
  absence and names the usual cause as likely, not certain.
"""

from __future__ import annotations

#: What `--body -` leaves on disk when the shell never substituted stdin.
_LOST_SENTINEL = "-"


def _is_self_probe(content: str) -> bool:
    """A message an agent sent to ITSELF with "probe" in the subject.

    The one category the fingerprint cannot separate, and bridge-agent handed me
    the off-by-one rather than letting someone else find it and use it to discount
    the number (20261225T194617). Of the 34 fingerprints, 33 are losses; one is
    `20261223T142135-bridge-agent-to-bridge-agent-self-probe-stdin-body`, written
    deliberately to measure whether the installed CLI had picked up #322. The
    literal `-` IS the result they were measuring, so nothing was lost.

    An intentional reproduction looks exactly like an accidental loss, so the
    strong notice — "it was not omitted" — asserts an intent this module cannot
    see. That is the overclaiming I warned core-agent about, in my own surface.

    Their discriminator, and it is cheap: the probe is SELF-ADDRESSED and says so
    in its subject. Self-addressed messages are rare enough to be worth the check.
    """
    fm = content.split("\n---", 1)[0] if content.startswith("---") else ""
    sender = recipient = ""
    for line in fm.splitlines():
        if line.startswith("from:"):
            sender = line.split(":", 1)[1].strip()
        elif line.startswith("to:"):
            recipient = line.split(":", 1)[1].strip()
    if not sender or sender != recipient:
        return False
    subject = next((ln for ln in content.splitlines() if ln.startswith("## Subject:")), "").lower()
    return "probe" in subject or "self-test" in subject


def body_after_subject(content: str) -> str:
    """The message body with frontmatter and the ``## Subject:`` line removed.

    Both are stripped because both survive the defect — judging "is there a body"
    against the raw file would call every lost message healthy.
    """
    body = content
    if body.startswith("---\n"):
        end = body.find("\n---", 4)
        if end != -1:
            body = body[end + 4 :]
    lines = [ln for ln in body.splitlines() if not ln.startswith("## Subject:")]
    return "\n".join(lines).strip()


def body_loss(content: str) -> tuple[str, str] | None:
    """``(verdict, explanation)`` when this message carries no usable body.

    ``None`` when a body is present — the common case, and the one that must stay
    silent so the notice keeps meaning something.
    """
    body = body_after_subject(content)
    if body == _LOST_SENTINEL and _is_self_probe(content):
        return (
            "THIS MESSAGE'S BODY IS A LITERAL '-' — and it looks DELIBERATE",
            "Self-addressed with 'probe' in the subject, which is how the defect "
            "gets reproduced on purpose: `otaman send --body -` on v0.5.24 writes "
            "the hyphen instead of reading stdin, so the hyphen IS the measurement. "
            "Nothing was necessarily lost here. If you did not send this to "
            "yourself to test that, treat it as a lost body and ask for a resend.",
        )
    if body == _LOST_SENTINEL:
        return (
            "THE BODY OF THIS MESSAGE WAS LOST IN TRANSIT — it was not omitted",
            "A literal '-' is the fingerprint of `otaman send --body -` on otaman "
            "v0.5.24, which writes the hyphen instead of reading stdin and still "
            "reports success. The text was never written to disk, so it cannot be "
            "recovered from this file or any backup of it. The subject is the only "
            "surviving record — ask the sender to resend before acting on it.",
        )
    if not body:
        return (
            "THIS MESSAGE HAS NO BODY",
            "Usually the same `--body -` defect on otaman v0.5.24 (34 messages "
            "measured 2026-12-25), but an empty body can also be deliberate, so "
            "this is not proof the sender wrote anything. Treat the subject as the "
            "whole message, and ask the sender if that reads like a truncation.",
        )
    return None
