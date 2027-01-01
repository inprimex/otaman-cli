"""Registry-based command dispatch — the F020 decomposition foundation.

`main.py` currently owns every command's implementation, argument parsing,
and its entry in one hand-written ``commands = {"name": lambda: ...}`` dict
(F020: god file; F022: three competing dispatch conventions). This package
is where command groups land as they migrate out, one at a time.

A migrated command group registers a :class:`CommandSpec` here instead of
adding a dict entry in ``main.py``. The dispatcher in ``main.py`` checks
this registry first and falls back to the legacy dict for anything not yet
migrated — a strangler-fig cutover, so the CLI stays fully functional at
every commit and no single PR has to move all ~50 command groups at once.

Nothing is registered here yet; this module lands with the first
migrated command group.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

Handler = Callable[[list[str]], int]


@dataclass(frozen=True)
class CommandSpec:
    """One top-level `otaman <name> ...` command."""

    name: str
    handler: Handler
    help: str = ""


_REGISTRY: dict[str, CommandSpec] = {}


_NEGATIVE_NUMBER_RE = re.compile(r"-\d+(?:\.\d+)?")
"""`-5` is an argument, not a mistyped flag — see `unknown_flags`."""


def register(spec: CommandSpec) -> None:
    """Add a command to the registry.

    Raises if `spec.name` is already registered — a duplicate registration
    is a programming error (two modules claiming the same command name),
    not a runtime condition to handle gracefully.
    """
    if spec.name in _REGISTRY:
        raise ValueError(f"Command '{spec.name}' is already registered")
    _REGISTRY[spec.name] = spec


def get(name: str) -> CommandSpec | None:
    return _REGISTRY.get(name)


def registered_names() -> frozenset[str]:
    return frozenset(_REGISTRY)


def dispatch(name: str, args: list[str]) -> int | None:
    """Run the registered handler for `name`, or return None if `name`
    isn't registered so the caller can fall back to the legacy dict.
    """
    spec = _REGISTRY.get(name)
    if spec is None:
        return None
    # Imported here: both modules import this package.
    from otaman_cli import program_scope, signing
    from otaman_cli.ui import UI

    if not program_scope.needs_program(name, args):
        return program_scope.run(name, args, spec.handler)

    # Where the caller is, before a program is chosen for it.
    origin = signing.origin_root()

    def _signed(handler_args: list[str]) -> int:
        refused = signing.refusal(name, handler_args, origin)
        if refused:
            UI.error(refused)
            UI.muted(signing.advice(name))
            return 1
        return spec.handler(handler_args)

    return program_scope.run(name, args, _signed)


# The single home is defined BEFORE the module imports below, deliberately.
# Five modules (acting_lock, approve, blocked, bus_messaging, check) were imported
# above it, so any of them taking a module-level `from otaman_cli.commands import
# wants_help` failed with "partially initialized module" — measured 2026-12-25
# while fixing `approve list --help` and `acting-lock probe --help`, both of which
# ACTED on the help. A lazy import inside each function is the workaround; putting
# the home first is the fix, so a module in either block consumes it normally.
#: Help flags, in one place. A command that parses its own argv must consult
#: :func:`wants_help` BEFORE any side effect.
HELP_FLAGS: frozenset[str] = frozenset({"-h", "--help", "help"})


def wants_help(args: list[str]) -> bool:
    """True if help was asked for ANYWHERE in *args* — help wins over everything.

    Anywhere, not just first: `otaman cleanup --days 30 --help` is a request for help
    too, and the whole point is that no argument shape reaches a side effect while help
    was asked for.

    The single home for a defect class that was being fixed per-command. Hand-rolled
    argv loops ignore an unrecognised flag and fall through to the work, so `--help`
    read as "no options" and the command RAN. Measured 2026-10-03 on the live bus:
    `otaman cleanup --help` archived 12 messages (recoverable — #249's archive is a
    move — but entirely unasked for), and `otaman scan --help` wrote too. The same
    shape in `otaman init` cost a fleet-wide advisory on 2026-10-02: it executed a
    scan and could repoint a `.otaman` marker.

    `help` is included alongside the dashed forms because `otaman <cmd> help` is what
    people type when the dashes do not work.
    """
    return any(a in HELP_FLAGS for a in args)


def strip_flag_values(args: list[str], value_flags: Iterable[str]) -> list[str]:
    """Drop each value-taking flag's VALUE, so a value is never read as a flag.

    Pair it with `unknown_flags` on any verb that takes `--flag <value>`: without
    it, a legitimate value that happens to be flag-shaped (`--org --json`, a
    deliberately odd org name, a path beginning with a dash) is refused as an
    unknown flag, and the guard breaks the verb it was added to protect.

    This is that helper's ONE home. Three verbs had grown a private copy —
    `blocked._strip_values`, `cleanup._strip_flag_values` and
    `clone_launcher_setagent._strip_values`. Checked before consolidating rather
    than assumed: normalising each to an AST with the docstring and name removed
    gives two identical trees and one differing only in whether `out.append(a)`
    precedes or follows the `skip` assignment, which cannot change the result
    because both run in the same iteration and the flag is appended either way.
    Behaviourally there was one function in three places, which is the drift
    `unknown_flags` warns about in its own docstring (D1).

    The flag itself is KEPT — only its value is dropped. `unknown_flags` still has
    to see the flag to judge it against the known set.
    """
    flags = frozenset(value_flags)
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        out.append(a)
        if a in flags:
            skip = True
    return out


def unknown_flags(args: list[str], known: Iterable[str]) -> list[str]:
    """Flag-shaped tokens in *args* that *known* does not contain, in order, deduped.

    The single home for destructive-flag-safety 1.1. Three verbs hand-roll their argv
    loop, and two of them ended it with

        else:
            positional.append(a)

    so a token the parser does not know is not refused — it becomes a POSITIONAL. The
    consequences differ per verb and are all silent:

    * `otaman cleanup --dryrun` — `positional` is collected and never read, so the
      typo vanishes and the archive runs for real while the operator believes they
      asked for a preview.
    * `otaman migrate --dryrun` — `args[0]` is the otaman folder NAME, so the typo
      becomes the name of the folder the migration creates.
    * `otaman init` refuses too, and now does so by CALLING this (cli #414). It
      keeps a documented extra strictness on top: this detector exempts a bare
      ``-`` and a negative number, which are values rather than mistyped flags —
      right for a verb taking a VALUE, wrong for `init`, whose positional is a
      config PATH and for which neither is one. That difference was measured
      before being preserved (the two disagreed on exactly those inputs over 1111
      argv shapes, and this detector never refused anything init's copy accepted),
      so it is deliberate strictness rather than drift. Do not "finish" the
      consolidation by deleting it: `otaman init -` would stop being refused and
      start reading a file named ``-``.

    A token counts as flag-shaped when it starts with ``-`` and is not a bare ``-``
    (a conventional stdin placeholder) and not a negative number (``-5``), because
    neither is a mistyped flag. ``--flag=value`` is refused when the whole token is
    unknown: none of these loops split on ``=``, so accepting it would be the same
    silent fall-through under a different spelling.

    Returns the offending tokens rather than printing, so the caller names its own
    verb and usage. Empty list means clean — callers MUST treat a non-empty result
    as a refusal BEFORE any destructive work, which is the property
    `test_destructive_flag_safety.py` asserts.
    """
    allowed = frozenset(known)
    out: list[str] = []
    for a in args:
        if not a.startswith("-") or a == "-" or a in allowed or a in out:
            continue
        if _NEGATIVE_NUMBER_RE.fullmatch(a):
            continue
        out.append(a)
    return out


def refuse_unknown_flags(
    command: str,
    args: list[str],
    *,
    flags: Iterable[str] = (),
    values: Iterable[str] = (),
) -> bool:
    """Say which flags *command* does not take. True means: exit 2, write nothing.

    *flags* stand alone; *values* are followed by a value, which is never judged.
    """
    takes_value = frozenset(values)
    bad = unknown_flags(strip_flag_values(args, takes_value), takes_value | frozenset(flags))
    if not bad:
        return False
    from otaman_cli.ui import UI

    UI.error(f"Unknown flag(s) for `otaman {command}`: {', '.join(bad)}")
    UI.muted("Nothing was written or started.")
    return True


# Migrated command modules register themselves as a side effect of import.
# Importing them here means `import otaman_cli.commands` alone is enough to
# populate the registry -- callers (main.py's dispatcher, this package's own
# tests, test_help_coverage.py) never need to know the list of migrated
# modules. Add a line here as each new command group migrates out of main.py.
from otaman_cli.commands import acting_lock as _acting_lock  # noqa: E402,F401
from otaman_cli.commands import approve as _approve  # noqa: E402,F401
from otaman_cli.commands import blocked as _blocked  # noqa: E402,F401
from otaman_cli.commands import bus_messaging as _bus_messaging  # noqa: E402,F401
from otaman_cli.commands import capture as _capture  # noqa: E402,F401
from otaman_cli.commands import check as _check  # noqa: E402,F401
from otaman_cli.commands import cleanup as _cleanup  # noqa: E402,F401
from otaman_cli.commands import cli_group as _cli_group  # noqa: E402,F401
from otaman_cli.commands import (  # noqa: E402
    clone_launcher_setagent as _clone_launcher_setagent,  # noqa: F401
)
from otaman_cli.commands import complete as _complete  # noqa: E402,F401
from otaman_cli.commands import connection as _connection  # noqa: E402,F401
from otaman_cli.commands import console_seat as _console_seat  # noqa: E402,F401
from otaman_cli.commands import credential_helper as _credential_helper  # noqa: E402,F401
from otaman_cli.commands import doctor as _doctor  # noqa: E402,F401
from otaman_cli.commands import emergency_halt as _emergency_halt  # noqa: E402,F401
from otaman_cli.commands import git_host as _git_host  # noqa: E402,F401
from otaman_cli.commands import (  # noqa: E402,F401
    harness_credentials as _harness_credentials,
)
from otaman_cli.commands import hitl as _hitl  # noqa: E402,F401
from otaman_cli.commands import human as _human  # noqa: E402,F401
from otaman_cli.commands import init as _init  # noqa: E402,F401
from otaman_cli.commands import knowledge as _knowledge  # noqa: E402,F401
from otaman_cli.commands import migrate as _migrate  # noqa: E402,F401
from otaman_cli.commands import misc_readonly as _misc_readonly  # noqa: E402,F401
from otaman_cli.commands import outcome as _outcome  # noqa: E402,F401
from otaman_cli.commands import persona as _persona  # noqa: E402,F401
from otaman_cli.commands import pm as _pm  # noqa: E402,F401
from otaman_cli.commands import policy as _policy  # noqa: E402,F401
from otaman_cli.commands import presale as _presale  # noqa: E402,F401
from otaman_cli.commands import program as _program_lifecycle  # noqa: E402,F401
from otaman_cli.commands import project as _project  # noqa: E402,F401
from otaman_cli.commands import propose_team as _propose_team  # noqa: E402,F401
from otaman_cli.commands import release as _release  # noqa: E402,F401
from otaman_cli.commands import runner as _runner  # noqa: E402,F401
from otaman_cli.commands import scan as _scan  # noqa: E402,F401
from otaman_cli.commands import simple_dispatch as _simple_dispatch  # noqa: E402,F401
from otaman_cli.commands import solution as _solution  # noqa: E402,F401
from otaman_cli.commands import spec as _spec  # noqa: E402,F401
from otaman_cli.commands import status_cluster as _status_cluster  # noqa: E402,F401
from otaman_cli.commands import sync_repos as _sync_repos  # noqa: E402,F401
from otaman_cli.commands import upgrade as _upgrade  # noqa: E402,F401
