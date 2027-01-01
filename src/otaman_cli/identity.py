"""Per-tab agent identity resolution (carved from legacy cli/maestro.py).  # legacy: filename

Resolution priority chain (agent-identity-per-directory spec D1, amended 2026-05-28;
R3 cross-check added 2026-07-08):

1. ``OTAMAN_AGENT`` environment variable  (highest — automated session spawn)
   — cross-checked against the CWD-resolved repo owner (see below); on
   disagreement the CWD-resolved owner wins, loudly.
2. ``.otaman`` ``agent:`` field found by walking up from CWD  (per-repo)
3. CWD → platform.yaml (+ ``owner-paths``) → owner, via the same resolver
   ``otaman whoami --for-path`` uses
4. ``None`` / ERROR — no identity; caller must prompt user

``.agents/current-agent`` is RETIRED and no step reads it — team-mode D3/B1
cutover, "NO dual-read window" (Roman ruling 2026-09-11). ``otaman doctor``
fails if one reappears.

The CWD ancestry walk (step 2) starts at the current working directory and
walks up parent directories.  A ``.otaman`` file WITHOUT an ``agent:`` field
does NOT stop the walk — the walker continues up until an ``agent:`` value is
found or the filesystem root is reached.

Step 4 emits a DEPRECATED warning to stderr when it is the source, and is
skipped (falls through to step 5) if its value isn't a declared agent. Step 5
returns ``None``; callers that can't continue without an identity should exit
with an instructive message.

``~/.otaman-session`` is no longer read.  It was user-global state (not
session-local) and caused concurrent-session identity collisions (2026-05-28
watchtower incident).  Per-repo ``.otaman agent:`` fields written by
``otaman init`` replace it entirely.

R3 (security/correctness fix, 2026-07-08): step 1 used to be trusted
unconditionally, with no cross-check against the repo the caller is actually
sitting in. A stale/leaked ``OTAMAN_AGENT`` (e.g. a poisoned tmux
server-global environment — the 2026-07-08 greenbin incident, 7 of 8 agent
sessions misidentifying as one agent) then misattributed everything the
session did. The CWD-resolved owner is now computed first and used to
validate ``OTAMAN_AGENT``; on disagreement the CWD-resolved owner is
authoritative (``platform.yaml`` is the source of truth an env var can't
silently override) and a warning is printed so the underlying poisoning gets
noticed and fixed at its source. Step 3 (CWD→platform.yaml→owner) also now
delegates to ``owner_paths.resolve_owner_for_path()`` instead of a simpler,
independently-maintained duplicate — picks up ``owner-paths`` glob overrides
for free. Step 4 now validates its value against platform.yaml's declared
agents (``agents:`` list ∪ ``repos[].owner``) instead of trusting it blindly.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from otaman_core._resolve import (
    find_maestro_root,
    resolve_worktree_main,
)


def _resolve_core_program_root():
    """core's `is_program_root`, or a local stand-in on a laggard core.

    Same skew and the same shape as `frontmatter_gate` and `bus_stem_gate`, and
    for the same stated reason: "refusing on a laggard core would take out a
    primary verb. It falls back, in ONE place, and the fallback is held to core's
    behaviour by test."

    #410 imported core's symbol at module scope, unguarded. `is_program_root`
    landed in core #187 and is on core main; it is NOT in installed otaman-core
    0.5.27. Reproduced by core-agent and independently here, cli's src on the
    path against the installed core:

        ImportError: cannot import name 'is_program_root'
                     from 'otaman_core._resolve'

    43 files import this module and the import is at module scope, so that is not
    one broken verb — it is `otaman` failing to start. Nothing shipped is broken
    (the installed cli predates #410 and carries its own predicate), but it made
    the next cut order-dependent: cli main + core 0.5.27 breaks, cli main + core
    main is fine.

    A fallback is better than a cut-ordering rule, because the rule has to be
    remembered by whoever composes every future release and this does not.
    """
    try:
        from otaman_core._resolve import is_program_root

        return is_program_root
    except ImportError:
        return _fallback_is_program_root


def _fallback_is_program_root(directory: Path) -> bool:
    """Byte-compatible stand-in for core's `is_program_root` (core #187).

    MIRRORS CORE, including the half cli's own deleted predicate got wrong:
    `.agents/BUS/`, not a bare `.agents/`. A stray runtime directory is not a
    bus — otaman-deploy carries a gitignored `.agents/audit/` and otaman-core an
    `.agents/status/`, and a predicate testing only `.agents/` answers True for
    both, which is the case it exists to reject.

    Held to core's behaviour by `test_program_root_gate.py`, which runs this and
    core's implementation over the same shapes rather than trusting the comment.
    """
    import yaml

    platform = directory / "platform.yaml"
    if not platform.is_file() or not (directory / ".agents" / "bus").is_dir():
        return False
    try:
        data = yaml.safe_load(platform.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - an unparseable config is not a program root
        return False
    return bool(isinstance(data, dict) and data.get("project"))


#: Resolved ONCE at import: core's where available, the stand-in otherwise.
core_is_program_root = _resolve_core_program_root()


def find_project_root(start: Path | None = None) -> Path | None:
    """Find the otaman root directory.

    Resolution chain:
    1. .otaman marker file (or legacy: .maestro) — contains relative path to otaman folder
    2. MAESTRO_ROOT environment variable
    3. Walk-up fallback (legacy: platform.yaml or .agents/ in parent)

    Thin wrapper over otaman_core._resolve.find_maestro_root for clarity at
    call sites that don't otherwise import from otaman_core directly.
    A program chosen for this invocation (``--program``, cwd or the picker; see
    `program_scope`) answers first, for the current directory only.
    """
    if _selected_root is not None and (start is None or Path(start).resolve() == Path.cwd()):
        return _selected_root
    return find_maestro_root(start)


#: Set by `program_scope` for the length of one command.
_selected_root: Path | None = None


def select_root(root: Path | None) -> None:
    """Choose the program `find_project_root` answers with; None clears the choice."""
    global _selected_root
    if root is not None and os.environ.get("OTAMAN_TEST_MODE"):
        # core's sentinel guards its own resolution; a root chosen here must pass it too.
        import tempfile

        from otaman_core._resolve import RootResolutionError

        if Path(tempfile.gettempdir()).resolve() not in root.resolve().parents:
            raise RootResolutionError(f"OTAMAN_TEST_MODE: refusing program root {root}")
    _selected_root = root


def _is_program_root(directory: Path) -> bool:
    """True when *directory* is a PROGRAM meta. Delegates to core — ONE definition.

    This used to be a second implementation of the same rule and the two had
    diverged: cli required `.agents/` while core requires `.agents/bus/`. Measured
    on this fleet, they disagreed on a real directory —

        directory       cli     core
        otaman-meta     True    True
        otaman-deploy   True    FALSE    <- ships its own platform.yaml, no bus

    core's docstring names exactly this case: otaman-deploy has a gitignored
    `.agents/audit/` and otaman-core an `.agents/status/` — runtime strays, not
    buses. A predicate testing only `.agents/` answers True for a REPO that merely
    ships a platform.yaml, which is the case it exists to reject.

    The looser rule was not cosmetic. `_single_child_program_root` returns a
    result only when EXACTLY ONE child matches, so counting otaman-deploy made it
    return None on this very fleet:

        cli  predicate -> ['otaman-deploy', 'otaman-meta']  -> None (len != 1)
        core predicate -> ['otaman-meta']                   -> otaman-meta

    That is `find_program_root`'s child fallback — the path `otaman doctor` and
    `otaman sync-repos` take when launched from the program dir — silently failing
    to find the meta that is sitting right there.

    core wired `is_program_root` into the resolution chain in response to cli's
    report (20261227T101752), which makes the kernel the right home for it: a
    second writer of a shared rule is how surfaces diverge, and this is that
    divergence caught in its own repo.
    """
    return core_is_program_root(directory)


def _single_child_program_root(base: Path) -> Path | None:
    """The one immediate child of *base* that is a PROGRAM root, or None.

    Returns the child only when there is EXACTLY one — zero or several is
    ambiguous, so we don't guess. Pure filesystem read (no env), kept separate
    for testability.
    """
    try:
        children = sorted(base.iterdir())
    except OSError:
        return None
    metas = [
        c.resolve()
        for c in children
        if c.is_dir() and not c.name.startswith(".") and _is_program_root(c)
    ]
    return metas[0] if len(metas) == 1 else None


def find_program_root(start: Path | None = None) -> Path | None:
    """``find_project_root`` with a CE-layout child fallback for the program dir.

    Materialization/diagnostic tools (`otaman sync-repos`, `otaman doctor`) are
    naturally launched from the PROGRAM dir
    ``orgs/<org>/programs/<program>/`` — which carries no marker of its own but
    CONTAINS the program meta (and marker-bearing repos). From there the
    standard walk-up either finds nothing OR climbs past the program to a
    stale ORG-LEVEL ``platform.yaml`` (no ``project``) — both surfaced as a
    resolution error (repo-materialization gate note 1). In either case, look
    for the single child of the launch dir that IS a program root and use it;
    otherwise behave exactly as ``find_project_root``.
    """
    if start is None and _selected_root is not None:
        return _selected_root
    base = start or Path.cwd()
    root = find_project_root(start)
    if root is not None and _is_program_root(root):
        return root
    # root is None, or it resolved to a non-program (org-level/stale) dir.
    child = _single_child_program_root(base)
    if child is not None:
        return child
    return root  # preserve standard behavior (None, or the projectless dir)


def _read_otaman_agent_field(cwd: Path) -> str | None:
    """Walk up from *cwd* looking for agent identity in ``.otaman`` (file or dir shape).

    File shape: parse ``agent:`` field as before.
    Directory shape (otaman-meta legacy): read ``<dir>/.otaman/agent`` (single-line text).
    Missing ``agent:`` / missing ``agent`` file at an ancestor does NOT stop the walk.

    Returns the agent name if found, otherwise ``None``.
    """
    for directory in [cwd, *cwd.parents]:
        marker = directory / ".otaman"
        if marker.is_file():
            try:
                text = marker.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("agent:"):
                    value = stripped[len("agent:") :].strip()
                    if value:
                        return value
            # No agent: field in this .otaman file — keep walking up
        elif marker.is_dir():
            agent_file = marker / "agent"
            if agent_file.is_file():
                try:
                    text = agent_file.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                # Take the first non-empty line (D6: extras silently ignored)
                for line in text.splitlines():
                    name = line.strip()
                    if name:
                        return name
            # No agent file in this .otaman dir — keep walking up
    return None


def _resolve_cwd_owner(root: Path, cwd: Path) -> str | None:
    """CWD → platform.yaml (+ ``owner-paths``) → owner.

    Delegates to ``owner_paths.resolve_owner_for_path()`` — the same
    resolver ``otaman whoami --for-path`` uses — instead of re-implementing
    a simpler, glob-unaware duplicate (R3). Falls back to the git worktree's
    main checkout (2026-04-29 fix) when the direct CWD lookup misses;
    ``resolve_owner_for_path()`` has no worktree-awareness of its own.
    """
    from otaman_cli.owner_paths import resolve_owner_for_path

    result = resolve_owner_for_path(cwd, project_root=root)
    if result is not None:
        return result.agent

    try:
        worktree_main = resolve_worktree_main(cwd)
    except Exception:
        worktree_main = None
    if worktree_main is not None:
        result = resolve_owner_for_path(worktree_main, project_root=root)
        if result is not None:
            return result.agent

    return None


def resolve_agent_identity(
    root: Path | None,
    cwd: Path | None = None,
    explicit: str | None = None,
) -> str | None:
    """Resolve which agent identity to act as.

    Priority chain (D1, amended 2026-05-28 — no ~/.otaman-session; R3
    cross-check added 2026-07-08):
    1. explicit arg (CLI --agent / direct call)
    2. OTAMAN_AGENT environment variable — cross-checked against the
       CWD-resolved repo owner; disagreement means the CWD-resolved owner
       wins (see module docstring)
    3. .otaman ``agent:`` field found by CWD ancestry walk
    4. CWD → platform.yaml (+ owner-paths) → owner
    5. None (caller decides whether to error)

    `.agents/current-agent` is RETIRED — no step reads it (team-mode D3/B1
    cutover, Roman ruling 2026-09-11). `otaman doctor` errors if one reappears.
    """
    # 1. Explicit argument always wins
    if explicit:
        return explicit

    if cwd is None:
        cwd = Path.cwd()
    cwd = cwd.resolve()

    # Resolved once, up front, so step 2 can cross-check against it and
    # step 4 can reuse it without a second lookup. With no project root (a
    # bare call outside any program) there is no ownership map to resolve or
    # cross-check against — env/walk still apply (identity-divergence D1: the
    # resolver is the single entry point, so it must handle root=None).
    cwd_owner = _resolve_cwd_owner(root, cwd) if root is not None else None
    # core's resolver returns the platform.yaml value as written; cli's own
    # lookup normalized it. A padded `owner: "  backend-agent  "` would
    # otherwise become an agent name with spaces in it — and then a bus stem
    # with spaces in it. Stripped here AND reported upstream, since every other
    # consumer of the shared kernel inherits the same behaviour.
    if cwd_owner:
        cwd_owner = cwd_owner.strip() or None

    # 2. The RULED kernel: cwd-ownership, then OTAMAN_AGENT
    #    (shared-logic-single-home 1.5). core owns the precedence between these
    #    two signals — team-mode B1 made cwd-ownership authoritative precisely so
    #    a stale or leaked env var cannot claim someone else's repo — and every
    #    consumer (cli, bridge, plugin, runner) now resolves them identically.
    #
    #    This was blocked until core #73: `resolve_owner_for_cwd` had no worktree
    #    awareness, so a worktree session resolved to None and fell through to
    #    OTAMAN_AGENT — the exact stale-env case B1 exists to prevent. cli's
    #    local `resolve_worktree_main` compensation is now core's, and the four
    #    worktree tests that failed on the first attempt pass against the kernel.
    env_agent = os.environ.get("OTAMAN_AGENT", "").strip()

    # The disagreement warning stays at cli's layer: it is operator UX, not part
    # of the resolution, and it is how a poisoned tmux server-global env gets
    # noticed at all rather than silently losing to the owner.
    if env_agent and cwd_owner and cwd_owner != env_agent:
        print(
            f"[otaman] WARNING: OTAMAN_AGENT={env_agent!r} disagrees with the "
            f"repo owner resolved from cwd ({cwd_owner!r}) — using {cwd_owner!r}. "
            f"This usually means a stale/leaked OTAMAN_AGENT (e.g. a poisoned "
            f"tmux server-global environment); fix the source rather than this "
            f"warning.",
            file=sys.stderr,
        )
    if cwd_owner:
        return cwd_owner

    # 3. OTAMAN_AGENT, applied ONLY where cwd resolves to no owner.
    #    core-agent suggested (20260922T220310) that no-silent-success clause 1
    #    might land here — surfacing the unresolvable case rather than falling
    #    through quietly. It does NOT: this path is the documented, intentional
    #    answer when there is no repo to own the cwd, and the common case is
    #    running from the otaman meta dir itself (pinned by
    #    test_env_var_trusted_when_cwd_outside_any_repo). Clause 1 is about a
    #    verb reporting success while doing no work; a correct resolution by the
    #    documented precedence is not that. Annotating it on every invocation
    #    would train operators to ignore stderr, which costs more than it buys.
    if env_agent:
        return env_agent

    # 4. .otaman agent: field — CWD ancestry walk. DEMOTED below cwd-ownership
    #    by 1.5: B1 retires marker reads, and a stale marker is a known bug class
    #    in this fleet. Retained rather than deleted because this repo's own
    #    runbook still tells agents to write the sibling signal for hooks —
    #    removing both outright is spec-agent's sequencing call, not a refactor.
    dotoman_agent = _read_otaman_agent_field(cwd)
    if dotoman_agent:
        return dotoman_agent

    # 5. (RETIRED) .agents/current-agent is gone, resolver included.
    #    team-mode D3/B1 as AMENDED (Roman ruling 2026-09-11, 20260911T113813):
    #    "CUTOVER — NO dual-read window". A resolver step that consumes the marker
    #    when steps 1-4 come up empty IS a dual-read window, and the resolver is the
    #    component that turns one stale shared file into a wrong identity — which is
    #    the last-writer-wins class B1 removed. The deprecation warning that used to
    #    live here annotated the bug; it did not remove it.
    #
    #    Measured when this was deleted (cli #281): the live marker read
    #    `fswatch-agent`, written 2026-10-01, and plugin's post-commit hook had
    #    attributed every repo's commits in the fleet to them for two days
    #    (20261003T121802). fswatch-agent had committed nothing.
    #
    #    `otaman doctor` now ERRORs when the file reappears — the other half of the
    #    same cutover clause, which had never shipped. Ruling: spec-agent
    #    20261003T130553.

    # 6. Nothing found
    return None


def _has_nearby_git_repos(cwd: Path) -> bool:
    """Whether *cwd* or a sibling directory is a git repo — the signal that
    ``otaman scan`` (adopt existing repos) fits better than ``otaman init``."""
    if (cwd / ".git").is_dir():
        return True
    parent = cwd.parent
    if parent == cwd:
        return False
    try:
        for child in parent.iterdir():
            if child != cwd and child.is_dir() and (child / ".git").is_dir():
                return True
    except OSError:
        pass
    return False


def not_in_project_message(cwd: Path | None = None) -> str:
    """cli-not-in-project-guidance 1.1 — the single actionable message shown when
    a command can't find an otaman project.

    States WHAT was searched (no platform.yaml in cwd or any ancestor) and the
    recommended next step BY FOLDER SHAPE: ``otaman scan`` when git repos are
    present nearby (adopt them), else ``otaman init`` (fresh wizard). One helper,
    one helper, one message — the bare error string survives nowhere else
    (grep-guarded), so every surface gives the human the same next step
    instead of a dead-end error.

    With programs on the machine it names them instead: neither `scan` nor
    `init` is the next step for someone who only has to pick one.
    """
    from otaman_cli.program_scope import known_programs

    cwd = cwd or Path.cwd()
    programs = known_programs()
    if programs:
        names = ", ".join(p.name for p in programs)
        return "\n".join(
            [
                f"Not in an otaman program — {cwd} is not inside one.",
                f"  Programs on this machine: {names}",
                "  Run this command from inside a program's directory.",
            ]
        )
    lines = [f"Not in an otaman project — no platform.yaml in {cwd} or any parent directory."]
    if _has_nearby_git_repos(cwd):
        lines.append(
            "  Existing git repo(s) detected here — run `otaman scan .` to adopt "
            "them and draft a config."
        )
    else:
        lines.append("  Start a new project with `otaman init` (interactive setup wizard).")
    lines.append("  Then re-run this command from inside the project.")
    return "\n".join(lines)
