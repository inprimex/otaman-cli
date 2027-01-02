"""Agent sessions and consoles of this org that an upgrade would stop (task 3.2).

Not being able to look is never an empty list: each source that cannot be read
is named, and blocks like an open session does.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

OVERRIDE = "--with-open-sessions"
_HARNESSES = frozenset({"claude", "codex", "opencode"})


@dataclass
class Found:
    open: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @property
    def blocks(self) -> bool:
        return bool(self.open or self.unknown)

    def lines(self) -> list[str]:
        return [f"open: {s}" for s in self.open] + [f"cannot say: {s}" for s in self.unknown]


def org_of_user() -> str:
    import getpass

    return getpass.getuser()


def _proc_processes(proc: Path = Path("/proc")) -> list[tuple[int, list[str]]]:
    """``(pid, argv)`` of this user's processes."""
    mine = os.getuid()
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != mine:
                continue
            raw = (entry / "cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue  # it ended while we looked
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        if argv:
            found.append((int(entry.name), argv))
    return found


def _windows_processes() -> list[tuple[int, list[str]]]:
    command = (
        "Get-CimInstance Win32_Process | Where-Object CommandLine | "
        "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    rows = json.loads(done.stdout or "[]")
    rows = rows if isinstance(rows, list) else [rows]
    return [
        (int(r["ProcessId"]), [a.strip('"') for a in str(r["CommandLine"]).split()]) for r in rows
    ]


def processes() -> list[tuple[int, list[str]]]:
    return _windows_processes() if os.name == "nt" else _proc_processes()


def _name(argument: str) -> str:
    name = argument.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd"):
        name = name.removesuffix(suffix)
    return name


def _harness(argv: list[str]) -> str:
    for argument in argv[:3]:
        if _name(argument) in _HARNESSES:
            return _name(argument)
        if "/claude-code/" in argument.replace("\\", "/") and " " not in argument:
            return "claude"
    return ""


def _console(argv: list[str]) -> bool:
    names = [_name(a) for a in argv[:4]]
    otaman = "otaman" in names or "otaman_cli.main" in argv[:4]
    return otaman and bool({"-i", "--interactive", "interactive"} & set(argv))


def _runner_running(found: list[tuple[int, list[str]]]) -> bool:
    return any("otaman-runner" in [_name(a) for a in argv[:3]] for _, argv in found)


def _get(url: str, token: str) -> tuple[int, object]:
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def _ask_runner(home: Path, org: str, running: bool, found: Found, get: Callable) -> None:
    from otaman_cli.session_spawn import _validate_spawn_target, load_runner_endpoint

    endpoint = home / ".otaman" / "runner.endpoint"
    try:
        loaded = load_runner_endpoint(endpoint)
    except (OSError, ValueError):
        loaded = None
    if loaded is None:
        if running:
            found.unknown.append(f"the runner runs, and {endpoint} does not say where")
        return
    host, port, token, scheme = loaded
    if refusal := _validate_spawn_target(host, scheme):
        found.unknown.append(f"the runner was not asked: {refusal}")
        return
    for path, key in (("sessions", "sessions"), ("critic-sessions", "critic_sessions")):
        url = f"{scheme}://{host}:{port}/{path}"
        try:
            status, body = get(url, token)
            rows = body[key] if status == 200 else None  # type: ignore[index]
        except Exception as exc:  # noqa: BLE001 - whatever fails, it was not read
            if running:
                found.unknown.append(f"the runner's /{path} ({type(exc).__name__})")
            continue  # a runner that is not running has no sessions to list
        if not isinstance(rows, list):
            # A 404 is an older runner: it cannot say, which is not "none".
            found.unknown.append(f"the runner's /{path} answered {status}")
            continue
        for row in rows:
            row = row if isinstance(row, dict) else {}
            if path == "sessions":
                found.open.append(
                    f"agent session {row.get('agent') or '?'} in "
                    f"{row.get('repo') or row.get('session_name') or '?'} (runner)"
                )
            elif row.get("org") in (org, None):
                unnamed = " (org not given)" if row.get("org") is None else ""
                found.open.append(
                    f"critic session {row.get('critic') or '?'} on "
                    f"{row.get('proposal') or '?'}{unnamed}"
                )


def open_sessions(
    home: Path,
    org: str = "",
    *,
    listing: Callable[[], list[tuple[int, list[str]]]] | None = None,
    get: Callable = _get,
) -> Found:
    found = Found()
    org = org or org_of_user()
    try:
        running = (listing or processes)()
    except Exception as exc:  # noqa: BLE001 - see the module docstring
        found.unknown.append(f"the process list ({type(exc).__name__})")
        running = []
        runner = True
    else:
        runner = _runner_running(running)
    for pid, argv in running:
        if pid == os.getpid():
            continue
        if name := _harness(argv):
            found.open.append(f"agent session: {name}, process {pid}")
        elif _console(argv):
            found.open.append(f"console: process {pid}")
    _ask_runner(home, org, runner, found, get)
    return found
