"""`otaman check` — migrated from main.py.

Previously relied on main()'s shared flag loop to pre-parse
--hide-broadcast-older-than into a keyword arg before calling in. Folded
that parsing into cmd_check itself (F021/F022: it was check-exclusive, so
the flag-loop branch and variable are removed entirely, not just
duplicated).
"""

from __future__ import annotations

import re
from pathlib import Path

from otaman_cli import approval_link as _approval_link
from otaman_cli import bus_message_kind as _bus_kind
from otaman_cli.bus_paths import _get_agent_ack_status, _resolve_bus_paths
from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.commands.bus_messaging import _file_is_for_agent
from otaman_cli.commands.status_cluster import cmd_fleet_status
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.ui import UI, C


def _render_awaiting_tick(root: Path) -> None:
    """Filed task-completes that tasks.md has not caught up with (tcr 2.2).

    Rendered only when non-zero, so a healthy fleet stays quiet — but NEVER as a
    silent nothing when the count could not be taken. A zero that means "did not
    look" is the state that hid ~2 weeks of unapplied completes on pmeets while
    the lens read 5/11 against a real 11/11.
    """
    try:
        from otaman_cli import spec_sweep
        from otaman_cli.commands.spec import _specs_changes_dir, _sweep_config

        changes_dir = _specs_changes_dir(root)
        if changes_dir is None:
            return  # no specs repo here — nothing to be behind on
        count, note = spec_sweep.awaiting_tick(root, changes_dir, _sweep_config(root))
    except Exception:  # noqa: BLE001 - a drift counter must never break `check`
        # Deliberately silent rather than NOT CHECKED: this path means the
        # counter itself is broken, and `check`'s job is the bus. Shouting here
        # would bury the messages the operator actually came for.
        return
    if count is None:
        print()
        UI.warn(f"  Awaiting tick: NOT CHECKED — {note}")
        return
    if count:
        print()
        UI.warn(f"  Awaiting tick: {count} filed task(s) not yet applied to tasks.md")
        UI.muted("    `otaman spec sweep` to see them; `--apply` to apply them.")


#: How many read-acked messages `check` previews before pointing at
#: `--read-acked`. Not a guess: the uncapped list was 1256 lines on this bus.
_READ_ACKED_PREVIEW = 10


#: The detail line's trailing field. The STEM is promoted to the bullet because it
#: is the token `otaman read` and `otaman ack` actually take; the `id` is demoted
#: here and shown ONLY when it differs, so cli-sent messages (where id == stem)
#: do not print the same string twice.
#:
#: Measured 2026-12-27: `id` is NOT unique. 529 ids are held by more than one
#: file and 104 of those are genuinely DIFFERENT messages — a commit hash is a
#: COMMIT identity, so any tool emitting two messages per commit reuses one id
#: (20261227T055252). 390 of 6497 ids are ambiguous under `read`'s substring
#: match. The stem carries sender, recipient and slug and is unique, which is why
#: the ack ledger keys on it.
#:
#: So the most prominent token in this output used to be the one most likely to
#: fail when pasted into the next command, while the one that always works sat in
#: the dim line underneath.
def _detail_line(m: dict) -> str:
    base = f"{m['type']} | {m['timestamp']}"
    mid, stem = str(m.get("id") or ""), str(m.get("stem") or "")
    return f"{base} | id: {mid}" if mid and mid != stem else base


def cmd_check(args: list[str]) -> int:
    """Check messages for an agent."""
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman check [<agent>]")
        UI.muted("  Lists pending bus messages for you, or for the named agent.")
        UI.muted("  --hide-broadcast-older-than <hours>  hide older broadcasts")
        return 0

    # dfs 1.1 again, and this verb is the worst place in the CLI for it: the argv
    # loop below ends in `positional.append`, and `positional[0]` becomes the AGENT
    # NAME. So a flag-shaped typo did not vanish — it selected the mailbox of an
    # agent that does not exist, and `check` rendered it at exit 0.
    #
    # What that looks like depends on bus history, which is why it went unnoticed:
    # a phantom agent has no ack files, so on a FRESH bus its mailbox is empty and
    # on a MATURE one every broadcast ever sent counts as pending for it. Measured
    # 2026-12-26 across three tenants — a seeded fixture with 3 directed messages
    # showed 0 of them under `--all`, `--unread`, `--mine`, `--json`, `-a`; the live
    # bus showed `409 pending | 0 read | 0 resolved` for `--zz-bogus` against 359
    # genuinely pending. The `0 read | 0 resolved` is the fingerprint: no ack
    # history exists for a name nobody has ever used.
    #
    # Every agent is instructed to run this verb after every few tool calls and to
    # never let pending messages exceed three, so a silent wrong mailbox here is a
    # coordination failure rather than a cosmetic one. Refuse instead.
    if unknown := unknown_flags(args, {"--hide-broadcast-older-than", "--read-acked"}):
        UI.error(f"Unknown flag(s) for `otaman check`: {', '.join(unknown)}")
        UI.muted("  Usage: otaman check [<agent>] [--read-acked]")
        UI.muted("  Flags: --hide-broadcast-older-than <hours>, --read-acked.")
        UI.muted("  A flag-shaped token would be read as an AGENT NAME, showing you")
        UI.muted("  a mailbox that is not yours — so this refuses rather than guessing.")
        return 2

    hide_broadcast_hours: int | None = None
    show_all_read = False
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--read-acked":
            show_all_read = True
            i += 1
        elif args[i] == "--hide-broadcast-older-than" and i + 1 < len(args):
            try:
                hide_broadcast_hours = int(args[i + 1])
            except ValueError:
                UI.warn(
                    f"--hide-broadcast-older-than expects an integer (hours); "
                    f"ignoring '{args[i + 1]}'"
                )
            i += 2
        else:
            positional.append(args[i])
            i += 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    # Determine agent: explicit arg → OTAMAN_AGENT/CWD→repo→owner → .otaman agent:
    agent = resolve_agent_identity(root, explicit=positional[0] if positional else None)
    if not agent:
        UI.error("No agent specified and identity could not be resolved.")
        UI.muted(
            "  Sources tried: OTAMAN_AGENT env, .otaman agent: field (CWD walk), "
            ".agents/current-agent"
        )
        UI.muted(
            "  Fix: set OTAMAN_AGENT env var, or run 'otaman init --update' "
            "to write per-repo .otaman files"
        )
        UI.muted("Usage: otaman check <agent-name>")
        return 1

    try:
        import yaml

        # `yaml.safe_load` is the PURE-PYTHON parser, and this verb calls it once
        # per bus message. Profiled on the live program (7667 messages): 18.85s of
        # 22.3s — 84% of the whole verb — inside `yaml.load`, from 7667 calls.
        #
        # libyaml is installed and was simply unused. Measured on this program's
        # real frontmatter: 580 us/parse with SafeLoader against 91 us with
        # CSafeLoader, a 6.3x difference, which is 4.45s -> 0.70s across the bus.
        #
        # `yaml_fast.fast_parse` already picks the fastest available safe loader
        # and falls back to the pure-Python class where PyYAML ships without the C
        # extension. Its docstring names THIS case — "message frontmatter, for
        # instance, where there are thousands of small documents" — so the helper
        # was written for this path and this path was not using it.
        #
        # Equivalence was established by EXECUTION, not by reading the loaders:
        # every one of the 11446 messages in the live bus was parsed with both and
        # compared. Zero disagreements, zero files where either loader raised.
        from otaman_cli.yaml_fast import fast_parse
    except ImportError:
        UI.error("PyYAML required. Install with: pip install pyyaml")
        return 2

    active_dir, acks_dir = _resolve_bus_paths(root)

    if not active_dir.is_dir():
        print("No messages - bus directory doesn't exist yet.")
        return 0

    UI.header(f"Messages for: {agent}")

    # Parse messages
    messages = []
    total = {"pending": 0, "read": 0, "resolved": 0}
    # cofounder-agent bug report 20260811T202643: a file check cannot parse
    # used to be skipped SILENTLY — a trust-critical delivery gap (a pending
    # message no one knows exists). Collect and warn instead.
    unparseable: list[str] = []

    # Resolved once, outside the loop: `otaman check` iterates the whole active
    # dir, and the gate's probe is not worth repeating per message.
    from otaman_cli.frontmatter_gate import frontmatter

    _fm_api = frontmatter()

    for f in sorted(active_dir.glob("*.md")):
        try:
            content = f.read_text(encoding="utf-8")
            fm_match = re.match(r"^---\n(.+?)\n---", content, re.DOTALL)
            if not fm_match:
                unparseable.append(f.name)
                continue
            fm = fast_parse(fm_match.group(1))
            if not isinstance(fm, dict):
                unparseable.append(f.name)
                continue

            # Per-file recipient designation lives in the FILENAME, not the
            # frontmatter: CC fan-out copies all carry the full `cc:` list,
            # so an `agent in cc` test surfaces every OTHER recipient's copy
            # too — permanently-pending noise this agent can never ack
            # (`otaman ack` correctly refuses non-own copies). Use the same
            # predicate ack uses so check and ack agree on ownership; it
            # keeps the comma-tolerant `to:` fallback for legacy
            # multi-recipient files (notify-change-fanout) and `to: all`
            # broadcasts.
            if not _file_is_for_agent(f.stem, fm, agent):
                continue

            # Per-agent status from ack files
            status = _get_agent_ack_status(f.stem, agent, acks_dir)
            total[status] = total.get(status, 0) + 1

            # Extract subject
            subject = ""
            body_start = content.split("---", 2)[-1] if content.count("---") >= 2 else ""
            for line in body_start.splitlines():
                if line.strip().startswith("## Subject:"):
                    subject = line.strip().replace("## Subject:", "").strip()
                    break

            # task-sequencing-contract 1.2 — advisory waiting-state for
            # sequenced assignments with unsatisfied depends-on.
            seq_waiting = None
            if fm.get("type") == "task-assignment" and fm.get("depends-on"):
                from otaman_cli.sequencing import waiting_annotation

                seq_waiting = waiting_annotation(fm, body_start)

            messages.append(
                {
                    "id": fm.get("id", "?"),
                    "from": fm.get("from", "?"),
                    "to": str(fm.get("to", "")),
                    "seq_waiting": seq_waiting,
                    "priority": fm.get("priority", "normal"),
                    "type": fm.get("type", "?"),
                    "status": status,
                    "timestamp": str(fm.get("timestamp", "")),
                    "subject": subject,
                    "file": f.name,
                    "stem": f.stem,
                    # inter-agent-request-response-contract (tasks 2.1, 2.2)
                    "expects_response": bool(fm.get("expects-response")),
                    "response_effort": fm.get("response-effort"),
                    "response_deadline": fm.get("response-deadline"),
                    "reply_to": fm.get("reply-to"),
                    # bus-cc-routing task 2.2 — `x-cc: true` marks a CC copy
                    "is_cc": _fm_api.is_cc_copy(fm),
                }
            )
        except (OSError, yaml.YAMLError):
            unparseable.append(f.name)
            continue

    # bus-cc-routing task 2.2 — partition CC copies into their own bucket so
    # the primary-messages section stays focused. CC copies still respect the
    # status filter (pending vs read/resolved).
    primary_messages = [m for m in messages if not m.get("is_cc")]
    cc_messages = [m for m in messages if m.get("is_cc")]

    # Display pending first, then others (primary only — CC has its own section)
    pending = [m for m in primary_messages if m["status"] == "pending"]
    other = [m for m in primary_messages if m["status"] != "pending"]
    cc_pending = [m for m in cc_messages if m["status"] == "pending"]
    cc_other = [m for m in cc_messages if m["status"] != "pending"]

    hidden_broadcasts = 0
    # Apply --hide-broadcast-older-than filter (D4)
    if hide_broadcast_hours is not None and hide_broadcast_hours > 0:
        from datetime import datetime, timedelta, timezone

        cutoff = datetime.now(timezone.utc) - timedelta(hours=hide_broadcast_hours)

        def _is_old_broadcast(m: dict) -> bool:
            if m.get("to") != "all":
                return False
            ts_str = m.get("timestamp", "")
            if not ts_str:
                return False
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                return ts < cutoff
            except ValueError:
                return False

        _before = len(pending)
        pending = [m for m in pending if not _is_old_broadcast(m)]
        hidden_broadcasts = _before - len(pending)

    # Task 2.1: tiebreaker sort within priority band — expects-response,
    # response-effort, timestamp. See response_contract.make_sort_key.
    from otaman_cli.response_contract import (
        deadline_is_imminent as _deadline_imminent,
    )
    from otaman_cli.response_contract import (
        make_sort_key as _sort_key,
    )

    pending.sort(key=_sort_key)

    if pending:
        for m in pending:
            broadcast_label = " (broadcast)" if m.get("to") == "all" else ""
            # Task 2.2: surface [DEADLINE] indicator for imminent response-deadline
            deadline_label = ""
            if _deadline_imminent(m.get("response_deadline")):
                deadline_label = f" {C.RED}[DEADLINE {m['response_deadline']}]{C.RESET}"
            waiting_label = ""
            if m.get("seq_waiting"):
                waiting_label = f" {C.YELLOW}[{m['seq_waiting']}]{C.RESET}"
            UI.bullet(
                f"{m['stem']} from {UI.agent(m['from'])} "
                f"[{UI.priority(m['priority'])}]{broadcast_label}{deadline_label}{waiting_label}"
            )
            print(f"    {m['subject']}")
            UI.muted(_detail_line(m))
            print()
    else:
        # "NONE" AND "NONE SHOWN" ARE DIFFERENT CLAIMS. `total['pending']` counts
        # every pending message; this list is narrowed to PRIMARY recipients and
        # then filtered by --hide-broadcast-older-than. When the narrowing empties
        # it, the old branch said "No pending messages." while the Summary line
        # three lines down said `N pending`.
        #
        # Reproduced 2026-12-27: one pending item, an old broadcast, hidden by
        # `--hide-broadcast-older-than 1` -> "No pending messages." printed
        # alongside "Summary: 1 pending". Two numbers for one population, which is
        # the self-contradiction this verb was already carrying.
        #
        # Same rule as the NOT-CHECKED verdict one layer up: a surface that
        # withheld something must not report nothing. The counts come from the
        # same `total`/`cc_pending` the Summary uses, so the two cannot drift.
        withheld = []
        if hidden_broadcasts:
            withheld.append(
                f"{hidden_broadcasts} old broadcast(s) hidden by --hide-broadcast-older-than"
            )
        if cc_pending:
            withheld.append(f"{len(cc_pending)} pending as a CC copy (listed below)")
        if withheld:
            UI.muted(f"No pending messages addressed directly to you — but {withheld[0]}.")
            for extra in withheld[1:]:
                UI.muted(f"  Also {extra}.")
            if hidden_broadcasts:
                UI.muted("  Re-run without --hide-broadcast-older-than to see them.")
        else:
            UI.muted("No pending messages.")
        print()

    if other:
        read_items = [m for m in other if m["status"] == "read"]
        resolved_count = sum(1 for m in other if m["status"] == "resolved")
        UI.muted(f"Also: {len(read_items)} read, {resolved_count} resolved")

        # A COUNT IS NOT A LIST. `--read` is documented as "keeps it visible", and
        # until now this line was the only trace: the message left the pending
        # section and nothing rendered it back, so the state meant "seen, not dealt
        # with" to the operator and "gone" to every surface.
        #
        # The cost is measured, not hypothetical. bridge-agent traced two May
        # dispatches that were acked `read`, never queued, and stayed invisible for
        # SEVEN MONTHS — 31 open tasks across 11 changes, with bridge the only
        # non-spec agent still blocking multi-tenant-org-runtime
        # (20261226T082202). The fleet's own busy-handling rule routes work into
        # this state: "ack as `read`, add to queue, finish current task first".
        # Across two tenants: 186 read-acked for core-agent and 294 for cli-agent,
        # ZERO of them rendering anywhere.
        #
        # A SECTION rather than a flag, deliberately: `check` takes no flags worth
        # the risk — a flag-shaped token here is read as an agent name, which is the
        # defect fixed alongside this. So the recovery cannot be something the
        # operator has to ask for.
        if read_items:
            # CAPPED, and the cap is the whole reason this is usable. Shipping the
            # list uncapped (#387) added 1256 lines to `otaman check` on this bus
            # and pushed the PENDING section 992 lines up the scrollback — a fix
            # that buried the thing the verb exists for under the backlog it had
            # just revealed. 293 read-acked here, 186 for core-agent.
            #
            # OLDEST FIRST, because staleness is the signal: the incident this
            # section exists for was seven months old. `primary_messages` is built
            # from `sorted(active_dir.glob("*.md"))` and every stem begins with its
            # timestamp, so this list is already oldest-first — asserted by test
            # rather than trusted, since it is an ordering inherited from a glob.
            shown = read_items if show_all_read else read_items[:_READ_ACKED_PREVIEW]
            print()
            UI.muted("  Read, not resolved — acked `read` and still yours to finish:")
            if len(shown) < len(read_items):
                UI.muted(f"  Oldest {len(shown)} of {len(read_items)}:")
            for m in shown:
                UI.bullet(f"{m['stem']} from {UI.agent(m['from'])} [{UI.priority(m['priority'])}]")
                print(f"    {m['subject']}")
                UI.muted(_detail_line(m))
            if len(shown) < len(read_items):
                UI.muted(
                    f"  ... and {len(read_items) - len(shown)} more — "
                    f"`otaman check --read-acked` lists them all."
                )

    # bus-cc-routing task 2.2 — CC (copies) section, ONLY when present.
    # Visually lighter than primary: `·` bullet instead of `*`, includes
    # the `to` field so the reader sees who the primary recipient was.
    if cc_pending or cc_other:
        print()
        UI.muted("CC (copies):")
        for m in cc_pending:
            broadcast_label = " (broadcast)" if m.get("to") == "all" else ""
            print(
                f"  · {m['stem']} to {UI.agent(m['to'])} from "
                f"{UI.agent(m['from'])} [{UI.priority(m['priority'])}]{broadcast_label}"
            )
            if m.get("subject"):
                print(f"      {m['subject']}")
            UI.muted(f"    {_detail_line(m)}")
        if cc_other:
            cc_read = sum(1 for m in cc_other if m["status"] == "read")
            cc_resolved = sum(1 for m in cc_other if m["status"] == "resolved")
            UI.muted(f"  Also (CC): {cc_read} read, {cc_resolved} resolved")

    if unparseable:
        print()
        UI.warn(
            f"{len(unparseable)} file(s) in the active bus could not be parsed "
            "and are NOT listed above:"
        )
        for name in unparseable[:5]:
            UI.muted(f"  - {name}")
        if len(unparseable) > 5:
            UI.muted(f"  ... and {len(unparseable) - 5} more")
        UI.muted("  One of them may be a message addressed to you. Inspect the file directly.")

    # spec-gate-hardening 1.4 — the current agent's OWN changes awaiting human
    # approval/ratification: the spec-approval-pending items it enqueued at
    # propose time (they're addressed `to: human`, so they never appear in the
    # agent's normal pending list — surface them here by `from == agent`).
    #
    # The item is enqueued at propose time and NEVER removed when the decision
    # lands, so membership alone says only "a proposal was filed once" — it is not
    # evidence that anything is still awaited. Reading it as the latter reported
    # three of cli-agent's approved SCRs as "Approval pending" for two days after
    # 20261223T134936 approved them, which is precisely the ghost `decided_stems`
    # was written to kill (see approval_link's header: deploy-agent, 2026-10-06).
    # That fix was wired into the BLOCKED section below and never into this one.
    # So: resolve each item's back-link and render the verdict, never the filing.
    awaiting: list[tuple[str, str]] = []
    settled: list[tuple[str, str, str]] = []
    verdicts = {}
    if active_dir.is_dir():
        try:
            verdicts = _approval_link.decided_stems(active_dir, active_dir.parent / "archive")
        except OSError:
            # An unreadable bus is not an approval. Falling through with an empty
            # map keeps every item in `awaiting`, which over-reports rather than
            # silently clearing a live change off the human's review queue.
            verdicts = {}
        for f in sorted(active_dir.glob("*spec-approval-pending*.md")):
            try:
                content = f.read_text(encoding="utf-8")
            except OSError:
                continue
            fm_match = re.match(r"^---\n(.+?)\n---", content, re.DOTALL)
            if not fm_match:
                continue
            try:
                fm = fast_parse(fm_match.group(1))
            except yaml.YAMLError:
                continue
            if not isinstance(fm, dict) or fm.get("from") != agent:
                continue
            # The glob narrows by FILENAME; the frontmatter decides. A stem is built
            # from the subject, so an ordinary `info` message discussing a
            # spec-approval-pending item carries the phrase in its name. Three of
            # core-agent's did (20261225T120454), and #331 made them PERMANENT: they
            # have no SCR back-link because they are not proposals, so the
            # "no link found stays awaiting" rule pinned them to the human's queue,
            # and being addressed to cli-agent rather than human, nobody could ack
            # them away either.
            if not _bus_kind.is_declared_type(content, "spec-approval-pending"):
                continue
            subject = ""
            body_start = content.split("---", 2)[-1] if content.count("---") >= 2 else ""
            for line in body_start.splitlines():
                if line.strip().startswith("## Subject:"):
                    subject = line.strip().replace("## Subject:", "").strip()
                    break
            # The writer prefixes the subject with the state ("Approval pending: ").
            # Carrying that into a row headed [APPROVED] would print the old claim
            # and the new one side by side, so the prefix goes and the SECTION says
            # the state.
            if subject.startswith("Approval pending:"):
                subject = subject[len("Approval pending:") :].strip()
            scr_stem = _approval_link.parse_awaiting_scr(body_start)
            verdict = verdicts.get(scr_stem) if scr_stem else None
            if verdict:
                settled.append((subject or f.stem, f.stem, verdict))
            else:
                awaiting.append((subject or f.stem, f.stem))
    # F3: a spec-approval-pending item exists only for propose-flow SCRs — an
    # AUTHORED change awaiting the human's ratification (the original pmeets ask,
    # and every spec-agent change) has no such item. Also derive those from the
    # specs repo: not-research, not-yet-approved changes this agent owns
    # (spec_owner == agent, or requested_by names it).
    try:
        from otaman_cli.commands.spec import _specs_changes_dir

        changes_dir = _specs_changes_dir(root)
    except Exception:  # noqa: BLE001 - specs stack unavailable → skip this source
        changes_dir = None
    if changes_dir is not None:
        from otaman_core.spec_lifecycle import has_approval, is_research, read_openspec

        for d in sorted(p for p in changes_dir.iterdir() if p.is_dir() and p.name != "archive"):
            data = read_openspec(d / ".openspec.yaml")
            if not data or is_research(data) or has_approval(data):
                continue  # research / already-approved → not awaiting ratification
            owner = data.get("spec_owner")
            requested_by = str(data.get("requested_by") or "")
            if owner == agent or (agent and agent in requested_by):
                stage = data.get("stage") or "—"
                awaiting.append((f"{d.name} — awaiting ratification (stage={stage})", d.name))
    if awaiting:
        print()
        UI.header("Your changes awaiting approval/ratification")
        for subject, stem in awaiting:
            UI.bullet(f"{subject}  ({stem})")

    # Decided, but the pending item is still on the bus. Shown rather than hidden:
    # an approved SCR with no authored change is live work, and "it vanished from
    # check" is how an approval gets forgotten. The verdict is what's reported —
    # the one thing the old rendering asserted without ever looking.
    if settled:
        print()
        UI.header("Your proposals already DECIDED (pending item not yet cleared)")
        for subject, stem, verdict in settled:
            UI.bullet(f"[{verdict.upper()}] {subject}  ({stem})")
        # NOT `otaman ack` — measured 2026-12-25, immediately after shipping that
        # advice in #331: the item is addressed to `human`, so ack refuses it
        # ("none are addressed to cli-agent"). Prescribing a remedy the reader
        # cannot perform is the same unverified-surface class this section was
        # written to fix, so the line names who CAN clear it instead.
        UI.muted("  These items are addressed to `human` — only they can ack them, so the")
        UI.muted("  rows persist until then. The verdict above is the real state; treat")
        UI.muted("  these as decided, not as work awaiting the human.")

    _render_awaiting_tick(root)

    # Show blocked tasks (blocked-entry-lifecycle 1.4)
    blocked_file = root / ".agents" / "blocked" / f"{agent}.md"
    if blocked_file.exists():
        from otaman_cli.blocked_gate import blocked_entries

        mod = blocked_entries()
        if mod is None:
            return  # `check` must still run; the blocked section is omitted
        parse_entries, stale_reason = mod.parse_entries, mod.stale_reason

        # Parsing (and tombstone recognition) via the ONE parser — this used to
        # be a bespoke `<!--.*?-->` strip plus a `\n## Blocked: ` split, one of
        # the five divergent implementations that let the surface drift.
        entries = parse_entries(blocked_file.read_text(encoding="utf-8"))
        if entries:
            known = _known_refs(root)
            marked = [(e, stale_reason(e, known_refs=known)) for e in entries]
            live = [e for e, reason in marked if not reason]
            stale = [(e, reason) for e, reason in marked if reason]

            print()
            # The banner distinguishes live from stale: a list that is mostly
            # stale trains agents to ignore the one surface meant to tell them
            # they are genuinely blocked, so the count has to say which is which.
            headline = f"BLOCKED TASKS: {len(live)} live"
            if stale:
                headline += f", {len(stale)} stale"
            UI.blocked(headline)

            # A blocked entry has two KINDS and this surface only ever rendered one.
            # `awaiting-dependency` — an agent waiting on another AGENT's code — was
            # printed as "waiting for human approval", which is the opposite of true:
            # it tells the human they owe an approval while the task is waiting on a
            # sibling repo, and it hides WHO. Measured on this file with three live
            # dependency waits (core-agent ×2, bridge-agent), all three mislabelled.
            # The kind is already core's single-home property, inferred for legacy
            # entries that predate the field — this surface simply never asked.
            # Once for the whole section rather than per entry: it walks the bus.
            try:
                _decided = _approval_link.decided_stems(active_dir, active_dir.parent / "archive")
            except OSError:
                _decided = {}
            for entry in live:
                if entry.kind == mod.KIND_DEPENDENCY:
                    waiting_on = entry.get("blocked by")
                    who = f"waiting on {waiting_on}" if waiting_on else "waiting on a dependency"
                    UI.bullet(f"{entry.display_title} — {who}")
                    if not waiting_on:
                        # Never invented: an entry with no `Blocked by` names nobody,
                        # and saying so is what gets the field filled in.
                        UI.muted("  no `Blocked by` recorded — nobody is named as the blocker")
                    if entry.change:
                        UI.muted(f"Change: {entry.change}")
                    continue

                stem = entry.proposal
                # The verdict for this proposal, from the single home — which scans the
                # ARCHIVE too. Matching against `messages` (active only) missed a
                # decision the moment cleanup archived its broadcast, and 14 are
                # already archived.
                verdict = _decided.get(stem) if stem else None
                has_approval = verdict in ("approved", "dispositioned")
                has_spec_change = any(m["type"] == "spec-change" for m in messages)
                has_rejection = verdict == "rejected"
                if has_approval and has_spec_change:
                    UI.ok(f"READY TO RESUME: {entry.display_title}")
                    UI.ok("Specs updated — read them and continue implementation")
                elif has_approval:
                    UI.bullet(f"{entry.display_title} — approved, waiting for spec commit...")
                elif has_rejection:
                    UI.error(f"REJECTED: {entry.display_title} — read rejection reason and adapt")
                else:
                    UI.bullet(f"{entry.display_title} — waiting for human approval")
                if stem:
                    UI.muted(f"Proposal: {stem}")

            for entry, reason in stale:
                UI.bullet(f"[stale] {entry.display_title}")
                UI.muted(f"  {reason}")
            if stale:
                UI.muted("  Stale entries are reported, never auto-removed — clear with")
                UI.muted("  `otaman blocked clear <stem>` once you've confirmed they're done.")

    UI.kv(
        "Summary",
        f"{total.get('pending', 0)} pending | {total.get('read', 0)} read | "
        f"{total.get('resolved', 0)} resolved",
    )
    if pending:
        UI.muted("Use `otaman read <msg-stem>` to read a message")
        UI.muted("Use `otaman ack <msg-stem>` to acknowledge a message")

    # agent-status-presence task 1.10 — fleet section.
    _check_render_fleet(root)

    return 0


def _known_refs(root: Path) -> set[str]:
    """Every ref a blocked entry could legitimately point at (1.4).

    Two sources, both searched including their archives so a completed item is
    "resolved", not "vanished":
      * bus message stems — what an approval wait's ``**Proposal**:`` names;
      * change directory names — what a dependency wait's ``**Change**:`` names.

    Best-effort by design: a source that cannot be read contributes nothing, and
    an entry is only called stale when NOTHING can account for it. Under-reading
    here would mislabel live blocks as stale, which is the more damaging error —
    so every failure degrades toward "live".
    """
    refs: set[str] = set()
    try:
        active_dir, _ = _resolve_bus_paths(root)
        bus_dir = active_dir.parent if active_dir.name == "active" else active_dir
        for path in bus_dir.rglob("*.md"):
            refs.add(path.stem)
    except Exception:  # noqa: BLE001 - unreadable bus → contributes nothing
        pass
    try:
        from otaman_cli.commands.spec import _specs_changes_dir

        changes_dir = _specs_changes_dir(root)
        if changes_dir is not None:
            for d in changes_dir.iterdir():
                if d.is_dir() and d.name != "archive":
                    refs.add(d.name)
            archive = changes_dir / "archive"
            if archive.is_dir():
                for d in archive.iterdir():
                    if d.is_dir():
                        refs.add(d.name)
                        # archived dirs are date-prefixed (2026-09-09-<slug>);
                        # a dependency wait names the bare slug.
                        parts = d.name.split("-", 3)
                        if len(parts) == 4:
                            refs.add(parts[3])
    except Exception:  # noqa: BLE001 - specs stack unavailable → contributes nothing
        pass
    return refs


def _check_render_fleet(root: Path) -> None:
    """Append fleet summary to `otaman check` output.

    Per design Q4:
      - Omit section entirely when all agents idle OR agent_presence is false
      - One-line compact summary when any agent is non-idle but none blocked
      - Full table when any agent is blocked
    """
    try:
        from otaman_cli.status import State, get_backend, is_agent_presence_enabled
    except Exception:
        return
    if not is_agent_presence_enabled(root):
        return
    try:
        records = get_backend(root).read_all()
    except NotImplementedError:
        return
    except Exception:
        return
    non_idle = [r for r in records if r.state != State.IDLE]
    if not non_idle:
        return

    has_blocked = any(r.state == State.BLOCKED for r in records)
    if has_blocked:
        # Full table — reuse the fleet command for consistency
        print()
        cmd_fleet_status([])
        return

    # Compact one-liner. Renders through the SHARED staleness rule so `check`
    # and `status` can never disagree about who is alive (status-heartbeat 1.2).
    from otaman_cli.status.staleness import (
        human_wait_note,
        is_stale,
        last_seen,
        render_state,
        ttl_seconds,
        waiting_age,
    )

    ttl = ttl_seconds(root)
    parts: list[str] = []
    for r in non_idle:
        if is_stale(r, ttl=ttl):
            # The claim and the last-seen time, not just the word "stale".
            parts.append(f"{r.agent} STALE (was {r.state.value}, {last_seen(r)})")
        elif note := human_wait_note(r):
            tag = r.task or r.change or "—"
            parts.append(f"{r.agent} waiting {waiting_age(r)}, {note} ({tag})")
        else:
            tag = r.task or r.change or "—"
            parts.append(f"{r.agent} {render_state(r, ttl=ttl)} ({tag})")
    print()
    UI.muted(f"Fleet: {' · '.join(parts)}")


register(
    CommandSpec(
        name="check",
        handler=cmd_check,
        help="Check pending messages for an agent (auto-detects from cwd)",
    )
)
