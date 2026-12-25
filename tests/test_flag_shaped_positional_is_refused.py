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
