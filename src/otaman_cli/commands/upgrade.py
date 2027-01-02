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
FORMER_FLAGS = ("--dry-run", "--launcher", "--skip-pull", "--skip-init", "--yes", "-y")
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
    if refuse_unknown_flags("upgrade", args):
        return 2
    if args:
        UI.error(f"`otaman upgrade` takes no arguments: {' '.join(args)}. Nothing was done.")
        return 2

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


register(
    CommandSpec(
        name="upgrade",
        handler=cmd_upgrade,
        help="Show installed and newest release; installs nothing",
    )
)
