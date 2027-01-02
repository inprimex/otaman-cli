"""Choose a release and verify all of it before anything changes (task 3.1).

Everything here reads, or writes only under the work folder it is given.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from otaman_cli.upgrading.contract import Refused

BASE_URL = {
    "ce": "https://get.otaman.ai/releases",
    "ee": "https://get.otaman.ai/ee/releases",
}
FLOOR = (0, 3, 0)
IDENTITY = (
    r"^https://github.com/inprimex/otaman-deploy/\.github/workflows/release\.yml"
    r"@(refs/tags/v.*|refs/heads/main)$"
)
ISSUER = "https://token.actions.githubusercontent.com"
COSIGN_VERSION = "v3.1.1"
#: ``(asset, sha256)`` of the pinned cosign, as published for that version.
COSIGN = {
    "linux": (
        "cosign-linux-amd64",
        "ae1ecd212663f3693ad9edf8b1a183900c9a52d3155ba6e354237f9a0f6463fc",
    ),
    "windows": (
        "cosign-windows-amd64.exe",
        "9d2c026e667bfd979fa7ba1cab8c4b24d2e73f336ec2d57f7fc72c7e73e5b4b6",
    ),
}
COSIGN_URL = "https://github.com/sigstore/cosign/releases/download/{version}/{asset}"
SYSTEM_TRUST = Path("/opt/otaman/trust")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
TARGET = re.compile(r"(linux|windows)-py(3\d{1,2})")


def host_os() -> str:
    if sys.platform == "win32":
        name = "windows"
    elif sys.platform.startswith("linux"):
        name = "linux"
    else:
        raise Refused("upgrade covers Linux and Windows, not this operating system")
    if platform.machine().lower() not in ("x86_64", "amd64"):
        raise Refused(f"releases lock no dependencies for {platform.machine()}; x86_64 only")
    return name


@dataclass(frozen=True)
class Installation:
    """The installation the running command belongs to."""

    release: str
    channel: str
    home: Path
    venv: Path

    @property
    def state_dir(self) -> Path:
        return self.home / ".otaman" / "upgrade"


def installation(venv: Path | None = None) -> Installation:
    """This command's own installation, or the one in *venv*."""
    from otaman_cli.commands.upgrade import _installed

    release, channel = _installed()
    return Installation(release, channel, Path.home(), venv or Path(sys.prefix))


def source_checkout() -> bool:
    """Whether this command runs from a checkout rather than an installed package."""
    import otaman_cli

    parts = Path(otaman_cli.__file__).resolve().parts
    return not {"site-packages", "dist-packages"} & set(parts)


def refuse_installation(inst: Installation) -> None:
    # Only of itself: another installation is looked at before it is replaced.
    if inst.venv == Path(sys.prefix) and source_checkout():
        raise Refused(
            "this command runs from a source checkout, which upgrade does not replace. "
            "Update it with: otaman launcher refresh"
        )
    if inst.channel not in BASE_URL:
        raise Refused(
            f"the installation's channel is {inst.channel or 'not known'} "
            "(~/.otaman/release.yaml); only ce and ee releases can be installed"
        )


def version_of(tag: str) -> tuple[int, int, int]:
    match = TAG.fullmatch(tag)
    if not match:
        raise Refused(f"{tag!r} is not a release tag like v1.2.3")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def check_floor(tag: str) -> None:
    if version_of(tag) < FLOOR:
        raise Refused(f"{tag} is older than v0.3.0, which upgrade does not install")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _token(inst: Installation) -> str:
    if inst.channel != "ee":
        return ""
    try:
        token = (inst.home / ".otaman" / "channel.token").read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        token = ""
    if not token:
        raise Refused("the ee channel asks for a token and ~/.otaman/channel.token gives none")
    return token


def download(url: str, dest: Path, token: str = "") -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "otaman-cli"})
    if token:
        # Never repeated to wherever the host redirects.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=120) as response, open(dest, "wb") as fh:
            shutil.copyfileobj(response, fh)
    except urllib.error.HTTPError as e:
        raise Refused(f"{url} answered {e.code}") from None
    except Exception as e:  # noqa: BLE001 - the type only: a message could repeat the token
        raise Refused(f"could not download {url} ({type(e).__name__})") from None


def newest(inst: Installation) -> str:
    from otaman_cli.commands.upgrade import _newest

    tag, why = _newest(inst.channel)
    if not tag:
        raise Refused(f"the newest release is not known: {why}")
    return tag


def asset_names(tag: str, channel: str) -> list[str]:
    sums = f"SHA256SUMS.{channel}"
    return [
        f"otaman-{channel}-{tag.lstrip('v')}-wheels.tar.gz",
        sums,
        f"{sums}.sigstore.json",
        f"CHANNEL.{channel}",
    ]


def fetch_assets(inst: Installation, tag: str, folder: Path) -> None:
    token = _token(inst)
    folder.mkdir(parents=True, exist_ok=True)
    for name in asset_names(tag, inst.channel):
        download(f"{BASE_URL[inst.channel]}/{tag}/{name}", folder / name, token)


def tag_in(folder: Path, channel: str, wanted: str = "") -> str:
    """The release a filled folder holds."""
    pattern = re.compile(rf"otaman-{channel}-(\d+\.\d+\.\d+)-wheels\.tar\.gz")
    if not folder.is_dir():
        raise Refused(f"{folder} is not a folder")
    found = sorted("v" + m.group(1) for p in folder.iterdir() if (m := pattern.fullmatch(p.name)))
    if wanted:
        if wanted not in found:
            raise Refused(f"{folder} holds no {channel} bundle of {wanted}")
        return wanted
    if len(found) != 1:
        held = ", ".join(found) or "none"
        raise Refused(
            f"{folder} should hold one {channel} bundle, and holds: {held}"
            + (". Name one with --release." if found else "")
        )
    return found[0]


# -- the trust this installation already has ------------------------------------


def _inside(path: Path, folder: Path | None) -> bool:
    return folder is not None and path.resolve().is_relative_to(folder.resolve())


def _pinned(cosign: Path) -> bool:
    return cosign.is_file() and sha256(cosign) == COSIGN[host_os()][1]


def _trust_dirs(inst: Installation) -> list[Path]:
    return [SYSTEM_TRUST, inst.home / ".otaman" / "trust"]


def _installed_file(inst: Installation, name: str, folder: Path | None) -> Path | None:
    for directory in _trust_dirs(inst):
        path = directory / name
        if path.is_file() and not _inside(path, folder):
            return path
    return None


def _given(path: Path, flag: str, folder: Path | None) -> Path:
    if not path.is_file():
        raise Refused(f"{flag} names no file: {path}")
    if _inside(path, folder):
        raise Refused(f"{flag} is inside the folder being installed; trust never comes from it")
    return path


def verifier(
    inst: Installation, work: Path, *, folder: Path | None, given: Path | None = None
) -> Path:
    """The pinned cosign: given, else the installation's, else (online) downloaded."""
    name = "cosign.exe" if host_os() == "windows" else "cosign"
    asset, digest = COSIGN[host_os()]
    if given is not None:
        path = _given(given, "--verifier", folder)
        if not _pinned(path):
            raise Refused(f"--verifier is not cosign {COSIGN_VERSION} (expected sha256 {digest})")
        return path
    installed = _installed_file(inst, name, folder)
    if installed is not None and _pinned(installed):
        return installed
    if folder is not None:
        raise Refused(
            f"this installation has no pinned verifier. Download {asset} {COSIGN_VERSION}, "
            f"check sha256 {digest}, and pass it with --verifier (not from inside the folder)"
        )
    path = work / name
    download(COSIGN_URL.format(version=COSIGN_VERSION, asset=asset), path)
    if not _pinned(path):
        raise Refused(f"the downloaded cosign does not match sha256 {digest}")
    path.chmod(0o755)
    return path


def _refreshed_root(cosign: Path, work: Path) -> Path | None:
    home = work / "trust-home"
    home.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    try:
        done = subprocess.run(
            [str(cosign), "initialize"], env=env, capture_output=True, timeout=120
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return None
    return next(iter(sorted(home.rglob("trusted_root.json"))), None)


def trusted_root(
    inst: Installation,
    cosign: Path,
    work: Path,
    *,
    folder: Path | None,
    given: Path | None = None,
) -> Path:
    """Refreshed online; offline the given or the installation's, never the folder's."""
    if given is not None:
        return _given(given, "--trusted-root", folder)
    if folder is None and (fresh := _refreshed_root(cosign, work)):
        return fresh
    installed = _installed_file(inst, "trusted_root.json", folder)
    if installed is None:
        raise Refused(
            "this installation has no Sigstore trust file. Pass one with --trusted-root "
            "(not from inside the folder)"
        )
    return installed


# -- verification ---------------------------------------------------------------


def verify_signature(assets: Path, channel: str, cosign: Path, root: Path) -> None:
    sums = assets / f"SHA256SUMS.{channel}"
    bundle = assets / f"SHA256SUMS.{channel}.sigstore.json"
    for path in (sums, bundle):
        if not path.is_file():
            raise Refused(f"{path.name} is missing; this release cannot be verified")
    done = subprocess.run(
        [
            str(cosign),
            "verify-blob",
            "--trusted-root",
            str(root),
            "--certificate-identity-regexp",
            IDENTITY,
            "--certificate-oidc-issuer",
            ISSUER,
            "--bundle",
            str(bundle),
            str(sums),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if done.returncode:
        said = " / ".join((done.stderr or done.stdout).strip().splitlines()[-2:])
        raise Refused(
            f"the signature of {sums.name} does not verify with the trust file {root}: {said}"
        )


def read_sums(path: Path) -> dict[str, str]:
    sums: dict[str, str] = {}
    for line in path.read_text("utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            sums[parts[1].lstrip("*")] = parts[0]
    return sums


def verify_channel(assets: Path, channel: str, tag: str) -> None:
    name = f"CHANNEL.{channel}"
    path = assets / name
    if not path.is_file():
        raise Refused(f"{name} is missing")
    value = path.read_text("utf-8", errors="replace").strip()
    if value == "hidden":
        raise Refused(f"{tag} has been withdrawn")
    if read_sums(assets / f"SHA256SUMS.{channel}").get(name) != sha256(path):
        raise Refused(f"changed file: {name} does not match the signed sums")
    if value != channel:
        raise Refused(f"{tag} is a {value!r} release; this installation is {channel!r}")


def unpack(assets: Path, channel: str, tag: str, work: Path) -> Path:
    """Unpack the bundle under *work*; returns its top folder."""
    version = tag.lstrip("v")
    archive = assets / f"otaman-{channel}-{version}-wheels.tar.gz"
    if not archive.is_file():
        raise Refused(f"{archive.name} is missing")
    into = work / "bundle"
    top_name = f"otaman-{channel}-{version}"
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                parts = Path(member.name).parts
                if not (member.isfile() or member.isdir()) or ".." in parts:
                    raise Refused(f"changed file: {archive.name} holds {member.name!r}")
                if [p for p in parts if p != "."][:1] != [top_name]:
                    raise Refused(f"changed file: {archive.name} is not one {top_name}/ folder")
            if hasattr(tarfile, "data_filter"):
                tar.extractall(into, filter="data")
            else:
                tar.extractall(into)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise Refused(f"changed file: {archive.name} cannot be unpacked ({exc})") from None
    return into / top_name


def verify_bundle(top: Path, assets: Path, channel: str) -> None:
    """Every file the release carries is listed in the signed sums, and matches."""
    sums_path = assets / f"SHA256SUMS.{channel}"
    inner = top / sums_path.name
    if inner.is_file() and inner.read_bytes() != sums_path.read_bytes():
        raise Refused(f"changed file: the bundle's {sums_path.name} is not the signed one")
    listed: set[str] = set()
    for name, digest in read_sums(sums_path).items():
        if "/" in name:
            path = name
        elif name.endswith(".whl"):
            path = f"wheels/{name}"
        elif name.endswith(".tar.gz") or name.startswith("CHANNEL."):
            path = name
        else:
            continue  # the one-liner fetches these from the tag one by one
        file = top / path
        if ".." in Path(path).parts or not file.is_file():
            raise Refused(f"the release lacks {path}")
        if sha256(file) != digest:
            raise Refused(f"changed file: {path} does not match the signed sums")
        listed.add(path)
    if not any(path.startswith("locks/") for path in listed):
        raise Refused("this release carries no dependency lock (v0.5.36 and earlier have none)")
    for sub in ("wheels", "locks", "ce"):
        for file in (top / sub).rglob("*"):
            relative = file.relative_to(top).as_posix()
            if not file.is_dir() and relative not in listed:
                raise Refused(f"unlisted file in the release: {relative}")


# -- third-party dependencies ---------------------------------------------------


def target_name(os_name: str, python: str) -> str:
    return f"{os_name}-py{python}"


def lock_file(top: Path, target: str) -> Path:
    os_name, _, python = target.partition("-")
    path = top / "locks" / f"{os_name}-x86_64-{python}.txt"
    if not path.is_file():
        raise Refused(f"this release has no dependency lock for {target}")
    return path


def read_lock(path: Path) -> list[tuple[str, str, set[str], bool]]:
    """``(name, version, sha256s, conditional)`` for every locked dependency."""
    entries: list[tuple[str, str, set[str], bool]] = []
    for line in path.read_text("utf-8").replace("\\\n", " ").splitlines():
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;]+)(.*)", line)
        if match:
            rest = match.group(3)
            hashes = set(re.findall(r"--hash=sha256:([0-9a-f]{64})", rest))
            entries.append(
                (_normal(match.group(1)), match.group(2), hashes, rest.strip().startswith(";"))
            )
    if not entries:
        raise Refused(f"{path.name} locks nothing")
    return entries


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def verify_dependencies(lock: Path, deps: Path) -> None:
    """The folder holds every locked wheel, unchanged, and nothing else."""
    if not deps.is_dir():
        raise Refused(f"the dependency folder {deps} is missing")
    entries = read_lock(lock)
    locked = {(name, version): hashes for name, version, hashes, _ in entries}
    held: set[tuple[str, str]] = set()
    for file in sorted(deps.iterdir()):
        parts = file.name.split("-")
        key = (_normal(parts[0]), parts[1]) if file.suffix == ".whl" and len(parts) >= 5 else None
        if key not in locked:
            raise Refused(f"unlisted file among the dependencies: {file.name}")
        if sha256(file) not in locked[key]:
            raise Refused(f"changed file: {file.name} does not match {lock.name}")
        held.add(key)
    missing = [
        f"{n}=={v}" for n, v, _, conditional in entries if (n, v) not in held and not conditional
    ]
    if missing:
        raise Refused(f"the folder lacks {len(missing)} locked dependencies: {', '.join(missing)}")


def download_command() -> list[str]:
    if uv := shutil.which("uv"):
        return [uv, "tool", "run", "pip", "download"]
    return [sys.executable, "-m", "pip", "download"]


def fill_dependencies(lock: Path, target: str, deps: Path) -> None:
    os_name, _, python = target.partition("-py")
    if os_name == "windows":
        platforms = ["win_amd64"]
    else:
        # pip matches manylinux tags literally, so every one is named.
        platforms = ["manylinux1_x86_64", "manylinux2010_x86_64", "manylinux2014_x86_64"]
        platforms += [f"manylinux_2_{n}_x86_64" for n in range(5, 29)]
    command = [*download_command(), "--no-deps", "--require-hashes", "--only-binary", ":all:"]
    command += ["--python-version", f"{python[0]}.{python[1:]}", "--implementation", "cp"]
    for tag in platforms:
        command += ["--platform", tag]
    command += ["--requirement", str(lock), "--dest", str(deps)]
    deps.mkdir(parents=True, exist_ok=True)
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused(f"could not download the dependencies ({type(exc).__name__})") from None
    if done.returncode:
        said = " / ".join(done.stderr.strip().splitlines()[-3:])
        raise Refused(f"could not download the locked dependencies: {said}")


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def python_of(venv: Path) -> str:
    """``312`` for the interpreter of *venv*: which lock applies to it."""
    try:
        done = subprocess.run(
            [str(venv_python(venv)), "-c", "import sys;print('%d%d'%sys.version_info[:2])"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused(f"the installation's Python cannot be run ({type(exc).__name__})") from None
    if done.returncode:
        raise Refused("the installation's Python cannot be run")
    return done.stdout.strip()


# -- all of it ------------------------------------------------------------------


@dataclass
class Prepared:
    """A release that passed every check, unpacked under the work folder."""

    tag: str
    channel: str
    assets: Path
    top: Path
    deps: Path
    verifier: Path
    #: Sigstore's public trust file. A path, not a secret.
    sigstore_root: Path
    offline: bool
    warnings: list[str] = field(default_factory=list)


def prepare(
    inst: Installation,
    work: Path,
    *,
    tag: str = "",
    folder: Path | None = None,
    given_verifier: Path | None = None,
    given_root: Path | None = None,
) -> Prepared:
    """Signature, channel, every checksum and every dependency, or :class:`Refused`.

    With *folder* nothing is downloaded and no trust is taken from it.
    """
    refuse_installation(inst)
    if folder is not None:
        tag = tag_in(folder, inst.channel, tag)
    elif not tag:
        tag = newest(inst)
    check_floor(tag)
    assets = folder
    if assets is None:
        assets = work / "assets"
        fetch_assets(inst, tag, assets)
    cosign = verifier(inst, work, folder=folder, given=given_verifier)
    root = trusted_root(inst, cosign, work, folder=folder, given=given_root)
    verify_signature(assets, inst.channel, cosign, root)
    verify_channel(assets, inst.channel, tag)
    top = unpack(assets, inst.channel, tag, work)
    verify_bundle(top, assets, inst.channel)
    target = target_name(host_os(), python_of(inst.venv))
    lock = lock_file(top, target)
    if folder is None:
        deps = work / "deps"
        fill_dependencies(lock, target, deps)
    else:
        deps = folder / "deps" / target
    verify_dependencies(lock, deps)
    warnings = []
    if TAG.fullmatch(inst.release) and version_of(tag) < version_of(inst.release):
        warnings.append(
            f"{tag} is older than the installed {inst.release}; newer state is not converted"
        )
    return Prepared(
        tag, inst.channel, assets, top, deps, cosign, root, folder is not None, warnings
    )


def fetch_folder(
    inst: Installation,
    folder: Path,
    work: Path,
    *,
    tag: str = "",
    target: str = "",
    given_verifier: Path | None = None,
    given_root: Path | None = None,
) -> tuple[str, str]:
    """``--fetch``: gather a release and its dependencies; returns ``(tag, target)``."""
    if inst.channel not in BASE_URL:
        raise Refused("the installation's channel is not known (~/.otaman/release.yaml)")
    if target and not TARGET.fullmatch(target):
        raise Refused(f"--platform is like linux-py312 or windows-py313, not {target!r}")
    target = target or target_name(host_os(), python_of(inst.venv))
    tag = tag or newest(inst)
    check_floor(tag)
    assets = work / "assets"
    fetch_assets(inst, tag, assets)
    cosign = verifier(inst, work, folder=None, given=given_verifier)
    root = trusted_root(inst, cosign, work, folder=None, given=given_root)
    verify_signature(assets, inst.channel, cosign, root)
    verify_channel(assets, inst.channel, tag)
    top = unpack(assets, inst.channel, tag, work)
    verify_bundle(top, assets, inst.channel)
    lock = lock_file(top, target)
    fill_dependencies(lock, target, work / "deps")
    verify_dependencies(lock, work / "deps")
    # Everything passed: only now is the folder written.
    (folder / "deps").mkdir(parents=True, exist_ok=True)
    for name in asset_names(tag, inst.channel):
        shutil.copy2(assets / name, folder / name)
    shutil.copytree(work / "deps", folder / "deps" / target, dirs_exist_ok=True)
    return tag, target
