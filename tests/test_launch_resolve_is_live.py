"""launcher-config-runtime-effect 1.1 — the launcher asks the CLI at RUNTIME.

`launch.sh.j2` baked the enabled-agent list at GENERATION time, so editing
`agents[].enabled` in launch-settings.yaml changed nothing until the launcher was
regenerated — and `otaman init --yes` then overwrote the edit. Together that left no
non-interactive path to enable a second agent (SCR 20261223T110024, approved).

Roman ruled option **(c)**: the launcher asks the `otaman` CLI rather than parsing
YAML, which preserves `launch.sh`'s declared dependency set (`otaman` + `tmux`,
stated at its line 3) — the property that exists so the launcher works when otaman is
half-broken, which is when agents most need starting.

(c) requires the resolver to ship in the wheel, so cli's copy becomes the live one
(spec-agent ruling 20261225T100157, point 4). It had to gain plugin's `plugin_dir`
wiring to do that, and wiring it up exposed two defects it had carried unexecuted —
see the classes below. The module had no production caller: only two test files
referenced it.
"""

from __future__ import annotations

from pathlib import Path

from otaman_cli.launch_resolve import emit_exports, main, resolve


def _program(tmp_path: Path, *, settings: str | None, platform: str, at_root: bool = False) -> Path:
    root = tmp_path / "meta"
    root.mkdir(parents=True, exist_ok=True)
    (root / "platform.yaml").write_text(platform, encoding="utf-8")
    if settings is not None:
        d = root if at_root else root / "launcher"
        d.mkdir(parents=True, exist_ok=True)
        (d / "launch-settings.yaml").write_text(settings, encoding="utf-8")
    return root


_PLATFORM = "project: demo\nversion: '1.0'\nrepos: []\n"
_AGENTS = (
    "version: 1\nagents:\n"
    "- name: spec-agent\n  enabled: true\n"
    "- name: cli-agent\n  enabled: false\n"
    "- name: core-agent\n  enabled: true\n"
)


class TestTheAgentListIsResolvedAtRuntime:
    def test_enabled_agents_come_from_the_file(self, tmp_path):
        """THE point of 1.1. Previously this list existed only inside a generated
        bash array."""
        root = _program(tmp_path, settings=_AGENTS, platform=_PLATFORM)

        state = resolve(root, "", "bash")

        assert state["agents_enabled"] == ["spec-agent", "core-agent"]
        assert state["agents_declared"] is True

    def test_it_is_exported_for_the_launcher_to_read(self, tmp_path):
        root = _program(tmp_path, settings=_AGENTS, platform=_PLATFORM)

        out = emit_exports(resolve(root, "", "bash"))

        assert "export OTAMAN_AGENTS_ENABLED='spec-agent core-agent'" in out

    def test_an_UNDECLARED_block_exports_nothing(self, tmp_path):
        """Absence is not emptiness. Every pre-existing launcher has no `agents:`
        block, and exporting an empty string would read as "no agents enabled" and
        silently stop the fleet — so the variable stays unset and the launcher keeps
        its baked fallback."""
        root = _program(tmp_path, settings="version: 1\n", platform=_PLATFORM)

        state = resolve(root, "", "bash")

        assert state["agents_declared"] is False
        assert "OTAMAN_AGENTS_ENABLED" not in emit_exports(state)

    def test_a_declared_block_with_none_enabled_DOES_export_empty(self, tmp_path):
        """The other side of the same distinction: declaring all-disabled is a
        choice, and it must be transmitted rather than silently ignored."""
        root = _program(
            tmp_path,
            settings="version: 1\nagents:\n- name: a\n  enabled: false\n",
            platform=_PLATFORM,
        )

        state = resolve(root, "", "bash")

        assert state["agents_declared"] is True
        assert state["agents_enabled"] == []
        assert "export OTAMAN_AGENTS_ENABLED=''" in emit_exports(state)


class TestPluginDirIsPorted:
    def test_a_real_plugin_dir_is_resolved_and_exported(self, tmp_path):
        """deploy-agent 20260916T205241: a bash-launched session had NO otaman slash
        commands and NO session hooks, because no launcher threaded this through."""
        tree = tmp_path / "plugin-tree"
        tree.mkdir()
        root = _program(
            tmp_path,
            settings="version: 1\n",
            platform=_PLATFORM + f"runner:\n  agent_bootstrap:\n    plugin_dir: {tree}\n",
        )

        state = resolve(root, "", "bash")

        assert state["plugin_dir"] == str(tree)
        assert f"export OTAMAN_PLUGIN_DIR='{tree}'" in emit_exports(state)

    def test_a_stale_path_is_treated_as_unset_not_a_crash(self, tmp_path):
        """Validated as `generate_agent_config.py`'s wiring check does: must expand
        to a real directory. A misconfigured path starts a session without the
        plugin — the pre-existing behaviour — rather than failing the launcher."""
        root = _program(
            tmp_path,
            settings="version: 1\n",
            platform=_PLATFORM + "runner:\n  agent_bootstrap:\n    plugin_dir: /nope/gone\n",
        )

        state = resolve(root, "", "bash")

        assert state["plugin_dir"] == ""
        assert "OTAMAN_PLUGIN_DIR" not in emit_exports(state)


class TestTheTwoDefectsItCarriedUnexecuted:
    """Both found by wiring the module to a verb and invoking it — the first time
    anything had. A module with no caller cannot fail, which is not the same as
    working."""

    def test_main_does_not_crash_on_the_root_flag(self, tmp_path, capsys):
        """`--otaman-root` maps to `args.otaman_root`; main() read
        `args.maestro_root`, which argparse never defines, so EVERY invocation
        raised AttributeError."""
        root = _program(tmp_path, settings=_AGENTS, platform=_PLATFORM)

        rc = main(["--otaman-root", str(root), "--shell", "bash"])

        assert rc == 0
        assert "OTAMAN_AGENTS_ENABLED" in capsys.readouterr().out

    def test_settings_are_found_where_the_generator_writes_them(self, tmp_path):
        """`init/generator.py` writes launch-settings.yaml into `<output_dir>` —
        `launcher/` by convention — and both resolvers looked only at the otaman
        root. On the live program the file was never found and every connection
        value resolved empty, with nothing saying so."""
        root = _program(tmp_path, settings=_AGENTS, platform=_PLATFORM)  # in launcher/

        assert resolve(root, "", "bash")["agents_enabled"] == ["spec-agent", "core-agent"]

    def test_the_root_layout_still_works(self, tmp_path):
        """Back-compat: otaman-plugin's launch-agents.sh passes
        `--otaman-root "$MAESTRO_ROOT"` and expects the root layout. Additive, so no
        existing caller changes behaviour."""
        root = _program(tmp_path, settings=_AGENTS, platform=_PLATFORM, at_root=True)

        assert resolve(root, "", "bash")["agents_enabled"] == ["spec-agent", "core-agent"]


class TestTheVerbExists:
    def test_launcher_resolve_dispatches(self, tmp_path, capsys):
        """(c) is "the launcher asks the CLI", so there has to be something to ask."""
        from otaman_cli.commands.clone_launcher_setagent import cmd_launcher

        root = _program(tmp_path, settings=_AGENTS, platform=_PLATFORM)

        rc = cmd_launcher(["resolve", "--otaman-root", str(root)])

        assert rc == 0
        assert "OTAMAN_AGENTS_ENABLED" in capsys.readouterr().out

    def test_it_is_a_subcommand_not_a_new_top_level_verb(self):
        """program-creation-one-door 2.4 requires the count of spellings to fall. A
        resolver is not a creation path, but adding a top-level spelling while that
        is being enforced is the wrong direction."""
        import otaman_cli.commands as C

        assert "launcher" in C.registered_names()
        assert "launch-resolve" not in C.registered_names()
        assert "launcher-resolve" not in C.registered_names()
