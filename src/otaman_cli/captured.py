"""Captured items — the parked-idea and suspended-task store (captured-items 1.1).

A captured item is PRE-ARTIFACT: a thought parked before it is an outcome, a
solution or a proposal, or a pointer back to a task someone stepped away from. It
deliberately has no approval semantics and never appears in the artifact tree
(design D5) — the tree is for things that have been decided about.

TWO EXISTING CONVENTIONS, BOTH FOLLOWED, so this is not a fourth store shape:

- per-item YAML under `.agents/<store>/`, with the `id` derived from the filename
  stem — `.agents/knowledge/`'s shape, and D2 specifies it outright
  ("id: ... # stem, from filename").
- a pydantic model with `extra="forbid"` — `registries/outcomes.py`,
  `personas.py` and `solutions.py` all do this, and forbidding extras is what
  makes a typo'd field a refusal rather than a silently ignored line.

The dispatch did not say which convention to follow and the `.agents/` trees
differ on exactly this, so the reasoning is recorded rather than left implicit.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

__all__ = [
    "CapturedItem",
    "CapturedKind",
    "CapturedStatus",
    "ItemRef",
    "TargetType",
    "captured_dir",
    "item_path",
    "list_items",
    "load_item",
    "new_stem",
    "write_item",
]

#: Store directory under the otaman folder. A sibling of knowledge/ and bus/,
#: not a child of either: a captured item is neither a durable fact nor a message.
STORE_DIRNAME = "captured"


class CapturedKind(str, Enum):
    SUSPEND_REF = "suspend-ref"
    IDEA = "idea"


class CapturedStatus(str, Enum):
    PARKED = "parked"
    RESUMED = "resumed"
    CONVERTED = "converted"
    DROPPED = "dropped"


class TargetType(str, Enum):
    OUTCOME = "outcome"
    SOLUTION = "solution"
    PROPOSAL = "proposal"
    SPEC = "spec"
    UNKNOWN = "unknown"


class ItemRef(BaseModel):
    """Where a suspended task actually lives. Required for `suspend-ref` (D2).

    The ref POINTS at the real task; it does not copy it. D4 is explicit that
    resume "does not reorder queues — the ref points at the real task, which never
    left the owner's queue", so these three fields are a citation, not a record.
    """

    model_config = ConfigDict(extra="forbid")

    agent: str
    change: str
    task: str


class CapturedItem(BaseModel):
    """One parked item.

    Kind-conditional requirements per D2, enforced here rather than at each
    reader: `ref` belongs to a suspend-ref and `target_type` to an idea, and a
    model that accepted either on either kind would let the console render a
    suspend-ref with no task to resume.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str
    kind: CapturedKind
    title: str
    created: str
    created_by: str
    status: CapturedStatus = CapturedStatus.PARKED
    note: str | None = None
    ref: ItemRef | None = None
    target_type: TargetType | None = None
    converted_to: str | None = None

    @model_validator(mode="after")
    def _kind_conditional_fields(self) -> CapturedItem:
        if self.kind is CapturedKind.SUSPEND_REF:
            if self.ref is None:
                raise ValueError("kind 'suspend-ref' requires a `ref` (agent, change, task)")
            if self.target_type is not None:
                raise ValueError("`target_type` belongs to an idea, not a suspend-ref")
        else:
            if self.ref is not None:
                raise ValueError("`ref` belongs to a suspend-ref, not an idea")
        if not self.title.strip():
            raise ValueError("`title` is required and cannot be blank")
        return self


def captured_dir(root: Path) -> Path:
    """`<otaman-root>/.agents/captured/`."""
    return root / ".agents" / STORE_DIRNAME


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def new_stem(title: str, *, now: datetime | None = None) -> str:
    """`<UTC stamp>-<slug>` — the id, and the filename, per D2.

    One derivation so the two can never disagree. `complete`'s filing carried an
    `id` that was not its filename until cli #348, and the lesson there was the
    same: derive once.
    """
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%S")
    slug = _SLUG_RE.sub("-", title.strip().lower()).strip("-")[:48] or "item"
    return f"{stamp}-{slug}"


def item_path(root: Path, stem: str) -> Path:
    return captured_dir(root) / f"{stem}.yaml"


def load_item(path: Path) -> CapturedItem:
    """Parse one item, with its `id` taken from the FILENAME.

    The file's own `id:` is overridden by the stem rather than trusted: the stem
    is what every other surface cites, and a file copied or renamed would
    otherwise carry an id pointing at something else.
    """
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a captured item must be a mapping")
    data["id"] = path.stem
    return CapturedItem.model_validate(data)


def list_items(root: Path, *, statuses: set[CapturedStatus] | None = None) -> list[CapturedItem]:
    """Every readable item, newest first, optionally filtered by status.

    An UNREADABLE file raises rather than being skipped: a parked item that
    silently vanishes from the list is the ghost-queue shape, and the whole point
    of this store is that a thought does not get lost.
    """
    d = captured_dir(root)
    if not d.is_dir():
        return []
    items = [load_item(p) for p in sorted(d.glob("*.yaml"), reverse=True)]
    if statuses is not None:
        items = [i for i in items if i.status in statuses]
    return items


def write_item(root: Path, item: CapturedItem) -> Path:
    """Write *item*, creating the store. Validates before touching the disk."""
    import yaml

    CapturedItem.model_validate(item.model_dump(mode="python"))
    d = captured_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    path = item_path(root, item.id)
    body = item.model_dump(mode="json", exclude_none=True)
    body.pop("id", None)  # the filename carries it; a second copy can disagree
    path.write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
    return path
