"""The program-root bound — one home for "nothing is written outside it".

program-creation-one-door 1.1 (design D7) and 1.5. Four flags placed the otaman
folder or platform.yaml anywhere they were told, with no bound:

    otaman scan --otaman-dir <path>                 commands/scan.py
    otaman scan --target <path>                     (alias)
    otaman scan --maestro-dir <path>                # legacy: pre-rebrand alias
    otaman onboard program-init --output-dir <path> onboard/cli.py

D1 named the first of those as the escape hatch it forbids. D7 ruled that they are
BOUNDED rather than removed: two of the three `scan` spellings are documented legacy
aliases, and deleting them breaks callers. A refusal closes the path as completely as
a deletion without the break — the same trade destructive-flag-safety D2 makes when
inverting a shipped default would break callers.

One home because four call sites checking containment four ways is how they drift,
and because 1.5 applies the same bound at the WRITE boundary rather than to a flag.
"""

from __future__ import annotations

from pathlib import Path


def is_within(target: Path, root: Path) -> bool:
    """True when *target* is *root* or lies beneath it, symlinks resolved.

    Both sides are resolved: a `--otaman-dir` naming a symlink into the program
    root is inside it, and one naming a symlink OUT of it is not — the check has to
    agree with where the write actually lands, not with how the path was spelled.
    """
    try:
        target.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def refuse_outside_root(target: Path, root: Path, *, what: str, verb: str) -> list[str] | None:
    """None when *target* is inside *root*; else the refusal lines to print.

    *what* names the thing being placed ("--otaman-dir", "the platform.yaml") and
    *verb* the command, so the message says which flag of which command was refused.

    The refusal NAMES the root it measured against. A bare "outside the program
    root" leaves the operator guessing which root the command had in mind, and on
    2026-12-11 the whole defect was a write landing at a root nobody intended — so
    the root is the one fact the message cannot omit.
    """
    if is_within(target, root):
        return None
    return [
        f"{verb}: {what} resolves outside the program root — refused.",
        f"  asked for:    {target.resolve()}",
        f"  program root: {root.resolve()}",
        "  The otaman folder is created under the program root by convention; a",
        "  path elsewhere is a migration, not a creation (pcod D1/D7).",
    ]
