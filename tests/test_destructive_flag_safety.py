"""destructive-flag-safety 1.1-1.4 — a parser must refuse what it does not know.

`otaman init` refused unknown flags; `cleanup` and `migrate` ended their hand-rolled
argv loop with

    else:
        positional.append(a)

so a token the parser did not know became a POSITIONAL instead of a refusal. The
consequence differs per verb and is silent in all three:

* `otaman cleanup --dryrun` — `positional` was collected and never read, so the typo
  vanished and the archive ran for real.
* `otaman migrate --dryrun` — `args[0]` is the otaman folder NAME, so the typo became
  the name of the folder a live layout was moved into.
* `otaman migrate --help` — migrate had NO help guard at all, so `--help` fell through
  to the loop; with `--yes` also present the confirm gate was satisfied and the move
  ran (`shutil.rmtree` + `src.unlink()`). The 2026-10-03 `cleanup --help` incident,
  live in a second verb.

1.2 also turned up a flag that asserted more than it did: `_print_cleanup_usage` has
always advertised `--days N` and `--delete-days N`, and NEITHER was forwarded to
`cleanup-bus.py` — both went into the unread `positional` sink, so `--days 7` archived
at the 30-day default. Covered here because the known-flag set is what exposed it: a
set honest about what the parser accepts cannot list a flag that does nothing.
"""

from __future__ import annotations

import pytest

from otaman_cli.commands import unknown_flags


class TestTheSharedHelper:
    """1.1 — one home, so the three loops cannot drift apart again."""

    KNOWN = frozenset({"--dry-run", "--purge"})

    @pytest.mark.parametrize(
        "token",
        ["--dryrun", "--dry_run", "--dry-run=true", "--DRY-RUN", "-dry-run", "--nope"],
    )
    def test_a_flag_shaped_token_it_does_not_know_is_named(self, token: str):
        assert unknown_flags([token], self.KNOWN) == [token]

    @pytest.mark.parametrize("token", ["-", "-5", "-0.5", "30", "some-repo", ""])
    def test_what_is_not_a_mistyped_flag_passes(self, token: str):
        """A bare `-` is a stdin placeholder and `-5` is a number. Refusing either
        would break real arguments, which is how a safety fix breaks a surface."""
        assert unknown_flags([token], self.KNOWN) == []

    def test_known_flags_pass(self):
        assert unknown_flags(["--dry-run", "--purge"], self.KNOWN) == []

    def test_offenders_come_back_in_order_deduped(self):
        args = ["--zzz", "--dry-run", "--aaa", "--zzz"]
        assert unknown_flags(args, self.KNOWN) == ["--zzz", "--aaa"]

    def test_it_reports_rather_than_printing(self):
        """Returning the tokens is what lets each verb name its own usage — a helper
        that printed would force one message on three different commands."""
        assert unknown_flags(["--x"], self.KNOWN) == ["--x"]


def _fingerprint(root) -> str:
    """A hash of every file path + size under *root*, so any write shows up."""
    import hashlib

    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        h.update(str(p.stat().st_size if p.is_file() else -1).encode())
    return h.hexdigest()


@pytest.fixture
def program(tmp_path, monkeypatch):
    """A program with one archivable bus message, so cleanup has work to do."""
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text('project: demo\nversion: "1.0"\nrepos: []\n')
    msg = root / ".agents" / "bus" / "active" / "20200101T000000-a-to-b-old.md"
    msg.write_text(
        "---\nid: 20200101T000000-old\nfrom: a\nto: b\ntype: info\n"
        "timestamp: 2020-01-01T00:00:00Z\nstatus: resolved\n---\n\nold\n"
    )
    return root


class TestTheVerbsRefuseBeforeActing:
    """1.2 — the refusal must land BEFORE the destructive work, not after."""

    def test_cleanup_refuses_an_unknown_flag_and_archives_nothing(self, program, monkeypatch):
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        before = _fingerprint(program)

        rc = mod.cmd_cleanup(["--dryrun"])

        assert rc == 2
        assert _fingerprint(program) == before, "a typo'd --dry-run still archived"

    def test_cleanup_names_the_offending_token(self, program, monkeypatch, capsys):
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)

        mod.cmd_cleanup(["--dryrun"])

        out = capsys.readouterr().out
        assert "--dryrun" in out, "the refusal did not say WHICH token (1.1)"

    def test_cleanup_still_accepts_what_its_usage_advertises(self, program, monkeypatch):
        """The control. A known set that omitted the documented value flags would
        refuse correct usage — worse than the hole it closes."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)

        rc = mod.cmd_cleanup(["--days", "30", "--delete-days", "90", "--dry-run"])

        assert rc == 0

    def test_a_negative_value_token_is_not_mistaken_for_a_flag(self, program, monkeypatch):
        """`--days -5` — `-5` is the VALUE. Reporting it as an unknown flag is the
        obvious way to get this wrong."""
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)

        rc = mod.cmd_cleanup(["--days", "-5", "--dry-run"])

        assert rc == 0, "the value token was refused as a flag"

    def test_a_bad_value_is_diagnosed_as_a_value_not_as_an_unknown_flag(
        self, program, monkeypatch, capsys
    ):
        """`--days -x`: flag-shaped, not a number, and it is still the VALUE of
        `--days`. Both paths refuse, so a fingerprint test cannot tell them apart —
        what differs is what the operator is told. Without the value-stripping step
        the refusal reads "Unknown flag(s): -x", sending them to look for a flag they
        never passed instead of at the number they mistyped.
        """
        from otaman_cli.commands import cleanup as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        before = _fingerprint(program)

        rc = mod.cmd_cleanup(["--days", "-x"])

        assert rc == 2
        assert _fingerprint(program) == before
        out = capsys.readouterr().out
        assert "takes a number of days" in out, (
            f"diagnosed as an unknown flag rather than a bad value: {out}"
        )
        assert "Unknown flag" not in out, out


class TestCleanupForwardsTheFlagsItAdvertises:
    """2.4/3.2 — `--days` and `--delete-days` reached nothing before this change."""

    def test_days_reaches_the_script_as_archive_days(self, program, monkeypatch):
        from otaman_cli.commands import cleanup as mod

        seen: list[str] = []

        def fake_run_script(name, *args, **kw):
            from types import SimpleNamespace

            seen.extend(args)
            return SimpleNamespace(returncode=0, stdout="{}", stderr=None)

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        monkeypatch.setattr(mod, "run_script", fake_run_script, raising=False)

        mod.cmd_cleanup(["--days", "7", "--delete-days", "14"])

        assert "--archive-days" in seen and "7" in seen, (
            f"--days was advertised but not forwarded: {seen}"
        )
        assert "--delete-days" in seen and "14" in seen, seen

    def test_the_default_is_not_forwarded_as_an_explicit_value(self, program, monkeypatch):
        """Absent means absent — the script owns its own default (and reads
        `communication.max_age_days` from platform.yaml when the flag is unset)."""
        from otaman_cli.commands import cleanup as mod

        seen: list[str] = []

        def fake_run_script(name, *args, **kw):
            from types import SimpleNamespace

            seen.extend(args)
            return SimpleNamespace(returncode=0, stdout="{}", stderr=None)

        monkeypatch.setattr(mod, "find_project_root", lambda: program, raising=False)
        monkeypatch.setattr(mod, "run_script", fake_run_script, raising=False)

        mod.cmd_cleanup([])

        assert "--archive-days" not in seen, (
            "an unset --days was forwarded, overriding platform.yaml's max_age_days"
        )


@pytest.fixture
def legacy_layout(tmp_path):
    """The old layout migrate acts on: platform.yaml + .agents/ in a non-git parent."""
    root = tmp_path / "program"
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text('project: demo\nversion: "1.0"\nrepos: []\n')
    (root / ".agents" / "knowledge").mkdir()
    (root / ".agents" / "knowledge" / "k.md").write_text("durable\n")
    return root


class TestHelpIsReachableAndWritesNothing:
    """1.4 — generalised from the `wants_help` property, not re-implemented."""

    @pytest.mark.parametrize(
        "argv",
        [
            ["--help"],
            ["-h"],
            ["help"],
            # The one that actually destroyed: migrate had no help guard, so `--help`
            # became a positional and `--yes` satisfied the confirm gate.
            ["--help", "--yes"],
            ["--yes", "--help"],
            ["-y", "-h"],
            # Help wins from anywhere, not just first.
            ["my-otaman", "--dry-run", "--help"],
        ],
    )
    def test_migrate_help_moves_nothing(self, argv, legacy_layout, monkeypatch):
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)
        before = _fingerprint(legacy_layout)

        rc = mod.cmd_migrate(argv)

        assert rc == 0, f"help was not reachable for {argv}"
        assert _fingerprint(legacy_layout) == before, (
            f"`otaman migrate {' '.join(argv)}` wrote to the layout it was asked about"
        )

    def test_migrate_help_actually_prints_usage(self, legacy_layout, monkeypatch, capsys):
        """Returning 0 without printing would pass the test above while leaving the
        operator with nothing — help must be help, not a silent no-op."""
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)

        mod.cmd_migrate(["--help"])

        out = capsys.readouterr().out
        assert "otaman migrate" in out and "--dry-run" in out, out

    def test_migrate_refuses_an_unknown_flag_before_moving(self, legacy_layout, monkeypatch):
        """`--dryrun` used to become `args[0]`, the NAME of the folder created."""
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)
        before = _fingerprint(legacy_layout)

        rc = mod.cmd_migrate(["--dryrun", "--yes"])

        assert rc == 2
        assert _fingerprint(legacy_layout) == before
        assert not (legacy_layout.parent / "--dryrun").exists(), "the typo became a directory name"

    def test_migrate_still_accepts_a_real_folder_name(self, legacy_layout, monkeypatch):
        """The control: stripping flags must not strip the positional it guards."""
        from otaman_cli.commands import migrate as mod

        monkeypatch.setattr(mod, "find_project_root", lambda: legacy_layout, raising=False)

        rc = mod.cmd_migrate(["demo-otaman", "--dry-run"])

        assert rc == 0, "a legitimate folder name was refused"
        assert not (legacy_layout.parent / "demo-otaman").exists(), "--dry-run wrote"


# destructive-flag-safety 1.3 (design D4) — `parse_known_args` DISCARDS what it does
# not recognise, which is the argparse spelling of `else: positional.append(a)`. Each
# surviving use is registered here with the reason it is safe. A use on a
# write-capable path is not registerable: fix it.
_PARSE_KNOWN_ARGS_REGISTER = {
    ("status_cluster.py", "cmd_fleet_status"): (
        "read-only fleet display — no write, no destructive effect. The cost of a "
        "discarded flag here is a mis-typed `--json` printing human output, not data "
        "loss. `cmd_set_status`, the write-capable verb in this same module, uses "
        "`parse_args` and refuses."
    ),
}


def _parse_known_args_sites() -> dict[tuple[str, str], int]:
    """Every `parse_known_args` call under commands/, as (module, enclosing def).

    AST, not grep: a grep cannot tell which function a call sits in, and the
    enclosing function is exactly what decides whether the call is on a
    write-capable path.
    """
    import ast
    from pathlib import Path

    import otaman_cli.commands as C

    sites: dict[tuple[str, str], int] = {}
    for path in sorted(Path(C.__file__).parent.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "parse_known_args"
                ):
                    sites[(path.name, node.name)] = inner.lineno
    return sites


class TestArgparseRefusesWhatItDoesNotKnow:
    """1.3 — confirm the subparsers refuse, and record the check."""

    def test_every_parse_known_args_use_is_registered_with_a_reason(self):
        unregistered = {
            site: line
            for site, line in _parse_known_args_sites().items()
            if site not in _PARSE_KNOWN_ARGS_REGISTER
        }
        assert not unregistered, (
            "`parse_known_args` DISCARDS unrecognised flags. Use `parse_args`, or "
            "register the site in _PARSE_KNOWN_ARGS_REGISTER with the reason it is "
            f"safe (read-only paths only): {unregistered}"
        )

    def test_the_register_has_no_stale_entries(self):
        """D4's stale-entry check: a register that outlives its sites stops being
        read, and the next real one slips in under a name nobody checks."""
        stale = set(_PARSE_KNOWN_ARGS_REGISTER) - set(_parse_known_args_sites())
        assert not stale, f"these sites are gone — drop them from the register: {sorted(stale)}"

    def test_the_write_capable_status_verb_refuses_an_unknown_flag(
        self, tmp_path, monkeypatch, capsys
    ):
        """The behavioural half. `set-status` writes a status record, and it is in
        the same module as the one registered use — so this asserts the register's
        claim rather than trusting it.

        Rooted at tmp_path: this verb WRITES, and the refusal landing before the
        write is the property under test — if it ever regresses, the test must not
        be the thing that touches the live program.
        """
        from otaman_cli.commands import status_cluster as mod

        (tmp_path / ".agents").mkdir()
        (tmp_path / "platform.yaml").write_text('project: t\nversion: "1.0"\nrepos: []\n')
        monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: tmp_path, raising=False)
        monkeypatch.setenv("OTAMAN_ROOT", str(tmp_path))

        rc = mod.cmd_set_status(["idle", "--taks", "typo"])

        assert rc == 2, "a mistyped --task was accepted by a write-capable verb"
        assert "Usage: otaman set-status" in capsys.readouterr().out
