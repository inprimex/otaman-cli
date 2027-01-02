"""generated-artifact-quality 2.1: filing, MCP and the console score one proposal alike."""

from __future__ import annotations

import re

import pytest
from otaman_core.scr_template import SECTION_KEYS

from otaman_cli.commands.propose_team import cmd_propose
from otaman_cli.spec_gate_surface import message_body, record_for


@pytest.fixture
def root(tmp_path, monkeypatch):
    meta = tmp_path / "otaman-sandbox"
    (meta / ".agents" / "bus" / "active" / "acks").mkdir(parents=True, exist_ok=True)
    (meta / "platform.yaml").write_text(
        "project: demo\nversion: '1'\nrepos:\n"
        "- name: demo-app\n  path: ../demo-app\n  owner: alpha-agent\n",
        encoding="utf-8",
    )
    (meta / "auth.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(meta)
    monkeypatch.setenv("OTAMAN_ROOT", str(meta))
    monkeypatch.setenv("OTAMAN_AGENT", "alpha-agent")
    return meta


@pytest.mark.parametrize("routing", ["demo-app", "nosuch-repo"], ids=["clean", "lowered"])
def test_one_proposal_one_score(root, capsys, routing):
    stage1_report = pytest.importorskip("otaman_plugin.spec_critique_dispatch").stage1_report
    from otaman_cli.console import bus

    args = ["Score check"]
    for key in SECTION_KEYS:
        text = routing if key == "routing" else f"Concrete text for {key}."
        args += [f"--{key}", "Measured in `auth.py`." if key == "evidence" else text]
    assert cmd_propose(args) == 0
    filed = int(re.search(r"Stage-1 gate: (\d+)/100", capsys.readouterr().out).group(1))
    assert (filed == 100) is (routing == "demo-app")

    [scr] = (root / ".agents" / "bus" / "active").glob("*-spec-change-request.md")
    body = message_body(scr.read_text(encoding="utf-8"))
    assert body.startswith("## Subject:")
    mcp = stage1_report(root, body, "Score check")["score"]
    console = bus._score_for(scr, "spec-change-request", ["demo-app"], root).value
    shown = "\n".join(record_for(scr, active_dir=scr.parent, root=root))

    assert (mcp, console) == (filed, filed)
    assert f"stage 1: {filed}/100" in shown
    assert "unresolved-citation" not in shown
