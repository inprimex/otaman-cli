"""`<verb> <action> --help` must answer, not perform the action.

#357 and #358 fixed VERB-level help in seven verbs and left a corpus guard that
asks every verb `--help`. That guard checks one level and claimed coverage —
which is the flaw core-agent had just warned me about in a different guard of
mine, an hour earlier, and which I then shipped here.

core-agent found it the expensive way (20261225T174012): they ran
`otaman spec sweep --help` specifically to find out whether sweep WRITES before
running it, and it ran the full sweep for ~2 minutes. Reading help to avoid
running something is exactly the habit the defect punishes.

They then retracted the framing, crediting #358 with the fix. The retraction was
too generous and I measured it: #358 covered the verb level only, and seven
verbs ignored help one level down.

THE COMPOSITION IS WHAT MAKES IT MORE THAN SLOW. `_cmd_sweep` reads `--apply`
from the same `rest` list, so `otaman spec sweep --apply --help` would have
ignored the help and WRITTEN ticks into otaman-specs. That is the
`otaman cleanup --help` incident exactly, which archived 12 real messages.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

#: (verb, action) pairs measured 2026-12-25 as ignoring `--help` at the action
#: level. The first ran a 2-minute sweep; the rest ran their action or, for
#: `runner platforms`, read the flag as a subcommand name.
MEASURED_BROKEN = [
    ("spec", "sweep"),
    ("spec", "status"),
    ("launcher", "list"),
    ("git-host", "detect"),
    ("policy", "list"),
    ("pm", "status"),
    ("runner", "platforms"),
]


def _handler(verb: str):
    import otaman_cli.main  # noqa: F401
    from otaman_cli import commands

    spec = commands.get(verb)
    assert spec is not None, f"{verb} is not registered"
    return spec.handler


def _ask(verb: str, argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = _handler(verb)(argv)
    return rc, buf.getvalue()


@pytest.mark.parametrize(("verb", "action"), MEASURED_BROKEN, ids=lambda v: str(v))
def test_action_level_help_is_answered(verb: str, action: str) -> None:
    rc, out = _ask(verb, [action, "--help"])
    assert rc == 0, f"`otaman {verb} {action} --help` returned {rc}"
    assert "usage" in out.lower(), (
        f"`otaman {verb} {action} --help` printed no usage — it performed the "
        f"action instead:\n{out[:400]}"
    )


def test_help_wins_over_a_destructive_flag_beside_it() -> None:
    """The composition, pinned on its own.

    `spec sweep --apply` WRITES ticks into otaman-specs. An operator adding
    `--help` to check before committing to it must get help, not the write —
    which is the `cleanup --help` incident restated with a different verb.
    """
    rc, out = _ask("spec", ["sweep", "--apply", "--help"])
    assert rc == 0
    assert "usage" in out.lower(), out[:400]
    assert "Durable tick" not in out and "applied" not in out.lower(), (
        "the sweep ran despite --help:\n" + out[:400]
    )


def test_help_before_the_action_still_works() -> None:
    """Position must not matter — `wants_help` scans every argument."""
    for argv in (["--help", "sweep"], ["sweep", "--help"], ["-h", "sweep"]):
        rc, out = _ask("spec", argv)
        assert rc == 0, argv
        assert "usage" in out.lower(), argv


def test_an_unknown_action_is_still_refused_rather_than_helped() -> None:
    """Fixing help must not swallow a typo'd action into a help dump."""
    rc, out = _ask("spec", ["not-an-action"])
    assert rc == 2
    assert "Unknown spec action" in out, out


def test_a_real_action_without_help_still_REACHES_its_handler(tmp_path, monkeypatch) -> None:
    """Guard the guard, and the first version of this was vacuous.

    It asked `spec not-an-action` and expected "Unknown spec action" — but the
    unknown-action lookup runs BEFORE the help guard, so making the guard
    unconditional (`if True:`) still passed. Caught by sabotage: all 11 tests
    passed with every spec action turned into a help dump.

    So this drives a REAL action and asserts it reached its handler. `sweep` on a
    program with no specs repo reports exactly that, which only `_cmd_sweep` can
    say — usage text would mean the guard swallowed it.
    """
    (tmp_path / ".agents").mkdir()
    (tmp_path / "platform.yaml").write_text("project: s\nrepos: []\n", encoding="utf-8")
    from otaman_cli.commands import spec as spec_mod

    monkeypatch.setattr(spec_mod, "find_project_root", lambda *a, **k: tmp_path, raising=False)

    rc, out = _ask("spec", ["sweep"])

    assert "No specs repo resolved" in out, (
        "`spec sweep` did not reach `_cmd_sweep` — the help guard is swallowing "
        f"real actions:\n{out[:400]}"
    )
    assert "usage" not in out.lower(), out[:400]
