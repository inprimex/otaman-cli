"""Every launcher opens the human's console by default (JTBD-151).

The launchers are generated and RUN, with stubs in place of tmux, otaman and
ssh, once in a real terminal and once without one. A terminal is a pty on Linux
and macOS and a hidden console window on Windows.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from _pty_run import run_in_pty

from otaman_cli.init.generator import LauncherSettingsConflict, generate
from otaman_cli.init.schema import AgentEntry, Connection, SSHParams
from otaman_cli.init.wizard import default_settings
from otaman_cli.launch_profiles import console_setting, parse

WINDOWS = os.name == "nt"
SSH = Connection(
    mode="ssh", ssh=SSHParams(host="h.example", user="dev", remote_root="/srv/proj-otaman")
)
AGENTS = ["spec-agent", "api-agent", "web-agent"]

posix_launcher = pytest.mark.skipif(WINDOWS, reason="POSIX launcher; Windows uses launch.ps1")
POWERSHELLS = [exe for name in ("powershell", "pwsh") if (exe := shutil.which(name))]
needs_powershell = pytest.mark.skipif(not POWERSHELLS, reason="no PowerShell here")
each_powershell = pytest.mark.parametrize("exe", POWERSHELLS, ids=lambda e: Path(e).stem.lower())


# ---------------------------------------------------------------------------
# the setting


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (None, "default"),
        ({}, "default"),
        ({"profiles": []}, "default"),
        ({"include_console": None}, "default"),
        ({"include_console": True}, "on"),
        ({"include_console": False}, "off"),
        ({"include_console": "false"}, "off"),
    ],
)
def test_the_setting_is_on_unless_it_says_false(block, expected):
    settings = {} if block is None else {"launch": block}
    assert console_setting(settings) == expected
    if block is not None:
        assert parse(settings).include_console is (expected != "off")


def test_the_resolver_reports_the_local_override(tmp_path):
    from otaman_cli.launch_resolve import emit_exports, resolve

    launcher = tmp_path / "launcher"
    launcher.mkdir()
    (tmp_path / "platform.yaml").write_text("project: p\nrepos: []\n", encoding="utf-8")
    (launcher / "launch-settings.yaml").write_text("version: 1\n", encoding="utf-8")
    assert "OTAMAN_LAUNCH_CONSOLE='default'" in emit_exports(resolve(tmp_path, None, "bash"))
    (launcher / "launch-settings.local.yaml").write_text(
        "launch:\n  include_console: false\n", encoding="utf-8"
    )
    assert "OTAMAN_LAUNCH_CONSOLE='off'" in emit_exports(resolve(tmp_path, None, "bash"))


# ---------------------------------------------------------------------------
# running a launcher


def _program(tmp_path: Path, *, launch=None, connection=None) -> Path:
    """A generated launcher folder whose settings enable three agents."""
    root = tmp_path / "it's proj-otaman"
    for agent in AGENTS:
        (tmp_path / agent).mkdir(exist_ok=True)
    settings = default_settings(project_name="proj", extra_agent_names=AGENTS)
    update: dict = {"agents": [AgentEntry(name=n, enabled=True) for n in AGENTS], "launch": launch}
    if connection is not None:
        update["connection"] = connection
    generate(
        settings.model_copy(update=update),
        root / "launcher",
        agent_repos={n: f"../{n}" for n in AGENTS},
    )
    return root / "launcher"


def _script(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _resolve_line(launcher: Path) -> str:
    """What the real `otaman launcher resolve` answers for this program."""
    from otaman_cli.launch_resolve import emit_exports, resolve

    return emit_exports(resolve(launcher.parent, None, "bash"))


class Result:
    def __init__(self, code: int, output: str, trace: str):
        self.code, self.output, self.trace = code, output, trace

    @property
    def agents(self) -> int:
        return len(re.findall(r"new-session -d -s |^OPEN .*-agent'", self.trace, re.M))


TMUX = """#!/usr/bin/env bash
case " $* " in *" list-panes "*) echo claude; exit 0 ;; esac
case " $* " in
  *" has-session "*)
    while [ $# -gt 0 ]; do [ "$1" = "-t" ] && { _t="$2"; break; }; shift; done
    grep -q -- "-s $_t " "$TRACE" && exit 0
    exit 1 ;;
esac
echo "TMUX: $*" >> "$TRACE"
"""
OTAMAN = """#!/usr/bin/env bash
if [ "$1 $2" = "launcher resolve" ]; then cat "$RESOLVED"; exit 0; fi
echo "OTAMAN[$PWD]: $*" >> "$TRACE"
[ "$1 $2" = "console seat" ] && exit "${SEAT_RC:-0}"
exit 0
"""
FAKE_SSH = """#!/usr/bin/env bash
echo "SSH: $*" >> "$TRACE"
case "$*" in *has-session*) exit 1 ;; esac
exit 0
"""


def _run_sh(launcher: Path, tmp_path: Path, *args: str, terminal: bool = True, **extra) -> Result:
    stubs = tmp_path / "bin"
    stubs.mkdir(exist_ok=True)
    for name, body in {
        "tmux": TMUX,
        "otaman": OTAMAN,
        "ssh": FAKE_SSH,
        "claude": "#!/bin/sh\n",
    }.items():
        _script(stubs / name, body)
    trace = tmp_path / "trace.txt"
    trace.write_text("", encoding="utf-8")
    resolved = tmp_path / "resolved.txt"
    resolved.write_text(_resolve_line(launcher), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "OTAMAN_HUMAN"} | {
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "TRACE": str(trace),
        "RESOLVED": str(resolved),
        "OTAMAN_READINESS_SETTLE": "0",
        **extra,
    }
    command = ["bash", str(launcher / "launch.sh"), *args]
    if terminal:
        code, output = run_in_pty(command, env, str(tmp_path))
    else:
        proc = subprocess.run(
            command, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60
        )
        code, output = proc.returncode, proc.stdout + proc.stderr
    return Result(code, output, trace.read_text(encoding="utf-8"))


def _seats(result: Result) -> int:
    return result.trace.count("console seat")


# ---------------------------------------------------------------------------
# launch.sh


@posix_launcher
@pytest.mark.parametrize(
    ("launch", "args", "terminal", "seats"),
    [
        (None, [], True, 1),
        (None, [], False, 0),
        (None, ["--no-console"], True, 0),
        ({"include_console": True}, ["full"], True, 1),
        ({"include_console": True}, ["full"], False, 0),
        ({"include_console": False}, ["full"], True, 0),
        ({"profiles": [{"name": "api", "agents": ["api-agent"]}]}, ["api"], True, 0),
        ({"profiles": [{"name": "api", "agents": ["api-agent"]}]}, ["full"], True, 1),
        (
            {
                "include_console": False,
                "profiles": [{"name": "api", "agents": ["api-agent"], "console": True}],
            },
            ["api"],
            True,
            1,
        ),
    ],
)
def test_launch_sh_seat_table(tmp_path, launch, args, terminal, seats):
    result = _run_sh(_program(tmp_path, launch=launch), tmp_path, *args, terminal=terminal)
    assert result.code == 0, result.output
    assert _seats(result) == seats, result.trace
    assert result.agents == (1 if args == ["api"] else 3)
    assert "Launch which set?" not in result.output


@posix_launcher
def test_launch_sh_seats_in_the_program_folder_and_names_enrolment(tmp_path):
    launcher = _program(tmp_path)
    result = _run_sh(launcher, tmp_path)
    assert f"OTAMAN[{launcher.parent.resolve()}]: console seat" in result.trace
    assert "otaman human enroll" in result.output
    enrolled = _run_sh(launcher, tmp_path, OTAMAN_HUMAN="roman")
    assert "otaman human enroll" not in enrolled.output
    assert "OTAMAN_HUMAN" not in (launcher / "launch.sh").read_text(encoding="utf-8").replace(
        "${OTAMAN_HUMAN:-}", ""
    ), "the launcher must never set or forward the identity"


@posix_launcher
@pytest.mark.parametrize(("launch", "code"), [(None, 0), ({"include_console": True}, 1)])
def test_launch_sh_failed_seat_fails_the_launch_only_when_asked(tmp_path, launch, code):
    args = ["full"] if launch else []
    result = _run_sh(_program(tmp_path, launch=launch), tmp_path, *args, SEAT_RC="1")
    assert result.code == code, result.output
    assert result.agents == 3
    assert "Open it by hand" in result.output and "otaman -i" in result.output


@posix_launcher
def test_launch_sh_ssh_mode_opens_the_console_on_the_server(tmp_path):
    result = _run_sh(_program(tmp_path, connection=SSH), tmp_path)
    # 3 = started, readiness unknown: the probe cannot see a remote session.
    assert result.code == 3, result.output
    seat = [line for line in result.trace.splitlines() if "SSH: -t " in line]
    assert len(seat) == 1 and "dev@h.example bash -lc" in seat[0]
    assert "/srv/proj-otaman" in seat[0] and "otaman\\ -i" in seat[0]
    assert "tmux" not in seat[0], "the agents' tmux server must not hold the console"
    assert _seats(result) == 0, "the console must not open on this machine"


# ---------------------------------------------------------------------------
# launch.ps1

#: Shadows the cmdlet, so a test opens no real window and records what would open.
SHADOW = (
    "function Start-Process { param($FilePath, $ArgumentList) "
    "if ($env:NO_WINDOWS -and $script:n++ -ge 3) { throw 'no window' }; "
    "$t = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($ArgumentList[-1])); "
    "Add-Content -LiteralPath $env:TRACE -Encoding UTF8 -Value ('OPEN ' + $t) }; "
)


def _run_ps1(exe: str, launcher: Path, tmp_path: Path, *args, terminal=True, **extra) -> Result:
    stubs = tmp_path / "bin"
    stubs.mkdir(exist_ok=True)
    trace, out = tmp_path / "trace.txt", tmp_path / "out.txt"
    trace.write_text("", encoding="utf-8")
    resolved = tmp_path / "resolved.txt"
    resolved.write_text(_resolve_line(launcher), encoding="utf-8")
    if WINDOWS:
        (stubs / "otaman.cmd").write_text(
            '@if "%RESOLVE_RC%"=="" (type "%RESOLVED%") else (exit /b %RESOLVE_RC%)\n',
            encoding="utf-8",
        )
        (stubs / "claude.cmd").write_text("@exit /b 0\n", encoding="utf-8")
        # Only the has-session probe fails: "not running yet".
        (stubs / "ssh.cmd").write_text(
            '@echo %* | "%SystemRoot%\\System32\\findstr.exe" has-session >nul && exit /b 1\n'
            "@exit /b 0\n",
            encoding="utf-8",
        )
        system = [Path(os.environ["SystemRoot"]) / "System32"]
    else:
        resolver = OTAMAN.replace(
            'cat "$RESOLVED"; exit 0', 'cat "$RESOLVED"; exit "${RESOLVE_RC:-0}"'
        )
        for name, body in {"otaman": resolver, "ssh": FAKE_SSH, "claude": "#!/bin/sh\n"}.items():
            _script(stubs / name, body)
        system = [Path("/usr/bin"), Path("/bin")]
        # The runner may have a real tmux in /usr/bin; the fake one answers first.
        _script(stubs / "tmux", TMUX)
    env = {k: v for k, v in os.environ.items() if k != "OTAMAN_HUMAN"} | {
        "PATH": os.pathsep.join(str(p) for p in [stubs, *system]),
        "TRACE": str(trace),
        "RESOLVED": str(resolved),
        **extra,
    }
    script = str(launcher / "launch.ps1").replace("'", "''")
    # 6> (information) keeps stdout a terminal while Write-Host is recorded.
    command = f"{SHADOW}& '{script}' {' '.join(args)} 6> '{out}'; exit $LASTEXITCODE"
    argv = [exe, "-NoProfile", *(["-ExecutionPolicy", "Bypass"] if WINDOWS else [])]
    argv += ["-Command", command]
    if not terminal:
        code = subprocess.run(argv, capture_output=True, env=env, timeout=60).returncode
    elif WINDOWS:
        hidden = subprocess.STARTUPINFO()
        hidden.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        code = subprocess.run(
            argv,
            env=env,
            timeout=60,
            startupinfo=hidden,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        ).returncode
    else:
        code, _ = run_in_pty(argv, env, str(tmp_path))
    raw = out.read_bytes() if out.exists() else b""
    text = raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf-8", "replace")
    return Result(code, text, trace.read_text(encoding="utf-8-sig"))


def _consoles(result: Result) -> list[str]:
    """Consoles opened in a window (Windows, ssh) or on the private tmux server."""
    lines = result.trace.splitlines()
    return [x for x in lines if ("OPEN " in x and "'Human'" in x) or "console seat" in x]


@needs_powershell
@each_powershell
@pytest.mark.parametrize(
    ("launch", "args", "terminal", "seats"),
    [
        (None, [], True, 1),
        (None, [], False, 0),
        (None, ["-NoConsole"], True, 0),
        ({"include_console": True}, [], True, 1),
        ({"include_console": False}, [], True, 0),
    ],
)
def test_launch_ps1_seat_table(exe, tmp_path, launch, args, terminal, seats):
    launcher = _program(tmp_path, launch=launch)
    result = _run_ps1(exe, launcher, tmp_path, *args, terminal=terminal)
    assert result.code == 0, result.output
    assert result.agents == 3, result.trace
    assert len(_consoles(result)) == seats, result.trace
    if seats and WINDOWS:
        assert _consoles(result)[0].endswith("it''s proj-otaman'; otaman -i")
        assert "otaman human enroll" in result.output


@needs_powershell
@each_powershell
@pytest.mark.skipif(not WINDOWS, reason="elsewhere the console is seated through tmux")
@pytest.mark.parametrize(("launch", "code"), [(None, 0), ({"include_console": True}, 1)])
def test_launch_ps1_failed_seat_fails_the_launch_only_when_asked(exe, tmp_path, launch, code):
    launcher = _program(tmp_path, launch=launch)
    result = _run_ps1(exe, launcher, tmp_path, NO_WINDOWS="1")
    assert result.code == code, result.output
    assert result.agents == 3
    assert "no window" in result.output and "Open it by hand" in result.output


@needs_powershell
@each_powershell
def test_launch_ps1_starts_an_agent_enabled_after_generation(exe, tmp_path):
    launcher = _program(tmp_path)
    settings = launcher / "launch-settings.yaml"
    data = yaml.safe_load(settings.read_text(encoding="utf-8"))
    data["agents"] = [{"name": n, "enabled": n != "web-agent"} for n in AGENTS]
    settings.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert _run_ps1(exe, launcher, tmp_path, terminal=False).agents == 2


@needs_powershell
@each_powershell
def test_launch_ps1_launches_nothing_when_the_settings_cannot_be_read(exe, tmp_path):
    result = _run_ps1(exe, _program(tmp_path), tmp_path, terminal=False, RESOLVE_RC="1")
    assert result.code == 3
    assert result.trace == ""
    assert "launching NOTHING" in result.output


@needs_powershell
@each_powershell
@pytest.mark.skipif(not WINDOWS, reason="opens a Windows PowerShell window")
def test_launch_ps1_ssh_mode_opens_the_console_on_the_server(exe, tmp_path):
    result = _run_ps1(exe, _program(tmp_path, connection=SSH), tmp_path)
    assert result.code == 0, result.output
    (seat,) = _consoles(result)
    assert "ssh -t dev@h.example 'bash -lc ''cd /srv/proj-otaman && {" in seat
    assert "otaman -i; }''" in seat
    assert "tmux" not in seat and '"' not in seat


# ---------------------------------------------------------------------------
# regeneration


@pytest.mark.parametrize("name", ["launch.sh", "launch.ps1"])
@pytest.mark.parametrize("connection", [None, SSH], ids=["local", "ssh"])
def test_regeneration_renders_the_settings_it_keeps(tmp_path, name, connection):
    launcher = _program(tmp_path, launch={"include_console": False}, connection=connection)
    before = (launcher / name).read_text(encoding="utf-8")
    result = generate(
        default_settings(project_name="other"),  # what `otaman init --yes` passes
        launcher,
        agent_repos={n: f"../{n}" for n in AGENTS},
    )
    assert "launch-settings.yaml" in result.preserved
    assert (launcher / name).read_text(encoding="utf-8") == before


def test_regeneration_keeps_working_with_keys_it_does_not_know(tmp_path):
    launcher = _program(tmp_path)
    (launcher / "launch-settings.yaml").write_text(
        "active_connection: lan\nconnections:\n  lan:\n    type: ssh\n", encoding="utf-8"
    )
    generate(default_settings(project_name="proj"), launcher)


def test_regeneration_refuses_a_connection_it_cannot_render(tmp_path):
    launcher = _program(tmp_path)
    before = (launcher / "launch.ps1").read_bytes()
    (launcher / "launch-settings.yaml").write_text(
        "version: 1\nconnection:\n  mode: carrier-pigeon\n", encoding="utf-8"
    )
    with pytest.raises(LauncherSettingsConflict, match="launch-settings.yaml"):
        generate(default_settings(project_name="proj"), launcher)
    assert (launcher / "launch.ps1").read_bytes() == before
