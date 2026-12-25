"""`otaman capture` — park an idea, or a pointer back to a suspended task.

captured-items 1.2, design D3:

    otaman capture "<title>" [--note ...] [--target-type ...]
    otaman capture --suspend <agent> <change> <task> ["<title>"]

The store, the schema and the kind-conditional rules live in
:mod:`otaman_cli.captured` (task 1.1); this verb only parses and writes, so the
console view (1.3) and this cannot disagree about what a valid item is.

Built against the two single homes rather than a hand-rolled argv loop:
`wants_help` (help wins over every argument shape) and `unknown_flags` (a token
the parser does not know is REFUSED, never silently collected as a positional).
Three verbs hand-rolled that loop and all three had a silent failure —
`cleanup --dryrun` archived for real while the operator believed they had asked
for a preview. A new write-capable verb has no excuse to repeat it.
"""

from __future__ import annotations

from datetime import datetime, timezone

from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.ui import UI

_VALUE_FLAGS = ("--note", "--target-type")
_BOOL_FLAGS = ("--suspend",)
_KNOWN = (*_VALUE_FLAGS, *_BOOL_FLAGS)


def _usage() -> None:
    UI.muted('Usage: otaman capture "<title>" [--note "..."] [--target-type T]')
    UI.muted('       otaman capture --suspend <agent> <change> <task> ["<title>"]')
    UI.muted("")
    UI.muted("  Parks a thought that is not an artifact yet — an idea, or a pointer")
    UI.muted("  back to a task you stepped away from. Nothing is approved, nothing")
    UI.muted("  enters the artifact tree. See `otaman capture` in the console for the")
    UI.muted("  list and the resume/convert/drop actions.")
    UI.muted("")
    UI.muted("  --note TEXT         free text")
    UI.muted("  --target-type T     idea only: outcome | solution | proposal | spec | unknown")
    UI.muted("  --suspend           the ref form; takes <agent> <change> <task>")


def cmd_capture(args: list[str]) -> int:
    """Write one captured item."""
    if wants_help(args) or not args:
        _usage()
        return 0 if wants_help(args) else 1

    if bad := unknown_flags(args, _KNOWN):
        UI.error(f"Unknown flag(s): {', '.join(bad)}")
        _usage()
        return 2

    note: str | None = None
    target_type: str | None = None
    suspend = False
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in _VALUE_FLAGS:
            if i + 1 >= len(args):
                UI.error(f"{a} expects a value")
                _usage()
                return 2
            if a == "--note":
                note = args[i + 1]
            else:
                target_type = args[i + 1]
            i += 2
            continue
        if a == "--suspend":
            suspend = True
            i += 1
            continue
        positional.append(a)
        i += 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    from otaman_cli.captured import CapturedItem, new_stem, write_item

    created_by = resolve_agent_identity(root) or "human"
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if suspend:
        if target_type is not None:
            # The model refuses this too; saying it here names the FLAG the
            # operator typed rather than the field it maps to.
            UI.error("--target-type belongs to an idea, not a --suspend ref")
            _usage()
            return 2
        if len(positional) < 3:
            UI.error("--suspend requires <agent> <change> <task>")
            _usage()
            return 2
        agent, change, task = positional[0], positional[1], positional[2]
        title = positional[3] if len(positional) > 3 else f"{change} {task}"
        fields = {
            "kind": "suspend-ref",
            "ref": {"agent": agent, "change": change, "task": task},
        }
    else:
        if not positional:
            UI.error("a title is required")
            _usage()
            return 2
        title = positional[0]
        fields = {"kind": "idea"}
        if target_type is not None:
            fields["target_type"] = target_type

    stem = new_stem(title)
    try:
        item = CapturedItem(
            id=stem, title=title, created=created, created_by=created_by, note=note, **fields
        )
    except ValueError as exc:
        # The schema is the one authority (1.1); this verb does not re-derive it.
        UI.error("Refusing to capture — the item is not schema-valid:")
        for line in str(exc).splitlines()[:4]:
            UI.muted(f"  {line.strip()}")
        return 2

    path = write_item(root, item)
    UI.ok(f"Captured {item.kind.value}: {item.id}")
    UI.muted(f"  {path.relative_to(root)}")
    if item.ref is not None:
        UI.muted(f"  refs {item.ref.agent} · {item.ref.change} · {item.ref.task}")
    UI.muted("  Parked — not an artifact, not assigned, nothing approved.")
    return 0


register(
    CommandSpec(
        name="capture",
        handler=cmd_capture,
        help="Park an idea or a suspended-task ref (pre-artifact; see the console view)",
    )
)
