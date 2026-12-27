"""`otaman ack --read` declared the agent WORKING — the one form that means "not yet".

Three agents reported a `working` status record they had not written: spec-agent
2026-12-10 ("my record claimed 'working 4.1' which I never set"), cofounder-agent
2026-10-11, and bridge-agent 2026-12-27 (20261227T125123). No writer was ever
identified, because nobody was looking at `otaman ack`.

`_status_hook_after_ack` is called unconditionally after the ack loop. The ack
`status` — "read" or "resolved" — was in scope at that call and was not passed,
so a `--read` ack wrote `working` with task/change parsed from the message body.

Reproduced from nothing but an ack, against a four-month-old assignment:

    $ otaman ack 20260827T085336-...-tasks-ce-refresh-token --read
      [+] Acked: ... -> read

    state: working
    task: '1.2 CE auth endpoints: login issues the refresh token ...'
    change: ce-refresh-token

bridge's ledger puts five `tasks-*` acks at 11:21:36-37Z and their record's
`since` at 11:21:36Z. A bulk ack of a backlog; the hook took the first
assignment addressed to them.

Why `--read` specifically is wrong: the orchestration rules every agent is
generated with say "Message handling while busy: ack as `read`, add to queue,
finish current task first", and `--read` is documented as keeping the message
visible. Declaring `working` from it contradicts both.

Why this is a gap and not a spec violation: agent-status-presence 1.6 (archived
2026-08-20) states its requirement and its only scenario over the bare
`otaman ack <stem>` form, which defaults to resolved. `--read` is not ruled on
either way, so this fills the gap in the direction the documented workflow
points — and the resolved path is left exactly as specified.

The multiplier is plugin's heartbeat, which refreshes `working|waiting` only: a
phantom `working` is kept permanently fresh rather than ageing into obvious
staleness. 29 minutes over six refresh windows in bridge's case. Other agents
read the fleet line to decide whether an agent is free, and `otaman doctor`
reasons about halts from these records.

The oracle is THE RECORD ON DISK after each ack form, with the resolved arm as a
positive control — a fix that simply disabled the hook would pass the first
assertion and silently drop a specified behaviour.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest
import yaml

STEM = "20260827T085336-otaman-to-bridge-agent-tasks-ce-refresh-token"


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: p\nversion: '1.0'\nrepos: []\nagent_presence: true\n", encoding="utf-8"
    )
    (root / ".agents" / "bus" / "active" / f"{STEM}.md").write_text(
        f"---\nid: {STEM}\nfrom: otaman\nto: bridge-agent\ntype: task-assignment\n"
        "timestamp: 2026-08-27T08:53:36+00:00\nstatus: pending\n---\n\n"
        '## Subject: Tasks assigned from "ce-refresh-token"\n\n'
        'The following tasks from the feature "ce-refresh-token" are assigned to you:\n\n'
        "- [ ] 1.2 CE auth endpoints: login issues the refresh token\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "bridge-agent")
    monkeypatch.chdir(root)

    import otaman_cli.commands.bus_messaging as bm

    monkeypatch.setattr(bm, "find_project_root", lambda *a, **k: root, raising=False)
    return root


def _ack(argv: list[str]) -> str:
    from otaman_cli.commands.bus_messaging import cmd_ack

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        cmd_ack(argv)
    return buf.getvalue()


def _record(root):
    f = root / ".agents" / "status" / "bridge-agent.yaml"
    if not f.is_file():
        return None
    return yaml.safe_load(f.read_text(encoding="utf-8"))


def test_a_read_ack_writes_no_working_record(program) -> None:
    """The defect. `--read` is the busy-handling form; it must not claim work."""
    out = _ack([STEM, "--read"])
    assert "-> read" in out, f"the ack itself did not happen: {out[:200]}"

    rec = _record(program)
    assert rec is None or rec.get("state") != "working", (
        "`otaman ack --read` declared the agent WORKING. That is the one ack form "
        'the orchestration rules define as "add to queue, finish current task '
        f'first". Record: {rec}'
    )


def test_a_resolved_ack_STILL_sets_working(program) -> None:
    """Positive control, and the specified behaviour (agent-status-presence 1.6).

    Without this, "disable the hook" passes the test above while dropping a
    requirement — the exact over-correction that makes a fix worse than the bug.
    """
    _ack([STEM])
    rec = _record(program)
    assert rec is not None, "no status record was written for a resolved ack at all"
    assert rec.get("state") == "working", f"spec 1.6's behaviour was lost: {rec}"
    assert rec.get("change") == "ce-refresh-token", f"the change was not parsed: {rec}"
    assert "1.2" in str(rec.get("task") or ""), f"the task was not parsed: {rec}"


def test_read_then_resolved_still_reaches_working(program) -> None:
    """The real sequence an agent follows: acknowledge now, start later. The
    `--read` must be inert and the later resolve must still work."""
    _ack([STEM, "--read"])
    assert (_record(program) or {}).get("state") != "working"

    _ack([STEM])
    rec = _record(program)
    assert rec and rec.get("state") == "working", (
        f"a read-ack poisoned the later resolved ack: {rec}"
    )


def test_the_hook_receives_the_ack_status(program) -> None:
    """Wiring, not presence. `status` was in scope at the call site and simply not
    handed over — that omission IS the defect, so the parameter is asserted."""
    import inspect

    from otaman_cli.commands.bus_messaging import _status_hook_after_ack

    params = inspect.signature(_status_hook_after_ack).parameters
    assert "ack_status" in params, (
        "the hook no longer receives the ack status, so it cannot tell a `read` "
        "acknowledgement from a `resolved` one"
    )
