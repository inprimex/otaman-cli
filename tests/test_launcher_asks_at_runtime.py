"""launcher-config-runtime-effect 2.1-2.4 — the launcher ASKS, it does not assume.

`ALL_AGENTS` was baked at generation time, so enabling an agent in
`launch-settings.yaml` had no effect until someone re-ran `otaman init` — and
re-running it discarded the edit (3.x). Iteration 1 measured the failing case
exactly: `started=0 skipped=1`.

Asserted by RUNNING the generated launcher, per this change's own gate preamble:
"the defect this change fixes was invisible in the template and obvious on the
first run." That was true again here. The first version of the runtime block used
`${OTAMAN_ROOT:-$(dirname $0)/..}`, and an inherited `OTAMAN_ROOT` — the tenant
profile exports one — won over the launcher's own directory, so a launcher
generated for one program resolved a DIFFERENT program's agent list and said
nothing unusual. Jinja rendered it, `bash -n` passed it, and only running it
showed the wrong answer.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

jinja2 = pytest.importorskip("jinja2")

TEMPLATES = Path(__file__).resolve().parent.parent / "src" / "otaman_cli" / "init" / "templates"

pytestmark = [
    pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX launcher; Windows uses launch.ps1"),
]


def _render(tmp_path: Path, baked: list[str]) -> Path:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATES)))
    out = env.get_template("launch.sh.j2").render(
        agents=[{"name": n, "enabled": True} for n in baked],
        agent_repos={n: f"repo-{n}" for n in baked},
        connection={"mode": "local"},
        tmux={"session_prefix": "ot", "layout": "tiled"},
        launch=None,
    )
    launcher = tmp_path / "launcher"
    launcher.mkdir(exist_ok=True)
    script = launcher / "launch.sh"
    script.write_text(out, encoding="utf-8")
    return script


def _otaman_stub(tmp_path: Path, body: str) -> Path:
    binp = tmp_path / "bin"
    binp.mkdir(exist_ok=True)
    f = binp / "otaman"
    f.write_text(body, encoding="utf-8")
    f.chmod(0o755)
    for extra in ("tmux", "claude"):
        g = binp / extra
        g.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        g.chmod(0o755)
    return binp


def _probe(script: Path, binp: Path, *, env_extra: dict[str, str] | None = None):
    """Run the launcher only as far as the resolution, then print what it got.

    Stops at `SELECTED=` deliberately: past that point the script spawns real
    tmux sessions, each a live Claude process. The resolution is what 2.1 is
    about, and running the spawn loop would test the stubs.
    """
    text = script.read_text(encoding="utf-8")
    head, _, _ = text.partition("\nSELECTED=")
    probe = script.parent / "probe.sh"
    probe.write_text(head + '\nprintf "resolved:%s\\n" "${ALL_AGENTS[*]-}"\n', encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{binp}{os.pathsep}{os.environ['PATH']}",
    }
    # The defect this test found: an ambient OTAMAN_ROOT must not repoint a
    # generated launcher. Set it to something wrong on purpose.
    env["OTAMAN_ROOT"] = str(script.parent.parent / "a-different-program")
    env.update(env_extra or {})
    proc = subprocess.run(
        ["bash", str(probe)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL
    )
    resolved = ""
    for line in proc.stdout.splitlines():
        if line.startswith("resolved:"):
            resolved = line[len("resolved:") :].strip()
    return proc.returncode, resolved, proc.stdout + proc.stderr


EMITS_TWO = (
    "#!/usr/bin/env bash\necho \"export OTAMAN_AGENTS_ENABLED='spec-agent cli-agent'\"\nexit 0\n"
)
EMITS_ONE = "#!/usr/bin/env bash\necho \"export OTAMAN_AGENTS_ENABLED='spec-agent'\"\nexit 0\n"
EMITS_EMPTY = "#!/usr/bin/env bash\necho \"export OTAMAN_AGENTS_ENABLED=''\"\nexit 0\n"
EMITS_NOTHING = "#!/usr/bin/env bash\necho '# no agents block declared'\nexit 0\n"
FAILS = "#!/usr/bin/env bash\necho 'boom: resolver exploded' >&2\nexit 1\n"


def test_the_resolved_list_wins_over_a_disagreeing_baked_list(tmp_path: Path) -> None:
    """2.1, in the only direction that cannot be faked.

    The baked list says ONE agent; the resolver says TWO. If the launcher still
    baked its answer, it would report one — so two can only come from asking.
    """
    script = _render(tmp_path, ["spec-agent"])
    rc, resolved, out = _probe(script, _otaman_stub(tmp_path, EMITS_TWO))
    assert rc == 0, out
    assert resolved == "spec-agent cli-agent", (
        "the launcher did not take the resolved list — it baked its answer:\n" + out
    )


def test_the_resolver_can_also_REMOVE_an_agent_the_baked_list_has(tmp_path: Path) -> None:
    """The reverse: disabling in settings must take effect without regeneration."""
    script = _render(tmp_path, ["spec-agent", "cli-agent"])
    rc, resolved, out = _probe(script, _otaman_stub(tmp_path, EMITS_ONE))
    assert rc == 0, out
    assert resolved == "spec-agent", out


def test_an_ambient_otaman_root_does_not_repoint_the_launcher(tmp_path: Path) -> None:
    """The bug only a run could find.

    `_probe` sets OTAMAN_ROOT to a non-existent sibling. A launcher that honoured
    it would resolve against the wrong tree. The stub answers regardless, so what
    this pins is the ROOT ARGUMENT the launcher passes.
    """
    script = _render(tmp_path, ["spec-agent"])
    recorder = (
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$ARGS_LOG"\n'
        "echo \"export OTAMAN_AGENTS_ENABLED='spec-agent'\"\n"
        "exit 0\n"
    )
    args_log = tmp_path / "args.txt"
    args_log.write_text("", encoding="utf-8")
    rc, _, out = _probe(
        script, _otaman_stub(tmp_path, recorder), env_extra={"ARGS_LOG": str(args_log)}
    )
    assert rc == 0, out
    recorded = args_log.read_text(encoding="utf-8")
    assert "a-different-program" not in recorded, (
        "the launcher passed the ambient OTAMAN_ROOT as its root — a launcher "
        "generated for one program would resolve another's agent list:\n" + recorded
    )
    assert str(script.parent.parent) in recorded, (
        "the launcher did not pass its OWN tree as the root:\n" + recorded
    )


def test_an_undeclared_agents_block_keeps_the_baked_fallback(tmp_path: Path) -> None:
    """Absence is not an empty list.

    `launcher resolve` emits OTAMAN_AGENTS_ENABLED only when `agents:` is
    declared. No line means "this settings file says nothing about agents", and
    the baked list stands — reading absence as empty would silently stop the fleet.
    """
    script = _render(tmp_path, ["spec-agent", "cli-agent"])
    rc, resolved, out = _probe(script, _otaman_stub(tmp_path, EMITS_NOTHING))
    assert rc == 0, out
    assert resolved == "spec-agent cli-agent", out


def test_declared_but_none_enabled_resolves_to_nothing_not_the_baked_list(tmp_path: Path) -> None:
    """The other side of that distinction, which is why it has to exist.

    An explicit empty set is an ANSWER: the operator disabled everything. Falling
    back to the baked list here would launch agents they turned off.
    """
    script = _render(tmp_path, ["spec-agent", "cli-agent"])
    rc, resolved, out = _probe(script, _otaman_stub(tmp_path, EMITS_EMPTY))
    assert rc == 0, out
    assert resolved == "", (
        "an explicitly empty enabled set fell back to the baked list, so agents "
        "the operator disabled would start:\n" + out
    )


# ----------------------------------------------------------------- 2.2 failures


def _run_full(script: Path, binp: Path):
    env = {**os.environ, "PATH": f"{binp}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL
    )
    return proc.returncode, proc.stdout + proc.stderr


def test_a_failed_resolution_launches_nothing_and_exits_nonzero(tmp_path: Path) -> None:
    """2.2 — never an empty set reported as success.

    The template's own `_count` comment records the prior incident of exactly this
    shape: "turning 'launched nothing' into a success".
    """
    script = _render(tmp_path, ["spec-agent"])
    rc, out = _run_full(script, _otaman_stub(tmp_path, FAILS))
    assert rc != 0, "a failed resolution exited 0 — that is the no-silent-success violation"
    assert "launching NOTHING" in out, out
    assert "boom: resolver exploded" in out, (
        "the underlying failure was swallowed; the operator cannot tell why:\n" + out
    )


def test_a_failed_resolution_does_not_fall_back_to_the_baked_list(tmp_path: Path) -> None:
    """Falling back on failure would re-create the defect, silently."""
    script = _render(tmp_path, ["spec-agent", "cli-agent"])
    rc, out = _run_full(script, _otaman_stub(tmp_path, FAILS))
    assert rc != 0
    assert "new-session" not in out and "spawn" not in out, out


def test_a_missing_otaman_refuses_before_launching(tmp_path: Path) -> None:
    """The dependency the launcher now needs earlier than it used to."""
    script = _render(tmp_path, ["spec-agent"])
    empty = tmp_path / "empty"
    empty.mkdir()
    env = {**os.environ, "PATH": f"{empty}{os.pathsep}/usr/bin{os.pathsep}/bin"}
    proc = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, out
    assert "otaman is required" in out, out


# ------------------------------------------------------------ 2.3 / dependencies


def test_prefix_and_layout_are_still_baked_deliberately(tmp_path: Path) -> None:
    """2.3 — out of scope by design D5, and recorded as deliberate.

    A later reader finding PREFIX baked beside a runtime-resolved agent list should
    see a test saying that is a decision, not an oversight.
    """
    script = _render(tmp_path, ["spec-agent"])
    text = script.read_text(encoding="utf-8")
    assert 'PREFIX="ot"' in text, "session_prefix is no longer baked — D5 says it should be"
    assert 'LAYOUT="tiled"' in text, "layout is no longer baked — D5 says it should be"


def test_the_launcher_still_depends_only_on_otaman_and_tmux(tmp_path: Path) -> None:
    """D5/(c)'s whole point, which a later edit could trade away unnoticed.

    Asking the CLI was chosen over parsing YAML in bash or calling a plugin
    script precisely to keep this property. A test that does not check it lets the
    next change spend it.
    """
    script = _render(tmp_path, ["spec-agent"])
    # Comments are stripped first. The template DISCUSSES
    # `otaman-plugin/scripts/launch-agents.sh` at length — it is the reference
    # implementation the help guard was written after — and a check that cannot
    # tell a citation from an invocation would either fail on correct code or be
    # silenced into uselessness.
    code = "\n".join(
        line
        for line in script.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    # The installed plugin tree is DATA the launcher hands to `claude`, so its hooks
    # (the write guards) load. Nothing in it is run here, and a missing tree is a
    # warning, not a failure — so the dependency set is unchanged.
    code = code.replace("/.otaman/otaman-plugin-tree", "")
    for forbidden in ("python", "yq ", "jq ", "launch-agents.sh", "otaman-plugin"):
        assert forbidden not in code, (
            f"the generated launcher now invokes {forbidden!r}; its declared "
            "dependency set is `otaman` + `tmux` and must stay that (D5/(c))"
        )


# ------------------------------------------------------------------ 2.4 / D6


def _pre_change_shape(script: Path) -> Path:
    """The launcher as it was generated BEFORE this change.

    Produced by removing the runtime-resolution block, which is exactly what the
    template looked like: `ALL_AGENTS=(...)` baked, and nothing else. Derived from
    the current render rather than hand-written, so it cannot drift into a shape
    that was never shipped.
    """
    text = script.read_text(encoding="utf-8")
    start = text.index("# ---------- the enabled agent list, resolved at RUNTIME")
    end = text.index("\nSELECTED=")
    baked = [line for line in text[start:end].splitlines() if line.startswith("_BAKED_AGENTS=(")][
        0
    ].replace("_BAKED_AGENTS=(", "ALL_AGENTS=(")
    old = script.parent / "launch-old.sh"
    old.write_text(text[:start] + baked + text[end:], encoding="utf-8")
    return old


def test_a_launcher_generated_before_this_change_still_launches_its_baked_list(
    tmp_path: Path,
) -> None:
    """D6 — no migration. An old launcher on disk keeps working, untouched.

    It must also call NO new verb: an old script that started asking would be a
    migration nobody opted into, and it would fail against a CLI that predates
    `launcher resolve`.
    """
    script = _render(tmp_path, ["spec-agent", "cli-agent"])
    old = _pre_change_shape(script)

    args_log = tmp_path / "old-args.txt"
    args_log.write_text("", encoding="utf-8")
    binp = _otaman_stub(
        tmp_path,
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$ARGS_LOG"\nexit 0\n',
    )
    # tmux must report "no such session" so the spawn path is taken, and record.
    (binp / "tmux").write_text(
        "#!/usr/bin/env bash\n"
        'case " $* " in *" has-session "*) exit 1 ;; esac\n'
        'printf "TMUX %s\\n" "$*" >> "$ARGS_LOG"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    (binp / "tmux").chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{binp}{os.pathsep}{os.environ['PATH']}",
        "ARGS_LOG": str(args_log),
    }
    proc = subprocess.run(
        ["bash", str(old)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL
    )
    out = proc.stdout + proc.stderr
    recorded = args_log.read_text(encoding="utf-8")

    assert "launcher resolve" not in recorded, (
        "a launcher generated before this change called the new verb — that is a "
        "migration nobody opted into, and it breaks against an older CLI:\n" + recorded
    )
    started = [line for line in recorded.splitlines() if "new-session" in line]
    assert len(started) == 2, (
        "the pre-change launcher did not start its two baked agents:\n" + recorded + "\n" + out
    )
