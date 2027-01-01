"""A write is never signed by an agent of another program.

The program a command works on can differ from the program the caller belongs to:
``--program``, the picker or ``OTAMAN_ROOT`` point at one, while the ``.otaman``
marker or ``OTAMAN_AGENT`` that name the caller come from another. The identity
rules (agent-identity-resolution) are answered per program, so the name must hold
in the program written to. When it does not, the command is refused before its
handler runs: handlers fall back to ``human`` or ``unknown-agent`` for an empty
identity, which would sign the write as somebody else instead.

``human`` is not any program's agent and is never refused here.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

#: Commands that sign nothing.
_READS = frozenset(
    {
        "check",
        "compliance",
        "doctor",
        "iam",
        "owner-paths",
        "read",
        "status",
        "validate-messages",
        "whoami",
    }
)
#: Actions that only read. Anything else is taken to write.
_READ_ACTIONS = frozenset(
    {
        "check",
        "check-merge",
        "critics",
        "detect",
        "diff",
        "gate",
        "history",
        "list",
        "probe",
        "show",
        "status",
        "validate",
    }
)
#: The flag each command takes an explicit identity from.
_IDENTITY_FLAGS = {"send": "--from", "set-status": "--agent"}


def writes(command: str, args: list[str]) -> bool:
    """Whether this invocation can write under the caller's name."""
    if command in _READS:
        return False
    if command == "blocked":
        return "--clear" in args
    if command == "approve":
        return bool(args) and args[0] not in _READ_ACTIONS
    return not (args and args[0] in _READ_ACTIONS)


def origin_root() -> Path | None:
    """The program the caller is in, asked BEFORE any program is chosen for it."""
    from otaman_cli import identity

    try:
        root = identity.find_project_root()
        if root is not None:
            return root
        from otaman_core.program_context import program_of_path

        from otaman_cli.program_scope import meta_dir

        found = program_of_path(Path.cwd().resolve())
        return meta_dir(found.path) if found is not None else None
    except Exception:  # noqa: BLE001 - unknown origin; the handler reports a bad root
        return None


def refusal(command: str, args: list[str], origin: Path | None) -> str | None:
    """Why this write must not be signed with the resolved identity, or None."""
    from otaman_cli.identity import find_project_root, resolve_agent_identity

    if not writes(command, args):
        return None
    root = find_project_root()
    if root is None:
        return None
    flag = _IDENTITY_FLAGS.get(command)
    explicit = _value_of(args, flag) if flag else None
    # The handler resolves again and prints any warning itself.
    with contextlib.redirect_stderr(io.StringIO()):
        name = resolve_agent_identity(root, explicit=explicit)
    if not name or name == "human":
        return None

    here = f"program at {root}"
    crossed = origin is not None and _program_of(origin) != _program_of(root)
    if crossed and not explicit:
        return (
            f"refusing to write to the {here} as {name!r}: that identity comes from "
            f"the program at {origin}."
        )
    declared = _declared(root)
    if declared and name not in declared and _is_elsewhere(name, root):
        return (
            f"refusing to write to the {here} as {name!r}: it is an agent of another "
            "program, not of this one."
        )
    # Chosen from outside every program, an inherited name that several programs
    # have cannot be attributed to this one.
    if origin is None and not explicit and _chosen() and _is_elsewhere(name, root):
        return (
            f"refusing to write to the {here} as {name!r}: other programs have an "
            "agent of that name, and nothing says which one you are."
        )
    return None


def advice(command: str) -> str:
    outside = "Run it from inside that program"
    flag = _IDENTITY_FLAGS.get(command)
    if flag:
        return f"{outside}, or name one of its agents with `{flag} <agent>`."
    return f"{outside}."


def _value_of(args: list[str], flag: str) -> str | None:
    for i, token in enumerate(args):
        if token == flag and i + 1 < len(args):
            return args[i + 1]
        if token.startswith(flag + "="):
            return token.partition("=")[2]
    return None


def _chosen() -> bool:
    """Whether the program was picked for this invocation rather than stood in."""
    from otaman_cli import identity

    return getattr(identity, "_selected_root", None) is not None


def _program_of(root: Path) -> Path:
    """The program directory of *root* in the declared layout, else *root*."""
    try:
        from otaman_core.program_context import program_of_path

        found = program_of_path(root.resolve())
    except Exception:  # noqa: BLE001 - old core or unreadable path
        found = None
    return (found.path if found is not None else root).resolve()


def _declared(root: Path) -> set[str]:
    """The agents of the program at *root*: its registry and its repo owners."""
    names: set[str] = set()
    try:
        from otaman_core.validate_message import load_known_agents

        names |= set(load_known_agents(root))
    except Exception:  # noqa: BLE001 - no registry → the owners still count
        pass
    try:
        import yaml

        data = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
        names |= {
            str(r["owner"]).strip()
            for r in data.get("repos") or []
            if isinstance(r, dict) and r.get("owner")
        }
    except Exception:  # noqa: BLE001 - unreadable config declares nobody
        pass
    return names - {"human", "all"}


def _is_elsewhere(name: str, root: Path) -> bool:
    """Whether another program on this machine declares an agent called *name*."""
    from otaman_cli.program_scope import known_programs, meta_dir

    here = _program_of(root)
    for program in known_programs():
        if program.path.resolve() == here:
            continue
        other = meta_dir(program.path)
        if other is not None and name in _declared(other):
            return True
    return False


__all__ = ["advice", "origin_root", "refusal", "writes"]
