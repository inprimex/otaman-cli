"""`otaman upgrade`: one run moves one org to one signed release.

one-command-upgrade 3.x. This command chooses and verifies the release; the
release's own code then installs it (``otaman_cli.upgrading``). It claims success
only when a release was installed and passed its checks. When it refuses, nothing
has changed, and it says what is installed, what is newest and what else upgrades.

What this command did before 1.1 is `otaman launcher refresh`.
"""

from __future__ import annotations

import json
import platform
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from otaman_cli.commands import CommandSpec, refuse_unknown_flags, register, wants_help
from otaman_cli.ui import UI

#: The endpoints the installer itself asks (otaman-deploy ``one-liner.sh``).
LATEST_URL = {
    "ce": "https://get.otaman.ai/releases/latest",
    "ee": "https://get.otaman.ai/ee/releases/latest",
}
CE_ONE_LINER = "curl -fsSL https://get.otaman.ai/ce | sudo bash"
FORMER_FLAGS = ("--launcher", "--skip-pull", "--skip-init")
_VALUE_FLAGS = ("--release", "--from", "--fetch", "--platform", "--verifier", "--trusted-root")
_FLAGS = ("--check", "--dry-run", "--yes", "--with-open-sessions", "--return")
_TAG = re.compile(r"v\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.-]+)?")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The channel token goes to the host it belongs to and nowhere else."""

    def redirect_request(self, *args, **kwargs):
        return None


def _installed() -> tuple[str, str]:
    """``(release, channel)`` from release.yaml; ``""`` for what it does not say."""
    try:
        import yaml

        data = yaml.safe_load((Path.home() / ".otaman" / "release.yaml").read_text("utf-8"))
    except Exception:  # noqa: BLE001 - absent or unreadable is "not known", never a crash
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    release = data.get("release") or data.get("version")
    channel = data.get("channel")
    return (
        release.strip() if isinstance(release, str) else "",
        channel.strip() if isinstance(channel, str) else "",
    )


def _channel_token() -> str:
    try:
        return (Path.home() / ".otaman" / "channel.token").read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _fetch(url: str, token: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "otaman-cli"})
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as response:
        return response.read(4096).decode("utf-8")


def _newest(channel: str) -> tuple[str, str]:
    """``(tag, "")``, or ``("", why it is not known)``."""
    if not channel:
        return "", "the installation's channel is not known"
    url = LATEST_URL.get(channel)
    if url is None:
        return "", f"I know no release list for the channel {channel!r}"
    token = ""
    if channel == "ee":
        token = _channel_token()
        if not token:
            return "", "the ee channel asks for a token and ~/.otaman/channel.token gives none"
    try:
        tag = json.loads(_fetch(url, token)).get("tag")
    except urllib.error.HTTPError as e:
        return "", f"{url} answered {e.code}"
    except Exception as e:  # noqa: BLE001 - no network, bad answer, unusable token
        # The type only: a message about a bad header would repeat the token.
        return "", f"could not read {url} ({type(e).__name__})"
    if not isinstance(tag, str) or not _TAG.fullmatch(tag):
        return "", f"{url} did not name a release"
    return tag, ""


def _upgrade_command(channel: str) -> tuple[str, str]:
    """``(command, "")``, or ``("", why there is none to print)``."""
    if sys.platform == "win32":
        return "", "There is no upgrade command for Windows yet."
    if not sys.platform.startswith("linux"):
        return "", "There is no upgrade command for this operating system."
    if platform.machine().lower() not in ("x86_64", "amd64"):
        return "", "There is no upgrade command for this processor; the installer is amd64 only."
    if channel == "ce":
        return CE_ONE_LINER, ""
    if channel == "ee":
        return "", (
            "I do not know a one-line command for the ee channel. Ask whoever manages this "
            "installation."
        )
    return "", "I do not know which command upgrades this installation."


def _usage() -> None:
    UI.muted("Usage: otaman upgrade")
    UI.muted("       Installs the newest release of this installation's channel:")
    UI.muted("       verifies it, refuses while sessions are open, saves what it will")
    UI.muted("       replace, installs, checks, and returns by itself if a check fails.")
    UI.muted("")
    UI.muted("       --check             can this installation be upgraded, and to what")
    UI.muted("       --dry-run           download and verify a release; replace nothing")
    UI.muted("       --release vX.Y.Z    that release instead of the newest")
    UI.muted("       --from DIR          verify a filled folder, using no network")
    UI.muted("       --fetch DIR         fill a folder on a connected machine")
    UI.muted("       --platform T        with --fetch: linux-py312, windows-py313, ...")
    UI.muted("       --verifier FILE     the pinned cosign, where none is installed")
    UI.muted("       --trusted-root FILE Sigstore trust file, where none is installed")
    UI.muted("       --yes               do not ask before replacing")
    UI.muted("       --with-open-sessions  go on although sessions are open; they are listed")
    UI.muted("       --return            put back what the last upgrade replaced")
    UI.muted("")
    UI.muted("       Exit: 0 done, 1 refused (nothing changed), 3 failed and returned,")
    UI.muted("       4 failed and NOT returned.")
    UI.muted("")
    UI.muted("       To pull and re-init registered launchers: otaman launcher refresh")


def cmd_upgrade(args: list[str], *, venv: Path | None = None) -> int:
    if wants_help(args):
        _usage()
        return 0
    former = [a for a in args if a.split("=", 1)[0] in FORMER_FLAGS]
    if former:
        UI.error(f"`otaman upgrade` no longer takes {', '.join(former)}. Nothing was done.")
        UI.muted("That was the launcher refresh, now: otaman launcher refresh")
        return 2
    if refuse_unknown_flags("upgrade", args, flags=_FLAGS, values=_VALUE_FLAGS):
        return 2
    options = _options(args)
    if options is None:
        return 2
    if "--return" in options:
        return _return(options, venv)
    return _upgrade(options, venv)


def _status(inst) -> None:
    """What is installed, what is newest, and what else upgrades this installation."""
    newest, why_unknown = _newest(inst.channel)
    print()
    print(f"  Installed: {inst.release or 'not known (~/.otaman/release.yaml does not say)'}")
    print(f"  Channel:   {inst.channel or 'not known'}")
    print(f"  Newest:    {newest or f'not known: {why_unknown}'}")
    if inst.release and newest and inst.release.lstrip("v") == newest.lstrip("v"):
        print("  This installation is on the newest release.")
    command, why_none = _upgrade_command(inst.channel)
    print()
    if command:
        print("The installer upgrades too:")
        print(f"  {command}")
    else:
        print(why_none)
    print("A source checkout is updated with: otaman launcher refresh")


def _options(args: list[str]) -> dict[str, str] | None:
    """``{flag: value}``; None after saying what is wrong with the line."""
    options: dict[str, str] = {}
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag in _FLAGS:
            options[flag] = ""
            continue
        if flag not in _VALUE_FLAGS:
            UI.error(f"`otaman upgrade` takes no arguments: {flag}. Nothing was done.")
            return None
        if not rest or rest[0].startswith("-"):
            UI.error(f"{flag} needs a value. Nothing was done.")
            return None
        options[flag] = rest.pop(0)
    modes = [f for f in ("--check", "--fetch", "--return") if f in options]
    installing = {"--dry-run", "--from"}
    if "--return" in options:
        installing |= {"--release", "--verifier", "--trusted-root"}
    else:
        installing |= {"--yes", "--with-open-sessions"}
    if modes and (installing & options.keys() or len(modes) > 1):
        UI.error(f"{modes[0]} does not go with the other flags given. Nothing was done.")
        return None
    if "--platform" in options and "--fetch" not in options:
        UI.error("--platform goes with --fetch. Nothing was done.")
        return None
    return options


def _return(options: dict[str, str], venv: Path | None = None) -> int:
    from otaman_cli.upgrading import release as releases
    from otaman_cli.upgrading import run
    from otaman_cli.upgrading.contract import REFUSED, Refused

    try:
        return run.return_to_saved(
            releases.installation(venv),
            yes="--yes" in options,
            with_open_sessions="--with-open-sessions" in options,
        )
    except Refused as why:
        UI.error(f"Refused: {why}")
        UI.muted("Nothing changed.")
        return REFUSED


def _check(inst, tag: str) -> int:
    from otaman_cli.upgrading import release as releases
    from otaman_cli.upgrading import run, saved, sessions
    from otaman_cli.upgrading.contract import OK, REFUSED, Refused

    print(f"  Installed: {inst.release or 'not known'}")
    print(f"  Channel:   {inst.channel or 'not known'}")
    blocked = []
    try:
        releases.refuse_installation(inst)
        tag = tag or releases.newest(inst)
        releases.check_floor(tag)
        print(f"  Target:    {tag}")
    except Refused as why:
        blocked.append(str(why))
    if record := saved.unfinished(inst.state_dir):
        blocked.append(saved.describe_unfinished(record))
    found = run.open_for(inst, sessions.org_of_user())
    for line in found.lines():
        print(f"  {line}")
    if found.blocks:
        blocked.append(f"sessions are open, or could not be looked for ({sessions.OVERRIDE})")
    for why in blocked:
        UI.warn(f"Would refuse: {why}")
    print("Nothing was downloaded or changed. --dry-run verifies the release.")
    return REFUSED if blocked else OK


def _upgrade(options: dict[str, str], venv: Path | None = None) -> int:
    import tempfile

    from otaman_cli.upgrading import release as releases
    from otaman_cli.upgrading import run, saved, target
    from otaman_cli.upgrading.contract import OK, REFUSED, Refused

    given = {
        "given_verifier": Path(options["--verifier"]) if "--verifier" in options else None,
        "given_root": Path(options["--trusted-root"]) if "--trusted-root" in options else None,
    }
    tag = options.get("--release", "")
    inst = releases.installation(venv)
    if "--check" in options:
        return _check(inst, tag)
    try:
        with tempfile.TemporaryDirectory(prefix="otaman-upgrade-") as temp:
            work = Path(temp)
            if "--fetch" in options:
                folder = Path(options["--fetch"])
                tag, platform_name = releases.fetch_folder(
                    inst, folder, work, tag=tag, target=options.get("--platform", ""), **given
                )
                print(f"Filled {folder} with {tag} for {platform_name}.")
                print(f"Take it to the other machine: otaman upgrade --from {folder.name}")
                return OK
            if record := saved.unfinished(inst.state_dir):
                raise Refused(saved.describe_unfinished(record))
            releases.refuse_installation(inst)
            folder = Path(options["--from"]) if "--from" in options else None
            if folder is None and not tag:
                tag = releases.newest(inst)
                if tag.lstrip("v") == inst.release.lstrip("v"):
                    print(f"Already on {tag}, the newest release. Nothing was installed.")
                    return OK
            ready = releases.prepare(inst, work, tag=tag, folder=folder, **given)
            for warning in ready.warnings:
                UI.warn(warning)
            print(f"{ready.tag} ({ready.channel}) verifies: signature, channel, every file")
            print("and every locked dependency.")
            environment = inst.state_dir / "env"
            python = target.environment(inst, ready, environment)
            target.contract_of(python)
            data = run.handover(
                inst,
                ready,
                work,
                yes="--yes" in options,
                with_open_sessions="--with-open-sessions" in options,
                dry_run="--dry-run" in options,
            )
            sys.stdout.flush()  # or the child writes ahead of what is above
            return target.hand_over(python, data, work)
    except Refused as why:
        UI.error(f"Refused: {why}")
        UI.muted("Nothing was installed and nothing changed.")
        if options.keys() <= {"--yes", "--with-open-sessions"}:
            _status(inst)
        return REFUSED


register(
    CommandSpec(
        name="upgrade",
        handler=cmd_upgrade,
        help="Install the newest release, checked and returnable",
    )
)
