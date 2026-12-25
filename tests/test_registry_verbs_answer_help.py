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


# ------------------------------------------------- the whole-corpus sweep


#: Verbs measured 2026-12-25 as answering `--help` with "Unknown <verb> action",
#: i.e. the flag became the action name. The first three were fixed in #357; the
#: rest were found by sweeping all 72 registered verbs in a sandbox afterwards,
#: which is the step that should have come first.
MEASURED_BROKEN = [
    "outcome",
    "persona",
    "solution",
    "connection",
    "hitl",
    "project",
    "watchdog",
]


@pytest.mark.parametrize("verb", MEASURED_BROKEN)
def test_every_verb_measured_broken_now_answers_help(verb: str) -> None:
    """Each of the seven, by name, so a regression names the verb it hit.

    Driven through the registry's own handler rather than a subprocess: the point
    is that the dispatcher does not read `--help` as an action, which is a
    dispatch-level fact.
    """
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = _cmd(verb)(["--help"])
    out = buf.getvalue()
    assert rc == 0, f"`otaman {verb} --help` returned {rc}"
    assert "Unknown" not in out or "action" not in out, (
        f"`--help` is still read as an action by {verb}: {out!r}"
    )


class _Prompted(Exception):
    """Raised when a handler tries to read stdin while answering `--help`."""


def test_no_verb_reads_help_as_an_action() -> None:
    """The corpus guard: a NEW verb with this defect fails here.

    The seven above were each found one at a time — three by a design spike that
    happened to touch them, four by the sweep that should have run first. This is
    that sweep, kept. It asks every registered verb, so the eighth instance fails
    a test instead of waiting for someone to type `--help` in anger.

    Verbs whose handler needs a real program or a network call are skipped by
    exception rather than by an allowlist — an allowlist is how a verb opts out of
    a guard permanently.

    THAT WAS WORSE THAN AN ALLOWLIST and this file is the correction. The original
    `except BaseException: continue` excused a verb silently, with no count, so
    nobody could see what the sweep had stopped covering. Measured 2026-12-25: 67
    verbs answered and **5 were skipped**, of which

      * 4 were `SystemExit` from argparse answering help correctly — false skips
        the sweep should have counted as passes, and
      * 1 was `presale`, which reached `input("  Project name: ")`. On a TTY
        `otaman presale --help` BLOCKED INDEFINITELY (exit 124 against an 8s cap);
        with stdin closed it died on an unhandled EOFError.

    So the invisible allowlist was hiding the single worst instance of the defect
    this whole sweep exists to catch, for as long as the sweep has existed. An
    exception-skip is a guard that reports "pass" for a verb it could not test.

    Now: SystemExit is a pass if help was printed, reading stdin is a FAILURE
    (help must never reach a prompt), and everything else is skipped BY NAME with
    the roster pinned, so the next silent exclusion fails this test.
    """
    import io
    import sys
    from contextlib import redirect_stderr, redirect_stdout

    import otaman_cli.main  # noqa: F401
    from otaman_cli import commands

    #: Verbs the sweep genuinely cannot exercise in-process, pinned BY NAME so the
    #: set can only shrink. A new entry needs a reason written here.
    #:
    #: All twelve raise `RootResolutionError`: they resolve a program root before
    #: they look at their arguments, and the suite's sandbox is not a full program.
    #: That is a real limitation of THIS test, not an exemption for the verb —
    #: each one still answers `--help` correctly against a real program, measured
    #: 2026-12-25 (67 of 72 verbs answered; the five that did not were four
    #: argparse SystemExits and `presale`, fixed in this change).
    #:
    #: The follow-up that would empty this set is giving the sweep a tmp program
    #: fixture so root resolution succeeds. Until then they are listed, because a
    #: named gap is auditable and `except BaseException: continue` was not.
    cannot_exercise: frozenset[str] = frozenset(
        {
            "ack",
            "assign",
            "check",
            "complete",
            "compliance",
            "gate",
            "iam",
            "notify-change",
            "read",
            "status",
            "validate-messages",
            "whoami",
        }
    )

    class _RefusingStdin(io.StringIO):
        """Any read is the finding: a help path must never reach a prompt."""

        def readline(self, *args, **kwargs):
            raise _Prompted()

        def read(self, *args, **kwargs):
            raise _Prompted()

    offenders: list[str] = []
    prompted: list[str] = []
    skipped: dict[str, str] = {}
    real_stdin = sys.stdin
    try:
        for verb in sorted(commands.registered_names()):
            spec = commands.get(verb)
            buf = io.StringIO()
            sys.stdin = _RefusingStdin()
            try:
                with redirect_stdout(buf), redirect_stderr(buf):
                    spec.handler(["--help"])
            except _Prompted:
                prompted.append(verb)
                continue
            except SystemExit:
                pass  # argparse answers help by exiting; the output check still applies
            except Exception as exc:  # noqa: BLE001 - needs a program or a network call
                skipped[verb] = type(exc).__name__
                continue
            finally:
                sys.stdin = real_stdin
            out = buf.getvalue()
            if "Unknown" in out and "action" in out and "--help" in out:
                offenders.append(verb)
    finally:
        sys.stdin = real_stdin

    assert not prompted, (
        "these verbs PROMPT on `--help`, which blocks forever on a TTY: "
        + ", ".join(prompted)
        + " — consult `wants_help` before any input() (dfs 1.1/1.4)"
    )
    assert not offenders, (
        "these verbs read `--help` as an action name: "
        + ", ".join(offenders)
        + " — `wants_help` is the single home for this (dfs 1.1/1.4)"
    )
    assert set(skipped) <= cannot_exercise, (
        "the sweep silently stopped covering these verbs: "
        + ", ".join(f"{v} ({e})" for v, e in sorted(skipped.items()))
        + " — an uncounted skip is an invisible allowlist; add a reason or fix the verb"
    )
