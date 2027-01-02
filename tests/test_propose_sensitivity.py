"""proposal-sensitivity-class 1.2: `otaman propose --sensitivity`, and where it shows.

Real `otaman propose`, real core, real approve and console readers, in a
throwaway program. Only the human's confirmation is answered by the test.
"""

from __future__ import annotations

import sys

import pytest

from otaman_cli.commands.approve import cmd_approve
from otaman_cli.commands.propose_team import cmd_propose
from otaman_cli.console.bus import Program, gate_record, list_human_queue
from otaman_cli.hitl import adapters

pytest.importorskip("otaman_core.sensitivity")

GATES = "clearances:\n  cofounder-agent: [cofounder-only]\n  x-agent: [legal]\n"


@pytest.fixture
def root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    meta = tmp_path / "meta"
    (meta / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (meta / "platform.yaml").write_text(
        "project: t\nversion: '1.0'\nrepos:\n  - {name: repo-a, path: ../repo-a, owner: a}\n",
        "utf-8",
    )
    (meta / "verification-gates.yaml").write_text(GATES, "utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OTAMAN_ROOT", str(meta))
    monkeypatch.setenv("OTAMAN_AGENT", "someone")
    monkeypatch.setenv("OTAMAN_TEST_MODE", "1")
    monkeypatch.chdir(meta)
    # The critique request is plugin's; these tests are about the filing.
    monkeypatch.setitem(sys.modules, "otaman_plugin.spec_critique_dispatch", None)
    return meta


def requests(root):
    active = root / ".agents" / "bus" / "active"
    return sorted(
        p for p in active.glob("*.md") if "\ntype: spec-change-request\n" in p.read_text("utf-8")
    )


def propose(*extra, title="paging"):
    args = [title, "--routing", "repo-a.", "--evidence-level", "measured"]
    for section in ("problem", "evidence", "impact", "direction", "scope", "workaround"):
        args += [f"--{section}", "measured."]
    return cmd_propose([*args, *extra])


def filed(root, *extra, title="paging"):
    before = set(requests(root))
    assert propose(*extra, title=title) == 0
    (path,) = set(requests(root)) - before
    return path


def front(path):
    return path.read_text("utf-8").split("---")[1]


def answer(monkeypatch, approved: bool):
    asked: list[str] = []

    def confirm(description, **_):
        asked.append(description)
        return adapters.ConfirmationResult(approved=approved, adapter="test")

    monkeypatch.setattr(adapters, "confirm_human_decision", confirm)
    return asked


def row(root):
    program = Program(name="demo", root=root)
    (found,) = (r for r in list_human_queue(program) if r.msg_type == "spec-change-request")
    return found.gate_suffix, "\n".join(gate_record(program, found))


def test_the_class_is_written_and_shown(root, capsys):
    path = filed(root, "--sensitivity", "cofounder-only")

    assert "\nsensitivity: cofounder-only\n" in front(path)
    suffix, record = row(root)
    assert "sensitivity: cofounder-only" in suffix
    assert "sensitivity: cofounder-only" in record
    capsys.readouterr()
    for verb in (["show", path.stem], ["list"]):
        assert cmd_approve(verb) == 0
        assert "sensitivity: cofounder-only" in capsys.readouterr().out


def test_no_class_writes_no_field_and_shows_nothing(root):
    path = filed(root)

    assert "sensitivity" not in front(path)
    suffix, record = row(root)
    assert "sensitivity" not in suffix + record


@pytest.mark.parametrize(
    "extra",
    [
        ["--sensitivity", "cofounder"],
        ["--sensitivity"],
        ["--sensitivity", "legal", "--sensitivity", "legal"],
        ["--drop-sensitivity"],
    ],
)
def test_a_refusal_files_nothing(root, extra, capsys):
    assert propose(*extra) == 2

    assert requests(root) == []
    assert "Nothing was proposed" in capsys.readouterr().out


def test_the_refusal_names_the_declared_classes(root, capsys):
    propose("--sensitivity", "cofounder")

    assert "cofounder-only, legal" in capsys.readouterr().out


def test_a_revision_inherits_the_class(root, capsys):
    first = filed(root, "--sensitivity", "cofounder-only")
    capsys.readouterr()

    second = filed(root, "--revises", first.stem, title="paging again")

    assert "\nsensitivity: cofounder-only\n" in front(second)
    assert "inherited from" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [["--sensitivity", "legal"], ["--drop-sensitivity"]])
def test_an_agent_cannot_change_or_drop_it(root, extra):
    first = filed(root, "--sensitivity", "cofounder-only")

    assert propose("--revises", first.stem, *extra, title="again") == 2

    assert requests(root) == [first]


@pytest.mark.parametrize(
    "extra, written",
    [(["--sensitivity", "legal"], "legal"), (["--drop-sensitivity"], None)],
)
def test_human_changes_or_drops_it_after_confirming(root, monkeypatch, extra, written):
    monkeypatch.setenv("OTAMAN_AGENT", "human")
    first = filed(root, "--sensitivity", "cofounder-only")
    asked = answer(monkeypatch, True)

    second = filed(root, "--revises", first.stem, *extra, title="again")

    assert len(asked) == 1 and "cofounder-only" in asked[0]
    if written:
        assert f"\nsensitivity: {written}\n" in front(second)
    else:
        assert "sensitivity" not in front(second)


def test_unconfirmed_files_nothing(root, monkeypatch):
    monkeypatch.setenv("OTAMAN_AGENT", "human")
    first = filed(root, "--sensitivity", "cofounder-only")
    answer(monkeypatch, False)

    assert propose("--revises", first.stem, "--drop-sensitivity", title="again") == 1

    assert requests(root) == [first]


def test_human_still_cannot_revise_an_agents_request(root, monkeypatch):
    """Gate 1.10: a request only revises one of the same proposer."""
    first = filed(root, "--sensitivity", "cofounder-only")
    monkeypatch.setenv("OTAMAN_AGENT", "human")

    assert propose("--revises", first.stem, "--drop-sensitivity", title="again") == 2

    assert requests(root) == [first]


def test_a_class_that_cannot_be_read_says_unknown(root):
    path = filed(root, "--sensitivity", "legal")
    text = path.read_text("utf-8").replace("sensitivity: legal", "sensitivity: [a, b]")
    path.write_text(text, "utf-8")

    suffix, record = row(root)

    assert "sensitivity unknown" in suffix
    assert "sensitivity unknown" in record


def test_a_core_without_the_module(root, monkeypatch, capsys):
    import otaman_core

    first = filed(root, "--sensitivity", "legal")
    monkeypatch.setitem(sys.modules, "otaman_core.sensitivity", None)
    monkeypatch.delattr(otaman_core, "sensitivity", raising=False)

    assert propose("--sensitivity", "legal", title="b") == 2
    assert propose("--revises", first.stem, title="c") == 2
    assert requests(root) == [first]
    assert "sensitivity unknown" in row(root)[0]
    assert propose(title="plain") == 0
