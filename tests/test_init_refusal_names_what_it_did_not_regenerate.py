"""`otaman init`'s validation refusal stated the cause and not the consequence.

A refusal here leaves EVERY generated artifact at whatever it already was,
indefinitely — `.agents/`, `launcher/`, each repo's `.otaman`. The field path in
the validator's error is complete and actionable, so the operator was never
without a fix. What was missing is the inference that a stale launcher is a
CONSEQUENCE of this refusal rather than a coincidence.

That inference is what the gap actually cost. spec-agent spent two hours on a
wrong hypothesis about `REPOS_BASE` because a tenant whose `human-roster` entry
had no `email` failed EVERY re-init, so a launcher generated before the repos
were added could never be regenerated. The stale launcher read as a template
defect. Ruled 20261227T012400: add the consequence line, do NOT add subset
validation — regenerating from a document the platform declined to fully check
produces artifacts nobody can reason about later.

This is the same defect class as the `otaman send` refusal fixed in #388, which
ended on "Nothing was sent" and never mentioned that the substituted command had
already run. A refusal that names only its cause leaves the reader to derive the
consequence, and in both measured cases the reader derived it wrongly or not at
all.

The oracle is that the refusal NAMES the artifacts it left alone. Asserting a
non-zero exit proves nothing — it already exited non-zero, and that is precisely
what made the consequence invisible.
"""

from __future__ import annotations

import pytest

import otaman_cli.commands.init as INIT


class _Result:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


#: The real refusal, from the tenant in the ruling.
REAL_ERROR = "VALIDATION FAILED: human-roster.0: 'email' is a required property"


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "prog"
    root.mkdir()
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos:\n  - name: a\n    path: ../a\n    owner: a-agent\n",
        encoding="utf-8",
    )
    (tmp_path / "a").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(INIT, "_init_preflight", lambda a: None)
    monkeypatch.setattr(INIT, "_refuse_inside_a_repo_of_a_program", lambda a: None)
    monkeypatch.setattr(INIT, "_scaffold_launcher_after_init", lambda *a, **k: None)
    monkeypatch.setattr(INIT, "_ensure_openspec_cli", lambda *a, **k: None)
    return root / "platform.yaml"


def _run(program, monkeypatch, capsys, *, validate_rc: int) -> tuple[int, str, list[str]]:
    """Drive init with the validator forced to `validate_rc`.

    Consent is refused so a PASSING validation stops immediately after it — that
    way the control exercises the same code path up to and past the refusal
    branch, without running generation.
    """
    calls: list[str] = []

    def fake(name, *args, **kwargs):
        calls.append(name)
        if name.startswith("validate-platform"):
            return _Result(validate_rc, stdout=REAL_ERROR if validate_rc else "")
        return _Result(0)

    monkeypatch.setattr(INIT, "run_script", fake)
    monkeypatch.setattr(INIT, "_confirm_full_init", lambda *a, **k: False)
    rc = INIT.cmd_init([str(program), "--skip-doctor"])
    return rc, capsys.readouterr().out, calls


def test_the_fixture_reaches_the_refusal(program, monkeypatch, capsys) -> None:
    """Control #1. Everything below reads stdout, so an init that died earlier —
    on preflight, on the resolved-target echo — would print no consequence line
    and be indistinguishable from the regression."""
    rc, out, calls = _run(program, monkeypatch, capsys, validate_rc=1)
    assert rc != 0, f"a failed validation must exit non-zero: {out}"
    assert REAL_ERROR in out, f"the validator's own error is not being shown: {out}"
    assert not any(c.startswith("generate-agent-config") for c in calls), (
        f"it refused and generated anyway: {calls}"
    )


def test_the_refusal_names_the_artifacts_it_left_alone(program, monkeypatch, capsys) -> None:
    """The defect. A field path alone does not tell the reader that the launcher
    they came to regenerate is still the old one."""
    _, out, _ = _run(program, monkeypatch, capsys, validate_rc=1)
    low = out.lower()
    assert "nothing was regenerated" in low, (
        f"the refusal does not say that nothing was regenerated:\n{out}"
    )
    for artifact in (".agents/", "launcher/", ".otaman"):
        assert artifact in out, (
            f"the refusal does not name {artifact!r} among what it left unchanged — "
            f"naming them is what turns a stale artifact from a mystery into a "
            f"consequence:\n{out}"
        )


def test_the_refusal_says_the_whole_file_is_validated(program, monkeypatch, capsys) -> None:
    """The specific inference spec-agent did not make: a field unrelated to what
    you came to regenerate still blocks it. Without this, "nothing was
    regenerated" reads as a transient failure rather than a permanent one."""
    _, out, _ = _run(program, monkeypatch, capsys, validate_rc=1)
    assert "whole file" in out.lower(), (
        f"the refusal does not explain that an UNRELATED field blocks a "
        f"regeneration, which is the part that cost two hours:\n{out}"
    )


def test_a_VALID_file_is_not_told_that_nothing_was_regenerated(
    program, monkeypatch, capsys
) -> None:
    """Control #2, and the one that makes the rest mean something.

    Printed unconditionally, the consequence line would appear on every init —
    including successful ones, where it is simply false. It must be bound to the
    refusal branch.
    """
    rc, out, _ = _run(program, monkeypatch, capsys, validate_rc=0)
    assert "Valid" in out, f"the control did not get past validation at all: {out}"
    assert "nothing was regenerated" not in out.lower(), (
        "the consequence line is printed after a SUCCESSFUL validation — it is "
        f"unconditional, so it says nothing about the refusal path:\n{out}"
    )
    assert rc != 0, "the control relies on consent being refused to stop here"
