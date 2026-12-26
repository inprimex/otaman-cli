"""Small, independent, mostly read-only commands — migrated from main.py.

`--reviewer` (review) and `--format` (compliance) were each exclusive to
their one command in main()'s shared flag loop, so removed entirely
(F021/F022) rather than duplicated; each command now parses its own flag.

`_normalize_ce_platform_yaml_for_validation` stays in main.py -- it's
shared with cmd_init (not yet migrated); commands/misc_readonly.py
imports it from there, same pattern as commands/complete.py importing
_read_platform_specs_path.
"""

from __future__ import annotations

import sys
from pathlib import Path

from otaman_cli.commands import CommandSpec, register, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message
from otaman_cli.platform_config import _normalize_ce_platform_yaml_for_validation
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI, C


def cmd_owner_paths(args: list[str]) -> int:
    """monorepo-path-ownership task 2.2 — `otaman owner-paths --validate`.

    Walks every repo's `owner-paths:` block and reports:
      [ok]    pattern → declared agent
      [WARN]  two patterns overlap at equal specificity
      [ERROR] referenced agent not declared in platform.yaml agents:

    Exit 0 on success or warnings-only; 1 when any error finding fires.
    """
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman owner-paths --validate")
        UI.muted("  Validates declared owner paths against the repo tree.")
        return 0

    if "--validate" not in args:
        UI.error("Usage: otaman owner-paths --validate")
        return 2

    from otaman_cli.owner_paths import validate_owner_paths

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return 1

    print("  Validating owner-paths in platform.yaml...")
    findings = validate_owner_paths(root)
    if not findings:
        print("  No owner-paths configured in platform.yaml")
        return 0

    # Render with the spec-specified labels + alignment
    n_ok = sum(1 for f in findings if f.severity == "ok")
    n_warn = sum(1 for f in findings if f.severity == "warn")
    n_error = sum(1 for f in findings if f.severity == "error")

    for f in findings:
        label_map = {"ok": "[ok]   ", "warn": "[WARN] ", "error": "[ERROR]"}
        label = label_map.get(f.severity, "[?]   ")
        # Padding for visual alignment with the spec's example output
        line = f'  {label} {f.repo}: "{f.pattern}"  → {f.agent}'
        print(line)
        if f.note:
            print(f"         {f.note}")

    print()
    print(f"  Summary: {n_ok + n_warn + n_error} patterns, {n_warn} warnings, {n_error} errors")
    if n_error > 0:
        print("  Run `otaman owner-paths --validate` again after fixing platform.yaml")
        return 1
    return 0


def _cmd_review_security_gate(args: list[str]) -> int:
    """Render Hook C's security-gate-report (sghc 1.7, cli half).

    A subtarget rather than a new top-level command, the same shape as
    `validate docs` — Hook C's report belongs to the review flow, which is
    where `otaman review` already lives.

    The source is a JSON payload: plugin's `report_body` as the CI artifact
    writes it, by path or on stdin. The exit code is part of the surface —
    0 clear, 1 blocked, 2 could not be read — because a CI step that renders a
    blocking report and exits 0 has reported a success that did not happen.
    """
    from otaman_cli import security_gate_render as sgr

    if not args or args[0] in ("--help", "-h"):
        UI.error("Usage: otaman review security-gate <report.json|->")
        UI.muted("The report is plugin's `report_body` payload (sghc 1.7).")
        return sgr.CANNOT_RENDER

    source = args[0]
    loaded: sgr.Loaded | None = None
    raw = ""
    if source == "-":
        raw = sys.stdin.read()
        where = "stdin"
    else:
        path = Path(source)
        where = str(path)
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            # An unreadable report takes the SAME output path as a malformed
            # one — one shape for "the gate was not evaluated", so a reader
            # cannot learn to skim past one of them.
            loaded = sgr.Loaded(error=f"cannot read {where}: {exc}")

    if loaded is None:
        loaded = sgr.load(raw)
    UI.header("Security gate (Hook C)")
    for line in sgr.render_lines(loaded):
        print(f"  {line}" if line else "")
    code = sgr.exit_code(loaded)
    print()
    if code == sgr.CANNOT_RENDER:
        UI.error(f"The ladder's result for {where} could not be read — this is not a pass.")
    elif code == sgr.BLOCKED:
        UI.blocked("Hook C blocks this PR.")
    else:
        UI.ok("Hook C raises no blocking finding.")
    return code


def cmd_review(args: list[str]) -> int:
    """Trigger a review."""
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman review [--reviewer all|<name>]")
        UI.muted("  Observer reviews run inside a Claude Code session; this prints how.")
        return 0

    # `review security-gate <payload>` renders Hook C's own result record
    # (sghc 1.7); bare `review [...]` keeps pointing at the observer agents.
    if args and args[0] == "security-gate":
        return _cmd_review_security_gate(args[1:])

    reviewer = "all"
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--reviewer" and i + 1 < len(args):
            reviewer = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1

    UI.info("Observer reviews are designed to run inside Claude Code sessions")
    print("  where the observer agents have access to Read/Glob/Grep/Bash tools.")
    print()
    UI.action("Run in your Claude Code session:")
    UI.muted(f"/otaman:review --reviewer {reviewer}")
    if positional:
        UI.kv("Scope", " ".join(positional))
    return 0


def cmd_validate(args: list[str]) -> int:
    """Validate platform.yaml.

    ce-org-agent-bootstrap task 4.1 — accepts the CE platform.yaml shape
    by normalizing in-memory before validation (agent→owner alias; project
    inferred from parent dir; version default "1.0").  Deprecation hints
    are printed; the on-disk file is not rewritten.
    """
    # `validate docs [...]` is a subtarget (JTBD-108: no new top-level command);
    # bare `validate [platform.yaml]` keeps its existing behavior.
    if args and args[0] == "docs":
        return _cmd_validate_docs(args[1:])

    config = args[0] if args else "platform.yaml"
    config_path = Path(config)
    norm_path, hints = _normalize_ce_platform_yaml_for_validation(config_path)
    if hints:
        for h in hints:
            UI.muted(f"hint: {h}")
    try:
        result = run_script("validate-platform.py", str(norm_path))
    finally:
        if norm_path != config_path and norm_path.exists():
            try:
                norm_path.unlink()
            except OSError:
                pass
    owners_rc = _validate_repo_owners(config_path)
    observers_rc = _validate_observers_shape(config_path)
    return result.returncode or owners_rc or observers_rc


def _validate_observers_shape(config_path: Path) -> int:
    """Surface the `observers:` verdict at config-read time (observers 3.1, D5).

    Runs the SAME predicate the doctor check uses
    (:func:`otaman_cli.doctor.check_observers_shape`), for the reason
    :func:`_validate_repo_owners` runs its own: two surfaces that re-derive a
    verdict drift, and this change exists because exactly that happened between
    core's schema and plugin's hook.

    Returns 1 only for a refused SHAPE. An unemittable-kind warning is printed
    and exits 0 — it validates, and failing `validate` on it would make a
    warning indistinguishable from an error (design D4).

    An unreadable config is a silent no-op: there is nothing to check, and the
    schema validator above has already spoken about the file itself.
    """
    try:
        import yaml

        from otaman_cli.doctor import check_observers_shape

        resolved = config_path.expanduser().resolve()
        data = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
        result = check_observers_shape(data, resolved.parent)
    except Exception:  # noqa: BLE001 - unreadable config → nothing to check
        return 0

    if result["status"] == "ok":
        return 0

    for issue in result.get("issues", []):
        if result["status"] == "fail":
            UI.error(f"  {issue['message']}")
        else:
            UI.warn(f"  {issue['message']}")
        UI.muted(f"    fix: {issue['fix']}")
    if result["status"] == "fail":
        UI.error(f"OBSERVERS VALIDATION FAILED for {config_path}")
        return 1
    return 0


def _validate_repo_owners(config_path: Path) -> int:
    """ERROR on any `repos[].owner` absent from agents.yaml (identity-divergence 1.1).

    Runs the SAME predicate the doctor check uses
    (:func:`otaman_cli.doctor.check_repo_owner_registration`) so the two surfaces
    cannot drift — the schema validator in otaman-core checks the owner's SHAPE,
    this checks its REGISTRATION. Returns 1 when an unknown owner is found, else
    0; any failure to load either file is a silent no-op (nothing to check
    against), never a validation failure of its own.
    """
    try:
        import yaml
        from otaman_core.validate_message import load_known_agents

        from otaman_cli.doctor import check_repo_owner_registration

        resolved = config_path.expanduser().resolve()
        data = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
        repos = data.get("repos") or []
        root = resolved.parent
        known_agents = load_known_agents(root)
        if not known_agents:
            # config validated from outside its program root — try the real one
            fallback = find_project_root()
            if fallback is not None:
                known_agents = load_known_agents(fallback)
        result = check_repo_owner_registration(repos, known_agents)
    except Exception:  # noqa: BLE001 - unreadable config/registry → nothing to check
        return 0

    if result["status"] != "fail":
        return 0
    UI.error(f"OWNER VALIDATION FAILED for {config_path}:")
    for issue in result.get("issues", []):
        UI.error(f"  {issue['issue']}")
        UI.muted(f"    fix: {issue['fix']}")
    return 1


def _cmd_validate_docs(rest: list[str]) -> int:
    """`otaman validate docs [--fix] <targets...>` — fence-aware R1-R4 table
    lint/fix (docs-format-check 1.2).

    Safe-by-default (D2): with NO explicit targets it does nothing but print a
    usage line and exit 0 — never an implicit repo-wide sweep. Lint exits 1 on
    violations; --fix repairs in place (and never touches unfenced pipe-art).
    """
    from otaman_cli import docs_format

    align = "--align" in rest  # D3: opt-in width alignment (implies writing)
    fix = "--fix" in rest or align
    targets = [a for a in rest if not a.startswith("--")]

    if not targets:
        # D2 / JTBD-107: a mutating command with no targets is a no-op + usage.
        UI.muted("Usage: otaman validate docs [--fix] [--align] <files|folders|globs...>")
        UI.muted("  No targets given — nothing scanned (explicit targets required).")
        return 0

    files = docs_format.expand_targets(targets)
    if not files:
        UI.muted("No markdown files matched the given targets.")
        return 0

    mode = " — align" if align else (" — fix" if fix else " — lint")
    UI.header("Docs format" + mode)
    total = 0
    changed = 0
    for f in files:
        if fix:
            probs, did = docs_format.fix_path(f, align=align)
            if did:
                changed += 1
        else:
            probs = docs_format.lint_path(f)
        for ln, msg in probs:
            print(f"  {f}:{ln}: {msg}")
            total += 1

    if fix:
        UI.ok(f"Scanned {len(files)} file(s); fixed {changed}; {total} issue(s) reported")
        # --fix repairs in place; it is not the CI gate (lint is), so it exits 0
        # even if unfixable flags (unfenced pipe-art) remain — those were printed.
        return 0
    if total:
        UI.error(f"{total} issue(s) across {len(files)} file(s) — run with --fix to repair")
        return 1
    UI.ok(f"{len(files)} file(s) clean")
    return 0


def cmd_validate_messages(args: list[str]) -> int:
    """Validate bus message files."""
    # dfs 1.1 — help must win over the work. Found 2026-12-26: this verb RAN
    # instead of answering (`validate-messages --help` produced 16 lines of real output).
    # It was one of six hidden by this sweep's own skip roster: #366 pinned
    # twelve verbs as unexercisable and #376 brought six in, leaving these,
    # which I then measured directly rather than leaving named-and-unknown.
    # Read-only, so never a safety hole — the same class as `doctor --help`
    # running its 194-line scan.
    if wants_help(args):
        UI.info("Usage: otaman validate-messages")
        UI.muted("  Validates every bus message file against the shared schema.")
        return 0

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    UI.header("Bus Message Validation")

    if args:
        # Validate specific file
        result = run_script("validate-message.py", args[0])
    else:
        # Validate all active messages
        result = run_script("validate-message.py", str(root), "--all")
    return result.returncode


def cmd_compliance(args: list[str]) -> int:
    """Generate compliance report."""
    # dfs 1.1 — help must win over the work. Found 2026-12-26: this verb RAN
    # instead of answering (`compliance --help` produced 76 lines of real output).
    # It was one of six hidden by this sweep's own skip roster: #366 pinned
    # twelve verbs as unexercisable and #376 brought six in, leaving these,
    # which I then measured directly rather than leaving named-and-unknown.
    # Read-only, so never a safety hole — the same class as `doctor --help`
    # running its 194-line scan.
    if wants_help(args):
        UI.info("Usage: otaman compliance [--format markdown|json]")
        UI.muted("  Renders a compliance audit report to stdout.")
        return 0

    fmt = "markdown"
    i = 0
    while i < len(args):
        if args[i] == "--format" and i + 1 < len(args):
            fmt = args[i + 1]
            i += 2
        else:
            i += 1

    root = find_project_root()
    if not root:
        UI.error(not_in_project_message())
        return 1
    result = run_script("compliance-report.py", str(root), "--format", fmt)
    return result.returncode


def cmd_discovery_phase(args: list[str]) -> int:
    """Show discovery phase status."""
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman discovery")
        UI.muted("  Shows discovery phase status.")
        return 0

    UI.header("Otaman Discovery Phase")

    # Find presale dir
    d = Path.cwd()
    presale_dir = None
    for _ in range(10):
        new_ = d / ".otaman-presale"
        if new_.is_dir():
            presale_dir = new_
            break
        if (d / ".maestro-presale").is_dir():  # legacy: fallback for pre-rebrand presale dirs
            presale_dir = d / ".maestro-presale"  # legacy: pre-rebrand directory name
            break
        parent = d.parent
        if parent == d:
            break
        d = parent

    if not presale_dir:
        UI.error("No .otaman-presale/ (or legacy: .maestro-presale/) directory found.")
        UI.muted("Run 'otaman presale' first to initialize a pre-sale project.")
        return 1

    # Show status
    meta_path = presale_dir / "project-meta.yaml"
    if meta_path.exists():
        try:
            import yaml

            meta = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
            UI.kv("Project", f"{meta.get('project_name', '?')} ({meta.get('project_code', '?')})")
            UI.kv("Domain", meta.get("domain", "?"))
            UI.kv("Phase", meta.get("current_phase", "?"))
        except Exception:
            pass

    # Check artifacts
    checks = [
        (
            "Estimation",
            (presale_dir / "estimation").is_dir()
            and list((presale_dir / "estimation").glob("estimate-*.md")),
        ),
        ("Assumptions", (presale_dir / "assumptions.yaml").exists()),
        ("Risks", (presale_dir / "risks.yaml").exists()),
        (
            "Architecture",
            (presale_dir / "architecture").is_dir()
            and list((presale_dir / "architecture").glob("*.md")),
        ),
        ("Knowledge audit", (presale_dir / "knowledge-audit.yaml").exists()),
        (
            "Validated assumptions",
            (presale_dir / "discovery" / "validated-assumptions.yaml").exists(),
        ),
        ("Updated risks", (presale_dir / "discovery" / "updated-risks.yaml").exists()),
    ]

    UI.subheader("Discovery Artifacts:")
    for name, exists in checks:
        icon = UI.badge("OK", C.GREEN) if exists else UI.path("--")
        print(f"  [{icon}] {name}")

    UI.subheader("To manage discovery interactively:")
    UI.action(f"Use {C.GREEN}/otaman:discovery{C.RESET} in Claude Code")
    UI.muted("It will guide you through assumption validation and risk mitigation.")
    return 0


def cmd_handoff(args: list[str]) -> int:
    """Show handoff readiness."""
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman handoff")
        UI.muted("  Shows the session handoff summary.")
        return 0

    UI.header("Otaman Handoff")

    d = Path.cwd()
    presale_dir = None
    for _ in range(10):
        new_ = d / ".otaman-presale"
        if new_.is_dir():
            presale_dir = new_
            break
        if (d / ".maestro-presale").is_dir():  # legacy: fallback for pre-rebrand presale dirs
            presale_dir = d / ".maestro-presale"  # legacy: pre-rebrand directory name
            break
        parent = d.parent
        if parent == d:
            break
        d = parent

    if not presale_dir:
        UI.error("No .otaman-presale/ (or legacy: .maestro-presale/) directory found.")
        return 1

    UI.kv("Presale dir", str(presale_dir))
    has_estimation = (
        list((presale_dir / "estimation").glob("estimate-*.md"))
        if (presale_dir / "estimation").is_dir()
        else []
    )
    has_platform = (presale_dir.parent / "platform.yaml").exists()

    UI.subheader("Handoff readiness:")
    est_icon = UI.badge("OK", C.GREEN) if has_estimation else UI.path("--")
    ka_icon = (
        UI.badge("OK", C.GREEN)
        if (presale_dir / "knowledge-audit.yaml").exists()
        else UI.path("--")
    )
    py_icon = UI.badge("SKIP", C.YELLOW) if has_platform else UI.path("--")
    print(f"  [{est_icon}] Estimation document")
    print(f"  [{ka_icon}] Knowledge audit")
    print(
        f"  [{py_icon}] platform.yaml "
        f"{'(already exists)' if has_platform else '(will be generated)'}"
    )

    UI.subheader("To execute handoff:")
    UI.action(f"Use {C.GREEN}/otaman:handoff execute{C.RESET} in Claude Code")
    UI.muted("It will generate platform.yaml, create ADRs, and migrate artifacts.")
    return 0


def cmd_audit_knowledge(args: list[str]) -> int:
    """Show knowledge audit status."""
    # dfs 1.1 — `--help` must be ANSWERED. Found 2026-12-26 by replacing this
    # sweep's phrasing-bound oracle with the contract (exit 0 + help output);
    # the phrase-list version had cleared this verb.
    if wants_help(args):
        UI.info("Usage: otaman audit-knowledge")
        UI.muted("  Shows the tech-stack knowledge audit.")
        return 0

    UI.header("Otaman Knowledge Audit")

    # Check multiple locations for audit file
    for candidate in [
        ".otaman-presale/knowledge-audit.yaml",
        ".maestro-presale/knowledge-audit.yaml",  # legacy: pre-rebrand presale dir
        ".agents/knowledge-audit.yaml",
    ]:  # legacy: presale fallback
        p = Path(candidate)
        if p.exists():
            try:
                import yaml

                audit = yaml.safe_load(p.read_text(encoding="utf-8"))
                UI.kv("Audit date", audit.get("audit_date", "?"))
                UI.kv("Overall readiness", f"{audit.get('overall_readiness', '?')}%")
                print()
                for item in audit.get("items", []):
                    conf = item.get("confidence", "?")
                    icon = {
                        "high": UI.badge("OK", C.GREEN),
                        "medium": UI.badge("??", C.YELLOW),
                        "low": UI.badge("!!", C.RED),
                        "none": UI.badge("XX", C.RED),
                    }.get(conf, "??")
                    print(
                        f"  [{icon}] {item.get('tech', '?'):30s} {conf:8s} {item.get('action', '')}"
                    )
            except Exception as e:
                UI.error(f"Failed to read audit: {e}")
            return 0

    UI.muted("No knowledge audit found.")
    UI.subheader("To run the audit:")
    UI.action(f"Use {C.GREEN}/otaman:audit-knowledge{C.RESET} in Claude Code")
    UI.muted("It will assess Claude's confidence per tech stack item.")
    return 0


def cmd_gate(args: list[str]) -> int:
    """Check gate readiness for a phase transition."""
    # dfs 1.1 — help must win over the work. Found 2026-12-26: this verb RAN
    # instead of answering (`gate --help` produced 10 lines of real output).
    # It was one of six hidden by this sweep's own skip roster: #366 pinned
    # twelve verbs as unexercisable and #376 brought six in, leaving these,
    # which I then measured directly rather than leaving named-and-unknown.
    # Read-only, so never a safety hole — the same class as `doctor --help`
    # running its 194-line scan.
    if wants_help(args):
        UI.info("Usage: otaman gate [<phase>]")
        UI.muted("  Checks gate readiness for a phase transition.")
        return 0

    UI.header("Otaman Gate Check")

    root = find_project_root()
    transition = args[0] if args else None

    # Determine current phase
    for meta_loc in [
        ".otaman-presale/project-meta.yaml",
        ".maestro-presale/project-meta.yaml",  # legacy: pre-rebrand presale dir
        ".agents/project-meta.yaml",
    ]:  # legacy: presale fallback
        p = Path(meta_loc) if not root else root / meta_loc
        if p.exists():
            try:
                import yaml

                meta = yaml.safe_load(p.read_text(encoding="utf-8"))
                phase = meta.get("current_phase", "?")
                UI.kv("Current phase", phase, C.BOLD)
                if not transition:
                    # Auto-detect next transition
                    default_order = ["presale", "discovery", "development", "support"]
                    if phase in default_order:
                        idx = default_order.index(phase)
                        if idx + 1 < len(default_order):
                            next_phase = default_order[idx + 1]
                            transition = f"{phase}-to-{next_phase}"
            except Exception:
                pass
            break

    if transition:
        UI.kv("Transition", transition, C.BOLD)
    else:
        UI.error("Could not determine transition. Specify: otaman gate <from>-to-<to>")
        return 1

    UI.subheader("To run full gate validation:")
    UI.action(f"Use {C.GREEN}/otaman:gate {transition}{C.RESET} in Claude Code")
    UI.muted("It will check required artifacts, run validations, and apply domain-specific checks.")
    return 0


register(
    CommandSpec(
        name="owner-paths",
        handler=cmd_owner_paths,
        help="Validate owner-paths globs in platform.yaml",
    )
)
register(
    CommandSpec(
        name="review",
        handler=cmd_review,
        help="Observer review (CTO / security / all); `review security-gate <f>` renders Hook C",
    )
)
register(
    CommandSpec(
        name="validate", handler=cmd_validate, help="Validate platform.yaml against the schema"
    )
)
register(
    CommandSpec(
        name="validate-messages", handler=cmd_validate_messages, help="Validate bus message files"
    )
)
register(
    CommandSpec(
        name="compliance",
        handler=cmd_compliance,
        help="Generate compliance audit report (HIPAA / ISO / GDPR)",
    )
)
register(
    CommandSpec(name="discovery", handler=cmd_discovery_phase, help="Show discovery phase status")
)
register(
    CommandSpec(
        name="handoff", handler=cmd_handoff, help="Show handoff readiness (presale → development)"
    )
)
register(
    CommandSpec(
        name="audit-knowledge", handler=cmd_audit_knowledge, help="Show tech stack knowledge audit"
    )
)
register(CommandSpec(name="gate", handler=cmd_gate, help="Check phase transition readiness"))
