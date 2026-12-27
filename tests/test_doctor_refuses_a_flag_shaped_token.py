"""`otaman doctor --json` audited a directory named `--json` and looked healthy.

`cmd_doctor`'s argv loop ended in `positional.append`, and `positional[0]` is THE
PROJECT ROOT. So a flag-shaped token was not discarded — it silently became the
thing being audited.

`--json` is the token that matters because **doctor's own help advertised it**:

    Usage: otaman doctor [--org <name>] [--json]

It was never implemented (the only `json` in the function parses the underlying
script's stdout), and the same usage line omitted `--scan`, which IS implemented.
Wrong in both directions, so an operator following the help was led straight into
the defect.

Measured 2026-12-27: `otaman doctor --json` resolves `<cwd>/--json`, a path that
does not exist, and renders 21 rows of which 14 are OK — git identity, runtimes,
Claude CLI, SSH keys and tmux do not depend on the project root at all, so they
pass regardless. The two checks that DO depend on it fail quietly among them, and
the report reads as a mostly-healthy environment rather than "what you pointed me
at is not there". The operator also asked for JSON and got human-formatted text.

Same shape as deploy's `cut-readiness.py` passing over an empty checkout set
(reported the same day): the instrument reports success because what it measured
did not depend on the thing it was asked about.

The oracle is the REFUSAL PLUS THE ABSENCE OF A REPORT. Asserting rc == 2 alone
would be satisfied by a verb that refuses and audits anyway, and asserting that
the output names the flag would be satisfied by an error message printed above a
full report — which is close to what the bug already did.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

# A row every rendered report contains, root or no root.
_REPORT_MARKER = "Environment Check"


def _doctor(argv: list[str]) -> tuple[int | None, str]:
    from otaman_cli.commands.doctor import cmd_doctor

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = cmd_doctor(argv)
    return rc, buf.getvalue()


@pytest.fixture(autouse=True)
def _never_touch_a_real_program(monkeypatch, tmp_path):
    """The refusal must happen BEFORE any resolution, so nothing here may reach a
    live program. Both the root finder and the script runner are replaced; if the
    guard regresses, the test fails on the sentinel rather than auditing the real
    tenant."""
    import otaman_cli.commands.doctor as d

    monkeypatch.setattr(d, "find_program_root", lambda *a, **k: tmp_path, raising=False)

    def _must_not_run(*a, **k):  # pragma: no cover - reached only on regression
        raise AssertionError(f"the doctor script RAN despite a bad flag: {a!r} {k!r}")

    monkeypatch.setattr(d, "run_script", _must_not_run, raising=False)


@pytest.mark.parametrize("flag", ["--json", "--zz-bogus", "--dry-run", "-j", "--org=x"])
def test_a_flag_shaped_token_is_refused_not_read_as_the_project_root(flag) -> None:
    rc, out = _doctor([flag])
    assert rc == 2, (
        f"`otaman doctor {flag}` returned {rc} instead of refusing. It became "
        f"positional[0], which is the PROJECT ROOT. Got: {out[:300]}"
    )
    assert _REPORT_MARKER not in out, (
        "the refusal still rendered a report — most checks do not depend on the "
        "root, so 14 of 21 rows pass against a path that does not exist and the "
        f"operator reads it as healthy. Got: {out[:400]}"
    )
    assert flag in out, f"the refusal does not name the offending token: {out[:200]}"


def test_the_help_no_longer_advertises_a_flag_that_does_not_exist() -> None:
    """The bug's entry point. `--json` in the usage line sent operators into it."""
    rc, out = _doctor(["--help"])
    assert rc == 0, f"--help no longer answers: rc={rc}"
    assert "--json" not in out, (
        "doctor's help still advertises `--json`, which is not implemented. An "
        "operator following the usage line hits the refusal — or, before the "
        f"guard, an audit of a directory named `--json`. Got: {out}"
    )
    assert "--scan" in out, (
        f"the help omits `--scan`, which IS implemented (the original error): {out}"
    )


def test_the_real_flags_are_not_refused() -> None:
    """A guard that rejects every flag is as wrong as one that accepts every flag.

    `run_script` is the sentinel: reaching it proves the guard let the flag
    through, which is exactly the property under test. The AssertionError it
    raises for a BAD flag is the failure signal in the test above; here it is the
    SUCCESS signal, so it is caught rather than allowed to propagate.
    """
    for argv in (["--scan"], ["--org", "acme"], ["--org", "acme", "--scan"]):
        with pytest.raises(AssertionError, match="RAN despite a bad flag"):
            _doctor(argv)


def test_a_flag_shaped_VALUE_is_not_mistaken_for_a_flag() -> None:
    """`--org` takes a value, so the value must be stripped before the guard reads
    it. Without that, a legitimately odd org name is refused and the guard breaks
    the verb it was added to protect."""
    with pytest.raises(AssertionError, match="RAN despite a bad flag"):
        _doctor(["--org", "--weird-but-legal"])
