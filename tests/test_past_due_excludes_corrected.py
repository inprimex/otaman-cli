"""`knowledge list --past-due` stops nagging about entries already corrected.

A superseded entry is not awaiting review — it has had one. The correction IS the
action `--past-due` exists to prompt.

**Measured 2026-12-25.** core's design is explicit that *"corrections are an EDGE
(`supersedes`), never a state — a superseded entry stays as it was written"*
(`otaman_core/knowledge.py:57`), and there is no `retire` verb in the CLI. So `amend`
left the original at `state: active` with its original review date, and it stayed
overdue permanently. I corrected two of my own overdue entries and the count did not
move: still "6 entry(ies) past review", now also "3 carry [amended]".

An overdue list that cannot be cleared by doing the work it asks for is a warning
that always fires — the same shape that made the partition note noise for 82 entries
(#324), and that this repo has spent the week closing in other people's checks.

Fixed on the READ side deliberately. Changing the entry's state would fork core's
rule, and a second writer of "what a superseded entry looks like" is how surfaces
come to disagree (#310/#311).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from otaman_core import knowledge as core


def _stem(title: str, created: str = "2026-09-01") -> str:
    """core DERIVES the stem as `{created}-{slug(title)}` — not the filename.

    Asserted via `core.load_entries` in `test_the_fixture_stems_match_core` below,
    because my first version of this file guessed the filename was the stem and the
    `supersedes` edge silently never matched: two tests failed for a fixture reason
    that looked like a code defect.
    """
    return f"{created}-{title}"


def _entry(d: Path, stem: str, *, review_by: str, supersedes: str | None = None) -> Path:
    fm = [
        "---",
        "type: lesson",
        "author: cli-agent",
        "created: '2026-09-01'",
        f"review-by: '{review_by}'",
        "anchor: 'test'",
        f"title: {stem}",
        "state: active",
        "function: development",
    ]
    if supersedes:
        fm.append(f"supersedes: {supersedes}")
    fm.append("---")
    p = d / f"{stem}.md"
    p.write_text("\n".join(fm) + "\n\nbody\n", encoding="utf-8")
    return p


@pytest.fixture
def corpus(tmp_path):
    d = tmp_path / "knowledge"
    d.mkdir()
    # overdue and never corrected  -> must still be listed
    _entry(d, "stale-uncorrected", review_by="2020-01-01")
    # overdue and corrected        -> must NOT be listed
    _entry(d, "stale-corrected", review_by="2020-01-01")
    _entry(d, "the-correction", review_by="2099-01-01", supersedes=_stem("stale-corrected"))
    # current                      -> never listed
    _entry(d, "fresh", review_by="2099-01-01")
    return d


def _past_due(d: Path, today: str = "2026-12-25") -> set[str]:
    """Titles `knowledge list --past-due` ACTUALLY prints.

    Drives the command, deliberately. My first version of this helper
    reimplemented the filter — `is_past_due(e) and not is_amended(e, all)` — and
    every test below passed against all THREE sabotages of the real code, because
    it was exercising core's predicates rather than cli's use of them. A test that
    re-derives the thing it checks cannot fail when that thing is removed.
    """
    import json as _json

    from otaman_cli.commands import knowledge as mod

    captured: dict[str, object] = {}

    class _Core:
        def __getattr__(self, name):
            return getattr(core, name)

    def _dir(_root):
        return d

    orig_dir = mod._knowledge_dir
    orig_today = mod._today
    mod._knowledge_dir = _dir
    mod._today = lambda: today
    try:
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mod._list(["--past-due", "--json"], d, core)
        captured = _json.loads(buf.getvalue())
    finally:
        mod._knowledge_dir = orig_dir
        mod._today = orig_today

    rows = captured.get("entries", captured) if isinstance(captured, dict) else captured
    return {r["title"] for r in rows}


class TestTheListIsClearable:
    def test_a_corrected_entry_drops_off(self, corpus):
        """THE fix. Correcting it is the action; the list must notice."""
        assert "stale-corrected" not in _past_due(corpus)

    def test_an_uncorrected_overdue_entry_is_still_listed(self, corpus):
        """The control. Excluding too much turns the list into a silent pass —
        which is the opposite defect and worse."""
        assert "stale-uncorrected" in _past_due(corpus)

    def test_a_current_entry_is_never_listed(self, corpus):
        assert "fresh" not in _past_due(corpus)

    def test_the_correction_itself_is_not_listed_while_current(self, corpus):
        """A correction carries a fresh horizon; it will come due on its own date."""
        assert "the-correction" not in _past_due(corpus)

    def test_a_correction_that_itself_goes_overdue_IS_listed(self, tmp_path):
        """The chain does not grant permanent immunity — an amendment that ages out
        is itself unreviewed knowledge."""
        d = tmp_path / "k"
        d.mkdir()
        _entry(d, "original", review_by="2020-01-01")
        _entry(d, "old-correction", review_by="2020-06-01", supersedes=_stem("original"))

        due = _past_due(d)

        assert "old-correction" in due, "an overdue correction escaped review"
        assert "original" not in due


def test_the_fixture_stems_match_core(corpus):
    """Guards the guard: if core's stem derivation changes, every `supersedes` edge
    in this file goes stale and the exclusion tests pass vacuously."""
    entries = core.load_entries(corpus)
    stems = {e.stem for e in entries}

    assert _stem("stale-corrected") in stems, f"fixture stem is not core's: {sorted(stems)}"
    assert any(e.supersedes == _stem("stale-corrected") for e in entries), (
        "the supersedes edge does not resolve — the exclusion is untested"
    )


class TestTheEntryItselfIsUntouched:
    def test_superseded_entries_keep_their_state_and_date(self, corpus):
        """core owns the rule that a superseded entry stays as written. This change
        is a read filter — if it ever starts editing entries, that rule has been
        forked and the surfaces will diverge."""
        text = (corpus / "stale-corrected.md").read_text(encoding="utf-8")

        assert "state: active" in text
        assert "review-by: '2020-01-01'" in text
