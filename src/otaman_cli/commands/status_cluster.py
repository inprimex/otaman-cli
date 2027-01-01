"""`otaman status`/`set-status`/`whoami`/`iam` — migrated from main.py.

cmd_fleet_status is imported by commands/check.py (its "fleet summary"
section reuses it for the full-table case) -- that import now points
here instead of otaman_cli.main.

_resolve_bus_paths and _get_agent_ack_status stay in main.py: both are
genuinely shared utilities used by many already-migrated command
modules (check, complete, approve, bus_messaging, this one), not
exclusive to any single command.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from otaman_cli.bus_paths import _get_agent_ack_status, _resolve_bus_paths
from otaman_cli.commands import CommandSpec, register, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI, C


def _registered_without_a_row(root: Path, records) -> tuple[list[str], int, str | None]:
    """Registered agents that have no status row, and why we might not know.

    Returns ``(names, roster_total, reason_unavailable)``. A readable registry
    yields names (possibly empty), the roster size, and ``None``; an unreadable
    one yields ``[]``, ``0`` and a reason — because "0 are silent" and "we could
    not read the roster" are different facts and no-silent-success forbids
    printing the first when the second is true.

    The roster total is returned so the surface can print a DENOMINATOR. "14
    have no row" is useful; "14 of 17" is what tells the reader the table they
    are looking at covers three.

    The roster is `.agents/agents.yaml`, which registers humans alongside
    agents (`human.yaml` was one of the status rows until the untrack), so the
    count is of registered IDENTITIES and the text names the file rather than
    calling them all agents.

    This exists because `.agents/status/` stopped being tracked
    (ruling 20261210T080017, otaman-meta #27). While it was tracked every agent
    always had a row — a seven-week-old one if nothing else — so the table was
    always complete by accident and the rollup was always a true census. With
    rows now absent until an agent calls set-status, a fleet of 17 can render as
    3 rows and `Blocked: 0`, which is a confident claim about 14 agents nobody
    looked at. The untrack revealed this; it did not cause it.
    """
    try:
        from otaman_core.validate_message import load_known_agents

        known = load_known_agents(root)
    except Exception as exc:  # noqa: BLE001 - an unreadable roster is a state, not a crash
        return [], 0, f".agents/agents.yaml unreadable ({type(exc).__name__})"
    if not known:
        return [], 0, ".agents/agents.yaml is empty or unreadable"
    reporting = {r.agent for r in records}
    return sorted(known - reporting), len(known), None


def cmd_set_status(args: list[str]) -> int:
    """agent-status-presence task 1.5 — write a status record for the current agent.

    Usage:
      otaman set-status <state> [--task "..."] [--change <slug>] [--outcome <slug>]
                                [--blocked-by <agent|human>] [--agent <name>]

    States: working | blocked | waiting | idle.

    Heartbeat: re-calling with the same state preserves `since`; only
    `updated_at` advances.
    """
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman set-status <state> [--task T] [--change C]")
        UI.muted("  States: working | waiting | idle.")
        return 0

    from otaman_cli import acting_guard

    rc = acting_guard.enforce("set-status")
    if rc is not None:
        return rc

    import argparse

    # add_help=False means argparse never registers `-h/--help`, so the token
    # falls through to be REJECTED as unknown — the usage you then see is the
    # rejection's, not help. That is legitimate ONLY because `wants_help` is
    # consulted in this verb's handler before the parser is reached; drop that
    # guard and `--help` exits non-zero again.
    #
    # bridge-agent found this as a grep-able STRUCTURAL screen for the class
    # (20261226T025218): the three `add_help=False` sites in this package were
    # exactly `send`, `set-status` and `status`, and two of the three were live
    # defects. A screen, not a verdict — `status` had the same construction and
    # passed. Behaviour is asserted by test_registry_verbs_answer_help.py, which
    # requires exit 0 plus help output from every registered verb.
    parser = argparse.ArgumentParser(prog="otaman set-status", add_help=False)
    parser.add_argument("state", nargs="?")
    parser.add_argument("--task", default=None)
    parser.add_argument("--change", default=None)
    parser.add_argument("--outcome", default=None)
    parser.add_argument("--blocked-by", dest="blocked_by", default=None)
    parser.add_argument("--agent", dest="explicit_agent", default=None)
    try:
        ns = parser.parse_args(args)
    except SystemExit:
        UI.muted(
            "Usage: otaman set-status <working|blocked|waiting|idle> "
            '[--task "..."] [--change SLUG] [--blocked-by NAME] [--outcome SLUG]'
        )
        return 2

    if not ns.state:
        UI.error("set-status requires a state argument")
        UI.muted("Usage: otaman set-status <working|blocked|waiting|idle> [...]")
        return 2

    from otaman_cli.status import (
        AgentStatus,
        State,
        get_backend,
        is_agent_presence_enabled,
    )

    try:
        new_state = State(ns.state.lower())
    except ValueError:
        UI.error(f"Invalid state {ns.state!r}; expected one of: working, blocked, waiting, idle")
        return 2

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    agent = resolve_agent_identity(root, explicit=ns.explicit_agent)
    if not agent:
        UI.error("Agent identity could not be resolved.")
        UI.muted(
            "  Sources tried: OTAMAN_AGENT env, .otaman agent: field (CWD walk), "
            ".agents/current-agent"
        )
        UI.muted("  Fix: pass --agent <name>, or set OTAMAN_AGENT, or run 'otaman init --update'")
        return 1

    if not is_agent_presence_enabled(root):
        UI.muted("Agent presence disabled (platform.agent_presence: false) — no-op")
        return 0

    backend = get_backend(root)
    existing = backend.read(agent)

    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    # Heartbeat: same state → preserve `since`; advance `updated_at` only.
    if existing is not None and existing.state == new_state:
        since = existing.since
    else:
        since = now_iso

    # Clearing fields when transitioning to idle (per spec: task/change null when idle)
    if new_state == State.IDLE:
        task = None
        change = None
        outcome = None
        blocked_by = None
    else:
        task = ns.task if ns.task is not None else (existing.task if existing else None)
        change = ns.change if ns.change is not None else (existing.change if existing else None)
        outcome = ns.outcome if ns.outcome is not None else (existing.outcome if existing else None)
        # blocked_by only meaningful for blocked state
        if new_state == State.BLOCKED:
            blocked_by = (
                ns.blocked_by
                if ns.blocked_by is not None
                else (existing.blocked_by if existing else "human")
            )
        else:
            blocked_by = None

    # status-heartbeat 1.3 — `working` may not be recorded with no task at all.
    #
    # REFUSAL, not a warning, and the measurement is why. The task said to
    # refuse unless callers would break, so I measured both ends:
    #
    #   * The check is on the RESULTING task, not on `--task` being passed. A
    #     bare `set-status working` INHERITS the recorded task (just above), and
    #     re-affirming work already on the record is legitimate — refusing that
    #     would break the honest caller and teach nothing. Only a record that
    #     would land genuinely bare is refused.
    #   * The two internal writers that set `working` deliberately with no task
    #     (`complete.py`, and the ack hook in `bus_messaging.py`) construct
    #     AgentStatus directly and never reach this verb, so they are unaffected
    #     by design. `complete.py`'s null task is marked "per spec" in its own
    #     comment and is reported to spec-agent rather than changed here.
    #
    # On the live fleet this would have caught spec-agent's current
    # `working`/`task: null` record — which is exactly the case the change
    # exists to stop, so nothing that "must not break" is refused.
    if new_state == State.WORKING and not (task or "").strip():
        UI.error("set-status working requires a task — refusing to record bare 'working'.")
        UI.muted('  Fix: otaman set-status working --task "<N.M what you are doing>"')
        UI.muted("  A working record with no task cannot be told from a dead session,")
        UI.muted("  which is what this refusal exists to prevent.")
        UI.muted("  (Omitting --task is fine when a task is already on the record — it")
        UI.muted("   is inherited. This refuses only a record that would land empty.)")
        return 2

    status = AgentStatus(
        agent=agent,
        state=new_state,
        task=task,
        change=change,
        outcome=outcome,
        blocked_by=blocked_by,
        since=since,
        updated_at=now_iso,
    )
    try:
        backend.write(status)
    except Exception as exc:
        UI.error(f"Failed to write status: {exc}")
        return 1

    UI.ok(f"Status: {agent} → {new_state.value}")
    if task:
        UI.muted(f"  task:       {task}")
    if change:
        UI.muted(f"  change:     {change}")
    if blocked_by:
        UI.muted(f"  blocked_by: {blocked_by}")
    UI.muted(f"  since:      {since}")
    return 0


def cmd_fleet_status(args: list[str]) -> int:
    """agent-status-presence task 1.9 — fleet status table.

    Usage:
      otaman status [--blocked] [--agent NAME] [--json]

    Reads all status files via the configured backend, sorts by priority
    (blocked → working → waiting → idle), prints a table with summary counts.
    """
    import argparse

    # add_help=False means argparse never registers `-h/--help`, so the token
    # falls through to be REJECTED as unknown — the usage you then see is the
    # rejection's, not help. That is legitimate ONLY because `wants_help` is
    # consulted in this verb's handler before the parser is reached; drop that
    # guard and `--help` exits non-zero again.
    #
    # bridge-agent found this as a grep-able STRUCTURAL screen for the class
    # (20261226T025218): the three `add_help=False` sites in this package were
    # exactly `send`, `set-status` and `status`, and two of the three were live
    # defects. A screen, not a verdict — `status` had the same construction and
    # passed. Behaviour is asserted by test_registry_verbs_answer_help.py, which
    # requires exit 0 plus help output from every registered verb.
    parser = argparse.ArgumentParser(prog="otaman status", add_help=False)
    parser.add_argument("--blocked", action="store_true")
    parser.add_argument("--agent", dest="agent_filter", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    try:
        ns, _unknown = parser.parse_known_args(args)
    except SystemExit:
        UI.muted("Usage: otaman status [--blocked] [--agent NAME] [--json]")
        return 2

    from otaman_cli.status import State, get_backend, is_agent_presence_enabled

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    if not is_agent_presence_enabled(root):
        if ns.as_json:
            print(json.dumps({"enabled": False, "agents": []}))
        else:
            print("Agent presence disabled (platform.agent_presence: false)")
        return 0

    backend = get_backend(root)
    try:
        records = backend.read_all()
    except NotImplementedError as exc:
        UI.error(str(exc))
        return 2

    if ns.agent_filter:
        records = [r for r in records if r.agent == ns.agent_filter]
    if ns.blocked:
        records = [r for r in records if r.state == State.BLOCKED]

    # Priority sort: blocked, working, waiting, idle
    order = {State.BLOCKED: 0, State.WORKING: 1, State.WAITING: 2, State.IDLE: 3}
    records.sort(key=lambda r: (order.get(r.state, 99), r.agent))

    silent_agents, roster_total, registry_problem = _registered_without_a_row(root, records)

    if ns.as_json:
        from otaman_cli.status.staleness import age_seconds, is_stale, render_state, ttl_seconds

        ttl = ttl_seconds(root)

        def _row(r):
            # `state` stays the RECORDED fact — consumers that key off the enum
            # keep working. The derived truth is added beside it, because a JSON
            # reader that only sees `state: working` for a dead session is the
            # same confidently-wrong surface, just machine-readable (1.2).
            row = r.to_dict()
            row["stale"] = is_stale(r, ttl=ttl)
            row["rendered_state"] = render_state(r, ttl=ttl)
            age = age_seconds(r)
            row["last_seen_seconds"] = None if age is None else int(age)
            return row

        print(
            json.dumps(
                {
                    "enabled": True,
                    "generated_at": __import__("datetime")
                    .datetime.now(__import__("datetime").timezone.utc)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                    "stale_ttl_seconds": ttl,
                    # Machine readers get the same honesty as the table: a
                    # consumer that sees only the rows present would compute the
                    # same false census the human table used to print.
                    "registered_without_status": silent_agents,
                    "registered_total": roster_total,
                    "registry_unavailable": registry_problem,
                    "agents": [_row(r) for r in records],
                },
                indent=2,
            )
        )
        return 0

    from datetime import datetime, timezone

    now_utc = datetime.now(timezone.utc)
    print()
    UI.header(f"Fleet status  ({now_utc.strftime('%Y-%m-%d %H:%M UTC')})")
    if not records:
        UI.muted("  No agents reporting status yet.")
        if registry_problem:
            UI.muted(f"  {registry_problem} — cannot say how many agents that is.")
        elif silent_agents:
            UI.muted(
                f"  All {len(silent_agents)} of {roster_total} in .agents/agents.yaml "
                "have no status row: state UNKNOWN, not idle."
            )
        return 0

    def _since_human(iso: str) -> str:
        try:
            t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return iso
        delta = now_utc - t
        secs = int(delta.total_seconds())
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m"
        if secs < 86400:
            return f"{secs // 3600}h"
        return f"{secs // 86400}d"

    # Render compact table. State comes from the SHARED staleness rule, not from
    # `r.state` — a record nobody has heard from must never print as working
    # (status-heartbeat 1.2).
    from otaman_cli.status.staleness import (
        human_wait_note,
        is_stale,
        last_seen,
        render_state,
        ttl_seconds,
    )

    ttl = ttl_seconds(root)
    print(f"  {'AGENT':<18} {'STATE':<9} {'SINCE':<8} TASK / CHANGE")
    counts = {s: 0 for s in State}
    stale_count = 0
    for r in records:
        stale = is_stale(r, ttl=ttl, now=now_utc)
        if stale:
            stale_count += 1
        else:
            counts[r.state] = counts.get(r.state, 0) + 1
        tail = ""
        if r.state != State.IDLE:
            parts: list[str] = []
            if r.task:
                parts.append(r.task)
            if r.change:
                parts.append(r.change)
            tail = "  ·  ".join(parts) if parts else "—"
        elif r.state == State.IDLE:
            tail = "—"
        if r.state == State.BLOCKED and r.blocked_by:
            tail = f"blocked by {r.blocked_by}  ·  {tail}".removesuffix("  ·  ")
        if note := human_wait_note(r):
            tail = f"{note}  ·  {tail}".removesuffix("  ·  —")
        if stale:
            # Name the claim AND the last-seen time: "stale" alone tells the
            # reader something is wrong without telling them what was lost.
            tail = f"was {r.state.value}, {last_seen(r, now=now_utc)}" + (
                f"  ·  {tail}" if tail and tail != "—" else ""
            )
        print(
            f"  {r.agent:<18} {render_state(r, ttl=ttl, now=now_utc):<9} "
            f"{_since_human(r.since):<8} {tail}"
        )

    print()
    rollup = (
        f"Blocked: {counts.get(State.BLOCKED, 0)}   "
        f"Waiting: {counts.get(State.WAITING, 0)}   "
        f"Working: {counts.get(State.WORKING, 0)}   "
        f"Idle: {counts.get(State.IDLE, 0)}"
    )
    # Stale records are counted as STALE, not as the work they claim — the
    # rollup is what made "4 working" believable when none of them were.
    if stale_count:
        rollup += f"   STALE: {stale_count}"
    # Same argument as STALE, one step further out: a zero computed over the
    # rows that happen to exist reads as a census of the fleet. An agent with no
    # row has not been measured, so it is counted as UNKNOWN and never folded
    # into Idle.
    if silent_agents:
        rollup += f"   UNKNOWN: {len(silent_agents)}"
    UI.muted(rollup)
    if registry_problem:
        UI.muted(f"  {registry_problem} — the counts above cover only the rows on disk.")
    elif silent_agents:
        UI.muted(
            f"  {len(silent_agents)} of {roster_total} in .agents/agents.yaml have no "
            "status row (UNKNOWN, not idle): " + ", ".join(silent_agents)
        )
        UI.muted("  A row appears when that agent next runs `otaman set-status`.")

    _render_runner_bind()
    return 0


def _render_runner_bind() -> None:
    """The local runner's bind posture (runner-bind-degrade-visibility 2/2).

    Placed in `otaman status` rather than behind a new `otaman runner status`, on
    runner-agent's ruling: this verb already exists and already answers "how is the
    fleet", a degraded runner IS fleet state, and adding a spelling cuts against
    program-creation-one-door 2.4, which requires the count to fall.

    Quiet on a healthy runner and silent where there is no runner at all — a CE
    install has none by design, and a line on every such machine is a line nobody
    reads. Loud in exactly two cases: degraded, and could-not-tell.
    """
    from otaman_cli.runner_bind import describe, probe_bind

    try:
        bind, not_checked = probe_bind()
    except Exception:  # noqa: BLE001 - a posture probe must never break `status`
        return

    if not_checked:
        # NOT CHECKED, never healthy. runner-agent's constraint, and the incident's
        # own shape: 7 of 9 orgs sat loopback-degraded while every signal anyone
        # looked at was true.
        UI.muted(f"  runner bind: NOT CHECKED — {not_checked}")
        return
    if bind is None:
        return  # no local runner to ask
    lines = describe(bind)
    if not lines:
        return
    UI.warn(lines[0])
    for extra in lines[1:]:
        UI.muted(extra)


def cmd_status(args: list[str]) -> int:
    """Show fleet status (default) or cross-repo dashboard (--repos).

    Default: agent-status-presence fleet view (task 1.9).  Pass --repos to
    get the legacy cross-repo dashboard.
    """
    # dfs 1.1 — help must win over the work. Found 2026-12-26: this verb RAN
    # instead of answering (`status --help` produced 20 lines of real output).
    # It was one of six hidden by this sweep's own skip roster: #366 pinned
    # twelve verbs as unexercisable and #376 brought six in, leaving these,
    # which I then measured directly rather than leaving named-and-unknown.
    # Read-only, so never a safety hole — the same class as `doctor --help`
    # running its 194-line scan.
    if wants_help(args):
        UI.info("Usage: otaman status [--repos] [--json]")
        UI.muted("  Fleet status by default; --repos for the cross-repo dashboard.")
        return 0

    if "--repos" in args:
        args = [a for a in args if a != "--repos"]
        return _cmd_status_repos(args)
    return cmd_fleet_status(args)


def _cmd_status_repos(args: list[str]) -> int:
    """Show cross-repo status dashboard. Also runs silent bus cleanup."""
    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    script_args = [str(root)]
    if args:
        script_args.append(args[0])  # repo filter

    result = run_script("status-report.py", *script_args, capture=True)
    if result.returncode != 0:
        UI.error(result.stderr or result.stdout)
        return result.returncode

    try:
        report = json.loads(result.stdout)
    except (json.JSONDecodeError, ImportError):
        print(result.stdout)
        return 0

    if "error" in report:
        UI.error(report["error"])
        return 1

    UI.header(f"Otaman Status: {report.get('project', '?')}")

    # Repos table
    repos = report.get("repos", [])
    headers = ["Repo", "Owner", "Branch", "State", "Messages"]
    rows = []

    for repo in repos:
        name = repo["name"]
        owner = repo.get("owner", "-")
        if not repo.get("exists"):
            rows.append([UI.repo(name), UI.agent(owner), f"{C.RED}NOT FOUND{C.RESET}", "", ""])
            continue
        if not repo.get("is_git"):
            rows.append([UI.repo(name), UI.agent(owner), UI.path("not a git repo"), "", ""])
            continue

        branch = repo.get("branch", "?")
        if len(branch) > 13:
            branch = branch[:12] + ".."

        clean = repo.get("clean", True)
        ahead = repo.get("ahead", 0)
        state_parts = []
        if clean:
            state_parts.append(UI.badge("clean", C.GREEN))
        else:
            state_parts.append(f"{C.YELLOW}{repo.get('modified_files', 0)} mod{C.RESET}")
        if ahead:
            state_parts.append(f"{ahead}^")
        behind = repo.get("behind", 0)
        if behind:
            state_parts.append(f"{behind}v")
        state = " ".join(state_parts)

        pending = repo.get("pending_messages", 0)
        msg_str = f"{C.YELLOW}{pending} pending{C.RESET}" if pending else UI.path("none")

        rows.append([UI.repo(name), UI.agent(owner), branch, state, msg_str])

    UI.table(headers, rows, col_widths=[20, 18, 15, 18, 12])

    # Messages summary
    msgs = report.get("messages", {})
    UI.kv(
        "Messages",
        f"{msgs.get('pending', 0)} pending | {msgs.get('read', 0)} read | "
        f"{msgs.get('resolved', 0)} resolved",
    )

    # Pending reviews
    reviews = report.get("pending_reviews", [])
    if reviews:
        UI.subheader("Pending reviews:")
        for r in reviews:
            UI.bullet(f"{r.get('reviewer', '?')}: {r.get('scope', '?')} [{r.get('status', '?')}]")

    # Proposals
    proposals = report.get("proposals", [])
    if proposals:
        UI.subheader("Active proposals:")
        for p in proposals:
            UI.bullet(
                f"{p.get('id', '?')}: {p.get('title', '?')} [{p.get('status', '?')}]", color=C.BLUE
            )

    # Silent bus cleanup
    cleanup_result = run_script("cleanup-bus.py", str(root), capture=True)
    if cleanup_result.returncode == 0:
        try:
            cr = json.loads(cleanup_result.stdout)
            migrated = cr.get("migrated", 0)
            archived = len(cr.get("archived", []))
            if migrated or archived:
                parts = []
                if migrated:
                    parts.append(f"{migrated} migrated")
                if archived:
                    parts.append(f"{archived} archived")
                UI.muted(f"Bus cleanup: {', '.join(parts)}")
        except (json.JSONDecodeError, ImportError):
            pass

    print()
    return 0


def _cmd_whoami_for_path(raw_path: str) -> int:
    """monorepo-path-ownership task 2.1 — `otaman whoami --for-path <path>`.

    Resolves the owning agent for *raw_path* against the current project's
    `platform.yaml owner-paths` configuration.  Prints a 3-line table per
    the spec example:

        repo:  <repo-name>
        path:  <relative-path>
        owner: <agent>  (<source>)

    where `<source>` is either `matched glob: "<pat>"`, `fallback — no glob
    matched`, or `no owner-paths configured`.  Exit 0 on success, 1 when
    the path isn't under any registered repo.
    """
    from pathlib import Path as _Path

    from otaman_cli.owner_paths import resolve_owner_for_path

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return 1

    target = _Path(raw_path)
    # Resolve relative to CWD (per spec).  Don't require the file to exist —
    # we're matching by glob, not by filesystem state.
    if not target.is_absolute():
        target = _Path.cwd() / target

    result = resolve_owner_for_path(target, project_root=root)
    if result is None:
        UI.error(f'path "{raw_path}" is not under any repo registered in platform.yaml')
        return 1

    UI.kv("  repo", result.repo_name)
    UI.kv("  path", result.relative_path)
    if result.matched_glob is not None:
        tail = f'(matched glob: "{result.matched_glob}")'
    else:
        tail = f"({result.fallback_reason})"
    UI.kv("  owner", f"{result.agent}  {tail}")
    return 0


#: Exit code for "this build can resolve enforcement identity, and there is
#: none". Distinct from 1 so a caller can tell it from a build that cannot be
#: asked at all — an older `otaman` ignores `--resolve-only` and exits 0 with a
#: banner, so it can never produce this code.
UNRESOLVED_BUT_CAPABLE = 3


def _cmd_whoami_resolve_only() -> int:
    """F013 — lightweight non-interactive wrapper around
    `otaman_core.identity.resolve_enforcement_identity()`.

    Exists so non-Python callers (the Bash PreToolUse hook,
    `otaman-plugin/scripts/_resolve.sh`) can shell out to this instead of
    reimplementing the enforcement-identity priority chain themselves —
    that exact kind of drift between independently-maintained resolvers
    already caused a real incident (MCP misattributing every `otaman_send`
    call to `plugin-agent`, 2026-06-08).

    Prints ONLY the resolved agent name on success (nothing else, so a
    shell can capture it directly via `$(...)`).

    EXIT CODES ARE A CONTRACT with the ownership hook:

      0  resolved — the agent name is on stdout
      3  CAPABLE, ASKED, GOT NOTHING — this build supports --resolve-only and
         the identity is genuinely unattributable

    Why 3 rather than 1: the hook has to tell "cannot ask" from "asked and got
    nothing", and could not. An old build does not error on an unknown flag —
    it falls through to the full `whoami` banner and exits 0 — while a current
    build with no identity exited 1. Plugin's resolver rejects the banner by
    shape and returns 1 either way, so both collapsed to the same signal and
    the hook had to allow, which is how an agent nobody can name writes
    anywhere (plugin's report, 20261001T124643).

    :data:`UNRESOLVED_BUT_CAPABLE` is a code no older build can emit — it exits
    0-with-a-banner — so a caller seeing 3 knows the chain ran and found
    nothing. Anything else means the environment could not answer, and the
    caller should treat that as an environment gap rather than an attribution
    failure. That distinction is the whole fix; the hook's policy on each is
    plugin's to set.
    """
    from otaman_core.identity import resolve_enforcement_identity

    result = resolve_enforcement_identity()
    if not result.agent:
        return UNRESOLVED_BUT_CAPABLE
    print(result.agent)
    return 0


def cmd_whoami(args: list[str]) -> int:
    """Print current agent identity + project + routing + bus state.

    Usage:
      otaman whoami [--json]
      otaman whoami --for-path <path>    # monorepo-path-ownership 2.1
      otaman whoami --resolve-only       # F013: enforcement identity only

    Useful for confirming which agent / project / routing identity is
    loaded in this tab, especially when terminal tab titles get
    overwritten by claude or tmux.
    """
    # dfs 1.1 — help must win over the work. Found 2026-12-26: this verb RAN
    # instead of answering (`whoami --help` produced 12 lines of real output).
    # It was one of six hidden by this sweep's own skip roster: #366 pinned
    # twelve verbs as unexercisable and #376 brought six in, leaving these,
    # which I then measured directly rather than leaving named-and-unknown.
    # Read-only, so never a safety hole — the same class as `doctor --help`
    # running its 194-line scan.
    if wants_help(args):
        UI.info("Usage: otaman whoami")
        UI.muted("  Prints agent identity, project, routing and bus state.")
        return 0

    import yaml

    # monorepo-path-ownership task 2.1 — `--for-path <path>` subcommand
    if "--for-path" in args:
        idx = args.index("--for-path")
        if idx + 1 >= len(args):
            UI.error("--for-path requires a path argument")
            UI.muted("Usage: otaman whoami --for-path <path>")
            return 1
        return _cmd_whoami_for_path(args[idx + 1])

    # F013 — `--resolve-only` dispatches before the heavier display logic
    # below (routing/tmux/bus-state lookups); it's meant to be cheap enough
    # for a hook to shell out to on every relevant tool call.
    if "--resolve-only" in args:
        return _cmd_whoami_resolve_only()

    json_mode = "--json" in args

    root = find_project_root()
    agent = resolve_agent_identity(root) if root else None

    # Routing: read via the same env-var chain the hooks use.
    try:
        from otaman_core._resolve import active_routing_env

        routing = active_routing_env()
    except ImportError:
        routing = (
            os.environ.get("OTAMAN_ACTIVE_ROUTING")
            or os.environ.get("OTAMAN_ACTIVE_ACCOUNT")
            or os.environ.get("MAESTRO_ACTIVE_ACCOUNT")
        )

    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or "<default ~/.claude>"
    tmux_env = os.environ.get("TMUX", "")
    # TMUX env is "/path/to/socket,pid,session-id"; session name needs `tmux display`,
    # but the env var alone is enough to flag "yes, inside tmux".
    in_tmux = bool(tmux_env)
    tmux_session = None
    if in_tmux:
        try:
            import subprocess

            res = subprocess.run(
                ["tmux", "display-message", "-p", "#S"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if res.returncode == 0:
                tmux_session = res.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            pass

    project_name = None
    if root and (root / "platform.yaml").is_file():
        try:
            cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
            project_name = cfg.get("project")
        except (yaml.YAMLError, OSError):
            pass

    # Bus state: pending/read/resolved counts for this agent.
    counts = {"pending": 0, "read": 0, "resolved": 0}
    if root and agent:
        active_dir, acks_dir = _resolve_bus_paths(root)
        if active_dir.is_dir():
            import re

            for f in sorted(active_dir.glob("*.md")):
                try:
                    content = f.read_text(encoding="utf-8")
                    m = re.match(r"^---\n(.+?)\n---", content, re.DOTALL)
                    if not m:
                        continue
                    fm = yaml.safe_load(m.group(1))
                    if not isinstance(fm, dict):
                        continue
                    to = fm.get("to", "")
                    if to != agent and to != "all":
                        continue
                    status = _get_agent_ack_status(f.stem, agent, acks_dir)
                    counts[status] = counts.get(status, 0) + 1
                except (OSError, yaml.YAMLError):
                    continue

    if json_mode:
        print(
            json.dumps(
                {
                    "agent": agent,
                    "project": project_name,
                    "project_root": str(root) if root else None,
                    "cwd": str(Path.cwd()),
                    "routing": routing,
                    "config_dir": config_dir,
                    "in_tmux": in_tmux,
                    "tmux_session": tmux_session,
                    "bus_counts": counts,
                },
                indent=2,
            )
        )
        return 0

    # Pretty output
    UI.header(f"Otaman: {agent or '<unknown agent>'}")
    if project_name:
        UI.kv("  Project", project_name)
    if root:
        UI.kv("  Project root", str(root))
    else:
        UI.muted("  (not inside a otaman project)")
    UI.kv("  Cwd", str(Path.cwd()))
    UI.kv("  Routing", routing or "<not set>")
    UI.kv("  Config dir", config_dir)
    if in_tmux:
        UI.kv("  Tmux", tmux_session or "<unknown session>")
    if root and agent:
        UI.kv(
            "  Bus",
            f"{counts['pending']} pending | {counts['read']} read | {counts['resolved']} resolved",
        )
    return 0


register(
    CommandSpec(
        name="status",
        handler=cmd_status,
        help="Fleet status (per-agent presence; --repos for legacy view)",
    )
)
register(
    CommandSpec(
        name="set-status",
        handler=cmd_set_status,
        help="Update this agent's status (working|blocked|waiting|idle)",
    )
)
register(
    CommandSpec(
        name="whoami",
        handler=cmd_whoami,
        help="Show agent identity + project + routing + bus state",
    )
)
register(
    CommandSpec(
        name="iam", handler=cmd_whoami, help="Show agent identity + project + routing + bus state"
    )
)
