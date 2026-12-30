"""`otaman send`/`read`/`ack`/`assign` — migrated from main.py.

MESSAGE_TYPES and _OUTCOME_SUBJECT_RE were send-exclusive; _status_hook_after_ack
and _parse_task_and_change_from_body were ack-exclusive; _write_spec_owner
was assign-exclusive (its read/write pair partner, _read_spec_owner, already
lives in commands/complete.py) -- all moved here with their commands.

_read_platform_specs_path stays in main.py: _write_spec_owner needs it, and
so does commands/complete.py's _read_spec_owner, so it's a genuinely shared
utility, not exclusive to any one migrated command.
"""

from __future__ import annotations

import re
from pathlib import Path

# `subject_refusal` and its threshold come from core, which is the rule's single
# home as of core a43e3d0. cli implemented it first (#349) and plugin implemented
# it again for the MCP transport (#155); two implementations of one rule is the
# two-consumer case, so core adopted it verbatim — thresholds and wording
# included — and both consume it (home agreed 20261225T153911). The local copy is
# DELETED rather than left beside core's: a second implementation cannot drift
# from a rule it no longer has. The remedy text stays at the call site, where it
# belongs — core states WHY a subject is refused, cli says what to type instead.
from otaman_core.validate_message import (
    PRIVILEGED_TYPES,
    VALID_TYPES,
)
from otaman_core.validate_message import (
    subject_refusal as _subject_refusal,
)

from otaman_cli.bus_paths import _resolve_bus_paths
from otaman_cli.bus_write import BusMessageValidationError, write_message_exclusive
from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.platform_config import _read_platform_specs_path
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI, C

# The types a person/agent may hand-send. SINGLE HOME: core owns the split and cli
# imports it (spec-agent ruling 20261003T083552, core #124). cli used to keep its own
# narrower copy, and it drifted — `decision-required` was valid in core, absent here, and
# `cmd_send` hard-rejects an unregistered type, so the emit the orchestration rules make a
# DUTY before blocking exited 2. Three agents hit it following the rule (spec-agent 05:36,
# plugin 07:49 while blocked, and the measurement in cli #278) and each silently
# downgraded to `question`, which is the invisible halt the duty exists to prevent.
#
# The derivation core publishes is VALID_TYPES - PRIVILEGED_TYPES - MACHINE_EMITTED_TYPES:
# privileged types assert a human decision (`otaman approve`'s TTY gate owns those, see
# the PRIVILEGED_TYPES check in cmd_send), and machine-emitted types are written by a verb
# or a daemon that owns the payload.
#
# The fallback matters as much as the import. On a core predating #124 cli derives the
# fail-safe SUPERSET rather than carrying a second copy of the classification: an
# unclassified type is offered rather than refused. That is core's own ruled direction —
# the failure modes are asymmetric, a forgotten hand-sendable type is an invisible halt
# while a forgotten machine type is at most one odd message machinery ignores — and it
# means the original defect cannot recur on ANY core version, old or new.
try:
    from otaman_core.validate_message import HAND_SENDABLE_TYPES as MESSAGE_TYPES
except ImportError:  # pragma: no cover - exercised by test_send_types_have_one_home
    MESSAGE_TYPES: frozenset[str] = frozenset(VALID_TYPES) - PRIVILEGED_TYPES

#: The frontmatter keys a `decision-required` must carry, and what each answers.
#: core enforces their PRESENCE (`_DECISION_REQUIRED_FIELDS`); the flags exist here
#: so an agent can actually write them, and the refusal below names all three at once
#: rather than letting core reject the send one field at a time.
DECISION_REQUIRED_FLAGS: dict[str, str] = {
    "decision": "the decision needed, in one line",
    "blocks": "the task/change it blocks",
    "unblock-condition": "what would let you continue",
}

_PRIVILEGED_TYPE_HINTS: dict[str, str] = {
    "spec-change-approved": "Use `otaman approve approve <stem>` instead.",
    "spec-change-rejected": "Use `otaman approve reject <stem>` instead.",
    "emergency-halt": "Use `otaman emergency-halt` instead.",
    "human-decision": "Use `otaman hitl take <stem>` instead.",
}

# outcome-proposal-routing task 3.2 — subject-line keywords that suggest
# the operator probably meant `--type outcome-proposal` instead of the
# default `--type info`.
_OUTCOME_SUBJECT_RE = re.compile(r"outcome|proposal|business impact", re.IGNORECASE)


def cmd_send(args: list[str]) -> int:
    """Send a bus message to another agent (mirrors otaman_send MCP tool).

    Usage:
      otaman send <to> --subject "..." --body "..." [--type TYPE] [--priority P]

    `to` is the recipient agent name, "all" for broadcast, or "human".
    """
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman send <to> --subject S --body B")
        UI.muted("  --body - reads stdin. --cc <agent> is repeatable.")
        return 0

    from otaman_cli import acting_guard

    rc = acting_guard.enforce("send")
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
    parser = argparse.ArgumentParser(prog="otaman send", add_help=False)
    parser.add_argument("to", nargs="?")
    parser.add_argument("--subject", required=False)
    parser.add_argument("--body", required=False, help="the body; '-' reads stdin")
    parser.add_argument("--type", dest="msg_type", default="info")
    parser.add_argument("--priority", default="normal")
    parser.add_argument("--from", dest="explicit_from")
    parser.add_argument(
        "--cc",
        action="append",
        default=None,
        metavar="AGENT",
        help="add a CC recipient; repeat for multiple (bus-cc-routing task 2.1)",
    )
    # task-sequencing-contract (JTBD-67/D6) — sequencing frontmatter for
    # multi-step work items; task-assignment only, travels with the body's
    # coordination sections (validated below).
    parser.add_argument("--sequence-id", dest="sequence_id", default=None)
    parser.add_argument("--step", dest="seq_step", default=None, metavar="N/M")
    parser.add_argument(
        "--depends-on", dest="depends_on", action="append", default=None, metavar="STEP-OR-ID"
    )
    parser.add_argument("--stop-at", dest="stop_at", default=None)
    # delivery-authorization-envelope 1.1 — the decision-required triple. core
    # REQUIRES all three on that type, so without flags every such send failed
    # validation even once the type was registered.
    # ccha 1.2 — link a reply to the message it answers. `response_contract`
    # ALREADY reads this key (`has_outbound_reply` matches on it) and
    # `hitl/messages.py` writes it, but the general send path could not — so a
    # console answer to a decision-required reached the agent UNLINKED and that
    # existing reader could never match it. A reader with no writer, which is the
    # inverse of the gap measured in #286.
    parser.add_argument("--in-reply-to", dest="in_reply_to", default=None, metavar="STEM")
    parser.add_argument("--decision", dest="decision", default=None)
    parser.add_argument("--blocks", dest="blocks", default=None)
    parser.add_argument(
        "--unblock-condition", dest="unblock_condition", default=None, metavar="TEXT"
    )
    try:
        ns = parser.parse_args(args)
    except SystemExit:
        UI.muted(
            'Usage: otaman send <to> --subject "..." --body "..."|- '
            "[--type info|question|task-assignment|...] [--priority low|normal|high|urgent]"
        )
        return 2

    # `--body -` reads stdin, matching `otaman knowledge add --body -`. The two
    # sibling verbs disagreed on the same flag: `knowledge add` has read stdin from
    # `-` since it shipped, and `send` took it as LITERAL content — so a heredoc body
    # delivered a message whose entire text was one hyphen, with `[+] Sent` and exit
    # 0 (bridge-agent 20261223T132203; live instance
    # 20261223T125129-bridge-agent-to-plugin-agent-declare-program-processes-...,
    # which cost the recipient a round trip and a misdiagnosis).
    #
    # Fixing it as stdin support rather than as a refusal removes the CLASS: a
    # heredoc is the natural form for anything longer than a sentence, which most
    # task-assignments are, and the operator who learned `-` from `knowledge add` is
    # not wrong about otaman, only about which verb they are in. bridge-agent ranked
    # the three options and this was their first, for the same reason.
    if ns.body == "-":
        import sys

        ns.body = sys.stdin.read()

    if not ns.to or not ns.subject or not ns.body:
        UI.error("send requires <to>, --subject, and --body")
        UI.muted(
            'Usage: otaman send <to> --subject "..." --body "..." [--type ...] [--priority ...]'
        )
        return 2

    # Refused BEFORE anything is written: the damage from this class is the command
    # that already ran in the shell, but a message whose stem carries another
    # command's output is unciteable and misleading for ever after.
    if refusal := _subject_refusal(ns.subject):
        UI.error(f"Refusing to send — {refusal}")
        UI.muted("")
        UI.muted("  Use SINGLE quotes for a subject containing a backtick:")
        UI.muted("    otaman send <to> --subject 'see `otaman check`' --body ...")
        UI.muted("  Or drop the backticks. `$(...)` substitutes identically, so")
        UI.muted("  single-quote that too. For long or multi-line text, that is the")
        UI.muted('  BODY: `--body -` reads stdin, or --body "$(cat file)".')
        UI.muted("")
        # The honest half, and the reason it is the LAST thing printed. "Nothing
        # was sent" is true of the message and false of the shell: bash evaluates
        # the substitution before otaman is executed at all, so by the time this
        # branch runs the command has already completed. Ending on "nothing was
        # sent" alone reads as "no harm done", and in this program's history the
        # harm was in the shell every time — a stray `otaman scan` that left an
        # otaman folder inside otaman-cli, a stray `git pull`, a stray
        # `otaman init`. The bus record is the only thing a refusal here can
        # protect, and saying so is what turns a retry into a check.
        UI.muted("  Nothing was sent — but the substituted command ALREADY RAN.")
        UI.muted("  bash evaluates it before otaman is executed at all, so this")
        UI.muted("  refusal can only stop the bus record, never the command. If it")
        UI.muted("  was anything that writes, check what it did before you retry.")
        return 2

    # F012 — privileged types assert a human decision; forging one defeats
    # the platform's HITL guarantee.  Reject them from the general send path
    # entirely, with a pointer to the dedicated, TTY-gated command that can
    # actually produce them — checked BEFORE the general registry lookup
    # below so the error is directed, not a generic "unknown type".
    if ns.msg_type in PRIVILEGED_TYPES:
        UI.error(
            f"'{ns.msg_type}' is a privileged message type and cannot be sent via `otaman send`."
        )
        UI.muted(
            "  "
            + _PRIVILEGED_TYPE_HINTS.get(
                ns.msg_type,
                "This type asserts a human decision and requires a dedicated command.",
            )
        )
        return 2

    # generated-artifact-quality 1.1, second entrance. The refusal lives on
    # `otaman propose`, but `otaman send --type spec-change-request` writes a
    # body directly and sailed past it — a TODO-bodied SCR landed on the bus
    # with exit 0. plugin-agent found the identical hole on the MCP side and is
    # closing both of theirs; closing one door per transport is how the two
    # diverged to begin with. Narrower than the propose-path check on purpose:
    # a legacy-shaped body with real content passes (see `is_hollow`).
    if ns.msg_type == "spec-change-request":
        from otaman_cli.scr_gate import scr_template

        template = scr_template()
        # No template (a core predating it) → no gate. A hollow SCR getting
        # through is worse than nothing; `send` refusing outright is worse still.
        hollow, why = template.is_hollow(ns.body or "") if template else (False, "")
        if hollow:
            UI.error(f"Refusing to send a hollow spec-change-request — {why}.")
            UI.muted("  An SCR is a decision request, not a research assignment.")
            UI.muted("  Answer each section, or write 'n/a because <reason>':")
            for section in template.SECTIONS:
                UI.muted(f"    ### {section.heading}")
            UI.muted("  Or use `otaman propose`, which builds the template for you.")
            return 2

    # outcome-proposal-routing task 3.1 — validate message type against the
    # registry.  Unknown types are rejected outright (typo guard); the
    # spec-listed types are accepted.
    if ns.msg_type not in MESSAGE_TYPES:
        UI.error(f"Unknown message type {ns.msg_type!r}.")
        UI.muted("  Allowed types: " + ", ".join(sorted(MESSAGE_TYPES)))
        return 2

    # outcome-proposal-routing task 3.2 — subject-pattern nudge.  When
    # --type info is used with a subject that looks like an outcome
    # statement, emit a non-blocking warning suggesting --type
    # outcome-proposal.  Do NOT block the send.
    if ns.msg_type == "info" and _OUTCOME_SUBJECT_RE.search(ns.subject or ""):
        UI.warn(
            "Subject looks like an outcome/proposal — consider "
            "`--type outcome-proposal` so strategic agents (CPO, cofounder) "
            "are auto-CC'd via routing rules."
        )

    # shared-contracts (conformance-2026-09 D5) — task-complete is a
    # point-to-point signal to the assigner, not a fleet announcement.
    # Broadcasting it to `all` floods every agent's bus; warn (do NOT block)
    # and point at targeted routing.
    if ns.msg_type == "task-complete" and ns.to == "all":
        UI.warn(
            "task-complete should not broadcast; use targeted routing "
            "(send it to the assigner, or let `otaman complete` route it)."
        )

    # task-sequencing-contract — validate the sequencing half before any
    # resolution work. Fields are a task-assignment contract; sections and
    # frontmatter are refused apart (Roman's review).
    from otaman_cli.sequencing import validate_sequencing

    seq_fields = {
        "sequence-id": ns.sequence_id,
        "step": ns.seq_step,
        "depends-on": ns.depends_on,
        "stop-at": ns.stop_at,
    }
    seq_supplied = any(v not in (None, "", []) for v in seq_fields.values())
    if seq_supplied and ns.msg_type != "task-assignment":
        UI.error(
            "Sequencing frontmatter (--sequence-id/--step/--depends-on/--stop-at) "
            "is a task-assignment contract — not valid with --type "
            f"{ns.msg_type!r}."
        )
        return 2
    if ns.msg_type == "task-assignment":
        seq_errors = validate_sequencing(seq_fields, ns.body or "")
        if seq_errors:
            UI.error("Sequencing contract violation(s):")
            for e in seq_errors:
                UI.muted(f"  - {e}")
            return 2

    # delivery-authorization-envelope 1.1 — the decision-required triple, refused
    # HERE and named in full. core rejects a send missing any of them, but its error
    # arrives per-field after the write is attempted; an agent emitting under the
    # never-block-silently duty should be told the whole shape at once, because the
    # alternative to a clean refusal is the silent freeze the type exists to replace.
    decision_fields = {
        "decision": ns.decision,
        "blocks": ns.blocks,
        "unblock-condition": ns.unblock_condition,
    }
    decision_supplied = any(v not in (None, "") for v in decision_fields.values())
    if ns.msg_type == "decision-required":
        missing = [k for k, v in decision_fields.items() if not (v or "").strip()]
        if missing:
            UI.error("decision-required must carry " + ", ".join(f"--{k}" for k in missing) + ".")
            for key, what in DECISION_REQUIRED_FLAGS.items():
                UI.muted(f"  --{key:18s} {what}")
            UI.muted(
                "  A bare 'I am blocked' with no decision, no blocked work and no "
                "unblock condition is the silent freeze this type replaces."
            )
            return 2
    elif decision_supplied:
        UI.error(
            "--decision/--blocks/--unblock-condition are a decision-required "
            f"contract — not valid with --type {ns.msg_type!r}."
        )
        return 2

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    agent = resolve_agent_identity(root, explicit=ns.explicit_from)
    if not agent:
        UI.error("Agent identity could not be resolved.")
        UI.muted(
            "  Sources tried: OTAMAN_AGENT env, .otaman agent: field (CWD walk), "
            ".agents/current-agent"
        )
        UI.muted(
            "  Fix: set OTAMAN_AGENT env var, or run 'otaman init --update' "
            "to write per-repo .otaman files"
        )
        UI.muted("Tip: run from inside a managed repo, or pass --from <agent>")
        return 1

    # single-bus-per-program tasks 2.1-2.3 — parse the target through the
    # core URI layer when the declared org layout is derivable. Bare names
    # keep their exact legacy behavior (including outside the CE layout,
    # where ctx is None and no URI fields are emitted).
    from otaman_core.bus.uri import BusUriError
    from otaman_core.bus.uri import parse as _parse_bus_uri

    from otaman_cli.bus_target import (
        BoundaryError,
        CrossOrgError,
        TargetResolutionError,
        derive_local_context,
        envelope_uri_fields,
        resolve_cross_program_delivery,
    )

    # A multi-recipient `to` reaches NOBODY, and says it worked. `otaman check`
    # matches `-to-<agent>-` in the stem, so a comma-joined recipient produces
    # `-to-runner-agent,` and `, web-agent-` — neither agent's filter hits, and
    # the sender is told "Sent". That is the same loss notify-change-fanout
    # ended in August; the `send` door stayed open, and deploy-agent found the
    # residue of it on the live bus (20260921T225111).
    #
    # Refused rather than split: `--cc` already means "several recipients", and
    # silently reinterpreting one spelling as the other is a second way to say
    # the same thing. `otaman://` targets legitimately carry `/` and are not
    # separators, so only the separator characters are rejected.
    bad_sep = next((c for c in (",", ";") if c in ns.to), None)
    if bad_sep is None and " " in ns.to.strip():
        bad_sep = "a space"
    if bad_sep is not None:
        UI.error(
            f"Refusing to send — {ns.to!r} looks like several recipients "
            f"({bad_sep} in the address)."
        )
        UI.muted("  A message addressed this way reaches NEITHER agent:")
        UI.muted("  `otaman check` matches `-to-<agent>-` and the filename would match no one.")
        UI.muted("  Send to one agent and add the rest with --cc:")
        UI.muted(f"    otaman send {ns.to.replace(',', ' ').split()[0]} --cc <other> ...")
        return 2

    ctx = derive_local_context(root)
    target_uri = None
    to_agent = ns.to
    is_cross_program = False
    if ctx is not None:
        try:
            target_uri = _parse_bus_uri(ns.to, local_org=ctx.org, local_program=ctx.program)
        except BusUriError as exc:
            if ns.to.startswith("otaman://") or "@" in ns.to:
                UI.error(f"Invalid target address: {exc}")
                return 2
            # Bare name the slug grammar rejects (legacy edge): keep exact
            # current behavior, just without canonical-URI envelope fields.
            target_uri = None
        else:
            to_agent = target_uri.agent
            is_cross_program = target_uri.is_cross_program(ctx.org, ctx.program)
    elif ns.to.startswith("otaman://") or "@" in ns.to:
        UI.error(
            "Cross-program targets require the declared org layout "
            "(orgs/<org>/programs/<program>/...) — could not derive the local "
            "org/program from this project's location."
        )
        return 1

    target_root = root
    if is_cross_program and target_uri is not None and ctx is not None:
        try:
            target_root = resolve_cross_program_delivery(
                ctx,
                target_program=target_uri.program,
                target_org=target_uri.org,
                sender_agent=agent,
                msg_type=ns.msg_type,
            )
        except CrossOrgError as exc:
            UI.error(str(exc))
            return 1
        except (TargetResolutionError, BoundaryError) as exc:
            UI.error(f"Cross-program send refused: {exc}")
            return 1

    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    ts = now.strftime("%Y%m%dT%H%M%S")
    ts_iso = now.isoformat()
    from otaman_cli.bus_stem_gate import bus_stem

    _stem_api = bus_stem()
    slug = _stem_api.slugify(ns.subject, max_len=40)
    # B2: the message id must equal the unique filename stem. The old
    # `{ts}-{agent[:8]}` was second-resolution AND truncated, so distinct
    # messages collided (agent-pmeets-{infra,worker,…} all → 'agent-pm') and
    # `otaman ack` — which keys on the id — matched the wrong file. The
    # route-carrying stem is unique per recipient+subject; a same-second
    # same-route collision gets a suffix on write, patched into the id below.
    filename_stem = _stem_api.build_stem(timestamp=ts, sender=agent, recipient=to_agent, slug=slug)
    filename = f"{filename_stem}.md"

    # cli-send-cc-fanout-parity (tasks 1.1-1.5) — compute the effective CC
    # list as the union of explicit --cc and routing-rule-derived CC, then
    # write per-recipient copies after the primary.  Ported from
    # bus_server.py:157-283 so cmd_send and the MCP otaman_send produce
    # byte-identical on-disk files.
    from otaman_cli.cc_fanout import (
        cc_copy_filename,
        compute_effective_cc,
        inject_x_cc,
        load_routing_rules,
    )

    # Cross-program: the sender's routing rules govern the sender's bus,
    # not the target's — auto-CC does not fan out across the boundary.
    # Explicit --cc recipients are target-program-scoped copies.
    routing_rules = [] if is_cross_program else load_routing_rules(root)
    # Strip + drop empties from --cc values (a UX nicety; the ported
    # compute_effective_cc preserves whitespace-only entries because
    # bus_server.py:227 doesn't strip).  cmd_send historically stripped
    # so keep that behavior at the CLI boundary.  Also split each value on
    # commas (landing-agent bug 20260817T115426: `--cc a,b` used to write a
    # CC copy addressed to the literal recipient 'a,b').
    stripped_cc = [
        part.strip()
        for c in (ns.cc or [])
        if isinstance(c, str)
        for part in c.split(",")
        if part.strip()
    ]
    effective_cc = compute_effective_cc(
        to=to_agent,
        priority=ns.priority,
        explicit_cc=stripped_cc,
        routing_rules=routing_rules,
        msg_type=ns.msg_type,
    )

    from otaman_core.validate_message import NON_AGENT_RECIPIENTS, load_known_agents

    known_agents = load_known_agents(target_root)
    # The sender did not write the routing rules, so a rule that names an agent this
    # program does not have must not cost them the message. A name they typed in --cc
    # is still refused by the validator below.
    absent = [
        name
        for name in effective_cc
        if known_agents
        and name not in known_agents
        and name not in NON_AGENT_RECIPIENTS
        and name not in stripped_cc
    ]
    if absent:
        effective_cc = [name for name in effective_cc if name not in absent]
        UI.warn(
            f"No copy sent to {', '.join(absent)}: named in bus.routing_rules of "
            "platform.yaml, but this program has no such agent."
        )

    # Schema-v2 projection fields (single-bus-per-program 2.1): `from`/`to`
    # keep the bare-name convention every consumer keys on; the canonical
    # URIs travel in from-uri/to-uri with from_org/to_org projected.
    uri_lines = ""
    if ctx is not None and target_uri is not None:
        fields = envelope_uri_fields(ctx, sender_agent=agent, to_uri=target_uri)
        uri_lines = "".join(f"{k}: {v}\n" for k, v in fields.items())

    from otaman_cli.sequencing import render_frontmatter_lines

    seq_lines = render_frontmatter_lines(seq_fields) if seq_supplied else ""
    # Quoted: a decision line routinely contains a colon ("merge or delegate: #74"),
    # which unquoted YAML reads as a mapping and the validator then sees as a missing
    # field. The console reads `blocks` for its row annotation (dae 1.2).
    decision_lines = (
        "".join(
            f'{key}: "{str(value).replace(chr(34), chr(39))}"\n'
            for key, value in decision_fields.items()
            if (value or "").strip()
        )
        if ns.msg_type == "decision-required"
        else ""
    )
    # Quoted like the decision lines: a stem is colon-free today, but an unquoted
    # value that later grows a colon reads as a mapping and the validator then
    # reports a missing field rather than a malformed one.
    reply_line = (
        f'in-reply-to: "{str(ns.in_reply_to).strip()}"\n' if (ns.in_reply_to or "").strip() else ""
    )
    cc_line = f"cc: [{', '.join(effective_cc)}]\n" if effective_cc else ""
    content = (
        f"---\n"
        f"id: {filename_stem}\n"
        f"from: {agent}\n"
        f"to: {to_agent}\n"
        f"{cc_line}"
        f"{uri_lines}"
        f"{seq_lines}"
        f"{reply_line}"
        f"{decision_lines}"
        f"priority: {ns.priority}\n"
        f"type: {ns.msg_type}\n"
        f"timestamp: {ts_iso}\n"
        f"status: pending\n"
        f"---\n"
        f"\n"
        f"## Subject: {ns.subject}\n"
        f"\n"
        f"{ns.body}\n"
    )

    # Cross-program delivery writes into the TARGET program's own bus
    # (ack lifecycle owned by the recipient there); local sends unchanged.
    active_dir, _acks_dir = _resolve_bus_paths(target_root)
    active_dir.mkdir(parents=True, exist_ok=True)
    # Never overwrite: same-second sends on the same route share a stem; the
    # returned path carries any collision suffix (propose-hardening). The write is
    # validated first (bus-writer-self-validation 1.2) — nothing is written if the
    # message would fail the validator. known_agents enables the recipient-in-
    # registry check (identity-divergence D2): a send to an agent absent from
    # agents.yaml is refused here rather than sitting undelivered. Per the bwsv
    # ruling, a non-broadcast type sent `to: all` is now hard-refused (warn+allow
    # retired; use `announce` for a legit fleet notification).
    try:
        msg_path = write_message_exclusive(
            active_dir / filename, content, validate=True, known_agents=known_agents
        )
    except BusMessageValidationError as exc:
        UI.error("Refusing to send — message failed self-validation:")
        for e in exc.errors:
            UI.muted(f"  - {e}")
        return 1
    # Keep id == the actual unique stem even when a same-second same-route
    # collision forced a `-N` suffix on the written file (B2 collision-proofing).
    if msg_path.stem != filename_stem:
        content = content.replace(f"id: {filename_stem}\n", f"id: {msg_path.stem}\n", 1)
        msg_path.write_text(content, encoding="utf-8")

    # Per-CC copies (task 1.5): one extra file per effective_cc recipient,
    # frontmatter augmented with `x-cc: true`.  Stem includes the recipient
    # so each agent's `otaman check` glob picks up its copy.
    cc_copy_paths: list[Path] = []
    if effective_cc:
        # inject_x_cc carries the PRIMARY's id; each CC copy is its own file, so
        # its id must equal ITS OWN stem, not the primary's (F1 — ids unique per
        # written file, EQUAL to the file's stem, including under CC fan-out).
        cc_base = inject_x_cc(content)
        primary_id = msg_path.stem  # the id currently embedded in `content`
        for recipient in effective_cc:
            cc_fname = cc_copy_filename(
                timestamp=ts,
                from_agent=agent,
                cc_recipient=recipient,
                slug=slug,
            )
            cc_stem = cc_fname[:-3]  # drop .md
            cc_content = cc_base.replace(f"id: {primary_id}\n", f"id: {cc_stem}\n", 1)
            cc_path = write_message_exclusive(
                active_dir / cc_fname, cc_content, validate=True, known_agents=known_agents
            )
            if cc_path.stem != cc_stem:  # same-second collision suffix → keep id == stem
                cc_content = cc_content.replace(f"id: {cc_stem}\n", f"id: {cc_path.stem}\n", 1)
                cc_path.write_text(cc_content, encoding="utf-8")
            cc_copy_paths.append(cc_path)

    UI.ok(f"Sent: {filename}")
    UI.kv("  From", agent)
    UI.kv("  To", str(target_uri) if is_cross_program and target_uri else to_agent)
    if effective_cc:
        UI.kv("  CC", ", ".join(effective_cc))
    UI.kv("  Type", ns.msg_type)
    UI.kv("  Priority", ns.priority)

    def _display(p: Path) -> str:
        try:
            return str(p.relative_to(target_root if is_cross_program else root))
        except ValueError:
            return str(p)

    if is_cross_program and target_uri is not None:
        UI.muted(f"  Delivered into program '{target_uri.program}' bus: {_display(msg_path)}")
    else:
        UI.muted(f"  Path: {_display(msg_path)}")
    if cc_copy_paths:
        UI.muted(f"  CC copies: {len(cc_copy_paths)} written (x-cc: true)")
        for p in cc_copy_paths:
            UI.muted(f"    {_display(p)}")
    return 0


def cmd_read(args: list[str]) -> int:
    """Read the full content of a specific bus message.

    Usage:
      otaman read <message-stem>

    The <message-stem> is the filename without .md (as shown in
    `otaman check` output). Substring match accepted when unambiguous.
    Searches active/ first, then archive/YYYY-MM/.
    """
    # dfs 1.1/1.4. Escaped every guard built on 2026-12-25: the 72-verb sweep
    # matches only "Unknown ... action ... --help", the pair guards cover verbs
    # WITH actions, and the write/prompt arms never fire because this verb does
    # neither. Found 2026-12-26 by sweeping for verbs that ECHO the token back
    # as a consumed value instead of answering it.
    # `otaman read --help` reported "Message not found: --help".
    if wants_help(args):
        UI.info("Usage: otaman read <message-stem>")
        UI.muted("  The stem is the filename without .md, as `otaman check` prints it.")
        UI.muted("  A unique substring is accepted. Searches active/ then archive/.")
        return 0

    if not args:
        UI.error("read requires a message stem")
        UI.muted("Usage: otaman read <message-stem>")
        UI.muted("Tip: get the stem from `otaman check` output")
        return 2

    stem = args[0]
    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    active_dir, _acks_dir = _resolve_bus_paths(root)

    # 1. Exact match in active/
    candidate = active_dir / f"{stem}.md"
    if candidate.is_file():
        msg_file = candidate
    else:
        # 2. Substring match in active/
        matches = list(active_dir.glob(f"*{stem}*.md"))
        if not matches:
            # 2b. Token-based fallback: agents sometimes pass partial stems
            # like "20260426T15164601-tasks-gitlab-cicd-pipeline" when the
            # legacy: real file may have -maestro-to-backend-agent- in the middle. Match
            # each dash-separated token with wildcards between them.
            tokens = [tok for tok in stem.split("-") if tok]
            if len(tokens) >= 2:
                pattern = "*" + "*".join(tokens) + "*.md"
                matches = list(active_dir.glob(pattern))
        if len(matches) == 1:
            msg_file = matches[0]
        elif len(matches) > 1:
            UI.error(f"Ambiguous stem '{stem}'. Matches:")
            for m in matches[:5]:
                UI.muted(f"  - {m.stem}")
            if len(matches) > 5:
                UI.muted(f"  ... and {len(matches) - 5} more")
            return 1
        else:
            # 3. Try archive/YYYY-MM/
            archive_root = active_dir.parent / "archive"
            archive_matches: list[Path] = []
            if archive_root.is_dir():
                for month_dir in archive_root.iterdir():
                    if month_dir.is_dir():
                        archive_matches.extend(month_dir.glob(f"*{stem}*.md"))
            if len(archive_matches) == 1:
                msg_file = archive_matches[0]
                UI.muted(f"  (found in archive: {msg_file.parent.name})")
            elif len(archive_matches) > 1:
                UI.error(f"Ambiguous in archive: {[m.stem for m in archive_matches[:5]]}")
                return 1
            else:
                UI.error(f"Message not found: {stem}")
                UI.muted(f"  Searched: {active_dir.relative_to(root)} + archive/*/")
                return 1

    # task-sequencing-contract 1.2 — surface stop-at prominently BEFORE the
    # content: the stop state is the single most action-relevant line of a
    # sequenced assignment (stop-at is honored over initiative).
    content = msg_file.read_text(encoding="utf-8")
    from otaman_cli.sequencing import waiting_annotation as _seq_waiting

    fm_match = re.match(r"^---\n(.+?)\n---", content, re.DOTALL)
    if fm_match:
        try:
            import yaml as _yaml

            fm = _yaml.safe_load(fm_match.group(1))
        except Exception:
            fm = None
        if isinstance(fm, dict) and fm.get("stop-at"):
            UI.header("STOP-AT")
            UI.warn(str(fm["stop-at"]))
            waiting = _seq_waiting(fm, content[fm_match.end() :])
            if waiting:
                UI.muted(f"  ({waiting})")
            print()

    # A lost body is WORSE than an absent message: the subject survives, so the
    # reader gets something that looks complete. Say so BEFORE the content, for
    # the same reason STOP-AT is surfaced first — by the time they have scrolled
    # past a hyphen they have already formed an impression.
    from otaman_cli.bus_body_loss import body_loss

    if loss := body_loss(content):
        verdict, why = loss
        UI.error(verdict)
        UI.muted(f"  {why}")
        print()

    # Print the full message content as-is (frontmatter + body)
    print(content)
    return 0


def _ack_is_resolved(acks_dir, stem: str, agent: str) -> bool:
    """Has *agent* already acked *stem* as `resolved`?

    Used only to break a disambiguation tie: a message this agent already
    closed is not the one they are trying to close now.
    """
    ack = acks_dir / f"{stem}.{agent}.ack"
    try:
        return ack.is_file() and ack.read_text(encoding="utf-8").strip() == "resolved"
    except OSError:
        return False


_ACK_FLAGS = frozenset({"--read", "--resolved"})


def cmd_ack(args: list[str]) -> int:
    """Acknowledge a bus message for the current agent."""
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman ack <msg-stem> [--read|--resolved]")
        UI.muted("  Acknowledge a bus message. --resolved is the default.")
        return 0

    # dfs 4.13. The loop below ends in `positional.append`, so a flag-shaped token
    # became the MESSAGE STEM. `ack` then refused — but for the wrong reason, and
    # the wrong reason was actively misleading:
    #
    #     $ otaman ack --json
    #     [!] No message matching '--json' in active bus
    #         Tip: paste the full file stem from the bottom line of each
    #              `otaman check` entry, OR the frontmatter `id:` value
    #
    # It reports the flag as a stem that merely does not exist, and then advises
    # pasting a stem — telling the operator their flag was the right KIND of thing
    # and only the wrong value. A leading `--` is never a valid message stem, so
    # "not found" is not the truth about it. 1.4 requires that an unrecognised flag
    # is always an error IN FORM, not merely a non-zero exit reached by accident.
    #
    # Placed BEFORE `acting_guard.enforce`: the guard can take a lock and prompt,
    # and none of that should happen for an argv typo that cannot do any work.
    if refusal := unknown_flags(args, _ACK_FLAGS):
        UI.error(f"Unknown flag(s) for `otaman ack`: {', '.join(refusal)}")
        UI.muted("  Usage: otaman ack <msg-stem> [--read | --resolved]")
        UI.muted("  A flag-shaped token would be read as the MESSAGE STEM, and the")
        UI.muted("  refusal would say the message was not found — which is not why.")
        return 2

    from otaman_cli import acting_guard

    rc = acting_guard.enforce("ack")
    if rc is not None:
        return rc

    status = "resolved"
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--read":
            status = "read"
            i += 1
        elif args[i] == "--resolved":
            status = "resolved"
            i += 1
        else:
            positional.append(args[i])
            i += 1
    args = positional

    if not args:
        UI.error("Message identifier required")
        UI.muted("Usage: otaman ack <msg-stem-or-partial> [--read | --resolved]")
        UI.muted("  msg-stem: filename without .md (shown in 'otaman check' output)")
        UI.muted("  --read: mark as read (will still show in pending-ish view)")
        UI.muted("  --resolved: mark as resolved (default)")
        return 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    # Determine agent: CWD→repo→owner → .agents/current-agent
    agent = resolve_agent_identity(root)
    if not agent:
        UI.error("No agent identity set.")
        UI.muted(
            "  Set OTAMAN_AGENT env var, or run 'otaman init --update' "
            "to write per-repo .otaman agent: fields"
        )
        return 1

    active_dir, acks_dir = _resolve_bus_paths(root)
    acks_dir.mkdir(parents=True, exist_ok=True)

    pattern = args[0]
    # Find matching message(s) - support partial match
    matches = []
    if active_dir.is_dir():
        for f in active_dir.glob("*.md"):
            if pattern in f.stem or pattern == f.stem:
                matches.append(f)

    # EXACT beats prefix (cpo-agent bug report 20260917T095503). Matching is
    # substring-based, so a stem that is a proper PREFIX of another — e.g.
    # `...-outcome-estimates-ready` vs `...-outcome-estimates-ready-2` — matched
    # both and was refused as ambiguous forever. The full stem IS the answer;
    # it just also occurs inside its neighbour. Acking the other one does not
    # help either: acks are SIDECAR files, so both messages stay in active/ and
    # the collision is permanent. The message became unackable through the CLI,
    # and hand-editing the bus is exactly how ack bookkeeping gets corrupted.
    exact = [f for f in matches if f.stem == pattern]
    if exact:
        matches = exact

    # Token-based fallback: split input by dashes and glob between tokens.
    # Handles the "logical reconstruction" stem form
    # (e.g. "20260426T15164601-tasks-gitlab-cicd-pipeline" when the real
    # legacy: filename may have "-maestro-to-backend-agent-" in the middle).
    if not matches and "-" in pattern and active_dir.is_dir():
        tokens = [tok for tok in pattern.split("-") if tok]
        if len(tokens) >= 2:
            glob_pattern = "*" + "*".join(tokens) + "*.md"
            matches = list(active_dir.glob(glob_pattern))

    # Frontmatter-id fallback: scan every .md file's YAML frontmatter and
    # match against the `id:` field. The id field is what's shown at the
    # top of each `otaman check` entry, so agents that copy from there
    # arrive with this form (e.g. "20260409T224058-3aeed02" where 3aeed02
    # is a short hash that doesn't appear in the filename).
    if not matches and active_dir.is_dir():
        import re as _re

        for f in active_dir.glob("*.md"):
            try:
                head = f.read_text(encoding="utf-8")[:512]
                fm_id_match = _re.search(r"^id:\s*(\S+)", head, _re.MULTILINE)
                if fm_id_match and (
                    fm_id_match.group(1) == pattern or pattern in fm_id_match.group(1)
                ):
                    matches.append(f)
            except (OSError, UnicodeDecodeError):
                continue

    if not matches:
        UI.error(f"No message matching '{pattern}' in active bus")
        UI.muted("Tip: paste the full file stem from the bottom line of each `otaman check` entry,")
        UI.muted("     OR the frontmatter `id:` value from the top line.")
        return 1

    # fswatch-agent bug report 20260814T213000: a partial stem matching
    # several distinct messages used to ack ALL of them — including copies
    # addressed to other agents (stray cross-agent sidecar files in acks/).
    # First restrict candidates to files that are actually *this* agent's
    # copy, then reject remaining ambiguity the same way `otaman read` does.
    mine = [f for f in matches if _file_is_for_agent(f.stem, _read_frontmatter(f), agent)]

    if not mine:
        UI.error(f"{len(matches)} match(es) for '{pattern}', but none are addressed to {agent}:")
        for m in matches[:5]:
            UI.muted(f"  - {m.stem}")
        if len(matches) > 5:
            UI.muted(f"  ... and {len(matches) - 5} more")
        UI.muted("  Acks are per-agent; each recipient acks its own copy.")
        return 1

    if len(mine) > 1:
        # A candidate this agent already RESOLVED cannot be what they meant —
        # drop it and see whether the ambiguity dissolves. Only `resolved`
        # counts: `read` is a deliberate "seen, still open" state, and a
        # read->resolved follow-up by the same pattern must still work.
        unresolved = [f for f in mine if not _ack_is_resolved(acks_dir, f.stem, agent)]
        if len(unresolved) == 1:
            mine = unresolved

    if len(mine) > 1:
        UI.error(f"Ambiguous stem '{pattern}'. Matches:")
        for m in mine[:5]:
            UI.muted(f"  - {m.stem}")
        if len(mine) > 5:
            UI.muted(f"  ... and {len(mine) - 5} more")
        UI.muted("  Be more specific — paste the full stem from `otaman check`.")
        return 1

    matches = mine

    # Task 2.3 advisory: when resolving a message that expects a response,
    # warn if no outbound reply with reply-to: <this-id> exists.  Do not block.
    if status == "resolved":
        import yaml as _yaml

        from otaman_cli.response_contract import has_outbound_reply as _has_reply

        for msg_file in matches:
            try:
                head = msg_file.read_text(encoding="utf-8")[:2048]
            except OSError:
                continue
            fm_match = re.match(r"^---\n(.+?)\n---", head, re.DOTALL)
            if not fm_match:
                continue
            try:
                fm = _yaml.safe_load(fm_match.group(1))
            except Exception:
                continue
            if not isinstance(fm, dict):
                continue
            if not fm.get("expects-response"):
                continue
            msg_id = str(fm.get("id") or msg_file.stem)
            if _has_reply(active_dir, in_reply_to_id=msg_id, from_agent=agent):
                continue
            UI.warn(
                "this message expects a response but no reply has been sent. "
                "Ack as 'read' instead, or send a reply first."
            )
            UI.muted(f"  message: {msg_file.stem}")

    for msg_file in matches:
        ack_file = acks_dir / f"{msg_file.stem}.{agent}.ack"
        ack_file.write_text(status + "\n", encoding="utf-8")
        UI.ok(f"Acked: {msg_file.stem} -> {status}")

    # agent-status-presence task 1.6 — when a `task-assignment` is acked,
    # auto-write `working` status with task/change parsed from the message.
    # Best-effort: any parsing failure leaves task/change null.
    #
    # `status` is PASSED now. It was in scope here and not handed over, so the
    # hook fired for `--read` too — the one ack form the orchestration rules
    # define as the opposite of starting work: "ack as `read`, add to Queued
    # section, finish current task first".
    _status_hook_after_ack(root, agent, matches, ack_status=status)

    return 0


def _read_frontmatter(path: Path) -> dict:
    """Parse a message file's YAML frontmatter; {} on any failure."""
    try:
        head = path.read_text(encoding="utf-8")[:2048]
    except (OSError, UnicodeDecodeError):
        return {}
    m = re.match(r"^---\n(.+?)\n---", head, re.DOTALL)
    if not m:
        return {}
    try:
        import yaml

        fm = yaml.safe_load(m.group(1))
    except Exception:
        return {}
    return fm if isinstance(fm, dict) else {}


#: Longest legitimate subject on this program's live bus: 291 chars, measured over
#: 10,776 messages (p99 190, median 78). 400 leaves real subjects alone while still
#: refusing a pasted usage banner — the shortest of which, `otaman complete`'s, is
#: several hundred characters over several lines.
def _file_is_for_agent(stem: str, fm: dict, agent: str) -> bool:
    """Is this on-disk message file *agent*'s own copy?

    The per-file recipient lives in the FILENAME, not the frontmatter: CC
    fan-out copies keep the original ``to:`` in frontmatter and carry the
    full ``cc:`` list, so frontmatter alone over-matches other recipients'
    copies. Naming shapes in the live bus:

      primary:            <ts>-<from>-to-<recipient>-<slug>
      cc copy (current):  <ts>-<from>-to-<cc-recipient>-<slug>   + x-cc: true
      cc copy (legacy):   <ts>-<from>-to-<orig-to>-cc-<cc-recipient>-<slug>
      broadcast:          to: all in frontmatter

    A CC copy whose stem carries NO designation at all (no ``-to-``/``-cc-``
    segment — bus-server copies named ``<ts>-<slug>`` per bus-cc-routing
    task 2.2) falls back to frontmatter ``cc:`` membership: there are no
    sibling copies to over-match, so the frontmatter is authoritative.
    """
    if f"-cc-{agent}-" in stem or stem.endswith(f"-cc-{agent}"):
        return True  # legacy cc naming — my copy
    from otaman_cli.frontmatter_gate import frontmatter

    _fm_api = frontmatter()
    if _fm_api.is_cc_copy(fm):
        if "-cc-" in stem:
            return False  # legacy cc naming — another recipient's copy
        if f"-to-{agent}-" in stem or stem.endswith(f"-to-{agent}"):
            return True
        if "-to-" in stem:
            return False  # designated for another recipient
        cc_list = _fm_api.cc_recipients(fm)
        return isinstance(cc_list, list) and agent in cc_list
    if f"-to-{agent}-" in stem or stem.endswith(f"-to-{agent}"):
        return True
    # Comma-tolerant frontmatter fallback: legacy notify-change files carry
    # a multi-recipient "a, b, c" to: field (notify-change-fanout).
    to_list = [t.strip() for t in str(fm.get("to", "")).split(",") if t.strip()]
    return agent in to_list or "all" in to_list


def _assignment_is_addressed_to(fm: dict, agent: str) -> bool:
    """Is this task-assignment's WORK addressed to *agent*?

    Distinct from :func:`_file_is_for_agent`, which answers "is this file my
    copy" — true for a CC copy too. Both questions are legitimate and they are
    not the same: I should SEE plugin-agent's assignment, and I should not be
    marked working on it.

    `to: all` counts: a broadcast assignment is addressed to everyone.
    """
    to_field = str(fm.get("to", "") or "")
    recipients = [t.strip() for t in to_field.split(",") if t.strip()]
    return agent in recipients or "all" in recipients


def _status_hook_after_ack(
    root: Path, agent: str, msg_files: list[Path], *, ack_status: str = "resolved"
) -> None:
    """agent-status-presence task 1.6 — set `working` after acking a task-assignment.

    For each acked message: if `type: task-assignment` AND the assignment is
    addressed to *agent*, parse task + change from the body and write a
    `working` record. Multiple task-assignments in one ack call → first one
    wins (rare path; matches the spec's "fires when acked message is type:
    task-assignment" wording).

    Two things this deliberately does NOT do, both found live (2026-09-25):

    **A CC copy of someone else's assignment does not make me working.**
    `_file_is_for_agent` answers "is this file my copy", which is true for a CC
    copy — but being copied on plugin-agent's task is not being given it. The
    recipient of the WORK is frontmatter `to:`, and acking a CC copy of an
    assignment addressed elsewhere marked this agent `working` on a task it had
    not been given.

    **A `working` record is never written without a task.** `set-status`
    refuses bare `working` outright, for a stated reason: "a working record
    with no task cannot be told from a dead session." This path was writing
    exactly that record whenever the body parse came back empty — the same
    invariant enforced in one path and violated in the other, which is worse
    than not having it, because the staleness surfaces trust it.
    """
    # A `read` ack is an acknowledgement of RECEIPT, not a declaration of work.
    # The orchestration rules every agent is generated with say so in as many
    # words — "Message handling while busy: ack as `read`, add to queue, finish
    # current task first" — and `otaman ack --help` says `--read` "keeps it
    # visible". Writing `working` from that is this verb contradicting both.
    #
    # The spec does not cover it either way (agent-status-presence 1.6, archived
    # at 2026-08-20): its requirement and its only scenario are the bare
    # `otaman ack <stem>` form, which defaults to resolved. `--read` is a gap in
    # the spec, not a case it ruled on, so this fills it in the direction the
    # rest of the documented workflow already points.
    #
    # Measured cost of not doing this (bridge-agent 20261227T125123, the THIRD
    # instance of the shape after spec-agent 2026-12-10 and cofounder-agent
    # 2026-10-11): bridge bulk-acked five old `tasks-*` messages at 11:21:36Z,
    # this hook took the first assignment addressed to them, and
    # `.agents/status/bridge-agent.yaml` claimed `working` on `ce-refresh-token`
    # — a change whose every bridge task is `[x]` — carrying a task written four
    # months earlier. plugin's heartbeat then refreshes `working|waiting` only,
    # so the phantom was kept permanently fresh instead of ageing out: 29 minutes
    # across six refresh windows. Other agents read the fleet line to decide
    # whether bridge is free, and doctor reasons about halts from these records.
    if ack_status != "resolved":
        return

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

    import yaml as _yaml

    for f in msg_files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        fm_match = re.match(r"^---\n(.+?)\n---", text, re.DOTALL)
        if not fm_match:
            continue
        try:
            fm = _yaml.safe_load(fm_match.group(1))
        except Exception:
            continue
        if not isinstance(fm, dict) or fm.get("type") != "task-assignment":
            continue

        if not _assignment_is_addressed_to(fm, agent):
            continue  # a CC copy of another agent's task is not my task

        body = text[fm_match.end() :] if fm_match else ""
        task, change = _parse_task_and_change_from_body(body)
        if not (task or "").strip():
            # The rule `set-status` enforces, applied to the path that bypassed
            # it. Skipping leaves the previous record standing, which is more
            # honest than a `working` nobody can act on or verify.
            continue
        backend = get_backend(root)
        existing = backend.read(agent)
        from datetime import datetime, timezone

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        # State change → reset since; same state → preserve.
        since = existing.since if (existing and existing.state == State.WORKING) else now_iso
        try:
            backend.write(
                AgentStatus(
                    agent=agent,
                    state=State.WORKING,
                    task=task,
                    change=change,
                    since=since,
                    updated_at=now_iso,
                )
            )
        except Exception:
            pass
        return  # first task-assignment in this ack batch is enough


#: The dispatcher names the change two ways — in the subject ("Tasks assigned
#: from \u2026") and in the body ("from the feature \u2026"). Module-level so the
#: pattern is named once and no formatter has to decide how to wrap it.
_CHANGE_NAME_RE = re.compile(r'(?:Tasks assigned from|from the feature)\s+["\u201c](.+?)["\u201d]')


def _parse_task_and_change_from_body(body: str) -> tuple[str | None, str | None]:
    """Best-effort: pull task + change from a task-assignment body.

    Heuristic order (matches plugin-agent's task-assignment templates):
      1. `**Task:** <N.M ...>` or `**Tasks:** <N.M ...>`
      2. `**Change:** <slug>` (sometimes appears in design / task assignment)
      3. `### N.M — <text>` heading (first occurrence) → use heading text
      4. `- [ ] N.M @repo <text>` — the DISPATCHER's own format
      5. `Tasks assigned from "<change>"` — the dispatcher's change line
      6. Change slug: a line starting with `**Spec:**` or path hint
    Returns (task, change), either may be None.

    Shapes 4 and 5 were missing until 2026-09-25, and they are the ones the
    live dispatcher actually emits — so acking a REAL task-assignment parsed
    nothing and the status hook wrote `working` with `task: null`. That record
    is what rendered fleet-wide as `working (—)`, including on spec-agent's
    own row (noted in `status_cluster`'s refusal comment). The templates the
    parser did know were the hand-written ones.
    """
    task: str | None = None
    change: str | None = None
    if not body:
        return task, change

    for line in body.splitlines()[:80]:
        s = line.strip()
        if not s:
            continue
        if task is None:
            m = re.match(r"^\*\*Tasks?:\*\*\s+(.+)$", s)
            if m:
                task = m.group(1).strip()[:120]
                continue
        if task is None:
            m = re.match(r"^###\s+(\d+(?:\.\d+)+)\s+[—-]?\s*(.+)$", s)
            if m:
                task = f"{m.group(1)} {m.group(2)}"[:120]
                continue
        if task is None:
            # The dispatcher's own line: `- [ ] 1.3 @otaman-cli <text> (repo)`.
            # The @repo token and the trailing `(repo)` are routing metadata,
            # not part of what the agent is doing, so both are stripped.
            m = re.match(r"^-\s*\[[ xX]?\]\s*(\d+(?:\.\d+)+[a-z]?)\s+(.+)$", s)
            if m:
                text = re.sub(r"@\S+\s*", "", m.group(2)).strip()
                text = re.sub(r"\s*\([\w.\-]+\)$", "", text).strip()
                task = f"{m.group(1)} {text}".strip()[:120]
                continue
        if change is None:
            # The dispatcher names the change two ways: in the subject
            # ("Tasks assigned from \u2026") and in the body ("from the feature
            # \u2026"). Match either, with or without the `## Subject:` prefix,
            # and tolerate curly quotes.
            m = _CHANGE_NAME_RE.search(s)
            if m:
                change = m.group(1).strip()
                continue
        if change is None:
            m = re.match(r"^\*\*Change:\*\*\s+(.+)$", s)
            if m:
                change = m.group(1).strip().split()[0]
                continue
        if change is None:
            m = re.match(r"^\*\*Spec:\*\*\s+`?([\w/.\-]+)`?", s)
            if m:
                raw = m.group(1)
                # If it's a path like openspec/changes/<slug>/..., extract the slug
                parts = raw.split("/")
                if "changes" in parts:
                    idx = parts.index("changes")
                    if idx + 1 < len(parts):
                        change = parts[idx + 1]
                        continue
                change = raw
                continue
        if task is not None and change is not None:
            break
    return task, change


def _write_spec_owner(root: Path, change_name: str, agent: str) -> None:
    """Write or update spec_owner field in <change>/.openspec.yaml. Silent no-op on any error."""
    try:
        specs_rel = _read_platform_specs_path(root)
        if not specs_rel:
            return
        openspec_yaml = (
            root / specs_rel / "openspec" / "changes" / change_name / ".openspec.yaml"
        ).resolve()
        if not openspec_yaml.parent.is_dir():
            return
        lines = (
            openspec_yaml.read_text(encoding="utf-8").splitlines()
            if openspec_yaml.is_file()
            else []
        )
        new_lines = [line for line in lines if not line.strip().startswith("spec_owner:")]
        new_lines.append(f"spec_owner: {agent}")
        openspec_yaml.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    except Exception:
        pass


def _change_name_from_target(target: str) -> str | None:
    """The change-folder name from an `otaman assign` target (path or slug).

    Handles ``openspec/changes/<slug>``, ``.../<slug>/tasks.md``, and a bare
    ``<slug>``. Returns None for an empty target.
    """
    if not target:
        return None
    parts = [p for p in target.replace("\\", "/").split("/") if p and p != "."]
    if not parts:
        return None
    if "changes" in parts:
        i = parts.index("changes")
        if i + 1 < len(parts):
            return parts[i + 1]
    tail = parts[-1]
    if tail == "tasks.md" and len(parts) >= 2:
        return parts[-2]
    return tail if tail != "tasks.md" else None


def cmd_assign(args: list[str]) -> int:
    """Map tasks from OpenSpec tasks.md to repo owners and notify agents."""
    # dfs 1.1/1.4. Escaped every guard built on 2026-12-25: the 72-verb sweep
    # matches only "Unknown ... action ... --help", the pair guards cover verbs
    # WITH actions, and the write/prompt arms never fire because this verb does
    # neither. Found 2026-12-26 by sweeping for verbs that ECHO the token back
    # as a consumed value instead of answering it.
    # `otaman assign --help` reported "Tasks file not found: <repo>/--help".
    if wants_help(args):
        UI.info("Usage: otaman assign <tasks-file>")
        UI.muted("  Maps OpenSpec tasks.md rows to repo owners and notifies them.")
        return 0

    # dfs 4.13. `args[0]` is a FILESYSTEM PATH, joined to the program root, so a
    # flag-shaped token was resolved as one:
    #
    #     $ otaman assign --json
    #     ERROR: Tasks file not found: /<program root>/--json
    #
    # The exit code is already non-zero and nothing is written, so this was never a
    # safety hole — the defect is that the message is INDISTINGUISHABLE from a
    # genuine missing file. Measured side by side: `otaman assign /nonexistent/
    # tasks.md` produces the same sentence in the same shape. An operator cannot
    # tell "you named a flag this verb does not have" from "your file is not
    # there", and the two have completely different remedies.
    #
    # `assign` takes no flags at all, so EVERY flag-shaped token here is unknown —
    # the known set is deliberately empty rather than omitted, which keeps the
    # refusal in the one shared home rather than hand-rolling a second test.
    if refusal := unknown_flags(args, frozenset()):
        UI.error(f"Unknown flag(s) for `otaman assign`: {', '.join(refusal)}")
        UI.muted("  Usage: otaman assign <path-to-tasks.md>")
        UI.muted("  This verb takes no flags. A flag-shaped token would be resolved")
        UI.muted("  as the TASKS FILE PATH, and the refusal would be reported as a")
        UI.muted("  missing file — the same sentence a real missing file produces.")
        return 2

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    UI.header("Task Assignment")

    if not args:
        # Auto-detect: scan OpenSpec changes/ for tasks.md files
        try:
            import yaml

            config_path = root / "platform.yaml"
            if config_path.exists():
                with open(config_path, encoding="utf-8") as f:
                    config = yaml.safe_load(f)
                specs_path = config.get("specs", {}).get("path", "")
                if specs_path:
                    changes_dir = root / specs_path / "openspec" / "changes"
                    if changes_dir.is_dir():
                        tasks_files = list(changes_dir.glob("*/tasks.md"))
                        # Exclude archived
                        tasks_files = [t for t in tasks_files if "archive" not in str(t)]
                        if tasks_files:
                            UI.info(f"Found {len(tasks_files)} tasks.md file(s):")
                            print()
                            for t in tasks_files:
                                rel = t.relative_to(root)
                                UI.muted(str(rel))
                            print()
                            UI.muted("Run: otaman assign <path-to-tasks.md-or-feature-dir>")
                            return 0
        except Exception:
            pass
        UI.error("Path to tasks.md or OpenSpec feature directory required")
        UI.muted("Usage: otaman assign <path-to-tasks.md>")
        UI.muted("       otaman assign openspec/changes/my-feature")
        return 1

    target = args[0]

    # SLE 2.2 — dispatch-time gate (D2): a change that isn't spec-approved is
    # refused under block mode; warn/self-waive proceed with a visible notice.
    # Absence (legacy/unbackfilled change) never blocks. CI-less local check.
    change_name = _change_name_from_target(target)
    if change_name:
        from otaman_cli.commands.spec import dispatch_gate_check

        # Real dispatch → pass the actor so a waived gate lands in the audit trail
        # (spec-gate-hardening 1.3).
        allowed, lines = dispatch_gate_check(
            root, change_name, audit_actor=resolve_agent_identity(root) or "unknown-agent"
        )
        # VIOLATION-first (spec-gate-hardening 1.2): dispatch_gate_check yields
        # lines only for a waived or blocked result — both loud; a clean pass is
        # silent here.
        for ln in lines:
            UI.warn(ln)
        if not allowed:
            UI.error(f"Dispatch blocked by spec policy: '{change_name}' is not spec-approved.")
            UI.muted("Advance it to spec-approved (or `otaman ratify`), or relax enforcement.")
            return 2

    # spec-gate-hardening 1.3c — when the dispatch proceeded under a WAIVER, hand
    # map-tasks the violation slug via OTAMAN_GATE_WAIVED so it stamps
    # x-gate-waived onto every emitted assignment (plugin PR #43 reads it). Scoped
    # to this call and restored after, so the waiver context never leaks onward.
    import os as _os

    waiver_slug = None
    if change_name:
        from otaman_cli.commands.spec import dispatch_waiver_slug

        waiver_slug = dispatch_waiver_slug(root, change_name)
    _prev_waived = _os.environ.get("OTAMAN_GATE_WAIVED")
    if waiver_slug:
        _os.environ["OTAMAN_GATE_WAIVED"] = waiver_slug
    try:
        result = run_script("map-tasks.py", target, capture=True)
    finally:
        if waiver_slug:
            if _prev_waived is None:
                _os.environ.pop("OTAMAN_GATE_WAIVED", None)
            else:
                _os.environ["OTAMAN_GATE_WAIVED"] = _prev_waived
    if result.returncode != 0:
        UI.error(result.stderr or result.stdout)
        return result.returncode

    try:
        import json

        report = json.loads(result.stdout)
    except (json.JSONDecodeError, ImportError):
        print(result.stdout)
        return 0

    feature = report.get("feature", "?")
    total = report.get("total_tasks", 0)
    assigned = report.get("assigned", 0)
    unassigned = report.get("unassigned", 0)
    done = report.get("done", 0)
    pending = report.get("pending", 0)

    if feature and feature != "?":
        assign_agent = resolve_agent_identity(root) or "unknown-agent"
        _write_spec_owner(root, feature, assign_agent)

    UI.kv("Feature", feature, C.BOLD)
    UI.kv("Tasks", f"{total} total ({done} done, {pending} pending)")
    UI.kv("Assigned", f"{C.GREEN}{assigned}{C.RESET} | Unassigned: {C.YELLOW}{unassigned}{C.RESET}")

    by_owner = report.get("by_owner", {})
    if by_owner:
        UI.subheader("Assignments:")
        for owner, tasks in sorted(by_owner.items()):
            UI.bullet(f"{UI.agent(owner)}: {len(tasks)} task(s)")
            for t in tasks[:3]:
                UI.muted(f"- {t}")
            if len(tasks) > 3:
                UI.muted(f"... and {len(tasks) - 3} more")

    unassigned_tasks = report.get("unassigned_tasks", [])
    if unassigned_tasks:
        UI.subheader("Unassigned tasks:")
        for t in unassigned_tasks:
            UI.bullet(t, icon="-", color=C.YELLOW)
        UI.muted("Add @repo-name or **repo-name**: prefix to tasks.md to assign")

    created = report.get("bus_messages_created", [])
    if created:
        print()
        UI.ok("Bus messages created:")
        for c in created:
            UI.muted(c)

    # Task 4.2: @solution:<id> annotation scan + validation against solutions.yaml
    from otaman_cli.registries.assign_annotations import (
        resolve_tasks_md_path,
        scan_tasks_md,
    )

    tasks_md = resolve_tasks_md_path(target)
    if tasks_md is not None:
        findings = scan_tasks_md(tasks_md, root)
        if findings.has_findings:
            print()
            UI.subheader("Solution annotations (@solution:)")
            by_id: dict[str, list] = {}
            for ann in findings.annotations:
                by_id.setdefault(ann.solution_id, []).append(ann)
            for sol_id, anns in sorted(by_id.items()):
                marker = "✓" if sol_id in findings.valid_ids else "✗"
                UI.bullet(f"{marker} {sol_id} — {len(anns)} task(s)")
                if sol_id in findings.missing_ids:
                    UI.muted("    not found in solutions.yaml")
            if findings.missing_ids:
                print()
                UI.warn(
                    f"{len(findings.missing_ids)} unknown solution id(s) referenced. "
                    "Either add via `otaman solution add` or fix the annotation."
                )

        # Task 3.1 (auto-session-spawn): mode annotations [headless]/[interactive]
        # in task lines. Report counts in the assign summary so the user can
        # eyeball how many tasks the spawn-decision component will pick up
        # vs. how many still need explicit annotation.
        try:
            from otaman_cli.hitl.mode_annotations import (
                ModeAnnotationError,
            )
            from otaman_cli.hitl.mode_annotations import (
                scan_tasks_md as _mode_scan,
            )

            try:
                _mode_result = _mode_scan(tasks_md)
            except ModeAnnotationError as exc:
                print()
                UI.error(f"Mode annotation error in tasks.md: {exc}")
                return 1
            if _mode_result is not None:
                _tasks_mode, _summary = _mode_result
                if _summary.headless or _summary.explicit_count or _summary.default_count:
                    print()
                    UI.subheader("Task modes ([headless] / [interactive])")
                    UI.bullet(f"[headless]     {_summary.headless} task(s)")
                    UI.bullet(f"[interactive]  {_summary.interactive} task(s)")
                    if _summary.default_count:
                        UI.muted(
                            f"  ({_summary.default_count} defaulted to [interactive] "
                            "— add explicit annotations to silence)"
                        )
        except Exception as _mode_exc:
            UI.warn(f"Mode annotation scan skipped: {_mode_exc}")

    return 0


register(CommandSpec(name="send", handler=cmd_send, help="Send a bus message (substring match OK)"))
register(CommandSpec(name="read", handler=cmd_read, help="Read full content of a bus message"))
register(
    CommandSpec(name="ack", handler=cmd_ack, help="Acknowledge a bus message (resolved is default)")
)
register(CommandSpec(name="assign", handler=cmd_assign, help="Map OpenSpec tasks to repo owners"))
