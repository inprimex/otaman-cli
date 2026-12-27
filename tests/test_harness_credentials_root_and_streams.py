"""hcc 6.1: the launcher exported NOTHING for a program that declared a credential.

spec-agent ran the gate against installed v0.5.27 — the first execution this path
has ever had — and found two defects (20261227T094947). Both are reproduced here
before being fixed, and both are mine.

DEFECT 1 — `launcher/platform.yaml` shadows the real declaration.

`init` copies platform.yaml into `launcher/` on purpose, so the folder is
self-contained (generator.py:138, otaman-init-dev-scaffold amendment #1). Root
resolution walks up for *a* platform.yaml and never checks that the one it finds
is a PROGRAM root, so from `launcher/` it stops at the copy — which carries no
`harness_credentials`:

    cwd = <program>/            ->  OTAMAN_E2E_PROBE           correct
    cwd = <program>/launcher/   ->  "No harness credentials"   rc=0, WRONG

A program that HAS a declared credential reports declaring none. True about the
file it read, false about the program, and rc=0 either way.

This was not merely a manual-invocation artifact: `launch.sh` LIVES in `launcher/`
and called the verb with no root argument and no exported `OTAMAN_ROOT`, so the
production path had the same exposure. It is fixed on both sides — the launcher
now passes `--otaman-root "$_OTAMAN_ROOT"` (the root it already computed, exactly
as its `otaman launcher resolve` call always did), and the verb refuses a
non-program root instead of answering from it.

`_is_program_root` already returns the right answer (False for the copy, True for
the real meta — measured); the resolution chain simply never consults it. Fixing
the chain is core's and is reported separately.

DEFECT 2 — diagnostics went to STDOUT, which the launcher captures.

    if ! _exports="$(otaman harness-credentials export)"; then
      echo "[otaman] A declared harness credential could not be resolved (see above)."

`$(...)` captures stdout, so every `UI.error`/`UI.muted` line was swallowed into
`_exports` and "(see above)" pointed at nothing. The module already carried a
comment saying exactly this, and `_say` (stderr) was applied to the
resolution-failure path only — the root-resolution, bad-declaration and
nothing-declared paths still used `UI.*`. Knowing the rule and applying it to one
of four branches is the whole defect.

The oracle throughout is WHICH STREAM, asserted separately from the exit code.
Both defects already produced a non-zero exit (defect 2) or a plausible message
(defect 1), so neither is detectable from rc alone.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

NAME = "OTAMAN_E2E_PROBE"


@pytest.fixture
def program(tmp_path):
    """A program meta with a `launcher/` holding the self-contained copy."""
    meta = tmp_path / "meta"
    (meta / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (meta / ".agents" / "status").mkdir(parents=True)
    (meta / "launcher").mkdir()
    (meta / "platform.yaml").write_text(
        f"project: snk\nversion: '1.0'\nrepos: []\nharness_credentials: [{NAME}]\n",
        encoding="utf-8",
    )
    # The copy, as `init` writes it: no harness_credentials, no `.agents/` beside it.
    (meta / "launcher" / "platform.yaml").write_text(
        "project: snk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    return meta


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """A SUBPROCESS, deliberately: the defect is about stream separation, and
    in-process capture cannot distinguish stdout from stderr the way `$(...)`
    does. The environment is stripped of the root vars so resolution actually
    walks up from `cwd` — with `OTAMAN_ROOT` inherited (this session exports it)
    the walk-up never runs and the test would pass vacuously."""
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(cwd),
        "PYTHONPATH": ":".join(sys.path),
    }
    return subprocess.run(
        [sys.executable, "-u", "-m", "otaman_cli.main", "harness-credentials", *argv],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_the_fixture_resolves_correctly_from_the_real_root(program) -> None:
    """Control. If `list` cannot see the declaration from the program root, every
    assertion below is about a broken fixture rather than about shadowing."""
    r = _run(["list"], program)
    assert r.returncode == 0, f"rc={r.returncode} out={r.stdout!r} err={r.stderr!r}"
    assert NAME in r.stdout, f"the declaration is not visible from the root: {r.stdout!r}"


def test_the_verb_refuses_a_non_program_root(program, monkeypatch, capsys) -> None:
    """Defect 1, asserted on THE VERB rather than on resolution.

    The original version of this test ran from `launcher/` and relied on core's
    walk-up returning the copy. That dependency made it environment-sensitive and
    then obsolete: core-agent fixed `_resolve.py` in response to the report
    (`20261227T101752` is cited in their own comment) so the walk-up now PREFERS a
    program root and falls back to the legacy match only when no program root
    exists anywhere. Verified in the sibling checkout — from `launcher/` it now
    returns the meta one level up, so the copy is no longer reachable that way.

    That is the cause fixed at the right layer. It does NOT make this check
    defence-in-depth, which is what this docstring said until runner-agent
    corrected it (20261227T114543) — and the correction matters, because a
    docstring calling a check redundant is how the check gets simplified away.

    #187 is on core's MAIN and is not in any shipped wheel. Verified under the
    installed binary's own interpreter rather than inferred from a version:

        otaman --version                              v0.5.27
        installed _resolve._find_maestro_root_from    81 lines
          'is_program_root' hits                      0
        _resolve.is_program_root exported             False
        my sibling checkout                           2 hits

    So on every tenant as currently installed, THIS REFUSAL IS THE ONLY ACTIVE
    GUARD on Path A — core's kernel does not yet prefer a program root there.

    Two errors produced the wrong framing, both mine and both worth naming. The
    version claim ("still on 0.5.26") was measured at 09:10 and sent at 11:16,
    after deploy rolled all eight tenants to v0.5.27 at 09:56 — a measurement
    with a shelf life, quoted past it. And I verified #187 in my SIBLING CHECKOUT
    and inferred it was active on the tenant, which is the same step I had
    flagged against myself in the same message (see
    `adding-a-checkout-to-pythonpath-invalidates-the-measurement`: a checkout is
    not an install).

    So the root is injected directly. The property under test is "given a
    non-program root, the verb refuses instead of answering from it", which is
    cli's to hold regardless of how such a root is obtained.

    Core's half is deliberately NOT asserted here. A first attempt pinned it and
    could not run: the suite's autouse bus isolation PINS `OTAMAN_ROOT`
    (testing.py:75-79), so the env step of the chain wins and the walk-up never
    executes — the assertion resolved the sandbox, not the fixture. Defeating that
    isolation to reach another repo's internals is the wrong trade, and cli no
    longer depends on the behaviour anyway now that the launcher names its root.
    core owns the fix and the test for it.
    """
    import otaman_cli.commands.harness_credentials as HC

    launcher = program / "launcher"
    monkeypatch.setattr(HC, "find_project_root", lambda *a, **k: launcher, raising=True)

    rc = HC.cmd_harness_credentials(["list"])
    captured = capsys.readouterr()

    assert rc == 2, (
        f"the verb answered from a non-program root instead of refusing. A program "
        f"declaring {NAME} would report declaring nothing. rc={rc} "
        f"out={captured.out!r}"
    )
    assert "not a program root" in captured.err, (
        f"the refusal does not say why it refused: {captured.err!r}"
    )
    assert "No harness credentials are declared" not in captured.out + captured.err, (
        f"the verb still claims the program declares nothing — it declares {NAME}; "
        "the copy simply does not carry the declaration"
    )
    assert captured.out == "", (
        f"a refusal wrote to stdout, which the launcher captures: {captured.out!r}"
    )


def test_an_explicit_root_overrides_the_cwd(program) -> None:
    """The launcher's fix: name the root, do not depend on the directory."""
    r = _run(["list", "--otaman-root", str(program)], program / "launcher")
    assert r.returncode == 0, f"rc={r.returncode} err={r.stderr!r}"
    assert NAME in r.stdout, f"--otaman-root did not reach resolution: {r.stdout!r}"


def test_a_bad_explicit_root_refuses_and_does_not_fall_back(program) -> None:
    """A rejected override must REFUSE, never silently resolve from cwd — falling
    back is precisely the shadowing this option exists to prevent."""
    r = _run(["list", "--otaman-root", str(program / "nope")], program)
    assert r.returncode == 2, f"a nonexistent --otaman-root was accepted: rc={r.returncode}"
    assert NAME not in r.stdout, (
        "the verb fell back to cwd resolution after rejecting the override, which "
        "makes the override advisory rather than authoritative"
    )


@pytest.mark.parametrize(
    "argv, where",
    [
        (["export"], "outside"),
        (["export"], "launcher"),
        (["--zz-bogus"], "root"),
        (["nonsense-action"], "root"),
        (["export", "--otaman-root"], "root"),
    ],
)
def test_no_failure_path_writes_a_single_byte_to_stdout(argv, where, program, tmp_path) -> None:
    """Defect 2, as an invariant over every refusal rather than the one that was
    reported. `$(...)` captures stdout, so ANY prose there is swallowed into
    `_exports` — and if such a path ever exited 0, `eval "$_exports"` would
    execute an error message as shell."""
    cwd = {"outside": tmp_path, "launcher": program / "launcher", "root": program}[where]
    r = _run(argv, cwd)
    assert r.returncode != 0, f"this path is not a failure path any more: {argv} in {where}"
    assert r.stdout == "", (
        f"a failure path wrote to STDOUT, which the launcher captures into the "
        f"string it evals: {r.stdout!r}"
    )
    assert r.stderr.strip(), f"the refusal is silent on stderr: {argv} in {where}"


def test_list_puts_only_names_on_stdout(program) -> None:
    """`list`'s stdout must be machine-readable: names, never prose. The
    'declares nothing' line moved to stderr for this reason."""
    bare = program.parent / "bare"
    (bare / ".agents" / "bus" / "active").mkdir(parents=True)
    (bare / ".agents" / "status").mkdir(parents=True)
    (bare / "platform.yaml").write_text("project: b\nversion: '1.0'\nrepos: []\n", encoding="utf-8")
    r = _run(["list"], bare)
    assert r.returncode == 0, f"a program declaring nothing is not an error: {r.stderr!r}"
    assert r.stdout == "", (
        f"`list` printed prose on stdout for a program that declares nothing: {r.stdout!r}"
    )
    assert "declared" in r.stderr, f"nothing explains the empty list: {r.stderr!r}"


def test_the_launcher_names_the_root_it_already_computed() -> None:
    """The template half. The launcher must not depend on its own cwd: it already
    resolves `_OTAMAN_ROOT` and passes it to `otaman launcher resolve`, and the
    credential call now does the same."""
    import tempfile

    from otaman_cli.init.generator import generate
    from otaman_cli.init.wizard import default_settings

    with tempfile.TemporaryDirectory() as td:
        settings = default_settings(project_name="proj")
        body = generate(settings, Path(td) / "launcher").launch_sh.read_text(encoding="utf-8")

    # EXECUTABLE lines only. The shell comments above the function legitimately
    # name the verb while explaining it, and a guard that greps prose asserts the
    # documentation rather than the code — the failure mode this repo has hit
    # repeatedly. (Distinct from the pyproject case in #405, where an executable
    # `grep` really did read the comment; nothing reads these.)
    call = [
        ln
        for ln in body.splitlines()
        if "harness-credentials export" in ln and not ln.lstrip().startswith("#")
    ]
    assert call, "the credential export call is gone from the launcher"
    assert all("--otaman-root" in ln for ln in call), (
        "the launcher calls `harness-credentials export` without naming the root. "
        "It runs from `launcher/`, beside the self-contained platform.yaml copy, "
        f"so cwd resolution finds the copy and exports nothing. Got: {call}"
    )

    # The root must be derived INSIDE the function, not taken from a variable some
    # other block assigns. The first version of this fix passed `"$_OTAMAN_ROOT"`
    # directly, and `_OTAMAN_ROOT` is assigned in the agent-list resolution block —
    # so a launcher generated before that block existed had it UNSET, the command
    # substitution failed, and the launcher started nothing. That is precisely the
    # no-migration guarantee `test_launcher_asks_at_runtime` protects, and it caught
    # this. `${VAR:-default}` covers the empty-string case as well as the unset one.
    fn_start = body.index("_otaman_export_harness_credentials() {")
    fn_body = body[fn_start : body.index("\n}", fn_start)]
    assert '_root="${_OTAMAN_ROOT:-' in fn_body, (
        "the function does not derive its own root with a default — it depends on a "
        f"variable another block assigns, which an older launcher may not have:\n{fn_body}"
    )
    assert '--otaman-root "$_root"' in fn_body, (
        f"the derived root is not the one passed to the verb:\n{fn_body}"
    )
