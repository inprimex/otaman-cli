"""The return must not leave the installation without otaman (otaman-deploy#169).

one-command-upgrade 3.2: the services are stopped first, the saved copy is made
ready beside each target and swapped in, and nothing is deleted first.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_cli.upgrading import install, run, saved

WINDOWS = os.name == "nt"


def _venv(tmp_path: Path) -> tuple[Path, Path]:
    venv = tmp_path / "venv"
    package = venv / "lib" / "otaman_cli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("old\n")
    (package / "main.py").write_text("old\n")
    saved.save([venv], tmp_path / "copy")
    (package / "__init__.py").write_text("new\n")
    return venv, package


def _leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if ".otaman-" in p.name)


def test_a_process_writing_into_the_environment_does_not_empty_it(tmp_path, monkeypatch):
    """deploy-agent's case: a restarting bridge writes while the return removes."""
    venv, package = _venv(tmp_path)
    unlink, written = Path.unlink, []

    def unlink_while_a_daemon_writes(path: Path, *args, **kwargs) -> None:
        unlink(path, *args, **kwargs)
        if not written and venv.name in str(path):
            (package / "__pycache__").mkdir(parents=True, exist_ok=True)
            late = package / "__pycache__" / "main.cpython.pyc"
            late.write_bytes(b"x")
            written.append(late)

    # iterdir lists the folder before the write, so rmdir finds it not empty.
    real_iterdir = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(list(real_iterdir(self))))
    monkeypatch.setattr(Path, "unlink", unlink_while_a_daemon_writes)
    # shutil.rmtree does not go through Path.unlink.
    monkeypatch.setattr(os, "unlink", _writing(os.unlink, venv, package, written))

    assert saved.restore(tmp_path / "copy") == []

    assert (package / "__init__.py").is_file(), "the return left no otaman_cli"
    assert (package / "__init__.py").read_text() == "old\n"


def _writing(real, venv: Path, package: Path, written: list):
    def unlink(path, *args, **kwargs):
        real(path, *args, **kwargs)
        if not written:
            written.append(path)
            (package / "__pycache__").mkdir(parents=True, exist_ok=True)
            (package / "__pycache__" / "late.pyc").write_bytes(b"x")

    return unlink


@pytest.mark.parametrize("where", ["copytree", "swap"])
def test_an_interrupted_return_leaves_one_whole_installation(tmp_path, monkeypatch, where):
    venv, package = _venv(tmp_path)

    class Interrupted(BaseException):
        pass

    def stop(*args, **kwargs):
        if where == "copytree":
            # Half a copy, then the process ends.
            Path(args[1]).mkdir(parents=True)
        raise Interrupted

    with monkeypatch.context() as patched:
        if where == "copytree":
            patched.setattr(shutil, "copytree", stop)
        else:
            patched.setattr(saved, "_swap", stop)
        with pytest.raises(Interrupted):
            saved.restore(tmp_path / "copy")

    assert (package / "__init__.py").read_text() == "new\n", "the new installation is whole"
    assert (package / "main.py").read_text() == "old\n"

    assert saved.restore(tmp_path / "copy") == []
    assert (package / "__init__.py").read_text() == "old\n"
    assert _leftovers(tmp_path) == []


def test_a_copy_that_cannot_be_made_leaves_the_target_alone(tmp_path, monkeypatch):
    venv, package = _venv(tmp_path)
    monkeypatch.setattr(
        shutil, "copytree", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
    )

    (failed,) = saved.restore(tmp_path / "copy")

    assert str(venv) in failed
    assert (package / "__init__.py").read_text() == "new\n"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="renameat2 is Linux")
def test_the_target_is_never_absent_during_the_swap(tmp_path, monkeypatch):
    venv, package = _venv(tmp_path)
    monkeypatch.setattr(
        Path, "rename", lambda *a: pytest.fail("the folder was renamed away, not exchanged")
    )

    assert saved.restore(tmp_path / "copy") == []
    assert (package / "__init__.py").read_text() == "old\n"


def test_where_nothing_exchanges_the_old_one_is_renamed_aside(tmp_path, monkeypatch):
    venv, package = _venv(tmp_path)
    monkeypatch.setattr(saved, "_exchange", lambda a, b: False)

    assert saved.restore(tmp_path / "copy") == []

    assert (package / "__init__.py").read_text() == "old\n"
    assert _leftovers(tmp_path) == []


def test_a_folder_that_cannot_be_renamed_is_replaced_file_by_file(tmp_path, monkeypatch):
    """What Windows does to a folder with an open file in it."""
    venv, package = _venv(tmp_path)
    (package / "added.py").write_text("new\n")

    def refuse(staged, path):
        raise PermissionError("in use")

    monkeypatch.setattr(saved, "_swap", refuse)

    assert saved.restore(tmp_path / "copy") == []

    assert (package / "__init__.py").read_text() == "old\n"
    assert not (package / "added.py").exists()
    assert _leftovers(tmp_path) == []


def _hold(path: Path):
    """Open *path* as a reader that shares reading only (otaman-deploy#169)."""
    import ctypes
    from ctypes import wintypes

    create = ctypes.windll.kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 1, None, 3, 0, None)
    assert handle != wintypes.HANDLE(-1).value
    return lambda: ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))


@pytest.mark.skipif(not WINDOWS, reason="only Windows holds a file against replacement")
def test_a_held_file_that_did_not_change_does_not_stop_the_return(tmp_path):
    venv, package = _venv(tmp_path)
    release = _hold(package / "main.py")
    try:
        assert saved.restore(tmp_path / "copy") == []
    finally:
        release()

    assert (package / "__init__.py").read_text() == "old\n"


@pytest.mark.skipif(not WINDOWS, reason="only Windows holds a file against replacement")
def test_a_held_changed_file_is_named_and_the_rest_is_returned(tmp_path):
    venv, package = _venv(tmp_path)
    (package / "main.py").write_text("newer\n")
    release = _hold(package / "main.py")
    try:
        (failed,) = saved.restore(tmp_path / "copy")
    finally:
        release()

    assert "main.py" in failed
    assert (package / "__init__.py").read_text() == "old\n"
    assert saved.restore(tmp_path / "copy") == []
    assert (package / "main.py").read_text() == "old\n"


# -- the daemons ---------------------------------------------------------------------


def _systemctl(monkeypatch, up=lambda unit: True):
    calls: list[tuple[str, ...]] = []

    def systemctl(*args):
        calls.append(args)
        code = 0 if args[0] != "is-active" or up(args[-1]) else 3
        return subprocess.CompletedProcess(args, code, "", "")

    monkeypatch.setattr(install, "_systemctl", systemctl)
    monkeypatch.setattr(install, "SETTLE_SECONDS", 0)
    return calls


def test_the_return_stops_the_daemons_first_and_clears_their_start_limit(tmp_path, monkeypatch):
    calls = _systemctl(monkeypatch)
    monkeypatch.setattr(saved, "restore", lambda copy: calls.append(("restore",)) or [])

    run._return(tmp_path / "copy", tmp_path, ["otaman-bridge@alpha"])

    verbs = [c[0] for c in calls]
    assert verbs.index("stop") < verbs.index("restore"), calls
    assert verbs.index("restore") < verbs.index("reset-failed") < verbs.index("restart"), calls


def test_only_this_orgs_units_are_stopped_and_cleared(tmp_path, monkeypatch):
    """A unit that did not run is stopped too, and is not started afterwards."""
    ours = ["otaman-bridge@alpha", "otaman-bridge@beta", "otaman-runner@org"]
    calls = _systemctl(monkeypatch, up=lambda unit: unit != "otaman-bridge@beta")
    monkeypatch.setattr(saved, "restore", lambda copy: [])

    run._return(tmp_path / "copy", tmp_path, [ours[0]], units=ours)

    named = {c[0]: [u for d in calls if d[0] == c[0] for u in d[1:]] for c in calls}
    assert named["stop"] == ours
    assert named["reset-failed"] == named["restart"] == [ours[0], ours[2]]


# -- doctor is compared by name (design D7) ----------------------------------------


def _doctor(monkeypatch, tmp_path, *rows: str) -> set[str]:
    said = "\n".join(rows) + "\n  [!] Exit 1 — failing: 1 environment check(s)\n"
    monkeypatch.setattr(
        install.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, said, ""),
    )
    return install.doctor_failures(tmp_path, tmp_path)


def test_one_failing_check_replaced_by_another_is_a_new_failure(tmp_path, monkeypatch):
    before = _doctor(monkeypatch, tmp_path, "  [FAIL] Claude CLI (2.0.1)", "  [OK] SSH Keys")
    after = _doctor(monkeypatch, tmp_path, "  [OK] Claude CLI", "  [FAIL] SSH Keys (2 SSH repos)")

    assert after - before == {"SSH Keys"}


def test_a_detail_that_changes_is_the_same_failure(tmp_path, monkeypatch):
    before = _doctor(monkeypatch, tmp_path, "  [FAIL]  web  registered path absent: /a")
    after = _doctor(monkeypatch, tmp_path, "  \x1b[31m[FAIL]\x1b[0m  web  not a git repository: /a")

    assert after == before
    assert "web" in after
