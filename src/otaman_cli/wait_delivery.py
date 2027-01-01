"""Are "agent waits" messages reaching the human? (session-watchdog 4.1)

`otaman-bridge` records a failed delivery in
``<program>/.otaman/wait-notify-failure.json`` and removes the file on the next
successful one. This module reads that record and, with AFK on, asks the bridge
of the program whether it is running. Nothing here sends a message.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path

FAILURE_FILENAME = "wait-notify-failure.json"
_MAX_BYTES = 64 * 1024
_MAX_TEXT = 300
_PROBE_TIMEOUT_SECONDS = 2.0


@dataclass
class DeliveryReport:
    """What `otaman doctor` has to say; all fields None means nothing."""

    failure: str | None = None
    bridge_warning: str | None = None
    bridge_ok: str | None = None
    account: str | None = None


def printable(value: object) -> str:
    """One line of bounded length, safe to print: the text comes from outside."""
    if not isinstance(value, str):
        return ""
    return "".join(c if c.isprintable() else " " for c in value).strip()[:_MAX_TEXT]


def read_failure(root: Path) -> str | None:
    """Describe the recorded failed delivery; None if there is no record."""
    path = root / ".otaman" / FAILURE_FILENAME
    damaged = f".otaman/{FAILURE_FILENAME} cannot be read"
    try:
        # A FIFO here would block the read for ever.
        if not path.is_file():
            if path.exists():
                return f"{damaged} (not a regular file): a delivery failed, details unknown"
            return None
        with path.open("rb") as handle:
            data = json.loads(handle.read(_MAX_BYTES).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except Exception as exc:  # noqa: BLE001 - any damage is a line, never a crash
        return f"{damaged} ({type(exc).__name__}): a delivery failed, details unknown"
    failed_at = printable(data.get("failed_at")) or "unknown time"
    agent = printable(data.get("agent")) or "an agent"
    waiting_for = printable(data.get("waiting_for")) or "the human"
    reason = printable(data.get("reason")) or "no reason recorded"
    return (
        f"last waiting message was not delivered ({failed_at}): "
        f"{agent} was waiting for {waiting_for}. Reason: {reason}"
    )


def _bridge_lookup():
    """The account and endpoint helpers the bridge hooks use themselves.

    They live in `notify_lookup` from otaman-bridge PR 80 on, and in
    `stop_notify` before it.
    """
    try:
        from otaman_bridge import notify_lookup as lookup
    except ImportError:
        from otaman_bridge import stop_notify as lookup
    return lookup._derive_account, lookup._endpoint_file, lookup._read_endpoint


def _answers_as_bridge(port: int, account: str) -> bool:
    # No proxy: this is a loopback question. The body is checked because a
    # stale endpoint file can point at a port that something else now holds.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        url = f"http://127.0.0.1:{port}/status"
        with opener.open(url, timeout=_PROBE_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read(_MAX_BYTES).decode("utf-8"))
        return isinstance(data, dict) and data.get("account") == account
    except Exception:  # noqa: BLE001 - refused, timed out, not HTTP, not JSON
        return False


def _check_bridge(root: Path, report: DeliveryReport) -> None:
    from otaman_bridge.afk import read_afk

    if read_afk(root) is None:
        return
    derive_account, endpoint_file, read_endpoint = _bridge_lookup()
    account = derive_account(root)
    if account is None:
        report.bridge_warning = (
            "AFK is on, but this shell cannot determine the bridge account, so a "
            "running bridge cannot be checked; a session in the same position "
            "cannot send waiting messages"
        )
        return
    report.account = account = printable(account)
    path = endpoint_file(account)
    try:
        endpoint = read_endpoint(account)
    except Exception:  # noqa: BLE001 - valid JSON of the wrong shape raises
        endpoint = None
    if endpoint is None:
        why = "damaged endpoint file" if path.exists() else "no endpoint file"
        why = f"{why}: {path}"
    elif _answers_as_bridge(endpoint[0], account):
        report.bridge_ok = f"AFK is on and the bridge for account '{account}' is running"
        return
    else:
        why = f"the bridge on port {endpoint[0]} does not answer; stale endpoint file: {path}"
    report.bridge_warning = (
        f"AFK is on and no bridge runs for account '{account}' ({why}): "
        "waiting messages are not delivered"
    )


def check_waiting_delivery(root: Path) -> DeliveryReport:
    report = DeliveryReport(failure=read_failure(root))
    try:
        _check_bridge(root, report)
    except Exception as exc:  # noqa: BLE001 - doctor must finish its other checks
        report.bridge_warning = (
            f"cannot check whether waiting messages can be delivered: "
            f"{type(exc).__name__}: {printable(str(exc))}"
        )
    return report
