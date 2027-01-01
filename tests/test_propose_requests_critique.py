"""spec-proposal-constitutional-gate: `otaman propose` asks for the critique after
filing, says what happened, and never fails the proposal over it.
"""

from __future__ import annotations

import sys

import pytest
from otaman_core.scr_template import SECTION_KEYS

from otaman_cli.commands.propose_team import cmd_propose

GATES = """\
roles:
  beta-agent: [critic]
hooks:
  spec-proposal-critique:
    primary: stakeholder-affected
    fallback: role-based
    target-role: critic
"""


@pytest.fixture
def root(tmp_path, monkeypatch):
    meta = tmp_path / "otaman-sandbox"
    (meta / ".agents" / "bus" / "active" / "acks").mkdir(parents=True, exist_ok=True)
    (meta / "platform.yaml").write_text(
        "project: demo\nversion: '1'\nrepos:\n"
        "- name: demo-app\n  path: ../demo-app\n  owner: alpha-agent\n"
        "- name: demo-api\n  path: ../demo-api\n  owner: beta-agent\n"
    )
    (meta / "verification-gates.yaml").write_text(GATES)
    (meta / ".agents" / "agents.yaml").write_text("agents:\n- name: alpha-agent\n")
    monkeypatch.chdir(meta)
    monkeypatch.setenv("OTAMAN_ROOT", str(meta))
    monkeypatch.setenv("OTAMAN_AGENT", "alpha-agent")
    return meta


def _propose(routing: str = "demo-app") -> int:
    args = ["Add pagination"]
    for key in SECTION_KEYS:
        args += [f"--{key}", routing if key == "routing" else f"Concrete text for {key}."]
    return cmd_propose(args)


def _filed(root, msg_type: str) -> list[str]:
    active = root / ".agents" / "bus" / "active"
    return [p.stem for p in active.glob("*.md") if f"type: {msg_type}\n" in p.read_text()]


def test_propose_requests_the_critique(root, capsys):
    assert _propose() == 0
    out = capsys.readouterr().out
    assert "Stage-2 critique dispatched" in out
    assert "beta-agent" in out
    [scr] = _filed(root, "spec-change-request")
    active = root / ".agents" / "bus" / "active"
    requests = [p for p in active.glob("*.md") if "type: review-request\n" in p.read_text()]
    assert requests and scr in requests[0].read_text()


def test_a_critique_not_dispatched_is_shown(root, capsys):
    # Routed at an undeclared repo: stage 1 fails, so no critic is asked.
    assert _propose("nosuch-repo") == 0
    assert "Stage-2 critique stage1-failed" in capsys.readouterr().out


def test_a_failing_critique_does_not_fail_the_proposal(root, capsys):
    (root / "verification-gates.yaml").write_text("gates: [unclosed\n")
    assert _propose() == 0
    out = capsys.readouterr().out
    assert "Stage-2 critique NOT requested: CritiqueError" in out
    assert "spec_critique_dispatch dispatch" in out
    assert _filed(root, "spec-change-request")


def test_a_plugin_without_the_entry_point_is_shown(root, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "otaman_plugin.spec_critique_dispatch", None)
    assert _propose() == 0
    assert "Stage-2 critique NOT requested" in capsys.readouterr().out
    assert _filed(root, "spec-change-request")


def test_a_program_without_a_critic_configured_is_told(root, capsys):
    (root / "verification-gates.yaml").unlink()
    assert _propose() == 0
    assert "Stage-2 critique no-critic" in capsys.readouterr().out
