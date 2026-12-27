"""`otaman harness-credentials` — the launcher's credential call site (hcc 3.1-3.3).

`platform.yaml` declares which credentials a program's HARNESS needs, under the
key core owns (`otaman_core.spawn.OTAMAN_HARNESS_CREDENTIALS_KEY`). Something has
to turn that declaration into environment variables at launch, and the launcher is
a generated shell script whose only invocations may be `otaman`, `tmux` and POSIX
coreutils (hcc 3.1). So the resolution happens HERE and the launcher evals the
result.

    eval "$(otaman harness-credentials export)"

Why an `eval` of `export` lines rather than a file: a resolved credential value
must never be persisted (the connections-layer contract, and the rule every
hand-rolled askpass shim has broken). A temp file would be exactly that, however
briefly. The value's only carrier is the subshell's stdout, which dies with the
command substitution.

The same discipline as `credential-helper`: resolved at invocation, never logged,
never echoed back, never written to a file.

THREE PROPERTIES THIS SURFACE OWES ITS CALLER:

* **Only the DECLARED credentials** (hcc 3.2). The cascade holds everything the
  tenant has; exporting all of it would hand a harness every key on the machine
  because someone added one to a shared `secrets.env`. The declaration is the
  allow-list, and `parse_harness_credentials` is its single parser — restating
  the key or re-deriving the list here would be the duplicate hcc 5.1 forbids.

* **An unresolvable credential NAMES ITSELF and fails** (hcc 3.3). Not a warning,
  not a partial export: a harness started without a credential it declared is the
  silent-degrade this change exists to prevent, and it fails at the first API call
  with an error that points nowhere near the cause.

* **Nothing on stdout but shell.** stdout is `eval`'d. A stray diagnostic there is
  executed by the caller's shell, so every human-facing line goes to stderr —
  which is also why a failure prints NO export lines at all rather than the ones it
  managed: a partial eval would export some and silently omit others.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

from otaman_cli.commands import CommandSpec, register, strip_flag_values, unknown_flags, wants_help
from otaman_cli.identity import (
    _is_program_root,
    find_project_root,
    not_in_project_message,
)
from otaman_cli.ui import UI

#: Subcommands. `export` is the launcher's; `list` is for an operator who wants to
#: see WHICH credentials a program declares without resolving any of them.
_ACTIONS = ("export", "list")


#: Human-facing output for the EXPORT path goes to stderr, deliberately, and NOT
#: through `UI`.
#:
#: `UI.error`/`UI.muted` print to STDOUT (ui.py:82), and the launcher captures this
#: verb's stdout into a command substitution it intends to `eval`. A refusal
#: printed through UI would therefore be swallowed into `$_exports` and the
#: operator would see nothing at all — found by the test asserting the refusal
#: names the credential, which read an empty stderr.
#:
#: `list` still uses UI/stdout: there, the names ARE the output.
def _say(line: str = "") -> None:
    print(line, file=sys.stderr)


def _usage(*, error: bool = False) -> None:
    emit = UI.error if error else UI.info
    emit("Usage: otaman harness-credentials <export|list>")
    UI.muted("  export   emit `export NAME=...` lines for the declared credentials,")
    UI.muted("           resolved at invocation. Intended for:")
    UI.muted('             eval "$(otaman harness-credentials export)"')
    UI.muted("  list     print the declared NAMES only — resolves nothing.")
    UI.muted("")
    UI.muted("  Values are never logged, never echoed and never written to a file.")


def _declared_names(root: Path) -> tuple[list[str], str | None]:
    """``(names, error)`` — the declaration, parsed by core's single parser."""
    try:
        import yaml
    except ImportError:  # pragma: no cover - pyyaml is a hard dependency
        return [], "PyYAML required"
    try:
        from otaman_core.harness_credentials import parse_harness_credentials
    except ImportError:
        return [], "otaman-core does not ship harness-credential parsing (upgrade core)"

    config_path = root / "platform.yaml"
    if not config_path.is_file():
        return [], f"no platform.yaml at {config_path}"
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - a malformed file is the operator's to fix
        return [], f"platform.yaml could not be parsed: {type(exc).__name__}"
    if not isinstance(config, dict):
        return [], "platform.yaml is not a mapping"
    try:
        declared = parse_harness_credentials(config)
    except Exception as exc:  # noqa: BLE001 - core's refusals name the offending entry
        return [], str(exc)
    return list(declared.names), None


#: A sentinel distinct from None: None means "no override given, resolve from cwd",
#: while this means "an override was given and is unusable" — which must refuse
#: rather than silently fall back to cwd resolution, since falling back is exactly
#: the shadowing this option exists to avoid.
_BAD_ROOT = Path("\x00bad-root")

_VALUE_FLAGS = frozenset({"--otaman-root"})
_KNOWN_FLAGS = frozenset({"--otaman-root"})


def _usage_to_stderr() -> None:
    """`_usage` writes to stdout via UI; under `$(...)` that lands in the captured
    exports. Every refusal path needs the usage on stderr instead."""
    _say("    Usage: otaman harness-credentials <export|list> [--otaman-root <path>]")
    _say("      export   emit `export NAME=...` for the declared credentials")
    _say("      list     print the declared NAMES only — resolves nothing")


def _take_root_override(args: list[str]) -> tuple[Path | None, list[str]]:
    """Pull `--otaman-root <path>` out of *args*, returning it and the remainder.

    hcc 6.1 defect 1. `launch.sh` already resolves the otaman root itself
    (`_OTAMAN_ROOT`, line 135) and passes it explicitly to `otaman launcher
    resolve --otaman-root`. This verb had no such option, so it fell back to
    cwd-based resolution — and `launch.sh` lives in `launcher/`, beside the
    self-contained platform.yaml copy that does not carry the declaration. The
    launcher could therefore export nothing, silently, at rc=0.

    Returns `(None, args)` when absent, `(_BAD_ROOT, args)` when present and
    unusable.
    """
    out: list[str] = []
    root: Path | None = None
    i = 0
    while i < len(args):
        if args[i] == "--otaman-root":
            if i + 1 >= len(args):
                _say("[!] --otaman-root needs a path.")
                return _BAD_ROOT, args
            raw = args[i + 1]
            if not raw.strip():
                # `Path("")` is `.`, so an empty value would silently resolve the
                # CURRENT DIRECTORY — the precise failure this option exists to
                # remove. Refuse it rather than resolve something plausible.
                _say("[!] --otaman-root was given an empty value.")
                _say("    Nothing was exported.")
                return _BAD_ROOT, args
            candidate = Path(raw).expanduser()
            if not candidate.is_dir():
                _say(f"[!] --otaman-root is not a directory: {candidate}")
                _say("    Nothing was exported.")
                return _BAD_ROOT, args
            root = candidate.resolve()
            i += 2
            continue
        out.append(args[i])
        i += 1
    return root, out


def cmd_harness_credentials(args: list[str]) -> int:
    if wants_help(args):
        _usage()
        return 0

    rest = strip_flag_values(args, _VALUE_FLAGS)
    if unknown := unknown_flags(rest, _KNOWN_FLAGS):
        _say(f"[!] Unknown flag(s) for `otaman harness-credentials`: {', '.join(unknown)}")
        _say("    This verb takes a subcommand and `--otaman-root <path>`.")
        _usage_to_stderr()
        return 2

    root_override, args = _take_root_override(args)
    if root_override is _BAD_ROOT:
        return 2

    action = args[0] if args else ""
    if action not in _ACTIONS:
        _say(f"[!] Unknown subcommand: {action!r}" if action else "[!] A subcommand is required")
        _usage_to_stderr()
        return 2

    if root_override is not None:
        root = root_override
    else:
        root = find_project_root()
        if not root:
            _say(f"[!] {not_in_project_message()}")
            return 1

        # hcc 6.1 defect 1 (spec-agent 20261227T094947). `init` copies platform.yaml
        # into `launcher/` deliberately, so the folder is self-contained
        # (generator.py:138 — otaman-init-dev-scaffold amendment #1). Resolution
        # walks up for a platform.yaml and does NOT check that the one it finds is a
        # PROGRAM root, so from `launcher/` it stops at the copy:
        #
        #   cwd = <program>/            -> OTAMAN_E2E_PROBE          correct
        #   cwd = <program>/launcher/   -> "No harness credentials"   rc=0, WRONG
        #
        # The copy carries no `harness_credentials`, so a program that declares one
        # reports declaring nothing — true about the file, false about the program,
        # and rc=0 either way. That is `no-silent-success` on the directory an
        # operator is most likely to be standing in.
        #
        # `_is_program_root` ALREADY answers this correctly (False for the copy,
        # True for the real meta — measured), the resolution chain simply never
        # consults it. Fixing the chain is core's call and is reported separately;
        # refusing here converts a silent wrong answer into a loud one for every
        # manual invocation, and the launcher no longer depends on cwd at all
        # because it now passes `--otaman-root` explicitly.
        if not _is_program_root(root):
            _say(f"[!] Resolved {root}, which is not a program root.")
            _say("    It has a platform.yaml but no `.agents/` bus beside it — most")
            _say("    likely the self-contained copy `init` writes into `launcher/`.")
            _say("    That copy does not carry the harness-credential declaration, so")
            _say("    continuing would report NOTHING DECLARED for a program that")
            _say("    declares one. Nothing was exported.")
            _say("    Run from the otaman root, or pass --otaman-root <path>.")
            return 2

    names, err = _declared_names(root)
    if err:
        _say(f"[!] Cannot read the harness-credential declaration: {err}")
        _say("    Nothing was exported.")
        return 2

    if action == "list":
        if not names:
            # A diagnostic, not output: `list`'s stdout must carry names only, so a
            # caller can read it without filtering prose.
            _say("No harness credentials are declared in platform.yaml.")
            return 0
        for name in names:
            print(name)
        return 0

    # --- export ---------------------------------------------------------
    # An empty declaration is SUCCESS with no output: a program that needs no
    # harness credentials must not make its launcher fail, and `eval ""` is a
    # no-op. This is the common case and it has to stay quiet.
    if not names:
        return 0

    from otaman_core._secrets import resolve_cascade

    resolved: dict[str, str] = {}
    missing: list[str] = []
    for name in names:
        try:
            # `home` IS NAMED, not inherited. Passing nothing resolves against the
            # invoking process's `$HOME`, which is already correct here — the
            # launcher spawns the harness as the INVOKING USER, so that user's
            # tenant layer is the one the harness can actually read.
            #
            # Named anyway because the omission could not be distinguished from an
            # oversight. runner-agent reconciled this across both halves
            # (20261227T084753): core proposed both paths name the SAME home;
            # measured, they must NOT — Path A spawns as the invoker, Path B as the
            # daemon user, so each must resolve against the home of the user who
            # will RUN the spawned process. The paths diverging when those users
            # differ is the resolution being faithful, not broken.
            #
            # runner made their side explicit in the same way (PR #98,
            # `daemon_home = Path.home()`), so both repos now state the choice
            # rather than inheriting it.
            value = resolve_cascade(name, maestro_root=root, home=Path.home())
        except Exception as exc:  # noqa: BLE001 - a backend failure is unresolved
            _say(f"[!] {name}: resolution failed ({type(exc).__name__})")
            missing.append(name)
            continue
        if value is None or value == "":
            missing.append(name)
        else:
            resolved[name] = value

    # hcc 3.3 — name them, export NOTHING, exit non-zero. Deliberately all-or-
    # nothing: a partial export starts a harness that is missing exactly the
    # credential it declared, and the failure then surfaces at the first API call
    # with an error pointing nowhere near this declaration.
    if missing:
        _say("[!] Declared harness credential(s) could not be resolved:")
        for name in missing:
            _say(f"      - {name}")
        _say("    Resolution order is program -> org -> tenant `secrets.env`.")
        _say("    `otaman harness-credentials list` shows what is declared;")
        _say("    `otaman doctor` reports which cascade layers exist.")
        _say("    NOTHING was exported and no harness should be started.")
        return 1

    # shlex.quote, not f"'{value}'": a value containing a quote would otherwise
    # break out of the string and be eval'd as shell by the caller.
    for name, value in resolved.items():
        print(f"export {name}={shlex.quote(value)}")
    return 0


register(
    CommandSpec(
        name="harness-credentials",
        handler=cmd_harness_credentials,
        help="Resolve the harness credentials platform.yaml declares (for the launcher)",
    )
)
