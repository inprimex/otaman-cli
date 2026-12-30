"""unified-launcher-profiles 1.2 — the generated launcher actually RUNS right.

These render the template and execute the resulting bash against stub binaries,
rather than asserting on the template text. That is deliberate: every bug found
while building this passed both a Jinja render and `bash -n`, and only showed up
when the script ran.

  * `profile_console "$c" && SEAT_CONSOLE=1` was the last statement in its
    branch, so a profile WITHOUT a console made the compound false, that false
    became the function's return status, and the caller's `|| exit 1` killed the
    launch. Every non-console profile was unusable.
  * "nothing started" was treated as failure unconditionally, so a console-only
    profile exited before the console was ever seated — the one thing it exists
    to do.

Neither is visible in the template source. Both are obvious the moment you run it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

jinja2 = pytest.importorskip("jinja2")

from _pty_run import run_in_pty  # noqa: E402

from otaman_cli.launch_profiles import parse  # noqa: E402

TEMPLATES = Path(__file__).resolve().parent.parent / "src" / "otaman_cli" / "init" / "templates"

LAUNCH = {
    "launch": {
        "console": {"socket": "otaman-human", "session": "otaman-console"},
        "profiles": [
            {"name": "backend", "agents": ["core-agent"]},
            {"name": "solo-console", "console": True},
        ],
    }
}

_STUBS = {
    # `list-panes -F '#{pane_current_command}'` answers `claude`, because a
    # working tmux would: unattended-agent-launch clause 3 added a readiness pass
    # that asks exactly this, and a stub that cannot answer it would report every
    # session unconfirmed and make these tests assert the failure path.
    # `has-session` keeps its two roles — exit 1 for the pre-spawn "is it already
    # running?" check, and the readiness pass needs it to SUCCEED afterwards, so
    # it is matched on the session argument the pass uses.
    # A STATEFUL tmux, because `has-session` serves two opposite purposes: it must
    # FAIL before a spawn ("is it already running?") and SUCCEED afterwards, for
    # the readiness pass unattended-agent-launch clause 3 added. A stub that
    # always fails it reports every session as "gone moments after it was
    # created" and makes these tests assert the failure path. So it answers from
    # the trace, the way real tmux answers from its server state.
    "tmux": """#!/usr/bin/env bash
_args=" $* "
case "$_args" in
  *" list-panes "*) echo claude ; exit 0 ;;
esac
case "$_args" in
  *" has-session "*)
    _t=""
    while [ $# -gt 0 ]; do
      if [ "$1" = "-t" ]; then _t="$2"; break; fi
      shift
    done
    if [ -n "$_t" ] && grep -q -- "-s $_t " "$TRACE" 2>/dev/null; then
      exit 0
    fi
    exit 1
    ;;
esac
echo "TMUX: $*" >> "$TRACE"
exit 0
""",
    "otaman": '#!/usr/bin/env bash\necho "OTAMAN: $*" >> "$TRACE"\nexit 0\n',
    "claude": "#!/usr/bin/env bash\nexit 0\n",
    "curl": '#!/usr/bin/env bash\necho "CURL: $*" >> "$TRACE"\nprintf 200\nexit 0\n',
}


def _render(tmp_path: Path, *, mode: str, launch) -> Path:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATES)))
    connection = (
        {"mode": "mesh", "mesh": {"http_base": "http://runner", "token_source": "TOK"}}
        if mode == "mesh"
        else {"mode": "local"}
    )
    out = env.get_template("launch.sh.j2").render(
        agents=[{"name": "cli-agent", "enabled": True}, {"name": "core-agent", "enabled": True}],
        agent_repos={"cli-agent": "otaman-cli", "core-agent": "otaman-core"},
        connection=connection,
        tmux={"session_prefix": "ot", "layout": "tiled"},
        launch=launch,
    )
    script = tmp_path / f"launch-{mode}.sh"
    script.write_text(out, encoding="utf-8")
    return script


def _stubs(tmp_path: Path) -> Path:
    binp = tmp_path / "bin"
    binp.mkdir(exist_ok=True)
    for name, body in _STUBS.items():
        f = binp / name
        f.write_text(body, encoding="utf-8")
        f.chmod(0o755)
    return binp


def _run(script: Path, arg: str | None, tmp_path: Path, *, terminal: bool = False):
    """``(returncode, trace_text)`` from running the generated launcher."""
    trace = tmp_path / "trace.txt"
    trace.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{_stubs(tmp_path)}{os.pathsep}{os.environ['PATH']}",
        "TRACE": str(trace),
        "TOK": "token",
        # No settle: the stub tmux answers instantly, so waiting would only make
        # the suite slow. The readiness pass itself still RUNS — skipping it is
        # not an option the launcher offers, and a test that skipped it would
        # stop covering clause 3 entirely.
        "OTAMAN_READINESS_SETTLE": "0",
    }
    command = ["bash", str(script), *([arg] if arg else [])]
    if terminal:
        code, _output = run_in_pty(command, env, str(tmp_path))
        return code, trace.read_text(encoding="utf-8")
    proc = subprocess.run(
        command, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL
    )
    return proc.returncode, trace.read_text(encoding="utf-8")


def _agents_started(trace: str) -> int:
    return sum(1 for line in trace.splitlines() if "new-session" in line or "/spawn" in line)


def _consoles_seated(trace: str) -> int:
    return sum(1 for line in trace.splitlines() if "console seat" in line)


#: These EXECUTE the generated POSIX launcher, so they run where that launcher
#: is the artifact a tenant actually uses. Windows tenants get `launch.ps1`
#: instead, and the `#!/usr/bin/env bash` stubs here are not executable there
#: (chmod is a no-op), so running them would test the harness, not the launcher.
#:
#: Note what this does NOT skip: macOS. Its bash is 3.2, and that is precisely
#: where `mapfile` silently did nothing and a profile started the whole fleet
#: while reporting success — a bug only a macOS run could find.
pytestmark = [
    pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX launcher; Windows uses launch.ps1"),
]
MODES = ["local", "mesh"]


@pytest.mark.parametrize("mode", MODES)
def test_the_template_renders_and_parses(tmp_path, mode):
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0


@pytest.mark.parametrize("mode", MODES)
def test_no_argument_without_a_tty_launches_full(tmp_path, mode):
    """D3 back-compat: every existing automated caller gets today's behaviour."""
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    rc, trace = _run(script, None, tmp_path)
    assert rc == 0
    assert _agents_started(trace) == 2


@pytest.mark.parametrize("mode", MODES)
def test_a_profile_launches_only_its_agents(tmp_path, mode):
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    rc, trace = _run(script, "backend", tmp_path)
    assert rc == 0, "a non-console profile must not read as a failed selection"
    assert _agents_started(trace) == 1
    assert "core-agent" in trace and "cli-agent" not in trace


@pytest.mark.parametrize("mode", MODES)
def test_a_profile_resolves_by_menu_position_too(tmp_path, mode):
    """`3` and `backend` must mean the same thing — profiles start at 3."""
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    rc_name, by_name = _run(script, "backend", tmp_path)
    rc_pos, by_pos = _run(script, "3", tmp_path)
    assert rc_name == rc_pos == 0
    assert _agents_started(by_name) == _agents_started(by_pos) == 1


@pytest.mark.parametrize("mode", MODES)
def test_a_console_only_profile_seats_the_console_and_succeeds(tmp_path, mode):
    """Starts no agents on purpose — that must not be read as "nothing happened"."""
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    rc, trace = _run(script, "solo-console", tmp_path, terminal=True)
    assert rc == 0
    assert _agents_started(trace) == 0
    assert _consoles_seated(trace) == 1


@pytest.mark.parametrize("mode", MODES)
def test_an_unknown_selection_fails_loudly(tmp_path, mode):
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    rc, trace = _run(script, "nonsense", tmp_path)
    assert rc != 0
    assert _agents_started(trace) == 0


@pytest.mark.parametrize("mode", MODES)
def test_a_profile_means_the_same_thing_in_every_connection_mode(tmp_path, mode):
    """1.2: agent spawn is factored over ONE list, so a profile cannot be a
    feature that mesh has and local does not."""
    script = _render(tmp_path, mode=mode, launch=parse(LAUNCH))
    _rc, trace = _run(script, "backend", tmp_path)
    assert _agents_started(trace) == 1


@pytest.mark.parametrize("mode", MODES)
def test_an_absent_launch_block_means_full_without_a_menu(tmp_path, mode):
    """D3 — no `launch:` means full-only and no menu. The console half of that
    ruling is replaced: see test_human_seat_by_default."""
    script = _render(tmp_path, mode=mode, launch=None)
    body = script.read_text(encoding="utf-8")
    assert "Launch which set?" not in body, "legacy launcher must not offer a menu"
    rc, trace = _run(script, None, tmp_path)
    assert rc == 0
    assert _agents_started(trace) == 2
    assert _consoles_seated(trace) == 0


def test_the_console_step_never_writes_tmux_itself(tmp_path):
    """D1 stays in Python: the template calls `otaman console seat`, so the rule
    about which server may hold a human console has exactly one home."""
    body = _render(tmp_path, mode="local", launch=parse(LAUNCH)).read_text(encoding="utf-8")
    seat_block = body.split("Seating the human console")[1]
    assert "otaman console seat" in seat_block
    assert "tmux -L" not in seat_block, "the template is hand-placing the seat"
    assert "/spawn" not in seat_block


def _render_agents(tmp_path: Path, agents, launch=None) -> Path:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATES)))
    out = env.get_template("launch.sh.j2").render(
        agents=agents,
        agent_repos={},
        connection={"mode": "local"},
        tmux={"session_prefix": "ot", "layout": "tiled"},
        launch=launch,
    )
    script = tmp_path / "launch-empty.sh"
    script.write_text(out, encoding="utf-8")
    return script


def test_a_legacy_launcher_with_no_agents_still_fails(tmp_path):
    """The regression the profile work introduced, and nearly shipped.

    Two bugs stacked here, neither caught by the behavioural tests above
    because both need the "zero agents started" branch:

    1. `_count` was defined INSIDE the `launch:` block, so the legacy guard that
       calls it hit `command not found`.
    2. Keying "did anything happen" on "were agents selected" made a legacy
       launcher with no enabled agents exit 0 — launching nothing, reported as
       success.

    Found by diffing legacy rendered output against pre-change main, not by a
    test. Pinned here so the next edit to that guard cannot reintroduce it.
    """
    script = _render_agents(tmp_path, agents=[])
    rc, trace = _run(script, None, tmp_path)
    assert rc != 0, "a launcher that started nothing reported success"
    assert "_count: command not found" not in trace
    assert _agents_started(trace) == 0


def test_a_console_only_profile_is_the_one_exception(tmp_path):
    """Seating a console IS something happening — that is why the guard keys on
    SEAT_ASKED rather than on the agent count."""
    launch = parse(
        {
            "launch": {
                "console": {"socket": "otaman-human"},
                "profiles": [{"name": "solo", "console": True}],
            }
        }
    )
    script = _render_agents(tmp_path, agents=[{"name": "a", "enabled": True}], launch=launch)
    rc, trace = _run(script, "solo", tmp_path, terminal=True)
    assert rc == 0
    assert _agents_started(trace) == 0
    assert _consoles_seated(trace) == 1


# ---------------------------------------------------------------------------
# destructive-flag-safety 1.1/1.4 on the generated launcher.
#
# `bash launch.sh --help` printed no usage and STARTED A CLAUDE CODE SESSION on a
# clean CE 0.5.24 box (spec-agent 20261223T103105). The 2026-10-03 `cleanup --help`
# class, with a billable agent session as the side effect instead of an archive.
#
# The mechanism is the one this file's header already warns about: `apply_choice`
# lives inside the `{% if launch %}` block, so a launcher generated with NO `launch:`
# in launch-settings.yaml — which is what `otaman init` produces by default — parsed
# nothing at all and fell through to starting the full set. `launch=None` below is
# that default shape, and it is the arm that was broken; `launch=LAUNCH` was always
# closer to correct because it at least reached "Unknown selection".
#
# Both halves, after otaman-plugin's scripts/launch-agents.sh:247-260 — the reference
# plugin-agent pointed at, in a script with identical stakes. `--help` alone is half
# a fix: it returns early for one spelling and leaves every other unrecognised flag
# to be swallowed, which is the gap measured across cleanup, migrate, scan and
# sync-repos.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("launch", [None, LAUNCH["launch"]], ids=["no-launch-block", "profiles"])
@pytest.mark.parametrize("flag", ["--help", "-h", "help"])
def test_help_prints_usage_and_starts_nothing(tmp_path, launch, flag):
    script = _render(tmp_path, mode="local", launch=launch)

    rc, trace = _run(script, flag, tmp_path)

    assert rc == 0, f"`launch.sh {flag}` did not answer help"
    assert _agents_started(trace) == 0, f"`launch.sh {flag}` started an agent:\n{trace}"
    assert _consoles_seated(trace) == 0, trace


@pytest.mark.parametrize("launch", [None, LAUNCH["launch"]], ids=["no-launch-block", "profiles"])
def test_help_actually_prints_usage(tmp_path, launch):
    """Exit 0 having printed nothing would satisfy the test above while leaving the
    operator with no idea what the script takes."""
    script = _render(tmp_path, mode="local", launch=launch)
    trace = tmp_path / "trace.txt"
    trace.write_text("", encoding="utf-8")
    proc = subprocess.run(
        ["bash", str(script), "--help"],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{_stubs(tmp_path)}{os.pathsep}{os.environ['PATH']}",
            "TRACE": str(trace),
            "TOK": "token",
        },
        stdin=subprocess.DEVNULL,
    )

    assert "Usage: launch.sh" in proc.stdout, proc.stdout


@pytest.mark.parametrize("launch", [None, LAUNCH["launch"]], ids=["no-launch-block", "profiles"])
@pytest.mark.parametrize("flag", ["--hlep", "--dry-run", "-x"])
def test_an_unknown_flag_is_refused_and_starts_nothing(tmp_path, launch, flag):
    """The other half. A flag-shaped token is never a profile name, and the old code
    passed it through as a selection — which on the no-`launch:` path meant it was
    ignored entirely and every agent started."""
    script = _render(tmp_path, mode="local", launch=launch)

    rc, trace = _run(script, flag, tmp_path)

    assert rc == 2, f"`launch.sh {flag}` was not refused (rc={rc})"
    assert _agents_started(trace) == 0, f"a typo'd flag started an agent:\n{trace}"


@pytest.mark.parametrize("launch", [None, LAUNCH["launch"]], ids=["no-launch-block", "profiles"])
def test_the_launcher_still_launches(tmp_path, launch):
    """The control. A guard that refuses everything is not a fixed launcher — this is
    the half that makes the assertions above mean something."""
    script = _render(tmp_path, mode="local", launch=launch)

    rc, trace = _run(script, None, tmp_path)

    assert rc == 0, trace
    assert _agents_started(trace) > 0, f"the launcher stopped launching:\n{trace}"
