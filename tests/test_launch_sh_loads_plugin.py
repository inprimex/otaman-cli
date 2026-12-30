"""launch.sh starts claude WITH the otaman plugin.

The plugin's hooks are the write guards. The launcher used to type a bare
`claude`, so a locally launched agent could write into any repo.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from otaman_cli.init.generator import generate
from otaman_cli.init.schema import Connection, SSHParams
from otaman_cli.init.wizard import default_settings

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("bash"), reason="launch.sh is run on Linux and macOS"
)


def _pane_cmd(tmp_path: Path, connection: Connection | None, **env: str):
    """Run only the launcher's plugin and pane_cmd blocks, without tmux or ssh."""
    settings = default_settings(project_name="proj", extra_agent_names=["api-agent"])
    if connection is not None:
        settings = settings.model_copy(update={"connection": connection})
    result = generate(settings, tmp_path / "launcher", agent_repos={"api-agent": "../api"})
    body = result.launch_sh.read_text(encoding="utf-8")
    repo_map = re.search(r"^agent_repo\(\) \{.*?^\}", body, re.S | re.M)
    block = re.search(r"^# The otaman plugin holds.*?^pane_cmd\(\) \{.*?^\}", body, re.S | re.M)
    assert repo_map and block
    script = f"{repo_map.group(0)}\n{block.group(0)}\npane_cmd api-agent"
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "REPOS_BASE": str(tmp_path / "meta"), **env},
    )


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "meta").mkdir()
    (tmp_path / "api").mkdir()


def test_local_pane_loads_the_plugin(repo, tmp_path):
    plugin = tmp_path / "my plugin"
    (plugin / "hooks").mkdir(parents=True)
    result = _pane_cmd(tmp_path, None, OTAMAN_PLUGIN_DIR=str(plugin))
    assert result.stdout.endswith(f"&& claude --plugin-dir {tmp_path}/my\\ plugin")
    assert result.stderr == ""


def test_local_pane_warns_when_the_plugin_is_missing(repo, tmp_path):
    result = _pane_cmd(tmp_path, None, OTAMAN_PLUGIN_DIR=str(tmp_path / "none"))
    assert result.stdout.endswith("&& claude")
    assert "WITHOUT its write guards" in result.stderr


def test_ssh_pane_loads_the_remote_plugin(tmp_path):
    connection = Connection(mode="ssh", ssh=SSHParams(host="h", user="u", remote_root="/srv/m"))
    result = _pane_cmd(tmp_path, connection, REMOTE_REPOS_BASE="/srv/m")
    assert result.stdout == "cd /srv/m/../api && claude --plugin-dir ~/.otaman/otaman-plugin-tree"
