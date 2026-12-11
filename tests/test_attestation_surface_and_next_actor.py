"""human-attestation-integrity 2.1 / 2.2 / 2.4 / 2.5 and seam 3.1.

Three defects, all measured on this program before the fix:

1. `advance_to_spec_approved` hardcoded `via otaman -i`, so `otaman spec approve`
   from a terminal recorded the CONSOLE. One writer, two callers, one surface.
2. the in-flight next-actor answered `_unticked_owners(text)` — who the WORK
   belongs to, not who may ACT. For this very change it reported
   `cli-agent, core-agent, specs-agent` through four hours of being
   dispatch-refused at `authored`, when only the human could move it.
3. the console's key-offer matched the literal `"ratify"` in the RENDERED
   next-actor string, so a human act spelled any other way — `spec-approve` is —
   got no key while the screen said the human was the blocker.

Seam 3.1 requires this side assert against CORE's constants and CORE's
derivation, never a local copy and never a re-derivation. core-agent asked
specifically for an AST guard rather than a string grep, "a string grep will not
see a re-derivation" (20261210T210626).
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path

import pytest
from otaman_core.next_actor import HUMAN
from otaman_core.spec_lifecycle import (
    ATTESTATION_SURFACES,
    SURFACE_MARKER,
    attestation_surface,
    parse_spec_policy,
)

from otaman_cli import lifecycle as L

CONSOLE = ATTESTATION_SURFACES[ATTESTATION_SURFACES.index("console")]
CLI = ATTESTATION_SURFACES[ATTESTATION_SURFACES.index("cli")]
BLOCK = parse_spec_policy({"enforcement": "block"})
TASKS = "- [ ] 1.1 a thing @otaman-cli\n- [ ] 1.2 another @otaman-core\n"


# ---------------------------------------------------------------------------
# 2.1 / 2.2 — the surface is required, validated, and recorded


def test_the_writers_require_a_surface_with_no_default():
    """A default is how the defect returns: every caller silently gets one
    surface. Asserted on the signatures, since a default is invisible at the
    call sites that would then be wrong."""
    from otaman_cli.console.artifacts import advance_to_spec_approved
    from otaman_cli.console.lifecycle import archive_change, ratify_change

    for fn in (advance_to_spec_approved, ratify_change, archive_change):
        param = inspect.signature(fn).parameters["surface"]
        assert param.default is inspect.Parameter.empty, (
            f"{fn.__name__} gave `surface` a default — a caller can now record a "
            "surface it did not use"
        )
        assert param.kind is inspect.Parameter.KEYWORD_ONLY


@pytest.mark.parametrize("surface", ["otaman -i", "tui", "", "CONSOLE"])
def test_an_unknown_surface_is_refused_before_anything_is_written(surface: str, tmp_path: Path):
    """Refused in cli as well as in core's writer, so a bad surface fails before
    the approver lookup and the stage edit rather than after a partial write."""
    from otaman_cli.console.artifacts import advance_to_spec_approved
    from otaman_cli.console.bus import Program

    ok, msg = advance_to_spec_approved(
        Program(name="p", root=tmp_path), "whatever", surface=surface
    )

    assert ok is False
    assert "unknown attestation surface" in msg
    # the refusal names the vocabulary, from core
    for known in ATTESTATION_SURFACES:
        assert known in msg


def test_the_surface_vocabulary_is_never_spelled_in_this_repo():
    """Seam 3.1, by AST rather than grep (core-agent's ask).

    A string grep cannot tell a local *copy* of the vocabulary from a reference
    to core's. This walks every cli module and fails on an assignment whose value
    is a tuple/list/set literal of the surface names — the shape a local copy
    takes — while a bare reference to core's constant is untouched.
    """
    root = Path(L.__file__).resolve().parent
    known = set(ATTESTATION_SURFACES)
    offenders: list[str] = []

    for path in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for value in ast.walk(node.value):
                if not isinstance(value, ast.Tuple | ast.List | ast.Set):
                    continue
                names = {
                    e.value
                    for e in value.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                }
                if names and names <= known and len(names) > 1:
                    offenders.append(f"{path.name}:{node.lineno}: {sorted(names)}")

    assert not offenders, (
        "these modules carry a LOCAL COPY of core's ATTESTATION_SURFACES; read "
        f"otaman_core.spec_lifecycle.ATTESTATION_SURFACES instead: {offenders}"
    )


def test_each_surface_round_trips_through_cores_reader(tmp_path: Path):
    """What the spec asks for: a reader distinguishes a console decision from a
    CLI one. Asserted through core's own `attestation_surface`, not by matching
    our own commit text."""
    from otaman_core.spec_lifecycle import format_attestation

    for surface in ATTESTATION_SURFACES:
        rendered = format_attestation("roman", surface=surface, at="2026-12-10T00:00:00Z")
        assert attestation_surface(rendered) == surface
        assert f"{SURFACE_MARKER} {surface}" in rendered


# ---------------------------------------------------------------------------
# 2.4 — the next actor is who may ACT, not who owns the work


def test_a_gate_refused_change_names_the_human_and_the_act():
    """The measured defect: `authored` + enforcement=block reported three agents,
    all of whom the dispatch gate refuses."""
    got = L._inflight_next_actor(
        {"schema": "spec-driven", "stage": "authored"}, "demo", L._unticked_owners(TASKS), BLOCK
    )

    assert got.startswith(HUMAN)
    assert "spec-approve" in got
    assert "cli-agent" not in got, "a gate-refused agent is still being offered"
    assert "core-agent" not in got


def test_a_permitted_change_still_names_the_agents():
    """The other half of D1: a fix that only ADDS the human must still fail."""
    got = L._inflight_next_actor(
        {"schema": "spec-driven", "stage": "spec-approved"},
        "demo",
        L._unticked_owners(TASKS),
        BLOCK,
    )

    assert "cli-agent" in got and "core-agent" in got
    assert HUMAN not in got


def test_an_unevaluated_gate_says_so_rather_than_guessing():
    """A DEFAULT SpecPolicy is permissive — it allows the gate and hands back the
    agents, which is the wrong answer. Measured while building this: with
    `SpecPolicy()` an `authored` change still reported its three agents. So no
    policy means no verdict, said out loud (no-silent-success clause 2)."""
    got = L._inflight_next_actor(
        {"schema": "spec-driven", "stage": "authored"}, "demo", L._unticked_owners(TASKS), None
    )

    assert "gate not evaluated" in got


def test_the_act_is_rendered_as_core_gives_it():
    """core's `act` already carries the change name and the how. Appending the
    name again produced `spec-approve demo (...) demo`; this pins the field being
    rendered as-is."""
    got = L._inflight_next_actor(
        {"schema": "spec-driven", "stage": "authored"}, "demo", L._unticked_owners(TASKS), BLOCK
    )

    assert got.count("demo") == 1


def test_both_renderers_share_one_derivation():
    """Gate 3.1's lesson, applied: a rule computed twice drifts, and this is the
    rule that was wrong in BOTH places. Both renderers call `_inflight_verdict`
    (which is also what populates the `human_act` projection)."""
    src = inspect.getsource(L)

    assert src.count("_inflight_verdict(") >= 3, "expected one def + both call sites"
    # and neither renderer answers with the WORK's owners any more
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith(("next_actor=", "next_actor =", "next_actor, human_act")):
            assert "_unticked_owners" not in stripped, (
                "a renderer still answers with the work's owners rather than who may act"
            )


def test_every_human_routed_row_carries_the_act_projection():
    """The gap `test_console_authored_advance` caught: the in-flight branch got
    the projection and the ratify-blocked COMPLETE branch did not, so the
    console's key was inert for exactly the rows gate 3.1 routes to the human."""
    rendered, act, actors = L._completed_verdict({"schema": "spec-driven"}, "done-change")

    assert rendered.startswith(HUMAN), "fixture is not the ratify-blocked shape"
    assert act == "ratify", "a human-routed complete row carries no act"

    approved, approved_act, approved_actors = L._completed_verdict(
        {"schema": "spec-driven", "approved_by": "roman (ratified: ...)"}, "done-change"
    )
    assert not approved.startswith(HUMAN)
    assert approved_act is None, "an already-approved row must offer no human act"
    # the actors projection came with it (nudge-target routing, core 20261210T223519)
    assert actors == (HUMAN,)
    assert approved_actors == ("spec-agent",)


# ---------------------------------------------------------------------------
# 2.4 — the console's key reads the predicate, not the rendering


def test_the_console_key_offer_does_not_match_prose():
    """It required the literal "ratify" in the rendered next-actor string, so a
    human act spelled any other way got no key. Asserted on the real source."""
    from otaman_cli.console import app as console_app

    src = inspect.getsource(console_app.LifecycleScreen.action_ratify)

    assert "_human_can_act" in src, "the offer no longer consults the projection"
    assert '"ratify" not in row.next_actor' not in src

    # The DOCSTRING names what the code must not do, so it is stripped before
    # asserting — the third time a docstring has tripped a source assertion in
    # this repo, and the reason the other guards use ast rather than substrings.
    predicate_src = inspect.getsource(console_app.LifecycleScreen._human_can_act)
    fn = ast.parse(textwrap.dedent(predicate_src)).body[0]
    stmts = [
        n for n in fn.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
    ]
    code = "\n".join(ast.unparse(n) for n in stmts)

    # reads the row's projection...
    assert "human_act" in code
    # ...and does NOT read the filesystem on a render path, which is what
    # test_console_no_render_path_io refused when the first version did.
    assert "read_openspec" not in code
    assert "next_actor" not in code, "back to matching the rendered string"
