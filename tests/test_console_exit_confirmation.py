"""Leaving `otaman -i` takes a yes (console-exit-confirmation, JTBD-152)."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect

import pytest

_HAS_TEXTUAL = importlib.util.find_spec("textual") is not None
pytestmark = pytest.mark.skipif(not _HAS_TEXTUAL, reason="needs the 'console' extra (Textual)")


@pytest.fixture
def program(tmp_path):
    from otaman_cli.console import bus

    root = tmp_path / "demo"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    return bus.Program(name="demo", root=root)


def _run(program, steps, *, started_for_program=False):
    """Run *steps(app, pilot)* in a console opened on the picker, or on Home."""
    from otaman_cli.console.app import OtamanConsole

    async def go():
        kwargs = {"initial_program": program} if started_for_program else {}
        app = OtamanConsole([program], search_root=program.root, **kwargs)
        async with app.run_test() as pilot:
            await pilot.pause()
            await steps(app, pilot)
        return app

    return asyncio.run(go())


async def _press(pilot, *keys):
    for key in keys:
        await pilot.press(key)
        await pilot.pause()


def _asking(app) -> bool:
    from otaman_cli.console.app import LeaveConsoleModal

    return isinstance(app.screen, LeaveConsoleModal)


def _actions(screen_cls, key):
    return [b.action for b in screen_cls.BINDINGS if key in b.key.split(",")]


def _inner_screens():
    """Every non-modal screen of the console, found by listing the module."""
    from textual.screen import ModalScreen, Screen

    from otaman_cli.console import app as module

    entry = {module.ProgramPickerScreen, module.HomeScreen}
    return [
        cls
        for _, cls in inspect.getmembers(module, inspect.isclass)
        if issubclass(cls, Screen)
        and not issubclass(cls, ModalScreen)
        and cls.__module__ == module.__name__
        and cls not in entry
    ]


def test_on_every_inner_screen_q_does_what_esc_does():
    screens = _inner_screens()
    assert len(screens) >= 18  # the listing works; not an empty pass
    for cls in screens:
        assert _actions(cls, "q") == _actions(cls, "escape") != [], cls.__name__


@pytest.mark.parametrize("key", ["q", "escape", "ctrl+q"])
def test_the_picker_asks_and_only_y_leaves(program, key):
    async def steps(app, pilot):
        await _press(pilot, key)
        assert _asking(app) and not app._exit
        await _press(pilot, "y")

    assert _run(program, steps)._exit


@pytest.mark.parametrize("answer", ["enter", "escape", "n", "q"])
def test_every_other_answer_stays(program, answer):
    async def steps(app, pilot):
        before = app.screen
        await _press(pilot, "q", answer)
        assert app.screen is before
        assert not app._exit

    _run(program, steps)


def test_home_from_the_picker_goes_back_to_the_picker(program):
    from otaman_cli.console.app import HomeScreen, ProgramPickerScreen

    async def steps(app, pilot):
        app.push_screen(HomeScreen(program))
        await pilot.pause()
        await _press(pilot, "q")
        assert isinstance(app.screen, ProgramPickerScreen)

    _run(program, steps)


def test_home_is_the_last_step_when_started_for_one_program(program):
    from otaman_cli.console.app import HomeScreen, ProgramPickerScreen

    async def steps(app, pilot):
        assert isinstance(app.screen, HomeScreen)
        await _press(pilot, "q")
        assert _asking(app)
        await _press(pilot, "enter")
        assert isinstance(app.screen, HomeScreen)
        # Esc keeps its meaning: over to the other programs.
        await _press(pilot, "escape")
        assert isinstance(app.screen, ProgramPickerScreen)

    _run(program, steps, started_for_program=True)


@pytest.mark.parametrize("started_for_program", [False, True])
def test_the_footer_names_what_q_does_on_home(program, started_for_program):
    from otaman_cli.console.app import HomeScreen

    async def steps(app, pilot):
        if not started_for_program:
            app.push_screen(HomeScreen(program))
            await pilot.pause()
        shown = app.screen.active_bindings["q"].binding.description
        assert shown == ("Quit" if started_for_program else "Back")

    _run(program, steps, started_for_program=started_for_program)


def test_holding_q_does_not_close_the_console(program):
    from otaman_cli.console.app import SetupScreen

    async def steps(app, pilot):
        app.push_screen(SetupScreen(program))
        await pilot.pause()
        for _ in range(15):
            await _press(pilot, "q")
        assert not app._exit

    _run(program, steps, started_for_program=True)


def test_ctrl_q_keeps_the_filter_and_the_screen(program):
    from otaman_cli.console.app import TreeScreen
    from otaman_cli.console.filter_grammar import parse as parse_query

    async def steps(app, pilot):
        app.push_screen(TreeScreen(program))
        await pilot.pause()
        await app.workers.wait_for_complete()
        tree = app.screen
        tree._query = query = parse_query("needle")
        await _press(pilot, "ctrl+q")
        assert _asking(app)
        await _press(pilot, "enter")
        assert app.screen is tree and tree._query is query

    _run(program, steps)


def test_asking_twice_opens_one_question(program):
    from otaman_cli.console.app import LeaveConsoleModal

    async def steps(app, pilot):
        app.action_ask_quit()
        app.action_ask_quit()
        await pilot.pause()
        assert sum(isinstance(s, LeaveConsoleModal) for s in app.screen_stack) == 1

    _run(program, steps)


def test_q_is_a_letter_in_a_text_field(program):
    from textual.widgets import Input

    from otaman_cli.console.app import AddProjectScreen

    async def steps(app, pilot):
        app.push_screen(AddProjectScreen(program))
        await pilot.pause()
        await _press(pilot, "a", "q", "b")
        assert app.screen.query_one("#proj-path", Input).value == "aqb"

    _run(program, steps)


def test_the_palette_quit_asks_too(program):
    async def steps(app, pilot):
        quit_commands = [c for c in app.get_system_commands(app.screen) if c.title == "Quit"]
        assert len(quit_commands) == 1
        quit_commands[0].callback()
        await pilot.pause()
        assert _asking(app) and not app._exit

    _run(program, steps)
