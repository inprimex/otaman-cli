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
    # A folder of its own: tmp_path also holds the suite's sandbox program.
    root = tmp_path / "home"
    _make_program(root, "alpha")
    _make_program(root, "beta")
    return root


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


def _set_project(home: Path, program: str, project: str) -> None:
    meta = home / "orgs" / "acme" / "programs" / program / f"{program}-meta"
    (meta / "platform.yaml").write_text(
        f"project: {project}\nversion: '1'\nrepos: []\n", encoding="utf-8"
    )


@pytest.mark.parametrize("command", ["doctor", "sync-repos", "models show", "afk status"])
def test_the_rest_of_the_commands_refuse_the_shared_way(home, command):
    result = _run(home, *command.split())
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "alpha" in out and "beta" in out and "--program <name>" in out


@pytest.mark.parametrize("command", ["doctor", "sync-repos", "afk status"])
def test_they_take_program_from_home(home, command):
    result = _run(home, *command.split(), "--program", "beta")
    out = result.stdout + result.stderr
    assert "Unknown flag" not in out and "no otaman workspace" not in out, out
    assert "Available programs" not in out


def test_afk_follows_the_flag_over_the_marker(home):
    repo = home / "orgs" / "acme" / "programs" / "alpha" / "alpha-app"
    repo.mkdir()
    (repo / ".otaman").write_text("../alpha-meta\n", encoding="utf-8")
    result = _run(home, "afk", "on", "--program", "beta", cwd=repo)
    assert result.returncode == 0, result.stdout + result.stderr
    programs = home / "orgs" / "acme" / "programs"
    assert (programs / "beta" / "beta-meta" / ".otaman" / "afk").is_file()
    assert not (programs / "alpha" / "alpha-meta" / ".otaman" / "afk").exists()


def test_program_show_takes_the_flag_its_refusal_advises(home):
    result = _run(home, "program", "show", "--program", "beta")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "beta-meta" in result.stdout or "beta" in result.stdout


def test_two_different_names_are_refused(home):
    result = _run(home, "program", "show", "alpha", "--program", "beta")
    assert result.returncode == 2


@pytest.mark.parametrize("project", ["beta", "omega"])
def test_the_console_names_programs_as_core_does(home, monkeypatch, project):
    """alpha's `project:` says something else; `-i` must not believe it."""
    from otaman_cli.console.bus import discover_programs

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in ("alpha", "beta"):
        _set_project(home, name, name)
    _set_project(home, "alpha", project)
    programs = discover_programs(home)
    assert len(programs) == 2, "one `project:` value must not merge two programs"
    chosen, error = select_program(["beta"], programs)
    assert error is None and chosen.root.name == "beta-meta"
    chosen, error = select_program(["alpha"], programs)
    assert error is None and chosen.root.name == "alpha-meta"
    if project == "omega":
        assert select_program(["omega"], programs)[0] is None


def _has_ambiguity_error() -> bool:
    from otaman_core import program_context

    return hasattr(program_context, "AmbiguousProgramError")


@pytest.mark.skipif(not _has_ambiguity_error(), reason="core without the ambiguity refusal")
@pytest.mark.parametrize(
    "argv", [["project", "list", "--program"], ["program", "show"], ["program", "status"]]
)
def test_a_name_two_orgs_hold_is_refused_with_both(home, argv):
    other = home / "orgs" / "zeta" / "programs" / "alpha" / "alpha-meta"
    (other / ".agents" / "bus").mkdir(parents=True)
    (other / "platform.yaml").write_text("project: alpha\nrepos: []\n", encoding="utf-8")
    result = _run(home, *argv, "alpha")
    out = result.stdout + result.stderr
    assert result.returncode != 0, out
    assert "acme/alpha" in out and "zeta/alpha" in out and "<org>/<name>" in out
    assert _run(home, *argv, "zeta/alpha").returncode == 0


def test_console_accepts_org_and_name(home):
    from otaman_cli.console.bus import discover_programs

    programs = discover_programs(home)
    chosen, error = select_program(["acme/beta"], programs)
    assert error is None and chosen.root.name == "beta-meta"


#: action -> (extra args, exit status, what the output says). Each answer is one
#: only `globex/beta` can give: it alone is limited and has an approver.
_PROGRAM_ACTIONS = {
    "show": ([], 0, "globex"),
    "status": ([], 0, "limited"),
    "enforce": ([], 0, "Enforce lifecycle: beta"),
    "limit": (["--dry-run"], 0, "already limited"),
    "suspend": (["--dry-run"], 0, "limited → suspended"),
    "resume": (["--dry-run"], 0, "limited → active"),
    "archive": (["--dry-run"], 0, "orgs/globex/"),
    "unarchive": (["--dry-run"], 1, "beta is limited, not archived"),
}


@pytest.mark.skipif(not _has_ambiguity_error(), reason="core without the ambiguity refusal")
@pytest.mark.parametrize("form", ["positional", "flag"])
@pytest.mark.parametrize("action", list(_PROGRAM_ACTIONS))
def test_a_qualified_name_works_for_every_program_action(home, monkeypatch, action, form):
    from otaman_core.lifecycle import lifecycle_registry_path, record_transition

    meta = home / "orgs" / "globex" / "programs" / "beta" / "beta-meta"
    (meta / ".agents" / "bus" / "active").mkdir(parents=True)
    (meta / "platform.yaml").write_text(
        "project: beta\nrepos: []\nhuman-roster:\n"
        "  - name: roman\n    email: roman@x.io\n    roles: [approver]\n",
        encoding="utf-8",
    )
    record_transition(
        lifecycle_registry_path(home / "orgs" / "globex"), "beta", "limited", by="roman"
    )
    monkeypatch.setenv("OTAMAN_HUMAN", "roman")
    for name in [n for n in os.environ if n.startswith("OTAMAN_RUNNER")]:
        monkeypatch.delenv(name)

    extra, status, says = _PROGRAM_ACTIONS[action]
    named = ["--program", "globex/beta"] if form == "flag" else ["globex/beta"]
    result = _run(home, "program", action, *named, *extra)
    out = result.stdout + result.stderr
    assert result.returncode == status, out
    assert says in out.replace("\\", "/"), out
