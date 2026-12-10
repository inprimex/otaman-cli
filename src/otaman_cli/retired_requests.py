"""Which human-decision rows are retired, and by which of the two things.

dispatch-idempotency-and-terminal-clear 3.1. A tracking message leaves the
human's queue for exactly two reasons, and they are not the same reason:

- a HUMAN decided it (``<stem>.human.ack``), or
- the lifecycle retired it by derivation (``<stem>.system.resolved``) because
  its change reached a terminal or satisfied stage.

Design D5 keeps those in separate files on purpose: a derivation must never be
recordable as a human's decision, and `otaman_core.tracker_resolution` refuses
to write the one under the other. This module is the single cli-side home for
READING them, because before it five surfaces each hardcoded
``f"{stem}.human.ack"`` — the approve command, two console queues, the console
inbox and a doctor predicate — so a second retirement reason had to be added in
five places or appear in some surfaces and not others.

The suffixes themselves come from core (seam 4.1); nothing here restates them,
which `test_retired_requests.py` asserts by grepping this module's source.
"""

from __future__ import annotations

from pathlib import Path

#: What retired a row. ``"human"`` outranks ``"system"`` when both records exist
#: — a real decision is not a tidy-up, and the queue must never report it as one.
HUMAN = "human"
SYSTEM = "system"


def retired_stems(acks_dir: Path) -> dict[str, str]:
    """Map every retired message stem to :data:`HUMAN` or :data:`SYSTEM`.

    One glob per suffix for the whole listing rather than a stat per row: the
    console queues call this on the screen Roman opens most, and the filters
    this replaces were already written as a single glob for that reason.

    An unreadable acks dir yields ``{}`` — the same degradation the previous
    per-surface ``except OSError: acked = set()`` chose, i.e. show the rows
    rather than hide a live decision behind an IO error.
    """
    from otaman_core.tracker_resolution import HUMAN_ACK_SUFFIX, SYSTEM_RESOLUTION_SUFFIX

    out: dict[str, str] = {}
    try:
        if not acks_dir.is_dir():
            return out
        # System first, human second: the human write then overwrites it, which
        # is the precedence core's `retired_by` states.
        for suffix, who in ((SYSTEM_RESOLUTION_SUFFIX, SYSTEM), (HUMAN_ACK_SUFFIX, HUMAN)):
            for p in acks_dir.glob(f"*{suffix}"):
                out[p.name[: -len(suffix)]] = who
    except OSError:
        return out
    return out


def retirement_of(acks_dir: Path, stem: str) -> str | None:
    """Which of the two retired *stem*, or None if it is still live.

    Delegates to core so a single stem and a whole listing cannot disagree about
    precedence.
    """
    from otaman_core.tracker_resolution import retired_by

    try:
        return retired_by(acks_dir, stem)
    except OSError:
        return None


def retirement_detail(acks_dir: Path, stem: str) -> dict[str, str] | None:
    """The verdict and WHERE it was recorded, for a row that is already decided.

    Task 3.3: an operator who passes an already-decided stem must be told what
    was decided and where to read it, never "no pending request matching" — that
    answer sent Roman looking for a row he had himself approved minutes earlier
    (reproduced 2026-12-09, the change's 5.6 gate).

    Returns ``{"retired_by", "verdict", "recorded_at"}``, plus ``"evidence"``
    for a system resolution, which carries it. ``verdict`` is best-effort: an
    unreadable or empty record still reports the retirement and the path,
    because "decided, and here is the file" beats "not found".
    """
    from otaman_core.tracker_resolution import (
        human_ack_path,
        parse_system_resolution,
        system_resolution_path,
    )

    who = retirement_of(acks_dir, stem)
    if who is None:
        return None

    if who == HUMAN:
        path = human_ack_path(acks_dir, stem)
        try:
            verdict = path.read_text(encoding="utf-8").strip()
        except OSError:
            verdict = ""
        return {
            "retired_by": HUMAN,
            "verdict": verdict or "decided",
            "recorded_at": str(path),
        }

    path = system_resolution_path(acks_dir, stem)
    try:
        fields = parse_system_resolution(path.read_text(encoding="utf-8"))
    except OSError:
        fields = {}
    detail = {
        "retired_by": SYSTEM,
        "verdict": fields.get("verdict") or "resolved",
        "recorded_at": str(path),
    }
    if fields.get("evidence"):
        detail["evidence"] = fields["evidence"]
    return detail


def describe(detail: dict[str, str]) -> str:
    """One line an operator can act on: what happened, and where to read it."""
    if detail["retired_by"] == HUMAN:
        lead = f"already decided by a human: {detail['verdict']}"
    else:
        lead = f"already resolved by lifecycle derivation: {detail['verdict']}"
        if detail.get("evidence"):
            lead += f" ({detail['evidence']})"
    return f"{lead} — recorded at {detail['recorded_at']}"
