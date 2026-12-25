"""destructive-flag-safety 3.1 — the write-capable set lives in one place.

The guard is COMPLETENESS, not classification: every verb the CLI registers must
appear in `write_register.REGISTER`, and every name in the register must still be a
registered verb. A new command fails this suite until someone enters it and decides,
by hand, whether it writes.

Deliberately not a detector. An AST pass over the same 71 verbs mis-scored at least
nine of them in both directions (see the module docstring) — `cleanup`, whose entire
subject is deleting bus messages, came back as writing nothing. A guard built on that
would pass while asserting nothing.
"""

from __future__ import annotations

import pytest

from otaman_cli import commands, write_register
from otaman_cli.write_register import REGISTER

# Importing main populates the registry via each command module's `register()` call.
import otaman_cli.main  # noqa: F401  isort:skip

VALID_DEFAULTS = {"preview", "confirms", "acts", "none"}


def test_every_registered_verb_is_in_the_register() -> None:
    missing = sorted(commands.registered_names() - set(REGISTER))
    assert not missing, (
        "these verbs are registered in the CLI but absent from write_register.REGISTER:\n  "
        + "\n  ".join(missing)
        + "\n\nAdd each one with the write profile it actually has. A verb absent from "
        "the register is a verb nobody has decided about — which is the state dfs 3.1 "
        "exists to make impossible."
    )


def test_the_register_names_no_verb_the_cli_does_not_register() -> None:
    """The other direction: a renamed or deleted verb must not rot in the table."""
    stale = sorted(set(REGISTER) - commands.registered_names())
    assert not stale, (
        "these names are in write_register.REGISTER but the CLI no longer registers "
        "them (renamed? removed?):\n  " + "\n  ".join(stale)
    )


@pytest.mark.parametrize("name", sorted(REGISTER))
def test_each_entry_is_well_formed(name: str) -> None:
    entry = REGISTER[name]
    assert entry.default in VALID_DEFAULTS, f"{name}: unknown default {entry.default!r}"
    if entry.default == "none":
        assert not entry.writes, (
            f"{name}: classified read-only but `writes` describes a write "
            f"({entry.writes!r}) — one of the two is wrong"
        )
        assert not entry.affirmative, f"{name}: read-only verbs take no affirmative flag"
    else:
        assert entry.writes, (
            f"{name}: classified {entry.default!r} but `writes` is empty — say what it "
            "writes, so the next reader does not have to re-derive it"
        )
    if entry.default == "preview":
        assert entry.affirmative, (
            f"{name}: a preview-by-default verb must name the flag that makes it act"
        )


def test_the_two_views_partition_the_register() -> None:
    assert write_register.write_capable() | write_register.read_only() == set(REGISTER)
    assert not (write_register.write_capable() & write_register.read_only())


def test_the_affirmative_flag_a_preview_verb_names_is_one_it_parses() -> None:
    """A register entry that names a flag the command does not accept is a lie.

    This is the half that makes the table more than documentation: it reads the
    command module's own source for the flag string, so renaming `--apply` in the
    implementation without updating the register fails here.
    """
    import importlib

    for name, entry in sorted(REGISTER.items()):
        if entry.default != "preview":
            continue
        spec = commands.get(name)
        assert spec is not None, name
        mod = importlib.import_module(spec.handler.__module__)
        src = __import__("inspect").getsource(mod)
        assert f'"{entry.affirmative}"' in src, (
            f"{name}: the register says it acts on {entry.affirmative!r}, but that "
            f"string does not appear in {spec.handler.__module__} — the register and "
            "the implementation disagree about the flag's name"
        )
