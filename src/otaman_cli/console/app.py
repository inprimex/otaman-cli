"""The Textual console app (interactive-human-console, Iteration 1 skeleton).

Imported only when the `console` extra (Textual, exact-pinned) is present.
Task 1.1 lands the shell: a program-picker screen, a per-program pending
spec-change-request list, and footer key bindings. The proposal viewer +
approve/reject decision flow is task 1.2 (it pushes a ProposalScreen from the
pending list); the event-source refresh is task 1.3; the surviving tmux seat
is task 1.4.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from otaman_core.spec_lifecycle import ATTESTATION_SURFACES as _CORE_SURFACES
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    MarkdownViewer,
    Static,
    Tree,
)

from otaman_cli import outcome_link_gate
from otaman_cli.console.bus import (
    Program,
    Proposal,
    discover_programs,
    gate_record,
    read_body,
)
from otaman_cli.console.store import marshal_to_app

#: Which of core's ATTESTATION_SURFACES this module is. Resolved FROM core's
#: tuple rather than spelled, so seam 3.1's "never a local copy" holds even for
#: the single member this surface is: if core renames or drops "console" this
#: raises at import instead of silently recording a surface core does not know.
CONSOLE_SURFACE = _CORE_SURFACES[_CORE_SURFACES.index("console")]

# A path that can never be a program root — used to resolve the identity badge
# on the picker (no program picked yet) without a cwd platform.yaml false-match.
_NO_PROGRAM_ROOT = Path("/nonexistent-otaman-console-picker")


def _header() -> Header:
    # icon="" removes the default HeaderIcon glyph (⭘), which rendered as a
    # stray 'c' top-left in some terminals (5.1 finding #2.1). The command
    # palette is still reachable via ctrl+p.
    return Header(show_clock=False, icon="")


def _identity_badge_widget(program_root: Path) -> Static:
    """A persistent top-right badge showing whether the operator is VERIFIED
    against *program_root*'s roster (Roman's request via deploy 2.1). Pure
    render of resolve_identity() — no new identity logic. markup=False so the
    OTAMAN_HUMAN value can't be parsed as console markup; colour comes from the
    verified/unverified CSS class, not inline markup."""
    from otaman_cli.console.identity import identity_badge, resolve_identity

    ident = resolve_identity(program_root)
    return Static(
        identity_badge(ident),
        id="identity-badge",
        markup=False,
        classes="verified" if ident.verified else "unverified",
    )


def _mode_banner(view: str, hints: str) -> Static:
    """Persistent plain-words header for a console screen (D9, Roman UX ruling).

    Every screen states, in plain words, what the human is looking at + the key
    hints — so no view is a bare list the operator has to decode. Applies to all
    current and future views.
    """
    return Static(f"{view}\n{hints}", id="mode-banner", markup=False)


class _ProgramItem(ListItem):
    def __init__(self, program: Program) -> None:
        # markup=False: names/paths are arbitrary data — `[...]` must render
        # literally, not be parsed as Textual console markup.
        super().__init__(Label(f"{program.name}   ({program.root})", markup=False))
        self.program = program


_TYPE_TAG = {"spec-change-request": "SCR", "outcome-proposal": "outcome"}


def row_citation_id(stem: str) -> str:
    """The token agents cite a bus item by — the stem's timestamp prefix.

    Agents reference items as `20261009T121501`, which is exactly the stem up to
    the first `-`. Anything an agent can name in a bus message has to be findable
    in the surface that displays it; before this, every row rendered no
    identifier at all and a cited stem could not be mapped to a row (Roman via
    deploy-agent, 20261011T093956).
    """
    return (stem or "").split("-", 1)[0]


def queue_row_label(proposal: Proposal, width: int = 0) -> str:
    """One merged-queue row's text (2.1).

    A pure function so the row's wording is testable without mounting a widget —
    a ListItem's children do not exist until it is mounted, which made the
    rendered text unreachable from a unit test.

    *width* is the row's available character width; 0 means "unknown, do not
    truncate" (same convention as the artifact tree's clip). When given, the
    SUBJECT is what shrinks — never the suffix. The terminal used to clip the
    whole line after the suffix was appended, so a long title ate `— from X`
    and `[a/A/x/d]`: the verbose proposals lost both their provenance and the
    hint naming the keys that act on them, while short ones kept both. That
    inverts the priority. The keys are the affordance and the sender is the
    provenance; the title is the part a reader can afford to see less of.
    """
    tag = _TYPE_TAG.get(proposal.msg_type, proposal.msg_type or "msg")
    mark = "* " if proposal.is_decision else "  "
    keys = "   [a/A/x/d]" if proposal.is_decision else ""
    # JTBD-57 1.3 / D5 — the gate's verdict rides the row a reviewer triages from.
    # Appended, never substituted: the existing text is what identifies WHICH
    # proposal, and a reviewer who cannot tell the items apart cannot triage them by
    # number either. Read off the proposal the store already holds — the score and
    # verdict are derived at ingest (crs D1: no IO on the render path).
    gate = getattr(proposal, "gate_suffix", "") or ""
    rid = row_citation_id(proposal.stem)
    prefix = (
        f"{mark}[{tag}] [{proposal.priority}] {rid}  "
        if rid
        else f"{mark}[{tag}] [{proposal.priority}] "
    )
    suffix = f"  —  from {proposal.from_agent}{keys}{gate}"
    subject = proposal.subject
    if width > 0:
        room = width - len(prefix) - len(suffix)
        if room < len(subject):
            # >= 2 so there is at least one real character beside the ellipsis;
            # below that the subject goes entirely rather than rendering as a
            # lone "…", because the suffix is the half worth keeping.
            subject = subject[: room - 1].rstrip() + "\u2026" if room >= 2 else ""
    return f"{prefix}{subject}{suffix}"


class _ProposalItem(ListItem):
    """One row of the human queue — a decision or a plain message (2.1).

    A DECISION row is marked so the action keys are discoverable on the row
    itself rather than only after opening it: the merged list carries both
    kinds, so the row has to say which it is.
    """

    def __init__(self, proposal: Proposal) -> None:
        super().__init__(Label(queue_row_label(proposal), markup=False))
        self.proposal = proposal


def invalidate_read_caches() -> None:
    """Drop the memoized YAML and bus-frontmatter reads.

    Every `r` must really re-read. The caches key on (path, mtime, size), so a
    changed file already re-parses on its own; this exists for the case the key
    cannot see — a filesystem with coarse mtime granularity rewriting a file to
    the same size — and because "refresh" that served a cached answer would
    make the key a lie. Called by EVERY screen's refresh action; the
    binding-conformance test asserts that.
    """
    from otaman_cli.console.bus_index import clear_cache as clear_bus_cache
    from otaman_cli.registries.access import clear_fast_cache as clear_register_cache
    from otaman_cli.yaml_fast import clear_cache as clear_yaml_cache

    clear_yaml_cache()
    clear_bus_cache()
    # The register display reads moved behind the access contract (rac 1.2 debt
    # paydown), and they carry their own cache with the same key. A refresh that
    # cleared two of the three caches would serve a stale register from the third —
    # the exact lie this function exists to prevent.
    clear_register_cache()


class ProgramPickerScreen(Screen):
    """Pick which program's bus to work on (one bus at a time — Q8)."""

    # priority=True so plain q/r fire even when the ListView has focus
    # (5.1 finding #2.2: plain keys previously did nothing; only ctrl+ worked).
    BINDINGS = [
        Binding("q", "app.quit", "Quit", priority=True),
        Binding("escape", "app.quit", "Quit", priority=True, show=False),
        Binding("r", "rescan", "Rescan", priority=True),
    ]

    def __init__(self, programs: list[Program]) -> None:
        super().__init__()
        self._programs = programs

    def compose(self) -> ComposeResult:
        yield _header()
        # Resolve the badge against the first program's roster (best-effort at
        # the picker; a picked program re-resolves against its own root).
        yield _identity_badge_widget(self._programs[0].root if self._programs else _NO_PROGRAM_ROOT)
        yield _mode_banner(
            "Programs — pick one to review", "↑↓ select · enter open · r rescan · q quit"
        )
        if self._programs:
            yield ListView(*[_ProgramItem(p) for p in self._programs], id="program-list")
        else:
            yield Static(
                "No programs found (no platform.yaml under the search root).",
                id="picker-empty",
            )
        yield Footer()

    def action_rescan(self) -> None:
        self.app.rescan_programs()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        program = getattr(event.item, "program", None)
        if program is not None:
            self.app.push_screen(HomeScreen(program))


class HomeScreen(Screen):
    """The orientation landing after program pick (console-ux-redesign 1.1 / D1).

    Aggregates existing surfaces into one glance — the human's queue, fleet and
    program status in the lifecycle canon's own vocabulary, the messages-to-human
    inbox, enabled processes, and team/connections/secrets/skills stats — before
    any navigation (S1). Jump keys prefer the action's first letter (D3). The
    feature-usage score is a RESERVED slot: an undefined number is never shown.
    Data loads off the UI thread; Home aggregates, never re-derives.
    """

    #: The ADVERTISED top level is the budget (gate 6.1 F1). The surface-budget
    #: requirement says the top level SHALL be Home, Artifacts, Messages and
    #: Setup — and the presented strip IS the top level as far as a human is
    #: concerned. After P0-P4 the strip still read "d Decisions · m Messages ·
    #: t Artifact tree · l Lifecycle · b Spec review · a Agents · s Setup",
    #: so from Roman's seat nothing had shrunk.
    #:
    #: D8 invokes JTBD-108's discipline, and that pattern is explicit: retired
    #: entries become HIDDEN aliases. `d`/`l`/`b` therefore stay BOUND and keep
    #: landing on their new homes with the one-line notice — behaviour
    #: unchanged, advertisement gone (`show=False`).
    #:
    #: `a` (Agents) stays advertised deliberately: its door placement was never
    #: ruled, spec-agent has put that question to Roman, and folding it here on
    #: my own judgement would decide an open question by implementation.
    BINDINGS = [
        Binding("t", "tree", "Artifacts", priority=True),
        Binding("m", "messages", "Messages", priority=True),
        Binding("s", "setup", "Setup", priority=True),
        Binding("a", "agents", "Agents", priority=True),
        # HIDDEN, not advertised — like `d`/`l`/`b`. The surface budget says the
        # strip SHALL be Home, Artifacts, Messages and Setup, and Roman named the
        # eight-door strip as the thing that had not shrunk. captured-items D5 asks
        # for a "first-letter jump key per the keyboard contract", and that
        # contract is explicit that a hidden alias still dispatches and still gets
        # its pilot test — it is simply not in the strip. The discoverability D5
        # actually specifies is the count line in Home's queue area, which carries
        # "(c to open)" beside the number.
        Binding("c", "captured", "Captured", priority=True, show=False),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("escape", "back", "Back", priority=True),
        # Home is the last step when the console was started for one program, and
        # an inner screen when it was opened from the picker. `check_action` lets
        # exactly one of the two through, so the footer names what `q` will do.
        Binding("q", "leave_console", "Quit", priority=True),
        Binding("q", "leave_home", "Back", priority=True),
        # Hidden aliases — bound, dispatching, and not in the strip.
        Binding("d", "decisions", "Decisions", priority=True, show=False),
        Binding("l", "lifecycle", "Lifecycle", priority=True, show=False),
        Binding("b", "review", "Spec review", priority=True, show=False),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program
        self._summary = None

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield Static("", id="home-header", markup=False)
        yield _mode_banner(
            f"Home — orientation for {self.program.name}",
            "t artifacts · m messages · s setup · a agents · r refresh · "
            + ("q quit" if self._is_entry() else "q back"),
        )
        with VerticalScroll(id="home-scroll"):
            yield Static("Loading…", id="home-body", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.run_worker(self._load, thread=True, exclusive=True, group="home")

    def action_refresh(self) -> None:
        invalidate_read_caches()
        self.on_mount()

    def _load(self) -> None:
        from otaman_cli.console.home import build_home_summary

        summary = build_home_summary(self.program)
        self.app.call_from_thread(self._apply_summary, summary)

    def _apply_summary(self, summary) -> None:
        self._summary = summary
        self.query_one("#home-header", Static).update(self._header_text(summary))
        self.query_one("#home-body", Static).update(self._body_text(summary))

    # -- text builders (pure, unit-tested via build_home_summary + these) -----

    def _header_text(self, summary) -> str:
        from otaman_cli.console.identity import resolve_identity

        try:
            ident = resolve_identity(self.program.root).audit_label
        except Exception:  # noqa: BLE001
            ident = "(unresolved)"
        fleet = self._fleet_line(summary)
        return "\n".join(
            [
                # The META FOLDER, not just the project name. Two folders under
                # one program dir can carry the same `project:` — an empty decoy
                # beside the real one rendered a 74-change program as empty and
                # the header read identically either way, so Roman had no way to
                # see which had been chosen (spec-agent 20261218T085143).
                f"OTAMAN  ▸ program: {self.program.name} [{self.program.root.name}]   you: {ident}",
                f"{fleet}    decisions: {summary.decisions_total} ⏳",
                f"[HOME]    policy: {summary.policy}",
            ]
        )

    @staticmethod
    def _fleet_line(summary) -> str:
        if not summary.presence_enabled:
            return "agents: presence disabled"
        if not summary.fleet:
            return "agents: none reporting"
        # adaptive: only the states that actually exist, in a stable order
        # STALE first: it is the entry that changes what the reader believes.
        order = ["STALE", "working", "waiting", "blocked", "idle"]
        keys = [k for k in order if k in summary.fleet] + [
            k for k in sorted(summary.fleet) if k not in order
        ]
        return "agents: " + " · ".join(f"{summary.fleet[k]} {k}" for k in keys)

    @staticmethod
    def _body_text(summary) -> str:
        lines: list[str] = []
        # 4.1 / D6 — the queue is filtered by the ACTING HAT; navigation is not.
        # A solo operator (unresolved or many hats) sees the union, because an
        # empty queue would hide a human's own work from them.
        from otaman_cli.console.home import queue_label

        counts = {
            "scr": summary.scr_count,
            "outcome": summary.outcome_count,
            "cost_acceptance": summary.cost_acceptance,
            "value_decisions": summary.value_decisions,
            "solution_choices": summary.solution_choices,
            "spec_review": summary.spec_review,
            "ratify_blocked": summary.ratify_blocked,
            "assigned_tasks": summary.assigned_tasks,
        }
        hat_label = ", ".join(sorted(summary.hats)) if summary.hats else "all hats (unresolved)"
        lines.append(f"YOUR QUEUE — {hat_label}")
        shown = [r for r in (summary.queue_rows or ()) if counts.get(r)]
        if shown:
            for row in shown:
                lines.append(f"  {counts[row]} {queue_label(row)}")
        else:
            lines.append("  nothing waiting on you")
        lines.append("")
        # captured-items D5 — in the queue/status area, with its door. A count
        # that does not say how to reach it is "the number without the door", which
        # is the lesson the `:a` filter paid for.
        if summary.captured_parked:
            lines.append(f"  {summary.captured_parked} captured, parked   (c to open)")
        lines.append("")
        lines.append("MESSAGES TO YOU")
        lines.append(f"  {summary.inbox_count} in inbox   (m to open)")
        lines.append("")
        lines.append("PROGRAM")
        lines.append(f"  {summary.changes_total} active changes")
        if summary.triage:
            for t, n in summary.triage.items():
                if n:
                    lines.append(f"    {n} {t}")
        lines.append("")
        lines.append("PROCESSES")
        if summary.process_level:
            lines.append(f"  process level: {summary.process_level}")
        if summary.processes_enabled:
            lines.append("  enabled: " + ", ".join(summary.processes_enabled))
        else:
            lines.append("  none enabled")
        lines.append("")
        lines.append("SETUP STATS")
        lines.append(f"  team: {summary.team_humans} humans · {summary.team_agents} agents")
        lines.append(f"  connections: {summary.connections}   secrets: {summary.secrets}")
        skills_line = f"  skills: {summary.skills}"
        if getattr(summary, "legacy_skills", 0):
            # Names the fix, because a count of 0 next to a populated-looking
            # platform.yaml is exactly what sends someone hunting.
            # Names the CURRENT destination. This said `program.processes.skills`
            # — right for one release, wrong after the config/registry split —
            # and a remedy that points at a retired location is worse than none.
            skills_line += (
                f"   ({summary.legacy_skills} declared in a retired location "
                "— inert; move to program.skills)"
            )
        lines.append(skills_line)
        # feature-usage score: RESERVED — an undefined number is never displayed.
        return "\n".join(lines)

    # -- navigation (every advertised key dispatches with a visible ack) ------

    # console-ia-consolidation 2.3 / D8 — ALIASES, not removals. `d`, `b` and
    # `l` keep working, land on their new home, and say so in one line. Removal
    # waits for a clean usage signal and never rides in the same release as the
    # move: Roman presses these every day, and a key that silently stops working
    # is worse than one that moves.
    def _alias(self, screen, *, key: str, moved_to: str) -> None:
        self.app.push_screen(screen)
        self.app.notify(f"`{key}` now lands on {moved_to}.", timeout=6)

    def action_decisions(self) -> None:
        # Decisions merged INTO Messages (2.1) — same rows, same action keys.
        self._alias(InboxScreen(self.program), key="d", moved_to="Messages (m)")

    def action_lifecycle(self) -> None:
        # 3.1 — the lifecycle table is a LENS of Artifacts now; `l` lands there
        # with the same columns. Alias, not removal (D8).
        from otaman_cli.console.tree import LENS_LIFECYCLE

        self._alias(
            TreeScreen(self.program, lens=LENS_LIFECYCLE),
            key="l",
            moved_to="Artifacts (t) in the lifecycle lens — L cycles lenses",
        )

    def action_review(self) -> None:
        # Spec review is an ACTION on an authored change now (2.2); `b` lands on
        # Artifacts filtered to exactly those rows.
        self._alias(
            TreeScreen(self.program, authored_only=True),
            key="b",
            moved_to="Artifacts (t), filtered to authored changes",
        )

    def action_messages(self) -> None:
        self.app.push_screen(InboxScreen(self.program))

    def action_agents(self) -> None:
        self.app.push_screen(AgentsScreen(self.program))

    def action_captured(self) -> None:
        self.app.push_screen(CapturedScreen(self.program))

    def action_tree(self) -> None:
        self.app.push_screen(TreeScreen(self.program))

    def action_setup(self) -> None:
        self.app.push_screen(SetupScreen(self.program))

    def action_back(self) -> None:
        self.app.pop_screen()

    def _is_entry(self) -> bool:
        """True when Home is the first screen the human saw (`q` asks to leave)."""
        return getattr(self.app, "_initial_program", None) is not None

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "leave_console":
            return self._is_entry()
        if action == "leave_home":
            return not self._is_entry()
        return super().check_action(action, parameters)

    def action_leave_console(self) -> None:
        self.app.action_ask_quit()

    def action_leave_home(self) -> None:
        self.action_back()


class _SetupItem(ListItem):
    def __init__(self, verb) -> None:
        from otaman_cli.console.setup import setup_item_label

        super().__init__(Label(setup_item_label(verb), markup=False))
        self.verb = verb


class SetupScreen(Screen):
    """Setup — administration by visibly shelling out to the tested CLI verbs
    (console-ux-redesign wave 2 / D4 / S7). Read-first menu; enter runs the verb
    against the picked program and surfaces its result."""

    BINDINGS = [
        Binding("a", "add_project", "Add project", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Setup — administration · {self.program.name}",
            "enter run · a add project · esc back · q back  (shells out to otaman verbs)",
        )
        yield ListView(id="setup-list")
        yield Footer()

    def on_mount(self) -> None:
        from otaman_cli.console.setup import SETUP_VERBS

        lv = self.query_one("#setup-list", ListView)
        for verb in SETUP_VERBS:
            lv.append(_SetupItem(verb))

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, _SetupItem):
            self.app.push_screen(SetupResultScreen(self.program, tuple(item.verb.argv)))

    def action_add_project(self) -> None:
        self.app.push_screen(AddProjectScreen(self.program))

    def action_back(self) -> None:
        self.app.pop_screen()


class AddProjectScreen(Screen):
    """Register a project without leaving the console (D4/S7): collect the repo
    path + owner, then visibly shell out `otaman project assign <path> --owner
    <agent>` and surface the result. A form over the tested verb — no new
    administration logic in the TUI."""

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Setup — add a project · {self.program.name}",
            "type path + owner, Enter to run `otaman project assign` · esc back · q back",
        )
        yield Static("Repo path (relative to the program, e.g. ../my-repo):", markup=False)
        yield Input(placeholder="../my-repo", id="proj-path")
        yield Static("Owner agent (e.g. backend-agent):", markup=False)
        yield Input(placeholder="backend-agent", id="proj-owner")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#proj-path", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        path = self.query_one("#proj-path", Input).value.strip()
        owner = self.query_one("#proj-owner", Input).value.strip()
        if not path:
            self.query_one("#proj-path", Input).focus()
            self.app.notify("Repo path is required.", severity="error", timeout=4)
            return
        if not owner:
            self.query_one("#proj-owner", Input).focus()
            self.app.notify("Owner agent is required.", severity="error", timeout=4)
            return
        # visible shell-out of the tested verb chain (S7 scenario)
        self.app.push_screen(
            SetupResultScreen(self.program, ("project", "assign", path, "--owner", owner))
        )

    def action_back(self) -> None:
        self.app.pop_screen()


class SetupResultScreen(Screen):
    """Runs one Setup verb and surfaces its output (visible execution, D4)."""

    BINDINGS = [
        Binding("r", "rerun", "Re-run", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, argv: tuple[str, ...]) -> None:
        super().__init__()
        self.program = program
        self.argv = argv
        self._result = None

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Setup — otaman {' '.join(self.argv)}",
            "r re-run · esc back · q back",
        )
        with VerticalScroll(id="setup-result-scroll"):
            yield Static("running…", id="setup-result", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self._run()

    def action_rerun(self) -> None:
        self._run()

    def _run(self) -> None:
        self.query_one("#setup-result", Static).update(
            f"$ otaman {' '.join(self.argv)}\n\nrunning…"
        )
        self.run_worker(self._exec, thread=True, exclusive=True, group="setup")

    def _exec(self) -> None:
        from otaman_cli.console.setup import run_verb

        result = run_verb(self.program, self.argv)
        self.app.call_from_thread(self._show_result, result)

    def _show_result(self, result) -> None:
        self._result = result
        status = "OK" if result.ok else f"FAILED (rc={result.returncode})"
        self.query_one("#setup-result", Static).update(
            f"$ {result.command}   [{status}]\n\n{result.output}"
        )

    def action_back(self) -> None:
        self.app.pop_screen()


class _AgentItem(ListItem):
    def __init__(self, tasks) -> None:
        summary = (
            f"active {len(tasks.active)} · queued {len(tasks.queued)} · "
            f"blocked {len(tasks.blocked)}"
        )
        super().__init__(Label(f"{tasks.agent}   ({summary})", markup=False))
        self.tasks = tasks


class AgentsScreen(Screen):
    """Assigned tasks per agent (interactive-human-console): one row per agent
    with its open-work counts, from the program's queue files. Enter drills into
    an agent's tasks. A read view — not the captured-items/backlog concept."""

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Agents — assigned tasks · {self.program.name}",
            "enter open · r refresh · esc back · q back",
        )
        yield ListView(id="agents-list")
        yield Footer()

    def on_mount(self) -> None:
        self.run_worker(self._load, thread=True, exclusive=True, group="agents")

    def action_refresh(self) -> None:
        invalidate_read_caches()
        self.on_mount()

    def _load(self) -> None:
        from otaman_cli.console.tasks import list_agent_tasks

        rows = list_agent_tasks(self.program)
        self.app.call_from_thread(self._populate, rows)

    def _populate(self, rows) -> None:
        lv = self.query_one("#agents-list", ListView)
        lv.clear()
        # agents with open work first, then by name
        rows = sorted(rows, key=lambda t: (t.open_count == 0, t.agent))
        if rows:
            for t in rows:
                lv.append(_AgentItem(t))
        else:
            lv.append(ListItem(Label("No agent queues found for this program.")))

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, _AgentItem):
            self.app.push_screen(AgentTasksScreen(self.program, item.tasks))

    def action_back(self) -> None:
        self.app.pop_screen()


class AgentTasksScreen(Screen):
    """One agent's assigned tasks, grouped active / queued / blocked."""

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, tasks) -> None:
        super().__init__()
        self.program = program
        self.tasks = tasks

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Tasks — {self.tasks.agent} · {self.program.name}",
            "esc back · q back",
        )
        with VerticalScroll(id="agent-tasks-scroll"):
            yield Static(self._body_text(self.tasks), id="agent-tasks-body", markup=False)
        yield Footer()

    @staticmethod
    def _body_text(tasks) -> str:
        lines: list[str] = []
        for label, items in (
            ("ACTIVE", tasks.active),
            ("QUEUED", tasks.queued),
            ("BLOCKED", tasks.blocked),
        ):
            lines.append(f"{label} ({len(items)})")
            if items:
                for t in items:
                    lines.append(f"  • {t[:110]}")
            else:
                lines.append("  —")
            lines.append("")
        lines.append(f"(done: {tasks.done})")
        return "\n".join(lines)

    def action_back(self) -> None:
        self.app.pop_screen()


class _InboxItem(ListItem):
    def __init__(self, message) -> None:
        tag = message.msg_type
        sender = f"{message.from_agent}{' (human)' if message.from_human else ''}"
        super().__init__(
            Label(
                f"[{tag}] [{message.priority}] {message.subject}  —  from {sender}",
                markup=False,
            )
        )
        self.message = message


class _AnswerAction:
    """The decision-required answer, shared by the grouped list and the read view.

    `console-complete-human-actions` 1.2. Same rule `_DecisionActions` states below:
    the merged Messages list must act through the SAME write, not a second copy.

    Two things were wrong before this. `action_answer` existed on the read view and
    was **bound to no key on any screen** — an implementation nothing could invoke,
    which is why the awaiting-you marker could not name a key for it. And the reply
    carried no `in-reply-to`, so `response_contract.has_outbound_reply` — which
    matches on exactly that field — could never see the decision as answered.

    Subclasses supply `_answer_target()` (the message, or None) and may override
    `_after_answer()`.
    """

    def _answer_target(self):  # pragma: no cover - overridden
        return None

    def _after_answer(self) -> None:
        return None

    def action_answer(self) -> None:
        msg = self._answer_target()
        if msg is None:
            self.app.notify("No message selected.", severity="warning", timeout=4)
            return
        if not getattr(msg, "needs_answer", False):
            self.app.notify(
                f"Only a decision-required can be answered — this is a "
                f"{getattr(msg, 'msg_type', 'message')}.",
                severity="warning",
                timeout=5,
            )
            return
        self.app.push_screen(
            ReasonModal("Your answer", msg.subject),
            lambda text: self._send_answer_for(msg, text),
        )

    def _send_answer_for(self, msg, answer: str | None) -> None:
        if not answer or not answer.strip():
            return  # dismissed, or empty — an empty answer unblocks nothing
        from otaman_cli.console.decision_required import answer_argv, answer_subject
        from otaman_cli.console.journal import run_decision_action
        from otaman_cli.console.setup import run_verb

        recipient = msg.from_agent
        argv = answer_argv(
            recipient,
            answer_subject(msg.subject),
            answer.strip(),
            in_reply_to=msg.stem,
        )

        def fn():
            result = run_verb(self.program, argv)
            return result.ok, result.output

        # Journalled like every other console write: an answer that vanished would
        # leave the agent blocked with nobody knowing why — the failure this message
        # type exists to remove.
        ok, _ = run_decision_action(self.app, action="answer", target=msg.stem, fn=fn)
        if ok:
            self.app.notify(f"Answer sent to {recipient}.", timeout=6)
            self._after_answer()


class _DecisionActions:
    """approve / approve-auto / reject / defer, shared by every screen that can
    decide (console-ia-consolidation 2.1).

    Extracted from ProposalScreen so the merged Messages list acts through the
    SAME writes rather than a second copy — "the same writes as today" is the
    task's wording, and a second copy is how the five blocked-entry parsers
    happened. Subclasses supply `self.program`, `_decision_target()` (the
    Proposal to act on, or None) and `_after_decision()`.
    """

    def _decision_target(self):  # pragma: no cover - overridden
        raise NotImplementedError

    def _after_decision(self, target=None) -> None:  # pragma: no cover - overridden
        """Called after a SUCCEEDED decision. *target* is the row that was
        decided — passed rather than re-derived, for the same reason
        `_apply_decision` takes it: the highlight has already moved by the time
        this runs (gate 6.1 F2)."""
        raise NotImplementedError

    def _apply_decision(
        self, verb: str, reason: str, *, target=None, delivery: str | None = None
    ) -> None:
        """Run *verb* against *target* — which the CALLER captured.

        `target` is passed in rather than re-derived, and that is the whole of
        gate 6.1 F2. This re-read `self._decision_target()` here, AFTER the
        reason modal's async round-trip. On the merged Messages list the target
        comes from the ListView highlight, and dismissing the modal fires
        `on_screen_resume` → `_load()`, which rebuilds the list and clears that
        highlight BEFORE this callback runs. So the target was None by the time
        it was read, the guard below returned, and the approval evaporated:
        modal closed, no journal line, no notification, nothing written. Roman
        lost two real approvals to it before it was caught.

        The old ProposalScreen path never hit this because its target is a fixed
        attribute, not a live selection — the merged surface introduced the
        re-read. A decision belongs to the row the human was looking at when
        they pressed the key, so it is captured then and carried through.
        """
        if target is None:
            target = self._decision_target()
        if target is None:
            # LOUDLY, never a bare return. A decision that cannot find its
            # target is exactly the silent loss this whole path guards against,
            # so it is journaled and shown even though it "does nothing".
            log = getattr(self.app, "session_log", None)
            if log is not None:
                log.event("action-target-lost", action=verb, target="?")
            self.app.notify(
                f"{verb} did NOT run — the selected row was lost before the "
                "decision was applied. Nothing was written; please retry.",
                severity="error",
                timeout=10,
            )
            return
        from otaman_cli.console import decision
        from otaman_cli.console.identity import resolve_identity
        from otaman_cli.console.journal import run_decision_action

        identity = resolve_identity(self.program.root)
        if verb == "approve":

            def fn():
                return decision.approve(
                    self.program, target, identity, reason=reason, delivery=delivery
                )
        else:
            verb_fn = {"reject": decision.reject, "defer": decision.defer}[verb]

            def fn():
                return verb_fn(self.program, target, identity, reason=reason)

        label = f"{verb}-auto" if delivery == "auto" else verb
        ok, _ = run_decision_action(self.app, action=label, target=target.stem, fn=fn)
        if ok:
            self._after_decision(target)

    def _prompt_and_decide(self, verb: str, *, delivery: str | None = None) -> None:
        target = self._decision_target()
        if target is None:
            # A plain message has no decision to make; say so rather than
            # swallowing the keypress (the dead-end rule from P0's 1.1).
            self.app.notify(
                "Not a decision row — approve/reject/defer apply to "
                "spec-change-requests and outcome-proposals.",
                timeout=5,
            )
            return

        # Captured HERE, while the human's selection is still the truth. Do not
        # re-derive it inside the callback — see `_apply_decision` (gate 6.1 F2).
        decided = target

        def _after(reason: str | None) -> None:
            if reason is not None:  # None = cancelled
                self._apply_decision(verb, reason, target=decided, delivery=delivery)

        label = "approve-auto" if delivery == "auto" else verb
        self.app.push_screen(ReasonModal(label, decided.describe()), _after)

    def action_approve_auto(self) -> None:
        self._prompt_and_decide("approve", delivery="auto")

    def action_approve(self) -> None:
        self._prompt_and_decide("approve")

    def action_reject(self) -> None:
        self._prompt_and_decide("reject")

    def action_defer(self) -> None:
        self._prompt_and_decide("defer")


class InboxScreen(_AnswerAction, _DecisionActions, Screen):
    """Messages — the ONE list of everything addressed to the human (2.1).

    Decisions used to live on a separate screen, so an item's TYPE decided which
    of two lists could see it and the human had to remember which. Now one list
    carries both: decision rows are marked `*` with their keys shown, and the
    action keys act through the same writes the standalone proposal screen uses
    (`_DecisionActions`). Enter opens the full read view either way.
    """

    BINDINGS = [
        Binding("a", "approve", "Approve", priority=True),
        Binding("A", "approve_auto", "Approve (auto-delivery)", priority=True),
        Binding("x", "reject", "Reject", priority=True),
        Binding("d", "defer", "Defer", priority=True),
        # ccha 1.2 — the answer, in the GROUPED view where the reader already is.
        Binding("w", "answer", "Answer (decision-required)", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, *, event_source=None, store=None, loader=None) -> None:
        super().__init__()
        self.program = program
        # crs 2.1 — this screen no longer reads the filesystem. It renders the
        # store; the Loader is the only reader (D1), which is what makes coming
        # back from a message instant instead of a ~500ms re-derivation of 762
        # rows.
        #
        # The store is created here when not injected, so `InboxScreen(program)`
        # and `InboxScreen(program, event_source=...)` — the two forms eight test
        # modules already use — keep working, and keep getting the new path.
        # An injected store/loader belongs to the caller (eight test modules rely
        # on that). Otherwise BOTH come from the app on mount, where `self.app`
        # exists — not from here, which would build a fresh store per visit and
        # is exactly the per-mount defect Roman measured as a 6s RETURN.
        self._store = store
        self._loader = loader
        self._injected_event_source = event_source
        self._own_loader = False
        self._unsubscribe = None
        self._optimistic = None
        #: None until the first snapshot lands — distinct from "loaded, and
        #: empty", which is what tells the mount path whether to show Loading…
        self._cache = None
        #: The review policy for this program, read once per visit (cmt 1.2).
        self._policy_view = None
        #: Group keys the human has explicitly opened or closed, so a repaint does
        #: not undo them. The loader polls and every poll repaints: without this, a
        #: `task-complete` pile you just opened slams shut a second later. Mandatory
        #: groups are not in here — they are always open.
        self._group_open: dict[tuple[str, str], bool] = {}
        #: True while `_paint` is building the tree, so the expand/collapse messages
        #: it causes are not mistaken for the human's own toggles.
        self._painting = False

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Messages to you · {self.program.name}",
            "enter open/toggle · → expand · ← collapse · a approve · A approve-auto · "
            "x reject · d defer · r refresh · esc back · q back",
        )
        tree = MessagesTree("messages", id="inbox-tree")
        # The groups ARE the top level: a "messages" root above them is a row that
        # costs a keystroke and says nothing the header does not.
        tree.show_root = False
        # Textual expands a node when it is SELECTED unless this is off, and it does
        # that BEFORE posting NodeSelected — so Enter on a collapsed group arrived at
        # the handler already expanded, the handler dutifully collapsed it, and Enter
        # did nothing at all. The artifact lens turns it off for the same reason
        # (Enter there means "open"); here Enter means "toggle", and the toggle has
        # to be the screen's alone or the two cancel out.
        tree.auto_expand = False
        yield tree
        yield Footer()

    def action_refresh(self) -> None:
        invalidate_read_caches()
        # cmt 1.2 — `r` re-reads the review policy too, which is what makes "a
        # policy edit reorders live" true. Dropping it here rather than reloading
        # now keeps platform.yaml off the render path: the next paint loads it once.
        self._policy_view = None
        self._load(show_loading=not self._cache)

    def _policy(self):
        """The active review policy, read ONCE per visit (cmt 1.2).

        `load_policy` reads platform.yaml, and crs D1 keeps file reads off the
        render path — so this is primed from `on_mount` and from the refresh WORKER
        (off the UI thread), dropped by `r`, and only ever a dict read by the time
        `_paint` asks. It stays lazy rather than eager so a `_paint` called directly
        — as five test modules do — still shows the program's real policy instead of
        silently falling back to the shipped default.
        """
        from otaman_cli.console.messages_tree import load_policy

        if self._policy_view is None:
            self._policy_view = load_policy(self.program.root)
        return self._policy_view

    def _rows(self):
        """The queue as the store holds it — a dict read, never a bus scan."""
        from otaman_cli.console.loader import KIND_MESSAGE

        rows = [e.get("proposal") for e in self._store.snapshot().of_kind(KIND_MESSAGE)]
        return [r for r in rows if r is not None]

    def on_mount(self) -> None:
        from otaman_cli.console.loader import Loader
        from otaman_cli.console.optimistic import OptimisticWrites

        # The app's store for this program, unless one was injected. This is the
        # whole of the process-wide fix: the second visit finds the first visit's
        # store already full.
        if self._store is None:
            self._store = self.app.store_for(self.program)
        if self._loader is None:
            app_loader = getattr(self.app, "loader_for", None)
            if app_loader is not None:
                self._loader = app_loader(self.program, event_source=self._injected_event_source)
            else:  # an app that predates loader_for (test doubles) still works
                self._loader = Loader(self.program, self._store, source=self._injected_event_source)
                self._own_loader = True
        self._optimistic = OptimisticWrites(self._store)
        # Prime the policy here, where a one-off platform.yaml read is already the
        # norm (the identity badge does one in `compose`), so the first paint is a
        # pure dict read.
        self._policy()
        # Repaint whenever a new store version lands, whoever produced it: the
        # Loader's poll, an external write, or this screen's own refresh. The
        # subscriber takes the SNAPSHOT, so a missed version costs nothing.
        self._unsubscribe = self._store.subscribe(marshal_to_app(self.app, self._on_snapshot))
        # A warm store paints NOW and refreshes behind the paint; only a cold one
        # earns the "Loading…" placeholder. Showing it over data the store
        # already holds is how a 7ms re-entry still reads as a wait.
        warm = bool(self._rows())
        if warm:
            self._apply()
        # Cold-start off the UI thread: a synchronous scan at mount blocked
        # first paint (5.1 finding #4), and that constraint did not change just
        # because the reader moved.
        self._load(show_loading=not warm)
        self._loader.start()

    def _on_snapshot(self, snapshot) -> None:
        """Repaint, and check whether the watcher's echo agreed with us."""
        from otaman_cli.console.optimistic import journal_divergence

        for divergence in self._optimistic.reconcile(snapshot):
            # Loud AND journalled. A toast the human dismisses leaves no trace,
            # and "did my approval land?" has to be answerable an hour later.
            journal_divergence(self.app, divergence)
            self.app.notify(divergence.message, severity="error", timeout=15)
        self._apply()

    def on_unmount(self) -> None:
        if self._optimistic is not None:
            self._optimistic.forget()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        # Only stop a loader we created — an injected one belongs to the caller
        # (that is what makes the screen testable without a real poll thread).
        if self._own_loader:
            self._loader.stop()

    def on_screen_resume(self) -> None:
        # Back from a message or a decision. This is the console's most-walked
        # path, and it is now a dict read: the store already holds the queue, so
        # there is nothing to re-derive and nothing to wait for. The ~500ms
        # re-derivation of 762 rows this used to cost is what 2.1 removes.
        self._apply()

    def _load(self, *, show_loading: bool = False) -> None:
        """Refill the store OFF the UI thread.

        The screen no longer scans; it asks the Loader to, and the subscription
        paints when the new version lands.
        """
        if show_loading and self._cache is None:
            tree = self.query_one("#inbox-tree", Tree)
            tree.clear()
            tree.root.add_leaf("Loading messages…")
        self.run_worker(self._load_worker, thread=True, exclusive=True, group="inbox")

    def _load_worker(self) -> None:
        self._policy()  # re-read after `r` — on this thread, never the UI one
        self._loader.refresh()  # dispatches; the subscription repaints

    def _apply(self, rows=None) -> None:
        rows = self._rows() if rows is None else rows
        self._cache = rows
        self._paint(rows)

    #: The keys line, under the counts and the active policy.
    _KEYS = (
        "enter open/toggle · → expand · ← collapse · a approve · A approve-auto · "
        "x reject · d defer · r refresh · esc back · q back"
    )

    def _paint(self, rows) -> None:
        """Paint the policy-ordered, type-grouped tree (cmt 1.2).

        Roman's console had ~1000 pending with the four items needing him buried in
        task-complete noise, because the list was ordered by arrival. Now the review
        policy decides: mandatory type groups first and expanded, opt-in collapsed,
        the auto-triage pile one count at the bottom.

        Measured: the grouping is 1.65ms for his 1035 rows and the whole paint 44ms
        (return-from-message 42ms) against crs's 500ms budget — so nothing is cached
        where it could go stale. The groups are rebuilt and re-classified from the
        snapshot every time, which is what keeps a newly-arrived mandatory message
        out of a collapsed group.
        """
        from rich.text import Text

        from otaman_cli.console.messages_tree import group_messages, summary_line

        tree = self.query_one("#inbox-tree", Tree)
        # Remembered BEFORE the clear, restored after: see `_restore_cursor`.
        keep = getattr(self._highlighted_proposal(), "stem", None)
        tree.clear()
        banner = self.query_one("#mode-banner", Static)
        policy = self._policy()
        if not rows:
            tree.root.add_leaf(Text("Nothing addressed to you."))
            banner.update(
                f"Messages to you · {self.program.name} — nothing pending\n"
                f"{policy.source_line}\n{self._KEYS}"
            )
            return
        groups = group_messages(rows, policy.policy)
        self._painting = True
        try:
            for group in groups:
                # A mandatory group is open on EVERY paint whatever the human last
                # did to it — the delta's "nothing mandatory can hide", enforced by
                # re-derivation rather than by refusing a keystroke. Every other
                # group honours an explicit toggle and otherwise takes the policy's
                # default.
                #
                # Every label goes in as `Text`, never a str: a Tree label is Rich
                # MARKUP and these labels are made of square brackets — `[SCR]`,
                # `[normal]`, `[a/A/x/d]`, `[mandatory]`. As markup those parse as
                # style tags and render as NOTHING; the flat list said
                # `Label(..., markup=False)` for the same reason. Caught by a group
                # header that printed `spec-change-request (1)` with its class
                # silently eaten.
                node = tree.root.add(
                    Text(group.label), data=group, expand=self._group_expanded(group)
                )
                # Clip to the tree's content width MINUS the two indent levels a
                # row sits at (root -> group -> row), so the reserved suffix is
                # what actually survives on screen rather than being pushed out
                # by indentation the label cannot see. 0 when the tree has no
                # size yet (first paint before layout) → no truncation.
                row_width = tree.size.width - 8 if tree.size.width else 0
                for row in group.rows:
                    node.add_leaf(Text(queue_row_label(row, row_width)), data=row)
        finally:
            self._painting = False
        self._restore_cursor(keep)
        banner.update(
            f"Messages to you · {self.program.name} — {summary_line(groups)}\n"
            f"{policy.source_line}\n{self._KEYS}"
        )

    @staticmethod
    def _group_key(group) -> tuple[str, str]:
        """Identity of a group ACROSS repaints: its class and its type.

        Not the label — that carries the count, so every arriving message would
        make the group a different one and lose the human's expansion.
        """
        return (group.review_class, group.msg_type)

    def _group_expanded(self, group) -> bool:
        from otaman_core.review_policy import MANDATORY

        if group.review_class == MANDATORY:
            return True
        return self._group_open.get(self._group_key(group), not group.collapsed)

    def _remember_toggle(self, node, is_open: bool) -> None:
        """Record a human expand/collapse so the next paint keeps it (cmt 1.2).

        Driven off Textual's own expanded/collapsed messages rather than off the
        Enter handler, so `space`, a mouse click and `→`/`←` are all remembered —
        four ways in, one place that records.
        """
        from otaman_cli.console.messages_tree import MessageGroup

        if self._painting:
            return
        group = getattr(node, "data", None)
        if isinstance(group, MessageGroup):
            self._group_open[self._group_key(group)] = is_open

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        self._remember_toggle(event.node, True)

    def on_tree_node_collapsed(self, event: Tree.NodeCollapsed) -> None:
        self._remember_toggle(event.node, False)

    def _restore_cursor(self, stem) -> None:
        """Keep the cursor on the row it was on; else start on the first row.

        A Tree has NO cursor until something sets one (`cursor_line` is -1), so
        without this the action keys would do nothing until the human pressed an
        arrow — the flat list highlighted its first item. And the cursor has to
        SURVIVE a repaint: the loader polls, every poll repaints, and a cursor that
        snapped back to the top each time would make the list unusable while
        messages arrive.
        """
        tree = self.query_one("#inbox-tree", Tree)
        if stem is not None:
            for line, tree_line in enumerate(tree._tree_lines):  # noqa: SLF001
                row = self._row_of(tree_line.node)
                if row is not None and getattr(row, "stem", None) == stem:
                    tree.cursor_line = line
                    return
        if self.focus_row(0) is None:
            # Nothing visible to land on (every group collapsed): the first header.
            tree.cursor_line = 0

    @staticmethod
    def _row_of(node):
        """The message a tree node carries, or None if it is a group header.

        Tested by what it is NOT: a group is the only node type this screen
        creates, so everything else carrying data is a row. An `isinstance(...,
        Proposal)` test here would reject the lightweight row doubles five test
        modules build — and, more to the point, would make the screen care about a
        class instead of a contract, which the flat list never did.
        """
        from otaman_cli.console.messages_tree import MessageGroup

        data = getattr(node, "data", None)
        return None if isinstance(data, MessageGroup) else data

    def _highlighted_proposal(self):
        """The message under the cursor, or None on a group header."""
        return self._row_of(getattr(self.query_one("#inbox-tree", Tree), "cursor_node", None))

    def _answer_target(self):
        """ccha 1.2 — the same cursor row the decide keys act on."""
        return self._highlighted_proposal()

    def _after_answer(self) -> None:
        self._load()

    def focus_row(self, index: int = 0):
        """Put the cursor on the *index*-th VISIBLE message row; return it (cmt 1.2).

        The flat list let a caller say `index = 0`; a tree has to skip group headers
        and collapsed rows to mean the same thing. Used by the action tests and by
        anything that wants "the top item" without knowing the grouping.
        """
        tree = self.query_one("#inbox-tree", Tree)
        seen = 0
        for line, tree_line in enumerate(tree._tree_lines):  # noqa: SLF001 - Textual's index
            row = self._row_of(tree_line.node)
            if row is None:
                continue
            if seen == index:
                tree.cursor_line = line
                return row
            seen += 1
        return None

    def visible_rows(self) -> list:
        """Every message row the tree is currently showing, in paint order.

        A collapsed group's rows are deliberately absent: this answers "what can the
        human see", which is the question the triage change is about.
        """
        tree = self.query_one("#inbox-tree", Tree)
        rows = [self._row_of(line.node) for line in tree._tree_lines]  # noqa: SLF001
        return [row for row in rows if row is not None]

    def _decision_target(self):
        row = self._highlighted_proposal()
        return row if row is not None and row.is_decision else None

    def _after_decision(self, target=None) -> None:
        """crs 2.2 — apply the expected delta; do NOT rescan.

        A decided item leaves the pending queue, and the store already knows
        that. Re-reading the bus to discover what the write just did is the
        cost this removes — the row disappears now, and the watcher's echo
        confirms it. If the echo disagrees, `_reconcile` says so loudly rather
        than snapping the row back without explanation.
        """
        from otaman_cli.console.loader import KIND_MESSAGE

        if target is None:
            return
        self._optimistic.expect_decided(
            KIND_MESSAGE,
            target.stem,
            action="decision",
            label=getattr(target, "subject", "") or target.stem,
        )

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        """Enter: a group toggles, a message opens (cmt 1.2).

        Toggle is NOT refused on a mandatory group. The invariant the delta states
        is about what renders — and the next paint re-expands it from the policy, so
        a hand-collapsed must-see group cannot stay hidden. Refusing the keystroke
        instead would have to be enforced on `space` and the mouse too, in a widget
        shared with the artifact lens.
        """
        row = self._row_of(event.node)
        if row is None:
            # A group header (or a placeholder leaf): Enter toggles it.
            if getattr(event.node, "data", None) is not None:
                event.node.collapse() if event.node.is_expanded else event.node.expand()
            return
        # A decision opens the decide view; a plain message opens the read view.
        if row.is_decision:
            self.app.push_screen(ProposalScreen(self.program, row))
        else:
            self.app.push_screen(InboxMessageScreen(self.program, row))

    def action_back(self) -> None:
        self.app.pop_screen()


def _authored_change_roots(program, roots):
    """*roots* reduced to the authored changes awaiting spec-approval (2.2).

    The set comes from `artifacts.list_authored_changes` — the same one the old
    standalone browser listed and `advance_to_spec_approved` accepts — so the
    filtered view and the action agree by construction. Change nodes are lifted
    to the top level: a human reviewing authored specs wants the changes, not
    the outcomes they hang under.
    """
    try:
        from otaman_cli.console import artifacts

        names = {c.name for c in artifacts.list_authored_changes(program)}
    except Exception:  # noqa: BLE001 - unresolvable specs repo → nothing to filter to
        return []
    if not names:
        return []
    found, seen = [], set()

    def walk(nodes):
        for n in nodes:
            if n.kind == "change" and n.id in names and n.id not in seen:
                seen.add(n.id)
                found.append(n)
            walk(n.children)

    walk(roots)
    return found


class ArtifactTree(Tree):
    """The artifact tree, with D1's arrow semantics actually bound.

    Textual's own `Tree` binds `space` to toggle and `shift+left/right` to walk
    ancestors. It binds plain `→`/`←` to NOTHING. D1 (Roman, 2026-09-21) ruled
    `→` expands and `←` collapses, every lens strip has advertised exactly that
    since console-lens 1.1, and the keys have never once done anything — Roman
    found them dead on the value and capability lenses driving v0.5.17. The
    strip was not describing behaviour, it was describing an intention.

    Bound on the WIDGET rather than the screen, deliberately: the lifecycle lens
    is a DataTable that uses `←`/`→` for horizontal cursor movement and already
    omits the expand/collapse strip, so a screen-level priority binding would
    have broken the one lens that was behaving correctly.

    D1 and nothing more. `→` on a leaf or an already-expanded node does nothing,
    and `←` on a collapsed node does NOT walk to the parent. Both are
    conventional tree behaviour and neither was ruled; `shift+left` already goes
    to the parent, and quietly widening a ruling is how the advertised strip
    stopped matching the keys in the first place.
    """

    BINDINGS = [
        Binding("right", "expand_cursor", "Expand", show=False),
        Binding("left", "collapse_cursor", "Collapse", show=False),
    ]

    def action_expand_cursor(self) -> None:
        node = self.cursor_node
        if node is not None and node.allow_expand and not node.is_expanded:
            node.expand()

    def action_collapse_cursor(self) -> None:
        node = self.cursor_node
        if node is not None and node.is_expanded:
            node.collapse()


class MessagesTree(ArtifactTree):
    """The Messages tree (cmt 1.2) — the artifact tree's arrow contract, reused.

    Subclassed rather than re-bound: `→ expands / ← collapses` was advertised on
    every lens strip for weeks while bound to nothing, and the fix for that was ONE
    widget that actually implements it. A second copy here is how that divergence
    starts again. Nothing is added — the grouping lives in
    `otaman_cli.console.messages_tree`, and Enter is the screen's.
    """


class TreeScreen(Screen):
    """The linked artifact tree (console-ux-redesign 1.3 / D2): outcomes →
    solutions → changes as one navigable tree, priority-sorted, status-colored,
    BLOCKED naming the blocker; outcome-first where registries are enabled,
    simplified otherwise. Native ↑↓/→/← move+expand+collapse; enter opens the
    change detail; f toggles closed items (hidden by default). Loads off-thread."""

    BINDINGS = [
        # `:` opens command mode (1.3). `f` stays as SUGAR for the closed-state
        # filter rather than a second mechanism — D2's whole point is that the
        # per-lens ad-hoc toggles stop growing.
        Binding("colon", "command_mode", "Filter/command", priority=True),
        Binding("f", "toggle_closed", "Show/hide closed", priority=True),
        Binding("p", "toggle_panel", "Read panel", priority=True),
        # 2.2 — spec review is an ACTION on an authored change row, not a screen.
        Binding("v", "review", "Spec-approve (authored)", priority=True),
        # ccha 1.1 — the marker on these rows names `y`, so `y` has to be pressable
        # HERE. It was bound only on LifecycleScreen, which made the tree's own
        # "◀ you (otaman ratify)" name a CLI verb for want of a local key.
        Binding("y", "ratify", "Ratify (complete, unarchived)", priority=True),
        # 3.1 — one key cycles value → capability → lifecycle.
        Binding("L", "cycle_lens", "Switch lens", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        # Esc clears an active filter first, and only then leaves the screen —
        # otherwise the key that "gets you out" of a filter also throws away the
        # screen you were filtering.
        Binding("escape", "clear_filter", "Clear filter / back", priority=True),
        Binding("q", "clear_filter", "Back", priority=True),
    ]

    def __init__(
        self,
        program: Program,
        *,
        authored_only: bool = False,
        lens: str | None = None,
        projections=None,
    ) -> None:
        super().__init__()
        from otaman_cli.console.projections import Projections
        from otaman_cli.console.tree import LENS_VALUE

        self.program = program
        # crs 2.1 — lens structures are built once and read thereafter. Before
        # this, a lens switch rebuilt the tree from disk: 2773ms for `value`,
        # 1920ms for `delivery`, against a 50ms budget. Nothing about the data
        # had changed; the screen simply had nowhere to keep it.
        self._projections = projections if projections is not None else Projections(program)
        self._show_closed = False
        self._panel_open = False
        # 3.1 — Artifacts is ONE door with three lenses over the same objects.
        self._lens = lens or LENS_VALUE
        self._rows: list = []  # lifecycle-lens rows
        # 1.3 — the active filter (persists, displayed, Esc-cleared) and the
        # one-shot view command (`e+`/`e-`), which deliberately holds no state.
        from otaman_cli.console.filter_grammar import Query

        self._query = Query()
        self._pending_view: str | None = None
        self._awaiting_count = 0
        # 2.2 — `b`'s new home: Artifacts filtered to authored changes, which is
        # what the standalone spec-review browser used to be a separate screen for.
        self._authored_only = authored_only

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Artifact tree · {self.program.name}",
            "↑↓ move · → expand · ← collapse · enter open · v spec-approve · "
            "f closed · p read · r refresh · esc back · q back",
        )
        notice = Static("", id="tree-notice", markup=False)
        notice.display = False
        yield notice
        # The active-filter line and the `:` input. Both hidden until used —
        # a filter that is not filtering must not cost a row of screen.
        active = Static("", id="tree-filter", markup=False)
        active.display = False
        yield active
        # The placeholder is the grammar's only on-screen documentation, so `a`
        # goes in it — see the awaiting-note comment in `_apply_lens`.
        cmd = Input(
            placeholder=":a awaiting you   ·   :p1 sappr t login   ·   e+ / e- expand/collapse",
            id="tree-command",
        )
        cmd.display = False
        yield cmd
        with Horizontal(id="tree-row"):
            yield ArtifactTree("artifacts", id="artifact-tree")
            with VerticalScroll(id="tree-side"):
                yield Static("", id="tree-side-body", markup=False)
        # The lifecycle lens is a TABLE, not a tree — same door, same objects,
        # different arrangement (D2). Both widgets exist; one is shown.
        table = DataTable(id="artifact-lifecycle", zebra_stripes=True, cursor_type="row")
        table.display = False
        yield table
        yield Footer()

    def on_mount(self) -> None:
        # the `p` side panel starts hidden; a right-side read-in-place pane (1.4)
        side = self.query_one("#tree-side")
        side.styles.width = "45%"
        side.display = False
        # Columns come from the SHARED set (3.1) so the lens and the standalone
        # screen cannot disagree about them.
        from otaman_cli.console.lifecycle import LIFECYCLE_COLUMNS

        self.query_one("#artifact-lifecycle", DataTable).add_columns(*LIFECYCLE_COLUMNS)
        # Enter opens the detail and does NOT toggle (defect 4). Textual's own
        # docstring: "If `auto_expand` is True use of this action on a non-leaf
        # node will cause both an expand/collapse event to occur, as well as a
        # selected event." Our banner and canon both say arrows move/expand/
        # collapse and Enter opens — the default contradicted the contract we
        # advertise.
        self.query_one("#artifact-tree", Tree).auto_expand = False
        # A bus delta invalidates the lens projections too: an approval landing
        # elsewhere changes what is awaiting the human, and the marker beside a
        # row has to move with it.
        store = getattr(self.app, "store", None)
        if store is not None:
            self._projections.bind(store)
        self._apply_lens()
        self._reload()

    def on_unmount(self) -> None:
        self._projections.unbind()

    # ------------------------------------------------------------------ 1.3
    def action_command_mode(self) -> None:
        """`:` opens the command line (1.3)."""
        cmd = self.query_one("#tree-command", Input)
        cmd.display = True
        cmd.value = ""
        cmd.focus()

    def on_input_submitted(self, event) -> None:
        if getattr(event.input, "id", "") != "tree-command":
            return
        from otaman_cli.console.filter_grammar import parse

        text = (event.value or "").lstrip(":").strip()
        cmd = self.query_one("#tree-command", Input)
        cmd.display = False
        query = parse(text)
        if query.error:
            # The error IS the feedback — the view is left exactly as it was,
            # because emptying the screen on a typo teaches nothing.
            self.app.notify(query.error, severity="warning", timeout=8)
            self._restore_focus()
            return
        if query.terms or not query.view:
            # A bare view command (`:e+`) must NOT clear the active filter — it
            # acts within it (D2). Only a line carrying terms replaces them, and
            # an empty line clears.
            self._query = query
        self._pending_view = query.view
        self._render_active_filter()
        self._reload()
        self._restore_focus()

    def _restore_focus(self) -> None:
        """Focus back to whichever widget this lens renders into."""
        from otaman_cli.console.tree import LENS_LIFECYCLE

        if self._lens == LENS_LIFECYCLE:
            self.query_one("#artifact-lifecycle", DataTable).focus()
        else:
            self.query_one("#artifact-tree", Tree).focus()

    def _render_active_filter(self) -> None:
        """Show what is filtering, or hide the line entirely (D4: no empty rows)."""
        line = self.query_one("#tree-filter", Static)
        text = self._query.describe() if self._query else ""
        if text:
            line.update(f"filter: {text}   (esc clears)")
            line.display = True
        else:
            line.update("")
            line.display = False

    def action_clear_filter(self) -> None:
        """Esc clears the filter; with none active it leaves the screen (1.3)."""
        from otaman_cli.console.filter_grammar import Query

        cmd = self.query_one("#tree-command", Input)
        if cmd.display:
            cmd.display = False
            self._restore_focus()
            return
        if self._query and not self._query.is_empty:
            self._query = Query()
            self._render_active_filter()
            self._reload()
            return
        self.action_back()

    def action_cycle_lens(self) -> None:
        """Cycle value → capability → lifecycle (3.1)."""
        from otaman_cli.console.tree import next_lens

        self._lens = next_lens(self._lens)
        self._apply_lens()
        self._reload()

    def _apply_lens(self) -> None:
        """Show the widget this lens renders into, and say which lens is active."""
        from otaman_cli.console.tree import LENS_LABEL, LENS_LIFECYCLE, lens_orientation

        is_table = self._lens == LENS_LIFECYCLE
        table = self.query_one("#artifact-lifecycle", DataTable)
        table.display = is_table
        self.query_one("#tree-row").display = not is_table
        # FOCUS follows the lens (defects 1 + 2). Hiding the focused widget drops
        # focus and nothing restored it, so after one visit to the lifecycle lens
        # the keyboard was dead on EVERY lens until the human clicked — and with
        # nothing focused Textual draws no cursor, which is why the selected row
        # only appeared after a mouse click. Both of Roman's reports, one cause.
        (table if is_table else self.query_one("#artifact-tree", Tree)).focus()
        label = LENS_LABEL.get(self._lens, self._lens)
        # D1's arrow semantics have to survive THIS call, not just compose():
        # _apply_lens runs on mount and on every lens switch, so the strip it
        # writes is the only one a reader ever sees. It previously dropped
        # "→ expand · ← collapse" entirely, which made the ruling invisible —
        # and the advertised strip IS the discoverable surface (gate 6.1 F1).
        #
        # The table lens omits them rather than inheriting them: it cannot
        # expand, and advertising a key that does nothing is the same class of
        # lie the strip exists to prevent.
        nav = "↑↓ move · enter open" if is_table else "↑↓ move · → expand · ← collapse · enter open"
        # The orientation line (1.2): a lens is a QUESTION, and which one was
        # documented only in source comments beside the constants — invisible to
        # the person actually looking at the screen.
        orientation = lens_orientation(self._lens)
        # "N awaiting you" (1.4) — the count the `:a` filter selects, from the
        # same derived set, so the header and the filter cannot disagree.
        #
        # The count NAMES its filter. Roman drove v0.5.17 hunting
        # spec-approval candidates and asked for "a quick filter for
        # awaiting-approval specs" — which had shipped in 1.4 and which he never
        # found, because `:a` appeared in the grammar's docstring, in the SCR and
        # nowhere on the screen. A count that tells you how many are waiting and
        # not how to see them is the number without the door.
        count = getattr(self, "_awaiting_count", 0)
        awaiting_note = f"  ·  {count} awaiting you (:a)" if count else ""
        self.query_one("#mode-banner", Static).update(
            f"Artifacts · {self.program.name} — {label} lens"
            + awaiting_note
            + (f"  ·  {orientation}" if orientation else "")
            + f"\n{nav} · L lens · v spec-approve · f closed · p read · "
            "r refresh · esc back · q back"
        )

    def action_refresh(self) -> None:
        # `r` is the human saying "I think this is stale" — it must invalidate
        # the projections too, or it would repaint the same prebuilt structure.
        invalidate_read_caches()
        self._projections.invalidate()
        self._reload()

    def action_toggle_closed(self) -> None:
        self._show_closed = not self._show_closed
        self._reload()

    def action_toggle_panel(self) -> None:
        """`p` toggles the right-side read-in-place panel (tree-view-polish 1.4)."""
        self._panel_open = not self._panel_open
        self.query_one("#tree-side").display = self._panel_open
        if self._panel_open:
            tree = self.query_one("#artifact-tree", Tree)
            self._update_panel(getattr(tree.cursor_node, "data", None))

    def on_tree_node_highlighted(self, event) -> None:
        if self._panel_open:
            self._update_panel(getattr(event.node, "data", None))

    def _update_panel(self, node) -> None:
        body = self.query_one("#tree-side-body", Static)
        if node is None:
            body.update("(nothing selected)")
            return
        if node.kind in ("outcome", "solution"):
            # From the PROJECTION: this runs on every cursor move while the side
            # panel is open, and derived it directly at ~128ms per arrow key.
            text = self._projections.node_detail(node.kind, node.id)
            body.update(text or f"{node.id}")
        else:
            # The context line (1.2) rather than a hand-assembled status string:
            # the row is deliberately narrow (a wide row hijacks ←/→ into
            # horizontal scroll), so the description and the refs it points at
            # have to live here. Same helper the tree uses, so the panel and the
            # row can never describe the same node differently.
            from otaman_cli.console.tree import context_line

            context = context_line(node, refs=self._node_refs(node))
            body.update(
                f"{node.id}\n  status: {node.status or node.kind}"
                + (f"\n  {context}" if context else "")
            )

    def _node_refs(self, node) -> list[str]:
        """The JTBD/SOL/ADR/SCR references a row points at (1.2).

        Read from the stamps and provenance edges that already exist — an
        outcome-id stamp on a change, the requested_by/approved_by SCR stems on
        its `.openspec.yaml`. Nothing new is stored, so there is no second
        source to drift (the D3 argument, applied to references).
        """
        refs: list[str] = []
        try:
            if node.kind == "change":
                from otaman_cli.console.tree import _change_outcome_id

                oid = _change_outcome_id(self.program, node.id)
                if oid:
                    refs.append(str(oid))
        except Exception:  # noqa: BLE001 - a missing stamp is not an error here
            pass
        return refs

    def _reload(self) -> None:
        self.run_worker(self._load, thread=True, exclusive=True, group="tree")

    def _load(self) -> None:
        from otaman_cli.console.tree import LENS_LIFECYCLE

        if self._lens == LENS_LIFECYCLE:
            from otaman_cli.console.filter_grammar import matches

            rows = self._projections.lifecycle_rows()
            if self._query is not None and not self._query.is_empty:
                awaiting = self._awaiting_ids()
                # A flat table needs no path-preservation — the row IS the hit.
                # Filtering stays OUT of the cache: it is microseconds over a
                # prebuilt list, and caching per query would key on text the
                # human is still typing.
                rows = [r for r in rows if matches(self._query, r, awaiting=awaiting)]
            self.app.call_from_thread(self._paint_lifecycle, rows)
            return

        roots = self._projections.tree(self._lens, show_closed=self._show_closed)
        if self._authored_only:
            roots = _authored_change_roots(self.program, roots)
        awaiting = self._awaiting_ids()
        count = self._stamp_awaiting(roots, awaiting)
        roots = self._filtered(roots)
        notice = self._projections.notice()
        self.app.call_from_thread(self._populate, roots, notice)
        self.app.call_from_thread(self._set_awaiting_count, count)

    def _stamp_awaiting(self, roots: list, awaiting: Mapping[str, str]) -> int:
        """Mark every row that is waiting on the human; return how many.

        Counted on the UNFILTERED tree deliberately: "3 awaiting you" is a fact
        about the program, not about the current filter. A count that shrank when
        you typed `:p1` would be answering a different question from the one the
        header asks.
        """
        seen: set[str] = set()

        def walk(nodes) -> None:
            for node in nodes:
                if node.id in awaiting:
                    node.awaiting = True
                    node.awaiting_action = awaiting.get(node.id, "") or ""
                    seen.add(node.id)
                walk(node.children or [])

        walk(roots)
        return len(seen)

    def _set_awaiting_count(self, count: int) -> None:
        self._awaiting_count = count
        self._apply_lens()

    def _filtered(self, roots: list) -> list:
        """Prune the tree to the active filter, keeping the PATH to each hit.

        `matches_tree` keeps a branch when anything inside it matches, so a
        `:p1` on an outcome-first tree still shows which outcome the P1 change
        sits under instead of emptying the screen.
        """
        from otaman_cli.console.filter_grammar import matches_tree

        query = self._query
        if query is None or query.is_empty:
            return roots
        awaiting = self._awaiting_ids()

        def prune(node):
            kept = [
                prune(c) for c in (node.children or []) if matches_tree(query, c, awaiting=awaiting)
            ]
            node.children = kept
            return node

        return [prune(r) for r in roots if matches_tree(query, r, awaiting=awaiting)]

    def _awaiting_ids(self) -> dict[str, str]:
        """The set the marker, the header count and `:a` ALL key on (D3).

        Two existing sources, unioned, and neither is new storage:

          * the lifecycle derivation's ``next_actor`` — a complete-unarchived
            change with no approval is ratify-blocked on the human, which is
            exactly what `y` on this screen (and `otaman ratify`) acts on;
          * ``list_authored_changes`` — the set awaiting spec-approval, which is
            exactly what `v` acts on.

        Derived rather than registered, so there is no "needs approval" list to
        go stale, and the filter cannot disagree with the action beside it.

        Returns id -> the ACTION that clears it, because the union has two different
        actions and the marker used to name neither: a complete-unarchived change wore
        "◀ you" on the value lens and `v` refused it, leaving Roman with a marker he
        could not act on (spec-agent 20261004T123258). A mapping rather than a second
        set, so every `id in awaiting` consumer — the filter's `:a`, the header count —
        keeps working untouched.
        """
        awaiting: dict[str, str] = {}
        try:
            # The PROJECTION's rows, not a fresh derivation. This ran on every
            # _load — so a lens switch paid 1468ms here on top of rebuilding the
            # tree, for a set that changes only when the lifecycle does.
            for row in self._projections.lifecycle_rows():
                actor = str(getattr(row, "next_actor", "") or "")
                if "human" in actor.lower():
                    name = getattr(row, "name", None)
                    if name:
                        # `otaman ratify` is a human-only audited verb, so the console
                        # offers no key for it — which is exactly why the marker has to
                        # say where to go.
                        # ccha 1.1 — `y` is bound on the tree now, so the marker
                        # names the KEY rather than the CLI verb it pointed at.
                        awaiting[str(name)] = "y"
        except Exception:  # noqa: BLE001 - an underivable lifecycle is not an error here
            pass
        try:
            from otaman_cli.console import artifacts

            # `v` is the in-console action for these.
            awaiting.update({c.name: "v" for c in artifacts.list_authored_changes(self.program)})
            # dae 1.2 — a change blocked on a decision-required IS awaiting the
            # human, and `:a` is the filter that answers "what needs me". From
            # the projection: a lens may not scan the bus on a render path.
            #
            # Applied LAST so it wins an overlap: an unanswered decision-required is a
            # PREREQUISITE, and sending the operator to `v` on a change whose decision
            # is still open would be sending them to the wrong act.
            # ccha 1.2 — `w` answers a decision-required, on the Messages screen
            # (`m`). Both keys are named because the act is not on this screen.
            awaiting.update({name: "m then w" for name in self._projections.blocked_by_decision()})
        except Exception:  # noqa: BLE001 - unresolvable specs repo → that half is empty
            pass
        return awaiting

    def _paint_lifecycle(self, rows: list) -> None:
        """The lifecycle lens — the Roman-defined columns, rendered by the SAME
        cell mapping the standalone screen uses (3.1)."""
        from otaman_cli.console.lifecycle import lifecycle_row_cells

        self._rows = rows
        table = self.query_one("#artifact-lifecycle", DataTable)
        table.clear()
        for r in rows:
            table.add_row(*lifecycle_row_cells(r))

    def _populate(self, roots, notice=None) -> None:
        notice_w = self.query_one("#tree-notice", Static)
        if notice:
            from rich.text import Text

            notice_w.update(Text(f"⚠ {notice}", style="bold red"))
            notice_w.display = True
        else:
            notice_w.update("")
            notice_w.display = False
        tree = self.query_one("#artifact-tree", Tree)
        tree.clear()
        closed_hint = "showing closed" if self._show_closed else "closed hidden"
        tree.root.set_label(f"artifacts ({closed_hint})")
        tree.root.expand()
        if not roots:
            tree.root.add_leaf("(no artifacts)")
            return
        # clip rows to the tree's content width so no row overflows → ←/→ stay
        # collapse/expand instead of being hijacked into horizontal scroll.
        width = tree.size.width - 4 if tree.size.width else 0
        for r in roots:
            self._add(tree.root, r, width)
        self._apply_pending_view(tree)

    def _apply_pending_view(self, tree) -> None:
        """Act on a one-shot `:e+` / `:e-`, then forget it (D2).

        A VIEW command holds no state — it acts once. It runs AFTER the tree is
        populated and after the filter has pruned it, which is what makes
        `:p1 e+` expand only the P1 rows: the composition is free because both
        halves came from one parsed line.
        """
        from otaman_cli.console.filter_grammar import VIEW_EXPAND_ALL

        view, self._pending_view = self._pending_view, None
        if view is None:
            return

        def walk(node):
            for child in node.children:
                if child.children:
                    child.expand() if view == VIEW_EXPAND_ALL else child.collapse()
                    walk(child)

        if view == VIEW_EXPAND_ALL:
            tree.root.expand()
        walk(tree.root)

    def _add(self, parent, node, width=0) -> None:
        from rich.text import Text

        # per-column colors from the one shared palette (tree-view-polish 1.2);
        # short lowercase value words, no enum reprs (1.1).
        label = Text()
        for text, style in node.row_segments():
            label.append(text, style=style or None)
        if width and label.cell_len > width:
            label.truncate(width, overflow="ellipsis")
        # A reference is always a LEAF: it navigates on activation and never
        # expands in place (D4), so it cannot grow a second copy of a subtree.
        if node.children and node.kind != "reference":
            branch = parent.add(label, data=node, expand=not node.collapsed)
            for child in node.children:
                self._add(branch, child, width)
        else:
            parent.add_leaf(label, data=node)

    def action_ratify(self) -> None:
        """Ratify the highlighted complete-unarchived change (ccha 1.1).

        Reuses the row's `awaiting_action` — the classification #284 put on the node —
        rather than re-deciding which human step a row needs. There is exactly one
        place that maps a row to its act, and this reads it.

        The WRITE is `console.lifecycle.ratify_change`, which shares
        `spec_ratify.ratification_fields` with `otaman ratify` itself, so a record
        minted here is shape-identical to a CLI-minted one by construction rather
        than by agreement.
        """
        node = self._cursor_node()
        if node is None:
            return
        hint = getattr(node, "awaiting_action", "") or ""
        if node.kind != "change" or hint != "y":
            # The dead-end rule: name the act that applies, never a bare refusal.
            if hint:
                self.app.notify(
                    f"{node.id} is awaiting you, but not for ratification — "
                    f"the action here is: {hint}",
                    timeout=8,
                )
            else:
                self.app.notify(
                    f"{node.id} is not a complete-unarchived change awaiting "
                    "ratification — nothing to ratify here.",
                    timeout=6,
                )
            return

        def _after(reason: str | None) -> None:
            if reason is None:
                return
            if not reason.strip():
                self.app.notify("Ratify needs a reason.", severity="error", timeout=5)
                return
            from otaman_cli.console.identity import resolve_identity
            from otaman_cli.console.journal import run_decision_action
            from otaman_cli.console.lifecycle import ratify_change

            # Two defects in one line, both fatal to the ratification:
            # `resolve_identity` takes the program root (TypeError inside a Textual
            # callback kills the app, so the console flashed and exited to bash with
            # nothing written), and `by:` is typed `str` — the object would have
            # been wrong even if the call had worked.
            #
            # Every other call site in this file passes the root (`:68`, `:310`,
            # `:869`, `:2782`, `:3493`); this handler was the only argument-less one.
            # `:2782` is the OTHER ratify path and already does both halves right,
            # which is why ratifying from one screen worked and from the artifacts
            # tree did not. Reported by spec-agent after Roman lost a ratification
            # of `bus-test-isolation` (20261225T141202).
            who = resolve_identity(self.program.root).operator
            ok, detail = run_decision_action(
                self.app,
                action="ratify",
                target=node.id,
                fn=lambda: ratify_change(
                    self.program,
                    node.id,
                    by=who or "",
                    reason=reason.strip(),
                    surface=CONSOLE_SURFACE,
                ),
            )
            if ok:
                self.app.notify(detail or f"ratified {node.id}", timeout=6)
                self._load()

        self.app.push_screen(ReasonModal("ratify", f"change {node.id!r}"), _after)

    def action_review(self) -> None:
        """Spec-approve the highlighted authored change (2.2).

        Reuses `artifacts.advance_to_spec_approved` — the same function the
        lifecycle key, `otaman spec approve` and the b-screen all run — so the
        transition validation, approver hat and audit record are identical from
        every entry point. A row that is not an authored change is refused by
        name rather than ignored (the dead-end rule).
        """
        node = self._cursor_node()
        if node is None:
            return
        if node.kind != "change" or not self._is_authored(node.id):
            # The dead-end rule, inverted: this row may legitimately wear "◀ you" for a
            # DIFFERENT reason, and "nothing to review here" told Roman the marker was
            # lying when it was the refusal that was incomplete. Name the act that
            # applies (spec-agent 20261004T123258).
            hint = getattr(node, "awaiting_action", "") or ""
            if hint and hint != "v":
                self.app.notify(
                    f"{node.id} is awaiting you, but not for spec-approval — "
                    f"the action here is: {hint}",
                    timeout=8,
                )
                return
            self.app.notify(
                f"{node.id} is not an authored change awaiting spec-approval — "
                "nothing to review here.",
                timeout=6,
            )
            return

        def _after(reason: str | None) -> None:
            if reason is None:
                return
            from otaman_cli.console import artifacts
            from otaman_cli.console.journal import run_decision_action

            ok, _ = run_decision_action(
                self.app,
                action="spec-approve",
                target=node.id,
                fn=lambda: artifacts.advance_to_spec_approved(
                    self.program, node.id, reason=reason, surface=CONSOLE_SURFACE
                ),
            )
            if ok:
                self._reload()

        critique = _critique_of(self.program, node.id)
        self.app.push_screen(ReasonModal("spec-approve", f"change {node.id!r}", critique), _after)

    def _navigate_to(self, kind: str, node_id: str) -> None:
        """Open the referenced node's own view (D4: references navigate).

        Deliberately opens the TARGET's detail rather than scrolling the tree to
        it: the reference exists because the target lives under a different
        parent, so "go there" is a view change, not a cursor move.
        """
        if not kind or not node_id:
            return
        if kind == "change":
            self.app.push_screen(ChangeDetailScreen(self.program, node_id))
        elif kind in ("outcome", "solution"):
            self.app.push_screen(RegistryDetailScreen(self.program, kind, node_id))
        else:
            self.app.notify(f"{node_id} ({kind}) has no detail view yet.", timeout=5)

    def _capability_detail(self, node) -> None:
        """A capability root's own read-out: its requirement headings (3.2)."""
        from otaman_cli.console.capability import _specs_dirs

        specs_dir, _ = _specs_dirs(self.program)
        spec_file = (specs_dir / node.id / "spec.md") if specs_dir else None
        if spec_file is None or not spec_file.is_file():
            self.app.notify(f"No spec file for capability {node.id}.", timeout=5)
            return
        self.app.push_screen(CapabilityDetailScreen(self.program, node.id, spec_file))

    def _cursor_node(self):
        """The highlighted tree row's data, or None — a seam mirroring
        LifecycleScreen's `_highlighted`, so actions are testable without
        driving Textual's cursor."""
        tree = self.query_one("#artifact-tree", Tree)
        return getattr(tree.cursor_node, "data", None)

    def _is_authored(self, change_name: str) -> bool:
        try:
            from otaman_cli.console import artifacts

            return any(c.name == change_name for c in artifacts.list_authored_changes(self.program))
        except Exception:  # noqa: BLE001 - unresolvable specs repo → not reviewable
            return False

    def on_data_table_row_selected(self, event) -> None:
        """Enter on a lifecycle row opens its change detail (D1).

        The lifecycle lens renders a DataTable, and this screen only handled
        tree selection — so Enter did nothing on one of the three lenses D1
        makes uniform. Indexes `_rows`, the same list `_paint_lifecycle` stored,
        so the row under the cursor and the change opened cannot disagree.
        """
        index = getattr(event, "cursor_row", None)
        rows = getattr(self, "_rows", None) or []
        if not isinstance(index, int) or not (0 <= index < len(rows)):
            return  # stale cursor after a refresh — ignore, never raise into the TUI
        name = getattr(rows[index], "name", None)
        if name:
            self._open_change(name)

    def _open_change(self, name: str) -> None:
        """Push the change detail — one door, so both lenses open the same screen."""
        self.app.push_screen(ChangeDetailScreen(self.program, name))

    def on_tree_node_selected(self, event) -> None:
        node = getattr(event.node, "data", None)
        if node is None:
            return
        # A reference NAVIGATES to its target (D4) rather than opening itself.
        if node.kind == "reference":
            self._navigate_to(node.ref_kind, node.ref_id)
            return
        if node.kind == "capability":
            self._capability_detail(node)
            return
        if node.kind == "disposition":
            # A ledger row minted nothing — there is no artifact to open, and
            # saying so is better than a dead keypress.
            self.app.notify(f"{node.id} — no change was minted from this.", timeout=6)
            return
        if node.kind == "change":
            self._open_change(node.id)
        elif node.kind in ("outcome", "solution"):
            # enter opens the FULL artifact content (otaman <kind> show, in-console),
            # not a status-only popup (cofounder addendum, Roman feedback).
            self.app.push_screen(RegistryDetailScreen(self.program, node.kind, node.id))
        else:
            extra = f" — BLOCKED by {node.blocked_by}" if node.blocked_by else ""
            self.app.notify(f"{node.id}: {node.status or node.kind}{extra}", timeout=5)

    def action_back(self) -> None:
        self.app.pop_screen()


class _CapturedItemRow(ListItem):
    """One captured item in the list."""

    def __init__(self, item) -> None:
        super().__init__()
        self.item = item

    def compose(self) -> ComposeResult:
        from otaman_cli.captured import CapturedKind

        kind = "ref " if self.item.kind is CapturedKind.SUSPEND_REF else "idea"
        status = self.item.status.value
        tail = ""
        if self.item.ref is not None:
            tail = f"   {self.item.ref.change} {self.item.ref.task}"
        elif self.item.converted_to:
            tail = f"   -> {self.item.converted_to}"
        yield Label(f"[{kind}] {status:9} {self.item.title}{tail}", markup=False)


class CapturedScreen(Screen):
    """Parked ideas and suspended-task refs — captured-items 1.3, design D5.

    ITS OWN SCREEN, deliberately: D5 says a captured item is pre-artifact, so it
    is "NOT part of the artifact tree" and "NOT the assigned-tasks list". Putting
    it in either would have claimed something about it that is not true — the tree
    is for things decided about, and the tasks list is for work assigned.

    The three actions are `console/captured_actions`, not inline here, so they are
    testable without a pilot and so the rules D4 fixes live in one place.
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("u", "resume", "Resume ref", priority=True),
        Binding("v", "convert", "Convert idea", priority=True),
        Binding("x", "drop", "Drop", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Captured — parked items · {self.program.name}",
            "u resume ref · v convert idea · x drop · r refresh · esc back · q back",
        )
        yield ListView(id="captured-list")
        yield Static("", id="captured-detail")
        yield Footer()

    def on_mount(self) -> None:
        self._load()

    def action_refresh(self) -> None:
        # `r` is the human saying "I think this is stale", so it invalidates the
        # read caches like every other refresh action — asserted fleet-wide by
        # `test_every_refresh_action_invalidates_the_caches`, which caught this.
        # The captured store is read straight from disk, but a uniform `r` is the
        # point: an operator should not have to know which screens cache.
        invalidate_read_caches()
        self._load()

    def _load(self) -> None:
        from otaman_cli.captured import list_items

        try:
            items = list_items(self.program.root)
        except Exception as exc:  # noqa: BLE001 - an unreadable item must be VISIBLE
            # `list_items` raises rather than skipping, by design: a parked thought
            # that silently vanishes is the ghost-queue shape. So the screen says
            # so rather than rendering a short list that looks complete.
            lv = self.query_one("#captured-list", ListView)
            lv.clear()
            lv.append(ListItem(Label(f"Captured items could not be read: {exc}", markup=False)))
            return
        lv = self.query_one("#captured-list", ListView)
        lv.clear()
        if items:
            for it in items:
                lv.append(_CapturedItemRow(it))
        else:
            lv.append(ListItem(Label('Nothing captured. `otaman capture "..."` to park one.')))
        self._show_detail(items[0] if items else None)

    def _selected(self):
        lv = self.query_one("#captured-list", ListView)
        item = lv.highlighted_child
        return item.item if isinstance(item, _CapturedItemRow) else None

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        self._show_detail(self._selected())

    def _show_detail(self, item) -> None:
        panel = self.query_one("#captured-detail", Static)
        if item is None:
            panel.update("")
            return
        lines = [
            f"{item.title}",
            f"  id       {item.id}",
            f"  kind     {item.kind.value}",
            f"  status   {item.status.value}",
            f"  created  {item.created} by {item.created_by}",
        ]
        if item.ref is not None:
            lines.append(f"  ref      {item.ref.agent} · {item.ref.change} · {item.ref.task}")
        if item.target_type is not None:
            lines.append(f"  target   {item.target_type.value}")
        if item.converted_to:
            lines.append(f"  became   {item.converted_to}")
        if item.note:
            lines.append(f"  note     {item.note}")
        lines.append("")
        lines.append("Parked — pre-artifact. Nothing here is approved or assigned.")
        panel.update("\n".join(lines))

    # ---- actions (D4). Each refuses on the wrong kind rather than mis-promising.

    def _act(self, label: str, fn) -> None:
        item = self._selected()
        if item is None:
            self.app.notify("Nothing selected.", severity="warning", timeout=4)
            return
        try:
            detail = fn(item)
        except ValueError as exc:
            # The kind rules live in captured_actions; this surfaces their words
            # rather than restating them, so one wording explains the refusal.
            self.app.notify(str(exc), severity="error", timeout=6)
            return
        self.app.notify(detail or f"{label}: {item.id}", timeout=5)
        self._load()

    def action_resume(self) -> None:
        from otaman_cli.console.captured_actions import resume_item
        from otaman_cli.console.identity import resolve_identity

        by = resolve_identity(self.program.root).operator

        def _do(item):
            _, stem = resume_item(self.program.root, item, by=by)
            return f"resumed — nudged {item.ref.agent} ({stem})" if stem else "resumed"

        self._act("resumed", _do)

    def action_convert(self) -> None:
        from otaman_cli.console.captured_actions import convert_item

        def _after(target: str | None) -> None:
            if target is None:
                return
            if not target.strip():
                self.app.notify(
                    "Convert needs what it became (an SCR stem or artifact path).",
                    severity="error",
                    timeout=5,
                )
                return
            self._act("converted", lambda it: _convert_one(it, target))

        def _convert_one(item, target: str):
            convert_item(self.program.root, item, converted_to=target.strip())
            return f"converted -> {target.strip()}"

        if self._selected() is None:
            self.app.notify("Nothing selected.", severity="warning", timeout=4)
            return
        self.app.push_screen(ReasonModal("convert", "what it became"), _after)

    def action_drop(self) -> None:
        from otaman_cli.console.captured_actions import drop_item

        def _after(reason: str | None) -> None:
            if reason is None:
                return
            if not reason.strip():
                self.app.notify("Drop needs a reason.", severity="error", timeout=5)
                return
            self._act(
                "dropped",
                lambda it: (
                    drop_item(self.program.root, it, reason=reason.strip()),
                    "dropped — the file is kept for the audit",
                )[1],
            )

        if self._selected() is None:
            self.app.notify("Nothing selected.", severity="warning", timeout=4)
            return
        self.app.push_screen(ReasonModal("drop", "reason"), _after)

    def action_back(self) -> None:
        self.app.pop_screen()


class RegistryDetailScreen(Screen):
    """Full outcome/solution artifact detail (console-ux-redesign, cofounder
    addendum): the in-console equivalent of ``otaman outcome show`` / ``otaman
    solution show``, opened by enter on an outcome/solution node — replacing the
    old status-only popup so a clipped row's full content is one keypress away."""

    BINDINGS = [
        Binding("a", "accept_cost", "Accept cost", priority=True),
        Binding("c", "choose", "Choose", priority=True),
        Binding("d", "discard", "Discard", priority=True),
        # 1.2 — the status verbs as state-derived console actions. Advertised,
        # not hidden: an operation whose only path is a show=False key is the
        # discoverability defect rule 5 audits for (1.4).
        Binding("P", "promote", "Promote", priority=True),
        Binding("D", "demote", "Demote", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def _status_verb(self, action: str) -> None:
        """Run promote/demote against this node, refusing per the state machine.

        The availability AND the refusal reason both come from `check_action`
        (D2) — the console renders the machine's answer instead of deciding for
        itself, so a status verb cannot be offered here and refused by the CLI,
        or vice versa.
        """
        if self.kind != "outcome":
            self.app.notify(f"{action} applies to outcomes, not {self.kind}s", timeout=4)
            return
        from otaman_cli.console.registry_detail import _find, _load_raw
        from otaman_cli.registries.outcomes import check_action

        data = _load_raw(self.program, "outcomes")
        node = _find((data or {}).get("outcomes") or [], self.node_id)
        if not node:
            self.app.notify("outcome not found", severity="warning", timeout=5)
            return
        verdict = check_action(action, node.get("status"))
        if not verdict.allowed:
            self.app.notify(verdict.reason, severity="warning", timeout=8)
            return
        # Through the SAME verb a human would run at the shell (D4) — one write
        # path, so the console cannot drift from the CLI's transition handling.
        from otaman_cli.console.setup import run_verb

        result = run_verb(self.program, ["outcome", action, self.node_id])
        self.app.notify(result.output, severity="information" if result.ok else "error", timeout=8)
        if result.ok:
            self._reload()

    def action_promote(self) -> None:
        self._status_verb("promote")

    def action_demote(self) -> None:
        self._status_verb("demote")

    def __init__(self, program: Program, kind: str, node_id: str) -> None:
        super().__init__()
        self.program = program
        self.kind = kind
        self.node_id = node_id
        # (outcome_id, solution_id) for the accept-cost verb, or None when not offerable
        self._accept_args: tuple[str, str] | None = None
        # team-mode 2.4b — solution-node decision affordances
        self._choose_args: tuple[str, str] | None = None  # (outcome_id, solution_id)
        #: WHY an action is not offerable — shown, not discarded (JTBD-138).
        self._choose_note: str = "not a solution node"
        self._accept_note: str = "not a solution node"
        self._discard_note: str = "not a solution node"
        self._discard_ok: bool = False

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"{self.kind.capitalize()} detail — {self.node_id}",
            "↑↓ scroll · a accept-cost · c choose · d discard · esc back · q back",
        )
        with VerticalScroll(id="registry-detail-scroll"):
            yield Static("Loading…", id="registry-detail", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self._reload()

    def _reload(self) -> None:
        """Render the detail OFF the UI thread.

        This ran inline, so opening a detail view blocked the console for the
        length of the read — ~287ms cold on the live program (role_emphasis
        27ms + node_detail_text 101ms + accept_cost_candidate 159ms). Every
        other screen loads through a worker; this one did not, and it is the
        screen reached by pressing enter on a row, so the block landed exactly
        where a keypress should have felt instant.

        "Loading…" is already on screen from `compose`, so there is nothing to
        paint before the worker returns.
        """
        self.run_worker(self._reload_worker, thread=True, exclusive=True, group="registry-detail")

    def _reload_worker(self) -> None:
        from otaman_cli.console.registry_detail import node_detail_text, role_emphasis

        # 4.2 — the acting hat EMPHASISES its field groups; nothing is hidden.
        # (Was: a `scope` that hid the others, which made a CTO see less than an
        # unresolved identity.)
        emphasis = role_emphasis(self.program)
        text = (
            node_detail_text(self.program, self.kind, self.node_id, emphasis=emphasis)
            or "(no detail)"
        )
        # team-mode 2.4a (+ follow-up) — surface the one-key accept-cost affordance.
        # Outcome node: auto-derive the single clear solution. Solution node: accept
        # THIS solution's cost (dissolves the multi-candidate gap, no choose step).
        self._accept_args = None
        if self.kind == "outcome":
            from otaman_cli.console.accept_cost import accept_cost_candidate

            sol, note = accept_cost_candidate(self.program, self.node_id)
            if sol:
                self._accept_args = (self.node_id, sol)
                text += f"\n\n▶ ACCEPT-COST available (press a) — {note}"
            elif "solution node" in note:  # multi-candidate → point at the solutions
                text += f"\n\n▷ {note}"
        elif self.kind == "solution":
            from otaman_cli.console.accept_cost import solution_accept_candidate
            from otaman_cli.console.decisions import choose_candidate, discard_candidate

            # JTBD-138 third instance (cofounder-agent 20260922T223451): each of
            # these helpers already returns WHY it is not offerable, and all three
            # call sites threw that reason away — so a solution whose work was
            # DONE ("already the chosen solution") rendered exactly like one that
            # was never eligible, and pressing the key said only "not available for
            # this node". A completed state read as a broken one: Roman
            # accept-costed JTBD-112, which sets chosen-solution, then reported he
            # could not choose SOL-1121. The data was right; the surface could not
            # say so. The reason is now shown either way, and the key repeats it.
            outcome_id, note = solution_accept_candidate(self.program, self.node_id)
            self._accept_note = note
            if outcome_id:
                self._accept_args = (outcome_id, self.node_id)
                text += f"\n\n▶ ACCEPT-COST available (press a) — {note}"
            else:
                text += f"\n\n· accept-cost unavailable — {note}"
            # team-mode 2.4b — CHOOSE / DISCARD on the solution node (CTO hat)
            self._choose_args = None
            c_outcome, c_note = choose_candidate(self.program, self.node_id)
            self._choose_note = c_note
            if c_outcome:
                self._choose_args = (c_outcome, self.node_id)
                text += f"\n\n▶ CHOOSE available (press c) — {c_note}"
            else:
                text += f"\n\n· choose unavailable — {c_note}"
            self._discard_ok, d_note = discard_candidate(self.program, self.node_id)
            self._discard_note = d_note
            if self._discard_ok:
                text += f"\n\n▶ DISCARD available (press d) — {d_note}"
            else:
                text += f"\n\n· discard unavailable — {d_note}"
        self.app.call_from_thread(self._paint_detail, text)

    def _paint_detail(self, text: str) -> None:
        self.query_one("#registry-detail", Static).update(text)

    def _hat_advisory_notify(self) -> None:
        from otaman_cli.console.decisions import acting_decision_hat

        holds, operator = acting_decision_hat(self.program)
        if not holds:  # advisory at Mode 1 — warn, then proceed
            self.app.notify(
                f"advisory: {operator or 'you'} does not hold the CTO/founder hat",
                severity="warning",
                timeout=5,
            )

    def _notify_result(self, verb: str, result) -> None:
        self.app.notify(
            (f"{verb}: " if result.ok else f"{verb} failed: ") + result.output,
            severity="information" if result.ok else "error",
            timeout=6,
        )
        self._reload()

    def action_choose(self) -> None:
        if self.kind != "solution" or not self._choose_args:
            self.app.notify(f"choose unavailable — {self._choose_note}", timeout=4)
            return
        from otaman_cli.console.decisions import run_choose

        self._hat_advisory_notify()
        outcome_id, solution_id = self._choose_args
        self._notify_result("chose solution", run_choose(self.program, outcome_id, solution_id))

    def action_discard(self) -> None:
        if self.kind != "solution" or not self._discard_ok:
            self.app.notify(f"discard unavailable — {self._discard_note}", timeout=4)
            return
        from otaman_cli.console.decisions import run_discard

        def _after(reason: str | None) -> None:
            if not reason:  # cancelled or empty → discard requires a reason
                return
            self._hat_advisory_notify()
            result = run_discard(self.program, self.node_id, reason)
            self._notify_result("discarded solution", result)

        self.app.push_screen(ReasonModal("discard", f"solution {self.node_id!r}"), _after)

    def action_accept_cost(self) -> None:
        if not self._accept_args:
            self.app.notify(f"accept-cost unavailable — {self._accept_note}", timeout=4)
            return
        from otaman_cli.console.accept_cost import acting_hat_holds, run_accept_cost

        holds, operator = acting_hat_holds(self.program)
        if not holds:  # advisory at Mode 1 — warn, then proceed
            who = operator or "you"
            self.app.notify(
                f"advisory: {who} does not hold the CEO/founder hat for accept-cost",
                severity="warning",
                timeout=5,
            )
        outcome_id, solution_id = self._accept_args
        result = run_accept_cost(self.program, outcome_id, solution_id)
        self.app.notify(
            ("accepted cost: " if result.ok else "accept-cost failed: ") + result.output,
            severity="information" if result.ok else "error",
            timeout=6,
        )
        self._reload()

    def action_back(self) -> None:
        self.app.pop_screen()


class InboxMessageScreen(_AnswerAction, Screen):
    """Full read view of one inbox message (console-ux-redesign 1.2)."""

    BINDINGS = [
        # ccha 1.2 — the SAME key as the grouped view. `action_answer` existed here
        # and was bound to nothing, so it was unreachable from the keyboard.
        Binding("w", "answer", "Answer (decision-required)", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, message) -> None:
        super().__init__()
        self.program = program
        self.message = message

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        sender = f"{self.message.from_agent}{' (human)' if self.message.from_human else ''}"
        yield _mode_banner(
            f"Message — {self.message.subject}",
            f"from {sender} · {self.message.msg_type} · esc back · q back",
        )
        yield Static(
            f"{self.message.subject}   —   from {sender}   ({self.message.timestamp})",
            id="inbox-msg-title",
            markup=False,
        )
        yield MarkdownViewer(
            read_body(self.message) or "(empty message)",
            show_table_of_contents=False,
            id="inbox-msg-body",
        )
        yield Footer()

    def _answer_target(self):
        """ccha 1.2 — the message this screen is showing."""
        return self.message

    def _after_answer(self) -> None:
        self.app.pop_screen()

    def action_back(self) -> None:
        self.app.pop_screen()


def _critique_of(program: Program, change: str) -> list[str]:
    """The requirement critique of *change*, whole: every view of it scrolls."""
    from otaman_cli import critique_view
    from otaman_cli.console.artifacts import _specs_changes_dir

    changes = _specs_changes_dir(program)
    if changes is None:
        return []
    return critique_view.requirement_lines(program.root, changes / change, everything=True)


#: The first row of a spec review, beside the change's files.
_CRITIQUE_ITEM = "requirement critique"


class ReasonModal(ModalScreen[str | None]):
    """Capture a one-line reason for a decision (1.2: every verb records a reason).

    Enter submits the typed reason (may be empty); Esc cancels the decision. The
    result is delivered to the push_screen callback: a string (possibly "") to
    proceed, or None when cancelled.
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", priority=True)]

    def __init__(self, verb: str, target: str = "", details: list[str] | None = None) -> None:
        super().__init__()
        self._verb = verb
        self._target = (target or "").strip()
        #: What the person should read before deciding. It blocks nothing.
        self._details = details or []

    def compose(self) -> ComposeResult:
        # console-undo 1.1 — the prompt NAMES what is about to be acted on.
        # "Defer — enter a reason" is accurate and useless: Roman deferred an
        # item and could not tell which one. A caller that passes no target
        # still gets the old wording rather than an empty quote, because a
        # prompt naming nothing is the defect, not the fallback.
        head = (
            f"{self._verb.capitalize()} {self._target}" if self._target else self._verb.capitalize()
        )
        if self._details:
            with VerticalScroll(id="reason-details") as details:
                # Two thirds of the screen at most: the input stays in sight.
                details.styles.height = "auto"
                details.styles.max_height = "66%"
                yield Static("\n".join(self._details), markup=False)
        yield Static(
            f"{head} — enter a reason (optional), Enter to confirm:",
            id="reason-prompt",
            markup=False,
        )
        yield Input(placeholder="reason…", id="reason-input")

    def on_mount(self) -> None:
        self.query_one("#reason-input", Input).focus()

    def _journal(self, outcome: str) -> None:
        """Record how this modal ended (gate 6.1 F2, requirement 2).

        Diagnosing the F2 loss cost three round-trips with Roman precisely
        because the journal could not distinguish "the human pressed Esc" from
        "the callback was dropped" — both looked like a modal that opened and
        produced nothing. Now a cancel says so, and a submit is always followed
        immediately by an `action-intent`; a `modal-submitted` with no intent
        after it means the chain broke, and says exactly where.
        """
        log = getattr(self.app, "session_log", None)
        if log is not None:
            log.event(outcome, verb=self._verb)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._journal("modal-submitted")
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self._journal("modal-cancelled")
        self.dismiss(None)


class LeaveConsoleModal(ModalScreen[bool]):
    """ "Leave the console?" — the one way out (console-exit-confirmation).

    Only `y` leaves. Every key a hand may still be holding or reach for by habit
    (`q`, Enter, Esc) keeps the console open, so holding `q` cannot close it.
    """

    BINDINGS = [
        Binding("y", "leave", "Yes, leave", priority=True),
        Binding("n,enter,escape,q", "stay", "No, stay", priority=True),
    ]

    def compose(self) -> ComposeResult:
        yield Static(
            "Leave the console?   y leave · Enter, Esc, n or q stay",
            id="leave-prompt",
            markup=False,
        )
        yield Footer()

    def action_leave(self) -> None:
        self.dismiss(True)

    def action_stay(self) -> None:
        self.dismiss(False)


class ProposalScreen(_DecisionActions, Screen):
    """Read the rendered item and approve / reject / defer it (task 1.2).

    The human's keypress here is the confirmation — no LLM, no adapter prompt.
    Each verb first captures a reason (ReasonModal), then routes through
    decision.py stamped with the SSH-derived identity: a spec-change-request
    approve mints `spec-change-approved` (parity with `/otaman:approve`);
    outcome-proposal decisions are audit sign-offs; defer records an audit entry
    and leaves the item pending. Every decision leaves a bus audit entry.
    """

    BINDINGS = [
        Binding("a", "approve", "Approve", priority=True),
        Binding("A", "approve_auto", "Approve (auto-delivery)", priority=True),
        Binding("x", "reject", "Reject", priority=True),
        Binding("d", "defer", "Defer", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    #: The gate record scrolls on its own so a long one cannot push the body away.
    DEFAULT_CSS = "#proposal-gate { height: auto; max-height: 40%; }"

    def __init__(self, program: Program, proposal: Proposal) -> None:
        super().__init__()
        self.program = program
        self.proposal = proposal

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            "Proposal — read & decide",
            "a approve · A approve-auto · x reject · d defer · esc back · q back",
        )
        yield Static(
            f"{self.proposal.subject}   —   from {self.proposal.from_agent}",
            id="proposal-title",
            markup=False,
        )
        body = read_body(self.proposal)
        # generated-artifact-quality 1.3 — completeness BEFORE the decision keys
        # act, and only for the artifacts the standard governs. 54 of 119 SCRs
        # carried TODO sections and the team-mode one was APPROVED with three of
        # four reading TODO; the human could not see that without scrolling the
        # body. This is a FACT line — sections filled, anchors present, the
        # author's declared evidence level — never a score. A number would
        # invite ranking SCRs by it, which is refused until an independent
        # critic exists to produce one (the RESERVED-slot precedent, and the
        # triage scorer that ranked rejected-cheap above recommended).
        if self.proposal.msg_type == "spec-change-request":
            from otaman_cli.scr_gate import scr_template

            template = scr_template()
            if template is not None:
                facts = template.completeness(body)
                if not facts["template"]:
                    marker = "·"  # legacy: a fact, not a fault
                elif facts["unfilled"]:
                    marker = "⚠"
                else:
                    marker = "✓"
                yield Static(
                    f"{marker} {template.completeness_line(body)}",
                    id="proposal-completeness",
                    markup=False,
                )
            # No shared template on this install → say NOTHING. An empty
            # completeness line reads as "measured, and it is blank", which is
            # a claim; absence of the line is the honest rendering of absence.
        # The computed score WITH what lowered it, and every critic's findings.
        record = gate_record(self.program, self.proposal)
        if record:
            yield VerticalScroll(Static("\n".join(record), markup=False), id="proposal-gate")
        yield MarkdownViewer(body, show_table_of_contents=False, id="proposal-body")
        yield Footer()

    # The decide path lives in _DecisionActions, shared with the merged
    # Messages list so both run the same writes.
    def _decision_target(self):
        return self.proposal

    def _after_decision(self, target=None) -> None:
        # Pop back to the list, which repaints from the STORE — its
        # on_screen_resume no longer rescans (2.1), and the row it must lose is
        # removed by the list's own optimistic delta (2.2).
        self.app.pop_screen()

    def action_back(self) -> None:
        self.app.pop_screen()


_TRIAGE_ABBR = {
    "active": "active",
    "archive-candidate": "arch-cand",
    "paused-decision": "paused",
    "absorbed": "absorbed",
    "dormant": "dormant",
}


class LifecycleScreen(Screen):
    """The lifecycle TABLE (IHC 1.5 / D10): every active change, one row, columns
    from the spec, grouped by triage class (active rows first — the moving work
    separates from the dormant tail at a glance). ``n`` nudges the highlighted
    row's next actor; the row shows when it was last nudged (anti-spam).
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("n", "nudge", "Nudge", priority=True),
        # One human-advance key serving both steps where the human is the
        # blocker: spec-approve an authored change, ratify a complete one (1.5).
        Binding("y", "ratify", "Approve/Ratify", priority=True),
        Binding("a", "archive", "Archive", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    # The column set lives in console.lifecycle and is SHARED with the Artifacts
    # lifecycle lens (3.1), so "verbatim" is structural rather than a promise.
    from otaman_cli.console.lifecycle import LIFECYCLE_COLUMNS as _COLUMNS

    def __init__(self, program: Program, *, projections=None) -> None:
        super().__init__()
        self.program = program
        self._rows: list = []  # ChangeRow in table order, indexed by cursor_row
        # crs 2.1 — the SAME projection the lifecycle lens reads. Deriving
        # separately here would be a second source of truth for one table, and
        # the standalone screen and the lens could then disagree about a row.
        from otaman_cli.console.projections import Projections

        self._projections = projections if projections is not None else Projections(program)

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Lifecycle — all changes by triage · {self.program.name}",
            "↑↓ rows · n nudge · y approve/ratify · a archive · r refresh · esc back · q back",
        )
        table = DataTable(id="lifecycle-table", cursor_type="row", zebra_stripes=True)
        yield table
        yield Static("", id="lifecycle-detail", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#lifecycle-table", DataTable)
        for col in self._COLUMNS:
            table.add_column(col, key=col)
        self._load()

    def action_refresh(self) -> None:
        # `r` must invalidate the projection too, or it would repaint the same
        # prebuilt rows — the same rule TreeScreen's refresh follows.
        invalidate_read_caches()
        self._projections.invalidate()
        self._load()

    def action_back(self) -> None:
        self.app.pop_screen()

    def _load(self) -> None:
        self.run_worker(self._worker, thread=True, exclusive=True, group="lifecycle")

    def _worker(self) -> None:
        self.app.call_from_thread(self._paint, self._projections.lifecycle_rows())

    def _paint(self, rows: list) -> None:
        self._rows = rows
        table = self.query_one("#lifecycle-table", DataTable)
        table.clear()
        from otaman_cli.console.lifecycle import lifecycle_row_cells

        for r in rows:
            table.add_row(*lifecycle_row_cells(r))
        if not rows:
            self.query_one("#lifecycle-detail", Static).update("No changes found.")

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        idx = event.cursor_row
        if 0 <= idx < len(self._rows):
            r = self._rows[idx]
            note = f" — {r.triage_note}" if r.triage_note else ""
            self.query_one("#lifecycle-detail", Static).update(
                f"{r.name}: {r.triage or 'untriaged'}{note}"
            )

    def action_nudge(self) -> None:
        table = self.query_one("#lifecycle-table", DataTable)
        idx = table.cursor_row
        if not (0 <= idx < len(self._rows)):
            return
        row = self._rows[idx]

        def _after(note: str | None) -> None:
            if note is None:
                return
            from otaman_cli.console.journal import run_decision_action
            from otaman_cli.lifecycle import send_nudge

            ok, _ = run_decision_action(
                self.app,
                action="nudge",
                target=row.name,
                fn=lambda: send_nudge(self.program, row, note=note),
            )
            if ok:
                self._load()  # refresh so the last-nudged column updates

        self.app.push_screen(ReasonModal("nudge", f"change {row.name!r}"), _after)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        # Enter opens the per-change detail view (1.3).
        idx = event.cursor_row
        if 0 <= idx < len(self._rows):
            self.app.push_screen(ChangeDetailScreen(self.program, self._rows[idx].name))

    def _highlighted(self):
        table = self.query_one("#lifecycle-table", DataTable)
        idx = table.cursor_row
        return self._rows[idx] if 0 <= idx < len(self._rows) else None

    def _advanceable(self, change_name: str) -> bool:
        """Whether *change_name* is one the spec-approved advance accepts.

        Asks ``artifacts.list_authored_changes`` — the SAME set the b-screen
        offers and ``advance_to_spec_approved`` accepts — so the console's offer
        condition can't drift from the action's acceptance condition.
        """
        try:
            from otaman_cli.console import artifacts

            return any(c.name == change_name for c in artifacts.list_authored_changes(self.program))
        except Exception:  # noqa: BLE001 - unresolvable specs repo → not advanceable
            return False

    def _human_can_act(self, row) -> bool:
        """Whether a human act exists for *row* — read off the row's PROJECTION.

        human-attestation-integrity 2.4 / seam 3.1. Three things this must not
        be, each of which it was at some point while being written:

        * a substring test on the rendered `next_actor` (it required the literal
          "ratify", so `spec-approve` got no key while the screen said the human
          was the blocker);
        * a re-derivation of core's rule, which seam 3.1 forbids;
        * a `.openspec.yaml` read here — `test_console_no_render_path_io` caught
          exactly that and was right: views are unwired from filesystem IO, so
          the decision is computed once where the row is built and carried.
        """
        return bool(getattr(row, "human_act", None))

    def action_ratify(self) -> None:
        """The human's ADVANCE action (ratify-spec-approve-split 1.5).

        The human is the blocker at two different lifecycle steps, and this key
        serves whichever one the highlighted row is actually waiting on:
        an AUTHORED change waits on the dispatch gate (advance to spec-approved),
        a COMPLETE one waits ratify-blocked at the archive gate (ratify). It
        previously handled only the second and answered the first with "not
        ratify-blocked" — a dead end on a step the screen itself displays, which
        is what the canon now forbids. Where neither applies the refusal NAMES
        the command that does, so the key is never merely inert.
        """
        row = self._highlighted()
        if row is None:
            return

        # An authored change: the human's decision IS the dispatch-gate blocker.
        if self._advanceable(row.name):
            self._advance_to_spec_approved(row)
            return

        # 2.4: the offer condition reads core's PREDICATE, not prose in the
        # rendered next-actor string. It used to require the literal "ratify" in
        # `row.next_actor`, so the key was inert for a human act spelled any
        # other way — and `spec-approve` is spelled another way. Matching the
        # rendering also meant a change to the wording silently disabled the key.
        if not self._human_can_act(row):
            self.app.notify(
                f"{row.name} is at stage {row.stage or 'unknown'} — nothing for the human to "
                f"advance here. To approve an authored change: `otaman spec approve {row.name}`; "
                f'to ratify a complete one: `otaman ratify {row.name} --reason "..."`.',
                timeout=8,
            )
            return

        def _after(reason: str | None) -> None:
            if reason is None:
                return
            if not reason.strip():
                self.app.notify("Ratify needs a reason.", severity="error", timeout=5)
                return
            from otaman_cli.console.identity import resolve_identity
            from otaman_cli.console.journal import run_decision_action
            from otaman_cli.console.lifecycle import ratify_change

            by = resolve_identity(self.program.root).operator
            ok, _ = run_decision_action(
                self.app,
                action="ratify",
                target=row.name,
                fn=lambda: ratify_change(
                    self.program, row.name, by=by, reason=reason, surface=CONSOLE_SURFACE
                ),
            )
            if ok:
                self._load()

        self.app.push_screen(ReasonModal("ratify", f"change {row.name!r}"), _after)

    def _advance_to_spec_approved(self, row) -> None:
        """Advance an authored row to spec-approved (1.5), via the shared action.

        Runs ``artifacts.advance_to_spec_approved`` — the same code the b-screen
        and ``otaman spec approve`` use — so the transition validation, approver
        hat and audit record are identical from every entry point. The review
        note is optional here (unlike ratify's mandatory reason): this is the
        normal approval path, not a bypass of one.
        """

        def _after(reason: str | None) -> None:
            if reason is None:
                return
            from otaman_cli.console import artifacts
            from otaman_cli.console.journal import run_decision_action

            ok, _ = run_decision_action(
                self.app,
                action="spec-approve",
                target=row.name,
                fn=lambda: artifacts.advance_to_spec_approved(
                    self.program, row.name, reason=reason, surface=CONSOLE_SURFACE
                ),
            )
            if ok:
                self._load()

        critique = _critique_of(self.program, row.name)
        self.app.push_screen(ReasonModal("spec-approve", f"change {row.name!r}", critique), _after)

    def action_archive(self) -> None:
        # D1: archive is offered only on a complete-unarchived row whose archive
        # gate is ALLOWED (the gate is re-checked inside archive_change).
        from otaman_cli.lifecycle import COMPLETE_UNARCHIVED

        row = self._highlighted()
        if row is None:
            return
        if row.state != COMPLETE_UNARCHIVED:
            self.app.notify(
                f"Archive not applicable — {row.name} is not complete-unarchived.", timeout=5
            )
            return
        from otaman_cli.console.journal import run_decision_action
        from otaman_cli.console.lifecycle import archive_change

        ok, _ = run_decision_action(
            self.app,
            action="archive",
            target=row.name,
            fn=lambda: archive_change(self.program, row.name, surface=CONSOLE_SURFACE),
        )
        if ok:
            self._load()


class CapabilityDetailScreen(Screen):
    """One capability's requirements, read in place (3.2).

    The capability lens answers "what does the system do"; this is the read-out
    of a single answer. Renders the spec's own markdown rather than a summary —
    the spec IS the artifact, and paraphrasing it here would create a second
    description to drift.
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, capability: str, spec_file) -> None:
        super().__init__()
        self.program = program
        # NOT `self.name`: Textual's Widget already owns that as a read-only
        # property, so assigning it raises at construction.
        self.capability = capability
        self.spec_file = spec_file

    def compose(self) -> ComposeResult:
        from otaman_cli.console.capability import requirement_count

        yield _header()
        yield _identity_badge_widget(self.program.root)
        count = requirement_count(self.spec_file)
        yield _mode_banner(
            f"Capability — {self.capability}",
            f"{count} requirement{'s' if count != 1 else ''} · esc back · q back",
        )
        try:
            body = self.spec_file.read_text(encoding="utf-8")
        except OSError as exc:
            body = f"(could not read {self.spec_file}: {exc})"
        yield MarkdownViewer(body, show_table_of_contents=False, id="capability-body")
        yield Footer()

    def action_back(self) -> None:
        self.app.pop_screen()


class ChangeDetailScreen(Screen):
    """Per-change detail (console-lifecycle-actions 1.3): stage, triage, tasks,
    gate results with block reasons, delivery badge, artifacts (per-file), and the
    actions available to the viewer on this change."""

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, name: str) -> None:
        super().__init__()
        self.program = program
        self.change_name = name
        self._detail: dict = {}
        self._meta = None

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Change detail — {self.change_name}",
            "↑↓ files · esc back · q back",
        )
        yield Static("", id="detail-summary", markup=False)
        yield ListView(id="detail-files")
        with VerticalScroll(id="detail-view-scroll"):
            yield Static("", id="detail-view", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        from otaman_cli.console.lifecycle import change_detail
        from otaman_cli.console.metadata import change_metadata

        self._detail = change_detail(self.program, self.change_name)
        self._meta = change_metadata(self.program, self.change_name)
        self.query_one("#detail-summary", Static).update(self._summary_text())
        files = self._detail.get("artifacts", [])
        lv = self.query_one("#detail-files", ListView)
        for f in files:
            lv.append(_FileItem(f))
        if files:
            self._show(files[0])

    def _summary_text(self) -> str:
        d = self._detail
        if not d:
            return f"(no detail for {self.change_name})"
        badge = "  [auto-delivery]" if d.get("delivery") == "auto" else ""
        lines = [
            f"stage: {d.get('stage') or '—'}   state: {d.get('state')}{badge}",
            f"triage: {d.get('triage') or 'untriaged'}"
            + (f" — {d['triage_note']}" if d.get("triage_note") else ""),
            f"tasks: {d.get('tasks_done', 0)}/{len(d.get('tasks', []))}"
            f"   next: {d.get('next_actor')}",
            "gates: " + " · ".join(self._gate_labels(d.get("gates", {}))),
            "actions: " + ", ".join(d.get("actions", [])),
        ]
        # 3.4 / D5 — the approved SCR appears HERE, as provenance on the change
        # it minted, rather than as a node of its own anywhere in the tree.
        provenance = d.get("provenance") or []
        if provenance:
            lines.append("provenance:")
            lines.extend(f"  {line}" for line in provenance)
        # S9/S10 metadata (creator/when/priority/deadline slot/pm-sync id).
        meta = getattr(self, "_meta", None)
        if meta is not None:
            from otaman_cli.console.metadata import metadata_lines

            lines.extend(metadata_lines(meta))
        return "\n".join(lines)

    @staticmethod
    def _gate_labels(gates: dict) -> list[str]:
        out = []
        for g, v in gates.items():
            if v["violations"]:
                label = f"{g}=BLOCKED(" + "; ".join(v["violations"]) + ")"
            else:
                label = f"{g}=ok"
            if notes := outcome_link_gate.reports(v.get("notices", [])):
                label += " (" + "; ".join(notes) + ")"
            out.append(label)
        return out

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, _FileItem):
            self._show(item.relname)

    def _show(self, relname: str) -> None:
        change_dir = self._detail.get("change_dir")
        if change_dir is None:
            return
        from otaman_cli.console.artifacts import read_artifact

        text = read_artifact(change_dir, relname) or "(empty)"
        self.query_one("#detail-view", Static).update(f"── {relname} ──\n\n{text}")

    def action_back(self) -> None:
        self.app.pop_screen()


class _AuthoredItem(ListItem):
    def __init__(self, change) -> None:
        super().__init__(Label(f"{change.name}  ({len(change.files)} files)", markup=False))
        self.change = change


class _FileItem(ListItem):
    def __init__(self, relname: str) -> None:
        super().__init__(Label(relname, markup=False))
        self.relname = relname


class ArtifactBrowserScreen(Screen):
    """IHC iteration 2 — changes at stage `authored` awaiting spec-approved review.

    Wired to SLE's stage machine: selecting a change opens ChangeReviewScreen,
    whose approve action mints the real spec-approved signal (set_stage +
    notification). The feature guard is dropped now that core's substrate exists.
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Spec review — authored changes awaiting approval · {self.program.name}",
            "enter review · r refresh · esc back · q back",
        )
        yield ListView(id="authored-list")
        yield Footer()

    def action_refresh(self) -> None:
        invalidate_read_caches()
        self._load()

    def action_back(self) -> None:
        self.app.pop_screen()

    def on_screen_resume(self) -> None:
        # SINGLE load path: ScreenResume fires on the initial push AND on every
        # return from a review, so this covers both. Loading ALSO from on_mount
        # double-populated the list on first show — ListView.append adds children
        # synchronously while clear() is deferred, so two loads in one burst
        # briefly stacked to 2 items (the intermittent Windows `assert 2 == 1`
        # in test_browser_lists_authored_changes). One trigger, no race.
        self._load()

    def _load(self) -> None:
        """Scan OFF the UI thread, like every other list here (crs 2.3).

        No "Loading…" placeholder. `ListView.clear()` is deferred, so a
        placeholder appended here could still be present when the worker's paint
        lands — two rows, the stale one above the results. Windows CI caught
        exactly that; on the faster runners the timing hid it. The scan is
        short and the list simply fills, which is what it did before #221 moved
        the scan off the thread.
        """
        self.run_worker(self._load_worker, thread=True, exclusive=True, group="authored")

    def _load_worker(self) -> None:
        from otaman_cli.console.artifacts import list_authored_changes

        self.app.call_from_thread(self._paint_authored, list_authored_changes(self.program))

    def _paint_authored(self, changes) -> None:
        lv = self.query_one("#authored-list", ListView)
        lv.clear()
        if changes:
            for c in changes:
                lv.append(_AuthoredItem(c))
        else:
            lv.append(ListItem(Label("No changes awaiting spec-approved review.")))

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, _AuthoredItem):
            self.app.push_screen(ChangeReviewScreen(self.program, item.change))


class ChangeReviewScreen(Screen):
    """Per-file view of an authored change; approve → spec-approved / request changes."""

    BINDINGS = [
        Binding("a", "approve", "Approve (spec-approved)", priority=True),
        Binding("c", "request_changes", "Request changes", priority=True),
        Binding("escape", "back", "Back", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program, change) -> None:
        super().__init__()
        self.program = program
        self.change = change

    def compose(self) -> ComposeResult:
        yield _header()
        yield _identity_badge_widget(self.program.root)
        yield _mode_banner(
            f"Spec review — {self.change.name}",
            "↑↓ files · a approve (→ spec-approved) · c request changes · esc back · q back",
        )
        # dae 2.2 — the envelope renders BESIDE the artifacts, not behind a key.
        # It is reviewed as part of spec-approval, so a reviewer who has to go
        # looking for it is a reviewer who approves it unread.
        yield Static("", id="change-envelope", markup=False)
        yield ListView(id="artifact-files")
        with VerticalScroll(id="artifact-view-scroll"):
            yield Static("", id="artifact-view", markup=False)
        yield Footer()

    def _render_envelope(self) -> None:
        """Show what this change asks to be pre-authorized (dae 2.2).

        Read from `.openspec.yaml` here rather than carried on the row: the row
        came from a listing, and an envelope shown at approval time has to be
        the one on disk right now. One read when a review screen opens is the
        lazy-detail shape the render-path guard registers, not a scan.
        """
        from otaman_cli import envelope as envelope_mod

        widget = self.query_one("#change-envelope", Static)
        raw = None
        try:
            from otaman_core.spec_lifecycle import read_openspec

            path = getattr(self.change, "path", None)
            if path is not None:
                raw = (read_openspec(Path(path) / ".openspec.yaml") or {}).get("authorizes")
        except Exception:  # noqa: BLE001 - unreadable → say so, never render "none"
            widget.update("authorizes: NOT READ — .openspec.yaml could not be parsed")
            return
        parsed, error = (None, "") if raw is None else envelope_mod.validate_raw(raw)
        if error:
            widget.update(f"authorizes: INVALID — {error}")
            return
        widget.update("\n".join(envelope_mod.render_lines(parsed)))

    def on_mount(self) -> None:
        self._render_envelope()
        lv = self.query_one("#artifact-files", ListView)
        lv.append(_FileItem(_CRITIQUE_ITEM))
        for f in self.change.files:
            lv.append(_FileItem(f))
        # Shown first: it is read before the documents are approved.
        self._show(_CRITIQUE_ITEM)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, _FileItem):
            self._show(item.relname)

    def _show(self, relname: str) -> None:
        from otaman_cli.console.artifacts import read_artifact

        if relname == _CRITIQUE_ITEM:
            text = "\n".join(_critique_of(self.program, self.change.name))
        else:
            text = read_artifact(self.change.change_dir, relname) or "(empty)"
        self.query_one("#artifact-view", Static).update(f"── {relname} ──\n\n{text}")

    def action_back(self) -> None:
        self.app.pop_screen()

    def action_approve(self) -> None:
        self._prompt("approve")

    def action_request_changes(self) -> None:
        self._prompt("request changes")

    def _prompt(self, verb: str) -> None:
        def _after(reason: str | None) -> None:
            if reason is None:
                return
            self._apply(verb, reason)

        details = _critique_of(self.program, self.change.name) if verb == "approve" else None
        self.app.push_screen(ReasonModal(verb, f"change {self.change.name!r}", details), _after)

    def _apply(self, verb: str, reason: str) -> None:
        from otaman_cli.console import artifacts
        from otaman_cli.console.journal import run_decision_action

        if verb == "approve":

            def fn():
                return artifacts.advance_to_spec_approved(
                    self.program, self.change.name, reason=reason, surface=CONSOLE_SURFACE
                )

            action = "approve (spec-approved)"
        else:

            def fn():
                return artifacts.request_changes(self.program, self.change.name, reason)

            action = "request-changes"
        # The silent-loss net: an exception in fn (e.g. read_openspec on a
        # .openspec.yaml being rewritten by a concurrent merge — the incident
        # shape) is caught, journaled, and shown LOUDLY instead of vanishing.
        ok, _ = run_decision_action(self.app, action=action, target=self.change.name, fn=fn)
        if ok:
            self.app.pop_screen()  # ArtifactBrowserScreen.on_screen_resume refreshes


class SessionActionsScreen(Screen):
    """ "What did I just do" — the session's decision actions (console-undo 1.3).

    Roman could not answer this from inside the console: reconstructing an
    accidental defer meant grepping console logs and the bus from outside. The
    journal already held every answer; nothing read it back.
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def compose(self) -> ComposeResult:
        yield _header()
        yield _mode_banner(
            "Session actions — what you have done in this session",
            "↑↓ scroll · r refresh · esc back · q back",
        )
        table = DataTable(id="session-actions", zebra_stripes=True, cursor_type="row")
        yield table
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#session-actions", DataTable).add_columns(
            "time", "action", "target", "outcome"
        )
        self._load()

    def action_refresh(self) -> None:
        # This screen reads the session log rather than program data, so there
        # is nothing cached for it to serve stale. It invalidates anyway: `r`
        # means "read the world again" on every screen, and the invariant is
        # worth more than the microsecond — a later edit that makes this view
        # read program state would otherwise inherit a silent staleness bug.
        invalidate_read_caches()
        self._load()

    def action_back(self) -> None:
        self.app.pop_screen()

    def _load(self) -> None:
        from otaman_cli.console.journal import describe_action_row, read_session_actions

        table = self.query_one("#session-actions", DataTable)
        table.clear()
        log = getattr(self.app, "session_log", None)
        rows = read_session_actions(getattr(log, "path", None))
        if not rows:
            # D4's no-empty-rows rule applies to a table too: say why it is
            # empty rather than showing a blank grid.
            table.add_row("—", "(no decision actions recorded yet)", "", "")
            return
        for record in rows:
            table.add_row(*describe_action_row(record))


class SessionFreshnessScreen(Screen):
    """Is what is RUNNING still the thing the config describes? (1.3)

    Renders plugin's verdicts from plugin's computation — `assess()` — because
    the defect this change exists for is a running session silently outliving
    its inputs, and two checkers that disagreed about "stale" would reproduce
    that one level up. cli owns the rendering; plugin owns the checks.
    """

    BINDINGS = [
        Binding("escape", "back", "Back", priority=True),
        Binding("r", "refresh", "Refresh", priority=True),
        Binding("q", "back", "Back", priority=True),
    ]

    def __init__(self, program: Program) -> None:
        super().__init__()
        self.program = program

    def compose(self) -> ComposeResult:
        yield _header()
        yield _mode_banner(
            f"Runtime freshness — {self.program.name}",
            "↑↓ scroll · r refresh · esc back · q back",
        )
        yield Static("", id="freshness-summary", markup=False)
        table = DataTable(id="freshness-rows", zebra_stripes=True, cursor_type="row")
        yield table
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#freshness-rows", DataTable).add_columns(
            "verdict", "check", "subject", "what it means"
        )
        self._load()

    def action_back(self) -> None:
        self.app.pop_screen()

    def action_refresh(self) -> None:
        # Freshness is a read of live processes and file mtimes, not of the
        # cached program model — but `r` means "read the world again" on every
        # screen, and the invariant is worth more than the microsecond.
        invalidate_read_caches()
        self._load()

    def _load(self) -> None:
        from otaman_cli.console.freshness import (
            VERDICT_FRESH,
            VERDICT_NOT_CHECKED,
            VERDICT_SKEWED,
            VERDICT_STALE,
            assess_rows,
            summarize,
        )

        rows = assess_rows(self.program.root)
        self.query_one("#freshness-summary", Static).update(f"  {summarize(rows)}")

        from rich.text import Text

        #: One style per verdict, from the palette's own vocabulary. `stale` is
        #: the only one that means "act now", so it is the only red.
        style_for = {
            VERDICT_STALE: "bold red",
            VERDICT_SKEWED: "yellow",
            VERDICT_NOT_CHECKED: "yellow",
            VERDICT_FRESH: "green",
        }

        table = self.query_one("#freshness-rows", DataTable)
        table.clear()
        for row in rows:
            verdict = Text(row.verdict, style=style_for.get(row.verdict, ""))
            # The remedy rides in the same cell as the reason: a verdict the
            # reader cannot act on is a verdict that gets ignored.
            meaning = row.reason + (f"  →  {row.remedy}" if row.remedy else "")
            table.add_row(verdict, row.check, row.subject, meaning)


class OtamanConsole(App):
    """`otaman -i` — the human console shell."""

    TITLE = "Otaman Console"

    #: App-level so both work from ANY screen (console-undo 1.2/1.3). A per-screen
    #: binding would mean "what did I just do" is answerable only where you
    #: happen to be standing, which is the gap this closes.
    BINDINGS = [
        # ADVERTISED (rule 5 / 1.4): these were show=False when they shipped an
        # hour ago, which made each of them an operation whose ONLY path was an
        # unadvertised key — exactly the discoverability defect this change's
        # audit looks for. Undo that nobody knows about protects nobody.
        Binding("u", "undo", "Undo last", priority=True),
        Binding("ctrl+a", "session_actions", "Session actions", priority=True),
        # ADVERTISED, per this console's own show=False audit (sdca 1.4): a
        # staleness view nobody can find does not prevent a stale session.
        Binding("ctrl+f", "session_freshness", "Runtime freshness", priority=True),
    ]

    # The identity badge sits on an overlay layer docked top-right, so it rides
    # over the header's right corner on every screen (deploy 2.1 / Roman).
    CSS = """
    Screen { layers: base overlay; }
    #identity-badge {
        layer: overlay;
        dock: top;
        height: 1;
        content-align-horizontal: right;
        padding: 0 2 0 0;
    }
    #identity-badge.verified { color: $success; }
    #identity-badge.unverified { color: $warning; }
    /* console-ia-consolidation 1.2 — a visible band boundary. `#mode-banner` is
       the plain-words header every screen yields (D9), and it had NO css rule at
       all, so header text and screen content ran together as one wall. */
    #mode-banner {
        border-bottom: solid $accent;
        padding: 0 1;
        margin-bottom: 1;
    }
    """

    def __init__(
        self,
        programs: list[Program],
        *,
        search_root=None,
        log_dir=None,
        initial_program: Program | None = None,
    ) -> None:
        super().__init__()
        self._programs = programs
        self._search_root = search_root
        self._log_dir = log_dir
        # console-ia-consolidation 1.1 — open straight into this program.
        self._initial_program = initial_program
        # Per-session observability log (silent-approval-loss fix). Opened in
        # on_mount so a filesystem hiccup degrades a live app, not construction.
        self.session_log = None
        # console-undo 1.2 — the last SUCCEEDED decision action, set by
        # run_decision_action. `u` reverses it when the table says it can.
        self.last_action = None
        # crs D1 — ONE store per program, owned by the app, surviving every
        # screen exit. It was per-screen: `InboxScreen.__init__` built its own
        # `Store()` on every mount, so leaving Messages threw the store away and
        # coming back cold-scanned the bus again. Roman measured it on v0.5.17
        # at 978 pending messages: 7s on first entry and 6s on RETURN — the
        # return is the number that proves nothing survived.
        #
        # Keyed by program root, not one store for the app: two programs' bus
        # entities share a kind and an id space, and a single store would show
        # one program's rows inside the other.
        #
        # `TreeScreen.on_mount` has been reaching for `self.app.store` since
        # crs 2.1 to bind its lens projections to bus deltas. Nothing ever
        # defined it, so that `getattr` returned None on every mount and the
        # binding silently never happened. Same root cause, quieter symptom.
        self._stores: dict[str, object] = {}
        self._loaders: dict[str, object] = {}

    def store_for(self, program: Program):
        """The one store for *program* — created once, reused by every screen."""
        from otaman_cli.console.store import Store

        key = str(program.root)
        if key not in self._stores:
            self._stores[key] = Store()
        return self._stores[key]

    def loader_for(self, program: Program, *, event_source=None):
        """The one loader feeding *program*'s store. Started by its first screen."""
        from otaman_cli.console.loader import Loader

        key = str(program.root)
        if key not in self._loaders:
            self._loaders[key] = Loader(program, self.store_for(program), source=event_source)
        return self._loaders[key]

    @property
    def store(self):
        """The current screen's program store, for screens that only need to bind.

        None when no screen with a program is mounted — the honest answer, and
        what `TreeScreen.on_mount` already handles.
        """
        program = getattr(getattr(self, "screen", None), "program", None)
        return None if program is None else self.store_for(program)

    def on_unmount(self) -> None:
        """Stop every loader this app owns.

        Ownership moved here with the store: a loader now outlives the screen
        that started it, so the screen can no longer be the thing that stops it.
        Nothing else would — a program switch used to leave the previous
        program's watcher polling for the rest of the session.
        """
        for loader in self._loaders.values():
            try:
                loader.stop()
            except Exception:  # noqa: BLE001 - shutdown must not raise over a watcher
                continue

    def action_undo(self) -> None:
        """`u` — reverse the last decision action, when the table allows it (1.2)."""
        from otaman_cli.console.undo import (
            classify,
            confirmation_message,
            refusal_message,
            write_inverse_entry,
        )

        item = getattr(self, "last_action", None)
        if item is None:
            self.notify("Nothing to undo in this session.", timeout=5)
            return

        reversible, _why = classify(item.action)
        if not reversible:
            # Named, never a bare "cannot undo": the operator needs to know
            # WHICH consequence already left the console.
            self.notify(refusal_message(item), severity="warning", timeout=10)
            if self.session_log is not None:
                self.session_log.event("undo-refused", action=item.action, target=item.target)
            return

        program = getattr(getattr(self, "screen", None), "program", None)
        if program is None:
            self.notify("Undo needs a program context.", severity="warning", timeout=6)
            return
        try:
            from otaman_cli.console.identity import resolve_identity

            stem = write_inverse_entry(program, item, resolve_identity(program.root))
        except Exception as exc:  # noqa: BLE001 - a failed undo must be LOUD
            self.notify(f"Undo failed — {type(exc).__name__}: {exc}", severity="error", timeout=10)
            if self.session_log is not None:
                self.session_log.event(
                    "undo-failed", action=item.action, target=item.target, error=repr(exc)
                )
            return

        if self.session_log is not None:
            self.session_log.event(
                "undo", action=item.action, target=item.target, inverse_stem=stem
            )
        # One undo per action: pressing `u` twice must not write two inverses.
        self.last_action = None
        self.notify(confirmation_message(item), timeout=8)

    def action_session_actions(self) -> None:
        """`ctrl+a` — what did I just do (console-undo 1.3)."""
        self.push_screen(SessionActionsScreen())

    def action_session_freshness(self) -> None:
        """`ctrl+f` — is what is running still what the config describes (srf 1.3)."""
        program = getattr(getattr(self, "screen", None), "program", None)
        if program is None:
            self.notify("Runtime freshness needs a program context.", timeout=5)
            return
        self.push_screen(SessionFreshnessScreen(program))

    def _open_session_log(self) -> None:
        # Full-session trace to ~/.otaman/console-logs/<ts>.log: no tmux on
        # Roman's seat means no scrollback, so the file IS the record. Identity
        # is best-effort (first program's roster context, else the picker root).
        from otaman_cli.console.identity import resolve_identity
        from otaman_cli.console.journal import ConsoleLog

        root = self._programs[0].root if self._programs else _NO_PROGRAM_ROOT
        try:
            ident = resolve_identity(root).audit_label
        except Exception:  # noqa: BLE001 - identity is a label, never block logging
            ident = ""
        self.session_log = ConsoleLog.open(
            log_dir=self._log_dir,
            identity=ident,
            programs=[p.name for p in self._programs],
        )

    def on_mount(self) -> None:
        self._open_session_log()
        # Restore the operator's saved theme (5.1 finding #2.3: the command
        # palette's theme choice didn't persist across sessions).
        from otaman_cli.console.prefs import load_prefs

        saved = load_prefs().get("theme")
        if saved:
            try:
                self.theme = saved
            except Exception:  # noqa: BLE001 - unknown/removed theme → default
                pass
        # The picker is always the BASE screen even when we skip past it: it is
        # Home's back-target, and popping the only screen in the stack raises.
        # Pushing Home on top means the operator never interacts with the
        # picker, while `escape` still lands somewhere sensible (1.1).
        self.push_screen(ProgramPickerScreen(self._programs))
        if self._initial_program is not None:
            self.push_screen(HomeScreen(self._initial_program))

    def push_screen(self, screen, *args, **kwargs):
        # Journal every screen transition into the session log (spec-agent
        # addendum 3: the full-session trace). Cosmetic-only — never block nav.
        log = getattr(self, "session_log", None)
        if log is not None:
            name = screen if isinstance(screen, str) else type(screen).__name__
            log.event("screen", to=name)
        return super().push_screen(screen, *args, **kwargs)

    def on_key(self, event) -> None:
        # Keypress echo (Roman: "react on key pressing visually to confirm keys
        # were caught"). The lightest native affordance — flash the caught key in
        # the header sub-title. on_key sees UNBOUND keys; bound keys are echoed by
        # run_action below (their priority binding consumes the event first).
        self.sub_title = f"⌨ {event.key}"

    async def run_action(self, action, *args, **kwargs):
        # Echo BOUND keys: every binding dispatches through run_action, so flash
        # the action that fired (confirms the key was caught, even when a priority
        # binding consumed it before on_key).
        try:
            if isinstance(action, str):
                self.sub_title = f"⌨ {action.split('(')[0].removeprefix('app.')}"
        except Exception:  # noqa: BLE001 - echo is cosmetic, never break dispatch
            pass
        # Every KEY that quits comes through here, the framework's own Ctrl+Q
        # included, so this one place turns all of them into the question.
        # `action_quit()` called from code still exits at once.
        name = action if isinstance(action, str) else action[1]
        if name.split("(")[0].removeprefix("app.") == "quit":
            self.action_ask_quit()
            return True
        return await super().run_action(action, *args, **kwargs)

    def action_ask_quit(self) -> None:
        """Ask before leaving. A second request while the question is open is a no-op."""
        if any(isinstance(screen, LeaveConsoleModal) for screen in self.screen_stack):
            return
        log = getattr(self, "session_log", None)

        def answered(leave: bool | None) -> None:
            if log is not None:
                log.event("quit-confirmed" if leave else "quit-declined")
            if leave:
                self.exit()

        if log is not None:
            log.event("quit-asked")
        self.push_screen(LeaveConsoleModal(), answered)

    def get_system_commands(self, screen: Screen):
        # The palette calls `action_quit` directly, past `run_action`.
        for command in super().get_system_commands(screen):
            if command.callback == self.action_quit:
                command = command._replace(callback=self.action_ask_quit)
            yield command

    def watch_theme(self, theme: str) -> None:
        # Persist whenever the theme changes (e.g. via the ctrl+p palette).
        from otaman_cli.console.prefs import load_prefs, save_prefs

        prefs = load_prefs()
        if prefs.get("theme") != theme:
            prefs["theme"] = theme
            save_prefs(prefs)

    def rescan_programs(self) -> None:
        if self._search_root is not None:
            # Same exclusions as the launch path, surfaced where the operator is
            # now — a rescan that silently drops a shadowing leftover teaches them
            # the picker is broken rather than that a file needs deleting.
            warnings: list[str] = []
            self._programs = discover_programs(self._search_root, warnings=warnings)
            for warning in warnings:
                self.notify(warning, severity="warning", timeout=12)
        # Rebuild the picker with the fresh list.
        self.pop_screen()
        self.push_screen(ProgramPickerScreen(self._programs))


__all__ = [
    "AddProjectScreen",
    "AgentTasksScreen",
    "AgentsScreen",
    "HomeScreen",
    "InboxMessageScreen",
    "InboxScreen",
    "LeaveConsoleModal",
    "OtamanConsole",
    "ProgramPickerScreen",
    "ProposalScreen",
    "ReasonModal",
    "RegistryDetailScreen",
    "SetupResultScreen",
    "SetupScreen",
    "TreeScreen",
]
