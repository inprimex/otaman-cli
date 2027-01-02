"""How this repo asks core about a change's outcome (outcome-id-key-and-enforcement 3.1).

Core owns both the reading of ``outcome-id``/``outcome`` and the decision whether
the link is checked. An installed core may predate that work; these keep the
commands running on it.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

#: Prefixes core gives the notices it derives from violations, printed as such already.
_FROM_VIOLATIONS = ("self-waive: ", "proceeding despite: ")

#: The stand-in's copy of core's id shape.
_ID_RE = re.compile(r"[A-Za-z]+-\d+(?:-[A-Za-z0-9-]+)?")


def outcome_id(change: Mapping[str, Any]) -> str | None:
    """The outcome id of a change's ``.openspec.yaml`` mapping."""
    try:
        from otaman_core.outcome_link import outcome_ref
    except ImportError:
        written = str(change.get("outcome-id") or "").strip()
        if written:
            return written
        older = change.get("outcome")
        older = older.strip() if isinstance(older, str) else ""
        return older if _ID_RE.fullmatch(older) else None
    return outcome_ref(change).outcome_id


def program_kwargs(gate: Callable[..., Any], root: Path) -> dict[str, Path]:
    """``{"program_root": root}``, so core decides from the program whether to check.

    Empty for a gate that does not take it.
    """
    return {"program_root": root} if "program_root" in inspect.signature(gate).parameters else {}


def reports(notices: Any) -> list[str]:
    """What a gate reports beside its violations, such as an outcome not yet ready."""
    return [n for n in notices if not str(n).startswith(_FROM_VIOLATIONS)]


__all__ = ["outcome_id", "program_kwargs", "reports"]
