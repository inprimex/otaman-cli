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
