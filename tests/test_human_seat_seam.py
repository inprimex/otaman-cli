"""SEAM: four launchers in two repos read `launch.include_console` the same way.

human-seat-by-default 3.1. otaman-cli generates `launch.sh` and `launch.ps1`;
otaman-plugin ships `launch-agents.sh` and `launch-agents.ps1`. Each repo tests
its own pair. Only this file puts one table to all four, so a changed default or
a new spelling in one repo fails here.

The plugin's launchers run through the plugin's own test harness, taken from the
sibling checkout, so its scripts are driven the way its tests drive them.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import _pty_run
import pytest
import test_human_seat_by_default as cli

PLUGIN_TESTS = (
    Path(__file__).resolve().parents[2] / "otaman-plugin" / "tests" / "test_launch_human_console.py"
)

ABSENT = None
#: (include_console, terminal, filtered) -> is the human's console opened?
TABLE = [
    pytest.param(ABSENT, True, False, True, id="absent"),
    pytest.param(True, True, False, True, id="true"),
    pytest.param(False, True, False, False, id="false"),
    pytest.param(ABSENT, False, False, False, id="absent-no-terminal"),
    pytest.param(True, False, False, False, id="true-no-terminal"),
    pytest.param(ABSENT, True, True, False, id="absent-filter"),
    pytest.param(True, True, True, False, id="true-filter"),
]


@pytest.fixture(scope="module")
def plugin():
    if not PLUGIN_TESTS.is_file():
        # CI checks the sibling out; there a missing harness is a broken seam.
        assert not os.environ.get("CI"), f"{PLUGIN_TESTS} is missing"
        pytest.skip("needs an otaman-plugin checkout beside this one")
    sys.modules.setdefault("pty_run", _pty_run)  # the harness's own copy of the helper
    spec = importlib.util.spec_from_file_location("_plugin_console_harness", PLUGIN_TESTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _launch(include_console, filtered: bool) -> dict | None:
    launch: dict = {} if include_console is ABSENT else {"include_console": include_console}
    if filtered:
        launch["profiles"] = [{"name": "api", "agents": ["api-agent"]}]
    return launch or None


def _yaml(include_console) -> str | None:
    return None if include_console is ABSENT else str(include_console).lower()


@cli.posix_launcher
@pytest.mark.parametrize(("include_console", "terminal", "filtered", "opened"), TABLE)
def test_launch_sh(tmp_path, include_console, terminal, filtered, opened):
    launcher = cli._program(tmp_path, launch=_launch(include_console, filtered))
    # Always a named profile: a second profile would otherwise bring up the menu.
    result = cli._run_sh(launcher, tmp_path, "api" if filtered else "full", terminal=terminal)
    assert result.code == 0, result.output
    assert result.agents == (1 if filtered else 3), result.trace
    assert cli._seats(result) == opened, result.trace


@cli.needs_powershell
@cli.each_powershell
@pytest.mark.parametrize(("include_console", "terminal", "filtered", "opened"), TABLE)
def test_launch_ps1(exe, tmp_path, include_console, terminal, filtered, opened):
    if filtered:
        pytest.skip("launch.ps1 always starts every enabled agent; it has no filter")
    launcher = cli._program(tmp_path, launch=_launch(include_console, filtered))
    result = cli._run_ps1(exe, launcher, tmp_path, terminal=terminal)
    assert result.code == 0, result.output
    assert result.agents == 3, result.trace
    assert len(cli._consoles(result)) == opened, result.trace


@cli.posix_launcher
@pytest.mark.parametrize(("include_console", "terminal", "filtered", "opened"), TABLE)
def test_launch_agents_sh(plugin, tmp_path, include_console, terminal, filtered, opened):
    args = ["--repo", "demo-api"] if filtered else []
    code, output, trace = plugin._sh(
        tmp_path, *args, include_console=_yaml(include_console), terminal=terminal
    )
    assert code == 0, output
    assert trace.count("new-session") == (1 if filtered else 2), trace
    assert trace.count("console seat") == opened, trace


@pytest.mark.skipif(not cli.WINDOWS, reason="opens Windows Terminal tabs")
@cli.each_powershell
@pytest.mark.parametrize(("include_console", "terminal", "filtered", "opened"), TABLE)
def test_launch_agents_ps1(plugin, exe, tmp_path, include_console, terminal, filtered, opened):
    settings = plugin.SSH_SETTINGS + plugin._launch_block(_yaml(include_console))
    args = ["-Filter", "demo-api"] if filtered else []
    code, output, trace = plugin._ps1(exe, tmp_path, *args, settings=settings, terminal=terminal)
    assert code == 0, output
    tabs = plugin._tabs(trace)
    assert len(tabs) == (1 if filtered else 2) + opened, output
    assert ("Human" in tabs) is opened, output
