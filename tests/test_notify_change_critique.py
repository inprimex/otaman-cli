"""critique-depth-by-mistake-level 3.2: notify-change starts the requirement critique.

The session itself is plugin's (otaman-plugin#207); it is stood in for here.
"""

from __future__ import annotations

import sys
import textwrap
import types
from pathlib import Path

import pytest

from otaman_cli.notify_change import cmd_notify_change

MODULE = "otaman_plugin.requirement_critique_dispatch"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "prog"
    change = tmp_path / "prog-specs" / "openspec" / "changes" / "some-change"
    change.mkdir(parents=True)
    (change / "tasks.md").write_text("- [ ] 1.1 @otaman-cli build it\n", "utf-8")
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / ".agents" / "current-agent").write_text("cli-agent", "utf-8")
    (root / "platform.yaml").write_text(
        textwrap.dedent("""
            project: prog
            version: '1.0'
            specs:
              path: ../prog-specs
            repos:
              - {name: otaman-cli, path: ../otaman-cli, owner: cli-agent}
        """).lstrip(),
        "utf-8",
    )
    monkeypatch.setattr("otaman_cli.identity.find_project_root", lambda *a, **k: root)
    return root


def plugin(monkeypatch, status="started", fails: Exception | None = None) -> list:
    calls: list = []

    class Done:
        def __init__(self):
            self.status = status

        def render(self):
            return f"requirement critique of some-change: {status}"

    def start(root, change):
        calls.append((root, change, list((Path(root) / ".agents" / "bus" / "active").glob("*.md"))))
        if fails:
            raise fails
        return Done()

    module = types.ModuleType(MODULE)
    module.start_requirement_critique = start
    monkeypatch.setitem(sys.modules, MODULE, module)
    return calls


def test_it_is_started_once_after_the_notification_is_written(project, monkeypatch, capsys):
    calls = plugin(monkeypatch)

    assert cmd_notify_change(["some-change"]) == 0

    ((root, change, written),) = calls
    assert (root, change) == (project, "some-change")
    assert written, "the notification was not on the bus yet"
    assert "requirement critique of some-change: started" in capsys.readouterr().out


def test_nothing_due_is_not_printed(project, monkeypatch, capsys):
    calls = plugin(monkeypatch, status="nothing")

    assert cmd_notify_change(["some-change"]) == 0

    assert calls and "requirement critique" not in capsys.readouterr().out


def test_a_blocked_dispatch_does_not_stop_the_critique(project, monkeypatch):
    """An authored change is what the dispatch gate refuses."""
    calls = plugin(monkeypatch)
    import otaman_cli.notify_change as module

    real = module.notify_change

    def blocked(root, change):
        _, summary = real(root, change)
        return 1, {**summary, "gate_blocked": True}

    monkeypatch.setattr(module, "notify_change", blocked)

    assert cmd_notify_change(["some-change"]) == 1
    assert len(calls) == 1


def test_a_failure_never_fails_the_command(project, monkeypatch, capsys):
    plugin(monkeypatch, fails=RuntimeError("boom"))

    assert cmd_notify_change(["some-change"]) == 0

    assert "requirement critique was not started (RuntimeError)" in capsys.readouterr().out


def test_a_plugin_without_it_says_nothing(project, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, MODULE, None)  # an import of it fails

    assert cmd_notify_change(["some-change"]) == 0

    assert "critique" not in capsys.readouterr().out


def test_no_critique_when_nothing_was_announced(project, monkeypatch):
    calls = plugin(monkeypatch)

    assert cmd_notify_change(["no-such-change"]) != 0
    assert calls == []
