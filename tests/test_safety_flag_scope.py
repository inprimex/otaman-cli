"""destructive-flag-safety 2.4 — a safety flag must not assert more than its scope.

Three offenders, each measured on the live CLI before being fixed:

1. `otaman init companion-repos --force` documented itself as re-scaffolding
   "(with confirmation)". The prompt was guarded by `sys.stdin.isatty()`, so the
   confirmation it advertised was skipped in every non-TTY context — an agent
   session, a pipe, CI. The flag REMOVES directories, and the one environment where
   nobody is watching was the one with no gate at all.

2. `otaman runner platforms list --force` exited 0 with the flag silently swallowed.
   `--force` was popped group-wide, before subcommand dispatch, and only `add`
   honoured it.

3. `otaman runner token rotate --force` likewise — accepted and ignored, on the one
   subcommand whose whole job is destroying a live secret.

2 and 3 are the same mechanism: an operator who passes a safety flag and gets no
complaint has been told it applied.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run the CLI with no TTY — the context the gate has to hold in."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    for _var in ("OTAMAN_ROOT", "MAESTRO_ROOT"):
        env.pop(_var, None)
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
    )


# --------------------------------------------------------------- runner --force


@pytest.mark.parametrize(
    ("args", "honoured_by"),
    [
        (["runner", "platforms", "list", "--force"], "platforms add"),
        (["runner", "token", "rotate", "--force"], "token install"),
    ],
)
def test_force_is_refused_on_a_subcommand_that_does_not_honour_it(
    args: list[str], honoured_by: str, tmp_path: Path
) -> None:
    result = _run(args, tmp_path)
    assert result.returncode == 2, (
        f"`otaman {' '.join(args)}` should refuse: --force is honoured only by "
        f"`{honoured_by}`, so accepting it here tells the operator it applied.\n"
        f"rc={result.returncode}\n{result.stdout}{result.stderr}"
    )
    assert "--force" in result.stdout + result.stderr


def test_force_still_reaches_the_subcommand_that_honours_it(tmp_path: Path) -> None:
    """The fix must not simply reject the flag everywhere.

    `platforms add` without a path fails on the missing positional — which proves
    the flag parsed and dispatch reached the branch, rather than being rejected as
    an unknown flag (rc 2 with "Unknown or valueless flag").
    """
    result = _run(["runner", "platforms", "add", "--force"], tmp_path)
    out = result.stdout + result.stderr
    assert "Unknown or valueless flag" not in out, (
        "`platforms add --force` had its own flag rejected:\n" + out
    )


# ------------------------------------------------- init companion-repos --force


@pytest.fixture
def ce_program(tmp_path: Path) -> tuple[Path, Path]:
    """A program whose companion repo directory already exists, in a sandbox.

    The root MUST resolve to this fixture. Measured 2026-12-25: without
    `OTAMAN_TEST_MODE=1` plus a pinned `OTAMAN_ROOT`, the subprocess walked up and
    resolved the REAL otaman-meta, so the command never touched the fixture at all
    and the destruction assertion below passed no matter what the code did. That is
    the recipe this repo's CLAUDE.md documents, and the sentinel is the hard net:
    it refuses any resolved root outside the OS tmp tree.
    """
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "platform.yaml").write_text(
        'project: p\nversion: "1.0"\nowner: cli-agent\nrepos: []\nprocesses:\n  business: true\n',
        encoding="utf-8",
    )
    victim = tmp_path / "p-business"
    victim.mkdir()
    (victim / "KEEP.md").write_text("must survive a refused --force\n", encoding="utf-8")
    return meta, victim / "KEEP.md"


def _run_in(meta: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    env.pop("MAESTRO_ROOT", None)
    env["OTAMAN_TEST_MODE"] = "1"
    env["OTAMAN_ROOT"] = str(meta)
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *args],
        capture_output=True,
        text=True,
        cwd=str(meta),
        env=env,
        stdin=subprocess.DEVNULL,
    )


def test_the_fixture_can_actually_be_destroyed(ce_program: tuple[Path, Path]) -> None:
    """Guard the guard — the positive control.

    If `--force --yes` does NOT remove the canary, the refusal test below proves
    nothing: a directory that survives everything survives a bug too. This is the
    assertion that failed to exist in the first draft, and a sabotage run passed
    because of it.
    """
    meta, canary = ce_program
    result = _run_in(meta, ["init", "companion-repos", "--force", "--yes", "--repos", "business"])
    assert not canary.exists(), (
        "`--force --yes` left the canary in place, so this fixture cannot demonstrate "
        "destruction and the refusal test is vacuous:\n" + result.stdout + result.stderr
    )


def test_force_without_a_tty_and_without_yes_removes_nothing(
    ce_program: tuple[Path, Path],
) -> None:
    """The defect as behaviour: no TTY, no --yes, nothing destroyed.

    Before the fix the prompt was skipped outright on a non-TTY and the scaffolder
    ran with force=True — which the positive control above shows is destructive.
    """
    meta, canary = ce_program
    result = _run_in(meta, ["init", "companion-repos", "--force", "--repos", "business"])
    out = result.stdout + result.stderr

    assert canary.is_file(), (
        "`init companion-repos --force` destroyed an existing directory with no TTY "
        "and no --yes — the confirmation its help advertises did not happen:\n" + out
    )
    # It must REFUSE, not merely happen to leave the directory alone.
    #
    # Which refusal you get is platform-dependent and deliberately not asserted
    # here: Windows reports `isatty()` True even for a DEVNULL stdin, so CI took
    # the prompt branch and aborted on EOF, while Linux/macOS took the
    # non-interactive branch and refused naming --yes. Both are correct outcomes of
    # the same gate. The claim that the non-interactive branch names `--yes` is
    # asserted directly against the helper that owns it, below, where no platform
    # can decide the answer for us.
    assert "Aborted." in out, (
        "the command neither refused nor explained itself — it must not simply "
        "proceed past a --force it cannot confirm:\n" + out
    )


def test_the_non_interactive_refusal_names_the_flag_that_would_proceed() -> None:
    """The gate's own contract, asserted where no platform can decide it.

    An operator told only "refusing" has to go and read the source to find out what
    would let them continue. `confirm_destructive_operation` is the single home for
    this rule, so the claim is tested against it rather than through a subprocess
    whose `isatty()` answer the OS chooses.
    """
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from otaman_cli import safety

    err, out_buf = io.StringIO(), io.StringIO()

    class _NoTTY(io.StringIO):
        def isatty(self) -> bool:
            return False

    real_stdin = sys.stdin
    sys.stdin = _NoTTY()
    try:
        with redirect_stderr(err), redirect_stdout(out_buf):
            proceeded = safety.confirm_destructive_operation("x", "y", yes=False)
    finally:
        sys.stdin = real_stdin

    assert proceeded is False, "a non-interactive call without --yes must refuse"
    assert "--yes" in err.getvalue() + out_buf.getvalue(), (
        "the non-interactive refusal does not name --yes, so the operator is told "
        "no and not told how:\n" + err.getvalue() + out_buf.getvalue()
    )


def test_the_help_does_not_promise_a_confirmation_it_may_not_give() -> None:
    """The help text is a claim about scope, and 2.4 is about claims.

    It said "(with confirmation)" flatly. It must say what actually happens: confirms
    on a TTY, needs --yes without one.
    """
    import inspect

    from otaman_cli.commands import init as init_mod

    doc = inspect.getsource(init_mod.cmd_init_companion_repos)
    assert "(with confirmation)" not in doc, (
        "the help still promises a confirmation unconditionally, but the gate cannot "
        "prompt without a TTY"
    )
    assert "--yes" in doc
