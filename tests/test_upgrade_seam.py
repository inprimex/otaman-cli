"""one-command-upgrade 3.6: the two hand-overs, and the exit values.

Installed command -> the target release's upgrader (a second process), and the
upgrader -> that release's ``ce-bootstrap.sh`` (the real one, when the
otaman-deploy checkout is beside this one).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_cli.upgrading import contract, install, run, target
from otaman_cli.upgrading.release import Installation, Prepared

BOOTSTRAP = Path(__file__).resolve().parents[2] / "otaman-deploy" / "ce" / "scripts"


def child(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.upgrading", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def ready(tmp: Path, offline: bool = True) -> Prepared:
    return Prepared(
        "v9.9.9", "ce", tmp / "a", tmp / "top", tmp / "deps", tmp / "c", tmp / "r", offline
    )


def test_the_exit_values():
    got = (contract.OK, contract.REFUSED, contract.USAGE, contract.RETURNED, contract.NOT_RETURNED)

    assert got == (0, 1, 2, 3, 4)


def test_the_target_says_which_contract_it_speaks():
    done = child("--contract")

    assert done.returncode == 0, done.stderr
    assert int(done.stdout) in contract.SUPPORTED


def test_what_the_installed_command_writes_the_target_reads(tmp_path):
    inst = Installation("v9.9.8", "ce", tmp_path / "home", tmp_path / "venv")
    data = run.handover(inst, ready(tmp_path), tmp_path, yes=True)

    got_inst, got = run.read_handover(json.loads(json.dumps(data)))

    assert got_inst == inst
    assert (got.tag, got.channel, got.top, got.offline) == ("v9.9.9", "ce", tmp_path / "top", True)


def test_another_contract_is_refused_by_the_target(tmp_path):
    path = tmp_path / "handover.json"
    path.write_text(json.dumps({"contract": 99}), "utf-8")

    done = child(str(path))

    assert done.returncode == contract.REFUSED, done.stdout + done.stderr
    assert "do not agree" in done.stdout


@pytest.mark.parametrize("said, why", [("99", "contract 99"), ("", "no upgrader")])
def test_the_installed_command_refuses_what_it_cannot_drive(monkeypatch, said, why):
    monkeypatch.setattr(
        target.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0 if said else 1, said, ""),
    )

    with pytest.raises(contract.Refused, match=why):
        target.contract_of(Path("python"))


@pytest.mark.skipif(not BOOTSTRAP.is_dir(), reason="no otaman-deploy checkout beside this one")
@pytest.mark.parametrize("offline", [True, False])
def test_the_installer_takes_every_argument_passed_to_it(tmp_path, offline):
    text = (BOOTSTRAP / "ce-bootstrap.sh").read_text("utf-8")

    command = install.bootstrap_command(ready(tmp_path, offline), "org", tmp_path / "r", sudo=True)

    assert command[:3] == ["sudo", "bash", str(tmp_path / "top/ce/scripts/ce-bootstrap.sh")]
    flags = [a for a in command if a.startswith("--")]
    assert ("--offline" in flags) is offline
    for flag in flags:
        assert re.search(rf"^\s*(--[a-z-]+\|)*{flag}(\|--[a-z-]+)*\)", text, re.M), flag
