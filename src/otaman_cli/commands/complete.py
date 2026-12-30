"""`otaman complete` — migrated from main.py.

--tasks/--all were complete-exclusive, so their flag-loop branches and
variables are removed entirely from main() (F021/F022), same as
check/blocked. cmd_complete now parses its own args.

_read_platform_specs_path stays in main.py -- it's shared with
_write_spec_owner (cmd_assign's helper, not yet migrated). _write_spec_owner
itself also stays for the same reason; only _read_spec_owner (complete's
side of that read/write pair) moves here.
"""

from __future__ import annotations

from pathlib import Path

from otaman_core.identity import resolve_enforcement_identity

from otaman_cli.bus_paths import _resolve_bus_paths
from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.platform_config import (
    DEFAULT_SPECS_OWNER,
    _read_platform_specs_path,
    specs_owner,
)
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI


def _read_spec_owner(root: Path, change_name: str) -> str | None:
    """Return spec_owner from <change>/.openspec.yaml, or None if absent/unresolvable."""
    try:
        import yaml as _yaml

        specs_rel = _read_platform_specs_path(root)
        if not specs_rel:
            return None
        openspec_yaml = (
            root / specs_rel / "openspec" / "changes" / change_name / ".openspec.yaml"
        ).resolve()
        if not openspec_yaml.is_file():
            return None
        with open(openspec_yaml, encoding="utf-8") as f:
            data = _yaml.safe_load(f) or {}
        owner = data.get("spec_owner", "")
        return str(owner).strip() or None
    except Exception:
        return None


def _find_task_assignment_sender(active_dir: Path, change_name: str, root: Path) -> str:
    """Locate the agent who sent the task-assignment for *change_name*.

    Scans bus active/ for messages with type: task-assignment whose
    body or change: frontmatter field matches *change_name*.
    Returns the from: agent name, or human if not found (D2 fallback).
    """
    try:
        import yaml as _yaml
    except ImportError:
        return "human"

    try:
        candidates = sorted(active_dir.glob("*.md"), reverse=True)
    except OSError:
        return "human"

    for f in candidates:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        import re as _re

        fm_match = _re.match(r"^---\n(.+?)\n---", text, _re.DOTALL)
        if not fm_match:
            continue
        try:
            fm = _yaml.safe_load(fm_match.group(1))
        except Exception:
            continue
        if not isinstance(fm, dict):
            continue
        if fm.get("type") != "task-assignment":
            continue
        # Match by explicit change: field or by change_name in subject/body
        fm_change = fm.get("change", "")
        if fm_change and fm_change == change_name:
            return str(fm.get("reply-to") or fm.get("from") or "human").strip()
        # Fallback: check if change_name appears in the message subject
        subject_match = _re.search(r"## Subject:.*" + _re.escape(change_name), text)
        if subject_match:
            return str(fm.get("reply-to") or fm.get("from") or "human").strip()

    return "human"


#: Substituted with the final stem at write time. A literal sentinel and a plain
#: `str.replace`, deliberately not `str.format`: the rendered body carries change
#: names and task text that may contain braces, and `.format` on arbitrary content
#: raises on the first stray one.
_STEM_PLACEHOLDER = "__OTAMAN_FINAL_STEM__"


def _is_spec_agent(agent: str, owner: str = DEFAULT_SPECS_OWNER) -> bool:
    """fix-otaman-complete-task-drift task 1.1 — true only when the current
    agent is *owner*, the agent that owns the specs repo in platform.yaml.

    Takes an already-resolved identity string (issue #93: this used to
    re-read `.agents/current-agent` directly via a second, divergent
    resolver that ignored `OTAMAN_AGENT` / `.otaman` `agent:` fields — so a
    session that correctly resolved to `spec-agent` via
    `resolve_agent_identity()` could still see `is_spec_agent() == False`
    and silently skip the tasks.md tick).

    F013: `cmd_complete` now passes `resolve_enforcement_identity()`'s
    result here specifically, not the general convenience resolver — this
    gate decides whether a privileged file write (otaman-specs' tasks.md)
    happens, so it must not trust `OTAMAN_AGENT` / `.agents/current-agent`,
    both self-asserted signals any agent's own tool calls can set.
    """
    return agent == owner


def _changes_root(root: Path) -> Path | None:
    """`<specs>/openspec/changes`, or None when the specs repo is not resolvable."""
    specs_rel = _read_platform_specs_path(root)
    if not specs_rel:
        return None
    specs_dir = (root / specs_rel).resolve()
    if not specs_dir.is_dir():
        return None  # specs repo not checked out here — cannot check, not "invalid"
    changes = specs_dir / "openspec" / "changes"
    return changes if changes.is_dir() else None


def check_change_exists(root: Path, change_name: str) -> tuple[bool, str]:
    """``(accepted, note)`` — does *change_name* name a real change?

    `otaman complete` used to accept ANY string and report "spec-agent will tick
    tasks.md on next session start" for a tasks.md that does not exist. The
    completion then routes to spec-agent, who finds nothing to tick, while the
    caller has already been told the work is filed — a verb reporting success
    for work it did not do, which is what no-silent-success forbids.

    A typo is the common case and the expensive one: `otaman complete
    sesion-runtime-freshness --all` exits 0 today and the real change is never
    ticked. So a near-miss is named rather than just refused.

    Refuses ONLY when the changes directory is readable and the name is absent
    from both `changes/` and `archive/`. An unresolvable specs repo means the
    check could not run, which warns and proceeds — losing a quality gate on
    an unreadable sibling is acceptable and stated; refusing would make
    `complete` unusable wherever the specs repo is not checked out.
    """
    changes = _changes_root(root)
    if changes is None:
        return True, (
            "could not verify the change name — no readable specs repo here, "
            "so a typo would not be caught"
        )

    if (changes / change_name).is_dir():
        return True, ""
    archive = changes / "archive" / change_name
    if archive.is_dir():
        return True, f"{change_name!r} is already archived — filing completion against it anyway"

    known = sorted(d.name for d in changes.iterdir() if d.is_dir() and d.name != "archive")
    import difflib

    near = difflib.get_close_matches(change_name, known, n=3, cutoff=0.6)
    note = f"no change named {change_name!r} in {changes}"
    if near:
        note += "\n  Did you mean: " + ", ".join(near) + "?"
    elif known:
        note += "\n  Active changes: " + ", ".join(known[:8])
    return False, note


def _scope_all_to_owned(
    root: Path, change_name: str, agent: str
) -> tuple[str | None, list[str], dict[str, list[str]], str | None]:
    """Resolve what ``--all`` should file for *agent*: SCOPE AND SAY.

    Ruled conformance to no-silent-success by spec-agent 20261210T220542. The
    clause: a verb must not report success for work it did not do, and ``--all``
    on a multi-owner tasks.md filed completion for every owner's tasks — by the
    agent who did none of them. Measured consequence: one `*` on
    task-dispatch-routing-precedence suppressed all nineteen tasks including nine
    gate arms nobody had run.

    spec-agent ruled AGAINST refusing such a call, and the reasoning is why this
    scopes instead: refusing punishes the common case (``--all`` on a change that
    IS all yours) and pushes callers to hand-type ``--tasks "1.1, 1.2, ..."``,
    where a typo files the WRONG task silently — worse than what it prevents.

    Returns ``(spec, owned, remainder, refusal)``:

    * ``spec`` — the explicit ``--tasks`` string to file, or None when refusing.
      Explicit ids, never the word "all": core parses a spec starting with "all"
      as :data:`~otaman_core.task_complete.COMPLETED_ALL`, the global wildcard
      that is the defect underneath this one.
    * ``owned`` — the task ids being filed.
    * ``remainder`` — ``owner -> ids`` left unfiled, so the caller can NAME them.
      Saying this is what makes the narrowing honest rather than silent.
    * ``refusal`` — why nothing can be filed, when that is the case.

    Parsing is not re-implemented: task ids come from core's
    :func:`~otaman_core.task_complete.task_id_of` and the annotations from
    :func:`otaman_cli.notify_change._parse_at_annotations`'s regex, with
    repo->owner from the same ``_owner_map`` the notifier uses.
    """
    from otaman_core.task_complete import task_id_of

    from otaman_cli.notify_change import _ANN_RE, _owner_map, _resolve_specs_path

    specs = _resolve_specs_path(root)
    if specs is None:
        return None, [], {}, "specs repo not resolved from platform.yaml specs.path"
    tasks_md = specs / "openspec" / "changes" / change_name / "tasks.md"
    try:
        text = tasks_md.read_text(encoding="utf-8")
    except OSError as exc:
        # Cannot scope → must not fall back to a wildcard, which would file for
        # owners whose lines were never read. Refuse and name the alternative.
        return None, [], {}, f"cannot read {tasks_md}: {exc}"

    repo_to_owner, _reason = _owner_map(root / "platform.yaml")

    owned: list[str] = []
    remainder: dict[str, list[str]] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("- ["):
            continue
        tid = task_id_of(stripped[5:].strip())
        if tid is None:
            continue
        repos = [m.group(0).lower().lstrip("@") for m in _ANN_RE.finditer(stripped)]
        if not repos:
            # Unannotated: nobody else owns it, so "all" is unambiguous for it.
            owned.append(tid)
            continue
        owners = {repo_to_owner.get(r, r) for r in repos}
        if agent in owners:
            owned.append(tid)
        else:
            for r in repos:
                remainder.setdefault(repo_to_owner.get(r, r), []).append(tid)

    if not owned:
        total = len(owned) + sum(len(v) for v in remainder.values())
        return (
            None,
            [],
            remainder,
            f"none of the {total} task(s) on {change_name} are yours ({agent}) — "
            "filing would report success for work you did not do",
        )
    return ", ".join(owned), owned, remainder, None


def _report_scope(owned: list[str], remainder: dict[str, list[str]]) -> None:
    """State what was filed AND what was left. The saying half of scope-and-say."""
    total = len(owned) + sum(len(v) for v in remainder.values())
    UI.muted(f"  filed {len(owned)} of {total} task(s): {', '.join(owned)}")
    for owner in sorted(remainder):
        ids = remainder[owner]
        UI.muted(
            f"  not filed: {len(ids)} task(s) owned by {owner} "
            f"({', '.join(ids)}) — not yours to complete"
        )


def cmd_complete(args: list[str]) -> int:
    """Report task completion: send bus notification + (spec-agent only) tick tasks.md.

    fix-otaman-complete-task-drift Part A (tasks 1.1–1.5): when called by any
    agent OTHER than spec-agent, the tasks.md write is skipped because the
    calling agent has no permission to commit to otaman-specs.  The bus
    message is sent unconditionally; spec-agent's session-start sweep applies
    the ticks asynchronously (Part B).
    """
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info('Usage: otaman complete <change> [--tasks "1.1, 1.2" | --all]')
        UI.muted("  Files a task-complete; the durable tick is deferred to the specs owner.")
        return 0

    # dfs 4.12 — the swallow class reaching the RELEASE GATE's own input.
    #
    # The loop below ends in `positional.append`, so a flag-shaped typo became
    # `positional[0]`, which is the CHANGE NAME. Measured on installed v0.5.26:
    # `otaman complete --zzz-not-a-flag --tasks 1.1` exited 0 and FILED
    # `...-test-agent-to-spec-agent---zzz-not-a-flag-task-complete.md`.
    #
    # Why this verb is the worst member of the class: `cut_eligibility` reads real
    # `task-complete` FILINGS as ground truth — deliberately, because the gate
    # trusts filings over ticks. So a verb that will file against a change which
    # cannot exist puts an unchecked write into the release gate's own input.
    #
    # WHY THIS IS NEEDED ALONGSIDE `check_change_exists`, which already refuses an
    # unknown change name: that check is SEMANTIC and it ABSTAINS. When the specs
    # repo is not readable it returns accepted=True with a warning and proceeds,
    # deliberately — refusing there would make `complete` unusable wherever the
    # specs sibling is not checked out. So on exactly the machine spec-agent
    # measured (installed v0.5.26, no readable specs checkout) the semantic guard
    # waves the token through and the filing happens.
    #
    # A leading `--` is never a valid change name whether or not the specs repo is
    # readable, so this refusal is SYNTACTIC and closes the gap the semantic check
    # cannot cover. The two are not redundant: one knows which changes exist, the
    # other knows what a change name can look like.
    if unknown := unknown_flags(args, {"--tasks", "--all"}):
        UI.error(f"Unknown flag(s) for `otaman complete`: {', '.join(unknown)}")
        UI.muted('  Usage: otaman complete <change> [--tasks "1.1, 1.2" | --all]')
        UI.muted("  Flags: --tasks <list>, --all.")
        UI.muted("  A flag-shaped token would be read as the CHANGE NAME and FILED")
        UI.muted("  as a task-complete the release gate reads as ground truth —")
        UI.muted("  so this refuses rather than writing against a change that")
        UI.muted("  cannot exist. Nothing was filed.")
        return 2

    from otaman_cli import acting_guard

    rc = acting_guard.enforce("complete")
    if rc is not None:
        return rc

    tasks_spec = ""
    mark_all = False
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--tasks" and i + 1 < len(args):
            tasks_spec = args[i + 1]
            i += 2
        elif args[i] == "--all":
            mark_all = True
            i += 1
        else:
            positional.append(args[i])
            i += 1
    args = positional

    if not args:
        UI.error("Change name required")
        UI.muted('Usage: otaman complete <change-name> --tasks "2.1,3.1-3.5"')
        UI.muted("       otaman complete <change-name> --all")
        return 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    change_name = args[0]

    if not tasks_spec and not mark_all:
        UI.error("Specify --tasks or --all")
        UI.muted("Examples:")
        UI.muted(f'  otaman complete {change_name} --tasks "2.1, 2.3"')
        UI.muted(f'  otaman complete {change_name} --tasks "3.1-3.5"')
        UI.muted(f"  otaman complete {change_name} --all")
        return 1

    # no-silent-success: a completion filed against a change that does not
    # exist reports success for work nothing will ever tick.
    change_ok, change_note = check_change_exists(root, change_name)
    if not change_ok:
        UI.error("Refusing to file this completion:")
        for line in change_note.splitlines():
            UI.muted(f"  {line}" if line.startswith("  ") else f"  - {line}")
        return 2

    UI.header("Task Completion")
    if change_note:
        UI.warn(f"  {change_note}")

    # Get agent identity: CWD→repo→owner → .agents/current-agent → "unknown-agent"
    agent = resolve_agent_identity(root) or "unknown-agent"

    # fix-otaman-complete-task-drift task 1.2 — guard the tasks.md write
    # behind an identity check.  Only spec-agent commits to otaman-specs,
    # so only spec-agent's working-tree edit will reach `main`.  For every
    # other agent, the local working-tree edit gets silently reverted on
    # the next `git pull --ff-only` — this silent drift had ~130 tasks
    # stuck on the wrong state before the fix landed (see PR #96 backfill).
    #
    # F013: this is a privileged-write gate, so it resolves identity via
    # otaman_core.identity.resolve_enforcement_identity() rather than the
    # general `agent` above — the latter is display/bus-message-from
    # convenience and trusts self-asserted signals (OTAMAN_AGENT env,
    # .agents/current-agent) that this gate must not. The two can disagree
    # (e.g. OTAMAN_AGENT claims spec-agent with no .otaman marker to back
    # it up) — reported below using the enforcement value, not `agent`,
    # so the skip message doesn't contradict itself.
    enforcement_agent = resolve_enforcement_identity().agent
    is_spec = _is_spec_agent(enforcement_agent or "", specs_owner(root))

    # SCOPE AND SAY (ruled 20261210T220542). `--all` becomes the caller's OWNED
    # task ids, stated alongside what was left — so the filing covers what the
    # operator meant and no wildcard is written. The wildcard is tested globally
    # by the dispatch consult, so one `*` answers for every owner's tasks and
    # nothing filed later clears it.
    scope_note: tuple[list[str], dict[str, list[str]]] | None = None
    if mark_all:
        scoped, owned, remainder, refusal = _scope_all_to_owned(root, change_name, agent)
        if refusal is not None:
            UI.error("Refusing to file this completion:")
            UI.muted(f"  - {refusal}")
            UI.muted(f'  Use: otaman complete {change_name} --tasks "<your ids>"')
            return 2
        tasks_spec = scoped or ""
        mark_all = False  # downstream now files EXPLICIT ids, never the wildcard
        scope_note = (owned, remainder)
    if is_spec:
        # Step 1: Update tasks.md via actualize-tasks.py (spec-agent only)
        script_args = ["--change", change_name, "--agent", agent, "--project-root", str(root)]
        if mark_all:
            script_args.append("--all")
        elif tasks_spec:
            script_args.extend(["--tasks", tasks_spec])

        result = run_script("actualize-tasks.py", *script_args, capture=True)

        if result.returncode == 2:
            UI.error(result.stderr or result.stdout)
            return result.returncode

        try:
            import json as _json

            report = _json.loads(result.stdout)
        except Exception:
            print(result.stdout)
            report = {}

        updated = report.get("updated", 0)
        already = report.get("already_done", 0)
        not_found = report.get("not_found", [])
        tasks_file = report.get("tasks_file", "")

        if updated > 0:
            UI.ok(f"Updated: {updated} task(s) marked complete in tasks.md")
        if already > 0:
            UI.muted(f"Already done: {already} task(s)")
        if not_found:
            UI.warn(f"Not found: {', '.join(not_found)}")
        if tasks_file:
            UI.muted(f"File: {tasks_file}")
    else:
        # Non-spec-agent: skip the tasks.md write entirely.  The bus
        # message below is the canonical signal; spec-agent's sweep
        # (Part B of this change) applies the tick on next session start.
        UI.muted(
            f"(skipping tasks.md write — enforcement identity is "
            f"{enforcement_agent!r}, not {specs_owner(root)})"
        )

    # Step 2: Create task-complete bus message
    # D1: locate originating task-assignment to route reply to assigner only
    # D2: fall back to 'human' if no task-assignment found (not 'all')
    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")

    active_dir, _ = _resolve_bus_paths(root)
    active_dir.mkdir(parents=True, exist_ok=True)
    (active_dir / "acks").mkdir(exist_ok=True)

    # fix-otaman-complete-task-drift `_send_task_complete_bus_message` contract:
    # the design.md design specifies `to: spec-agent` for non-spec-agent
    # callers (spec-agent is the agent that applies tasks.md ticks via the
    # session-start sweep, so they're the canonical recipient).  The
    # original `_find_task_assignment_sender` path routed to whoever sent
    # the task-assignment, which produced a self-addressed message when
    # the calling agent had ALSO authored a task-assignment for the same
    # change (e.g. plugin-agent's report 2026-06-26).  For non-spec-agent
    # callers, override to spec-agent.  spec-agent's own runs keep the
    # legacy recipient logic since their work IS the canonical tick.
    if is_spec:
        recipient = _find_task_assignment_sender(active_dir, change_name, root)
    else:
        recipient = specs_owner(root)

    from otaman_cli.bus_stem_gate import bus_stem

    _stem = bus_stem()
    # The id is the STEM of the file this lands in, resolved at write time.
    #
    # It used to be f"{now_ts}-complete-{slug}", which is neither the filename nor
    # unique: `now_ts` is second-resolution, so filing two task sets for the SAME
    # change in one second produced two messages asserting the same identity. The
    # FILES do not collide — `write_message_exclusive` creates with `open(..., "x")`
    # and falls back to `<stem>-2`, measured 2026-12-25 — and core's reader groups
    # by the `change:` frontmatter and newest-per-task, never by id, so nothing was
    # lost. But two distinct audited records sharing an id is wrong on its own, and
    # every other writer in this repo sets `id` to the stem.
    # Change name in the stem: without it, completing two changes in the same
    # second (a scripted sweep, an agent finishing a batch) puts both on the
    # identical path. See the notify-change loss of 2026-09-21.
    filename = _stem.build_filename(
        timestamp=now_ts,
        sender=agent,
        recipient=recipient,
        slug=f"{change_name}-task-complete",
    )

    # Never the word "all": core parses a spec starting with "all" as the global
    # COMPLETED_ALL wildcard, which is the defect underneath --all.
    task_label = f"tasks {tasks_spec}"

    # Note: `updated` is only set when the caller is spec-agent (i.e. the
    # actualize-tasks.py path ran).  For non-spec-agents the bus body
    # records the requested task ids; spec-agent's sweep applies the tick
    # asynchronously, so the non-owner line states DEFERRAL rather than a
    # schedule — a past-tense report would be false, and so is a promised time.
    if is_spec:
        updated_line = f"**Updated**: {updated} task(s) in tasks.md"
    else:
        updated_line = (
            "**Pending tick**: the durable tasks.md tick is DEFERRED to the specs owner "
            "and is not applied yet (task-complete-reconciler 2.3 — no schedule is promised)"
        )

    content = f"""---
id: __OTAMAN_FINAL_STEM__
from: {agent}
to: {recipient}
priority: normal
type: task-complete
change: {change_name}
timestamp: {now_iso}
status: pending
---

## Subject: Tasks complete: {change_name}

**Agent**: {agent}
**Change**: {change_name}
**Completed**: {task_label}
{updated_line}
**Timestamp**: {now_iso}
"""

    from otaman_cli.bus_write import BusMessageValidationError, write_message_exclusive

    try:
        # Create-exclusive: never overwrite a message that is already there.
        filepath = write_message_exclusive(
            active_dir / filename,
            lambda stem: content.replace(_STEM_PLACEHOLDER, stem),
            validate=True,
        )
    except BusMessageValidationError as exc:
        UI.error("Refusing to write task-complete — message failed self-validation:")
        for e in exc.errors:
            UI.muted(f"  - {e}")
        return 1

    print()
    UI.ok(f"Bus notification: {filepath.relative_to(root)}")
    UI.muted(f"Type: task-complete | To: {recipient} | Change: {change_name}")

    # task-complete-reconciler 2.3 — the deferral is stated, the TIMING is not.
    #
    # This used to print "spec-agent will tick tasks.md on next session start",
    # which asserts when the tick lands. Nothing keeps that promise: the tick
    # has no automated consumer, so it applies only when the owner's agent
    # happens to sweep by hand. On the pmeets tenant that gap ran ~2 weeks with
    # completes unapplied, the lens under-counting 5/11 against a real 11/11,
    # and nothing anywhere warning — the caller had been told it was handled.
    #
    # So: name the owner the durable write is deferred TO, say tasks.md is
    # unchanged, and promise no schedule. Deliberately names no mechanism
    # either: `otaman spec sweep` (task 1.2) is not built yet, and pointing at
    # a command that does not exist would replace one unfounded promise with
    # another.
    spec_owner = _read_spec_owner(root, change_name)
    if not is_spec:
        owner_label = spec_owner or recipient or "the specs owner"
        UI.ok("Bus task-complete sent.")
        if scope_note is not None:
            _report_scope(*scope_note)
        UI.muted(f"    Durable tick DEFERRED to {owner_label}; tasks.md is unchanged.")
        UI.muted("    This filing is the record — it is applied when the owner reconciles.")

    # Step 2b: Fanout to spec_owner if set and different from primary recipient
    # (`spec_owner` was resolved above, for the deferral notice.)
    if spec_owner and spec_owner != recipient:
        fanout_filename = _stem.build_filename(
            timestamp=now_ts,
            sender=agent,
            recipient=spec_owner,
            slug=f"{change_name}-task-complete",
        )
        fanout_content = content.replace(f"\nto: {recipient}\n", f"\nto: {spec_owner}\n", 1)
        try:
            fanout_path = write_message_exclusive(
                active_dir / fanout_filename,
                lambda stem: fanout_content.replace(_STEM_PLACEHOLDER, stem),
                validate=True,
            )
        except BusMessageValidationError as exc:
            UI.error("Refusing to write task-complete fan-out — failed self-validation:")
            for e in exc.errors:
                UI.muted(f"  - {e}")
            return 1
        UI.ok(f"Bus notification: {fanout_path.relative_to(root)}")
        UI.muted(f"Type: task-complete | To: {spec_owner} (spec_owner) | Change: {change_name}")

    # Step 3: clear this change's DEPENDENCY waits (blocked-entry-lifecycle 1.3)
    _clear_dependency_waits(root, agent, change_name)

    # agent-status-presence task 1.7 — write idle if all this agent's tasks
    # for the change are complete; otherwise write working (task=null).
    _status_hook_after_complete(root, agent, change_name)

    return 0


def _clear_dependency_waits(root: Path, agent: str, change_name: str) -> int:
    """Terminate this agent's DEPENDENCY waits on *change_name* (1.3).

    Three defects fixed here at once, all of which kept deploy-agent's 16-entry
    file immortal:

    1. **Matched by stable ref, not change-name-in-title.** The old pattern
       searched for the change name INSIDE the entry title, but `otaman propose`
       titles entries by proposal title — which rarely contains the change slug —
       so the clearer could essentially never fire.
    2. **Runs for `--tasks` too, not only `--all`.** Completing the tasks someone
       was waiting on unblocks them whether or not you finished every task in the
       change.
    3. **Approval waits are NEVER cleared by task completion** (the ruling): an
       entry waiting on a human decision is terminated by that decision, not by
       somebody shipping code. Clearing those here would re-create the original
       bug in reverse — a genuinely-blocked item silently disappearing.

    Entries are TOMBSTONED, not deleted, matching the format plugin writes, so
    the record of what was blocked and why it cleared survives.
    """
    from datetime import datetime, timezone

    from otaman_cli.blocked_gate import blocked_entries

    mod = blocked_entries()
    if mod is None:
        return  # no parser → no sweep; `complete` itself still reports
    KIND_DEPENDENCY = mod.KIND_DEPENDENCY
    find_by_ref, tombstone = mod.find_by_ref, mod.tombstone

    blocked_file = root / ".agents" / "blocked" / f"{agent}.md"
    if not blocked_file.is_file():
        return 0
    try:
        text = blocked_file.read_text(encoding="utf-8")
    except OSError:
        return 0

    matches = find_by_ref(text, change_name, kinds=(KIND_DEPENDENCY,))
    if not matches:
        return 0

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    updated = tombstone(text, matches, reason=f"completed {change_name}", today=today)
    try:
        blocked_file.write_text(updated, encoding="utf-8")
    except OSError as exc:
        UI.warn(f"could not update {blocked_file}: {exc}")
        return 0

    for entry in matches:
        UI.ok(f"Unblocked: {entry.title}")
    return len(matches)


def _status_hook_after_complete(root: Path, agent: str, change_name: str) -> None:
    """agent-status-presence task 1.7 — refresh agent status after `complete`.

    Inspect the change's tasks.md for unchecked items assigned to this agent.
    - any unchecked → write `working` with task=null, change=<this change>
    - none unchecked → write `idle`

    Best-effort: silently no-op on any failure (file missing, parse error, etc.).
    """
    try:
        from otaman_cli.status import (
            AgentStatus,
            State,
            get_backend,
            is_agent_presence_enabled,
        )
    except Exception:
        return
    if not is_agent_presence_enabled(root):
        return

    tasks_md = _find_tasks_md_for_change(root, change_name)
    if not tasks_md or not tasks_md.is_file():
        return

    try:
        text = tasks_md.read_text(encoding="utf-8")
    except OSError:
        return

    # An "unchecked task for this agent" looks like one of:
    #   - [ ] 1.2 @otaman-cli ...
    #   - [ ] 1.2 ... (under a "## @otaman-cli" header)
    # Be conservative: count anything `- [ ]` whose line OR enclosing section
    # mentions this agent's @-handle.
    handle = f"@otaman-{agent.replace('-agent', '')}" if agent.endswith("-agent") else f"@{agent}"
    current_section_handle: str | None = None
    has_unchecked = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        # Section header: `## @otaman-cli` or `## @<handle>`
        if line.startswith("## ") and "@" in line:
            current_section_handle = line.split("@", 1)[1].split()[0]
            current_section_handle = "@" + current_section_handle.rstrip()
        if line.startswith("- [ ]"):
            mine = (
                handle in line
                or (current_section_handle and current_section_handle.lower() == handle.lower())
                or f"@{agent}" in line
            )
            if mine:
                has_unchecked = True
                break

    backend = get_backend(root)
    existing = backend.read(agent)
    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    if has_unchecked:
        # working with task=null (per spec); preserve since if already working
        since = existing.since if (existing and existing.state == State.WORKING) else now_iso
        new_status = AgentStatus(
            agent=agent,
            state=State.WORKING,
            task=None,
            change=change_name,
            since=since,
            updated_at=now_iso,
        )
    else:
        # idle clears everything
        since = existing.since if (existing and existing.state == State.IDLE) else now_iso
        new_status = AgentStatus(
            agent=agent,
            state=State.IDLE,
            task=None,
            change=None,
            outcome=None,
            blocked_by=None,
            since=since,
            updated_at=now_iso,
        )

    try:
        backend.write(new_status)
    except Exception:
        pass


def _find_tasks_md_for_change(root: Path, change_name: str) -> Path | None:
    """Locate `openspec/changes/<change>/tasks.md` in the specs repo.

    Resolution order:
      1. ../<root>-specs/openspec/changes/<change>/tasks.md
      2. Any directory `repos[].path` with name ending `-specs`
      3. Sibling sister directory `<project>-specs` of the meta repo
      4. Direct path: ../otaman-specs/openspec/changes/<change>/tasks.md
    """
    import yaml as _yaml

    candidates: list[Path] = []
    pyaml = root / "platform.yaml"
    if pyaml.is_file():
        try:
            doc = _yaml.safe_load(pyaml.read_text(encoding="utf-8")) or {}
        except Exception:
            doc = {}
        repos = doc.get("repos") if isinstance(doc, dict) else None
        if isinstance(repos, list):
            for r in repos:
                if not isinstance(r, dict):
                    continue
                p = r.get("path")
                name = r.get("name") or ""
                if not p:
                    continue
                if "specs" in str(name):
                    abs_p = (root / str(p)).resolve()
                    candidates.append(abs_p / "openspec" / "changes" / change_name / "tasks.md")
    # Fallback: well-known sibling `otaman-specs`
    candidates.append(
        (root.parent / "otaman-specs" / "openspec" / "changes" / change_name / "tasks.md").resolve()
    )
    # Project-specs sibling
    candidates.append(
        (
            root.parent / f"{root.name}-specs" / "openspec" / "changes" / change_name / "tasks.md"
        ).resolve()
    )
    for c in candidates:
        if c.is_file():
            return c
    return None


register(
    CommandSpec(
        name="complete",
        handler=cmd_complete,
        help="Report task completion, update tasks.md",
    )
)
