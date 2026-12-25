"""launcher-config-runtime-effect 1.3 — `launch-settings.local.yaml` must take effect.

The file's own header promises a merge: scalars overridden by path, list values
replaced wholesale, `agents:` included. `init/schema.load_settings` has implemented
exactly that since the dev-scaffold change — and `launch_resolve.resolve`, the
function the launcher actually asks, read the BASE FILE ONLY.

So every documented override resolved to the committed value and nothing said
otherwise: the enabled agent list, the connection, the model tier. A developer who
disabled an agent in their gitignored local file got the committed set anyway.

That is this change's own defect class — configuration with no runtime effect —
one file below the agent list it was raised for, and the same shape as `otaman
check` reading a filing's presence instead of resolving it: the resolver existed
and this surface did not call it. Design D2 forbids a second reader for precisely
this reason, so the merge stays single-homed in `schema.merged_settings_mapping`
and `resolve` consumes it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_cli import launch_resolve


def _write(root: Path, base: str, local: str | None = None) -> Path:
    launcher = root / "launcher"
    launcher.mkdir(parents=True, exist_ok=True)
    (launcher / "launch-settings.yaml").write_text(base, encoding="utf-8")
    if local is not None:
        (launcher / "launch-settings.local.yaml").write_text(local, encoding="utf-8")
    return root


BASE = """\
agents:
  - name: spec-agent
    enabled: true
  - name: cli-agent
    enabled: true
  - name: core-agent
    enabled: true
"""


def _enabled(root: Path) -> list[str]:
    return list(launch_resolve.resolve(root, None, "bash")["agents_enabled"])


def test_without_a_local_file_the_committed_list_resolves(tmp_path: Path) -> None:
    """The control: no local file means no overrides."""
    _write(tmp_path, BASE)
    assert _enabled(tmp_path) == ["spec-agent", "cli-agent", "core-agent"]


def test_a_local_agents_list_REPLACES_the_committed_one(tmp_path: Path) -> None:
    """Lists are replaced wholesale, not merged or extended — the documented rule."""
    _write(
        tmp_path,
        BASE,
        "agents:\n  - name: spec-agent\n    enabled: true\n",
    )
    assert _enabled(tmp_path) == ["spec-agent"], (
        "the local `agents:` list did not replace the committed one — either the "
        "override has no effect, or it merged instead of replacing"
    )


def test_a_local_file_can_disable_an_agent(tmp_path: Path) -> None:
    """The developer-facing case the header promises."""
    _write(
        tmp_path,
        BASE,
        "agents:\n  - name: spec-agent\n    enabled: true\n"
        "  - name: cli-agent\n    enabled: false\n",
    )
    assert _enabled(tmp_path) == ["spec-agent"]


def test_an_empty_or_comment_only_local_file_is_not_an_empty_list(tmp_path: Path) -> None:
    """A commented-out example ships BY DEFAULT from `init`.

    If that counted as `agents: []` the launcher would silently stop the whole
    fleet on a fresh scaffold — the exact "launched nothing reported as success"
    failure this change's template comment records.
    """
    _write(tmp_path, BASE, "# every line here is a comment\n# agents:\n#   - name: x\n")
    assert _enabled(tmp_path) == ["spec-agent", "cli-agent", "core-agent"]


def test_the_committed_file_is_never_rewritten(tmp_path: Path) -> None:
    """Resolution reads. A resolver that writes would defeat the gitignore split."""
    _write(tmp_path, BASE, "agents:\n  - name: spec-agent\n    enabled: true\n")
    committed = tmp_path / "launcher" / "launch-settings.yaml"
    before = committed.read_bytes()
    _enabled(tmp_path)
    assert committed.read_bytes() == before


def test_a_malformed_settings_file_degrades_and_says_so(tmp_path: Path) -> None:
    """resolve must not gain a hard failure mode.

    `merged_settings_mapping` raises on a non-mapping base; `resolve` is consumed
    by a launcher whose job is to start agents, so it degrades to defaults and
    WARNS. Silence would be the no-silent-success violation; raising would stop a
    launcher that works today.
    """
    _write(tmp_path, "- this is a list, not a mapping\n")
    result = launch_resolve.resolve(tmp_path, None, "bash")
    assert result["agents_enabled"] == []
    assert any("launch-settings could not be read" in w for w in result["warnings"]), (
        "a settings file that could not be read resolved to empty with no warning:\n"
        + repr(result["warnings"])
    )


@pytest.mark.parametrize("missing", ["base", "both"])
def test_absence_is_not_an_empty_list(tmp_path: Path, missing: str) -> None:
    """`agents_declared` exists so the caller can tell "none enabled" from "not declared"."""
    if missing == "base":
        (tmp_path / "launcher").mkdir(parents=True)
    result = launch_resolve.resolve(tmp_path, None, "bash")
    assert result["agents_declared"] is False
    assert result["agents_enabled"] == []
