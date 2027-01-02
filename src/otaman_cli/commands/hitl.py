"""`otaman hitl` — migrated from main.py's early special-case dispatch."""

from __future__ import annotations

from otaman_cli.commands import CommandSpec, refuse_unknown_flags, register, wants_help
from otaman_cli.ui import UI


def _usage() -> None:
    UI.error("Usage: otaman hitl <action> [options]")
    UI.muted("Actions: list | next | take <id> | enroll totp [--email <addr>]")


#: action -> (flags, flags taking a value). Anything else flag-shaped is refused.
_WRITE_FLAGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "take": ((), ()),
    "enroll": ((), ("--email",)),
}


def cmd_hitl(args: list[str]) -> int:
    """`otaman hitl <action> [...]` — HITL stack (request-human-review / human-decision)."""
    if not args:
        _usage()
        return 1

    # dfs 1.1/1.4 — `--help` must not become the ACTION NAME. Measured
    # 2026-12-25 by sweeping all 72 verbs in a sandbox: hitl answered
    # "Unknown hitl action: --help". Same class as outcome/persona/solution
    # (#357) and `cleanup --help` before them; `wants_help` is the single home,
    # and it wins over every argument shape rather than only the first.
    if wants_help(args):
        _usage()
        return 0

    action, *rest_args = args
    rest = list(rest_args)
    if action in _WRITE_FLAGS:
        flags, values = _WRITE_FLAGS[action]
        if refuse_unknown_flags(f"hitl {action}", rest, flags=flags, values=values):
            return 2

    from otaman_cli.hitl import commands as _hitl

    # `enroll` carries its own subtype + flags (e.g. `totp --email x@y`), so
    # it takes the raw argv rather than the single-positional-id shape the
    # other actions use.
    if action == "enroll":
        return _hitl.dispatch(action, {"_argv": rest})

    parsed: dict[str, object] = {}
    if rest and not rest[0].startswith("-"):
        parsed["id"] = rest.pop(0)
    if rest:
        UI.warn(f"Unrecognised arguments ignored: {rest}")

    return _hitl.dispatch(action, parsed)


register(
    CommandSpec(
        name="hitl",
        handler=cmd_hitl,
        help="HITL stack: list, next, take <id>, enroll totp",
    )
)
