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


#: Does this output LOOK like help? A positive check, deliberately — the failure
#: set is unbounded (every way a verb can say "I could not find that") while the
#: success set is small and stable. The exit code does the heavy lifting; this
#: only distinguishes "exited 0 having printed help" from "exited 0 having done
#: the work".
#:
#: It recognises the `otaman <verb> <arg>` usage form as well as the literal
#: words, because three verbs print exactly that and nothing else — `approve`,
#: `credential-helper`, `review` — and a marker list that missed them would be
#: the same phrasing-bound mistake one level down.
_HELP_WORDS = ("usage", "options", "subcommand", "actions:")


def _looks_like_help(verb: str, out: str) -> bool:
    low = out.lower()
    # PRODUCER-SPECIFIC, after core-agent confirmed my own counter-case against
    # their harness (20261226T025314): a requirement phrase fails closed on wording
    # but OPEN on a different producer of the same wording. My #360 guard required
    # "usage" and `sudo` printed its own, so the most dangerous pair in that matrix
    # passed — and the test had executed sudo to get there. Core's `changelog_fragment`
    # had the same exposure through `git`, unreachable but indistinguishable to the
    # oracle; they pinned it by requiring the usage line to name `otaman_core.<module>`.
    #
    # Here the equivalent is requiring OUR name. Measured 2026-12-26: all 72 verbs'
    # help output contains "otaman"; `usage: git` and `usage: sudo` do not. Aliases
    # are why this is not "must name THIS verb" — `iam` prints `otaman whoami` and
    # `routing` prints `otaman accounts`, both correctly.
    if "otaman" not in low:
        return False
    if any(word in low for word in _HELP_WORDS):
        return True
    # `otaman <verb>` followed by a placeholder — the repo's other usage idiom
    marker = f"otaman {verb}"
    index = low.find(marker)
    return index != -1 and any(ch in low[index : index + 120] for ch in "<[|")


class _Prompted(Exception):
    """Raised when a handler tries to read stdin while answering `--help`."""


def test_no_verb_reads_help_as_an_action(tmp_path, monkeypatch) -> None:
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
    #: Verbs the sweep still cannot exercise in-process, pinned BY NAME so the set
    #: can only shrink. Was TWELVE until 2026-12-26; the fixture below brought six
    #: of them in — `ack`, `assign`, `check`, `complete`, `notify-change`, `read`.
    #: These six resolve a root through a path the fixture does not reach, and
    #: chasing each is a separate change.
    #: EMPTY as of 2026-12-26. Was twelve (#366), then six (#376), now none.
    #:
    #: The last six were the ones worth the trouble. Rather than leave them
    #: named-and-unknown I measured them directly against a real program, and all
    #: six RAN THEIR WORK instead of answering help — `status --help` printed the
    #: fleet status, `compliance --help` generated a 76-line audit report. The same
    #: class as `doctor --help` and its 194-line scan, and invisible to this sweep
    #: for as long as the roster held them.
    #:
    #: So: a named skip is auditable and still hid nine defects across two days
    #: (three in #376, six here). Naming is not covering. If an entry ever returns
    #: here, measure the verb directly before trusting the name.
    cannot_exercise: frozenset[str] = frozenset()

    # The twelve that used to be listed here all raised `RootResolutionError`: they
    # resolve a program root before looking at their arguments, and the suite's
    # sandbox is not a full program. #366 pinned them by name and noted that "the
    # follow-up that would empty this set is giving the sweep a tmp program
    # fixture".
    #
    # That follow-up is now load-bearing, not tidiness. Four verbs — `assign`,
    # `notify-change`, `read` and `doctor` — ECHOED `--help` back as a consumed
    # value ("Message not found: --help"), and three of them were IN this roster,
    # so neither the old oracle nor the widened one could see them. A named skip is
    # auditable, which is why #366 was right to name them; it is still a skip, and
    # this one hid real defects for a day.
    program_root = tmp_path / "meta"
    (program_root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (program_root / ".agents" / "status").mkdir(parents=True)
    (program_root / ".agents" / "blocked").mkdir(parents=True)
    (program_root / "platform.yaml").write_text(
        "project: sweep\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setenv("OTAMAN_ROOT", str(program_root))
    import otaman_cli.identity as _identity

    monkeypatch.setattr(_identity, "find_project_root", lambda *a, **k: program_root)
    for _mod in ("bus_messaging", "check", "complete", "blocked"):
        try:
            _m = __import__(f"otaman_cli.commands.{_mod}", fromlist=["x"])
        except Exception:  # noqa: BLE001 - absent module is not this test's subject
            continue
        if hasattr(_m, "find_project_root"):
            monkeypatch.setattr(_m, "find_project_root", lambda *a, **k: program_root)

    class _RefusingStdin(io.StringIO):
        """Any read is the finding: a help path must never reach a prompt."""

        def readline(self, *args, **kwargs):
            raise _Prompted()

        def read(self, *args, **kwargs):
            raise _Prompted()

    not_answered: list[str] = []
    prompted: list[str] = []
    skipped: dict[str, str] = {}
    real_stdin = sys.stdin
    try:
        for verb in sorted(commands.registered_names()):
            spec = commands.get(verb)
            buf = io.StringIO()
            sys.stdin = _RefusingStdin()
            rc: object = None
            try:
                with redirect_stdout(buf), redirect_stderr(buf):
                    rc = spec.handler(["--help"])
            except _Prompted:
                prompted.append(verb)
                continue
            except SystemExit as exc:
                # argparse answers help this way; its code still has to be 0
                rc = exc.code if exc.code is not None else 0
            except Exception as exc:  # noqa: BLE001 - needs a program or a network call
                skipped[verb] = type(exc).__name__
                continue
            finally:
                sys.stdin = real_stdin
            out = buf.getvalue()
            # THE CONTRACT, not a vocabulary. Rewritten 2026-12-26 after the
            # phrasing-bound version let ten verbs through — including `ack`, whose
            # "No message matching '--help'" is the same ECHO shape #376 fixed and
            # whose wording simply was not in the list of four I had "widened" to.
            #
            # Adding phrasings to a phrase list does not change its kind. For writes
            # this file asserts NOTHING WAS WRITTEN; for prompts, NOTHING WAS READ.
            # The equivalent here is: help EXITS 0 and PRINTS HELP. That needs no
            # wording at all and catches every one of the ten.
            if rc not in (0, None):
                not_answered.append(f"{verb}: exit {rc} — {out.strip()[:90]}")
            elif not _looks_like_help(verb, out):
                not_answered.append(f"{verb}: exit 0 but no help — {out.strip()[:90]}")
    finally:
        sys.stdin = real_stdin

    assert not prompted, (
        "these verbs PROMPT on `--help`, which blocks forever on a TTY: "
        + ", ".join(prompted)
        + " — consult `wants_help` before any input() (dfs 1.1/1.4)"
    )
    assert not not_answered, (
        "these verbs do not ANSWER `--help` — the contract is exit 0 plus help "
        "output, and asserting that needs no vocabulary:\n" + "\n".join(not_answered)
    )
    assert set(skipped) <= cannot_exercise, (
        "the sweep silently stopped covering these verbs: "
        + ", ".join(f"{v} ({e})" for v, e in sorted(skipped.items()))
        + " — an uncounted skip is an invisible allowlist; add a reason or fix the verb"
    )


def test_the_help_requirement_REJECTS_another_producers_usage() -> None:
    """The counter-case, pinned.

    cli #360's guard required "usage" in the output. `otaman human remove --help`
    reached a sudo call with an absent mechanism, **sudo printed its own usage**,
    and the requirement was satisfied — by the dangerous path, in a test that had
    executed sudo to get there.

    core-agent confirmed the same exposure in their harness via `git`
    (20261226T025314) and fixed it by requiring their module's name. This is the
    cli equivalent: a help requirement that any process's usage text can satisfy
    is not a requirement on THIS program.
    """
    assert not _looks_like_help("human", "usage: sudo -h | -K | -k | -V")
    assert not _looks_like_help("send", "usage: git [-v | --version] [-C <path>]")
    assert not _looks_like_help("send", "error: unable to read --zzz")
    # and ours still passes, including the alias form
    assert _looks_like_help("send", "Usage: otaman send <to> --subject S --body B")
    assert _looks_like_help("iam", "[i] Usage: otaman whoami"), (
        "an alias prints its canonical verb's usage — `iam` -> `otaman whoami`"
    )
