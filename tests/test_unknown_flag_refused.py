"""destructive-flag-safety: an unknown flag is refused before anything is written
or started, by every command and action that can write.

The verbs come from the write register, so a new writing command fails here until
its calls are listed, and then has to refuse like the rest.

Each call runs as a user runs it: a child process, its own HOME and program, and a
PATH holding only git, so nothing outside the sandbox can be started.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_cli.write_register import write_capable

PROBE = "--zz-probe"

_PATH = os.pathsep.join(p for p in sys.path if p)

#: verb -> otherwise valid calls, one per action that can write. ``{app}`` is the
#: program's repo, ``{home}`` the sandbox HOME.
CALLS: dict[str, list[str]] = {
    "accounts": [
        "add work --config-dir {home}/.claude-work",
        "set-human work roman",
        "remove work",
        "configure-telegram work --bot-token-env T --chat-id 1",
        "install-shell-aliases",
    ],
    "routing": ["add work --config-dir {home}/.claude-work", "remove work"],
    "ack": ["20270101T000000-human-to-demo-agent-note"],
    "acting-lock": ["run --mode background -- git --version"],
    "afk": ["on 1h", "off", "_send-event enabled"],
    "approve": [
        "approve 20270101T000001-demo-agent-to-human-spec-change-request",
        "reject 20270101T000001-demo-agent-to-human-spec-change-request",
        "request 20270101T000001-demo-agent-to-human-spec-change-request",
        "confirm 20270101T000001-demo-agent-to-human-spec-change-request word",
    ],
    "assign": ["{home}/tasks.md"],
    "blocked": ["wait-for-api", "clear wait-for-api", "--clear wait-for-api", "migrate"],
    "bridge": [
        "run --account work --no-config --transport stdout --port 0",
        "stop --account work",
        "dcr-cleanup",
        "install --account work --no-enable --no-start",
        "uninstall --account work",
    ],
    "capture": ["an-idea", "--suspend demo-agent some-change 1.1"],
    "cleanup": ["--apply"],
    "cli": ["install --apply", "interactive --no-seat", "console --no-seat"],
    "clone": ["{home}/orgs/acme/programs/demo/demo-meta/platform.yaml --target {home}/cloned"],
    "complete": ["some-change --all"],
    "connection": [
        "create main --type github --secret-ref KEY",
        "update main --secret-ref KEY2",
        "delete main --yes",
        "check main",
    ],
    "console": ["seat --command true"],
    "emergency-halt": ["--reason drill"],
    "git-host": ["add", "pr comment 1 --repo demo-app --body x", "post-review --pr 1"],
    "hitl": ["take 1", "enroll totp"],
    "human": ["enroll roman --key {home}/key.pub", "remove roman"],
    "init": ["--yes --skip-doctor", "--update", "--shell", "companion-repos --yes"],
    "install-cli": ["--apply"],
    "knowledge": [
        "add --title t --anchor a:1",
        "amend some-entry --title t --anchor a:1",
        "sweep --apply",
    ],
    "launcher": [
        "add {home}/launcher",
        "remove {home}/launcher",
        "register {home}/launcher",
        "new-launcher",
        "refresh --yes",
    ],
    "login": [""],
    "logout": [""],
    "mcp-config": ["--bridge-url http://127.0.0.1:9 --output {home}/mcp.json"],
    "migrate": ["demo-otaman --apply --yes"],
    "models": ["", "set-default --model sonnet"],
    "notify-change": ["some-change"],
    "onboard": [
        "add-user new@example.com --role developer --apply",
        "program-init --program fresh --output-dir {home}/fresh",
    ],
    "outcome": [
        "add --id JTBD-1 --as-a user --i-want-to act",
        "promote JTBD-1",
        "demote JTBD-1",
        "retire JTBD-1",
        "request-estimate JTBD-1",
        "choose JTBD-1 --solution SOL-1",
        "accept-cost JTBD-1",
        "reject-cost JTBD-1",
    ],
    "persona": ["add --id p1 --name One --kind human", "retire p1"],
    "ping": ["hello"],
    "pm": ["configure jira", "init jira"],
    "policy": [
        "list",
        "show",
        "diff",
        "apply",
        "apply --apply-live",
        "check-merge main",
        "annotate main",
        "check-changelog",
        "validate",
        "critics",
        "routes",
        "routes --declare demo-agent --family x",
    ],
    "presale": ["proj general client"],
    "program": [
        "add --yes",
        "enforce",
        "limit --dry-run",
        "limit",
        "suspend",
        "resume",
        "archive",
        "unarchive",
    ],
    "project": [
        "add fresh --owner demo-agent",
        "assign {app} --owner demo-agent",
        "list",
        "show demo-app",
        "update demo-app --owner demo-agent",
        "disable demo-app",
        "enable demo-app",
        "remove demo-app",
    ],
    "propose": ["a-title -d text"],
    "ratify": ["some-change --reason drill"],
    "release": ["clear-fragments {home}/manifest.yaml --apply"],
    "retrospective": ["PRJ"],
    "runner": [
        "platforms add {home}/orgs/acme/programs/demo/demo-meta/platform.yaml",
        "platforms remove demo",
        "token install",
        "token rotate --yes",
    ],
    "scan": ["{home}/orgs/acme/programs/demo"],
    "send": ["demo-agent --subject s --body b"],
    "session": ["spawn --agent demo-agent --repo demo-app --project-root {home}"],
    "set-status": ["idle"],
    "solution": [
        "add --id SOL-1 --description d --outcome JTBD-1",
        "propose --id SOL-2 --description d --outcome JTBD-1",
        "promote-to-complete SOL-1",
        "discard SOL-1 --reason r",
    ],
    "spec": ["approve some-change", "sweep --apply"],
    "sync-repos": ["--apply"],
    "upgrade": ["", "--yes", "--from {home}/release", "--fetch {home}/release", "--return --yes"],
    "team": ["a-feature -d text"],
    "watchdog": ["start", "pause", "resume"],
}


def _build(home: Path) -> None:
    program = home / "orgs" / "acme" / "programs" / "demo"
    meta, app = program / "demo-meta", program / "demo-app"
    active = meta / ".agents" / "bus" / "active"
    (active / "acks").mkdir(parents=True)
    (app / ".git").mkdir(parents=True)
    files = {
        meta / "platform.yaml": "project: demo\nversion: '1'\nrepos:\n"
        "- name: demo-app\n  path: ../demo-app\n  owner: demo-agent\n",
        meta / ".agents" / "agents.yaml": "agents:\n- name: demo-agent\n",
        app / ".otaman": "../demo-meta\nagent: demo-agent\n",
        active / "20270101T000000-human-to-demo-agent-note.md": "---\nfrom: human\n"
        "to: demo-agent\ntype: info\n---\n\n## Subject: note\n",
        active / "20270101T000001-demo-agent-to-human-spec-change-request.md": "---\n"
        "from: demo-agent\nto: human\ntype: spec-change-request\n---\n\n## Subject: x\n",
        home / "tasks.md": "## 1. demo-app\n- [ ] 1.1 do it\n",
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8")


def _snapshot(home: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(home).as_posix(): p.read_bytes() if p.is_file() else None
        for p in home.rglob("*")
    }


def _tools(directory: Path) -> str:
    """A PATH with git and nothing else: no tmux, systemctl or ssh to start."""
    git = shutil.which("git")
    if git is None or os.name == "nt":
        return str(Path(git).parent) if git else ""
    directory.mkdir()
    (directory / "git").symlink_to(git)
    return str(directory)


def _run(
    tmp_path: Path, verb: str, call: str, probe: str | None = PROBE
) -> tuple[subprocess.CompletedProcess, Path, dict]:
    home = tmp_path / "home"
    _build(home)
    program = home / "orgs" / "acme" / "programs" / "demo"
    argv = [
        token.format(home=home.as_posix(), app=(program / "demo-app").as_posix())
        for token in call.split()
    ]
    # Before `--`: what follows it belongs to the command being run, not to otaman.
    at = argv.index("--") if "--" in argv else len(argv)
    argv[at:at] = [probe] if probe else []
    # TMPDIR and friends: without them the child does not see tmp_path as a temporary
    # folder (macOS), and OTAMAN_TEST_MODE then refuses the sandbox.
    kept = ("SYSTEMROOT", "COMSPEC", "PATHEXT", "TMPDIR", "TEMP", "TMP")
    env = {k: v for k, v in os.environ.items() if k in kept}
    env |= {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PATH": _tools(tmp_path / "bin"),
        "PYTHONPATH": _PATH,
        "PYTHONIOENCODING": "utf-8",
        "OTAMAN_TEST_MODE": "1",
        "OTAMAN_ROOT": str(program / "demo-meta"),
        "OTAMAN_AGENT": "demo-agent",
        "TMUX_TMPDIR": str(tmp_path),
    }
    before = _snapshot(home)
    result = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", verb, *argv],
        cwd=program / "demo-meta",
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return result, home, before


def test_every_writing_command_has_calls_here():
    missing = sorted(write_capable() - set(CALLS))
    gone = sorted(set(CALLS) - write_capable())
    assert not missing, f"list the calls of {missing} in CALLS, so their flags are tested"
    assert not gone, f"{gone} no longer write; remove them from CALLS"


@pytest.mark.parametrize(
    ("verb", "call"),
    [(verb, call) for verb in sorted(write_capable()) for call in CALLS.get(verb, [""])],
    ids=lambda value: value.replace("{", "").replace("}", "") or "bare",
)
def test_an_unknown_flag_is_refused_and_nothing_changes(tmp_path, verb, call):
    result, home, before = _run(tmp_path, verb, call)
    out = result.stdout + result.stderr
    assert result.returncode == 2, out
    assert PROBE in out, out
    assert _snapshot(home) == before, out


#: Flags each changed command reads. Refusing one of these would break its callers.
_KEPT = [
    ("acting-lock", "probe --json"),
    ("acting-lock", "run --mode background --preempt -- git --version"),
    ("clone", "{home}/nowhere --target {home}/cloned"),
    (
        "connection",
        "create main --type t --endpoint e --secret-ref K --ssh-ref h --scope program --yes",
    ),
    (
        "connection",
        "update main --type t --endpoint e --secret-ref K --ssh-ref h --scope program --yes",
    ),
    ("connection", "delete main --scope program --yes"),
    ("connection", "check --all --fix --reattach"),
    ("git-host", "pr comment 1 --repo demo-app --body -dash"),
    ("git-host", "post-review --pr 1 --repo demo-app"),
    ("hitl", "enroll totp --email roman@example.com"),
    ("init", "companion-repos --program demo --repos business --dry-run --check --force --yes -y"),
    ("knowledge", "sweep --apply --restore some-entry"),
    (
        "pm",
        "configure easy8 --url http://127.0.0.1:9 --webhook http://127.0.0.1:9 "
        "--tracker t --no-webhooks",
    ),
    (
        "pm",
        "init easy8 --url http://127.0.0.1:9 --admin-key k --dry-run --seed-backlog "
        "--no-webhooks --roster",
    ),
    ("policy", "show --repo demo-app --agent demo-agent --json"),
    ("policy", "apply --dry-run --apply-live"),
    ("policy", "check-merge main --repo demo-app"),
    ("policy", "annotate main --repo demo-app"),
    (
        "policy",
        "check-changelog --base main --pr 1 --pr-body -x --pr-body-file f "
        "--paths-from f --repo demo-app --json --paths a b",
    ),
    ("policy", "critics --hook h --sensitivity s --json"),
    ("policy", "routes --declare demo-agent --family f --model m --local --agent a --json"),
    ("program", "limit --reason r --dry-run --json"),
    ("project", "add fresh --owner a --org o --provider github --description -d --public"),
    ("project", "assign {app} --owner demo-agent --name other"),
    ("project", "list --status active"),
    ("project", "update demo-app --owner a --path p --url u --description d"),
    ("project", "remove demo-app --delete-remote"),
    ("spec", "approve some-change --reason r"),
    ("spec", "sweep --apply --change some-change"),
    ("launcher", "refresh --dry-run --skip-pull --skip-init --yes -y --launcher {home}/l"),
    ("watchdog", "status --json"),
]


@pytest.mark.parametrize(
    ("verb", "call"), _KEPT, ids=lambda value: value.replace("{", "").replace("}", "")
)
def test_a_flag_the_command_reads_is_still_accepted(tmp_path, verb, call):
    result, _home, _before = _run(tmp_path, verb, call, probe=None)
    out = result.stdout + result.stderr
    assert "Unknown flag" not in out, out


def test_the_console_still_takes_the_program_flag(monkeypatch):
    """Refusals elsewhere advise `--program <name>`, and `-i` accepted it."""
    from otaman_cli.commands.cli_group import cmd_cli

    seen: list[list[str]] = []
    monkeypatch.setattr("otaman_cli.console.launch.run_console", lambda a: seen.append(a) or 0)
    assert cmd_cli(["interactive", "--program", "beta", "--no-seat"]) == 0
    assert seen == [["--program", "beta", "--no-seat"]]
