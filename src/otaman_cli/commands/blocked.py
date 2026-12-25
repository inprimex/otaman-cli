"""`otaman blocked` — migrated from main.py.

List, clear, or register blocked-task entries for the current agent.
Previously relied on main()'s shared flag loop to parse `--list`/
`--clear VALUE`/`--blocked-by NAME` before calling in with the parsed
values as keyword args; now parses its own flags from the raw argv
(F021/F022: one fewer command routed through the shared loop that
silently swallows unknown flags).
"""

from __future__ import annotations

import re
from pathlib import Path

from otaman_cli.commands import CommandSpec, register, unknown_flags
from otaman_cli.identity import find_project_root, not_in_project_message, resolve_agent_identity
from otaman_cli.ui import UI

#: Flags `otaman blocked` accepts, and which of them take a value. dfs 4.11.
_BLOCKED_FLAGS: frozenset[str] = frozenset(
    {"--list", "--clear", "--change", "--blocked-by", "--apply", "--help", "-h"}
)
_BLOCKED_VALUE_FLAGS: frozenset[str] = frozenset({"--clear", "--change", "--blocked-by"})


def _strip_values(args: list[str], value_flags: frozenset[str]) -> list[str]:
    """Drop each value-taking flag's VALUE, so a value is never read as a flag."""
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        out.append(a)
        if a in value_flags:
            skip = True
    return out


def cmd_blocked(args: list[str]) -> int:
    """List, clear, or register blocked tasks for the current agent.

    `otaman blocked --list`              — list blocked entries (current agent)
    `otaman blocked --clear <value>`     — remove a blocked entry (current agent).
                                            Matches the exact title first; if
                                            nothing matches exactly, falls back
                                            to a substring-of-title or Proposal
                                            stem match (issue #94).
    `otaman blocked clear <stem>`        — tombstone any matching entry across
                                            ALL agents' files by Proposal stem
                                            (auto-clear-blocked-entries 2.1)
    `otaman blocked <slug> [--change SLUG] [--blocked-by NAME]`
                                         — register a new blocked entry and set
                                            status (1.8). `--change` is the
                                            entry's stable ref; without one,
                                            core's reader reports the entry as
                                            stale, because there is nothing it
                                            could be resolved against.
    """
    # `-h`/`--help` must win over positional parsing: the `<slug>` form turns a
    # positional into content, so a bare `--help` would otherwise be registered
    # as a blocked entry titled "--help" (the propose/team footgun class —
    # cofounder-agent hit it 2026-09-03).
    # dfs 4.1/4.11 (spec-agent, 20261225T231509, measured on installed v0.5.26):
    # the help guard below was added because `otaman blocked --help` registered an
    # entry titled "--help". It fixed HELP and nothing else — `otaman blocked
    # --zzz-not-a-flag` still exited 0 and WROTE two files,
    # "[+] Registered blocked task: --zzz-not-a-flag", because the leading `--` is
    # never tested for flag-shape before the token lands in the <slug> slot. One
    # root cause across four verbs: the token is not refused as an unknown flag
    # because the verb never sees a flag at all.
    if refusal := unknown_flags(_strip_values(args, _BLOCKED_VALUE_FLAGS), _BLOCKED_FLAGS):
        UI.error(f"Unknown flag(s) for `otaman blocked`: {', '.join(refusal)}")
        UI.muted("Nothing was registered. A flag-shaped token used to become the")
        UI.muted("entry's TITLE, so a typo silently created a blocked entry.")
        return 2

    if any(a in ("-h", "--help") for a in args):
        UI.muted("Usage: otaman blocked --list")
        UI.muted("       otaman blocked --clear <slug>")
        UI.muted("       otaman blocked clear <stem>")
        UI.muted("       otaman blocked migrate [--apply]   (one-time sweep, dry-run default)")
        UI.muted("       otaman blocked <slug> [--change SLUG] [--blocked-by NAME]")
        return 0

    list_mode = False
    clear_slug = ""
    blocked_by: str | None = None
    change_ref: str | None = None
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--list":
            list_mode = True
            i += 1
        elif args[i] == "--clear" and i + 1 < len(args):
            clear_slug = args[i + 1]
            i += 2
        elif args[i] == "--blocked-by" and i + 1 < len(args):
            blocked_by = args[i + 1]
            i += 2
        elif args[i] == "--change" and i + 1 < len(args):
            change_ref = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    # auto-clear-blocked-entries task 2.1 — `otaman blocked clear <stem>`
    # subcommand: search all `.agents/blocked/*.md` for entries whose
    # `- **Proposal**: <stem>` line matches, and tombstone them with
    # reason `manually-cleared`.  Idempotent (no-match exits 0).
    if len(positional) >= 2 and positional[0] == "clear":
        return _cmd_blocked_clear_by_stem(root, positional[1])

    # blocked-entry-lifecycle 1.5 — one-time migration sweep (dry-run default).
    if positional and positional[0] == "migrate":
        return _cmd_blocked_migrate(root, apply="--apply" in args)

    # `otaman blocked list` — the verb-shaped form every other noun already uses
    # (`project list`, `human list`, `policy list`, `connection list`). Without
    # it, `blocked list` fell through to "register a slug" and SILENTLY created
    # a blocked entry literally named "list" — found by running it against the
    # live program while picking Setup entries (console-ia 5.2). A read that
    # writes is the worst kind of surprise, and `list` is not a plausible slug.
    if positional == ["list"]:
        list_mode = True
        positional = []

    agent = resolve_agent_identity(root) or "unknown-agent"
    blocked_file = root / ".agents" / "blocked" / f"{agent}.md"

    if list_mode:
        if not blocked_file.is_file():
            print("No blocked tasks.")
            return 0
        # Consumes core's parser like every other path in this file
        # (shared-logic-single-home). This was the SEVENTH surface-local entry
        # regex, found by slsh gate 2.1 on v0.5.13 — it predated the
        # consolidation and was missed while the migrate/sweep paths below were
        # converted.
        #
        # It was not merely duplicate, it LOST rows: the inline pattern required
        # `## Blocked: <space><title>`, so a malformed entry (empty or
        # space-less title) never matched and simply did not appear. A three
        # entry fixture printed two lines with no indication a third existed —
        # a read surface silently disagreeing with core, the console and MCP,
        # all of which show `[malformed]`. It also excluded tombstones only by
        # accident of the `^` anchor against wrapped lines.
        from otaman_cli.blocked_gate import REMEDY, blocked_entries

        mod = blocked_entries()
        if mod is None:
            UI.error(REMEDY)
            return 1

        text = blocked_file.read_text(encoding="utf-8")
        entries = mod.parse_entries(text)
        if not entries:
            print("No blocked tasks.")
            return 0
        for entry in entries:
            # `get`, not `fields[...]`: core lowercases its keys, and the
            # accessor is the documented case-insensitive way in.
            since = entry.get("Blocked since")
            # `display_title` is what makes a malformed entry VISIBLE as
            # `[malformed]` here, identically to every other surface.
            print(f"{entry.display_title}" + (f"  (since {since})" if since else ""))
            proposal = entry.proposal or entry.get("Proposal")
            if proposal:
                UI.muted(f"  proposal: {proposal}")
        return 0

    if clear_slug:
        return _cmd_blocked_clear(blocked_file, clear_slug)

    # agent-status-presence task 1.8 — register a new blocked entry +
    # set status. `otaman blocked <slug> [--blocked-by NAME]`.
    if positional:
        slug = positional[0].strip()
        if not slug:
            UI.error("Empty blocked slug")
            return 1
        from datetime import datetime, timezone

        from otaman_cli.blocked_gate import REMEDY, blocked_entries

        mod = blocked_entries()
        if mod is None:
            UI.error(REMEDY)
            return 1
        KIND_DEPENDENCY, render_entry = mod.KIND_DEPENDENCY, mod.render_entry

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        by = blocked_by or "human"
        # `--change` is the entry's STABLE REF, and without it this verb could
        # only ever write an entry core's own reader calls stale: `stale_reason`
        # returns "no stable ref recorded" for any entry with no ref, and nothing
        # on the write path supplied one. Registering
        # `llm-router-backend 1.4 ...` and then being told by `--list` that it
        # cannot be resolved is how this was found — the read surface was right
        # and the write surface could not satisfy it.
        #
        # A ref that names no change is refused rather than written: it would be
        # stale for the OTHER reason ("change X not found"), which reads like an
        # archived change rather than a typo. Same predicate `otaman complete`
        # uses, so the two verbs cannot disagree about what a change is.
        ref = (change_ref or "").strip()
        if ref:
            from otaman_cli.commands.complete import check_change_exists

            accepted, note = check_change_exists(root, ref)
            if not accepted:
                UI.error(f"--change {ref!r} is not a change: {note}")
                return 1
            if note:
                UI.warn(note)
        # blocked-entry-lifecycle 1.1 — ADDITIVE: the entry gains `Kind` so the
        # terminators can tell an approval wait (ended by a human decision) from
        # a dependency wait (ended by the work completing). Every other field
        # keeps its name and order, so the existing matcher is untouched. A
        # hand-registered block waits on work, not on an approval.
        entry = render_entry(
            slug,
            kind=KIND_DEPENDENCY,
            since=now_iso,
            ref=ref,
            ref_label="Change",
            extra={"Blocked by": by},
        )
        blocked_file.parent.mkdir(parents=True, exist_ok=True)
        existing = blocked_file.read_text(encoding="utf-8") if blocked_file.is_file() else ""
        if f"## Blocked: {slug}" in existing:
            UI.muted(f"Already blocked: {slug} (no change)")
        else:
            new_text = (existing.rstrip("\n") + "\n\n" + entry) if existing.strip() else entry
            blocked_file.write_text(new_text, encoding="utf-8")
            UI.ok(f"Registered blocked task: {slug}")
            UI.muted(f"  blocked_by: {by}")
            if ref:
                UI.muted(f"  change: {ref}")
            else:
                # Not a refusal — a wait on a human decision or an upstream
                # release has no change slug, and those are real. But the entry
                # WILL report as stale, and learning that from `--list` later
                # teaches nothing about how to avoid it.
                UI.warn(
                    "no --change ref: `otaman blocked --list` will report this "
                    "entry as stale (nothing to resolve it against)"
                )

        # Status hook — write blocked state
        _status_hook_after_blocked(root, agent, slug, by, change=ref)
        return 0

    UI.error("Specify --list, --clear <slug>, or pass a slug to register")
    UI.muted("  otaman blocked --list")
    UI.muted("  otaman blocked --clear <slug>          (title, substring, or Proposal stem)")
    UI.muted("  otaman blocked clear <proposal-stem>   (tombstones across ALL agents)")
    UI.muted("  otaman blocked migrate [--apply]       (one-time sweep; dry run by default)")
    UI.muted("  otaman blocked <slug> [--change SLUG] [--blocked-by NAME]")
    UI.muted("       --change is what makes the entry resolvable; without it it reads stale")
    return 1


def _cmd_blocked_clear(blocked_file: Path, clear_slug: str) -> int:
    """`otaman blocked --clear <value>` — remove a blocked entry (issue #94).

    Matching, most specific first:

    1. **Exact title.**
    2. **Exact stable ref** — the proposal stem of an approval wait, via core's
       ``find_by_ref``. Exact, not prefix: core's rule is that a stable id is
       exact, because a substring match over free text is how an unrelated entry
       gets cleared by someone else's completion.
    3. **Substring of the title** — free text, so more than one candidate
       REFUSES and lists them rather than guessing which was meant.

    Zero candidates reports "not found" and changes nothing, which also makes a
    second clear of the same entry a stated no-op rather than an error.

    Entries are removed by their own exact block text, so every neighbour —
    including a tombstoned or a malformed one — survives byte-identical.
    """
    if not blocked_file.is_file():
        UI.muted(f"No blocked task found: {clear_slug}")
        return 0

    # Consumes core's parser (the EIGHTH surface-local instance, spec-agent GO
    # 20260923T093222). Entries are removed by their own exact block text —
    # `BlockedEntry.block` — rather than by a reconstructed regex, so every
    # neighbour survives byte-identical. That is what scenario (d) is aimed at:
    # a title-keyed rewrite is precisely where a tombstoned or malformed
    # neighbour gets swallowed, and core #66 was that failure in the other
    # direction.
    from otaman_cli.blocked_gate import REMEDY, blocked_entries

    mod = blocked_entries()
    if mod is None:
        UI.error(REMEDY)
        return 1

    text = blocked_file.read_text(encoding="utf-8")
    entries = mod.parse_entries(text)

    def _remove(entry) -> int:
        remaining = text.replace(entry.block, "", 1).rstrip("\n")
        blocked_file.write_text(remaining + "\n" if remaining else "", encoding="utf-8")
        return 0

    # 1. Exact title.
    exact = [e for e in entries if e.title == clear_slug]
    if len(exact) == 1:
        _remove(exact[0])
        UI.ok(f"Cleared blocked task: {clear_slug}")
        return 0
    if len(exact) > 1:
        UI.error(f"'{clear_slug}' matches {len(exact)} blocked entries — be more specific")
        for e in exact:
            UI.muted(f"  {e.display_title}")
        return 1

    # 2. Exact stable ref (the proposal stem for an approval wait).
    #    EXACT, per core's own rule: a stable id is exact, and a substring match
    #    over free text is how an unrelated entry gets cleared by someone else's
    #    completion. A PREFIX of a stem therefore does not match — see the note
    #    in tests/test_blocked_clear_consumes_core.py.
    by_ref = mod.find_by_ref(text, clear_slug)
    if len(by_ref) == 1:
        _remove(by_ref[0])
        UI.ok(f"Cleared blocked task: {by_ref[0].display_title} (matched ref '{clear_slug}')")
        return 0
    if len(by_ref) > 1:
        UI.error(f"'{clear_slug}' matches {len(by_ref)} blocked entries — be more specific")
        for e in by_ref:
            UI.muted(f"  {e.display_title}")
        return 1

    # 3. Substring of the TITLE — free text, so ambiguity refuses rather than
    #    guessing which one the operator meant.
    partial = [e for e in entries if clear_slug in e.title]
    if not partial:
        UI.muted(f"No blocked task found: {clear_slug}")
        return 0
    if len(partial) > 1:
        UI.error(f"'{clear_slug}' matches {len(partial)} blocked entries — be more specific")
        for e in partial:
            UI.muted(f"  {e.display_title}")
        return 1
    _remove(partial[0])
    UI.ok(f"Cleared blocked task: {partial[0].display_title} (matched '{clear_slug}')")
    return 0


def _cmd_blocked_migrate(root: Path, *, apply: bool) -> int:
    """`otaman blocked migrate [--apply]` — the one-time sweep (1.5).

    Three rules, in order, and the first is the one the re-scope added:

    1. **A TOMBSTONED entry is already terminated.** Plugin wraps cleared entries
       in an HTML comment rather than deleting them, so a migration that didn't
       recognise the format would "migrate" work that is already done — putting
       closed entries back into the live set.
    2. **A live entry whose change is ARCHIVED is swept** (the backstop
       terminator): the work finished, nothing cleared the entry.
    3. **Everything else is REPORTED for human triage, never bulk-deleted.** A
       list that deletes what it cannot explain is how a genuinely-blocked item
       disappears silently — the same class of failure as never clearing at all,
       just in the other direction.

    Dry-run by default; ``--apply`` writes. A one-time destructive-ish sweep over
    every agent's file should have to be asked for twice.
    """
    from datetime import datetime, timezone

    from otaman_cli.blocked_gate import REMEDY, blocked_entries

    mod = blocked_entries()
    if mod is None:
        UI.error(REMEDY)
        return 1
    parse_entries, tombstone = mod.parse_entries, mod.tombstone

    blocked_dir = root / ".agents" / "blocked"
    if not blocked_dir.is_dir():
        UI.muted("No .agents/blocked/ directory — nothing to migrate.")
        return 0

    archived = _archived_change_refs(root)
    decided = _decided_proposal_stems(root)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    swept: list[tuple[str, str, str]] = []
    triage: list[tuple[str, str]] = []
    already_done = 0

    for path in sorted(blocked_dir.glob("*.md")):
        agent_name = path.stem
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        all_entries = parse_entries(text, include_tombstoned=True)
        already_done += sum(1 for e in all_entries if e.tombstoned)

        live = [e for e in all_entries if not e.tombstoned]
        # Two kinds of evidence that a live entry is actually finished:
        #   * its referenced CHANGE is archived (the backstop terminator), or
        #   * its PROPOSAL was approved/rejected — the same evidence 1.2's
        #     terminator uses, applied retroactively, which is exactly what a
        #     one-time migration is for. Without this second source the entire
        #     historical pile (all approval waits) is punted to triage wholesale
        #     and the migration cleans nothing.
        reasons: dict[str, str] = {}
        sweepable = []
        for e in live:
            if not e.ref:
                continue
            if e.ref in archived:
                reasons[e.ref] = "referenced change archived"
            elif e.ref in decided:
                reasons[e.ref] = "proposal approved/rejected"
            else:
                continue
            sweepable.append(e)
        for e in live:
            if e not in sweepable:
                triage.append((agent_name, e.display_title))
        if not sweepable:
            continue
        swept.extend((agent_name, e.display_title, reasons[e.ref]) for e in sweepable)
        if apply:
            updated = text
            for entry in sweepable:
                updated = tombstone(updated, [entry], reason=reasons[entry.ref], today=today)
            try:
                path.write_text(updated, encoding="utf-8")
            except OSError as exc:
                UI.warn(f"could not write {path}: {exc}")

    UI.header("Blocked-entry migration" + ("" if apply else " (dry run)"))
    UI.kv("already terminated (tombstoned)", str(already_done))
    if swept:
        UI.ok(f"{'Swept' if apply else 'Would sweep'}: {len(swept)} entry(ies) — already finished")
        for agent_name, title, why in swept:
            UI.muted(f"  {agent_name}: {title}")
            UI.muted(f"    reason: {why}")
    if triage:
        UI.warn(f"For human triage: {len(triage)} entry(ies) — NOT removed")
        for agent_name, title in triage:
            UI.muted(f"  {agent_name}: {title}")
        UI.muted("  These could not be explained automatically. Clear a confirmed-done one")
        UI.muted("  with `otaman blocked clear <proposal-stem>`; leave genuine blocks alone.")
    if not swept and not triage:
        UI.ok("Nothing to migrate — every live entry is accounted for.")
    if swept and not apply:
        UI.muted("")
        UI.muted("Dry run — re-run with `--apply` to write the sweeps.")
    return 0


#: Proposal stems look like `20260913T144246-cli-agent-to-human-spec-change-request`.
_PROPOSAL_STEM_RE = re.compile(r"\d{8}T\d{6}-[a-z0-9-]+-to-[a-z0-9-]+-[a-z0-9-]+")


def _decided_proposal_stems(root: Path) -> set[str]:
    """Proposal stems that already received an approval or rejection (1.5).

    This is the evidence 1.2's terminator will act on, applied retroactively —
    the reason a one-time migration exists at all. Scans the bus (active AND
    archive) for `spec-change-approved` / `spec-change-rejected` messages and
    pulls the proposal stems out of their bodies, using the same stem shape
    plugin's matcher uses.

    Best-effort: an unreadable bus yields an empty set, which sweeps nothing and
    sends everything to triage — the safe direction, since triage never deletes.
    """
    stems: set[str] = set()
    try:
        from otaman_cli.bus_paths import _resolve_bus_paths

        active_dir, _ = _resolve_bus_paths(root)
        bus_dir = active_dir.parent if active_dir.name == "active" else active_dir
    except Exception:  # noqa: BLE001 - unresolvable bus → nothing sweepable
        return stems
    # By frontmatter type, never by filename. A message whose SUBJECT mentions
    # an approval matched here and contributed its proposal stems as terminator
    # evidence — clearing a blocked entry on a message that approved nothing.
    from otaman_cli.bus_message_types import messages_of_type

    try:
        paths = messages_of_type(
            bus_dir, "spec-change-approved", "spec-change-rejected", recursive=True
        )
    except OSError:
        return stems
    for path in paths:
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            continue
        stems.update(_PROPOSAL_STEM_RE.findall(body))
    return stems


def _archived_change_refs(root: Path) -> set[str]:
    """Slugs of ARCHIVED changes — the backstop terminator's evidence (1.5)."""
    refs: set[str] = set()
    try:
        from otaman_cli.commands.spec import _specs_changes_dir

        changes_dir = _specs_changes_dir(root)
        if changes_dir is None:
            return refs
        archive = changes_dir / "archive"
        if not archive.is_dir():
            return refs
        for d in archive.iterdir():
            if not d.is_dir():
                continue
            refs.add(d.name)
            # archived dirs are date-prefixed (2026-09-09-<slug>); an entry
            # names the bare slug.
            parts = d.name.split("-", 3)
            if len(parts) == 4:
                refs.add(parts[3])
    except Exception:  # noqa: BLE001 - specs stack unavailable → nothing sweepable
        return refs
    return refs


def _cmd_blocked_clear_by_stem(root: Path, stem: str) -> int:
    """auto-clear-blocked-entries task 2.1 — manual escape hatch.

    Scan every file under ``.agents/blocked/`` for entries whose
    ``- **Proposal**: <stem>`` line matches the given stem.  Tombstone each
    match by wrapping the entry block in an HTML comment with a
    ``cleared YYYY-MM-DD — manually-cleared`` trailer.  Idempotent: an
    already-commented entry is naturally skipped by the line-leading
    ``^## Blocked:`` regex.

    Returns 0 always — no-match is NOT an error (task 2.2: idempotent).
    """
    stem = (stem or "").strip()
    if not stem:
        UI.error("clear requires a proposal stem")
        UI.muted("  Usage: otaman blocked clear <proposal-stem>")
        return 1

    blocked_dir = root / ".agents" / "blocked"
    if not blocked_dir.is_dir():
        print(f"No blocked entry found for stem: {stem}")
        return 0

    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # The NINTH surface-local blocked-entry parser, now consumed (shared-logic-
    # single-home). It kept its own three regexes — a section splitter, a
    # `**Proposal**` reader and a title reader — and matched on the Proposal field
    # ALONE. Measured on a two-entry fixture before the change:
    #
    #   clear <proposal-stem>  -> tombstoned, rc 0
    #   clear <change-slug>    -> "No blocked entry found", rc 0, nothing written
    #
    # So a dependency wait (`Kind: awaiting-dependency`, keyed by `**Change**` and
    # carrying no Proposal — the shape `otaman blocked` writes for a wait on another
    # agent) could not be cleared by this verb at all. The only way to terminate one
    # was to hand-edit the register, which is how this bookkeeping gets corrupted.
    #
    # core's `find_by_ref` matches the entry's stable REF — proposal first, change
    # second — so both kinds are clearable by the id the operator actually has, and
    # `tombstone` writes the format plugin's `_auto_tombstone_blocked` writes,
    # including the trailing-separator preservation whose absence once hid every live
    # entry after a cleared one (plugin repro 20260921T151120).
    from otaman_cli.blocked_gate import REMEDY, blocked_entries

    mod = blocked_entries()
    if mod is None:
        UI.error(REMEDY)
        return 1

    tombstoned: list[tuple[str, str]] = []  # (agent, title)

    for blocked_file in sorted(blocked_dir.glob("*.md")):
        agent_name = blocked_file.stem
        try:
            text = blocked_file.read_text(encoding="utf-8")
        except OSError:
            continue

        matches = mod.find_by_ref(text, stem)
        if not matches:
            continue

        new_text = mod.tombstone(text, matches, reason="manually-cleared", today=today)
        if new_text == text:
            continue
        try:
            blocked_file.write_text(new_text, encoding="utf-8")
        except OSError as exc:
            UI.warn(f"Failed to write {blocked_file}: {exc}")
            continue
        # `display_title`, not `title`: a malformed entry reads `[malformed]`
        # identically here and on every other surface, never as a blank line.
        tombstoned.extend((agent_name, entry.display_title) for entry in matches)

    if not tombstoned:
        print(f"No blocked entry found for stem: {stem}")
        return 0

    for agent_name, title in tombstoned:
        UI.ok(f"Cleared: {agent_name} — {title}")
    return 0


def _status_hook_after_blocked(
    root: Path, agent: str, slug: str, by: str, change: str = ""
) -> None:
    """agent-status-presence task 1.8 — write `blocked` status after `otaman blocked <slug>`."""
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

    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    backend = get_backend(root)
    existing = backend.read(agent)
    since = existing.since if (existing and existing.state == State.BLOCKED) else now_iso
    # Preserve existing task/change so the operator sees what triggered the block.
    # A `--change` ref is better than either: it is the change THIS block waits
    # on, which is the question `otaman status` is being asked. It only wins over
    # a preserved value because the entry it was just written into now names it.
    task = existing.task if existing else slug
    change = change or (existing.change if existing else None)
    try:
        backend.write(
            AgentStatus(
                agent=agent,
                state=State.BLOCKED,
                task=task,
                change=change,
                blocked_by=by,
                since=since,
                updated_at=now_iso,
            )
        )
    except Exception:
        pass


register(
    CommandSpec(
        name="blocked",
        handler=cmd_blocked,
        help="List/clear/register blocked tasks "
        "(--clear matches title, substring, or Proposal stem)",
    )
)
