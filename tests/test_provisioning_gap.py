"""test-environment-provisioning 3.x — the iteration contract.

Design D4: when a test iteration cannot proceed without a privileged action, it
STATES THE GAP AND STOPS — naming the port or package that was not declared. Not
asking a human, and not skipping the check and continuing.

Both halves of that are paid-for rules, not preferences:

- stating beats ASKING, because a session blocked on an unanswered prompt is
  alive, still claims to be working, cannot time out, and cannot be reached by a
  bus message. Three such halts cost ~11 hours of fleet delivery on 2026-09-25.
- stating beats SKIPPING, because a skipped check reporting success is the
  no-silent-success failure this fleet keeps paying for.

ONE home, because iteration 1 grew three ad-hoc shapes for this situation.
"""

from __future__ import annotations

import inspect
import io

import pytest

from otaman_cli import provisioning_gap as pg

DECLARED = {"test-environment": {"ports": ["8090-8092", 9000], "packages": ["nodejs", "jq"]}}
DECLARES_NOTHING: dict = {}


# ------------------------------------------------------------------- 3.1


def test_a_declared_port_is_no_gap() -> None:
    assert pg.gap_for_port(9000, DECLARED) is None


def test_a_port_inside_a_declared_RANGE_is_no_gap() -> None:
    """Core expands ranges; this consumer must not re-implement that."""
    assert pg.gap_for_port(8091, DECLARED) is None


def test_an_undeclared_port_names_the_port_and_the_declaration() -> None:
    gap = pg.gap_for_port(8080, DECLARED)
    assert gap is not None
    assert gap.value == "8080", "the gap does not name the port"
    assert gap.declaration == "test-environment.ports", (
        "the gap does not name the declaration that should carry it: " + gap.declaration
    )


def test_an_undeclared_package_names_the_package_and_the_declaration() -> None:
    gap = pg.gap_for_package("postgresql", DECLARED)
    assert gap is not None
    assert gap.value == "postgresql"
    assert gap.declaration == "test-environment.packages"


def test_an_absent_block_is_a_gap_not_a_pass() -> None:
    """`declares_nothing` is honest; it is not "everything is declared"."""
    gap = pg.gap_for_port(8080, DECLARES_NOTHING)
    assert gap is not None
    assert "no test-environment block" in gap.note, gap.note


def test_the_report_exits_non_zero_with_its_own_code() -> None:
    """Distinct from 1 (a test failed) and 2 (usage): the ENVIRONMENT was not ready.

    A caller that cannot tell those apart retries the wrong one.
    """
    buf = io.StringIO()
    rc = pg.report_gap(pg.gap_for_port(8080, DECLARED), stream=buf)
    assert rc == pg.EXIT_PROVISIONING_GAP
    assert rc not in (0, 1, 2), f"the gap code collides with a test failure or usage error: {rc}"


def test_the_report_states_what_it_refuses_to_do() -> None:
    buf = io.StringIO()
    pg.report_gap(pg.gap_for_package("postgresql", DECLARED), stream=buf)
    out = buf.getvalue()
    assert "postgresql" in out
    assert "test-environment.packages" in out, "the report does not say where to declare it"
    assert "NOT performing a privileged action" in out, out
    assert "NOT skipping" in out, out


def test_the_helper_never_prompts() -> None:
    """D4's first half, asserted structurally.

    A TTY branch is how a "state the gap" helper grows into an "ask the human" one
    — and the halt it produces cannot time out or be reached by a bus message.
    """
    import ast

    # Parsed, not grepped. The first draft searched the SOURCE TEXT and failed on
    # correct code: this module's own docstring says "there is no `input()` here",
    # which contains the string the guard looked for. That is the fifth instance of
    # documentation satisfying a text guard in this repo, and the answer is the same
    # every time — ask the AST what the code CALLS.
    tree = ast.parse(inspect.getsource(pg))
    called = {
        getattr(n.func, "id", None) or getattr(n.func, "attr", None)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
    }
    for forbidden in ("input", "getpass", "isatty", "confirm_destructive_operation"):
        assert forbidden not in called, (
            f"the gap reporter calls {forbidden!r} — D4 rules that stating the gap "
            "beats asking, because a session blocked on a prompt is alive, claims to "
            "be working, cannot time out, and cannot be reached by a bus message"
        )


def test_the_field_names_come_from_core_not_from_here() -> None:
    """The schema says consumers read the constants (seam 4.1). A second spelling
    of `ports`/`packages` here would drift the moment core renamed one."""
    src = inspect.getsource(pg)
    assert "TEST_ENVIRONMENT_KEY" in src and "PORTS_FIELD" in src and "PACKAGES_FIELD" in src, (
        "the module spells the declaration's field names instead of importing core's"
    )


# ------------------------------------------------------------------- 3.2


def test_a_not_run_verdict_is_never_truthy() -> None:
    """3.2 — "never counted toward a pass".

    `if result:` must not read as success. A boolean cannot carry "could not
    look": every surface that reduced this to False counted it a failure, and
    every surface that reduced it to True counted it a pass.
    """
    nr = pg.not_run("port bind", "8080 is not declared")
    assert not nr
    assert bool(nr) is False


def test_a_not_run_verdict_carries_its_reason() -> None:
    nr = pg.not_run("package check", "jq absent and undeclared")
    assert nr.reason == "jq absent and undeclared"
    assert nr.check == "package check"


def test_not_run_is_distinguishable_from_a_plain_false() -> None:
    """A caller must be able to tell "did not run" from "ran and failed"."""
    assert isinstance(pg.not_run("c", "r"), pg.NotRun)
    assert not isinstance(False, pg.NotRun)


# ------------------------------------------------------------------- 3.3


def test_the_uncovered_list_is_not_empty() -> None:
    assert pg.UNCOVERED, "a gap reporter claiming no blind spots cannot be right"


MANDATORY = {"shelled-out script", "harness refuses"}


def test_the_two_instances_3_3_requires_by_name_are_present() -> None:
    anchors = {u.anchor for u in pg.UNCOVERED}
    missing = sorted(MANDATORY - anchors)
    assert not missing, f"3.3 names these by name and they are absent: {missing}"


@pytest.mark.parametrize("entry", pg.UNCOVERED, ids=lambda u: u.anchor)
def test_each_uncovered_entry_still_anchors_to_the_module(entry) -> None:
    """The stale-entry test — "so the register cannot quietly widen".

    If the anchor is gone the instance was either covered (delete the entry) or the
    wording moved (re-anchor it). Both need a human; neither may be silent.
    """
    src = inspect.getsource(pg)
    assert entry.anchor in src, (
        f"{entry.what!r} is anchored to {entry.anchor!r}, which no longer appears in "
        "the module. Covered? Delete the entry. Moved? Re-anchor it."
    )


@pytest.mark.parametrize("entry", pg.UNCOVERED, ids=lambda u: u.anchor)
def test_each_uncovered_entry_gives_a_mechanism(entry) -> None:
    assert len(entry.why.strip()) > 60, f"{entry.what}: `why` is a label, not a reason"


def test_the_held_port_case_is_named_as_deploys_not_ours() -> None:
    """The distinction that matters operationally.

    A DECLARED port already bound is deploy's task 2.2 — it refuses by name and
    identifies the holder without stopping it. Conflating that with "undeclared"
    would send the operator to edit a declaration that is already correct.
    """
    assert any("held by another listener" in u.anchor for u in pg.UNCOVERED)
