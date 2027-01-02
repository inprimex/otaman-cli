"""`otaman clone`/`launcher`/`set-agent` — migrated from main.py.

Three small, independent commands grouped into one module since none
of them share state or helpers with each other or with any
not-yet-migrated command. `clone`'s `--target` flag was already
exclusive (parsed in main()'s shared loop only for `clone`), so it
drops out of that loop entirely (F021/F022) rather than being
duplicated.
"""

from __future__ import annotations

import sys
from pathlib import Path

from otaman_cli.commands import (
    CommandSpec,
    refuse_unknown_flags,
    register,
    wants_help,
)
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI, C

#: Real subcommands — a token matching one is never a target folder.
_LAUNCHER_ACTIONS: frozenset[str] = frozenset(
    {"list", "add", "remove", "register", "resolve", "refresh"}
)


def _scaffold_flags() -> tuple[frozenset[str], frozenset[str]] | None:
    """``(flags taking a value, switches)`` of `otaman launcher <target>`.

    Read from the scaffolder's own option table, so there is one list and not a
    copy that goes stale: this verb refused `--force` and `--remote-host`, which
    the scaffolder takes. Scoped to that path on purpose: each ACTION has its own
    flags. ``None`` when there is no scaffolder to ask, which then cannot run.
    """
    try:
        from otaman_plugin.scaffold_launcher import parse_args
    except ImportError:
        return None
    options = parse_args(["target"])
    switches = frozenset(
        "--" + key.replace("_", "-") for key, value in options.items() if value is False
    )
    valued = frozenset("--" + key.replace("_", "-") for key in options) - switches
    return valued, switches | {"--help", "-h"}


def _scaffold_refusal(args: list[str]) -> list[str]:
    """The tokens the scaffolder would not take as a flag or its value.

    It reads a value flag with nothing after it as the target, and would create a
    folder of that name, so that is refused here too.
    """
    known = _scaffold_flags()
    if known is None:
        return []
    valued, switches = known
    refused: list[str] = []
    i = 0
    while i < len(args):
        token = args[i]
        if token in valued:
            value = args[i + 1] if i + 1 < len(args) else ""
            if not value or value.startswith("--"):
                refused.append(f"{token} (needs a value)")
                i += 1
            else:
                i += 2
            continue
        if token.startswith("-") and token not in switches:
            refused.append(token)
        i += 1
    return refused


def _clone_usage(*, error: bool) -> None:
    if error:
        UI.error("Source required (local path, git URL, or user@host:path)")
    UI.muted("Usage: otaman clone <source> [--target <dir>]")
    UI.muted("  otaman clone git@github.com:org/project-otaman.git")
    UI.muted("  otaman clone user@server:/path/to/otaman/")
    UI.muted("  otaman clone /local/path/to/platform.yaml")


def cmd_clone(args: list[str]) -> int:
    """Clone all project repos from a otaman configuration."""
    # dfs 1.1/1.4 at the ACTION level. `cmd_launcher` in THIS FILE got the guard
    # in #360 and this neighbour did not, which is the per-function discovery the
    # whole ratchet exists to replace: `otaman clone list --help` took "list" as
    # the SOURCE, printed "=== Fetching platform.yaml ===" and failed with
    # "Cannot resolve source: list" — the help never considered.
    if wants_help(args):
        _clone_usage(error=False)
        return 0

    dirs = ("--maestro-dir", "--otaman-dir", "--target")  # legacy: backward-compat
    if refuse_unknown_flags("clone", args, values=dirs):
        return 2

    target = ""
    positional: list[str] = []
    i = 0
    while i < len(args):
        if (
            args[i] in ("--maestro-dir", "--otaman-dir", "--target")  # legacy: backward-compat
            and i + 1 < len(args)
        ):
            target = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1
    args = positional

    if not args:
        _clone_usage(error=True)
        return 1

    UI.header("Otaman Clone")

    source = args[0]
    UI.kv("Source", source)
    if target:
        UI.kv("Target", target)
    print()

    script_args = [source]
    if target:
        script_args.extend(["--target", target])

    result = run_script("clone-project.py", *script_args, capture=True, stream_stderr=True)

    import json

    try:
        report = json.loads(result.stdout)
    except (json.JSONDecodeError, ValueError):
        if result.returncode != 0:
            UI.error(result.stderr or result.stdout or "Clone failed")
        else:
            print(result.stdout)
        return result.returncode

    # Display results
    cloned = report.get("cloned", [])
    skipped = report.get("skipped", [])
    failed = report.get("failed", [])

    if cloned:
        UI.subheader(f"Cloned ({len(cloned)}):")
        for name in cloned:
            UI.ok(name)
    if skipped:
        UI.subheader(f"Already existed ({len(skipped)}):")
        for name in skipped:
            UI.info(name)
    if failed:
        UI.subheader(f"Failed ({len(failed)}):")
        for f_ in failed:
            UI.error(f"{f_['name']}: {f_.get('error', 'unknown')}")

    # Doctor summary
    doctor = report.get("doctor", {})
    if doctor:
        p, w, f_ = doctor.get("passed", 0), doctor.get("warned", 0), doctor.get("failed", 0)
        print()
        if f_ == 0:
            UI.ok(f"Environment: {p} checks passed, {w} warnings")
        else:
            UI.warn(
                f"Environment: {p} passed, {w} warnings, {f_} failed "
                f"— run otaman doctor for details"
            )

    maestro_dir = report.get("maestro_dir", "")
    print()
    UI.kv("Otaman folder", maestro_dir)
    UI.muted("Next: launch agents or run otaman doctor for full environment check")

    return 1 if failed else 0


def _launcher_usage(*, error: bool) -> int:
    """Usage for `otaman launcher`. `error=False` is a help REQUEST (exit 0);
    `error=True` is a missing argument (exit 1)."""
    if error:
        UI.error("subcommand or target folder required")
    UI.muted("Usage:")
    UI.muted("  otaman launcher list                    -- show registered launchers")
    UI.muted("  otaman launcher refresh [--dry-run]     -- git pull + otaman init for each")
    UI.muted("  otaman launcher add <path>              -- register manually")
    UI.muted("  otaman launcher remove <path>           -- unregister")
    UI.muted("  otaman launcher register <path>         -- silent register (hook use)")
    UI.muted("  otaman launcher resolve [--connection N] -- emit launch-time exports")
    UI.muted("  otaman launcher <target> [...flags]      -- scaffold a new launcher folder")
    return 1 if error else 0


def cmd_launcher(args: list[str]) -> int:
    """Launcher management: scaffold, list, add, remove, register.

    Subcommands:
      otaman launcher list              -- show registered launchers
      otaman launcher refresh            -- git pull + otaman init for each
      otaman launcher add <path>         -- register manually
      otaman launcher remove <path>      -- unregister
      otaman launcher register <path>    -- silent register (used by launcher hooks)
      otaman launcher resolve [--connection N]  -- emit launch-time shell exports
      otaman launcher <target> [opts]    -- scaffold a new launcher folder
    """
    # dfs 1.4 at the ACTION level. Measured 2026-12-25: `otaman launcher list --help` ran the action
    # instead of answering, because help was never checked past position 0 —
    # found by sweeping `<verb> <action> --help` after core-agent reported
    # `otaman spec sweep --help` running the full sweep (20261225T174012).
    # `refresh` prints its own usage, which says what it changes.
    if args and args[0].lower() == "refresh":
        from otaman_cli.commands.launcher_refresh import cmd_launcher_refresh

        return cmd_launcher_refresh(args[1:])

    if wants_help(args):
        return _launcher_usage(error=False)

    if not args:
        return _launcher_usage(error=True)

    sub = args[0].lower()

    # dfs 4.1/4.11 (spec-agent 20261225T231509, measured on installed v0.5.26).
    # `otaman launcher <target>` scaffolding a folder is DOCUMENTED, so a plain
    # word is a legitimate target and must still reach the scaffold. A FLAG-shaped
    # token is not: it exited 0 and created a directory literally named
    # `--zzz-not-a-flag` holding launch-settings.yaml and launch.ps1. Checked HERE,
    # where the token becomes a folder name, rather than against the whole verb —
    # each action has its own flags and a flat set refuses the real ones.
    if sub not in _LAUNCHER_ACTIONS and (refusal := _scaffold_refusal(args)):
        UI.error(f"Unknown flag(s) for `otaman launcher`: {', '.join(refusal)}")
        UI.muted("Nothing was scaffolded. A flag-shaped token used to become the")
        UI.muted("TARGET FOLDER NAME, creating a directory named after the typo.")
        _launcher_usage(error=False)
        # 2, not `_launcher_usage(error=True)`'s 1: that code means "missing
        # argument", and an unknown flag is a different refusal. The other four
        # verbs in this sweep exit 2, so a caller can test one value.
        return 2

    # launcher-config-runtime-effect 1.1 / design D1 — the launcher ASKS the CLI.
    #
    # Roman ruled option (c): the generated launcher resolves its config by calling
    # `otaman`, not by parsing YAML itself. That preserves `launch.sh`'s declared
    # dependency set — `otaman` + `tmux`, stated at its line 3 — which exists so the
    # launcher still works when otaman is half-broken, i.e. exactly when agents most
    # need starting. Option (a) as originally written would have traded that for a
    # YAML parser in bash.
    #
    # Lives under the EXISTING `launcher` group rather than as a new top-level verb:
    # program-creation-one-door 2.4 requires the count of spellings to fall, and
    # while a resolver is not a program-creation path, adding a top-level spelling
    # while that is being enforced is the wrong direction.
    if sub == "resolve":
        from otaman_cli.launch_resolve import main as _resolve_main

        return _resolve_main(args[1:])

    # Registry-management subcommands
    if sub in ("list", "add", "remove", "register"):
        try:
            from otaman_cli import _launchers_registry as reg  # type: ignore
        except ImportError as e:
            UI.error(f"Failed to load registry helper: {e}")
            return 1

        if sub != "list" and refuse_unknown_flags(f"launcher {sub}", args[1:]):
            return 2

        if sub == "list":
            entries = reg.list_entries()
            if not entries:
                UI.muted("No launchers registered. They auto-register on first launch, or:")
                UI.muted("  otaman launcher add <path>")
                return 0
            UI.header(f"Registered Launchers ({len(entries)})")
            for entry in entries:
                exists = Path(entry["path"]).is_dir()
                marker = "" if exists else f" {C.RED}[missing]{C.RESET}"
                last_used = entry.get("last_used", "?")
                print(f"  {entry['path']}{marker}")
                UI.muted(f"    last used: {last_used}")
            return 0

        if sub in ("add", "register"):
            if len(args) < 2:
                UI.error("path required")
                UI.muted(f"Usage: otaman launcher {sub} <path>")
                return 1
            path = Path(args[1]).expanduser()
            if sub == "add" and not path.is_dir():
                UI.error(f"Not a directory: {path}")
                return 1
            try:
                was_new, entry = reg.register(path)
            except Exception as e:
                UI.error(f"Failed to register: {e}")
                return 1
            if sub == "register":
                # Silent mode for launcher-hook use; emit nothing on success.
                return 0
            if was_new:
                UI.ok(f"Registered: {entry['path']}")
            else:
                UI.muted(f"Already registered (last_used updated): {entry['path']}")
            return 0

        if sub == "remove":
            if len(args) < 2:
                UI.error("path required")
                UI.muted("Usage: otaman launcher remove <path>")
                return 1
            try:
                removed = reg.unregister(args[1])
            except Exception as e:
                UI.error(f"Failed to unregister: {e}")
                return 1
            if removed:
                UI.ok(f"Unregistered: {args[1]}")
                return 0
            UI.warn(f"Not in registry: {args[1]}")
            return 1

    # Default: scaffold a new launcher folder.
    UI.header("Otaman Launcher Scaffold")
    try:
        result = run_script("scaffold-launcher.py", *args)
        return result.returncode
    except SystemExit as e:
        return int(e.code) if e.code is not None else 1


def cmd_set_agent(args: list[str]) -> int:
    """DEPRECATED: otaman set-agent no longer mutates any file.

    Identity is now resolved from $OTAMAN_AGENT env var or the .otaman
    'agent:' field in the CWD (written by 'otaman init --update').
    This subcommand exits non-zero and prints migration guidance.
    """
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman set-agent <name>")
        UI.muted("  DEPRECATED — no longer mutates global state.")
        return 0

    name = args[0] if args else "<name>"
    print(
        "DEPRECATED: 'otaman set-agent' no longer mutates global state.\n"
        "Identity now resolves from $OTAMAN_AGENT or the .otaman 'agent:' field in CWD.\n"
        "\n"
        "To override identity in the current shell:\n"
        f"  export OTAMAN_AGENT={name}             # direct\n"
        f"  otaman-agent {name}                    "
        "# shell function (install via `otaman init --shell`)\n"
        f"  OTAMAN_AGENT={name} otaman <cmd>       # one-shot\n"
        "\n"
        "To make identity automatic, run from inside a repo whose .otaman has 'agent: <name>'.\n"
        "Run 'otaman init --update' to write agent: fields to all repos.",
        file=sys.stderr,
    )
    return 1


register(
    CommandSpec(
        name="clone",
        handler=cmd_clone,
        help="Clone all repos from otaman config (git URL, SSH, local)",
    )
)
register(
    CommandSpec(
        name="launcher",
        handler=cmd_launcher,
        help="Launcher management: scaffold, list, add, remove, register, resolve",
    )
)
register(
    CommandSpec(
        name="set-agent", handler=cmd_set_agent, help="DEPRECATED: no-op, prints migration guidance"
    )
)
