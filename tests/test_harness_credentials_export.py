"""`otaman harness-credentials` — the launcher's credential call site (hcc 3.1-3.3).

`platform.yaml` declares which credentials a program's HARNESS needs. The launcher
is a generated shell script whose only invocations may be `otaman`, `tmux` and
POSIX coreutils (3.1), so the resolution happens in the CLI and the launcher evals
the result.

Three properties this surface owes its caller, one test group each:

  3.2  ONLY the declared credentials are exported. The cascade holds everything
       the tenant has; exporting all of it would hand a harness every key on the
       machine because someone added one to a shared `secrets.env`.
  3.3  An unresolvable declared credential NAMES ITSELF, exports NOTHING and exits
       non-zero. A partial export starts a harness missing exactly the credential
       it declared, failing later at its first API call far from the cause.
  3.1  The generated launcher calls `otaman` for this and acquires no new runtime
       dependency.

THE ORACLE FOR 3.2 IS A NEGATIVE: a resolvable credential that is NOT declared
must be absent from stdout. "The declared one is present" passes for an
implementation that exports the entire cascade.
"""

from __future__ import annotations

import io
import re
from contextlib import redirect_stderr, redirect_stdout

import pytest

DECLARED = "ANTHROPIC_API_KEY"
UNDECLARED = "OTAMAN_POLICY_DEPLOY_TOKEN"


@pytest.fixture
def program(tmp_path, monkeypatch):
    """A program declaring exactly one harness credential."""
    import otaman_cli.commands.harness_credentials as HC

    root = tmp_path / "meta"
    root.mkdir()
    # A real program meta carries a `.agents/` bus beside platform.yaml, and
    # `_is_program_root` uses exactly that to tell the meta from a dead org-level
    # platform.yaml and from the self-contained copy `init` writes into
    # `launcher/`. Omitting it made these fixtures indistinguishable from that
    # launcher copy — which is the shape hcc 6.1 defect 1 turned out to be
    # (spec-agent 20261227T094947). Creating it makes the fixture faithful; the
    # check it satisfies is not relaxed.
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        f"project: demo\nversion: '1.0'\nrepos: []\nharness_credentials:\n  - {DECLARED}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(HC, "find_project_root", lambda *a, **k: root, raising=True)
    return root


def _run(argv, *, resolver=None, monkeypatch=None):
    """Drive the verb, optionally with a stubbed cascade resolver."""
    from otaman_cli.commands.harness_credentials import cmd_harness_credentials

    if resolver is not None:
        import otaman_core._secrets as S

        monkeypatch.setattr(S, "resolve_cascade", resolver, raising=True)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cmd_harness_credentials(argv)
    return rc, out.getvalue(), err.getvalue()


def _exported(stdout: str) -> dict[str, str]:
    found = {}
    for line in stdout.splitlines():
        m = re.match(r"export ([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line.strip())
        if m:
            found[m.group(1)] = m.group(2)
    return found


# ------------------------------------------------------------- 3.2


def test_only_the_DECLARED_credential_is_exported(program, monkeypatch) -> None:
    """THE NEGATIVE ORACLE. The resolver below would happily return a value for a
    credential nobody declared; it must never be asked for one, and must never
    appear on stdout."""
    asked: list[str] = []

    def resolver(key, **_kw):
        asked.append(key)
        return f"value-of-{key}"

    rc, out, _err = _run(["export"], resolver=resolver, monkeypatch=monkeypatch)

    assert rc == 0, f"a resolvable declaration failed: {out}"
    assert DECLARED in _exported(out), f"the declared credential is missing: {out}"
    assert UNDECLARED not in out, (
        "an UNDECLARED credential reached stdout — this exports the cascade rather "
        f"than the declaration:\n{out}"
    )
    assert asked == [DECLARED], f"the cascade was queried for more than the declaration: {asked}"


def test_an_empty_declaration_is_silent_success(tmp_path, monkeypatch) -> None:
    """CONTROL. A program needing no harness credentials must not make its
    launcher fail, and the launcher evals this output — so `eval ""` must be the
    no-op path, not an error."""
    import otaman_cli.commands.harness_credentials as HC

    root = tmp_path / "meta"
    root.mkdir()
    # A real program meta carries a `.agents/` bus beside platform.yaml, and
    # `_is_program_root` uses exactly that to tell the meta from a dead org-level
    # platform.yaml and from the self-contained copy `init` writes into
    # `launcher/`. Omitting it made these fixtures indistinguishable from that
    # launcher copy — which is the shape hcc 6.1 defect 1 turned out to be
    # (spec-agent 20261227T094947). Creating it makes the fixture faithful; the
    # check it satisfies is not relaxed.
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setattr(HC, "find_project_root", lambda *a, **k: root, raising=True)

    rc, out, _err = _run(["export"])
    assert rc == 0 and out == "", f"rc={rc} stdout={out!r}"


# ------------------------------------------------------------- 3.3


def test_an_unresolvable_credential_NAMES_ITSELF_and_fails(program, monkeypatch) -> None:
    rc, out, err = _run(["export"], resolver=lambda key, **_kw: None, monkeypatch=monkeypatch)

    assert rc != 0, "an unresolvable declared credential exited 0"
    assert DECLARED in err, f"the refusal does not name the credential:\n{err}"
    assert _exported(out) == {}, f"it exported something anyway:\n{out}"


def test_a_PARTIAL_failure_exports_NOTHING(tmp_path, monkeypatch) -> None:
    """All-or-nothing. A harness started with one of two declared credentials is
    the silent degrade this change exists to prevent — and the stdout is eval'd,
    so a partial emission would export the resolvable one and silently omit the
    other."""
    import otaman_cli.commands.harness_credentials as HC

    root = tmp_path / "meta"
    root.mkdir()
    # A real program meta carries a `.agents/` bus beside platform.yaml, and
    # `_is_program_root` uses exactly that to tell the meta from a dead org-level
    # platform.yaml and from the self-contained copy `init` writes into
    # `launcher/`. Omitting it made these fixtures indistinguishable from that
    # launcher copy — which is the shape hcc 6.1 defect 1 turned out to be
    # (spec-agent 20261227T094947). Creating it makes the fixture faithful; the
    # check it satisfies is not relaxed.
    (root / ".agents" / "bus" / "active").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        f"project: demo\nversion: '1.0'\nrepos: []\n"
        f"harness_credentials:\n  - {DECLARED}\n  - SECOND_KEY\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(HC, "find_project_root", lambda *a, **k: root, raising=True)

    rc, out, err = _run(
        ["export"],
        resolver=lambda key, **_kw: "ok" if key == DECLARED else None,
        monkeypatch=monkeypatch,
    )

    assert rc != 0
    assert _exported(out) == {}, (
        f"the resolvable half was exported while the other was missing:\n{out}"
    )
    assert "SECOND_KEY" in err, f"the unresolvable one is not named:\n{err}"


def test_an_empty_string_counts_as_unresolved(program, monkeypatch) -> None:
    """A blank line in `secrets.env` yields "" — exporting that is worse than
    failing, because the harness then authenticates with an empty credential."""
    rc, out, err = _run(["export"], resolver=lambda key, **_kw: "", monkeypatch=monkeypatch)
    assert rc != 0 and _exported(out) == {}, f"rc={rc} out={out!r}"
    assert DECLARED in err


# ------------------------------------------------- the value never leaks


def test_a_value_with_shell_METACHARACTERS_is_quoted(program, monkeypatch) -> None:
    """stdout is `eval`'d by the caller. An unquoted value containing a quote
    would break out of the string and be executed as shell."""
    nasty = "a'b;echo PWNED;#"
    rc, out, _err = _run(["export"], resolver=lambda key, **_kw: nasty, monkeypatch=monkeypatch)

    assert rc == 0
    import shlex
    import shutil
    import subprocess

    # PLATFORM-INDEPENDENT PROOF, because the launcher is a POSIX shell script
    # whatever the host is. `shlex.split` is the exact inverse of `shlex.quote`,
    # so a round-trip to the original value proves the quoting is correct POSIX
    # quoting — on Windows too, where the shell cannot be run.
    #
    # The first version only ran `bash -c` and so FAILED on windows-latest while
    # passing on ubuntu and macos: the property is cross-platform, the instrument
    # was not. Same class as the separator assumption in cli #391.
    emitted = out.strip()
    assert emitted.startswith(f"export {DECLARED}="), emitted
    # shlex.split yields ['export', 'NAME=value'] — the assignment is [1], not [0].
    round_tripped = shlex.split(emitted)[1]
    assert round_tripped == f"{DECLARED}={nasty}", (
        f"the quoted value does not round-trip through shlex: {round_tripped!r}"
    )

    # CORROBORATION in a real shell, where one exists. EXACT equality is the whole
    # assertion: if the `;echo PWNED;` had escaped the quoting it would have run
    # as a command and put an extra line on stdout, so byte-for-byte equality
    # means nothing else executed.
    #
    # (A first version also asserted `"PWNED" not in got`, which is nonsense: the
    # string is part of the VALUE, so it is present precisely when quoting
    # WORKED. The test was wrong and the code was right.)
    # `shutil.which("bash")` is NOT enough: on windows-latest it finds WSL's
    # `bash.exe` stub, which is findable but not functional — it answered this
    # test with "Windows Subsystem for Linux has no installed distributions" in
    # UTF-16 and the assertion compared that to the credential.
    #
    # So the instrument is validated before it is trusted: a bash that cannot
    # round-trip `printf ok` cannot be used to prove anything about quoting.
    # That is the same rule this suite applies to everything else — verify the
    # probe, then believe the measurement.
    def _bash_works() -> bool:
        if not shutil.which("bash"):
            return False
        try:
            probe = subprocess.run(
                ["bash", "-c", "printf ok"], capture_output=True, text=True, timeout=20
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return probe.returncode == 0 and probe.stdout == "ok"

    if _bash_works():
        script = f'{out}\nprintf "%s" "${DECLARED}"'
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        assert proc.stdout == nasty, (
            f"the value did not survive an eval intact: {proc.stdout!r} != {nasty!r}"
        )
        assert proc.returncode == 0, f"the eval errored: {proc.stderr}"


def test_the_value_is_never_echoed_to_stderr(program, monkeypatch) -> None:
    """Human-facing output goes to stderr; the value must not. Otherwise a
    launcher log keeps the credential the file was never allowed to hold."""
    secret = "sk-ant-TOPSECRET"
    _rc, _out, err = _run(["export"], resolver=lambda key, **_kw: secret, monkeypatch=monkeypatch)
    assert secret not in err, f"the resolved value was echoed to stderr:\n{err}"


def test_list_resolves_NOTHING(program, monkeypatch) -> None:
    """`list` is for seeing what is declared. It must not touch the cascade — an
    operator inspecting a declaration should not cause a secret read."""
    asked: list[str] = []

    rc, out, _err = _run(
        ["list"], resolver=lambda key, **_kw: asked.append(key) or "v", monkeypatch=monkeypatch
    )
    assert rc == 0
    assert DECLARED in out
    assert asked == [], f"`list` resolved credentials: {asked}"


def test_the_home_is_NAMED_not_inherited(program, monkeypatch) -> None:
    """Path A must resolve against the INVOKER's home — the user that will run the
    spawned harness — and must say so rather than inheriting it.

    runner-agent reconciled this across both halves (20261227T084753): core
    proposed both paths name the SAME home; measured, they must NOT, because Path
    A spawns as the invoker and Path B as the daemon user. Each resolves against
    the home of the user who will RUN the spawned process, so the paths diverging
    when those users differ is faithful resolution rather than a defect.

    Behaviour-neutral by construction — `home=Path.home()` is what omitting it
    already meant — so the oracle is the CALL, which is the thing a future reader
    would otherwise have to guess at.
    """
    from pathlib import Path as _P

    seen: dict[str, object] = {}

    def resolver(key, **kw):
        seen.update(kw)
        return "v"

    _rc, _out, _err = _run(["export"], resolver=resolver, monkeypatch=monkeypatch)

    assert "home" in seen, (
        "resolve_cascade was called without naming `home` — an omission a reader "
        "cannot distinguish from an oversight, which is the whole point of naming it"
    )
    assert seen["home"] == _P.home(), (
        f"the home is not the invoking user's: {seen['home']!r} != {_P.home()!r}. "
        "The harness runs as the invoker, so any other home resolves a credential "
        "the spawned process cannot read."
    )


# ------------------------------------------------------------- 3.1


def test_the_rendered_launcher_calls_otaman_for_this(tmp_path) -> None:
    from otaman_cli.init.generator import generate
    from otaman_cli.init.wizard import default_settings

    body = generate(
        default_settings(project_name="proj", extra_agent_names=["spec-agent"]),
        tmp_path / "launcher",
    ).launch_sh.read_text(encoding="utf-8")

    assert "otaman harness-credentials export" in body, (
        "the launcher does not ask the CLI for the declared credentials"
    )
    assert "launching NOTHING" in body, "the launcher does not abort on an unresolvable credential"


def test_the_abort_precedes_any_session_start(tmp_path) -> None:
    """3.3 is "launches NOTHING", so the check must sit above start_session —
    below it, a failure would abort after the first pane was already up."""
    from otaman_cli.init.generator import generate
    from otaman_cli.init.wizard import default_settings

    lines = (
        generate(
            default_settings(project_name="proj", extra_agent_names=["spec-agent"]),
            tmp_path / "launcher",
        )
        .launch_sh.read_text(encoding="utf-8")
        .splitlines()
    )
    guard = next(i for i, ln in enumerate(lines) if "harness-credentials export" in ln)
    spawn = next(i for i, ln in enumerate(lines) if ln.startswith("start_session()"))
    assert guard < spawn, f"the credential guard (line {guard}) is below start_session ({spawn})"


def test_the_launcher_acquires_no_new_runtime_dependency(tmp_path) -> None:
    """3.1 explicitly: only otaman, tmux and POSIX coreutils. A `jq`, `curl` or
    `python` here would make the generated file need something the tenant may not
    have — which is the whole reason resolution lives in the CLI."""
    from otaman_cli.init.generator import generate
    from otaman_cli.init.wizard import default_settings

    body = generate(
        default_settings(project_name="proj", extra_agent_names=["spec-agent"]),
        tmp_path / "launcher",
    ).launch_sh.read_text(encoding="utf-8")

    forbidden = [tool for tool in ("jq", "curl", "wget", "python3 -c") if f"{tool} " in body]
    assert not forbidden, f"the launcher now invokes {forbidden} — a new runtime dependency"
