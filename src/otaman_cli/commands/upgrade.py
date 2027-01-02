"""`otaman upgrade` — says what is installed and what would upgrade it.

one-command-upgrade 1.1: until this command can install a release, it must not
claim to. It shows the installed release from ``~/.otaman/release.yaml`` and the
newest release of that installation's channel, states that it installs nothing,
prints the command that upgrades this kind of installation when there is one it
knows, changes nothing and exits non-zero. Anything it cannot find out, it says
it does not know.

What this command did before is `otaman launcher refresh`.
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
FORMER_FLAGS = ("--launcher", "--skip-pull", "--skip-init", "--yes", "-y")
_VALUE_FLAGS = ("--release", "--from", "--fetch", "--platform", "--verifier", "--trusted-root")
_FLAGS = ("--check", "--dry-run")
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
    UI.muted("       Shows the installed and the newest release and the command that")
    UI.muted("       upgrades. It installs nothing, changes nothing and exits 1.")
    UI.muted("")
    UI.muted("       --check             can this installation be upgraded, and to what")
    UI.muted("       --dry-run           download and verify a release; replace nothing")
    UI.muted("       --release vX.Y.Z    that release instead of the newest")
    UI.muted("       --from DIR          verify a filled folder, using no network")
    UI.muted("       --fetch DIR         fill a folder on a connected machine")
    UI.muted("       --platform T        with --fetch: linux-py312, windows-py313, ...")
    UI.muted("       --verifier FILE     the pinned cosign, where none is installed")
    UI.muted("       --trusted-root FILE Sigstore trust file, where none is installed")
    UI.muted("")
    UI.muted("       To pull and re-init registered launchers: otaman launcher refresh")


def cmd_upgrade(args: list[str]) -> int:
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
    if options:
        return _verify_only(options)

    release, channel = _installed()
    newest, why_unknown = _newest(channel)

    print("otaman upgrade installs nothing. No release was installed and nothing changed.")
    print()
    print(f"  Installed: {release or 'not known (~/.otaman/release.yaml does not say)'}")
    print(f"  Channel:   {channel or 'not known'}")
    print(f"  Newest:    {newest or f'not known: {why_unknown}'}")
    if release and newest and release.lstrip("v") == newest.lstrip("v"):
        print("  This installation is on the newest release.")
    print()
    command, why_none = _upgrade_command(channel)
    if command:
        print("To upgrade, run:")
        print(f"  {command}")
    else:
        print(why_none)
    print()
    print("A source checkout is updated with: otaman launcher refresh")
    return 1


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
    modes = [f for f in ("--check", "--fetch") if f in options]
    if modes and ({"--dry-run", "--from"} & options.keys() or len(modes) > 1):
        UI.error(f"{modes[0]} does not go with the other flags given. Nothing was done.")
        return None
    if "--platform" in options and "--fetch" not in options:
        UI.error("--platform goes with --fetch. Nothing was done.")
        return None
    return options


def _verify_only(options: dict[str, str]) -> int:
    """``--check``, ``--dry-run``, ``--from`` and ``--fetch``: replace nothing."""
    import tempfile

    from otaman_cli.upgrading import release as releases
    from otaman_cli.upgrading.contract import OK, REFUSED, Refused

    given = {
        "given_verifier": Path(options["--verifier"]) if "--verifier" in options else None,
        "given_root": Path(options["--trusted-root"]) if "--trusted-root" in options else None,
    }
    tag = options.get("--release", "")
    try:
        inst = releases.installation()
        if "--check" in options:
            print(f"  Installed: {inst.release or 'not known'}")
            print(f"  Channel:   {inst.channel or 'not known'}")
            releases.refuse_installation(inst)
            tag = tag or releases.newest(inst)
            releases.check_floor(tag)
            print(f"  Target:    {tag}")
            print("Nothing was downloaded or changed. --dry-run verifies the release.")
            return OK
        with tempfile.TemporaryDirectory(prefix="otaman-upgrade-") as work:
            if "--fetch" in options:
                folder = Path(options["--fetch"])
                tag, target = releases.fetch_folder(
                    inst,
                    folder,
                    Path(work),
                    tag=tag,
                    target=options.get("--platform", ""),
                    **given,
                )
                print(f"Filled {folder} with {tag} for {target}.")
                print(f"Take it to the other machine: otaman upgrade --from {folder.name}")
                return OK
            folder = Path(options["--from"]) if "--from" in options else None
            ready = releases.prepare(inst, Path(work), tag=tag, folder=folder, **given)
            for warning in ready.warnings:
                UI.warn(warning)
            print(f"{ready.tag} ({ready.channel}) verifies: signature, channel, every file")
            print("and every locked dependency.")
    except Refused as why:
        UI.error(f"Refused: {why}")
        UI.muted("Nothing changed.")
        return REFUSED
    if "--dry-run" in options:
        print("Dry run: nothing was replaced.")
        return OK
    print("This command cannot install a release yet. Nothing was replaced.")
    return REFUSED


register(
    CommandSpec(
        name="upgrade",
        handler=cmd_upgrade,
        help="Show installed and newest release; installs nothing",
    )
)
