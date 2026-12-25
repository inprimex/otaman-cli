"""unattended-agent-launch 1.1-1.3 — declare the MCP servers init provisioned.

Claude Code asks once per repo before loading project MCP servers and records the
answer in `.claude/settings.local.json`. On a freshly provisioned program nobody
has answered, so every agent starts blocked on a dialog. Iteration 1's baseline
was three dialogs on a three-repo provision.

Measured 2026-12-25 before writing any of this:

- `grep -rn enabledMcpjsonServers` across otaman-cli, otaman-core and
  otaman-plugin — ZERO hits. Nothing in the fleet wrote this key.
- The values present on developer machines were written by Claude Code itself,
  when a human accepted the dialog. That is precisely why 1.3 matters: such an
  entry is the OPERATOR's answer, not otaman's, and must survive.
- `.mcp.json` is written by otaman-plugin's `install_mcp_config`, not by cli. It
  provisions `otaman-bus` and `otaman-estimation` (both
  `python -m otaman_plugin.servers.*`) and deliberately PRESERVES foreign servers
  it finds. So "the servers it wrote" cannot be read off the file's key list —
  which is what D4's "never list a server this invocation did not provision"
  turns on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from otaman_cli.commands.init import _declare_mcp_servers, _provisioned_mcp_servers

OTAMAN_SERVER = {
    "command": "/usr/bin/python3",
    "args": ["-m", "otaman_plugin.servers.bus_server"],
    "env": {"PYTHONUNBUFFERED": "1"},
}
OTAMAN_EST = {
    "command": "/usr/bin/python3",
    "args": ["-m", "otaman_plugin.servers.estimation_server"],
}
FOREIGN_SERVER = {"command": "npx", "args": ["-y", "@acme/some-mcp-server"]}


@pytest.fixture
def program(tmp_path: Path) -> tuple[Path, dict]:
    root = tmp_path / "meta"
    (root / "repo-a").mkdir(parents=True)
    config = {"repos": [{"name": "repo-a", "path": "repo-a"}]}
    return root, config


def _mcp(root: Path, rel: str, servers: dict) -> None:
    (root / rel / ".mcp.json").write_text(
        json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8"
    )


def _settings(root: Path, rel: str) -> Path:
    return root / rel / ".claude" / "settings.local.json"


def _read(root: Path, rel: str) -> dict:
    p = _settings(root, rel)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


# ------------------------------------------------------------------- 1.1


def test_the_provisioned_servers_are_declared(program) -> None:
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER, "otaman-estimation": OTAMAN_EST})

    _declare_mcp_servers(root, config)

    assert _read(root, "repo-a")["enabledMcpjsonServers"] == [
        "otaman-bus",
        "otaman-estimation",
    ]


def test_a_repo_with_no_mcp_json_gets_no_declaration(program) -> None:
    """The generator skips some repos — its own, a catalog-loaded plugin, a
    failed interpreter check. Declaring for those would claim a provision that
    never happened."""
    root, config = program
    _declare_mcp_servers(root, config)
    assert not _settings(root, "repo-a").exists()


def test_an_unreadable_mcp_json_declares_nothing(program) -> None:
    root, config = program
    (root / "repo-a" / ".mcp.json").write_text("{not json", encoding="utf-8")
    _declare_mcp_servers(root, config)
    assert not _settings(root, "repo-a").exists()


# ------------------------------------------------------------------- 1.2


def test_a_foreign_server_is_never_listed(program) -> None:
    """D4 — "never list a server this invocation did not provision".

    The plugin preserves foreign servers in the same `.mcp.json`, so the file's
    key list is NOT the provisioned set. This is the distinction that makes
    reading the file safe.
    """
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER, "acme-mcp": FOREIGN_SERVER})

    _declare_mcp_servers(root, config)

    listed = _read(root, "repo-a")["enabledMcpjsonServers"]
    assert listed == ["otaman-bus"], (
        "a server otaman did not provision was enabled on the operator's behalf: " + repr(listed)
    )


def test_enable_all_project_mcp_servers_is_never_written(program) -> None:
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER})
    _declare_mcp_servers(root, config)
    assert "enableAllProjectMcpServers" not in _read(root, "repo-a")


def test_an_existing_blanket_enable_is_removed(program) -> None:
    """Leaving a stale one in place would keep granting exactly what D4 rules out."""
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER})
    s = _settings(root, "repo-a")
    s.parent.mkdir(parents=True)
    s.write_text(json.dumps({"enableAllProjectMcpServers": True}), encoding="utf-8")

    _declare_mcp_servers(root, config)

    data = _read(root, "repo-a")
    assert "enableAllProjectMcpServers" not in data, data
    assert data["enabledMcpjsonServers"] == ["otaman-bus"]


# ------------------------------------------------------------------- 1.3


def test_an_operators_own_entry_is_preserved(program) -> None:
    """The case every developer machine is already in.

    The key's existing values were written by Claude Code when a human accepted
    the dialog. Replacing the list would silently revoke the operator's own
    answer.
    """
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER})
    s = _settings(root, "repo-a")
    s.parent.mkdir(parents=True)
    s.write_text(
        json.dumps({"enabledMcpjsonServers": ["acme-mcp"], "permissions": {"defaultMode": "auto"}}),
        encoding="utf-8",
    )

    _declare_mcp_servers(root, config)

    data = _read(root, "repo-a")
    assert data["enabledMcpjsonServers"] == ["acme-mcp", "otaman-bus"], (
        "the operator's own entry was dropped: " + repr(data["enabledMcpjsonServers"])
    )
    assert data["permissions"] == {"defaultMode": "auto"}, "unrelated settings were lost"


def test_rerunning_changes_nothing(program) -> None:
    """Idempotent, and quiet about it — init is re-run routinely."""
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER})
    _declare_mcp_servers(root, config)
    before = _settings(root, "repo-a").read_bytes()
    _declare_mcp_servers(root, config)
    assert _settings(root, "repo-a").read_bytes() == before


def test_an_unreadable_settings_file_is_left_alone(program) -> None:
    """Never clobber a file we could not parse — the operator's content is in it."""
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER})
    s = _settings(root, "repo-a")
    s.parent.mkdir(parents=True)
    s.write_text("{ broken", encoding="utf-8")

    _declare_mcp_servers(root, config)

    assert s.read_text(encoding="utf-8") == "{ broken"


def test_dry_run_writes_nothing(program) -> None:
    root, config = program
    _mcp(root, "repo-a", {"otaman-bus": OTAMAN_SERVER})
    _declare_mcp_servers(root, config, dry_run=True)
    assert not _settings(root, "repo-a").exists()


# --------------------------------------------------------- the predicate


def test_provisioned_is_decided_by_what_the_server_runs_not_its_name(tmp_path: Path) -> None:
    """A key rename on plugin's side must degrade to "not provisioned".

    Declaring nothing is recoverable; declaring a server this invocation did not
    write is the thing D4 forbids. So the test is the module path, not the name.
    """
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "renamed-by-plugin": OTAMAN_SERVER,
                    "looks-otamanish": {"command": "npx", "args": ["otaman-but-not-ours"]},
                }
            }
        ),
        encoding="utf-8",
    )
    assert _provisioned_mcp_servers(repo) == ["renamed-by-plugin"]


class TestTheWiringNotJustTheHelper:
    """`_cmd_init_update` must actually CALL it.

    Every test above drives `_declare_mcp_servers` directly, so they prove the
    behaviour exists and say nothing about whether anything invokes it. That is
    the presence-not-wiring gap this repo has shipped four times, so this drives
    `--update` end to end.
    """

    @pytest.fixture
    def workspace(self, tmp_path, monkeypatch):
        meta = tmp_path / "meta"
        (meta / ".agents").mkdir(parents=True)
        repo = tmp_path / "repo-a"
        repo.mkdir()
        (meta / "platform.yaml").write_text(
            "project: demo\nversion: '1.0'\nrepos:\n"
            "  - name: repo-a\n    path: ../repo-a\n    owner: cli-agent\n",
            encoding="utf-8",
        )
        (repo / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"otaman-bus": OTAMAN_SERVER}}), encoding="utf-8"
        )
        from otaman_cli.commands import init as mod

        monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: meta, raising=False)
        monkeypatch.chdir(meta)
        return meta, repo

    def test_init_update_declares_the_servers(self, workspace) -> None:
        meta, repo = workspace
        settings = repo / ".claude" / "settings.local.json"
        assert not settings.exists(), "fixture must start with no declaration"

        from otaman_cli.commands.init import _cmd_init_update

        _cmd_init_update(dry_run=False)

        assert settings.is_file(), (
            "`init --update` wrote the marker but never declared the MCP servers — "
            "every agent in this program would still start on the dialog"
        )
        assert json.loads(settings.read_text(encoding="utf-8"))["enabledMcpjsonServers"] == [
            "otaman-bus"
        ]

    def test_init_update_dry_run_declares_nothing(self, workspace) -> None:
        meta, repo = workspace
        from otaman_cli.commands.init import _cmd_init_update

        _cmd_init_update(dry_run=True)

        assert not (repo / ".claude" / "settings.local.json").exists()
