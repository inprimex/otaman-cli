"""`otaman scan --promote` — pcod 4.13, ruled option 3 (spec-agent 20261227T041538).

The gap was NOT "no verb accepts a config". `otaman init <platform.yaml> --yes`
already does, measured 20261226T102151. The gap was that the config must already
SIT at the program root: `scan` wrote `platform.yaml.draft` and promoting it was
step 3 of scan's own printed instructions — a shell `mv`, the only non-otaman step
in the sequence, and a hard human gate inside an E2E required to run unattended.

Two constraints from the ruling, both pinned here:

1. EXPLICIT, never the default. Without the flag `scan` still writes the draft —
   that affordance exists so a human can read a generated config before it becomes
   the program's definition.
2. REFUSES to overwrite an existing `platform.yaml`, BY NAME, exit non-zero.
   `scan` is in the write-capable register and this flag gives it a write on a
   path it previously left to the operator. A promote that silently replaced a
   program's definition is a destructive-flag-safety instance in the making.

THE ORACLE IS THE FILESYSTEM. Every test below asserts which files exist
afterwards, not which sentence was printed — a refusal that says the right thing
and clobbers anyway is the failure that matters.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

import otaman_cli.commands.scan as SCAN

DRAFT = "platform.yaml.draft"


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """A scan whose repo-discovery subprocess is stubbed to produce a draft.

    `cmd_scan` builds its report from `run_script("discover-repos.py", ...)`
    parsed as JSON — found by reading the function, after a first version of this
    fixture guessed at an internal name and stubbed nothing. The draft is written
    by the fake so the promote path has a real file to move.

    `_find_existing_otaman_project` is also stubbed: the otaman folder lives under
    the scan root, which the real detector reads as "already an otaman project"
    and short-circuits before any draft is produced.
    """
    import json as _json

    otaman_dir = tmp_path / "demo-otaman"
    otaman_dir.mkdir()
    draft = otaman_dir / DRAFT

    class _Result:
        returncode = 0
        stderr = ""

        @property
        def stdout(self):
            return _json.dumps(
                {
                    "draft_path": str(draft),
                    "maestro_dir": str(otaman_dir),
                    "repos": [{"name": "a", "path": "../a", "owner": "a-agent"}],
                    "warnings": [],
                }
            )

    def fake_run_script(name, *_a, **_k):
        if name.startswith("discover-repos"):
            if "--dry-run" not in _a:
                draft.write_text("project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8")
            return _Result()
        return _Result()

    monkeypatch.setattr(SCAN, "run_script", fake_run_script, raising=True)
    monkeypatch.setattr(SCAN, "_find_existing_otaman_project", lambda _r: None, raising=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path, otaman_dir, draft


def _scan(argv):
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = SCAN.cmd_scan(argv)
    return rc, buf.getvalue()


# ----------------------------------------------------------------- the flag


def test_promote_is_a_known_flag() -> None:
    """A flag `scan` does not know becomes the DIRECTORY TO SCAN (dfs 1.2), so
    an unregistered `--promote` would be scanned as a path."""
    assert "--promote" in SCAN._SCAN_FLAGS


def test_promote_is_not_the_default() -> None:
    """Constraint 1, as an identity check on the parser: the variable starts False
    and only the flag sets it."""
    import inspect

    src = inspect.getsource(SCAN.cmd_scan)
    assert "promote = False" in src, "promote no longer defaults to off"
    assert 'args[i] == "--promote"' in src, "nothing sets promote from argv"


# ------------------------------------------------------- refuses to clobber


def test_promote_REFUSES_when_platform_yaml_exists(staged) -> None:
    """Constraint 2, and the one worth the most. The oracle is the bytes on disk."""
    _root, otaman_dir, _draft = staged
    existing = otaman_dir / "platform.yaml"
    existing.write_text("project: THE-REAL-PROGRAM\n", encoding="utf-8")

    rc, out = _scan([".", "--promote"])

    assert existing.read_text(encoding="utf-8") == "project: THE-REAL-PROGRAM\n", (
        "the existing platform.yaml was overwritten — a program definition was "
        "replaced by a generated draft"
    )
    assert rc != 0, f"a refusal must exit non-zero, got {rc}"
    assert "platform.yaml" in out and "Refusing to promote" in out, (
        f"the refusal does not name the file it declined to overwrite: {out[-400:]}"
    )


def test_the_draft_survives_a_refusal(staged) -> None:
    """A refusal that also destroyed the draft would leave the operator with
    nothing to merge."""
    _root, otaman_dir, draft = staged
    (otaman_dir / "platform.yaml").write_text("project: real\n", encoding="utf-8")

    _scan([".", "--promote"])

    assert draft.is_file(), "the draft was consumed by a refused promote"


# ------------------------------------------------------------- promotes


def test_promote_renames_the_draft(staged) -> None:
    _root, otaman_dir, draft = staged

    rc, out = _scan([".", "--promote"])

    target = otaman_dir / "platform.yaml"
    assert target.is_file(), f"platform.yaml was not created: {out[-300:]}"
    assert not draft.exists(), "the draft remains beside the promoted file"
    assert "project: demo" in target.read_text(encoding="utf-8")
    assert rc == 0, f"a successful promote must exit 0, got {rc}"


def test_without_the_flag_the_draft_is_left_alone(staged) -> None:
    """Constraint 1. The default path must be byte-for-byte what it was."""
    _root, otaman_dir, draft = staged

    rc, out = _scan(["."])

    assert draft.is_file(), "the draft is missing from a run that did not ask to promote"
    assert not (otaman_dir / "platform.yaml").exists(), (
        "scan promoted without being asked — the review affordance is gone"
    )
    assert rc == 0
    assert "mv platform.yaml.draft" in out, (
        "the manual instructions were removed from the un-promoted path"
    )


# --------------------------------------------------------------- dry-run


def test_dry_run_with_promote_writes_nothing(staged) -> None:
    _root, otaman_dir, _draft = staged

    rc, out = _scan([".", "--promote", "--dry-run"])

    assert not (otaman_dir / "platform.yaml").exists(), "a --dry-run promote wrote the file"
    assert rc == 0
    assert "promote" in out.lower(), f"the preview does not mention promotion: {out[-300:]}"


def test_dry_run_promote_previews_the_REFUSAL_when_it_would_refuse(staged) -> None:
    """A preview that promises a promote it would refuse is worse than no preview."""
    _root, otaman_dir, _draft = staged
    (otaman_dir / "platform.yaml").write_text("project: real\n", encoding="utf-8")

    _rc, out = _scan([".", "--promote", "--dry-run"])

    assert "REFUSE" in out, f"the preview does not warn that it would refuse: {out[-400:]}"


# --------------------------------------------------- the meaningless combo


def test_promote_with_update_is_refused_not_ignored(staged) -> None:
    """`--update` writes platform.yaml.updated and produces no draft, so there is
    nothing to promote. Silently ignoring the flag is the swallow this verb was
    already fixed for once."""
    _root, otaman_dir, _draft = staged

    rc, out = _scan([".", "--promote", "--update"])

    assert rc == 2, f"the combination was accepted: rc={rc}"
    assert "--promote" in out and "--update" in out, (
        f"the refusal does not name both flags: {out[-300:]}"
    )
    assert not (otaman_dir / "platform.yaml").exists()
