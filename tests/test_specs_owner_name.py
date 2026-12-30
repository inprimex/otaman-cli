"""A program may call the agent that owns its specs anything.

The name `spec-agent` was written into the routing rule `otaman init` generates and
into every message meant for the specs owner. In a program whose owner is called
`specs-agent`, every `otaman send human` was refused (the generated rule copies an
agent that does not exist) and task completions went to nobody.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from otaman_cli.commands.complete import _is_spec_agent
from otaman_cli.commands.init import _ensure_routing_rules
from otaman_cli.platform_config import specs_owner, specs_owner_of

PLATFORM = """\
project: demo
version: "1.0"
repos:
  - {name: app, path: ../app, owner: app-agent}
  - {name: specs, path: ../specs, owner: specs-agent}
specs:
  path: ../specs
"""


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / "platform.yaml").write_text(PLATFORM, encoding="utf-8")
    (root / ".agents" / "agents.yaml").write_text(
        "agents:\n  - name: app-agent\n  - name: specs-agent\n", encoding="utf-8"
    )
    change = tmp_path / "specs" / "openspec" / "changes" / "ch"
    change.mkdir(parents=True)
    (change / "tasks.md").write_text("- [ ] 1.1 build it @otaman-app\n", encoding="utf-8")
    return root


def _otaman(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "OTAMAN_AGENT": "app-agent",
        "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
        "PYTHONUTF8": "1",
        "NO_COLOR": "1",
    }
    for var in ("OTAMAN_ROOT", "MAESTRO_ROOT"):
        env.pop(var, None)
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _messages(root: Path) -> list[dict]:
    active = root / ".agents" / "bus" / "active"
    return [
        yaml.safe_load(p.read_text(encoding="utf-8").split("---")[1])
        for p in sorted(active.glob("*.md"))
    ]


# ---------------------------------------------------------------------------
# who the owner is


def test_the_owner_is_the_one_of_the_repo_at_the_specs_path(root):
    assert specs_owner(root) == "specs-agent"


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {"specs": {"path": "../specs"}},
        {"specs": {"path": "../specs"}, "repos": [{"name": "app", "path": "../app"}]},
        {"specs": {"path": "../specs"}, "repos": [{"name": "specs", "path": "../specs"}]},
    ],
)
def test_the_owner_defaults_to_spec_agent(config):
    assert specs_owner_of(config) == "spec-agent"


def test_the_same_path_written_differently_still_matches():
    config = {"specs": {"path": "./specs/"}, "repos": [{"path": "specs", "owner": "docs-agent"}]}
    assert specs_owner_of(config) == "docs-agent"


# ---------------------------------------------------------------------------
# messages


def test_a_message_to_the_human_is_sent_and_copied_to_the_owner(root):
    _ensure_routing_rules(root / "platform.yaml")
    r = _otaman(root, "send", "human", "--subject", "hello", "--body", "x")
    assert r.returncode == 0, r.stdout + r.stderr
    assert [m["cc"] for m in _messages(root)] == [["specs-agent"]] * 2


def test_an_old_rule_naming_an_absent_agent_does_not_stop_the_message(root):
    with (root / "platform.yaml").open("a", encoding="utf-8") as f:
        f.write("bus:\n  routing_rules:\n    - {when: {to: human}, cc: [spec-agent]}\n")
    r = _otaman(root, "send", "human", "--subject", "hello", "--body", "x")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "No copy sent to spec-agent" in r.stdout + r.stderr
    (message,) = _messages(root)
    assert message["to"] == "human" and "cc" not in message


def test_an_absent_agent_typed_in_cc_is_still_refused(root):
    r = _otaman(root, "send", "human", "--subject", "s", "--body", "x", "--cc", "spec-azgent")
    assert r.returncode == 1
    assert _messages(root) == []


def test_a_completion_goes_to_the_owner(root):
    r = _otaman(root, "complete", "ch", "--tasks", "1.1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert [m["to"] for m in _messages(root)] == ["specs-agent"]


def test_only_the_owner_may_tick_the_tasks():
    assert _is_spec_agent("specs-agent", "specs-agent")
    assert not _is_spec_agent("spec-agent", "specs-agent")
    assert not _is_spec_agent("app-agent", "specs-agent")


def test_review_comments_and_nudges_go_to_the_owner(root):
    from otaman_cli.console import artifacts, bus
    from otaman_cli.lifecycle import derive_change_table, send_nudge

    program = bus.Program(name="demo", root=root)
    assert artifacts.request_changes(program, "ch", "say more")[0]
    specs = root.parent / "specs" / "openspec" / "changes"
    (specs / "ch" / "tasks.md").write_text("- [x] 1.1 build it\n", encoding="utf-8")
    (specs / "ch" / ".openspec.yaml").write_text(
        "stage: dispatched\napproved_by: 'ratified: roman - ok'\n", encoding="utf-8"
    )
    (row,) = derive_change_table(changes_dir=specs, bus_active_dir=None)
    assert send_nudge(program, row)[0]
    assert [m["to"] for m in _messages(root)] == ["specs-agent"] * 2


def test_a_change_nobody_is_assigned_to_goes_to_the_owner(root):
    from otaman_cli.notify_change import resolve_recipients

    specs = root.parent / "specs"
    (specs / "openspec" / "changes" / "ch" / "tasks.md").write_text("- [ ] 1.1 x\n")
    assert resolve_recipients(specs, "ch", root / "platform.yaml")[0] == ["specs-agent", "human"]
