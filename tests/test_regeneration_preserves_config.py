"""launcher-config-runtime-effect 3.1-3.3 — regenerating must not discard config.

`generator.generate` wrote `launch-settings.yaml` unconditionally, and its own
docstring said "Existing files OVERWRITTEN; callers responsible for prompting"
— gating `otaman init --yes` does not perform. So re-running init silently
reverted every edit.

Measured while building 2.x: `generate()` rewrote the settings file mid-test,
which is how this was confirmed rather than inferred.

The two defects closed each other's exit. The agent list was BAKED into launch.sh
at generation time, so editing `launch-settings.yaml` was the only way to change
the launch set — and regenerating was the only way to make the edit take effect,
while regenerating is what discarded it. That is why D4 pairs 2.x with 3.x.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_cli.init import generator, schema

BASE = (
    "version: 1\n"
    "connection:\n  mode: local\n"
    "agents:\n- name: spec-agent\n  enabled: true\n- name: cli-agent\n  enabled: true\n"
    "tmux:\n  session_prefix: ot\n  layout: tiled\n"
)


@pytest.fixture
def launcher(tmp_path: Path) -> Path:
    d = tmp_path / "launcher"
    d.mkdir()
    (d / "launch-settings.yaml").write_text(BASE, encoding="utf-8")
    return d


def _settings(d: Path) -> schema.LaunchSettings:
    return schema.load_settings(d)


def test_an_existing_launch_settings_is_preserved_byte_for_byte(launcher: Path) -> None:
    """3.1 — the operator's file, including anything the model would drop."""
    f = launcher / "launch-settings.yaml"
    edited = BASE + "# operator note: cli-agent is deliberately absent\n"
    f.write_text(edited, encoding="utf-8")
    before = f.read_bytes()

    generator.generate(_settings(launcher), launcher)

    assert f.read_bytes() == before, (
        "launch-settings.yaml was rewritten; an operator's edit does not survive a "
        "re-init, which is the defect this task exists for"
    )


def test_the_result_SAYS_it_preserved_rather_than_doing_it_silently(launcher: Path) -> None:
    """3.1's second half. A silent preserve leaves the operator unable to tell."""
    result = generator.generate(_settings(launcher), launcher)
    assert "launch-settings.yaml" in result.preserved, result.preserved


def test_an_absent_settings_file_is_still_written(launcher: Path) -> None:
    """Preserving must not become "never write" — first init has to produce one."""
    (launcher / "launch-settings.yaml").unlink()
    settings = schema.LaunchSettings.model_validate(
        {
            "version": 1,
            "connection": {"mode": "local"},
            "agents": [{"name": "spec-agent", "enabled": True}],
            "tmux": {"session_prefix": "ot", "layout": "tiled"},
        }
    )
    result = generator.generate(settings, launcher)
    assert (launcher / "launch-settings.yaml").is_file()
    assert "launch-settings.yaml" not in result.preserved


def test_a_developers_local_overrides_are_not_replaced_by_the_example(launcher: Path) -> None:
    """The gitignored file is the developer's, and 1.3 just made it load-bearing.

    This rule used to live in `commands/init.py`, which let the generator destroy
    the file and wrote it back afterwards. It belongs with the writer: a second
    caller could not get it right, and a crash between the two steps lost the file.
    """
    local = launcher / "launch-settings.local.yaml"
    # spec-agent must stay enabled — the schema mandates it — so the override
    # disables a different agent. That constraint is itself worth meeting here:
    # a fixture the real schema would reject proves nothing about the real path.
    local.write_text(
        "agents:\n- name: spec-agent\n  enabled: true\n- name: cli-agent\n  enabled: false\n",
        encoding="utf-8",
    )
    before = local.read_bytes()

    result = generator.generate(_settings(launcher), launcher)

    assert local.read_bytes() == before, (
        "the commented example replaced the developer's real overrides:\n"
        + local.read_text(encoding="utf-8")
    )
    assert "launch-settings.local.yaml" in result.preserved


def test_the_generated_artifacts_ARE_still_overwritten(launcher: Path) -> None:
    """Regenerating must still regenerate. Preserving config is not freezing output."""
    sh = launcher / "launch.sh"
    sh.write_text("#!/bin/sh\necho stale\n", encoding="utf-8")
    generator.generate(_settings(launcher), launcher)
    assert "echo stale" not in sh.read_text(encoding="utf-8"), (
        "launch.sh was preserved too — the generated artifacts must be rewritten"
    )


# ----------------------------------------------------------------- 3.3 reset


def test_the_reset_flag_discards_and_regenerates(launcher: Path) -> None:
    """3.3 — an explicit way to throw the config away."""
    f = launcher / "launch-settings.yaml"
    f.write_text(BASE + "# operator note\n", encoding="utf-8")
    settings = _settings(launcher)

    result = generator.generate(settings, launcher, reset_settings=True)

    assert "operator note" not in f.read_text(encoding="utf-8"), (
        "--reset-launch-settings did not discard the file, so the flag does nothing"
    )
    assert "launch-settings.yaml" not in result.preserved


def test_the_flag_name_says_it_discards() -> None:
    """3.3 — "its name says it discards configuration".

    Pinned because the obvious alternative, `--force`, asserts "override a check".
    What happens here is losing work the operator wrote, and the flag is the last
    thing they read before that happens.
    """
    import inspect

    from otaman_cli.commands import init as init_mod

    src = inspect.getsource(init_mod)
    assert "--reset-launch-settings" in src
    usage = inspect.getsource(init_mod._print_init_usage)
    assert "DISCARD" in usage, "the usage text does not say the flag discards anything"


# -------------------------------------------------------------- 3.2 conflicts


@pytest.mark.parametrize(
    ("content", "why"),
    [
        ("agents:\n  - name: x\n   bad indent here\n", "unparseable YAML"),
        ("- just\n- a\n- list\n", "a sequence where a mapping is required"),
    ],
)
def test_an_unreadable_existing_settings_file_is_refused_by_name(
    launcher: Path, content: str, why: str
) -> None:
    """3.2 — refused by name, nothing written, non-zero (the caller re-raises).

    Overwriting would destroy an operator edit that merely has a typo in it;
    keeping it would leave the launcher resolving from a file nothing can read.
    Neither is a generator's decision to take silently.
    """
    f = launcher / "launch-settings.yaml"
    settings = _settings(launcher)  # captured while the file is still valid
    f.write_text(content, encoding="utf-8")
    before = f.read_bytes()

    with pytest.raises(generator.LauncherSettingsConflict) as exc:
        generator.generate(settings, launcher)

    assert "launch-settings.yaml" in str(exc.value), f"the refusal does not name the file ({why})"
    assert "--reset-launch-settings" in str(exc.value), (
        "the refusal does not name what would let the operator proceed"
    )
    assert f.read_bytes() == before, "the refused call still modified the file"


def test_a_refusal_writes_NOTHING_not_even_the_generated_artifacts(launcher: Path) -> None:
    """ "writes nothing" means nothing — the check runs before any write."""
    settings = _settings(launcher)
    (launcher / "launch-settings.yaml").write_text("- a\n- list\n", encoding="utf-8")
    for stale in ("launch.sh", "launch.ps1", ".gitignore"):
        (launcher / stale).unlink(missing_ok=True)

    with pytest.raises(generator.LauncherSettingsConflict):
        generator.generate(settings, launcher)

    for stale in ("launch.sh", "launch.ps1", ".gitignore"):
        assert not (launcher / stale).exists(), (
            f"{stale} was written despite the refusal — a refused run must leave the "
            "directory exactly as it was"
        )


def test_reset_overrides_the_conflict(launcher: Path) -> None:
    """A broken file must not be unfixable. --reset is the documented way out."""
    settings = _settings(launcher)
    f = launcher / "launch-settings.yaml"
    f.write_text("- a\n- list\n", encoding="utf-8")

    generator.generate(settings, launcher, reset_settings=True)

    assert "agents" in f.read_text(encoding="utf-8")
