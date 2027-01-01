"""Critic sessions and their cost, where a proposal is shown.

spec-proposal-constitutional-gate 1.12. Core records one line per session in
``.agents/usage/critic-cost.jsonl``, when the place is taken, and completes it when
the session ends. A line with no outcome means nobody knows whether the session
ran, so it is shown as unfinished and never left out.

The record is core's; this only reads it. An installed otaman-core without these
readers cannot have written a line either, so there is then nothing to show.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

UNFINISHED = "unfinished"


def read(root: Path) -> tuple[list[Any], str]:
    """``(sessions, "")``, or ``([], why the record cannot be read)``."""
    try:
        from otaman_core.critic_session import CriticRecordError, read_critic_costs
    except ImportError:
        return [], ""
    try:
        return read_critic_costs(root), ""
    except (CriticRecordError, OSError) as exc:
        return [], str(exc)


def of_proposal(sessions: list[Any], root: Path, stem: str) -> list[Any]:
    """The sessions of the proposal *stem* belongs to, revisions included."""
    try:
        from otaman_core.proposal_chain import RevisionError, request_chain
    except ImportError:
        return [one for one in sessions if one.change == stem]
    try:
        chain = request_chain(root, stem)
    except RevisionError:
        chain = [stem]
    return [one for one in sessions if one.change in chain]


def as_dict(session: Any) -> dict:
    return {
        "critic": session.critic,
        "pass": session.pass_index,
        "outcome": session.outcome or UNFINISHED,
        "usd": session.usd,
        "at": session.at,
    }


def _usd(value: Any) -> str:
    return f"${value:.4f}" if isinstance(value, int | float) else "cost unknown"


def lines(sessions: list[Any]) -> list[str]:
    """One heading and one line per session; nothing when there was none."""
    if not sessions:
        return []
    open_ones = sum(1 for one in sessions if one.outcome is None)
    heading = f"critic sessions: {len(sessions)}"
    if open_ones:
        heading += f", {open_ones} {UNFINISHED}"
    out = [heading]
    for one in sessions:
        outcome = one.outcome or f"{UNFINISHED} (nobody knows whether it ran)"
        out.append(f"  {one.critic}, pass {one.pass_index}: {outcome}, {_usd(one.usd)}, {one.at}")
    return out
