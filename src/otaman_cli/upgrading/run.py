"""The upgrade itself. It runs from the target release (design D1)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from otaman_cli.safety import confirm_destructive_operation
from otaman_cli.ui import UI
from otaman_cli.upgrading import install, laptop, saved, sessions
from otaman_cli.upgrading.contract import (
    CONTRACT,
    NOT_RETURNED,
    OK,
    REFUSED,
    RETURNED,
    Refused,
)
from otaman_cli.upgrading.release import Installation, Prepared

#: In the saved copy: the daemons that ran when it was made.
_RUNNING = "running.json"
_HANDOVER = ("release", "channel", "assets", "top", "deps", "verifier", "sigstore_root")


def handover(inst: Installation, ready: Prepared, work: Path, **options: bool) -> dict:
    """What the installed command tells the target release's code."""
    return {
        "contract": CONTRACT,
        "installation": {
            "release": inst.release,
            "channel": inst.channel,
            "home": str(inst.home),
            "venv": str(inst.venv),
        },
        "release": ready.tag,
        "channel": ready.channel,
        "assets": str(ready.assets),
        "top": str(ready.top),
        "deps": str(ready.deps),
        "verifier": str(ready.verifier),
        "sigstore_root": str(ready.sigstore_root),
        "offline": ready.offline,
        "work": str(work),
        "yes": bool(options.get("yes")),
        "with_open_sessions": bool(options.get("with_open_sessions")),
        "dry_run": bool(options.get("dry_run")),
    }


def read_handover(data: dict) -> tuple[Installation, Prepared]:
    missing = [k for k in (*_HANDOVER, "installation", "work") if k not in data]
    if data.get("contract") != CONTRACT or missing:
        raise Refused(f"the installed command and this release do not agree ({missing})")
    held = data["installation"]
    inst = Installation(held["release"], held["channel"], Path(held["home"]), Path(held["venv"]))
    ready = Prepared(
        data["release"],
        data["channel"],
        Path(data["assets"]),
        Path(data["top"]),
        Path(data["deps"]),
        Path(data["verifier"]),
        Path(data["sigstore_root"]),
        bool(data["offline"]),
    )
    return inst, ready


def replaced(inst: Installation) -> tuple[Path, ...]:
    """What a laptop upgrade replaces under a running session."""
    return (inst.venv, laptop.plugin_tree(inst), inst.home / ".local" / "bin" / "otaman")


def open_for(inst: Installation, org: str) -> sessions.Found:
    """The sessions this upgrade would disturb, by the kind of installation."""
    replaces = None if install.is_server(inst) else replaced(inst)
    return sessions.open_sessions(inst.home, org, replaces=replaces)


def refuse_open_sessions(inst: Installation, org: str, with_open: bool, stops: list[str]) -> None:
    """Refuse, or list what the upgrade will disturb."""
    found = open_for(inst, org)
    for line in found.lines():
        print(f"  {line}")
    if found.blocks and not with_open:
        what = (
            f"restarts the daemons ({', '.join(stops)}), which would stop what is listed above"
            if stops
            else "stops no process. It replaces the files that what is listed above runs from "
            "(the installation and the plugin tree), so its tools and hooks can fail"
        )
        raise Refused(f"the upgrade {what}. Close it, or run again with {sessions.OVERRIDE}")
    if found.blocks:
        risk = "the restart may stop" if stops else "files are replaced under"
        UI.warn(f"{sessions.OVERRIDE}: {risk} what is listed above.")


def _summary(
    inst: Installation, ready: Prepared, paths: list[Path], stops: list[str], server: bool
) -> None:
    print()
    print(f"  Installation: {inst.venv}")
    print(f"  Versions:     {inst.release or 'not known'} -> {ready.tag}")
    held = "units, generated instructions" if server else "launcher scripts"
    print(f"  Saved first:  {len(paths)} paths (environment, plugin tree,")
    print(f"                {held}, release.yaml)")
    if server:
        print(f"  Restarted:    {', '.join(stops)}")
    else:
        print("  Restarted:    nothing; a bridge that is running keeps the old version until then")
    print("  Not touched:  buses and secrets")
    # Ahead of anything a child or stderr writes.
    print(flush=True)


def _return(
    copy: Path, state_dir: Path, active: list[str], units: list[str] | None = None
) -> list[str]:
    """Restore the saved copy and restart; returns what is still wrong.

    *units* are all this org's units: they are stopped first, and what ran then or
    ran before the upgrade is started again.
    """
    every = list(dict.fromkeys([*(units or []), *active]))
    try:
        up = set(install.running(every)) if every else set()
    except Refused:  # the daemons cannot be asked about; the return goes on
        up = set()
    install.stop(every)
    wrong = [f"not restored: {line}" for line in saved.restore(copy)]
    install.restart([u for u in every if u in up or u in active])
    wrong += [f"{unit} is not running" for unit in install.not_running(active)]
    if not wrong:
        saved.finish(state_dir)
    return wrong


def upgrade(data: dict) -> int:
    inst, ready = read_handover(data)
    org = sessions.org_of_user()
    if record := saved.unfinished(inst.state_dir):
        raise Refused(saved.describe_unfinished(record))
    server = install.is_server(inst)
    programs = install.programs(inst, org)
    folders: list[Path] = []
    if server:
        if not programs:
            raise Refused(f"no program found under {inst.home / 'orgs' / org / 'programs'}")
        stops = install.units(org, list(programs))
    else:
        laptop.refuse(inst)
        folders, stops = laptop.launcher_folders(), []
        copies = laptop.plan_copies(inst, ready, folders)
    refuse_open_sessions(inst, org, data["with_open_sessions"], stops)
    paths = (
        install.to_save(inst, list(programs.values()))
        if server
        else laptop.to_save(inst, folders, copies)
    )
    _summary(inst, ready, paths, stops, server)
    if not server and (copies.replace or copies.kept):
        print(f"  Copies of the plugin's scripts in your launchers: {len(copies.replace)} replaced")
        if copies.kept:
            print("  Kept as they are, and they run old code against the new packages:")
            for line in copies.kept:
                print(f"    {line}")
        print(flush=True)
    if data["dry_run"]:
        print("Dry run: nothing was replaced.")
        return OK
    if not confirm_destructive_operation(
        f"Replace this installation with {ready.tag}?", str(inst.venv), yes=data["yes"]
    ):
        raise Refused("not confirmed")
    if server and install.needs_sudo():
        install.can_sudo()
    before = install.look(inst, org, programs, server)

    copy = inst.state_dir / "saved" / f"{inst.release or 'unknown'}__{ready.tag}"
    units = ((install.units_dir(inst), "otaman-*"),) if server else ()
    saved.save(paths, copy, only=units)
    # Only what ran before is expected to run after a return.
    (copy / _RUNNING).write_text(json.dumps(before.running), "utf-8")
    saved.begin(inst.state_dir, old=inst.release, new=ready.tag, saved=copy)
    print("If otaman cannot start after this, return with:")
    print(f"  {sys.executable} -m otaman_cli.upgrading --return", flush=True)
    record = Path(data["work"]) / "release.yaml"
    try:
        if server:
            failure = install.server_install(ready, org, record)
        else:
            failure = laptop.install(inst, ready, before.versions, folders, copies, record)
    except (OSError, subprocess.SubprocessError, shutil.Error) as exc:
        failure = f"the install stopped: {type(exc).__name__}: {exc}"
    wrong = [failure] if failure else install.check(inst, ready, programs, before)
    if not server and not wrong:
        wrong = laptop.starts(inst)
    if not wrong and not record.is_file():
        wrong = ["the installer wrote no release record"]
    if not wrong:
        shutil.move(str(record), inst.home / ".otaman" / "release.yaml")
        if not server:
            laptop.keep_trust(inst, ready)
        saved.finish(inst.state_dir)
        for other in copy.parent.iterdir():
            if other != copy:
                shutil.rmtree(other, ignore_errors=True)
        UI.ok(f"Upgraded to {ready.tag}; every check passed.")
        print(f"  The replaced release is kept in {copy}")
        return OK

    UI.error(f"The upgrade to {ready.tag} failed:")
    for line in wrong:
        print(f"  {line}")
    print("Returning to the replaced release.")
    still = _return(copy, inst.state_dir, before.running, stops)
    if not still:
        # The same checks again, against what was installed before.
        for name, meta in programs.items():
            new = install.doctor_failures(inst.venv, meta) - before.failing.get(name, set())
            still += [f"otaman doctor in {name}: {failure}" for failure in sorted(new)]
    if still:
        UI.error("NOT restored. Still wrong:")
        for line in still:
            print(f"  {line}")
        print(f"  The saved copy is {copy}")
        return NOT_RETURNED
    print(f"Returned: {inst.release or 'the replaced release'} is running.")
    return RETURNED


def return_to_saved(inst: Installation, *, yes: bool, with_open_sessions: bool) -> int:
    """``--return``: back to the release replaced by the last upgrade."""
    record = saved.unfinished(inst.state_dir)
    if record and record.get("saved"):
        copy = Path(record["saved"])
    else:
        copies = sorted((inst.state_dir / "saved").glob("*"), key=lambda p: p.stat().st_mtime)
        copy = copies[-1] if copies else Path()
    if not copy.parts or not saved.complete(copy):
        raise Refused("there is no saved copy to return to")
    org = sessions.org_of_user()
    active: list[str] = []
    every: list[str] = []
    if install.is_server(inst):
        every = install.units(org, list(install.programs(inst, org)))
        if (copy / _RUNNING).is_file():
            active = json.loads((copy / _RUNNING).read_text("utf-8"))
        else:
            active = install.running(every)
    refuse_open_sessions(inst, org, with_open_sessions, active)
    if not confirm_destructive_operation("Put back what was saved?", str(copy), yes=yes):
        raise Refused("not confirmed")
    still = _return(copy, inst.state_dir, active, every)
    if still:
        UI.error("NOT restored. Still wrong:")
        for line in still:
            print(f"  {line}")
        print(f"  The saved copy is {copy}")
        return NOT_RETURNED
    UI.ok(f"Returned to what was saved in {copy}")
    return OK


def _install_into(args: list[str]) -> int:
    """`otaman upgrade`, run from outside an installation that lacks it (design D6)."""
    from otaman_cli.commands.upgrade import cmd_upgrade

    if not args or args[0].startswith("-"):
        print("--installation needs the folder of the environment to upgrade")
        return 2
    venv = Path(args[0]).expanduser().resolve()
    if not venv.is_dir():
        raise Refused(f"{venv} is not a folder")
    return cmd_upgrade(args[1:], venv=venv)


def main(argv: list[str] | None = None) -> int:
    """``python -m otaman_cli.upgrading``: the entry the installed command runs."""
    args = sys.argv[1:] if argv is None else argv
    if args == ["--contract"]:
        print(CONTRACT)
        return OK
    try:
        if args and args[0] == "--installation":
            return _install_into(args[1:])
        if args and args[0] == "--return":
            from otaman_cli.upgrading.release import installation

            return return_to_saved(
                installation(),
                yes="--yes" in args,
                with_open_sessions=sessions.OVERRIDE in args,
            )
        if len(args) != 1:
            print(
                "usage: python -m otaman_cli.upgrading --installation VENV [upgrade flags]\n"
                "       python -m otaman_cli.upgrading --return | --contract | <handover.json>"
            )
            return 2
        return upgrade(json.loads(Path(args[0]).read_text("utf-8")))
    except Refused as why:
        UI.error(f"Refused: {why}")
        UI.muted("Nothing changed.")
        return REFUSED
