"""The partition note says what is UNCERTAIN, not that something went wrong.

bridge-agent 20261223T141001. Both no-map branches of `_resolve_function` ended:

    declare program.processes.knowledge.partitions to scope this properly

which is wrong twice over, and it cost a real round trip:

1. **It asserts the filing was improper.** For a development-function agent writing
   development knowledge — bridge, core, cli, runner, fswatch, web, adapters,
   router, plugin and deploy all are — `development` is the CORRECT destination and
   stays correct after a map is declared. The note could not tell that case from a
   real misfiling but was worded as though it could.

2. **It fired on 100% of adds, naming a remedy most readers cannot apply**
   (`program` is a guarded structural key). 82 entries went by with everyone seeing
   it and nobody acting. The one agent who finally chased it reasoned from the note
   to "the taxonomy is broken", measured 75/82 under `development` as 75
   misfilings, sent plugin-agent a task-assignment to declare the map, and had to
   retract after plugin-agent refused and a decision-required had reached Roman.

The announcement itself was right and stays — the docstring's reason is sound: "a
wrong partition is a misfiling that looks like a filing". What changes is that it
states uncertainty, names `--function` (already supported, never mentioned), and
names the vocabulary — which is what stops the next agent proposing program-specific
function names, the exact wrong turn taken here.

This is the inverse of the silent-check defects fixed elsewhere today: not a check
that stays quiet, but one that asserts a defect on every run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from otaman_core import knowledge as core

from otaman_cli.commands.knowledge import _resolve_function


def _program(tmp_path: Path, body: str) -> Path:
    (tmp_path / "platform.yaml").write_text(body, encoding="utf-8")
    return tmp_path


_NO_MAP = "project: d\nversion: '1.0'\n"
_MAP_WITHOUT_ME = (
    "project: d\nversion: '1.0'\nprogram:\n  processes:\n    knowledge:\n"
    "      partitions:\n        quality: qa-agent\n"
)


@pytest.mark.parametrize("body", [_NO_MAP, _MAP_WITHOUT_ME], ids=["no-map", "map-without-me"])
class TestTheNoteDoesNotAssertAMisfiling:
    def test_it_does_not_claim_the_filing_was_improper(self, tmp_path, body):
        """THE defect. 'to scope this properly' told every reader that what just
        happened was wrong."""
        _, note = _resolve_function(_program(tmp_path, body), core, None)

        assert "properly" not in note, f"the note still asserts impropriety: {note}"

    def test_it_says_the_default_is_correct_for_development_knowledge(self, tmp_path, body):
        _, note = _resolve_function(_program(tmp_path, body), core, None)

        assert "Correct for development-function knowledge" in note

    def test_it_names_the_action_that_exists(self, tmp_path, body):
        """`--function` is supported and the old note never mentioned it. That was
        the actionable gap — everything it DID name was unactionable."""
        _, note = _resolve_function(_program(tmp_path, body), core, None)

        assert "--function" in note

    def test_it_names_the_vocabulary_from_cores_constant(self, tmp_path, body):
        """Every non-development function, read from `core.FUNCTIONS` rather than a
        local list — the vocabulary is canon and a second copy here would drift."""
        _, note = _resolve_function(_program(tmp_path, body), core, None)

        for fn in core.FUNCTIONS:
            if fn == core.FUNCTION_DEVELOPMENT:
                continue
            assert fn in note, f"{fn} is missing — an agent cannot choose what it cannot see"

    def test_it_still_announces_rather_than_falling_silent(self, tmp_path, body):
        """The part that was RIGHT. Silence would be worse: a wrong partition is a
        misfiling that looks like a filing."""
        function, note = _resolve_function(_program(tmp_path, body), core, None)

        assert note, "the note went silent"
        assert function == core.FUNCTION_DEVELOPMENT


class TestTheExplicitPathIsUnchanged:
    def test_an_explicit_function_returns_no_note(self, tmp_path):
        """An operator who said what they meant gets no commentary."""
        function, note = _resolve_function(_program(tmp_path, _NO_MAP), core, "quality")

        assert function == "quality"
        assert note == ""

    def test_an_owned_partition_returns_no_note(self, tmp_path, monkeypatch):
        """The derived path: when ownership answers the question, there is nothing
        uncertain to report."""
        from otaman_cli.commands import knowledge as mod

        monkeypatch.setattr(
            "otaman_cli.identity.resolve_agent_identity", lambda *a, **k: "qa-agent"
        )
        body = (
            "project: d\nversion: '1.0'\nprogram:\n  processes:\n    knowledge:\n"
            "      partitions:\n        quality: qa-agent\n"
        )

        function, note = mod._resolve_function(_program(tmp_path, body), core, None)

        assert function == "quality"
        assert note == ""
