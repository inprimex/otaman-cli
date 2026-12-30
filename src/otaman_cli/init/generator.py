"""File generator for the launcher/ folder (task 1.4).

Accepts a populated `LaunchSettings` and an output path, then writes:

    <output>/launch-settings.yaml        — committed launch config
    <output>/launch-settings.local.yaml  — gitignored commented example
    <output>/launch.sh                   — Linux/macOS launcher (chmod +x)
    <output>/launch.ps1                  — Windows PowerShell launcher
    <output>/.gitignore                  — contains 'launch-settings.local.yaml'

All paths created if missing. Existing files OVERWRITTEN unless caller
guards via the `--force` flag in cmd_init.
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from otaman_cli.init.schema import AgentEntry, Connection, LaunchSettings, TmuxLayoutConfig

_TEMPLATES_DIR = Path(__file__).parent / "templates"


_LOCAL_EXAMPLE = """\
# launch-settings.local.yaml — per-developer overrides, NOT committed.
# Listed in launcher/.gitignore alongside this file.
#
# Override any scalar key from launch-settings.yaml via the same path.
# Lists are REPLACED wholesale (not extended) — keep that in mind for `agents:`.
#
# Example: point the SSH connection at YOUR work server without touching the committed file:
#
# connection:
#   ssh:
#     host: my-actual-server.example.com
#     user: roman
#     key_path: /home/roman/.ssh/work_key
#
# Example: disable an agent locally without changing the committed list:
#
# agents:
#   - name: spec-agent
#     enabled: true
#   - name: backend-agent
#     enabled: false
"""


_GITIGNORE = "launch-settings.local.yaml\n"


class LauncherSettingsConflict(Exception):
    """An existing `launch-settings.yaml` that can be neither kept nor replaced.

    lcre 3.2. Raised BEFORE anything is written, so a refusal leaves the launcher
    directory exactly as it was. Overwriting here would destroy an operator edit
    that merely has a typo in it; keeping it would leave the launcher resolving
    from a file nothing can read. Neither is a decision a generator may take
    silently, so it names the file and refuses.
    """


@dataclass
class GeneratorResult:
    """What `generate()` wrote, for caller reporting."""

    settings_yaml: Path
    local_example: Path
    launch_sh: Path
    launch_ps1: Path
    gitignore: Path
    launcher_dir: Path
    platform_yaml_copy: Path | None = None
    preserved: tuple[str, ...] = ()
    """Files left exactly as they were found, for the caller to report.

    lcre 3.1 — "preserves an existing launch-settings.yaml AND SAYS IT DID". A
    silent preserve is its own defect: the operator cannot tell whether their
    edit survived, which is the question they ran the command wondering about.
    """


def _ruamel_dump(settings: LaunchSettings) -> str:
    """Render LaunchSettings → YAML.  PyYAML keeps the output portable;
    no comments needed in the generated file (the template is generated, not
    hand-edited)."""
    # Pydantic's model_dump uses field names — we need the yaml aliases where
    # they exist.  For our shape there are no field aliases (we used populate_
    # by_name for consistency, but field names == yaml keys), so model_dump
    # gives the right shape.
    data = settings.model_dump(mode="python", exclude_none=True)
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def _kept_settings(kept: dict, wizard: LaunchSettings, source: Path) -> LaunchSettings:
    """*wizard* with everything the preserved settings file says put on top.

    The launchers must match the file that is kept, not the wizard's defaults:
    `otaman init --yes` once produced a launch.ps1 that started one agent out of
    the three the file enabled (human-seat-by-default 1.4).

    The file is not validated as a whole. It may carry keys this model does not
    know, and a launcher is only wrong if the keys it renders are wrong.
    """
    update: dict = {}
    try:
        if kept.get("connection") is not None:
            update["connection"] = Connection.model_validate(kept["connection"])
        if kept.get("tmux") is not None:
            update["tmux"] = TmuxLayoutConfig.model_validate(kept["tmux"])
        if isinstance(kept.get("agents"), list):
            update["agents"] = [
                AgentEntry(name=str(a["name"]), enabled=bool(a.get("enabled")))
                for a in kept["agents"]
                if isinstance(a, dict) and a.get("name")
            ]
    except ValueError as exc:  # pydantic's ValidationError is one
        raise LauncherSettingsConflict(
            f"{source} exists but the launchers cannot be generated from it: {exc}. "
            "Nothing was written. Fix the file, or pass --reset-launch-settings to "
            "DISCARD it and regenerate."
        ) from exc
    launch = kept.get("launch")
    update["launch"] = launch if isinstance(launch, dict) else None
    return wizard.model_copy(update=update)


def _render_template(
    name: str, settings: LaunchSettings, agent_repos: dict[str, str] | None = None
) -> str:
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(disabled_extensions=("j2", "sh", "ps1")),
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template(name)
    # The parsed `launch:` block, or None for the legacy shape (D3). Parsed here
    # rather than in the template so the menu rules live in Python and the
    # template only renders what it is handed.
    from otaman_cli.launch_profiles import console_setting
    from otaman_cli.launch_profiles import parse as _parse_launch

    raw_launch = {"launch": settings.launch} if settings.launch else None
    launch = _parse_launch(raw_launch)
    return template.render(
        connection=settings.connection,
        agents=settings.agents,
        tmux=settings.tmux,
        agent_repos=agent_repos or {},
        launch=launch,
        console_setting=console_setting(raw_launch),
    )


def generate(
    settings: LaunchSettings,
    output_dir: Path,
    *,
    platform_yaml_source: Path | None = None,
    agent_repos: dict[str, str] | None = None,
    reset_settings: bool = False,
) -> GeneratorResult:
    """Write all launcher files to *output_dir* (creates it if missing).

    When *platform_yaml_source* is given and the file exists, also copy it
    into ``launcher/platform.yaml`` so the folder is self-contained — a
    developer can copy ``launcher/`` to a new machine and have everything
    needed in one place (otaman-init-dev-scaffold amendment #1).

    *agent_repos* maps agent name -> repo path relative to the otaman meta
    dir (from platform.yaml ``repos[].owner``/``path``); the launch scripts
    use it so each tmux pane cds into the agent's repo before starting
    claude. Missing/unknown agents degrade to visible in-pane guidance —
    never an empty pane (landing-agent 20260817T200932: the previous
    scripts invoked a nonexistent ``otaman start``).

    The GENERATED artifacts (launch.sh, launch.ps1, .gitignore, the platform.yaml
    copy) are overwritten every time — that is what regenerating means.

    The two OPERATOR-OWNED files are not (lcre 3.1):

    - ``launch-settings.yaml`` is live configuration. It was overwritten
      unconditionally, so `otaman init --yes` silently reverted every edit — and
      because the agent list was baked into launch.sh at the same moment, editing
      the file was the only way to change the launch set and regenerating was the
      only way to make the edit take effect. The two defects closed each other's
      exit. Pass *reset_settings* to discard it deliberately.
    - ``launch-settings.local.yaml`` is a gitignored per-developer override. The
      commented example is written only when the file is ABSENT. This rule used to
      live in `commands/init.py`, which read the file, let this function overwrite
      it, and wrote it back afterwards; it belongs with the writer, so a second
      caller cannot lose it and a crash between the two steps cannot either.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    settings_yaml = output_dir / "launch-settings.yaml"
    local_example = output_dir / "launch-settings.local.yaml"
    launch_sh = output_dir / "launch.sh"
    launch_ps1 = output_dir / "launch.ps1"
    gitignore = output_dir / ".gitignore"
    platform_copy: Path | None = None

    preserved: list[str] = []

    # lcre 3.2 — checked BEFORE any write, so a refusal changes nothing on disk.
    if settings_yaml.is_file() and not reset_settings:
        try:
            import yaml as _yaml

            parsed = _yaml.safe_load(settings_yaml.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - any unreadable shape is the conflict
            raise LauncherSettingsConflict(
                f"{settings_yaml} exists but could not be read ({type(exc).__name__}: {exc}). "
                "Nothing was written. Fix the file, or pass --reset-launch-settings to "
                "DISCARD it and regenerate."
            ) from exc
        if parsed is not None and not isinstance(parsed, dict):
            raise LauncherSettingsConflict(
                f"{settings_yaml} exists but is a {type(parsed).__name__}, not a mapping. "
                "Nothing was written. Fix the file, or pass --reset-launch-settings to "
                "DISCARD it and regenerate."
            )
        settings = _kept_settings(parsed or {}, settings, settings_yaml)

    # 1. launch-settings.yaml — live config, preserved unless reset (lcre 3.1)
    if settings_yaml.is_file() and not reset_settings:
        preserved.append(settings_yaml.name)
    else:
        settings_yaml.write_text(_ruamel_dump(settings), encoding="utf-8")

    # 2. launch-settings.local.yaml — the commented example is a FIRST-INIT
    #    convenience, not an artifact to refresh. Present means the developer owns it.
    if local_example.is_file() and not reset_settings:
        preserved.append(local_example.name)
    else:
        local_example.write_text(_LOCAL_EXAMPLE, encoding="utf-8")

    # 3. launch.sh (POSIX) + chmod +x on POSIX systems
    launch_sh.write_text(_render_template("launch.sh.j2", settings, agent_repos), encoding="utf-8")
    if os.name == "posix":
        current = launch_sh.stat().st_mode
        launch_sh.chmod(current | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # 4. launch.ps1 (Windows). Windows PowerShell 5.1 reads a file without a BOM in
    #    the legacy code page, which garbles non-ASCII repo paths.
    launch_ps1.write_text(
        _render_template("launch.ps1.j2", settings, agent_repos), encoding="utf-8-sig"
    )

    # 5. .gitignore (excludes the local override)
    gitignore.write_text(_GITIGNORE, encoding="utf-8")

    # 6. platform.yaml copy (otaman-init-dev-scaffold amendment #1)
    if platform_yaml_source is not None and platform_yaml_source.is_file():
        # Only copy if source != target (skip self-copy when launcher_dir
        # already contains platform.yaml — defensive)
        platform_copy = output_dir / "platform.yaml"
        if platform_yaml_source.resolve() != platform_copy.resolve():
            shutil.copy2(platform_yaml_source, platform_copy)

    return GeneratorResult(
        settings_yaml=settings_yaml,
        preserved=tuple(preserved),
        local_example=local_example,
        launch_sh=launch_sh,
        launch_ps1=launch_ps1,
        gitignore=gitignore,
        launcher_dir=output_dir,
        platform_yaml_copy=platform_copy,
    )


__all__ = ["generate", "GeneratorResult"]
