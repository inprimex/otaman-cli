"""`init` reimplemented the shared flag-shape test, and the copy was STRICTER.

`unknown_flags`'s docstring names this as the last outstanding copy:

    * `otaman init` already refuses, via a local `_unsupported_flags` copy; this
      is that copy's one home, so the three cannot drift apart again (D1).

Read as a to-do, that says "consolidate it". Consolidating it naively would have
been a regression, which is why the difference was measured before being removed.

Exhausting this verb's token space, the old local copy and the shared detector
disagreed on exactly two inputs:

    local refuses, shared exempts:  `-`  and a negative number (`-5`, `-2.5`)
    shared refuses, local exempts:  nothing

`unknown_flags` exempts a bare `-` as a conventional stdin placeholder and `-5`
as a negative number, because neither is a mistyped FLAG — correct for a verb
whose positional is a VALUE. `init`'s positional is a CONFIG PATH, and neither is
a path, so letting them fall through would have `init` try to read a file called
`-`. The local copy was stricter, not drifted, and the strictness suits the verb.

So the shape decision moved to the shared home and `init`'s extra strictness is
now explicit and asserted, rather than an undocumented divergence that the next
consolidation would silently erase.

The oracle is EQUIVALENCE WITH THE PREVIOUS IMPLEMENTATION, reconstructed here,
over the whole argv space — not a spot check. The first attempt produced the
right SET and the wrong ORDER on 216 of 1111 shapes (it appended the extra-strict
tokens after the shared ones); nothing but a full diff would have caught that,
because every individual token was classified correctly.
"""

from __future__ import annotations

import itertools

import pytest

from otaman_cli.commands.init import _INIT_FLAGS, _is_negative_number, _unsupported_flags


#: Reconstruction of the implementation this replaced. Kept so the equivalence
#: claim stays checkable after the original is gone.
def _previous_implementation(args: list[str]) -> list[str]:
    out: list[str] = []
    for a in args:
        if a.startswith("-") and a not in _INIT_FLAGS and a not in out:
            out.append(a)
    return out


_TOKENS = ["--update", "-", "-5", "-2.5", "--zz", "path.yaml", "--shell", "-x", "--update=1", ""]


def _argv_space(depth: int = 4) -> list[list[str]]:
    return [list(c) for n in range(depth) for c in itertools.product(_TOKENS, repeat=n)]


def test_it_is_equivalent_to_the_implementation_it_replaced() -> None:
    """Order included. The set being right is not enough — the refusal message
    joins this list, so the operator sees the tokens in the order they typed."""
    cases = _argv_space()
    assert len(cases) > 1000, "the argv space shrank; this no longer exhausts it"
    bad = [c for c in cases if _unsupported_flags(list(c)) != _previous_implementation(list(c))]
    assert not bad, (
        f"{len(bad)} of {len(cases)} argv shapes changed behaviour. First few: "
        + "; ".join(
            f"{c} new={_unsupported_flags(list(c))} old={_previous_implementation(list(c))}"
            for c in bad[:3]
        )
    )


def test_the_shape_decision_comes_from_the_SHARED_home() -> None:
    """D1, asserted by OBSERVING the delegation rather than grepping for it.

    The shared detector is patched to exempt everything. `init` must then stop
    refusing the tokens only the shared rule knows about (`--zz`), while still
    refusing the two it is independently strict about (`-`, `-5`). A
    reimplementation would ignore the patch and keep refusing `--zz`.

    The first version of this test patched the detector to return a SENTINEL and
    asserted the sentinel came back. That could never pass: `_unsupported_flags`
    iterates argv and tests membership, so a token absent from argv cannot appear
    in its output. The instrument was wrong, not the code — a reminder that a
    failing new guard is a claim about the guard as much as about the subject.
    """
    import otaman_cli.commands as shared_mod
    import otaman_cli.commands.init as init_mod

    real = shared_mod.unknown_flags
    try:
        shared_mod.unknown_flags = lambda args, known: []
        got = init_mod._unsupported_flags(["--zz", "-", "-5"])
        assert "--zz" not in got, (
            "`init` still refused `--zz` while the shared detector exempted "
            f"everything, so it carries its own copy of the shape test. Got: {got}"
        )
        assert got == ["-", "-5"], f"init's own extra strictness did not survive the patch: {got}"
    finally:
        shared_mod.unknown_flags = real

    # Control: with the real detector, `--zz` IS refused — otherwise the
    # assertion above would hold for a detector that refuses nothing at all.
    assert "--zz" in _unsupported_flags(["--zz"]), "the real detector no longer refuses `--zz`"


@pytest.mark.parametrize("token", ["-", "-5", "-2.5"])
def test_init_still_refuses_what_the_shared_detector_exempts(token: str) -> None:
    """init's extra strictness, now explicit. These are not mistyped flags — the
    shared detector is right to exempt them for a verb taking a VALUE. They are
    also not config PATHS, which is what this verb's positional is."""
    assert token in _unsupported_flags([token]), (
        f"`otaman init {token}` is no longer refused. It would fall through to the "
        "positional, and `init` would try to read a config file by that name."
    )


def test_the_real_flags_are_still_accepted() -> None:
    """A detector that refuses everything is as wrong as one that refuses nothing."""
    for flag in sorted(_INIT_FLAGS):
        assert _unsupported_flags([flag]) == [], f"a real init flag was refused: {flag}"
    assert _unsupported_flags(["platform.yaml"]) == [], "a config path was refused"


@pytest.mark.parametrize(
    "token, expected",
    [
        ("-5", True),
        ("-2.5", True),
        ("-0", True),
        ("-", False),
        ("--update", False),
        ("-x", False),
        ("5", False),
        ("", False),
        ("-1e3", True),
    ],
)
def test_negative_number_detection(token: str, expected: bool) -> None:
    """Pinned separately because it is the half most likely to be 'simplified' to
    `token[1:].isdigit()`, which would misclassify `-2.5` and `-1e3`."""
    assert _is_negative_number(token) is expected, f"{token!r}"
