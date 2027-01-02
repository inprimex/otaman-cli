"""`otaman approve` — migrated from main.py.

`comment` came from main()'s shared `-d`/`--desc` flag, still needed by
`propose`/`team` (not yet migrated), so cmd_approve parses `-d`/`--desc`
itself here -- temporary duplication until those two migrate and the
shared-loop copy can be deleted (same pattern as scan/check).

`action` was passed from a main()-level `approve_action` variable that
turned out to be dead: cmd_approve always re-derives the actual action
from args[0] itself (approve/reject/list), so that keyword arg never did
anything. Dropped -- default "list" plus the function's own args[0]
sniffing is unchanged behavior.
"""

from __future__ import annotations

import re
from pathlib import Path

from otaman_core.tracker_resolution import human_ack_path

from otaman_cli.bus_paths import _resolve_bus_paths
from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message
from otaman_cli.ui import UI


def _usage() -> None:
    UI.info("otaman approve <action> [<stem-or-partial>]")
    UI.muted("  list [--retired]                 Show pending spec-change-requests (default)")
    UI.muted("  show    <stem-or-partial>        Read a request with its gate record")
    UI.muted("  approve <stem-or-partial>        Approve a request")
    UI.muted('  reject  <stem-or-partial> [-d "reason"]   Reject a request')
    UI.muted("  request | confirm                Request/confirm flow for a pending item")
    UI.muted("")
    UI.muted("  -d, --desc <text>                Comment recorded with the decision")


def _print_gate_record(request: dict, active_dir, root, everything: bool = False) -> None:
    """The stage-1 score with its findings, and every critic's verdict."""
    from otaman_cli.spec_gate_surface import record_for

    for line in record_for(
        request["file"], active_dir=active_dir, root=root, everything=everything
    ):
        print(f"      {line}")


def cmd_approve(args: list[str]) -> int:
    """Review and approve/reject pending spec-change-requests."""
    # dfs 1.1/1.4 at the ACTION level. The loop below collects any unrecognised
    # token as a POSITIONAL, so `--help` became the request id: `approve list
    # --help` listed the live pending SCRs and `approve confirm --help` reported
    # "No pending request matching '--help'". Help wins over every argument shape,
    # which must be decided before the loop that mis-collects it.
    if wants_help(args):
        _usage()
        return 0

    # dfs 4.12, second half. `approve` is the SINGLE member of
    # `safety.HUMAN_DECISION_COMMANDS` — the one command safety.py actually
    # routes — and it is in the same swallow class: the loop below ends in
    # `positional.append`, so a flag-shaped token becomes the ACTION or the
    # REQUEST ID. The docstring above records the measured instance: `approve
    # list --help` listed the live pending SCRs and `approve confirm --help`
    # reported "No pending request matching '--help'".
    #
    # Help was fixed; every OTHER flag-shaped token still lands in that slot. On
    # the one verb that routes a human decision, silently acting on a mistyped
    # token is the wrong failure direction.
    allowed = {"-d", "--desc", "--retired", "--show-retired", "--remarks"}
    if unknown := unknown_flags(args, allowed):
        UI.error(f"Unknown flag(s) for `otaman approve`: {', '.join(unknown)}")
        UI.muted("  Flags: -d/--desc <comment>, --retired/--show-retired, --remarks.")
        UI.muted("  A flag-shaped token would be read as the ACTION or the REQUEST")
        UI.muted("  ID — on the one verb that routes a human decision — so this")
        UI.muted("  refuses rather than guessing. Nothing was approved or rejected.")
        return 2

    comment = ""
    show_retired = False
    everything = "--remarks" in args
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in ("-d", "--desc") and i + 1 < len(args):
            comment = args[i + 1]
            i += 2
        elif args[i] in ("--retired", "--show-retired"):
            show_retired = True
            i += 1
        elif args[i] == "--remarks":
            i += 1
        else:
            positional.append(args[i])
            i += 1
    args = positional
    action = "list"

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    try:
        import yaml
    except ImportError:
        UI.error("PyYAML required")
        return 2

    active_dir, acks_dir = _resolve_bus_paths(root)
    acks_dir.mkdir(parents=True, exist_ok=True)

    if not active_dir.is_dir():
        print("No bus directory found.")
        return 1

    # Find pending spec-change-requests. "Pending" means neither human-decided
    # NOR lifecycle-resolved (dispatch-idempotency 3.1) — hiding only the first
    # kept rows up after their change was archived, which is most of the 86%
    # noise this queue measured on 2026-12-09.
    from otaman_cli.retired_requests import describe, retired_stems, retirement_detail

    retired_map = retired_stems(acks_dir)
    pending = []
    retired: list[dict] = []
    for f in sorted(active_dir.glob("*.md")):
        try:
            content = f.read_text(encoding="utf-8")
            fm_match = re.match(r"^---\n(.+?)\n---", content, re.DOTALL)
            if not fm_match:
                continue
            fm = yaml.safe_load(fm_match.group(1))
            if not isinstance(fm, dict):
                continue
            if fm.get("type") != "spec-change-request":
                continue
            # Already retired — by a human decision or by derivation. Kept
            # rather than dropped so the listing can say which, and so 3.3 can
            # answer for a stem the operator passes after it was decided.
            if f.stem in retired_map:
                retired.append({"stem": f.stem, "retired_by": retired_map[f.stem], "fm": fm})
                continue
            # Extract subject
            subject = ""
            body = content.split("---", 2)[-1] if content.count("---") >= 2 else ""
            for line in body.splitlines():
                if line.strip().startswith("## Subject:"):
                    subject = line.strip().replace("## Subject:", "").strip()
                    break
            pending.append(
                {
                    "file": f,
                    "stem": f.stem,
                    "fm": fm,
                    "subject": subject,
                    "body": body,
                }
            )
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue

    # Determine action from args if not explicit
    chat_phrase: str | None = None
    if args and action == "list":
        first = args[0].lower()
        if first in ("show", "approve", "reject", "request", "confirm"):
            action = first
            args = args[1:]
            # `confirm <stem> <phrase>` — capture the echoed phrase before the
            # stem-matching below consumes args[0] as the pattern.
            if action == "confirm" and len(args) > 1:
                chat_phrase = args[1]
        elif first != "list":
            # Treat as message ID for approval
            action = "approve"

    # LIST
    if action == "list":
        UI.header("Pending Spec Change Requests")
        if not pending:
            UI.muted("No pending spec-change-requests.")
            # no-silent-success: "none pending" and "none exist" are different
            # states when rows were hidden, and the operator cannot tell by eye.
            _report_retired(retired, verbose=show_retired)
            return 0
        for p in pending:
            fm = p["fm"]
            UI.bullet(
                f"from {UI.agent(fm.get('from', '?'))} "
                f"[{UI.priority(fm.get('priority', 'normal'))}]"
            )
            print(f"    {p['subject']}")
            UI.muted(f"{fm.get('timestamp', '')} | {p['stem']}")
            _print_gate_record(p, active_dir, root, everything)
            print()
        UI.muted("To approve: otaman approve approve <stem-or-partial>")
        UI.muted('To reject:  otaman approve reject <stem-or-partial> [-d "reason"]')
        _report_retired(retired, verbose=show_retired)
        return 0

    # APPROVE or REJECT — need a target
    if not args:
        if len(pending) == 1:
            target = pending[0]
        elif not pending:
            UI.error("No pending spec-change-requests")
            return 1
        else:
            UI.error("Multiple pending requests. Specify which one:")
            for p in pending:
                UI.muted(p["stem"])
            return 1
    else:
        pattern = args[0]
        # Tier 1: substring match on file stem
        matches = [p for p in pending if pattern in p["stem"]]
        # Tier 2: token-based fallback (covers logical reconstruction stems)
        if not matches and "-" in pattern:
            import fnmatch

            tokens = [tok for tok in pattern.split("-") if tok]
            if len(tokens) >= 2:
                glob_pat = "*" + "*".join(tokens) + "*"
                matches = [p for p in pending if fnmatch.fnmatch(p["stem"], glob_pat)]
        # Tier 3: frontmatter id field match (agents copy from top line of check)
        if not matches:
            for p_ in pending:
                fm_id = str(p_.get("fm", {}).get("id", ""))
                if fm_id and (fm_id == pattern or pattern in fm_id):
                    matches.append(p_)
        if not matches:
            # 3.3 — before claiming there is no such request, check whether it is
            # one we HID. Reporting "no pending request matching" for a stem the
            # operator decided minutes earlier is the 2026-12-09 round-trip, and
            # it sent Roman hunting a row he had approved himself.
            already = _already_decided(retired, acks_dir, pattern, retirement_detail)
            if already is not None:
                UI.warn(f"'{pattern}' is not pending — {describe(already)}")
                UI.muted("Nothing to do: approve/reject act only on a live request.")
                return 0
            UI.error(f"No pending request matching '{pattern}'")
            UI.muted(
                "Tip: paste either the full file stem OR the frontmatter id: value "
                "from `otaman approve list`."
            )
            return 1
        if len(matches) > 1:
            UI.error(f"Multiple matches for '{pattern}':")
            for m in matches:
                UI.muted(m["stem"])
            return 1
        target = matches[0]

    if action == "show":
        UI.header(target["subject"])
        print(target["body"].strip())
        print()
        _print_gate_record(target, active_dir, root, everything)
        return 0

    # hitl 1.3 — the insecure chat fallback is a TWO-STEP flow (the phrase-echo
    # is inherently two-turn), so it routes to its own request/confirm handlers
    # rather than the single-shot adapter confirm() below.
    if action == "request":
        return _chat_request(target)
    if action == "confirm":
        return _chat_confirm(
            target,
            chat_phrase,
            active_dir=active_dir,
            acks_dir=acks_dir,
            root=root,
            comment=comment,
        )

    # F012 (security GAP finding, 2026-07-04): approve/reject produce a
    # PRIVILEGED message (spec-change-approved/-rejected, asserts
    # `from: human`) — gate on a real human confirmation first.
    # Deliberately no --yes bypass: a Bash-tool-driven agent session has no
    # real TTY and must not be able to satisfy this on its own.
    #
    # hitl-confirmation-adapters 1.1: `approve` is the first HUMAN_DECISION
    # command, so it confirms through the adapter framework rather than a
    # direct TTY call. Unconfigured installs select the always-available
    # TTY adapter, which delegates verbatim to safety.confirm_human_decision
    # — behavior is byte-identical to before, including the no-TTY refusal.
    from otaman_cli.hitl.adapters import confirm_human_decision

    _print_gate_record(target, active_dir, root, everything)
    result = confirm_human_decision(
        f"About to {action} — {target['subject']}\n(proposal: {target['stem']})",
    )
    if not result.approved:
        UI.error(f"{action.capitalize()} cancelled — not confirmed.")
        return 1

    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")

    # bus-test-isolation 2.1 — the approved/rejected messages are PRIVILEGED;
    # both helpers below ledger-gate before any file is written (fail closed).
    if action == "approve":
        return _perform_approval(
            target,
            active_dir=active_dir,
            acks_dir=acks_dir,
            root=root,
            comment=comment,
            now_ts=now_ts,
            now_iso=now_iso,
        )

    elif action == "reject":
        return _perform_rejection(
            target,
            active_dir=active_dir,
            acks_dir=acks_dir,
            root=root,
            comment=comment,
            now_ts=now_ts,
            now_iso=now_iso,
        )

    return 0


def _report_retired(retired: list[dict], *, verbose: bool) -> None:
    """Say how many rows were hidden and which of the two hid them (3.1).

    Printed even when it is zero-free, because the counts are what tell an
    operator that "no pending requests" means the queue is clear rather than
    that the filter ate something. `--retired` lists them individually.
    """
    if not retired:
        return
    from otaman_cli.retired_requests import HUMAN, SYSTEM

    by_human = sum(1 for r in retired if r["retired_by"] == HUMAN)
    by_system = sum(1 for r in retired if r["retired_by"] == SYSTEM)
    parts = []
    if by_human:
        parts.append(f"{by_human} decided by a human")
    if by_system:
        parts.append(f"{by_system} resolved by lifecycle derivation")
    UI.muted(f"({len(retired)} retired and not shown: {', '.join(parts)})")
    if not verbose:
        if by_system:
            UI.muted("Use --retired to list them with the evidence that retired each one.")
        return
    for r in sorted(retired, key=lambda x: x["stem"]):
        UI.muted(f"  [{r['retired_by']}] {r['stem']}")


def _already_decided(retired, acks_dir, pattern, detail_fn):
    """The retirement detail for a retired row matching *pattern*, or None.

    Matched the same two cheap ways the live lookup matches — stem substring,
    then frontmatter id — so a pattern that WOULD have found the row while it was
    pending still finds it after it is decided. Anything less and 3.3 answers
    only for the exact filename, which is not the string an operator pastes.
    """
    for r in retired:
        if pattern in r["stem"]:
            return detail_fn(acks_dir, r["stem"])
    for r in retired:
        fm_id = str((r.get("fm") or {}).get("id", ""))
        if fm_id and (fm_id == pattern or pattern in fm_id):
            return detail_fn(acks_dir, r["stem"])
    return None


def _perform_approval(
    target: dict,
    *,
    active_dir,
    acks_dir,
    root,
    comment: str,
    now_ts: str,
    now_iso: str,
) -> int:
    """Write the PRIVILEGED spec-change-approved broadcast (ledger-gated).

    Extracted so BOTH the normal `approve approve` path (after adapter
    confirmation) and the chat-fallback `approve confirm` path (after the
    read-to-confirm phrase-echo) produce the identical privileged message
    through the identical fail-closed ledger gate — the confirmation method
    differs, the privileged write does not.
    """
    import yaml

    from otaman_cli.bus_stem_gate import bus_stem
    from otaman_cli.safety import record_privileged_confirmation

    _stem = bus_stem()
    slug = _stem.slugify(target["subject"], max_len=30)
    # The slug is already the discriminator in this message's `id:` (below).
    # Leaving it out of the FILENAME meant two approvals in the same second
    # wrote two different message ids to the same path, and one was lost —
    # a human clearing a batch of SCRs in the console does exactly that.
    broadcast_file = active_dir / _stem.build_filename(
        timestamp=now_ts,
        sender="human",
        recipient="all",
        slug=f"{slug}-spec-change-approved",
    )
    comment_section = f"\n### Human comments\n{comment}\n" if comment else ""

    broadcast = f"""---
id: {now_ts}-approved-{slug}
from: human
to: all
priority: high
type: spec-change-approved
timestamp: {now_iso}
status: pending
---

## Subject: Approved: {target["subject"].replace("Spec change request: ", "")}

The spec-change-request from **{target["fm"].get("from", "?")}** has been **approved**.

{_original_proposal(target)}
{comment_section}
### Next steps
1. Specs will be created/updated in the specs repo (via OpenSpec or manually)
2. All agents will be notified when specs are committed (via post-commit hook)
3. Affected agents should review updated specs and adapt implementation

Use `/otaman:check` to track updates.
"""
    if not record_privileged_confirmation(
        message_id=f"{now_ts}-approved-{slug}",
        content=broadcast,
        command="approve",
    ):
        return 1

    from otaman_cli.bus_write import BusMessageValidationError, assert_message_valid

    try:
        assert_message_valid(broadcast, broadcast_file)  # bus-writer-self-validation 1.2
    except BusMessageValidationError as exc:
        UI.error("Refusing to write spec-change-approved broadcast — failed self-validation:")
        for e in exc.errors:
            UI.muted(f"  - {e}")
        return 1

    ack_file = human_ack_path(acks_dir, target["stem"])
    # The ack is idempotent (same content every time) — overwriting loses
    # nothing, so it deliberately stays a plain write per bus_write's doctrine.
    ack_file.write_text("approved\n", encoding="utf-8")
    from otaman_cli.bus_write import write_message_exclusive

    broadcast_file = write_message_exclusive(broadcast_file, broadcast)

    _terminate_blocked_entries(root, "spec-change-approved", broadcast)
    for stem in _resolve_approval_pending(active_dir, acks_dir, target["stem"], "approved"):
        UI.ok(f"  resolved spec-approval-pending: {stem}")

    UI.header("Proposal Approved")
    UI.ok(f"Approved: {target['subject']}")
    UI.kv("From", UI.agent(target["fm"].get("from", "?")))
    UI.kv("Ack", str(ack_file.relative_to(root)))
    UI.kv("Broadcast", str(broadcast_file.relative_to(root)))

    config_path = root / "platform.yaml"
    if config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            config = yaml.safe_load(f)
        specs_format = config.get("specs", {}).get("format", "fallback")
        specs_path = config.get("specs", {}).get("path", "")
        if specs_format == "openspec" and specs_path:
            proposal_title = target["subject"].replace("Spec change request: ", "")
            print()
            UI.info("OpenSpec mode: To create the spec, run in the specs repo:")
            UI.action(f'cd {specs_path} && openspec new change "{proposal_title}"')
            UI.muted(f'Or use /opsx:new "{proposal_title}" in the specs repo Claude session')
            UI.muted(
                f"Then work on artifacts: openspec instructions <artifact> "
                f'--change "{proposal_title}"'
            )
    return 0


def _original_proposal(target: dict) -> str:
    """The back-link line, rendered by its single home.

    `otaman check` PARSES this line to tell an approved proposal from a pending one.
    Writer and reader lived apart and named different fields — the reader searched the
    subject — so every decided proposal read as still awaiting the human. See
    `otaman_cli.approval_link`.
    """
    from otaman_cli.approval_link import render_original_proposal

    return render_original_proposal(target["stem"])


def _resolve_approval_pending(
    active_dir: Path, acks_dir: Path, scr_stem: str, verdict: str
) -> list[str]:
    """Resolve the `spec-approval-pending` companion that this SCR's proposal enqueued.

    `otaman propose` writes a `spec-approval-pending` item to the human alongside every
    SCR, and nothing ever cleared it. plugin-agent measured the result (20261004T121731):
    24 such markers on the live bus, **21 of them with an approval already on the bus**,
    oldest 2026-09-11 — and every future SCR added one permanently. Unlike the queue's
    other bulk producer this is a state machine that never completes, and the failure
    mode is worse than noise: a surface that says something awaits the human when it
    does not trains people to ignore approval-pending.

    The matching companion — `_terminate_blocked_entries`, right below — already works:
    plugin's blocked entry cleared itself the moment the approval landed. One half of the
    pair resolved itself and the other did not. This is the other half.

    WHY THIS IS NOT AN AGENT ACKING AS THE HUMAN. plugin deliberately did not clear the
    21 they found, and they were right: acking as the human is on the
    delivery-authorization FLOOR — never pre-authorizable, however obviously correct each
    one looks. This runs inside `otaman approve`, which is PRIVILEGED and gated on
    `confirm_human_decision`'s TTY prompt, so the human is present and this is part of
    the same act that supersedes the marker. It is the approval retracting its own
    notice, not a sweep of someone else's inbox.

    Matched on the SCR stem in the marker's body — `propose` writes
    "Awaiting human approval/ratification of SCR `<stem>`" — so the link is the one the
    producer already records rather than a filename guess. Returns the stems resolved, so
    the caller can report them: doing this silently would be its own small dishonesty.
    """
    resolved: list[str] = []
    if not active_dir.is_dir():
        return resolved
    for f in sorted(active_dir.glob("*spec-approval-pending*.md")):
        try:
            content = f.read_text(encoding="utf-8")
        except OSError:
            continue
        if "type: spec-approval-pending" not in content:
            continue
        if scr_stem not in content:
            continue
        ack = human_ack_path(acks_dir, f.stem)
        if ack.exists():
            continue
        try:
            acks_dir.mkdir(parents=True, exist_ok=True)
            ack.write_text(f"{verdict}\n", encoding="utf-8")
        except OSError:  # a marker we could not resolve is not a failed approval
            continue
        resolved.append(f.stem)
    return resolved


def _terminate_blocked_entries(root, msg_type: str, body: str) -> None:
    """Fire the blocked-entry terminator for a decision written on THIS path.

    blocked-entry-lifecycle 1.2. The terminator already existed — plugin's
    ``auto_tombstone_blocked``, which matches on each entry's ``**Proposal**:``
    ref — but it hung off the MCP ``otaman_send`` path ONLY, while a human
    approves with ``otaman approve``, which writes its broadcast directly a few
    lines above. So the approval landed and nothing ever cleared the entry: the
    spec's acceptance scenario is explicitly about this write path.

    plugin owns the matcher and the tombstone format (agreed split (a)); cli is
    a second caller. It scans EVERY agent's blocked file, which is correct here:
    the approver is the human, but the blocked entry belongs to whichever agent
    proposed.

    BEST-EFFORT, and the guard is not decoration: ``bus_server`` imports fastmcp
    at module level, so on an install without it this import raises — and
    ``otaman approve``'s job is writing the decision, which must never fail
    because an MCP library is absent. A missed tombstone is recoverable
    (``otaman blocked migrate``); a refused approval is not.
    """
    try:
        from otaman_plugin.servers.bus_server import auto_tombstone_blocked

        cleared = auto_tombstone_blocked(root, msg_type, body)
    except Exception as exc:  # noqa: BLE001 - never block the decision
        UI.muted(f"  (blocked-entry terminator unavailable: {type(exc).__name__})")
        return
    for entry in cleared or []:
        UI.ok(f"Unblocked {entry.get('agent', '?')}: {entry.get('title', '?')}")


def _perform_rejection(
    target: dict,
    *,
    active_dir,
    acks_dir,
    root,
    comment: str,
    now_ts: str,
    now_iso: str,
) -> int:
    """Write the PRIVILEGED spec-change-rejected message (ledger-gated).

    Parallel to :func:`_perform_approval` so both the CLI `reject` path and the
    interactive console reuse one fail-closed privileged writer.
    """
    from otaman_cli.safety import record_privileged_confirmation

    proposer = target["fm"].get("from", "all")
    from otaman_cli.bus_stem_gate import bus_stem

    _stem = bus_stem()
    reject_slug = _stem.slugify(str(target["subject"]), max_len=30)
    reject_file = active_dir / _stem.build_filename(
        timestamp=now_ts,
        sender="human",
        recipient=proposer,
        slug=f"{reject_slug}-spec-change-rejected",
    )
    reason = comment or "No reason provided."

    reject_msg = f"""---
id: {now_ts}-rejected
from: human
to: {proposer}
priority: normal
type: spec-change-rejected
timestamp: {now_iso}
status: pending
---

## Subject: Rejected: {target["subject"].replace("Spec change request: ", "")}

The spec-change-request has been **rejected**.

**Reason**: {reason}

{_original_proposal(target)}
"""
    if not record_privileged_confirmation(
        message_id=f"{now_ts}-rejected",
        content=reject_msg,
        command="approve",
    ):
        return 1

    from otaman_cli.bus_write import BusMessageValidationError, assert_message_valid

    try:
        assert_message_valid(reject_msg, reject_file)  # bus-writer-self-validation 1.2
    except BusMessageValidationError as exc:
        UI.error("Refusing to write spec-change-rejected message — failed self-validation:")
        for e in exc.errors:
            UI.muted(f"  - {e}")
        return 1

    ack_file = human_ack_path(acks_dir, target["stem"])
    ack_file.write_text("rejected\n", encoding="utf-8")  # idempotent, see above
    from otaman_cli.bus_write import write_message_exclusive

    reject_file = write_message_exclusive(reject_file, reject_msg)

    _terminate_blocked_entries(root, "spec-change-rejected", reject_msg)
    # A rejection supersedes the notice just as an approval does — arguably more so,
    # since "approval pending" on a rejected SCR is not merely stale but wrong.
    for stem in _resolve_approval_pending(active_dir, acks_dir, target["stem"], "rejected"):
        UI.ok(f"  resolved spec-approval-pending: {stem}")

    UI.header("Proposal Rejected")
    UI.error(f"Rejected: {target['subject']}")
    UI.kv("From", UI.agent(target["fm"].get("from", "?")))
    UI.kv("Reason", reason)
    UI.kv("Notification sent to", UI.agent(proposer))
    return 0


# ---------------------------------------------------------------------------
# hitl 1.3 — insecure chat-approval fallback (two-step read-to-confirm)


def _chat_reason_if_unavailable() -> str | None:
    """Why chat approval is unavailable, or None if it IS the active path.

    Returns a human-facing refusal reason honoring the design's precedence:
    autonomous marker > stronger adapter enrolled > flag off.
    """
    from otaman_cli.hitl import chat_fallback as cf
    from otaman_cli.hitl.adapters import STRENGTH_CHAT, registered_adapters
    from otaman_cli.hitl.config import load_hitl_config

    if cf.is_autonomous_context():
        return (
            f"refused: this session is marked autonomous "
            f"(OTAMAN_SESSION_MODE={cf.session_mode()}). Chat approval requires a "
            "human-attended session."
        )
    if not cf.chat_approval_enabled(load_hitl_config()):
        return (
            "chat approval is not enabled. A tenant admin must set "
            "`allow_insecure_chat_approval: true` in ~/.otaman/hitl.yaml "
            "(it is insecure by design and tenant-only)."
        )
    stronger = [
        a.name
        for a in registered_adapters()
        if a.strength > STRENGTH_CHAT and a.name != "chat" and a.is_configured()
    ]
    if stronger:
        return (
            f"refused: a stronger confirmation adapter is enrolled "
            f"({', '.join(sorted(stronger))}); "
            "chat fallback is disabled while it is configured (no silent downgrade)."
        )
    return None


def _chat_request(target: dict) -> int:
    """`approve request <stem>` — mint + append the read-to-confirm phrase."""
    import secrets
    import time
    from datetime import datetime, timezone

    from otaman_cli.hitl import chat_fallback as cf
    from otaman_cli.hitl.commands import _human_id

    reason = _chat_reason_if_unavailable()
    if reason is not None:
        UI.error(reason)
        return 1

    state = cf.chat_state_path()
    audit_path = cf.chat_audit_path()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if cf.daily_cap_reached(state, today):
        UI.error(
            f"daily chat-approval limit reached ({cf.DAILY_CAP}/day). Try again tomorrow "
            "or use a stronger adapter."
        )
        return 1

    stem = target["stem"]
    human = _human_id()
    sid = cf.session_id()
    phrase = cf.generate_phrase()
    nonce_id = secrets.token_hex(4)
    nonce = cf.ChatNonce(
        stem=stem,
        nonce_id=nonce_id,
        phrase=phrase,
        human_id=human,
        session_id=sid,
        created_at=int(time.time()),
    )
    cf.append_phrase_to_proposal(target["file"], phrase, stem=stem, nonce_id=nonce_id)
    cf.record_request(state, nonce, today=today)
    cf.audit(
        audit_path,
        action="request",
        stem=stem,
        nonce_id=nonce_id,
        human_id=human,
        session_id=sid,
        outcome="phrase-minted",
        timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )

    UI.header("Chat approval — confirmation phrase appended")
    UI.warn("This is the INSECURE chat fallback (friction + audit, not cryptographic proof).")
    UI.kv("Proposal", str(target["file"]))
    UI.info(
        "Open and READ the proposal above. Copy the confirmation phrase from its END, then run:"
    )
    UI.action(f"otaman approve confirm {stem} <phrase>")
    UI.muted(
        f"The phrase expires in {cf.PHRASE_TTL_SECONDS // 60} min (re-run request for a fresh one)."
    )
    UI.muted(
        "The phrase is intentionally NOT printed here — it lives only in the "
        "proposal you must read."
    )
    return 0


def _chat_confirm(
    target: dict, phrase: str | None, *, active_dir, acks_dir, root, comment: str
) -> int:
    """`approve confirm <stem> <phrase>` — verify the echo, then approve."""
    import time
    from datetime import datetime, timezone

    from otaman_cli.hitl import chat_fallback as cf
    from otaman_cli.hitl.commands import _human_id

    state = cf.chat_state_path()
    audit_path = cf.chat_audit_path()
    stem = target["stem"]
    human = _human_id()
    sid = cf.session_id()
    pending = cf.pending_nonce(state)
    nonce_id = pending.nonce_id if pending else "-"
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if not phrase:
        UI.error("Usage: otaman approve confirm <stem> <phrase>  (paste the phrase you read).")
        return 1

    ok, why = cf.verify_phrase(state, stem, phrase, now=int(time.time()))
    if not ok:
        # Refusal invalidated the nonce (in verify); clean the block off the doc.
        _strip_confirm_block(target["file"])
        cf.audit(
            audit_path,
            action="confirm",
            stem=stem,
            nonce_id=nonce_id,
            human_id=human,
            session_id=sid,
            outcome="refused",
            timestamp=now_iso,
        )
        UI.error(f"Chat approval refused — {why}")
        return 1

    # Phrase matched: clean the block, perform the identical privileged approval.
    _strip_confirm_block(target["file"])
    now_ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    rc = _perform_approval(
        target,
        active_dir=active_dir,
        acks_dir=acks_dir,
        root=root,
        comment=comment,
        now_ts=now_ts,
        now_iso=now_iso,
    )
    outcome = "approved" if rc == 0 else "approval-write-failed"
    cf.audit(
        audit_path,
        action="confirm",
        stem=stem,
        nonce_id=nonce_id,
        human_id=human,
        session_id=sid,
        outcome=outcome,
        timestamp=now_iso,
    )
    if rc == 0:
        _emit_chat_notice(active_dir, stem=stem, human=human, now_ts=now_ts, now_iso=now_iso)
        UI.muted(
            "Provenance: this approval used the INSECURE chat fallback — a bus notice was posted."
        )
    return rc


def _strip_confirm_block(doc_path) -> None:
    from otaman_cli.hitl import chat_fallback as cf

    try:
        text = doc_path.read_text(encoding="utf-8")
    except OSError:
        return
    doc_path.write_text(cf.strip_phrase_block(text), encoding="utf-8")


def _emit_chat_notice(active_dir, *, stem: str, human: str, now_ts: str, now_iso: str) -> None:
    """Surface on the bus that the insecure chat path was used (design: audit +
    surfacing). Non-privileged info; distinct from the approval broadcast."""
    notice = f"""---
id: {now_ts}-chat-approval-notice
from: hitl-audit
to: human
priority: normal
type: info
timestamp: {now_iso}
status: pending
---

## Subject: Insecure chat-approval used for {stem}

A spec-change was approved via the INSECURE chat fallback
(`hitl.allow_insecure_chat_approval`) by **{human}**. This mode is friction +
audit, not cryptographic proof of humanness. If you did not perform this
confirmation, review ~/.otaman/hitl-chat-audit.log and rotate trust.
"""
    # An audit notice that silently overwrites another audit notice is the one
    # message on this path that must never be lost.
    from otaman_cli.bus_stem_gate import bus_stem
    from otaman_cli.bus_write import write_message_exclusive

    write_message_exclusive(
        active_dir
        / bus_stem().build_filename(
            timestamp=now_ts,
            sender="hitl-audit",
            recipient="human",
            slug="chat-approval-notice",
        ),
        notice,
    )


register(
    CommandSpec(
        name="approve",
        handler=cmd_approve,
        help="Review/approve agent-initiated spec-change-requests",
    )
)
