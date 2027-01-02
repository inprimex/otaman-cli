"""`otaman doctor` — migrated from main.py.

--org was doctor-exclusive, so its flag-loop branch and variable are
removed entirely from main() (F021/F022), same as blocked/check/complete.
cmd_doctor now parses --org (and the optional root-path positional)
itself.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from otaman_cli.commands import CommandSpec, register
from otaman_cli.identity import find_program_root, not_in_project_message
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI, C

try:
    import pwd as _pwd
except ImportError:
    # Windows has no pwd module -- `otaman doctor --org` resolves another
    # local system user's home directory, a POSIX-only concept. Handled as
    # a normal precondition-error result in _check_org_harnesses below,
    # not a crash.
    _pwd = None  # type: ignore[assignment]


def _parse_version_tuple(text: str) -> tuple[int, ...] | None:
    """Parse a version string into a tuple of ints; return None on failure.

    Strips a leading ``v`` and takes only the first whitespace-delimited token
    (handles outputs like ``v2.3.1 (Anthropic)``).  Stops at the first
    non-numeric segment so suffixes like ``-beta`` don't crash the comparison.
    """
    if not text:
        return None
    token = text.strip().split()[0] if text.strip() else ""
    if token.startswith("v") or token.startswith("V"):
        token = token[1:]
    parts: list[int] = []
    for seg in token.split("."):
        digits = ""
        had_non_digit = False
        for ch in seg:
            if ch.isdigit():
                digits += ch
            else:
                had_non_digit = True
                break
        if not digits:
            break
        parts.append(int(digits))
        if had_non_digit:
            # Stop at the first prerelease/build segment (e.g. "0-beta")
            break
    return tuple(parts) if parts else None


def _check_org_harnesses(root: Path, org_name: str) -> tuple[int, list[dict]]:
    """ce-bootstrap-harness-deps task 3.1 — verify harness binaries on an org user's PATH.

    Returns (rc, results) where rc is 0 if all harnesses pass, 1 if any fail or
    a precondition is unmet (org not declared, no system_user, no runner.harnesses).
    `results` is a list of dicts with keys: harness_id, binary, status (ok/missing/
    too_old), version, path, error.
    """
    import yaml as _yaml

    platform_yaml = root / "platform.yaml"
    if not platform_yaml.is_file():
        return 1, [{"status": "error", "error": f"platform.yaml not found at {platform_yaml}"}]

    try:
        config = _yaml.safe_load(platform_yaml.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        return 1, [{"status": "error", "error": f"failed to parse platform.yaml: {exc}"}]

    orgs = config.get("orgs") or {}
    if not isinstance(orgs, dict) or org_name not in orgs:
        return 1, [
            {
                "status": "error",
                "error": f"org '{org_name}' not declared in platform.yaml `orgs:` block",
            }
        ]
    org_entry = orgs[org_name]
    if not isinstance(org_entry, dict):
        return 1, [{"status": "error", "error": f"orgs.{org_name} must be a mapping"}]
    system_user = org_entry.get("system_user")
    if not system_user or not isinstance(system_user, str):
        return 1, [
            {
                "status": "error",
                "error": f"orgs.{org_name}.system_user is required (a Unix user name)",
            }
        ]

    # Resolve the org user's home directory via pwd (more precise than expanduser,
    # which returns the literal ~name when the user is missing).
    if _pwd is None:
        return 1, [
            {
                "status": "error",
                "error": (
                    "otaman doctor --org requires a POSIX system "
                    "(the pwd module, used to resolve another user's home "
                    "directory, is unavailable on this platform)"
                ),
            }
        ]
    try:
        org_home = Path(_pwd.getpwnam(system_user).pw_dir)
    except KeyError:
        return 1, [
            {
                "status": "error",
                "error": f"system user '{system_user}' does not exist on this host",
            }
        ]

    runner = config.get("runner") or {}
    harnesses = runner.get("harnesses") if isinstance(runner, dict) else None
    if not isinstance(harnesses, list) or not harnesses:
        return 1, [
            {
                "status": "error",
                "error": "no runner.harnesses declared in platform.yaml",
            }
        ]

    results: list[dict] = []
    all_ok = True
    for h in harnesses:
        if not isinstance(h, dict):
            continue
        hid = h.get("id") or ""
        binary = h.get("binary") or ""
        min_version = h.get("min_version")
        if not hid or not binary:
            continue

        bin_path = org_home / ".local" / "bin" / binary
        entry = {
            "harness_id": hid,
            "binary": binary,
            "path": str(bin_path),
            "min_version": min_version,
        }

        if not bin_path.exists() or not os.access(bin_path, os.X_OK):
            entry["status"] = "missing"
            all_ok = False
            results.append(entry)
            continue

        if min_version:
            try:
                proc = subprocess.run(
                    [str(bin_path), "--version"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                ver_text = (proc.stdout or proc.stderr or "").strip()
            except Exception as exc:
                entry["status"] = "version_check_failed"
                entry["error"] = str(exc)
                all_ok = False
                results.append(entry)
                continue

            actual = _parse_version_tuple(ver_text)
            required = _parse_version_tuple(str(min_version))
            entry["version"] = ver_text.splitlines()[0] if ver_text else ""
            if actual is None or required is None:
                entry["status"] = "version_unparseable"
                all_ok = False
            elif actual < required:
                entry["status"] = "too_old"
                all_ok = False
            else:
                entry["status"] = "ok"
        else:
            # No min_version pinned — presence is sufficient
            entry["status"] = "ok"

        results.append(entry)

    return (0 if all_ok else 1), results


def _print_org_harness_report(org_name: str, results: list[dict]) -> None:
    """Pretty-print the harness check results for `otaman doctor --org <name>`."""
    print()
    UI.header(f"Org Harness Check: {org_name}")
    for r in results:
        if r.get("status") == "error":
            UI.error(r.get("error", "unknown error"))
            continue
        hid = r.get("harness_id", "")
        binary = r.get("binary", "")
        status = r.get("status", "")
        version = r.get("version", "")
        if status == "ok":
            tail = f" {version}" if version else ""
            print(f"  {UI.badge('OK', C.GREEN)}  {hid}  {binary}{tail}")
        elif status == "missing":
            print(f"  {UI.badge('FAIL', C.RED)}  {hid}  {binary}  NOT FOUND")
            print(
                f"        run: sudo bash ce-bootstrap.sh --org={org_name} --install-harness={hid}"
            )
        elif status == "too_old":
            print(
                f"  {UI.badge('FAIL', C.RED)}  {hid}  {binary}  {version} "
                f"(min: {r.get('min_version')})"
            )
            print(
                f"        run: sudo bash ce-bootstrap.sh --org={org_name} --upgrade-harness={hid}"
            )
        else:
            print(f"  {UI.badge('FAIL', C.RED)}  {hid}  {binary}  {status}: {r.get('error', '')}")


def _check_repo_materialization(root: Path) -> tuple[int, list[dict]]:
    """repo-registration-materialization 1.2 — registration/materialization drift.

    For each repo registered in platform.yaml: a missing path FAILs (registered
    but never checked out); a present path missing its `.otaman` marker or
    generated `CLAUDE.local.md` rules WARNs. Both carry `otaman sync-repos` as
    the fix hint. Returns (rc, results) — rc is 1 if any repo FAILs.
    """
    import yaml as _yaml

    platform_yaml = root / "platform.yaml"
    if not platform_yaml.is_file():
        return 0, []  # no project here → nothing to check (doctor bails earlier anyway)
    try:
        config = _yaml.safe_load(platform_yaml.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - report, don't crash the whole doctor run
        return 0, [{"status": "error", "error": f"failed to parse platform.yaml: {exc}"}]

    results: list[dict] = []
    any_fail = False
    for repo in config.get("repos") or []:
        if not isinstance(repo, dict):
            continue
        rel = repo.get("path") or ""
        if not rel:
            continue
        name = repo.get("name") or rel
        repo_dir = (root / rel).resolve()
        if not repo_dir.is_dir():
            any_fail = True
            results.append({"name": name, "path": rel, "status": "missing"})
            continue
        missing_artifacts = [
            a for a in (".otaman", "CLAUDE.local.md") if not (repo_dir / a).is_file()
        ]
        if missing_artifacts:
            # Checked FIRST, deliberately: a bare directory was never checked
            # out, and `sync-repos` is the fix. Reporting "not a git repo" for
            # it would send the reader chasing `git init` instead.
            results.append(
                {
                    "name": name,
                    "path": rel,
                    "status": "unmaterialized",
                    "missing": missing_artifacts,
                }
            )
            continue

        # A directory carrying both markers is indistinguishable from a real
        # checkout, which is how four of five haulops repos sat unversioned for
        # three weeks while doctor printed OK for each (deploy-agent
        # 20260921T191148). One of them had taken ~36K of agent work by then.
        versioned = _version_controlled(repo_dir)
        if versioned is True:
            entry: dict = {"name": name, "path": rel, "status": "ok"}
        elif versioned is None:
            # Not a pass and not a failure: the check did not run. Surfaced as
            # its own status so nobody reads a silent OK off a read that failed.
            any_fail = True
            entry = {"name": name, "path": rel, "status": "unverifiable"}
        else:
            any_fail = True
            entry = {"name": name, "path": rel, "status": "not-a-git-repo"}

        # Advisory, never a verdict: a local-only repo is a legitimate choice,
        # but without a remote there is no clone, no push, and no recovery on
        # another machine — and `sync-repos` can never help it.
        if not (repo.get("remote") or "").strip():
            entry["no_remote"] = True
        results.append(entry)
    return (1 if any_fail else 0), results


def _version_controlled(repo_dir: Path) -> bool | None:
    """Is *repo_dir* under git — itself, or via an ancestor checkout?

    Tri-state: True / False / **None when the walk could not complete**. The
    third is not pedantry. This check exists because four of five haulops repos
    sat unversioned for three weeks while doctor printed OK for each, and an
    unreadable path used to return True — reporting a repo as version-controlled
    on the strength of a read that failed, which is that same incident with a
    different cause.

    Found by auditing my own gates after spec-agent reported the identical
    fail-open-on-unreadable-input class in plugin's dispatch gate
    (20260930T084339).

    `.git` is accepted as a FILE as well as a directory: worktrees and
    submodules spell it `gitdir: …`, and an `is_dir()` test would report every
    worktree-based checkout as unversioned.

    The ancestor walk exists so a repo nested inside a parent checkout is not
    flagged. Its work genuinely is under version control — by the parent — and
    the thing being detected here is unprotected work, not a missing `.git` in
    one exact location.
    """
    try:
        for candidate in (repo_dir, *repo_dir.parents):
            if (candidate / ".git").exists():
                return True
    except OSError:
        return None  # cannot tell — the caller must not render this as OK
    return False


def _print_repo_materialization_report(results: list[dict]) -> None:
    """Pretty-print the repo-materialization check (1.2)."""
    if not results:
        return
    print()
    UI.header("Repo Materialization")
    hint = "otaman sync-repos"
    for r in results:
        if r.get("status") == "error":
            UI.error(r.get("error", "unknown error"))
            continue
        name = r.get("name", "")
        path = r.get("path", "")
        status = r.get("status", "")
        if status == "ok":
            print(f"  {UI.badge('OK', C.GREEN)}  {name}  ({path})")
        elif status == "missing":
            print(f"  {UI.badge('FAIL', C.RED)}  {name}  registered path absent: {path}")
            print(f"        fix: {hint}")
        elif status == "unmaterialized":
            missing = ", ".join(r.get("missing", []))
            print(f"  {UI.badge('WARN', C.YELLOW)}  {name}  present but missing: {missing}")
            print(f"        fix: {hint}")
        elif status == "unverifiable":
            # The check did not run. Rendered as its own line, never as OK: a
            # silent pass off a failed read is how four haulops repos sat
            # unversioned for three weeks.
            print(f"  {UI.badge('FAIL', C.RED)}  {name}  could not verify version control: {path}")
            print("        the path could not be walked — this is NOT a pass")
            print(f"        fix: check permissions on {path} and its parents, then re-run")
        elif status == "not-a-git-repo":
            print(f"  {UI.badge('FAIL', C.RED)}  {name}  not a git repository: {path}")
            print("        work dispatched here has no history and no recovery")
            print(f"        fix: git init {path}  (then commit, and set a remote)")
        if r.get("no_remote") and status in {"ok", "not-a-git-repo"}:
            print(f"        note: no remote declared — no push, no recovery, {hint} cannot help")


def _check_roster_sync(root: Path) -> tuple[int, list[dict]]:
    """console-roster-verification 1.2 — two-roster drift.

    Flags enrolled fingerprints (tenant ``/etc/otaman/human-roster.yaml``)
    whose ``roster_id`` has no matching platform.yaml ``human-roster`` entry —
    i.e. enrolled-but-unverifiable. WARN-only (rc stays 0); returns the drift
    rows. Absent tenant store (CE/self-serve) → no rows.
    """
    try:
        from otaman_cli.console.identity import roster_drift

        return 0, roster_drift(root)
    except Exception as exc:  # noqa: BLE001 - never crash the whole doctor run
        return 0, [{"status": "error", "error": f"roster-sync check failed: {exc}"}]


def _check_identity_chain(root: Path) -> list[str]:
    """identity-chain-preflight 1.1 — proactive check of the human-identity chain
    prerequisites, independent of enrollment-store contents (the reactive Roster
    Sync above says nothing on an empty store). Returns warning strings."""
    try:
        from otaman_cli.identity_preflight import identity_chain_preflight

        return identity_chain_preflight()
    except Exception:  # noqa: BLE001 - never crash the doctor run
        return []


def _print_identity_chain_report(warnings: list[str]) -> None:
    """Pretty-print identity-chain preflight warnings; nothing when the chain
    looks wired."""
    if not warnings:
        return
    print()
    UI.header("Identity Chain (preflight)")
    for w in warnings:
        print(f"  {UI.badge('WARN', C.YELLOW)}  {w}")


def _print_roster_sync_report(drift: list[dict]) -> None:
    """Pretty-print roster drift (1.2); nothing when in sync."""
    if not drift:
        return
    print()
    UI.header("Roster Sync")
    for d in drift:
        if d.get("status") == "error":
            UI.error(d.get("error", "unknown error"))
            continue
        rid = d.get("roster_id", "")
        fp = d.get("fingerprint", "")
        fp_tail = f"  [fingerprint {fp[:16]}…]" if fp else ""
        print(
            f"  {UI.badge('WARN', C.YELLOW)}  enrolled '{rid}' is unverifiable: "
            f"no platform.yaml human-roster entry{fp_tail}"
        )
        print(
            f"        fix: add `- name: {rid}` to platform.yaml human-roster "
            "(or remove the enrollment)"
        )


def _hitl_configured() -> bool:
    """True when any human is enrolled in a HITL confirmation adapter."""
    try:
        from otaman_cli.hitl.config import load_hitl_config

        return bool(load_hitl_config().get("enrollment"))
    except Exception:  # noqa: BLE001 - best-effort signal, never crash doctor
        return False


def _has_pending_proposals(root: Path) -> bool:
    """True if any un-acked spec-change-request sits in the bus (same detection
    as `otaman approve`)."""
    import re

    try:
        import yaml

        from otaman_cli.bus_paths import _resolve_bus_paths

        active_dir, acks_dir = _resolve_bus_paths(root)
    except Exception:  # noqa: BLE001
        return False
    if not active_dir.is_dir():
        return False
    for f in active_dir.glob("*.md"):
        try:
            m = re.match(r"^---\n(.+?)\n---", f.read_text(encoding="utf-8")[:8192], re.DOTALL)
            if not m:
                continue
            fm = yaml.safe_load(m.group(1))
            if not isinstance(fm, dict) or fm.get("type") != "spec-change-request":
                continue
            # Retired covers the lifecycle-resolved case too, so an archived
            # change stops reporting a pending proposal (dispatch-idempotency 3.1).
            from otaman_cli.retired_requests import retirement_of

            if retirement_of(acks_dir, f.stem) is None:
                return True
        except Exception:  # noqa: BLE001 - a malformed file is not a pending proposal
            continue
    return False


def _check_approver_config(root: Path) -> tuple[int, list[dict]]:
    """hitl-default-approver 1.2/2.x — the missing-approver ERROR, surfaced.

    Calls core's ``check_approver_config`` UNCONDITIONALLY: ``load_human_roster``
    returns ``[]`` for an absent/empty roster, and an empty roster while the
    approval path is live (HITL adapters configured OR pending proposals) is an
    ERROR. This must NOT short-circuit on "no roster" — that absent-roster state
    is exactly deploy's opt-out tenant, where the ERROR has to appear.
    """
    try:
        from otaman_core.human_roster import check_approver_config, load_human_roster
    except Exception:  # noqa: BLE001 - core primitive unavailable → skip
        return 0, []
    try:
        roster = load_human_roster(root / "platform.yaml")
    except Exception:  # noqa: BLE001 - unreadable/malformed roster → treat as empty
        roster = []
    findings = check_approver_config(
        roster,
        hitl_configured=_hitl_configured(),
        pending_proposals=_has_pending_proposals(root),
    )
    results = [{"level": f.level, "message": f.message} for f in findings]
    return (1 if any(f.level == "error" for f in findings) else 0), results


def _print_approver_config_report(findings: list[dict]) -> None:
    """Pretty-print approver-coverage findings (nothing when the path is fine)."""
    if not findings:
        return
    print()
    UI.header("Approver Coverage")
    for f in findings:
        badge = UI.badge("FAIL", C.RED) if f.get("level") == "error" else UI.badge("WARN", C.YELLOW)
        print(f"  {badge}  {f.get('message', '')}")


def _check_plugin_wiring(root: Path) -> list[dict]:
    """ce-bootstrap-plugin-wiring 1.2 — WARN when the vendored plugin tree is
    present but not wired to ``runner.agent_bootstrap.plugin_dir`` (core PR #41).

    Mirrors :func:`_check_approver_config`: the WARN only reaches users once
    ``otaman doctor`` calls the core primitive. WARN-only — never changes the
    exit code (gate 2.1 needs this surfaced end-to-end).
    """
    try:
        from otaman_core.plugin_wiring import resolve_plugin_wiring
    except Exception:  # noqa: BLE001 - core primitive unavailable → skip
        return []
    try:
        import yaml

        config = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - absent/unreadable platform.yaml → nothing to check
        return []
    if not isinstance(config, dict):
        return []
    try:
        findings = resolve_plugin_wiring(config, home=Path.home(), platform_dir=root)
    except Exception:  # noqa: BLE001 - resolution is best-effort
        return []
    return [{"level": f.level, "message": f.message} for f in findings]


def _print_plugin_wiring_report(findings: list[dict]) -> None:
    """Pretty-print plugin-wiring WARNs (nothing when the tree is wired/absent)."""
    if not findings:
        return
    print()
    UI.header("Plugin Wiring")
    for f in findings:
        print(f"  {UI.badge('WARN', C.YELLOW)}  {f.get('message', '')}")


def _check_spec_lifecycle(root: Path) -> dict:
    """SLE 2.1 / D3 — the doctor half of the spec-lifecycle surface.

    Shares ONE derivation with ``otaman spec status`` + the console view
    (:func:`otaman_cli.lifecycle.derive_lifecycle`). Reports the stalled buckets
    (approved-but-unauthored / complete-but-unarchived — WARN day 1, ERROR day 3)
    and the month's ratification count. WARN-only here — never changes doctor's
    exit code; block-mode ENFORCEMENT is the gates' job (SLE 2.2).
    """
    out: dict = {"stalled": [], "ratifications": 0, "available": False}
    try:
        from datetime import datetime, timezone

        from otaman_core.spec_lifecycle import ratifications_in_month

        from otaman_cli.lifecycle import derive_lifecycle
    except Exception:  # noqa: BLE001 - core primitive unavailable → skip section
        return out
    try:
        import yaml

        config = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - absent/unreadable platform.yaml → nothing to check
        return out
    if not isinstance(config, dict):
        return out

    from otaman_cli.bus_paths import _resolve_bus_paths

    specs = config.get("specs") if isinstance(config.get("specs"), dict) else {}
    changes_dir = None
    if specs.get("path"):
        cand = (root / specs["path"] / "openspec" / "changes").resolve()
        changes_dir = cand if cand.is_dir() else None
    active, _ = _resolve_bus_paths(root)
    active = active if active.is_dir() else None

    now = datetime.now(timezone.utc)
    try:
        from otaman_cli.commands.spec import _load_policy

        rows = derive_lifecycle(
            changes_dir=changes_dir,
            bus_active_dir=active,
            now=now,
            policy=_load_policy(root, "dispatch"),
        )
    except Exception:  # noqa: BLE001 - derivation is best-effort in doctor
        return out
    out["available"] = True
    out["stalled"] = [
        {
            "level": "error" if r.severity == "error" else "warn",
            "message": f"{r.change}: {r.state} for {r.age} — next: {r.next_actor}",
        }
        for r in rows
        if r.severity in ("warn", "error")
    ]
    try:
        from otaman_cli.commands.spec import _collect_ratifications

        out["ratifications"] = ratifications_in_month(
            _collect_ratifications(changes_dir), year=now.year, month=now.month
        )
    except Exception:  # noqa: BLE001 - count is best-effort
        pass
    return out


def _print_spec_lifecycle_report(result: dict) -> None:
    """Pretty-print the spec-lifecycle section (nothing when unavailable + clean)."""
    if not result.get("available"):
        return
    stalled = result.get("stalled", [])
    ratifications = result.get("ratifications", 0)
    if not stalled and not ratifications:
        return  # all clear, no ratifications to flag → stay quiet
    print()
    UI.header("Spec Lifecycle")
    for f in stalled:
        badge = UI.badge("FAIL", C.RED) if f["level"] == "error" else UI.badge("WARN", C.YELLOW)
        print(f"  {badge}  {f['message']}")
    if ratifications:
        print(f"  ratifications this month: {ratifications} (a rising count is a process alarm)")


def _print_unfinished_upgrade() -> None:
    """one-command-upgrade 3.2: an interrupted upgrade is not forgotten."""
    from otaman_cli.upgrading import saved

    record = saved.unfinished(Path.home() / ".otaman" / "upgrade")
    if record is None:
        return
    print()
    UI.header("Upgrade")
    print(f"  {UI.badge('WARN', C.YELLOW)}  {saved.describe_unfinished(record)}")


def _check_outcome_link(root: Path) -> dict:
    """outcome-id-key-and-enforcement 3.1: what each live change's outcome lacks.

    ``not_ready`` is reported and refuses nothing; ``refused`` is what the merge,
    dispatch and archive gates refuse. Core decides both.
    """
    out: dict = {"not_ready": [], "refused": [], "unchecked": [], "disagree": []}
    try:
        from otaman_core.spec_lifecycle import (
            check_outcome_link,
            openspec_is_unreadable,
            read_openspec,
        )

        from otaman_cli.commands.spec import _specs_changes_dir
    except ImportError:  # a core without the check: nothing asks for the link
        return out
    changes = _specs_changes_dir(root)
    if changes is None:
        return out
    for change in sorted(p for p in changes.iterdir() if p.is_dir() and p.name != "archive"):
        marker = change / ".openspec.yaml"
        if openspec_is_unreadable(marker):
            out["unchecked"].append(f"{change.name}: .openspec.yaml does not parse")
            continue
        check = check_outcome_link(read_openspec(marker), program_root=root)
        line = f"{change.name}: {check.message}"
        if check.status == "not-ready":
            out["not_ready"].append(line)
        elif check.refuses:
            # The section title already says "no usable outcome-id".
            out["refused"].append(change.name if check.status == "missing" else line)
        elif check.status == "not-checked":
            out["unchecked"].append(line)
        if check.disagreement:
            out["disagree"].append(f"{change.name}: {check.disagreement}")
    return out


def _print_outcome_link_report(result: dict) -> None:
    sections = (
        ("not_ready", "outcome not ready (reported, not refused)"),
        ("refused", "no usable outcome-id (merge, dispatch and archive refuse)"),
        ("unchecked", "outcome NOT checked"),
        ("disagree", "outcome-id and outcome differ"),
    )
    if not any(result.get(key) for key, _ in sections):
        return
    print()
    UI.header("Outcome Links")
    for key, title in sections:
        if rows := result.get(key):
            print(f"  {UI.badge('WARN', C.YELLOW)}  {len(rows)} change(s): {title}")
            for row in rows:
                print(f"      {row}")


#: Waiver groups printed before the section points at the file instead.
_WAIVER_ROWS = 10


def _check_gate_waivers(root: Path) -> list[dict]:
    """Recorded gate waivers, one row per (change, gate, violation), newest first.

    The spec's self-waive scenario: a waiver is printed at the gate AND surfaced
    here. Read from the audit trail alone, so a change since archived or approved
    still shows that it once passed unapproved.
    """
    from otaman_cli.gate_audit import read_waivers

    try:
        entries = read_waivers(root)
    except (OSError, UnicodeDecodeError) as exc:
        return [{"error": f"cannot read .agents/audit/gate-waivers.jsonl: {exc}"}]
    rows: dict[tuple[str, str, str], dict] = {}
    for entry in entries:
        key = tuple(str(entry.get(k) or "?") for k in ("change", "action", "violation"))
        row = rows.setdefault(
            key, {"change": key[0], "action": key[1], "violation": key[2], "count": 0, "at": ""}
        )
        row["count"] += 1
        if str(entry.get("at") or "") >= row["at"]:
            row["at"] = str(entry.get("at") or "")
            row["actor"] = str(entry.get("actor") or "?")
    return sorted(rows.values(), key=lambda r: r["at"], reverse=True)


def _print_gate_waiver_report(rows: list[dict]) -> None:
    """Print the waivers; nothing when none are recorded."""
    if not rows:
        return
    print()
    UI.header("Gate Waivers")
    for row in rows[:_WAIVER_ROWS]:
        if "error" in row:
            print(f"  {UI.badge('WARN', C.YELLOW)}  {row['error']}")
            continue
        times = f" x{row['count']}" if row["count"] > 1 else ""
        print(
            f"  {UI.badge('WARN', C.YELLOW)}  {row['change']}: {row['action']} gate waived{times} "
            f"— {row['violation']} (last by {row.get('actor', '?')}, {row['at'][:10] or '?'})"
        )
    if len(rows) > _WAIVER_ROWS:
        print(f"  ... and {len(rows) - _WAIVER_ROWS} more")
    print("  full record: .agents/audit/gate-waivers.jsonl")


def _check_outcome_verification(root: Path) -> dict:
    """outcome-verification-field 1.2 — at process.level=verified only, WARN on Done
    outcomes lacking the ``verification`` field. Lower levels stay untaxed.

    Reads the RAW outcomes registry (forward-compatible: the schema field itself is
    cofounder-agent's 1.1). WARN-only — never changes doctor's exit code.
    """
    out: dict = {"applicable": False, "missing": []}
    try:
        import yaml
        from otaman_core.spec_lifecycle import resolve_spec_policy
    except Exception:  # noqa: BLE001 - core primitive unavailable → skip
        return out
    try:
        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - absent/unreadable platform.yaml → skip
        return out
    if not isinstance(cfg, dict):
        return out
    policy = resolve_spec_policy(None, cfg.get("spec_policy"))
    if policy.process_level != "verified":
        return out  # the lint fires ONLY at the verified level (lower levels untaxed)
    out["applicable"] = True
    try:
        from otaman_cli.registries import access
        from otaman_cli.registries.loader import resolve_registry_path

        core = access.contract()
        path = resolve_registry_path(root, "outcomes")
        if path is None or core is None or not path.is_file():
            return out
        raw = core.load_register(path, records_key="outcomes").data or {}
    except Exception:  # noqa: BLE001 - registry absent/unreadable → nothing to lint
        return out
    outcomes = raw.get("outcomes") if isinstance(raw, dict) else None
    if not isinstance(outcomes, list):
        return out
    out["missing"] = [
        o.get("id", "?")
        for o in outcomes
        if isinstance(o, dict) and o.get("status") == "Done" and not o.get("verification")
    ]
    return out


def _print_outcome_verification_report(result: dict) -> None:
    """WARN on verified-level Done outcomes lacking verification (nothing otherwise)."""
    missing = result.get("missing", [])
    if not result.get("applicable") or not missing:
        return
    print()
    UI.header("Outcome Verification")
    for oid in missing:
        print(f"  {UI.badge('WARN', C.YELLOW)}  {oid}: Done but missing the `verification` field")
    print("  (process.level=verified: Done outcomes must record how they were verified)")


def _check_docs_format(root: Path) -> dict:
    """docs-format-check 1.3 — advisory count of markdown files with table
    violations across the platform.yaml ``docs-format`` include/exclude globs.

    Doctor NEVER fixes — it counts and points at ``otaman validate docs --fix``.
    Advisory only (never changes the exit code).
    """
    out: dict = {"files_with_issues": 0, "total_issues": 0}
    try:
        from otaman_cli import docs_format
    except Exception:  # noqa: BLE001 - module unavailable → skip section
        return out
    try:
        include, exclude = docs_format.load_docs_format_config(root)
        files = docs_format.scan_configured(root, include, exclude)
    except Exception:  # noqa: BLE001 - config/scan best-effort
        return out
    for f in files:
        probs = docs_format.lint_path(f)
        if probs:
            out["files_with_issues"] += 1
            out["total_issues"] += len(probs)
    return out


def _print_docs_format_report(result: dict) -> None:
    """Advisory docs-format row (quiet when everything is clean)."""
    n_files = result.get("files_with_issues", 0)
    if not n_files:
        return
    print()
    UI.header("Docs Format")
    print(
        f"  {UI.badge('WARN', C.YELLOW)}  {n_files} file(s) with "
        f"{result.get('total_issues', 0)} table issue(s)"
    )
    print("  Fix: otaman validate docs --fix <files|folders>  (doctor never modifies files)")


def _check_local_ownership(*, deep: bool = False) -> dict:
    """tenant-local-ownership-doctor 1.1 — verify the tenant's ~/.local (top,
    bin, venv roots) is owned by the tenant's own OS user. Foreign ownership
    breaks uv self-install + runner self-upgrade. Detection only — never chowns.

    Fast by default (a handful of stats); ``deep`` walks the whole tree and counts
    foreign-owned files GROUPED BY OWNER (the cross-tenant contamination case).
    POSIX-only (ownership is a POSIX concept)."""
    out: dict = {"applicable": False, "foreign": [], "scan": None}
    if os.name != "posix":
        return out
    import pwd

    home = Path.home()
    local = home / ".local"
    if not local.is_dir():
        return out
    out["applicable"] = True
    me = os.getuid()

    def _owner(uid: int) -> str:
        try:
            return pwd.getpwuid(uid).pw_name
        except (KeyError, OSError):
            return f"uid:{uid}"

    # Fast pass: ~/.local, ~/.local/bin, and venv roots (shallow pyvenv.cfg scan).
    targets = [local, local / "bin"]
    targets += [c.parent for c in local.glob("*/pyvenv.cfg")]
    targets += [c.parent for c in local.glob("*/*/pyvenv.cfg")]
    seen: set = set()
    for p in targets:
        if p in seen or not p.exists():
            continue
        seen.add(p)
        try:
            uid = p.stat().st_uid
        except OSError:
            continue
        if uid != me:
            out["foreign"].append({"path": str(p), "owner": _owner(uid)})

    if deep:
        counts: dict[int, int] = {}
        for dirpath, dirnames, filenames in os.walk(local):
            for name in (*filenames, *dirnames):
                try:
                    uid = os.lstat(os.path.join(dirpath, name)).st_uid
                except OSError:
                    continue
                if uid != me:
                    counts[uid] = counts.get(uid, 0) + 1
        out["scan"] = {_owner(uid): n for uid, n in sorted(counts.items(), key=lambda kv: -kv[1])}
    return out


def _print_local_ownership_report(result: dict, *, deep: bool = False) -> None:
    """~/.local ownership row: OK when self-owned (no noise), ERROR naming foreign
    owners + remediation pointer; deep scan prints per-owner foreign counts."""
    if not result.get("applicable"):
        return
    print()
    UI.header("Local Ownership (~/.local)")
    foreign = result.get("foreign", [])
    if foreign:
        for f in foreign:
            print(f"  {UI.badge('FAIL', C.RED)}  {f['path']} owned by {f['owner']} (not you)")
        print("  Remediation (run as root): sudo chown -R $(id -un) ~/.local")
    else:
        print(f"  {UI.badge('OK', C.GREEN)}  ~/.local is self-owned")
    if deep:
        scan = result.get("scan") or {}
        if scan:
            print("  Deep scan — foreign-owned files by owner:")
            for owner, n in scan.items():
                print(f"    {UI.badge('FAIL', C.RED)}  {owner}: {n} file(s)")
        else:
            print("  Deep scan: no foreign-owned files")


def _check_tenant_consistency() -> dict:
    """scan-init-edition-backfill 1.2 — compare runner:/terminal: across the
    tenant's registered program platforms.

    otaman-runner derives its bootstrap ONCE from the alphabetically-first
    registered platform (the PRIMARY) and applies it tenant-wide, so a program
    whose runner:/terminal: diverges from — or is missing versus — the primary
    can regress every program's sessions. This surfaces that hazard before it
    bites. WARN-only (detection); returns the primary name + divergent programs.
    """
    out: dict = {"applicable": False, "primary": None, "divergent": [], "total": 0}
    try:
        import yaml

        from otaman_cli._runner_registry import platforms_list

        entries = [e for e in platforms_list() if e.get("state") == "ok"]
    except Exception:  # noqa: BLE001 - registry absent/unreadable → not applicable
        return out
    if len(entries) < 2:
        return out  # nothing tenant-wide to compare
    out["applicable"] = True
    out["total"] = len(entries)

    def _load(path) -> dict:
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
        return data if isinstance(data, dict) else {}

    def _canon(block) -> str:
        return yaml.safe_dump(block, sort_keys=True) if block else ""

    primary = entries[0]  # alphabetical-first == the runner's primary
    out["primary"] = primary["name"]
    primary_doc = _load(primary["target"])
    for entry in entries[1:]:
        doc = _load(entry["target"])
        issues: list[str] = []
        for section in ("runner", "terminal"):
            if section not in doc or not doc.get(section):
                issues.append(f"{section}: missing")
            elif _canon(doc.get(section)) != _canon(primary_doc.get(section)):
                issues.append(f"{section}: differs from primary")
        if issues:
            out["divergent"].append({"name": entry["name"], "issues": issues})
    return out


def _print_tenant_consistency_report(result: dict) -> None:
    """Tenant-wide runner/terminal consistency row. WARN names divergent
    programs AND the primary the runner currently treats as authoritative."""
    if not result.get("applicable"):
        return
    print()
    UI.header("Tenant Runner/Terminal Consistency")
    primary = result.get("primary")
    divergent = result.get("divergent", [])
    if not divergent:
        print(
            f"  {UI.badge('OK', C.GREEN)}  runner:/terminal: consistent across "
            f"{result.get('total', 0)} registered programs (primary: {primary})"
        )
        return
    print(
        f"  {UI.badge('WARN', C.YELLOW)}  runner applies '{primary}' tenant-wide "
        f"(alphabetically-first registered platform); these programs diverge:"
    )
    for d in divergent:
        print(f"    {UI.badge('WARN', C.YELLOW)}  {d['name']}: {', '.join(d['issues'])}")
    print(
        "  Reconcile with `otaman init --update` in each divergent program "
        "(backfills/aligns from the org primary)."
    )


def _check_strategy_repo(root: Path) -> dict:
    """team-mode Phase A 1.1 — a program actually using the registries (spec
    policy process.level >= solutions) MUST configure
    ``program.registries.strategy_repo``; a missing/unresolvable key is a loud
    ERROR, never a silently-guessed repo (find_business_repo is retired).
    Detection only. Lower levels (spec-first) don't use registries → skipped."""
    out: dict = {"applicable": False, "ok": False, "detail": ""}
    try:
        import yaml
        from otaman_core.spec_lifecycle import resolve_spec_policy

        from otaman_cli.registries.loader import strategy_repo

        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
        if not isinstance(cfg, dict):
            return out
        level = resolve_spec_policy(None, cfg.get("spec_policy")).process_level
        if level not in ("solutions", "outcomes", "verified"):
            return out  # registries not in use at this level
        out["applicable"] = True
        home = strategy_repo(root)
        if home is None:
            out["detail"] = "program.registries.strategy_repo is not set (or names an unknown repo)"
            return out
        out["ok"] = True
        out["detail"] = str(home)
    except Exception:  # noqa: BLE001 - absent/broken core or config → not applicable
        return out
    return out


def _print_strategy_repo_report(result: dict) -> None:
    """Registry-home row: OK naming the resolved repo, else a loud ERROR + fix."""
    if not result.get("applicable"):
        return
    print()
    UI.header("Registry Home (program.registries.strategy_repo)")
    if result.get("ok"):
        print(f"  {UI.badge('OK', C.GREEN)}  {result['detail']}")
    else:
        print(f"  {UI.badge('ERROR', C.RED)}  {result['detail']}")
        print("  Set `program.registries.strategy_repo: <repo-name>` in platform.yaml —")
        print("  the repo holding outcomes.yaml/solutions.yaml. No repo is guessed.")


def _check_registry_loadability(root: Path) -> dict:
    """The resolved outcomes registry must actually LOAD, not just exist. When the
    outcomes process is enabled and the file resolves but fails schema validation,
    the console tree silently degrades to changes-only — so doctor must FAIL loudly
    here (cofounder-agent's Roman requirement; kin to the silent-approval-loss
    lesson). A missing/unresolved file is the Registry-Home check's job, not this
    one; this check is only about a present-but-unloadable file. Detection only."""
    out: dict = {"applicable": False, "ok": False, "detail": ""}
    try:
        from otaman_cli.registries.loader import resolve_registry_path
        from otaman_cli.registries.platform_ext import load_program_extensions

        ext = load_program_extensions(root / "platform.yaml")
        if not getattr(ext.processes.outcomes, "enabled", False):
            return out
        op = resolve_registry_path(root, "outcomes")
        if not (op and op.is_file()):
            return out  # absent/unresolved → Registry Home check owns that
        out["applicable"] = True

        from otaman_cli.registries.outcomes import load_outcomes

        try:
            reg = load_outcomes(op)
        except Exception as exc:  # noqa: BLE001 - any load/validation failure
            n = None
            try:
                n = len(exc.errors())  # pydantic ValidationError → error count
            except Exception:  # noqa: BLE001
                pass
            if n is not None:
                reason = f"{n} schema error(s)"
            else:
                first = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
                reason = first[:160] or exc.__class__.__name__
            out["detail"] = f"{op.name} exists but fails validation ({reason})"
            return out
        out["ok"] = True
        out["detail"] = f"{op} ({len(reg.outcomes)} outcomes)"
    except Exception:  # noqa: BLE001 - absent/broken registries stack → not applicable
        return out
    return out


def _print_registry_loadability_report(result: dict) -> None:
    """Outcomes-loadability row: OK with the count, else a loud ERROR + the fix."""
    if not result.get("applicable"):
        return
    print()
    UI.header("Outcomes Registry (loadability)")
    if result.get("ok"):
        print(f"  {UI.badge('OK', C.GREEN)}  {result['detail']}")
    else:
        print(f"  {UI.badge('ERROR', C.RED)}  {result['detail']}")
        print("  The file resolves but does not validate — the console tree silently")
        print("  falls back to changes-only. Run `otaman outcome list` for the error.")


#: The canonical pre-register solutioning marker (program-strategy-cofounder-
#: registries): ``SOLUTION: spec-direct (<change-name>)`` in product-notes.
#: Detection deliberately does NOT parse the parenthesized change name — live
#: markers nest parens, e.g. `spec-direct (hitl-adapters (approved 2026-09-01
#: batch))`, and a name-parsing regex would mis-read them. Presence of the
#: marker is what clears the lint; the name is documentation for humans.
_SPEC_DIRECT_MARKER = re.compile(r"SOLUTION:\s*spec-direct", re.IGNORECASE)

#: The R1 alternative disposition: the solution is described in the outcome itself.
_INLINE_SOLUTION_NOTE = re.compile(r"solution\s+inline", re.IGNORECASE)


def _check_solution_disposition(root: Path) -> dict:
    """spec-direct-disposition 1.1 — Approved outcomes with NO solution disposition.

    Twenty Approved outcomes were solutioned through spec changes before the
    solutions register existed, so "Approved with no linked solution" conflated
    two very different things and the lint number was noise. With the canonical
    ``SOLUTION: spec-direct (<change>)`` marker applied, the count becomes a true
    signal: an outcome here has no linked solution, no spec-direct marker, and no
    R1 'solution inline' note.

    A linked solution must be a LIVE one — an outcome whose only solutions are
    Discarded is genuinely unsolutioned, and counting it as solutioned would put
    the noise straight back into the number.

    REPORT, not a failure: the expected members are research-stage outcomes
    awaiting spikes (absent by design), so this must not fail the exit code —
    doctor would then be permanently red on a healthy program.
    """
    out: dict = {
        "applicable": False,
        "unsolutioned": [],
        "approved": 0,
        "linked": 0,
        "spec_direct": 0,
        "inline": 0,
    }
    try:
        from otaman_cli.registries import access
        from otaman_cli.registries.loader import resolve_registry_path
        from otaman_cli.registries.platform_ext import load_program_extensions

        ext = load_program_extensions(root / "platform.yaml")
        if not getattr(ext.processes.outcomes, "enabled", False):
            return out
        core = access.contract()
        op = resolve_registry_path(root, "outcomes")
        if not (op and op.is_file()) or core is None:
            return out  # absent/unresolved → the Registry Home check owns that
        outcomes = (core.load_register(op, records_key="outcomes").data or {}).get("outcomes") or []
        if not isinstance(outcomes, list):
            return out
        out["applicable"] = True

        # outcome-ids carrying at least one NON-discarded solution
        live_linked: set[str] = set()
        sp = resolve_registry_path(root, "solutions")
        if sp and sp.is_file():
            srecs = (core.load_register(sp, records_key="solutions").data or {}).get("solutions")
            for s in srecs or []:
                if not isinstance(s, dict):
                    continue
                if str(s.get("status") or "").strip().lower() == "discarded":
                    continue
                oid = s.get("outcome-id")
                if oid:
                    live_linked.add(str(oid))

        for o in outcomes:
            if not isinstance(o, dict) or str(o.get("status") or "").strip() != "Approved":
                continue
            out["approved"] += 1
            oid = str(o.get("id") or "")
            notes = str(o.get("product-notes") or "")
            if oid in live_linked:
                out["linked"] += 1
            elif _SPEC_DIRECT_MARKER.search(notes):
                out["spec_direct"] += 1
            elif _INLINE_SOLUTION_NOTE.search(notes):
                out["inline"] += 1
            else:
                out["unsolutioned"].append(oid or "(unnamed outcome)")
    except Exception:  # noqa: BLE001 - absent/broken registries stack → not applicable
        out["applicable"] = False
        return out
    return out


def _print_solution_disposition_report(result: dict) -> None:
    """The unsolutioned count with its breakdown, so the number is interpretable."""
    if not result.get("applicable"):
        return
    print()
    UI.header("Approved Outcomes (solution disposition)")
    unsolutioned = result.get("unsolutioned") or []
    breakdown = (
        f"{result['approved']} approved — {result['linked']} with a live solution, "
        f"{result['spec_direct']} spec-direct, {result['inline']} inline, "
        f"{len(unsolutioned)} unsolutioned"
    )
    if not unsolutioned:
        print(f"  {UI.badge('OK', C.GREEN)}  {breakdown}")
        return
    print(f"  {UI.badge('INFO', C.YELLOW)}  {breakdown}")
    for oid in unsolutioned:
        UI.bullet(oid)
    print("  No linked solution, no `SOLUTION: spec-direct (<change>)` marker, and no")
    print("  'solution inline' note. Research-stage outcomes awaiting spikes are the")
    print("  expected members here; anything else needs a solution or a disposition.")


def _check_retired_skills_key(root: Path) -> dict:
    """Activation config sitting in a retired location (skill-activation-config-split).

    WARN, never a failure. The key has moved twice and both old homes are INERT
    — a wizard answer parked in either one activates nothing, silently. That is
    a misconfiguration to point at, not a broken program, and failing on it
    would make doctor red for a file that merely predates the move.
    """
    try:
        from otaman_cli.yaml_fast import load_file

        cfg = load_file(root / "platform.yaml", {}) or {}
    except Exception:  # noqa: BLE001
        return {"check": "retired_skills_key", "applicable": False}
    if not isinstance(cfg, dict):
        return {"check": "retired_skills_key", "applicable": False}

    program = cfg.get("program") if isinstance(cfg.get("program"), dict) else {}
    effective = program.get("skills") if isinstance(program.get("skills"), dict) else None

    def _has_config(block) -> bool:
        return isinstance(block, dict) and bool(block.get("profile") or block.get("extra"))

    processes = program.get("processes")
    in_slot = processes.get("skills") if isinstance(processes, dict) else None
    # A real registry at that key carries a `path:` — only a CONFIG-shaped block
    # is a stray.
    stray_slot = in_slot if isinstance(in_slot, dict) and not in_slot.get("path") else None

    # The two retired homes are NOT equivalent, and saying so matters: the
    # resolver still READS `program.processes.skills` during plugin's D1
    # compatibility window (measured: 8 skills still activate from it), while
    # the top-level key was never read by anything. Calling a working config
    # "inert" would send its author chasing a problem they do not have.
    retired = []
    if _has_config(cfg.get("skills")):
        retired.append(("top-level `skills:`", "never read — activates nothing", True))
    if _has_config(stray_slot):
        retired.append(
            (
                "`program.processes.skills`",
                "still read during the compatibility window, then refused; "
                "that slot belongs to the skills REGISTRY",
                False,
            )
        )
    return {
        "check": "retired_skills_key",
        "applicable": True,
        "status": "warn" if retired and not effective else "ok",
        "effective": bool(effective),
        "retired": retired,
    }


def _print_retired_skills_key_report(result: dict) -> None:
    if not result.get("applicable"):
        return
    retired = result.get("retired") or []
    if not retired:
        return
    print()
    UI.header("Skill activation config")
    plural = "copy" if len(retired) == 1 else "copies"
    if result.get("effective"):
        print(
            f"  {UI.badge('OK', C.GREEN)}  program.skills is set; "
            f"{len(retired)} retired {plural} also present (harmless)"
        )
        return
    dead = all(is_dead for _, _, is_dead in retired)
    state = "INERT" if dead else "on borrowed time"
    print(f"  {UI.badge('WARN', C.YELLOW)}  activation config is in a retired location — {state}")
    for where, why, _ in retired:
        UI.bullet(f"{where} — {why}")
    print("  Move it to `program.skills`:")
    print("    program:")
    print("      skills:")
    print("        profile: <your-profile>")
    print("        extra: []")


def _check_stale_presence(root: Path) -> dict:
    """Working/waiting status records nobody has heard from (status-heartbeat 1.2).

    WARN, never a failure. A stale record means a session died or its hooks
    stopped — real information, but not a broken program, and folding it into
    the exit code would leave doctor red whenever an agent's session ends
    untidily. That is how a check trains people to ignore it (the same reason
    solution-disposition reports rather than fails).
    """
    try:
        from otaman_cli.status import get_backend, is_agent_presence_enabled
        from otaman_cli.status.staleness import is_stale, last_seen, ttl_seconds
    except Exception:  # noqa: BLE001
        return {"check": "stale_presence", "applicable": False}
    if not is_agent_presence_enabled(root):
        return {"check": "stale_presence", "applicable": False}
    try:
        records = get_backend(root).read_all()
    except Exception:  # noqa: BLE001 - unreadable backend → nothing to say
        return {"check": "stale_presence", "applicable": False}

    ttl = ttl_seconds(root)
    stale = [
        {
            "agent": r.agent,
            "claimed": r.state.value if hasattr(r.state, "value") else str(r.state),
            "last_seen": last_seen(r),
            "task": r.task,
        }
        for r in records
        if is_stale(r, ttl=ttl)
    ]
    return {
        "check": "stale_presence",
        "applicable": True,
        "status": "warn" if stale else "ok",
        "ttl_seconds": ttl,
        "total": len(records),
        "stale": stale,
        "issues": [
            {
                "issue": f"{s['agent']} claims {s['claimed']} but was {s['last_seen']}",
                "fix": "the session likely died — re-run `otaman set-status` from a live "
                "session, or set idle if the work stopped",
                "severity": "warn",
            }
            for s in stale
        ],
    }


def _print_stale_presence_report(result: dict) -> None:
    if not result.get("applicable"):
        return
    print()
    UI.header("Agent presence (staleness)")
    stale = result.get("stale") or []
    ttl_min = int(result.get("ttl_seconds", 0)) // 60
    if not stale:
        print(
            f"  {UI.badge('OK', C.GREEN)}  no stale records "
            f"({result.get('total', 0)} agents, TTL {ttl_min}m)"
        )
        return
    print(
        f"  {UI.badge('WARN', C.YELLOW)}  {len(stale)} of {result.get('total', 0)} "
        f"records claim work nobody has heard from (TTL {ttl_min}m)"
    )
    for s in stale:
        tail = f" — {s['task']}" if s.get("task") else ""
        UI.bullet(f"{s['agent']}: was {s['claimed']}, {s['last_seen']}{tail}")
    print("  A heartbeat refreshes a live session; an unrefreshed working record is")
    print("  a session that died. Reported, not failed — an untidy session end is not")
    print("  a broken program.")


def _print_waiting_delivery_report(root: Path) -> None:
    """session-watchdog 4.1 — failed "agent waits" messages and a missing bridge.

    WARN only, outside the exit code: the program itself is not broken.
    """
    from otaman_cli.wait_delivery import check_waiting_delivery

    report = check_waiting_delivery(root)
    if not (report.failure or report.bridge_warning or report.bridge_ok):
        return
    print()
    UI.header("Waiting messages")
    if report.failure:
        print(f"  {UI.badge('WARN', C.YELLOW)}  {report.failure}")
    if report.bridge_warning:
        print(f"  {UI.badge('WARN', C.YELLOW)}  {report.bridge_warning}")
        if report.account:
            UI.bullet(f"start it: otaman bridge run --account {report.account}")
    if report.bridge_ok:
        print(f"  {UI.badge('OK', C.GREEN)}  {report.bridge_ok}")


def _check_enforcement_map(root: Path) -> dict:
    """spec-gate-hardening 1.1 — when ``spec_policy.enforcement`` is a per-action
    map, its keys must be a subset of {author, merge, dispatch, archive} and its
    values valid modes. An unknown key or bad value is a loud config ERROR (a
    typo'd key would silently fall back to the default and never gate). A scalar
    or absent enforcement is not applicable. Detection only."""
    out: dict = {"applicable": False, "ok": False, "detail": ""}
    try:
        import yaml
        from otaman_core.spec_lifecycle import ENFORCEMENT_MODES

        from otaman_cli.commands.spec import ENFORCEMENT_ACTIONS

        cfg = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8")) or {}
        if not isinstance(cfg, dict):
            return out
        sp = cfg.get("spec_policy")
        raw = sp.get("enforcement") if isinstance(sp, dict) else None
        if not isinstance(raw, dict):
            return out  # scalar / absent → nothing to validate here
        out["applicable"] = True
        bad_keys = sorted(k for k in raw if k not in ENFORCEMENT_ACTIONS)
        bad_vals = sorted(f"{k}={v}" for k, v in raw.items() if v not in ENFORCEMENT_MODES)
        problems = []
        if bad_keys:
            problems.append(f"unknown action key(s): {', '.join(bad_keys)}")
        if bad_vals:
            problems.append(f"invalid mode(s): {', '.join(bad_vals)}")
        if problems:
            out["detail"] = "; ".join(problems)
            return out
        out["ok"] = True
        out["detail"] = "per-action enforcement map is valid: " + ", ".join(
            f"{k}={raw[k]}" for k in raw
        )
    except Exception:  # noqa: BLE001 - absent/broken config or core → not applicable
        return out
    return out


def _print_enforcement_map_report(result: dict) -> None:
    """Enforcement-map row: OK naming the resolved modes, else a loud ERROR + fix."""
    if not result.get("applicable"):
        return
    print()
    UI.header("Gate Enforcement (spec_policy.enforcement map)")
    if result.get("ok"):
        print(f"  {UI.badge('OK', C.GREEN)}  {result['detail']}")
    else:
        print(f"  {UI.badge('ERROR', C.RED)}  {result['detail']}")
        print("  Keys must be a subset of {author, merge, dispatch, archive};")
        print("  values must be one of block | warn | self-waive.")


#: The keys a producer may use for an issue's text. `issue` is the original contract;
#: `message` is what nineteen newer sites in `doctor.py` write (critic_policy, llm
#: routing, security gates, knowledge health, human roster, branch policy). Both are
#: accepted here and normalised in `doctor.run_doctor`, because a health surface that
#: dies on its own finding is worse than one that reports it awkwardly.
ISSUE_TEXT_KEYS: tuple[str, ...] = ("issue", "message", "detail", "text")


def issue_text(issue: object) -> str:
    """The human-readable text of *issue*, or a LOUD marker naming the defect.

    `otaman doctor` crashed with `KeyError: 'issue'` on a `branch_policy` finding that
    carried `message` instead (2026-10-02, measured on the live program: 1 malformed
    of 31). The crash landed inside the Issues loop, which suppressed everything after
    it — the pm-sync section, ~20 further checks, the summary line AND the exit code.
    One finding with the wrong key turned the fleet's health surface into a traceback.

    So: never raise. An unrenderable finding renders as a marker that names the check
    and the keys it did carry — visible enough to fix, which is the opposite of the
    silent truncation it replaces.
    """
    if not isinstance(issue, dict):
        return f"[malformed finding: {type(issue).__name__} {str(issue)[:80]!r}]"
    for key in ISSUE_TEXT_KEYS:
        value = issue.get(key)
        if isinstance(value, str) and value.strip():
            return value
    check = issue.get("check", "?")
    keys = ", ".join(sorted(str(k) for k in issue)) or "none"
    return f"[malformed finding from check {check!r}: no text key (has: {keys})]"


def render_issue(issue: object) -> None:
    """Print one issue at its severity, plus its fix when it has one."""
    severity = issue.get("severity", "medium") if isinstance(issue, dict) else "medium"
    text = issue_text(issue)
    if severity == "critical":
        UI.blocked(text)
    elif severity == "high":
        UI.error(text)
    else:
        UI.warn(text)
    fix = issue.get("fix") if isinstance(issue, dict) else None
    if isinstance(fix, str) and fix.strip():
        UI.muted(f"Fix: {fix}")
    # The numbers the verdict was computed from, when the producing check
    # supplied them. Sorted so two runs of the same report render identically —
    # this line is read by a human comparing a disputed verdict against a gate
    # record, and an unstable key order makes that comparison useless.
    evidence = issue.get("evidence") if isinstance(issue, dict) else None
    if isinstance(evidence, dict) and evidence:
        rendered = ", ".join(f"{k}={evidence[k]}" for k in sorted(evidence))
        UI.muted(f"Evidence: {rendered}")


def _exit_with_cause(failures: list[str]) -> int:
    """Return doctor's exit code, and SAY what set it.

    `otaman doctor` folded eight independent failure conditions into one `base_rc`
    and returned it bare. The operator (and any automation gating on the code) saw
    `1` and had to scan the whole report to guess which check meant it — with several
    WARN-only sections in the same output that look just as alarming and do NOT
    affect the code. A non-zero exit nobody can attribute is a health signal nobody
    can act on.

    Zero failures returns 0 and says nothing: the summary line above has already
    reported the good news, and a line here would be the second voice.
    """
    if not failures:
        return 0
    UI.error(f"Exit 1 — failing: {', '.join(failures)}")
    return 1


_DOCTOR_VALUE_FLAGS = frozenset({"--org"})
_DOCTOR_FLAGS = frozenset({"--org", "--scan"})


def cmd_doctor(args: list[str]) -> int:
    """Check environment readiness — git, runtimes, CLI tools, MCP.

    When ``--org <name>`` is given, additionally verify that each binary
    declared in ``platform.yaml`` ``runner.harnesses`` is installed and
    executable for that org's system user (ce-bootstrap-harness-deps task 3.1).
    The harness check is additive — all existing checks still run.
    """
    # dfs 1.1. `otaman doctor --help` RAN THE FULL ENVIRONMENT CHECK — every
    # check, against the live program — instead of answering. Read-only, so
    # never a safety hole, but it is the same class as `spec sweep --help`
    # running the sweep, and the operator asked a question rather than for a
    # scan. Found 2026-12-26; escaped the 72-verb sweep because that oracle
    # looks for "Unknown ... action ... --help" and doctor says neither.
    from otaman_cli.commands import strip_flag_values, unknown_flags, wants_help

    if wants_help(args):
        UI.info("Usage: otaman doctor [<project-root>] [--org <name>] [--scan]")
        UI.muted("  Checks environment readiness — git, runtimes, CLI tools, MCP.")
        UI.muted("  --org additionally verifies that org's declared harness binaries.")
        UI.muted("  --scan additionally runs the deep ~/.local ownership scan.")
        return 0

    # The usage line above used to advertise `--json` and omit `--scan` — wrong in
    # BOTH directions. `--json` was never implemented (the only `json` in this
    # function parses the underlying script's stdout), and because the argv loop
    # below ends in `positional.append`, the advertised flag became `positional[0]`,
    # which is THE PROJECT ROOT.
    #
    # Provenance, checked rather than assumed: `git log -S` puts the usage line's
    # birth at #376, the change that made `otaman doctor --help` ANSWER instead of
    # running the full scan. So the wrong flag list arrived WITH the help itself —
    # the installed 0.5.26 wheel contains no `--json` in this file at all. A usage
    # line written in the same commit that first needed one had nothing to be
    # checked against, which is how it came to list a flag the verb never had and
    # omit one it did.
    #
    # Measured 2026-12-27. `otaman doctor --json` audits `<cwd>/--json`, a path that
    # does not exist, and renders 21 rows of which 14 are OK — because most checks
    # (git identity, runtimes, Claude CLI, SSH, tmux) do not depend on the root at
    # all. The two that do fail quietly among them, so the report reads as a mostly
    # healthy environment rather than "the thing you pointed me at is not there".
    # The operator also asked for JSON and got human-formatted output, so an
    # automation consumer gets a parse error while a human gets a plausible report.
    #
    # That is the same shape as `cut-readiness.py` passing over an empty checkout
    # set: the instrument reports success because what it measured did not depend
    # on the thing it was asked about. Refuse instead of guessing — the positional
    # is a REAL feature (audit another project), which is exactly why a flag-shaped
    # token must never silently become one.
    if refusal := unknown_flags(strip_flag_values(args, _DOCTOR_VALUE_FLAGS), _DOCTOR_FLAGS):
        UI.error(f"Unknown flag(s) for `otaman doctor`: {', '.join(refusal)}")
        UI.muted("  Usage: otaman doctor [<project-root>] [--org <name>] [--scan]")
        UI.muted("  A flag-shaped token would be read as the PROJECT ROOT, auditing a")
        UI.muted("  directory of that name — most checks pass regardless, so the report")
        UI.muted("  would look healthy while examining nothing. Refusing instead.")
        return 2

    org: str | None = None
    scan = False  # tenant-local-ownership-doctor 1.1 — deep ~/.local ownership scan
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--org" and i + 1 < len(args):
            org = args[i + 1]
            i += 2
        elif args[i] == "--scan":
            scan = True
            i += 1
        else:
            positional.append(args[i])
            i += 1

    # Before anything that can end the run early.
    _print_unfinished_upgrade()

    root = Path(positional[0]).resolve() if positional else find_program_root()
    if not root:
        UI.error(not_in_project_message())
        return 1

    UI.header("Environment Check")

    result = run_script("doctor.py", str(root), capture=True)
    if result.returncode == 2:
        UI.error(result.stderr or result.stdout)
        return 2

    import json

    try:
        report = json.loads(result.stdout)
    except (json.JSONDecodeError, ValueError):
        UI.error("Failed to parse doctor report")
        print(result.stdout)
        return 2

    if "error" in report:
        UI.error(report["error"])
        return 1

    # Display results
    summary = report.get("summary", {})
    checks = report.get("checks", [])

    status_icon = {
        "ok": UI.badge("OK", C.GREEN),
        "warn": UI.badge("WARN", C.YELLOW),
        "fail": UI.badge("FAIL", C.RED),
    }

    check_labels = {
        "git_identity": "Git Identity",
        "git_platform": "Git Platform & CLI",
        "runtimes": "Runtimes & SDKs",
        "claude_cli": "Claude CLI",
        "openspec": "OpenSpec CLI",
        "ssh_keys": "SSH Keys",
        "mcp_dependencies": "MCP Dependencies",
        "tmux": "tmux (connection resilience)",
        "maestro_plugin": "Otaman Setup",
        "secrets_leaks": "Secrets Hygiene",
        "connection_value_leaks": "Connection Value Leaks",
        "git_host": "Git Host PAT",
        "edition": "Edition (CE/EE identity)",
        "human_roster": "Human Roster",
        "branch_policy": "Branch Policy (ownership/drift)",
        "repo_owner_registration": "Repo Owners (registry match)",
        "tmux_global_agent_env": "Agent Identity Scope (tmux)",
        "orphan_status_files": "Status Files (orphans)",
        "knowledge_health": "Knowledge Vault (decay/drift/ownership)",
        "security_gates": "Security Ladder (Hook C layers + suppressions)",
        "critic_policy": "Critic Selection (effective policy + clearances)",
    }

    for check in checks:
        name = check_labels.get(check["check"], check["check"])
        icon = status_icon.get(check["status"], "?")
        details = check.get("details", {})

        # Build detail string
        detail_parts = []
        if check["check"] == "git_identity":
            if details.get("user_name"):
                detail_parts.append(f"{details['user_name']} <{details.get('user_email', '?')}>")
        elif check["check"] == "git_platform":
            if details.get("provider"):
                detail_parts.append(details["provider"])
                if details.get("cli_installed"):
                    detail_parts.append(f"{details['cli']} CLI")
                if details.get("authenticated"):
                    detail_parts.append("authenticated")
                if details.get("pr_enabled"):
                    detail_parts.append("PR ready")
        elif check["check"] == "runtimes":
            for rt, info in details.items():
                if isinstance(info, dict) and info.get("version"):
                    detail_parts.append(f"{rt} {info['version']}")
        elif check["check"] == "claude_cli":
            if details.get("version"):
                detail_parts.append(details["version"])
        elif check["check"] == "openspec":
            if details.get("skipped"):
                detail_parts.append("not required")
            elif details.get("version"):
                detail_parts.append(f"v{details['version']}")
                if details.get("via_npx"):
                    detail_parts.append("via npx")
        elif check["check"] == "ssh_keys":
            if details.get("ssh_repos"):
                detail_parts.append(f"{details['ssh_repos']} SSH repos")
            if details.get("https_repos"):
                detail_parts.append(f"{details['https_repos']} HTTPS repos")
        elif check["check"] == "tmux":
            if details.get("version"):
                detail_parts.append(details["version"])
        elif check["check"] == "branch_policy":
            if details.get("policy_source"):
                detail_parts.append(f"policy: {details['policy_source']}")
            drift = details.get("drift")
            if isinstance(drift, dict):
                detail_parts.append(
                    f"drift: {drift.get('drifted_repos', 0)} repo(s) [{drift.get('mode')}]"
                )
            elif isinstance(drift, str):
                detail_parts.append(drift)

        detail_str = f" ({', '.join(detail_parts)})" if detail_parts else ""
        print(f"  {icon} {name}{C.DIM}{detail_str}{C.RESET}")

    # Issues
    issues = report.get("issues", [])
    if issues:
        UI.subheader(f"Issues ({len(issues)}):")
        for issue in issues:
            render_issue(issue)

    # pm-sync health check
    print()
    UI.subheader("[pm-sync]")
    try:
        import yaml as _yaml

        _pm_platform_yaml = root / "platform.yaml"
        if _pm_platform_yaml.is_file():
            _pm_config = _yaml.safe_load(_pm_platform_yaml.read_text(encoding="utf-8")) or {}
        else:
            _pm_config = {}
        _pm_sync = _pm_config.get("pm-sync")
        if not _pm_sync:
            UI.warn(
                "[pm-sync] PM sync not configured — "
                "run `otaman pm configure <provider> --url <url>`"
            )
        else:
            # Check required fields
            _pm_provider = _pm_sync.get("provider") or ""
            _pm_base_url = _pm_sync.get("base-url") or ""
            _pm_project_map = _pm_sync.get("project-map")
            _pm_webhook_target = (_pm_sync.get("webhook-target") or "").strip()

            if not _pm_provider:
                UI.warn("[pm-sync] provider not set in pm-sync block")
            else:
                UI.ok(f"[pm-sync] provider: {_pm_provider}")

            if not _pm_base_url:
                UI.warn("[pm-sync] base-url not set in pm-sync block")
            else:
                UI.ok(f"[pm-sync] base-url: {_pm_base_url}")

            if _pm_project_map is None:
                UI.warn("[pm-sync] project-map not set in pm-sync block")
            elif not _pm_project_map:
                UI.warn("[pm-sync] pm init not run — run `otaman pm init <provider>`")
            else:
                UI.ok(f"[pm-sync] project-map: {len(_pm_project_map)} mapping(s)")

            # Webhook reachability
            if _pm_webhook_target:
                try:
                    import urllib.request as _urllib_req

                    _pm_req = _urllib_req.Request(_pm_webhook_target, method="HEAD")
                    _pm_resp = _urllib_req.urlopen(_pm_req, timeout=3)
                    UI.ok(
                        f"[pm-sync] webhook-target reachable ({_pm_resp.status}): "
                        f"{_pm_webhook_target}"
                    )
                except Exception as _pm_exc:
                    UI.warn(
                        f"[pm-sync] webhook-target unreachable ({_pm_webhook_target}): {_pm_exc}"
                    )
            else:
                UI.warn(
                    "[pm-sync] webhooks not configured — run with `--no-webhooks` flag or "
                    "set `pm-sync.webhook-target`"
                )
    except Exception as _pm_outer_exc:
        UI.warn(f"[pm-sync] check failed: {_pm_outer_exc}")

    # Summary line
    print()
    p, w, f_ = summary.get("passed", 0), summary.get("warned", 0), summary.get("failed", 0)
    total = summary.get("total", 0)
    if f_ == 0 and w == 0:
        UI.ok(f"All {total} checks passed — environment ready")
    elif f_ == 0:
        UI.warn(f"{p} passed, {w} warnings — mostly ready")
    else:
        UI.error(f"{p} passed, {w} warnings, {f_} failed — fix issues above")

    # The exit code names its cause (CTO review: "doctor's unauditable exit-code
    # fold"). Eight sites below could set `base_rc = 1`, each printing its own report
    # among ~200 lines of output, and the bare `return 1` said which of them fired:
    # nothing. Automation gates on this exit code, so a 1 nobody can attribute is a
    # health signal nobody can act on. Each contributor appends its NAME here instead.
    failures: list[str] = []
    if report["summary"]["failed"] > 0:
        failures.append(f"{f_} environment check(s)")

    # repo-registration-materialization 1.2 — additive registration/
    # materialization drift check (always runs; registration ≠ checkout).
    mat_rc, mat_results = _check_repo_materialization(root)
    _print_repo_materialization_report(mat_results)
    if mat_rc:
        failures.append("repo materialization")

    # console-roster-verification 1.2 — two-roster drift (enrolled-but-
    # unverifiable). WARN-only, so it doesn't change the exit code.
    _rs_rc, rs_drift = _check_roster_sync(root)
    _print_roster_sync_report(rs_drift)

    # identity-chain-preflight 1.1 — proactive chain-unwired / inert-annotation
    # warnings (independent of the enrollment store). WARN-only.
    _print_identity_chain_report(_check_identity_chain(root))

    # hitl-default-approver conformance — the missing-approver ERROR. Runs
    # UNCONDITIONALLY (an absent human-roster + a live approval path is the
    # exact opt-out state that must FAIL doctor); folds into the exit code.
    ap_rc, ap_findings = _check_approver_config(root)
    _print_approver_config_report(ap_findings)
    if ap_rc:
        failures.append("approver config")

    # ce-bootstrap-plugin-wiring 1.2 — WARN on a vendored-but-unwired plugin
    # tree (core PR #41). WARN-only; never folds into the exit code.
    _print_plugin_wiring_report(_check_plugin_wiring(root))

    # spec-lifecycle-enforcement 2.1 / D3 — the doctor half of the spec-lifecycle
    # surface (stalled buckets + ratification count). WARN-only here; block-mode
    # enforcement folds into the gates (SLE 2.2), not doctor's exit code.
    _print_spec_lifecycle_report(_check_spec_lifecycle(root))
    _print_outcome_link_report(_check_outcome_link(root))

    # ...and the "surfaced by doctor" half of self-waive. WARN-only.
    _print_gate_waiver_report(_check_gate_waivers(root))

    # outcome-verification-field 1.2 — verified-level Done outcomes lacking the
    # verification field. WARN-only; fires only at process.level=verified.
    _print_outcome_verification_report(_check_outcome_verification(root))

    # docs-format-check 1.3 — advisory count of markdown table violations across
    # the platform.yaml docs-format globs. WARN-only; doctor never fixes.
    _print_docs_format_report(_check_docs_format(root))

    # tenant-local-ownership-doctor 1.1 — foreign-owned ~/.local (breaks uv
    # self-install / runner self-upgrade). ERROR folds into the exit code; --scan
    # adds the deep per-owner count. Detection only.
    own = _check_local_ownership(deep=scan)
    _print_local_ownership_report(own, deep=scan)
    if own.get("foreign") or own.get("scan"):
        failures.append("~/.local ownership")

    # scan-init-edition-backfill 1.2 — tenant-wide runner:/terminal: consistency,
    # naming the alphabetical-first primary the runner applies tenant-wide.
    # WARN-only; never folds into the exit code (detection surface).
    _print_tenant_consistency_report(_check_tenant_consistency())

    # team-mode Phase A 1.1 — registry home must be configured when registries
    # are in use (policy level >= solutions); missing key is a loud ERROR that
    # folds into the exit code (no silent find_business_repo fallback).
    strat = _check_strategy_repo(root)
    _print_strategy_repo_report(strat)
    if strat.get("applicable") and not strat.get("ok"):
        failures.append("registry home")

    regload = _check_registry_loadability(root)
    _print_registry_loadability_report(regload)
    if regload.get("applicable") and not regload.get("ok"):
        failures.append("registry loadability")

    # spec-direct-disposition 1.1 — REPORT only, never folded into the exit code:
    # the expected members are research-stage outcomes awaiting spikes (absent by
    # design), so failing on them would leave doctor permanently red on a healthy
    # program and train everyone to ignore it.
    _print_solution_disposition_report(_check_solution_disposition(root))

    # status-heartbeat 1.2 — WARN only, deliberately outside the exit code.
    _print_stale_presence_report(_check_stale_presence(root))

    # session-watchdog 4.1 — WARN only, deliberately outside the exit code.
    _print_waiting_delivery_report(root)

    # skill-activation-config-split 1.2 — same shape: report, never fail.
    _print_retired_skills_key_report(_check_retired_skills_key(root))

    enfmap = _check_enforcement_map(root)
    _print_enforcement_map_report(enfmap)
    if enfmap.get("applicable") and not enfmap.get("ok"):
        failures.append("enforcement map")

    # ce-bootstrap-harness-deps task 3.1 — additive `--org` harness check
    if org:
        org_rc, results = _check_org_harnesses(root, org)
        _print_org_harness_report(org, results)
        if org_rc:
            failures.append(f"org harnesses ({org})")

    return _exit_with_cause(failures)


register(
    CommandSpec(
        name="doctor",
        handler=cmd_doctor,
        help="Check environment readiness (git, runtimes, CLI, tmux, MCP)",
    )
)
