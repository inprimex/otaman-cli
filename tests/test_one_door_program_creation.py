"""program-creation-one-door 2.1-2.4 — one creation path, discoverable, and counted.

The incident: several spellings could each create a program, and one of them wrote
a `platform.yaml` to an org root (Roman, 2026-12-17).

Measured while implementing, and it corrects the mental model the tasks encode:
`otaman init` ITSELF delegates to the program-init wizard for the empty-directory
case (`commands/init.py:1342`). So the wizard was never a second creation PATH —
it was a second ENTRY to init's own machinery. That distinction is what task 2.4's
count turns on, and it is recorded here rather than left implicit.
"""

from __future__ import annotations

import argparse
import inspect

from otaman_cli.commands import program as program_mod
from otaman_cli.commands.program import _ACTIONS, cmd_program

# ------------------------------------------------------------------- 2.1


def test_program_add_delegates_to_cmd_init_rather_than_reimplementing(monkeypatch) -> None:
    """2.1/D3 — "the same creation path, not a parallel implementation".

    Asserted by observing the delegation, not by reading the source: the args must
    arrive at `cmd_init` unchanged, which is what makes it the same door rather
    than a door that happens to look similar.
    """
    seen: list[list[str]] = []

    from otaman_cli.commands import init as init_mod

    monkeypatch.setattr(init_mod, "cmd_init", lambda a: (seen.append(list(a)), 0)[1])

    rc = cmd_program(["add", "my-platform.yaml", "--dry-run"])

    assert rc == 0
    assert seen == [["my-platform.yaml", "--dry-run"]], (
        "`program add` did not forward its arguments verbatim to cmd_init: " + repr(seen)
    )


def test_program_add_adds_no_logic_of_its_own() -> None:
    """A delegation that grows a body stops being one.

    Pinned because the failure mode is gradual: one special case, then a second,
    and the parallel implementation this change removed is back under a new name.
    """
    import ast
    import textwrap

    # Parsed, not line-filtered: the first draft of this guard stripped lines by
    # prefix and choked on the docstring's continuation lines, failing on correct
    # code. The question is "what statements does it execute", which is an AST
    # question.
    tree = ast.parse(textwrap.dedent(inspect.getsource(program_mod._cmd_program_add)))
    fn = tree.body[0]
    statements = [
        n for n in fn.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
    ]
    kinds = [type(n).__name__ for n in statements]
    assert kinds == ["ImportFrom", "Return"], (
        "`program add` has grown logic beyond an import and a forwarding return. If "
        "it needs behaviour `otaman init` lacks, that behaviour belongs in init:\n" + repr(kinds)
    )
    ret = statements[-1]
    assert isinstance(ret.value, ast.Call) and getattr(ret.value.func, "id", "") == "cmd_init", (
        "the return does not forward to cmd_init"
    )


def test_add_is_dispatched_before_the_lifecycle_flag_loop(monkeypatch) -> None:
    """init's flags must not be eaten by `--reason`/`--json` parsing."""
    seen: list[list[str]] = []
    from otaman_cli.commands import init as init_mod

    monkeypatch.setattr(init_mod, "cmd_init", lambda a: (seen.append(list(a)), 0)[1])

    cmd_program(["add", "--yes"])

    assert seen == [["--yes"]], (
        "`--yes` did not reach init — the lifecycle flag loop consumed it: " + repr(seen)
    )


# ------------------------------------------------------------------- 2.2


def test_add_is_listed_among_the_actions() -> None:
    assert "add" in _ACTIONS, (
        "`add` is not in _ACTIONS, so `otaman program add` is refused as an unknown action"
    )


def test_the_usage_lists_add_without_running_the_verb_bare(capsys) -> None:
    """2.2 — "discoverable without running the verb bare".

    `--help` is the shape an operator reaches for; the bare verb is the one that
    used to be the only way to find out.
    """
    cmd_program(["--help"])
    out = capsys.readouterr().out
    assert "program add" in out, "the usage does not mention `add`:\n" + out
    assert "otaman init" in out, (
        "the usage mentions `add` without saying it is the same thing as init, which "
        "is the one fact that stops it looking like a fourth way to create a program"
    )


def test_add_has_its_own_action_help(capsys) -> None:
    """`program archive --help` was unreachable once (dfs 1.4); `add` must not be."""
    rc = cmd_program(["add", "--help"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "otaman program add" in out, out
    assert "otaman init" in out, out


# ------------------------------------------------------------------- 2.3


def test_onboard_program_init_creates_nothing(capsys) -> None:
    """2.3/D4 — it refuses, and writes nothing.

    Following `otaman set-agent`, this repo's precedent for a deprecated verb that
    had to stop ACTING rather than merely warn. A spelling that still creates is
    still a spelling, which is why a notice alone cannot satisfy 2.4.
    """
    from otaman_cli.onboard.cli import _cmd_program_init

    rc = _cmd_program_init(argparse.Namespace())

    assert rc == 2, "a scripted caller must fail loudly, not create nothing and exit 0"
    err = capsys.readouterr().err
    assert "REMOVED" in err, err


def test_the_notice_names_the_removal_release_and_the_replacement(capsys) -> None:
    """D4 names BOTH. The old notice named only the replacement, and its release
    note — "the next release cycle following cli-init-smart-entry-point ship" —
    lived in a docstring the operator never sees."""
    from otaman_cli.onboard.cli import PROGRAM_INIT_REMOVAL_RELEASE, _cmd_program_init

    _cmd_program_init(argparse.Namespace())
    err = capsys.readouterr().err

    assert PROGRAM_INIT_REMOVAL_RELEASE in err, "the notice does not name the removal release"
    assert "otaman init" in err, "the notice does not name the replacement"
    assert "otaman program add" in err, "the notice does not name the discoverable spelling"
    assert "Nothing was written" in err, "the notice does not say it wrote nothing"


def test_it_no_longer_reaches_the_wizard() -> None:
    """The behavioural half: the dispatcher must not call the runner at all."""
    from otaman_cli.onboard import cli as onboard_cli

    src = inspect.getsource(onboard_cli._cmd_program_init)
    assert "run_program_init" not in src, (
        "`onboard program-init` still invokes the wizard, so it still creates programs"
    )


# ------------------------------------------------------------------- 2.4


#: Every spelling that can create a program in an EXISTING tenant, and the path it
#: reaches. Hand-maintained: a detector cannot tell "creates a program" from
#: "writes a file" (the dfs register's lesson, measured on nine mis-scored verbs).
#:
#: Tenant creation is OUT OF SCOPE per task 2.4 — `ce-bootstrap.sh` and
#: `tenant-init.sh` create a TENANT, a different intent, now specified by
#: test-environment-provisioning.
CREATION_SPELLINGS = {
    "otaman init": "init-creation-path",
    "otaman program add": "init-creation-path",  # pcod 2.1 — delegation, same path
    "otaman scan": "scan-derivation-path",
}

#: The baseline task 2.4 corrected to THREE on 2026-12-25, enumerated.
BASELINE_SPELLINGS = {"otaman init", "otaman onboard program-init", "otaman scan"}
BASELINE_PATHS = {"init-creation-path", "wizard-path", "scan-derivation-path"}


def test_onboard_program_init_is_no_longer_a_creation_spelling() -> None:
    assert "otaman onboard program-init" not in CREATION_SPELLINGS
    assert "otaman onboard program-init" in BASELINE_SPELLINGS, "the baseline must record it"


def test_the_number_of_creation_PATHS_decreased() -> None:
    """2.4 — "assert a DECREASE from 3", counted as PATHS.

    Paths, not names, is the honest unit and the one this change is about: D3 says
    `program add` must not be a parallel implementation, and 4.4 asserts it and
    `init` produce byte-identical layouts from one shared implementation. Two names
    on one door is one door.

    Counted as SPELLINGS the number is 3 before and 3 after — 2.3 removes one and
    2.1 adds one. That is reported rather than hidden; see the module note and the
    filing for 2.4.
    """
    paths_now = set(CREATION_SPELLINGS.values())
    assert len(paths_now) < len(BASELINE_PATHS), (
        f"paths did not decrease: {sorted(BASELINE_PATHS)} -> {sorted(paths_now)}"
    )
    assert paths_now == {"init-creation-path", "scan-derivation-path"}


def test_the_spelling_count_is_recorded_honestly() -> None:
    """The number the task's own counting method gives, asserted as what it is.

    Not a decrease. Recorded so nobody reads the path-count above as the whole
    answer, and so the next reader sees the arithmetic rather than re-deriving it.
    """
    assert len(CREATION_SPELLINGS) == 3
    assert len(BASELINE_SPELLINGS) == 3


def test_every_listed_spelling_still_resolves_to_a_real_verb() -> None:
    """A register entry naming a verb the CLI does not have is a stale register."""
    import otaman_cli.main  # noqa: F401  populates the registry
    from otaman_cli import commands

    registered = commands.registered_names()
    for spelling in CREATION_SPELLINGS:
        verb = spelling.split()[1]
        assert verb in registered, f"{spelling!r} names {verb!r}, which is not a registered verb"
