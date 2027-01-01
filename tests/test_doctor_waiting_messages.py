"""session-watchdog 4.1 — `otaman doctor` shows undelivered waiting messages.

The CLI runs as a subprocess with its own HOME, and the bridge is the real
`BridgeDaemon` with the null transport.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from otaman_bridge.daemon import BridgeDaemon, write_endpoint_file
from otaman_bridge.transports.null import NullTransport

ACCOUNT = "sw-test"
FAILURE = "wait-notify-failure.json"


@pytest.fixture
def program(tmp_path: Path) -> Path:
    root = tmp_path / "program"
    (root / ".otaman").mkdir(parents=True)
    (root / ".agents").mkdir()
    (root / "platform.yaml").write_text("project: demo\nrepos: []\n", encoding="utf-8")
    return root


@pytest.fixture
def bridge_dir(tmp_path: Path) -> Path:
    path = tmp_path / "bridge"
    path.mkdir()
    return path


def _doctor(root: Path, bridge_dir: Path, **extra: str) -> str:
    home = root.parent / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "TMUX")}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        OTAMAN_ROOT=str(root),
        OTAMAN_TEST_MODE="1",
        OTAMAN_BRIDGE_DIR=str(bridge_dir),
        OTAMAN_ACTIVE_ROUTING=ACCOUNT,
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
        PYTHONIOENCODING="utf-8",
        NO_COLOR="1",
    )
    env.update(extra)
    proc = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", "doctor", str(root)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert "Traceback" not in proc.stdout + proc.stderr, proc.stderr
    assert "Environment Check" in proc.stdout, proc.stdout + proc.stderr
    return proc.stdout


def _afk_on(root: Path) -> None:
    (root / ".otaman" / "afk").write_text(
        "enabled_at: '2027-01-01T00:00:00+00:00'\nsource: manual\n", encoding="utf-8"
    )


def _record(root: Path, **fields: str) -> None:
    data = {
        "failed_at": "2027-01-01T01:49:26+00:00",
        "reason": "bridge returned HTTP 502: messenger refused",
        "agent": "core-agent",
        "waiting_for": "a permission or an answer",
    }
    data.update(fields)
    (root / ".otaman" / FAILURE).write_text(json.dumps(data), encoding="utf-8")


def _endpoint(bridge_dir: Path, port: int) -> None:
    write_endpoint_file(
        bridge_dir / f"bridge-{ACCOUNT}.endpoint",
        port=port,
        token="t",
        pid=1,
        account=ACCOUNT,
        transport="null",
    )


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- failure record
def test_failed_delivery_is_reported(program: Path, bridge_dir: Path):
    _record(program)
    out = _doctor(program, bridge_dir)
    assert "not delivered" in out
    assert "messenger refused" in out
    assert "core-agent" in out
    assert "a permission or an answer" in out
    assert "2027-01-01T01:49:26+00:00" in out


def test_record_without_agent_is_reported(program: Path, bridge_dir: Path):
    _record(program, agent="")
    out = _doctor(program, bridge_dir)
    assert "an agent was waiting for a permission or an answer" in out


@pytest.mark.parametrize(
    "content",
    [b"{not json", b"\xff\xfe\x00garbage", b"[1, 2]", b"", b"[" * 60000],
    ids=["broken-json", "not-utf8", "not-an-object", "empty", "deeply-nested"],
)
def test_damaged_record_gives_a_readable_line(program: Path, bridge_dir: Path, content: bytes):
    (program / ".otaman" / FAILURE).write_bytes(content)
    out = _doctor(program, bridge_dir)
    assert f"{FAILURE} cannot be read" in out


def test_unreadable_record_gives_a_readable_line(program: Path, bridge_dir: Path):
    (program / ".otaman" / FAILURE).mkdir()
    out = _doctor(program, bridge_dir)
    assert f"{FAILURE} cannot be read" in out


def test_record_text_cannot_drive_the_terminal(program: Path, bridge_dir: Path):
    _record(program, reason="boom\x1b[2J\nOK  all fine")
    out = _doctor(program, bridge_dir)
    assert "\x1b[2J" not in out
    assert "boom [2J OK  all fine" in out


def test_nothing_to_say_without_record_or_afk(program: Path, bridge_dir: Path):
    assert "Waiting messages" not in _doctor(program, bridge_dir)


# ---------------------------------------------------------------- AFK + bridge
def test_afk_on_without_endpoint_file_warns(program: Path, bridge_dir: Path):
    _afk_on(program)
    out = _doctor(program, bridge_dir)
    assert "AFK is on" in out
    assert "waiting messages are not delivered" in out
    assert "no endpoint file" in out


def test_afk_on_with_stale_endpoint_file_warns(program: Path, bridge_dir: Path):
    _afk_on(program)
    _endpoint(bridge_dir, _free_port())
    out = _doctor(program, bridge_dir)
    assert "waiting messages are not delivered" in out
    assert "does not answer" in out


def test_afk_on_with_another_service_on_the_port_warns(program: Path, bridge_dir: Path):
    """A stale file whose port was reused is not a running bridge."""

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _afk_on(program)
        _endpoint(bridge_dir, server.server_address[1])
        out = _doctor(program, bridge_dir)
    finally:
        server.shutdown()
        server.server_close()
    assert "waiting messages are not delivered" in out


@pytest.mark.parametrize("content", ["{broken", "[]", '{"port": "x"}'])
def test_afk_on_with_damaged_endpoint_file_warns(program: Path, bridge_dir: Path, content: str):
    _afk_on(program)
    (bridge_dir / f"bridge-{ACCOUNT}.endpoint").write_text(content, encoding="utf-8")
    assert "waiting messages are not delivered" in _doctor(program, bridge_dir)


def test_afk_on_with_running_bridge_is_ok(program: Path, bridge_dir: Path):
    daemon = BridgeDaemon(
        account=ACCOUNT,
        transport=NullTransport(allowlist={"*"}),
        endpoint_file=bridge_dir / f"bridge-{ACCOUNT}.endpoint",
    )
    daemon.start()
    try:
        _afk_on(program)
        # A proxy in the environment must not stand between doctor and loopback.
        out = _doctor(program, bridge_dir, http_proxy="http://127.0.0.1:9", no_proxy="")
    finally:
        daemon.stop()
    assert f"bridge for account '{ACCOUNT}' is running" in out
    assert "not delivered" not in out


def test_afk_off_does_not_warn_about_the_bridge(program: Path, bridge_dir: Path):
    _endpoint(bridge_dir, _free_port())
    assert "not delivered" not in _doctor(program, bridge_dir)


def test_afk_on_without_an_account_says_so(program: Path, bridge_dir: Path):
    _afk_on(program)
    out = _doctor(program, bridge_dir, OTAMAN_ACTIVE_ROUTING="")
    assert "cannot determine the bridge account" in out


# ---------------------------------------------------------------- the lookup
def test_bridge_helpers_are_the_source_of_the_lookup():
    from otaman_cli import wait_delivery

    derive, endpoint_file, read_endpoint = wait_delivery._bridge_lookup()
    for helper in (derive, endpoint_file, read_endpoint):
        assert helper.__module__ in ("otaman_bridge.notify_lookup", "otaman_bridge.stop_notify")


def test_shared_lookup_module_is_preferred(monkeypatch):
    """otaman-bridge PR 80 moves the helpers to `notify_lookup`."""
    import types

    import otaman_bridge

    from otaman_cli import wait_delivery

    shared = types.ModuleType("otaman_bridge.notify_lookup")
    shared._derive_account = shared._endpoint_file = shared._read_endpoint = lambda *_: None
    monkeypatch.setitem(sys.modules, "otaman_bridge.notify_lookup", shared)
    monkeypatch.setattr(otaman_bridge, "notify_lookup", shared, raising=False)
    assert wait_delivery._bridge_lookup()[0] is shared._derive_account
