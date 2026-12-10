"""human-attestation-integrity 2.3 — a non-durable attestation must not read as
a completed act.

The spec names the exact defect string: `committed (push pending)` as a bare
success. Measured before the fix, `otaman spec approve` on a worktree whose push
failed returned that tail, handed it to `UI.ok`, and exited 0 — a success-shaped
result for a record that exists in one worktree and is invisible to anyone who
branches over it.

Design D4 leaves the remedy to this repo. The remedy chosen: the non-durable
tails LEAD with a shared `NOT_DURABLE_MARKER` constant, and renderers test that
constant via `is_durable_result` rather than matching prose — one home for the
marker, no drift between writer and reader. The exit code still says the verb
ran; the line says what is missing.
"""

from __future__ import annotations

import pytest

from otaman_cli.console.lifecycle import (
    DURABLE,
    LOCAL_ONLY,
    NOT_DURABLE_MARKER,
    UNCOMMITTED,
    _durability_suffix,
    classify_durability,
    is_durable_result,
)

# ---------------------------------------------------------------------------
# the classifier


@pytest.mark.parametrize(
    ("committed", "pushed", "token"),
    [
        (True, True, DURABLE),
        (True, False, LOCAL_ONLY),
        (False, False, UNCOMMITTED),
        (False, True, UNCOMMITTED),  # cannot be pushed if not committed
    ],
)
def test_the_three_durability_states(committed: bool, pushed: bool, token: str):
    assert classify_durability(committed, pushed) == token


# ---------------------------------------------------------------------------
# the reported line


def test_the_named_defect_string_is_gone():
    """The spec names `committed (push pending)` as the defect. It must not be
    producible by any combination."""
    for committed in (True, False):
        for pushed in (True, False):
            assert "committed (push pending)" not in _durability_suffix(committed, pushed, "detail")


def test_a_local_only_record_leads_with_the_marker(capsys):
    tail = _durability_suffix(True, False, "detail")

    assert NOT_DURABLE_MARKER in tail
    assert "NOT pushed" in tail
    # names the consequence, not just the state — the reason the old line was
    # insufficient is that "push pending" sounds like a queued step
    assert "only in this worktree" in tail


def test_an_uncommitted_record_says_so_distinctly():
    """Uncommitted and local-only are different fixes: commit vs push."""
    uncommitted = _durability_suffix(False, False, "hook refused")
    local_only = _durability_suffix(True, False, "")

    assert NOT_DURABLE_MARKER in uncommitted
    assert "NOT committed" in uncommitted
    assert "hook refused" in uncommitted, "the cause must survive into the line"
    assert uncommitted != local_only


def test_a_durable_record_carries_no_caveat():
    """The requirement's second scenario: reads as complete, no caveat."""
    tail = _durability_suffix(True, True, "")

    assert NOT_DURABLE_MARKER not in tail
    assert "⚠" not in tail
    assert tail == " — committed + pushed"


# ---------------------------------------------------------------------------
# the predicate renderers use


def test_is_durable_result_tracks_the_marker():
    durable = "x → spec-approved (by roman)" + _durability_suffix(True, True, "")
    local = "x → spec-approved (by roman)" + _durability_suffix(True, False, "")
    none = "x → spec-approved (by roman)" + _durability_suffix(False, False, "d")

    assert is_durable_result(durable) is True
    assert is_durable_result(local) is False
    assert is_durable_result(none) is False


def test_the_predicate_reads_the_shared_constant_not_a_copy():
    """Writer and reader share one home for the marker, so they cannot drift.

    Asserted by construction: a message carrying the constant is non-durable
    whatever the surrounding prose, and one that does not is durable.
    """
    assert is_durable_result(f"anything {NOT_DURABLE_MARKER} anything") is False
    assert is_durable_result("a line that happens to mention push pending") is True


# ---------------------------------------------------------------------------
# the CLI no longer success-shapes a local-only attestation


def _render(message: str, capsys) -> str:
    """Drive the real render branch in cmd `spec approve`."""
    from otaman_cli.console.lifecycle import is_durable_result as durable
    from otaman_cli.ui import UI

    if durable(message):
        UI.ok(message)
    else:
        UI.warn(message)
    return capsys.readouterr().out


def test_the_cli_render_branch_exists_and_is_wired(capsys):
    """Wiring, asserted on the source of the real command rather than on a
    reimplementation: a behavioural test of my local copy would stay green if
    the call were dropped from cmd_spec."""
    import inspect

    from otaman_cli.commands import spec as spec_cmd

    src = inspect.getsource(spec_cmd._cmd_approve)
    assert "is_durable_result" in src, "the approve path no longer consults durability"
    assert "UI.warn(message)" in src, "a non-durable attestation is styled as success again"
    # and the success path is still reachable for a durable one
    assert "UI.ok(message)" in src


def test_a_durable_message_renders_as_success_and_a_local_one_does_not(capsys):
    durable_out = _render("done" + _durability_suffix(True, True, ""), capsys)
    local_out = _render("done" + _durability_suffix(True, False, ""), capsys)

    assert durable_out != local_out
    assert NOT_DURABLE_MARKER in local_out
    assert NOT_DURABLE_MARKER not in durable_out
