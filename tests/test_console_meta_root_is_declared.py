"""The console's otaman folder is DECLARED by the repos' markers, not chosen by
directory sort order.

Roman's `otaman -i` rendered otaman-dev as an empty program — 0 changes, 0
agents, 0 humans — while the program had 74 active changes and a 7-agent fleet
(spec-agent 20261218T085143).

The mechanism is narrower than the report stated, and worth recording because
the report's version would have sent a fix to the wrong line:

* `_meta_dirs_of` does sort alphabetically, but its callers do NOT "take the
  first" — the candidates run a full-shape/bus gate, a stale-ancestor rule, and
  a nested-drop.
* a repo's own `platform.yaml` (otaman-deploy ships one, tracked since
  2026-10-04 — ten weeks before the decoy) is correctly dropped by the
  nested-drop, because that repo is DECLARED by the real program.
* what actually decided it is the DEDUPE: two candidates sharing a `project:`
  and a path depth were tie-broken by insertion order, which traces back to the
  alphabetical sort. The empty decoy sorted first and won, silently.

So the fix is at the tie-break, and the authority is the marker: which folder is
the program's is a declared fact. Resolution is core's `find_maestro_root`, not a
second marker parser here (shared-logic-single-home).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_cli.console.bus import _declared_meta_root, _meta_dirs_of, discover_programs

REAL = "demo-meta"
DECOY = "demo-aaa-otaman"  # sorts BEFORE demo-meta


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A program with two same-named candidates; the decoy sorts first."""
    base = tmp_path / "ws"
    demo = base / "orgs" / "acme" / "programs" / "demo"
    for meta, repos in ((REAL, "\n  - name: demo-cli\n    path: ../demo-cli"), (DECOY, " []")):
        (demo / meta / ".agents" / "bus" / "active").mkdir(parents=True)
        (demo / meta / "platform.yaml").write_text(
            f'project: demo\nversion: "1.0"\nrepos:{repos}\n', encoding="utf-8"
        )
    (demo / "demo-cli").mkdir(parents=True)
    (demo / "demo-cli" / ".otaman").write_text(
        f"# marker\notaman_root: ../{REAL}\n", encoding="utf-8"
    )
    return base


def _demo(base: Path, warnings: list[str] | None = None):
    pd = base / "orgs" / "acme" / "programs" / "demo"
    progs = discover_programs(base, cwd=pd / "demo-cli", warnings=warnings)
    return next((p for p in progs if p.name == "demo"), None)


# ---------------------------------------------------------------------------


def test_the_decoy_really_does_sort_first(tree: Path):
    """The fixture must reproduce the losing condition, or the rest proves
    nothing — a test whose decoy sorted second would pass unfixed."""
    pd = tree / "orgs" / "acme" / "programs" / "demo"

    names = [d.name for d in _meta_dirs_of(pd)]

    assert names.index(DECOY) < names.index(REAL), "fixture does not reproduce the tie"


def test_the_declared_marker_wins_the_tie(tree: Path, monkeypatch: pytest.MonkeyPatch):
    """The declared root beats directory order.

    `_declared_meta_root` is stubbed rather than driven through core's resolver,
    because this suite cannot exercise that path: conftest's OTAMAN_TEST_MODE
    sentinel makes core REFUSE non-tmp roots, while production's marker check
    refuses roots outside $HOME — a fixture cannot satisfy both at once. The
    resolver is core's contract and core tests it; what is mine is the tie-break,
    and that is what this drives.

    Verified end-to-end by hand against a $HOME-resident fixture outside pytest:
    the decoy sorted first, the markers declared `demo-meta`, and `demo-meta` was
    chosen with the override named.
    """
    import otaman_cli.console.bus as B

    pd = tree / "orgs" / "acme" / "programs" / "demo"
    monkeypatch.setattr(B, "_declared_meta_root", lambda program_dir: pd / REAL)

    chosen = _demo(tree)

    assert chosen is not None
    assert chosen.root.name == REAL, (
        f"chose {chosen.root.name} — directory order beat the repos' declaration"
    )


def test_the_override_is_named_never_silent(tree: Path, monkeypatch: pytest.MonkeyPatch):
    """Roman had no way to tell a different folder had been chosen. An override
    that corrects the answer silently leaves the next person equally blind."""
    import otaman_cli.console.bus as B

    pd = tree / "orgs" / "acme" / "programs" / "demo"
    monkeypatch.setattr(B, "_declared_meta_root", lambda program_dir: pd / REAL)

    warnings: list[str] = []
    _demo(tree, warnings)

    override = [w for w in warnings if "declare it" in w]
    assert override, f"the override was silent; warnings were {warnings}"
    assert REAL in override[0] and DECOY in override[0], "both folders must be named"


def test_an_ambiguous_tie_with_no_marker_is_reported(tree: Path):
    """Markers absent or disagreeing: the depth/sort answer stands, but the
    ambiguity is stated. Resolving it silently is the defect; so is pretending
    there is no tie."""
    pd = tree / "orgs" / "acme" / "programs" / "demo"
    (pd / "demo-cli" / ".otaman").unlink()

    warnings: list[str] = []
    chosen = _demo(tree, warnings)

    assert chosen is not None
    ambiguous = [w for w in warnings if "no agreed" in w]
    assert ambiguous, f"an unresolvable tie was not reported; warnings were {warnings}"
    assert "directory order" in ambiguous[0]


def test_disagreeing_markers_do_not_pick_a_winner(tree: Path, monkeypatch: pytest.MonkeyPatch):
    """Two repos naming different folders is its own defect; choosing between
    them would hide it. Core's resolver is stubbed per-repo (see above for why)."""
    import otaman_core._resolve as CR

    pd = tree / "orgs" / "acme" / "programs" / "demo"
    (pd / "demo-other").mkdir()
    (pd / "demo-other" / ".otaman").write_text("# marker\n", encoding="utf-8")

    monkeypatch.setattr(
        CR, "find_maestro_root", lambda start=None: pd / (REAL if "cli" in str(start) else DECOY)
    )

    assert _declared_meta_root(pd) is None, "a winner was picked from disagreeing markers"


def test_unanimous_markers_resolve(tree: Path, monkeypatch: pytest.MonkeyPatch):
    import otaman_core._resolve as CR

    pd = tree / "orgs" / "acme" / "programs" / "demo"
    monkeypatch.setattr(CR, "find_maestro_root", lambda start=None: pd / REAL)

    assert _declared_meta_root(pd) == (pd / REAL).resolve()


def test_a_single_candidate_needs_no_marker_and_warns_about_nothing(tree: Path):
    """The common case must stay quiet — a warning on every healthy program is
    how operators learn to ignore them."""
    pd = tree / "orgs" / "acme" / "programs" / "demo"
    import shutil

    shutil.rmtree(pd / DECOY)

    warnings: list[str] = []
    chosen = _demo(tree, warnings)

    assert chosen is not None and chosen.root.name == REAL
    assert warnings == []


def test_the_resolver_is_cores_not_a_second_marker_parser():
    """shared-logic-single-home: this asks core, so the marker's security checks
    (a root outside $HOME is rejected) apply without being restated."""
    import inspect

    src = inspect.getsource(_declared_meta_root)

    assert "find_maestro_root" in src
    assert "parse_marker_fields" not in src, "a second marker parser appeared"
    assert "otaman_root" not in src.split('"""')[2], "the field name is restated in code"


def test_the_header_names_the_resolved_folder():
    """Two folders can carry one `project:`, so the project name alone cannot
    tell an operator which was chosen — the header read identically either way."""
    import inspect

    from otaman_cli.console import app

    src = inspect.getsource(app)
    assert "program: {self.program.name} " in src
    assert "[{self.program.root.name}]" in src
