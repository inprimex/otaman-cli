"""unattended-agent-launch clause 2 — folder trust, only when explicitly asked.

Claude Code asks once per directory before running in it and records the answer
under `projects.<abs path>.hasTrustDialogAccepted` in the human's global
`~/.claude.json` (verified against the real file's shape, 2026-12-25: 36 project
entries, the key present on several). On a fresh machine nobody has answered, so
an unattended agent sits on the prompt.

Recording that acceptance is answering a prompt AS THE HUMAN — core's
`act-as-human` floor verbatim, "any action answering, signing, or acking as the
human" (`delivery_envelope.FLOOR`). Hence 2.3: refused for an agent session,
naming the floor, while the rest of init proceeds (D2).

Every test here redirects the config path. A test that wrote the developer's real
`~/.claude.json` would be the incident this repo's CLAUDE.md devotes a section to.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from otaman_cli.commands.init import TRUST_FLAG, _record_folder_trust

HUMAN = "roman"


@pytest.fixture
def program(tmp_path: Path, monkeypatch) -> tuple[Path, dict, Path]:
    root = tmp_path / "meta"
    (root / "repo-a").mkdir(parents=True)
    (root / "repo-b").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\n"
        "human-roster:\n"
        f"  - name: {HUMAN}\n    roles: [approver]\n"
        "repos:\n  - name: repo-a\n    path: repo-a\n  - name: repo-b\n    path: repo-b\n",
        encoding="utf-8",
    )
    cfg = tmp_path / "claude.json"
    monkeypatch.setenv("CLAUDE_CONFIG_PATH", str(cfg))
    monkeypatch.setenv("OTAMAN_HUMAN", HUMAN)
    config = {"repos": [{"name": "repo-a", "path": "repo-a"}, {"name": "repo-b", "path": "repo-b"}]}
    return root, config, cfg


def _projects(cfg: Path) -> dict:
    return json.loads(cfg.read_text(encoding="utf-8")).get("projects", {}) if cfg.is_file() else {}


# ------------------------------------------------------------------- 2.1


def test_trust_is_recorded_for_exactly_the_provisioned_paths(program) -> None:
    root, config, cfg = program
    _record_folder_trust(root, config)

    projects = _projects(cfg)
    assert set(projects) == {
        str((root / "repo-a").resolve()),
        str((root / "repo-b").resolve()),
    }, projects
    assert all(v["hasTrustDialogAccepted"] is True for v in projects.values())


def test_each_recorded_path_is_named_in_the_output(program, capsys) -> None:
    """2.1 — "names each one in its output".

    A count would not let the operator check that nothing else was touched, which
    is the entire worry about a command that writes their global config.
    """
    root, config, cfg = program
    _record_folder_trust(root, config)
    out = capsys.readouterr().out
    for rel in ("repo-a", "repo-b"):
        assert str((root / rel).resolve()) in out, out


def test_an_unrelated_project_entry_is_untouched(program) -> None:
    """The blast radius this flag must not have."""
    root, config, cfg = program
    other = "/home/someone/unrelated-project"
    cfg.write_text(
        json.dumps({"projects": {other: {"hasTrustDialogAccepted": False, "lastCost": 1.5}}}),
        encoding="utf-8",
    )

    _record_folder_trust(root, config)

    projects = _projects(cfg)
    assert projects[other] == {"hasTrustDialogAccepted": False, "lastCost": 1.5}, (
        "an unrelated project's entry was modified: " + repr(projects[other])
    )


def test_unrelated_top_level_keys_survive(program) -> None:
    """The real file is 180KB of cached state. Losing any of it is a defect."""
    root, config, cfg = program
    cfg.write_text(json.dumps({"numStartups": 201, "projects": {}}), encoding="utf-8")
    _record_folder_trust(root, config)
    assert json.loads(cfg.read_text(encoding="utf-8"))["numStartups"] == 201


def test_an_existing_acceptance_is_left_as_is(program) -> None:
    root, config, cfg = program
    target = str((root / "repo-a").resolve())
    cfg.write_text(
        json.dumps({"projects": {target: {"hasTrustDialogAccepted": True, "lastCost": 2.0}}}),
        encoding="utf-8",
    )
    _record_folder_trust(root, config)
    assert _projects(cfg)[target]["lastCost"] == 2.0


# ------------------------------------------------------------------- 2.3


def test_an_agent_with_no_resolved_human_is_refused_naming_the_floor(
    program, monkeypatch, capsys
) -> None:
    """2.3 — refused, by name, and init carries on."""
    root, config, cfg = program
    monkeypatch.delenv("OTAMAN_HUMAN", raising=False)

    _record_folder_trust(root, config)

    out = capsys.readouterr().out
    assert "act-as-human" in out, "the refusal does not name the floor it crosses:\n" + out
    assert not cfg.exists(), "a refused run still wrote the config"
    assert "Continuing without" in out, (
        "D2 says the rest of init proceeds — the refusal must say so:\n" + out
    )


def test_a_human_who_is_not_on_the_roster_is_refused(program, monkeypatch, capsys) -> None:
    root, config, cfg = program
    monkeypatch.setenv("OTAMAN_HUMAN", "someone-else")
    _record_folder_trust(root, config)
    out = capsys.readouterr().out
    assert "refused" in out.lower(), out
    assert not cfg.exists(), "a refused run still wrote the config"


# ------------------------------------------------------------------- 2.4


def test_without_the_flag_the_file_is_never_opened(program, monkeypatch) -> None:
    """2.4 — not merely "not written": not read either.

    Asserted by making the path unreadable-if-touched: the test fails if anything
    in the no-flag path so much as opens it.
    """
    root, config, cfg = program
    opened: list[str] = []
    real_open = Path.read_text

    def _spy(self, *a, **k):
        if str(self) == str(cfg):
            opened.append(str(self))
        return real_open(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _spy)

    from otaman_cli.commands.init import _declare_mcp_servers

    _declare_mcp_servers(root, config)  # the no-flag path's per-repo work

    assert not opened, f"~/.claude.json was read without {TRUST_FLAG}: {opened}"
    assert not cfg.exists()


def test_the_flag_is_off_by_default_in_the_parser() -> None:
    """An off-by-default flag that defaults on is the whole risk."""
    import inspect

    from otaman_cli.commands import init as mod

    src = inspect.getsource(mod.cmd_init)
    assert "trust_folders = False" in src, "the trust flag does not default to off"


def test_dry_run_writes_nothing(program, capsys) -> None:
    root, config, cfg = program
    _record_folder_trust(root, config, dry_run=True)
    assert not cfg.exists()
    assert "would record" in capsys.readouterr().out


# -------------------------------------------------------- safety of the file


def test_an_unparseable_config_is_left_alone(program, capsys) -> None:
    root, config, cfg = program
    cfg.write_text("{ not json", encoding="utf-8")
    _record_folder_trust(root, config)
    assert cfg.read_text(encoding="utf-8") == "{ not json"
    assert "could not be read" in capsys.readouterr().out


def test_a_non_object_config_is_left_alone(program, capsys) -> None:
    root, config, cfg = program
    cfg.write_text("[1,2,3]", encoding="utf-8")
    _record_folder_trust(root, config)
    assert cfg.read_text(encoding="utf-8") == "[1,2,3]"


def test_a_repo_path_that_does_not_exist_is_not_recorded(program) -> None:
    """Trust is for directories that were actually provisioned."""
    root, config, cfg = program
    config = {"repos": [{"name": "ghost", "path": "no-such-repo"}]}
    _record_folder_trust(root, config)
    assert not cfg.exists()


# ------------------------------------------------------------- 2.2 (help)


def test_the_help_says_what_it_writes_and_where(capsys) -> None:
    """2.2 — asserted against the RENDERED help, not its source.

    The first draft grepped `inspect.getsource(_print_init_usage)` and failed on
    correct code: the line is built from the TRUST_FLAG constant, so the literal
    never appears in the source. Printing it is also the only thing an operator
    can actually read.
    """
    from otaman_cli.commands.init import _print_init_usage

    _print_init_usage()
    help_text = capsys.readouterr().out

    assert TRUST_FLAG in help_text, "the flag is parsed but absent from the help (the #315 class)"
    assert "hasTrustDialogAccepted" in help_text, "the help does not say WHAT it writes"
    assert ".claude.json" in help_text, "the help does not say WHERE it writes"
    assert "act-as-human" in help_text, "the help does not say it crosses the floor"
    assert "OFF by default" in help_text, "the help does not say it is opt-in"
