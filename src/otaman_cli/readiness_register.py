"""What the launcher's readiness check does NOT detect — unattended-agent-launch 3.3.

> "A check that silently covers less than it claims is the defect this clause
> exists to prevent." — tasks.md 3.3

The check itself lives in the generated `launch.sh` (one region of
`launch.sh.j2`), so its limits are stated there, in the script an operator reads.
This module is the machine-checkable half: each gap is anchored to the template
text that implements or documents it, and `tests/test_readiness_reporting.py`
fails when an anchor stops resolving — so the register cannot quietly WIDEN
(a limit removed from the comment while still true) or quietly NARROW (a limit
fixed in code while still listed as a gap).

The incident: `launch.sh` reported `started=0 skipped=3 failed=0` with all three
sessions frozen on a dialog. The count was true and the conclusion was false,
because it measured process liveness and reported readiness.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["UNDETECTED", "Gap"]


@dataclass(frozen=True)
class Gap:
    what: str
    why: str
    anchor: str
    """A string that must still appear in launch.sh.j2."""


#: Deliberately includes the ORIGINAL incident's shape as the first entry: the
#: check cannot see it, and saying so is the whole of 3.3.
UNDETECTED: tuple[Gap, ...] = (
    Gap(
        what="a pane running claude but BLOCKED ON A DIALOG — the original incident",
        why="`pane_current_command` reports `claude` for a healthy pane and for one "
        "frozen on a prompt; they are identical to this check. Distinguishing them "
        "means reading pane contents, which design D3 explicitly does not require. "
        "Such a session is reported CONFIRMED, so `confirmed` means the process is "
        "up, NOT that the agent is working.",
        anchor="BLOCKED ON A DIALOG",
    ),
    Gap(
        what="an agent that started, errored, and left claude running",
        why="Same mechanism: the process is up, so the pane command is unchanged. "
        "Nothing short of reading output or asking the agent could tell.",
        anchor="errored, and left claude running",
    ),
    Gap(
        what="whether the agent reached its bus, repo, or MCP servers",
        why="Those are properties of the agent's own startup, visible to "
        "`otaman status` and not to tmux. The launcher's declared dependency set is "
        "`otaman` + `tmux`, and widening the check to ask the bus would make every "
        "launch depend on it.",
        anchor="whether the agent ever reached its bus",
    ),
    Gap(
        what="anything at all on an ssh connection",
        why="A per-session ssh round trip is a cost this launcher has no mandate to "
        "add. Remote sessions are reported unconfirmed BY REASON rather than "
        "silently counted as ready — the honest result of not looking.",
        anchor="the probe is local-only",
    ),
    Gap(
        what="a session that becomes unready AFTER the pass",
        why="The check is a single sample taken once, seconds after launch. It says "
        "nothing about any later moment, which is why it reports a confirmation "
        "rather than a guarantee.",
        anchor="Confirming readiness",
    ),
)
