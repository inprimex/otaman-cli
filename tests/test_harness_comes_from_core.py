"""`--harness` offers exactly what core can spawn, and refuses what it cannot.

cli hardcoded `default="claude-code"` — a second copy of a core-owned constant,
`otaman_core.spawn.SUPPORTED_HARNESSES` (spawn.py:41, ADR-003), which has a
`NotImplementedError` behind anything outside it. Same shape #361 removed for
`subject_refusal`: two copies of one rule, free to drift.

Found while answering router-agent's harness ruling (20261225T211433). The word
`harness` now appears in two places — `routing.yaml`'s new REQUIRED per-backend
field and cli's `--harness` — and the question was whether they are one concept.
They are: core's tuple is the home for both, and its comment (spawn.py:33) had
already named the exact failure mode.
"""

from __future__ import annotations

import pytest
from otaman_core.spawn import SUPPORTED_HARNESSES


def _parser():
    import otaman_cli.session_spawn as mod

    # the parser is built inside main(); reach it the way the module exposes it
    assert hasattr(mod, "main"), "session_spawn no longer exposes main()"
    return mod


def test_cli_does_not_keep_its_own_copy_of_the_harness_list() -> None:
    """Identity, not behaviour: a verbatim copy passes every behavioural test."""
    from pathlib import Path

    import otaman_cli.session_spawn as mod

    src = Path(mod.__file__).read_text(encoding="utf-8")
    assert "SUPPORTED_HARNESSES" in src, "cli no longer consumes core's harness list"
    assert 'default="claude-code"' not in src, (
        "a literal harness default has come back; core's SUPPORTED_HARNESSES is the home"
    )


def test_an_unsupported_harness_is_REFUSED_not_accepted_then_raised(capsys) -> None:
    """core raises NotImplementedError on an unknown harness. Refusing here names
    the legal set at the point of entry instead.

    This is the gap core's own comment predicted for `routing.yaml`
    (spawn.py:33-34): a schema that accepts `harness: gemini` while the spawn
    path raises on it. cli's argv surface is now closed; the schema's is not —
    reported to router-agent, not fixed here.
    """
    import otaman_cli.session_spawn as mod

    argv = [
        "--agent",
        "cli-agent",
        "--repo",
        "r",
        "--project-root",
        "/tmp",
        "--harness",
        "gemini",
    ]
    with pytest.raises(SystemExit) as exc:
        mod.main(argv)
    assert exc.value.code == 2, "an unsupported harness must be refused, not accepted"
    err = capsys.readouterr().err
    assert "gemini" in err
    for supported in SUPPORTED_HARNESSES:
        assert supported in err, "the refusal must name the legal set"


def test_the_default_is_cores_first_supported_harness() -> None:
    assert SUPPORTED_HARNESSES, "core declares no harness at all"
    assert SUPPORTED_HARNESSES[0] == "claude-code", (
        "core's first harness changed; cli's default follows it automatically, but "
        "this pins that the change was deliberate"
    )
