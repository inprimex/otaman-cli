#!/usr/bin/env python3
"""Resolve launch-time state for the bash launcher and emit shell exports.

The bash launcher (``scripts/launch-agents.sh``) invokes this script with
a connection name, then ``eval``s the stdout to set up its environment.
All YAML parsing stays on the Python side where ``accounts.py``,
``_resolve.py`` and ``_secrets.py`` already handle it.

Usage::

    launch-resolve.py --connection <name> [--shell bash|ssh|zsh|fish]
                      [--otaman-root PATH]

Outputs (on stdout) shell-safe export statements:

    export MAESTRO_ACTIVE_CONNECTION='lan'
    export MAESTRO_ACTIVE_ACCOUNT='riseapps'
    export MAESTRO_CONNECTION_TYPE='ssh'
    export CLAUDE_CONFIG_DIR='/home/foo/.claude-riseapps'
    export MY_SECRET='val'
    # repos: auth-service,web-app,specs-repo

Status / error messages go to stderr. Exit code:
  0 — success
  1 — user error (unknown connection, missing config)
  2 — internal error

The ``# repos: ...`` comment line is consumed by the bash launcher for
``--list-repos`` output.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:
    print(
        "ERROR: PyYAML is required. Install with: pip install pyyaml",
        file=sys.stderr,
    )
    sys.exit(2)

# Imports from sibling otaman packages
from otaman_core._resolve import expand_config_dir, find_maestro_root
from otaman_core._secrets import load_dotenv

from otaman_cli._models_resolve import resolve_tier
from otaman_cli.launch_profiles import console_setting


def _bash_single_quote(value: str) -> str:
    """Safely wrap a value in single quotes for bash eval."""
    return "'" + value.replace("'", "'\\''") + "'"


def _load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data or {}


def _resolve_extends(connections: dict[str, Any], name: str, depth: int = 0) -> dict[str, Any]:
    """Resolve an ``extends:`` chain. Child fields override parent."""
    if depth > 10:
        raise ValueError(f"extends: cycle at connection '{name}'")
    if name not in connections:
        raise KeyError(f"Unknown connection: {name}")
    conn = dict(connections[name] or {})
    parent = conn.pop("extends", None)
    if parent:
        base = _resolve_extends(connections, parent, depth + 1)
        base.update(conn)
        return base
    return conn


def resolve(
    maestro_root: Path,
    connection_name: str | None,
    shell: str,
) -> dict[str, Any]:
    """Compute the launch-time state for a connection.

    Returns a dict with keys:
      - connection_name     (str or "")
      - connection_type     (local / ssh / "")
      - account_name        (str or "")
      - config_dir_raw      (unexpanded YAML value)
      - config_dir_expanded (expanded for the target shell)
      - secrets             (dict[str, str])
      - repos               (list[str])
      - warnings            (list[str])
    """
    warnings: list[str] = []

    # launch-settings.yaml
    # Where launch-settings.yaml actually lives.
    #
    # Both copies of this resolver looked ONLY at the otaman-folder root, while
    # `init/generator.py` writes the file into its `<output_dir>` — `launcher/` by
    # convention. On this program the file is at `otaman-meta/launcher/` and neither
    # resolver found it, so every connection/account value resolved empty and
    # nothing said so. That is launcher-config-runtime-effect's own defect class —
    # config with no runtime effect — one level below the agent list.
    #
    # Checked in both places rather than picking one: `launcher/` first because that
    # is where the generator puts it, then the root for back-compat with
    # otaman-plugin's launch-agents.sh, which passes `--otaman-root "$MAESTRO_ROOT"`
    # and expects the root layout. Additive, so no existing caller changes behaviour.
    #
    # lcre 1.3 — read through the ONE merge home so `launch-settings.local.yaml`
    # actually takes effect. This read was base-file-only, so every override the
    # local file's own header promises — the connection, the model tier, and the
    # `agents:` list — resolved to the committed value and nothing said otherwise.
    # `merged_settings_mapping` returns the RAW mapping deliberately: resolve must
    # keep degrading on a malformed settings file rather than raising, because a
    # launcher that works today must not start failing on a validation error.
    settings: dict[str, Any] = {}
    settings_dir = maestro_root / "launcher"
    if not (settings_dir / "launch-settings.yaml").exists():
        settings_dir = maestro_root
    if (settings_dir / "launch-settings.yaml").exists():
        from otaman_cli.init.schema import merged_settings_mapping

        try:
            settings = merged_settings_mapping(settings_dir)
        except Exception as exc:  # noqa: BLE001 - a bad settings file degrades, loudly
            warnings.append(
                f"launch-settings could not be read ({type(exc).__name__}) — "
                "resolved values fall back to defaults"
            )
            settings = {}

    # launcher-config-runtime-effect 1.1 — the ENABLED AGENT LIST, read at RUNTIME.
    #
    # `launch.sh.j2` baked this at GENERATION time:
    #
    #     ALL_AGENTS=({% raw %}{% for agent in agents %}{% if agent.enabled %}...{% endraw %})
    #
    # so editing `agents[].enabled` in launch-settings.yaml changed nothing until the
    # launcher was regenerated — and `otaman init --yes` then overwrote the edit.
    # Together that left no non-interactive path to enable a second agent at all
    # (SCR 20261223T110024, approved; design D1 ruled option (c): the launcher asks
    # the `otaman` CLI rather than parsing YAML, which keeps `launch.sh`'s declared
    # dependency set at `otaman` + `tmux`).
    #
    # Absence is NOT an empty list. A launch-settings.yaml with no `agents:` block is
    # every pre-existing launcher, and resolving that to "no agents enabled" would
    # silently stop the fleet; `agents_declared` lets the caller tell "none enabled"
    # from "nothing declared" and keep its baked fallback for the second.
    agents_declared = isinstance(settings.get("agents"), list)
    agents_enabled: list[str] = []
    if agents_declared:
        for a in settings.get("agents") or []:
            if not isinstance(a, dict):
                continue
            name = a.get("name")
            if name and a.get("enabled"):
                agents_enabled.append(str(name))

    connections = settings.get("connections") or {}
    accounts = settings.get("routing") or settings.get("accounts") or {}
    active_from_file = settings.get("active_connection")

    effective_conn_name = connection_name or active_from_file or ""
    if effective_conn_name and connections and effective_conn_name not in connections:
        warnings.append(f"connection '{effective_conn_name}' not found in launch-settings.yaml")
        effective_conn_name = ""

    conn_resolved: dict[str, Any] = {}
    if effective_conn_name:
        try:
            conn_resolved = _resolve_extends(connections, effective_conn_name)
        except (KeyError, ValueError) as e:
            warnings.append(str(e))

    connection_type = conn_resolved.get("type", "")
    account_name = conn_resolved.get("routing") or conn_resolved.get("account", "")

    config_dir_raw = ""
    config_dir_expanded = ""
    if account_name:
        if account_name not in accounts:
            warnings.append(
                f"connection '{effective_conn_name}' references unknown account '{account_name}'"
            )
        else:
            acct = accounts[account_name] or {}
            config_dir_raw = acct.get("config_dir", "") or ""
            if config_dir_raw:
                config_dir_expanded = expand_config_dir(config_dir_raw, shell)

    # platform.yaml for repos list + the runner's plugin_dir.
    #
    # `plugin_dir` is PORTED from otaman-plugin's scripts/launch-resolve.py
    # (launcher-config-runtime-effect 1.1). Until now the two copies of this
    # resolver each carried a fix the other lacked: plugin's threaded
    # `runner.agent_bootstrap.plugin_dir` and cli's did not; cli's read `routing`
    # with `accounts` as fallback and plugin's knew only `accounts`. Roman ruled
    # option (c) — the launcher asks the `otaman` CLI — which requires the resolver
    # to ship in the wheel, so THIS copy becomes the live one and has to carry both.
    #
    # Why plugin_dir matters (deploy-agent 20260916T205241): launch-agents.sh built
    # its claude invocations with no `--plugin-dir` at all, so a bash-launched
    # session had NO otaman slash commands and NO session hooks regardless of what
    # platform.yaml declared. The .ps1 threaded it only through its SSH-remote
    # branch, via a different Windows-only field, so local bash launches were
    # covered by neither launcher.
    #
    # Validated exactly as `generate_agent_config.py`'s `_plugin_dir_wiring_note`
    # check does: it must expand to a real, existing directory or it is treated as
    # unset. A stale or misconfigured path never crashes a launcher — the session
    # just starts without the plugin, which is the pre-existing behaviour rather
    # than a new failure mode.
    platform_path = maestro_root / "platform.yaml"
    repos: list[str] = []
    plugin_dir_expanded = ""
    platform: dict[str, Any] = {}
    if platform_path.exists():
        platform = _load_yaml(platform_path)
        for r in platform.get("repos", []) or []:
            if not isinstance(r, dict):
                continue
            if r.get("disabled"):
                continue
            name = r.get("name")
            if name:
                repos.append(name)

        raw_plugin_dir = ((platform.get("runner") or {}).get("agent_bootstrap") or {}).get(
            "plugin_dir"
        )
        if raw_plugin_dir:
            candidate = Path(str(raw_plugin_dir)).expanduser()
            if candidate.is_dir():
                plugin_dir_expanded = str(candidate)

    # program-init-claude-profile precedence:
    #   1. per-account override (resolved above)
    #   2. program.claude.config_dir from platform.yaml  ← THIS
    #   3. $CLAUDE_CONFIG_DIR shell env (no export → shell wins)
    #   4. Claude default ~/.claude (no export → Claude handles)
    if not config_dir_raw:
        program_block = platform.get("program") or {}
        claude_block = program_block.get("claude") if isinstance(program_block, dict) else None
        if isinstance(claude_block, dict):
            program_claude_dir = (
                claude_block.get("config_dir") or claude_block.get("config-dir") or ""
            )
            if program_claude_dir:
                config_dir_raw = program_claude_dir
                config_dir_expanded = expand_config_dir(program_claude_dir, shell)

    secrets = load_dotenv(maestro_root)

    # Resolve session model/effort from platform.yaml models: block.
    # No repo/agent context available at launch time unless the caller
    # passed it; the launcher can pass --repo / --agent / --model /
    # --effort to refine. Without them, only project default applies.
    tier = resolve_tier(maestro_root)

    return {
        "connection_name": effective_conn_name,
        "connection_type": connection_type,
        "account_name": account_name,
        "config_dir_raw": config_dir_raw,
        "config_dir_expanded": config_dir_expanded,
        "secrets": secrets,
        "repos": repos,
        "agents_enabled": agents_enabled,
        "agents_declared": agents_declared,
        "console": console_setting(settings),
        "plugin_dir": plugin_dir_expanded,
        "warnings": warnings,
        "model": tier.model,
        "effort": tier.effort,
        "model_source": tier.model_source,
        "effort_source": tier.effort_source,
    }


def resolve_for_repo(
    maestro_root: Path,
    *,
    repo: str | None = None,
    agent: str | None = None,
    cli_model: str | None = None,
    cli_effort: str | None = None,
) -> dict[str, str]:
    """Resolve model/effort with (repo, agent) context for a specific session.

    Returns a dict suitable for passing to ``emit_exports_for_tier``.
    Separate from the full ``resolve()`` because most sessions don't need
    the full launch-settings.yaml pipeline — just the model/effort tier.
    """
    tier = resolve_tier(
        maestro_root,
        repo=repo,
        agent=agent,
        cli_model=cli_model,
        cli_effort=cli_effort,
    )
    return tier.to_dict()


def emit_exports(state: dict[str, Any]) -> str:
    """Render the resolve() dict as a block of bash export statements."""
    lines: list[str] = []
    lines.append(f"export MAESTRO_ACTIVE_CONNECTION={_bash_single_quote(state['connection_name'])}")
    lines.append(f"export MAESTRO_ACTIVE_ACCOUNT={_bash_single_quote(state['account_name'])}")
    lines.append(f"export MAESTRO_CONNECTION_TYPE={_bash_single_quote(state['connection_type'])}")
    # Session-default model/effort, if resolved from platform.yaml models:
    # chain. Claude Code picks these up at session start. If unset, Claude
    # Code uses its own default (whatever /model showed at last switch).
    if state.get("model"):
        lines.append(f"export ANTHROPIC_MODEL={_bash_single_quote(state['model'])}")
    if state.get("effort"):
        lines.append(f"export CLAUDE_CODE_EFFORT_LEVEL={_bash_single_quote(state['effort'])}")
    if state["config_dir_expanded"]:
        lines.append(f"export CLAUDE_CONFIG_DIR={_bash_single_quote(state['config_dir_expanded'])}")
    for k, v in state["secrets"].items():
        lines.append(f"export {k}={_bash_single_quote(v)}")
    # Real exports, not a comment. `repos` has always been emitted as a `# repos:`
    # comment, which a launcher can only consume by parsing its own resolver's
    # output — so these are exported properly for the agent list that 1.1 adds.
    if state.get("plugin_dir"):
        lines.append(f"export OTAMAN_PLUGIN_DIR={_bash_single_quote(state['plugin_dir'])}")
    # Only when DECLARED. An undeclared block must leave the variable unset so the
    # launcher keeps its baked fallback rather than reading an empty string as
    # "no agents enabled" — see the note in resolve().
    if state.get("agents_declared"):
        lines.append(
            f"export OTAMAN_AGENTS_ENABLED="
            f"{_bash_single_quote(' '.join(state.get('agents_enabled') or []))}"
        )
    # human-seat-by-default: read at RUNTIME for the same reason as the agent list.
    if state.get("console"):
        lines.append(f"export OTAMAN_LAUNCH_CONSOLE={_bash_single_quote(state['console'])}")
    lines.append(f"# repos: {','.join(state['repos'])}")
    return "\n".join(lines) + "\n"


def compare_release(server_record: str) -> str:
    """The line a connecting launcher prints, or ``""`` (one-command-upgrade 3.4).

    *server_record* is the server's ``release.yaml``, as read over SSH. Nothing is
    installed or pushed, and a release that cannot be read is never "the same".
    """
    import yaml

    from otaman_cli.commands.upgrade import _installed

    try:
        data = yaml.safe_load(server_record)
        server = data.get("release") or data.get("version")
        server = server.strip() if isinstance(server, str) else ""
    except Exception:  # noqa: BLE001 - empty, absent or not a record
        server = ""
    local = _installed()[0]
    if local and server and local.lstrip("v") == server.lstrip("v"):
        return ""
    return (
        f"otaman releases: this machine {local or 'not readable'}, "
        f"the server {server or 'not readable'}. Nothing was installed."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="launch-resolve.py",
        description="Resolve launch state and emit shell exports",
    )
    parser.add_argument("--connection", help="Connection name from launch-settings.yaml")
    parser.add_argument(
        "--shell",
        default="bash",
        choices=["bash", "zsh", "fish", "powershell", "pwsh", "wsl", "ssh", "cmd"],
        help="Target shell for path expansion (default: bash)",
    )
    parser.add_argument(
        "--otaman-root",
        help="Otaman folder path (default: auto-resolve from cwd)",
    )
    # Model/effort resolution inputs — lets the launcher pass per-repo /
    # per-agent context so resolve_tier picks the right rule.
    parser.add_argument(
        "--repo",
        help="Repo name to use when resolving session model (matches platform.yaml repos[].name)",
    )
    parser.add_argument(
        "--agent",
        help="Agent identity to use when resolving session model (overrides repo's owner lookup)",
    )
    parser.add_argument(
        "--model",
        help="Override session model (highest priority; skips resolution chain)",
    )
    parser.add_argument(
        "--effort",
        help="Override session effort level (highest priority)",
    )
    parser.add_argument(
        "--compare-release",
        action="store_true",
        help="Read a server's release.yaml on stdin; print a line if it differs from this one",
    )
    args = parser.parse_args(argv)
    if args.compare_release:
        # A launcher calls this on connect, from anywhere: no otaman folder needed.
        if line := compare_release(sys.stdin.read()):
            print(line)
        return 0

    # `--otaman-root` maps to `args.otaman_root`. This read `args.maestro_root`,
    # which argparse never defines, so main() raised AttributeError on EVERY
    # invocation — the module was not merely unreached (no production caller, only
    # two test files), it could not run at all. Found by wiring it to
    # `otaman launcher resolve` and invoking it, which is the first time anything
    # had.
    if args.otaman_root:
        root = Path(args.otaman_root).expanduser().resolve()
    else:
        root = find_maestro_root()
        if root is None:
            print(
                "ERROR: no otaman folder found (run from inside a managed repo, "
                "pass --otaman-root, or set MAESTRO_ROOT)",
                file=sys.stderr,
            )
            return 1

    state = resolve(root, args.connection, args.shell)
    # If the caller passed repo/agent/model/effort context, re-resolve
    # the tier with that context (resolve() defaults to no context).
    if args.repo or args.agent or args.model or args.effort:
        tier = resolve_tier(
            root,
            repo=args.repo,
            agent=args.agent,
            cli_model=args.model,
            cli_effort=args.effort,
        )
        state["model"] = tier.model
        state["effort"] = tier.effort
        state["model_source"] = tier.model_source
        state["effort_source"] = tier.effort_source
    for w in state["warnings"]:
        print(f"warning: {w}", file=sys.stderr)

    sys.stdout.write(emit_exports(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
