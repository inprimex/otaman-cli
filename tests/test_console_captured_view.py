"""captured-items 1.3 — the Captured screen, its keys, and Home's count line.

Design D5 fixes the placement and the task fixes the test standard:

    "Captured view is its own screen, NOT part of the artifact tree (parked items
     are pre-artifact) and NOT the assigned-tasks list."
    "All keys pilot.press covered per the D3 keyboard contract."

Its own screen is not a layout preference. Putting a parked item in the artifact
tree would claim it had been decided about, and putting it in the assigned-tasks
list would claim it had been assigned; both are things a captured item explicitly
is not.

Every advertised key is pressed here through a real pilot, because an advertised
key that does nothing is the console's version of a flag the parser ignores —
and this repo has shipped that four times.
"""

from __future__ import annotations

import asyncio
import importlib.util

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("yaml")

from otaman_cli.captured import CapturedItem, CapturedStatus, write_item  # noqa: E402
from otaman_cli.console import bus  # noqa: E402

_HAS_TEXTUAL = importlib.util.find_spec("textual") is not None
pytestmark = pytest.mark.skipif(not _HAS_TEXTUAL, reason="needs textual")

BASE = {"created": "2026-12-25T16:30:00Z", "created_by": "roman"}


@pytest.fixture
def program(tmp_path):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    root.joinpath("platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n"
        "human-roster:\n  - name: roman\n    roles: [approver]\n",
        encoding="utf-8",
    )
    write_item(
        root,
        CapturedItem(
            id="20261225T163000-an-idea", kind="idea", title="an idea worth parking", **BASE
        ),
    )
    write_item(
        root,
        CapturedItem(
            id="20261225T163001-resume-dfs",
            kind="suspend-ref",
            title="resume dfs 2.1",
            ref={"agent": "cli-agent", "change": "destructive-flag-safety", "task": "2.1"},
            **BASE,
        ),
    )
    return bus.Program(name="demo", root=root)


def _run(coro) -> None:
    asyncio.run(coro())


# ------------------------------------------------------------ the screen


def test_the_screen_lists_both_kinds(program) -> None:
    from textual.widgets import ListView

    from otaman_cli.console.app import CapturedScreen, OtamanConsole

    async def go():
        app = OtamanConsole([program], search_root=program.root)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.push_screen(CapturedScreen(program))
            await pilot.pause()
            rows = app.screen.query_one("#captured-list", ListView)
            labels = [str(c.item.title) for c in rows.children if hasattr(c, "item")]
            assert "an idea worth parking" in labels
            assert "resume dfs 2.1" in labels
            await app.action_quit()

    _run(go)


def test_the_detail_panel_names_the_ref(program) -> None:
    """A suspend-ref's whole value is the task it points at."""
    from otaman_cli.console.app import CapturedScreen, OtamanConsole

    async def go():
        app = OtamanConsole([program], search_root=program.root)
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = CapturedScreen(program)
            app.push_screen(screen)
            await pilot.pause()
            from otaman_cli.captured import list_items

            ref = [i for i in list_items(program.root) if i.ref is not None][0]
            screen._show_detail(ref)
            await pilot.pause()
            from textual.widgets import Static

            text = str(screen.query_one("#captured-detail", Static).render())
            assert "destructive-flag-safety" in text and "2.1" in text
            assert "pre-artifact" in text, "the panel does not say what a parked item is"
            await app.action_quit()

    _run(go)


def test_an_empty_store_says_how_to_capture(tmp_path) -> None:
    """Nothing parked is a normal state, and the empty row names the verb."""
    from textual.widgets import ListView

    from otaman_cli.console.app import CapturedScreen, OtamanConsole

    root = tmp_path / "meta"
    (root / ".agents").mkdir(parents=True)
    root.joinpath("platform.yaml").write_text("project: d\nrepos: []\n", encoding="utf-8")
    empty = bus.Program(name="d", root=root)

    async def go():
        app = OtamanConsole([empty], search_root=root)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.push_screen(CapturedScreen(empty))
            await pilot.pause()
            rows = app.screen.query_one("#captured-list", ListView)
            assert any("otaman capture" in str(c.children[0].render()) for c in rows.children)
            await app.action_quit()

    _run(go)


# ------------------------------------------------------- every advertised key


@pytest.mark.parametrize("key", ["r", "u", "v", "x", "escape"])
def test_every_advertised_key_is_pressable(program, key: str) -> None:
    """The D3 keyboard contract: an advertised key that does nothing is the
    console's version of a flag the parser silently ignores."""
    from otaman_cli.console.app import CapturedScreen, OtamanConsole

    async def go():
        app = OtamanConsole([program], search_root=program.root)
        async with app.run_test() as pilot:
            await pilot.pause()
            app.push_screen(CapturedScreen(program))
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
            await app.action_quit()

    _run(go)


def test_every_binding_has_an_action_method() -> None:
    """A Binding naming an action that does not exist fails only when pressed."""
    from otaman_cli.console.app import CapturedScreen

    for b in CapturedScreen.BINDINGS:
        action = b.action
        if action.startswith("app."):
            continue
        assert hasattr(CapturedScreen, f"action_{action}"), (
            f"key {b.key!r} advertises {action!r} and CapturedScreen has no action_{action}"
        )


def test_the_banner_advertises_the_keys_it_binds() -> None:
    """The hints and the bindings must not drift — Roman found `:a` only via a
    header hint, and a key bound but unadvertised is the inverse failure."""
    import inspect

    from otaman_cli.console.app import CapturedScreen

    src = inspect.getsource(CapturedScreen.compose)
    for key in ("u resume", "v convert", "x drop", "r refresh", "esc back"):
        assert key in src, f"the banner does not advertise {key!r}"


# ------------------------------------------------------------- Home's line


def test_home_counts_only_PARKED_items(program) -> None:
    """Resumed, converted and dropped are decided about; padding the number with
    them would break the one thing it claims — "still waiting"."""
    from otaman_cli.console.home import build_home_summary

    assert build_home_summary(program).captured_parked == 2

    write_item(
        program.root,
        CapturedItem(
            id="20261225T163002-done",
            kind="idea",
            title="done",
            status=CapturedStatus.DROPPED,
            note="no",
            **BASE,
        ),
    )
    assert build_home_summary(program).captured_parked == 2, "a dropped item was counted"


def test_home_shows_the_count_with_its_door(program) -> None:
    """D5 wants the line; the `:a` lesson wants the key beside it.

    "A count that tells you how many are waiting and not how to see them is the
    number without the door."
    """
    from otaman_cli.console.app import HomeScreen
    from otaman_cli.console.home import build_home_summary

    body = HomeScreen._body_text(build_home_summary(program))
    assert "2 captured, parked" in body, body
    assert "(c to open)" in body, "the count does not name the key that opens it"


def test_home_omits_the_line_when_nothing_is_parked(tmp_path) -> None:
    """A zero row on a glance screen is noise; absence is the honest rendering."""
    from otaman_cli.console.app import HomeScreen
    from otaman_cli.console.home import build_home_summary

    root = tmp_path / "meta"
    (root / ".agents").mkdir(parents=True)
    root.joinpath("platform.yaml").write_text("project: d\nrepos: []\n", encoding="utf-8")
    body = HomeScreen._body_text(build_home_summary(bus.Program(name="d", root=root)))
    assert "captured" not in body


def test_home_survives_an_unreadable_store(program) -> None:
    """Home degrades; the Captured screen is where the failure is explained.

    One bad file must not blank the operator's whole glance screen.
    """
    from otaman_cli.captured import captured_dir
    from otaman_cli.console.home import build_home_summary

    (captured_dir(program.root) / "20261225T170000-broken.yaml").write_text(
        "kind: idea\n", encoding="utf-8"
    )
    assert build_home_summary(program).captured_parked == 0


def test_home_binds_c_to_the_captured_screen() -> None:
    from otaman_cli.console.app import HomeScreen

    assert any(b.key == "c" and b.action == "captured" for b in HomeScreen.BINDINGS)
    assert hasattr(HomeScreen, "action_captured")


def test_c_is_a_HIDDEN_door_not_a_new_strip_entry() -> None:
    """The surface budget says the strip SHALL be Home/Artifacts/Messages/Setup.

    Roman named the eight-door strip as the thing that had not shrunk, so a new
    advertised door would undo a reduction a human asked for by name. D5 asks for
    a "first-letter jump key per the keyboard contract", and that contract is
    explicit: a hidden alias still dispatches and still gets its pilot test, it is
    simply not in the strip. Home's count line is the discoverability D5 specifies.
    """
    from otaman_cli.console.app import HomeScreen

    c = next(b for b in HomeScreen.BINDINGS if b.key == "c")
    assert getattr(c, "show", True) is False, (
        "`c` is advertised in the strip, which expands a surface budget Roman "
        "explicitly asked to shrink"
    )
