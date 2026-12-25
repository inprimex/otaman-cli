"""unattended-agent-launch clause 3 — a started process is not a working agent.

`launch.sh` reported `started=0 skipped=3 failed=0` with all three sessions frozen
on a dialog. The count was true and the conclusion was false: it measured process
liveness and reported readiness (design D3).

The template already carried a comment about an earlier instance of the same
shape — a legacy launcher that "hit `_count: command not found` and then exited 0
— turning 'launched nothing' into a success". That fix was applied one level
down; this is the same rule one level up.

Asserted by RUNNING a generated launcher against a stubbed tmux, because that is
the only way these have ever shown up.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

jinja2 = pytest.importorskip("jinja2")

from otaman_cli.readiness_register import UNDETECTED  # noqa: E402

TEMPLATES = Path(__file__).resolve().parent.parent / "src" / "otaman_cli" / "init" / "templates"

pytestmark = [
    pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX launcher; Windows uses launch.ps1"),
]


def _render(tmp_path: Path, agents: list[str]) -> Path:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATES)))
    out = env.get_template("launch.sh.j2").render(
        agents=[{"name": n, "enabled": True} for n in agents],
        agent_repos={n: f"repo-{n}" for n in agents},
        connection={"mode": "local"},
        tmux={"session_prefix": "ot", "layout": "tiled"},
        launch=None,
    )
    launcher = tmp_path / "launcher"
    launcher.mkdir(exist_ok=True)
    script = launcher / "launch.sh"
    script.write_text(out, encoding="utf-8")
    return script


#: A stateful tmux. `has-session` must FAIL before a spawn and SUCCEED during the
#: readiness pass, exactly as the real one does; *pane* is what `list-panes`
#: reports, which is the whole variable under test.
_TMUX = """#!/usr/bin/env bash
case "$1" in
  has-session) grep -q -- "$3" "$SESSIONS" 2>/dev/null && exit 0; exit 1 ;;
  new-session) shift; echo "$@" >> "$SESSIONS"; exit 0 ;;
  list-panes) printf '%s\\n' "$PANE_CMD"; exit $PANE_RC ;;
  send-keys) exit 0 ;;
esac
exit 0
"""


def _run(script: Path, tmp_path: Path, *, pane_cmd: str = "claude", pane_rc: str = "0"):
    binp = tmp_path / "bin"
    binp.mkdir(exist_ok=True)
    (binp / "tmux").write_text(_TMUX, encoding="utf-8")
    for extra in ("otaman", "claude"):
        (binp / extra).write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    for f in binp.iterdir():
        f.chmod(0o755)
    sessions = tmp_path / "sessions.log"
    sessions.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{binp}{os.pathsep}{os.environ['PATH']}",
        "SESSIONS": str(sessions),
        "PANE_CMD": pane_cmd,
        "PANE_RC": pane_rc,
        "OTAMAN_READINESS_SETTLE": "0",
        "OTAMAN_LAUNCH_ROOT": str(script.parent.parent),
    }
    proc = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL
    )
    return proc.returncode, proc.stdout + proc.stderr


# ------------------------------------------------------------------- 3.1


def test_started_and_confirmed_are_reported_separately(tmp_path: Path) -> None:
    """The conflation that made three frozen sessions read as a success."""
    rc, out = _run(_render(tmp_path, ["spec-agent", "cli-agent"]), tmp_path)
    assert "confirmed=2" in out, out
    assert "unconfirmed=0" in out, out
    assert rc == 0, out


def test_a_session_whose_pane_is_not_claude_is_reported_unconfirmed_with_its_reason(
    tmp_path: Path,
) -> None:
    """3.1 — "reports a session it cannot confirm as not-ready WITH its reason"."""
    rc, out = _run(_render(tmp_path, ["spec-agent"]), tmp_path, pane_cmd="bash")
    assert "UNCONFIRMED" in out, out
    assert "not claude" in out, "the reason does not say what it found instead:\n" + out
    assert "unconfirmed=1" in out, out
    assert "confirmed=0" in out, out


def test_an_unqueryable_pane_is_unconfirmed_not_confirmed(tmp_path: Path) -> None:
    """Unreadable is not ready — the safe direction when the evidence is missing."""
    rc, out = _run(_render(tmp_path, ["spec-agent"]), tmp_path, pane_cmd="", pane_rc="1")
    assert "unconfirmed=1" in out, out
    assert rc != 0, out


def test_the_summary_says_what_confirmed_does_not_mean(tmp_path: Path) -> None:
    """The limit has to reach the operator, not only the register.

    `confirmed` means the process is up. A reader who takes it as "the agent is
    working" has made exactly the inference that caused the incident.
    """
    _, out = _run(_render(tmp_path, ["spec-agent"]), tmp_path, pane_cmd="bash")
    assert "does NOT mean the agent" in out, out


# ------------------------------------------------------------------- 3.2


def test_the_exit_code_distinguishes_unknown_readiness_from_nothing_started(
    tmp_path: Path,
) -> None:
    """3.2 — three distinct outcomes, three distinct codes."""
    script = _render(tmp_path, ["spec-agent"])

    rc_ok, _ = _run(script, tmp_path, pane_cmd="claude")
    rc_unknown, out_unknown = _run(script, tmp_path, pane_cmd="bash")

    assert rc_ok == 0, "a fully confirmed launch must still exit 0"
    assert rc_unknown == 3, (
        "started-but-readiness-unknown must have its own exit code; reporting it as "
        f"0 is what let three frozen sessions read as success (got {rc_unknown})\n" + out_unknown
    )


def test_nothing_started_keeps_its_own_exit_code(tmp_path: Path) -> None:
    """1 is "nothing happened" and must not be merged with "readiness unknown"."""
    script = _render(tmp_path, [])
    rc, out = _run(script, tmp_path)
    assert rc == 1, out


def test_the_unknown_code_is_not_the_unknown_flag_code(tmp_path: Path) -> None:
    """2 already means "you typed a bad flag" (destructive-flag-safety 1.1).

    Reusing it would make "your command was wrong" and "your agents may not be
    running" indistinguishable to a caller.
    """
    script = _render(tmp_path, ["spec-agent"])
    rc_badflag, _ = _run(script, tmp_path)  # no args; separately check the flag path
    proc = subprocess.run(
        ["bash", str(script), "--nonsense"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    rc_unknown, _ = _run(script, tmp_path, pane_cmd="bash")
    assert rc_unknown != proc.returncode, (
        "readiness-unknown reuses the unknown-flag exit code; a caller cannot tell "
        "a typo from possibly-dead agents"
    )


# ------------------------------------------------------------------- 3.3


@pytest.fixture(scope="module")
def template_text() -> str:
    return (TEMPLATES / "launch.sh.j2").read_text(encoding="utf-8")


def test_the_register_is_not_empty() -> None:
    """3.3 — the check must NAME what it does not detect."""
    assert UNDETECTED, "the readiness check claims no limits, which cannot be true"


@pytest.mark.parametrize("gap", UNDETECTED, ids=lambda g: g.anchor)
def test_each_named_limit_still_resolves_in_the_template(gap, template_text: str) -> None:
    """The stale-entry test. The register must not quietly widen OR narrow.

    If the anchor is gone the limit was either fixed (delete the entry) or the
    wording moved (re-anchor it). Both need a human; neither may be silent.
    """
    assert gap.anchor in template_text, (
        f"the limit {gap.what!r} is anchored to {gap.anchor!r}, which no longer "
        "appears in launch.sh.j2. Fixed? Delete the entry. Moved? Re-anchor it."
    )


@pytest.mark.parametrize("gap", UNDETECTED, ids=lambda g: g.anchor)
def test_each_limit_gives_a_mechanism_not_a_label(gap) -> None:
    assert len(gap.why.strip()) > 40, f"{gap.what}: `why` does not state a mechanism"


def test_the_dialog_case_is_named_because_it_is_the_original_incident() -> None:
    """The one limit that must never be dropped quietly.

    It is the incident this whole clause exists for, and it is precisely the one
    the check cannot see.
    """
    assert any("DIALOG" in g.what.upper() for g in UNDETECTED), (
        "the dialog case is no longer named as undetected — if the check now "
        "detects it, say so; if not, it must stay on the register"
    )
