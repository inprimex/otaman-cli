"""The generated launch.ps1 really runs, in Windows PowerShell 5.1 and in 7.

Windows ships 5.1 and starts it by default. There the script did not even
parse, asked for a local tmux although ssh-mode sessions live on the remote
host, and sent the remote command in pieces. These tests execute the script.
"""

from __future__ import annotations

import base64
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from otaman_cli.init.generator import generate
from otaman_cli.init.schema import AgentEntry, Connection, SSHParams
from otaman_cli.init.wizard import default_settings

POWERSHELLS = [exe for name in ("powershell", "pwsh") if (exe := shutil.which(name))]

pytestmark = pytest.mark.skipif(not POWERSHELLS, reason="no PowerShell in this environment")
each_powershell = pytest.mark.parametrize("exe", POWERSHELLS, ids=lambda e: Path(e).stem.lower())

FAKE_SSH_CS = """
using System; using System.IO;
public static class FakeSsh {
  public static int Main(string[] args) {
    File.AppendAllText(Environment.GetEnvironmentVariable("FAKE_SSH_LOG"),
      string.Join("\\u001f", args) + "\\n");
    return Array.Exists(args, a => a.Contains("has-session")) ? 1 : 0;
  }
}
"""
FAKE_SSH_SH = """#!/bin/sh
for a in "$@"; do printf '%s\\037' "$a"; done | sed 's/.$//' >> "$FAKE_SSH_LOG"
echo >> "$FAKE_SSH_LOG"
case "$*" in *has-session*) exit 1 ;; esac
exit 0
"""


@pytest.fixture(scope="module")
def ssh_bin(tmp_path_factory) -> Path:
    """A directory holding only a fake ssh. A real .exe on Windows, because a
    .cmd stand-in goes through cmd.exe and changes how quotes arrive."""
    folder = tmp_path_factory.mktemp("fake-ssh")
    if os.name == "nt":
        source = folder / "ssh.cs"
        source.write_text(FAKE_SSH_CS, encoding="utf-8")
        command = (
            f"Add-Type -Path '{source}' -OutputAssembly '{folder / 'ssh.exe'}' "
            "-OutputType ConsoleApplication"
        )
        subprocess.run(
            [shutil.which("powershell"), "-NoProfile", "-Command", command], check=True, timeout=60
        )
    else:
        script = folder / "ssh"
        script.write_text(FAKE_SSH_SH, encoding="utf-8")
        script.chmod(0o755)
    return folder


def _generate(folder: Path, connection: Connection | None, repos: dict[str, str]) -> Path:
    settings = default_settings(project_name="proj", extra_agent_names=["spec-agent", *repos])
    update: dict = {
        "agents": [AgentEntry(name=n, enabled=True) for n in dict.fromkeys(["spec-agent", *repos])]
    }
    if connection is not None:
        update["connection"] = connection
    result = generate(settings.model_copy(update=update), folder / "launcher", agent_repos=repos)
    return result.launch_ps1


def _ssh(remote_root: str | None = "/srv/proj-otaman") -> Connection:
    return Connection(
        mode="ssh", ssh=SSHParams(host="h.example", user="dev", remote_root=remote_root)
    )


def _run(exe: str, command: str, path: list[Path], **env: str):
    args = [exe, "-NoProfile", "-NonInteractive"]
    if os.name == "nt":
        args += ["-ExecutionPolicy", "Bypass"]
    # Only the stubs and the system tools: a tmux on the machine must not help.
    system = (
        [Path(os.environ["SystemRoot"]) / "System32"]
        if os.name == "nt"
        else [Path("/usr/bin"), Path("/bin")]
    )
    full_env = {**os.environ, **env, "PATH": os.pathsep.join(str(p) for p in [*path, *system])}
    return subprocess.run(
        [*args, "-Command", command],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        env=full_env,
    )


@each_powershell
@pytest.mark.parametrize("connection", [None, _ssh()], ids=["local", "ssh"])
def test_script_parses(exe, connection, tmp_path):
    script = _generate(tmp_path, connection, {"api-agent": "../проєкт-api"})
    check = (
        "$e = $null; $t = $null; "
        f"[void][Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$t, [ref]$e); "
        "$e | ForEach-Object { $_.ToString() }; exit $e.Count"
    )
    result = _run(exe, check, [])
    assert result.returncode == 0, result.stdout


@each_powershell
def test_ssh_mode_starts_remote_sessions_without_local_tmux(exe, ssh_bin, tmp_path):
    script = _generate(tmp_path, _ssh(), {"api-agent": "../api"})
    log = tmp_path / "ssh.log"
    result = _run(exe, f"& '{script}'; exit $LASTEXITCODE", [ssh_bin], FAKE_SSH_LOG=str(log))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout
    assert "ssh -t dev@h.example tmux attach" in result.stdout.replace("$SshHost", "dev@h.example")

    calls = [line.split("\x1f") for line in log.read_text(encoding="utf-8").splitlines()]
    starts = [c for c in calls if "new-session" in c[-1]]
    assert len(starts) == 2
    api = next(c for c in starts if "api-agent" in c[-1])
    assert api[-2] == "dev@h.example", "the remote command must arrive as one argument"
    # What the remote shell makes of it: one send-keys call typing one command.
    words = shlex.split(api[-1])
    typed = words[words.index("send-keys") + 3 :]
    assert typed == [
        "cd /srv/proj-otaman/../api && claude --plugin-dir ~/.otaman/otaman-plugin-tree",
        "Enter",
    ]


@each_powershell
def test_ssh_mode_guidance_with_quotes_survives(exe, ssh_bin, tmp_path):
    script = _generate(tmp_path, _ssh(remote_root=None), {"api-agent": "../api"})
    log = tmp_path / "ssh.log"
    result = _run(exe, f"& '{script}'; exit $LASTEXITCODE", [ssh_bin], FAKE_SSH_LOG=str(log))
    assert result.returncode == 0, result.stdout + result.stderr
    start = next(
        line.split("\x1f")[-1]
        for line in log.read_text(encoding="utf-8").splitlines()
        if "new-session" in line and "api-agent" in line
    )
    words = shlex.split(start)
    typed = words[words.index("send-keys") + 3 :]
    assert len(typed) == 2 and typed[0].startswith("echo '[otaman] set connection.ssh.remote_root")


@pytest.mark.skipif(os.name != "nt", reason="only Windows lacks tmux")
@each_powershell
@pytest.mark.parametrize("plugin", [True, False], ids=["plugin", "no-plugin"])
def test_local_mode_without_tmux_opens_a_window_per_agent(exe, plugin, tmp_path):
    """Each window loads the plugin, whose hooks are the write guards; without it
    the launcher must say so, not start unguarded agents silently."""
    plugin_dir = tmp_path / "it's plugin"
    if plugin:
        (plugin_dir / "hooks").mkdir(parents=True)
    repo = tmp_path / "it's api"
    repo.mkdir()
    script = _generate(tmp_path / "proj-otaman", None, {"api-agent": "../it's api"})
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in ("otaman.cmd", "claude.cmd"):
        (stubs / name).write_text("@exit /b 0\n", encoding="utf-8")
    # A function shadows the cmdlet, so the test opens no real windows.
    command = (
        "function Start-Process { param($FilePath, $ArgumentList) "
        "Write-Output ('OPEN ' + $ArgumentList[-1]) }; "
        f"& '{str(script)}'; exit $LASTEXITCODE"
    )
    result = _run(exe, command, [stubs], OTAMAN_PLUGIN_DIR=str(plugin_dir))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "started=2 skipped=0 failed=0" in result.stdout
    opened = [
        base64.b64decode(line.split()[1]).decode("utf-16-le")
        for line in result.stdout.splitlines()
        if line.startswith("OPEN ")
    ]
    api = next(o for o in opened if "api-agent" in o)
    if plugin:
        quoted = str(plugin_dir).replace("'", "''")
        assert api.endswith(f"it''s api'; claude --plugin-dir '{quoted}'")
        assert "WITHOUT" not in result.stdout
    else:
        assert api.endswith("it''s api'; claude")
        assert "WITHOUT its write guards" in " ".join(result.stdout.split())
    assert "&&" not in api
