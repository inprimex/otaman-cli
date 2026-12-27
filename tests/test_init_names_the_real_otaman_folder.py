"""`otaman init --update` told every program it had written `otaman-meta/`.

Six message lines hardcoded the literal folder name, so a program whose otaman
folder is called anything else was named the wrong directory. Measured by
spec-agent on installed v0.5.26 (unattended-agent-launch 5.9):

    [+] otaman-meta/.otaman/agent written (agent: human)

printed while the folder it actually wrote was `demo-otaman`.

`<slug>-otaman` is the canon (program-creation-one-door), so the hardcoded name
was wrong for every program except this fleet's own — and that canon exists
BECAUSE a hardcoded folder assumption already caused one bootstrap defect, which
makes this the second instance of the same cause.

THE ORACLE IS THAT THE MESSAGE TRACKS THE FOLDER, not that the literal is gone.
Deleting the string would satisfy "otaman-meta is absent" while naming nothing at
all, so the parametrisation below includes a folder genuinely NAMED `otaman-meta`
and requires that one to still be named correctly. A fix that cannot print
`otaman-meta` for a folder called `otaman-meta` is as wrong as the bug.
"""

from __future__ import annotations

import pytest

import otaman_cli.commands.init as INIT


def _program(tmp_path, monkeypatch, folder: str, *, marker_is_dir: bool):
    """A program root whose otaman folder is named `folder`."""
    root = tmp_path / folder
    root.mkdir()
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    marker = root / ".otaman"
    if marker_is_dir:
        marker.mkdir()
    else:
        marker.write_text("project: demo\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(INIT, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(INIT, "_ensure_settings_default_mode", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(INIT, "_ensure_routing_rules", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(INIT, "_declare_mcp_servers", lambda *a, **k: None, raising=False)
    return root


# `otaman-meta` is in this list deliberately — see the module docstring.
FOLDERS = ["demo-otaman", "snake2-otaman", "otaman-meta", "weird_name"]


@pytest.mark.parametrize("folder", FOLDERS)
@pytest.mark.parametrize("marker_is_dir", [False, True], ids=["file-marker", "dir-marker"])
def test_the_message_names_the_folder_it_wrote(
    folder, marker_is_dir, tmp_path, monkeypatch, capsys
) -> None:
    _program(tmp_path, monkeypatch, folder, marker_is_dir=marker_is_dir)
    INIT._cmd_init_update()
    out = capsys.readouterr().out

    assert ".otaman" in out, f"the marker step printed nothing at all:\n{out}"
    assert folder in out, (
        f"the output does not name the folder it actually wrote ({folder!r}). An "
        f"operator is told to look somewhere that does not exist:\n{out}"
    )
    if folder != "otaman-meta":
        assert "otaman-meta" not in out, (
            f"the hardcoded `otaman-meta` is still printed for a program whose "
            f"folder is {folder!r}:\n{out}"
        )


@pytest.mark.parametrize("marker_is_dir", [False, True], ids=["file-marker", "dir-marker"])
def test_a_folder_really_called_otaman_meta_is_still_named(
    marker_is_dir, tmp_path, monkeypatch, capsys
) -> None:
    """The control that stops "delete the string" from passing.

    This fleet's own folder IS `otaman-meta`. If the fix removed the name instead
    of deriving it, every assertion above still passes for the other three
    folders while this one prints a path naming nothing.
    """
    _program(tmp_path, monkeypatch, "otaman-meta", marker_is_dir=marker_is_dir)
    INIT._cmd_init_update()
    out = capsys.readouterr().out
    # SEPARATOR-NORMALISED. The first version asserted the literal
    # `otaman-meta/.otaman` and failed on windows-latest only, where the derived
    # path renders as `otaman-meta\.otaman` — the FIX was correct and the
    # assertion carried a POSIX assumption. The joined form is still what is
    # asserted, because "both substrings appear somewhere" would pass for a
    # folder named in one line and a marker named in another.
    assert "otaman-meta/.otaman" in out.replace("\\", "/"), (
        "a folder genuinely named `otaman-meta` is no longer named in the output — "
        f"the fix dropped the folder rather than deriving it:\n{out}"
    )


def test_dry_run_also_names_the_real_folder(tmp_path, monkeypatch, capsys) -> None:
    """The dry-run lines were hardcoded too, and a dry run is exactly where an
    operator reads the path before deciding."""
    _program(tmp_path, monkeypatch, "demo-otaman", marker_is_dir=True)
    INIT._cmd_init_update(dry_run=True)
    out = capsys.readouterr().out
    assert "demo-otaman" in out, f"the dry-run preview names the wrong folder:\n{out}"
    assert "otaman-meta" not in out, f"the dry-run preview still hardcodes otaman-meta:\n{out}"


def test_dry_run_still_writes_nothing(tmp_path, monkeypatch, capsys) -> None:
    """Guard the property the message is about: naming it correctly must not come
    with having written it."""
    root = _program(tmp_path, monkeypatch, "demo-otaman", marker_is_dir=True)
    INIT._cmd_init_update(dry_run=True)
    capsys.readouterr()
    assert not (root / ".otaman" / "agent").exists(), "a --dry-run wrote the agent file"
