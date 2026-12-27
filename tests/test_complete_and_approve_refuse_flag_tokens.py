"""A flag-shaped token became the CHANGE NAME and was FILED (dfs 4.12).

`cmd_complete` and `cmd_approve` both hand-roll their argv loop and both end it
in `positional.append`, so a token the parser does not know is not refused — it
becomes `positional[0]`. For `complete` that slot is the change name; for
`approve` it is the action or the request id.

Measured by spec-agent on installed v0.5.26:

    otaman complete --zzz-not-a-flag --tasks 1.1
      -> exit 0, and FILED
         ...-test-agent-to-spec-agent---zzz-not-a-flag-task-complete.md

WHY `check_change_exists` DOES NOT ALREADY COVER THIS, which is the whole point
of these tests: that guard is SEMANTIC and it ABSTAINS. With no readable specs
repo it returns accepted=True and proceeds, deliberately, so that `complete`
stays usable where the specs sibling is not checked out. That is exactly the
machine the defect was measured on. A leading `--` is never a valid change name
either way, so the refusal added here is SYNTACTIC and closes the gap the
semantic check cannot.

`cut_eligibility` reads real `task-complete` FILINGS as ground truth — on
purpose, because the gate trusts filings over ticks. So this verb is the member
of the swallow class whose write lands in the release gate's own input.

`approve` is the other half: the SINGLE member of `safety.HUMAN_DECISION_COMMANDS`,
the one command `safety.py` actually routes.

THE ORACLE IS THAT NOTHING WAS WRITTEN. A refusal that merely names the token
would satisfy a phrase match while still filing.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

TOKENS = ["--zzz-not-a-flag", "--dryrun", "--force", "-x", "--all-tasks"]


def _bus(root):
    return root / ".agents" / "bus" / "active"


@pytest.fixture
def program(tmp_path, monkeypatch):
    """A program with a bus and NO readable specs repo.

    The no-specs case is the fixture on purpose: it is the condition under which
    `check_change_exists` abstains, so it is the only configuration in which this
    guard is the thing doing the refusing. A fixture WITH a specs repo would pass
    these assertions via the semantic check and prove nothing about the syntactic
    one.
    """
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    import otaman_cli.commands.approve as approve_mod
    import otaman_cli.commands.complete as complete_mod

    for mod in (complete_mod, approve_mod):
        monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(complete_mod, "_changes_root", lambda *a, **k: None, raising=False)
    return root


def _run(fn, argv):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = fn(argv)
    return rc, buf.getvalue()


def test_the_fixture_has_no_specs_repo_so_the_semantic_check_abstains(program) -> None:
    """Control #1. If `_changes_root` resolved, `check_change_exists` would refuse
    these tokens by itself and every assertion below would pass without the
    syntactic guard existing at all."""
    from otaman_cli.commands.complete import _changes_root, check_change_exists

    assert _changes_root(program) is None, "the fixture resolved a specs repo"
    accepted, note = check_change_exists(program, "--zzz-not-a-flag")
    assert accepted, (
        "check_change_exists now REFUSES with no specs repo — if that is the new "
        f"contract these tests are redundant, but `complete` also became unusable "
        f"without a specs checkout. Note: {note}"
    )


@pytest.mark.parametrize("token", TOKENS)
def test_complete_refuses_and_FILES_NOTHING(token, program) -> None:
    """dfs 4.12. The oracle is the empty bus, not the wording."""
    from otaman_cli.commands.complete import cmd_complete

    rc, out = _run(cmd_complete, [token, "--tasks", "1.1"])
    written = list(_bus(program).glob("*.md"))
    assert not written, (
        f"`otaman complete {token} --tasks 1.1` FILED {[p.name for p in written]} — "
        "a task-complete whose change name is a flag-shaped token, into the input "
        "`cut_eligibility` reads as release-gate ground truth"
    )
    assert rc == 2, f"expected a refusal (2), got {rc}: {out[:300]}"
    assert token in out, f"the refusal does not name the offending token: {out[:300]}"


@pytest.mark.parametrize("token", TOKENS)
def test_approve_refuses_the_same_class(token, program) -> None:
    """The one command safety.py routes."""
    from otaman_cli.commands.approve import cmd_approve

    rc, out = _run(cmd_approve, [token])
    assert rc == 2, (
        f"`otaman approve {token}` returned {rc} — the token was read as the ACTION "
        f"or the REQUEST ID on the single member of HUMAN_DECISION_COMMANDS: {out[:300]}"
    )
    assert token in out, f"the refusal does not name the token: {out[:300]}"


def test_completes_real_flags_still_work(program) -> None:
    """A guard that rejects every flag is as wrong as one that accepts every flag.
    `--tasks` and `--all` must survive; with no specs repo and a plausible change
    name, `complete` must get PAST this refusal."""
    from otaman_cli.commands.complete import cmd_complete

    rc, out = _run(cmd_complete, ["some-change", "--tasks", "1.1"])
    assert "Unknown flag" not in out, f"a real flag was refused: {out[:300]}"
    assert rc != 2 or "Unknown flag" not in out
    rc2, out2 = _run(cmd_complete, ["some-change", "--all"])
    assert "Unknown flag" not in out2, f"--all was refused: {out2[:300]}"


def test_approves_real_flags_still_work(program) -> None:
    from otaman_cli.commands.approve import cmd_approve

    for argv in (["list", "--retired"], ["list", "--show-retired"], ["list", "-d", "note"]):
        _rc, out = _run(cmd_approve, argv)
        assert "Unknown flag" not in out, f"{argv} was refused: {out[:200]}"


def test_help_still_wins_over_the_refusal(program) -> None:
    """`--help` is flag-shaped. It must reach help, not the refusal — dfs 1.1 fixed
    that for both verbs and this guard must not undo it."""
    from otaman_cli.commands.approve import cmd_approve
    from otaman_cli.commands.complete import cmd_complete

    for fn in (cmd_complete, cmd_approve):
        rc, out = _run(fn, ["--help"])
        assert rc == 0, f"{fn.__name__} --help returned {rc}, not 0: {out[:200]}"
        assert "Unknown flag" not in out, f"{fn.__name__} refused --help: {out[:200]}"
