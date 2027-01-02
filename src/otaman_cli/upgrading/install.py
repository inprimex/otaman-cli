"""Installing on a server, and the checks before and after (task 3.2)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from otaman_cli.upgrading.contract import Refused
from otaman_cli.upgrading.release import SYSTEM_TRUST, Installation, Prepared, venv_python

#: How long a restarted daemon is watched before it counts as running.
SETTLE_SECONDS = 10
#: Generated beside the repos; bus messages and secrets are never listed.
_GENERATED = ("CLAUDE.local.md", ".claude/settings.local.json", ".mcp.json", ".otaman")


def units_dir(inst: Installation) -> Path:
    return inst.home / ".config" / "systemd" / "user"


def is_server(inst: Installation) -> bool:
    return os.name != "nt" and (units_dir(inst) / "otaman-bridge@.service").is_file()


def programs(inst: Installation, org: str) -> dict[str, Path]:
    """``{program: its otaman folder}``, found as the installer finds them."""
    found: dict[str, Path] = {}
    registry = inst.home / ".config" / "otaman" / "platforms"
    for link in sorted(registry.glob("*.yaml")):
        if link.is_symlink() and link.exists():
            found[link.stem] = link.resolve().parent
    root = inst.home / "orgs" / org / "programs"
    for directory in sorted(root.glob("*")):
        if directory.name in found:
            continue
        metas = [
            m
            for m in sorted(directory.glob("*"))
            if (m / "platform.yaml").is_file() and (m / ".agents" / "bus").is_dir()
        ]
        if len(metas) == 1:
            found[directory.name] = metas[0]
    return found


def generated_files(metas: list[Path]) -> list[Path]:
    import yaml

    paths: list[Path] = []
    for meta in metas:
        try:
            config = yaml.safe_load((meta / "platform.yaml").read_text("utf-8")) or {}
            repos = [meta / str(r["path"]) for r in config.get("repos") or [] if r.get("path")]
        except Exception as exc:  # noqa: BLE001 - what cannot be listed cannot be saved
            raise Refused(
                f"{meta / 'platform.yaml'} cannot be read ({type(exc).__name__})"
            ) from None
        paths += [meta / "CLAUDE.md", meta / ".mcp.json"]
        paths += [repo / name for repo in repos if repo.is_dir() for name in _GENERATED]
    return paths


def to_save(inst: Installation, metas: list[Path]) -> list[Path]:
    otaman = inst.home / ".otaman"
    return [
        inst.venv,
        otaman / "otaman-plugin-tree",
        otaman / "release.yaml",
        otaman / "edition.yaml",
        *sorted(units_dir(inst).glob("otaman-*")),
        *(inst.home / ".local" / "bin" / n for n in ("otaman", "otaman-bridge", "otaman-runner")),
        *generated_files(metas),
    ]


# -- daemons --------------------------------------------------------------------


def units(org: str, names: list[str]) -> list[str]:
    return [f"otaman-bridge@{name}" for name in names] + [f"otaman-runner@{org}"]


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    runtime = env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
    return subprocess.run(
        ["systemctl", "--user", *args], env=env, capture_output=True, text=True, timeout=120
    )


def running(names: list[str]) -> list[str]:
    try:
        return [u for u in names if _systemctl("is-active", "--quiet", u).returncode == 0]
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused(f"the daemons cannot be asked about ({type(exc).__name__})") from None


def stop(names: list[str]) -> None:
    """Stop this org's units before what they run from is replaced.

    A unit that cannot be stopped does not stop the return: the swap is safe
    under a running process.
    """
    for name in names:
        try:
            _systemctl("stop", name)
        except (OSError, subprocess.SubprocessError):
            pass


def restart(names: list[str]) -> None:
    if names:
        _systemctl("daemon-reload")
        # A unit that hit its start limit would refuse the restart.
        for name in names:
            _systemctl("reset-failed", name)
        _systemctl("restart", *names)


def not_running(names: list[str]) -> list[str]:
    """Those of *names* not active, now or a little later."""
    down = [u for u in names if u not in running(names)]
    if down or not names:
        return down
    time.sleep(SETTLE_SECONDS)
    return [u for u in names if u not in running(names)]


# -- checks ----------------------------------------------------------------------


def wheel_versions(wheels: Path) -> dict[str, str]:
    out = {}
    for wheel in wheels.glob("*.whl"):
        name, version = wheel.name.split("-")[:2]
        out[name.replace("_", "-").lower()] = version
    return out


def installed_versions(venv: Path) -> dict[str, str]:
    code = (
        "import importlib.metadata as m, json;"
        "print(json.dumps({d.metadata['Name'].lower().replace('_','-'): d.version "
        "for d in m.distributions() if d.metadata['Name'].lower().startswith('otaman')}))"
    )
    try:
        done = subprocess.run(
            [str(venv_python(venv)), "-c", code], capture_output=True, text=True, timeout=120
        )
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def wrong_versions(
    before: dict[str, str], after: dict[str, str], target: dict[str, str]
) -> list[str]:
    expected = {*before, "otaman-cli"} & set(target)
    return [
        f"{name} reports {after.get(name, 'nothing')}, not {target[name]}"
        for name in sorted(expected | (set(after) & set(target)))
        if after.get(name) != target[name]
    ]


def doctor_failures(venv: Path, meta: Path) -> set[str]:
    """What `otaman doctor` says is failing for one program."""
    otaman = venv / ("Scripts/otaman.exe" if os.name == "nt" else "bin/otaman")
    env = {k: v for k, v in os.environ.items() if k not in ("OTAMAN_ROOT", "PYTHONPATH")}
    try:
        done = subprocess.run(
            [str(otaman), "doctor"], cwd=meta, env=env, capture_output=True, text=True, timeout=600
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {f"doctor could not run ({type(exc).__name__})"}
    if done.returncode == 0:
        return set()
    text = re.sub(r"\x1b\[[0-9;]*m", "", done.stdout + done.stderr)
    # By name (design D7): the summary counts, so one failing check replaced by
    # another would read the same. A row's details differ between releases.
    rows = re.findall(r"^\s*\[FAIL\]\s+(.+)$", text, re.MULTILINE)
    names = {re.split(r"\s{2,}|\s\(", row.strip())[0] for row in rows}
    said = re.findall(r"failing: (.+)", text)
    if said:
        names |= {re.sub(r"^\d+ ", "", part.strip()) for part in said[-1].split(",")}
    return names or {f"doctor exit {done.returncode}"}


@dataclass
class Before:
    versions: dict[str, str]
    running: list[str]
    failing: dict[str, set[str]]


def look(inst: Installation, org: str, found: dict[str, Path], server: bool) -> Before:
    return Before(
        installed_versions(inst.venv),
        running(units(org, list(found))) if server else [],
        {name: doctor_failures(inst.venv, meta) for name, meta in found.items()},
    )


def check(inst: Installation, ready: Prepared, found: dict[str, Path], before: Before) -> list[str]:
    """What the new release fails that the old one did not; empty is a pass."""
    wrong = wrong_versions(
        before.versions, installed_versions(inst.venv), wheel_versions(ready.top / "wheels")
    )
    wrong += [f"{unit} is not running" for unit in not_running(before.running)]
    for name, meta in found.items():
        new = doctor_failures(inst.venv, meta) - before.failing.get(name, set())
        wrong += [f"otaman doctor in {name}: {failure}" for failure in sorted(new)]
    return wrong


# -- the installer ---------------------------------------------------------------


def bootstrap_command(ready: Prepared, org: str, record: Path, *, sudo: bool) -> list[str]:
    """What is passed to the release's `ce-bootstrap.sh` (agreed with deploy-agent)."""
    command = ["sudo"] if sudo else []
    command += ["bash", str(ready.top / "ce" / "scripts" / "ce-bootstrap.sh")]
    command += ["--org", org, "--all-programs"]
    command += ["--release-dir", str(ready.top), "--deps-dir", str(ready.deps)]
    if ready.offline:
        command.append("--offline")
    command += ["--trusted-root", str(ready.sigstore_root), "--verifier", str(ready.verifier)]
    command += ["--release-record", str(record)]
    return command


def needs_sudo() -> bool:
    """A server install keeps its trust under /opt; a self-serve one needs no root."""
    return os.geteuid() != 0 and SYSTEM_TRUST.parent.is_dir()


def can_sudo() -> None:
    if shutil.which("sudo") is None:
        raise Refused("this installation is root-owned and sudo is not available")
    if subprocess.run(["sudo", "-v"]).returncode:
        raise Refused("sudo was not granted")


def server_install(ready: Prepared, org: str, record: Path) -> str:
    """Run the release's installer; ``""`` on success."""
    for name in (f"SHA256SUMS.{ready.channel}", f"SHA256SUMS.{ready.channel}.sigstore.json"):
        if not (ready.top / name).is_file():
            shutil.copy2(ready.assets / name, ready.top / name)
    done = subprocess.run(bootstrap_command(ready, org, record, sudo=needs_sudo()))
    return f"ce-bootstrap.sh exited {done.returncode}" if done.returncode else ""
