"""The wizard prefilled its default as EDITABLE text, so piped input APPENDED.

`_ask_text` passed `default=` to `questionary.text`, which seeds the input BUFFER
with editable text. Anything typed or piped then lands after the cursor and is
appended to the default rather than replacing it.

Measured by spec-agent driving this wizard through a pty (pcod 4.4, filed
20261226T084022): an intended program name of `snaketest` produced

    project: my-programsnaketest

from `runner.py`'s `"default": "my-program"`, and Ctrl-U did not clear it. Their
conclusion was that a pty-driven wizard "is not a sound instrument" — which
blocked pcod gates 4.1-4.4, because no on-disk conclusion can be drawn from a run
whose input was not controlled.

`sys.stdin.isatty()` cannot separate the cases: a pty IS a tty, so a
non-interactive branch would not have helped the one caller that needed it.

THE ORACLE IS THE RETURNED VALUE, not the absence of a keyword. A test asserting
`default=` is not passed would pass over an implementation that prefills some
other way; these drive the adapter and assert what comes back.
"""

from __future__ import annotations

import inspect

import pytest

from otaman_cli.onboard.program_init import questions as Q

NAME_Q = {"id": "program_name", "label": "Program name", "type": "text", "default": "my-program"}


class _FakeText:
    """Stands in for `questionary.text`, recording how it was called.

    Returns what a USER TYPED. The real widget returns buffer-contents, so a
    prefilled buffer returns default+typed — which is the bug, reproduced by
    `_FakeTextPrefilling` below.
    """

    def __init__(self, typed: str):
        self.typed = typed
        self.kwargs: dict = {}
        self.label: str = ""

    def __call__(self, label, **kwargs):
        self.label = label
        self.kwargs = kwargs
        return self

    def ask(self):
        return self.typed


class _FakeTextPrefilling(_FakeText):
    """The REAL widget's behaviour when `default=` is passed: typed text is
    appended to the seeded buffer."""

    def ask(self):
        return f"{self.kwargs.get('default', '')}{self.typed}"


@pytest.fixture
def q_available(monkeypatch):
    monkeypatch.setattr(Q, "_Q_AVAILABLE", True, raising=False)


def test_typed_input_REPLACES_the_default(q_available, monkeypatch) -> None:
    """The defect, as measured: `snaketest` must not become `my-programsnaketest`."""
    fake = _FakeText("snaketest")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)

    assert Q._ask_text(dict(NAME_Q)) == "snaketest", (
        "the typed value did not replace the default — this is the append that "
        "turned snaketest into my-programsnaketest"
    )


def test_the_default_is_not_seeded_into_the_buffer(q_available, monkeypatch) -> None:
    """The mechanism. Even with a widget that APPENDS whatever it was seeded with,
    the answer must be clean — because nothing is seeded."""
    fake = _FakeTextPrefilling("snaketest")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)

    answer = Q._ask_text(dict(NAME_Q))
    assert answer == "snaketest", (
        f"a prefilling widget still produced {answer!r}. The adapter is seeding the "
        "buffer, so a pty-driven run cannot control this field."
    )
    assert "default" not in fake.kwargs, (
        f"`default=` is still passed to questionary.text: {fake.kwargs}"
    )


def test_the_default_is_still_VISIBLE(q_available, monkeypatch) -> None:
    """Removing the prefill must not remove the information. An operator who
    cannot see the default cannot press Enter for it with any confidence."""
    fake = _FakeText("")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)

    Q._ask_text(dict(NAME_Q))
    assert "my-program" in fake.label, (
        f"the default is no longer shown anywhere in the prompt: {fake.label!r}"
    )


def test_empty_input_still_yields_the_default(q_available, monkeypatch) -> None:
    """The whole point of a default. Enter on an empty buffer must give it."""
    fake = _FakeText("")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)
    assert Q._ask_text(dict(NAME_Q)) == "my-program"


def test_whitespace_only_input_yields_the_default(q_available, monkeypatch) -> None:
    fake = _FakeText("   ")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)
    assert Q._ask_text(dict(NAME_Q)) == "my-program"


def test_an_interrupt_yields_the_default_not_None(q_available, monkeypatch) -> None:
    """questionary returns None on Ctrl-C/Ctrl-D. Returning that would put None
    into the answers dict and `project: None` into platform.yaml."""
    fake = _FakeText("")
    fake.ask = lambda: None  # type: ignore[assignment]
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)
    assert Q._ask_text(dict(NAME_Q)) == "my-program"


def test_a_question_with_no_default_is_unchanged(q_available, monkeypatch) -> None:
    """Control. Most of the 33 questions have `default: ""` and must not grow a
    stray `[]` suffix in their label."""
    fake = _FakeText("value")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)

    assert Q._ask_text({"label": "Repo path", "type": "text"}) == "value"
    assert fake.label == "Repo path", f"an empty default added decoration: {fake.label!r}"


def test_the_fallback_and_the_widget_now_agree(q_available, monkeypatch) -> None:
    """The two paths disagreed, which is why only one of them was wrong.

    The non-interactive fallback always treated the default as a FALLBACK
    (`val or default`); the widget treated it as SEED TEXT. Same question, two
    contracts.
    """
    fake = _FakeText("snaketest")
    monkeypatch.setattr(Q, "questionary", type("M", (), {"text": fake})(), raising=False)
    widget_answer = Q._ask_text(dict(NAME_Q))

    monkeypatch.setattr(Q, "_Q_AVAILABLE", False, raising=False)
    monkeypatch.setattr("builtins.input", lambda _p: "snaketest")
    fallback_answer = Q._ask_text(dict(NAME_Q))

    assert widget_answer == fallback_answer == "snaketest", (
        f"widget={widget_answer!r} fallback={fallback_answer!r} — the two paths "
        "still disagree about what a default means"
    )


def test_the_adapter_does_not_reintroduce_a_prefill_keyword() -> None:
    """Identity guard. `default=` is the one keyword that seeds the buffer, and a
    future edit restoring it would pass every behavioural test above against a
    non-prefilling fake."""
    src = inspect.getsource(Q._ask_text)
    widget_call = src.split("_Q_AVAILABLE", 1)[1].split("# Non-interactive", 1)[0]
    # COMMENTS STRIPPED. The first version of this guard failed against the
    # CORRECT fix, because the explanatory comment beside it names the very
    # keyword being banned. That is the third time a comment has matched a guard
    # that greps source in this repo; stripping comments is the fix that does not
    # require policing prose forever.
    code_only = "\n".join(
        ln.split("#", 1)[0]
        for ln in widget_call.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    )
    assert "default=" not in code_only, (
        "`default=` is passed to questionary.text again — it seeds the editable "
        f"buffer and piped input will append to it. Code: {code_only}"
    )
