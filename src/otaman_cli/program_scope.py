"""One program context for every program-scoped command (program-crud-and-context-resolution).

Command handlers find their program through ``identity.find_project_root()``,
which answers from the ``.otaman`` marker, ``OTAMAN_ROOT`` or a walk-up. The rest
of the ruled precedence (an explicit ``--program``, then core's cwd walk, then the
picker on a terminal, then a refusal that lists the programs) is applied HERE, once,
before the handler runs. The handlers do not change: the program chosen here is what
``find_project_root()`` answers with.

Resolution itself is core's (`otaman_core.program_context`), reached through
`otaman_cli.program_context`. This module only decides WHICH invocations need a
program and turns core's program directory into the otaman folder inside it.

A machine with no programs is left alone: the handler runs and says what it always
said, which is the one case where advising ``otaman init`` is right.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from otaman_cli import program_context
from otaman_cli.ui import UI

_REGISTRY_ACTIONS = frozenset({"add", "list", "show", "history"})

#: command -> the actions that need a program. Commands and actions absent from
#: these three tables run without one.
_BY_ACTION: dict[str, frozenset[str]] = {
    "project": frozenset(
        {"add", "assign", "list", "show", "update", "disable", "enable", "remove"}
    ),
    "spec": frozenset({"status", "gate", "approve", "reconcile", "sweep"}),
    "knowledge": frozenset({"add", "list", "show", "amend", "sweep"}),
    "hitl": frozenset({"list", "next", "take", "enroll"}),
    "outcome": _REGISTRY_ACTIONS
    | {"promote", "demote", "retire", "request-estimate", "choose", "accept-cost", "reject-cost"},
    "solution": _REGISTRY_ACTIONS | {"propose", "promote-to-complete", "discard"},
    "persona": frozenset({"add", "list", "show", "retire"}),
    "connection": frozenset({"create", "list", "show", "update", "delete", "check", "map"}),
    "git-host": frozenset({"list", "check", "add", "pr", "post-review"}),
    "pm": frozenset({"configure", "init", "status"}),
    # `check-changelog` judges any repo's diff, so it is not here.
    "policy": frozenset(
        {
            "list",
            "show",
            "diff",
            "apply",
            "check-merge",
            "annotate",
            "validate",
            "critics",
            "routes",
        }
    ),
    "acting-lock": frozenset({"run", "probe"}),
    "afk": frozenset({"on", "off", "status"}),
    "models": frozenset({"show"}),
    "program": frozenset(
        {"status", "enforce", "limit", "suspend", "resume", "archive", "unarchive"}
    ),
}

#: Need a program whatever the arguments, including none.
_ALWAYS = frozenset(
    {
        "approve",
        "assign",
        "blocked",
        "check",
        "cleanup",
        "compliance",
        "status",
        "validate-messages",
    }
)

#: Need a program once given an argument. Bare, they print their usage.
_WITH_ARGUMENT = frozenset(
    {
        "ack",
        "capture",
        "complete",
        "emergency-halt",
        "notify-change",
        "propose",
        "ratify",
        "read",
        "send",
        "set-status",
        "team",
    }
)

#: These work on the program around the current directory, or on the root given
#: as an argument; only without one do they need a program chosen.
_ROOT_ARGUMENT = {
    "doctor": frozenset({"--org"}),
    "sync-repos": frozenset(),
}
_ROOT_FLAGS = frozenset({"--path", "--root"})

#: Their handlers ask core for the program from the current directory, where a
#: `.otaman` marker would outrank the choice made here, so they run inside it.
_RUNS_IN_ROOT = frozenset({"afk"})

#: Need a program only in the form that carries this flag.
_BY_FLAG = {"owner-paths": "--validate", "whoami": "--for-path", "iam": "--for-path"}

#: A token after one of these is that flag's value, never `--program` itself.
_TEXT_FLAGS = frozenset(
    {"--body", "--subject", "-d", "--desc", "--title", "--reason", "--note", "--anchor"}
)


def needs_program(command: str, args: list[str]) -> bool:
    """Whether this invocation works on a program."""
    from otaman_cli.commands import wants_help

    if wants_help(args):
        return False
    if command in _ALWAYS:
        return True
    if command in _WITH_ARGUMENT:
        return bool(args)
    if command in _ROOT_ARGUMENT:
        return not _names_a_root(command, args)
    if command == "program" and args[:1] == ["show"]:
        return split_program_flag(args)[0] is not None
    if command in _BY_FLAG:
        return _BY_FLAG[command] in args
    return bool(args) and args[0] in _BY_ACTION.get(command, frozenset())


def _names_a_root(command: str, args: list[str]) -> bool:
    """Whether the invocation says which directory to work on."""
    values = _ROOT_ARGUMENT[command]
    i = 0
    while i < len(args):
        if args[i] in values or args[i] == "--program":
            i += 2
            continue
        if args[i] in _ROOT_FLAGS or not args[i].startswith("-"):
            return True
        i += 1
    return False


def split_program_flag(args: list[str]) -> tuple[str | None, list[str]]:
    """``(name, args without --program)``. Nothing after ``--`` is touched."""
    name: str | None = None
    rest: list[str] = []
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            rest.extend(args[i:])
            break
        if token in _TEXT_FLAGS:
            rest.extend(args[i : i + 2])
            i += 2
            continue
        if token == "--program" and i + 1 < len(args):
            name = args[i + 1]
            i += 2
            continue
        if token.startswith("--program="):
            name = token.partition("=")[2]
        else:
            rest.append(token)
        i += 1
    return name, rest


def _positional_program(args: list[str]) -> str | None:
    """The name in ``program <action> [name] [--reason R]``."""
    i = 1
    while i < len(args):
        if args[i] == "--reason":
            i += 2
            continue
        if not args[i].startswith("-"):
            return args[i]
        i += 1
    return None


def meta_dir(program_dir: Path) -> Path | None:
    """The otaman folder inside *program_dir*, or None when it cannot be told apart."""
    from otaman_cli.console.bus import _declared_meta_root
    from otaman_cli.identity import core_is_program_root

    declared = _declared_meta_root(program_dir)
    if declared is not None and program_dir.resolve() in declared.parents:
        return declared
    try:
        candidates = [
            c.resolve()
            for c in sorted(program_dir.iterdir())
            if c.is_dir() and not c.name.startswith(".") and (c / "platform.yaml").is_file()
        ]
    except OSError:
        return None
    full = [c for c in candidates if core_is_program_root(c)]
    for found in (full, candidates):
        if len(found) == 1:
            return found[0]
    return None


def known_programs() -> list[Any]:
    """Every program on this machine; empty when there are none or core cannot say."""
    try:
        from otaman_core.program_context import enumerate_programs

        return list(enumerate_programs(program_context.workspace_root()))
    except Exception:  # noqa: BLE001 - old core or unreadable tree → claim nothing
        return []


def _on_terminal() -> bool:
    """Both ends: a picker drawn into a captured stdout would hang its caller."""
    return program_context.interactive() and program_context.interactive(sys.stdout)


def _refuse(error: Any, *, picked: bool) -> None:
    parts = program_context.refusal(error)
    # core words a declined picker as "not on a TTY", which would be false here.
    UI.error("no program chosen" if picked and parts.candidates else parts.error)
    if parts.candidates:
        UI.muted("Available programs:")
        for candidate in parts.candidates:
            UI.muted(f"  - {candidate}")
    if parts.advice:
        UI.muted(parts.advice)


@contextmanager
def _selected(root: Path) -> Iterator[None]:
    """Make *root* the program for this invocation, including its child processes."""
    from otaman_cli import identity

    previous = os.environ.get("OTAMAN_ROOT")
    os.environ["OTAMAN_ROOT"] = str(root)
    # The variable alone is not enough: a `.otaman` marker outranks it, and an
    # explicit --program has to outrank the marker.
    identity.select_root(root)
    try:
        yield
    finally:
        identity.select_root(None)
        if previous is None:
            os.environ.pop("OTAMAN_ROOT", None)
        else:
            os.environ["OTAMAN_ROOT"] = previous


def run(command: str, args: list[str], handler: Any) -> int:
    """Run *handler* with the program context resolved, or refuse."""
    if not needs_program(command, args):
        return handler(args)

    explicit, rest = split_program_flag(args)
    if command == "program":
        named = _positional_program(rest)
        if explicit is not None and named is not None and named != explicit:
            UI.error(f"two programs named: {named!r} and --program {explicit!r}")
            return 2
        if named is None and explicit is not None:
            rest = [*rest, explicit]
        elif explicit is None and _needs_resolving(command, named):
            explicit = named
    if explicit is None and _current_root(command) is not None:
        return handler(rest)
    if explicit is None and not known_programs():
        return handler(rest)

    offer = _on_terminal()
    try:
        program = program_context.resolve(explicit=explicit, allow_picker=offer)
    except RuntimeError as exc:
        UI.error(str(exc))
        return 2
    except ValueError as exc:  # core's ProgramContextError
        _refuse(exc, picked=offer and explicit is None)
        return 1

    root = meta_dir(program.path)
    if root is None:
        UI.error(
            f"program {program.name!r} has no single otaman folder under {program.path} "
            "— run the command from inside the one you mean."
        )
        return 1
    if command == "program" and explicit is not None and rest[:1] != ["show"]:
        # The handler works within one org and takes the bare name. `show` resolves
        # the name itself, so it keeps what was typed: the bare name can be shared.
        rest = [program.name if token == explicit else token for token in rest]
    with _selected(root), _inside(root if command in _RUNS_IN_ROOT else None):
        return handler(rest)


@contextmanager
def _inside(directory: Path | None) -> Iterator[None]:
    """Run with *directory* as the current one; None leaves it alone."""
    if directory is None:
        yield
        return
    previous = Path.cwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


def _needs_resolving(command: str, named: str | None) -> bool:
    """Whether a positional program name has to go through core.

    Inside a program a plain name is left to the handler, which works within the
    org. Outside one, or when the name is qualified or shared, core decides.
    """
    if named is None:
        return False
    if _current_root(command) is None or "/" in named:
        return True
    return sum(p.name == named for p in known_programs()) > 1


def _current_root(command: str) -> Path | None:
    """The program the current directory already answers for, if any."""
    from otaman_cli import identity

    if command not in _ROOT_ARGUMENT:
        return identity.find_project_root()
    # doctor and sync-repos also take the one program directly below the cwd.
    return identity.find_program_root()


__all__ = ["known_programs", "meta_dir", "needs_program", "run", "split_program_flag"]
