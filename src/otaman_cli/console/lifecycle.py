"""Console adapter over the shared lifecycle derivation (IHC 1.3 / SLE 2.1 D3).

The derivation now lives in :mod:`otaman_cli.lifecycle` — one derivation, two
renderers (this console view + ``otaman spec status`` / doctor). This module only
resolves the program's specs-changes dir + bus dir and delegates; the console
``LifecycleScreen`` renders the returned rows.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from otaman_cli import outcome_link_gate
from otaman_cli.console.bus import Program
from otaman_cli.lifecycle import (
    APPROVED_UNAUTHORED,
    COMPLETE_UNARCHIVED,
    IN_FLIGHT,
    LifecycleRow,
    derive_lifecycle,
)


def _specs_changes_dir(program: Program) -> Path | None:
    """The specs repo's ``openspec/changes`` dir (from platform.yaml specs.path)."""
    from otaman_cli.yaml_fast import load_file

    # Memoized: this was called 107 times per tree render, each time re-parsing
    # the same 376-line platform.yaml with the slow parser (9.4 s of a single
    # 8 s render — the dominant cost of the whole artifacts view).
    cfg = load_file(program.root / "platform.yaml", {}) or {}
    specs = cfg.get("specs") if isinstance(cfg, dict) else None
    path = specs.get("path") if isinstance(specs, dict) else None
    if not path:
        return None
    changes = (program.root / path / "openspec" / "changes").resolve()
    return changes if changes.is_dir() else None


def list_lifecycle_states(program: Program, *, now: datetime | None = None) -> list[LifecycleRow]:
    """Catchable lifecycle states for *program*, derived from bus + specs repo."""
    active_dir, _ = program.bus_paths()
    return derive_lifecycle(
        policy=_load_policy(program, "dispatch"),
        changes_dir=_specs_changes_dir(program),
        bus_active_dir=active_dir if active_dir.is_dir() else None,
        now=now,
    )


# ---------------------------------------------------------------------------
# console lifecycle actions (console-lifecycle-actions 1.2): one-key ratify +
# archive, committed writes (D2 — the spec-approved pattern). Human's keypress
# is the confirmation (SSH session, no adapter prompt); reason from the modal.


def _specs_root(program: Program) -> Path | None:
    changes = _specs_changes_dir(program)
    return changes.parent.parent if changes else None  # <specs>/openspec/changes → <specs>


def _load_policy(program: Program, action: str | None = None):
    import yaml
    from otaman_core.spec_lifecycle import resolve_spec_policy

    try:
        cfg = yaml.safe_load((program.root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        cfg = {}
    policy = resolve_spec_policy(None, cfg.get("spec_policy") if isinstance(cfg, dict) else None)
    if action:
        from dataclasses import replace

        from otaman_cli.commands.spec import resolve_action_enforcement

        return replace(policy, enforcement=resolve_action_enforcement(program.root, action))
    return policy


def _write_openspec(path: Path, data: dict) -> None:
    import os
    import tempfile

    import yaml

    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _git(repo: Path, *args: str):
    import subprocess

    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30
    )


def _commit_push(
    repo: Path, message: str, *, body: str = "", paths: list[str]
) -> tuple[bool, bool, str]:
    """Commit the console write + best-effort push. Returns (committed, pushed, detail).

    *body* is the human's reason, kept in the commit under the subject line.

    The console is the HUMAN's seat (SSH-identified, keypress = confirmation), so
    the commit runs with the branch-policy hook's own human override
    (OTAMAN_ALLOW_MAIN=1) — the identity-correct answer to "the actor is Roman, not
    the fleet agent" (gate-3.1 defect: the agent-identity commit was refused on
    main). Any git failure leaves the write flagged loudly (last-resort D2 path)."""
    import os
    import subprocess

    env = {**os.environ, "OTAMAN_ALLOW_MAIN": "1"}  # human seat: sanctioned override

    def _run(*args):
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30, env=env
        )

    try:
        # -A: an archived change is also a deletion at its old path.
        _run("add", "-A", "--", *paths)
        commit = _run("commit", "-m", message, *(["-m", body] if body else []))
        if commit.returncode != 0:
            reason = (commit.stderr or commit.stdout or "").strip().splitlines()
            return False, False, reason[0] if reason else "git commit failed"
        push = _run("push")
        return True, push.returncode == 0, "" if push.returncode == 0 else "push failed"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, False, str(exc)


#: Durability of a human attestation's record, as a machine-readable token
#: rather than prose. human-attestation-integrity 2.3 / design D4.
DURABLE = "durable"
LOCAL_ONLY = "local-only"
UNCOMMITTED = "uncommitted"

#: Leading marker on the reported line of a NON-DURABLE attestation. A caller
#: that renders results — or any party that might branch over one — tests this
#: constant rather than matching prose, so the two cannot drift. Deliberately a
#: shared constant and not a parsed sentence: core made the same call for
#: `COMPLETED_ALL`, for the same reason.
NOT_DURABLE_MARKER = "NOT YET DURABLE"


def _reject_unknown_surface(surface: str) -> str | None:
    """The refusal message for an unknown *surface*, or None when it is known.

    Reads core's :data:`~otaman_core.spec_lifecycle.ATTESTATION_SURFACES` — seam
    3.1 requires the cli side assert against core's constant, never a local copy,
    so the vocabulary is nowhere in this repo.
    """
    from otaman_core.spec_lifecycle import ATTESTATION_SURFACES

    if surface in ATTESTATION_SURFACES:
        return None
    return (
        f"unknown attestation surface {surface!r}; known surfaces are {list(ATTESTATION_SURFACES)}"
    )


def classify_durability(committed: bool, pushed: bool) -> str:
    """:data:`DURABLE` / :data:`LOCAL_ONLY` / :data:`UNCOMMITTED` for a record."""
    if not committed:
        return UNCOMMITTED
    return DURABLE if pushed else LOCAL_ONLY


def _durability_suffix(committed: bool, pushed: bool, detail: str) -> str:
    """The reported tail for an attestation's record.

    2.3: a non-durable attestation must NOT read as a completed act. The old
    not-pushed branch returned " — committed (push pending)", which the CLI then
    handed to `UI.ok` and exited 0 on — a success-shaped result for a record that
    exists in one worktree and would vanish from anyone else's view. The spec
    names that exact string as the defect.

    So the non-durable tails now LEAD with :data:`NOT_DURABLE_MARKER`, which makes
    them unmistakable to a reader and testable by a renderer without parsing
    prose. The durable tail is unchanged and carries no caveat, per the
    requirement's second scenario ("reads as complete, with no durability
    caveat").
    """
    token = classify_durability(committed, pushed)
    if token == UNCOMMITTED:
        return (
            f" — ⚠ {NOT_DURABLE_MARKER}: the record was NOT committed "
            f"({detail}) — it exists only as a working-tree edit"
        )
    if token == LOCAL_ONLY:
        return (
            f" — ⚠ {NOT_DURABLE_MARKER}: committed locally but NOT pushed — this "
            "attestation exists only in this worktree; push before anything "
            "branches over it"
        )
    return " — committed + pushed"


def is_durable_result(message: str) -> bool:
    """Whether a writer's reported *message* describes a durable record.

    The predicate a renderer uses instead of styling every truthy result as
    success. Reads :data:`NOT_DURABLE_MARKER`, so there is one home for the
    marker and no format drift between the writer and the reader.
    """
    return NOT_DURABLE_MARKER not in message


def ratify_change(
    program: Program, name: str, *, by: str, reason: str, surface: str
) -> tuple[bool, str]:
    """One-key RATIFY from the console (D2, human-only). Mints the ratified
    approval, stamps ratified_at, commits+pushes. *by* is the acting human.

    *surface* is REQUIRED and names the interface the human acted through, one of
    core's :data:`~otaman_core.spec_lifecycle.ATTESTATION_SURFACES`
    (human-attestation-integrity 2.2). It hardcoded ``via otaman -i``, so a
    ratify made anywhere else recorded the console. No default, for the reason
    `advance_to_spec_approved` has none: a default is how the defect returns.
    """
    from otaman_core.spec_lifecycle import (
        SURFACE_MARKER,
        SpecLifecycleError,
        read_openspec,
    )

    refusal = _reject_unknown_surface(surface)
    if refusal is not None:
        return False, refusal
    if not (by and by.strip()):
        return False, "ratify is human-only: no acting identity (set OTAMAN_HUMAN)"
    if not (reason and reason.strip()):
        return False, "ratify requires a reason"
    changes = _specs_changes_dir(program)
    if changes is None:
        return False, "specs repo not resolved (platform.yaml specs.path)"
    d = changes / name
    if not d.is_dir():
        return False, f"no change named {name!r}"
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # ccha 1.1 — the SAME write the CLI verb runs; see otaman_cli.spec_ratify.
    from otaman_cli.spec_ratify import ratification_fields

    oy = d / ".openspec.yaml"
    try:
        updated = ratification_fields(
            read_openspec(oy), name, by=by.strip(), reason=reason.strip(), at=at
        )
    except SpecLifecycleError as exc:
        return False, str(exc)
    _write_openspec(oy, updated)
    repo = _specs_root(program)
    committed, pushed, detail = _commit_push(
        repo,
        f"chore(spec): ratify {name} ({SURFACE_MARKER} {surface} by {by})",
        paths=[f"openspec/changes/{name}/.openspec.yaml"],
    )
    return True, f"ratified {name}{_durability_suffix(committed, pushed, detail)}"


def _has_spec_deltas(change_dir: Path) -> bool:
    return any((change_dir / "specs").glob("**/spec.md"))


def _openspec_archive(repo: Path, name: str) -> str | None:
    """Archive *name* with the OpenSpec CLI, which merges its deltas into
    ``openspec/specs``. Returns what went wrong, or None.

    The merge is OpenSpec's own format, so it is not reimplemented here.
    """
    import os
    import shutil
    import subprocess

    by_hand = f"`openspec archive {name}` in {repo}"
    exe = shutil.which("openspec")
    if exe is None:
        return (
            "the change has spec deltas, and merging them into openspec/specs needs the "
            "OpenSpec CLI, which is not installed (npm install -g @fission-ai/openspec)"
        )
    try:
        done = subprocess.run(
            [exe, "archive", name, "--yes"],
            cwd=repo,
            env={**os.environ, "NO_COLOR": "1"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{by_hand} failed: {exc}"
    # OpenSpec reports a refused merge ("Aborted. No files were changed.") with exit
    # code 0, so the folder having moved is what says it worked.
    if done.returncode == 0 and not (repo / "openspec" / "changes" / name).exists():
        return None
    said = [line.strip() for line in f"{done.stdout}\n{done.stderr}".splitlines() if line.strip()]
    return f"{by_hand} did not archive it: " + " / ".join(said[-3:])


def archive_change(program: Program, name: str, *, surface: str) -> tuple[bool, str]:
    """One-key ARCHIVE from the console (D2). Runs only when the archive gate is
    ALLOWED; merges the change's spec deltas into openspec/specs, moves the change
    under archive/<date>-<name>, sets stage=archived, commits+pushes."""
    import shutil

    from otaman_core.spec_lifecycle import (
        SURFACE_MARKER,
        check_archive_gate,
        read_openspec,
        set_stage,
    )

    refusal = _reject_unknown_surface(surface)
    if refusal is not None:
        return False, refusal
    changes = _specs_changes_dir(program)
    if changes is None:
        return False, "specs repo not resolved (platform.yaml specs.path)"
    d = changes / name
    if not d.is_dir():
        return False, f"no change named {name!r}"
    decision = check_archive_gate(
        read_openspec(d / ".openspec.yaml"),
        _load_policy(program, "archive"),
        **outcome_link_gate.program_kwargs(check_archive_gate, program.root),
    )
    # Require a CLEAN pass, not a warn-mode waiver: a violation means the change
    # isn't properly archivable (e.g. ratify it first). D1's "gate ALLOWED" for the
    # button is the clean gate, not the waived one.
    if decision.violations:
        return False, "archive blocked by gate: " + "; ".join(decision.violations)

    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dest = changes / "archive" / f"{date}-{name}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        return False, f"archive target already exists: {dest.name}"
    repo = _specs_root(program)
    if _has_spec_deltas(d):
        problem = _openspec_archive(repo, name)
        if problem:
            return False, f"not archived — {problem}"
        # OpenSpec names the folder itself; around midnight its date may differ.
        dest = max(dest.parent.glob(f"????-??-??-{name}"))
    else:
        shutil.move(str(d), str(dest))
    try:
        set_stage(dest / ".openspec.yaml", "archived")
    except Exception:  # noqa: BLE001 - stage write best-effort; the move is the archive
        pass
    paths = ["openspec/changes"]
    if (repo / "openspec" / "specs").is_dir():
        paths.append("openspec/specs")
    committed, pushed, detail = _commit_push(
        repo,
        f"chore(spec): archive {name} ({SURFACE_MARKER} {surface})",
        paths=paths,
    )
    notes = "".join(f"\nnote: {n}" for n in outcome_link_gate.reports(decision.notices))
    return True, f"archived {name}{_durability_suffix(committed, pushed, detail)}{notes}"


# ---------------------------------------------------------------------------
# row detail (console-lifecycle-actions 1.3): the per-change deep view — stage,
# triage, tasks tick-state, artifacts, gate results with block reasons, delivery
# badge, and the actions available to the viewer on this row.


def _available_actions(state: str, next_actor: str, archive_clean: bool) -> list[str]:
    actions = ["nudge (n)"]
    if "human" in next_actor and "ratify" in next_actor:
        actions.insert(0, "ratify (y)")
    if state == COMPLETE_UNARCHIVED and archive_clean:
        actions.insert(0, "archive (a)")
    return actions


def _provenance(data: dict) -> list[str]:
    """The proposal edges a change records (3.4) — delegated so the console and
    any other reader share one definition."""
    try:
        from otaman_cli.console.capability import provenance_lines

        return provenance_lines(data)
    except Exception:  # noqa: BLE001 - never block the detail view
        return []


def _resolve_change_dir(changes: Path, name: str) -> Path | None:
    """The directory for *name*, searching the ARCHIVE too (3.2).

    Previously active-only, which made a reference to an archived change a dead
    end — and most changes are archived, so the capability lens's "what shaped
    this" lines would have pointed nowhere. Accepts either the bare slug or the
    dated archive directory name, because a reader may hold either.
    """
    direct = changes / name
    if direct.is_dir():
        return direct
    archive = changes / "archive"
    if not archive.is_dir():
        return None
    dated = archive / name
    if dated.is_dir():
        return dated
    # bare slug → the most recent dated dir with that suffix (a capability can be
    # shaped more than once by changes sharing a slug; newest is the live truth)
    try:
        matches = sorted(
            (p for p in archive.iterdir() if p.is_dir() and p.name.endswith(f"-{name}")),
            key=lambda p: p.name,
        )
    except OSError:
        return None
    return matches[-1] if matches else None


def change_detail(program: Program, name: str) -> dict:
    """Assemble the per-change detail (values-free) the detail screen renders."""
    import re

    from otaman_core.spec_lifecycle import (
        check_archive_gate,
        check_dispatch_gate,
        check_merge_gate,
        read_openspec,
    )

    from otaman_cli.lifecycle import _completed_next_actor

    changes = _specs_changes_dir(program)
    if changes is None:
        return {}
    d = _resolve_change_dir(changes, name)
    if d is None:
        return {}
    data = read_openspec(d / ".openspec.yaml")
    policy = _load_policy(program)

    tasks: list[tuple[bool, str]] = []
    tf = d / "tasks.md"
    if tf.is_file():
        for line in tf.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*-\s*\[([ xX])\]\s*(.*)", line)
            if m:
                tasks.append((m.group(1).lower() == "x", m.group(2).strip()))
    done = sum(1 for t, _ in tasks if t)

    artifacts = [
        f.name
        for f in (d / "proposal.md", d / "design.md", d / "tasks.md", d / ".openspec.yaml")
        if f.is_file()
    ]
    specs = d / "specs"
    if specs.is_dir():
        artifacts += [str(p.relative_to(d)) for p in sorted(specs.rglob("*.md"))]

    gates: dict[str, dict] = {}
    for gname, fn in (
        ("merge", check_merge_gate),
        ("dispatch", check_dispatch_gate),
        ("archive", check_archive_gate),
    ):
        try:
            dec = fn(data, policy, **outcome_link_gate.program_kwargs(fn, program.root))
            gates[gname] = {
                "allowed": dec.allowed,
                "mode": dec.mode,
                "violations": list(dec.violations),
                "notices": list(dec.notices),
            }
        except Exception:  # noqa: BLE001 - a gate error shouldn't sink the detail view
            continue

    state = "—"
    next_actor = "—"
    if tasks:
        if done < len(tasks):
            state = IN_FLIGHT
        else:
            state = COMPLETE_UNARCHIVED
            next_actor = _completed_next_actor(data, name)
    archive_clean = not gates.get("archive", {}).get("violations")
    return {
        "name": name,
        "stage": data.get("stage"),
        "triage": data.get("triage"),
        "triage_note": str(data.get("triage_note") or ""),
        "delivery": data.get("delivery"),
        "tasks": tasks,
        "tasks_done": done,
        "artifacts": artifacts,
        "gates": gates,
        "state": state,
        "next_actor": next_actor,
        # 3.4 / D5 — the approved SCR renders as PROVENANCE on the change it
        # minted, not as a node of its own. `.openspec.yaml` already carries the
        # stems, so this needs no new storage and cannot drift from the record.
        "provenance": _provenance(data),
        "actions": _available_actions(state, next_actor, archive_clean),
        "change_dir": d,
    }


__all__ = [
    "APPROVED_UNAUTHORED",
    "COMPLETE_UNARCHIVED",
    "IN_FLIGHT",
    "LifecycleRow",
    "archive_change",
    "change_detail",
    "list_lifecycle_states",
    "ratify_change",
]

# ---------------------------------------------------------------------------
# The lifecycle TABLE shape (console-ia-consolidation 3.1)
#
# Extracted so the standalone screen and the Artifacts lifecycle LENS render the
# Roman-defined column set VERBATIM by sharing it, not by two copies agreeing.
# That column set is a spec delta to change — a second copy is how it would
# drift without anyone deciding to.

LIFECYCLE_COLUMNS: tuple[str, ...] = (
    "triage",
    "change",
    "stage",
    "state",
    "tasks",
    "days",
    "next actor",
    "last touch",
    "nudged",
)

TRIAGE_ABBR = {
    "active": "active",
    "archive-candidate": "arch-cand",
    "paused-decision": "paused",
    "absorbed": "absorbed",
    "dormant": "dormant",
}


def lifecycle_row_cells(row) -> tuple[str, ...]:
    """One change's nine cells, in :data:`LIFECYCLE_COLUMNS` order."""
    name_cell = f"{row.name} [auto]" if row.delivery == "auto" else row.name
    return (
        TRIAGE_ABBR.get(row.triage, row.triage or "—"),
        name_cell,
        row.stage or "—",
        row.state,
        f"{row.tasks_done}/{row.tasks_total}",
        row.age,
        row.next_actor,
        row.last_touch,
        row.last_nudged or "—",
    )


def derive_lifecycle_rows(program):
    """The lifecycle table's rows for *program* — the one derivation both the
    standalone screen and the lens use."""
    from otaman_cli.lifecycle import derive_change_table

    active_dir, _ = program.bus_paths()
    return derive_change_table(
        policy=_load_policy(program, "dispatch"),
        changes_dir=_specs_changes_dir(program),
        bus_active_dir=active_dir if active_dir.is_dir() else None,
    )
