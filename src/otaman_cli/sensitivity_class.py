"""A proposal's sensitivity class (proposal-sensitivity-class 1.2).

otaman-core owns the field and every rule about it; this asks core. An installed
core may predate ``otaman_core.sensitivity``, and then nothing is guessed: a class
cannot be filed, and one already written on a request reads unknown.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_WRITTEN = re.compile(r"\A---\n(?:(?!---\n).*\n)*?sensitivity:")
_TOO_OLD = "this otaman-core cannot handle a sensitivity class; update it"


def _core() -> Any | None:
    try:
        from otaman_core import sensitivity
    except ImportError:
        return None
    return sensitivity


def _carries_one(root: Path, stem: str) -> bool:
    """Whether the request's front matter has the field, for a core that cannot read it."""
    for folder in ("active", "archive"):
        path = root / ".agents" / "bus" / folder / f"{stem}.md"
        try:
            return bool(_WRITTEN.match(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError):
            continue
    return False


def to_file(
    root: Path, requested: str, *, sender: str, revises: str, drop: bool
) -> tuple[str | None, str | None, str]:
    """``(value to write, class inherited from *revises*, refusal)``.

    Empty *requested* and *revises* mean none was given. With a refusal, file nothing.
    """
    core = _core()
    if core is None:
        if requested or drop or (revises and _carries_one(root, revises)):
            return None, None, _TOO_OLD
        return None, None, ""
    try:
        value = core.sensitivity_to_file(
            root, requested or None, sender=sender, revises=revises or None, drop=drop
        )
        inherited = core.proposal_sensitivity(root, revises) if revises else None
    except ValueError as exc:
        return None, None, str(exc)
    return value, inherited, ""


def label(root: Path, stem: str) -> str:
    """What the approval row and `approve show` say; ``""`` when unrestricted."""
    core = _core()
    if core is None:
        return f"sensitivity unknown: {_TOO_OLD}" if _carries_one(root, stem) else ""
    try:
        value = core.proposal_sensitivity(root, stem)
    except ValueError as exc:
        return f"sensitivity unknown: {exc}"
    return f"sensitivity: {value}" if value else ""


__all__ = ["label", "to_file"]
