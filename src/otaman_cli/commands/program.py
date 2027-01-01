"""`otaman program <action>` — program lifecycle transitions (program-lifecycle-states 2.3).

Runtime enforcement of the org-level lifecycle registry (core step 1, D1):
state is READ only via ``otaman_core.lifecycle.read_program_state`` and WRITTEN
only via ``record_transition``. This command owns the authority tiers (D3) and
the ``lifecycle-change`` audit broadcast (D4); the per-service teardown +
folder mechanics of ``archive`` are a separate leg (this file lands the
status + limit/suspend/resume tiers; archive/unarchive orchestration follows).

Authority tiers (D3):
- ``limit`` / ``resume``: a roster ``approver`` human, plain CLI.
- ``suspend``: approver + interactive confirmation (it closes live sessions).
- ``archive`` / ``unarchive``: HUMAN-DECISION + HITL (separate change).
- Agents SHALL NOT perform transitions — an agent files an outcome-proposal.
"""

from __future__ import annotations

import os
from pathlib import Path

from otaman_cli.commands import CommandSpec, refuse_unknown_flags, register, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message
from otaman_cli.ui import UI

_TRANSITIONS = ("limit", "suspend", "resume", "archive", "unarchive")
#: `add` sits with the lifecycle actions deliberately (pcod 2.2): creating a
#: program is the first lifecycle event, and leaving it off this list is what made
#: it undiscoverable without already knowing `otaman init` exists.
_ACTIONS = ("add", "list", "show", "status", "enforce", *_TRANSITIONS)
# action → the target lifecycle state it records.
_TARGET_STATE = {
    "limit": "limited",
    "suspend": "suspended",
    "resume": "active",
    "unarchive": "active",
    "archive": "archived",
}


def _bail(msg: str, code: int = 1) -> int:
    UI.error(msg)
    return code


def _resolve_context():
    """(org_root, current_program) from the CE layout, or None with an error."""
    from otaman_cli.bus_target import derive_local_context

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return None
    ctx = derive_local_context(root)
    if ctx is None:
        UI.error(
            "Program lifecycle requires the declared org layout "
            "(orgs/<org>/programs/<program>/...) — could not derive org/program here."
        )
        return None
    return ctx


def _acting_human(program_root: Path) -> tuple[str | None, str | None]:
    """(resolved_approver_name, refusal) — one is always None.

    Resolves OTAMAN_HUMAN against the program roster and requires the approver
    role (the same shared grant as HITL/console). An agent session (no
    OTAMAN_HUMAN) is refused categorically; a resolved non-approver gets the
    actionable named refusal.
    """
    from otaman_cli.approver_eligibility import refusal_message, resolve_eligibility

    if not os.environ.get("OTAMAN_HUMAN", "").strip():
        # Route the "is an agent acting?" check through the ONE resolver
        # (identity-divergence D1) instead of trusting raw OTAMAN_AGENT — a
        # leaked/stale env is cross-checked against the cwd-resolved owner.
        from otaman_cli.identity import resolve_agent_identity

        actor = resolve_agent_identity(program_root)
        if actor and actor != "human":
            return None, (
                "agents cannot perform lifecycle transitions — file an "
                "outcome-proposal or ask your human to run this."
            )
        return None, (
            "no verified human identity (OTAMAN_HUMAN unset) — lifecycle "
            "transitions require a roster approver."
        )
    elig = resolve_eligibility(program_root / "platform.yaml")
    if not elig.resolved:
        return None, (
            f"{os.environ.get('OTAMAN_HUMAN', '').strip()!r} does not match any "
            "roster entry — lifecycle transitions require a roster approver."
        )
    if elig.refused:
        return None, refusal_message(elig)
    return (elig.entry_name or os.environ.get("OTAMAN_HUMAN", "").strip()), None


def _enforce_lifecycle(program: str) -> None:
    """Ask the runner to apply state-driven enforcement for *program* (runner
    program-lifecycle-states 2.1: POST /lifecycle/enforce). Called after a
    transition — the runner re-reads the registry and closes sessions /
    deregisters per the new state; idempotent. Best-effort per the runner
    contract:
    - no runner endpoint  → CE-without-runner (launcher gate + doctor cover it,
      D5 advisory) — silent.
    - runner unreachable/errored → WARN + hint to re-run or restart the runner.
    - 200 → print sessions closed + whether it deregistered.
    """
    import json
    import urllib.error
    import urllib.request

    try:
        from otaman_cli.session_spawn import (
            DEFAULT_RUNNER_ENDPOINT,
            _validate_spawn_target,
            load_runner_endpoint,
        )

        ep = load_runner_endpoint(DEFAULT_RUNNER_ENDPOINT)
    except Exception:  # noqa: BLE001 - endpoint machinery unavailable → treat as no runner
        ep = None
    if not ep:
        return  # CE-without-runner: expected, not an error
    host, port, token, scheme = ep
    if _validate_spawn_target(
        host, scheme
    ):  # F032: no bearer over plaintext to a non-loopback host
        return

    req = urllib.request.Request(
        f"{scheme}://{host}:{port}/lifecycle/enforce",
        data=json.dumps({"program": program}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, ValueError, OSError) as exc:
        UI.warn(
            f"runner enforcement not applied ({exc}). "
            f"Re-run `otaman program enforce {program}`, or restart the runner."
        )
        return
    closed = payload.get("sessions_closed") or []
    if closed:
        UI.muted(f"  runner: closed {len(closed)} session(s): {', '.join(map(str, closed))}")
    if payload.get("deregistered"):
        UI.muted("  runner: deregistered the program")
    if not closed and not payload.get("deregistered"):
        UI.muted("  runner: no session action for this state")


def _cmd_list(as_json: bool) -> int:
    """`otaman program list [--json]` — every program on this machine, with state (1.2).

    Enumeration is core's read primitive; this renders it. Each row says whether a
    program can actually be READ there, because core's enumeration tests the path
    SHAPE: on this machine `orgs/<org>/programs/` also holds two stray directories
    from a botched copy, and listing them as programs without comment would send a
    human (or the picker) at a directory holding `LICENSE` and nothing else.
    """
    from otaman_cli import program_context

    try:
        rows = program_context.rows()
    except RuntimeError as exc:
        return _bail(str(exc), 2)

    if as_json:
        import json

        print(
            json.dumps(
                {
                    "workspace": str(program_context.workspace_root()),
                    "programs": [
                        {
                            "name": r.name,
                            "org": r.org,
                            "path": str(r.path),
                            "state": r.state,
                            "readable": r.readable,
                        }
                        for r in rows
                    ],
                },
                indent=2,
            )
        )
        return 0

    UI.header("Programs")
    if not rows:
        # init-advice-only-at-zero: this IS the zero case, so the advice belongs here.
        UI.muted(f"No programs under {program_context.workspace_root()}/orgs/")
        UI.action("`otaman init` creates one.")
        return 0
    for row in rows:
        mark = "  [archived]" if row.state == "archived" else ""
        UI.bullet(f"{row.name}  ({row.org}){mark}")
        UI.kv("  state", row.state)
        UI.kv("  path", str(row.path))
        if row.note:
            UI.warn(f"  {row.note}")
    unreadable = [r for r in rows if not r.readable]
    if unreadable:
        UI.muted(
            f"{len(unreadable)} of {len(rows)} candidate(s) hold no program metadata — "
            "they match the directory layout and nothing else."
        )
    return 0


def _cmd_show(name: str | None, as_json: bool) -> int:
    """`otaman program show [<name>] [--json]` — the program in context, resolved (1.2).

    No name resolves by core's precedence (cwd walk, then the picker on a TTY), so
    `otaman program show` inside any program's tree answers for that program. A name
    that does not exist is refused naming the ones that do — an explicit miss is an
    error, never a fall-through to "some other program".
    """
    from otaman_cli import program_context

    try:
        program = program_context.resolve(explicit=name)
    except RuntimeError as exc:
        return _bail(str(exc), 2)
    except Exception as exc:  # noqa: BLE001 - core's ProgramContextError
        if as_json:
            import json

            payload = {"error": str(exc)}
            if found := getattr(exc, "programs", None):
                payload["programs"] = [
                    {"name": p.name, "org": p.org, "path": str(p.path)} for p in found
                ]
            print(json.dumps(payload, indent=2))
            return 2
        parts = program_context.refusal(exc)
        UI.error(parts.error)
        if parts.candidates:
            UI.muted("Available programs:")
            for candidate in parts.candidates:
                UI.muted(f"  - {candidate}")
        if parts.advice:
            UI.action(parts.advice)
        return 2

    if as_json:
        import json

        print(
            json.dumps(
                {
                    "name": program.name,
                    "org": program.org,
                    "path": str(program.path),
                    "state": program.state,
                    "archived": program.archived,
                },
                indent=2,
            )
        )
        return 0

    UI.header(f"Program: {program.name}")
    UI.kv("org", program.org)
    UI.kv("state", program.state + ("  [archived]" if program.archived else ""))
    UI.kv("path", str(program.path))
    return 0


def _cmd_status(org_root: Path, program: str, *, as_json: bool) -> int:
    from otaman_core.lifecycle import lifecycle_registry_path, load_lifecycle

    registry = load_lifecycle(lifecycle_registry_path(org_root))
    entry = registry.get(program)
    state = getattr(entry, "state", None) or "active"
    if as_json:
        import json

        payload = {"program": program, "state": state}
        if entry is not None:
            for f in ("since", "by", "reason"):
                v = getattr(entry, f, None)
                if v:
                    payload[f] = v
        print(json.dumps(payload))
        return 0
    UI.header(f"Program: {program}")
    UI.kv("State", state)
    if entry is not None:
        for label, f in (("Since", "since"), ("By", "by"), ("Reason", "reason")):
            v = getattr(entry, f, None)
            if v:
                UI.kv(label, str(v))
    return 0


def _broadcast_transition(
    program_root: Path, program: str, from_state: str, to_state: str, by: str, reason: str
) -> None:
    """Write the D4 `lifecycle-change` audit broadcast to the bus (best-effort).

    Written directly (sender ``human``, actor in the body) like the other
    human-initiated broadcasts (emergency-halt, spec-change-approved) — a human
    runs the transition, so there's no agent sender for `otaman send` to
    resolve. The transition is already recorded; a failed broadcast never
    undoes it (the registry + git are the durable audit trails).
    """
    from datetime import datetime, timezone

    from otaman_cli.bus_paths import _resolve_bus_paths

    try:
        active_dir, _acks = _resolve_bus_paths(program_root)
        now = datetime.now(timezone.utc)
        ts, iso = now.strftime("%Y%m%dT%H%M%S"), now.isoformat()
        msg = (
            f"---\nfrom: human\nto: all\ntype: lifecycle-change\npriority: normal\n"
            f"timestamp: {iso}\nstatus: pending\n---\n\n"
            f"## Subject: lifecycle-change: {program} {from_state}→{to_state}\n\n"
            f"Program `{program}` lifecycle: {from_state} → {to_state}\n\n"
            f"- actor: {by}\n- reason: {reason or '(none)'}\n"
        )
        from otaman_cli.bus_stem_gate import bus_stem
        from otaman_cli.bus_write import write_message_exclusive

        write_message_exclusive(
            active_dir
            / bus_stem().build_filename(
                timestamp=ts,
                sender="human",
                recipient="all",
                slug=f"lifecycle-change-{program}-{to_state}",
            ),
            msg,
        )
    except Exception:  # noqa: BLE001 - transition already recorded; broadcast is best-effort
        UI.warn("lifecycle-change broadcast could not be written (transition already recorded).")


# deploy-agent's folder-move mechanism (contract 20260828T104334) — the last
# leg of archive / the first leg of unarchive. Absent until deploy 3.1 ships.
_ARCHIVE_SCRIPT = "program-archive.sh"


def _folder_mechanism() -> str | None:
    import shutil

    return shutil.which(_ARCHIVE_SCRIPT)


def _archive_plan_lines(action: str, org: str, program: str) -> list[str]:
    """The ordered teardown (archive) / restore (unarchive) plan for --dry-run.

    Consumer deregister legs (runner/fswatch/router) are their in-flight 2.x;
    marked pending until those callable seams land. The folder step is deploy's
    (invoked via program-archive.sh) — described from its known target when the
    script isn't installed yet.
    """
    from datetime import datetime, timezone

    date = datetime.now(timezone.utc).strftime("%Y%m%d")
    bridge = f"otaman-bridge@{program}"
    move = (
        f"move ~/orgs/{org}/programs/{program} → ~/orgs/{org}/archive/{program}-{date}/"
        " ; write ARCHIVED.yaml"
    )
    if action == "archive":
        return [
            f"1. stop + disable bridge unit `{bridge}`",
            "2. deregister: runner via /lifecycle/enforce; fswatch/router [pending 2.4/2.5]",
            f"3. (deploy) {move}",
            "4. record registry → archived + broadcast lifecycle-change",
        ]
    return [
        f"1. (deploy) restore ~/orgs/{org}/archive/{program}-<date>/ → programs/{program}/",
        "2. re-register: runner via reconcile; fswatch/router [pending 2.4/2.5]",
        f"3. re-enable bridge unit `{bridge}`",
        "4. record registry → active + broadcast lifecycle-change",
    ]


def _run_folder_mechanism(script: str, action: str, org: str, program: str, by: str) -> int:
    """Invoke deploy's program-archive.sh; return its exit code (0 = ok)."""
    import subprocess

    r = subprocess.run(
        [script, action, "--org", org, "--program", program, "--by", by],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        detail = {3: "source not found", 4: "target already exists", 5: "move failed"}.get(
            r.returncode, f"exit {r.returncode}"
        )
        UI.error(f"folder step failed ({detail}): {(r.stderr or r.stdout or '').strip()[:200]}")
    return r.returncode


def _do_archive(ctx, action: str, program: str, *, reason: str, dry_run: bool) -> int:
    """`archive` / `unarchive` — HUMAN-DECISION tier + teardown orchestration (D3).

    The folder move itself is deploy's ``program-archive.sh`` (invoked as the
    last leg of archive / first leg of unarchive); cli owns authority, the
    registry transition, the broadcast, and the service teardown ordering.
    """
    from otaman_core.lifecycle import (
        lifecycle_registry_path,
        read_program_state,
        record_transition,
    )

    org, org_root, program_root = ctx.org, ctx.org_root, ctx.program_root
    from_state = read_program_state(org_root, program)
    target = _TARGET_STATE[action]

    if action == "archive" and from_state == "archived":
        UI.info(f"{program} is already archived — nothing to do.")
        return 0
    if action == "unarchive" and from_state != "archived":
        return _bail(f"{program} is {from_state}, not archived — nothing to unarchive.")

    # Authority (D3): a roster approver human (agents refused categorically).
    by, refusal = _acting_human(program_root)
    if refusal is not None:
        return _bail(f"Refused — {refusal}")

    # --dry-run always works, mutates nothing, needs no confirmation.
    if dry_run:
        UI.header(f"[dry-run] {action} {program} — teardown plan")
        for line in _archive_plan_lines(action, org, program):
            UI.muted("  " + line)
        script = _folder_mechanism()
        if script is not None:
            import subprocess

            r = subprocess.run(
                [script, action, "--org", org, "--program", program, "--dry-run"],
                capture_output=True,
                text=True,
            )
            if r.returncode == 0 and r.stdout.strip():
                UI.muted("  deploy: " + r.stdout.strip().splitlines()[0])
        else:
            UI.muted(f"  (folder step: {_ARCHIVE_SCRIPT} not installed yet — deploy 3.1)")
        return 0

    # HUMAN-DECISION tier (D3): HITL confirmation, no --yes escape.
    from otaman_cli.safety import confirm_human_decision

    if not confirm_human_decision(
        f"About to {action.upper()} program `{program}` ({from_state} → {target}). "
        "This tears down its per-program services"
        + (
            " and moves its folder to the org archive."
            if action == "archive"
            else " and restores it."
        )
    ):
        return _bail(f"Refusing to {action} without human confirmation.")

    # The folder move is deploy's mechanism; gate real-run on its presence.
    script = _folder_mechanism()
    if script is None:
        return _bail(
            f"folder mechanism not wired yet ({_ARCHIVE_SCRIPT} absent — deploy 3.1 pending). "
            f"Use `otaman program {action} --dry-run` to preview the plan.",
            code=2,
        )

    registry = lifecycle_registry_path(org_root)
    if action == "archive":
        record_transition(registry, program, "archived", by=by, reason=reason or None)
        _broadcast_transition(program_root, program, from_state, "archived", by, reason)
        _teardown_services(program)  # bridge stop/disable
        _enforce_lifecycle(program)  # runner: close sessions + deregister (state-driven, 2.1)
        rc = _run_folder_mechanism(script, "archive", org, program, by)
        if rc != 0:
            UI.warn("Registry is `archived` and services torn down, but the folder move failed.")
            return 1
        UI.ok(f"{program}: {from_state} → archived (by {by})")
        return 0
    # unarchive: folder restore FIRST, then re-register/re-enable, then record.
    rc = _run_folder_mechanism(script, "unarchive", org, program, by)
    if rc != 0:
        return 1
    _restore_services(program)  # bridge re-enable (+ fswatch/router re-register pending)
    record_transition(registry, program, "active", by=by, reason=reason or None)
    _broadcast_transition(program_root, program, from_state, "active", by, reason)
    _enforce_lifecycle(
        program
    )  # runner re-reads state (active → no session action; reconcile re-registers)
    UI.ok(f"{program}: archived → active (by {by})")
    return 0


def _teardown_services(program: str) -> None:
    """Stop + disable the program's bridge unit (best-effort; deregister legs
    are the consumers' in-flight 2.x — noted pending, not driven yet)."""
    _bridge_unit(program, enable=False)
    UI.muted("  fswatch/router deregister: pending 2.4/2.5 (runner via /lifecycle/enforce)")


def _restore_services(program: str) -> None:
    UI.muted("  fswatch/router re-register: pending 2.4/2.5 (runner via reconcile)")
    _bridge_unit(program, enable=True)


def _bridge_unit(program: str, *, enable: bool) -> None:
    import shutil
    import subprocess

    if shutil.which("systemctl") is None:
        return
    unit = f"otaman-bridge@{program}"
    cmds = (
        (["--user", "enable", "--now", unit],)
        if enable
        else (
            ["--user", "stop", unit],
            ["--user", "disable", unit],
        )
    )
    for c in cmds:
        try:
            subprocess.run(["systemctl", *c], capture_output=True, text=True, timeout=15)
        except Exception:  # noqa: BLE001 - best-effort; unit may not exist in this env
            pass


def _do_transition(action: str, program: str, *, reason: str, dry_run: bool) -> int:
    from otaman_core.lifecycle import (
        lifecycle_registry_path,
        read_program_state,
        record_transition,
    )

    ctx = _resolve_context()
    if ctx is None:
        return 1
    org_root, current_program = ctx.org_root, ctx.program
    program = program or current_program

    if action in ("archive", "unarchive"):
        return _do_archive(ctx, action, program, reason=reason, dry_run=dry_run)

    target = _TARGET_STATE[action]
    from_state = read_program_state(org_root, program)

    if from_state == target:
        UI.info(f"{program} is already {target} — nothing to do.")
        return 0
    if from_state == "archived":
        return _bail(f"{program} is archived — run `otaman program unarchive` first.")

    # Authority (D3): approver for limit/resume; approver + confirm for suspend.
    by, refusal = _acting_human(ctx.program_root)
    if refusal is not None:
        return _bail(f"Refused — {refusal}")

    # A dry-run previews the plan without mutating — and without the
    # interactive confirmation the real suspend requires below.
    if dry_run:
        UI.info(f"[dry-run] would record {program}: {from_state} → {target} (by {by})")
        UI.muted("           and broadcast a lifecycle-change; no state written.")
        return 0

    if action == "suspend":
        from otaman_cli.safety import require_interactive_tty

        if not require_interactive_tty(
            f"About to SUSPEND `{program}` ({from_state} → suspended) — closes its live sessions."
        ):
            return _bail("Refusing to suspend without an interactive terminal.")

    record_transition(
        lifecycle_registry_path(org_root), program, target, by=by, reason=reason or None
    )
    UI.ok(f"{program}: {from_state} → {target} (by {by})")
    _broadcast_transition(ctx.program_root, program, from_state, target, by, reason)
    _enforce_lifecycle(
        program
    )  # runner applies the new state (suspend → close sessions; else no-op)
    return 0


def _print_action_usage(action: str) -> None:
    """Usage for one action, reachable on every argument shape and writing nothing."""
    UI.muted(f"Usage: otaman program {action} [<program>] [--reason R] [--dry-run] [--json]")
    UI.muted("       --dry-run    print the plan; change nothing")
    UI.muted("       --reason R   recorded with the transition")
    if action in _TRANSITIONS:
        UI.muted("")
        # destructive-flag-safety 2.2, D2's fallback arm — and the reason it is a
        # fallback rather than an omission. `confirm_human_decision` has NO `--yes`
        # escape, so this action cannot act unattended at all: there is no
        # destructive default for an affirmative flag to protect, and adding
        # `--apply` would only put a flag in front of a gate a human must already
        # pass. D2 asks the fallback to say what it does, which is this:
        UI.muted("REQUIRES HUMAN CONFIRMATION — there is no --yes and no scripted")
        UI.muted("bypass. A non-interactive run refuses. Use --dry-run for the plan.")


def _cmd_program_add(rest: list[str]) -> int:
    """`otaman program add` — the SAME door as `otaman init` (pcod 2.1, design D3).

    A delegation, not an implementation. `cmd_init` already does the smart routing
    for every starting state — empty dir, sibling repos, an existing platform.yaml —
    and a second creation path is precisely what this change exists to remove: the
    program-creation-one-door incident was a platform.yaml written at an org root by
    one of the several spellings that could create a program.

    So this forwards its arguments verbatim and adds nothing. If it ever needs a
    behaviour `otaman init` does not have, that behaviour belongs in init.
    """
    from otaman_cli.commands.init import cmd_init

    return cmd_init(list(rest))


def cmd_program(args: list[str]) -> int:
    """`otaman program <action> [program] [--reason R] [--dry-run] [--json]`.

    Actions: status | limit | suspend | resume | archive | unarchive.
    """
    if not args or args[0] in ("-h", "--help"):
        UI.muted("Usage: otaman program <action> [program] [--reason R] [--dry-run] [--json]")
        UI.muted("       otaman program list [--json]            — every program, with state")
        UI.muted("       otaman program show [<name>] [--json]   — the program in context")
        UI.muted("       otaman program add [<config>]           — create one (same as")
        UI.muted("                                                 `otaman init`)")
        UI.muted(f"Actions: {', '.join(_ACTIONS)}")
        return 0 if args else 1
    action = args[0]
    if action not in _ACTIONS:
        return _bail(f"Unknown action {action!r}. Actions: {', '.join(_ACTIONS)}")

    rest = args[1:]

    # pcod 2.1 — dispatched BEFORE the lifecycle flag loop, which parses
    # --reason/--dry-run/--json and would swallow init's own flags.
    if action == "add":
        if wants_help(rest):
            UI.muted("Usage: otaman program add [<config>] [--yes] [--dry-run]")
            UI.muted("       Creates a program. Identical to `otaman init` — the same")
            UI.muted("       code path, the same flags; see `otaman init --help`.")
            return 0
        return _cmd_program_add(rest)

    if wants_help(rest):
        # destructive-flag-safety 1.4 — action-level help was NOT reachable:
        # `otaman program archive --help` hit the flag loop's `else` arm and printed
        # "Unexpected argument: --help", exit 1 (verified 2026-12-23). `otaman
        # program --help` worked, which is how it went unnoticed — the verb HAS help,
        # just not for the action you are about to run.
        _print_action_usage(action)
        return 0

    if refuse_unknown_flags(
        f"program {action}", rest, flags=("--dry-run", "--json"), values=("--reason",)
    ):
        return 2

    program: str | None = None
    reason = ""
    dry_run = False
    as_json = False
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--reason" and i + 1 < len(rest):
            reason = rest[i + 1]
            i += 2
        elif a == "--dry-run":
            dry_run = True
            i += 1
        elif a == "--json":
            as_json = True
            i += 1
        elif not a.startswith("-") and program is None:
            program = a
            i += 1
        else:
            return _bail(f"Unexpected argument: {a}")

    if action == "list":
        return _cmd_list(as_json)
    if action == "show":
        return _cmd_show(program, as_json)
    if action == "status":
        ctx = _resolve_context()
        if ctx is None:
            return 1
        return _cmd_status(ctx.org_root, program or ctx.program, as_json=as_json)
    if action == "enforce":
        # Re-apply the current registry state via the runner (idempotent
        # reconcile; changes no lifecycle state, so no authority gate). Also the
        # hint we print when enforcement couldn't be applied at transition time.
        ctx = _resolve_context()
        if ctx is None:
            return 1
        target = program or ctx.program
        UI.header(f"Enforce lifecycle: {target}")
        _enforce_lifecycle(target)
        return 0
    return _do_transition(action, program, reason=reason, dry_run=dry_run)


register(
    CommandSpec(
        name="program",
        handler=cmd_program,
        help=("Programs: list | show | status | limit | suspend | resume | archive | unarchive"),
    )
)

__all__ = ["cmd_program"]

register(
    CommandSpec(
        name="programs",
        handler=lambda args: cmd_program(["list", *args]),
        help="Every program on this machine (same as `program list`)",
    )
)
