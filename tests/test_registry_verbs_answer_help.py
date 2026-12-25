"""The registry verbs answer `--help` and refuse what they cannot parse.

Measured 2026-12-25 while grounding four NEW registry-verb design spikes (risk,
assumption, flow, process) against the three that exist. The pattern they would
have been designed against was broken at both levels:

    otaman outcome --help    -> "Unknown outcome action: --help"
    otaman outcome -h        -> "Unknown outcome action: -h"
    otaman outcome help      -> "Unknown outcome action: help"
      ... and the same nine failures across persona and solution.

    otaman outcome add --help
      -> WARN: Unrecognised arguments ignored: ['--help']   ... and PROCEEDED

That second one is the `otaman cleanup --help` shape: help asked for, flag
silently dropped, command runs anyway. It was stopped only by a role check, which
is luck rather than a guard — `outcome add` writes a registry.

destructive-flag-safety 1.1/1.4 ruled both halves and gave each a single home:
`wants_help` wins over every argument shape, and `unknown_flags` REFUSES rather
than warning. A warning the operator may not read, before a registry write, is
not a refusal.
"""

from __future__ import annotations

import pytest

VERBS = ["outcome", "persona", "solution"]
HELP_FORMS = ["--help", "-h", "help"]


def _cmd(verb: str):
    import otaman_cli.main  # noqa: F401
    from otaman_cli import commands

    spec = commands.get(verb)
    assert spec is not None, f"{verb} is not registered"
    return spec.handler


# ------------------------------------------------------------- help answers


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("form", HELP_FORMS)
def test_help_is_answered_not_treated_as_an_action(verb: str, form: str, capsys) -> None:
    rc = _cmd(verb)([form])
    out = capsys.readouterr().out
    assert rc == 0, f"`otaman {verb} {form}` returned {rc}, not 0"
    assert f"Unknown {verb} action" not in out, f"`{form}` was read as an action name: {out!r}"
    assert f"otaman {verb} <action>" in out, out


@pytest.mark.parametrize("verb", VERBS)
def test_help_after_an_action_wins_over_the_action(verb: str, capsys) -> None:
    """The `cleanup --help` shape: help asked for AFTER a positional.

    This is the one that proceeded — warning that it had ignored `--help` and
    then running the action anyway.
    """
    rc = _cmd(verb)(["list", "--help"])
    out = capsys.readouterr().out
    assert rc == 0, f"`otaman {verb} list --help` returned {rc}"
    assert "Unrecognised arguments ignored" not in out, (
        "help was ignored rather than answered:\n" + out
    )


def test_help_does_not_reach_a_registry_write(capsys) -> None:
    """`outcome add --help` must not attempt the write at all.

    Previously it warned and proceeded into `add`, which is blocked only by a
    role check — a guard that happens to be there, not one placed for this.
    """
    rc = _cmd("outcome")(["add", "--help"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "requires role" not in out, (
        "help still reached the action, and only the role check stopped it:\n" + out
    )


# -------------------------------------------------------- refusing the rest


@pytest.mark.parametrize("verb", VERBS)
def test_an_unparsed_flag_is_refused_not_warned(verb: str, capsys) -> None:
    """dfs 1.1: a token the parser does not know is REFUSED.

    Warned-and-continued is the shape that let `cleanup --dryrun` archive for
    real while the operator believed they had asked for a preview.
    """
    rc = _cmd(verb)(["list", "--bogus"])
    out = capsys.readouterr().out
    assert rc == 2, f"`otaman {verb} list --bogus` returned {rc}, not a refusal"
    assert "--bogus" in out, "the refusal does not name the argument"
    assert "ignored" not in out, "the verb still says it IGNORED the argument"


@pytest.mark.parametrize("verb", VERBS)
def test_a_bare_verb_still_prints_usage(verb: str, capsys) -> None:
    """Unchanged behaviour: no action is a usage error, not a help request."""
    rc = _cmd(verb)([])
    assert rc == 1
    assert f"otaman {verb} <action>" in capsys.readouterr().out


@pytest.mark.parametrize("verb", VERBS)
def test_an_unknown_ACTION_is_still_refused_by_name(verb: str, capsys) -> None:
    """The original behaviour must survive: a wrong action still says so.

    Fixing help must not turn every mistake into a help dump — "Unknown action"
    names the error, and the available list is how you recover.
    """
    rc = _cmd(verb)(["not-a-real-action"])
    out = capsys.readouterr().out
    assert rc == 2
    assert f"Unknown {verb} action" in out, out


# ------------------------------------------------------------ the one home


@pytest.mark.parametrize("verb", VERBS)
def test_each_verb_consults_the_shared_helpers(verb: str) -> None:
    """A fourth local copy of this rule is how the three drifted apart before.

    `init` had `_unsupported_flags` as a private copy until dfs 1.1 gave the rule
    one home; these three must consume it rather than grow their own.
    """
    import importlib
    import inspect

    mod = importlib.import_module(f"otaman_cli.commands.{verb}")
    src = inspect.getsource(mod)
    assert "wants_help" in src, f"{verb} does not consult wants_help"
    assert "from otaman_cli.commands import" in src and "wants_help" in src
