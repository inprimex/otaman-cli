"""`knowledge list` said "7 past review"; `--past-due` said none. Same corpus.

plugin-agent measured the split one minute apart (20261227T101611):

    $ otaman knowledge list
          7 entry(ies) past review — correct or retire, never silently trust.

    $ otaman knowledge list --past-due
      [+] No entries match state active (default) and past review, excluding
          corrected — 172 recorded in total.

They then enumerated all seven by hand against the vault: every one carried
`superseded_by`. So the FILTER was right and the COUNT was the misleading
surface — it pointed readers at work that does not exist.

The cause is one idea computed in four places. `--past-due` filters on
`is_past_due AND NOT is_amended` (a superseded entry has HAD its review — the
correction is the action the flag asks for, and there is no `retire` verb, so an
amended entry stays `active` with its original review date forever). The footer
counted `is_past_due` alone; so did the per-row `review overdue` flag and
`knowledge show`'s `(OVERDUE)` marker. Only the first was reported.

`--json` deliberately keeps emitting `amended` and `past_due` as INDEPENDENT raw
facts: a machine consumer composes them itself, and collapsing them there would
remove information rather than a contradiction.

The oracle is AGREEMENT BETWEEN SURFACES on a corpus where the two predicates
differ, not any single surface's number. A fixture where nothing is amended
cannot tell the right answer from the wrong one.
"""

from __future__ import annotations

import json

import pytest
from otaman_core import knowledge as core

PAST = "2020-01-01"
FUTURE = "2099-01-01"


def _entry(**kw):
    base = dict(
        type=core.KIND_LESSON,
        author="cli-agent",
        created="2019-01-01",
        review_by=FUTURE,
        anchor="src/x.py:1",
        title="A fact",
        body="Body.",
    )
    base.update(kw)
    return core.KnowledgeEntry(**base)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """Three entries where the two predicates genuinely disagree:

    stale      past review, NOT corrected   -> real work, must be counted
    corrected  past review, superseded      -> had its review, must NOT be counted
    fresh      not past review              -> control for the counter itself
    """
    root = tmp_path / "meta"
    vault_dir = root / ".agents" / "knowledge"
    vault_dir.mkdir(parents=True)
    root.joinpath("platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )

    core.write_entry(vault_dir, _entry(title="Stale fact", review_by=PAST))
    core.write_entry(vault_dir, _entry(title="Corrected fact", review_by=PAST))
    core.write_entry(vault_dir, _entry(title="Fresh fact", review_by=FUTURE))

    stems = {e.title: e.stem for e in core.load_entries(vault_dir)}
    # The correction, which supersedes "Corrected fact" — the edge `amend` writes.
    core.write_entry(
        vault_dir,
        _entry(
            title="The correction",
            review_by=FUTURE,
            # A STRING, not a list: `is_amended` compares `e.supersedes ==
            # entry.stem`, and a one-element list silently matches nothing. The
            # fixture control below is what caught that.
            supersedes=stems["Corrected fact"],
        ),
    )

    monkeypatch.setattr("otaman_cli.commands.knowledge.find_project_root", lambda: root)
    return root, vault_dir, stems


def _list(argv, capsys):
    from otaman_cli.commands.knowledge import cmd_knowledge

    rc = cmd_knowledge(["list", *argv])
    return rc, capsys.readouterr().out


def test_the_fixture_makes_the_two_predicates_disagree(vault, capsys) -> None:
    """Control. Both must be past review and exactly one corrected, or the
    assertions below cannot distinguish the filter from the count."""
    _root, vault_dir, _stems = vault
    entries = core.load_entries(vault_dir)
    today = "2026-12-27"
    past = {e.title for e in entries if core.is_past_due(e, today)}
    amended = {e.title for e in entries if core.is_amended(e, entries)}
    assert past == {"Stale fact", "Corrected fact"}, f"past-due set is wrong: {past}"
    assert amended == {"Corrected fact"}, f"amended set is wrong: {amended}"


def test_the_footer_counts_only_entries_that_still_need_work(vault, capsys) -> None:
    """The reported defect. The count must match `--past-due`'s filter."""
    rc, out = _list([], capsys)
    assert rc == 0, out
    assert "1 entry(ies) past review" in out, (
        "the footer does not count exactly the one entry that still needs a "
        f"review. A corrected entry has HAD its review. Got:\n{out}"
    )
    assert "2 entry(ies) past review" not in out, (
        "the footer still counts a superseded entry as awaiting review — it points "
        "the reader at work that does not exist, which is what made the real "
        "footer say 7 while --past-due said none"
    )


def test_the_footer_and_the_filter_report_the_same_population(vault, capsys) -> None:
    """Stated as the invariant rather than as two numbers, so a future change that
    moves one surface has to move the other."""
    _rc, plain = _list([], capsys)
    _rc2, filtered = _list(["--past-due"], capsys)

    assert "Stale fact" in filtered, f"--past-due dropped the real one:\n{filtered}"
    assert "Corrected fact" not in filtered, f"--past-due included a corrected entry:\n{filtered}"
    # The footer's number and the filter's row count must be the same population.
    shown = sum(1 for line in filtered.splitlines() if "Stale fact" in line)
    assert f"{shown} entry(ies) past review" in plain, (
        f"the footer count and the --past-due listing disagree.\n"
        f"footer view:\n{plain}\nfiltered view:\n{filtered}"
    )


def test_a_corrected_entry_is_not_flagged_overdue_on_its_row(vault, capsys) -> None:
    """The third surface, which was NOT in the report. The row flag used the bare
    predicate too, so a corrected entry rendered `review overdue` right beside the
    `[amended]` flag saying it had already been corrected."""
    _rc, out = _list([], capsys)
    rows = out.splitlines()
    for i, line in enumerate(rows):
        if "Corrected fact" in line:
            nearby = "\n".join(rows[i : i + 2])
            assert "review overdue" not in nearby, (
                f"a superseded entry is flagged overdue on its own row:\n{nearby}"
            )
            break
    else:
        pytest.fail(f"the corrected entry was not rendered at all:\n{out}")


def test_show_does_not_mark_a_corrected_entry_OVERDUE(vault, capsys) -> None:
    """The fourth surface. `show` renders the forward edge to the correction a few
    lines below, so `(OVERDUE)` there contradicts what the reader is about to
    see."""
    from otaman_cli.commands.knowledge import cmd_knowledge

    assert cmd_knowledge(["show", "Corrected fact"]) == 0
    out = capsys.readouterr().out
    assert "(OVERDUE)" not in out, (
        f"`show` marks a superseded entry OVERDUE while also displaying its correction:\n{out}"
    )

    assert cmd_knowledge(["show", "Stale fact"]) == 0
    stale = capsys.readouterr().out
    assert "(OVERDUE)" in stale, (
        f"`show` no longer marks a genuinely overdue entry — the fix removed the "
        f"signal instead of correcting it:\n{stale}"
    )


def test_json_still_exposes_both_raw_facts_separately(vault, capsys) -> None:
    """A machine surface composes the predicates itself. Collapsing them there
    would remove information rather than a contradiction — so this asserts the
    fix did NOT spread to the one place the split is correct."""
    _rc, out = _list(["--json"], capsys)
    rows = {r["title"]: r for r in json.loads(out)}
    corrected = rows["Corrected fact"]
    assert corrected["past_due"] is True, "the raw past_due fact was collapsed away"
    assert corrected["amended"] is True, "the raw amended fact is missing"
