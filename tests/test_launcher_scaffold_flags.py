"""`otaman launcher <target>` takes the flags its scaffolder takes, and no others."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("otaman_plugin.scaffold_launcher")


@pytest.fixture
def work(tmp_path):
    """A folder of its own: ``tmp_path`` already holds the suite's sandbox."""
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def _run(tmp_path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", "launcher", *args],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def test_every_flag_the_scaffolder_takes_is_taken(work):
    from otaman_plugin.scaffold_launcher import parse_args

    flags = ["--" + k.replace("_", "-") for k in parse_args(["t"]) if k not in ("target", "force")]
    assert "--remote-host" in flags and "--mesh-host" in flags
    args = [token for flag in flags for token in (flag, f"value-of{flag[1:]}")]

    result = _run(work, "proj", *args, "--force")

    assert result.returncode == 0, result.stdout + result.stderr
    settings = (work / "proj" / "launch-settings.yaml").read_text("utf-8")
    assert "value-of-remote-host" in settings and "value-of-mesh-host" in settings


def test_force_overwrites_and_without_it_nothing_is(work):
    assert _run(work, "proj").returncode == 0
    (work / "proj" / "launch-settings.yaml").write_text("mine\n", "utf-8")

    assert _run(work, "proj").returncode == 1
    assert (work / "proj" / "launch-settings.yaml").read_text("utf-8") == "mine\n"
    assert _run(work, "--force", "proj").returncode == 0
    assert (work / "proj" / "launch-settings.yaml").read_text("utf-8") != "mine\n"


@pytest.mark.parametrize(
    "args",
    [
        ["proj", "--zz"],
        ["--zz"],
        ["proj", "--maestro-dir", "x"],
        ["proj", "--remote-host=h"],
        ["proj", "-x"],
        ["--name"],
        ["proj", "--remote-host"],
        ["proj", "--name", "--force"],
    ],
    ids=" ".join,
)
def test_the_rest_is_refused_and_nothing_is_created(work, args):
    result = _run(work, *args)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "Nothing was scaffolded" in result.stdout + result.stderr
    assert list(work.iterdir()) == []
