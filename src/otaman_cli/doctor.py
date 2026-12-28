#!/usr/bin/env python3
"""Otaman Doctor — validate environment readiness for agent development.

Checks:
- Git identity (user.name, user.email)
- Git platform CLI (gh, glab) — installed, authenticated
- Runtimes per repo tech stack (node, python, dotnet)
- Claude CLI installed
- SSH keys for git push
- MCP server dependencies

Output: JSON report to stdout with issues and fixes.

Usage:
    python doctor.py [project-root]

Exit codes:
    0 — all checks passed
    1 — issues found (with fix suggestions)
    2 — error
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:
    yaml = None

# openspec-cli-adoption 2.2 — pin the OpenSpec CLI version everywhere it is
# suggested. `@latest` would silently drift the whole fleet onto an
# unvetted release; the adopted, drift-report-validated version is 1.10.0.
# Bump this single constant on a deliberate cutover, never per-hint.
OPENSPEC_PINNED_VERSION = "1.10.0"
OPENSPEC_INSTALL_HINT = f"npm install -g @fission-ai/openspec@{OPENSPEC_PINNED_VERSION}"


def _run(cmd: list[str], timeout: int = 10) -> tuple[int, str, str]:
    """Run a command and return (returncode, stdout, stderr).

    If the command isn't in PATH, tries to resolve it via _which().
    """
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except FileNotFoundError:
        # Try resolving the binary via _which
        resolved = _which(cmd[0])
        if resolved and resolved != cmd[0]:
            try:
                r = subprocess.run(
                    [resolved] + cmd[1:], capture_output=True, text=True, timeout=timeout
                )
                return r.returncode, r.stdout.strip(), r.stderr.strip()
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
        return -1, "", ""
    except subprocess.TimeoutExpired:
        return -1, "", ""


def _which(name: str) -> str | None:
    """Find executable in PATH or common user-install locations."""
    found = shutil.which(name)
    if found:
        return found
    # Check common user-install locations (not in PATH for non-interactive SSH)
    home = Path.home()
    candidates = [
        home / ".dotnet" / name,  # dotnet-install.sh
        home / ".cargo" / "bin" / name,  # rustup
        home / ".local" / "bin" / name,  # pip --user
        home / "go" / "bin" / name,  # go install
    ]
    # nvm-installed node/npm/claude
    nvm_dir = Path(os.environ.get("NVM_DIR", home / ".nvm"))
    if nvm_dir.is_dir():
        for node_ver in sorted((nvm_dir / "versions" / "node").glob("v*"), reverse=True):
            candidates.append(node_ver / "bin" / name)
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def check_git_identity() -> dict[str, Any]:
    """Check the EFFECTIVE git identity matches the agent this repo declares.

    This read `--global` only, passed whenever any global was set, and prescribed
    `git config --global user.name "Your Name"`. On a fleet where every agent
    shares one `$HOME`, a global identity can only ever be correct for ONE of them
    — so the check passed while commits went out under another agent's name, and
    the remedy it printed steered operators straight into that state.

    Measured by core-agent on 2026-12-23 (`20261223T143530`): 126 PUSHED commits
    across the fleet attributed to an agent who wrote none of them, including
    spec-artifact commits their own instructions forbid absolutely and a human's
    console attestation recorded under an agent's name. `~/.gitconfig` carries
    `user.name = core-agent`, and every repo without a LOCAL override inherits it.

    So the question is not "is an identity configured" but "does the identity this
    repo will actually commit under match the agent that owns it". The `.otaman`
    marker already carries `agent:`, so the ground truth is on disk — the check had
    it available and did not look.

    Where no agent is declared (doctor also runs outside an agent-owned repo), it
    falls back to the original question — is an identity set at all — rather than
    inventing a mismatch it cannot establish.
    """
    result: dict[str, Any] = {"check": "git_identity", "status": "ok", "details": {}}

    # EFFECTIVE, not --global: this is what the next commit will actually carry.
    _, name, _ = _run(["git", "config", "user.name"])
    _, email, _ = _run(["git", "config", "user.email"])
    _, global_name, _ = _run(["git", "config", "--global", "user.name"])

    declared = _declared_agent()
    result["details"]["user_name"] = name or None
    result["details"]["user_email"] = email or None
    result["details"]["declared_agent"] = declared
    result["details"]["from_global"] = bool(name and not _has_local_name())

    issues = []
    if not name:
        issues.append(
            {
                "issue": "Git user.name not configured",
                "fix": (
                    f"git config user.name {declared}"
                    if declared
                    else 'git config user.name "<your-agent-name>"'
                ),
            }
        )
    elif declared and name != declared:
        issues.append(
            {
                "issue": (
                    f"Git user.name is {name!r} but this repo declares agent "
                    f"{declared!r} — commits from here are attributed to the wrong "
                    f"agent" + (" (inherited from ~/.gitconfig)" if not _has_local_name() else "")
                ),
                "fix": f"git config user.name {declared}",
            }
        )
    if not email:
        issues.append(
            {
                "issue": "Git user.email not configured",
                "fix": 'git config user.email "you@example.com"',
            }
        )

    # Not an issue on its own — a global is fine when a local overrides it — but
    # worth saying, because it is the thing that makes every unconfigured repo
    # wrong at once.
    if global_name and declared and global_name != declared:
        result["details"]["global_user_name"] = global_name

    if issues:
        result["status"] = "fail"
        result["issues"] = issues
    return result


def _has_local_name() -> bool:
    """True when this repo sets `user.name` itself rather than inheriting it."""
    rc, out, _ = _run(["git", "config", "--local", "--get", "user.name"])
    return rc == 0 and bool(out)


def _declared_agent() -> str | None:
    """The agent this repo's `.otaman` marker names, via core's reader.

    Core owns the marker's shape — it handles both the file and directory forms —
    so this asks rather than parsing, for the same reason the console picker does
    (#310/#311: a second reader of the marker is how the two came to disagree).
    """
    try:
        from otaman_core._resolve import read_agent

        return read_agent()
    except Exception:  # noqa: BLE001 - no marker / unreadable → fall back to the old question
        return None


def _git_host_pat_is_live(project_root: Path) -> bool:
    """True when platform.yaml has a `git_host:` block AND the PAT validates.

    Used by check_git_platform to decide whether the standalone CLI tool
    (glab/gh/...) is *required* or merely convenient. When the API
    integration is live, cli auth is the secondary path — an install/auth
    gap shouldn't block the user's doctor run.
    """
    try:
        from otaman_core import git_host as gh  # type: ignore
    except ImportError:
        return False
    cfg = gh.load_git_host_config(project_root)
    if cfg is None:
        return False
    try:
        result = gh.resolve_and_validate(cfg, maestro_root=project_root)
    except Exception:  # noqa: BLE001
        return False
    return bool(result.ok)


def check_git_platform(repos: list[dict[str, Any]], project_root: Path) -> dict[str, Any]:
    """Detect git platform from repo remotes and check CLI tools."""
    result: dict[str, Any] = {"check": "git_platform", "status": "ok", "details": {}}

    # Detect platform from remotes
    platforms: dict[str, int] = {}
    for repo in repos:
        repo_dir = project_root / repo["path"]
        if not repo_dir.is_dir():
            continue
        rc, remotes, _ = _run(["git", "-C", str(repo_dir), "remote", "-v"])
        if rc != 0:
            continue
        for line in remotes.splitlines():
            if "github.com" in line:
                platforms["github"] = platforms.get("github", 0) + 1
            elif "gitlab.com" in line or "gitlab" in line.lower():
                platforms["gitlab"] = platforms.get("gitlab", 0) + 1
            elif "bitbucket.org" in line:
                platforms["bitbucket"] = platforms.get("bitbucket", 0) + 1
            elif "dev.azure.com" in line or "visualstudio.com" in line:
                platforms["azure-devops"] = platforms.get("azure-devops", 0) + 1

    if not platforms:
        result["status"] = "warn"
        result["issues"] = [
            {
                "issue": "No git remotes detected — repos may not be pushed",
                "fix": "git remote add origin <url>",
            }
        ]
        return result

    # Primary platform
    primary = max(platforms, key=platforms.get)
    result["details"]["provider"] = primary
    result["details"]["repo_count"] = platforms[primary]

    # Check CLI tool
    cli_map = {
        "github": ("gh", "gh auth status", "sudo apt install gh || brew install gh"),
        "gitlab": ("glab", "glab auth status", "sudo apt install glab || brew install glab"),
        "bitbucket": ("bb", "bb auth status", "pip install bitbucket-cli"),
        "azure-devops": (
            "az",
            "az devops configure --list",
            "curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash",
        ),
    }

    cli_name, auth_cmd, install_cmd = cli_map.get(primary, ("", "", ""))
    issues = []

    # If the native `git_host:` API integration is configured AND its PAT
    # validates, the standalone CLI (glab/gh/bb/az) is no longer required
    # for otaman features — it's just a convenience for terminal browsing.
    # Downgrade install/auth gaps from "fail" to "warn" in that case so the
    # overall doctor run doesn't flag as broken.
    api_live = _git_host_pat_is_live(project_root)
    result["details"]["git_host_api_live"] = api_live
    cli_severity = "medium" if api_live else "high"

    if cli_name:
        cli_path = _which(cli_name)
        result["details"]["cli"] = cli_name
        result["details"]["cli_installed"] = bool(cli_path)

        if not cli_path:
            issue_text = f"{cli_name} CLI not installed"
            issue_text += (
                " — optional, `otaman git-host` covers it via API"
                if api_live
                else " — agents cannot create PRs"
            )
            issues.append(
                {
                    "issue": issue_text,
                    "fix": install_cmd,
                    "severity": cli_severity,
                }
            )
        else:
            # Check authentication
            rc, out, err = _run(auth_cmd.split())
            authenticated = rc == 0
            result["details"]["authenticated"] = authenticated
            if not authenticated:
                issue_text = f"{cli_name} CLI installed but not authenticated"
                if api_live:
                    issue_text += (
                        " — optional, `otaman git-host` is authenticated "
                        "via platform.yaml's `git_host:` block"
                    )
                issues.append(
                    {
                        "issue": issue_text,
                        "fix": f"{cli_name} auth login",
                        "severity": cli_severity,
                    }
                )

    result["details"]["pr_enabled"] = (
        bool(cli_name)
        and result["details"].get("cli_installed")
        and result["details"].get("authenticated", False)
    ) or api_live

    if issues:
        # Only critical/high severity flips the overall status to "fail";
        # medium (when api_live) becomes a warning.
        has_high = any(i.get("severity") in ("critical", "high") for i in issues)
        result["status"] = "fail" if has_high else "warn"
        result["issues"] = issues
    return result


def check_runtimes(repos: list[dict[str, Any]], project_root: Path) -> dict[str, Any]:
    """Check that required runtimes are installed based on repo tech stacks."""
    result: dict[str, Any] = {"check": "runtimes", "status": "ok", "details": {}, "issues": []}

    # Collect required runtimes from tech stacks
    needs_node = False
    needs_python = False
    needs_dotnet = False
    needs_rust = False
    needs_go = False
    needs_java = False

    for repo in repos:
        tech = repo.get("tech", [])
        if any(
            t in tech
            for t in (
                "nodejs",
                "typescript",
                "react",
                "nextjs",
                "vue",
                "angular",
                "express",
                "nestjs",
                "svelte",
            )
        ):
            needs_node = True
        if any(t in tech for t in ("python", "python-ml", "django", "flask", "fastapi")):
            needs_python = True
        if any(t in tech for t in ("csharp", "dotnet")):
            needs_dotnet = True
        if "rust" in tech:
            needs_rust = True
        if "go" in tech:
            needs_go = True
        if any(t in tech for t in ("java", "kotlin")):
            needs_java = True

    # Check each required runtime
    runtimes: dict[str, Any] = {}

    if needs_node:
        node_path = _which("node")
        if node_path:
            rc, ver, _ = _run([node_path, "--version"])
            nvm_dir = os.environ.get("NVM_DIR", os.path.expanduser("~/.nvm"))
            has_nvm = os.path.isdir(nvm_dir)
            in_path = shutil.which("node") is not None
            runtimes["nodejs"] = {
                "version": ver,
                "manager": "nvm" if has_nvm else "system",
                "path": node_path,
            }
            if not in_path:
                runtimes["nodejs"]["note"] = "Found but not in PATH (source ~/.nvm/nvm.sh)"
            # Check npm
            npm_path = _which("npm")
            if npm_path:
                rc, npm_ver, _ = _run(["npm", "--version"])
                runtimes["npm"] = {"version": npm_ver}
        else:
            result["issues"].append(
                {
                    "issue": "Node.js not found — needed for JS/TS repos",
                    "fix": "curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh"
                    " | bash && nvm install 22",
                    "severity": "high",
                }
            )

    if needs_python:
        py_path = _which("python3") or _which("py") or _which("python")
        if py_path:
            rc, ver, _ = _run([py_path, "--version"])
            runtimes["python"] = {"version": ver, "path": py_path}
            # Check pip
            rc, pip_ver, _ = _run([py_path, "-m", "pip", "--version"])
            if rc == 0:
                runtimes["pip"] = {"version": pip_ver.split()[1] if pip_ver else ""}
            else:
                result["issues"].append(
                    {
                        "issue": "pip not available — needed for Python dependency management",
                        "fix": "curl -sSL https://bootstrap.pypa.io/get-pip.py | python3 - --user",
                        "severity": "medium",
                    }
                )
        else:
            result["issues"].append(
                {
                    "issue": "Python not found — needed for ML/backend repos",
                    "fix": "sudo apt install python3 python3-pip",
                    "severity": "high",
                }
            )

    if needs_dotnet:
        dotnet_path = _which("dotnet")
        if dotnet_path:
            rc, ver, _ = _run([dotnet_path, "--version"])
            in_path = shutil.which("dotnet") is not None
            runtimes["dotnet"] = {"version": ver, "path": dotnet_path}
            if not in_path:
                runtimes["dotnet"]["note"] = (
                    "Found but not in PATH (source ~/.bashrc or add ~/.dotnet to PATH)"
                )
            # Check SDKs
            rc, sdks, _ = _run([dotnet_path, "--list-sdks"])
            if sdks:
                runtimes["dotnet"]["sdks"] = sdks.splitlines()
        else:
            result["issues"].append(
                {
                    "issue": ".NET SDK not found — needed for C# repos",
                    "fix": "See https://dot.net/install or: sudo apt install dotnet-sdk-8.0",
                    "severity": "high",
                }
            )

    if needs_rust:
        cargo_path = _which("cargo")
        if cargo_path:
            rc, ver, _ = _run(["rustc", "--version"])
            runtimes["rust"] = {"version": ver}
        else:
            result["issues"].append(
                {
                    "issue": "Rust not found",
                    "fix": "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh",
                    "severity": "high",
                }
            )

    if needs_go:
        go_path = _which("go")
        if go_path:
            rc, ver, _ = _run(["go", "version"])
            runtimes["go"] = {"version": ver}
        else:
            result["issues"].append(
                {
                    "issue": "Go not found",
                    "fix": "See https://go.dev/dl/ or: sudo apt install golang",
                    "severity": "high",
                }
            )

    if needs_java:
        java_path = _which("java")
        if java_path:
            rc, ver, _ = _run(["java", "--version"])
            runtimes["java"] = {"version": ver.splitlines()[0] if ver else ""}
        else:
            result["issues"].append(
                {
                    "issue": "Java not found",
                    "fix": "sudo apt install openjdk-17-jdk",
                    "severity": "high",
                }
            )

    result["details"] = runtimes
    if result["issues"]:
        result["status"] = "fail"
    return result


def check_claude_cli() -> dict[str, Any]:
    """Check Claude CLI is installed and accessible."""
    result: dict[str, Any] = {"check": "claude_cli", "status": "ok", "details": {}}

    claude_path = _which("claude")
    if claude_path:
        rc, ver, _ = _run(["claude", "--version"])
        result["details"]["version"] = ver
        result["details"]["path"] = claude_path
    else:
        # Check if nvm node has it
        nvm_dir = os.environ.get("NVM_DIR", os.path.expanduser("~/.nvm"))
        nvm_claude = Path(nvm_dir) / "versions" / "node"
        found = False
        if nvm_claude.is_dir():
            for node_ver in nvm_claude.iterdir():
                candidate = node_ver / "bin" / "claude"
                if candidate.exists():
                    result["details"]["path"] = str(candidate)
                    result["details"]["note"] = (
                        "Found in nvm but not in PATH — source ~/.nvm/nvm.sh first"
                    )
                    found = True
                    break

        if not found:
            result["status"] = "fail"
            result["issues"] = [
                {
                    "issue": "Claude CLI not installed",
                    "fix": "npm install -g @anthropic-ai/claude-code",
                    "severity": "critical",
                }
            ]
        else:
            result["status"] = "warn"
            result["issues"] = [
                {
                    "issue": "Claude CLI found in nvm but not in current PATH",
                    "fix": 'Add to .bashrc: export NVM_DIR="$HOME/.nvm" '
                    '&& [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"',
                    "severity": "medium",
                }
            ]

    return result


def check_ssh_keys(repos: list[dict[str, Any]], project_root: Path) -> dict[str, Any]:
    """Check SSH keys are available for git push."""
    result: dict[str, Any] = {"check": "ssh_keys", "status": "ok", "details": {}}

    # Check if any repos use SSH remotes
    ssh_repos = 0
    https_repos = 0
    for repo in repos:
        repo_dir = project_root / repo["path"]
        if not repo_dir.is_dir():
            continue
        rc, remotes, _ = _run(["git", "-C", str(repo_dir), "remote", "-v"])
        if rc != 0:
            continue
        for line in remotes.splitlines():
            if "git@" in line:
                ssh_repos += 1
                break
            elif "https://" in line:
                https_repos += 1
                break

    result["details"]["ssh_repos"] = ssh_repos
    result["details"]["https_repos"] = https_repos

    if ssh_repos > 0:
        # Check for SSH keys in common locations
        home = Path.home()
        ssh_dir = home / ".ssh"
        keys: list[Path] = []
        if ssh_dir.is_dir():
            keys.extend(ssh_dir.glob("id_*"))
            keys.extend(ssh_dir.glob("*.pub"))
            keys.extend(ssh_dir.glob("*.pem"))
            keys.extend(ssh_dir.glob("*_key"))
            keys.extend(ssh_dir.glob("github*"))
        # Also check home dir for standalone key files
        for pattern in ("*.prv", "*_key", "github_key", "*.pem"):
            keys.extend(home.glob(pattern))
        # Check git SSH config
        rc, git_ssh, _ = _run(["git", "config", "--global", "core.sshCommand"])
        if git_ssh:
            result["details"]["git_ssh_command"] = git_ssh

        # Also check if gh CLI has auth (covers SSH via gh)
        gh_path = _which("gh")
        if gh_path:
            rc, _, _ = _run([gh_path, "auth", "status"])
            if rc == 0:
                result["details"]["gh_authenticated"] = True

        result["details"]["ssh_keys_found"] = len(keys)
        if keys:
            result["details"]["key_locations"] = [str(k) for k in keys[:5]]

        if not keys and not result["details"].get("gh_authenticated"):
            result["status"] = "warn"
            result["issues"] = [
                {
                    "issue": f"{ssh_repos} repos use SSH remotes but no SSH keys found",
                    "fix": 'ssh-keygen -t ed25519 -C "your@email.com"',
                    "severity": "medium",
                }
            ]

    return result


def check_mcp_deps() -> dict[str, Any]:
    """Check MCP server Python dependencies are available."""
    result: dict[str, Any] = {"check": "mcp_dependencies", "status": "ok", "details": {}}

    issues = []
    for module, pkg in [("fastmcp", "fastmcp"), ("yaml", "pyyaml")]:
        try:
            __import__(module)
            result["details"][module] = "installed"
        except ImportError:
            issues.append(
                {
                    "issue": f"Python module '{module}' not installed — MCP server needs it",
                    "fix": f"pip3 install --user {pkg}",
                    "severity": "high",
                }
            )

    if issues:
        result["status"] = "fail"
        result["issues"] = issues
    return result


def check_tmux() -> dict[str, Any]:
    """Check tmux is installed locally — recommended for remote SSH work.

    tmux lets a Claude Code session survive SSH disconnects: when an unstable
    network drops the connection, the agent process keeps running on the
    server and reattaches when the user relaunches the tab. Without tmux,
    a network drop kills the in-flight session and loses any unstaged work.

    The launcher's per-connection ``reliability: tmux`` (or ``tmux+mosh``)
    setting wraps the inner command in ``tmux new -A -s '<session>' bash -lc
    '<cmd>'`` so this works automatically. tmux must be installed on the
    REMOTE host — this check confirms it's available locally as a proxy
    (most users SSH to a server they also use directly).
    """
    result: dict[str, Any] = {"check": "tmux", "status": "ok", "details": {}}

    tmux_path = _which("tmux")
    if tmux_path:
        rc, ver, _ = _run(["tmux", "-V"])
        result["details"]["version"] = ver.strip() if ver else "installed"
        result["details"]["path"] = tmux_path
    else:
        result["status"] = "warn"
        result["issues"] = [
            {
                "issue": "tmux not installed — highly recommended for remote SSH work",
                "fix": "apt install tmux  /  brew install tmux  /  "
                "see references/connection-resilience.md",
                "severity": "low",
            }
        ]
    return result


def check_openspec(config: dict[str, Any], project_root: Path) -> dict[str, Any]:
    """Check OpenSpec CLI is installed if project uses openspec format."""
    result: dict[str, Any] = {"check": "openspec", "status": "ok", "details": {}}

    specs = config.get("specs", {})
    fmt = specs.get("format", "")
    if fmt != "openspec":
        result["details"]["skipped"] = "specs.format is not openspec"
        return result

    result["details"]["format"] = "openspec"
    specs_path = specs.get("path", "")
    if specs_path:
        result["details"]["specs_path"] = specs_path

    # Check openspec CLI is installed
    openspec_path = _which("openspec")
    if openspec_path:
        rc, ver, _ = _run([openspec_path, "--version"])
        result["details"]["version"] = ver
        result["details"]["path"] = openspec_path
    else:
        # Check if it's installed as npm package but not in PATH (nvm scenario)
        npx_path = _which("npx")
        if npx_path:
            rc, ver, _ = _run([npx_path, "openspec", "--version"])
            if rc == 0:
                result["details"]["version"] = ver
                result["details"]["via_npx"] = True
                result["status"] = "warn"
                result["issues"] = [
                    {
                        "issue": "OpenSpec available via npx but not as global command",
                        "fix": OPENSPEC_INSTALL_HINT,
                        "severity": "low",
                    }
                ]
                return result

        result["status"] = "fail"
        result["issues"] = [
            {
                "issue": "OpenSpec CLI not installed — "
                "specs.format is 'openspec' but the CLI is missing",
                "fix": OPENSPEC_INSTALL_HINT,
                "severity": "high",
            }
        ]

    # Check specs repo exists
    if specs_path:
        specs_dir = (project_root / specs_path).resolve()
        result["details"]["specs_dir_exists"] = specs_dir.is_dir()
        if not specs_dir.is_dir():
            result.setdefault("issues", []).append(
                {
                    "issue": f"Specs directory not found: {specs_path}",
                    "fix": "Clone the specs repo or update specs.path in platform.yaml",
                    "severity": "high",
                }
            )
            result["status"] = "fail"

    return result


def check_maestro_plugin(project_root: Path) -> dict[str, Any]:
    """Check otaman plugin is properly set up."""
    result: dict[str, Any] = {"check": "maestro_plugin", "status": "ok", "details": {}}
    issues = []

    # Check .agents/ exists
    agents_dir = project_root / ".agents"
    if not agents_dir.is_dir():
        issues.append(
            {
                "issue": ".agents/ directory not found — run otaman init first",
                "fix": "otaman init",
                "severity": "critical",
            }
        )

    # Check ownership.json
    ownership = agents_dir / "ownership.json"
    if agents_dir.is_dir() and not ownership.exists():
        issues.append(
            {
                "issue": "ownership.json missing — run otaman init",
                "fix": "otaman init",
                "severity": "critical",
            }
        )

    # Check platform.yaml
    config = project_root / "platform.yaml"
    if not config.exists():
        issues.append(
            {
                "issue": "platform.yaml not found",
                "fix": "otaman scan",
                "severity": "critical",
            }
        )

    # Check .mcp.json in repos
    if config.exists() and yaml:
        with open(config, encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        repos_without_mcp = []
        for repo in cfg.get("repos", []):
            repo_dir = project_root / repo["path"]
            if repo_dir.is_dir() and not (repo_dir / ".mcp.json").exists():
                repos_without_mcp.append(repo["name"])
        if repos_without_mcp:
            # Show the repo names so the user knows which one(s) to fix —
            # not just a count. Re-running `otaman init` is the right path
            # but it must be run from the otaman folder, not from inside a
            # managed repo, so include the absolute path.
            names = ", ".join(repos_without_mcp)
            issues.append(
                {
                    "issue": f"{len(repos_without_mcp)} repo(s) missing .mcp.json "
                    f"(MCP tools won't work): {names}",
                    "fix": f"cd {project_root} && otaman init   "
                    "# re-run from otaman folder to install .mcp.json",
                    "severity": "high",
                }
            )
            result["details"]["repos_without_mcp"] = repos_without_mcp

    if issues:
        result["status"] = "fail"
        result["issues"] = issues
    return result


def check_rogue_bus_roots(project_root: Path) -> dict[str, Any]:
    """bus-test-isolation task 2.2 (rogue-root scan half).

    single-bus-per-program retired every bus location except the program's
    own; the 2026-08-16 incident showed the org-level ``.agents`` re-arming
    silently and collecting unauthenticated writes (including a fake
    privileged-type message from a leaked test run). This check makes that
    detection deliberate instead of accidental:

      - retired org-level ``.agents`` EXISTS            -> warn (medium)
      - its bus holds message files ("fresh writes")     -> fail (high)
      - any of those files carries a PRIVILEGED type     -> fail (critical,
        quarantine guidance; ledger verification of canonical-bus files is
        the provenance-audit half, landing with otaman-core 1.3)

    The org level is located by interpreting the DECLARED layout
    (bus_target.derive_local_context) — consistent with the no-discovery
    rule, a non-conforming layout means "nothing to scan", not a walk-up.
    CI-runnable: pure filesystem, no env, no network.
    """
    from otaman_cli.bus_target import derive_local_context

    result: dict[str, Any] = {
        "check": "rogue_bus_roots",
        "status": "ok",
        "details": {},
    }
    issues: list[dict[str, Any]] = []

    ctx = derive_local_context(project_root)
    if ctx is None:
        result["details"]["scanned"] = False
        result["details"]["reason"] = "org layout not derivable from project root; nothing to scan"
        return result

    rogue = ctx.org_root / ".agents"
    result["details"]["scanned"] = True
    result["details"]["org_level_agents"] = str(rogue)
    result["details"]["exists"] = rogue.is_dir()

    if not rogue.is_dir():
        return result

    issues.append(
        {
            "severity": "medium",
            "issue": (
                f"retired org-level bus root exists: {rogue} — single-bus-per-program "
                "permanently retired this slot as a bus location"
            ),
            "fix": (
                "Remove (or re-disable, e.g. rename to .agents.disabled-<date>) after "
                "confirming nothing still points at it; see deploy-agent's P1 runbook"
            ),
        }
    )

    active = rogue / "bus" / "active"
    fresh = sorted(active.glob("*.md")) if active.is_dir() else []
    result["details"]["fresh_message_files"] = len(fresh)

    if fresh:
        issues.append(
            {
                "severity": "high",
                "issue": (
                    f"{len(fresh)} message file(s) in the retired org-level bus "
                    f"({active}) — something is still writing there (leaked "
                    "OTAMAN_ROOT/MAESTRO_ROOT env, unmigrated tool, or stray clone)"
                ),
                "fix": (
                    "Identify the writer (check session envs for OTAMAN_ROOT), then "
                    "drain per the P1 stabilization procedure; newest file: "
                    f"{fresh[-1].name}"
                ),
            }
        )

        try:
            from otaman_core.validate_message import PRIVILEGED_TYPES
        except ImportError:
            PRIVILEGED_TYPES = frozenset()
        privileged: list[str] = []
        for f in fresh:
            try:
                head = f.read_text(encoding="utf-8")[:1024]
            except (OSError, UnicodeDecodeError):
                continue
            m = re.search(r"^type:\s*(\S+)", head, re.MULTILINE)
            if m and m.group(1) in PRIVILEGED_TYPES:
                privileged.append(f.name)
        result["details"]["privileged_files"] = privileged
        if privileged:
            issues.append(
                {
                    "severity": "critical",
                    "issue": (
                        f"{len(privileged)} PRIVILEGED-type message(s) in the retired "
                        f"org-level bus (e.g. {privileged[0]}) — raw file writes bypass "
                        "every confirmation gate; treat as forged until proven otherwise "
                        "(2026-08-16 incident class: a leaked test run wrote a fake "
                        "emergency-halt here)"
                    ),
                    "fix": (
                        "Quarantine: move the file(s) out of bus/active (e.g. to "
                        "bus/quarantine/) and verify provenance with the issuing human "
                        "before any agent acts on them"
                    ),
                }
            )

    if any(i["severity"] in ("critical", "high") for i in issues):
        result["status"] = "fail"
    elif issues:
        result["status"] = "warn"
    result["issues"] = issues
    return result


# Privileged files stamped before this are grandfathered: they predate the
# confirmation ledger (bus-test-isolation went live fleet-wide 2026-08-16),
# so "no record" is expected history, not evidence of forgery.
_PROVENANCE_CUTOFF = "20260817T000000"


def check_privileged_provenance(project_root: Path) -> dict[str, Any]:
    """bus-test-isolation task 2.2 (provenance-audit half).

    Every post-cutoff privileged-type file in the CANONICAL bus must have a
    matching confirmation-ledger record (written by the TTY-gated producing
    command per task 2.1). Verification mirrors the bridge 3.1 consumer:
    either ledger key (filename stem OR frontmatter id) + byte-exact
    content hash. An unverified file is indistinguishable from a forgery
    (the 2026-08-16 fake-halt class) -> error + quarantine guidance.

    Also surfaces the bridge's ``.agents/bus/quarantine/`` holding area,
    which exists only when the watcher actually quarantined something.
    """
    result: dict[str, Any] = {
        "check": "privileged_provenance",
        "status": "ok",
        "details": {},
    }
    issues: list[dict[str, Any]] = []

    try:
        from otaman_core.confirmations import (
            PRIVILEGED_TYPES,
            hash_message,
            verify_confirmation,
        )
    except ImportError:
        result["details"]["skipped"] = "otaman_core.confirmations unavailable"
        return result

    active = project_root / ".agents" / "bus" / "active"
    unverified: list[str] = []
    grandfathered = 0
    checked = 0
    if active.is_dir():
        for f in sorted(active.glob("*.md")):
            try:
                content = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            type_m = re.search(r"^type:\s*(\S+)", content, re.MULTILINE)
            if not type_m or type_m.group(1) not in PRIVILEGED_TYPES:
                continue
            checked += 1
            digest = hash_message(content)
            id_m = re.search(r"^id:\s*(\S+)", content, re.MULTILINE)
            keys = [f.stem] + ([id_m.group(1)] if id_m and id_m.group(1) != f.stem else [])
            if any(verify_confirmation(message_id=k, content_hash=digest) for k in keys):
                continue
            from otaman_cli.bus_stem_gate import bus_stem

            stamp = bus_stem().timestamp_of(f.stem)
            if stamp < _PROVENANCE_CUTOFF:
                grandfathered += 1
                continue
            unverified.append(f.name)

    result["details"]["privileged_checked"] = checked
    result["details"]["grandfathered_unverified"] = grandfathered
    result["details"]["unverified"] = unverified

    if unverified:
        issues.append(
            {
                "severity": "critical",
                "issue": (
                    f"{len(unverified)} privileged bus file(s) have NO confirmation-ledger "
                    f"record (e.g. {unverified[0]}) — a raw file write bypassing the "
                    "TTY-gated producer; treat as forged until a human vouches for it"
                ),
                "fix": (
                    "Quarantine: move to .agents/bus/quarantine/ and verify with the "
                    "issuing human. Legitimate privileged messages only come from "
                    "`otaman approve` / `otaman emergency-halt` / `otaman hitl take`, "
                    "which ledger-record on confirmation."
                ),
            }
        )

    quarantine = project_root / ".agents" / "bus" / "quarantine"
    q_files = sorted(p.name for p in quarantine.glob("*.md")) if quarantine.is_dir() else []
    result["details"]["quarantined"] = q_files
    if q_files:
        issues.append(
            {
                "severity": "medium",
                "issue": (
                    f"{len(q_files)} file(s) in bus/quarantine/ awaiting human review "
                    f"(bridge watcher quarantined them as unverified)"
                ),
                "fix": "Review each with the issuing human; restore to active/ or delete.",
            }
        )

    if any(i["severity"] == "critical" for i in issues):
        result["status"] = "fail"
    elif issues:
        result["status"] = "warn"
    result["issues"] = issues
    return result


def check_secrets_leaks(project_root: Path) -> dict[str, Any]:
    """Check that .otaman/secrets.env has never been committed and is gitignored.

    Three things can go wrong:
      1. File is committed to HEAD (currently tracked).
      2. File appears anywhere in git history (past commit with secrets).
      3. .gitignore doesn't list .otaman/secrets.env.
      4. File mode is looser than 0600 on POSIX.

    Severity levels:
      - Tracked in HEAD or in history => CRITICAL (rotate tokens + purge history)
      - Missing gitignore entry       => HIGH (file could be accidentally staged)
      - Loose mode                     => MEDIUM
    """
    result: dict[str, Any] = {
        "check": "secrets_leaks",
        "status": "ok",
        "details": {},
    }
    issues: list[dict[str, Any]] = []

    secrets_path = project_root / ".otaman" / "secrets.env"
    result["details"]["secrets_env_present"] = secrets_path.is_file()

    # Only run git checks if the folder is a git repo.
    is_git = (project_root / ".git").exists()
    result["details"]["git_repo"] = is_git

    if is_git:
        # 1. Tracked in HEAD?
        rc, out, _ = _run(
            ["git", "-C", str(project_root), "ls-files", "--error-unmatch", ".otaman/secrets.env"],
            timeout=10,
        )
        tracked = rc == 0
        result["details"]["tracked_in_head"] = tracked
        if tracked:
            issues.append(
                {
                    "issue": ".otaman/secrets.env is tracked in git — secrets may leak on push",
                    "fix": (
                        "Rotate any tokens stored here, then:\n"
                        "  git -C <otaman-folder> rm --cached .otaman/secrets.env\n"
                        "  git -C <otaman-folder> commit -m 'untrack secrets.env'\n"
                        "  (see: https://github.com/newren/git-filter-repo to purge from history)"
                    ),
                    "severity": "critical",
                }
            )

        # 2. Appears anywhere in history?
        rc, out, _ = _run(
            [
                "git",
                "-C",
                str(project_root),
                "log",
                "--all",
                "--pretty=format:%H",
                "--",
                ".otaman/secrets.env",
            ],
            timeout=15,
        )
        in_history = bool(out.strip())
        result["details"]["in_git_history"] = in_history
        if in_history and not tracked:
            # Only flag separately if it's not also currently tracked
            commit_count = len([line for line in out.splitlines() if line.strip()])
            issues.append(
                {
                    "issue": (
                        f".otaman/secrets.env appears in {commit_count} past commit(s) — "
                        f"secrets may still be exposed in history"
                    ),
                    "fix": (
                        "Rotate any tokens that may have been committed, then purge:\n"
                        "  git filter-repo --path .otaman/secrets.env --invert-paths\n"
                        "  (or: git filter-branch ... --force-push afterwards)"
                    ),
                    "severity": "critical",
                }
            )
    else:
        result["details"]["tracked_in_head"] = False
        result["details"]["in_git_history"] = False

    # 3. Gitignore entry present?
    gitignore = project_root / ".gitignore"
    required_entries = (".otaman/secrets.env",)
    missing_gi: list[str] = []
    if gitignore.exists():
        content = gitignore.read_text(encoding="utf-8")
        entries = {ln.strip() for ln in content.splitlines()}
        for req in required_entries:
            if req not in entries:
                missing_gi.append(req)
    else:
        missing_gi = list(required_entries)
    result["details"]["gitignore_missing"] = missing_gi
    if missing_gi:
        # Show the resolved gitignore path so the user knows WHICH file to
        # edit. When `otaman doctor` is run from a managed repo (not the
        # otaman folder), project_root resolves to the otaman folder via
        # the .otaman marker (or legacy: .maestro) — and that's the .gitignore that needs the
        # entry, not the current repo's. Showing the absolute path
        # eliminates the foot-gun.
        gi_display = str(gitignore)
        issues.append(
            {
                "issue": f".gitignore missing entries: {', '.join(missing_gi)} "
                f"(file: {gi_display})",
                "fix": (
                    f"Run `otaman init` from the otaman folder ({project_root}) to regenerate, "
                    f"or add manually:\n"
                    f"  echo '.otaman/secrets.env' >> {gi_display}"
                ),
                "severity": "high",
            }
        )

    # 4. Mode check (POSIX only).
    if secrets_path.is_file() and os.name == "posix":
        try:
            mode = secrets_path.stat().st_mode & 0o777
            result["details"]["mode"] = f"{mode:o}"
            if mode not in (0o600, 0o400):
                issues.append(
                    {
                        "issue": f".otaman/secrets.env mode is {mode:o} (should be 600 or 400)",
                        "fix": f"chmod 600 {secrets_path}",
                        "severity": "medium",
                    }
                )
        except OSError:
            pass

    if issues:
        # Elevate overall status to the worst severity present.
        has_critical = any(i["severity"] == "critical" for i in issues)
        result["status"] = "fail" if has_critical else "warn"
        result["issues"] = issues
    return result


def _render_connection_surfaces(project_root: Path, conns: list) -> dict[str, str]:
    """Capture the exact stdout of every rendered connection surface.

    Runs `connection list` and `connection show <name>` for each connection
    and returns ``{surface_label: rendered_text}``. Used only by the no-leak
    check below — it scans this text for resolved values.
    """
    import contextlib
    import io

    from otaman_cli.commands import connection as _conn

    surfaces: dict[str, str] = {}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _conn._cmd_list(project_root, [])
    surfaces["list"] = buf.getvalue()
    for c in conns:
        b = io.StringIO()
        with contextlib.redirect_stdout(b):
            _conn._cmd_show(project_root, [c.name])
        surfaces[f"show:{c.name}"] = b.getvalue()
    return surfaces


def check_connection_value_leaks(project_root: Path) -> dict[str, Any]:
    """agent-credential-access 3.2 — assert NO secret value leaks into a
    rendered connection surface (values-never-exposed enforcement gate).

    Resolves each connection's ``secret_ref`` to its actual value AT THE CALL
    SITE (the value is held only to compare — never printed, even on
    failure), renders `connection list` / `connection show`, and fails
    CRITICAL if any resolved value appears in that output. The surfaces store
    a ``secret_ref`` (the backend key NAME), so a passing run proves the
    invariant holds; a failure names the surface + ref, never the value.
    """
    result: dict[str, Any] = {"check": "connection_value_leaks", "status": "ok", "details": {}}
    issues: list[dict[str, Any]] = []

    try:
        from otaman_core._secrets import SecretRef
        from otaman_core._secrets import resolve as _resolve_secret
        from otaman_core.connections import resolve_for
    except ImportError:
        result["details"]["skipped"] = "otaman_core.connections unavailable"
        return result

    try:
        conns = resolve_for(project_root)
    except Exception as exc:  # noqa: BLE001 - malformed connections.yaml is a different check's job
        # TYPE ONLY, and this one is NOT merely defensive. This check reads
        # `connections.yaml` and resolves secret_refs, and it is safe to echo a
        # parse error here only because that file holds POINTERS and never
        # values — which is precisely the invariant THIS CHECK EXISTS TO VERIFY.
        # Its own error path would otherwise trust the thing it was built to
        # confirm: write a literal credential into connections.yaml (the exact
        # violation hunted here), have the file then fail to parse, and the
        # message could quote the literal into a report that `main()` prints as
        # JSON — while the check never got far enough to report the violation.
        # Found by plugin-agent reviewing cli #394 (20261227T034541).
        result["details"]["skipped"] = (
            f"could not resolve connections: {type(exc).__name__} "
            "(message omitted — this report is printed as JSON and the file "
            "being read may itself contain the credential this check hunts)"
        )
        return result

    result["details"]["connections"] = len(conns)
    if not conns:
        return result

    # Resolve backed refs to values (call-site; walk tenant then workspace).
    values: dict[str, str] = {}
    for c in conns:
        if not c.secret_ref:
            continue
        val = _resolve_secret(
            SecretRef(
                [
                    {"type": "dotenv", "name": c.secret_ref, "scope": "tenant"},
                    {"type": "dotenv", "name": c.secret_ref},
                ]
            ),
            maestro_root=project_root,
        )
        if val:
            values[c.secret_ref] = val
    result["details"]["resolvable_secrets"] = len(values)
    if not values:
        return result  # nothing resolvable → nothing that could leak

    surfaces = _render_connection_surfaces(project_root, conns)
    for surface, text in surfaces.items():
        for ref, val in values.items():
            if val and val in text:
                issues.append(
                    {
                        "issue": (
                            f"secret value for '{ref}' appeared in `connection {surface}` "
                            "output — values-never-exposed violation"
                        ),
                        "fix": (
                            "The surface must render secret_ref (the backend key name), "
                            "never the resolved value. Resolution belongs at the call site only."
                        ),
                        "severity": "critical",
                    }
                )

    if issues:
        result["status"] = "fail"
        result["issues"] = issues
    return result


def check_git_host(project_root: Path) -> dict[str, Any]:
    """Validate the `git_host:` PAT if configured; summarize detected remotes.

    Four states the user cares about:
      - No git_host: block          → status=ok, informational detail
      - Block present, token resolves + API 200 → status=ok, identity in detail
      - Block present, token missing from source chain → warn
      - Block present, token rejected by the provider (403/401) → fail

    Also surfaces when platform.yaml's declared provider doesn't match
    what the repos' origin remotes look like (common on copy-pasted
    configs).
    """
    result: dict[str, Any] = {
        "check": "git_host",
        "status": "ok",
        "details": {},
    }

    try:
        from otaman_core import git_host as gh  # type: ignore
    except ImportError as e:
        result["details"]["import_error"] = str(e)
        return result

    # Summarize origin remotes per repo (informational).
    detected = gh.detect_remotes_for_maestro(project_root)
    summary = []
    providers_seen: set[str] = set()
    for name, info in detected:
        if info is None:
            summary.append({"repo": name, "remote": None})
        else:
            providers_seen.add(info.provider)
            summary.append(
                {
                    "repo": name,
                    "provider": info.provider,
                    "host": info.host,
                    "slug": info.slug,
                }
            )
    result["details"]["remotes"] = summary

    cfg = gh.load_git_host_config(project_root)
    if cfg is None:
        result["details"]["configured"] = False
        return result

    result["details"]["configured"] = True
    result["details"]["provider"] = cfg.provider
    result["details"]["host"] = cfg.host

    issues: list[dict[str, Any]] = []

    # Config/provider mismatch — usually a stale copy-paste.
    if providers_seen and cfg.provider not in providers_seen and "unknown" not in providers_seen:
        issues.append(
            {
                "issue": (
                    f"platform.yaml git_host.provider={cfg.provider!r} but "
                    f"origin remotes point at {sorted(providers_seen)}"
                ),
                "fix": (
                    "Either update `git_host.provider` in platform.yaml to match "
                    "your remotes, or re-point origin if it's wrong."
                ),
                "severity": "medium",
            }
        )

    # Token resolution + validation.
    try:
        validation = gh.resolve_and_validate(cfg, maestro_root=project_root)
    except Exception as e:  # noqa: BLE001
        validation = gh.ValidationResult(ok=False, error=f"exception: {e}")

    result["details"]["token_ok"] = validation.ok
    if validation.ok:
        if validation.identity:
            result["details"]["authenticated_as"] = validation.identity
        if validation.scopes:
            result["details"]["scopes"] = validation.scopes
    else:
        # Distinguish "token absent" (likely user forgot to set env var)
        # from "token rejected" (likely expired / wrong scope).
        err = validation.error or ""
        if "not found" in err:
            issues.append(
                {
                    "issue": "git_host token not resolvable from configured sources",
                    "fix": (
                        "Set the env var named in platform.yaml's git_host.token "
                        "sources, or add it to .otaman/secrets.env."
                    ),
                    "severity": "high",
                }
            )
        else:
            issues.append(
                {
                    "issue": f"git_host token rejected by provider: {err}",
                    "fix": (
                        "Token may have expired or been revoked. Regenerate a "
                        "PAT and re-add to .otaman/secrets.env."
                    ),
                    "severity": "high",
                }
            )

    if issues:
        result["status"] = "warn"  # token issues don't break core workflow
        result["issues"] = issues
    return result


def _marker_is_tracked(marker: Path) -> bool:
    """True when git tracks *marker* — i.e. a checkout, not a writer, restores it.

    Unknown states answer False, which routes to the find-the-writer remedy:
    that text is a safe default (it starts with "delete it"), whereas wrongly
    telling someone to `git rm --cached` an untracked file is a dead end.
    """
    r = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", marker.name],
        cwd=str(marker.parent),
        capture_output=True,
        text=True,
    )
    return r.returncode == 0


def check_retired_identity_marker(project_root: Path) -> dict[str, Any]:
    """`.agents/current-agent` must not exist — team-mode D3/B1 cutover.

    The ruling as amended (Roman 2026-09-11, 20260911T113813) says: "CUTOVER — NO
    dual-read window: the release shipping B1 carries an explicit migration step that
    removes the marker, doctor ERRORs if one reappears". The resolver step was deleted
    in cli #281; THIS is the other half of the same clause, which had never shipped.

    `fail`, not `warn`: one shared file across N sessions is last-writer-wins, and the
    consequence is not cosmetic. Measured 2026-10-03 — the live marker read
    `fswatch-agent` (written 10-01) and plugin's post-commit hook attributed every
    repo's commits in the fleet to them for two days (20261003T121802); fswatch-agent
    had committed nothing.

    A reappearing marker has TWO causes and the remedy must name the right one. The
    original text assumed the first — something is still writing it — and that is
    correct for an untracked marker. But a marker COMMITTED to the otaman repo
    reappears with no writer at all: `init --update` deletes it, the next checkout
    restores it. deploy-agent root-caused exactly that on otaman-dev
    (20261008T113746): content `romans`, added 2026-08-16 in c91f2da as collateral in
    an unrelated commit, file mtime equal to the last `reset: moving to origin/main`.
    They grepped otaman-cli, otaman-core, otaman-plugin, the installed venv and the
    deployed plugin tree — no production code writes it.

    So an operator following the find-the-writer remedy hunted a hook that does not
    exist, found nothing, and watched the ERROR come back on the next pull. That is
    the worst case for a `fail` check — permanent, loud, and unfixable by its own
    instructions — and it teaches people to ignore doctor output, which is the
    backstop that renders a silently-HALTED session. Hence the tracked-ness probe
    below: same severity, correct cause, actionable fix.
    """
    result: dict[str, Any] = {
        "check": "retired_identity_marker",
        "status": "ok",
        "details": {},
    }
    marker = project_root / ".agents" / "current-agent"
    if not marker.is_file():
        result["details"]["marker"] = "absent (retired — correct)"
        return result

    try:
        contained = next(
            (
                ln.strip()
                for ln in marker.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ),
            "",
        )
    except OSError as exc:  # unreadable is still PRESENT, which is the finding
        contained = f"<unreadable: {exc}>"

    tracked = _marker_is_tracked(marker)

    result["status"] = "fail"
    result["details"]["marker"] = f"PRESENT (retired): {marker}"
    result["details"]["contains"] = contained or "<empty>"
    result["details"]["tracked"] = tracked

    # The consequence is stated conditionally on purpose. A finding that
    # overstates its own impact gets discounted, and on a host whose hook
    # already resolves via `otaman whoami --resolve-only` nothing reads this
    # file. The risk that keeps the severity at `fail` is a tenant whose hook
    # has NOT been updated — which is a real tenant, not a hypothetical one.
    shared_file_risk = (
        "One shared file across N sessions is last-writer-wins: on any tenant whose "
        "hook still reads it, whatever wrote it last claims every repo's identity."
    )

    if tracked:
        message = (
            f".agents/current-agent exists and is RETIRED — it names "
            f"{contained or '<empty>'!r}, and it is COMMITTED to this repo. "
            f"That is why it keeps coming back: `otaman init --update` deletes it "
            f"and the next checkout restores it. {shared_file_risk}"
        )
        fix = (
            "There is NO writer to hunt — git is the writer. Untrack it: "
            "`git rm --cached .agents/current-agent`, add `.agents/current-agent` to "
            "the otaman repo's .gitignore (`otaman scan --update` appends it for you), "
            "then commit. Identity resolves from the repo's .otaman agent: field or "
            "platform.yaml ownership; a path's owner is `otaman whoami --for-path <repo>`."
        )
    else:
        message = (
            f".agents/current-agent exists and is RETIRED — it names "
            f"{contained or '<empty>'!r}, and it is NOT tracked by git, so something "
            f"WROTE it. {shared_file_risk}"
        )
        fix = (
            "Delete it, then find the writer — a hook or runbook step still "
            "producing it is the actual defect. Identity resolves from the repo's "
            ".otaman agent: field or platform.yaml ownership; a path's owner is "
            "`otaman whoami --for-path <repo>`."
        )

    result["issues"] = [{"severity": "high", "message": message, "fix": fix}]
    return result


def check_critic_policy(project_root: Path) -> dict[str, Any]:
    """Verification-gate critic selection: effective policy per hook (csp 1.3).

    Reports the configured chain, what it resolves to where the inputs are
    locally derivable, and the clearance roster. A config that exists and does
    not parse is NOT CHECKED — "no gate policy declared" would be the same
    fail-open conflation corrected in #223 and #227.
    """
    result: dict[str, Any] = {"check": "critic_policy", "status": "ok", "details": {}}
    try:
        from otaman_cli import critic_policy
    except Exception as exc:  # noqa: BLE001 - old bundle → not-checked, not "clean"
        result["status"] = "warn"
        result["details"]["skipped"] = f"critic-policy support unavailable: {exc}"
        return result

    surface = critic_policy.load(project_root)
    if surface.error:
        result["status"] = "warn"
        result["details"]["gates"] = f"NOT CHECKED — {surface.error}"
        return result
    if not surface.configured:
        result["details"]["gates"] = (
            f"no {critic_policy.CONFIG_NAME} — no critic-selection policy declared"
        )
        return result

    result["details"]["hooks"] = len(surface.hooks)
    result["details"]["effective"] = ", ".join(f"{h.hook}={h.primary}" for h in surface.hooks)
    # The rendered sets are proposal-independent; the invariant is proposal-dependent.
    result["details"]["critics_are"] = critic_policy.PRE_EXCLUSION_NOTE
    result["details"]["cleared_agents"] = len(surface.roster.rows)
    # csp 1.5 — role-based selects from this table, so its size is part of reading a
    # hook's result: "selected nobody" means something different when it is empty.
    result["details"]["role_holders"] = len(surface.roster.roles)
    issues: list[dict[str, Any]] = []

    # The `critics_are` note above asserts CANON. Whether this bundle keeps it is a
    # different fact, and before core #104 nothing did — so a reader trusting the note
    # on an older bundle would believe an exclusion that never happens. Placed after
    # `issues` exists: the first version appended to it three lines early, which would
    # have raised UnboundLocalError on exactly the old-bundle path it reports.
    if critic_policy.invariant_enforced():
        result["details"]["proposer_exclusion"] = "enforced by the selection engine"
    else:
        result["status"] = "warn"
        result["details"]["proposer_exclusion"] = critic_policy.INVARIANT_NOT_ENFORCED
        issues.append(
            {
                "severity": "high",
                "message": critic_policy.INVARIANT_NOT_ENFORCED,
                "fix": "update the bundle — a proposer can currently be its own critic",
            }
        )

    if not surface.roster.rows:
        # sensitivity-scoped selection with no clearances drops every critic,
        # which renders as a gate that silently selects nobody.
        result["status"] = "warn"
        issues.append(
            {
                "severity": "medium",
                "message": "no clearances declared — sensitivity-scoped selection drops everyone",
                "fix": f"declare `clearances:` in {critic_policy.CONFIG_NAME}",
            }
        )
    for hook in surface.hooks:
        # csp's D4 invariant (ruling 20261001): no policy may select the proposer as
        # a critic of their own proposal. A hook resolving to ONE candidate therefore
        # has nobody for that agent's own proposals — the fallback decides them, or
        # nothing does. Surfaced before dispatch rather than discovered at it.
        lone = hook.single_candidate
        if lone:
            result["status"] = "warn"
            issues.append(
                {
                    "severity": "medium" if hook.fallback else "high",
                    "message": (
                        f"{hook.hook}: only {lone} qualifies, so their own proposals "
                        "exclude the entire set"
                        + (
                            f" — fallback {hook.fallback} decides those"
                            if hook.fallback
                            else " and NO fallback is declared"
                        )
                    ),
                    "fix": (
                        "clear a second critic for this hook, or declare a fallback"
                        if not hook.fallback
                        else "accept that this agent's proposals always take the fallback"
                    ),
                }
            )
        if hook.evaluated and not hook.critics:
            result["status"] = "warn"
            issues.append(
                {
                    "severity": "medium",
                    "message": f"{hook.hook}: {hook.primary} selects nobody",
                    "fix": "declare a fallback, or check the inputs the policy reads",
                }
            )
        if hook.could_not_know:
            # csp 1.5. core #122 distinguishes "could not evaluate" (missing declared
            # input, names it) from "evaluated and selected nobody". Rendering them the
            # same way is the defect this task exists to remove: one is a gap in what
            # this surface can see, the other is a gap in the config.
            result["status"] = "warn"
            issues.append(
                {
                    "severity": "low",
                    "message": (
                        f"{hook.hook}: could not know who this hook selects — "
                        + ", ".join(hook.could_not_know)
                        + " is not available from a checkout"
                    ),
                    "fix": (
                        "a live gate supplies it; nothing to change in config "
                        "unless the hook is meant to resolve offline"
                    ),
                }
            )
        if hook.self_owned_uncovered:
            # plugin-agent's csp finding (20261003T032605), reproduced through core's
            # engine: with `stakeholder-affected` + a fallback that selects over
            # sensitivity rather than candidates, a proposal affecting only the
            # proposer's own repo gets NO critic — the commonest proposal shape in the
            # fleet. The runtime says `no-eligible-critic`, which is honest about the
            # outcome and silent about the cause being a config pairing. This names the
            # cause before a proposal hits it.
            result["status"] = "warn"
            who = ", ".join(hook.self_owned_uncovered)
            issues.append(
                {
                    "severity": "medium",
                    "message": (
                        f"{hook.hook}: a self-owned proposal by {who} selects NO critic "
                        f"— primary {hook.primary!r} empties under the proposer-exclusion "
                        f"invariant and fallback {hook.fallback!r} selects nobody either"
                    ),
                    "fix": (
                        "choose a fallback that selects over candidates (e.g. role-based), "
                        "or state that self-owned proposals are out of scope for this hook"
                    ),
                }
            )
        if "dropped for missing clearance" in (hook.note or ""):
            result["status"] = "warn"
            issues.append(
                {
                    "severity": "low",
                    "message": f"{hook.hook}: {hook.note}",
                    "fix": "grant the clearance, or accept the layer renders not-run",
                }
            )
    if issues:
        result["issues"] = issues
    return result


def check_llm_routing(project_root: Path) -> dict[str, Any]:
    """Effective LLM route per agent (llm-router-backend 1.4).

    Resolution is core's — `effective_route` is the single resolution point — so
    this reports what the bridge's dispatch will see, never its own reading of
    `agents[].route`. A doctor view that parsed the raw field itself could show a
    human a route the dispatch guard would then refuse.

    An unreadable `router:` block is NOT CHECKED, never "no routing configured":
    opting out of routing and failing to express it are opposite facts, and
    conflating them is the fail-open class corrected in #223, #227 and #235.

    The one finding this raises is pre-dispatch: a route that leaves the tenant
    while `local_only_classes` is declared means every guarded call on that agent
    refuses at dispatch. Legitimate for unguarded content, so a warning rather than
    a failure — but a config finding beats a runtime refusal.
    """
    result: dict[str, Any] = {"check": "llm_routing", "status": "ok", "details": {}}
    try:
        from otaman_cli import llm_routes
    except Exception as exc:  # noqa: BLE001 - old bundle → not-checked, not "clean"
        result["status"] = "warn"
        result["details"]["skipped"] = f"llm-routing support unavailable: {exc}"
        return result

    surface = llm_routes.load(project_root)
    if surface.error:
        result["status"] = "warn"
        result["details"]["routing"] = f"NOT CHECKED — {surface.error}"
        return result

    result["details"]["backend"] = surface.backend
    if not surface.configured:
        # The spec's opt-in-means-zero-change scenario, stated rather than silent.
        result["details"]["routing"] = "no router: block — native path, unchanged"
        return result

    routed = [r for r in surface.routes if not r.default_path]
    result["details"]["agents"] = len(surface.routes)
    result["details"]["routed"] = len(routed)
    result["details"]["effective"] = ", ".join(f"{r.agent}={r.label}" for r in routed) or "none"
    result["details"]["local_only_classes"] = (
        ", ".join(surface.local_only_classes) or "none declared"
    )

    issues: list[dict[str, Any]] = []
    for route in surface.guarded_routes:
        result["status"] = "warn"
        issues.append(
            {
                "severity": "medium",
                "message": (
                    # `route.family` in PROSE, naming the target — not a route key.
                    # lrb gate 2.1 forbids a hand-formatted route KEY outside core's
                    # llm_router; a sentence that says which family a call leaves to is
                    # not one, and `route.key` is what the per-agent listing renders.
                    f"{route.agent} routes to {route.family} which leaves the tenant, "
                    f"while local-only classes are declared "
                    f"({', '.join(surface.local_only_classes)}) — guarded calls refuse "
                    "at dispatch"
                ),
                "fix": "route the agent to a local target, or drop the class from local_only",
            }
        )
    invalid = [r.agent for r in surface.routes if "[invalid:" in r.agent]
    if invalid:
        result["status"] = "warn"
        issues.append(
            {
                "severity": "medium",
                "message": f"route declaration could not be parsed: {', '.join(invalid)}",
                "fix": "fix agents[].route — a family string, or {family, model, local}",
            }
        )
    if issues:
        result["issues"] = issues
    return result


def check_security_gates(project_root: Path) -> dict[str, Any]:
    """Hook C's ladder: layers configured/effective per repo (sghc 1.2).

    Verdicts use the runtime-freshness vocabulary so one doctor run does not
    speak two dialects, plus `skipped` for an opt-out repo — which the spec
    requires be visible, because a repo missing from the report cannot be told
    from a repo nobody configured.

    A `security-gates:` block that exists and does not parse reports NOT CHECKED,
    never "no gates": that conflation is the fail-open class this repo fixed
    twice in cli #223.
    """
    result: dict[str, Any] = {"check": "security_gates", "status": "ok", "details": {}}
    try:
        from otaman_cli.security_gates import (
            NOT_CHECKED,
            SKIPPED,
            STALE,
            evaluate,
            python_sources,
            scan_suppressions,
        )
    except Exception as exc:  # noqa: BLE001 - old bundle → not-checked, not "clean"
        result["status"] = "warn"
        result["details"]["skipped"] = f"security-gates support unavailable: {exc}"
        return result

    report = evaluate(project_root)
    if report.error:
        result["status"] = "warn"
        result["details"]["gates"] = f"NOT CHECKED — {report.error}"
        return result

    if not report.repos:
        result["details"]["gates"] = "no `security-gates:` block — no ladder declared"
    else:
        counts: dict[str, int] = {}
        for repo in report.repos:
            counts[repo.verdict] = counts.get(repo.verdict, 0) + 1
        result["details"]["repos"] = len(report.repos)
        result["details"]["verdicts"] = ", ".join(f"{n} {v}" for v, n in sorted(counts.items()))
        issues: list[dict[str, Any]] = []
        for repo in report.repos:
            if repo.verdict in (NOT_CHECKED, STALE):
                result["status"] = "warn"
                issues.append(
                    {
                        "severity": "medium" if repo.verdict == STALE else "low",
                        "message": f"{repo.repo}: {repo.verdict} — {repo.reason}",
                        "fix": (
                            "declare the layer in `security-gates:`, or opt the repo out explicitly"
                        ),
                    }
                )
            elif repo.verdict == SKIPPED:
                result["details"].setdefault("skipped_repos", []).append(repo.repo)
        if issues:
            result["issues"] = issues

    # The suppression policy: a security suppression needs a justification, and a
    # bare marker fails the gate (spec scenario 3).
    unjustified, coded_only, justified = scan_suppressions(python_sources(project_root))
    result["details"]["suppressions"] = f"{justified} justified, {coded_only} code-only"
    if coded_only:
        result["details"]["suppressions_code_only"] = coded_only
    if unjustified:
        result["status"] = "fail"
        result.setdefault("issues", []).extend(
            {
                "severity": "high",
                "message": f"unjustified suppression at {s.path}:{s.line} — {s.text}",
                "fix": "add the reason after the marker; a bare marker fails the gate",
            }
            for s in unjustified[:10]
        )
    return result


def check_knowledge_health(project_root: Path) -> dict[str, Any]:
    """Knowledge vault health — decay, out-of-band edits, ownership (kv2 2.2).

    Reports only. Doctor never modifies files (the stated invariant of this
    module), so the sweep that actually moves entries to dormant lives behind
    `otaman knowledge sweep --apply` and this check points at it — the same
    shape as `openspec` pointing at `otaman validate docs --fix`.

    An ownership map that does not exist yields WARN/not-checked, never `ok`.
    A health surface reporting `[OK]` for a check it never ran is the defect
    this repo has now shipped twice.
    """
    result: dict[str, Any] = {"check": "knowledge_health", "status": "ok", "details": {}}
    try:
        from otaman_core import knowledge as core

        from otaman_cli import knowledge_health as health
    except Exception as exc:  # noqa: BLE001 - old bundle → not-checked, not "clean"
        result["status"] = "warn"
        result["details"]["skipped"] = f"knowledge support unavailable: {exc}"
        return result

    directory = project_root / ".agents" / "knowledge"
    if not directory.is_dir():
        result["details"]["vault"] = "no .agents/knowledge yet — nothing to check"
        return result

    today = datetime.date.today().isoformat()
    entries = core.load_entries(directory)
    decayed = health.decay_candidates(entries, today)
    drifted = health.out_of_band_edits(directory, core)
    owned = health.ownership_violations(entries, _knowledge_partitions(project_root))

    result["details"]["entries"] = len(entries)
    issues: list[dict[str, Any]] = []

    if decayed:
        result["status"] = "warn"
        result["details"]["unreinforced"] = len(decayed)
        for f in decayed[:5]:
            issues.append(
                {"severity": "low", "message": f"knowledge {f.stem}: {f.detail}", "fix": f.remedy}
            )
    if drifted:
        result["status"] = "warn"
        result["details"]["edited_out_of_band"] = len(drifted)
        for f in drifted[:5]:
            issues.append(
                {"severity": "low", "message": f"knowledge {f.stem}: {f.detail}", "fix": f.remedy}
            )
    for f in owned:
        if f.kind == health.NOT_CHECKED:
            result["status"] = "warn"
            result["details"]["ownership"] = "NOT CHECKED — " + f.detail
        else:
            result["status"] = "warn"
            issues.append(
                {
                    "severity": "medium",
                    "message": f"knowledge {f.stem}: {f.detail}",
                    "fix": f.remedy,
                }
            )

    if decayed or drifted:
        result["details"]["sweep"] = "otaman knowledge sweep  (doctor never modifies files)"
    if issues:
        result["issues"] = issues
    return result


def _knowledge_partitions(project_root: Path) -> dict[str, str] | None:
    """`{function: owner}` from platform.yaml, or None when unset/unreadable."""
    try:
        import yaml

        cfg = yaml.safe_load((project_root / "platform.yaml").read_text(encoding="utf-8")) or {}
        node = ((cfg.get("program") or {}).get("processes") or {}).get("knowledge") or {}
        raw = node.get("partitions") or {}
        return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else None
    except Exception:  # noqa: BLE001 - unreadable config → not-checked, never "clean"
        return None


def check_plugin_doctor(project_root: Path) -> dict[str, Any]:
    """Run plugin-side doctor checks (M4_PLUGIN_DIR_DRIFT, M4_WSL_PATH_UNDER_SSH,
    M13B_MISSING_CONTINUE_FLAG) via otaman_plugin.doctor_checks.run_all_checks().

    Gracefully degrades when otaman_plugin is not importable — returns ok with
    a note so the rest of doctor still runs.
    """
    result: dict[str, Any] = {"check": "plugin_doctor", "status": "ok", "details": {}}
    try:
        from otaman_plugin.doctor_checks import run_all_checks
    except ImportError:
        result["details"]["skipped"] = "otaman_plugin not importable"
        return result

    warnings = run_all_checks(project_root)
    if not warnings:
        return result

    issues = []
    for w in warnings:
        repo_tag = f"{w.repo}: " if w.repo else ""
        issue: dict[str, Any] = {
            "issue": f"{repo_tag}{w.message} ({w.code})",
            "severity": {"info": "low", "warn": "medium", "error": "high"}.get(
                w.severity, "medium"
            ),
        }
        if w.hint:
            issue["fix"] = w.hint
        # EVIDENCE PASS-THROUGH. plugin's `runtime_freshness.Finding` carries an
        # `evidence` dict — "so the console and a gate record can show the same
        # numbers without recomputing them, and so a disputed verdict can be
        # checked rather than re-derived" (its own docstring). For a halted or
        # not-checked session that is the stale input, its mtime and the session
        # start: three fields that say THE UPGRADE DID IT without the reader
        # grepping for it, which cost plugin-agent an hour to derive by hand
        # (20261227T021629).
        #
        # Read with getattr because `DoctorWarning` does not carry the field YET —
        # measured 2026-12-27: zero `evidence` mentions in plugin's
        # doctor_checks.py on both its worktree and origin/main, so
        # `check_runtime_freshness` currently drops `f.evidence` at the mapping.
        # Rendering the consumer side first means their carrier lands without a
        # second cli PR, and `getattr` keeps today's field-less warning working —
        # which the control in the test file pins.
        evidence = getattr(w, "evidence", None)
        if isinstance(evidence, dict) and evidence:
            issue["evidence"] = dict(evidence)
        issues.append(issue)

    has_error = any(w.severity == "error" for w in warnings)
    result["status"] = "fail" if has_error else "warn"
    result["issues"] = issues
    return result


def check_launch_commands_resume(repos: list[dict[str, Any]]) -> dict[str, Any]:
    """Warn when a repo's launch_commands invoke claude without -c/--resume.

    Stale platform.yaml entries that bypass the launcher rewrite can omit -c,
    causing SSH reconnects to start a fresh Claude session instead of resuming
    the in-progress one. (M-13b in finish-maestro-to-otaman-migration: legacy string sweep)
    """
    import re as _re

    result: dict[str, Any] = {"check": "launch_commands_resume", "status": "ok", "details": {}}
    issues = []
    _claude_pat = _re.compile(r"\bclaude\b")
    _resume_pat = _re.compile(r"(?:^|\s)(?:-c\b|--continue\b|--resume\b)")

    for repo in repos:
        name = repo.get("name", "?")
        cmds = repo.get("launch_commands")
        if not cmds:
            continue
        if isinstance(cmds, str):
            cmds = [cmds]
        for cmd in cmds:
            if _claude_pat.search(cmd) and not _resume_pat.search(cmd):
                issues.append(
                    {
                        "issue": (
                            f"repo `{name}`: launch_commands lacks -c — "
                            "SSH reconnect will start a fresh session"
                        ),
                        "fix": (
                            f"Add -c to the claude invocation in platform.yaml for repo '{name}', "
                            "e.g.: claude -c --plugin-dir ... "
                            "(see M-3 in finish-maestro-to-otaman-migration: legacy)"
                        ),
                        "severity": "low",
                    }
                )
                break

    if issues:
        result["status"] = "warn"
        result["issues"] = issues
    return result


def _load_known_agents_safe(project_root: Path) -> set[str]:
    """agents.yaml agent names, or empty set on any failure (never raises into
    the doctor run)."""
    try:
        from otaman_core.validate_message import load_known_agents

        return load_known_agents(project_root)
    except Exception:  # noqa: BLE001 - absent core/agents.yaml → nothing to check
        return set()


def check_launch_command_agent_names(
    repos: list[dict[str, Any]], known_agents: set[str]
) -> dict[str, Any]:
    """Flag a launch command whose ``OTAMAN_AGENT=<value>`` is NOT an agent name
    in agents.yaml (identity-divergence D3).

    The generator writes ``OTAMAN_AGENT=<owner>`` from the repo's owner (an agent
    name). Hand-editing can drift it to a repo name or a stale identity — exactly
    what spawned a phantom agent in the pmeets tenant. The convention is: the
    value is always an agent name sourced from agents.yaml. No agents.yaml (or an
    empty one) → nothing to validate against, so the check is a no-op."""
    import re as _re

    result: dict[str, Any] = {"check": "launch_command_agent_names", "status": "ok", "details": {}}
    if not known_agents:
        return result
    pat = _re.compile(r"OTAMAN_AGENT=(\S+)")
    issues = []
    for repo in repos:
        name = repo.get("name", "?")
        cmds = repo.get("launch_commands")
        if not cmds and isinstance(repo.get("launch"), dict):
            cmds = repo["launch"].get("commands")
        if not cmds:
            continue
        if isinstance(cmds, str):
            cmds = [cmds]
        for cmd in cmds:
            for m in pat.finditer(str(cmd)):
                value = m.group(1).strip("\"'")
                if value and value not in known_agents:
                    issues.append(
                        {
                            "issue": (
                                f"repo `{name}`: launch command sets "
                                f"OTAMAN_AGENT={value!r}, which is not an agent in "
                                "agents.yaml (likely a repo name or stale identity — "
                                "a phantom-agent source)"
                            ),
                            "fix": (
                                "Run `otaman init --update` to regenerate launch "
                                "commands with the repo owner's agent name, or set "
                                f"OTAMAN_AGENT to a name listed in agents.yaml for '{name}'."
                            ),
                            "severity": "medium",
                        }
                    )
    if issues:
        result["status"] = "warn"
        result["issues"] = issues
    return result


def check_repo_owner_registration(
    repos: list[dict[str, Any]], known_agents: set[str]
) -> dict[str, Any]:
    """ERROR on a ``repos[].owner`` that is not registered in agents.yaml
    (identity-divergence 1.1).

    The pmeets incident chain started here: nothing validated a repo's ``owner:``
    against the agent registry, so a divergent laptop platform.yaml introduced a
    name that then materialized as a phantom agent in status surfaces for 17
    hours. Canon: an unknown owner is an ERROR naming the repo and the owner —
    never an implicit new agent.

    No agents.yaml (or an empty one) means there is no registry to check against,
    so the check is a no-op — same convention as
    :func:`check_launch_command_agent_names`.
    """
    result: dict[str, Any] = {"check": "repo_owner_registration", "status": "ok", "details": {}}
    if not known_agents:
        return result
    issues = []
    unknown: list[str] = []
    for repo in repos:
        if not isinstance(repo, dict):
            continue
        name = repo.get("name", "?")
        owner = str(repo.get("owner") or "").strip()
        if not owner or owner in known_agents:
            continue
        unknown.append(f"{name} -> {owner}")
        issues.append(
            {
                "issue": (
                    f"repo `{name}`: owner {owner!r} is not registered in "
                    ".agents/agents.yaml (an unregistered owner must never become "
                    "an implicit agent — this is the phantom-agent source)"
                ),
                "fix": (
                    f"Add {owner!r} to .agents/agents.yaml, or correct repo "
                    f"'{name}' to an owner listed there "
                    f"({', '.join(sorted(known_agents))})."
                ),
                "severity": "high",
            }
        )
    if issues:
        result["status"] = "fail"
        result["issues"] = issues
        result["details"]["unknown_owners"] = unknown
    return result


def check_tmux_global_agent_env() -> dict[str, Any]:
    """WARN when ``OTAMAN_AGENT`` exists in the tmux SERVER-GLOBAL environment
    (identity-divergence 1.4).

    Identity must be process-scoped: per pane / per process. A server-global
    value is shared mutable state with last-writer-wins semantics — every pane
    spawned afterwards inherits whichever agent wrote it last, which is how one
    agent's identity leaked into another's session. Tolerant of a missing tmux or
    no running server (then there is nothing to warn about).
    """
    result: dict[str, Any] = {"check": "tmux_global_agent_env", "status": "ok", "details": {}}
    if not _which("tmux"):
        return result
    rc, out, _ = _run(["tmux", "show-environment", "-g", "OTAMAN_AGENT"])
    if rc != 0:
        # no server running, or the variable is unset/removed ("-OTAMAN_AGENT")
        return result
    line = (out or "").strip()
    if not line.startswith("OTAMAN_AGENT="):
        return result
    value = line.split("=", 1)[1].strip()
    if not value:
        return result
    result["status"] = "warn"
    result["details"]["value"] = value
    result["issues"] = [
        {
            "issue": (
                f"tmux server-global OTAMAN_AGENT={value!r} is set — identity must be "
                "process-scoped (per pane/process), never server-global: it is shared "
                "mutable state and the last writer wins for every pane spawned after"
            ),
            "fix": "tmux set-environment -g -u OTAMAN_AGENT",
            "severity": "medium",
        }
    ]
    return result


def _status_dir(project_root: Path) -> Path:
    return project_root / ".agents" / "status"


#: Status writers that are legitimately absent from agents.yaml. ``human`` is a
#: first-class identity across the platform — a bus recipient (`otaman send
#: human`), the `afk` state writer, the identity fallback in propose/blocked, and
#: a routing-rule target generated by `otaman init` — but it is deliberately NOT
#: an agent registry entry. Reaping its status file would delete live AFK state,
#: so it is never an orphan.
RESERVED_STATUS_IDENTITIES = frozenset({"human"})


def find_orphan_status_files(project_root: Path, known_agents: set[str]) -> list[Path]:
    """``.agents/status/*.yaml`` files whose agent has no agents.yaml entry.

    The phantom agent persisted because nothing could SEE the orphan: it had a
    status file but no registry entry. Files are matched by stem (the backend
    writes one singleton ``<agent>.yaml`` per agent); in-flight atomic-write temp
    files (``.<agent>.*.yaml.tmp``) and :data:`RESERVED_STATUS_IDENTITIES` are
    skipped. An empty registry means nothing is knowable as an orphan, so the
    result is empty.
    """
    if not known_agents:
        return []
    status_dir = _status_dir(project_root)
    if not status_dir.is_dir():
        return []
    orphans = []
    for path in sorted(status_dir.glob("*.yaml")):
        if path.name.startswith(".") or path.name.endswith(".tmp"):
            continue
        if path.stem in RESERVED_STATUS_IDENTITIES:
            continue
        if path.stem not in known_agents:
            orphans.append(path)
    return orphans


def check_orphan_status_files(project_root: Path, known_agents: set[str]) -> dict[str, Any]:
    """Report status files with no agents.yaml entry (identity-divergence 1.4).

    Reported, not auto-removed — ``otaman cleanup`` reaps them, naming each.
    """
    result: dict[str, Any] = {"check": "orphan_status_files", "status": "ok", "details": {}}
    orphans = find_orphan_status_files(project_root, known_agents)
    if not orphans:
        return result
    result["status"] = "warn"
    result["details"]["orphans"] = [p.name for p in orphans]
    result["issues"] = [
        {
            "issue": (
                f"status file `{p.name}` has no agents.yaml entry — a phantom agent "
                f"({p.stem!r}) is visible in status surfaces with nothing backing it"
            ),
            "fix": "otaman cleanup  (removes orphaned status files, naming each)",
            "severity": "medium",
        }
        for p in orphans
    ]
    return result


def check_question_set_drift(config: dict[str, Any], project_root: Path) -> dict[str, Any]:
    """program-creation-one-door 1b.2 — the question set's two homes agree.

    The wizard's questions live in two places: the authoritative
    `otaman-meta/onboarding/program-init-questions.yaml` (33 questions) and
    `runner._builtin_questions`, a minimal fallback that exists so the wizard and
    its tests work when the otaman folder is absent.

    THE CHECK LIVES HERE, not in pytest, and that is the whole point of the task.
    CI checks out otaman-core, -bridge, -plugin and -adapters and NOT otaman-meta,
    so a pytest comparison would SKIP on every CI run and pass locally — the silent
    -skip shape this suite has been bitten by. Doctor runs where the authoritative
    file actually is.

    WHAT IS COMPARED, and what deliberately is not: for a question id present in
    both, `output_mapping` must agree — that is the machine-meaningful field,
    saying where the answer lands. LABELS MAY LEGITIMATELY DIFFER and do: design D8
    rules otaman-meta's specs-repo label correct and the built-in's wrong, so label
    equality is not the invariant and asserting it would fail on correct data.

    The fallback is checked AGAINST the authoritative file, never against a local
    copy of it — a second copy here would be a third home and the same defect.

    Verdicts:
      WARN — an id in both whose `output_mapping` disagrees. The fallback would
             route an answer somewhere the real set does not.
      WARN — the authoritative file is absent, so this was NOT CHECKED. Distinct
             from a clean verdict (no-silent-success clause 2).
      OK   — compared, with the overlap size in `details`.
    """
    from otaman_cli.onboard.program_init.runner import (
        AUTHORITATIVE_QUESTION_SET,
        _builtin_questions,
    )

    authoritative = project_root.parent / AUTHORITATIVE_QUESTION_SET
    if not authoritative.is_file():
        alt = project_root / AUTHORITATIVE_QUESTION_SET.split("/", 1)[1]
        authoritative = alt if alt.is_file() else authoritative

    if not authoritative.is_file():
        return {
            "check": "question_set_drift",
            "status": "warn",
            "details": {"checked": False, "authoritative": str(authoritative)},
            "issues": [
                {
                    "severity": "low",
                    "message": (
                        "question set: NOT CHECKED — the authoritative "
                        f"{AUTHORITATIVE_QUESTION_SET} was not found, so the built-in "
                        "fallback has not been compared to anything. It may have drifted."
                    ),
                    "fix": f"Run doctor where {AUTHORITATIVE_QUESTION_SET} resolves",
                }
            ],
        }

    try:
        import yaml as _yaml

        raw = _yaml.safe_load(authoritative.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - unreadable is NOT CHECKED, not healthy
        return {
            "check": "question_set_drift",
            "status": "warn",
            "details": {"checked": False, "reason": f"{type(exc).__name__}: {exc}"},
            "issues": [
                {
                    "severity": "low",
                    "message": (
                        f"question set: NOT CHECKED — {authoritative} could not be read "
                        f"({type(exc).__name__})."
                    ),
                    "fix": "Fix the YAML, then re-run doctor",
                }
            ],
        }

    questions = raw.get("questions") if isinstance(raw, dict) else raw
    by_id: dict[str, dict] = {}
    if isinstance(questions, list):
        for q in questions:
            if isinstance(q, dict) and q.get("id"):
                by_id[str(q["id"])] = q

    issues: list[dict[str, Any]] = []
    compared = 0
    for q in _builtin_questions():
        qid = str(q.get("id", ""))
        if not qid or qid not in by_id:
            continue
        compared += 1
        theirs = by_id[qid].get("output_mapping")
        mine = q.get("output_mapping")
        if theirs != mine:
            issues.append(
                {
                    "severity": "medium",
                    "message": (
                        f"question {qid!r}: the built-in fallback maps its answer to "
                        f"{mine!r} but {AUTHORITATIVE_QUESTION_SET} maps it to "
                        f"{theirs!r} — the fallback would put the answer somewhere "
                        "the real question set does not."
                    ),
                    "fix": (
                        "Update `_builtin_questions` in onboard/program_init/runner.py "
                        "to match the authoritative file"
                    ),
                }
            )

    return {
        "check": "question_set_drift",
        "status": "warn" if issues else "ok",
        "details": {
            "checked": True,
            "authoritative": str(authoritative),
            "ids_compared": compared,
            "authoritative_questions": len(by_id),
        },
        "issues": issues,
    }


def check_observers_shape(config: dict[str, Any], project_root: Path) -> dict[str, Any]:
    """observers-schema-ratification 3.1 — the `observers:` block, at config-read time.

    Design D5: a bad shape must be an OPERATOR-VISIBLE state, not an
    event-triggered surprise. Before this, the only thing that read an
    `observers:` entry was plugin's post-commit hook, so a malformed block was
    discovered by a commit that failed to notify — at the moment the
    notification was needed and by whoever was not watching.

    Seam 4.1: every verdict here comes from core. The shape is parsed by
    :func:`otaman_core.observers.parse_observers` and the unemittable set by
    :func:`otaman_core.observers.unemittable`; this module declares no kind
    list of its own, which `test_observers_doctor_check.py` asserts by
    stripping comments and grepping the source. A local tuple reproducing the
    same strings would pass every behavioural test there and still be the
    defect, so the guard is by identity with the constant.

    Verdicts:
      FAIL — the block is a shape the canonical parser refuses (quoting core's
             own message, so cli and the hook cannot describe one config
             differently)
      WARN — a declared kind is in `PENDING_REMOVAL`: it validates, no consumer
             can emit it, and a subscription that can never fire is
             indistinguishable from a working one (D4)
      WARN — core is unimportable, so the block was NOT checked. Distinct from
             a clean verdict on purpose (no-silent-success clause 2): "checked
             and fine" and "could not check" are different states.
      OK   — parsed, with the roles and their resolved kinds in `details`.
             An ABSENT block reports `declared: false` rather than claiming a
             validation it did not perform.
    """
    issues: list[dict[str, Any]] = []
    platform_yaml = project_root / "platform.yaml"

    try:
        from otaman_core.observers import (
            EMITTABLE_KINDS,
            PENDING_REMOVAL,
            ObserversError,
            parse_observers,
            unemittable,
        )
    except ImportError as exc:
        return {
            "check": "observers_shape",
            "status": "warn",
            "details": {"checked": False, "reason": f"otaman_core.observers unimportable: {exc}"},
            "issues": [
                {
                    "severity": "medium",
                    "message": (
                        "observers: NOT CHECKED — otaman_core.observers could not be "
                        f"imported ({exc}). The block may be malformed and nothing here "
                        "has looked at it."
                    ),
                    "fix": "Install/upgrade otaman-core so the canonical shape is available",
                }
            ],
        }

    if config.get("observers") is None:
        # Not a pass with no content: say it was not declared, so the row cannot
        # be read as "the observers block is valid".
        return {
            "check": "observers_shape",
            "status": "ok",
            "details": {"checked": True, "declared": False, "observers": 0},
            "issues": [],
        }

    try:
        observers = parse_observers(config)
    except ObserversError as exc:
        return {
            "check": "observers_shape",
            "status": "fail",
            "details": {"checked": True, "declared": True, "error": str(exc)},
            "issues": [
                {
                    "severity": "high",
                    # Core's message verbatim: the hook refuses this same row
                    # quoting the same text, which is what makes the two
                    # surfaces agree rather than merely both complain.
                    "message": f"observers: invalid shape — {exc}",
                    "fix": (
                        f"Fix the `observers:` block in {platform_yaml}. An item is a role "
                        "name, or a map with `role` and an optional `triggers` list; omit "
                        "`triggers` to subscribe to every kind (an empty list is an error). "
                        "Declarable kinds: `python3 -m otaman_core.observers "
                        "--triggers-declarable`"
                    ),
                }
            ],
        }

    stale = unemittable(observers)
    for kind in stale:
        issues.append(
            {
                "severity": "medium",
                "message": (
                    f"observers: trigger {kind!r} validates but no consumer can emit it — "
                    "the subscription can never fire, which looks identical to one that works"
                ),
                "fix": (
                    f"Remove {kind!r} from the `triggers` list in {platform_yaml}, or omit "
                    "`triggers` to subscribe to every emittable kind"
                ),
            }
        )

    return {
        "check": "observers_shape",
        "status": "warn" if issues else "ok",
        "details": {
            "checked": True,
            "declared": True,
            "observers": len(observers),
            "roles": [o.role for o in observers],
            # Derived from the parsed Observer, so this reports what each role
            # ACTUALLY subscribes to after the absent-means-all expansion —
            # not what the file happens to spell.
            "triggers": {o.role: list(o.triggers) for o in observers},
            "emittable_kinds": list(EMITTABLE_KINDS),
            "pending_removal": list(PENDING_REMOVAL),
            "unemittable_declared": list(stale),
        },
        "issues": issues,
    }


def check_pending_tracker_evaluability(
    config: dict[str, Any], project_root: Path
) -> dict[str, Any]:
    """Whether the lifecycle could reach a verdict on each queued tracker.

    Conformance to no-silent-success, ruled by spec-agent 20261210T125649. A
    tracker the derivation could not evaluate is a did-not-check state, and a
    queue that renders it identically to an evaluated row is what that
    requirement forbids.

    TWO buckets, from core's :func:`resolve_tracker_by_stem`:

    ``retirable``
        linked to a change that is terminal or satisfied. Still on the queue
        only because no resolution has been written yet; a sweep retires it.
    ``unevaluated``
        no declared link exists, so the derivation reached NO verdict.

    **Why two and not the three the ruling named.** spec-agent's ruling
    (20261210T125649) asked for retired / still-pending / unevaluated. A
    genuinely-pending bucket is NOT COMPUTABLE through this entry point, and
    rendering it would print a zero that can never be anything else:

    - archive folder exists -> TERMINAL
    - change folder exists  -> SATISFIED (D3: an in-flight change's tracker
      retires too)
    - no citation           -> LIVE but flagged unverifiable
    - "named change absent", the one reachable LIVE-and-verifiable branch,
      cannot arise here because the folder is HOW the slug was found

    plugin-agent measured this independently from the guard side and warned
    before it shipped (20261210T131012); core-agent had already retracted their
    own ``open == 0`` as a tautology of the predicate rather than a finding
    about the bus (20261210T124128), and core's docstring now records it. A
    third column reading ``retirable / 0 / N`` forever, with the zero looking
    earned, is the same defect spec-agent told me to fix in the status footer:
    a missing row reads as absence, a confident zero reads as a verified fact.
    So the bucket is NOT reported, and the reason is stated instead.

    A pending verdict becomes computable only from a declared tracker-to-change
    link (core's by-CHANGE entry point has the reachable branch). That link is
    what the `.openspec.yaml` backlink field adds, so this surface gains a real
    third bucket when the data does — not before.

    It does not hardcode a count. `.openspec.yaml` gains a declared backlink
    field (ruled 20261210T125319), so ``unevaluated`` should shrink; a surface
    reporting whatever remains stays correct as it does.

    Cost, measured on the live program: 0.38s to find the trackers via the
    cheap frontmatter tier, 2.15s for the per-stem resolution — 2.5s against
    doctor's existing 36s. The resolution repeats a changes-dir walk per stem,
    which a single indexed pass in core would collapse; that is core's offered
    aggregate (20261210T121739) and is the right home once a second consumer
    exists. Not forked here.
    """
    issues: list[dict[str, Any]] = []

    try:
        from otaman_core.tracker_resolution import (
            RETIRING_VERDICTS,
            UNEVALUATED,
            UNEVALUATED_CAUSES,
            resolve_tracker_by_stem,
        )
    except ImportError as exc:
        return {
            "check": "pending_tracker_evaluability",
            "status": "warn",
            "details": {"checked": False, "reason": f"otaman_core unimportable: {exc}"},
            "issues": [
                {
                    "severity": "medium",
                    "message": (
                        "tracker evaluability: NOT CHECKED — otaman_core.tracker_resolution "
                        f"could not be imported ({exc})"
                    ),
                    "fix": "Install/upgrade otaman-core",
                }
            ],
        }

    specs = config.get("specs") if isinstance(config.get("specs"), dict) else {}
    changes_dir = None
    if specs.get("path"):
        cand = (project_root / specs["path"] / "openspec" / "changes").resolve()
        changes_dir = cand if cand.is_dir() else None
    if changes_dir is None:
        # Not a pass: without the changes dir there is nothing to resolve
        # against, and saying so is the point of the check.
        return {
            "check": "pending_tracker_evaluability",
            "status": "warn",
            "details": {"checked": False, "reason": "specs changes dir not found"},
            "issues": [
                {
                    "severity": "low",
                    "message": (
                        "tracker evaluability: NOT CHECKED — no openspec/changes directory "
                        "resolved from specs.path"
                    ),
                    "fix": "Set `specs.path` in platform.yaml to the specs repo",
                }
            ],
        }

    from otaman_cli.bus_message_types import messages_of_type
    from otaman_cli.bus_paths import _resolve_bus_paths
    from otaman_cli.retired_requests import retired_stems

    active, acks = _resolve_bus_paths(project_root)
    if not active.is_dir():
        return {
            "check": "pending_tracker_evaluability",
            "status": "warn",
            "details": {"checked": False, "reason": "bus active dir not found"},
            "issues": [
                {
                    "severity": "low",
                    "message": "tracker evaluability: NOT CHECKED — no bus active directory",
                    "fix": "Run `otaman init` / check the .otaman marker",
                }
            ],
        }

    retired = retired_stems(acks)
    trackers = [
        p.stem
        for p in messages_of_type(active, "spec-change-request", "spec-approval-pending")
        if p.stem not in retired
    ]

    retirable: list[str] = []
    # Grouped BY CAUSE, because core exposes the cause as a token precisely so a
    # consumer does not have to regex the evidence sentence, and because the two
    # causes send an operator to OPPOSITE fixes: declare a backlink, or repair
    # the YAML that already names the tracker. Reporting one prose cause for both
    # — which this check did when it shipped — tells half of them the wrong thing.
    by_cause: dict[str, list[str]] = {c: [] for c in UNEVALUATED_CAUSES}
    unknown_cause: list[str] = []
    # Deliberately no still-pending list: a LIVE verdict is structurally
    # unreachable from the by-stem path (see the docstring), so a bucket for it
    # could only ever render zero.
    for stem in trackers:
        try:
            resolution = resolve_tracker_by_stem(stem, changes_dir)
        except Exception:  # noqa: BLE001 - one bad tracker must not blind the rest
            unknown_cause.append(stem)
            continue
        if resolution.verdict in RETIRING_VERDICTS:
            retirable.append(stem)
        elif resolution.verdict == UNEVALUATED:
            # Bucketed on the NAMED verdict, not on the `unverifiable` flag this
            # check first used. That flag defaults False and is set per
            # construction site, so nothing couples it to the verdict; keying on
            # it meant an UNEVALUATED resolution built without it would land in
            # the raise branch and crash doctor.
            cause = resolution.cause
            (by_cause[cause] if cause in by_cause else unknown_cause).append(stem)
        else:
            # A verdict that neither retires nor is UNEVALUATED means the path
            # gained a reachable still-pending verdict. Loud, because a silent
            # miscategorisation of a queue row is the defect this check exists to
            # surface.
            raise AssertionError(
                f"{stem}: verdict {resolution.verdict!r} neither retires nor is "
                f"{UNEVALUATED!r} — the by-stem path gained a reachable pending "
                "verdict and this check needs its third bucket back"
            )

    unevaluated = [stem for stems in by_cause.values() for stem in stems] + unknown_cause

    # One issue PER CAUSE, each naming its own remedy. Iterating core's tuple
    # rather than a local list, so a cause core adds appears here instead of
    # being silently folded into "other".
    _REMEDY = {
        "no-declared-link": (
            "Declare the tracker stem in the change's `.openspec.yaml` backlink field, "
            "or retire the tracker by hand if it refers to no change at all"
        ),
        "unreadable-metadata": (
            "Repair the `.openspec.yaml` of the change that names this tracker — it "
            "declares the link but does not parse, so the stage cannot be read"
        ),
    }
    _WHY = {
        "no-declared-link": ("no change declares the tracker, so the lifecycle reached no verdict"),
        "unreadable-metadata": (
            "a change DOES name the tracker but its `.openspec.yaml` does not parse, "
            "so the stage could not be read"
        ),
    }
    for cause in UNEVALUATED_CAUSES:
        stems = by_cause.get(cause) or []
        if not stems:
            continue
        issues.append(
            {
                "severity": "medium",
                "message": (
                    f"{len(stems)} of {len(trackers)} queued tracker(s) are UNEVALUATED "
                    f"({cause}) — {_WHY.get(cause, 'the lifecycle reached no verdict')}. "
                    "They were not checked and found open."
                ),
                "fix": _REMEDY.get(
                    cause, "Declare the tracker's change, or repair the metadata that names it"
                ),
            }
        )
    if unknown_cause:
        issues.append(
            {
                "severity": "medium",
                "message": (
                    f"{len(unknown_cause)} queued tracker(s) are UNEVALUATED with a cause "
                    "this version does not recognise, or could not be resolved at all — "
                    "reported rather than folded into a known cause"
                ),
                "fix": "Upgrade otaman-cli so it renders the cause otaman-core now reports",
            }
        )
    if retirable:
        issues.append(
            {
                "severity": "low",
                "message": (
                    f"{len(retirable)} queued tracker(s) are retirable — their change is "
                    "terminal or satisfied and only the resolution record is missing"
                ),
                "fix": "Run the dispatch sweep so the resolutions are written",
            }
        )

    return {
        "check": "pending_tracker_evaluability",
        "status": "warn" if issues else "ok",
        "details": {
            "checked": True,
            "queued_trackers": len(trackers),
            "retirable": len(retirable),
            "unevaluated": len(unevaluated),
            # Per-cause counts, iterating core's tuple so the keys follow core.
            "unevaluated_by_cause": {c: len(by_cause.get(c) or []) for c in UNEVALUATED_CAUSES},
            "unevaluated_unknown_cause": len(unknown_cause),
            # Named, not a zero: a genuinely-pending count is not derivable from
            # a reverse search, so the surface says so rather than printing 0.
            "pending_not_computable": (
                "a verifiable pending verdict needs a declared tracker-to-change "
                "link; this path discovers the change by searching for one, so it "
                "cannot distinguish pending from unlinked"
            ),
            # Named, not just counted: a count tells the operator something is
            # wrong without telling them which row to fix.
            "unevaluated_stems": unevaluated,
            "retirable_stems": retirable,
        },
        "issues": issues,
    }


def check_edition_consistency() -> dict[str, Any]:
    """ce-ee-release-channels 3.2 — probe-vs-file edition diagnostic.

    Per design Q3a this is a DIAGNOSTIC, never enforcement: edition.yaml
    identifies the install (ce|ee), the import probe decides capability.
    A mismatch is a one-line warn so a human notices; nothing is gated.
    """
    from otaman_cli.edition import (
        edition_mismatch_diagnostic,
        get_edition,
        runner_package_present,
    )

    result: dict[str, Any] = {
        "check": "edition",
        "status": "ok",
        "details": {
            "edition": get_edition(),
            "runner_package": "present" if runner_package_present() else "absent",
        },
    }
    diagnostic = edition_mismatch_diagnostic()
    if diagnostic:
        result["status"] = "warn"
        result["issues"] = [
            {
                "issue": diagnostic,
                "fix": "No action required — edition.yaml is identity, not enforcement.",
                "severity": "low",
            }
        ]
    return result


#: Roster-entry provenance, per `human-roster` spec.md:10-12 — "asserted by
#: argument, resolved from the host roster, or derived". A DERIVED identity is a
#: fallback value nobody asserted, and spec.md:38-43 rules that it "SHALL NOT
#: carry the `approver` role" and "SHALL NOT satisfy any check that requires a
#: human".
#:
#: Defined here rather than imported: 5.2 names this vocabulary as ONE definition
#: with three consumers (deploy writes, this reads, core's resolver refuses), and
#: core exports no such symbol yet — probed under the installed interpreter, not
#: inferred. Importing one that is only on a sibling's main is what made `otaman`
#: fail to start in #410 (see CLAUDE.md, "CI cannot see version skew"). When core
#: publishes it, this constant becomes a gated import like `frontmatter_gate`.
_PROVENANCE_DERIVED = "derived"
_PROVENANCE_VALUES = ("asserted", "resolved", _PROVENANCE_DERIVED)


def _entry_roles(entry: dict[str, Any]) -> list[str]:
    """Roles on a roster entry, accepting both spellings seen in the wild."""
    roles = entry.get("roles")
    if isinstance(roles, list):
        return [str(r).strip() for r in roles if str(r).strip()]
    single = entry.get("role")
    return [str(single).strip()] if str(single or "").strip() else []


def check_roster_provenance(home: Path | None = None) -> dict[str, Any]:
    """provisioning-identity-not-guessed task 4.3.

    Two obligations, and the second is the one that makes this worth having:

    1. ERROR for a derived entry that holds ``approver`` — spec.md:38-43 says a
       derived identity must not carry it, because a derived value is one nobody
       asserted. spec-agent measured the live consequence on tenant e2e01
       (20261227T224833): provisioning enrolled THAT AGENT'S OWN SSH KEY as the
       tenant's human, deriving the roster identity from the key's comment
       string, fingerprint-verified. An agent became the approver of its own
       work, silently.

    2. **Report the derived count whether or not any holds it.** A check that
       prints nothing when it finds nothing cannot be told from one that did not
       run — the `no-silent-success` rule, and the shape this repo has now hit in
       `cut-readiness` (passed over an empty checkout set) and `doctor --json`
       (audited a nonexistent root and rendered 14 OK rows).

    THE PROVENANCE FIELD IS NOT WRITTEN YET. deploy's task 4.1 adds it; measured
    on this host just now, every entry carries only ``roster_id``,
    ``fingerprint``, ``key_type``, ``comment``, ``added_at``. So the common case
    today is *the field is absent*, and that is reported as NOT CHECKED rather
    than as clean. Reporting "0 derived, no problems" from a roster that records
    no provenance at all would be exactly the false pass this task exists to
    prevent — and it would go green permanently, because nothing would ever
    change it.
    """
    result: dict[str, Any] = {
        "check": "roster_provenance",
        "status": "ok",
        "details": {},
    }
    issues: list[dict[str, Any]] = []

    from otaman_cli.console.identity import tenant_roster_entries, tenant_roster_path

    path = tenant_roster_path(home)
    if not path.is_file():
        result["details"]["scanned"] = False
        result["details"]["reason"] = f"no host roster at {path}; nothing to scan"
        return result

    entries = tenant_roster_entries(path)
    result["details"]["scanned"] = True
    result["details"]["roster"] = str(path)
    result["details"]["entries"] = len(entries)

    recorded = [e for e in entries if str(e.get("provenance") or "").strip()]
    result["details"]["provenance_recorded"] = len(recorded)

    if entries and not recorded:
        # The honest answer, not a pass. See the docstring.
        result["details"]["derived"] = None
        result["status"] = "warn"
        issues.append(
            {
                "severity": "medium",
                "issue": (
                    f"{len(entries)} roster entry(ies) record NO provenance, so whether any "
                    "identity was derived cannot be determined — this is NOT CHECKED, not clean"
                ),
                "fix": (
                    "provisioning writes `provenance: asserted|resolved|derived` per "
                    "provisioning-identity-not-guessed 4.1 (otaman-deploy). Until it does, "
                    "a derived identity holding `approver` is undetectable here."
                ),
            }
        )
        result["issues"] = issues
        return result

    derived = [e for e in recorded if str(e.get("provenance")).strip() == _PROVENANCE_DERIVED]
    # Obligation 2: reported unconditionally, including when it is zero.
    result["details"]["derived"] = len(derived)

    unknown = sorted(
        {
            str(e.get("provenance")).strip()
            for e in recorded
            if str(e.get("provenance")).strip() not in _PROVENANCE_VALUES
        }
    )
    if unknown:
        result["status"] = "warn"
        issues.append(
            {
                "severity": "medium",
                "issue": f"roster entry(ies) record an unknown provenance: {', '.join(unknown)}",
                "fix": f"expected one of {', '.join(_PROVENANCE_VALUES)}",
            }
        )

    # Obligation 1 — and the file has to be able to ANSWER it.
    #
    # `approver` does not live in the host roster. spec-agent corrected their own
    # design mid-flight (20261228T003903) and the correction is right: this file
    # is written by `human-enroll.sh` and read by sshd, whose only job with it is
    # to stamp `OTAMAN_HUMAN`. Role resolution goes through `load_human_roster`
    # against the PROGRAM's platform.yaml `human-roster:` block, and
    # human-roster spec.md:94 grants rights "if and only if the roster entry
    # resolved from their OTAMAN_HUMAN identity includes `approver`".
    #
    # Measured: the live host roster has ZERO `roles` lines, and platform.yaml
    # says so in its own comment — "Fingerprint bookkeeping lives separately in
    # /etc/otaman/human-roster.yaml (enroll/remove tooling only)".
    #
    # So `derived_holding_approver` over THIS file would be permanently 0 — a
    # check that cannot fire, reported as though it had been checked. That is the
    # `a-test-that-cannot-fail` shape, in a check I wrote to catch exactly it.
    # Report the inability instead: if no entry here carries any role at all, the
    # role question is UNANSWERABLE from this file, not answered negatively.
    roles_present = any(_entry_roles(e) for e in entries)
    if not roles_present:
        result["details"]["derived_holding_approver"] = None
        result["details"]["roles_recorded"] = False
        if derived:
            result["status"] = "warn" if result["status"] == "ok" else result["status"]
            issues.append(
                {
                    "severity": "medium",
                    "issue": (
                        f"{len(derived)} derived identity(ies), but this roster records no "
                        "roles at all — whether any holds `approver` cannot be answered here"
                    ),
                    "fix": (
                        "the `approver` role lives in the program's platform.yaml "
                        "`human-roster:` block (human-roster spec.md:94); this file is "
                        "fingerprint bookkeeping read by sshd. Cross-check the two, or "
                        "record the role where provenance is recorded."
                    ),
                }
            )
        if issues:
            result["issues"] = issues
        return result

    result["details"]["roles_recorded"] = True
    offenders = [e for e in derived if "approver" in _entry_roles(e)]
    result["details"]["derived_holding_approver"] = len(offenders)
    if offenders:
        result["status"] = "fail"
        for e in offenders:
            rid = str(e.get("roster_id") or "(no roster_id)")
            issues.append(
                {
                    "severity": "critical",
                    "issue": (
                        f"roster entry {rid!r} is DERIVED and holds the `approver` role — a "
                        "value nobody asserted is approving work"
                    ),
                    "fix": (
                        "re-enrol that identity explicitly, or drop `approver` from the entry. "
                        "A derived identity must not satisfy any check requiring a human "
                        "(human-roster spec.md:38-43)."
                    ),
                }
            )

    if issues:
        result["issues"] = issues
    return result


def check_human_roster(config: dict[str, Any]) -> dict[str, Any]:
    """human-roster task 5.3 — validate the human-roster block.

    Rules (per spec):
      ERROR  — pm-sync configured but human-roster is absent or empty
      WARN   — roster entry missing pm-user-id (run `otaman pm init --roster`)
      WARN   — roster entry has a role not in {cofounder, cto, cpo, developer, approver}
      WARN   — roster entry missing email (resolution can't proceed)
    """
    issues: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    pm_sync = config.get("pm-sync")
    roster = config.get("human-roster")

    pm_configured = isinstance(pm_sync, dict) and bool(pm_sync)
    roster_present = isinstance(roster, list) and len(roster) > 0

    if pm_configured and not roster_present:
        issues.append(
            {
                "severity": "high",
                "message": "pm-sync configured but human-roster is empty",
                "fix": "Add a `human-roster:` block to platform.yaml, "
                "then run `otaman pm init --roster`",
            }
        )
        details["status"] = "fail"
    elif not pm_configured:
        # Nothing to check — pm-sync absent → roster optional
        details["status"] = "skip"
        return {
            "check": "human_roster",
            "status": "ok",
            "details": {"skipped": "pm-sync not configured"},
            "issues": [],
        }

    # `approver` is a well-known role per the human-roster approver contract
    # (conformance-2026-09 D9) — it must not draw a spurious "unknown role"
    # warning. Arbitrary additional role strings are still accepted unchanged.
    valid_roles = {"cofounder", "cto", "cpo", "developer", "approver"}
    entries_with_missing_id = 0
    entries_with_unknown_role = 0
    entries_with_missing_email = 0

    if isinstance(roster, list):
        for idx, entry in enumerate(roster):
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or f"entry[{idx}]"

            if entry.get("pm-user-id") is None:
                entries_with_missing_id += 1
                issues.append(
                    {
                        "severity": "medium",
                        "message": f"{name}: pm-user-id not set",
                        "fix": "Run `otaman pm init --roster` to resolve from the PM tool",
                    }
                )

            if not entry.get("email"):
                entries_with_missing_email += 1
                issues.append(
                    {
                        "severity": "medium",
                        "message": f"{name}: email field empty "
                        "(required for pm-user-id resolution)",
                        "fix": f"Add `email: <addr>` to the {name} entry in platform.yaml",
                    }
                )

            roles = entry.get("roles") or []
            if isinstance(roles, list):
                bad = [r for r in roles if r not in valid_roles]
                if bad:
                    entries_with_unknown_role += 1
                    issues.append(
                        {
                            "severity": "medium",
                            "message": f"{name}: unknown role(s) {bad}",
                            "fix": f"Valid roles: {', '.join(sorted(valid_roles))}",
                        }
                    )
            if not roles:
                issues.append(
                    {
                        "severity": "high",
                        "message": f"{name}: roles list is empty (at least one role required)",
                        "fix": f"Add at least one of: {', '.join(sorted(valid_roles))}",
                    }
                )

    details.update(
        {
            "pm_sync_configured": pm_configured,
            "roster_entries": len(roster) if isinstance(roster, list) else 0,
            "missing_pm_user_id": entries_with_missing_id,
            "missing_email": entries_with_missing_email,
            "unknown_role": entries_with_unknown_role,
        }
    )

    # Status derivation
    if any(i.get("severity") == "high" for i in issues):
        status = "fail"
    elif issues:
        status = "warn"
    else:
        status = "ok"

    return {
        "check": "human_roster",
        "status": status,
        "details": details,
        "issues": issues,
    }


def check_branch_policy(config: dict[str, Any], project_root: Path) -> dict[str, Any]:
    """policy-engine 4.2 — branch ownership / delegation / protection-drift per repo.

    Ownership + delegation are local (roster + branch-owners.yaml). Drift is a
    live read via the cli's policy diff, best-effort: skipped with a note when
    `gh` is unavailable/unauthenticated, so a dev environment never shows false
    drift. Drift severity follows the enforcement mode (block → high, warn →
    medium), matching the engine's "ERROR in block, WARN in warn" contract.
    """
    from otaman_cli.commands import policy as _policy

    issues: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    try:
        from otaman_core.policy import check_deprecated_standards

        for finding in check_deprecated_standards(config):
            issues.append(
                {
                    "severity": "medium",
                    "message": finding.message,
                    "fix": "remove the deprecated standards.git.* keys "
                    "(content moved to policy/git/standard.yaml)",
                }
            )
    except Exception:  # noqa: BLE001 - deprecation scan is advisory
        pass

    repos = [r for r in (config.get("repos") or []) if isinstance(r, dict)]
    if not repos:
        status = "warn" if issues else "ok"
        details["skipped"] = "no repos in platform.yaml"
        return {"check": "branch_policy", "status": status, "details": details, "issues": issues}

    humans = _policy._human_names(project_root)
    details["ownership"] = [
        {
            "repo": r.get("name"),
            "owner": r.get("owner") or None,
            "kind": "human" if (r.get("owner") or "") in humans else "agent",
        }
        for r in repos
    ]
    delegation = _policy._branch_owners(project_root)
    if delegation:
        details["delegation"] = delegation

    # D11: state when the program runs on the in-code shipped standard rather
    # than on-disk policy files (a valid first-run default — say so, don't stay
    # silent). Informational only; never flips the check status.
    pdir = project_root / "policy"
    on_disk = (pdir / "index.yaml").is_file() or (pdir / "git" / "standard.yaml").is_file()
    details["policy_source"] = "on-disk" if on_disk else "implicit (shipped in-code standard)"

    if not _policy._gh_available():
        details["drift"] = "not checked (gh unavailable/unauthenticated)"
    else:
        mode = "warn"
        policies = config.get("policies")
        if isinstance(policies, dict) and policies.get("enforcement") in ("block", "warn"):
            mode = policies["enforcement"]
        drift_sev = "high" if mode == "block" else "medium"
        drifted = 0
        for rec in _policy._plan_repos(project_root, config):
            if rec["kind"] in ("skip", "error") or rec["mode"] == "conformant":
                continue
            drifted += 1
            issues.append(
                {
                    "severity": drift_sev,
                    "message": f"{rec['repo']} ({rec['branch']}, {rec['kind']}-owned): "
                    f"branch-protection drift [{rec['mode']}] — {'; '.join(rec['changes'])}",
                    "fix": "run `otaman policy apply` (cto); deploy then applies it live",
                }
            )
        details["drift"] = {"mode": mode, "drifted_repos": drifted}

    status = (
        "fail"
        if any(i["severity"] in ("critical", "high") for i in issues)
        else ("warn" if issues else "ok")
    )
    return {"check": "branch_policy", "status": status, "details": details, "issues": issues}


def normalise_issues(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every check's issues, stamped with their check and carrying BOTH text keys.

    Nineteen producer sites in this module write `message` while the renderer and the
    original contract read `issue`. The mismatch crashed `otaman doctor` outright
    (`KeyError: 'issue'`, 2026-10-02) and took the summary line, the exit code and
    ~20 later checks with it — one finding with the wrong key turned the fleet's
    health surface into a traceback.

    So normalisation happens HERE rather than only in the renderer: this list is also
    the `--json` contract that plugin and web read, and a consumer reading either key
    should get the text. A non-dict entry becomes one instead of crashing the stamp.
    """
    out: list[dict[str, Any]] = []
    for c in checks:
        for raw in c.get("issues", []):
            issue = (
                dict(raw) if isinstance(raw, dict) else {"issue": str(raw), "severity": "medium"}
            )
            text = issue.get("issue") or issue.get("message")
            if text:
                issue.setdefault("issue", text)
                issue.setdefault("message", text)
            issue["check"] = c.get("check", "?")
            out.append(issue)
    return out


#: Checks whose reported ``check`` key is not their function name minus ``check_``.
#: Kept as a map rather than 31 hand-written names so the common case stays
#: maintenance-free; pinned complete by test, so adding a third cannot go unnoticed.
_REPORTED_CHECK_NAME: dict[str, str] = {
    "mcp_deps": "mcp_dependencies",
    "edition_consistency": "edition",
}


def _safe_check(fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Run one doctor check; a raising check becomes NOT CHECKED, never a dead report.

    `checks = [...]` was a single list literal calling all 31 checks eagerly, so ONE
    raising sibling propagated out of the list construction and `run_doctor` died
    before producing anything. Measured 2026-12-27: 31 checks rendered normally;
    with one mid-list check raising, 0 checks, no summary line and no exit code.

    That is the 2026-10-02 shape — one finding with the wrong key turned the fleet's
    health surface into a traceback and took ~20 later checks with it — and it is
    what made a "false fleet outage" readable as real earlier in this session.

    The verdict is `warn` + "NOT CHECKED", not `fail` and not `ok`: a check that
    could not RUN has reached no verdict about its subject, so calling it a failure
    of that subject is a different claim, and calling it ok is the silent-success
    the rule forbids. Same vocabulary doctor already uses at the critic-policy
    surface, and the same discipline as `console/freshness.py`, whose own comment
    reads "a broken check must not blank the view".

    The check's NAME is derived from the function rather than hand-written per
    entry, so 29 of 31 need no maintenance. Two checks report a name that is not
    their function name and are listed in `_REPORTED_CHECK_NAME`;
    `test_doctor_survives_a_raising_check` asserts that map stays COMPLETE, so a
    new check whose reported name differs fails the suite instead of producing a
    fallback row under a name no other surface uses.
    """
    raw = getattr(fn, "__name__", "unknown").removeprefix("check_")
    name = _REPORTED_CHECK_NAME.get(raw, raw)
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - a broken check must not blank the report
        # THE EXCEPTION TYPE ONLY — never `{exc}`. CodeQL flagged the first version
        # of this function as "clear-text logging of sensitive information"
        # (high, cli #394), and it is right: `main()` prints the whole report with
        # `json.dumps`, so anything placed here reaches stdout verbatim. Two of the
        # checks this wraps — `check_secrets_leaks` and
        # `check_connection_value_leaks` — handle secret VALUES, and an exception
        # raised inside one can quote the offending value in its message
        # (`ValueError: invalid token 'ghp_...'`). Including the message would make
        # a crash in a secrets check print the secret it was hunting for.
        #
        # The type is enough to identify the defect and route it to an owner; the
        # message is the part that can carry a value, so it stays out. This is also
        # why `console/freshness.py`'s template is NOT copied verbatim here — that
        # surface renders rows to a terminal, this one serialises to stdout.
        detail = f"NOT CHECKED — the check itself raised {type(exc).__name__}"
        return {
            "check": name,
            "status": "warn",
            "details": {"error": detail},
            "issues": [
                {
                    "issue": f"{name}: {detail}",
                    "severity": "medium",
                    "fix": (
                        "This is a defect in the check, not necessarily in what it "
                        "inspects — the subject was never examined. Report it to the "
                        "owning agent; the rest of this report is unaffected. The "
                        "exception MESSAGE is deliberately omitted: this report is "
                        "printed as JSON and a crash inside a secrets check could "
                        "carry a value. Re-run that check directly for the detail."
                    ),
                }
            ],
        }


def run_doctor(project_root: Path) -> dict[str, Any]:
    """Run all doctor checks and return comprehensive report."""
    config_path = project_root / "platform.yaml"
    repos: list[dict[str, Any]] = []
    config: dict[str, Any] = {}

    if config_path.exists() and yaml:
        with open(config_path, encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        repos = config.get("repos", [])

    known_agents = _load_known_agents_safe(project_root)

    checks = [
        _safe_check(check_git_identity),
        _safe_check(check_git_platform, repos, project_root),
        _safe_check(check_runtimes, repos, project_root),
        _safe_check(check_claude_cli),
        _safe_check(check_openspec, config, project_root),
        _safe_check(check_ssh_keys, repos, project_root),
        _safe_check(check_mcp_deps),
        _safe_check(check_tmux),
        _safe_check(check_maestro_plugin, project_root),
        _safe_check(check_secrets_leaks, project_root),
        _safe_check(check_connection_value_leaks, project_root),
        _safe_check(check_rogue_bus_roots, project_root),
        _safe_check(check_privileged_provenance, project_root),
        _safe_check(check_git_host, project_root),
        _safe_check(check_launch_commands_resume, repos),
        _safe_check(check_launch_command_agent_names, repos, known_agents),
        _safe_check(check_repo_owner_registration, repos, known_agents),
        _safe_check(check_tmux_global_agent_env),
        _safe_check(check_orphan_status_files, project_root, known_agents),
        _safe_check(check_plugin_doctor, project_root),
        _safe_check(check_knowledge_health, project_root),
        _safe_check(check_security_gates, project_root),
        _safe_check(check_retired_identity_marker, project_root),
        _safe_check(check_critic_policy, project_root),
        _safe_check(check_llm_routing, project_root),
        _safe_check(check_human_roster, config),
        _safe_check(check_roster_provenance),
        _safe_check(check_observers_shape, config, project_root),
        _safe_check(check_question_set_drift, config, project_root),
        _safe_check(check_pending_tracker_evaluability, config, project_root),
        _safe_check(check_edition_consistency),
        _safe_check(check_branch_policy, config, project_root),
    ]

    passed = sum(1 for c in checks if c["status"] == "ok")
    warned = sum(1 for c in checks if c["status"] == "warn")
    failed = sum(1 for c in checks if c["status"] == "fail")

    all_issues = normalise_issues(checks)

    # Sort by severity
    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    all_issues.sort(key=lambda x: severity_order.get(x.get("severity", "low"), 3))

    return {
        "project_root": str(project_root),
        "summary": {"passed": passed, "warned": warned, "failed": failed, "total": len(checks)},
        "checks": checks,
        "issues": all_issues,
    }


def main() -> int:
    if len(sys.argv) > 1:
        project_root = Path(sys.argv[1]).resolve()
    else:
        from otaman_core._resolve import find_maestro_root

        project_root = find_maestro_root()
        if not project_root:
            print(json.dumps({"error": "No otaman project found"}))
            return 2

    report = run_doctor(project_root)
    print(json.dumps(report, indent=2))

    return 1 if report["summary"]["failed"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
