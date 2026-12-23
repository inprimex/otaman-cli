"""destructive-flag-safety 2.2 / design D2 — safe by default, act on `--apply`.

D2: "A write-capable command previews by default and acts on an affirmative flag,
following `add-user --apply`. Where inverting a shipped default would break existing
callers, the command MUST still satisfy D1 and D3."

`cleanup` is the first inversion and the proposal's own motivating example. It
archives LIVE bus messages and, with `--purge`, deletes archived months permanently.
D1 (#312) stopped a mistyped safety flag from being swallowed; it could not change
what happens when no safety flag is passed at all, which is where the harm sat:
`otaman cleanup --help` archived 12 live messages on 2026-10-03.

**Why inverting is safe for this verb, measured 2026-12-23.** No script, hook,
launcher or crontab in otaman-meta, otaman-plugin or otaman-core invokes
`otaman cleanup`; every fleet-wide mention is a doc, a comment or a knowledge entry.
`otaman status` reaches `cleanup-bus.py` directly rather than through this verb, so
its behaviour is untouched. That measurement is what D2's fallback clause turns on,
so it is asserted here rather than asserted once in a commit message: see
`test_the_inversion_does_not_reach_the_script_behind_status`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest


def _fingerprint(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        h.update(str(p.stat().st_size if p.is_file() else -1).encode())
    return h.hexdigest()


@pytest.fixture
def program(tmp_path):
    """A program whose bus holds one OLD, ACKED message — real work for cleanup.

    The ack file is what makes it archivable. Without it cleanup declines (the
    message is "old enough to archive but waiting on an ack") and every assertion
    below passes for the wrong reason:
    `test_apply_actually_archives` is the one that catches that.
    """
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "registry").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: t\nversion: '1.0'\nrepos:\n  - name: r\n    path: ../r\n    owner: cli-agent\n",
        encoding="utf-8",
    )
    (root / ".agents" / "registry" / "agents.yaml").write_text(
        "agents:\n  cli-agent:\n    repo: r\n", encoding="utf-8"
    )
    stem = "20260501T100000-core-agent-to-human-old"
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: core-agent\nto: human\npriority: normal\ntype: info\n"
        "timestamp: 2026-05-01T10:00:00+00:00\nstatus: pending\n---\n\n## Subject: old\nb\n",
        encoding="utf-8",
    )
    (root / ".agents" / "bus" / "active" / "acks" / f"{stem}.human.ack").write_text(
        "resolved\n", encoding="utf-8"
    )
    return root


class TestCleanupPreviewsByDefault:
    def test_a_bare_invocation_writes_nothing(self, program, monkeypatch):
        """THE inversion. `otaman cleanup` with no flags used to archive."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        before = _fingerprint(program)

        rc = mod.cmd_cleanup([])

        assert rc == 0
        assert _fingerprint(program) == before, "a bare `otaman cleanup` still archived"

    def test_apply_actually_archives(self, program, monkeypatch):
        """The control. A preview-by-default that can never act is a broken verb,
        not a safe one — this is the half that makes the test above meaningful."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        before = _fingerprint(program)

        rc = mod.cmd_cleanup(["--apply"])

        assert rc == 0
        assert _fingerprint(program) != before, "--apply archived nothing"

    def test_the_preview_says_how_to_act(self, program, monkeypatch, capsys):
        """no-silent-success: a preview that does not name the affirmative flag is a
        silent no-op wearing a report. The operator decides what to type next from
        this output."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)

        mod.cmd_cleanup([])

        out = capsys.readouterr().out
        assert "PREVIEW" in out, out
        assert "--apply" in out, "the preview never named the flag that acts"

    def test_dry_run_is_still_accepted_and_still_previews(self, program, monkeypatch):
        """`--dry-run` is in shipped docs and in operators' fingers. It now names the
        default instead of overriding it, and must not become an unknown flag."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        before = _fingerprint(program)

        rc = mod.cmd_cleanup(["--dry-run"])

        assert rc == 0, "--dry-run became an unknown flag"
        assert _fingerprint(program) == before

    def test_the_usage_admits_dry_run_now_changes_nothing(self, program, monkeypatch, capsys):
        """D3's spirit: a flag that silently became meaningless is its own small
        dishonesty. Keeping it is right; keeping it quiet is not."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)

        mod.cmd_cleanup(["--help"])

        out = capsys.readouterr().out
        assert "--apply" in out and "default is a preview" in out, out
        assert "changes nothing" in out, "the usage does not say --dry-run is now a no-op"

    def test_purge_alone_destroys_nothing(self, program, monkeypatch):
        """The combination that matters most. `--purge` is the irreversible one, and
        on its own it is now a preview — `--apply` is required to destroy."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        before = _fingerprint(program)

        rc = mod.cmd_cleanup(["--purge"])

        assert rc == 0
        assert _fingerprint(program) == before, "`--purge` destroyed without --apply"


class TestAPreviewCreatesNoDirectories:
    """D3 — `--dry-run` means the command writes NOTHING, directories included.

    Found while writing the inversion above: a preview created
    `.agents/bus/active/acks` and `.agents/bus/archive` and then printed
    "no changes made". Two empty directories is not data loss, which is exactly why
    it survived — but `--dry-run` is trusted about large things because it is
    believed about small ones, and this verb is the one that already destroyed data
    once. `cleanup_bus.cleanup` now gates every `mkdir` on `not dry_run`, and the
    later reads of `archive/` tolerate its absence rather than re-creating it.
    """

    def test_a_preview_on_a_fresh_bus_creates_nothing(self, tmp_path):
        """The bare-bus case, where the directories do not exist yet — the only
        shape in which the defect is observable at all."""
        from otaman_cli.cleanup_bus import cleanup

        root = tmp_path / "meta"
        (root / ".agents" / "bus" / "active").mkdir(parents=True)
        (root / "platform.yaml").write_text("project: t\nversion: '1.0'\n")
        before = _fingerprint(root)

        cleanup(root, dry_run=True)

        assert _fingerprint(root) == before, "a dry run created directories"
        assert not (root / ".agents" / "bus" / "archive").exists()
        assert not (root / ".agents" / "bus" / "active" / "acks").exists()

    def test_a_real_run_still_creates_what_it_needs(self, tmp_path):
        """The control: gating the mkdirs must not break the acting path."""
        from otaman_cli.cleanup_bus import cleanup

        root = tmp_path / "meta"
        (root / ".agents" / "bus" / "active").mkdir(parents=True)
        (root / "platform.yaml").write_text("project: t\nversion: '1.0'\n")

        report = cleanup(root, dry_run=False)

        assert (root / ".agents" / "bus" / "archive").is_dir()
        assert (root / ".agents" / "bus" / "active" / "acks").is_dir()
        assert report["archive_count"] == 0

    def test_a_preview_reports_the_migration_it_would_do(self, tmp_path):
        """The flat-to-active migration MOVES files. A dry run must report the count
        without performing it — reporting 0 would be the opposite failure, a preview
        that hides work it is about to do."""
        from otaman_cli.cleanup_bus import cleanup

        root = tmp_path / "meta"
        bus = root / ".agents" / "bus"
        bus.mkdir(parents=True)
        (root / "platform.yaml").write_text("project: t\nversion: '1.0'\n")
        for n in ("20260101T000000-a-to-b-one.md", "20260101T000001-a-to-b-two.md"):
            (bus / n).write_text("---\nid: x\n---\n\nbody\n")
        before = _fingerprint(root)

        report = cleanup(root, dry_run=True)

        assert report["migrated"] == 2, report
        assert _fingerprint(root) == before, "the dry run performed the migration"
        assert (bus / "20260101T000000-a-to-b-one.md").is_file(), "the file was moved"


@pytest.fixture
def legacy_layout(tmp_path):
    """The old layout migrate acts on: platform.yaml + .agents/ in a non-git parent."""
    root = tmp_path / "program"
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text('project: demo\nversion: "1.0"\nrepos: []\n')
    (root / ".agents" / "knowledge").mkdir()
    (root / ".agents" / "knowledge" / "k.md").write_text("durable\n")
    return root


class TestMigratePreviewsByDefault:
    """2.2 for the second verb the proposal names as destructive by nature.

    `migrate` was already the safest of the three: `confirm_destructive_operation`
    prompts on a TTY and refuses outright when there is none. It still failed D2,
    because the default was "act, after asking" and `--yes` is a confirm-SKIP rather
    than an act-affirmative — so one flag took it from "ask me" to `shutil.rmtree`.
    The flags now layer: `--apply` decides whether to act, `--yes` whether to ask.
    """

    def test_a_bare_invocation_moves_nothing(self, legacy_layout, monkeypatch):
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)
        before = _fingerprint(legacy_layout)

        rc = mod.cmd_migrate([])

        assert rc == 0
        assert _fingerprint(legacy_layout) == before

    def test_the_preview_names_the_flag_that_acts(self, legacy_layout, monkeypatch, capsys):
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)

        mod.cmd_migrate([])

        out = capsys.readouterr().out
        assert "PREVIEW" in out and "--apply" in out, out

    def test_dry_run_is_still_accepted(self, legacy_layout, monkeypatch):
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)
        before = _fingerprint(legacy_layout)

        rc = mod.cmd_migrate(["--dry-run"])

        assert rc == 0, "--dry-run became an unknown flag"
        assert _fingerprint(legacy_layout) == before

    def test_the_usage_says_yes_alone_no_longer_migrates(self, legacy_layout, monkeypatch, capsys):
        """The one an operator with `--yes` in their shell history needs to read."""
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)

        mod.cmd_migrate(["--help"])

        out = capsys.readouterr().out
        assert "--apply" in out and "default is a preview" in out, out
        assert "--yes alone no longer migrates" in out, out


# ---------------------------------------------------------------------------
# 2.2, the remaining five verbs. Two were D1 gaps the task did not name, two take
# D2's fallback with a stated reason, and one inverts outright.
# ---------------------------------------------------------------------------


class TestScanWasAFourthHandRolledLoop:
    """1.2 in a verb task 1.2 did not list.

    The task named three hand-rolled loops (init, cleanup, migrate). `scan.py` has
    the same `else: positional.append(...)` shape and `positional[0]` is the
    DIRECTORY TO SCAN, so `otaman scan --dryrun` scanned a directory literally named
    `--dryrun`. The 2026-10-03 incident note already recorded that `otaman scan
    --help` wrote too, so the verb was known to be in this family.
    """

    def test_a_typod_flag_is_refused_not_scanned(self, tmp_path, monkeypatch, capsys):
        from otaman_cli.commands.scan import cmd_scan

        monkeypatch.chdir(tmp_path)

        rc = cmd_scan(["--dryrun"])

        assert rc == 2
        out = capsys.readouterr().out
        assert "--dryrun" in out
        assert "--dryrun" not in str(list(tmp_path.iterdir())), "it scanned the typo"

    def test_the_project_flag_the_usage_advertises_actually_works(self, tmp_path, monkeypatch):
        """`--project NAME` was in the usage text and only `--name` was parsed, so
        anyone who followed the help had their flag swallowed into the scan path.
        Same class as cleanup's unforwarded `--days`.

        A repo must exist for scan to reach a 0 at all — on an empty directory it
        returns 1 whatever the flags, which would pass this test for the wrong
        reason if the fixture were bare.
        """
        from otaman_cli.commands.scan import cmd_scan

        (tmp_path / "repo-a" / ".git").mkdir(parents=True)
        monkeypatch.chdir(tmp_path)

        rc = cmd_scan(["--project", "demo"])

        # The EFFECT, not the exit code. `rc == 0` alone proves nothing here: with
        # `--project` in the known-flag set but unhandled by the loop, it is swallowed
        # into the scan path and the command still exits 0 — which is exactly how the
        # first version of this test passed against a sabotage that removed the alias.
        assert rc == 0, "the documented --project was refused"
        assert (tmp_path / "demo-otaman").is_dir(), (
            "--project did not name the folder; it was swallowed as a positional"
        )

    def test_the_alias_and_the_documented_name_agree(self, tmp_path, monkeypatch):
        """Both spellings must work, or the fix is just a different lie."""
        from otaman_cli.commands.scan import cmd_scan

        (tmp_path / "repo-a" / ".git").mkdir(parents=True)
        monkeypatch.chdir(tmp_path)

        assert cmd_scan(["--name", "alpha"]) == 0
        assert (tmp_path / "alpha-otaman").is_dir(), "--name stopped working"
        assert cmd_scan(["--project", "beta"]) == 0
        assert (tmp_path / "beta-otaman").is_dir(), "--project and --name disagree"

    def test_the_usage_says_scan_acts(self, tmp_path, monkeypatch, capsys):
        """D2's fallback arm. `scan` is step 1 of three published walkthroughs and
        the getting-started path (9 docs), so it keeps its default — and D2 requires
        the fallback to SAY so rather than stay quiet."""
        from otaman_cli.commands.scan import cmd_scan

        monkeypatch.chdir(tmp_path)

        cmd_scan(["--help"])

        out = capsys.readouterr().out
        assert "ACTS WITHOUT CONFIRMATION" in out, out


class TestSyncReposPreviewsByDefault:
    """A FIFTH hand-rolled loop with the same fall-through — here `positional[0]`
    becomes the program ROOT — plus the 2.2 inversion."""

    @pytest.fixture
    def meta(self, tmp_path):
        root = tmp_path / "prog-meta"
        (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
        (root / "platform.yaml").write_text(
            "project: p\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
        )
        return root

    def test_a_typod_flag_is_refused(self, meta, capsys):
        from otaman_cli.commands.sync_repos import cmd_sync_repos

        rc = cmd_sync_repos(["--dryrun", "--path", str(meta)])

        assert rc == 2
        assert "--dryrun" in capsys.readouterr().out

    def test_a_bare_invocation_previews(self, meta, capsys):
        from otaman_cli.commands.sync_repos import cmd_sync_repos

        rc = cmd_sync_repos(["--path", str(meta)])

        assert rc == 0
        assert "preview" in capsys.readouterr().out.lower()

    def test_help_is_reachable_and_names_apply(self, meta, capsys):
        from otaman_cli.commands.sync_repos import cmd_sync_repos

        rc = cmd_sync_repos(["--help"])

        assert rc == 0
        out = capsys.readouterr().out
        assert "--apply" in out and "PREVIEWS BY DEFAULT" in out, out


class TestUpgradeHelpIsReachable:
    """1.4 — `otaman upgrade --help` printed "Unknown flag: --help" and exited 1.

    Refusing is better than acting, which is why this never cost anything. But a
    command whose help cannot be read is a command whose safety flags cannot be
    discovered either, and this one git-pulls and re-inits every registered
    launcher, possibly over SSH.
    """

    @pytest.mark.parametrize("flag", ["--help", "-h", "help"])
    def test_help_returns_zero_and_prints_usage(self, flag, capsys):
        from otaman_cli.commands.upgrade import cmd_upgrade

        rc = cmd_upgrade([flag])

        assert rc == 0, f"`otaman upgrade {flag}` was refused rather than answered"
        assert "Usage: otaman upgrade" in capsys.readouterr().out

    def test_the_usage_says_upgrade_acts(self, capsys):
        """D2's fallback arm: `otaman upgrade` is printed AT operators as the remedy
        when something is already broken (otaman-plugin specs_drain.py:121,
        servers/bus_server.py:736), so a two-step remedy is the wrong trade."""
        from otaman_cli.commands.upgrade import cmd_upgrade

        cmd_upgrade(["--help"])

        assert "ACTS WITHOUT CONFIRMATION" in capsys.readouterr().out


class TestProgramActionHelpIsReachable:
    """1.4 at the ACTION level. `otaman program --help` worked and
    `otaman program archive --help` did not, which is how it went unnoticed: the
    verb has help, just not for the action you are about to run."""

    @pytest.mark.parametrize("action", ["archive", "unarchive", "suspend"])
    def test_action_help_returns_zero(self, action, capsys):
        from otaman_cli.commands.program import cmd_program

        rc = cmd_program([action, "--help"])

        assert rc == 0, f"`otaman program {action} --help` was refused"
        assert f"otaman program {action}" in capsys.readouterr().out

    def test_a_transition_states_the_human_gate(self, capsys):
        """D2's fallback arm, and why it IS a fallback: `confirm_human_decision` has
        no `--yes` escape, so there is no destructive default for an affirmative flag
        to protect. Adding `--apply` would put a flag in front of a gate a human must
        already pass."""
        from otaman_cli.commands.program import cmd_program

        cmd_program(["archive", "--help"])

        out = capsys.readouterr().out
        assert "REQUIRES HUMAN CONFIRMATION" in out and "no --yes" in out, out


class TestClearFragmentsPreviewsByDefault:
    """2.2 for the one verb of the five that inverts outright.

    `release clear-fragments` `unlink()`s changelog fragments and git-commits the
    deletion, and it ran that way with no flag at all. The content-hash check already
    protected fragments EDITED since the cut — but an unedited one was deleted on a
    bare invocation, and the operator reaches for this verb while reading a
    `fragments-consumed` signal, i.e. with a manifest path they have just pasted and
    not necessarily checked against the repo they are standing in.
    """

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        """A git repo plus a manifest built by CORE's builder, not a hand-written
        dict. The schema belongs to `otaman_core.changelog_manifest`; a local copy of
        it would pass this test while the real verb reads something else."""
        import json
        import subprocess

        from otaman_core.changelog_manifest import build_manifest, record_fragment, to_dict

        root = tmp_path / "otaman-cli"
        (root / "changelog.d").mkdir(parents=True)
        body = "shipped thing\n"
        (root / "changelog.d" / "101.feature.md").write_text(body, encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)

        frag = record_fragment("otaman-cli", "101.feature.md", body)
        mf = tmp_path / "manifest.json"
        mf.write_text(json.dumps(to_dict(build_manifest("v1.2.0", (frag,)))), encoding="utf-8")
        monkeypatch.chdir(root)
        return root, mf

    def test_a_bare_invocation_deletes_nothing(self, repo, capsys):
        from otaman_cli.commands.release import cmd_release

        root, mf = repo

        rc = cmd_release(["clear-fragments", str(mf), "--repo", "otaman-cli", "--no-commit"])

        assert rc == 0
        assert (root / "changelog.d" / "101.feature.md").is_file(), "deleted without --apply"
        assert "PREVIEW" in capsys.readouterr().out

    def test_apply_deletes(self, repo):
        """The control — a preview-only verb would be broken, not safe."""
        from otaman_cli.commands.release import cmd_release

        root, mf = repo

        rc = cmd_release(
            ["clear-fragments", str(mf), "--repo", "otaman-cli", "--no-commit", "--apply"]
        )

        assert rc == 0
        assert not (root / "changelog.d" / "101.feature.md").exists(), "--apply deleted nothing"

    def test_dry_run_is_still_accepted(self, repo):
        from otaman_cli.commands.release import cmd_release

        root, mf = repo

        rc = cmd_release(
            ["clear-fragments", str(mf), "--repo", "otaman-cli", "--no-commit", "--dry-run"]
        )

        assert rc == 0
        assert (root / "changelog.d" / "101.feature.md").is_file()


class TestTheInteractiveConsoleAnswersHelp:
    """1.4 on the flagship entry point.

    `cmd_cli` tested only `args[0]` for help, so `["interactive", "--help"]` fell
    past it into `run_console`, where `-i` reaches tmux before anything parses
    `--help`. On a clean CE 0.5.24 box `otaman -i --help` answered
    `open terminal failed: not a terminal` — tmux's error, not ours, and no usage
    (spec-agent 20261223T092404).

    Launching a session is not destructive, so this is a DISCOVERY fix: the entry
    point baked into every generated CLAUDE.local.md on the fleet could not tell you
    it takes `--path` or `--no-seat`.
    """

    @pytest.mark.parametrize(
        "argv",
        [
            ["interactive", "--help"],
            ["interactive", "-h"],
            ["interactive", "help"],
            ["console", "--help"],
            # help wins from anywhere, not just first
            ["interactive", "--no-seat", "--help"],
        ],
    )
    def test_help_prints_usage_and_launches_nothing(self, argv, monkeypatch, capsys):
        from otaman_cli.commands import cli_group

        launched: list[list[str]] = []
        monkeypatch.setattr(
            "otaman_cli.console.launch.run_console",
            lambda rest: launched.append(rest) or 0,
            raising=False,
        )

        rc = cli_group.cmd_cli(argv)

        assert rc == 0, f"`otaman cli {' '.join(argv)}` did not answer help"
        assert not launched, "the console was launched while help was asked for"
        assert "Usage: otaman cli interactive" in capsys.readouterr().out

    def test_the_guard_sits_in_the_shared_home_not_on_one_alias(self):
        """`otaman -i`, `--interactive`, `cli interactive` and `cli console` all
        route through `_cmd_cli_interactive`. A guard on the top-level alias would
        have fixed exactly one of the four spellings."""
        import inspect

        from otaman_cli.commands import cli_group

        src = inspect.getsource(cli_group._cmd_cli_interactive)
        assert "wants_help" in src, "the help guard is not in the shared home"

    def test_without_help_it_still_launches(self, monkeypatch):
        """The control — a console that can never open is not a fixed console."""
        from otaman_cli.commands import cli_group

        launched: list[list[str]] = []
        monkeypatch.setattr(
            "otaman_cli.console.launch.run_console",
            lambda rest: launched.append(rest) or 0,
            raising=False,
        )

        cli_group.cmd_cli(["interactive", "--no-seat"])

        assert launched == [["--no-seat"]], launched


class TestInitUsageListsTheFlagThatActs:
    """`--yes` was the ONE flag init's usage omitted, and the only one that makes it
    non-interactive — so headless program creation was undiscoverable from the CLI
    (spec-agent E2E, 20261223T094905).

    The inverse of #312's and #314's advertised-but-unparsed flags: here the parser
    honours a flag the help never mentions, which is just as untrue a help text.
    """

    def test_yes_is_documented(self, capsys):
        from otaman_cli.commands.init import cmd_init

        cmd_init(["--help"])

        out = capsys.readouterr().out
        assert "--yes" in out, "the only non-interactive flag is still undocumented"

    def test_every_flag_the_parser_accepts_is_in_the_usage(self, capsys):
        """The general property, so the next flag added cannot go unlisted. Asserted
        against `_INIT_FLAGS` — the parser's own set — rather than a second list."""
        from otaman_cli.commands.init import _INIT_FLAGS, cmd_init

        cmd_init(["--help"])
        out = capsys.readouterr().out

        missing = sorted(f for f in _INIT_FLAGS if f not in out)
        assert not missing, f"accepted by the parser, absent from the usage: {missing}"
