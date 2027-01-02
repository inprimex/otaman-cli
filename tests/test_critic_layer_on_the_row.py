"""spec-proposal-constitutional-gate 1.8: the proposal row shows the critic layer.

Real `otaman propose`, real plugin dispatcher, real core settings and session
record, in a throwaway program. Only the process that would call the runner is
not started.
"""

from __future__ import annotations

import json
import sys

import pytest

from otaman_cli.commands.propose_team import cmd_propose
from otaman_cli.console.bus import Program, gate_record, list_human_queue

scd = pytest.importorskip("otaman_plugin.spec_critique_dispatch")
client = pytest.importorskip("otaman_plugin.critic_session_client")

OWNERS = ["repo-a", "repo-b"]
GATES = (
    "roles:\n  repo-a-agent: [critic]\nhooks:\n  spec-proposal-critique:\n"
    "    primary: stakeholder-affected\n    fallback: role-based\n    target-role: critic\n"
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    meta = tmp_path / "meta"
    (meta / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    repos = "".join(f"  - {{name: {r}, path: ../{r}, owner: {r}-agent}}\n" for r in OWNERS)
    (meta / "platform.yaml").write_text(f"project: t\nversion: '1.0'\nrepos:\n{repos}", "utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OTAMAN_ROOT", str(meta))
    monkeypatch.setenv("OTAMAN_AGENT", "someone")
    monkeypatch.setenv("OTAMAN_TEST_MODE", "1")
    monkeypatch.chdir(meta)
    monkeypatch.setattr(client, "spawn_detached", lambda args: None)
    return meta


def turn_on(root, session="auto-start: true"):
    (root / "verification-gates.yaml").write_text(f"{GATES}    session: {{{session}}}\n", "utf-8")


def runner():
    path = client.endpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("host=127.0.0.1\nport=1\ntoken=t\npid=1\n", "utf-8")


def propose(extra=(), title="paging"):
    routing = " ".join(f"{r}." for r in OWNERS)
    args = [title, "--routing", routing, "--evidence-level", "measured"]
    for section in ("problem", "evidence", "impact", "direction", "scope", "workaround"):
        args += [f"--{section}", "measured."]
    assert cmd_propose([*args, *extra]) == 0


def shown(root) -> tuple[str, str]:
    """The proposal's row annotation and its detail record."""
    program = Program(name="demo", root=root)
    (row,) = (r for r in list_human_queue(program) if r.msg_type == "spec-change-request")
    return row.gate_suffix, "\n".join(gate_record(program, row))


def requests(root):
    return sorted((root / ".agents" / "bus" / "active").glob("*critique-request*.md"))


def run_sessions(root, monkeypatch, reply):
    monkeypatch.setattr(client, "start_session", lambda *a, **k: reply)
    scd.run_sessions(root, [p.stem for p in requests(root)])


def declare_gate_without_sessions(root):
    (root / "verification-gates.yaml").write_text(GATES, "utf-8")


def test_nothing_declared(root):
    propose()

    assert "critic sessions are not turned on" in shown(root)[0]
    assert "no critique was requested" in shown(root)[1]


def test_auto_start_off(root):
    declare_gate_without_sessions(root)
    propose()

    row, detail = shown(root)

    assert "critic not-run: asked in a running session, no result yet" in row
    assert "(+1 more)" in row
    assert "stage 2: not-run (repo-a-agent)" in detail
    assert "critic sessions are not turned on" in detail


def test_auto_start_on(root):
    turn_on(root)
    runner()
    propose()

    row, detail = shown(root)

    assert "requested from a fresh session, no result yet" in row
    assert "stage 2: not-run (repo-b-agent): requested from a fresh session" in detail


def test_a_setting_that_cannot_be_read_is_named(root):
    turn_on(root, "auto-start: true, max-sessions: -1")
    propose()

    assert "max-sessions" in shown(root)[1]


def test_the_limit(root):
    turn_on(root, "auto-start: true, max-sessions: 1")
    runner()
    propose()

    _, detail = shown(root)

    assert "stage 2: not-run (repo-b-agent): the limit of 1 sessions per proposal" in detail


def test_a_failed_start(root):
    turn_on(root)  # no runner endpoint
    propose()

    row, detail = shown(root)

    assert "critic not-run: no runner" in row
    assert detail.count("no runner") >= 2


def test_the_usage_limit(root, monkeypatch):
    turn_on(root)
    runner()
    propose()
    run_sessions(
        root,
        monkeypatch,
        client.Reply(True, "", "account at its limit", outcome="usage-limit", session="s-1"),
    )

    row, detail = shown(root)

    assert "critic not-run: the session ended usage-limit" in row
    assert "account at its limit" in detail


def test_a_session_with_no_outcome_is_unfinished(root):
    from otaman_core.critic_session import reserve_session

    turn_on(root)
    runner()
    propose()
    stem = next((root / ".agents" / "bus" / "active").glob("*spec-change-request*.md")).stem
    assert reserve_session(root, stem, critic="repo-a-agent", pass_index=1).allowed

    row, detail = shown(root)

    assert "critic unfinished: a session started and no outcome is recorded" in row
    assert "stage 2: unfinished (repo-a-agent)" in detail
    assert "critic sessions: 1, 1 unfinished" in detail


def test_a_running_agents_critique_is_not_shown_as_a_fresh_one(root, monkeypatch):
    declare_gate_without_sessions(root)
    propose()
    monkeypatch.delenv("OTAMAN_AGENT")
    first = requests(root)[0]
    scd.record_critique_result(
        root, first.stem, [scd.CritiqueFinding(1, "pass", "ok")], constitution_version="1.0"
    )

    row, detail = shown(root)

    assert "critique pass" in row and "critic not-run" in row
    assert "(a running agent, not a fresh critic)" in detail


def test_a_fresh_critique_is_shown_as_one(root, monkeypatch):
    turn_on(root)
    runner()
    propose()
    reply = "```yaml\nfindings:\n  - {item: 1, result: pass, note: ok}\n```"
    run_sessions(
        root,
        monkeypatch,
        client.Reply(True, "", outcome="completed", session="s-9", findings=reply),
    )

    row, detail = shown(root)

    assert "critique pass" in row and "not-run" not in row
    assert detail.count("(fresh session)") == 2


def test_a_plugin_older_than_fresh_sessions(root, monkeypatch, capsys):
    import otaman_plugin

    turn_on(root)
    # What such a plugin does: asks a running agent, whatever the setting says.
    monkeypatch.setattr(scd, "_plan_sessions", lambda *a: scd._SessionPlan(False, "old"))
    monkeypatch.delattr(otaman_plugin, "critic_session_client")
    monkeypatch.setitem(sys.modules, "otaman_plugin.critic_session_client", None)

    propose()
    said = capsys.readouterr().out
    row, detail = shown(root)

    assert "cannot start fresh sessions" in " ".join(said.split())
    assert "asked in a running session" in row
    assert "cannot start fresh sessions" in detail


def test_stage_1_failed(root):
    propose(["--routing", "no-such-repo."])

    assert "Stage 1 did not pass" in shown(root)[1]


def test_a_cost_record_that_cannot_be_read_does_not_break_the_row(root):
    propose()
    path = root / ".agents" / "usage" / "critic-cost.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(["not", "a", "line"]) + "\n", "utf-8")

    row, detail = shown(root)

    assert "critic not-run" in row
    assert "critic sessions: not known" in detail


def test_an_archived_result_without_a_proposal_does_not_answer_a_new_one(root):
    propose()
    old = root / ".agents" / "bus" / "archive" / "2026-12"
    old.mkdir(parents=True)
    (old / "20261201T000000-x-critique-result.md").write_text(
        "---\nfrom: repo-a-agent\nto: someone\ntype: spec-proposal-critique-result\n---\n\n"
        "## Subject: Critique: paging — pass\n\nverdict: pass\ncritic: 'repo-a-agent'\n",
        "utf-8",
    )

    assert "critique pass" not in shown(root)[0]
