"""Program-scoped commands outside a program (program-crud-and-context-resolution 2.1).

The commands are run as a user runs them, in a child process with its own HOME,
because the defect was in what the real command printed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from otaman_cli import program_scope
from otaman_cli.console.launch import select_program

#: Every place otaman_cli and its siblings can be imported from in this run.
_PATH = os.pathsep.join(p for p in sys.path if p)


def _make_program(home: Path, name: str) -> Path:
    meta = home / "orgs" / "acme" / "programs" / name / f"{name}-meta"
    (meta / ".agents" / "bus" / "active").mkdir(parents=True)
    (meta / "platform.yaml").write_text(
        f"project: {name}\nversion: '1'\nrepos:\n"
        f"  - name: {name}-app\n    path: ../{name}-app\n    owner: {name}-agent\n",
        encoding="utf-8",
    )
    return meta


def _run(home: Path, *argv: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("OTAMAN_ROOT", "MAESTRO_ROOT", "OTAMAN_AGENT", "OTAMAN_WORKSPACE")
    }
    env |= {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "OTAMAN_TEST_MODE": "1",
        "PYTHONPATH": _PATH,
        "PYTHONIOENCODING": "utf-8",
    }
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *argv],
        cwd=cwd or home,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    _make_program(tmp_path, "alpha")
    _make_program(tmp_path, "beta")
    return tmp_path


@pytest.mark.parametrize(
    "argv",
    [
        ["project", "list"],
        ["project", "show", "x"],
        ["spec", "status"],
        ["knowledge", "list"],
        ["status"],
        ["check"],
        ["program", "status"],
    ],
    ids=" ".join,
)
def test_refusal_lists_programs_and_never_says_init(home, argv):
    result = _run(home, *argv)
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "alpha" in out and "beta" in out and "--program <name>" in out
    assert "otaman init" not in out


def test_program_flag_targets_a_program_from_home(home):
    result = _run(home, "project", "list", "--program", "beta")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "beta-app" in result.stdout and "alpha-app" not in result.stdout


def test_unknown_program_lists_the_known_ones(home):
    result = _run(home, "project", "list", "--program", "nosuch")
    out = result.stdout + result.stderr
    assert result.returncode == 1
    assert "nosuch" in out and "alpha" in out and "otaman init" not in out


def test_program_directory_resolves_without_a_marker(home):
    result = _run(home, "project", "list", cwd=home / "orgs" / "acme" / "programs" / "alpha")
    assert "alpha-app" in result.stdout, result.stdout + result.stderr


def test_explicit_program_outranks_the_marker(home):
    repo = home / "orgs" / "acme" / "programs" / "alpha" / "alpha-app"
    repo.mkdir()
    (repo / ".otaman").write_text("../alpha-meta\n", encoding="utf-8")
    assert "alpha-app" in _run(home, "project", "list", cwd=repo).stdout
    chosen = _run(home, "project", "list", "--program", "beta", cwd=repo)
    assert "beta-app" in chosen.stdout, chosen.stdout + chosen.stderr


def test_program_action_takes_its_name_from_home(home):
    result = _run(home, "program", "status", "beta", "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout[result.stdout.index("{") :])


def test_programs_is_program_list(home):
    result = _run(home, "programs")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "alpha" in result.stdout and "beta" in result.stdout


def test_no_programs_still_advises_init(tmp_path):
    result = _run(tmp_path, "project", "list")
    assert result.returncode == 1
    assert "otaman init" in result.stdout + result.stderr


@pytest.mark.parametrize(
    "argv",
    [["--version"], ["help"], ["project"], ["project", "list", "--help"], ["program", "list"]],
    ids=" ".join,
)
def test_commands_that_need_no_program_still_work(home, argv):
    result = _run(home, *argv)
    assert "Available programs" not in result.stdout + result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")
def test_terminal_offers_the_picker_and_proceeds(home):
    import pty
    import select
    import time

    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - the child
        os.chdir(home)
        env = {"HOME": str(home), "PYTHONPATH": _PATH, "PATH": os.environ["PATH"]}
        env |= {"OTAMAN_TEST_MODE": "1", "TERM": "xterm"}
        # Without TMPDIR the child's tmp tree is /tmp, and on macOS the sandbox is not.
        env |= {"TMPDIR": tempfile.gettempdir()}
        os.execve(sys.executable, [sys.executable, "-m", "otaman_cli.main", "project", "list"], env)
    seen, answered, deadline = b"", False, time.monotonic() + 60
    while time.monotonic() < deadline:
        if not select.select([fd], [], [], 0.2)[0]:
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        seen += chunk
        if b"\x1b[6n" in chunk:  # the picker asks where the cursor is
            os.write(fd, b"\x1b[1;1R")
        if not answered and b"Which program?" in seen and b"beta" in seen:
            time.sleep(0.5)
            # Down + Enter for questionary; the numbered fallback reads a digit.
            os.write(fd, b"2\r" if b"Choice [" in seen else b"\x1b[B\r")
            answered = True
    status = os.waitpid(pid, 0)[1]
    assert answered and os.waitstatus_to_exitcode(status) == 0, seen.decode(errors="replace")
    assert b"beta-app" in seen


def test_split_program_flag_leaves_values_and_passthrough_alone():
    split = program_scope.split_program_flag
    assert split(["list", "--program", "a"]) == ("a", ["list"])
    assert split(["list", "--program=a"]) == ("a", ["list"])
    assert split(["x", "--subject", "--program"]) == (None, ["x", "--subject", "--program"])
    assert split(["run", "--", "t", "--program", "a"])[0] is None


def test_console_resolves_a_program_the_same_way(home, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("HOME", str(home))
    base = home / "orgs" / "acme" / "programs"
    programs = [
        SimpleNamespace(name=f"{n}-project", root=base / n / f"{n}-meta") for n in ("alpha", "beta")
    ]
    # by directory name, as `--program` does
    assert select_program(["beta"], programs) == (programs[1], None)
    monkeypatch.chdir(base / "alpha")
    assert select_program([], programs) == (programs[0], None)
    monkeypatch.chdir(home)
    assert select_program([], programs) == (None, None)
