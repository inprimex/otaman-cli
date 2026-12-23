"""`otaman sync-repos` — materialize registered-but-absent repos (task 1.1).

Registration (`otaman project assign` / `add`) edits ``platform.yaml`` but
changes nothing on disk: a repo can be registered with a ``path`` that does
not exist locally. This command closes that gap. For every repo registered
with an absent ``path`` it clones the repo from its registered ``remote``
into place, then (re)generates the repo's agent artifacts — the ``.otaman``
marker and the gitignored ``CLAUDE.local.md`` orchestration rules — via the
same ``init --update`` path used elsewhere. It is idempotent (existing
checkouts are left untouched beyond artifact regeneration), supports
``--dry-run``, and reports per-repo outcomes honestly (a generation failure
is never reported as success).

Design (task 1.1, implementer's call — recorded for spec-agent): a
STANDALONE command, not folded into ``otaman upgrade``. ``upgrade`` walks
the launcher registry refreshing whole programs across hosts (git pull +
init per launcher); ``sync-repos`` operates within ONE program on its
registered repos. Different axis, so a discoverable verb that ``doctor``
and ``project assign`` can name as the fix hint.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.identity import find_program_root, not_in_project_message
from otaman_cli.ui import UI

# The two artifacts that constitute a materialized repo (spec: `.otaman`
# marker + CLAUDE.local.md orchestration rules). Both must exist for a repo
# to count as fully materialized.
_MARKER = ".otaman"
_RULES = "CLAUDE.local.md"


def _load_platform(root: Path) -> dict[str, Any] | None:
    """Read + validate the program ``platform.yaml`` (shares init's guard).

    Rejects a stale/partial ORG-LEVEL platform.yaml (no ``project`` key) the
    same way ``init --update`` does — org-level files are dead/untrusted
    (incident 20260816) and would mislead the repo loop.
    """
    platform_yaml = root / "platform.yaml"
    if not platform_yaml.is_file():
        UI.error(f"platform.yaml not found at {platform_yaml}")
        return None
    try:
        import yaml as _yaml

        config = _yaml.safe_load(platform_yaml.read_text(encoding="utf-8")) or {}
    except Exception as e:  # noqa: BLE001 - surface any parse error as a clean bail
        UI.error(f"Failed to read platform.yaml: {e}")
        return None
    if not isinstance(config, dict) or not config.get("project"):
        UI.error(
            f"platform.yaml at {platform_yaml} has no 'project' key — this looks "
            "like a stale/partial org-level file, not a program platform.yaml."
        )
        return None
    return config


def _git_clone(remote: str, dest: Path) -> tuple[bool, str]:
    """``git clone -- <remote> <dest>``. The ``--`` guards against a remote
    or path that begins with ``-`` being read as a git option."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["git", "clone", "--", remote, str(dest)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "git clone failed").strip()
    return True, ""


def _is_materialized(repo_dir: Path) -> bool:
    """Both the marker and the rules file are present."""
    return (repo_dir / _MARKER).is_file() and (repo_dir / _RULES).is_file()


_SYNC_VALUE_FLAGS = frozenset({"--path", "--root"})
_SYNC_FLAGS = frozenset({"--apply", "--dry-run", "-n"}) | _SYNC_VALUE_FLAGS


def _strip_values(args: list[str], value_flags: frozenset[str]) -> list[str]:
    """*args* without the value token after each flag in *value_flags*."""
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in value_flags:
            skip = True
        out.append(a)
    return out


def _print_sync_usage() -> None:
    UI.muted("Usage: otaman sync-repos [<root>] [--apply] [--path DIR]")
    UI.muted("       --apply      actually clone and regenerate (default is a preview)")
    UI.muted("       --path DIR   program root to sync (default: resolved from cwd)")
    UI.muted("       --dry-run    accepted; this is the default, so it changes nothing")
    UI.muted("")
    UI.muted("PREVIEWS BY DEFAULT. Clones registered-but-absent repos and regenerates")
    UI.muted("their agent artifacts; writes nothing until you add --apply.")


def cmd_sync_repos(args: list[str]) -> int:
    """Clone registered-but-absent repos + regenerate their agent artifacts.

    Flags:
      --dry-run   report what would be cloned/regenerated; write nothing.
    """
    if wants_help(args):
        _print_sync_usage()
        return 0

    # destructive-flag-safety 1.2, in a FOURTH loop. Task 1.2 named three verbs
    # (init, cleanup, migrate); `scan` and this one have the same shape and were not
    # in that list. Here `positional[0]` becomes the program ROOT, so a typo'd flag
    # became the directory to sync.
    refusal = unknown_flags(_strip_values(args, _SYNC_VALUE_FLAGS), _SYNC_FLAGS)
    if refusal:
        UI.error(f"Unknown flag(s) for `otaman sync-repos`: {', '.join(refusal)}")
        UI.muted("Nothing was cloned or regenerated.")
        _print_sync_usage()
        return 2

    # 2.2 / D2 — safe by default, acting on an affirmative flag. This verb clones
    # repos and regenerates agent artifacts inside them; `--dry-run` existed but the
    # default was to act. No script, hook or launcher invokes it (measured
    # 2026-12-23), so inverting breaks nothing.
    apply = "--apply" in args
    dry_run = not apply
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--path", "--root") and i + 1 < len(args):
            positional.append(args[i + 1])
            i += 1
        elif not a.startswith("-"):
            positional.append(a)
        i += 1

    root = Path(positional[0]).resolve() if positional else find_program_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    config = _load_platform(root)
    if config is None:
        return 2

    UI.header("Otaman Sync Repos" + ("  (preview)" if dry_run else ""))

    repos = [r for r in (config.get("repos") or []) if isinstance(r, dict)]
    # Classify every registered repo before doing any work.
    to_clone: list[dict[str, Any]] = []  # absent + has remote → clonable
    no_remote: list[dict[str, Any]] = []  # absent + no remote → cannot materialize
    present: list[dict[str, Any]] = []  # path exists → regenerate only

    for repo in repos:
        rel = repo.get("path") or ""
        if not rel:
            continue  # unpathed entry — nothing to materialize on disk
        repo_dir = (root / rel).resolve()
        name = repo.get("name") or rel
        remote = repo.get("remote") or ""
        entry = {"name": name, "dir": repo_dir, "remote": remote, "rel": rel}
        if repo_dir.is_dir():
            present.append(entry)
        elif remote:
            to_clone.append(entry)
        else:
            no_remote.append(entry)

    if not repos:
        UI.muted("No repos registered in platform.yaml — nothing to materialize.")
        return 0

    # ---- Dry-run: report the plan, touch nothing. -------------------------
    if dry_run:
        for e in to_clone:
            UI.info(f"would clone {e['name']} ← {e['remote']} → {e['rel']}")
        # Only present repos that are actually MISSING artifacts need work;
        # a fully-materialized repo is reported as up-to-date (not "would
        # regenerate", which read as false staleness — spec-agent gate note 2).
        present_materialized = 0
        for e in present:
            if _is_materialized(e["dir"]):
                present_materialized += 1
                UI.muted(f"{e['name']}: present and materialized (no action)")
            else:
                UI.info(f"would materialize {e['name']} (marker/rules missing)")
        for e in no_remote:
            UI.error(f"cannot materialize {e['name']}: registered path absent and no remote set")
        present_needs_work = len(present) - present_materialized
        UI.muted(
            f"\nPlan: {len(to_clone)} to clone, {present_needs_work} to (re)materialize, "
            f"{present_materialized} already materialized, {len(no_remote)} un-materializable. "
            "Re-run without --dry-run to apply."
        )
        return 1 if no_remote else 0

    # ---- Clone absent repos. ---------------------------------------------
    cloned: list[dict[str, Any]] = []
    clone_failed: list[tuple[dict[str, Any], str]] = []
    for e in to_clone:
        ok, err = _git_clone(e["remote"], e["dir"])
        if ok:
            UI.ok(f"cloned {e['name']} ← {e['remote']}")
            cloned.append(e)
        else:
            UI.error(f"clone failed {e['name']}: {err[:160]}")
            clone_failed.append((e, err))

    # ---- Regenerate artifacts for every present/cloned repo. --------------
    # `_cmd_init_update` writes each repo's `.otaman` marker (with agent:
    # field) and runs generate-agent-config once to (re)write CLAUDE.local.md
    # across the program. It only touches repos whose directory now exists, so
    # running it after the clones materializes markers+rules for all of them.
    materialize_targets = present + cloned
    gen_rc = 0
    if materialize_targets:
        import os as _os

        from otaman_cli.commands.init import _cmd_init_update

        prev = _os.getcwd()
        try:
            _os.chdir(root)
            gen_rc = _cmd_init_update()
        finally:
            _os.chdir(prev)

    # ---- Honest per-repo verification. -----------------------------------
    # A clone that succeeded but whose artifacts are absent (generation
    # crashed) must NOT be reported as materialized.
    materialized: list[str] = []
    gen_failed: list[str] = []
    for e in cloned:
        (materialized if _is_materialized(e["dir"]) else gen_failed).append(e["name"])
    regenerated: list[str] = []
    for e in present:
        (regenerated if _is_materialized(e["dir"]) else gen_failed).append(e["name"])

    # ---- Summary. ---------------------------------------------------------
    print()
    if materialized:
        UI.subheader(f"Materialized ({len(materialized)}):")
        for n in materialized:
            UI.ok(n)
    if regenerated:
        UI.subheader(f"Already present, artifacts regenerated ({len(regenerated)}):")
        for n in regenerated:
            UI.info(n)
    failures: list[str] = []
    if gen_failed:
        UI.subheader(f"Artifact generation failed ({len(gen_failed)}):")
        for n in gen_failed:
            UI.error(f"{n}: cloned/present but marker or rules missing — see generator error above")
        failures.extend(gen_failed)
    if clone_failed:
        UI.subheader(f"Clone failed ({len(clone_failed)}):")
        for e, _err in clone_failed:
            UI.error(e["name"])
        failures.extend(e["name"] for e, _ in clone_failed)
    if no_remote:
        UI.subheader(f"Cannot materialize — registered but no remote ({len(no_remote)}):")
        for e in no_remote:
            UI.error(f"{e['name']}: path {e['rel']} absent and no remote set to clone from")
        failures.extend(e["name"] for e in no_remote)

    if not failures and not materialized and not regenerated:
        UI.ok("All registered repos already materialized — nothing to do.")

    # A non-zero generator rc with no per-repo artifact gap still signals the
    # program-wide generation didn't fully succeed; fail closed.
    return 1 if (failures or gen_rc != 0) else 0


register(
    CommandSpec(
        name="sync-repos",
        handler=cmd_sync_repos,
        help="Clone registered-but-absent repos + regenerate their agent artifacts",
    )
)

__all__ = ["cmd_sync_repos"]
