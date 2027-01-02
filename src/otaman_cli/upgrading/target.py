"""Start the target release's upgrade code from a throwaway environment (D1)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from otaman_cli.upgrading.contract import SUPPORTED, Refused
from otaman_cli.upgrading.release import Installation, Prepared, venv_python


def find_uv(inst: Installation) -> str:
    for candidate in (shutil.which("uv"), inst.home / ".local" / "bin" / "uv"):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise Refused("uv is not on this host; the installer puts it there")


def _run(command: list[str]) -> None:
    done = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    if done.returncode:
        said = " / ".join(done.stderr.strip().splitlines()[-3:])
        raise Refused(f"the release does not install from its lock: {said}")


def environment(inst: Installation, ready: Prepared, into: Path) -> Path:
    """The target release's otaman-cli in a new environment; its Python."""
    from otaman_cli.upgrading.release import host_os, lock_file, python_of, target_name

    uv = find_uv(inst)
    lock = lock_file(ready.top, target_name(host_os(), python_of(inst.venv)))
    shutil.rmtree(into, ignore_errors=True)
    _run([uv, "venv", "--quiet", "--python", str(venv_python(inst.venv)), str(into)])
    python = str(venv_python(into))
    offline = [uv, "pip", "install", "--quiet", "--python", python, "--offline", "--no-index"]
    offline += ["--find-links", str(ready.deps)]
    _run([*offline, "--require-hashes", "--no-deps", "-r", str(lock)])
    _run([*offline, "--find-links", str(ready.top / "wheels"), "otaman-cli"])
    return Path(python)


def contract_of(python: Path) -> None:
    """Refuse a release whose upgrade code this command cannot drive."""
    done = subprocess.run(
        [str(python), "-I", "-m", "otaman_cli.upgrading", "--contract"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    said = done.stdout.strip()
    if done.returncode or not said.isdigit():
        raise Refused("this release carries no upgrader")
    if int(said) not in SUPPORTED:
        raise Refused(
            f"this release's upgrader speaks contract {said}, which the installed command "
            "does not. Upgrade to an earlier release first"
        )


def hand_over(python: Path, data: dict, work: Path) -> int:
    path = work / "handover.json"
    path.write_text(json.dumps(data), "utf-8")
    # Inherits the terminal: it confirms and sudo may ask.
    return subprocess.run([str(python), "-I", "-m", "otaman_cli.upgrading", str(path)]).returncode
