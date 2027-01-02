"""What a real Windows laptop showed about `otaman upgrade` (one-command-upgrade)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
import test_upgrade_laptop

from otaman_cli.upgrading import run, sessions
from otaman_cli.upgrading.contract import OK, RETURNED

APP = r"C:\Program Files\WindowsApps\Claude_1.0.0.0_x64__abc\app\claude.exe"
BUNDLED = r"C:\Users\r\AppData\Roaming\Claude\claude-code\2.1.0\claude.exe"


def home_of(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".otaman").mkdir(parents=True)
    return home


def look(home: Path, processes, *, laptop: bool, **runner):
    def get(url, token):
        runner.setdefault("asked", []).append(url)
        key = "critic_sessions" if url.endswith("critic-sessions") else "sessions"
        return 200, {key: []}

    replaces = None
    if laptop:
        replaces = (home / ".local" / "venv" / "otaman", home / ".otaman" / "otaman-plugin-tree")
    found = sessions.open_sessions(
        home, "org", listing=lambda: processes, get=get, replaces=replaces
    )
    return found


# -- 1: which processes are sessions the upgrade would disturb -------------------------


@pytest.mark.parametrize("laptop", [True, False])
def test_the_desktop_app_is_not_a_session(tmp_path, laptop):
    processes = [(n, [APP, "--type=renderer"]) for n in range(100, 111)]

    assert not look(home_of(tmp_path), processes, laptop=laptop).blocks


def test_a_windows_command_line_with_spaces_is_one_program():
    argv = sessions.split_command_line(f'"{APP}" --type=gpu')

    assert argv == [APP, "--type=gpu"]


@pytest.mark.parametrize("program", ["claude", BUNDLED])
def test_a_laptop_session_that_uses_nothing_here_does_not_block(tmp_path, program):
    assert not look(home_of(tmp_path), [(5, [program, "--continue"])], laptop=True).blocks


def test_a_server_still_blocks_on_any_harness(tmp_path):
    assert look(home_of(tmp_path), [(5, ["claude"])], laptop=False).open


def test_a_laptop_session_on_the_plugin_tree_blocks(tmp_path):
    home = home_of(tmp_path)
    argv = ["claude", "--plugin-dir", str(home / ".otaman" / "otaman-plugin-tree")]

    (line,) = look(home, [(5, argv)], laptop=True).open

    assert "agent session: claude, process 5" in line


def test_a_laptop_session_whose_tools_run_from_here_blocks(tmp_path):
    home = home_of(tmp_path)
    python = str(home / ".local" / "venv" / "otaman" / "bin" / "python")
    processes = [
        (5, [BUNDLED], 1),
        (6, ["cmd", "/c", "start"], 5),
        (7, [python, "-m", "otaman_plugin.servers.bus_server"], 6),
    ]

    (line,) = look(home, processes, laptop=True).open

    assert "process 5" in line


def test_a_daemon_from_here_is_not_a_session(tmp_path):
    home = home_of(tmp_path)
    otaman = str(home / ".local" / "venv" / "otaman" / "bin" / "otaman")

    assert not look(home, [(5, [otaman, "bridge", "run"])], laptop=True).blocks


def test_a_laptop_console_from_here_blocks(tmp_path):
    home = home_of(tmp_path)
    otaman = str(home / ".local" / "venv" / "otaman" / "bin" / "otaman")

    assert look(home, [(5, [otaman, "-i"])], laptop=True).open


# -- 2: a runner that is not this one ---------------------------------------------------


def endpoint(home: Path, host: str) -> None:
    (home / ".otaman" / "runner.endpoint").write_text(f"host={host}\nport=1\ntoken=t\n", "utf-8")


def test_a_laptop_never_asks_a_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("OTAMAN_ALLOW_INSECURE_RUNNER", "1")
    home = home_of(tmp_path)
    asked: list = []
    for host in ("192.0.2.9", "127.0.0.1"):
        endpoint(home, host)
        assert not look(home, [], laptop=True, asked=asked).blocks
    assert asked == []


def test_a_server_does_not_ask_a_runner_on_another_host(tmp_path, monkeypatch):
    monkeypatch.setenv("OTAMAN_ALLOW_INSECURE_RUNNER", "1")
    home = home_of(tmp_path)
    endpoint(home, "192.0.2.9")  # reserved for documentation: never this host
    asked: list = []

    assert not look(home, [], laptop=False, asked=asked).blocks
    assert asked == []


def test_a_runner_here_with_an_endpoint_elsewhere_cannot_say(tmp_path):
    home = home_of(tmp_path)
    endpoint(home, "192.0.2.9")
    runner = (9, ["/v/bin/python", "/h/.local/bin/otaman-runner", "run"])

    assert "another host" in look(home, [runner], laptop=False).unknown[0]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "0.0.0.0", "::1"])
def test_this_host_is_this_host(host):
    assert sessions.is_this_host(host)
    assert not sessions.is_this_host("192.0.2.9")


# -- 3: launchers that hold a copy of the plugin's scripts ------------------------------

machine = test_upgrade_laptop.machine  # the fixture of a laptop
OLD = b"old launcher\n"
NEW = b"new launcher\n"


@pytest.fixture
def wrapper(machine):
    """A hand-made launcher folder with scripts copied from the installed tree."""
    tree = machine.tree / "scripts"
    tree.mkdir()
    copies = machine.launcher / "scripts"
    copies.mkdir()
    names = ("launch-agents.ps1", "launch-resolve.py", "_resolve.py", "gone.py")
    for name in names:
        (tree / name).write_bytes(OLD)
    (copies / "launch-agents.ps1").write_bytes(OLD.replace(b"\n", b"\r\n"))  # a Windows copy
    (copies / "launch-resolve.py").write_bytes(OLD)
    (copies / "_resolve.py").write_bytes(b"changed by hand\n")
    (copies / "gone.py").write_bytes(OLD)
    (copies / "mine.ps1").write_bytes(b"my own\n")
    release = {name: NEW for name in names if name != "gone.py"}
    with tarfile.open(machine.top / "plugin-tree.tar.gz", "w:gz") as tar:
        for name, data in release.items():
            info = tarfile.TarInfo(f"./scripts/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return copies


def contents(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_unchanged_copies_are_replaced_and_changed_ones_named(machine, wrapper, capsys):
    assert run.upgrade(machine.data()) == OK

    held = contents(wrapper)
    assert held["launch-agents.ps1"] == held["launch-resolve.py"] == NEW
    assert held["_resolve.py"] == b"changed by hand\n"
    assert held["gone.py"] == OLD and held["mine.ps1"] == b"my own\n"
    out = capsys.readouterr().out
    assert f"{wrapper / '_resolve.py'} (changed)" in out
    assert f"{wrapper / 'gone.py'} (not in this release)" in out
    assert "mine.ps1" not in out and "2 replaced" in out


def test_replaced_copies_come_back_with_a_failed_upgrade(machine, wrapper):
    before = contents(wrapper)
    machine.failure = "the packages did not install"

    assert run.upgrade(machine.data()) == RETURNED

    assert contents(wrapper) == before


def test_a_dry_run_names_them_and_changes_nothing(machine, wrapper, capsys):
    before = contents(wrapper)
    data = machine.data() | {"dry_run": True}

    assert run.upgrade(data) == OK

    assert contents(wrapper) == before
    assert "_resolve.py (changed)" in capsys.readouterr().out


def test_a_plugin_checkout_is_not_a_launcher_copy(machine, wrapper):
    (machine.launcher / ".claude-plugin").mkdir()
    before = contents(wrapper)

    assert run.upgrade(machine.data()) == OK

    assert contents(wrapper) == before
