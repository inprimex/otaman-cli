"""generated-artifact-quality 2.1 clause 6: the gate record is shown where a
person opens a proposal to decide, with the reasons, and a pass never hides a fail.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from otaman_core.scr_template import SECTION_KEYS, render

from otaman_cli.spec_gate_surface import Critique, combine, critiques_for, read_result

SUBJECT = "Add pagination"
STEM = "20270101T100000-alpha-agent-to-human-add-pagination"


def _result(verdict: str, critic: str, *, pass_index: int = 1, stem: str = STEM) -> str:
    link = f"proposal: {stem}\n" if stem else ""
    return (
        "---\nid: x\nfrom: beta-agent\nto: alpha-agent\n"
        "type: spec-proposal-critique-result\n---\n\n"
        f"## Subject: Critique: {SUBJECT} — {verdict}\n\n"
        f"verdict: {verdict}\ncritic: '{critic}'\npass_index: {pass_index}\n"
        f"findings:\n- item: 1\n  result: {verdict}\n  note: {critic} says {verdict}\n"
        f"{link}"
    )


@pytest.fixture
def program_root(tmp_path, monkeypatch):
    """A program with one proposal scoring below 100 and two verdicts on it."""
    root = tmp_path / "otaman-sandbox"
    active = root / ".agents" / "bus" / "active"
    active.mkdir(parents=True, exist_ok=True)
    (root / ".agents" / "bus" / "acks").mkdir(exist_ok=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1'\nrepos:\n- name: demo-app\n  path: ../demo-app\n"
        "  owner: alpha-agent\n",
        encoding="utf-8",
    )
    sections = {key: f"Concrete text for {key}." for key in SECTION_KEYS}
    sections["routing"] = "nosuch-repo"
    scr = render(SUBJECT, sections=sections)
    (active / f"{STEM}.md").write_text(
        f"---\nid: {STEM}\nfrom: alpha-agent\nto: human\ntype: spec-change-request\n"
        f"timestamp: 2027-01-01T10:00:00+00:00\n---\n\n"
        f"## Subject: {SUBJECT}\n\n{scr}\n",
        encoding="utf-8",
    )
    # The fail is the OLDER pass and sorts first, so neither file order nor the
    # highest pass index would surface it.
    (active / "1-critique-fail.md").write_text(_result("fail", "gamma-agent"), encoding="utf-8")
    (active / "2-critique-pass.md").write_text(
        _result("pass", "beta-agent", pass_index=2), encoding="utf-8"
    )
    monkeypatch.chdir(root)
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    return root


def test_a_pass_does_not_hide_another_critics_fail():
    found = combine(
        [
            Critique(verdict="pass", critic="b", pass_index=2),
            Critique(verdict="fail", critic="a", pass_index=1),
        ]
    )
    assert [c.verdict for c in found] == ["fail", "pass"]


def test_a_later_pass_supersedes_the_same_critic():
    found = combine(
        [
            Critique(verdict="fail", critic="a", pass_index=1),
            Critique(verdict="pass", critic="a", pass_index=2),
        ]
    )
    assert [c.verdict for c in found] == ["pass"]


def test_a_result_naming_another_proposal_is_not_matched_by_title():
    other = read_result(_result("fail", "a", stem="some-other-scr"))
    assert critiques_for([other], stem=STEM, subject=SUBJECT) == []
    untagged = read_result(_result("fail", "a", stem=""))
    assert [c.verdict for c in critiques_for([untagged], stem=STEM, subject=SUBJECT)] == ["fail"]


def _assert_full_record(text: str) -> None:
    assert "affected repo 'nosuch-repo' is not declared" in text, (
        "the finding that lowered the score"
    )
    assert "gamma-agent says fail" in text
    assert "beta-agent says pass" in text
    assert "fail — worst of 2 verdicts" in text


@pytest.mark.parametrize(
    "args",
    [["list"], ["show", STEM], ["reject", STEM]],
    ids=["list", "show", "reject"],
)
def test_approve_shows_the_gate_record(program_root, capsys, monkeypatch, args):
    from otaman_cli.commands.approve import cmd_approve

    # Declining the confirmation: the record must already be on screen by then.
    declined = SimpleNamespace(approved=False)
    monkeypatch.setattr("otaman_cli.hitl.adapters.confirm_human_decision", lambda *a, **k: declined)
    cmd_approve(args)
    _assert_full_record(capsys.readouterr().out)


def test_show_decides_nothing(program_root, capsys):
    from otaman_cli.commands.approve import cmd_approve

    before = sorted(p.name for p in program_root.rglob("*") if p.is_file())
    assert cmd_approve(["show", STEM]) == 0
    assert sorted(p.name for p in program_root.rglob("*") if p.is_file()) == before


def test_console_decision_view_shows_the_gate_record(program_root, tmp_path):
    pytest.importorskip("textual")
    from textual.widgets import Static

    from otaman_cli.console.app import OtamanConsole, ProposalScreen
    from otaman_cli.console.bus import Program, list_human_queue

    program = Program(name="demo", root=program_root)
    [row] = [p for p in list_human_queue(program) if p.msg_type == "spec-change-request"]
    assert "critique fail" in row.gate_suffix

    async def go() -> str:
        app = OtamanConsole([program], search_root=program_root)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.push_screen(ProposalScreen(program, row))
            await pilot.pause()
            shown = app.screen.query_one("#proposal-gate").query_one(Static)
            text = str(shown.render())
            await app.action_quit()
        return text

    _assert_full_record(asyncio.run(go()))


def test_a_file_that_is_not_utf8_does_not_break_the_listing(program_root, capsys):
    from otaman_cli.commands.approve import cmd_approve

    bad = program_root / ".agents" / "bus" / "active" / "3-critique-bad.md"
    bad.write_bytes(b"---\ntype: spec-proposal-critique-result\n---\n\x97\n")
    assert cmd_approve(["list"]) == 0
    _assert_full_record(capsys.readouterr().out)
