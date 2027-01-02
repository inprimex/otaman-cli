"""critique-depth-by-mistake-level 4.1: the critique is seen, and blocks nothing.

The state comes from otaman-core's own function, over result messages and cost
lines written into a throwaway program.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
import yaml

from otaman_cli import critique_view
from otaman_cli.commands.spec import _cmd_approve, cmd_spec
from otaman_cli.spec_gate_surface import parse_critique, render_lines, score_for

core = pytest.importorskip("otaman_core.requirement_critique")

from otaman_core.change_documents import documents_digest, requirement_documents  # noqa: E402

FINDINGS = """verdict: fail
findings:
  - item: 1
    result: pass
    note: 'nothing found'
  - item: 3
    result: comment
    note: 'no outcome for an empty list'
  - item: 2
    result: fail
    note: 'D2 and the second scenario collide'
"""


def reply(remarks: list[str]) -> str:
    text = yaml.safe_dump(
        {"verdict": "fail", "constitution_version": "1.0.0", "findings": [], "remarks": remarks}
    )
    return "reply as the critic returned it:\n" + "\n".join(f"> {x}" for x in text.splitlines())


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        yaml.dump(
            {
                "project": "demo",
                "version": "1.0",
                "repos": [],
                "specs": {"path": "../specs"},
                "human-roster": [{"name": "roman", "email": "r@x.io", "roles": ["cto"]}],
            }
        ),
        "utf-8",
    )
    change = tmp_path / "specs" / "openspec" / "changes" / "my-change"
    change.mkdir(parents=True)
    (change / ".openspec.yaml").write_text("stage: authored\n", "utf-8")
    (change / "proposal.md").write_text("# Proposal\n", "utf-8")
    (change / "tasks.md").write_text("- [ ] 1.1 do it\n", "utf-8")
    monkeypatch.setenv("OTAMAN_HUMAN", "roman")
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.delenv("OTAMAN_AGENT", raising=False)
    monkeypatch.chdir(root)
    return root, change


def result(root: Path, change: Path, *, verdict="fail", body=FINDINGS, text=None, extra=""):
    digest = text or documents_digest(requirement_documents(change))
    (root / ".agents" / "bus" / "active" / "20270102T000000-c-to-o-critique-result.md").write_text(
        f"---\ntype: {core.RESULT_TYPE}\nchange: {change.name}\nverdict: {verdict}\n"
        f"level: 3\nmodel: sonnet\npass: 1\ntext: {digest}\ntimestamp: 2027-01-02T00:00:00+00:00\n"
        f"{extra}---\n\n{body}\n",
        "utf-8",
    )


def cost(root: Path, change: Path, **more) -> None:
    line = {"change": change.name, "critic": "web-agent", "pass": 1, "kind": "requirement"}
    line |= {"level": 3, "model": "sonnet", "at": "2027-01-02T00:00:00+00:00"} | more
    from otaman_core.critic_session import COST_RECORD

    path = root / COST_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def shown(root, change, **kw) -> str:
    return "\n".join(critique_view.requirement_lines(root, change, **kw))


def test_a_result_names_everything_and_puts_findings_first(program):
    root, change = program
    cost(root, change, usd=0.12, outcome="completed")
    result(root, change, body=FINDINGS + reply(["the title says otherwise"]))

    out = shown(root, change)

    assert "fail (level 3, sonnet, pass 1)" in out and "cost: 0.1200 USD (1 session)" in out
    assert out.index("item 2: fail") < out.index("item 3: comment") < out.index("remark: the title")
    assert out.index("remark: the title") < out.index("item 1: pass")
    assert core.NOT_LOOKED_FOR in out and "earlier text" not in out


def test_many_remarks_wait_for_a_request_and_findings_do_not(program):
    root, change = program
    result(root, change, body=FINDINGS + reply([f"r{n}" for n in range(30)]))

    short, whole = shown(root, change), shown(root, change, everything=True)

    assert "item 2: fail" in short and "item 3: comment" in short
    assert "r29" not in short and "23 more not shown: otaman spec status --remarks" in short
    assert "r29" in whole and "more not shown" not in whole


@pytest.mark.parametrize(
    "said",
    ["I think the second rule is wrong.", "findings: []\nverdict: pass\nalso: one more thing"],
)
def test_a_reply_in_another_shape_is_kept_whole(said):
    quoted = "\n".join(f"> {x}" for x in said.splitlines())

    got = critique_view.remarks_of(f"{critique_view.REPLY_MARK}\n{quoted}\nproposal: x\n")

    assert got == said.splitlines()


def test_a_body_without_rows_is_shown_as_it_is(program):
    root, change = program
    result(root, change, body="The scope says two things.\x1b[2J")

    out = shown(root, change)

    assert "The scope says two things." in out and "\x1b" not in out


def test_an_edit_after_the_critique_is_visible(program):
    root, change = program
    result(root, change)
    (change / "proposal.md").write_text("# Proposal, amended\n", "utf-8")

    assert "of an earlier text" in shown(root, change)


def test_not_run_and_running_name_why(program):
    root, change = program
    assert "not-run — the requirement critique is not turned on" in shown(root, change)

    result(root, change, verdict="not-run", extra="reason: no cleared critic\n")
    assert "not-run — no cleared critic" in shown(root, change)

    from datetime import UTC, datetime

    cost(root, change, at=datetime.now(UTC).isoformat())
    assert "running (level 3, sonnet, pass 1)" in shown(root, change)


def test_an_older_core_is_not_known_never_a_pass(program, monkeypatch):
    root, change = program
    monkeypatch.setitem(sys.modules, "otaman_core.requirement_critique", None)
    import otaman_core

    monkeypatch.delattr(otaman_core, "requirement_critique")

    assert "not known — this otaman-core cannot read it" in shown(root, change)


def test_the_real_core_is_the_one_used():
    assert critique_view._core() is core


# -- approve ---------------------------------------------------------------------------


def stage(change: Path) -> str:
    return yaml.safe_load((change / ".openspec.yaml").read_text("utf-8"))["stage"]


def test_approve_shows_a_failing_critique_and_goes_through(program, capsys):
    root, change = program
    result(root, change)

    assert _cmd_approve(root, ["my-change"]) == 0

    out = capsys.readouterr().out
    assert out.index("item 2: fail") < out.index("spec-approved")
    assert stage(change) == "spec-approved"


@pytest.mark.parametrize("answer, code, after", [("y", 0, "spec-approved"), ("", 1, "authored")])
def test_at_a_terminal_the_person_confirms_after_reading(
    program, capsys, monkeypatch, answer, code, after
):
    root, change = program
    result(root, change)
    asked = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    def read(question):
        asked.append(capsys.readouterr().out)
        return answer

    monkeypatch.setattr("builtins.input", read)

    assert _cmd_approve(root, ["my-change"]) == code

    assert "item 2: fail" in asked[0]
    assert stage(change) == after


def test_a_critique_that_cannot_be_read_does_not_stop_approval(program, capsys, monkeypatch):
    root, change = program

    def broken(*_):
        raise ValueError("bad record")

    monkeypatch.setattr(core, "requirement_critique_state", broken)

    assert _cmd_approve(root, ["my-change"]) == 0
    assert "not known" in capsys.readouterr().out


# -- status ------------------------------------------------------------------------------


def test_status_shows_it_for_an_authored_change(program, capsys):
    root, change = program
    result(root, change, body=FINDINGS + reply([f"r{n}" for n in range(30)]))

    cmd_spec(["status"])
    short = capsys.readouterr().out
    cmd_spec(["status", "--remarks"])
    whole = capsys.readouterr().out
    cmd_spec(["status", "--json"])
    (row,) = json.loads(capsys.readouterr().out)["changes"]

    assert "requirement critique: fail" in short and "r29" not in short
    assert "r29" in whole
    assert row["requirement_critique"]["verdict"] == "fail"


def test_status_says_why_none_ran(program, capsys):
    cmd_spec(["status"])

    assert "requirement critique: not-run — " in capsys.readouterr().out


# -- the proposal's critic ---------------------------------------------------------------


def test_a_proposal_record_shows_every_remark_on_request():
    critique = parse_critique(FINDINGS + reply([f"r{n}" for n in range(30)]))
    score = score_for({}, platform_repos=[])

    short = "\n".join(render_lines(score, critique, stem="the-id"))
    whole = "\n".join(render_lines(score, critique, everything=True))

    assert "item 2: fail" in short and "otaman approve show the-id --remarks" in short
    assert "r29" not in short and "r29" in whole


def test_approve_accepts_the_remarks_flag(program, capsys):
    from otaman_cli.commands.approve import cmd_approve

    assert cmd_approve(["list", "--remarks"]) == 0
    assert "Unknown flag" not in capsys.readouterr().out


# -- the console -------------------------------------------------------------------------


def test_the_console_review_shows_it_before_approval(program):
    pytest.importorskip("textual")
    from textual.widgets import Static

    from otaman_cli.console import artifacts
    from otaman_cli.console.app import ChangeReviewScreen, OtamanConsole, ReasonModal
    from otaman_cli.console.bus import Program

    root, change = program
    result(root, change)
    prog = Program(name="demo", root=root)
    seen = {}

    async def go():
        app = OtamanConsole([prog], search_root=root)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            (authored,) = artifacts.list_authored_changes(prog)
            app.push_screen(ChangeReviewScreen(prog, authored))
            await pilot.pause()
            seen["view"] = str(app.screen.query_one("#artifact-view", Static).render())
            await app.screen.run_action("approve")
            await pilot.pause()
            assert isinstance(app.screen, ReasonModal)
            seen["modal"] = str(app.screen.query_one("#reason-details Static", Static).render())
            await pilot.press("enter")
            await pilot.pause()
            await app.action_quit()

    asyncio.run(go())

    assert "item 2: fail" in seen["view"] and "item 2: fail" in seen["modal"]
    assert stage(change) == "spec-approved"
