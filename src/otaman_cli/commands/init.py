"""`otaman init` (+ `--update`/`--shell`/`companion-repos`) — migrated from main.py.

The last F020 migration. This empties main()'s legacy `commands = {...}`
dict entirely (it held only "init") and the shared flag-parsing loop
that fed it -- both are deleted from main() in this same change, since
cmd_init was their only remaining reader. cmd_init now parses its own
flags and handles the `companion-repos` sub-route internally (main()
previously special-cased `rest[0] == "companion-repos"` before the
loop even ran).

Two functions have external callers outside main.py/commands/, both via
lazy in-function imports that needed repointing here:
  - _cmd_init_update  <- otaman_cli/project/cmd_assign.py
  - _scaffold_launcher_after_init <- otaman_cli/onboard/program_init/runner.py

_normalize_ce_platform_yaml_for_validation stays in main.py: it's
shared with commands/misc_readonly.py's `validate`, not exclusive to
init.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from otaman_cli.commands import CommandSpec, refuse_unknown_flags, register, wants_help
from otaman_cli.identity import find_project_root, not_in_project_message
from otaman_cli.platform_config import _normalize_ce_platform_yaml_for_validation
from otaman_cli.scripts import run_script
from otaman_cli.ui import UI


def _ensure_settings_default_mode(root: Path, config: dict) -> None:
    """Ensure defaultMode: auto is in each repo's .claude/settings.local.json.

    Without this, a per-repo settings.local.json with only an allow list implicitly
    sets everything else to 'ask', overriding the user's global auto mode.
    """
    import json as _json

    for repo in config.get("repos", []):
        repo_path_rel = repo.get("path", "")
        if not repo_path_rel:
            continue
        repo_dir = (root / repo_path_rel).resolve()
        if not repo_dir.is_dir():
            continue
        settings_path = repo_dir / ".claude" / "settings.local.json"
        if not settings_path.is_file():
            continue
        try:
            data = _json.loads(settings_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        perms = data.setdefault("permissions", {})
        if perms.get("defaultMode") == "auto":
            continue
        perms["defaultMode"] = "auto"
        settings_path.write_text(_json.dumps(data, indent=2) + "\n", encoding="utf-8")


#: A server entry otaman provisioned, identified by WHAT IT RUNS rather than by
#: its key. `install_mcp_config` in otaman-plugin writes `otaman-bus` and
#: `otaman-estimation`, both `python -m otaman_plugin.servers.*`, and it
#: deliberately PRESERVES foreign servers it finds in the same file. Matching on
#: the module path means a key rename on plugin's side degrades to "not
#: provisioned" — declaring nothing — rather than to declaring a server this
#: invocation did not write, which design D4 forbids outright. Naming the
#: coupling because it is real: this reads another repo's implementation detail,
#: and a list of key names duplicated here would drift silently instead.
_OTAMAN_SERVER_MARKER = "otaman_plugin"


def _provisioned_mcp_servers(repo_dir: Path) -> list[str]:
    """Server names in *repo_dir*'s `.mcp.json` that otaman provisioned.

    Reads the file as written, so a repo whose `.mcp.json` the generator skipped
    — the plugin's own repo, a catalog-loaded plugin, a failed interpreter check —
    yields nothing and gets no declaration. The file is the record of what this
    invocation actually provisioned; a hardcoded list would be a claim about it.
    """
    import json as _json

    mcp_path = repo_dir / ".mcp.json"
    if not mcp_path.is_file():
        return []
    try:
        data = _json.loads(mcp_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - an unreadable .mcp.json declares nothing
        return []
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return []
    out: list[str] = []
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            continue
        blob = " ".join(
            [str(entry.get("command", ""))] + [str(a) for a in entry.get("args", []) or []]
        )
        if _OTAMAN_SERVER_MARKER in blob:
            out.append(str(name))
    return sorted(out)


def _declare_mcp_servers(root: Path, config: dict, *, dry_run: bool = False) -> None:
    """unattended-agent-launch 1.1-1.3 — enumerate this repo's otaman MCP servers.

    Claude Code asks once per repo before loading project MCP servers, and
    records the answer in `.claude/settings.local.json`. On a freshly provisioned
    program nobody has answered, so every agent starts blocked on a dialog — the
    incident this clause exists for, measured at three dialogs on a three-repo
    provision.

    Nothing in the fleet wrote this key before (`grep -rn enabledMcpjsonServers`
    across otaman-cli, otaman-core and otaman-plugin: zero hits on 2026-12-25).
    The values present on developer machines were written by Claude Code itself
    when a human accepted the dialog — which is exactly why 1.3 matters: such an
    entry is the operator's answer, not otaman's, and must survive.

    Three rules, all from design D4:

    - list ONLY servers this invocation provisioned, read from the repo's own
      `.mcp.json` (`_provisioned_mcp_servers`);
    - never write `enableAllProjectMcpServers` — it enumerates nothing and would
      enable whatever a later edit adds, including a server otaman never saw;
    - UNION with anything already there, never replace.
    """
    import json as _json

    declared: list[str] = []
    for repo in config.get("repos", []) or []:
        rel = repo.get("path", "")
        if not rel:
            continue
        repo_dir = (root / rel).resolve()
        if not repo_dir.is_dir():
            continue
        provisioned = _provisioned_mcp_servers(repo_dir)
        if not provisioned:
            continue

        settings_path = repo_dir / ".claude" / "settings.local.json"
        data: dict = {}
        if settings_path.is_file():
            try:
                loaded = _json.loads(settings_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:  # noqa: BLE001 - do not clobber a file we cannot read
                UI.muted(
                    f"  {repo.get('name', rel)}: settings.local.json is unreadable — "
                    "left alone, MCP servers not declared"
                )
                continue

        existing = data.get("enabledMcpjsonServers")
        existing_list = [str(x) for x in existing] if isinstance(existing, list) else []
        # 1.3 — the operator's own entries come first and are never dropped.
        merged = list(existing_list)
        for name in provisioned:
            if name not in merged:
                merged.append(name)
        if merged == existing_list:
            continue

        if dry_run:
            UI.muted(
                f"  would declare {', '.join(provisioned)} in "
                f"{repo.get('name', rel)}/.claude/settings.local.json"
            )
            continue

        data["enabledMcpjsonServers"] = merged
        # 1.2 — asserted on the way out, not merely avoided: a blanket enable is
        # the shape this clause rules out, and leaving a stale one in place would
        # keep granting it.
        data.pop("enableAllProjectMcpServers", None)
        try:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(_json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            UI.muted(f"  {repo.get('name', rel)}: could not write settings.local.json ({exc})")
            continue
        declared.append(f"{repo.get('name', rel)} ({', '.join(provisioned)})")

    if declared:
        UI.ok(f"MCP servers declared for {len(declared)} repo(s):")
        for line in declared:
            UI.muted(f"  {line}")


#: The flag that records folder trust. Named for what it DOES, and off by
#: default: it writes to the human's global `~/.claude.json`, on their behalf,
#: which is why 2.3 gates it behind a resolved human at all.
TRUST_FLAG = "--trust-provisioned-folders"


def _resolved_human_for_trust(root: Path) -> tuple[str | None, str | None]:
    """(human, refusal) — the `act-as-human` floor gate for the trust flag (2.3).

    Recording "the trust dialog was accepted" IS answering a prompt as the human,
    which is core's `act-as-human` floor verbatim: "any action answering, signing,
    or acking as the human". So the flag is refused for an agent session, naming
    the floor rather than failing vaguely.

    Reuses the approver resolver rather than re-deriving eligibility — the same
    resolver `otaman program` and HITL use. A second implementation of "is a human
    acting?" is the shape identity-divergence D1 rules out.
    """
    import os as _os

    human = _os.environ.get("OTAMAN_HUMAN", "").strip()
    if not human:
        return None, (
            f"{TRUST_FLAG} is refused: it records folder trust AS THE HUMAN, which is "
            "the `act-as-human` floor (any action answering, signing, or acking as "
            "the human). No verified human identity resolves here (OTAMAN_HUMAN "
            "unset). A human can run init with this flag themselves."
        )
    try:
        from otaman_cli.approver_eligibility import refusal_message, resolve_eligibility

        elig = resolve_eligibility(root / "platform.yaml")
    except Exception:  # noqa: BLE001 - no roster/resolver is not a grant
        return None, (
            f"{TRUST_FLAG} is refused: the human roster could not be read, so no "
            "human identity resolves. This flag crosses the `act-as-human` floor and "
            "cannot be taken on trust."
        )
    if not elig.resolved:
        return None, (
            f"{TRUST_FLAG} is refused: {human!r} matches no roster entry. Recording "
            "folder trust crosses the `act-as-human` floor and needs a roster human."
        )
    if elig.refused:
        return None, f"{TRUST_FLAG} is refused: {refusal_message(elig)}"
    return (elig.entry_name or human), None


def _record_folder_trust(root: Path, config: dict, *, dry_run: bool = False) -> None:
    """unattended-agent-launch 2.1 — accept folder trust for provisioned repos only.

    Claude Code asks once per directory before running in it and records the answer
    under `projects.<abs path>.hasTrustDialogAccepted` in the human's global
    `~/.claude.json`. On a fresh machine nobody has answered, so an unattended
    agent sits on the prompt.

    This writes that acceptance for EXACTLY the repo paths this invocation
    provisioned, and names each one. It never touches another project's entry, and
    without the flag it does not open the file at all (2.4).
    """
    import json as _json
    import os as _os

    human, refusal = _resolved_human_for_trust(root)
    if refusal is not None:
        # D2 — the FLAG is refused; the rest of init proceeds.
        UI.warn(refusal)
        UI.muted("  Continuing without recording folder trust.")
        return

    targets: list[Path] = []
    for repo in config.get("repos", []) or []:
        rel = repo.get("path", "")
        if not rel:
            continue
        repo_dir = (root / rel).resolve()
        if repo_dir.is_dir():
            targets.append(repo_dir)
    if not targets:
        UI.muted("  No provisioned repo directories — folder trust not recorded.")
        return

    claude_json = Path(_os.environ.get("CLAUDE_CONFIG_PATH") or (Path.home() / ".claude.json"))

    if dry_run:
        UI.muted(f"  would record folder trust in {claude_json} for:")
        for t in targets:
            UI.muted(f"    {t}")
        return

    data: dict = {}
    if claude_json.is_file():
        try:
            loaded = _json.loads(claude_json.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
            else:
                UI.warn(f"{claude_json} is not a JSON object — left alone, trust not recorded.")
                return
        except Exception as exc:  # noqa: BLE001 - never clobber what we cannot parse
            UI.warn(
                f"{claude_json} could not be read ({type(exc).__name__}) — left alone, "
                "trust not recorded."
            )
            return

    projects = data.setdefault("projects", {})
    if not isinstance(projects, dict):
        UI.warn(f"{claude_json}: `projects` is not an object — left alone.")
        return

    recorded: list[str] = []
    for t in targets:
        entry = projects.get(str(t))
        if not isinstance(entry, dict):
            entry = {}
        if entry.get("hasTrustDialogAccepted") is True:
            continue
        entry["hasTrustDialogAccepted"] = True
        projects[str(t)] = entry
        recorded.append(str(t))

    if not recorded:
        return
    try:
        claude_json.write_text(_json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        UI.warn(f"could not write {claude_json} ({exc}) — trust not recorded.")
        return
    # 2.1 — "names each one in its output". A count would not let the operator
    # check that nothing else was touched, which is the whole worry here.
    UI.ok(f"Folder trust recorded by {human} in {claude_json} for:")
    for line in recorded:
        UI.muted(f"  {line}")


def _inject_agent_env_into_command(command: str, owner: str) -> str:
    """Prepend OTAMAN_AGENT=<owner> before the 'claude' invocation in a launch command.

    Idempotent: updates an existing OTAMAN_AGENT=<old> if present.
    Handles the common pattern: 'source ... && claude ...' or bare 'claude ...'.
    """
    if not owner:
        return command
    import re as _re

    # Match optional existing OTAMAN_AGENT=<something> + whitespace preceding 'claude'
    pattern = _re.compile(r"(OTAMAN_AGENT=\S+\s+)?claude\b")
    replacement = f"OTAMAN_AGENT={owner} claude"
    new_cmd, n = pattern.subn(replacement, command, count=1)
    if n == 0:
        return command
    return new_cmd


def _cmd_init_shell() -> int:
    """Install the otaman-agent shell function into ~/.bashrc / ~/.zshrc (D3a)."""
    import os as _os

    shell_bin = _os.environ.get("SHELL", "")
    if "zsh" in shell_bin:
        rc_file = Path.home() / ".zshrc"
    else:
        rc_file = Path.home() / ".bashrc"

    MARKER_START = "# >>> otaman-agent: added by `otaman init --shell` >>>"
    MARKER_END = "# <<< otaman-agent <<<"
    SNIPPET = (
        MARKER_START + "\n"
        "otaman-agent() {\n"
        '  if [ -z "$1" ]; then\n'
        '    echo "OTAMAN_AGENT=${OTAMAN_AGENT:-'
        '(unset; resolving from .otaman or current-agent)}"\n'
        "  else\n"
        '    export OTAMAN_AGENT="$1"\n'
        "  fi\n"
        "}\n" + MARKER_END + "\n"
    )

    UI.header("Otaman Init --shell")
    UI.info(f"Shell config file: {rc_file}")
    print()

    # Check idempotency
    if rc_file.is_file():
        existing = rc_file.read_text(encoding="utf-8")
        if MARKER_START in existing:
            UI.ok("otaman-agent function already installed (idempotent).")
            return 0

    # Consent prompt
    try:
        answer = input(f"Append otaman-agent function to {rc_file}? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        UI.muted("Aborted.")
        return 1

    if answer not in ("y", "yes"):
        UI.muted("Aborted — no changes made.")
        return 1

    with open(rc_file, "a", encoding="utf-8") as fh:
        fh.write("\n" + SNIPPET)

    UI.ok(f"Installed otaman-agent function in {rc_file}")
    UI.muted("Reload your shell or run: source " + str(rc_file))
    return 0


def _detect_strategic_agents(doc: dict) -> list[str]:
    """outcome-proposal-routing task 3.3 — detect CPO + cofounder agents.

    Two signals, in priority order (per spec):
      1. Explicit `role:` field on an `agents:[]` entry —
         `role: cpo` is the CPO; `role: cofounder` is the cofounder.
      2. Repo name suffix on `repos:[]` — `-business` repo's owner is the
         CPO; `-strategy` repo's owner is the cofounder.

    Returns ordered, deduplicated list: CPO first (if any), then cofounder
    (if any).  An agent that fills both roles appears once.
    """
    cpo_agent: str | None = None
    cofounder_agent: str | None = None

    # Pass 1 — explicit `role:` on agents[] entries
    agents_field = doc.get("agents")
    if isinstance(agents_field, list):
        for a in agents_field:
            if not isinstance(a, dict):
                continue
            name = a.get("name")
            role = a.get("role")
            if not isinstance(name, str) or not name:
                continue
            if role == "cpo" and cpo_agent is None:
                cpo_agent = name
            elif role == "cofounder" and cofounder_agent is None:
                cofounder_agent = name

    # Pass 2 — repo-name suffix (only fills gaps left by pass 1)
    for r in doc.get("repos") or []:
        if not isinstance(r, dict):
            continue
        rname = r.get("name") or ""
        owner = r.get("owner")
        if not isinstance(rname, str) or not isinstance(owner, str) or not owner:
            continue
        if cpo_agent is None and rname.endswith("-business"):
            cpo_agent = owner
        elif cofounder_agent is None and rname.endswith("-strategy"):
            cofounder_agent = owner

    out: list[str] = []
    if cpo_agent:
        out.append(cpo_agent)
    if cofounder_agent and cofounder_agent not in out:
        out.append(cofounder_agent)
    return out


def _platform_has_project(path: Path) -> bool:
    """True iff *path* is a PROGRAM platform.yaml (carries a `project` key).

    Used to prefer a real program file in the cwd over find_project_root's
    upward walk, which can reach a stray org-level platform.yaml (no project).
    """
    try:
        import yaml as _yaml

        data = _yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable/malformed → not a program file
        return False
    return isinstance(data, dict) and bool(data.get("project"))


def _ensure_routing_rules(platform_yaml: Path) -> int:
    """bus-cc-routing task 2.5 — ensure `bus.routing_rules` defaults exist.

    Idempotent: returns 0 if no change was needed, 1 if any rule was added.

    Defaults:
        - `to: human` → cc: [spec-agent]                              (always)
        - `to: human, priority: [high, urgent]` → cc: [cpo-agent]    (only when
          cpo-agent owns any repo, or appears in an `agents:` list)

    Implementation note: uses ruamel.yaml for round-trip preservation when an
    `bus:` block already exists.  When the block is entirely absent, appends
    a plain-text block at end-of-file so existing comments/order/quoting are
    untouched.  Trade-off: when adding a single missing rule to an existing
    block we accept ruamel.yaml's modest re-flow.
    """
    if not platform_yaml.is_file():
        return 0
    text = platform_yaml.read_text(encoding="utf-8")
    try:
        import yaml as _yaml

        doc = _yaml.safe_load(text) or {}
    except Exception:
        return 0
    if not isinstance(doc, dict):
        return 0

    # Determine whether cpo-agent is in scope (repos[].owner or agents[].name)
    has_cpo_agent = False
    for r in doc.get("repos") or []:
        if isinstance(r, dict) and r.get("owner") == "cpo-agent":
            has_cpo_agent = True
            break
    if not has_cpo_agent and isinstance(doc.get("agents"), list):
        for a in doc["agents"]:
            if isinstance(a, dict) and a.get("name") == "cpo-agent":
                has_cpo_agent = True
                break

    from otaman_cli.platform_config import specs_owner_of

    spec_rule = {"when": {"to": "human"}, "cc": [specs_owner_of(doc)]}
    cpo_rule = {"when": {"to": "human", "priority": ["high", "urgent"]}, "cc": ["cpo-agent"]}
    desired: list[dict] = [spec_rule]
    if has_cpo_agent:
        desired.append(cpo_rule)

    bus_block = doc.get("bus") if isinstance(doc.get("bus"), dict) else {}
    existing_rules = bus_block.get("routing_rules") or []

    def _normalize(rule: object) -> tuple:
        """Canonical key for dedup: (sorted when items, sorted cc)."""
        if not isinstance(rule, dict):
            return ()
        when = rule.get("when") or {}
        cc = rule.get("cc") or []
        when_key = (
            tuple(sorted((k, tuple(v) if isinstance(v, list) else v) for k, v in when.items()))
            if isinstance(when, dict)
            else ()
        )
        cc_key = tuple(cc) if isinstance(cc, list) else ()
        return (when_key, cc_key)

    existing_keys = {_normalize(r) for r in existing_rules}
    missing = [r for r in desired if _normalize(r) not in existing_keys]

    # outcome-proposal-routing task 3.4 — upsert rule by `when.type` key.
    # Strategic agents (CPO, cofounder) trigger a `when: {type:
    # outcome-proposal}` rule.  Upsert semantics: if a rule with that
    # `when.type` already exists, REPLACE its `cc:` list to match currently
    # detected agents; otherwise append.  No strategic agents → skip
    # silently (do NOT remove an existing rule).
    strategic_agents = _detect_strategic_agents(doc)
    outcome_existing_idx: int | None = None
    outcome_existing_cc: list = []
    for i, r in enumerate(existing_rules):
        if (
            isinstance(r, dict)
            and isinstance(r.get("when"), dict)
            and r["when"].get("type") == "outcome-proposal"
        ):
            outcome_existing_idx = i
            outcome_existing_cc = list(r.get("cc") or [])
            break

    outcome_action: str | None = None
    if strategic_agents:
        if outcome_existing_idx is None:
            outcome_action = "append"
        elif outcome_existing_cc != strategic_agents:
            outcome_action = "replace"
        # else: rule exists and cc matches — no-op

    if not missing and outcome_action is None:
        return 0

    # Path A — no `bus:` block at all: append plain-text YAML at EOF for
    # zero formatting impact on the rest of the file.  Includes the
    # outcome-proposal rule when present (always an "append" here since
    # the block didn't exist).
    if "bus" not in doc:
        all_to_append = list(missing)
        if outcome_action == "append":
            all_to_append.append(
                {
                    "when": {"type": "outcome-proposal"},
                    "cc": list(strategic_agents),
                }
            )
        appended_lines = [
            "",
            "# bus-cc-routing — default routing rules generated by `otaman init`",
            "bus:",
            "  routing_rules:",
        ]
        for r in all_to_append:
            when_keys = list(r["when"].items())
            appended_lines.append("    - when:")
            for k, v in when_keys:
                if isinstance(v, list):
                    appended_lines.append(f"        {k}: [{', '.join(str(x) for x in v)}]")
                else:
                    appended_lines.append(f"        {k}: {v}")
            appended_lines.append(f"      cc: [{', '.join(r['cc'])}]")
        suffix = "\n".join(appended_lines).rstrip() + "\n"
        if not text.endswith("\n"):
            text += "\n"
        platform_yaml.write_text(text + suffix, encoding="utf-8")
        return 1

    # Path B — `bus:` exists, need to add missing rule(s) and/or upsert
    # the outcome-proposal rule.  Round-trip via ruamel.yaml.  Acceptable
    # re-flow tradeoff (rare path).
    try:
        import io as _io

        from ruamel.yaml import YAML as _RuamelYAML

        rt = _RuamelYAML()
        rt.preserve_quotes = True
        rt.indent(mapping=2, sequence=4, offset=2)
        rt.width = 120
        doc_rt = rt.load(text) or {}
        if "bus" not in doc_rt:
            doc_rt["bus"] = {}
        if not isinstance(doc_rt["bus"].get("routing_rules"), list):
            doc_rt["bus"]["routing_rules"] = []
        rules_rt = doc_rt["bus"]["routing_rules"]
        # Append the bus-cc-routing defaults that were missing
        for r in missing:
            rules_rt.append(r)
        # Apply outcome-proposal upsert
        if outcome_action == "append":
            rules_rt.append(
                {
                    "when": {"type": "outcome-proposal"},
                    "cc": list(strategic_agents),
                }
            )
        elif outcome_action == "replace" and outcome_existing_idx is not None:
            # Replace the cc: list on the existing rule, leaving when:
            # intact (preserves any extra fields a future spec might add).
            rules_rt[outcome_existing_idx]["cc"] = list(strategic_agents)
        out = _io.StringIO()
        rt.dump(doc_rt, out)
        platform_yaml.write_text(out.getvalue(), encoding="utf-8")
        return 1
    except Exception:
        return 0


def _ask_yes_no_init(question: str, *, default: bool = True) -> bool:
    """Prompt-based yes/no; returns *default* on EOF / Ctrl-C (non-interactive safe)."""
    hint = "Y/n" if default else "y/N"
    try:
        raw = input(f"  ? {question} [{hint}]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return default
    if not raw:
        return default
    return raw in ("y", "yes")


def _openspec_cli_present() -> bool:
    """Whether the OpenSpec CLI is reachable — as a global command or via npx."""
    import shutil
    import subprocess

    if shutil.which("openspec"):
        return True
    npx = shutil.which("npx")
    if npx:
        try:
            r = subprocess.run(
                [npx, "openspec", "--version"], capture_output=True, text=True, timeout=15
            )
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    return False


def _ensure_openspec_cli(config: dict, *, interactive: bool | None = None) -> None:
    """scan-init-edition-backfill 1.3 — re-evaluate the openspec bootstrap gate
    PER PROGRAM.

    When this program declares ``specs.format: openspec`` but the pinned
    OpenSpec CLI is absent (because the org skipped it at bootstrap), OFFER to
    install it per the org's pinned convention rather than leaving a bare FAIL as
    the only outcome. Class rule: org-bootstrap gates are per-need, not
    once-forever. Non-TTY prints the precise install command (never FAIL-only);
    never aborts init.
    """
    specs = config.get("specs") if isinstance(config.get("specs"), dict) else {}
    if specs.get("format") != "openspec":
        return
    if _openspec_cli_present():
        return

    from otaman_cli.doctor import OPENSPEC_INSTALL_HINT, OPENSPEC_PINNED_VERSION

    if interactive is None:
        interactive = sys.stdin.isatty()
    print()
    UI.warn(
        f"specs.format is 'openspec' but the pinned OpenSpec CLI "
        f"(@fission-ai/openspec@{OPENSPEC_PINNED_VERSION}) is not installed."
    )
    if not interactive:
        UI.muted("  Install it per the org convention (this is offered, not a hard failure):")
        UI.muted(f"    {OPENSPEC_INSTALL_HINT}")
        return
    if not _ask_yes_no_init(f"Install it now ({OPENSPEC_INSTALL_HINT})?", default=True):
        UI.muted(f"  Skipped. Install later with:  {OPENSPEC_INSTALL_HINT}")
        return

    import subprocess

    try:
        r = subprocess.run(
            OPENSPEC_INSTALL_HINT.split(), capture_output=True, text=True, timeout=300
        )
    except (OSError, subprocess.SubprocessError) as exc:
        UI.error(f"Install failed to launch: {exc}")
        UI.muted(f"  Run it manually:  {OPENSPEC_INSTALL_HINT}")
        return
    if r.returncode == 0 and _openspec_cli_present():
        UI.ok(f"Installed OpenSpec CLI (@fission-ai/openspec@{OPENSPEC_PINNED_VERSION})")
    else:
        UI.warn("Install command did not complete cleanly.")
        detail = (r.stderr or r.stdout or "").strip()
        if detail:
            UI.muted(f"  {detail[:300]}")
        UI.muted(f"  Run it manually:  {OPENSPEC_INSTALL_HINT}")


def _ensure_org_sections(platform_yaml: Path, *, interactive: bool | None = None) -> int:
    """scan-init-edition-backfill 1.1 — backfill runner:/terminal:/human-roster:
    from the org's PRIMARY registered platform (the runner's alphabetical-first
    bootstrap source) when this program's config is missing them.

    Idempotent (only absent sections are added, copied verbatim for
    byte-consistency); returns 1 if anything was written, else 0. On AMBIGUITY
    (sections missing but no org template to copy from) it WARNs loudly and
    leaves them absent — never a silent omit — because the runner applies one
    program's bootstrap tenant-wide, so a silent gap here regresses every
    program's sessions.
    """
    from otaman_cli.onboard.edition_backfill import apply_backfill, plan_for_platform

    if interactive is None:
        interactive = sys.stdin.isatty()
    try:
        plan = plan_for_platform(platform_yaml)
    except Exception as exc:  # noqa: BLE001 - backfill is additive; never break --update
        UI.muted(f"  org-section backfill skipped: {exc}")
        return 0
    if not plan.has_work:
        return 0
    if plan.ambiguous:
        UI.warn(
            "runner:/terminal:/human-roster: missing and no org primary platform "
            "found to copy from — leaving them ABSENT."
        )
        UI.muted(
            "  The runner applies one program's bootstrap tenant-wide, so verify this "
            "config by hand or register the org's primary platform, then re-run "
            "`otaman init --update`."
        )
        return 0
    if not plan.additions:
        return 0
    written = apply_backfill(platform_yaml, plan.additions)
    if written:
        UI.ok(
            f"platform.yaml: backfilled {', '.join(written)} from org primary "
            f"'{plan.template.name}' (edition: {plan.edition})"
        )
        return 1
    return 0


def _set_local_git_identity(repo_dir: Path, name: str, owner: str | None, *, dry_run: bool) -> None:
    """Give *repo_dir* a LOCAL `user.name` of *owner*, when it has none.

    Routed to cli on 2026-12-23 (deploy-agent's direction (a), re-raised by
    core-agent 20261225T082310 after I shipped only the detection half in #325).

    The record this fixes: 126 PUSHED commits across the fleet attributed to an
    agent who wrote none of them, because `~/.gitconfig` carries one
    `user.name = core-agent` and every repo WITHOUT a local override inherits it.
    Among them a spec-artifact commit core-agent's instructions forbid absolutely,
    and a human's console attestation recorded under an agent's name.

    Reads the one source of truth rather than adding a second: the `agent:` field
    this loop has just written to the marker. No new mechanism beside the marker.

    ONLY WHEN ABSENT, which is the rule that matters. An explicit local is a
    DECISION and init must not overturn it — otaman-core deliberately carries
    `inprimex`, a human account identity, and rewriting that to `core-agent` would
    be this fix causing the class it exists to close. An absent local is a default,
    and a default inherited from a shared `$HOME` is the defect.

    Non-fatal throughout: a git failure must not fail an `init --update` that has
    already written markers. Same posture as the git steps in program-init.
    """
    if not owner or not (repo_dir / ".git").exists():
        return
    import subprocess as _sp

    try:
        existing = _sp.run(
            ["git", "-C", str(repo_dir), "config", "--local", "--get", "user.name"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:  # noqa: BLE001 - no git / unreadable config → leave it alone
        return
    current = (existing.stdout or "").strip()
    if current:
        if current != owner:
            # Named, not changed, and not counted as a problem: the operator chose
            # it. doctor reports the mismatch against the marker (#325) and that is
            # the right place for a verdict — this is a generator, not a judge.
            UI.muted(
                f"  {name}: git user.name is {current!r} locally (declared agent is "
                f"{owner!r}) — left as set; `otaman doctor` reports the mismatch"
            )
        return

    if dry_run:
        UI.muted(f"  would set {name} git user.name = {owner} (currently inherited)")
        return
    try:
        rc = _sp.run(
            ["git", "-C", str(repo_dir), "config", "user.name", owner],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as exc:  # noqa: BLE001 - non-fatal, markers are already written
        UI.muted(f"  {name}: could not set git user.name ({type(exc).__name__})")
        return
    if rc.returncode != 0:
        UI.muted(f"  {name}: could not set git user.name ({rc.stderr.strip()})")
        return
    UI.ok(f"{name}: git user.name set to {owner} (was inherited from ~/.gitconfig)")


def retire_current_agent_marker(root: Path, *, dry_run: bool = False) -> str | None:
    """Remove `.agents/current-agent` — the cutover's migration step.

    team-mode D3/B1 as amended (Roman ruling 2026-09-11, 20260911T113813): "the release
    shipping B1 carries an explicit migration step that removes the marker, doctor ERRORs
    if one reappears". cli #281 deleted the resolver step and shipped doctor's half; this
    is the third, which left `otaman doctor` telling an operator to delete a file with no
    verb that does it.

    Returns a human-readable line describing what was (or would be) removed, or None when
    there is nothing to do — so the caller can stay quiet on the common case rather than
    reporting work it did not do.

    Deliberately NOT silent-on-failure: an unremovable marker still resolves nothing (the
    reader is gone), but it keeps failing doctor, and a migration that reports success
    while the file remains is the no-silent-success shape this platform forbids.
    """
    marker = root / ".agents" / "current-agent"
    if not marker.is_file():
        return None

    try:
        contained = next(
            (
                ln.strip()
                for ln in marker.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ),
            "",
        )
    except OSError:
        contained = ""

    named = f" (named {contained!r})" if contained else ""
    if dry_run:
        return f"would remove retired .agents/current-agent{named}"
    try:
        marker.unlink()
    except OSError as exc:
        return f"FAILED to remove .agents/current-agent{named}: {exc}"
    return f"removed retired .agents/current-agent{named}"


def _cmd_init_update(dry_run: bool = False, *, trust_folders: bool = False) -> int:
    """Patch .otaman agent: fields + regenerate launch commands across all repos (--update, D5).

    destructive-command-safety task 1.3: dry_run previously reached
    cmd_init's own flag parsing but was never passed into this function —
    the flag was silently discarded. Now threaded through every mutating
    code path below (each .otaman marker write, the platform.yaml launch-
    command patch, the meta marker write, and the two nested helper calls
    _ensure_settings_default_mode/_ensure_routing_rules), not just the
    top-level function -- a --dry-run that reaches only the entrypoint but
    not a called mutation helper is the exact failure mode being fixed.
    """
    root = find_project_root()

    # Resolution precedence fix (spec 20260826T223743): find_project_root's
    # upward walk can resolve a shallower STRAY ORG-LEVEL platform.yaml even
    # when the cwd IS a program root with its own valid platform.yaml. So a
    # PROGRAM platform.yaml (one carrying `project`) in the cwd wins over the
    # upward-walk result — the org-level file must be unreachable in normal
    # resolution, not merely rejected once reached (#28). The .otaman marker
    # chain from a repo dir (cwd has no platform.yaml) still governs that case.
    cwd = Path.cwd()
    cwd_pf = cwd / "platform.yaml"
    if cwd_pf.is_file() and _platform_has_project(cwd_pf):
        root = cwd

    if not root:
        UI.error(not_in_project_message())
        return 1

    platform_yaml = root / "platform.yaml"
    if not platform_yaml.is_file():
        UI.error(f"platform.yaml not found at {platform_yaml}")
        return 2

    try:
        import yaml as _yaml

        config = _yaml.safe_load(platform_yaml.read_text(encoding="utf-8")) or {}
    except Exception as e:
        UI.error(f"Failed to read platform.yaml: {e}")
        return 2

    # Reject a stale/partial ORG-LEVEL platform.yaml (crash root-cause,
    # bug 20260826T211138 / plugin 20260826T214437): find_project_root's
    # upward walk can land on an org-level platform.yaml that has only
    # models/bus and no `project` — handing THAT to generate-agent-config
    # KeyError'd on config["project"]. A program platform.yaml always carries
    # `project` (schema-required), so refuse the wrong file HERE with an
    # actionable message rather than resolving + passing it downstream.
    # (Ties to the "org-level roots are dead / untrusted" class, incident
    # 20260816.)
    if not isinstance(config, dict) or not config.get("project"):
        UI.error(
            f"platform.yaml at {platform_yaml} has no 'project' key — this looks like "
            "a stale/partial org-level file, not a program platform.yaml."
        )
        UI.muted(
            "Run `otaman init --update` from a program root whose platform.yaml has "
            "project/version/repos (the .otaman marker chain should resolve it)."
        )
        return 2

    UI.header("Otaman Init --update" + (" (dry-run)" if dry_run else ""))
    # identity-chain-preflight 1.2 — surface at the reconcile/upgrade flow too.
    from otaman_cli.identity_preflight import surface_preflight_warnings

    surface_preflight_warnings(UI.warn)

    # The B1 cutover's migration step. Runs before the per-repo walk because the
    # markers written below are what REPLACES it: removing it first means a crash
    # mid-walk cannot leave the retired file as the only identity source on disk.
    retired = retire_current_agent_marker(root, dry_run=dry_run)
    if retired:
        (UI.error if retired.startswith("FAILED") else UI.ok)(f"  {retired}")
        if not dry_run and not retired.startswith("FAILED"):
            UI.muted(
                "    identity now comes from each repo's .otaman agent: field or "
                "platform.yaml ownership; if it reappears, a hook or runbook step is "
                "still writing it"
            )

    updated = 0
    skipped = 0
    launch_updated = 0

    for repo in config.get("repos", []):
        repo_path_rel = repo.get("path", "")
        owner = repo.get("owner", "")
        name = repo.get("name", repo_path_rel)
        if not repo_path_rel:
            continue
        repo_dir = (root / repo_path_rel).resolve()
        if not repo_dir.is_dir():
            UI.muted(f"  skip {name}: directory not found")
            skipped += 1
            continue

        # Patch .otaman agent: field
        marker = repo_dir / ".otaman"
        if marker.is_file():
            existing = marker.read_text(encoding="utf-8")
        else:
            import os as _os

            rel = _os.path.relpath(root.resolve(), repo_dir)
            rel_posix = Path(rel).as_posix()
            existing = "# Path to otaman folder" + chr(10) + rel_posix + chr(10)

        lines_c = existing.splitlines()
        has_agent = any(line_c.strip().startswith("agent:") for line_c in lines_c)
        if has_agent:
            new_l = []
            for line_c in lines_c:
                if line_c.strip().startswith("agent:") and owner:
                    new_l.append("agent: " + owner)
                else:
                    new_l.append(line_c)
            new_content = chr(10).join(new_l) + chr(10)
        else:
            agent_line = ("agent: " + owner + chr(10)) if owner else ""
            new_content = existing.rstrip(chr(10)) + chr(10) + agent_line

        if dry_run:
            UI.muted(
                f"  would update {name}/.otaman" + ((" (agent: " + owner + ")") if owner else "")
            )
        else:
            marker.write_text(new_content, encoding="utf-8")
            UI.ok(name + "/.otaman updated" + ((" (agent: " + owner + ")") if owner else ""))
        updated += 1

        _set_local_git_identity(repo_dir, name, owner, dry_run=dry_run)

        # Count repos whose launch commands would change (D4).
        # Mutation happens below via in-place text patching, not by mutating
        # the parsed `config` dict — yaml.dump would alphabetize keys, drop
        # comments, and break downstream parsers (notably the launcher).
        if owner and isinstance(repo.get("launch"), dict):
            cmds = repo["launch"].get("commands", [])
            if any(_inject_agent_env_into_command(c, owner) != c for c in cmds):
                launch_updated += 1
                UI.muted(f"  {name}: launch commands will be updated with OTAMAN_AGENT={owner}")

    # Write back platform.yaml via in-place text patch so original key order,
    # comments, and quoting style are preserved. We walk the raw lines and
    # track current repo's owner via `  owner: <name>` markers; any line in
    # the same block containing `claude` gets the OTAMAN_AGENT prefix applied.
    if launch_updated > 0:
        if dry_run:
            UI.muted(
                f"  would update platform.yaml ({launch_updated} repo(s) launch commands patched)"
            )
        else:
            try:
                original_text = platform_yaml.read_text(encoding="utf-8")
                owner_line_pat = re.compile(r"^\s+owner:\s*(\S+)")
                current_owner = None
                new_lines = []
                for line in original_text.splitlines(keepends=True):
                    m = owner_line_pat.match(line)
                    if m:
                        current_owner = m.group(1)
                    if current_owner and "claude" in line:
                        line = _inject_agent_env_into_command(line, current_owner)
                    new_lines.append(line)
                platform_yaml.write_text("".join(new_lines), encoding="utf-8")
                UI.ok(f"platform.yaml updated ({launch_updated} repo(s) launch commands patched)")
            except Exception as e:
                UI.warn(f"Failed to write platform.yaml: {e}")

    meta_marker = root / ".otaman"
    # NAME THE FOLDER THAT WAS ACTUALLY WRITTEN. These six lines hardcoded
    # `otaman-meta`, so every program whose otaman folder is not called that was
    # told the wrong directory — measured by spec-agent on installed v0.5.26
    # (unattended-agent-launch 5.9): `otaman-meta/.otaman/agent written` printed
    # while the folder it wrote was `demo-otaman`.
    #
    # `<slug>-otaman` is the canon (program-creation-one-door), so the hardcoded
    # name is wrong for every program except this fleet's own. That canon exists
    # BECAUSE a hardcoded folder assumption already caused one bootstrap defect,
    # which makes this the second instance of the same cause.
    meta_rel = (
        meta_marker.relative_to(root.parent) if root.parent in meta_marker.parents else meta_marker
    )
    if meta_marker.is_file():
        existing = meta_marker.read_text(encoding="utf-8")
        has_agent = any(line.strip().startswith("agent:") for line in existing.splitlines())
        if not has_agent:
            if dry_run:
                UI.muted(f"  would update {meta_rel} (agent: human)")
            else:
                meta_marker.write_text(
                    existing.rstrip(chr(10)) + chr(10) + "agent: human" + chr(10), encoding="utf-8"
                )
                UI.ok(f"{meta_rel} updated (agent: human)")
            updated += 1
        else:
            UI.muted(f"{meta_rel} already has agent: field")
    elif meta_marker.is_dir():
        # Directory-shape .otaman (otaman-meta legacy case): write .otaman/agent
        if dry_run:
            UI.muted(f"  would write {meta_rel}/agent (agent: human)")
        else:
            agent_file = meta_marker / "agent"
            agent_file.write_text("human" + chr(10), encoding="utf-8")
            UI.ok(f"{meta_rel}/agent written (agent: human)")
        updated += 1
    else:
        UI.muted(f"{meta_rel} not found")

    if dry_run:
        UI.muted("  would check .claude/settings.local.json defaultMode across repos")
        _declare_mcp_servers(root, config, dry_run=True)
        if trust_folders:
            _record_folder_trust(root, config, dry_run=True)
        UI.muted("  would check platform.yaml bus.routing_rules defaults")
        UI.muted("  would backfill runner:/terminal:/human-roster: from the org primary platform")
    else:
        # Ensure defaultMode: auto in each repo's settings.local.json
        _ensure_settings_default_mode(root, config)

        # unattended-agent-launch 1.1-1.3 — declare the MCP servers this
        # invocation provisioned, so a fresh program's agents do not each start
        # blocked on the enable dialog.
        _declare_mcp_servers(root, config)

        # unattended-agent-launch 2.1/2.4 — ONLY when explicitly asked. Without
        # the flag ~/.claude.json is not opened, let alone written, and init does
        # not imply agents will start unattended.
        if trust_folders:
            _record_folder_trust(root, config)

        # bus-cc-routing task 2.5 — ensure routing_rules defaults exist in platform.yaml
        if _ensure_routing_rules(platform_yaml):
            UI.ok("platform.yaml: bus.routing_rules defaults added")

        # scan-init-edition-backfill 1.1 — backfill org-implied sections
        # (runner:/terminal:/human-roster:) from the org's primary platform so
        # the runner's tenant-wide bootstrap stays consistent across programs.
        _ensure_org_sections(platform_yaml)

    # external-audit gate blocker 2/2 (spec-agent 20260818T195901): --update
    # is the documented headless step-2 command (works from any repo dir via
    # the .otaman-marker root chain, no TTY), but it never invoked the
    # generator that writes each repo's orchestration rules — post plugin
    # af48483, that means CLAUDE.local.md was never (re)generated by the
    # command the migration gate tells owners to run. Regenerate here; the
    # generator resolves everything from the platform.yaml path, cwd-free.
    print()
    gen_failed = False
    # instruction-regeneration 1.1 — the generated instruction files are ACCOUNTED
    # FOR, by content. This command regenerated them and reported nothing about them
    # for four months: `Updated: N` counts `.otaman` markers, and a generator exit
    # code says nothing about whether a single file moved. All 18 CLAUDE.local.md on
    # this fleet sat at 2026-08-28 across 19 generator commits, and two merged
    # instruction fixes never reached a running agent.
    from otaman_cli import generated_instructions as gi

    before = gi.expected_files(root, config)
    if dry_run:
        UI.muted("  would regenerate agent config (generate-agent-config.py)")
        present = [f for f in before if not f.repo_missing]
        UI.muted(f"  would account for {len(present)} generated {gi.GENERATED_FILENAME} file(s)")
    else:
        print("Regenerating agent config (queues, ownership, CLAUDE.local.md rules)...")
        try:
            gen = run_script("generate-agent-config.py", str(platform_yaml))
            gen_rc = gen.returncode
        except Exception as exc:
            UI.warn(f"generate-agent-config crashed: {exc}")
            gen_rc = 1
        if gen_rc != 0:
            gen_failed = True
            UI.warn(
                "generate-agent-config did not complete — CLAUDE.local.md was NOT "
                "(re)generated; marker/launch patches above still applied."
            )
        # Counted either way: a generator that exits non-zero may still have written
        # some files, and which ones is exactly what the operator needs to know.
        outcome = gi.compare(before, gi.expected_files(root, config))
        print()
        for line in gi.render_lines(outcome):
            print(f"  {line}")
        if outcome.failed and not gen_failed:
            # The generator said it succeeded and a file it owns is not there. That
            # is the silent-success shape this task exists to close, so it is a
            # failure of the run regardless of the exit code.
            gen_failed = True
            UI.warn(
                "generate-agent-config exited 0 but did not write every expected "
                f"{gi.GENERATED_FILENAME} — counted above."
            )

    print()
    UI.kv("Updated", str(updated))
    UI.kv("Skipped", str(skipped))
    if dry_run:
        UI.warn("(dry run — no changes made)")
        return 0

    # Honest failure reporting (bug 20260826T211138 / spec-agent 20260826T220719):
    # a generator failure means CLAUDE.local.md was NOT regenerated — the
    # migration gate's step 2 verifies that file, so this run MUST report a
    # partial/hard failure (non-zero + a FAILED line) rather than the previous
    # `Updated: N` + rc 0, which read as success. The marker/launch patches DID
    # apply; the failure is scoped to regeneration, but it is still a failure of
    # the command the gate tells owners to run. Supersedes the earlier
    # "non-fatal by design" stance for the generator step.
    if gen_failed:
        UI.error(
            "FAILED: agent config regeneration did not complete — this --update is a "
            "PARTIAL failure (marker/launch patches applied, but CLAUDE.local.md was "
            "NOT regenerated). Fix the error above and re-run before relying on "
            "session rules / passing the migration gate."
        )
        return 1
    return 0


def _detect_sibling_git_repos(cwd: Path) -> list[Path]:
    """Find git repos one level up from *cwd* (excluding cwd itself)."""
    parent = cwd.parent
    if parent == cwd:
        return []
    repos: list[Path] = []
    try:
        for child in parent.iterdir():
            if child == cwd or not child.is_dir():
                continue
            if (child / ".git").exists():
                repos.append(child)
    except OSError:
        return []
    return repos


def _detect_scan_draft(cwd: Path) -> list[Path]:
    """Find ``<subdir>/platform.yaml.draft`` files directly under *cwd*.

    Returned paths point at the draft file itself (not the parent dir).
    Drafts are produced by ``otaman scan`` and live in the
    ``<program>-otaman/`` subdir by convention.
    """
    drafts: list[Path] = []
    try:
        for child in cwd.iterdir():
            if not child.is_dir():
                continue
            candidate = child / "platform.yaml.draft"
            if candidate.is_file():
                drafts.append(candidate)
    except OSError:
        return []
    return drafts


def _init_preflight(args: list[str]) -> int | None:
    """Detect state and route bare `otaman init` to scan or program-init wizard.

    Returns:
        - None: pre-flight skipped or passed; cmd_init should continue normally
        - int: pre-flight handled the command; cmd_init should return this value
    """
    # Only pre-flight bare `otaman init` (no explicit config arg)
    if args:
        return None

    cwd = Path.cwd()
    if (cwd / "platform.yaml").exists():
        return None  # normal init path will pick it up

    # Smart pickup: an `otaman scan` left a draft in <subdir>/platform.yaml.draft.
    # Recognise it so the user doesn't have to manually `mv` before re-running.
    drafts = _detect_scan_draft(cwd)
    if len(drafts) == 1 and sys.stdin.isatty():
        draft_path = drafts[0]
        rel = draft_path.relative_to(cwd)
        print()
        print(f"  Found scan draft: ./{rel}")
        try:
            answer = input("  Promote to platform.yaml and finalize init? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if answer in ("", "y", "yes"):
            target = draft_path.with_name("platform.yaml")
            if target.exists():
                UI.error(f"{target} already exists; refusing to overwrite.")
                UI.muted("Resolve manually or delete the existing file and re-run.")
                return 1
            draft_path.rename(target)
            UI.ok(f"Promoted draft → {target}")
            # Smart-init was invoked from the parent dir (sibling to the meta
            # folder). Downstream steps (`_cmd_init_update`, generate-agent-
            # config) use cwd-walk to find the project root; chdir into the
            # meta folder so they resolve correctly.
            os.chdir(target.parent)
            return cmd_init([str(target)])
        # else: user declined; fall through to existing options
    elif len(drafts) > 1 and sys.stdin.isatty():
        # Multiple drafts — don't auto-pick. Surface them for the user.
        print()
        UI.warn(f"Found {len(drafts)} scan drafts; not sure which to use:")
        for d in drafts:
            UI.muted(f"  {d.relative_to(cwd)}")
        UI.muted("Run `otaman init <path-to-draft>` explicitly, or move one of ")
        UI.muted("them to ./platform.yaml first.")

    # Non-TTY: print improved error and exit
    if not sys.stdin.isatty():
        UI.error("No platform.yaml found.")
        UI.muted("Interactive setup unavailable (non-TTY). Create platform.yaml first:")
        UI.muted("  otaman scan .                  — detect existing repos + draft config")
        UI.muted("  otaman init                    — interactive wizard (run from a TTY)")
        if drafts:
            UI.muted("")
            UI.muted("  Existing scan draft(s) found:")
            for d in drafts:
                UI.muted(f"    {d.relative_to(cwd)}")
            UI.muted("  Finalize one with: mv <draft> <draft-dir>/platform.yaml")
        return 2

    sibling_repos = _detect_sibling_git_repos(cwd)
    cwd_is_git = (cwd / ".git").exists()

    print()
    if sibling_repos:
        n = len(sibling_repos)
        suffix = "" if n == 1 else "s"
        print(f"  Found {n} git repo{suffix} in parent directory.")
        try:
            answer = input("  Scan and generate platform.yaml from them? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if answer in ("", "y", "yes"):
            from otaman_cli.commands.scan import cmd_scan

            return cmd_scan([str(cwd)])
        # User declined scan; fall through to wizard prompt

    print("  No platform.yaml found.")
    try:
        answer = input("  Start a new project with the interactive wizard? [Y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return 0
    if answer not in ("", "y", "yes"):
        UI.muted("Run `otaman init` again when you're ready.")
        return 0

    # Build a Namespace matching the program-init parser's expectations
    import argparse as _argparse

    from otaman_cli.onboard.program_init import run_program_init

    ns = _argparse.Namespace(
        program=None,
        questions_yaml=None,
        mode=None,
        dry_run=False,
        output_dir=None,
    )

    # Pass single-repo hint to the wizard via env var (task 1.3)
    prior_hint = os.environ.get("OTAMAN_INIT_CWD_IS_GIT")
    if cwd_is_git:
        os.environ["OTAMAN_INIT_CWD_IS_GIT"] = "1"
    try:
        return run_program_init(ns)
    finally:
        if prior_hint is None:
            os.environ.pop("OTAMAN_INIT_CWD_IS_GIT", None)
        else:
            os.environ["OTAMAN_INIT_CWD_IS_GIT"] = prior_hint


def cmd_init_companion_repos(rest: list[str]) -> int:
    """`otaman init companion-repos` — CE-mode in-process scaffolder.

    Flags:
        --program SLUG         Program slug (default: from platform.yaml in cwd)
        --repos KIND[,KIND]    Kinds to scaffold (business, strategy);
                               default: derived from program.processes
        --dry-run              Print plan; no filesystem writes
        --force                Re-scaffold even if target exists — REMOVES the
                               existing directories. Confirms on a TTY; without
                               one it requires --yes and refuses otherwise.
        --yes, -y              Supply the confirmation non-interactively
    """
    from otaman_cli.onboard.scaffold_ce import (
        ScaffoldError,
        scaffold_companion_repos_ce,
    )

    if refuse_unknown_flags(
        "init companion-repos",
        rest,
        flags=("--yes", "-y", "--dry-run", "--check", "--force"),
        values=("--program", "--repos"),
    ):
        return 2

    # Parse flags from the raw rest
    program = None
    repos_arg: str | None = None
    dry_run = False
    force = False
    yes = False
    i = 0
    while i < len(rest):
        token = rest[i]
        if token in ("--yes", "-y"):
            yes = True
            i += 1
            continue
        if token == "--program" and i + 1 < len(rest):
            program = rest[i + 1]
            i += 2
        elif token == "--repos" and i + 1 < len(rest):
            repos_arg = rest[i + 1]
            i += 2
        elif token in ("--dry-run", "--check"):
            dry_run = True
            i += 1
        elif token == "--force":
            force = True
            i += 1
        else:
            i += 1

    # Locate the meta dir (where platform.yaml lives)
    root = find_project_root()
    if root is None:
        UI.error("No platform.yaml found in cwd or any ancestor.")
        UI.muted("Run `otaman init` first to create the program.")
        return 2
    platform_yaml = root / "platform.yaml"
    if not platform_yaml.is_file():
        UI.error(f"platform.yaml not found at {platform_yaml}")
        return 2

    # Read program slug + processes from platform.yaml when --program not given
    try:
        import yaml as _yaml

        config = _yaml.safe_load(platform_yaml.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        UI.error(f"Failed to read platform.yaml: {exc}")
        return 2

    if program is None:
        program = config.get("project") or config.get("program", {}).get("slug")
        if not program:
            UI.error("Could not infer program slug from platform.yaml.")
            UI.muted("Pass --program SLUG explicitly.")
            return 2

    # Derive repo kinds: explicit --repos > processes-based default
    repo_kinds: list[str] | None = None
    if repos_arg:
        repo_kinds = [r.strip() for r in repos_arg.split(",") if r.strip()]
        if repo_kinds == ["all"]:
            repo_kinds = ["business", "strategy"]

    processes_raw = config.get("processes") or {}
    if isinstance(processes_raw, dict):
        processes = [k for k, v in processes_raw.items() if v]
    elif isinstance(processes_raw, list):
        processes = list(processes_raw)
    else:
        processes = []

    program_name = config.get("description") or config.get("project") or program

    # dfs 2.4 — this was a bespoke prompt guarded by `sys.stdin.isatty()`, so the
    # confirmation its own help text advertised was SKIPPED in every non-TTY
    # context: an agent session, a pipe, CI. The flag removes directories, and the
    # one environment where nobody is watching was the one with no gate at all.
    #
    # `confirm_destructive_operation` is the single home for this rule — this same
    # file says so 300 lines down, about `_confirm_full_init`, "rather than
    # re-deriving the TTY/--yes logic". It echoes the targets, prompts on a TTY,
    # and on a non-TTY requires --yes and refuses without it. Never silently
    # assumes consent, which is the whole difference.
    if force and not dry_run:
        from otaman_cli.safety import confirm_destructive_operation

        if not confirm_destructive_operation(
            "--force will REMOVE existing companion repo directories for:",
            f"{program} — under {root}",
            yes=yes,
        ):
            UI.muted("Aborted.")
            return 0

    UI.header("Scaffold companion repos" + (" (dry-run)" if dry_run else ""))
    try:
        result = scaffold_companion_repos_ce(
            program_slug=program,
            processes=processes,
            meta_dir=root,
            program_name=program_name,
            force=force,
            dry_run=dry_run,
            repo_kinds=repo_kinds,
        )
    except ScaffoldError as exc:
        UI.error(str(exc))
        return 1

    if not result.repos:
        UI.muted("No companion repos to scaffold (no qualifying processes enabled).")
        return 0

    for repo in result.created:
        marker = "would create" if dry_run else "Scaffolded"
        UI.ok(f"{marker} {repo.kind} at {repo.path} (owner: {repo.owner})")
    for repo in result.skipped:
        UI.muted(f"Skipped {repo.path} — {repo.skipped_reason}")

    if dry_run:
        UI.muted("Dry-run: no files written. Re-run without --dry-run to apply.")
    elif result.platform_yaml_updated:
        UI.ok("platform.yaml repos[] updated")
    return 0


def _scaffold_launcher_after_init(
    platform_yaml: Path, *, yes: bool, reset_settings: bool = False
) -> None:
    """Run the launcher scaffolder (otaman-init-dev-scaffold spec) after the
    platform-init step succeeds.  Re-runs are idempotent — overwrites the
    generated files; the gitignored local-overrides file is preserved if it
    already has user content (the wizard's example is only emitted on first
    init when no local file exists).
    """
    import yaml as _yaml

    from otaman_cli.init.generator import generate as _generate
    from otaman_cli.init.wizard import run_wizard as _run_wizard

    output_dir = platform_yaml.parent / "launcher"

    # Derive project name + agent names from the just-validated platform.yaml
    try:
        config = _yaml.safe_load(platform_yaml.read_text(encoding="utf-8")) or {}
    except Exception:
        config = {}
    project_name = str(config.get("project") or "otaman-project")
    agent_names: list[str] = []
    # agent -> repo path relative to the meta dir (first owned repo wins) —
    # the launch scripts cd each pane into its agent's repo before claude.
    agent_repos: dict[str, str] = {}
    for r in config.get("repos") or []:
        if isinstance(r, dict) and r.get("owner"):
            owner = str(r["owner"])
            if owner and owner not in agent_names:
                agent_names.append(owner)
            repo_path = r.get("path")
            if owner and owner not in agent_repos and isinstance(repo_path, str) and repo_path:
                agent_repos[owner] = repo_path

    # otaman-init-dev-scaffold amendment #2: detect the orchestration
    # meta-agent declared in platform.yaml (agents[*].role == "orchestration")
    # and pre-populate it as a locked enabled entry alongside spec-agent.
    # Graceful no-op when platform.yaml has no `agents:` list yet (current
    # schema state — the field is on its way via a separate spec change).
    meta_agent_name: str | None = None
    agents_field = config.get("agents")
    if isinstance(agents_field, list):
        for a in agents_field:
            if isinstance(a, dict) and a.get("role") == "orchestration":
                name = a.get("name")
                if isinstance(name, str) and name:
                    meta_agent_name = name
                    break

    print()
    if yes:
        UI.muted("Generating launcher/ (--yes; all defaults)")
    else:
        UI.header("Launcher scaffold (otaman-init-dev-scaffold)")
    settings = _run_wizard(
        project_name=project_name,
        platform_agent_names=agent_names,
        meta_agent_name=meta_agent_name,
        yes=yes,
    )

    # The read-overwrite-restore dance that used to live here is gone: preserving
    # an operator-owned file is a property of the WRITER (lcre 3.1), not of one
    # caller. It also meant the file was genuinely destroyed for the duration, so
    # a crash in between lost it.
    from otaman_cli.init.generator import LauncherSettingsConflict as _Conflict

    try:
        result = _generate(
            settings,
            output_dir,
            platform_yaml_source=platform_yaml,
            agent_repos=agent_repos,
            reset_settings=reset_settings,
        )
    except _Conflict as exc:
        # lcre 3.2 — refused by name, nothing written, non-zero.
        UI.error("Refusing to scaffold the launcher — existing configuration is unreadable:")
        UI.muted(f"  {exc}")
        raise

    # lcre 3.1 — "and says it did". The operator ran this wondering whether their
    # edit survives; silence is not an answer.
    for name in result.preserved:
        UI.ok(f"preserved {name} (your configuration, not regenerated)")
    if reset_settings and not result.preserved:
        UI.warn("--reset-launch-settings: launch-settings.yaml was regenerated from scratch")

    if "launch-settings.yaml" not in result.preserved:
        UI.ok(f"launch-settings.yaml      {result.settings_yaml.relative_to(output_dir.parent)}")
    if "launch-settings.local.yaml" not in result.preserved:
        UI.ok(f"launch-settings.local.yaml {result.local_example.relative_to(output_dir.parent)}")
    UI.ok(
        f"launch.sh                  {result.launch_sh.relative_to(output_dir.parent)} (chmod +x)"
    )
    UI.ok(f"launch.ps1                 {result.launch_ps1.relative_to(output_dir.parent)}")
    if result.platform_yaml_copy is not None:
        UI.ok(
            f"platform.yaml              {result.platform_yaml_copy.relative_to(output_dir.parent)}"
        )
    UI.ok(f".gitignore                 {result.gitignore.relative_to(output_dir.parent)}")


#: Flags `otaman init` accepts. An unknown flag is refused rather than skipped: the
#: skip is what let `--help` through as "no arguments at all" and run a full init.
_INIT_FLAGS = frozenset(
    {
        "--update",
        "--shell",
        "--yes",
        "-y",
        "--dry-run",
        "--skip-doctor",
        # lcre 3.3 — the name says what it does. Not `--force`, which asserts
        # "override a check"; this DISCARDS configuration the operator wrote.
        "--reset-launch-settings",
        TRUST_FLAG,
    }
)


def _help_requested(args: list[str]) -> bool:
    """True if help was asked for anywhere — delegates to the one home.

    Kept as a thin alias rather than deleted: this module calls it in several places and
    the name documents WHY the check is there. The predicate itself lives in
    `commands.wants_help`, because a per-command copy is how `cleanup` and `scan` came
    to lack one at all.
    """
    return wants_help(args)


def _print_init_usage() -> None:
    UI.muted(
        "Usage: otaman init [<config>] [--yes] [--dry-run] [--skip-doctor] "
        "[--reset-launch-settings]"
    )
    UI.muted("       otaman init --update [--dry-run]   — write agent: fields to repo markers")
    UI.muted("       otaman init --shell                — install the otaman-agent shell function")
    UI.muted(
        "       otaman init companion-repos [--program S] [--repos K,K] [--dry-run] "
        "[--force] [--yes]"
    )
    UI.muted("")
    # destructive-flag-safety: `--yes` was the ONE flag the usage omitted, and it is
    # the only one that makes init non-interactive — so headless/automated program
    # creation was impossible to discover from the CLI itself (spec-agent E2E on a
    # clean CE 0.5.24 box, 20261223T094905). The omission is the inverse of the
    # advertised-but-unparsed flags found in #312 and #314: here the parser honours a
    # flag the help never mentions, which is just as untrue a help text.
    UI.muted("       --yes, -y        skip the confirmation prompt; the only way to run")
    UI.muted("                        init non-interactively. It ACTS without asking.")
    UI.muted("       --dry-run        preview; write nothing")
    UI.muted("       --skip-doctor    skip the post-init doctor run")
    # lcre 3.3 — the name has to say it DISCARDS, because that is the thing an
    # operator needs to know before typing it. `--force` would not: it asserts
    # "override a check", and what happens here is losing work you wrote.
    # unattended-agent-launch 2.2 — what it writes AND where, both. The `--yes`
    # omission (cli #315) is the precedent: a flag the parser honours and the help
    # never mentions is as untrue a help text as one that lies.
    UI.muted(f"       {TRUST_FLAG}")
    UI.muted("                        Records `hasTrustDialogAccepted: true` in your")
    UI.muted("                        ~/.claude.json, for the provisioned repo paths")
    UI.muted("                        ONLY, so agents do not stop on the folder-trust")
    UI.muted("                        prompt. OFF by default; needs a roster human")
    UI.muted("                        (it crosses the `act-as-human` floor).")
    UI.muted("       --reset-launch-settings")
    UI.muted("                        DISCARD your launch-settings.yaml and")
    UI.muted("                        launch-settings.local.yaml and regenerate them.")
    UI.muted("                        Without it, both are PRESERVED on every re-init.")
    UI.muted("")
    UI.muted("With no <config> and no platform.yaml here, init is INTERACTIVE: it offers")
    UI.muted("to scan sibling repos or start the wizard. Both write files — run it")
    UI.muted("deliberately, from the program root, not from inside a repo.")


#: Tokens the SHARED detector deliberately exempts and this verb must still
#: refuse. `unknown_flags` treats a bare `-` as a conventional stdin placeholder
#: and `-5` as a negative number, because neither is a mistyped flag — correct for
#: a verb whose positional is a VALUE. `init`'s positional is a CONFIG PATH, and
#: neither `-` nor a negative number is a path, so letting them fall through would
#: have `init` try to read a file named `-`.
_INIT_ALSO_REFUSES = ("-",)


def _unsupported_flags(args: list[str]) -> list[str]:
    """Flags this verb does not accept, in order, deduped.

    The flag-shape decision is the SHARED one (`commands.unknown_flags`) — D1:
    one implementation of one decision. This function adds `init`'s own extra
    strictness on top rather than reimplementing the shape test, which is what it
    used to do.

    The difference was measured rather than assumed before being preserved:
    exhausting 91 argv combinations over this verb's token space, the old local
    copy and the shared detector disagreed on exactly two inputs — a bare `-` and
    a negative number — and the shared detector never refused anything the local
    one accepted. So the local copy was STRICTER, not drifted, and the strictness
    is right for this verb. Consolidating naively would have turned `otaman init
    -` from a refusal into an attempt to read a file named `-`.
    """
    from otaman_cli.commands import unknown_flags

    # ARGV ORDER is preserved, which is why this iterates `args` rather than
    # concatenating the two verdicts. The docstring promises "in order" and the
    # refusal message joins the list, so a reader sees the tokens in the order
    # they typed them. Appending the extra-strict tokens after the shared ones
    # produced the right SET and the wrong ORDER on 216 of 1111 argv shapes —
    # caught by diffing against the previous implementation rather than by
    # reading, since the set was identical.
    shared = set(unknown_flags(args, _INIT_FLAGS))
    out: list[str] = []
    for a in args:
        if a in out:
            continue
        if a in shared or a in _INIT_ALSO_REFUSES or _is_negative_number(a):
            out.append(a)
    return out


def _is_negative_number(token: str) -> bool:
    """`-5`, `-2.5` — a value, not a mistyped flag, and not a config path either."""
    if not token.startswith("-") or len(token) < 2:
        return False
    try:
        float(token)
    except ValueError:
        return False
    return True


def _refuse_inside_a_repo_of_a_program(args: list[str]) -> int | None:
    """Refuse a bare `init` in a REPO of a program (deploy-agent's third ask).

    An `.otaman` marker naming a DIFFERENT directory is the repo saying "my program
    lives over there". The destructive run read that as nothing and overwrote it. So a
    bare `otaman init` here refuses and says where to run it instead.

    Scoped deliberately: only the BARE form, which is the one that routes into scan or
    the wizard. `--update` is the verb you are meant to run from anywhere, an explicit
    `<config>` path says what you meant, and `--shell` touches no project at all.
    """
    if args:
        return None  # an explicit config path or a sub-action — the caller said what
    cwd = Path.cwd()
    marker = cwd / ".otaman"
    if not marker.is_file():
        return None
    try:
        target = next(
            (
                line.strip()
                for line in marker.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith("#") and ":" not in line
            ),
            "",
        )
    except OSError:
        return None
    if not target or target in (".", "./"):
        return None  # already a program root by its own marker
    resolved = (cwd / target).resolve()
    UI.error("This directory is a REPO of a program, not a program root.")
    UI.muted(f"  its `.otaman` marker names: {target}")
    if resolved.is_dir():
        UI.muted(f"  which resolves to:        {resolved}")
    UI.muted("")
    UI.muted("A bare `otaman init` here would scaffold this repo as a program and")
    UI.muted("repoint that marker — the split-brain-bus state (deploy-agent,")
    UI.muted("20261002T133408). Run it from the program root instead, or:")
    UI.action(f"  cd {target} && otaman init")
    UI.muted("  otaman init --update        — what you want if you came for the markers")
    return 2


def _echo_resolved_target(config_path: Path) -> tuple[str | None, list]:
    """Print WHAT init is about to write into, before the first write.

    `destructive-command-safety`: a DESTRUCTIVE-CROSS-DIRECTORY command "SHALL print
    the fully-resolved target path(s) it is about to act on … where the target is a
    project root, it SHALL additionally print an identity check — the resolved root's
    `platform.yaml` `project:` name and repo count — so the operator can recognize
    whether the resolved target matches what they intended."

    `otaman init` resolves a root and then writes `.agents/`, `launcher/`, `policy/`
    and a `.otaman` marker into every declared repo, which is exactly that tier, and
    it has never printed the identity check. Both init incidents this week were
    operators who did not know WHICH program they had just initialised: deploy-agent's
    `--help` repointed a marker, and the live `spec_policy` hazard is the same write
    chain reached from a pipe. The echo cannot prevent either, but it is the line that
    makes the mistake visible at the moment it is still one keystroke from undone.

    Returns the parsed ``(project, repos)`` so the confirmation gate can restate the
    identity at the decision point without parsing the file a second time. Never
    raises: an unreadable platform.yaml still gets the resolved path, and the validator
    below is what rules on the file.

    The prompt/refusal half arrived with `init-consent-gate` step 2 (see
    :func:`_confirm_full_init`), once deploy's step 1 had shipped `--yes` in
    ce-bootstrap — ordered that way so the enforcement could not break the CE
    bootstrap's non-TTY call the moment it landed.
    """
    root = config_path.parent
    UI.muted(f"Target: {root}")
    project = None
    repos: list = []
    try:
        import yaml as _yaml

        cfg = _yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if isinstance(cfg, dict):
            project = cfg.get("project") or (cfg.get("program") or {}).get("slug")
            raw = cfg.get("repos")
            repos = raw if isinstance(raw, list) else []
    except Exception:  # noqa: BLE001 - the echo must never be the thing that fails
        UI.muted("  (platform.yaml could not be read for the identity check)")
        return None, []
    UI.muted(f"  project: {project or '(unnamed)'}   repos: {len(repos)}")
    for entry in repos:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name") or "?"
        rel = entry.get("path") or "?"
        try:
            resolved = (root / str(rel)).resolve()
        except Exception:  # noqa: BLE001 - a bad path is the validator's finding
            resolved = rel
        UI.muted(f"    {name}: {resolved}")
    if repos:
        UI.muted("  init writes .agents/, launcher/, policy/ and a .otaman marker into these.")
    return project, repos


def _confirm_full_init(root: Path, project: str | None, repos: list, *, yes: bool) -> bool:
    """Gate the full `otaman init` on explicit consent — `init-consent-gate` step 2.

    `destructive-command-safety` requires of a DESTRUCTIVE-CROSS-DIRECTORY command:
    "In an interactive TTY, the command SHALL prompt for `y/N` confirmation after
    echoing the resolved target and before mutating. In a non-interactive context …
    the command SHALL require an explicit `--yes` flag and SHALL refuse to proceed
    (exit non-zero, no mutation) if `--yes` is absent — it SHALL NOT silently assume
    consent."

    `otaman init` has met the echo half since the 10-02 incidents and never the
    consent half, which is how `otaman init --help` executed a scan from a pipe and
    could repoint a `.otaman` marker. Consumes `safety.confirm_destructive_operation`
    rather than re-deriving the TTY/`--yes` logic: that helper IS the single home for
    this rule, and `migrate`/`upgrade` already gate through it.

    The identity is RESTATED here rather than relying on the echo above, because
    between them sits the validator's output — a prompt that makes the operator scroll
    back to see which program they are authorising is the failure mode the echo exists
    to prevent.
    """
    from otaman_cli.safety import confirm_destructive_operation

    where = f"{project or '(unnamed)'} — {len(repos)} repo(s) — at {root}"
    return confirm_destructive_operation(
        "otaman init will write .agents/, launcher/, policy/ and a .otaman marker "
        "into every declared repo of:",
        where,
        yes=yes,
    )


def cmd_init(args: list[str]) -> int:
    """Initialize an otaman project. Creates platform.yaml if none exists.

    With no platform.yaml in cwd, detects context and routes to:
      - `otaman scan .` if git repos are detected one level up
      - the interactive program-init wizard otherwise
    Non-TTY stdin skips routing and prints an instructional error.

    With --update: patches existing .otaman files across all platform repos
    to write the agent: <owner> field and regenerates launch commands with
    OTAMAN_AGENT=<owner> prefix.  Safe to run multiple times (idempotent).

    With --shell: installs the otaman-agent shell function into ~/.bashrc or
    ~/.zshrc after explicit consent.
    """
    # HELP BEFORE ANY SIDE EFFECT, and an unknown flag REFUSED (deploy-agent
    # 20261002T133408, urgent).
    #
    # `otaman init --help` did not print help. The flag loop below used to end with
    # `elif args[i].startswith("-"): i += 1  # skip unknown flags`, so `--help` was
    # DISCARDED — leaving the bare-`otaman init` shape, which routes through the
    # pre-flight: no platform.yaml, sibling git repos found (a repo inside a program dir
    # has ~18), prompt "Scan and generate platform.yaml from them? [Y/n]" where EMPTY
    # INPUT IS YES, and `cmd_scan` runs. On deploy-agent's tree that repointed `.otaman`
    # from `../otaman-meta` to `.` — the split-brain-bus state — and a cleanup
    # afterwards left check-ownership.sh refusing every Bash and Write call, needing a
    # human outside the session to recover. Reproduced here: it created a `<repo>-otaman/`
    # meta dir with `git init` plus a `.gitignore` before scan bailed.
    #
    # `otaman propose` got this guard after the 2026-08-31 footgun post-mortem; `init`
    # never did, and it is the far more destructive verb. Both halves matter: help must
    # print, and an unknown flag must not silently become "no flags at all".
    if _help_requested(args):
        _print_init_usage()
        return 0

    # `otaman init companion-repos` — sub-action with its own flags
    # (--program / --repos / --dry-run / --force), dispatched before the
    # generic flag parsing below (previously a main()-level pre-dispatch
    # special-case ahead of the shared flag loop).
    if args and args[0] == "companion-repos":
        return cmd_init_companion_repos(args[1:])

    refusal = _unsupported_flags(args)
    if refusal:
        UI.error(f"Unknown flag(s) for `otaman init`: {', '.join(refusal)}")
        UI.muted("`otaman init` takes no flags it does not recognise — an unrecognised")
        UI.muted("one used to be discarded, which turned `--help` into a full init.")
        _print_init_usage()
        return 2

    guard = _refuse_inside_a_repo_of_a_program(args)
    if guard is not None:
        return guard

    update = False
    dry_run = False
    skip_doctor = False
    shell = False
    yes = False
    reset_launch_settings = False
    trust_folders = False
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--update":
            update = True
            i += 1
        elif args[i] == "--shell":
            shell = True
            i += 1
        elif args[i] == TRUST_FLAG:
            trust_folders = True
            i += 1
        elif args[i] == "--reset-launch-settings":
            reset_launch_settings = True
            i += 1
        elif args[i] in ("--yes", "-y"):
            yes = True
            i += 1
        elif args[i] == "--dry-run":
            dry_run = True
            i += 1
        elif args[i] == "--skip-doctor":
            skip_doctor = True
            i += 1
        elif args[i].startswith("-"):
            # Unreachable now — `_unsupported_flags` refuses above. Kept as a loop arm
            # so a flag added to `_INIT_FLAGS` without a branch here cannot fall into
            # `positional` and be read as a config path.
            i += 1
        else:
            positional.append(args[i])
            i += 1
    args = positional

    # --shell mode: install shell function and exit
    if shell:
        return _cmd_init_shell()

    # --update mode: patch .otaman agent: fields across all repos and exit
    if update:
        return _cmd_init_update(dry_run=dry_run, trust_folders=trust_folders)

    # Pre-flight: smart-init routing when no platform.yaml present (task 1.1, 1.2)
    preflight_rc = _init_preflight(args)
    if preflight_rc is not None:
        return preflight_rc

    config = args[0] if args else "platform.yaml"
    config_path = Path(config).resolve()

    if not config_path.exists():
        UI.error(f"Config not found: {config_path}")
        UI.muted("Run 'otaman scan' first to generate a config, or copy the template.")
        return 2

    if dry_run:
        UI.header("Otaman Init (dry-run)")
    else:
        UI.header("Otaman Init")

    # The resolved target, BEFORE the first write (destructive-command-safety).
    _project, _repos = _echo_resolved_target(config_path)
    print()

    # Validate first.
    # ce-org-agent-bootstrap task 4.1 — accept CE-shaped platform.yaml by
    # normalizing in-memory before validation (alias agent→owner; infer
    # project from parent dir; default version=1.0).  Hints printed but
    # the on-disk file is not rewritten.
    print(f"Validating {config_path.name}...")
    norm_path, hints = _normalize_ce_platform_yaml_for_validation(config_path)
    if hints:
        for h in hints:
            UI.muted(f"  hint: {h}")
    result = run_script("validate-platform.py", str(norm_path), capture=True)
    if norm_path != config_path:
        try:
            norm_path.unlink()
        except OSError:
            pass
    if result.returncode != 0:
        UI.error((result.stdout or "") + (result.stderr or "") or "validate failed (no output)")
        # State the CONSEQUENCE, not just the cause. The field path above is a
        # complete, actionable error — the operator was never without a fix. What
        # was missing is the inference that a refusal here leaves every generated
        # artifact at whatever it already was, indefinitely.
        #
        # spec-agent lost two hours and reached a wrong hypothesis about
        # `REPOS_BASE` for exactly this reason: on a tenant whose `human-roster`
        # entry had no `email`, EVERY re-init failed, so a launcher generated
        # before the repos were added could never be regenerated — and the stale
        # launcher read as a template defect rather than as a consequence of this
        # refusal (ruled 20261227T012400; the diagnosis was the gap, not the
        # capability).
        #
        # Deliberately NOT subset validation. Regenerating from a document the
        # platform declined to fully check would produce artifacts nobody can
        # reason about later — "generated while platform.yaml was invalid, in ways
        # we did not look at". Failing whole is the honest shape; saying what
        # failing whole COSTS is the missing half.
        UI.muted("")
        UI.muted("  Nothing was regenerated — .agents/, launcher/ and each repo's")
        UI.muted("  .otaman are unchanged, including any that are already stale.")
        UI.muted("  init validates the whole file before it writes anything, so a")
        UI.muted("  field unrelated to what you came to regenerate still blocks it.")
        UI.muted("  Fix the field named above and re-run.")
        return result.returncode
    UI.ok("Valid")
    print()

    # `init-consent-gate` step 2 — consent immediately before the first mutation.
    # Skipped under --dry-run: a dry run mutates nothing, so there is nothing to
    # consent to, and prompting there would train operators to answer y by reflex.
    if not dry_run and not _confirm_full_init(config_path.parent, _project, _repos, yes=yes):
        UI.error("Aborted — nothing was written.")
        return 2

    # Generate
    if dry_run:
        print("Generating agent infrastructure [dry-run]...")
    else:
        print("Generating agent infrastructure...")
    script_args = [str(config_path)]
    if dry_run:
        script_args.append("--dry-run")
    result = run_script("generate-agent-config.py", *script_args)
    if result.returncode != 0:
        return result.returncode

    if dry_run:
        print()
        UI.muted("[dry-run] No files written. Re-run without --dry-run to apply.")
        return 0

    # Write agent: fields to each repo's .otaman (task 2.5 — same logic as --update)
    print()
    print("Writing agent: fields to repo .otaman files...")
    _cmd_init_update()

    # otaman-init-dev-scaffold: generate launcher/ folder alongside platform.yaml
    # (launch-settings.yaml + launch-settings.local.yaml + launch.sh + launch.ps1
    # + .gitignore).  Prompts for connection mode + agents + tmux layout unless
    # --yes is passed.
    try:
        _scaffold_launcher_after_init(config_path, yes=yes, reset_settings=reset_launch_settings)
    except Exception as _scaffold_exc:
        UI.warn(f"Launcher scaffold skipped: {_scaffold_exc}")

    # scan-init-edition-backfill 1.3 — re-evaluate the openspec bootstrap gate
    # for THIS program before doctor runs: offer the pinned install rather than
    # letting doctor report a bare FAIL (org-bootstrap gates are per-need).
    try:
        import yaml as _yaml

        _cfg = _yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if isinstance(_cfg, dict):
            _ensure_openspec_cli(_cfg)
    except Exception as _osc_exc:  # noqa: BLE001 - the offer is additive; never break init
        UI.muted(f"openspec gate re-check skipped: {_osc_exc}")

    if skip_doctor:
        print()
        UI.muted("Skipped doctor check (--skip-doctor). Run `otaman doctor` to verify environment.")
        return 0

    # Run doctor check
    print()
    from otaman_cli.commands.doctor import cmd_doctor

    return cmd_doctor([str(config_path.parent)])


register(
    CommandSpec(
        name="init",
        handler=cmd_init,
        help="Initialize an otaman project (creates platform.yaml if none exists)",
    )
)
