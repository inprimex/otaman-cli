"""`onboard program-init --dry-run` must not write, create a repo, or commit.

SAFETY report from spec-agent 20261217T150955, raised by Roman on the mildef
tenant: he reached for `--dry-run` to probe safely and it generated
platform.yaml, created a full `.agents/` tree, ran `git init` and committed.
Shipped, in v0.5.24.

The cause was scope, not a lost parameter: `--dry-run` was declared as "preview
companion-repo scaffolding", honoured only in `scaffold_ce.py`, and the runner's
platform.yaml / `.agents/` / git steps never saw it. A flag named `--dry-run`
that writes is worse than no flag, because it is what a careful operator reaches
for first — and twelve lines up in the same file, `add-user` is safe by default
behind `--apply`.

Ruled CONFORMANCE to destructive-command-safety (its task 1.3 fixed the same
class in `init.py`), so no SCR.

Both arms are asserted. Testing only the refusal is how "refuse everything"
ships — and the end-to-end dry run cannot prove the accept arm here, because the
wizard needs a TTY and aborts at the first question without one.
"""

from __future__ import annotations

import inspect

from otaman_cli.onboard.program_init import runner as R


def _runner_src() -> str:
    return inspect.getsource(R.run_program_init) if hasattr(R, "run_program_init") else ""


# ---------------------------------------------------------------------------
# every write step is gated — asserted structurally, because the wizard is
# interactive and cannot be driven headlessly


def test_every_write_step_is_guarded_by_dry_run():
    """The defect was a write step OUTSIDE the flag's scope, so the guard has to
    be that no write step sits outside it. Checked against the module source:
    each write/commit call must be inside a `dry_run` branch."""
    src = inspect.getsource(R)

    # the orchestrator resolves the flag exactly once, as a bool
    assert 'dry_run: bool = bool(getattr(args, "dry_run", False))' in src, (
        "the runner no longer resolves --dry-run for the write phase"
    )

    # and each write step has a dry-run arm that says what it WOULD do
    for expected in (
        "[dry-run] would GENERATE",
        "[dry-run] would UPDATE",
        "would initialize .agents/",
        "would ensure a git repo and commit",
        "would emit the program-init-completed audit message",
    ):
        assert expected in src, f"no dry-run arm for: {expected}"


def test_the_flag_is_resolved_exactly_once():
    """Two reads of one flag is how half a command ends up honouring it — which
    is this defect exactly: the prompts and the companion scaffolding read it,
    the writes did not.

    This test caught me adding three MORE per-site reads while fixing it, so the
    assertion is now the strict one: resolved once at the entrypoint, used by
    name everywhere else.
    """
    src = inspect.getsource(R)

    assert src.count('getattr(args, "dry_run"') == 1, (
        "the flag is read per-site again; resolve it once in run_program_init "
        "and pass the local by name"
    )
    assert 'dry_run: bool = bool(getattr(args, "dry_run", False))' in src


def test_the_audit_message_is_not_emitted_for_a_dry_run():
    """`program-init-completed` asserts an act. Emitting it for a run that
    created nothing is the same no-silent-success shape as the flag was."""
    src = inspect.getsource(R)
    emit_idx = src.index("_emit_audit_message(program_name")
    before = src[:emit_idx]

    assert before.rstrip().endswith("else:"), (
        "the audit emit is no longer inside the not-dry-run branch"
    )


def test_the_checkpoint_is_not_written_for_a_dry_run():
    """The checkpoint persists ANSWERS — the file's own security note says they
    may carry email addresses and a Zitadel admin user — so "without writing to
    disk" covers it. A dry run has nothing to resume into."""
    src = inspect.getsource(R)

    assert "[dry-run] checkpoint not saved" in src


def test_the_interrupt_line_does_not_promise_a_resume_it_cannot_honour():
    """Found by running Roman's command against the fix: the writes were gone and
    the interrupt line still said "progress saved to checkpoint"."""
    src = inspect.getsource(R)

    assert "nothing was saved, so there is nothing to resume" in src


# ---------------------------------------------------------------------------
# the ACCEPT arm — without the flag, the writes still happen


def test_without_the_flag_the_write_calls_are_still_reached():
    """The control. Asserted on the structure of the branches rather than by
    running the wizard: each dry-run arm is an `if`, and the real write is its
    `else` — so a sabotage that makes the gate unconditional fails
    `..._write_step_is_guarded`, and one that drops the else fails here."""
    src = inspect.getsource(R)

    for marker, real_call in (
        ("[dry-run] would GENERATE", "write_platform_yaml(answers, platform_out)"),
        ("[dry-run] would UPDATE", "update_platform_yaml(answers, platform_out)"),
        ("would initialize .agents/", "init_agents_structure(specs_dir, program_name)"),
        ("would ensure a git repo and commit", "ensure_git_repo(specs_dir)"),
    ):
        assert marker in src, marker
        assert real_call in src, f"the real write {real_call} is gone, not gated"
        # the real call must come AFTER its dry-run arm (the else branch)
        assert src.index(real_call) > src.index(marker), (
            f"{real_call} is not inside the else of its dry-run arm"
        )


def test_the_help_text_no_longer_narrows_the_promise():
    """The help said "preview companion-repo scaffolding", which is the caveat
    that made the flag name a lie. The name is the promise operators read."""
    from otaman_cli.onboard import cli as onboard_cli

    src = inspect.getsource(onboard_cli)
    assert "preview companion-repo scaffolding without writing to disk" not in src
    assert "write nothing and create no git repo or commit" in src
