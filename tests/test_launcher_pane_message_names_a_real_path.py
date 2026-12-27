"""The no-repo diagnostic named `/unmapped` instead of a path.

spec-agent hit it on the E2E box (20261226T220553): an agent with no mapped repo
got a pane reading

    [otaman] no repo dir found for spec-agent (expected /unmapped)
      — cd into its repo and run: claude

`/unmapped` is not a location. `$REPOS_BASE` sat inside the SINGLE-QUOTED printf
format, so it reached the pane verbatim and was expanded by the PANE's shell,
where `REPOS_BASE` does not exist — it is the launcher script's own variable and
is never exported. It expanded to empty, leaving `"" + "/" + "unmapped"`.

The adjacent success branch always passed it as an argument and was always
correct, which is why this survived every run that worked: only the failure path
was wrong, and a failure path is read by definition only when something else has
already gone wrong.

The guard is on the RENDERED text rather than on a live tmux run, because the bug
is in what the template emits — a pane is not needed to see it, and asserting
through tmux would make the test depend on a session it does not need.
"""

from __future__ import annotations

import re
from pathlib import Path

from otaman_cli.init.generator import generate
from otaman_cli.init.wizard import default_settings


def _failure_branch(tmp_path: Path) -> str:
    """The rendered `agent_repo`-miss diagnostic, for a local-mode launcher."""
    settings = default_settings(project_name="proj", extra_agent_names=["spec-agent"])
    result = generate(settings, tmp_path / "launcher")
    body = result.launch_sh.read_text(encoding="utf-8")
    lines = [ln for ln in body.splitlines() if "no repo dir found" in ln]
    assert lines, "the no-repo diagnostic is not in the rendered launcher at all"
    return "\n".join(lines)


def test_the_diagnostic_does_not_leak_repos_base_into_the_pane(tmp_path: Path) -> None:
    """`$REPOS_BASE` must not appear inside the printf FORMAT — only as an argument.

    Scoped to the format deliberately. The first version of this test asserted
    `"$REPOS_BASE" not in emitted` over the whole line and failed against the
    CORRECT fix, because the fixed line names the variable as an argument. The
    distinction is the entire bug: inside the single-quoted format it travels to
    the pane as text; outside it, the launcher expands it before the pane ever
    sees it.
    """
    emitted = _failure_branch(tmp_path)
    fmt = re.search(r"printf '([^']*)'", emitted)
    assert fmt, f"the diagnostic is no longer a single-quoted printf format: {emitted}"
    assert "$REPOS_BASE" not in fmt.group(1), (
        "the printf FORMAT still carries a literal `$REPOS_BASE`, so the pane's "
        "shell expands it — and the pane has no such variable, because it is the "
        "launcher's own and is never exported. The operator is told to look in "
        f"`/unmapped`. Pass it as an ARGUMENT instead. Format: {fmt.group(1)}"
    )


def test_the_diagnostic_passes_repos_base_as_an_argument(tmp_path: Path) -> None:
    """The positive half: it is not enough that the leak is gone — the path has to
    be supplied, or the message names nothing at all."""
    emitted = _failure_branch(tmp_path)
    assert '"$REPOS_BASE"' in emitted, (
        "`REPOS_BASE` is no longer interpolated by the launcher — the diagnostic "
        f"now names a bare relative path. Got: {emitted}"
    )
    # Two `%s` before the agent's rel path: the agent name and the base.
    fmt = re.search(r"printf '([^']*)'", emitted)
    assert fmt, f"the diagnostic is no longer a single-quoted printf format: {emitted}"
    assert fmt.group(1).count("%s") == 3, (
        "expected three %s (agent, base, rel) in the format — a changed arity here "
        f"means the arguments no longer line up with the placeholders: {fmt.group(1)}"
    )


def test_the_success_branch_still_interpolates_in_the_launcher(tmp_path: Path) -> None:
    """Guard against 'fixing' this by moving the expansion into the pane everywhere.
    The success branch must keep resolving the path in the LAUNCHER, where
    `REPOS_BASE` exists."""
    settings = default_settings(project_name="proj", extra_agent_names=["spec-agent"])
    body = generate(settings, tmp_path / "launcher").launch_sh.read_text(encoding="utf-8")
    cd_lines = [ln for ln in body.splitlines() if "&& claude" in ln and "printf" in ln]
    assert cd_lines, "the cd-and-claude success branch is gone from the launcher"
    assert any('"$REPOS_BASE/$rel"' in ln for ln in cd_lines), (
        "the success branch no longer expands $REPOS_BASE in the launcher — if that "
        f"moved into the pane it breaks every working path. Got: {cd_lines}"
    )
