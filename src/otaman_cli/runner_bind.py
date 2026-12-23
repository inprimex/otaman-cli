"""Read the runner's bind posture — one home for the degraded-loopback surface.

runner-bind-degrade-visibility step 2/2. otaman-runner #96 added an additive `bind`
block to `GET /status` (runner-agent's contract-change 20261223T112124):

    {"configured_host": ..., "effective_host": ..., "degraded": bool,
     "degraded_reason": "local-only"|null, "degraded_since": iso|null,
     "rebind_attempts": int}

`degraded: true` means the HTTP and WS servers are reachable on LOOPBACK ONLY —
the unit is `active`, every other health signal is green, and nothing off-host can
reach it. On roman-ml after the 2026-12-04 reboot that was 7 of 9 CE-runtime orgs,
found only because a human eventually looked (deploy `20261204T132324`).

Two constraints, both runner-agent's and both load-bearing:

* **Localhost only, hard timeout.** This is read on a hot path.
* **A probe that could not run reports NOT CHECKED, never healthy.** Their words:
  "the whole incident is a system reporting healthy because every individual signal
  it checked was true." A green verdict this function did not earn would recreate
  the incident in the tool meant to surface it.

So the return is a tri-state, not a bool: the block, or a reason it is unknown.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: Hard cap. `otaman status` is typed constantly; a hung runner must not hang it.
PROBE_TIMEOUT_SECONDS = 0.6


def probe_bind(
    endpoint_path: Path | None = None, *, timeout: float = PROBE_TIMEOUT_SECONDS
) -> tuple[dict[str, Any] | None, str | None]:
    """``(bind, not_checked_reason)`` — exactly one is non-None.

    ``(None, None)`` means there is no local runner to ask about at all, which is
    not a failed check: a CE install has no runner by design, and printing NOT
    CHECKED on every such machine would be noise that teaches operators to ignore
    the line.
    """
    from otaman_cli.session_spawn import DEFAULT_RUNNER_ENDPOINT, load_runner_endpoint

    path = endpoint_path or DEFAULT_RUNNER_ENDPOINT
    if not path.is_file():
        return None, None  # no runner here — not a check that failed

    ep = load_runner_endpoint(path)
    if ep is None:
        return None, f"runner endpoint file is unreadable or incomplete: {path}"
    host, port, _token, scheme = ep

    # /status is the UNAUTHENTICATED route (runner-agent's contract), so no token is
    # sent. That also means a failure here is reachability, never authorisation.
    url = f"{scheme}://{host}:{port}/status"
    try:
        import urllib.error
        import urllib.request

        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - local
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - every failure is NOT CHECKED, never healthy
        return None, f"could not reach the local runner at {host}:{port} ({type(exc).__name__})"

    if not isinstance(payload, dict):
        return None, "runner /status did not return an object"
    bind = payload.get("bind")
    if not isinstance(bind, dict):
        # A runner older than #96 has no `bind` key. That is NOT "healthy" — it is a
        # runner that cannot tell us, and saying so is the difference the whole
        # change is about.
        return None, "this runner predates the `bind` block (otaman-runner #96)"
    return bind, None


def describe(bind: dict[str, Any]) -> list[str] | None:
    """Operator-facing lines for a DEGRADED bind, or None when it is healthy.

    Quiet when fine, deliberately: a line on every healthy run is a line nobody
    reads. Names both hosts, how long, and that it is retrying — the degrade is
    self-healing since #96, so a brief `degraded: true` right after boot is normal
    and one that persists across many attempts means the address is genuinely gone.
    """
    if not bind.get("degraded"):
        return None
    configured = bind.get("configured_host") or "?"
    effective = bind.get("effective_host") or "?"
    reason = bind.get("degraded_reason") or "unknown"
    attempts = bind.get("rebind_attempts")
    since = _age(bind.get("degraded_since"))

    detail = f"bound {effective}, configured {configured}"
    if since:
        detail += f", {since}"
    if isinstance(attempts, int):
        detail += f", {attempts} rebind attempt{'s' if attempts != 1 else ''}"
    return [
        f"runner: DEGRADED ({reason}) — {detail}, retrying",
        "  Nothing off-host can reach this runner: the bridge, the launcher and the",
        "  web client all fail while the unit still reports active. Restart it to",
        "  force a rebind, or check that the configured host is up.",
    ]


def _age(iso: Any) -> str | None:
    """'4m12s' from an ISO timestamp, or None when it is unusable."""
    if not isinstance(iso, str) or not iso:
        return None
    from datetime import datetime, timezone

    try:
        then = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    secs = int((datetime.now(timezone.utc) - then).total_seconds())
    if secs < 0:
        return None
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m{secs % 60:02d}s"
    return f"{secs // 3600}h{(secs % 3600) // 60:02d}m"
