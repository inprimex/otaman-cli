"""dfs 4.13: `ack` and `assign` refused a bad flag for the WRONG REASON.

Neither was a safety hole — both exit non-zero and neither writes. The defect is
1.4's "an unrecognised flag is always an error" unmet in FORM: each consumed the
token as its positional and then reported a failure about that positional, which
is a different claim from "this flag does not exist".

Measured 2026-12-27 against v0.5.27's shape, in a sandbox program:

    $ otaman ack --json
    [!] No message matching '--json' in active bus
        Tip: paste the full file stem from the bottom line of each `otaman check`
             entry, OR the frontmatter `id:` value from the top line.

    $ otaman assign --json
    ERROR: Tasks file not found: /<program root>/--json

`ack`'s is the worse of the two: it reports the flag as a stem that merely does
not exist and then advises pasting a stem, telling the operator their flag was the
right KIND of thing with the wrong value. A leading `--` is never a valid message
stem, so "not found" is not the truth about it.

`assign`'s is indistinguishable from a real missing file. Measured side by side,
`otaman assign /nonexistent/tasks.md` produces the same sentence in the same
shape — and the two have completely different remedies.

`clone` is deliberately NOT covered here. Its forwarding to `clone-project.py` is
the write-register's declared UNCOVERED gap 1, and folding a declared gap into a
defect task is how a register stops meaning anything.

The oracle is the REASON GIVEN, not the exit code. Both verbs already exited
non-zero before this change, so asserting rc != 0 would have passed against the
bug — which is precisely why the task describes it as unmet "in form".
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: sbx\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    stem = "20260101T000001-core-agent-to-cli-agent-real"
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: core-agent\nto: cli-agent\ntype: info\n"
        "timestamp: 2026-01-01T00:00:01+00:00\nstatus: pending\n---\n\n"
        "## Subject: seeded\n\nbody\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)

    import otaman_cli.commands.bus_messaging as bm
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(bm, "find_project_root", lambda *a, **k: root, raising=False)
    return root, stem


def _run(verb: str, argv: list[str]) -> tuple[int | None, str]:
    from otaman_cli.commands.bus_messaging import cmd_ack, cmd_assign

    fn = {"ack": cmd_ack, "assign": cmd_assign}[verb]
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = fn(argv)
    return rc, buf.getvalue()


# ----------------------------------------------------------------------- ack


@pytest.mark.parametrize("flag", ["--json", "--zz-bogus", "--all", "-r", "--read=yes"])
def test_ack_refuses_the_flag_instead_of_calling_it_a_missing_message(flag, program) -> None:
    rc, out = _run("ack", [flag])
    assert rc == 2, f"`otaman ack {flag}` returned {rc}, not a refusal. Got: {out[:300]}"
    assert "Unknown flag" in out, f"the refusal does not say the FLAG is unknown: {out[:300]}"
    assert flag in out, f"the refusal does not name the token: {out[:200]}"
    # The wrong reason must be gone, not merely accompanied by the right one.
    assert "No message matching" not in out, (
        "`ack` still reports the flag as a message that was not found. A leading "
        "`--` is never a valid stem, so 'not found' is not the truth about it."
    )
    assert "paste the full file stem" not in out, (
        "the refusal still advises pasting a stem, which tells the operator their "
        "flag was the right KIND of thing with the wrong value"
    )


def test_ack_still_accepts_a_real_stem_and_its_real_flags(program) -> None:
    """A guard that rejects every flag is as wrong as one that accepts every flag."""
    _, stem = program
    for argv in ([stem], [stem, "--read"], [stem, "--resolved"]):
        rc, out = _run("ack", list(argv))
        assert rc in (0, None), f"a legitimate invocation was refused: {argv} -> {rc} {out[:200]}"
        assert "Unknown flag" not in out, f"{argv} was wrongly refused: {out[:200]}"


def test_ack_refuses_before_taking_an_acting_lock(program, monkeypatch) -> None:
    """Placement, not just presence. `acting_guard.enforce` can take a lock and
    prompt; neither should happen for an argv typo that cannot do any work. The
    guard ran BEFORE this check until the refusal was moved above it."""
    from otaman_cli import acting_guard

    def _must_not_run(*a, **k):  # pragma: no cover - reached only on regression
        raise AssertionError("acting_guard.enforce ran for a rejected flag")

    monkeypatch.setattr(acting_guard, "enforce", _must_not_run)
    rc, _out = _run("ack", ["--json"])
    assert rc == 2


# -------------------------------------------------------------------- assign


@pytest.mark.parametrize("flag", ["--json", "--zz-bogus", "--dry-run", "-n"])
def test_assign_refuses_the_flag_instead_of_calling_it_a_missing_file(flag, program) -> None:
    rc, out = _run("assign", [flag])
    assert rc == 2, f"`otaman assign {flag}` returned {rc}, not a refusal. Got: {out[:300]}"
    assert "Unknown flag" in out, f"the refusal does not say the FLAG is unknown: {out[:300]}"
    assert flag in out, f"the refusal does not name the token: {out[:200]}"
    assert "Tasks file not found" not in out, (
        "`assign` still reports the flag as a missing tasks file — the identical "
        "sentence a genuinely missing file produces, so the operator cannot tell "
        "a typo from a missing file, and the remedies differ"
    )


def test_assign_still_reports_a_genuinely_missing_file_as_missing(program) -> None:
    """The control that makes the assertion above mean something. If `assign` had
    simply stopped saying "Tasks file not found" at all, the test above would pass
    while the verb lost its real diagnostic."""
    rc, out = _run("assign", ["/nonexistent/tasks.md"])
    assert rc != 0, "a missing tasks file is no longer an error"
    assert "Unknown flag" not in out, f"a plain path was refused as a flag: {out[:200]}"
    assert "not found" in out.lower(), (
        f"the real missing-file diagnostic is gone, so the refusal above proves "
        f"nothing about distinguishing the two cases: {out[:300]}"
    )
