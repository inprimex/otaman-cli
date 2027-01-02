"""spec-proposal-constitutional-gate 1.12: `propose --revises` and unfinished sessions.

A reference that core cannot follow is refused before anything is written. A
session line with no outcome is shown as unfinished where a proposal's critique is
shown.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SECTIONS = [
    token
    for flag, value in (
        ("--problem", "The release job fails on a cold cache, twice last week."),
        ("--evidence", "Runs 101 and 102 of release.yml."),
        ("--impact", "Two releases were late."),
        ("--direction", "Warm the cache before the release job starts."),
        ("--scope", "The release job of demo-app only."),
        ("--routing", "demo-app"),
        ("--workaround", "Run the job twice."),
        ("--evidence-level", "measured"),
    )
    for token in (flag, value)
]


@pytest.fixture
def program(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    root = home / "demo" / "demo-meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (home / "demo" / "demo-app" / ".git").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1'\nrepos:\n"
        "- name: demo-app\n  path: ../demo-app\n  owner: demo-agent\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "demo-agent")
    monkeypatch.setenv("OTAMAN_TEST_MODE", "1")
    monkeypatch.chdir(root)
    return root


def _run(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *args],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def _filed(root: Path) -> set[str]:
    return {p.stem for p in (root / ".agents" / "bus" / "active").glob("*.md")}


def _propose(root: Path, title: str, *extra: str) -> str:
    before = _filed(root)
    result = _run(root, "propose", title, *SECTIONS, *extra)
    assert result.returncode == 0, result.stdout + result.stderr
    (stem,) = (s for s in _filed(root) - before if "spec-change-request" in s)
    return stem


def _message(root: Path, stem: str, kind: str, sender: str) -> None:
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nfrom: {sender}\nto: human\ntype: {kind}\n---\n\n## Subject: x\n",
        encoding="utf-8",
    )


def test_the_request_names_the_one_it_revises(program):
    first = _propose(program, "warm-the-cache")

    second = _propose(program, "warm-the-cache-again", "--revises", first)

    text = (program / ".agents" / "bus" / "active" / f"{second}.md").read_text("utf-8")
    assert f"\nrevises: {first}\n---\n" in text
    assert _run(program, "validate-messages").returncode == 0


@pytest.mark.parametrize(
    ("value", "said"),
    [
        ("20270101T000009-nobody-to-human-spec-change-request", "names no message"),
        ("20270101T000001-demo-agent-to-human-note", "is not a spec-change-request"),
        ("20270101T000002-other-agent-to-human-request", "is a request of other-agent"),
        ("../../platform", "is not a message stem"),
    ],
)
def test_a_wrong_reference_is_refused_before_anything_is_written(program, value, said):
    _message(program, "20270101T000001-demo-agent-to-human-note", "info", "demo-agent")
    _message(
        program,
        "20270101T000002-other-agent-to-human-request",
        "spec-change-request",
        "other-agent",
    )
    before = {p: p.read_bytes() for p in program.rglob("*") if p.is_file()}

    result = _run(program, "propose", "warm-the-cache", *SECTIONS, "--revises", value)

    out = result.stdout + result.stderr
    assert result.returncode == 2, out
    assert said in out and "Nothing was proposed" in out
    assert {p: p.read_bytes() for p in program.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize(
    "extra",
    [["--revises"], ["--revises", "--problem", "p"], ["--revises", "a", "--revises", "b"]],
    ids=" ".join,
)
def test_one_stem_once(program, extra):
    result = _run(program, "propose", "warm-the-cache", *SECTIONS, *extra)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "takes one message stem" in result.stdout + result.stderr
    assert not _filed(program)


def _record(root: Path, *lines: dict) -> None:
    path = root / ".agents" / "usage" / "critic-cost.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _session(change: str, critic: str, outcome: str | None, usd: float | None) -> dict:
    return {
        "id": critic,
        "change": change,
        "critic": critic,
        "pass": 1,
        "usd": usd,
        "at": "2027-01-01T10:00:00Z",
        "outcome": outcome,
    }


def test_a_session_with_no_outcome_is_shown_as_unfinished(program):
    from otaman_cli.spec_gate_surface import record_for

    first = _propose(program, "warm-the-cache")
    second = _propose(program, "warm-the-cache-again", "--revises", first)
    _record(
        program,
        _session(first, "done-agent", "completed", 0.25),
        _session(first, "lost-agent", None, None),
        _session("another-proposal", "not-mine", "completed", 1.0),
    )
    active = program / ".agents" / "bus" / "active"

    # The revision shows the sessions of the proposal it belongs to.
    shown = "\n".join(record_for(active / f"{second}.md", active_dir=active, root=program))

    assert "critic sessions: 2, 1 unfinished" in shown
    assert "done-agent, pass 1: completed, $0.2500" in shown
    assert "lost-agent, pass 1: unfinished (nobody knows whether it ran), cost unknown" in shown
    assert "not-mine" not in shown


def test_a_record_that_cannot_be_read_is_said(program):
    from otaman_cli.spec_gate_surface import record_for

    stem = _propose(program, "warm-the-cache")
    (program / ".agents" / "usage").mkdir(parents=True, exist_ok=True)
    (program / ".agents" / "usage" / "critic-cost.jsonl").write_text("{broken\n", "utf-8")
    active = program / ".agents" / "bus" / "active"

    shown = "\n".join(record_for(active / f"{stem}.md", active_dir=active, root=program))

    assert "critic sessions: not known" in shown


def test_spec_status_shows_them_on_the_change(program):
    changes = program.parent / "specs" / "openspec" / "changes" / "warm-the-cache"
    changes.mkdir(parents=True)
    (changes / ".openspec.yaml").write_text("stage: proposed\n", encoding="utf-8")
    (changes / "tasks.md").write_text("- [ ] 1.1 warm it\n", encoding="utf-8")
    with open(program / "platform.yaml", "a", encoding="utf-8") as f:
        f.write("specs:\n  path: ../specs\n")
    stem = _propose(program, "warm-the-cache")
    _record(program, _session(stem, "lost-agent", None, None))

    text = _run(program, "spec", "status")
    data = _run(program, "spec", "status", "--json")

    assert "critic sessions: 1, 1 unfinished" in text.stdout, text.stdout + text.stderr
    (row,) = json.loads(data.stdout)["changes"]
    assert [one["outcome"] for one in row["critic_sessions"]] == ["unfinished"]
