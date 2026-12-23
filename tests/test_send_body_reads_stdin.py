"""`otaman send --body -` reads stdin, like `otaman knowledge add --body -`.

bridge-agent 20261223T132203. The two sibling verbs disagreed on the same flag:

    otaman knowledge add --help   ->  --body BODY   the fact itself; '-' reads stdin
    otaman send --help            ->  --body BODY   (no stdin convention)

So a heredoc body delivered a message whose entire text was a single hyphen, with
`[+] Sent: <stem>` and exit 0. Live instance:
`20261223T125129-bridge-agent-to-plugin-agent-declare-program-processes-knowledge-part`
— the recipient replied that they could not act and had to guess at the cause,
assuming an apostrophe had broken the sender's quoting. A round trip and a
misdiagnosis for a message that reported success.

bridge-agent ranked three fixes and this is their first: stdin support rather than a
refusal, because it removes the CLASS. A heredoc is the natural form for anything
longer than a sentence — which most task-assignments are — and an operator who
learned `-` from `knowledge add` is not wrong about otaman, only about which verb
they are standing in. Refusing would have made the two verbs disagree in a new way.
"""

from __future__ import annotations

import io

import pytest


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "registry").mkdir(parents=True)
    (root / "platform.yaml").write_text("project: t\nversion: '1.0'\nrepos: []\n", encoding="utf-8")
    (root / ".agents" / "registry" / "agents.yaml").write_text(
        "agents:\n  cli-agent:\n    repo: r\n  core-agent:\n    repo: c\n", encoding="utf-8"
    )
    from otaman_cli.commands import bus_messaging as mod

    monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    return root


def _bodies(root):
    return [
        p.read_text(encoding="utf-8") for p in (root / ".agents" / "bus" / "active").glob("*.md")
    ]


class TestTheHyphenReadsStdin:
    def test_a_heredoc_body_is_delivered(self, program, monkeypatch):
        """THE defect: this delivered a single literal hyphen, exit 0."""
        from otaman_cli.commands.bus_messaging import cmd_send

        text = "## Section\n\nSeveral hundred words would go here.\n"
        monkeypatch.setattr("sys.stdin", io.StringIO(text))

        rc = cmd_send(["core-agent", "--subject", "s", "--body", "-"])

        assert rc == 0, "the send failed"
        written = "\n".join(_bodies(program))
        assert "Several hundred words would go here." in written, (
            f"stdin was not read; the body was delivered as-is:\n{written[-300:]}"
        )

    def test_the_literal_hyphen_is_not_the_body(self, program, monkeypatch):
        """The precise regression. A body of exactly '-' is never intentional, and
        it is what the recipient actually received."""
        from otaman_cli.commands.bus_messaging import cmd_send

        monkeypatch.setattr("sys.stdin", io.StringIO("real content\n"))

        cmd_send(["core-agent", "--subject", "s", "--body", "-"])

        for body in _bodies(program):
            after_fm = body.split("---", 2)[-1]
            assert after_fm.strip() != "-", "the body is still a literal hyphen"

    def test_an_empty_stdin_is_refused_not_sent(self, program, monkeypatch, capsys):
        """`--body -` with nothing piped must not deliver an empty message — the
        same silent-delivery shape one step over."""
        from otaman_cli.commands.bus_messaging import cmd_send

        monkeypatch.setattr("sys.stdin", io.StringIO(""))

        rc = cmd_send(["core-agent", "--subject", "s", "--body", "-"])

        assert rc == 2, "an empty piped body was accepted"
        assert _bodies(program) == [], "a message was written anyway"
        assert "--body" in capsys.readouterr().out

    def test_a_normal_body_still_works(self, program):
        """The control. Reading stdin must not become unconditional — a literal
        body is the common case and must not block waiting on a pipe."""
        from otaman_cli.commands.bus_messaging import cmd_send

        rc = cmd_send(["core-agent", "--subject", "s", "--body", "an ordinary body"])

        assert rc == 0
        assert any("an ordinary body" in b for b in _bodies(program))

    def test_a_body_containing_a_hyphen_is_untouched(self, program):
        """Only a body of EXACTLY '-' is the stdin sentinel, matching
        `knowledge add`'s `if body == "-"`. A body that merely contains one is
        content."""
        from otaman_cli.commands.bus_messaging import cmd_send

        rc = cmd_send(["core-agent", "--subject", "s", "--body", "a - b"])

        assert rc == 0
        assert any("a - b" in b for b in _bodies(program))


def test_the_two_sibling_verbs_agree_on_the_sentinel():
    """The seam. `knowledge add` and `send` must test the same sentinel the same
    way, or they disagree again on the next edit — which is the whole defect.
    Asserted against both sources rather than a local copy of the convention.
    """
    import inspect

    from otaman_cli.commands import bus_messaging, knowledge

    send_src = inspect.getsource(bus_messaging.cmd_send)
    know_src = inspect.getsource(knowledge)

    assert 'ns.body == "-"' in send_src, "send lost the stdin sentinel"
    assert 'body == "-"' in know_src, "knowledge add lost the stdin sentinel"
