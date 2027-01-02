"""`otaman policy …` — the operator surface for the policy engine (policy-engine 2.1 + 4.2).

The engine itself is ``otaman_core.policy`` (loader, tightest-wins composition,
effective-policy API, owner resolution); this command reimplements none of that
algebra — it is the read / generate / guard surface on top of it.

Implemented verbs:

- ``otaman policy list`` — registered packs + the policy selected for each, and
  whether it resolves on disk or falls back to the Otaman-shipped standard.
- ``otaman policy show [<pack>] [--repo R] [--agent A] [--json]`` — the composed,
  tightest-wins effective policy for a pack (default ``git``), plus any refused
  loosening attempts.
- ``otaman policy diff`` — per repo, the branch protection the effective git
  policy wants vs what is live on the host (read-only; D4a failure-mode
  classification). Exit non-zero when any repo drifts.
- ``otaman policy apply [--dry-run] [--apply-live]`` — generate-and-diff the
  branch protection from the effective git policy; ``cto`` role gate (D5);
  HUMAN-DECISION when it would tighten a human-owned branch; writes the plan to
  ``policy/generated/branch-protection.json``. Plan-only by default. With
  ``--apply-live`` (or ``policies.live_apply: auto``) it shells to deploy's
  non-interactive entrypoint ``otaman-policy-apply-live --root <root>`` AFTER the
  confirm to converge live protection (D12) — cli never loads the deploy
  credential and never PUTs protection itself (STOP-AT); an absent entrypoint is
  reported and apply stops plan-only (no silent manual fallback). ``--dry-run``
  previews the plan without the gates, the write, or the live handoff.
- ``otaman policy check-merge <base-branch> [--repo NAME]`` — the merge guard:
  exit non-zero to refuse an agent session merging into a human-owned (or
  owner-less) branch. Owner intent comes from ``resolve_branch_owner`` +
  ``policy/git/branch-owners.yaml``, never from live protection state (D4a).
- ``otaman policy annotate <base-branch> [--repo NAME]`` — 4.2 PR annotation:
  print an admissibility annotation for a PR's base branch (owner-less /
  human-owned / agent-owned). Read-only, always exit 0 — for display on a PR;
  the gate is ``check-merge``.
- ``otaman policy validate`` — every selected policy parses and composes with no
  refused loosening; non-zero exit on any structural error or loosening.

The other half of 4.2 — the ``otaman doctor`` branch-policy section (ownership /
delegation / drift per repo) — lives in ``commands/doctor.py``.
"""

from __future__ import annotations

from pathlib import Path

from otaman_cli.commands import CommandSpec, refuse_unknown_flags, register, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message
from otaman_cli.ui import UI, C

DEFAULT_PACK = "git"


def _bail(msg: str, code: int = 1) -> int:
    UI.error(msg)
    return code


def _load_context() -> tuple[object | None, dict]:
    """``(meta_root, platform_config)`` for the current program, or ``(None, {})``.

    ``meta_root`` is where ``platform.yaml`` and ``policy/`` live — the same root
    ``otaman_core.policy`` reads from.
    """
    import yaml

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return None, {}
    pf = root / "platform.yaml"
    try:
        config = yaml.safe_load(pf.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        UI.error(f"failed to read platform.yaml: {exc}")
        return None, {}
    if not isinstance(config, dict):
        UI.error("platform.yaml is not a mapping")
        return None, {}
    return root, config


def _registered_packs(root) -> dict:
    """Registered packs from ``policy/index.yaml``, falling back to the shipped
    index so a program that ships no index still shows the git pack."""
    from otaman_core.policy import load_policy_index, shipped_index

    index = load_policy_index(root)
    return index.packs or shipped_index().packs


def _cmd_list() -> int:
    root, config = _load_context()
    if root is None:
        return 1
    from otaman_core.policy import (
        DEFAULT_POLICY_NAME,
        PolicyError,
        load_policy,
        select_policy_names,
    )

    try:
        packs = _registered_packs(root)
    except PolicyError as exc:
        return _bail(f"policy index invalid: {exc}", code=2)

    UI.header("Policy — registered packs")
    if not packs:
        UI.muted("No packs registered (no policy/index.yaml and no shipped pack).")
        return 0

    for pack in sorted(packs):
        UI.kv("pack", pack, C.BOLD)
        try:
            selection = select_policy_names(config, pack, repo=None, agent=None)
        except PolicyError as exc:
            UI.error(f"  selection error: {exc}")
            continue
        for layer_name, name in selection:
            on_disk = load_policy(root, pack, name) is not None
            src = (
                "on disk"
                if on_disk
                else ("shipped standard" if name == DEFAULT_POLICY_NAME else "MISSING")
            )
            UI.kv(f"  {layer_name}", f"{name} ({src})")
    return 0


def _cmd_show(pack: str, repo: str | None, agent: str | None, as_json: bool) -> int:
    root, config = _load_context()
    if root is None:
        return 1
    from otaman_core.policy import PolicyError, effective_policy

    try:
        eff, violations = effective_policy(root, config, pack, repo=repo, agent=agent)
    except PolicyError as exc:
        return _bail(f"cannot resolve effective {pack} policy: {exc}", code=2)

    if as_json:
        import json

        print(
            json.dumps(
                {
                    "pack": eff.pack,
                    "repo": repo,
                    "agent": agent,
                    "rules": eff.rules,
                    "loosening_refused": [
                        {"rule": v.rule, "layer": v.layer, "attempted": v.attempted, "kept": v.kept}
                        for v in violations
                    ],
                }
            )
        )
        return 0

    scope = f"{pack}" + (f" @ repo={repo}" if repo else "") + (f" agent={agent}" if agent else "")
    UI.header(f"Effective policy — {scope}")
    if not eff.rules:
        UI.muted("(no rules)")
    for key in sorted(eff.rules):
        UI.kv(key, str(eff.rules[key]))
    if violations:
        UI.warn(f"{len(violations)} loosening attempt(s) REFUSED (tightest-wins kept):")
        for v in violations:
            UI.muted(f"  {v.rule}: layer {v.layer!r} tried {v.attempted!r}; kept {v.kept!r}")
    return 0


# ---------------------------------------------------------------------------
# git-pack branch-protection generate-and-diff (2.1: diff)
#
# `diff` computes the branch protection the effective git policy WANTS and
# compares it to what is live on the host, per repo — read-only. `apply` (a
# later PR) reuses this, adds the cto gate + HUMAN-DECISION, and emits the plan
# for deploy (step 3) to push live; cli never PUTs protection itself.
#
# The three gh-calling helpers below are the seam tests monkeypatch.


def _repos(config: dict) -> list[dict]:
    return [r for r in (config.get("repos") or []) if isinstance(r, dict)]


def _human_names(root) -> set[str]:
    """Roster human names — a repo/branch owner in this set is human-owned."""
    from otaman_core.human_roster import load_human_roster

    try:
        return {e.name for e in load_human_roster(root / "platform.yaml")}
    except Exception:  # noqa: BLE001 - absent/invalid roster → no humans classified
        return set()


def _gh_json(args: list[str]):
    import json
    import subprocess

    try:
        r = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def _default_branch(slug: str) -> str | None:
    return _gh_json([f"repos/{slug}", "--jq", ".default_branch"]) if slug else None


def _local_default_branch(repo_dir) -> str | None:
    """The local checkout's cached default branch (``origin/HEAD`` symref), or None.

    Fast and offline, but can go STALE: ``origin/HEAD`` is only refreshed by a
    clone or an explicit ``git remote set-head`` — if the remote's default moves
    (e.g. master→dev) the local symref keeps pointing at the old, now-nonexistent
    branch until someone re-syncs it (deploy's 2026-09-03 otaman-landing finding).
    """
    import subprocess

    if repo_dir is None:
        return None
    try:
        r = subprocess.run(
            ["git", "-C", str(repo_dir), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip().rsplit("/", 1)[-1]  # origin/main -> main
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _repo_default_branch(repo_dir, slug: str, *, prefer_live: bool = False) -> str:
    """The repo's default branch, then 'main' as a last resort.

    Two resolution orders for two different stakes:

    - default (``prefer_live=False``) — LOCAL symref first, then gh. Right for
      check-merge, a routine gate where a stale value is low-stakes and the
      gh-only path's auth/network fragility (which made every default resolve
      owner-less — the 5.1 blocker) matters more than perfect freshness.
    - ``prefer_live=True`` — LIVE gh first, local only as fallback. Right for the
      apply/diff PLAN, where a wrong branch does not degrade gracefully: it
      silently targets a nonexistent branch (404 on apply) and leaves the real
      default unprotected. Correctness outranks availability here.
    """
    if prefer_live:
        return _default_branch(slug) or _local_default_branch(repo_dir) or "main"
    return _local_default_branch(repo_dir) or _default_branch(slug) or "main"


def _read_live_protection(slug: str, branch: str) -> dict | None:
    """Live branch protection, or None when the branch is unprotected/unreadable."""
    data = _gh_json([f"repos/{slug}/branches/{branch}/protection"])
    return data if isinstance(data, dict) else None


#: The canonical aggregator job: when a repo has it, it is the ONE context that
#: actually gates merge — requiring the individual jobs alongside it is redundant
#: (and harmful when some are `continue-on-error`, whose conclusions report
#: failure though ci-ok ignores them — deploy live incident 2026-09-03).
_AGGREGATOR_CHECK = "ci-ok"


def _live_check_contexts(slug: str, branch: str) -> list[str]:
    """The repo's live required-check contexts (D4a: per-repo, from live CI).

    If the repo has the ``ci-ok`` aggregator, require ONLY it — that is what
    gates merge for the repo (an opt-in aggregator pattern); requiring the
    individual jobs too is redundant and breaks on `continue-on-error` jobs.
    Otherwise require every discovered check name.
    """
    names = _gh_json(
        [f"repos/{slug}/commits/{branch}/check-runs", "--jq", "[.check_runs[].name] | unique"]
    )
    live = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
    if _AGGREGATOR_CHECK in live:
        return [_AGGREGATOR_CHECK]
    return live


def _repo_has_ci_ok(repo_dir) -> bool:
    """True if the repo defines a ``ci-ok`` aggregator JOB in its workflows.

    This is the RELIABLE ci-ok signal — the local workflow definition — used in
    preference to main-tip check-runs, which miss ci-ok when it runs only on
    ``pull_request`` (not push), and are 403 for a read-scoped token. Both cases
    made the check-runs derivation wrong (a phantom ci-ok on repos that lack it;
    the enumerated list on a repo that has it) — deploy incident 2026-09-03.
    """
    import re

    if repo_dir is None:
        return False
    wf = repo_dir / ".github" / "workflows"
    if not wf.is_dir():
        return False
    job = re.compile(rf"^\s+{re.escape(_AGGREGATOR_CHECK)}:\s*$", re.MULTILINE)
    for f in [*wf.glob("*.yml"), *wf.glob("*.yaml")]:
        try:
            if job.search(f.read_text(encoding="utf-8")):
                return True
        except OSError:
            continue
    return False


def _gh_available() -> bool:
    """True if `gh` is installed AND authenticated — so a caller (e.g. the doctor
    branch-policy section) can skip live reads instead of reporting false drift
    from an unauthenticated environment."""
    import shutil
    import subprocess

    if not shutil.which("gh"):
        return False
    try:
        return (
            subprocess.run(["gh", "auth", "status"], capture_output=True, timeout=15).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def _desired_protection(rules: dict, *, is_human_owned: bool, contexts: list[str]) -> dict:
    """The branch protection the effective git policy wants for this branch."""
    desired: dict = {}
    # Only require status checks when we can NAME them — an empty contexts list
    # means "couldn't determine the gate", not "require an unnameable check".
    if rules.get("require_status_checks") and contexts:
        desired["required_status_checks"] = {"strict": False, "contexts": sorted(contexts)}
    if rules.get("force_push_forbidden"):
        desired["allow_force_pushes"] = False
    if is_human_owned and rules.get("owner_admission_required"):
        # human-owned branch: the owner is a required reviewer (>=1 approval)
        desired["required_pull_request_reviews"] = {"required_approving_review_count": 1}
    return desired


def _diff_protection(desired: dict, live: dict | None) -> tuple[list[str], str]:
    """(changes, failure_mode) for one branch. D4a point 2: distinguish creating
    protection from nothing vs raising approvals 0->1."""
    if not live:
        if not desired:
            return [], "conformant"
        return [f"add {k}" for k in sorted(desired)], "create-from-nothing"

    changes: list[str] = []
    if "required_pull_request_reviews" in desired:
        want = desired["required_pull_request_reviews"]["required_approving_review_count"]
        have = (live.get("required_pull_request_reviews") or {}).get(
            "required_approving_review_count", 0
        )
        if have < want:
            changes.append(f"required approving reviews {have} -> {want}")
    if desired.get("allow_force_pushes") is False:
        afp = live.get("allow_force_pushes")
        have_fp = afp.get("enabled", False) if isinstance(afp, dict) else bool(afp)
        if have_fp:
            changes.append("force pushes allowed -> forbidden")
    if "required_status_checks" in desired:
        want_ctx = set(desired["required_status_checks"]["contexts"])
        have_ctx = set((live.get("required_status_checks") or {}).get("contexts") or [])
        missing = want_ctx - have_ctx
        if missing:
            changes.append(f"required checks missing: {', '.join(sorted(missing))}")

    if not changes:
        return [], "conformant"
    if len(changes) == 1 and changes[0].startswith("required approving reviews"):
        return changes, "raise-approvals-0to1"
    return changes, "update"


def _plan_repos(root, config: dict):
    """Yield one plan-record dict per repo in platform.yaml — the shared basis of
    `diff` and `apply`.

    keys: ``repo, slug, branch, kind, desired, changes, mode``. ``kind`` is
    ``human``/``agent`` for a resolved repo, or ``skip``/``error``. A repo with
    no resolvable GitHub remote yields ``kind='skip'`` — reported, never dropped
    (no-silent-caps).
    """
    from otaman_core.git_host import detect_remote_for_repo
    from otaman_core.policy import PolicyError, effective_policy

    humans = _human_names(root)
    for r in _repos(config):
        name = r.get("name") or "?"
        owner = r.get("owner") or ""
        path = r.get("path")
        repo_dir = (root / path).resolve() if path else None
        info = detect_remote_for_repo(repo_dir) if repo_dir and repo_dir.exists() else None
        if info is None or info.provider != "github":
            yield {
                "repo": name,
                "slug": None,
                "branch": None,
                "kind": "skip",
                "desired": None,
                "changes": ["no GitHub remote resolved"],
                "mode": "skip",
            }
            continue
        slug = info.slug
        # PLAN path: prefer the LIVE default branch — a stale local origin/HEAD
        # must not silently target a nonexistent branch (deploy's finding). Warn
        # when local and live disagree so the drift is visible + fixable.
        live_branch = _default_branch(slug)
        local_branch = _local_default_branch(repo_dir)
        branch = live_branch or local_branch or "main"
        branch_warning = None
        if live_branch and local_branch and live_branch != local_branch:
            branch_warning = (
                f"local origin/HEAD ({local_branch}) is stale — live default is "
                f"{live_branch}; using live. Re-sync: git -C {repo_dir} remote set-head origin -a"
            )
        is_human = owner in humans
        try:
            eff, _v = effective_policy(root, config, "git", repo=name)
        except PolicyError as exc:
            yield {
                "repo": name,
                "slug": slug,
                "branch": branch,
                "kind": "error",
                "desired": None,
                "changes": [f"policy error: {exc}"],
                "mode": "error",
            }
            continue
        # Required-check contexts (D4a/D9). A repo with a `ci-ok` aggregator job
        # gates merge on ci-ok ALONE — detected from the local workflow (reliable),
        # never from main-tip check-runs (token-scoped 403s + event dependency).
        # A repo without ci-ok enumerates its live check-runs; when those are
        # unreadable we require NO specific checks rather than invent a phantom
        # ci-ok that can never be satisfied (deploy incident 2026-09-03).
        if _repo_has_ci_ok(repo_dir):
            contexts = [_AGGREGATOR_CHECK]
        else:
            contexts = _live_check_contexts(slug, branch)
        desired = _desired_protection(eff.rules, is_human_owned=is_human, contexts=contexts)
        live = _read_live_protection(slug, branch)
        changes, mode = _diff_protection(desired, live)
        yield {
            "repo": name,
            "slug": slug,
            "branch": branch,
            "kind": "human" if is_human else "agent",
            "desired": desired,
            "changes": changes,
            "mode": mode,
            "warning": branch_warning,
        }


def _cmd_diff() -> int:
    root, config = _load_context()
    if root is None:
        return 1
    if not _repos(config):
        UI.muted("No repos in platform.yaml.")
        return 0

    UI.header("Policy — branch-protection diff (desired vs live)")
    drift = False
    for rec in _plan_repos(root, config):
        name, branch, kind, mode = rec["repo"], rec["branch"], rec["kind"], rec["mode"]
        if kind == "skip":
            UI.warn(f"{name}: skipped — {rec['changes'][0]}")
            continue
        if kind == "error":
            UI.error(f"{name} ({branch}): {rec['changes'][0]}")
            drift = True
            continue
        if rec.get("warning"):
            UI.warn(f"{name}: {rec['warning']}")
        if mode == "conformant":
            UI.ok(f"{name} ({branch}, {kind}-owned): conformant")
            continue
        drift = True
        UI.warn(f"{name} ({branch}, {kind}-owned): {mode}")
        for c in rec["changes"]:
            UI.muted(f"    {c}")
    return 1 if drift else 0


def _acting_is_cto(root) -> tuple[bool, str]:
    """(is_cto, message). Resolves OTAMAN_HUMAN against the roster; policy edits
    require the `cto` role (D5). On success `message` is the resolved name."""
    import os

    from otaman_core.human_roster import load_human_roster, resolve_roster_human

    try:
        roster = load_human_roster(root / "platform.yaml")
    except Exception:  # noqa: BLE001 - absent/invalid roster → treat as no cto
        roster = []
    entry = resolve_roster_human(roster, os.environ.get("OTAMAN_HUMAN"))
    if entry is None:
        return False, (
            "`otaman policy apply` edits enforcement and requires the 'cto' roster role — "
            "no acting human resolved (set OTAMAN_HUMAN to a roster human whose roles "
            "include 'cto')."
        )
    if "cto" not in entry.roles:
        return False, (
            f"{entry.name!r} lacks the required 'cto' role for `otaman policy apply` "
            f"(has: {', '.join(entry.roles) or 'none'})."
        )
    return True, entry.name


def _live_apply(root, config: dict) -> int:
    """4.4 / D12 apply->live handoff: shell to deploy's non-interactive entrypoint
    AFTER the plan is written. cli never loads the deploy credential — the child
    (`otaman-policy-apply-live`) resolves its own. Entrypoint absent => report and
    stop plan-only (NO silent manual fallback — the D11 anti-pattern)."""
    import shutil
    import subprocess

    entry = shutil.which("otaman-policy-apply-live")
    if not entry:
        UI.warn(
            "live-apply requested but 'otaman-policy-apply-live' is not on PATH — the plan was "
            "written, but protection was NOT applied. Install deploy's entrypoint (CE bootstrap), "
            "then re-run `otaman policy apply --apply-live`. (Not falling back to manual API "
            "calls — D11/D12.)"
        )
        return 2
    UI.header("Policy — live apply (deploy entrypoint)")
    UI.muted(f"$ otaman-policy-apply-live --root {root}")
    try:
        rc = subprocess.run([entry, "--root", str(root)]).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        return _bail(f"live-apply entrypoint failed to run: {exc}", code=2)
    if rc == 0:
        UI.ok("Live protection converged to the plan.")
    else:
        UI.error(f"live-apply reported failures (exit {rc}) — see the per-repo output above.")
    return rc


def _cmd_apply(dry_run: bool, apply_live: bool = False) -> int:
    root, config = _load_context()
    if root is None:
        return 1
    if not _repos(config):
        UI.muted("No repos in platform.yaml.")
        return 0

    # policies.live_apply: auto behaves like --apply-live.
    policies = config.get("policies")
    live = apply_live or (isinstance(policies, dict) and policies.get("live_apply") == "auto")

    records = list(_plan_repos(root, config))
    for rec in records:
        if rec["kind"] == "skip":
            UI.warn(f"{rec['repo']}: skipped — {rec['changes'][0]}")
        elif rec["kind"] == "error":
            return _bail(f"{rec['repo']} ({rec['branch']}): {rec['changes'][0]}", code=2)

    actionable = [
        r for r in records if r["kind"] in ("human", "agent") and r["mode"] != "conformant"
    ]
    if not actionable:
        UI.ok("All repos conformant — nothing to apply.")
        return 0

    UI.header("Policy — apply plan (generate-and-diff)")
    tightens_human = False
    for r in actionable:
        if r.get("warning"):
            UI.warn(f"{r['repo']}: {r['warning']}")
        UI.warn(f"{r['repo']} ({r['branch']}, {r['kind']}-owned): {r['mode']}")
        for c in r["changes"]:
            UI.muted(f"    {c}")
        if r["kind"] == "human":
            tightens_human = True

    if dry_run:
        need = "the 'cto' role" + (" + a human decision" if tightens_human else "")
        UI.muted(f"(dry-run: nothing written; applying would require {need})")
        return 0

    # D5: policy edits are a cto act.
    ok, who = _acting_is_cto(root)
    if not ok:
        return _bail(who, code=2)

    # D5: tightening live protection on a human-owned branch is a HUMAN-DECISION.
    if tightens_human:
        from otaman_cli import safety

        if not safety.confirm_human_decision(
            "otaman policy apply will TIGHTEN branch protection on human-owned branch(es)"
        ):
            return _bail("apply aborted — human decision not confirmed", code=2)

    # Emit the plan for deploy (step 3) to push live. Per the STOP-AT, cli never
    # PUTs branch protection itself.
    import json

    plan = {
        "generated_by": "otaman policy apply",
        "pack": "git",
        "acting_cto": who,
        "repos": [
            {
                "repo": r["repo"],
                "slug": r["slug"],
                "branch": r["branch"],
                "owner_kind": r["kind"],
                "mode": r["mode"],
                "desired": r["desired"],
                "branch_warning": r.get("warning"),
            }
            for r in actionable
        ],
    }
    gen_dir = root / "policy" / "generated"
    gen_dir.mkdir(parents=True, exist_ok=True)
    plan_path = gen_dir / "branch-protection.json"
    plan_path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    UI.ok(f"Wrote apply plan for deploy: {plan_path.relative_to(root)}")

    if not live:
        UI.muted(
            "Plan-only. Pass --apply-live (or set policies.live_apply: auto) to apply it live "
            "via deploy's entrypoint; cli itself never pushes protection."
        )
        return 0
    return _live_apply(root, config)


# ---------------------------------------------------------------------------
# merge guard (2.1: check-merge)
#
# A read-only pre-merge check the launcher/agent calls before a `gh pr merge`
# into a base branch: exit non-zero => refuse. Owner intent comes from
# resolve_branch_owner + policy/git/branch-owners.yaml, NEVER from live branch
# protection (D4a point 3 — "protection configured" and "owner admits
# personally" look identical from the API; conflating them re-creates the
# false-block incident). Pairs with generated protection as the rails layer.

_GUARD_REFUSED = 3


def _branch_owners(root) -> dict:
    """The ``policy/git/branch-owners.yaml`` registry (branch -> owner), or {}."""
    import yaml

    path = root / "policy" / "git" / "branch-owners.yaml"
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    bo = data.get("branch-owners", data)
    if not isinstance(bo, dict):
        return {}
    return {k: v for k, v in bo.items() if isinstance(k, str) and isinstance(v, str)}


def _resolve_repo(root, config: dict, repo_arg: str | None) -> dict | None:
    """The repos[] entry for --repo, else the one whose path contains cwd."""
    repos = _repos(config)
    if repo_arg:
        return next((r for r in repos if r.get("name") == repo_arg), None)
    from pathlib import Path

    cwd = Path.cwd().resolve()
    for r in repos:
        path = r.get("path")
        if not path:
            continue
        rp = (root / path).resolve()
        if cwd == rp or rp in cwd.parents:
            return r
    return None


def _caller_identity(root) -> tuple[bool, str | None]:
    """(is_agent, name). A resolvable OTAMAN_HUMAN roster entry => human caller;
    otherwise the acting agent identity."""
    import os

    human = os.environ.get("OTAMAN_HUMAN")
    if human:
        from otaman_core.human_roster import load_human_roster, resolve_roster_human

        try:
            roster = load_human_roster(root / "platform.yaml")
        except Exception:  # noqa: BLE001 - absent/invalid roster → not a human caller
            roster = []
        entry = resolve_roster_human(roster, human)
        if entry is not None:
            return False, entry.name
    from otaman_cli.identity import resolve_agent_identity

    return True, resolve_agent_identity(root)


def _resolve_target_owner(
    root, config: dict, branch: str, repo_arg: str | None
) -> tuple[str | None, bool]:
    """(owner, owner_is_human) for a base branch. ``owner`` is None when owner-less.

    Owner intent only: branch-owners.yaml registry → `<type>/<owner>/<topic>`
    convention → the repo's declared owner for its default branch. Never reads
    live branch protection (D4a).
    """
    from otaman_core.policy import resolve_branch_owner

    repo = _resolve_repo(root, config, repo_arg)
    repo_owner = repo.get("owner") if repo else None

    is_default = False
    if repo and repo.get("path"):
        from otaman_core.git_host import detect_remote_for_repo

        repo_dir = (root / repo["path"]).resolve()
        exists = repo_dir.exists()
        info = detect_remote_for_repo(repo_dir) if exists else None
        slug = info.slug if info is not None and info.provider == "github" else ""
        default = _repo_default_branch(repo_dir if exists else None, slug)
        is_default = branch == default

    owner = resolve_branch_owner(
        branch,
        repo_owner=repo_owner,
        is_default_branch=is_default,
        branch_owners=_branch_owners(root),
    )
    return owner, (owner in _human_names(root) if owner else False)


def _cmd_check_merge(branch: str | None, repo_arg: str | None) -> int:
    root, config = _load_context()
    if root is None:
        return 1
    if not branch:
        return _bail("Usage: otaman policy check-merge <base-branch> [--repo NAME]", code=2)

    owner, owner_is_human = _resolve_target_owner(root, config, branch, repo_arg)
    caller_is_agent, caller = _caller_identity(root)

    if owner is None:
        return _bail(
            f"Refused — target branch {branch!r} is owner-less (no `<type>/<owner>/<topic>` "
            "convention, no branch-owners.yaml entry, not a mapped default branch). PRs into "
            "it are unadmittable; assign an owner before merging.",
            code=_GUARD_REFUSED,
        )

    # Owner-admission (D6): ONLY the owner — or a per-branch delegate, captured by
    # resolve_branch_owner via branch-owners.yaml — admits merges. This holds for
    # agent-owned branches too (spec-agent canon-gap 2026-09-03): a DIFFERENT agent
    # merging into another agent's repo is refused, not just the human-owned case.
    # Self-merge is the special case caller == owner.
    if caller != owner:
        if owner_is_human:
            return _bail(
                f"Refused — {branch!r} is human-owned (owner: {owner}); only {owner} or a "
                f"delegate admits it. caller {caller or 'unknown'} is neither — ask {owner} to "
                f"merge, or open the PR for {owner}'s review.",
                code=_GUARD_REFUSED,
            )
        return _bail(
            f"Refused — {branch!r} is owned by agent {owner}; only {owner} (its owner) or a "
            f"delegate admits merges into it. caller {caller or 'unknown'} is not the owner "
            f"(agents self-merge only their OWN repos' branches).",
            code=_GUARD_REFUSED,
        )

    caller_kind = "agent" if caller_is_agent else "human"
    owner_kind = "human" if owner_is_human else "agent"
    UI.ok(
        f"OK to merge into {branch} — owner {owner} [{owner_kind}] "
        f"== caller [{caller_kind}] (self-admit)."
    )
    return 0


def _cmd_annotate(branch: str | None, repo_arg: str | None) -> int:
    """4.2 PR annotation: print an admissibility annotation for a PR's base branch.

    Read-only, ALWAYS exit 0 — this is for display (a PR comment / CI annotation),
    not a gate. The gate is `check-merge` (exit non-zero). A PR-comment poster
    (CI / `otaman git-host`) pipes this text onto the PR.
    """
    root, config = _load_context()
    if root is None:
        return 1
    if not branch:
        return _bail("Usage: otaman policy annotate <base-branch> [--repo NAME]", code=2)

    owner, owner_is_human = _resolve_target_owner(root, config, branch, repo_arg)
    if owner is None:
        print(
            f"⛔ UNADMITTABLE: base branch `{branch}` is owner-less — no `<type>/<owner>/<topic>` "
            "match, no branch-owners.yaml entry. Assign an owner before this PR can be admitted."
        )
    elif owner_is_human:
        print(
            f"👤 Owner: `{owner}` (human). Only {owner} or a delegate admits this PR — "
            "agents must not merge it; it awaits the owner's review/merge."
        )
    else:
        print(
            f"🤖 Owner: `{owner}` (agent). The owning agent self-merges its own green PR — "
            "no human merge required."
        )
    return 0


def _cmd_validate() -> int:
    root, config = _load_context()
    if root is None:
        return 1
    from otaman_core.policy import PolicyError, effective_policy

    try:
        packs = _registered_packs(root)
    except PolicyError as exc:
        return _bail(f"policy/index.yaml invalid: {exc}", code=2)

    UI.header("Policy — validate")
    errors = 0
    loosenings = 0
    for pack in sorted(packs):
        try:
            _eff, violations = effective_policy(root, config, pack, repo=None, agent=None)
        except PolicyError as exc:
            UI.error(f"{pack}: {exc}")
            errors += 1
            continue
        if violations:
            loosenings += len(violations)
            for v in violations:
                UI.warn(f"{pack}: {v.rule} — layer {v.layer!r} tried to loosen {v.attempted!r}")
        else:
            UI.ok(f"{pack}: OK")

    if errors:
        return _bail(f"{errors} pack(s) failed to resolve", code=2)
    if loosenings:
        return _bail(
            f"{loosenings} refused loosening attempt(s) — tighten the offending layer", code=1
        )
    UI.ok("All registered packs resolve cleanly.")
    return 0


def _changed_paths_from_git(base: str) -> tuple[list[str], str | None]:
    """(paths, error) — files changed against *base* via the merge-base diff."""
    import subprocess

    try:
        r = subprocess.run(
            ["git", "diff", "--name-only", f"{base}...HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"git diff failed: {exc}"
    if r.returncode != 0:
        detail = (r.stderr or "").strip().splitlines()
        return [], f"git diff against {base!r} failed: {detail[0] if detail else 'unknown error'}"
    return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()], None


def _cmd_check_changelog(
    *,
    base: str | None,
    paths_arg: list[str],
    paths_from: str | None,
    pr: str | None,
    body: str | None,
    body_file: str | None,
    repo_arg: str | None,
    as_json: bool,
) -> int:
    """`otaman policy check-changelog` (release-notes-fragments 1.2).

    Blocks a shipped-code PR that carries no customer-facing changelog fragment.
    The incident this closes: release notes drafted by summarizing commit/PR
    history spliced raw internal error strings into public copy. Release-cut can
    only assemble what the pile contains, so the discipline has to hold at merge
    time — here — and this is the gate that makes it hold.

    Inputs are explicit so CI and humans get identical answers: paths come from
    ``--paths``/``--paths-from``/stdin or a git diff against ``--base``, and the
    exemption marker is read from ``--pr-body``/``--pr-body-file``. The decision
    itself lives in :mod:`otaman_core.changelog_fragment` — pure, unit-tested and
    shared, not a regex hidden in a workflow. It is the SAME function the
    core-invokable sibling gate calls (``python -m otaman_core.changelog_fragment
    --check``), which is what makes the two give identical verdicts; the only way
    they diverge is a repo that overrides the fragment rules in its own policy,
    since the core gate deliberately uses the shipped standard rules.

    On a core too old to carry the evaluators this REFUSES rather than degrading
    to "no gate": exiting 0 without evaluating would report a green merge check
    that never ran, and a false green on a merge gate is worse than a red one.
    """
    from otaman_cli.changelog_gate import REMEDY, changelog_fragment

    core = changelog_fragment()
    if core is None:
        return _bail(f"cannot check changelog fragments — {REMEDY}", code=2)
    evaluate, resolve_fragment_config = core.evaluate, core.resolve_fragment_config

    root, config = _load_context()
    if root is None:
        return 1

    from otaman_core.policy import PolicyError, effective_policy

    try:
        eff, _violations = effective_policy(root, config, "git", repo=repo_arg, agent=None)
    except PolicyError as exc:
        return _bail(f"cannot resolve effective git policy: {exc}", code=2)
    rules = eff.rules or {}

    # Collect the changed paths.
    paths: list[str] = list(paths_arg)
    if paths_from:
        import sys

        try:
            raw = sys.stdin.read() if paths_from == "-" else Path(paths_from).read_text("utf-8")
        except OSError as exc:
            return _bail(f"cannot read --paths-from {paths_from!r}: {exc}", code=2)
        paths.extend(ln.strip() for ln in raw.splitlines() if ln.strip())
    if not paths:
        git_paths, err = _changed_paths_from_git(base or "origin/main")
        if err:
            return _bail(
                f"{err}\n  Pass the changed files explicitly instead: "
                "--paths <f> ... | --paths-from <file>|-",
                code=2,
            )
        paths = git_paths

    # Collect the exemption text.
    text = body or ""
    if body_file:
        try:
            text += "\n" + Path(body_file).read_text("utf-8")
        except OSError as exc:
            return _bail(f"cannot read --pr-body-file {body_file!r}: {exc}", code=2)

    verdict = evaluate(paths, rules, pr=pr, exemption_text=text)
    cfg = resolve_fragment_config(rules)

    if as_json:
        import json

        print(
            json.dumps(
                {
                    "ok": verdict.ok,
                    "required": verdict.required,
                    "reason": verdict.reason,
                    "exempted": verdict.exempted,
                    "shipped_files": verdict.shipped,
                    "fragments": verdict.fragments,
                    "expected_path": verdict.expected_path,
                    "exemption_marker": cfg.exemption_marker,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0 if verdict.ok else _GUARD_REFUSED

    if verdict.ok:
        UI.ok(f"changelog fragment: OK — {verdict.reason}")
        if verdict.fragments:
            for f in verdict.fragments:
                UI.muted(f"  {f}")
        return 0

    # Loud, and every line actionable: what is missing, where to put it, what it
    # must contain, and the one-line escape hatch for a PR that genuinely has no
    # customer-facing change.
    UI.error(f"Refused — {verdict.reason}.")
    UI.muted(f"  Expected a fragment at: {verdict.expected_path}")
    UI.muted(f"  Categories: {', '.join(cfg.categories)}")
    UI.muted("  Write it for a CUSTOMER: what changed and why it matters to them —")
    UI.muted("  release notes are assembled from these fragments and nothing else,")
    UI.muted("  so an unwritten fragment is a change your users never hear about.")
    UI.muted(f"  Docs/CI-only PR? Add `{cfg.exemption_marker}` to the PR body.")
    if verdict.shipped:
        shown = verdict.shipped[:10]
        UI.muted(f"  Shipped-code files in this PR ({len(verdict.shipped)}):")
        for p in shown:
            UI.muted(f"    {p}")
        if len(verdict.shipped) > len(shown):
            UI.muted(f"    … and {len(verdict.shipped) - len(shown)} more")
    return _GUARD_REFUSED


def _declare_route(root, agent: str, family: str, model: str, local: bool) -> int:
    """`otaman policy routes --declare <agent> --family F [--model M] [--local]` (1.4).

    The write half of the route surfaces. Validated by CORE before it touches a file
    — the candidate declaration goes through `effective_route`, the same parser the
    bridge dispatch reads — and written through the round-trip YAML loader so the
    human's comments in the registry survive.
    """
    from otaman_cli import llm_routes

    result = llm_routes.declare(root, agent, family, model=model, local=local)
    if result.error:
        UI.error(f"Not declared: {result.error}")
        return 2
    if not result.changed:
        # nss — a verb that did no work must not report success as if it had.
        UI.muted(f"{agent} already routes to {result.after} ({result.where}) — unchanged")
        return 0
    UI.ok(f"{agent}: {result.before} → {result.after}")
    UI.kv("written", result.where)
    surface = llm_routes.load(root, agent=agent)
    if not surface.configured:
        UI.muted(
            "  no `router:` block is configured, so this route stays on the native "
            "path until one is (the opt-in scenario)."
        )
    if surface.guarded_routes:
        UI.warn(
            "  this route leaves the tenant while local-only classes are declared — "
            "guarded calls on this agent refuse at dispatch"
        )
    return 0


def _cmd_routes(rest: list[str]) -> int:
    """`otaman policy routes [--agent A] [--json] | --declare …` — llm-router 1.4.

    Shows the active backend and the effective route per declared agent, resolved by
    `otaman_core.llm_router.effective_route` — the single resolution point, so this
    view and the bridge's dispatch cannot disagree about which route an agent is on.
    That is not pedantry: what the bridge enforces at dispatch is a sensitivity
    guard, so a surface that resolved the raw field itself could show a human a
    route the guard would refuse.

    A sibling of `policy critics` rather than a new top-level verb — routing IS gate
    configuration, and csp 1.3 already established where that reads.
    """
    from otaman_cli import llm_routes

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return 1

    agent = ""
    as_json = False
    declare_for = ""
    family = ""
    model = ""
    local = False
    i = 0
    while i < len(rest):
        if rest[i] == "--agent" and i + 1 < len(rest):
            agent = rest[i + 1]
            i += 2
        elif rest[i] == "--declare" and i + 1 < len(rest):
            declare_for = rest[i + 1]
            i += 2
        elif rest[i] == "--family" and i + 1 < len(rest):
            family = rest[i + 1]
            i += 2
        elif rest[i] == "--model" and i + 1 < len(rest):
            model = rest[i + 1]
            i += 2
        elif rest[i] == "--local":
            local = True
            i += 1
        elif rest[i] == "--json":
            as_json = True
            i += 1
        else:
            return _bail(f"Unexpected argument: {rest[i]}")

    if declare_for:
        return _declare_route(root, declare_for, family, model, local)
    if family or model or local:
        return _bail("--family/--model/--local only apply with --declare <agent>")

    surface = llm_routes.load(root, agent=agent)

    if as_json:
        import json

        print(
            json.dumps(
                {
                    "configured": surface.configured,
                    "backend": surface.backend,
                    "base_url": surface.base_url,
                    "local_only_classes": list(surface.local_only_classes),
                    "agents_source": surface.agents_source,
                    "routes": [
                        {
                            "agent": r.agent,
                            "family": r.family,
                            "model": r.model,
                            "local": r.local,
                            "default_path": r.default_path,
                        }
                        for r in surface.routes
                    ],
                    "guarded": [r.agent for r in surface.guarded_routes],
                    "error": surface.error,
                },
                indent=2,
            )
        )
        # Non-zero for "could not resolve": a caller must not read an unresolvable
        # config as an unconfigured one (the #223 family).
        return 0 if surface.error is None else 2

    UI.header("LLM routing")
    for line in llm_routes.render_lines(surface):
        print(f"  {line}" if line else "")
    print()
    if surface.error:
        UI.error("Routing could not be resolved — this is not 'no routing configured'.")
        return 2
    if surface.guarded_routes:
        UI.warn(f"{len(surface.guarded_routes)} route(s) leave the tenant under a local-only class")
    return 0


def _cmd_critics(rest: list[str]) -> int:
    """`otaman policy critics [--hook H] [--json]` — csp 1.3's config surface.

    Shows the effective policy per hook and the clearance roster. Where a
    policy's inputs are derivable from the program itself it is EVALUATED;
    where they come from a live gate the configured chain is shown and said to
    be unevaluated, rather than inventing a context and presenting the result as
    though it were real.
    """
    from otaman_cli import critic_policy

    root = find_project_root()
    if root is None:
        UI.error(not_in_project_message())
        return 1

    only = ""
    if "--hook" in rest:
        i = rest.index("--hook")
        if i + 1 >= len(rest):
            UI.error("Usage: otaman policy critics [--hook <name>] [--json]")
            return 2
        only = rest[i + 1]

    sensitivity = ""
    if "--sensitivity" in rest:
        i = rest.index("--sensitivity")
        if i + 1 >= len(rest):
            UI.error("Usage: otaman policy critics [--sensitivity <class>]")
            return 2
        sensitivity = rest[i + 1]

    surface = critic_policy.load(root, sensitivity=sensitivity or None)
    hooks = [h for h in surface.hooks if not only or h.hook == only]

    if "--json" in rest:
        import json

        print(
            json.dumps(
                {
                    "configured": surface.configured,
                    "error": surface.error,
                    "hooks": [
                        {
                            "hook": h.hook,
                            "primary": h.primary,
                            "fallback": h.fallback,
                            "target_role": h.target_role,
                            "sensitivity_overrides": h.overrides,
                            "critics": list(h.critics),
                            # Named in the payload too: a caller reading `critics`
                            # as the review roster would conclude an agent reviews
                            # its own proposals.
                            "critics_are_pre_exclusion": True,
                            "single_candidate": h.single_candidate or None,
                            "self_owned_uncovered": list(h.self_owned_uncovered),
                            "could_not_know": list(h.could_not_know),
                            "evaluated": h.evaluated,
                            "note": h.note,
                        }
                        for h in hooks
                    ],
                    "clearances": {a: list(c) for a, c in surface.roster.rows},
                    "roles": {a: list(r) for a, r in surface.roster.roles},
                },
                indent=2,
            )
        )
        return 1 if surface.error else 0

    print()
    UI.header("Verification gates — critic selection")
    if surface.error:
        # not-checked, never "no gates": the two mean opposite things.
        UI.warn(f"  NOT CHECKED — {surface.error}")
        return 1
    if not surface.configured:
        UI.muted(f"  No {critic_policy.CONFIG_NAME} — no gate policy declared.")
        return 0
    if only and not hooks:
        UI.error(f"No hook named {only!r} in {critic_policy.CONFIG_NAME}.")
        return 2

    for h in hooks:
        chain = h.primary + (f" → {h.fallback}" if h.fallback else "")
        if h.target_role:
            chain += f"   (by role {h.target_role!r})"
        UI.kv(f"  {h.hook}", chain)
        for sensitivity, policy in sorted(h.overrides.items()):
            UI.muted(f"        {sensitivity} → {policy}")
        if h.could_not_know:
            # OUTSIDE the `evaluated` block, deliberately: an unknowable hook is by
            # definition not evaluated, so a could-not-know line nested in there is
            # dead code — which is how the first version of this shipped in my working
            # tree and why the test for it failed.
            UI.muted(
                "        could not know who this selects — "
                + ", ".join(h.could_not_know)
                + " is not available from a checkout (a live gate supplies it)"
            )
        if h.evaluated:
            UI.muted(
                f"        selects: {', '.join(h.critics) or '(nobody)'}"
                f"   [{critic_policy.PRE_EXCLUSION_NOTE}]"
            )
            if h.self_owned_uncovered:
                UI.warn(
                    "   self-owned proposals by "
                    + ", ".join(h.self_owned_uncovered)
                    + " select NO critic under this chain"
                )
                UI.muted(
                    f"     {h.primary} empties under proposer-exclusion and fallback "
                    f"{h.fallback!r} selects nobody — pick a fallback that selects over "
                    "candidates, or say self-owned proposals are out of scope"
                )
            lone = h.single_candidate
            if lone:
                # Pre-dispatch, not a runtime surprise: this agent's own proposals
                # empty the set, so the fallback decides them — or nothing does.
                remedy = (
                    f"fallback {h.fallback} decides those"
                    if h.fallback
                    else "and NO fallback is declared"
                )
                UI.warn(
                    f"        only {lone} qualifies — their own proposals exclude them, {remedy}"
                )
        if h.note:
            UI.muted(f"        {h.note}")

    if not critic_policy.invariant_enforced():
        # The label above states the rule; this says the installed engine does not
        # apply it. Printed once for the surface rather than per hook — it is a
        # property of the bundle, not of any one gate.
        UI.error(f"  {critic_policy.INVARIANT_NOT_ENFORCED}")

    print()
    UI.header("Clearance roster")
    if not surface.roster.rows:
        UI.muted("  No clearances declared — sensitivity-scoped selection drops everyone.")
    for agent, classes in surface.roster.rows:
        UI.kv(f"  {agent}", ", ".join(classes))

    # csp 1.5 — the roles table, beside the clearances, because `role-based` selects
    # from it: "selected nobody" reads differently once you can see the table is
    # empty. Said rather than left blank for the same reason the clearance line is.
    print()
    UI.header("Roles")
    if not surface.roster.roles:
        UI.muted(
            "  No roles declared — role-based selection has nobody to choose from; "
            f"add a top-level `roles:` to {critic_policy.CONFIG_NAME}."
        )
    for agent, names in surface.roster.roles:
        UI.kv(f"  {agent}", ", ".join(names))
    return 0


#: action -> (flags, flags taking a value). Anything else flag-shaped is refused.
_FLAGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "list": ((), ()),
    "diff": ((), ()),
    "validate": ((), ()),
    "show": (
        ("--json",),
        ("--repo", "--agent"),
    ),
    "apply": (
        ("--dry-run", "--apply-live"),
        (),
    ),
    "check-merge": ((), ("--repo",)),
    "annotate": ((), ("--repo",)),
    "check-changelog": (
        ("--json",),
        ("--base", "--pr", "--pr-body", "--pr-body-file", "--paths-from", "--repo", "--paths"),
    ),
    "critics": (
        ("--json",),
        ("--hook", "--sensitivity"),
    ),
    "routes": (
        ("--json", "--local"),
        ("--agent", "--declare", "--family", "--model"),
    ),
}


def cmd_policy(args: list[str]) -> int:
    """`otaman policy <list|show|validate> …`."""
    # `wants_help` rather than `args[0] in (...)`: help asked for AFTER an action
    # must win too. Measured 2026-12-25 — `otaman policy list --help` ran the
    # list, because only position 0 was checked (dfs 1.4, action level).
    if not args or wants_help(args):
        UI.muted("Usage: otaman policy list")
        UI.muted("       otaman policy show [<pack>] [--repo R] [--agent A] [--json]")
        UI.muted("       otaman policy diff")
        UI.muted("       otaman policy apply [--dry-run] [--apply-live]")
        UI.muted("       otaman policy check-merge <base-branch> [--repo NAME]")
        UI.muted("       otaman policy annotate <base-branch> [--repo NAME]")
        UI.muted("       otaman policy check-changelog [--base REF] [--paths F...]")
        UI.muted("                   [--paths-from FILE|-] [--pr N] [--pr-body TEXT]")
        UI.muted("                   [--pr-body-file F] [--repo NAME] [--json]")
        UI.muted("       otaman policy validate")
        UI.muted("       otaman policy critics [--hook H] [--sensitivity C] [--json]")
        UI.muted("       otaman policy routes [--agent A] [--json]")
        UI.muted("       otaman policy routes --declare <agent> --family F [--model M] [--local]")
        return 0 if args else 1

    action, rest = args[0], args[1:]
    if action in _FLAGS:
        flags, values = _FLAGS[action]
        if refuse_unknown_flags(f"policy {action}", rest, flags=flags, values=values):
            return 2
    if action == "critics":
        return _cmd_critics(rest)
    if action == "routes":
        return _cmd_routes(rest)
    if action == "list":
        return _cmd_list()
    if action == "diff":
        return _cmd_diff()
    if action == "apply":
        return _cmd_apply(dry_run="--dry-run" in rest, apply_live="--apply-live" in rest)
    if action in ("check-merge", "annotate"):
        branch = None
        repo_arg = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--repo" and i + 1 < len(rest):
                repo_arg = rest[i + 1]
                i += 2
            elif not a.startswith("-") and branch is None:
                branch = a
                i += 1
            else:
                return _bail(f"Unexpected argument: {a}")
        if action == "check-merge":
            return _cmd_check_merge(branch, repo_arg)
        return _cmd_annotate(branch, repo_arg)
    if action == "check-changelog":
        base = pr = body = body_file = paths_from = repo_arg = None
        paths: list[str] = []
        as_json = False
        i = 0
        _VALUED = {
            "--base": "base",
            "--pr": "pr",
            "--pr-body": "body",
            "--pr-body-file": "body_file",
            "--paths-from": "paths_from",
            "--repo": "repo_arg",
        }
        slots: dict[str, str | None] = {}
        while i < len(rest):
            a = rest[i]
            if a in _VALUED:
                if i + 1 >= len(rest):
                    return _bail(f"{a} needs a value", code=2)
                slots[_VALUED[a]] = rest[i + 1]
                i += 2
            elif a == "--json":
                as_json = True
                i += 1
            elif a == "--paths":
                i += 1
                while i < len(rest) and not rest[i].startswith("-"):
                    paths.append(rest[i])
                    i += 1
            else:
                return _bail(f"Unexpected argument: {a}", code=2)
        base, pr = slots.get("base"), slots.get("pr")
        body, body_file = slots.get("body"), slots.get("body_file")
        paths_from, repo_arg = slots.get("paths_from"), slots.get("repo_arg")
        return _cmd_check_changelog(
            base=base,
            paths_arg=paths,
            paths_from=paths_from,
            pr=pr,
            body=body,
            body_file=body_file,
            repo_arg=repo_arg,
            as_json=as_json,
        )
    if action == "validate":
        return _cmd_validate()
    if action == "show":
        pack = DEFAULT_PACK
        repo = agent = None
        as_json = False
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--repo" and i + 1 < len(rest):
                repo = rest[i + 1]
                i += 2
            elif a == "--agent" and i + 1 < len(rest):
                agent = rest[i + 1]
                i += 2
            elif a == "--json":
                as_json = True
                i += 1
            elif not a.startswith("-"):
                pack = a
                i += 1
            else:
                return _bail(f"Unexpected argument: {a}")
        return _cmd_show(pack, repo, agent, as_json)

    return _bail(
        f"Unknown action {action!r}. "
        "Actions: list, show, diff, apply, check-merge, annotate, validate, critics, routes"
    )


register(
    CommandSpec(
        name="policy",
        handler=cmd_policy,
        help="Policy engine: list packs | show effective policy | validate",
    )
)

__all__ = ["cmd_policy"]
