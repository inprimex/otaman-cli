"""`otaman complete --all` scopes to the caller's owned tasks and SAYS what it left.

Conformance to no-silent-success, ruled by spec-agent 20261210T220542. The clause:
a verb must not report success for work it did not do. `--all` on a multi-owner
tasks.md filed completion for every owner's tasks, by the agent who did none of
them.

Measured consequence, from plugin-agent's trace (20261210T164045): their single
`--all` on task-dispatch-routing-precedence wrote ONE wildcard, and the dispatch
consult tests it globally (`COMPLETED_ALL not in filed`), so it answered for all
nineteen tasks — including nine gate arms nobody had run — and nothing filed
afterwards cleared it.

spec-agent ruled AGAINST refusing such a call: refusing punishes the common case
(`--all` on a change that IS all yours) and pushes callers to hand-type
`--tasks "1.1, 1.2, ..."`, where a typo files the WRONG task silently. So the
remedy is scope-and-say, and these tests pin both halves — the scoping AND the
saying, because a silent narrowing would be its own defect.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from otaman_core.task_complete import COMPLETED_ALL

from otaman_cli.commands.complete import _report_scope, _scope_all_to_owned

TASKS = """# demo — tasks

## 1. Core (otaman-core)

- [ ] 1.1 core does a thing @otaman-core
- [x] 1.2 core did another @otaman-core

## 2. CLI (otaman-cli)

- [ ] 2.1 cli does a thing @otaman-cli
- [ ] 2.2 cli does another @otaman-cli

## 3. Specs

- [ ] 3.1 a gate arm @otaman-specs
"""


@pytest.fixture
def program(tmp_path: Path) -> Path:
    root = tmp_path / "meta"
    (root / ".agents").mkdir(parents=True)
    specs = tmp_path / "specs"
    (specs / "openspec" / "changes" / "demo").mkdir(parents=True)
    (specs / "openspec" / "changes" / "demo" / "tasks.md").write_text(TASKS, encoding="utf-8")
    (root / "platform.yaml").write_text(
        yaml.safe_dump(
            {
                "project": "demo",
                "version": "1.0",
                "specs": {"path": "../specs", "format": "openspec"},
                "repos": [
                    {"name": "otaman-cli", "owner": "cli-agent"},
                    {"name": "otaman-core", "owner": "core-agent"},
                    {"name": "otaman-specs", "owner": "spec-agent"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return root


# ---------------------------------------------------------------------------
# the scoping half


def test_all_scopes_to_the_callers_own_tasks(program: Path):
    spec, owned, remainder, refusal = _scope_all_to_owned(program, "demo", "cli-agent")

    assert refusal is None
    assert owned == ["2.1", "2.2"]
    assert spec == "2.1, 2.2"
    assert remainder == {"core-agent": ["1.1", "1.2"], "spec-agent": ["3.1"]}


def test_the_spec_is_explicit_ids_and_never_the_wildcard(program: Path):
    """core parses a spec starting with "all" as COMPLETED_ALL — the global
    wildcard that is the defect underneath `--all`. The filed spec must be ids."""
    spec, _owned, _rem, _refusal = _scope_all_to_owned(program, "demo", "cli-agent")

    assert spec is not None
    assert COMPLETED_ALL not in spec
    assert not spec.lower().startswith("all")


def test_a_single_owner_change_still_files_everything(program: Path):
    """The common case spec-agent protected: `--all` on a change that IS all
    yours must keep working, and scoping must not quietly drop anything."""
    tasks = program.parent / "specs" / "openspec" / "changes" / "demo" / "tasks.md"
    tasks.write_text(
        "- [ ] 1.1 mine @otaman-cli\n- [ ] 1.2 also mine @otaman-cli\n", encoding="utf-8"
    )

    spec, owned, remainder, refusal = _scope_all_to_owned(program, "demo", "cli-agent")

    assert refusal is None
    assert owned == ["1.1", "1.2"]
    assert remainder == {}
    assert spec == "1.1, 1.2"


def test_unannotated_tasks_count_as_the_callers(program: Path):
    """No annotation means nobody else owns the line, so "all" is unambiguous for
    it — scoping must not strand a task nobody claims."""
    tasks = program.parent / "specs" / "openspec" / "changes" / "demo" / "tasks.md"
    tasks.write_text("- [ ] 1.1 unowned work\n- [ ] 1.2 theirs @otaman-core\n", encoding="utf-8")

    _spec, owned, remainder, refusal = _scope_all_to_owned(program, "demo", "cli-agent")

    assert refusal is None
    assert owned == ["1.1"]
    assert remainder == {"core-agent": ["1.2"]}


def test_ticked_tasks_are_still_mine_to_file(program: Path):
    """1.2 is `- [x]`. The filing is the record of what the owner completed, and
    an already-ticked line of mine is not someone else's — excluding it would
    make a second `--all` narrower than the first for no stated reason."""
    _spec, owned, _rem, _refusal = _scope_all_to_owned(program, "demo", "core-agent")

    assert owned == ["1.1", "1.2"]


# ---------------------------------------------------------------------------
# the refusals — where filing would report work the caller did not do


def test_owning_none_of_the_tasks_is_refused_with_the_reason(program: Path):
    """The plugin-on-tdrp shape: cli-agent owns 0 of 19 there. Filing anything
    would be reporting success for work it did not do — nss requirement 1."""
    spec, owned, remainder, refusal = _scope_all_to_owned(program, "demo", "runner-agent")

    assert spec is None
    assert owned == []
    assert refusal is not None
    assert "none of the 5 task(s)" in refusal
    assert "runner-agent" in refusal
    # and the other owners are still named, so the operator knows whose it is
    assert set(remainder) == {"cli-agent", "core-agent", "spec-agent"}


def test_an_unreadable_tasks_md_refuses_rather_than_falling_back(program: Path):
    """Cannot scope → must not fall back to the wildcard, which would file for
    owners whose lines were never read. The dangerous direction."""
    spec, _owned, _rem, refusal = _scope_all_to_owned(program, "no-such-change", "cli-agent")

    assert spec is None
    assert refusal is not None
    assert "cannot read" in refusal


def test_an_unresolved_specs_repo_refuses(tmp_path: Path):
    root = tmp_path / "meta"
    (root / ".agents").mkdir(parents=True)
    root.joinpath("platform.yaml").write_text("project: x\nversion: '1.0'\n", encoding="utf-8")

    spec, _owned, _rem, refusal = _scope_all_to_owned(root, "demo", "cli-agent")

    assert spec is None
    assert "specs repo not resolved" in refusal


# ---------------------------------------------------------------------------
# the SAYING half — a silent narrowing would be its own defect


def test_the_report_names_what_was_filed_and_what_was_left(capsys):
    _report_scope(["2.1", "2.2"], {"core-agent": ["1.1", "1.2"], "spec-agent": ["3.1"]})

    out = capsys.readouterr().out
    assert "filed 2 of 5 task(s): 2.1, 2.2" in out
    assert "2 task(s) owned by core-agent" in out
    assert "1 task(s) owned by spec-agent" in out
    assert "not yours to complete" in out


def test_the_report_is_quiet_when_nothing_was_left(capsys):
    """No remainder means no narrowing, so there is nothing to disclose."""
    _report_scope(["1.1", "1.2"], {})

    out = capsys.readouterr().out
    assert "filed 2 of 2 task(s)" in out
    assert "not filed" not in out


# ---------------------------------------------------------------------------
# end to end: what `--all` actually WRITES to the bus


def test_the_filed_message_carries_explicit_ids_not_the_wildcard(
    program: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """The guard that matters, and the one I first missed.

    `test_the_spec_is_explicit_ids_and_never_the_wildcard` only checks the
    helper's RETURN. Restoring `task_label = "all tasks" if mark_all else ...`
    leaves that test green — mark_all is cleared after scoping, so the branch is
    merely unreachable rather than gone, and a later edit that stops clearing it
    silently reinstates the wildcard.

    This asserts the written message instead, and parses it with CORE's own
    reader: the filing must resolve to explicit ids, never COMPLETED_ALL.
    """
    from otaman_core.task_complete import _parse_completed_spec

    from otaman_cli.commands.complete import cmd_complete

    (program / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    monkeypatch.chdir(program)
    monkeypatch.setenv("OTAMAN_ROOT", str(program))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.delenv("OTAMAN_SESSION_MODE", raising=False)

    rc = cmd_complete(["demo", "--all"])
    assert rc == 0, capsys.readouterr().out

    filings = list((program / ".agents" / "bus" / "active").glob("*task-complete*.md"))
    assert len(filings) == 1, "expected exactly one filing"
    body = filings[0].read_text(encoding="utf-8")

    completed = next(
        line.split(":", 1)[1] for line in body.splitlines() if line.startswith("**Completed**:")
    )
    parsed = _parse_completed_spec(completed)

    assert COMPLETED_ALL not in parsed, "the global wildcard was filed"
    assert parsed == {"2.1", "2.2"}, f"filed {parsed} rather than this agent's tasks"

    out = capsys.readouterr().out
    assert "filed 2 of 5" in out
    assert "core-agent" in out and "spec-agent" in out


def test_owning_nothing_files_no_message_at_all(
    program: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """A refusal must leave the bus untouched — a filing plus an error message
    would be the worst of both."""
    from otaman_cli.commands.complete import cmd_complete

    (program / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    monkeypatch.chdir(program)
    monkeypatch.setenv("OTAMAN_ROOT", str(program))
    monkeypatch.setenv("OTAMAN_AGENT", "runner-agent")
    monkeypatch.delenv("OTAMAN_SESSION_MODE", raising=False)

    rc = cmd_complete(["demo", "--all"])

    assert rc == 2
    assert not list((program / ".agents" / "bus" / "active").glob("*task-complete*.md"))
    assert "none of the 5 task(s)" in capsys.readouterr().out
