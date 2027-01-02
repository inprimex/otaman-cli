"""`otaman propose` and `otaman team` — migrated from main.py.

Migrated together because both read `-d`/`--desc` from main()'s shared
flag loop and no other command does -- moving them as a pair lets that
flag drop out of the loop entirely (F021/F022) instead of being
duplicated in each module.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import otaman_cli  # for the installed package's own location
from otaman_cli import approval_link, sensitivity_class
from otaman_cli.bus_paths import _resolve_bus_paths
from otaman_cli.commands import CommandSpec, register, strip_flag_values, unknown_flags
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.ui import UI, C


def _help_requested(args: list[str]) -> bool:
    """True if `-h`/`--help` appears anywhere in args.

    `propose` and `team` turn their positional into content (the proposal
    title / the feature description) with no required flag to gate them, so a
    bare `--help` would otherwise be swallowed as the title and the verb would
    perform its side effect — a real `spec-change-request` on the bus, or a
    workflow orchestration — on a bogus "--help" value. Help must win over
    positional parsing here (post-mortem, Roman 2026-08-31).
    """
    return any(a in ("-h", "--help") for a in args)


def _parse_desc(args: list[str]) -> tuple[str, list[str]]:
    """Extract `-d`/`--desc VALUE` from args, returning (desc, remaining)."""
    desc = ""
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in ("-d", "--desc") and i + 1 < len(args):
            desc = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1
    return desc, positional


def _parse_authorizes(args: list[str]) -> tuple[list[str], list[str]]:
    """Pull `--authorizes VALUE` (repeatable) out of *args* (dae 2.2)."""
    values: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--authorizes" and i + 1 < len(args):
            values.append(args[i + 1])
            i += 2
            continue
        rest.append(args[i])
        i += 1
    return values, rest


def _parse_valued(args: list[str], flag: str) -> tuple[list[str], list[str]]:
    """Pull `<flag> VALUE` out of *args*. A missing value is ``""``."""
    values: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == flag:
            value = args[i + 1] if i + 1 < len(args) else ""
            values.append("" if value.startswith("-") else value)
            i += 2 if values[-1] else 1
            continue
        rest.append(args[i])
        i += 1
    return values, rest


def _revises_refusal(root: Path, revises: str, proposer: str) -> str:
    """Why *revises* cannot be filed, or ``""``. Core owns the rule."""
    try:
        from otaman_core.proposal_chain import RevisionError, first_request_stem
    except ImportError:
        return "this otaman-core cannot check the reference; update it and file again"
    try:
        first_request_stem(root, revises, proposer=proposer)
    except RevisionError as exc:
        return str(exc)
    return ""


def _confirm_class_change(inherited: str, value: str | None) -> bool:
    from otaman_cli.hitl.adapters import confirm_human_decision

    what = f"change it to {value}" if value else "drop it"
    return confirm_human_decision(
        f"The request being revised is marked {inherited}. About to {what}."
    ).approved


def _parse_sections(args: list[str]) -> tuple[dict[str, str], str | None, list[str]]:
    """Pull `--<section>` values and `--evidence-level` out of *args*.

    Every decision-grade section is fillable from the command line so the
    refusal below is answerable in one invocation — a refusal you cannot
    satisfy without hand-editing the file would just teach people to hand-edit
    the file (generated-artifact-quality 1.1).
    """
    from otaman_cli.scr_gate import scr_template

    template = scr_template()
    section_keys = template.SECTION_KEYS if template else ()

    sections: dict[str, str] = {}
    level: str | None = None
    rest: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        key = arg[2:] if arg.startswith("--") else ""
        if key in section_keys and i + 1 < len(args):
            sections[key] = args[i + 1]
            i += 2
        elif key in ("evidence-level", "evidence_level") and i + 1 < len(args):
            level = args[i + 1]
            i += 2
        else:
            rest.append(arg)
            i += 1
    return sections, level, rest


def _report_stage1(root: Path, body: str, title: str) -> None:
    """Show the proposer stage 1's score and findings, immediately (JTBD-57 1.3/D1).

    1.1 promised the lint "runs synchronously at propose-time (failures returned to
    the proposer immediately)". Core shipped the rule (#48) and then the SCR
    extractor that makes it callable on a real proposal (#106); this is the call. It
    prints AFTER the file is written and returns nothing, because D1 is
    comment-never-block: a 25/100 proposal still reaches the human's queue, and the
    person best placed to fix a thin Evidence section is the one who just wrote it,
    while they are still here.

    Never raises and never changes the exit code. A proposer whose `otaman propose`
    failed because the OPTIONAL gate could not run would have lost the thing they
    came to file.
    """
    try:
        from otaman_cli.platform_config import declared_repo_names
        from otaman_cli.spec_gate_surface import score_for_scr

        score = score_for_scr(
            body, subject=title, platform_repos=declared_repo_names(root), program_root=root
        )
    except Exception as exc:  # noqa: BLE001 - the gate is advisory; propose is not
        UI.muted(f"  (stage-1 gate did not run: {type(exc).__name__})")
        return
    if not score.scored:
        UI.muted(f"  stage-1 gate: {score.label}" + (f" — {score.error}" if score.error else ""))
        return
    # An ERROR finding never renders green, whatever the number: 75/100 with
    # `unknown-repo` is a proposal routed at a repo that does not exist, and a tier
    # label is not the whole truth about it.
    has_error = any(level == "error" for _, level, _ in score.findings)
    render = UI.warn if has_error or score.value < 75 else UI.ok
    render(f"Stage-1 gate: {score.label}")
    for code, level, message in score.findings:
        UI.muted(f"  {level}: {message} [{code}]")
    if score.findings:
        UI.muted("  The gate COMMENTS — this proposal is filed either way. Edit the")
        UI.muted("  message file to answer a finding before the human reads it.")
    print()


def _request_critique(root: Path, stem: str) -> None:
    """Ask for the Stage-2 critique of the proposal just filed, and say what happened.

    Advisory, like stage 1: it never raises and never changes the exit code. Every
    outcome is printed, because a critique nobody requested looks the same as one
    nobody has answered yet.
    """
    retry = f"python -m otaman_plugin.spec_critique_dispatch dispatch {root} {stem}"
    try:
        # Gated: an installed otaman-plugin older than the entry point lacks it.
        from otaman_plugin.spec_critique_dispatch import dispatch_critique
    except ImportError as exc:
        UI.warn(f"Stage-2 critique NOT requested: this otaman-plugin cannot dispatch it ({exc})")
        UI.muted("  The proposal is filed. Update otaman-plugin to have proposals critiqued.")
        print()
        return
    from otaman_cli import critic_layer

    # A plugin from before fresh sessions asks a running agent and says nothing
    # of the setting, so the proposer is told here.
    if critic_layer.settings(root)[0] and (problem := critic_layer.plugin_problem()):
        UI.warn(f"Critic sessions are on, but {problem}. Update otaman-plugin.")
    try:
        report = dispatch_critique(root, stem)
        status, text = report.status, report.render()
    except Exception as exc:  # noqa: BLE001 - the gate is advisory; propose is not
        UI.warn(f"Stage-2 critique NOT requested: {type(exc).__name__}: {exc}")
        UI.muted("  The proposal is filed. To request the critique once that is fixed:")
        UI.muted(f"  {retry}")
        print()
        return
    first, *rest = text.splitlines()
    render = UI.ok if status in ("dispatched", "already-dispatched") else UI.warn
    render(f"Stage-2 {first}")
    for line in rest:
        UI.muted(line)
    print()


#: Flags these two verbs accept. dfs 4.11 — anything else flag-shaped is refused
#: rather than collected as the description/title.
_DESC_VALUE_FLAGS: frozenset[str] = frozenset({"-d", "--desc", "--details"})
_TEAM_FLAGS: frozenset[str] = frozenset({"-d", "--desc", "--details", "--help", "-h"})
_PROPOSE_FLAGS: frozenset[str] = _TEAM_FLAGS | {
    "--authorizes",
    "--revises",
    "--sensitivity",
    "--drop-sensitivity",
}


def cmd_propose(args: list[str]) -> int:
    """Create a spec-change-request on the bus for human approval."""
    if _help_requested(args):
        UI.muted('Usage: otaman propose "add user pagination" [-d "Detailed description"]')
        UI.muted("       [--authorizes <class>[:<target>|<target>] ...]  (dae 2.2)")
        UI.muted("       [--revises <stem>]  the earlier request of yours this one revises")
        UI.muted("       [--sensitivity <class>]  only critics cleared for the class read it")
        UI.muted("       [--drop-sensitivity]  with --revises, remove the inherited class")
        UI.muted("                             (only human may change or drop a class)")
        return 0

    desc, args = _parse_desc(args)
    authorizes_values, args = _parse_authorizes(args)
    revises_values, args = _parse_valued(args, "--revises")
    class_values, args = _parse_valued(args, "--sensitivity")
    sections, evidence_level, args = _parse_sections(args)
    drop_class = "--drop-sensitivity" in args
    args = [a for a in args if a != "--drop-sensitivity"]

    # dfs 4.9 — 1.4 requires the refusal to NAME the unrecognised flag. Measured
    # 2026-12-26: `otaman propose --zzz` printed a bare header and exited 1, so a
    # mistyped section flag looked like a missing title.
    #
    # Checked on the REMAINDER rather than against a known-flag list, because this
    # verb's flags are DERIVED: `_parse_sections` accepts `--<section>` for every
    # key in core's `scr_template().SECTION_KEYS`, so a hardcoded set here would go
    # stale the moment core adds a section. The three parsers above consume what
    # they know and hand back what they do not — that remainder IS the unknown set,
    # which is why this needs no list to maintain.
    if refusal := unknown_flags(args, frozenset()):
        UI.error(f"Unknown flag(s) for `otaman propose`: {', '.join(refusal)}")
        UI.muted("Nothing was proposed. Section flags come from the SCR template —")
        UI.muted("`otaman propose --help` lists them.")
        return 2

    # dae 2.2 — the envelope is authored HERE, where the proposer knows what the
    # work needs, and validated before anything is written. A floor action
    # refuses naming the floor: the proposer has to know WHICH of the six they
    # touched, not merely that something was rejected.
    envelope = None
    if authorizes_values:
        from otaman_cli import envelope as envelope_mod

        envelope, envelope_error = envelope_mod.validate(authorizes_values)
        if envelope_error:
            UI.error("Refusing this proposal — the authorization envelope is invalid:")
            UI.muted(f"  {envelope_error}")
            UI.muted("")
            UI.muted("  An envelope is reviewed as part of spec-approval; it cannot")
            UI.muted("  carry an action the floor forbids, however scoped.")
            return 2

    if len(revises_values) > 1 or "" in revises_values:
        UI.error("`--revises` takes one message stem, once. Nothing was proposed.")
        return 2
    revises = revises_values[0] if revises_values else ""
    if len(class_values) > 1 or "" in class_values:
        UI.error("`--sensitivity` takes one class, once. Nothing was proposed.")
        return 2
    if drop_class and not revises:
        UI.error("`--drop-sensitivity` needs `--revises`: there is no class to drop.")
        UI.muted("  Nothing was proposed.")
        return 2

    if not args:
        UI.error("Title required")
        UI.muted('Usage: otaman propose "add user pagination" [-d "Detailed description"]')
        return 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    UI.header("Spec Change Request")

    title = " ".join(args)

    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")

    # Get agent: CWD→repo→owner → "human" (.agents/current-agent is RETIRED)
    agent = resolve_agent_identity(root) or "human"

    # Before anything is written: a wrong reference must not become a new proposal.
    if revises and (why := _revises_refusal(root, revises, agent)):
        UI.error(f"Refusing `--revises`: {why}")
        UI.muted("  Nothing was proposed.")
        return 2

    # Also before anything is written: core refuses a class the program does not
    # declare, and one a revision may not change.
    sensitivity, inherited, why = sensitivity_class.to_file(
        root,
        class_values[0] if class_values else "",
        sender=agent,
        revises=revises,
        drop=drop_class,
    )
    if why:
        UI.error(f"Refusing this sensitivity: {why}")
        UI.muted("  Nothing was proposed.")
        return 2
    # `agent` reads "human" when nobody is identified, and changing or dropping a
    # class widens who reads the proposal, so a person confirms it.
    if inherited and sensitivity != inherited and not _confirm_class_change(inherited, sensitivity):
        UI.error("Not confirmed. Nothing was proposed.")
        return 1

    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40]
    msg_id = f"{now_ts}-scr-{slug}"
    from otaman_cli.bus_stem_gate import bus_stem

    filename = bus_stem().build_filename(
        timestamp=now_ts, sender=agent, recipient="human", slug="spec-change-request"
    )

    active_dir, _ = _resolve_bus_paths(root)
    active_dir.mkdir(parents=True, exist_ok=True)
    (active_dir / "acks").mkdir(exist_ok=True)

    # ONE template, shared with the plugin's MCP propose path (1.1/1.2), and a
    # REFUSAL for sections left unfilled. 54 of 119 SCRs ever filed (45%) carried
    # TODO sections; the team-mode SCR was approved with three of four reading
    # TODO and produced two day-one implementation blockers. A section that
    # genuinely does not apply says `n/a because <reason>`, so the refusal never
    # forces invention — it only forbids silence.
    from otaman_cli.scr_gate import scr_template

    template = scr_template()

    if desc and "problem" not in sections:
        # `-d` predates the sections; treat it as the problem statement rather
        # than dropping what the caller already typed.
        sections["problem"] = desc
    if template is None:
        # An install whose core predates the shared template. Losing the gate is
        # recoverable; losing `propose` is not, and it would fail exactly when
        # someone is trying to report a problem. So: no template, no refusal —
        # fall back to the description as the body rather than refusing to file.
        body = f"## Subject: Spec change request: {title}\n\n{desc or ''}\n"
        ok, errors = True, []
    else:
        body = template.render(title, sections=sections, evidence_level=evidence_level)
        ok, errors = template.validate(body, evidence_level=evidence_level)
    if not ok:
        UI.error("Refusing to propose — this SCR is not decision-grade yet:")
        for err in errors:
            UI.muted(f"  - {err}")
        UI.muted("")
        UI.muted("  Every section is answerable from what you already know:")
        for section in template.SECTIONS:
            UI.muted(f"    --{section.key:<11} {section.heading}")
        UI.muted("  Optional: --evidence-level measured|reproduced|observed-once|inferred")
        return 1

    # dae 2.2 — the envelope travels WITH the proposal, so spec-agent carries it
    # into `.openspec.yaml` at authoring and the reviewer sees at approval time
    # exactly what was requested. Appended to the body rather than the
    # frontmatter: a reviewer reads the body, and an envelope nobody reads is
    # an envelope nobody reviewed.
    if envelope is not None:
        from otaman_cli import envelope as envelope_mod

        body = body.rstrip("\n") + "\n\n## Authorizes\n\n"
        body += "\n".join(envelope_mod.render_lines(envelope)) + "\n"

    revises_line = f"revises: {revises}\n" if revises else ""
    if sensitivity:
        revises_line += yaml.safe_dump({"sensitivity": sensitivity}, allow_unicode=True)
    content = f"""---
id: {msg_id}
from: {agent}
to: human
priority: high
type: spec-change-request
timestamp: {now_iso}
status: pending
{revises_line}---

{body}"""

    from otaman_cli.bus_write import BusMessageValidationError, write_message_exclusive

    # Never overwrite: two proposals in the same second must not clobber each
    # other (the stem is second-precision). The returned path carries any
    # collision suffix, so the blocked entry + report below stay consistent.
    # Validated before write (bus-writer-self-validation 1.2).
    try:
        filepath = write_message_exclusive(active_dir / filename, content, validate=True)
    except BusMessageValidationError as exc:
        UI.error("Refusing to propose — message failed self-validation:")
        for e in exc.errors:
            UI.muted(f"  - {e}")
        return 1

    # Record blocked task
    msg_stem = filepath.stem
    blocked_dir = root / ".agents" / "blocked"
    blocked_dir.mkdir(parents=True, exist_ok=True)
    blocked_file = blocked_dir / f"{agent}.md"
    blocked_entry = f"""
## Blocked: {title}
- **Proposal**: {msg_stem}
- **Blocked since**: {now_iso}
- **Depends on**: spec-change-approved + spec-change notification
- **Task to resume**: Implement feature after spec is committed
"""
    with open(blocked_file, "a", encoding="utf-8") as f:
        f.write(blocked_entry)

    # spec-gate-hardening 1.4 — enqueue a spec-approval-pending item for the human
    # so this SCR sits in their triage queue, and the proposing agent can surface
    # it in `otaman check` (its id == the filename stem; core validates the type).
    sap_stem = bus_stem().build_stem(
        timestamp=now_ts, sender=agent, recipient="human", slug="spec-approval-pending"
    )
    sap_content = (
        f"---\nid: {sap_stem}\nfrom: {agent}\nto: human\npriority: normal\n"
        f"type: spec-approval-pending\ntimestamp: {now_iso}\nstatus: pending\n---\n\n"
        f"## Subject: Approval pending: {title}\n\n"
        + approval_link.render_awaiting_scr(msg_stem, agent)
    )
    try:
        write_message_exclusive(active_dir / f"{sap_stem}.md", sap_content, validate=True)
    except BusMessageValidationError as exc:
        UI.warn(
            "spec-approval-pending item not enqueued (failed self-validation): "
            + "; ".join(exc.errors)
        )

    UI.ok(f"Created: {filepath.relative_to(root)}")
    UI.kv("From", UI.agent(agent))
    UI.kv("Type", "spec-change-request (pending human approval)", C.YELLOW)
    UI.kv("Blocked", str(blocked_file.relative_to(root)), C.YELLOW)
    if sensitivity:
        came = "" if class_values else f" (inherited from {revises})"
        UI.kv("Sensitivity", sensitivity + came)
    print()
    _report_stage1(root, body, title)
    _request_critique(root, msg_stem)
    UI.blocked("STOP: Do NOT implement features that depend on this spec change.")
    UI.action(f"Switch to other tasks. Run {C.BOLD}otaman check{C.RESET} to poll for approval.")
    print()
    UI.muted("A human must review and approve this via: otaman approve")
    UI.muted("Edit the message file to fill in details if needed.")
    return 0


def cmd_team(args: list[str]) -> int:
    """Orchestrate a cross-repo feature."""
    if _help_requested(args):
        UI.muted("Usage: otaman team <workflow-or-description> [-d details]")
        UI.muted("Examples:")
        UI.muted('  otaman team api-change -d "Add pagination to /users"')
        UI.muted('  otaman team "Add user authentication flow"')
        return 0
    # dfs 4.1/4.11 (spec-agent 20261225T231509, measured on installed v0.5.26):
    # a flag-shaped token was consumed as this verb's POSITIONAL, so an
    # unknown flag was never refused because the verb never saw a flag.
    if refusal := unknown_flags(strip_flag_values(args, _DESC_VALUE_FLAGS), _TEAM_FLAGS):
        UI.error(f"Unknown flag(s) for `otaman team`: {', '.join(refusal)}")
        UI.muted("Nothing was orchestrated. A flag-shaped token used to become the")
        UI.muted("FEATURE DESCRIPTION, so a typo named the work after the typo.")
        return 2

    desc, args = _parse_desc(args)

    UI.header("Otaman Team Orchestration")

    if not args:
        UI.error("Feature description required")
        UI.muted("Usage: otaman team <workflow-or-description> [-d details]")
        UI.muted("Examples:")
        UI.muted('  otaman team api-change -d "Add pagination to /users"')
        UI.muted('  otaman team "Add user authentication flow"')
        return 1

    feature = " ".join(args)
    UI.kv("Feature", feature, C.BOLD)
    if desc:
        UI.kv("Details", desc)

    # Check for workflow template. Resolved against otaman_cli.main's file
    # location (not this module's __file__) -- the otaman CLI package is
    # part of the plugin checkout, and main.py is the stable entrypoint
    # file this has always been pinned against.
    plugin_root = Path(otaman_cli.__file__).resolve().parent.parent
    template_path = plugin_root / "references" / "workflows" / f"{feature}.md"
    if template_path.exists():
        UI.kv("Template", f"{C.GREEN}found{C.RESET} ({feature}.md)")
    else:
        UI.kv("Template", "custom (no standard workflow template)")

    UI.subheader("To orchestrate this feature:")
    UI.action(f"Use {C.GREEN}/otaman:team {feature}{C.RESET} in Claude Code")
    UI.muted("It will decompose into tasks, assign to agents via bus, and track progress.")
    return 0


register(
    CommandSpec(
        name="propose", handler=cmd_propose, help="Propose a spec change (pending human approval)"
    )
)
register(
    CommandSpec(
        name="team", handler=cmd_team, help="Orchestrate a cross-repo feature (decompose + assign)"
    )
)
