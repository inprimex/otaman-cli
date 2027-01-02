"""spec-lifecycle-enforcement 5.1: a waived merge or archive leaves a record."""

from __future__ import annotations

import json

import pytest

from otaman_cli import gate_audit
from otaman_cli.commands import spec as spec_cmd


def _program(root, enforcement="self-waive"):
    change = root / "specs" / "openspec" / "changes" / "ch1"
    (change / "specs" / "cap").mkdir(parents=True)
    (change / "specs" / "cap" / "spec.md").write_text("## ADDED\n", encoding="utf-8")
    (change / ".openspec.yaml").write_text("stage: authored\n", encoding="utf-8")
    (root / "platform.yaml").write_text(
        f"project: demo\nspecs:\n  path: specs\nspec_policy:\n  enforcement: {enforcement}\n",
        encoding="utf-8",
    )
    return root


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = _program(tmp_path / "prog")
    monkeypatch.setattr(spec_cmd, "find_project_root", lambda: r)
    monkeypatch.delenv(spec_cmd.AUDIT_ROOT_ENV, raising=False)
    monkeypatch.setenv("OTAMAN_AGENT", "demo-agent")
    monkeypatch.delenv("OTAMAN_HUMAN", raising=False)
    return r


def _gate(at, *extra):
    return spec_cmd.cmd_spec(["gate", "ch1", "--at", at, *extra])


@pytest.mark.parametrize("at", ["merge", "archive"])
def test_a_waived_act_is_recorded_once(root, at):
    assert _gate(at) == 0
    assert _gate(at, "--json") == 0  # the hooks ask again for the same act
    rows = gate_audit.read_waivers(root)
    assert rows and {(r["change"], r["action"]) for r in rows} == {("ch1", at)}
    assert len(rows) == len({r["violation"] for r in rows})
    assert f"waived {at}" in gate_audit.annotate(root, "ch1")


def test_the_hooks_copy_records_in_the_real_program(tmp_path, monkeypatch, root, capsys):
    copy = _program(tmp_path / "gate-copy")
    monkeypatch.setattr(spec_cmd, "find_project_root", lambda: copy)
    monkeypatch.setenv(spec_cmd.AUDIT_ROOT_ENV, str(root))
    assert _gate("merge", "--json") == 0
    assert json.loads(capsys.readouterr().out)["waived"] is True
    assert gate_audit.read_waivers(root) and not gate_audit.read_waivers(copy)


def test_a_wrong_audit_root_is_said_and_nothing_is_written(tmp_path, monkeypatch, root, capsys):
    monkeypatch.setenv(spec_cmd.AUDIT_ROOT_ENV, str(tmp_path / "nowhere"))
    assert _gate("merge", "--json") == 0
    out = capsys.readouterr()
    assert "NOT recorded" in out.err
    json.loads(out.out)
    assert not gate_audit.read_waivers(root) and not (tmp_path / "nowhere").exists()


def test_block_mode_and_dispatch_record_nothing_here(root):
    assert _gate("dispatch") == 0  # dispatch is recorded by `assign`, not by looking
    assert not gate_audit.read_waivers(root)
    _program_yaml = root / "platform.yaml"
    _program_yaml.write_text(
        _program_yaml.read_text().replace("self-waive", "block"), encoding="utf-8"
    )
    assert _gate("merge") == 1
    assert not gate_audit.read_waivers(root)


@pytest.fixture
def hooked(tmp_path, monkeypatch):
    """A program with a repo, and the temporary copy a hook gates."""
    program = _program(tmp_path / "demo" / "demo-meta")
    with open(program / "platform.yaml", "a", encoding="utf-8") as f:
        f.write("repos:\n- name: demo-app\n  path: ../demo-app\n  owner: app-agent\n")
    (tmp_path / "demo" / "demo-app" / ".git").mkdir(parents=True)
    other = tmp_path / "elsewhere" / "repo"
    other.mkdir(parents=True)
    (other / ".otaman").write_text("../meta\nagent: foreign-agent\n", encoding="utf-8")
    copy = _program(tmp_path / "gate-copy")
    monkeypatch.setattr(spec_cmd, "find_project_root", lambda: copy)
    monkeypatch.setenv(spec_cmd.AUDIT_ROOT_ENV, str(program))
    monkeypatch.delenv("OTAMAN_AGENT", raising=False)
    monkeypatch.delenv("OTAMAN_HUMAN", raising=False)
    monkeypatch.chdir(copy)  # where the hook starts the gate
    return program


@pytest.mark.parametrize(
    ("ran_in", "actor"),
    [
        ("demo/demo-app", "app-agent"),
        ("demo/demo-meta", "unknown"),
        ("elsewhere/repo", "unknown"),
        ("no-such-folder", "unknown"),
    ],
)
def test_the_hooks_folder_names_the_actor(tmp_path, monkeypatch, hooked, ran_in, actor):
    monkeypatch.setenv("PWD", str(tmp_path / ran_in))

    assert _gate("merge", "--json") == 0

    assert {r["actor"] for r in gate_audit.read_waivers(hooked)} == {actor}


def test_a_human_who_says_so_is_still_the_actor(tmp_path, monkeypatch, hooked):
    monkeypatch.setenv("PWD", str(tmp_path / "demo" / "demo-app"))
    monkeypatch.setenv("OTAMAN_HUMAN", "roman")

    assert _gate("merge", "--json") == 0

    assert {r["actor"] for r in gate_audit.read_waivers(hooked)} == {"roman"}
