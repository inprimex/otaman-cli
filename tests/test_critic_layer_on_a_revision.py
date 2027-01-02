"""spec-proposal-constitutional-gate 1.8: the reason on a revision's row.

The bus messages are the ones otaman-plugin writes with gate 1.11 (a revised
proposal shares its first request's limit): it files its notices under the first
stem and names the filed one where it can. ``tests/data/critic_chain`` holds what
the plugin wrote in three programs; where the installed plugin has 1.11, the same
three are also filed live.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from test_critic_layer_on_the_row import (
    client,
    declare_gate_without_sessions,
    propose,
    runner,
    scd,
    turn_on,
)
from test_critic_layer_on_the_row import root as root  # noqa: PLC0414 - fixture

from otaman_cli.console.bus import Program, gate_record, list_human_queue

CAPTURED = Path(__file__).parent / "data" / "critic_chain"
PASSES = "2 critique passes already requested; a third is refused"
LIMIT = "the limit of 3 sessions per proposal (max-sessions) is reached"


def _active(root) -> Path:
    return root / ".agents" / "bus" / "active"


def _file(root, title: str, revises: str = "") -> str:
    before = set(_active(root).glob("*spec-change-request*.md"))
    propose(["--revises", revises] if revises else [], title=title)
    (new,) = set(_active(root).glob("*spec-change-request*.md")) - before
    return new.stem


def third_pass(root) -> None:
    turn_on(root, "auto-start: true, max-sessions: 0")
    runner()
    one = _file(root, "One")
    two = _file(root, "Two", one)
    _file(root, "Three", two)


def left_out(root) -> None:
    from otaman_core.critic_session import reserve_session

    turn_on(root, "auto-start: true, max-sessions: 3")
    runner()
    one = _file(root, "One")
    # What the runner does when it starts a session.
    for critic in ("repo-a-agent", "repo-b-agent"):
        assert reserve_session(root, one, critic=critic, pass_index=1).allowed
    _file(root, "Two", one)


def failed_start(root) -> None:
    turn_on(root)
    runner()
    one = _file(root, "One")
    client.endpoint_path().unlink()
    _file(root, "Two", one)


SCENARIOS = {f.__name__: f for f in (third_pass, left_out, failed_start)}


def _details(root) -> dict[str, tuple[str, str]]:
    """``{title: (row annotation, detail)}`` for every proposal on the bus."""
    program = Program(name="demo", root=root)
    return {
        row.subject.split()[-1]: (row.gate_suffix, "\n".join(gate_record(program, row)))
        for row in list_human_queue(program)
        if row.msg_type == "spec-change-request"
    }


def check_third_pass(shown):
    assert f"critic not-run: {PASSES[:40]}" in shown["Three"][0]
    assert f"stage 2: not-run: {PASSES}" in shown["Three"][1]
    for other in ("One", "Two"):
        assert "a third is refused" not in shown[other][1]
        assert "requested from a fresh session" in shown[other][1]


def check_left_out(shown):
    assert f"stage 2: not-run (repo-b-agent): {LIMIT}" in shown["Two"][1]
    assert "max-sessions" not in shown["One"][1]


def check_failed_start(shown):
    assert "critic not-run: no runner" in shown["Two"][0]
    assert "no runner" not in shown["One"][1]
    assert "requested from a fresh session" in shown["One"][1]


CHECKS = {
    "third_pass": check_third_pass,
    "left_out": check_left_out,
    "failed_start": check_failed_start,
}


@pytest.mark.parametrize("name", sorted(CHECKS))
def test_with_the_messages_plugin_wrote(root, name):
    shutil.copytree(CAPTURED / name, root, dirs_exist_ok=True)

    CHECKS[name](_details(root))


@pytest.mark.parametrize("name", sorted(CHECKS))
def test_filed_live(root, name):
    if not hasattr(scd, "_chain"):
        pytest.skip("the installed otaman-plugin has no revision chain (gate 1.11)")
    SCENARIOS[name](root)

    CHECKS[name](_details(root))


def test_a_later_revision_is_told_of_the_pass_limit_too(root):
    """The dispatcher tells `human` once per proposal, naming the third filing."""
    shutil.copytree(CAPTURED / "third_pass", root, dirs_exist_ok=True)
    declare_gate_without_sessions(root)
    three = next(
        p for p in _active(root).glob("*spec-change-request*.md") if "Three" in p.read_text("utf-8")
    )
    four = three.with_name("20991231T000000-someone-to-human-spec-change-request.md")
    text = three.read_text("utf-8").replace("Three", "Four")
    four.write_text(text.replace("revises: ", f"revises: {three.stem}\nwas: "), "utf-8")

    assert f"stage 2: not-run: {PASSES}" in _details(root)["Four"][1]
