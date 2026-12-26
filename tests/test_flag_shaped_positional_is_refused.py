"""A flag-shaped token must not be consumed as a verb's POSITIONAL argument.

dfs 4.1, measured by spec-agent against the INSTALLED v0.5.26 build
(20261225T231509): of 54 write-capable verbs probed with
`otaman <verb> --zzz-not-a-flag`, four exited 0 and two of them WROTE.

    blocked        rc=0, 2 files   "[+] Registered blocked task: --zzz-not-a-flag"
    launcher       rc=0, 2 files   created a DIRECTORY named `--zzz-not-a-flag`
    retrospective  rc=0, 0 files   printed "Project: --zzz-not-a-flag"
    team           rc=0, 0 files   took it as a team name

ONE root cause, not four: the leading `--` is never tested for flag-shape, so the
token goes straight into the slot for a task name / folder / project / team. The
verb does not "reject an unknown flag" because it never sees a flag at all. The
two that wrote nothing did so only because there was nothing to write.

`presale` is here too, from 4.10: it did not merely accept the token, it HUNG on
it (rc=124 at a 20s cap) — the unknown flag fell through to the same interactive
block that #366 fixed for `--help` only. Refusing the flag bounds it.

Each verb's help guard already existed. Help was fixed; every other flag-shaped
token still walked in, which is why this is a separate requirement from 1.1.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

#: (verb, the positional it was swallowed into) — all five, from the 4.1 report.
OFFENDERS = [
    ("blocked", "a blocked-entry title"),
    ("launcher", "a target folder name"),
    ("retrospective", "a project code"),
    ("team", "a feature description"),
    ("presale", "a project name (and it hung)"),
]


def _handler(verb: str):
    from otaman_cli import commands

    spec = commands.get(verb)
    assert spec is not None, f"{verb} is not registered"
    return spec.handler


class _Prompted(Exception):
    """The verb reached input() — 4.10's failure mode."""


class _RefusingStdin(io.StringIO):
    def readline(self, *a, **k):
        raise _Prompted()

    def read(self, *a, **k):
        raise _Prompted()


def _run(verb: str, argv: list[str], monkeypatch) -> tuple[object, str]:
    monkeypatch.setattr("sys.stdin", _RefusingStdin())
    buf = io.StringIO()
    try:
        with redirect_stdout(buf), redirect_stderr(buf):
            rc = _handler(verb)(argv)
    except SystemExit as e:
        rc = e.code
    return rc, buf.getvalue()


@pytest.mark.parametrize(("verb", "slot"), OFFENDERS, ids=[v for v, _ in OFFENDERS])
def test_a_flag_shaped_token_is_REFUSED_not_taken_as_a_positional(verb, slot, monkeypatch):
    rc, out = _run(verb, ["--zzz-not-a-flag"], monkeypatch)
    assert rc not in (0, None), (
        f"`otaman {verb} --zzz-not-a-flag` exited {rc!r}; dfs 1.4 makes an "
        f"unrecognised token an error, and this one became {slot}"
    )
    assert "--zzz-not-a-flag" in out, (
        "the refusal must NAME the flag — 1.4's naming clause. Output:\n" + out[:300]
    )
    assert "Unknown flag" in out, out[:300]


@pytest.mark.parametrize(("verb", "slot"), OFFENDERS, ids=[v for v, _ in OFFENDERS])
def test_it_does_not_PROMPT_on_a_flag_shaped_token(verb, slot, monkeypatch):
    """4.10. A write-capable verb that hangs cannot be gated by an exit code at all.

    stdin is a reader that RAISES rather than one returning EOF: EOF lets a
    handler proceed on an empty answer and look fine.
    """
    try:
        _run(verb, ["--zzz-not-a-flag"], monkeypatch)
    except _Prompted:  # pragma: no cover - the defect
        pytest.fail(
            f"`otaman {verb} --zzz-not-a-flag` reached input(); on a TTY it blocks "
            "forever, and a blocked session reports itself as working"
        )


def test_the_legitimate_forms_still_work(monkeypatch):
    """The guard must not refuse the flags these verbs really take.

    `launcher <target>` scaffolding a folder is DOCUMENTED behaviour, so a plain
    word must still reach it — only the flag-shaped case is refused.
    """
    rc, out = _run("blocked", ["--help"], monkeypatch)
    assert rc == 0 and "Unknown flag" not in out, out[:200]
    rc, out = _run("launcher", ["--help"], monkeypatch)
    assert rc == 0 and "Unknown flag" not in out, out[:200]
    rc, out = _run("team", ["-d", "details", "--help"], monkeypatch)
    assert "Unknown flag" not in out, "a known value-flag's VALUE was read as a flag"


# ------------------------------------------------- dfs 4.9, the naming clause

#: Verbs whose refusal must NAME the unrecognised flag (1.4's naming clause).
#: Measured 2026-12-26: before this change only `presale` did, and
#: `notify-change` named it in the WRONG category ("change directory not found:
#: .../--zzz-not-a-flag"), which reads as a path problem rather than a typo.
NAMES_THE_FLAG = [
    "blocked",
    "launcher",
    "retrospective",
    "team",
    "presale",
    "human",
    "ratify",
    "propose",
    # Added 2026-12-26 — the last cli holdout, found by RE-RUNNING dfs 4.1 across
    # all 54 write-capable verbs rather than trusting the class was closed. That
    # re-run is the habit the help retraction bought: I had claimed this class
    # closed from a green suite too. Result — no verb WROTE, none exited 0, none
    # hung; only naming was left, in this verb and bridge-agent's three.
    "notify-change",
]


@pytest.mark.parametrize("verb", NAMES_THE_FLAG)
def test_the_refusal_NAMES_the_unrecognised_flag(verb, monkeypatch):
    """dfs 4.9. Exiting non-zero is not enough — 1.4 requires the flag be named.

    `human` printed only its usage and `ratify` said "ratify requires a change
    name", which is true and indistinguishable from a typo: the operator cannot
    tell whether they forgot an argument or misspelled a flag.
    """
    rc, out = _run(verb, ["--zzz-not-a-flag"], monkeypatch)
    assert rc not in (0, None), f"{verb} exited {rc!r}"
    assert "--zzz-not-a-flag" in out, (
        f"`otaman {verb}` refuses without naming the flag:\n{out[:260]}"
    )
    assert "Unknown flag" in out, (
        f"{verb} mentions the token but not as an unknown FLAG — naming it in the "
        f"wrong category is what `notify-change` does:\n{out[:260]}"
    )


def test_propose_derives_its_known_flags_rather_than_listing_them():
    """`propose`'s section flags come from core's SCR template, so a hardcoded set
    would go stale the moment core adds a section.

    The guard checks the REMAINDER the three parsers hand back, which is the
    unknown set by construction. This asserts that mechanism directly rather than
    by running the verb: a propose with a real TITLE resolves a program root, and
    on this box the repo's `.otaman` marker beats `OTAMAN_ROOT`, so even
    `isolate_bus` lands on the live program (CLAUDE.md records that ordering —
    marker, then env, then walk-up). Core's test sentinel refused it, correctly,
    twice while I was writing this.

    Testing the parsers is also the stronger assertion: it pins that the real
    flags are CONSUMED, which is why the remainder can be trusted as "unknown".
    """
    from otaman_cli.commands import unknown_flags
    from otaman_cli.commands.propose_team import (
        _parse_authorizes,
        _parse_desc,
        _parse_sections,
    )

    argv = [
        "a title",
        "-d",
        "details",
        "--authorizes",
        "floor:x",
        "--problem",
        "p",
        "--evidence",
        "e",
        "--evidence-level",
        "measured",
    ]
    _, rest = _parse_desc(argv)
    _, rest = _parse_authorizes(rest)
    _, _, rest = _parse_sections(rest)

    assert unknown_flags(rest, frozenset()) == [], (
        f"a REAL flag survived the parse chain and would be refused: {rest}"
    )
    assert rest == ["a title"], f"the title should be all that remains: {rest}"

    # and a typo DOES survive, which is what makes the remainder a usable oracle
    _, rest = _parse_desc(["a title", "--problemm", "p"])
    _, rest = _parse_authorizes(rest)
    _, _, rest = _parse_sections(rest)
    assert unknown_flags(rest, frozenset()) == ["--problemm"], rest


# ------------------------- dfs 4.9, the five argparse-delegating verbs


#: Verbs that forward to an argparse script of this repo's own. argparse reports
#: an unrecognised option only when the parse reaches it; with a REQUIRED
#: subparser the "arguments are required" error fires first and the flag is never
#: named. Measured 2026-12-26: all five exited non-zero, wrote nothing, and left
#: the operator to spot the typo.
DELEGATING = ["accounts", "models", "mcp-config", "onboard", "routing"]


@pytest.mark.parametrize("verb", DELEGATING)
def test_a_delegating_verb_also_names_the_flag(verb, monkeypatch):
    rc, out = _run(verb, ["--zzz-not-a-flag"], monkeypatch)
    assert rc not in (0, None), f"{verb} exited {rc!r}"
    assert "--zzz-not-a-flag" in out, (
        f"`otaman {verb}` refuses without naming the flag:\n{out[-300:]}"
    )


def test_the_known_set_is_DERIVED_from_the_parser_not_listed():
    """A hand-written set beside an argparse definition is two descriptions of one
    thing, and the one that is not executed goes stale — which is how `launcher
    resolve --otaman-root` came to be refused by its own guard in cli #372.

    Walking `action.choices` must reach SUBPARSER options too, or
    `accounts add --config-dir` would be refused as unknown.
    """
    import argparse

    from otaman_core.argparse_flags import known_options, unknown_argparse_flags

    parser = argparse.ArgumentParser(prog="demo")
    parser.add_argument("--settings")
    subs = parser.add_subparsers(dest="subcommand", required=True)
    add = subs.add_parser("add")
    add.add_argument("name")
    add.add_argument("--config-dir")

    known = known_options(parser)
    assert "--settings" in known
    assert "--config-dir" in known, "subparser options were not reached"
    assert unknown_argparse_flags(parser, ["add", "n", "--config-dir", "/x"]) == []
    assert unknown_argparse_flags(parser, ["--zzz"]) == ["--zzz"]
    assert unknown_argparse_flags(parser, ["-5"]) == [], "a negative number is not a flag"


@pytest.mark.parametrize(
    ("verb", "argv"),
    [
        ("models", []),
        ("onboard", ["whoami"]),
        ("onboard", ["add-user", "--help"]),
    ],
    ids=lambda v: " ".join(v) if isinstance(v, list) else v,
)
def test_the_delegating_verbs_real_forms_are_not_refused(verb, argv, monkeypatch):
    """The guard must not refuse a flag the script really takes.

    Limited to forms that do NOT resolve a program root. `accounts list`,
    `accounts add ...` and `routing list` do, and from inside this checkout the
    `.otaman` marker beats `OTAMAN_ROOT`, so even `isolate_bus` lands on the live
    program and core's sentinel refuses — correctly. Their real-form coverage
    lives in tests/test_accounts.py, which drives `add_account` against a
    tmp settings file rather than through the verb.

    What this file still owes 4.9 is the REFUSAL, and that is asserted above: the
    unknown-flag check runs BEFORE root resolution, which is why those tests need
    no fixture at all.

    Worth recording why the line is drawn here: probing `accounts add demo
    --config-dir /tmp/x` WITHOUT a sandbox created a real `demo` account in
    otaman-meta/launch-settings.yaml while I was checking this list. Removed, and
    the case is gone rather than wrapped in a fixture that cannot contain it.
    """
    _, out = _run(verb, list(argv), monkeypatch)
    assert "unknown flag" not in out.lower(), (
        f"a real form was refused: {verb} {' '.join(argv)}\n{out[-300:]}"
    )


def test_cli_CONSUMES_cores_argparse_flags_rather_than_keeping_a_copy() -> None:
    """Identity, not behaviour — a verbatim copy passes every test above.

    core-agent hosted the helper at my request (core #171, 20261226T011149) after
    bridge-agent pointed out that bridge CANNOT import otaman_cli: cli depends on
    otaman-bridge, so a leaf import would invert the direction just as surely as a
    heavy one. Measured before deleting mine: both functions were byte-identical
    by AST with the docstrings stripped.

    Same guard shape as #361's for `subject_refusal`. The behavioural tests cannot
    see a re-fork, which is how one rule reached three implementations before.
    """
    from pathlib import Path

    from otaman_core.argparse_flags import unknown_argparse_flags as core_fn

    import otaman_cli.accounts as acc

    assert acc.unknown_argparse_flags is core_fn, (
        "otaman-cli is no longer consuming core's helper — a local copy has returned"
    )
    assert not (Path(acc.__file__).parent / "argparse_flags.py").exists(), (
        "otaman_cli/argparse_flags.py is back; core #171 is the single home"
    )


def test_notify_change_still_accepts_the_flag_it_really_takes() -> None:
    """The guard must not eat `--short`, which this verb really takes.

    Asserted against the mechanism rather than by running the verb: a
    `notify-change <name> --short` resolves a program root, and from inside this
    checkout the `.otaman` marker beats `OTAMAN_ROOT`, so core's sentinel refuses
    the live one — correctly, and for the second time in this file (see the
    `propose` test for the same reasoning).

    The refusal path above needs no fixture because it returns BEFORE resolution,
    which is the property worth having and the reason these two can be split.
    """
    from otaman_cli.commands import unknown_flags
    from otaman_cli.notify_change import _NOTIFY_FLAGS

    assert unknown_flags(["some-change", "--short"], _NOTIFY_FLAGS) == [], (
        "`--short` is a real flag and must survive the guard"
    )
    assert unknown_flags(["some-change", "--zzz"], _NOTIFY_FLAGS) == ["--zzz"], (
        "a typo must still be caught — otherwise the assertion above is vacuous"
    )
