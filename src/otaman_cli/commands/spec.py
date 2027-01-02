"""`otaman spec status` — the truthful spec-lifecycle surface (SLE 2.1 / D3).

Per change: stage (from ``.openspec.yaml`` — repo is truth, D1), catchable state,
days-in-state, owner, next actor, and a severity bucket (WARN day 1 / ERROR day 3
for the stalled states). Archive-aware, and sharing ONE derivation with the
console lifecycle view (:mod:`otaman_cli.lifecycle`). Also renders the effective
spec policy and the month's ratification count (a rising count is a process-health
alarm — D4). Values-free; no runner, no CI, no git-host dependency.
"""

from __future__ import annotations

import sys
from pathlib import Path

from otaman_cli import bus_message_kind as _bus_kind
from otaman_cli import critic_sessions, outcome_link_gate
from otaman_cli.commands import (
    CommandSpec,
    refuse_unknown_flags,
    register,
    unknown_flags,
    wants_help,
)
from otaman_cli.identity import find_project_root, not_in_project_message
from otaman_cli.ui import UI, C

_ACTIONS = ("status", "gate", "approve", "reconcile", "sweep", "envelope")
_GATES = ("dispatch", "archive", "merge")

#: Valid keys for a per-action ``spec_policy.enforcement`` map (spec-gate-hardening
#: 1.1). ``author`` has no CLI gate today but is a valid, doctor-accepted key.
ENFORCEMENT_ACTIONS = ("author", "merge", "dispatch", "archive")


def _raw_enforcement(root: Path):
    """The raw ``spec_policy.enforcement`` value from platform.yaml — a scalar
    string, a per-action map, or None. Unparsed, so 1.1 can resolve per action and
    doctor can validate the map's keys."""
    import yaml

    try:
        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    sp = cfg.get("spec_policy") if isinstance(cfg, dict) else None
    return sp.get("enforcement") if isinstance(sp, dict) else None


def resolve_action_enforcement(root: Path, action: str) -> str:
    """The effective enforcement mode for *action* (spec-gate-hardening 1.1).

    ``spec_policy.enforcement`` is either a single mode for every action or a map
    keyed ``author|merge|dispatch|archive``. A map with no entry for *action*, or
    any unrecognized value, falls back to ``DEFAULT_ENFORCEMENT`` (doctor flags a
    malformed map separately)."""
    from otaman_core.spec_lifecycle import DEFAULT_ENFORCEMENT, ENFORCEMENT_MODES

    raw = _raw_enforcement(root)
    if isinstance(raw, dict):
        mode = raw.get(action)
        return mode if mode in ENFORCEMENT_MODES else DEFAULT_ENFORCEMENT
    return raw if raw in ENFORCEMENT_MODES else DEFAULT_ENFORCEMENT


#: action -> (flags, flags taking a value). Anything else flag-shaped is refused.
_WRITE_FLAGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "approve": ((), ("--reason",)),
    "sweep": (("--apply",), ("--change",)),
}


def cmd_spec(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help"):
        UI.error("Usage: otaman spec <status|gate|approve|reconcile> [options]")
        UI.muted("  status [--json] [--cut-eligibility]   — the lifecycle surface (D3)")
        UI.muted("         [--remarks]                    — every remark of the critics")
        UI.muted("  gate <change> [--at dispatch|archive|merge] [--no-delta] [--json]")
        UI.muted(
            '  approve <change> [--reason "..."]     — mint spec-approved (human, approver hat)'
        )
        UI.muted("  reconcile [--json]                    — contradictory ratified records")
        UI.muted("  sweep [--apply] [--change <name>]     — apply filed task-complete ticks")
        UI.muted("  envelope [--json]                     — measure runtime-honored per class")
        return 0 if args and args[0] in ("-h", "--help") else 1
    action, *rest = args
    if action not in _ACTIONS:
        UI.error(f"Unknown spec action: {action}")
        UI.muted("Actions: " + " | ".join(_ACTIONS))
        return 2

    # dfs 1.4 at the ACTION level. The verb answered `--help` (line 59); the
    # ACTIONS did not, so `otaman spec sweep --help` entered the sweep — reported
    # by core-agent (20261225T174012) after it ran for ~2 minutes while they were
    # reading help precisely to avoid running it.
    #
    # The composition is what makes this more than slow: `--apply` is read from
    # `rest` at `_cmd_sweep:144`, so `otaman spec sweep --apply --help` would
    # have IGNORED the help and written ticks into otaman-specs. That is the
    # `otaman cleanup --help` incident exactly, which archived 12 real messages.
    #
    # Checked here, once, for every action — rather than in each `_cmd_*`, which
    # is how six of them would have been fixed and the seventh forgotten.
    if wants_help(rest):
        return cmd_spec(["--help"])

    if action in _WRITE_FLAGS:
        flags, values = _WRITE_FLAGS[action]
        if refuse_unknown_flags(f"spec {action}", rest, flags=flags, values=values):
            return 2
    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return 1
    if action == "gate":
        return _cmd_gate(root, rest)
    if action == "approve":
        return _cmd_approve(root, rest)
    if action == "reconcile":
        return _cmd_reconcile(root, rest)
    if action == "sweep":
        return _cmd_sweep(root, rest)
    if action == "envelope":
        return _cmd_envelope(root, rest)
    return _cmd_status(root, rest)


def _cmd_envelope(root: Path, rest: list[str]) -> int:
    """`otaman spec envelope [--json]` — measure runtime-honored per class (dae 2.2, D6).

    D6 is "measurement, not assumption": every class in core's registry starts
    `limited`, the fail-safe unmeasured value, and only earns `yes` by being
    measured against the live runtime. An envelope promising autonomy the
    runtime refuses is worse than no envelope — the agent proceeds believing it
    is authorized, hits a prompt nobody is watching, and freezes.
    """
    from otaman_cli import envelope as envelope_mod

    results = envelope_mod.measure(root)
    if "--json" in rest:
        import json

        print(json.dumps({"scope": envelope_mod.MEASUREMENT_SCOPE, "classes": results}, indent=2))
        return 0

    print()
    UI.header("Delivery-authorization classes — runtime-honored")
    if not results:
        UI.warn("  NOT MEASURED — otaman-core does not carry the class registry.")
        return 1
    for name in sorted(results):
        row = results[name]
        badge = (
            UI.badge("YES", C.GREEN) if row["verdict"] == "yes" else UI.badge("LIMITED", C.YELLOW)
        )
        print(f"  {badge}  {name}")
        UI.muted(f"        {row['evidence']}")
    print()
    for line in envelope_mod.MEASUREMENT_SCOPE.split(". "):
        if line.strip():
            UI.muted(f"  {line.strip().rstrip('.')}.")
    return 0


# ---------------------------------------------------------------------------
# sweep — the task-complete reconciler (task-complete-reconciler 1.2)


def _cmd_sweep(root: Path, rest: list[str]) -> int:
    """`otaman spec sweep [--apply] [--change <name>]`.

    Reports by default; `--apply` performs the tick and commits. The write is
    gated on the specs owner for the same reason `otaman complete` is: only the
    owner's edit survives the next `git pull --ff-only`, so a non-owner's
    "successful" sweep would be reverted silently — which is the class of
    failure this whole change exists to end, not to relocate.
    """
    from otaman_cli import spec_sweep

    apply = "--apply" in rest
    only = ""
    if "--change" in rest:
        i = rest.index("--change")
        if i + 1 >= len(rest):
            UI.error("Usage: otaman spec sweep [--apply] [--change <name>]")
            return 2
        only = rest[i + 1]

    changes_dir = _specs_changes_dir(root)
    if changes_dir is None:
        UI.error("No specs repo resolved here — nothing to sweep.")
        UI.muted("  `program.registries` / `specs.path` in platform.yaml names it.")
        return 1

    config = _sweep_config(root)
    names = [only] if only else spec_sweep.changes_with_filings(changes_dir)
    if only and not (changes_dir / only / "tasks.md").is_file():
        UI.error(f"No change named {only!r} with a tasks.md under {changes_dir}.")
        return 2

    outcomes = [spec_sweep.plan(root, changes_dir, name, config) for name in names]
    blocked = [o for o in outcomes if o.error]
    working = [o for o in outcomes if not o.error and o.did_work]

    print()
    UI.header("Task-complete sweep")

    if blocked:
        # not-checked, never a silent zero (no-silent-success).
        UI.warn(f"  NOT CHECKED — {blocked[0].error}")
        UI.muted("    Update the bundle — `otaman upgrade` shows how — then re-run.")
        return 1

    if not working:
        # Zero work STATED. A sweep that prints nothing is indistinguishable
        # from a sweep that did not run, which is how the backlog went unseen.
        UI.ok(
            f"  Nothing owed: {len(outcomes)} change(s) checked, every filed tick already applied."
        )
        return 0

    applied_total = 0
    for o in working:
        UI.muted(f"  {o.change}")
        if o.owed:
            UI.muted(f"    owed: {', '.join(o.owed)}")
        if o.already:
            UI.muted(f"    already ticked: {o.already}")
        if o.retracted:
            UI.warn(f"    retracted (filing older than an un-tick): {', '.join(o.retracted)}")
        if o.ambiguous:
            UI.warn(
                f"    ambiguous id (several task lines, e.g. `N-bis`), NOT ticked: "
                f"{', '.join(o.ambiguous)}"
            )
        for stem in o.unparseable:
            UI.warn(f"    unparseable filing, nothing applied: {stem}")

        if apply and o.owed:
            rc, report = _apply_ticks(root, o.change, o.owed)
            if rc != 0:
                UI.error(f"    apply failed for {o.change}: {report}")
                continue
            applied = int(report.get("updated", 0) or 0)
            applied_total += applied
            o.applied = applied
            UI.ok(f"    applied: {applied}")
            not_found = report.get("not_found") or []
            if not_found:
                UI.warn(f"    named but absent from tasks.md: {', '.join(not_found)}")

    print()
    if not apply:
        owed = sum(len(o.owed) for o in working)
        UI.muted(f"  Dry run — {owed} tick(s) would be applied. Re-run with --apply.")
        return 0

    touched = len([o for o in working if o.applied])
    UI.ok(f"  Applied {applied_total} tick(s) across {touched} change(s).")
    UI.muted("  Commit the tasks.md changes in the specs repo to publish them.")
    return 0


def _sweep_config(root: Path) -> dict:
    """platform.yaml as a dict — core's reader needs it for `bus_path`."""
    try:
        import yaml

        return yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - unreadable config → core falls back to its default
        return {}


def _apply_ticks(root: Path, change: str, ids: list[str]) -> tuple[int, dict]:
    """Drive `actualize_tasks` — the single home for the tasks.md write."""
    import json

    from otaman_cli.scripts import run_script

    result = run_script(
        "actualize-tasks.py",
        "--change",
        change,
        "--tasks",
        ",".join(ids),
        "--project-root",
        str(root),
        capture=True,
    )
    try:
        return 0, json.loads(result.stdout)
    except Exception:  # noqa: BLE001 - unparseable report is a failure, not a zero
        return 1, {"stderr": (result.stderr or result.stdout or "").strip()[:200]}


# ---------------------------------------------------------------------------
# reconcile — find contradictory ratified records (ratify-spec-approve-split 1.6)


def _cmd_reconcile(root: Path, rest: list[str]) -> int:
    """`otaman spec reconcile [--json]` (ratify-spec-approve-split 1.6).

    Finds changes carrying ``ratified: true`` while their stage is short of
    ``spec-approved`` — a human attestation the dispatch gate cannot see — so
    they can be corrected with ``otaman spec approve`` instead of a hand-edit.

    Findings are split so nobody is nagged about closed work: an ACTIVE record
    is actionable, an ARCHIVED one is history (it passed the archive gate, which
    keys on ``approved_by``, not the stage). Records whose ``.openspec.yaml``
    will not parse are called out separately rather than counted clean —
    ``read_openspec`` returns ``{}`` for those, so a contradiction inside one
    would otherwise be invisible.

    Exit 1 only when something is actionable, so it is usable as a check.
    """
    from otaman_cli.spec_reconcile import ACTIONABLE, CLOSED, UNREADABLE, by_category, scan

    findings = scan(_specs_changes_dir(root))
    groups = by_category(findings)

    if "--json" in rest:
        import json

        print(
            json.dumps(
                {
                    "actionable": [
                        {
                            "change": f.change,
                            "stage": f.stage,
                            "ratified_by": f.ratified_by,
                            "ratified_at": f.ratified_at,
                            "fix": f.fix_command,
                        }
                        for f in groups[ACTIONABLE]
                    ],
                    "already_archived": [
                        {"change": f.change, "stage": f.stage, "ratified_by": f.ratified_by}
                        for f in groups[CLOSED]
                    ],
                    "unreadable": [
                        {"change": f.change, "error": f.error} for f in groups[UNREADABLE]
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 1 if groups[ACTIONABLE] else 0

    UI.header("Ratification reconciliation")
    actionable = groups[ACTIONABLE]
    if actionable:
        UI.error(f"{len(actionable)} change(s) ratified but never advanced to spec-approved:")
        for f in actionable:
            UI.bullet(
                f"{f.change}  (stage: {f.stage}"
                + (f", by {f.ratified_by}" if f.ratified_by else "")
                + ")"
            )
            UI.muted(f"    fix: {f.fix_command}")
        UI.muted("")
        UI.muted("These block dispatch. Run the fix as the ratifying human — never hand-edit")
        UI.muted(".openspec.yaml; the verb applies the transition validation and audit record.")
    else:
        UI.ok("No dispatch-relevant contradictions — nothing to correct.")

    if groups[UNREADABLE]:
        UI.warn(f"{len(groups[UNREADABLE])} change(s) could NOT be assessed (unparseable):")
        for f in groups[UNREADABLE]:
            UI.bullet(f"{f.change} — {f.error}")
        UI.muted("    A record that cannot be read cannot be verified clean; fix the YAML.")

    closed = groups[CLOSED]
    if closed:
        UI.muted("")
        UI.muted(
            f"({len(closed)} archived change(s) carry the same contradiction — closed work, "
            "no action: they passed the archive gate, which keys on approved_by.)"
        )
        for f in closed:
            UI.muted(f"    {f.change} (stage: {f.stage})")

    return 1 if actionable else 0


# ---------------------------------------------------------------------------
# approve — mint spec-approved from the CLI (ratify-spec-approve-split 1.3)


def agent_actor_refusal(root: Path) -> str | None:
    """A refusal when an AGENT session is trying to mint a human approval.

    `spec-approved` is a human attestation, so an agent may never mint it. The
    "is an agent acting?" question goes through the ONE identity resolver
    (identity-divergence D1) rather than trusting a raw ``OTAMAN_AGENT`` — a
    leaked/stale env value is cross-checked against the cwd-resolved owner.
    Returns None when a human identity is present (its ELIGIBILITY is then the
    approver-hat check's business, not this guard's).
    """
    import os

    if os.environ.get("OTAMAN_HUMAN", "").strip():
        return None
    from otaman_cli.identity import resolve_agent_identity

    actor = resolve_agent_identity(root)
    if actor and actor != "human":
        return (
            f"agents cannot mint spec-approved (acting as {actor!r}) — it is a human "
            "attestation. Ask your human to run `otaman spec approve <change>`, or "
            "have them approve it in `otaman -i`."
        )
    return (
        "no verified human identity (OTAMAN_HUMAN unset) — minting spec-approved "
        "requires a roster human holding the cto or approver hat."
    )


def _eligible_spec_approver(root: Path):
    """The resolved roster human iff they may mint ``spec-approved``, else None.

    Delegates to the console's ``_eligible_approver`` so the hat resolution
    (cto or approver, with the default-approver stand-in — D5/Q8) is ONE
    implementation shared by the b-screen, ``otaman spec approve`` and the
    ratify advance. A second copy of this check is exactly how the interfaces
    would drift apart again.
    """
    try:
        from otaman_cli.console.artifacts import _eligible_approver
        from otaman_cli.console.bus import Program

        return _eligible_approver(Program(name=root.name, root=root))
    except Exception:  # noqa: BLE001 - unresolvable roster → not eligible
        return None


def _has_human_roster(root: Path) -> bool:
    """Whether the program configures a ``human-roster`` at all."""
    try:
        from otaman_core.human_roster import load_human_roster

        return bool(load_human_roster(root / "platform.yaml"))
    except Exception:  # noqa: BLE001 - absent/invalid roster → none configured
        return False


def _ratify_advance_approver(root: Path, by: str):
    """(approver, refusal) for advancing an AUTHORED change during ratify (1.4).

    Three cases, and the third is the one that matters:

    * a roster exists and the ratifier holds the cto/approver hat → advance.
    * a roster exists and they do NOT → refuse, pointing at the verb that does.
    * NO roster is configured → advance in founder-mode, recording the ratifier
      as the approver.

    That last case is deliberate. ``resolve_spec_approver`` has no stand-in for
    an absent roster, so refusing here would leave a rosterless program with NO
    path to ``spec-approved`` — ``otaman spec approve`` needs the same hat — which
    is exactly the dead end this change exists to remove, just relocated to a
    different class of program. It also matches how every other registry check
    here behaves (no registry → no gate) and the cli-ux requirement that a
    program must be able to complete its lifecycle. The path is not unguarded:
    ratify already demands ``OTAMAN_HUMAN``, a mandatory reason, and a TTY
    HUMAN-DECISION confirm.
    """
    if not _has_human_roster(root):
        from otaman_core.human_roster import HumanRosterEntry

        return HumanRosterEntry(name=by, roles=["approver"]), None

    approver = _eligible_spec_approver(root)
    if approver is not None:
        return approver, None
    return None, (
        "ratifying it cannot produce a correct stage unless you also hold the "
        "spec-approver hat (cto or approver)."
    )


def _cmd_approve(root: Path, rest: list[str]) -> int:
    """`otaman spec approve <change> [--reason "..."]` (ratify-spec-approve-split 1.3).

    Closes the interface gap that hard-blocked the pmeets tenant: `spec-approved`
    was mintable ONLY from the console b-screen, so a program whose human works
    from a terminal had no path to it at all — under ``enforcement=block`` that
    is a dead stop, "fixed" by hand-editing `.openspec.yaml`.

    The rules are NOT reimplemented here. This delegates to the console's own
    :func:`~otaman_cli.console.artifacts.advance_to_spec_approved`, so the
    transition validation, approver-hat resolution (D5/Q8), commit-as-audit and
    bus broadcast are literally the same code the b-screen runs — the two
    interfaces cannot drift, which is the whole point of a lifecycle stage not
    being reachable through only one of them. The one thing added is the
    human-only guard the console gets for free by being a human seat.
    """
    if not rest or rest[0] in ("-h", "--help"):
        UI.error('Usage: otaman spec approve <change> [--reason "<review note>"]')
        UI.muted("  Mints spec-approved (authored → spec-approved); human-only, approver hat.")
        return 0 if rest and rest[0] in ("-h", "--help") else 1

    pos = [a for a in rest if not a.startswith("--")]
    reason = ""
    if "--reason" in rest:
        i = rest.index("--reason")
        if i + 1 < len(rest):
            reason = rest[i + 1]
    if not pos:
        UI.error("spec approve requires a change name")
        return 1
    name = pos[0]

    refusal = agent_actor_refusal(root)
    if refusal:
        UI.error(refusal)
        return 2

    if _change_dir(root, name) is None:
        UI.error(f"No change named {name!r} under the specs repo")
        return 1

    # critique-depth-by-mistake-level 4.1: what the critic said is read before the
    # decision. It blocks nothing: only the person's own "no" stops this.
    from otaman_cli import critique_view

    for line in critique_view.requirement_lines(root, _change_dir(root, name)):
        print(line)
    if sys.stdin.isatty() and not _confirmed(f"Mint spec-approved for {name}?"):
        UI.muted("Not approved. Nothing changed.")
        return 1

    # The surface is resolved FROM core's tuple rather than spelled here, for the
    # reason seam 3.1 gives: cli must not carry its own copy of the vocabulary.
    # This verb IS the cli surface — the one that recorded "via otaman -i" before
    # 2.1 and sent a reader looking for a console session that never happened.
    from otaman_core.spec_lifecycle import ATTESTATION_SURFACES

    from otaman_cli.console.artifacts import advance_to_spec_approved
    from otaman_cli.console.bus import Program

    ok, message = advance_to_spec_approved(
        Program(name=root.name, root=root),
        name,
        reason=reason,
        surface=ATTESTATION_SURFACES[ATTESTATION_SURFACES.index("cli")],
    )
    if not ok:
        UI.error(message)
        return 1
    # 2.3 / D4: the attestation may be written and still not DURABLE. Styling a
    # local-only record with UI.ok — which this did — is the success-shaped
    # result the requirement forbids: the record exists in one worktree and is
    # invisible to anyone who branches over it. The act is reported as
    # incomplete, with the remedy, and still exits 0 because the attestation DID
    # happen; the exit code says "the verb ran", the line says what is missing.
    from otaman_cli.console.lifecycle import is_durable_result

    if is_durable_result(message):
        UI.ok(message)
    else:
        UI.warn(message)
        UI.muted(
            "  The attestation is recorded but not durable. Push the specs repo "
            "before a release cut or any branch is taken from it."
        )
    if reason:
        UI.kv("reason", reason)
    UI.muted("Dispatch unblocks off this stage — `otaman spec gate " + name + "` to confirm.")
    return 0


def _confirmed(question: str) -> bool:
    try:
        return input(f"{question} [y/N]: ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _requirement_critiques(root: Path, rows: list, changes_dir: Path | None) -> dict:
    """``{change: (state, why not known)}`` for the changes there is something to say on."""
    from otaman_cli import critique_view

    if changes_dir is None:
        return {}
    recorded = critique_view.changes_with_a_record(root)
    return {
        r.change: critique_view.state(root, changes_dir / r.change)
        for r in rows
        if (r.stage == "authored" or r.change in recorded) and (changes_dir / r.change).is_dir()
    }


def _specs_changes_dir_absence_reason(root: Path) -> str | None:
    """Why `_specs_changes_dir` returned None, phrased as a next step.

    That resolver collapses two different states into one None — `specs.path`
    unset, and `specs.path` set with `openspec/changes` absent on disk. The
    difference is the whole of the operator's next action, and on a freshly
    created program it is always the second: neither `ce-bootstrap.sh` nor
    `otaman init` creates that directory (spec-agent 20261223T100607).

    Returns None when the directory resolves fine, so a caller can use it as the
    "is something wrong" test without re-deriving the resolver's logic.
    """
    import yaml

    try:
        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return "platform.yaml is unreadable — `otaman doctor` says why"
    specs = cfg.get("specs") if isinstance(cfg, dict) else None
    path = specs.get("path") if isinstance(specs, dict) else None
    if not path:
        return "no `specs.path` in platform.yaml — add one to track spec changes here"
    changes = (root / path / "openspec" / "changes").resolve()
    if not changes.is_dir():
        return f"`specs.path` names {path}, but {changes} does not exist yet"
    return None


def _specs_changes_dir(root: Path) -> Path | None:
    import yaml

    try:
        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    specs = cfg.get("specs") if isinstance(cfg, dict) else None
    path = specs.get("path") if isinstance(specs, dict) else None
    if not path:
        return None
    changes = (root / path / "openspec" / "changes").resolve()
    return changes if changes.is_dir() else None


def _load_policy(root: Path, action: str | None = None):
    """Effective SpecPolicy from platform.yaml's ``spec_policy`` (program) block.

    When *action* is given, the policy's ``enforcement`` is resolved for that gate
    action (spec-gate-hardening 1.1) — so a map like ``{author: warn, dispatch:
    block}`` blocks dispatch while authoring warns. Without *action* the scalar
    (or the map's fallback) is returned for display."""
    import yaml
    from otaman_core.spec_lifecycle import resolve_spec_policy

    try:
        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        cfg = {}
    program_block = cfg.get("spec_policy") if isinstance(cfg, dict) else None
    policy = resolve_spec_policy(None, program_block)
    if action:
        from dataclasses import replace

        return replace(policy, enforcement=resolve_action_enforcement(root, action))
    return policy


def _collect_ratifications(changes_dir: Path | None):
    """Ratification records reconstructed from change ``.openspec.yaml`` markers.

    ``apply_ratification`` marks ``ratified: true`` + ``approved_by``; the cli
    ratify verb (2.2) also stamps ``ratified_at`` so this count is meaningful.
    Absent ``ratified_at`` → excluded (its month is unknown).
    """
    from otaman_core.spec_lifecycle import Ratification, read_openspec

    records = []
    if not changes_dir:
        return records
    roots = [changes_dir]
    archive = changes_dir / "archive"
    if archive.is_dir():
        roots.append(archive)
    for base in roots:
        for d in base.iterdir():
            if not d.is_dir() or d.name == "archive":
                continue
            data = read_openspec(d / ".openspec.yaml")
            if data.get("ratified") and isinstance(data.get("ratified_at"), str):
                records.append(
                    Ratification(
                        change=d.name,
                        by=str(data.get("approved_by", "")),
                        reason="",
                        at=data["ratified_at"],
                        ratified=True,
                    )
                )
    return records


_SEV_MARK = {"ok": "", "warn": "  [WARN]", "error": "  [ERROR]"}

#: Printed where the pre-cut view was not computed. The flag is named in the output
#: because "no cut-eligibility shown" must not read as "nothing blocks a cut".
_CUT_OPT_IN = "`otaman spec status --cut-eligibility`"


def _cut_view(root: Path, changes_dir: Path | None, rows: list, rest: list[str]):
    """``(verdicts, skipped, note)`` — the cut-eligibility view, or why there is none.

    rcg 1.3 is the pre-cut view deploy consults. It is OPT-IN while core's verdict reads
    the bus once per change: measured on this bus, that is 377ms a change, so annotating
    the 68 rows here costs 25.7s on a command that takes 1.87s. Computing only what a
    2s budget reached would show verdicts for an arbitrary handful that changes between
    runs, which is worse than saying nothing — so it says nothing, names the flag, and
    turns itself on automatically once core accepts pre-read filings
    (`cut_eligibility.batch_seam_present`, one bus pass for the whole fleet).

    Informational only, exactly like the proposal-gate critique above (D1): no exit code
    and no lifecycle severity moves on a cut verdict. The cut itself is deploy's gate
    step (rcg 1.2), which asserts against core directly and fails the run.
    """
    from otaman_cli import cut_eligibility as ce

    if changes_dir is None:
        return {}, 0, "no specs changes directory configured"
    if not rows:
        return {}, 0, ""
    if "--cut-eligibility" not in rest and not ce.batch_seam_present():
        return (
            {},
            0,
            f"not computed — {len(rows)} change(s) at one bus read each; {_CUT_OPT_IN}",
        )
    verdicts, skipped = ce.verdicts_for(
        root, [r.change for r in rows], changes_dir, _sweep_config(root)
    )
    return verdicts, skipped, ""


def _critique_dict(found: tuple | None) -> dict | None:
    from dataclasses import asdict

    if found is None:
        return None
    current, why = found
    return asdict(current) if current is not None else {"status": "not-known", "reason": why}


def _cmd_status(root: Path, rest: list[str]) -> int:
    from datetime import datetime, timezone

    from otaman_core.spec_lifecycle import ratifications_in_month

    from otaman_cli.lifecycle import derive_lifecycle

    changes_dir = _specs_changes_dir(root)
    active_bus, _ = _bus_active(root)
    now = datetime.now(timezone.utc)
    # no-silent-success: this report is the answer to "where do my changes stand",
    # and with no specs tree it can only answer "I could not look". Say which of the
    # two reasons it is, because they need different actions from the operator.
    changes_absent = _specs_changes_dir_absence_reason(root) if changes_dir is None else None
    rows = derive_lifecycle(
        changes_dir=changes_dir,
        bus_active_dir=active_bus,
        now=now,
        policy=_load_policy(root, "dispatch"),
    )
    policy = _load_policy(root)
    ratif_count = ratifications_in_month(
        _collect_ratifications(changes_dir), year=now.year, month=now.month
    )
    cut_verdicts, cut_skipped, cut_note = _cut_view(root, changes_dir, rows, rest)
    # JTBD-57 1.3 — stage 1's score per change, before the --json branch so a
    # scripted reader gets the same number a human sees.
    scores = _scores_by_change(root, active_bus, [r.change for r in rows], changes_dir)
    sessions, sessions_problem = _sessions_by_change(root, [r.change for r in rows])
    requirement = _requirement_critiques(root, rows, changes_dir)

    if "--json" in rest:
        import json

        from otaman_cli import cut_eligibility as from_cut

        payload = {
            "policy": {
                "process_level": policy.process_level,
                "enforcement": policy.enforcement,
            },
            "ratifications_this_month": ratif_count,
            # rcg 1.3 — deploy's machine-readable pre-cut read. `computed` is explicit so
            # an absent cut block is never mistaken for a clean one, and a change whose
            # verdict was not computed carries cut_status `null`, not `eligible`.
            "cut_eligibility": {
                "computed": bool(cut_verdicts),
                "note": cut_note,
                "skipped": cut_skipped,
                "summary": from_cut.summarize(cut_verdicts, cut_skipped) if cut_verdicts else "",
            },
            "changes": [
                {
                    "change": r.change,
                    "stage": r.stage,
                    "state": r.state,
                    "age": r.age,
                    "age_days": r.age_days,
                    "owner": r.owner,
                    "next_actor": r.next_actor,
                    "severity": r.severity,
                    "cut_status": (
                        cut_verdicts[r.change].status if r.change in cut_verdicts else None
                    ),
                    "cut_eligible": (
                        cut_verdicts[r.change].eligible if r.change in cut_verdicts else None
                    ),
                    "cut_outstanding": (
                        list(cut_verdicts[r.change].outstanding) if r.change in cut_verdicts else []
                    ),
                    "cut_reason": (
                        cut_verdicts[r.change].reason if r.change in cut_verdicts else ""
                    ),
                    # Non-zero means the verdict rests on an `--all` filing for that many
                    # tasks, gate tasks included — deploy sees it before it cuts.
                    "cut_via_all": (
                        cut_verdicts[r.change].via_all if r.change in cut_verdicts else None
                    ),
                    # JTBD-57 1.3 / D5 — stage 1's number, for a reviewer triaging
                    # by it. `null` where no SCR for this change is on the bus.
                    "gate_score": (scores[r.change].value if r.change in scores else None),
                    "gate_tier": (scores[r.change].tier if r.change in scores else ""),
                    # spec-proposal-constitutional-gate 1.12 — `unfinished` is a
                    # session with no outcome recorded.
                    "critic_sessions": [
                        critic_sessions.as_dict(one) for one in sessions.get(r.change, [])
                    ],
                    # critique-depth-by-mistake-level 4.1. `null`: nothing asked.
                    "requirement_critique": _critique_dict(requirement.get(r.change)),
                }
                for r in rows
            ],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1 if any(r.severity == "error" for r in rows) else 0

    UI.header("Spec lifecycle")
    UI.kv("policy", f"level={policy.process_level}  enforcement={policy.enforcement}")
    UI.kv("ratifications this month", str(ratif_count))
    if sessions_problem:
        UI.warn(f"critic sessions not shown — {sessions_problem}")

    # tcr 2.2 — the same reader `otaman check` uses, so the two never disagree.
    from otaman_cli import spec_sweep

    if changes_absent:
        UI.warn(f"no spec changes could be read — {changes_absent}")

    awaiting, note = spec_sweep.awaiting_tick(root, changes_dir, _sweep_config(root))
    if awaiting is None:
        UI.kv("awaiting tick", f"NOT CHECKED — {note}")
    elif awaiting:
        UI.kv("awaiting tick", f"{awaiting}  (`otaman spec sweep`)")

    # rcg 1.3 — the pre-cut view. Always one line, even when it computed nothing: the
    # four months `otaman cleanup` spent printing "nothing to clean up" over 6,980
    # unexamined messages is this repo's standing reason why an absent check announces
    # itself (no-silent-success).
    from otaman_cli import cut_eligibility as ce

    if cut_note:
        UI.kv("cut-eligibility", cut_note)
    elif cut_verdicts:
        UI.kv("cut-eligibility", ce.summarize(cut_verdicts, cut_skipped))
    if not rows:
        UI.muted("No changes in flight, awaiting authoring, or awaiting archive — all clear.")
        return 0

    from otaman_cli import critique_view
    from otaman_cli.gate_audit import annotate as _waiver_annotation

    # JTBD-57 1.3 / D5 — the proposal gate's verdicts, read once for every change
    # rather than per row: the critique messages live on the bus and one scan beats
    # N. D1 means this is information only — nothing below branches on a score, and
    # the exit code is unchanged by any verdict.
    # Stage 1's score (above) and stage 2's verdict are both information (D1):
    # nothing below branches on either, and the exit code is unchanged by them.
    critiques = _critiques_by_change(active_bus)
    #: Set once a row showed a gate number or verdict, so the comment-not-block line
    #: is a FOOTER rather than a refrain under every scored row (it printed seven
    #: times on this fleet before it was moved).
    gate_shown = False

    for r in rows:
        stage = f"stage={r.stage} " if r.stage else ""
        badge = "  [auto-delivery]" if getattr(r, "delivery", None) == "auto" else ""
        # spec-gate-hardening 1.3 — surface waived gate events on the change
        waived = _waiver_annotation(root, r.change)
        UI.bullet(f"{r.change}{_SEV_MARK.get(r.severity, '')}{badge}{waived}")
        UI.kv("  state", f"{stage}{r.state} ({r.age} in state)")
        UI.kv("  next", r.next_actor)
        critique = critiques.get(r.change)
        score = scores.get(r.change)
        if score is not None and score.scored:
            UI.kv("  gate", score.label)
            for code, level, message in score.findings:
                UI.muted(f"    {level}: {message} [{code}]")
        if critique is not None and critique.ran:
            where = f" by {critique.critic}" if critique.critic else ""
            UI.kv("  critique", f"{critique.verdict}{where} (pass {critique.pass_index})")
            if "--remarks" in rest:
                for line in critique_view.said(
                    critique.findings, critique.remarks, everything=True, more=""
                ):
                    print(f"  {line}")
        if r.change in requirement:
            for line in critique_view.requirement_lines(
                root,
                changes_dir / r.change,
                everything="--remarks" in rest,
                found=requirement[r.change],
            ):
                print(f"    {line}")
        for line in critic_sessions.lines(sessions.get(r.change, [])):
            UI.muted(f"  {line}")
        if (score is not None and score.scored) or (critique is not None and critique.ran):
            gate_shown = True
        verdict = cut_verdicts.get(r.change)
        if verdict is not None:
            UI.kv("  cut", verdict.label)
    if gate_shown:
        UI.muted("the gate comments; it does not block — approval stays with the human")
    n_err = sum(1 for r in rows if r.severity == "error")
    n_warn = sum(1 for r in rows if r.severity == "warn")
    if n_err or n_warn:
        UI.muted(f"({n_err} ERROR, {n_warn} WARN — stalled ≥3d / ≥1d)")
    return 1 if n_err else 0


def _critiques_by_change(active_bus) -> dict:
    """`{change: Critique}` from the `spec-proposal-critique-result` messages on the bus.

    Keyed off the subject plugin emits — `Critique: <change> — <verdict>` — because
    D6 forbids a parallel state store, so the change name has to come out of the
    message itself. One bounded frontmatter read per candidate file, and only files
    whose name could carry a critique are opened.

    An unreadable or unparseable message is SKIPPED, not guessed at: a verdict a
    reviewer acts on must come from a message that actually said it.
    """
    from otaman_cli.spec_gate_surface import combine, read_result

    found: dict = {}
    if active_bus is None:
        return found
    try:
        candidates = sorted(active_bus.glob("*critique*.md"))
    except OSError:
        return found
    for path in candidates:
        try:
            result = read_result(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if result is None or not result[1]:
            continue
        critique, change = result
        found.setdefault(change, []).append(critique)
    return {change: combine(results)[0] for change, results in found.items()}


def _sessions_by_change(root: Path, changes: list[str]) -> tuple[dict, str]:
    """``({change: sessions}, problem)`` — the critic sessions of each change.

    A session line names the first request of its proposal, or the change. The
    request is looked up live and archived, and matched to a change by its
    subject as the score is, longest change name first.
    """
    from otaman_core.frontmatter import parse

    from otaman_cli.bus_paths import _resolve_bus_paths

    sessions, problem = critic_sessions.read(root)
    if not sessions:
        return {}, problem
    active, _ = _resolve_bus_paths(root)
    archive = active.parent / "archive"
    folders = [active, archive]
    if archive.is_dir():
        folders += [p for p in archive.iterdir() if p.is_dir()]
    ordered = sorted(changes, key=len, reverse=True)
    out: dict = {}
    for key in dict.fromkeys(one.change for one in sessions):
        change = key if key in changes else ""
        if not change and Path(key).name == key:
            for path in (folder / f"{key}.md" for folder in folders):
                if not path.is_file():
                    continue
                try:
                    _, body = parse(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError):
                    break
                subject = next((ln for ln in body.splitlines() if ln.startswith("## Subject:")), "")
                change = next((name for name in ordered if name in subject), "")
                break
        if change:
            out.setdefault(change, []).extend(s for s in sessions if s.change == key)
    return out, problem


def _scores_by_change(root: Path, active_bus, changes: list[str], changes_dir) -> dict:
    """`{change: Score}` — stage 1's score for each change that has an SCR on the bus.

    The join is the one the delta already accepts as fuzzy: an SCR's subject carries
    the change name. Longest name first, because `console-lens` is a substring of
    `console-lens-navigation-and-filtering`.

    Bounded by the SCRs on the bus (19 here), not by changes (71): the files are
    globbed by name, read once, and scored once. The change's `.openspec.yaml` is
    passed when it exists, which is what makes `outcome` a REQUIRED field for an
    authored change and not for a proposal that has not reached authoring — see
    `score_for_scr`.
    """
    from otaman_cli.platform_config import declared_repo_names
    from otaman_cli.spec_gate_surface import score_for_scr

    out: dict = {}
    if active_bus is None or not changes:
        return out
    repos = declared_repo_names(root)
    ordered = sorted(changes, key=len, reverse=True)
    try:
        candidates = sorted(active_bus.glob("*spec-change-request*.md"))
    except OSError:
        return out
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        # Same class as `check`'s awaiting section: the glob matches
        # `spec-change-approved` broadcasts, which quote the request title in their
        # subject. Scoring one of those scores the BROADCAST's body as if it were
        # the proposal. Counted by glob the SCR corpus was 172 files; by frontmatter
        # type, 139 (core-agent, 2026-12-10).
        if not _bus_kind.is_declared_type(text, "spec-change-request"):
            continue
        subject = ""
        for line in text.splitlines():
            if line.startswith("## Subject:"):
                subject = line.split(":", 1)[1].strip()
                break
        if not subject:
            continue
        for change in ordered:
            if change and change in subject and change not in out:
                openspec = None
                if changes_dir is not None:
                    marker = changes_dir / change / ".openspec.yaml"
                    if marker.is_file():
                        from otaman_core.spec_lifecycle import read_openspec

                        # Handed over as written: core's extractor reads `outcome-id`
                        # before the prose `outcome` as of core #110, so the caller-side
                        # normalization that briefly lived here would now be a second
                        # home for the same key choice.
                        openspec = read_openspec(marker)
                out[change] = score_for_scr(
                    text,
                    subject=subject,
                    platform_repos=repos,
                    openspec=openspec,
                    program_root=root,
                )
                break
    return out


def _bus_active(root: Path):
    from otaman_cli.bus_paths import _resolve_bus_paths

    active, acks = _resolve_bus_paths(root)
    return (active if active.is_dir() else None), acks


# ---------------------------------------------------------------------------
# gate — local (CI-less) lifecycle-gate runner + the shared dispatch check (2.2)


def _change_dir(root: Path, name: str) -> Path | None:
    changes = _specs_changes_dir(root)
    if changes is None:
        return None
    d = (changes / name).resolve()
    return d if d.is_dir() else None


def _run_gate(
    data: dict,
    policy,
    at: str,
    *,
    program_root: Path | None = None,
    has_capability_delta: bool = True,
    change_name: str = "",
):
    """Run the requested lifecycle gate against a change's .openspec.yaml dict.

    *change_name* is stamped onto the record when the file itself does not carry
    one (ratify-spec-approve-split 2.1). Core's violation text interpolates the
    name into the remediation — "run `otaman spec approve <change>`" — but only
    when the caller puts it on the record; without it the message ships the
    literal `<change>`, which is not a command anyone can run. The stamp lives
    HERE rather than at the three call sites so a fourth caller cannot forget it,
    and the dict is copied, never mutated: it is the caller's parsed file.
    """
    from otaman_core.spec_lifecycle import (
        check_archive_gate,
        check_dispatch_gate,
        check_merge_gate,
    )

    if change_name and not str(data.get("change") or "").strip():
        data = {**data, "change": change_name}

    gate = {"dispatch": check_dispatch_gate, "archive": check_archive_gate}.get(
        at, check_merge_gate
    )
    asked = outcome_link_gate.program_kwargs(gate, program_root) if program_root else {}
    if at != "dispatch":
        asked["has_capability_delta"] = has_capability_delta
    return gate(data, policy, **asked)


def render_gate_result(decision) -> list[str]:
    """Human lines for a GateDecision, VIOLATION-first for waived results
    (spec-gate-hardening 1.2).

    A waived result (proceeds DESPITE violations) headlines with the violation —
    ``VIOLATION (waived by enforcement=<mode>)`` — never ``ALLOWED``; the
    proceed-rationale and how-to-block are subordinate. ``ALLOWED`` is reserved
    for genuinely-clean results; ``BLOCKED`` heads a refusal.
    """
    lines: list[str] = []
    if decision.waived:
        lines.append(f"VIOLATION (waived by enforcement={decision.mode})")
        for v in decision.violations:
            lines.append(f"  proceeding despite: {v}")
        lines.append(f"  to block, set spec_policy.enforcement (or .{decision.gate}) to 'block'")
    elif not decision.allowed:
        lines.append("BLOCKED")
        for v in decision.violations:
            lines.append(f"  blocked: {v}")
    else:
        lines.append("ALLOWED")
    lines += [f"  note: {n}" for n in outcome_link_gate.reports(decision.notices)]
    return lines


def _gate_notice_lines(decision) -> list[str]:
    """Backward-compatible notice lines — now VIOLATION-first (1.2). Clean results
    yield no lines (the ALLOWED headline is only shown by the explicit gate cmd)."""
    if decision.allowed and not decision.waived and not decision.notices:
        return []
    return render_gate_result(decision)


def dispatch_gate_check(
    root: Path, change_name: str, *, audit_actor: str | None = None
) -> tuple[bool, list[str]]:
    """The dispatch-time gate for `otaman assign` (2.2). Returns (allowed, lines).

    A missing change / missing .openspec.yaml / unavailable core → (True, []) so
    dispatch is never blocked by absence — only an explicit block-mode policy on a
    tracked change refuses. The self-waive / warn notices are returned for display.

    When *audit_actor* is given (an actual dispatch, not a pure check), a waived
    result appends to the gate-waiver audit trail (spec-gate-hardening 1.3).
    """
    try:
        from otaman_core.spec_lifecycle import openspec_is_unreadable, read_openspec
    except Exception:  # noqa: BLE001 - see below
        # An unperformed check never renders OK (nss clause 2). Core is a hard
        # dependency; if its lifecycle module cannot be imported the gate has
        # not run, and saying "allowed" would be a false green on the surface
        # whose whole job is refusing.
        return False, ["cannot verify the gate — otaman_core.spec_lifecycle is unavailable"]
    d = _change_dir(root, change_name)
    if d is None:
        return True, []

    # ABSENT and UNPARSEABLE mean opposite things, and `read_openspec` returns
    # {} for both. Conflating them made this gate wave through exactly what it
    # exists to stop: measured, an unparseable .openspec.yaml was ALLOWED while
    # the same file made readable and authored was refused.
    #
    # Reported by spec-agent against plugin's map_tasks (20260930T084339) and
    # found here by running their suggestion across my own gates. Fail closed:
    # a file that exists and does not parse is a stage nobody can verify.
    openspec = d / ".openspec.yaml"
    if openspec_is_unreadable(openspec):
        return False, [
            f"cannot verify stage — {openspec} exists but does not parse; "
            "refusing rather than dispatching unverified"
        ]
    data = read_openspec(openspec)
    if not data:
        return True, []  # legacy/unbackfilled change → not gated until it has a stage
    decision = _run_gate(
        data,
        _load_policy(root, "dispatch"),
        "dispatch",
        change_name=change_name,
        program_root=root,
    )
    if audit_actor and decision.waived:
        # A real dispatch proceeding under a waiver leaves a durable trail
        # (spec-gate-hardening 1.3). Pure checks (no actor) never log.
        from datetime import datetime, timezone

        from otaman_cli.gate_audit import append_waivers

        append_waivers(
            root,
            change=change_name,
            action="dispatch",
            violations=decision.violations,
            actor=audit_actor,
            at=datetime.now(timezone.utc).isoformat(),
        )
    return decision.allowed, _gate_notice_lines(decision)


def _violation_slug(violation: str) -> str:
    """A kebab-case slug for a gate violation (the leading phrase before any
    parenthetical), for the ``x-gate-waived`` stamp."""

    head = violation.split("(", 1)[0]
    from otaman_cli.bus_stem_gate import bus_stem

    slug = bus_stem().slugify(head)
    return slug[:64] or "gate-waived"


def dispatch_waiver_slug(root: Path, change_name: str) -> str | None:
    """The slug of the dispatch gate's first WAIVED violation, or None when the
    dispatch is clean / blocked / ungated (spec-gate-hardening 1.3c).

    `otaman assign` sets this as ``OTAMAN_GATE_WAIVED`` before invoking map-tasks,
    which stamps ``x-gate-waived: <slug>`` onto every assignment emitted under the
    waiver so recipients can refuse or flag."""
    try:
        from otaman_core.spec_lifecycle import read_openspec
    except Exception:  # noqa: BLE001 - core unavailable → no stamp
        return None
    d = _change_dir(root, change_name)
    if d is None:
        return None
    data = read_openspec(d / ".openspec.yaml")
    if not data:
        return None
    decision = _run_gate(
        data,
        _load_policy(root, "dispatch"),
        "dispatch",
        change_name=change_name,
        program_root=root,
    )
    if not (decision.waived and decision.violations):
        return None
    return _violation_slug(decision.violations[0])


#: Merge and archive happen through git and openspec, so this command is the only
#: place otaman sees them. Dispatch is recorded where it happens (`assign`).
_RECORDED_BY_GATE = ("merge", "archive")

#: The local hooks gate a temporary copy of the change. They name the real program
#: here, so the record lands there and not in the copy.
AUDIT_ROOT_ENV = "OTAMAN_GATE_AUDIT_ROOT"


def _gated_program(root: Path) -> Path:
    """The program whose outcome register applies.

    A hook gates a temporary copy of the change, whose relative repo paths lead
    nowhere, and names the real program.
    """
    import os

    named = os.environ.get(AUDIT_ROOT_ENV, "").strip()
    return Path(named) if named and (Path(named) / "platform.yaml").is_file() else root


def _hook_actor(program: Path) -> str | None:
    """The agent of the folder a hook ran in, as *program* knows it.

    A hook gates a temporary copy and starts the gate inside it, so the process
    directory names nobody. ``PWD`` is still the repo the hook ran in: the hook's
    shell set it, and starting a process elsewhere does not change it. A folder
    outside the program is ignored, so another program's agent is never named.
    """
    import os

    from otaman_cli.identity import _resolve_cwd_owner, resolve_agent_identity

    named = os.environ.get("PWD", "")
    folder = Path(named).resolve() if named and Path(named).is_dir() else None
    home = program.resolve()
    if folder is None or not (
        folder.is_relative_to(home.parent) or _resolve_cwd_owner(home, folder)
    ):
        return resolve_agent_identity(home)
    return resolve_agent_identity(home, cwd=folder)


def _record_gate_waiver(root: Path, change: str, action: str, violations) -> None:
    """Record a waived merge or archive, once per change, actor and day.

    The hooks check the same act more than once (commit, then push), and asking
    the gate again is not another violation.
    """
    import os
    from datetime import datetime, timezone

    from otaman_cli.gate_audit import append_waivers, read_waivers
    from otaman_cli.identity import resolve_agent_identity

    named = os.environ.get(AUDIT_ROOT_ENV, "").strip()
    target = Path(named) if named else root
    if named and not (target / "platform.yaml").is_file():
        print(f"waiver NOT recorded: {AUDIT_ROOT_ENV}={named} is not a program", file=sys.stderr)
        return
    now = datetime.now(timezone.utc)
    try:
        actor = (
            os.environ.get("OTAMAN_HUMAN", "").strip()
            or (_hook_actor(target) if named else resolve_agent_identity(target))
            or "unknown"
        )
        seen = {
            (w.get("change"), w.get("action"), w.get("violation"), w.get("actor"))
            for w in read_waivers(target)
            if str(w.get("at", "")).startswith(now.date().isoformat())
        }
        new = [v for v in violations if (change, action, v, actor) not in seen]
        if new:
            append_waivers(
                target,
                change=change,
                action=action,
                violations=new,
                actor=actor,
                at=now.isoformat(),
            )
    except OSError as exc:
        # stderr: `--json` readers parse stdout.
        print(f"waiver NOT recorded: {type(exc).__name__}: {exc}", file=sys.stderr)


def _cmd_gate(root: Path, rest: list[str]) -> int:
    from otaman_core.spec_lifecycle import openspec_is_unreadable, read_openspec

    pos = [a for a in rest if not a.startswith("--")]
    at = "dispatch"
    if "--at" in rest:
        i = rest.index("--at")
        if i + 1 < len(rest):
            at = rest[i + 1]
    if at not in _GATES:
        UI.error(f"--at must be one of: {', '.join(_GATES)}")
        return 2
    if not pos:
        UI.error("Usage: otaman spec gate <change> [--at dispatch|archive|merge] [--no-delta]")
        return 1
    name = pos[0]
    d = _change_dir(root, name)
    if d is None:
        UI.error(f"No change named {name!r} under the specs repo")
        return 1
    openspec = d / ".openspec.yaml"
    if openspec_is_unreadable(openspec):
        # Refused under a blocking policy even before this, but for the WRONG
        # reason ("approved_by missing"), which sends the operator to add an
        # approval rather than fix the YAML — and permitted outright under a
        # non-blocking one.
        UI.error(f"Cannot verify {name}: {openspec} exists but does not parse.")
        UI.muted("  Fix the YAML — the gate refuses rather than guessing at a stage.")
        return 2
    data = read_openspec(openspec)
    decision = _run_gate(
        data,
        _load_policy(root, at),
        at,
        has_capability_delta="--no-delta" not in rest,
        change_name=name,
        program_root=_gated_program(root),
    )

    if at in _RECORDED_BY_GATE and decision.waived:
        _record_gate_waiver(root, name, at, decision.violations)

    if "--json" in rest:
        import json

        print(
            json.dumps(
                {
                    "gate": decision.gate,
                    "allowed": decision.allowed,
                    "mode": decision.mode,
                    "waived": decision.waived,
                    "violations": list(decision.violations),
                    "notices": list(decision.notices),
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0 if decision.allowed else 1

    result_lines = render_gate_result(decision)
    UI.header(f"spec gate: {at} — {name}")
    UI.kv("stage", str(data.get("stage") or "—"))
    UI.kv("mode", decision.mode)
    # VIOLATION-first (1.2): a waived/blocked headline is loud; clean is quiet.
    headline, *subordinate = result_lines
    (UI.muted if (decision.allowed and not decision.waived) else UI.warn)(headline)
    for line in subordinate:
        UI.muted(line)
    return 0 if decision.allowed else 1


# ---------------------------------------------------------------------------
# ratify — human-only, mandatory reason, HUMAN-DECISION tier (D4)


#: Flags `otaman ratify` accepts, and which take a value. dfs 4.9 — the refusal
#: NAMES an unrecognised one instead of reporting a missing change name, which is
#: true but indistinguishable from a typo.
_RATIFY_VALUE_FLAGS: frozenset[str] = frozenset({"--reason", "--at", "--project-root"})
_RATIFY_FLAGS: frozenset[str] = _RATIFY_VALUE_FLAGS | {"--help", "-h"}


def _strip_ratify_values(args: list[str]) -> list[str]:
    """Drop each value-taking flag's VALUE, so a reason string is never read as a flag."""
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        out.append(a)
        if a in _RATIFY_VALUE_FLAGS:
            skip = True
    return out


def cmd_ratify(args: list[str]) -> int:
    """`otaman ratify <change> --reason "<why>"` — human-only approval (D4).

    HUMAN-DECISION tier (no --yes bypass): mints the ratified approval, sets the
    change to stage ``approved`` with a ``ratified: true`` marker + ``ratified_at``
    (the timestamp the doctor month-count reads), preserving other .openspec keys.
    """
    import os

    if not args or args[0] in ("-h", "--help"):
        UI.error('Usage: otaman ratify <change> --reason "<why this bypasses normal approval>"')
        return 0 if args and args[0] in ("-h", "--help") else 1
    pos = [a for a in args if not a.startswith("--")]
    reason = ""
    for flag in ("--reason", "-d"):
        if flag in args:
            i = args.index(flag)
            if i + 1 < len(args):
                reason = args[i + 1]
    if refusal := unknown_flags(_strip_ratify_values(args), _RATIFY_FLAGS):
        # dfs 4.9 — it used to say only "ratify requires a change name", which is
        # true and unhelpful: a mistyped flag is not a missing argument, and the
        # operator could not tell which of the two had happened.
        UI.error(f"Unknown flag(s) for `otaman ratify`: {', '.join(refusal)}")
        UI.muted('Nothing was ratified. `otaman ratify <change> --reason "..."`')
        return 2
    if not pos:
        UI.error("ratify requires a change name")
        return 1
    name = pos[0]
    if not reason.strip():
        UI.error('ratify requires a reason: --reason "<why>"')
        return 1

    by = os.environ.get("OTAMAN_HUMAN", "").strip()
    if not by:
        UI.error("ratify is human-only: set OTAMAN_HUMAN to the ratifying human's identity")
        return 2

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return 1
    d = _change_dir(root, name)
    if d is None:
        UI.error(f"No change named {name!r} under the specs repo")
        return 1

    from otaman_core.spec_lifecycle import (
        SpecLifecycleError,
        apply_spec_approved,
        read_openspec,
    )

    from otaman_cli import safety

    # ratify-spec-approve-split 1.4 — decide the CORRECT outcome before asking a
    # human to confirm anything, so a doomed ratify refuses instead of prompting.
    #
    # Ratification is a floor at `approved` (core 1.1, monotonic). On an AUTHORED
    # change that floor is already behind the current stage, so a plain ratify
    # would record an attestation and move nothing — leaving the change short of
    # spec-approved and still blocked at the dispatch gate. The canon's answer:
    # advance it to spec-approved when the ratifier passes the SAME approver
    # check that mints that stage, and otherwise refuse loudly pointing at the
    # verb that does. Never a silent wrong-stage write.
    pre = read_openspec(d / ".openspec.yaml")
    advance_to_spec_approved = pre.get("stage") == "authored"
    approver = None
    if advance_to_spec_approved:
        approver, refusal = _ratify_advance_approver(root, by)
        if refusal:
            UI.error(f"{name} is at stage 'authored': {refusal}")
            UI.muted("  Ratified-but-authored is the contradictory record `otaman spec")
            UI.muted("  reconcile` reports — so this refuses rather than writing one.")
            UI.muted(f"  Fix: have a cto/approver run `otaman spec approve {name}`,")
            UI.muted("  then ratify if a ratification is still wanted.")
            return 2

    # HUMAN-DECISION: ratification bypasses the normal HITL approval, so it must
    # be a genuine human at a TTY — no agent-session bypass (D4).
    intent = f"Ratify change '{name}' as {by}"
    if advance_to_spec_approved:
        intent += " AND advance it to spec-approved (unblocks the dispatch gate)"
    if not safety.confirm_human_decision(f"{intent} (bypasses spec-approved HITL): {reason}"):
        UI.error("Ratification aborted — not confirmed by a human.")
        return 2

    from datetime import datetime, timezone

    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # ccha 1.1 — the ONE ratification write, shared with the console action so the
    # two cannot drift (`ratified_at` in particular: doctor and `spec status` read it
    # for the month count, and it is not part of core's stage floor).
    from otaman_cli.spec_ratify import ratification_fields

    data = read_openspec(d / ".openspec.yaml")
    try:
        updated = ratification_fields(data, name, by=by, reason=reason, at=at)
    except SpecLifecycleError as exc:
        UI.error(str(exc))
        return 1
    if advance_to_spec_approved and approver is not None:
        # Compose: the ratification markers, then the approver-gated advance.
        updated = apply_spec_approved(updated, approver)
    _write_openspec(d / ".openspec.yaml", updated)

    # Report the stage that was actually written. `apply_ratification` is a FLOOR,
    # not an assignment, so a change already past `approved` keeps its stage — the
    # old fixed "→ stage=approved" line became untrue the moment ratify went
    # monotonic, and a wrong-stage REPORT is the same class of lie as a
    # wrong-stage write.
    final_stage = updated.get("stage") or "unknown"
    UI.ok(f"Ratified {name!r} → stage={final_stage} (ratified)")
    if advance_to_spec_approved and approver is not None:
        UI.ok(f"Advanced the DISPATCH gate: authored → spec-approved (by {approver.name})")
        if not _has_human_roster(root):
            UI.muted(
                "  (founder-mode: no human-roster configured, so the ratifying human "
                "stood in as approver — add a roster to require the cto/approver hat)"
            )
    UI.kv("by", by)
    UI.kv("reason", reason)
    UI.kv("at", at)
    UI.muted("A rising ratification count is a process-health alarm (otaman spec status / doctor).")
    return 0


def _write_openspec(path: Path, data: dict) -> None:
    """Persist a change's .openspec.yaml (machine-owned key/value metadata), atomic."""
    import os
    import tempfile

    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


register(
    CommandSpec(
        name="spec",
        handler=cmd_spec,
        help=(
            "Spec lifecycle: status (surface) + gate (dispatch/archive/merge check) "
            "+ approve (mint spec-approved) + reconcile (contradictory records)"
        ),
    )
)
register(
    CommandSpec(
        name="ratify",
        handler=cmd_ratify,
        help="Human-only ratified approval of a change (HUMAN-DECISION, mandatory reason)",
    )
)
