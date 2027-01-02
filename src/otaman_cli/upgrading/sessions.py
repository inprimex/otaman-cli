"""Agent sessions and consoles of this org that an upgrade would stop (task 3.2).

Not being able to look is never an empty list: each source that cannot be read
is named, and blocks like an open session does.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

OVERRIDE = "--with-open-sessions"
_HARNESSES = frozenset({"claude", "codex", "opencode"})
#: Where the Claude desktop app is installed: also ``claude.exe``, and not a
#: session. The harness it starts for itself lives elsewhere and is one.
_DESKTOP_APPS = ("/windowsapps/claude_", "/anthropicclaude/", "/claude.app/contents/")


class Process(NamedTuple):
    pid: int
    argv: list[str]
    parent: int = 0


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


def _proc_processes(proc: Path = Path("/proc")) -> list[Process]:
    """This user's processes."""
    mine = os.getuid()
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != mine:
                continue
            raw = (entry / "cmdline").read_bytes()
            # The name may hold spaces and brackets; the fields follow the last one.
            parent = int(
                (entry / "stat").read_text("utf-8", "replace").rsplit(")", 1)[1].split()[1]
            )
        except (FileNotFoundError, ProcessLookupError):
            continue  # it ended while we looked
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        if argv:
            found.append(Process(int(entry.name), argv, parent))
    return found


def split_command_line(line: str) -> list[str]:
    """A Windows command line as arguments: quoted parts keep their spaces."""
    return [part.replace('"', "") for part in re.findall(r'(?:"[^"]*"|[^\s"])+', line)]


def _windows_processes() -> list[Process]:
    command = (
        "Get-CimInstance Win32_Process | Where-Object CommandLine | "
        "Select-Object ProcessId,ParentProcessId,CommandLine | ConvertTo-Json -Compress"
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
        Process(
            int(r["ProcessId"]),
            split_command_line(str(r["CommandLine"])),
            int(r.get("ParentProcessId") or 0),
        )
        for r in rows
    ]


def processes() -> list[Process]:
    return _windows_processes() if os.name == "nt" else _proc_processes()


def _name(argument: str) -> str:
    name = argument.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd"):
        name = name.removesuffix(suffix)
    return name


def _slashed(text: str) -> str:
    return text.replace("\\", "/").lower()


def _harness(argv: list[str]) -> str:
    if argv and any(app in _slashed(argv[0]) for app in _DESKTOP_APPS):
        return ""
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


def _runs_from(argv: list[str], replaces: tuple[Path, ...]) -> bool:
    """Whether a command line reaches into what a laptop upgrade replaces."""
    line = _slashed(" ".join(argv))
    # `~` may reach us unexpanded, so the plugin tree is also known by its tail.
    marks = [_slashed(str(path)) for path in replaces] + [".otaman/otaman-plugin-tree"]
    if any(mark in line for mark in marks):
        return True
    # A bare name is resolved on PATH, where this installation's command is.
    bare = argv and "/" not in _slashed(argv[0])
    return bool(bare) and (_name(argv[0]).startswith("otaman") or "otaman_plugin" in line)


def _uses(process: Process, running: list[Process], replaces: tuple[Path, ...]) -> bool:
    """A session, or anything it started, that runs from what is replaced."""
    family, seen = [process], {process.pid}
    while family:
        one = family.pop()
        if _runs_from(one.argv, replaces):
            return True
        for child in running:
            if child.parent == one.pid and child.pid not in seen:
                seen.add(child.pid)
                family.append(child)
    return False


def is_this_host(host: str) -> bool:
    """Whether *host* is an address of this machine.

    A datagram socket connected to a local address gets that address as its own.
    Nothing is sent. Binding would not tell: a server may allow any address.
    """
    try:
        rows = socket.getaddrinfo(host, 9, type=socket.SOCK_DGRAM)
    except (OSError, UnicodeError):
        return False
    for family, kind, proto, _, address in rows:
        target = address[0]
        if target in ("0.0.0.0", "::") or target.startswith("127.") or target == "::1":
            return True
        try:
            with socket.socket(family, kind, proto) as probe:
                probe.connect(address)
                if probe.getsockname()[0] == target:
                    return True
        except OSError:
            continue
    return False


def _runner_running(found: list[Process]) -> bool:
    return any("otaman-runner" in [_name(a) for a in one.argv[:3]] for one in found)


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
    if not is_this_host(host):
        # Another host's runner is not restarted here and is not this org's.
        if running:
            found.unknown.append(f"the runner runs here, and {endpoint} names another host")
        return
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
    listing: Callable[[], list] | None = None,
    get: Callable = _get,
    replaces: tuple[Path, ...] | None = None,
) -> Found:
    """What a restart, or a replacement of files, would disturb.

    *replaces* is given on a laptop, where nothing is restarted: only a session
    that runs from one of those folders counts, and no runner is asked.
    """
    found = Found()
    org = org or org_of_user()
    try:
        running = [Process(*row) for row in (listing or processes)()]
    except Exception as exc:  # noqa: BLE001 - see the module docstring
        found.unknown.append(f"the process list ({type(exc).__name__})")
        running = []
        runner = True
    else:
        runner = _runner_running(running)
    for one in running:
        if one.pid == os.getpid():
            continue
        if name := _harness(one.argv):
            if replaces is None or _uses(one, running, replaces):
                found.open.append(f"agent session: {name}, process {one.pid}")
        elif _console(one.argv):
            if replaces is None or _runs_from(one.argv, replaces):
                found.open.append(f"console: process {one.pid}")
    if replaces is None:
        _ask_runner(home, org, runner, found, get)
    return found
