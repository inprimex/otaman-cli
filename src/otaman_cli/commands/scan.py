"""`otaman scan` — migrated from main.py.

Previously relied on main()'s shared flag loop to pre-parse --update/
--maestro-dir (legacy: +--otaman-dir/--target aliases)/--dry-run/--name
into keyword args before calling in. Folded that parsing into cmd_scan
itself so it takes raw argv like every other registry command (F021/
F022). The shared loop still parses --update/--dry-run too, since `init`
(not yet migrated) still depends on those two -- temporary duplication,
resolved once init migrates.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from otaman_cli.commands import CommandSpec, register, unknown_flags, wants_help
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI, C

# Runtime state that must never be versioned. Order is the order they are
# appended in; the trailing-slash forms are deliberate (directories), and
# `.agents/current-agent` is a file.
#
# `.agents/status/` joined the list on the same argument that put
# `.agents/sessions/` here: both are per-agent liveness state, and a tracked
# liveness signal makes `otaman doctor`'s HALTED detection read git history
# instead of a live writer. That is the retired `.agents/current-agent` defect
# under a different filename (spec-agent ruling 20261210T080017).
_RUNTIME_EXCLUSIONS = (
    ".agents/bus/",
    ".agents/blocked/",
    ".agents/queue/",
    ".agents/sessions/",
    ".agents/status/",
    ".agents/current-agent",
)

_EXCLUSIONS_HEADER = "# Runtime artifacts (not versioned)"


def _gitignore_missing_exclusions(gitignore_path: Path) -> list[str]:
    """Which of :data:`_RUNTIME_EXCLUSIONS` are absent from the file.

    Matching ignores a trailing slash so a hand-written `.agents/bus`
    counts as covering `.agents/bus/` — appending a near-duplicate would
    be noise, not protection.
    """
    try:
        existing = {
            ln.strip().rstrip("/")
            for ln in gitignore_path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        }
    except OSError:
        existing = set()
    return [line for line in _RUNTIME_EXCLUSIONS if line.rstrip("/") not in existing]


def _tracked_runtime_paths(maestro_path: Path) -> list[tuple[str, int]]:
    """``(path, tracked file count)`` for every runtime path git is tracking.

    An ignore line does NOT untrack what is already committed, so a program
    that predates these entries keeps versioning its bus until someone
    untracks it by hand. Reporting that is the whole point — see the caller
    for why this never untracks anything itself.
    """
    found: list[tuple[str, int]] = []
    for line in _RUNTIME_EXCLUSIONS:
        rel = line.rstrip("/")
        r = subprocess.run(
            ["git", "ls-files", "-z", "--", rel],
            cwd=str(maestro_path),
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            continue
        count = len([x for x in r.stdout.split("\0") if x])
        if count:
            found.append((rel, count))
    return found


def ensure_runtime_exclusions(maestro_path: Path, *, dry_run: bool = False) -> None:
    """Append any missing runtime-exclusion lines to `.gitignore`, idempotently.

    This used to be `if not gitignore_path.exists(): write_text(...)` — so a
    program that already had a `.gitignore` for any other reason never
    received these lines, and a line added to the list later never reached an
    existing program. otaman-dev was that case: its `.gitignore` carried only
    three `.otaman/*` secret entries, so a `git add` sweep committed the bus,
    the queues, the sessions and the retired `current-agent` marker
    (deploy-agent, 20261008T113746).

    Appends per missing line and never rewrites the file, so hand-written
    rules and comments survive.

    It does NOT untrack anything, deliberately. On otaman-dev the 7,936
    committed bus files are the only durable copy of the bus that exists —
    untracking there would turn "half the bus has no durable copy" into
    "none of it does". Already-tracked paths are REPORTED so the drift is
    visible, and the operator decides after taking a backup.
    """
    gitignore_path = maestro_path / ".gitignore"
    existed = gitignore_path.is_file()
    missing = (
        _gitignore_missing_exclusions(gitignore_path) if existed else list(_RUNTIME_EXCLUSIONS)
    )

    if dry_run:
        if not existed:
            # Derived, never restated: a hand-written list here silently
            # stopped naming a new entry the moment one was added.
            UI.muted(
                "  [dry-run] would create .gitignore ("
                + ",".join(line.rstrip("/") for line in _RUNTIME_EXCLUSIONS)
                + ")"
            )
        elif missing:
            UI.muted(f"  [dry-run] would append {len(missing)} missing exclusion(s) to .gitignore")
            for line in missing:
                UI.muted(f"              + {line}")
        else:
            UI.muted("  [dry-run] .gitignore already excludes every runtime path")
    elif not existed:
        gitignore_path.write_text(
            _EXCLUSIONS_HEADER + "\n" + "".join(f"{line}\n" for line in _RUNTIME_EXCLUSIONS),
            encoding="utf-8",
        )
        UI.ok("Created .gitignore")
    elif missing:
        body = gitignore_path.read_text(encoding="utf-8")
        prefix = "" if body.endswith("\n") or not body else "\n"
        addition = "".join(f"{line}\n" for line in missing)
        header = "" if _EXCLUSIONS_HEADER in body else f"\n{_EXCLUSIONS_HEADER}\n"
        gitignore_path.write_text(body + prefix + header + addition, encoding="utf-8")
        UI.ok(f"Appended {len(missing)} missing runtime exclusion(s) to .gitignore")
        for line in missing:
            UI.muted(f"  + {line}")
    else:
        UI.ok(".gitignore already excludes every runtime path")

    # Report-and-stop: an ignore line is not retroactive, and it is not inert
    # either. Both halves are stated because the second is the one that decides
    # whether running this was a good idea.
    if (maestro_path / ".git").exists():
        tracked = _tracked_runtime_paths(maestro_path)
        if tracked:
            UI.warn("Runtime paths are already TRACKED by git. Two consequences:")
            for rel, count in tracked:
                UI.muted(f"  {rel}: {count} tracked file(s)")
            UI.muted(
                "  1. The ignore line does NOT untrack them. Those files stay in git "
                "and their edits keep being committed. Untracking is "
                "`git rm -r --cached <path>` and is NOT done for you: on some "
                "programs these commits are the only durable copy of that state. "
                "Verify a backup exists first, then untrack by hand."
            )
            UI.muted(
                "  2. From now on NEW files under these paths are ignored, so they "
                "will never enter git. If you were relying on these commits as a "
                "backup, that backup is now FROZEN at the files above — it stops "
                "growing, silently (an ignored file does not even show as "
                "untracked in `git status`)."
            )
    print()


def _program_folder_named_by_marker(scan_root: Path) -> Path | None:
    """The program folder *scan_root*'s OWN `.otaman` marker names, if it resolves.

    Deliberately NOT `find_maestro_root(scan_root)`, which is the obvious call and
    the wrong one: that walks the ambient chain (cwd, env, ancestors) and answers
    "which program does this context belong to". Asked about a directory whose
    marker names nothing resolvable, it happily returned the LIVE otaman-meta of
    whatever session was running — so the first version of this check could report
    a program folder that has nothing to do with *scan_root*. Caught by the
    dangling-marker test, which passed against the live tree instead of the fixture.

    What is needed here is narrower: what does THIS directory's marker say. Core's
    `parse_marker_fields` is that primitive, and the field name comes from core
    (`otaman_root`, with `maestro_root` as the pre-1.0 alias) rather than a local
    copy of the shape.

    Returns None when there is no marker, when it names no root, or when the named
    root is not a directory. A traversal bound mirrors core's own safety rule
    (`_safe_marker_path` rejects more than three `..` levels); exceeding it yields
    None, which makes the caller refuse to create rather than reuse a path core
    would not have honoured.
    """
    marker = scan_root / ".otaman"
    if not marker.is_file():
        return None
    try:
        from otaman_core._resolve import parse_marker_fields

        fields = parse_marker_fields(marker)
    except Exception:  # noqa: BLE001 - a broken marker must not crash a scan
        return None
    rel = fields.get("otaman_root") or fields.get("maestro_root")  # legacy: pre-1.0 alias
    if not rel:
        return None
    if sum(1 for part in Path(rel).parts if part == "..") > 3:
        return None  # core's traversal bound; not a folder we may reuse
    try:
        resolved = (scan_root / rel).resolve()
    except (OSError, ValueError):
        return None
    return resolved if resolved.is_dir() else None


def _find_existing_otaman_project(scan_root: Path) -> Path | None:
    """Detect if scan_root is already an otaman project.

    Returns the existing otaman folder Path if found, else None.

    Checks in order:
      0. an `.otaman` marker at scan_root naming a program folder that exists
      1. scan_root itself has platform.yaml (flat layout)
      2. Any child folder matching *-otaman/ or legacy: *-maestro/ with platform.yaml
      3. scan_root has .agents/ (legacy at-root layout)

    Check 0 is program-creation-one-door 1.2 — "the `.otaman` markers already name
    it" — and its absence is the flagless half of the hazard (design D9). Checks 1-3
    all look for artifacts INSIDE scan_root, so a repo that belongs to a program
    living somewhere else matched none of them: `otaman scan` in otaman-cli, whose
    marker reads `../otaman-meta`, created a SECOND otaman folder
    (`otaman-cli-otaman/`, git-init and all) beside the repo. Verified by doing it
    accidentally on 2026-12-23 and reported in 20261223T114234. No override flag was
    involved — the convention D1 relies on is itself the hazard when applied in the
    wrong directory, which is why 1.2 outranks 1.1.

    Resolution is delegated to core's `find_maestro_root`, never a local parse of
    the marker file: the marker has a documented shape (a path line plus `agent:`),
    and a second reader of it is how the console picker came to disagree with the
    CLI (#310/#311).
    """
    marker_named = _program_folder_named_by_marker(scan_root)
    if marker_named is not None:
        return marker_named
    if (scan_root / "platform.yaml").is_file():
        return scan_root
    if scan_root.is_dir():
        for child in scan_root.iterdir():
            if not child.is_dir():
                continue
            if child.name.endswith("-otaman") or child.name.endswith(
                "-maestro"  # legacy: -maestro suffix until otaman-core 1.0
            ):
                if (child / "platform.yaml").is_file():
                    return child
    if (scan_root / ".agents").is_dir():
        return scan_root
    return None


# The otaman-folder flag and its pre-rebrand aliases, still honoured by the parse loop
# below. They are listed so the unknown-flag refusal cannot reject a flag the command
# accepts.
_TARGET_DIR_FLAGS = (
    "--otaman-dir",
    "--target",
    "--maestro-dir",  # legacy: pre-rebrand spelling, kept for back-compat
)
_SCAN_VALUE_FLAGS = frozenset({*_TARGET_DIR_FLAGS, "--name", "--project"})
_SCAN_FLAGS = frozenset({"--update", "--dry-run", "--promote"}) | _SCAN_VALUE_FLAGS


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


def _print_scan_usage() -> None:
    UI.muted("Usage: otaman scan [<dir>] [--update] [--dry-run] [--project NAME]")
    UI.muted("       --update     refresh an existing platform.yaml IN PLACE")
    UI.muted("       --promote    write platform.yaml directly instead of a draft;")
    UI.muted("                    REFUSES if one already exists")
    UI.muted("       --dry-run    report what would be written; write nothing")
    UI.muted("       --project    names the otaman FOLDER it creates, as <name>-otaman")
    UI.muted("                    (alias: --name; ignored when --otaman-dir is given)")
    UI.muted("")
    # destructive-flag-safety 2.2, D2's fallback arm. This verb is NOT preview-first:
    # it is step 1 of three published walkthroughs and the getting-started path (9
    # docs across otaman-plugin/references and otaman-docs), so inverting it makes
    # every new user's first command a no-op they must repeat. D2 requires the
    # fallback to say so rather than stay quiet about it.
    UI.muted("ACTS WITHOUT CONFIRMATION. A bare `otaman scan` creates the otaman")
    UI.muted("folder, runs git init in it and writes a platform.yaml.draft — it does")
    UI.muted("not overwrite an existing platform.yaml (that needs --update). Use")
    UI.muted("--dry-run first if you are unsure what it will touch.")


def cmd_scan(args: list[str]) -> int:
    """Scan repos and generate draft platform.yaml in a dedicated otaman folder."""
    if wants_help(args):
        _print_scan_usage()
        return 0

    # destructive-flag-safety 1.2, in a loop task 1.2 did not name. `scan` has the
    # same `else: positional.append(...)` shape as cleanup and migrate, and here
    # `positional[0]` becomes the DIRECTORY TO SCAN — `otaman scan --dryrun` scanned
    # a directory literally named `--dryrun`, verified 2026-12-23. The 2026-10-03
    # incident note already recorded that `otaman scan --help` wrote too, so this
    # verb was known to be in the family; only three were listed for the fix.
    refusal = unknown_flags(_strip_values(args, _SCAN_VALUE_FLAGS), _SCAN_FLAGS)
    if refusal:
        UI.error(f"Unknown flag(s) for `otaman scan`: {', '.join(refusal)}")
        UI.muted("Nothing was scanned or written. An unrecognised flag used to become")
        UI.muted("the directory to scan.")
        _print_scan_usage()
        return 2
    update = False
    maestro_dir: str | None = None
    dry_run = False
    promote = False
    project_name_override: str | None = None
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--update":
            update = True
            i += 1
        elif (
            args[i] in ("--maestro-dir", "--otaman-dir", "--target")  # legacy: backward-compat
            and i + 1 < len(args)
        ):
            maestro_dir = args[i + 1]
            i += 2
        elif args[i] == "--dry-run":
            dry_run = True
            i += 1
        elif args[i] == "--promote":
            promote = True
            i += 1
        elif args[i] in ("--name", "--project") and i + 1 < len(args):
            # `--project` is accepted because the usage text has always ADVERTISED it
            # while only `--name` was parsed — so anyone who followed the help had
            # their flag swallowed into the scan path. Same class as cleanup's
            # unforwarded `--days` (2.4): the fix is to make the documented name
            # work, not to quietly retract it.
            project_name_override = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1

    # --promote acts on the DRAFT that the create path writes; `--update` writes
    # `platform.yaml.updated` instead and never produces a draft. Silently
    # ignoring the flag there is the swallow this verb was already fixed for
    # (dfs 1.2) in a different costume, so it refuses and says which half to drop.
    if promote and update:
        UI.error("`--promote` and `--update` cannot be combined.")
        UI.muted("  --update refreshes an existing platform.yaml IN PLACE and writes")
        UI.muted("  platform.yaml.updated; there is no draft to promote. Nothing was")
        UI.muted("  scanned or written. Drop one of the two flags.")
        return 2

    scan_path = positional[0] if positional else "."
    resolved = Path(scan_path).resolve()

    if dry_run and update:
        UI.header("Otaman Scan --update (dry-run)")
    elif dry_run:
        UI.header("Otaman Scan (dry-run)")
    elif update:
        UI.header("Otaman Scan --update")
        # In update mode, look for platform.yaml in otaman dir or scan dir
        search = Path(maestro_dir).resolve() if maestro_dir else resolved
        if not (search / "platform.yaml").exists():
            UI.error(f"No platform.yaml found at {search}")
            UI.muted("Run 'otaman scan' first (without --update) to create one.")
            return 1
        print(f"Re-scanning {C.BOLD}{resolved}{C.RESET} and merging with existing config...\n")
    else:
        UI.header("Otaman Scan")
        print(f"Scanning {C.BOLD}{resolved}{C.RESET} ...\n")

    # identity-chain-preflight 1.2 — surface the unwired/inert-annotation warning
    # at setup time, before any console session hits "unverified-identity".
    from otaman_cli.identity_preflight import surface_preflight_warnings

    surface_preflight_warnings(UI.warn)

    # Detect already-scanned project (skip when --update opted in)
    if not update:
        existing = _find_existing_otaman_project(resolved)
        if existing:
            UI.warn(f"This directory already looks like an otaman project: {existing}")
            UI.muted("Existing platform.yaml found. Options:")
            UI.muted(
                f"  otaman scan {scan_path} --update --otaman-dir {existing}    # re-scan + merge"
            )
            if dry_run:
                UI.muted(
                    "Continuing in dry-run mode for inspection only — no changes will be written."
                )
                print()
            else:
                UI.muted(
                    f"  otaman scan {scan_path} --update --dry-run "
                    f"--otaman-dir {existing}    # preview a merge"
                )
                return 1

    # Determine otaman folder
    if maestro_dir:
        maestro_path = Path(maestro_dir).resolve()
        # pcod 1.1 / D7 — the three spellings of this flag are exactly the escape
        # hatch D1 forbids by name. Bounded, not removed: `--target` and
        # `--maestro-dir` (legacy: pre-rebrand) are documented aliases — deleting them breaks
        # callers, while a refusal closes the path just as completely.
        from otaman_cli.program_root_bound import refuse_outside_root

        refusal = refuse_outside_root(
            maestro_path, resolved, what="the otaman folder path", verb="otaman scan"
        )
        if refusal:
            UI.error(refusal[0])
            for line in refusal[1:]:
                UI.muted(line)
            return 2
    else:
        # Project name: --name override, else sanitised scan-folder basename
        if project_name_override:
            project_name = project_name_override.lower().replace(" ", "-").replace("_", "-")
            project_name = (
                "".join(c for c in project_name if c.isalnum() or c == "-") or "my-platform"
            )
        else:
            project_name = resolved.name.lower().replace(" ", "-").replace("_", "-")
            project_name = (
                "".join(c for c in project_name if c.isalnum() or c == "-") or "my-platform"
            )
        # Default folder name: {project}-otaman/ (legacy: was {project}-maestro/ pre-rebrand;
        # back-compat handled by 2B.1-B existing-project detection).
        maestro_path = resolved / f"{project_name}-otaman"

    if not update:
        print(f"Otaman folder: {C.BOLD}{maestro_path}{C.RESET}\n")

        if dry_run:
            # Report what WOULD happen, no mutations
            if not maestro_path.exists():
                UI.muted(f"  [dry-run] would mkdir {maestro_path}/")
            else:
                UI.muted(f"  [dry-run] otaman folder already exists at {maestro_path}/")
            if not (maestro_path / ".git").exists():
                UI.muted(f"  [dry-run] would `git init` in {maestro_path.name}/")
            ensure_runtime_exclusions(maestro_path, dry_run=True)
        else:
            # Create otaman folder + git init
            maestro_path.mkdir(parents=True, exist_ok=True)
            git_dir = maestro_path / ".git"
            if not git_dir.exists():
                subprocess.run(["git", "init", str(maestro_path)], capture_output=True)
                UI.ok(f"Created {maestro_path.name}/ with git init")

            # Runtime exclusions — append-if-absent, never write-once (the
            # old `if not exists` skipped every program that already had a
            # .gitignore for any other reason).
            ensure_runtime_exclusions(maestro_path)
    elif maestro_path.is_dir():
        # --update is the ONLY path an already-scanned program takes, so it is
        # the only path that can carry the missing lines to one. Skipping it
        # was how the write-once bug stayed invisible: every program that
        # needed the fix re-scanned with --update and got nothing.
        ensure_runtime_exclusions(maestro_path, dry_run=dry_run)

    script_args = [scan_path, "--maestro-dir", str(maestro_path)]  # legacy: plugin script arg
    if update:
        script_args.append("--update")
    if dry_run:
        script_args.append("--dry-run")

    result = run_script("discover-repos.py", *script_args, capture=True, stream_stderr=True)

    # Try to parse stdout as JSON regardless of returncode — discover_repos
    # returns rc=1 for no-repos (legitimate empty result), and we want to
    # surface friendly hints rather than the raw JSON dump.
    import json

    try:
        report = json.loads(result.stdout)
    except (json.JSONDecodeError, ValueError):
        # Stdout was NOT valid JSON — real error from the subprocess
        if result.returncode != 0:
            UI.error(result.stderr or result.stdout)
            return result.returncode
        print(result.stdout)
        return 0

    # Pretty-print the report
    repos = report.get("repos", [])
    if not repos:
        for w in report.get("warnings", []):
            UI.warn(w)
        UI.muted("")
        UI.muted("No git repositories found under the scan path. Common causes:")
        UI.muted("  - Wrong directory? Try: otaman scan /path/to/your/project")
        UI.muted("  - Repos not yet cloned locally? Clone them as siblings first.")
        UI.muted("  - Repos behind a non-default depth? Scan walks 2 levels by default.")
        UI.muted("  - All git repos got skipped as otaman folders? They are.")
        UI.muted("")
        UI.muted("If your project IS already an otaman project, use --update to re-scan.")
        return 1

    print(f"Found {C.BOLD}{len(repos)}{C.RESET} repositories:\n")

    headers = ["Repo", "Tech", "Suggested Owner", "Flags"]
    rows = []
    for repo in repos:
        name = repo["name"]
        tech = ", ".join(repo.get("tech", [])) or "-"
        owner = repo.get("suggested_owner", "-")
        flags = []
        if not repo.get("has_git", True):
            flags.append(UI.badge("no-git", C.YELLOW))
        if repo.get("has_claude_md"):
            flags.append("CLAUDE.md")
        if repo.get("has_existing_hooks"):
            flags.append("hooks")
        if repo.get("is_monorepo"):
            flags.append(UI.badge("monorepo", C.YELLOW))
        flag_str = ", ".join(flags) if flags else ""
        rows.append([UI.repo(name), tech, UI.agent(owner), flag_str])
    UI.table(headers, rows, col_widths=[25, 30, 20, 15])

    # Monorepo hint: surface advice if any repo flagged as such
    monorepo_repos = [r for r in repos if r.get("is_monorepo")]
    if monorepo_repos:
        print()
        UI.warn(
            f"{len(monorepo_repos)} repo(s) detected as monorepos "
            f"(multiple package.json/pyproject at nested depths)."
        )
        UI.muted("  Options for monorepos:")
        UI.muted("  - Treat each as one otaman repo with multiple tech tags (current default).")
        UI.muted(
            "  - OR split into separate sub-repos before running otaman init (cleaner ownership)."
        )
        UI.muted(
            "  - See: https://github.com/inprimex/otaman-meta (polyrepo-structure.md) for guidance."
        )

    # OpenSpec detection
    openspec = report.get("openspec")
    if openspec:
        UI.ok(f"OpenSpec detected in {openspec.get('repo', openspec.get('path'))}")
        UI.muted("Spec operations will delegate to /opsx: commands")
    else:
        UI.muted("No OpenSpec detected - using fallback proposal workflow")

    # Contracts
    contracts = report.get("contracts_path")
    if contracts:
        UI.info(f"API contracts found: {contracts}")

    # Warnings
    for w in report.get("warnings", []):
        print()
        UI.warn(w)

    # Update mode: show changes summary
    changes = report.get("changes")
    if changes:
        UI.subheader("Changes vs existing config:")
        if changes.get("added"):
            for name in changes["added"]:
                UI.bullet(f"{name} (new repo, needs owner assignment)", icon="+", color=C.GREEN)
        if changes.get("updated"):
            for item in changes["updated"]:
                fields = ", ".join(item["fields"])
                UI.bullet(f"{item['name']} (updated: {fields})", icon="~", color=C.YELLOW)
        if changes.get("removed"):
            for name in changes["removed"]:
                UI.bullet(
                    f"{name} (in config but not found on disk - kept, verify manually)",
                    icon="?",
                    color=C.RED,
                )
        if changes.get("unchanged"):
            count = len(changes["unchanged"])
            UI.muted(f"{count} repo(s) unchanged")

        out = report.get("update_path", "")
        if out:
            UI.ok(f"Updated config written to: {out}")
            UI.muted("Review the changes, then:")
            UI.muted("  mv platform.yaml.updated platform.yaml")
            UI.muted("  otaman init")
    else:
        draft = report.get("draft_path", "")
        if draft and dry_run:
            UI.muted(f"[dry-run] would write draft config to: {draft}")
            if promote:
                target_preview = Path(draft).parent / "platform.yaml"
                if target_preview.is_file():
                    UI.muted(f"[dry-run] --promote would REFUSE: {target_preview} exists")
                else:
                    UI.muted(f"[dry-run] --promote would then promote it to: {target_preview}")
            UI.muted("Re-run without --dry-run to apply.")
        elif draft:
            # otaman-scan-ux-hardening (2026-06-03): post-process the draft to
            # fill the gaps discover-repos can't address on its own — missing
            # specs repo, missing launcher block, no OpenSpec scaffold.
            try:
                from otaman_cli.onboard.post_scan import run as _post_scan_run

                draft_path = Path(draft)
                m_dir_str = report.get("maestro_dir", "")
                otaman_dir_for_post = Path(m_dir_str) if m_dir_str else draft_path.parent
                program_slug_for_post = (
                    otaman_dir_for_post.name.removesuffix("-otaman").removesuffix(
                        "-maestro"  # legacy: -maestro suffix until otaman-core 1.0
                    )
                    or resolved.name
                )
                _ps_result = _post_scan_run(
                    draft_path=draft_path,
                    scan_root=resolved,
                    otaman_dir=otaman_dir_for_post,
                    program_slug=program_slug_for_post,
                )
                if _ps_result.specs_repo_created:
                    UI.ok(f"Created specs repo: {_ps_result.specs_repo_created}")
                if _ps_result.specs_repo_lifted:
                    UI.ok(f"Lifted existing specs repo: {_ps_result.specs_repo_lifted}")
                if _ps_result.openspec_scaffolded:
                    UI.ok(f"Scaffolded OpenSpec: {_ps_result.openspec_scaffolded}")
                if _ps_result.launcher_block_added:
                    UI.ok("Added launcher block to platform.yaml.draft (review and customise)")
                if _ps_result.org_sections_backfilled:
                    UI.ok(
                        "Backfilled "
                        + ", ".join(_ps_result.org_sections_backfilled)
                        + " from the org primary platform (consistent tenant-wide bootstrap)"
                    )
                if _ps_result.retired_fields_stripped:
                    UI.ok(
                        "Removed retired field(s) the schema rejects: "
                        + ", ".join(_ps_result.retired_fields_stripped)
                    )
                for s in _ps_result.skipped:
                    UI.muted(f"  skipped: {s}")
            except Exception as _post_exc:
                UI.warn(f"Post-scan UX hardening skipped: {_post_exc}")

            UI.ok(f"Draft config written to: {draft}")
            m_dir = report.get("maestro_dir", "")

            # pcod 4.13 — `--promote`, ruled option 3 by spec-agent 20261227T041538.
            #
            # The gap this closes is NOT "no verb accepts a config": `otaman init
            # <platform.yaml> --yes` already does, measured 20261226T102151. It is
            # that the config must already SIT at the program root, and promoting
            # the draft was step 3 of scan's own printed instructions — a shell
            # `mv`, the only non-otaman step in the sequence, and a hard human gate
            # inside an E2E required to run unattended.
            #
            # Two constraints from the ruling, both non-negotiable:
            #
            #  1. EXPLICIT, never the default. Without the flag, scan still writes
            #     the draft. The draft exists so a human can read a generated config
            #     before it becomes the program's definition; automation names the
            #     flag and humans keep the review.
            #  2. REFUSES to overwrite an existing platform.yaml, BY NAME, non-zero.
            #     This flag gives `scan` a write on a path it previously left to the
            #     operator, and `scan` is in the write-capable register. A promote
            #     that silently replaced a program's definition would be a
            #     destructive-flag-safety instance in the making, so it is born with
            #     the refusal instead of acquiring one after someone loses a config.
            if promote:
                draft_p = Path(draft)
                target = draft_p.parent / "platform.yaml"
                if target.is_file():
                    print()
                    UI.error(f"Refusing to promote — {target} already exists.")
                    UI.muted("  The draft is written and untouched; nothing was overwritten.")
                    UI.muted(f"  Review {draft_p.name} against the existing platform.yaml and")
                    UI.muted("  merge by hand, or use `otaman scan --update` to refresh the")
                    UI.muted("  existing config in place instead of replacing it.")
                    return 2
                draft_p.replace(target)
                UI.ok(f"Promoted to: {target}")
                UI.muted("Next steps:")
                if m_dir:
                    UI.muted(f"  1. cd {m_dir}")
                    UI.muted("  2. otaman init")
                else:
                    UI.muted("  otaman init")
                return 0

            if m_dir:
                UI.muted("Next steps:")
                UI.muted(f"  1. cd {m_dir}")
                UI.muted("  2. Review platform.yaml.draft, adjust owner assignments")
                UI.muted("  3. mv platform.yaml.draft platform.yaml")
                UI.muted("  4. otaman init")
                UI.muted("     (or re-run with --promote to do steps 3-4 without the mv)")
            else:
                UI.muted("Review the draft, adjust owner assignments, then rename to platform.yaml")
                UI.muted("and run: otaman init")

    return 0


register(
    CommandSpec(
        name="scan",
        handler=cmd_scan,
        help="Scan repos, create otaman folder with draft config",
    )
)
