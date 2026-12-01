"""GitHub Actions workflow generation.

Generation is deterministic (no timestamps) and never executes anything.
Blockers disable the job with a literal ``if: false`` condition plus an
explanatory comment; blocked stages become placeholder steps that fail
loudly instead of pretending to succeed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import __version__
from .analysis import AnalysisResult, models_implicit_checkout
from .errors import PipebridgeError
from .model import (
    STATUS_RESOLVED,
    CredentialInventory,
    EnvVar,
    JobGraph,
    JobNode,
    Pipeline,
    Span,
    Stage,
    build_job_graph,
)

# actions/checkout pinned to a verified full commit SHA.
# v7.0.1 == 3d3c42e5aac5ba805825da76410c181273ba90b1 (verified via
# `git ls-remote https://github.com/actions/checkout.git refs/tags/v7.0.1`).
# Re-verify and update deliberately when bumping.
CHECKOUT_ACTION_REPO = "actions/checkout"
CHECKOUT_ACTION_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
CHECKOUT_ACTION_VERSION = "v7.0.1"

# actions/upload-artifact pinned to a verified full commit SHA.
# v4.6.2 == ea165f8d65b6e75b540449e92b4886f43607fa02 (verified via
# `git ls-remote https://github.com/actions/upload-artifact.git refs/tags/v4.6.2`).
UPLOAD_ARTIFACT_REPO = "actions/upload-artifact"
UPLOAD_ARTIFACT_SHA = "ea165f8d65b6e75b540449e92b4886f43607fa02"
UPLOAD_ARTIFACT_VERSION = "v4.6.2"

# actions/download-artifact pinned to a verified full commit SHA.
# v4.3.0 == d3f86a106a0bac45b974a628896c90dbdf5c8093 (verified via
# `git ls-remote https://github.com/actions/download-artifact.git refs/tags/v4.3.0`).
DOWNLOAD_ARTIFACT_REPO = "actions/download-artifact"
DOWNLOAD_ARTIFACT_SHA = "d3f86a106a0bac45b974a628896c90dbdf5c8093"
DOWNLOAD_ARTIFACT_VERSION = "v4.3.0"

_GH_EXPR = "${{"
_GH_EXPR_ESCAPED = "${{ '${{' }}"
# Shell concatenation that reconstructs a literal ``${{`` at runtime while
# the raw script contains no ``${{`` sequence for GitHub to evaluate:
# '$' + '{{' -> ${{
_SHELL_EXPR_LITERAL = "'$''{{'"
_PLAIN_OK = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-/. "
)
_RESERVED_WORDS = frozenset(
    {"true", "false", "null", "yes", "no", "on", "off", "~", "none"}
)
_NUMERIC_RE = re.compile(r"[-+]?\d[\d_.]*")


def escape_github_expressions(text: str) -> str:
    """Neutralize GitHub expression syntax in literal source text.

    For text placed in fields GitHub itself evaluates (step names, env
    values, unquoted run scripts): each ``${{`` is replaced by an
    expression that evaluates back to the literal ``${{``, so GitHub's
    substitution leaves the original text behind.
    """
    return text.replace(_GH_EXPR, _GH_EXPR_ESCAPED)


def _expr_safe_shell_quote(text: str) -> str:
    """Single-quote source text for shell with no ``${{`` in the result.

    Shell quoting does NOT protect ``${{ ... }}``: GitHub substitutes
    expressions in run scripts before the shell runs, and the documented
    escaping idiom breaks when it lands inside shell quotes. Instead, the
    text is split on ``${{`` and the pieces are single-quoted separately,
    joined by a shell concatenation that rebuilds the literal ``${{`` at
    runtime. The raw script therefore contains no ``${{`` sequence at all,
    so GitHub has nothing to evaluate regardless of quoting.
    """
    return _SHELL_EXPR_LITERAL.join(
        _single_quote_shell(part) for part in text.split(_GH_EXPR)
    )


def _safe_comment(text: str) -> str:
    """Make source-derived text safe inside a ``#`` comment.

    Every embedded newline is re-prefixed so a multi-line stage name or
    source file name cannot introduce a non-comment line (workflow
    structure) into the generated YAML.
    """
    return text.replace("\r\n", "\n").replace("\n", "\n# ")


def _yaml_scalar(value: str) -> str:
    """Emit a string as a safe YAML scalar (plain style only when unambiguous)."""
    if value == "":
        return '""'
    if (
        value in _RESERVED_WORDS
        or _NUMERIC_RE.fullmatch(value)
        or value[0] not in _PLAIN_OK
        or value[-1] == " "
        or not all(ch in _PLAIN_OK for ch in value)
    ):
        return json.dumps(value, ensure_ascii=False)
    return value


def _single_quote_shell(text: str) -> str:
    """Quote text as a single POSIX-shell word preserving every character."""
    return "'" + text.replace("'", "'\\''") + "'"


def generate_workflow(
    analysis: AnalysisResult,
    source_name: str = "Jenkinsfile",
    output_dir: Path | None = None,
) -> str:
    pipeline = analysis.pipeline
    if pipeline is None:
        # No declarative pipeline: still emit a disabled, documented skeleton.
        pipeline = Pipeline(span=Span(1, 1))

    blockers = [f for f in analysis.findings if f.is_blocker]
    library_deferred = bool(getattr(analysis, "library_emission_deferred", False))
    job_graph: JobGraph = getattr(analysis, "job_graph", None) or build_job_graph(pipeline)
    is_legacy = job_graph.is_legacy_sequential

    lines: list[str] = []

    lines.append(f"# Generated by pipebridge {__version__} — DO NOT EDIT BY HAND.")
    lines.append(f"# Source: {_safe_comment(source_name)} (sha256: {analysis.source_sha256})")
    lines.append("#")
    if blockers:
        codes = ", ".join(sorted({f.code for f in blockers}))
        lines.append(
            f"# This pipeline had {len(blockers)} migration blocker(s) ({codes})."
        )
        if is_legacy:
            lines.append("# The job below is DISABLED (`if: false`). Read the migration")
        else:
            lines.append("# The jobs below are DISABLED (`if: false`). Read the migration")
        lines.append("# report and resolve every blocker before removing the condition.")
    elif library_deferred:
        lines.append(
            "# This pipeline uses shared-library calls whose script emission is not yet implemented."
        )
        lines.append("# The job below is DISABLED (`if: false`) until script emission exists.")
    else:
        lines.append("# No migration blockers detected. Review the assumptions in the")
        lines.append("# migration report before enabling this workflow.")
    lines.append("")

    lines.append("name: Migrated Jenkins pipeline")
    lines.append("on:")
    lines.append("  workflow_dispatch:")
    lines.append("permissions:")
    lines.append("  contents: read")
    lines.append("defaults:")
    lines.append("  run:")
    lines.append("    shell: bash")
    lines.append("")
    lines.append("jobs:")

    if is_legacy:
        lines.extend(
            _render_legacy_single_job(
                pipeline=pipeline,
                blockers=blockers,
                library_deferred=library_deferred,
                inventory=analysis.credential_inventory,
                output_dir=output_dir,
            )
        )
    else:
        for job in job_graph.jobs:
            lines.extend(
                _render_graph_job(
                    job=job,
                    pipeline=pipeline,
                    blockers=blockers,
                    library_deferred=library_deferred,
                    inventory=analysis.credential_inventory,
                    output_dir=output_dir,
                )
            )

    lines.append("")
    return "\n".join(lines)


def _render_legacy_single_job(
    *,
    pipeline: Pipeline,
    blockers: list,
    library_deferred: bool,
    inventory: CredentialInventory | None,
    output_dir: Path | None,
) -> list[str]:
    lines: list[str] = ["  migrated-pipeline:"]
    if blockers:
        lines.append(
            f"    # Disabled by pipebridge: {len(blockers)} blocker(s) ({', '.join(sorted({f.code for f in blockers}))})."
        )
        lines.append(
            "    # This condition is a literal false: the job never runs until a human removes it."
        )
        lines.append("    if: false")
    elif library_deferred:
        lines.append(
            "    # Disabled by pipebridge: shared-library script emission is not yet implemented."
        )
        lines.append("    if: false")
    if pipeline.agent_label is not None:
        lines.append(
            f"    runs-on: [self-hosted, {_yaml_scalar(pipeline.agent_label)}]"
        )
    else:
        lines.append("    runs-on: ubuntu-latest")

    if pipeline.env:
        lines.append("    env:")
        for var in pipeline.env:
            lines.append(f"      {var.name}: {_yaml_scalar(escape_github_expressions(var.value))}")

    steps = _generate_steps(
        pipeline, blockers, inventory, output_dir=output_dir
    )
    if not blockers and library_deferred:
        steps = [
            "      # Shared-library script emission is not yet implemented.",
            *_placeholder_step("shared-library", "script emission deferred"),
        ]
    elif not steps:
        stage_lines = [
            f'      #   - stage "{_safe_comment(stage.name)}" (line {stage.span.line})'
            for stage in pipeline.stages
        ]
        codes = ", ".join(sorted({f.code for f in blockers})) or "see report"
        steps = [
            "      # No steps were translated: the pipeline contains pipeline-level",
            f"      # blockers ({codes}). Stages found in the source, for manual migration:",
            *stage_lines,
            *_placeholder_step("pipeline", codes),
        ]
    if steps:
        lines.append("    steps:")
        lines.extend(steps)
    return lines


_MULTI_JOB_STASH_ROOT_EXPR = (
    "${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}"
)


def _render_graph_job(
    *,
    job: JobNode,
    pipeline: Pipeline,
    blockers: list,
    library_deferred: bool,
    inventory: CredentialInventory | None,
    output_dir: Path | None,
) -> list[str]:
    lines: list[str] = [f"  {job.id}:"]
    lines.append(f"    name: {_yaml_scalar(escape_github_expressions(job.name))}")
    if blockers:
        lines.append(
            f"    # Disabled by pipebridge: {len(blockers)} blocker(s) ({', '.join(sorted({f.code for f in blockers}))})."
        )
        lines.append(
            "    # This condition is a literal false: the job never runs until a human removes it."
        )
        lines.append("    if: false")
    elif library_deferred:
        lines.append(
            "    # Disabled by pipebridge: shared-library script emission is not yet implemented."
        )
        lines.append("    if: false")

    if job.needs:
        if len(job.needs) == 1:
            lines.append(f"    needs: {job.needs[0]}")
        else:
            needs_str = ", ".join(job.needs)
            lines.append(f"    needs: [{needs_str}]")

    if isinstance(job.runs_on, list):
        rendered_labels = ", ".join(_yaml_scalar(lbl) for lbl in job.runs_on)
        lines.append(f"    runs-on: [{rendered_labels}]")
    else:
        lines.append(f"    runs-on: {_yaml_scalar(job.runs_on)}")

    if job.env:
        lines.append("    env:")
        for var in job.env:
            lines.append(
                f"      {var.name}: {_yaml_scalar(escape_github_expressions(var.value))}"
            )

    steps = _generate_job_steps(
        job=job,
        pipeline=pipeline,
        blockers=blockers,
        inventory=inventory,
        output_dir=output_dir,
    )
    if not blockers and library_deferred:
        steps = [
            "      # Shared-library script emission is not yet implemented.",
            *_placeholder_step("shared-library", "script emission deferred"),
        ]
    elif not steps:
        stage_lines = [
            f'      #   - stage "{_safe_comment(stage.name)}" (line {stage.span.line})'
            for stage in job.stages
        ]
        codes = ", ".join(sorted({f.code for f in blockers})) or "see report"
        steps = [
            "      # No steps were translated: the pipeline contains pipeline-level",
            f"      # blockers ({codes}). Stages found in the source, for manual migration:",
            *stage_lines,
            *_placeholder_step(job.name, codes),
        ]
    if steps:
        lines.append("    steps:")
        lines.extend(steps)
    return lines


def _placeholder_step(name: str, codes: str) -> list[str]:
    """A placeholder step that fails loudly instead of pretending to succeed."""
    message = (
        f'"{name}" was not migrated: it contains migration blockers ({codes}).'
        " Read migration-report.md and fix deliberately before enabling this"
        " workflow."
    )
    script = f"echo {_expr_safe_shell_quote(message)} >&2\nexit 1"
    return [
        f"      - name: {_yaml_scalar(escape_github_expressions('[NOT MIGRATED] ' + name))}",
        f"        run: {_render_block(script, indent=8)}",
    ]


def _blocker_stage_line(finding) -> int:
    """Line in the Jenkinsfile where a blocker applies to a stage.

    When a finding carries a call_chain, its root frame
    ``<path>:<name>@<line>:<col>`` identifies the Jenkinsfile stage call site;
    using that line prevents a vars/*.groovy line number or a postlude helper
    line number from missing the calling stage or colliding with another stage.
    """
    chain = getattr(finding, "call_chain", ()) or ()
    if chain:
        root = chain[0]
        at_idx = root.rfind("@")
        if at_idx != -1:
            line_str = root[at_idx + 1 :].split(":", 1)[0]
            if line_str.isdigit():
                return int(line_str)
    return finding.line


def _stage_blocker_codes(blockers, stage: Stage, next_stage: Stage | None) -> list[str]:
    """Codes of blockers whose Jenkinsfile position (or root call site) falls inside this stage."""
    if stage.end_line is not None:
        upper = stage.end_line + 1
    else:
        upper = next_stage.span.line if next_stage is not None else float("inf")
    return sorted(
        {
            f.code
            for f in blockers
            if stage.span.line <= _blocker_stage_line(f) < upper
        }
    )


def _branch_blocker_codes(
    blockers,
    branch: Stage,
    next_branch: Stage | None,
    parent_stage: Stage | None,
) -> list[str]:
    codes = set(_stage_blocker_codes(blockers, branch, next_branch))
    if parent_stage is not None and parent_stage.blocked:
        p_upper = (
            parent_stage.end_line + 1
            if parent_stage.end_line is not None
            else float("inf")
        )
        first_branch_line = (
            parent_stage.branches[0].span.line
            if parent_stage.branches
            else p_upper
        )
        last_branch_end = (
            (parent_stage.branches[-1].end_line or parent_stage.branches[-1].span.line)
            if parent_stage.branches
            else parent_stage.span.line
        )
        for f in blockers:
            line = _blocker_stage_line(f)
            if parent_stage.span.line <= line < first_branch_line or last_branch_end < line < p_upper:
                codes.add(f.code)
    return sorted(codes)


def _checkout_step_lines(name: str) -> list[str]:
    """A pinned actions/checkout step (name is source-derived or implicit)."""
    return [
        f"      - name: {_yaml_scalar(escape_github_expressions(name))}",
        f"        uses: {CHECKOUT_ACTION_REPO}@{CHECKOUT_ACTION_SHA}"
        f" # {CHECKOUT_ACTION_VERSION} (pinned to full commit SHA)",
    ]


def _credential_env_lines(step, inventory: CredentialInventory, stage: Stage) -> list[str]:
    """Step-scoped secret env. Generated expressions are not escaped."""
    if not step.credential_binding_ids:
        return []
    stage_names = {var.name for var in stage.env}
    lines: list[str] = []
    for binding_id in step.credential_binding_ids:
        entry = inventory.by_id(binding_id)
        if (
            entry is None
            or entry.status != STATUS_RESOLVED
            or not entry.secret_name
            or not entry.variable
        ):
            raise PipebridgeError(
                f"internal error: step references credential binding {binding_id!r} "
                "that is not resolved"
            )
        if entry.variable in stage_names:
            raise PipebridgeError(
                f"internal error: credential variable {entry.variable!r} collides "
                "with a stage environment variable"
            )
        expression = "${{ secrets." + entry.secret_name + " }}"
        lines.append(f"          {entry.variable}: {_yaml_scalar(expression)}")
    return lines


def _generate_steps(
    pipeline: Pipeline,
    blockers,
    inventory: CredentialInventory | None = None,
    output_dir: Path | None = None,
) -> list[str]:
    steps: list[str] = []
    if models_implicit_checkout(pipeline):
        # Model Jenkins' default SCM checkout: it happens before the first
        # stage regardless of explicit 'checkout scm' steps, which are kept
        # as-is (a later checkout can change workspace state).
        steps.extend(_checkout_step_lines("Checkout source (implicit)"))
    for index, stage in enumerate(pipeline.stages):
        if pipeline.blocked:
            continue
        if stage.blocked:
            next_stage = pipeline.stages[index + 1] if index + 1 < len(pipeline.stages) else None
            codes = ", ".join(_stage_blocker_codes(blockers, stage, next_stage)) or "see report"
            steps.append(
                f'      # Stage "{_safe_comment(stage.name)}" (line {stage.span.line}) was NOT migrated: it contains'
            )
            steps.append(f"      # unsupported constructs ({codes}). See the migration report.")
            steps.extend(_placeholder_step(stage.name, codes))
            continue
        for idx, step in enumerate(stage.steps, start=1):
            name = stage.name if idx == 1 else f"{stage.name} (step {idx})"
            steps.append(f"      - name: {_yaml_scalar(escape_github_expressions(name))}")
            cred_lines = _credential_env_lines(step, inventory or CredentialInventory(), stage)
            if stage.env or cred_lines:
                steps.append("        env:")
                for var in stage.env:
                    steps.append(
                        f"          {var.name}: {_yaml_scalar(escape_github_expressions(var.value))}"
                    )
                steps.extend(cred_lines)
            if step.kind == "checkout":
                # The step's - name: line was already emitted above.
                steps.append(
                    f"        uses: {CHECKOUT_ACTION_REPO}@{CHECKOUT_ACTION_SHA}"
                    f" # {CHECKOUT_ACTION_VERSION} (pinned to full commit SHA)"
                )
                continue
            if step.kind == "stash":
                helper_ref = (
                    (output_dir / "scripts/pipebridge_stash.py").as_posix()
                    if output_dir is not None
                    else "scripts/pipebridge_stash.py"
                )
                parts = [
                    "python3",
                    _expr_safe_shell_quote(helper_ref),
                    _expr_safe_shell_quote(step.text),
                    _expr_safe_shell_quote(step.stash_includes or ""),
                ]
                if step.stash_excludes is not None:
                    parts.append(_expr_safe_shell_quote(step.stash_excludes))
                command = " ".join(parts)
            elif step.kind == "unstash":
                helper_ref = (
                    (output_dir / "scripts/pipebridge_unstash.py").as_posix()
                    if output_dir is not None
                    else "scripts/pipebridge_unstash.py"
                )
                command = " ".join(
                    [
                        "python3",
                        _expr_safe_shell_quote(helper_ref),
                        _expr_safe_shell_quote(step.text),
                    ]
                )
            elif step.script_path is not None:
                script_ref = (
                    (output_dir / step.script_path).as_posix()
                    if output_dir is not None
                    else step.script_path
                )
                parts = [
                    "bash",
                    "--noprofile",
                    "--norc",
                    "-eo",
                    "pipefail",
                    _expr_safe_shell_quote(script_ref),
                ]
                for arg in step.args:
                    parts.append(_expr_safe_shell_quote(arg))
                command = " ".join(parts)
            elif step.kind == "echo":
                command = f"printf '%s\\n' {_expr_safe_shell_quote(step.text)}"
            else:
                command = escape_github_expressions(step.text)
            steps.append(f"        run: {_render_block(command, indent=8)}")
    if not pipeline.blocked and any(
        not stage.blocked and any(s.kind in ("stash", "unstash") for s in stage.steps)
        for stage in pipeline.stages
    ):
        steps.extend(
            [
                "      - name: Remove pipebridge stash",
                "        if: always()",
                "        continue-on-error: true",
                "        run: python3 -c 'import os, shutil; root=os.path.join(os.environ[\"RUNNER_TEMP\"], \"pipebridge-stash\"); shutil.rmtree(root, ignore_errors=True)'",
            ]
        )
    return steps


def _parent_stage_for_branch(pipeline: Pipeline, branch: Stage) -> Stage | None:
    for stage in pipeline.stages:
        if branch in stage.branches:
            return stage
    return None


def _next_stage_in_pipeline(pipeline: Pipeline, stage: Stage) -> Stage | None:
    for idx, cand in enumerate(pipeline.stages):
        if cand is stage:
            return pipeline.stages[idx + 1] if idx + 1 < len(pipeline.stages) else None
        for b_idx, branch in enumerate(cand.branches):
            if branch is stage:
                return cand.branches[b_idx + 1] if b_idx + 1 < len(cand.branches) else None
    return None


def _generate_job_steps(
    *,
    job: JobNode,
    pipeline: Pipeline,
    blockers: list,
    inventory: CredentialInventory | None = None,
    output_dir: Path | None = None,
) -> list[str]:
    steps: list[str] = []
    if not pipeline.blocked and any(not stage.blocked and stage.steps for stage in job.stages):
        steps.extend(_checkout_step_lines("Checkout source (implicit)"))

    for stage in job.stages:
        if pipeline.blocked:
            continue
        if stage.blocked:
            next_st = _next_stage_in_pipeline(pipeline, stage)
            parent_st = _parent_stage_for_branch(pipeline, stage)
            if parent_st is not None:
                codes_list = _branch_blocker_codes(blockers, stage, next_st, parent_st)
                label_kind = "Parallel branch"
            else:
                codes_list = _stage_blocker_codes(blockers, stage, next_st)
                label_kind = "Stage"
            codes = ", ".join(codes_list) or "see report"
            steps.append(
                f'      # {label_kind} "{_safe_comment(stage.name)}" (line {stage.span.line}) was NOT migrated: it contains'
            )
            steps.append(f"      # unsupported constructs ({codes}). See the migration report.")
            steps.extend(_placeholder_step(stage.name, codes))
            continue

        for idx, step in enumerate(stage.steps, start=1):
            if step.kind == "unstash" and getattr(step, "stash_mode", "local") == "archive":
                art_name = step.stash_artifact_name or f"pb-stash-{step.text}"
                dl_path = f"{_MULTI_JOB_STASH_ROOT_EXPR}/unstash-archive/{step.text}"
                steps.extend(
                    [
                        f"      - name: {_yaml_scalar(escape_github_expressions(f'Download stash \"{step.text}\"'))}",
                        f"        uses: {DOWNLOAD_ARTIFACT_REPO}@{DOWNLOAD_ARTIFACT_SHA}"
                        f" # {DOWNLOAD_ARTIFACT_VERSION} (pinned to full commit SHA)",
                        "        with:",
                        f"          name: {_yaml_scalar(art_name)}",
                        f"          path: {_yaml_scalar(dl_path)}",
                    ]
                )
            name = stage.name if idx == 1 else f"{stage.name} (step {idx})"
            steps.append(f"      - name: {_yaml_scalar(escape_github_expressions(name))}")
            cred_lines = _credential_env_lines(step, inventory or CredentialInventory(), stage)
            is_stash_step = step.kind in ("stash", "unstash")
            if stage.env or cred_lines or is_stash_step:
                steps.append("        env:")
                for var in stage.env:
                    steps.append(
                        f"          {var.name}: {_yaml_scalar(escape_github_expressions(var.value))}"
                    )
                steps.extend(cred_lines)
                if is_stash_step:
                    steps.append(
                        f"          PIPEBRIDGE_STASH_ROOT: {_yaml_scalar(_MULTI_JOB_STASH_ROOT_EXPR)}"
                    )
            if step.kind == "checkout":
                steps.append(
                    f"        uses: {CHECKOUT_ACTION_REPO}@{CHECKOUT_ACTION_SHA}"
                    f" # {CHECKOUT_ACTION_VERSION} (pinned to full commit SHA)"
                )
                continue
            if step.kind == "stash":
                helper_ref = (
                    (output_dir / "scripts/pipebridge_stash.py").as_posix()
                    if output_dir is not None
                    else "scripts/pipebridge_stash.py"
                )
                stash_mode = getattr(step, "stash_mode", "local")
                parts = [
                    "python3",
                    _expr_safe_shell_quote(helper_ref),
                ]
                if stash_mode == "archive":
                    parts.append("--archive")
                elif stash_mode == "both":
                    parts.append("--archive-and-local")
                parts.extend(
                    [
                        _expr_safe_shell_quote(step.text),
                        _expr_safe_shell_quote(step.stash_includes or ""),
                    ]
                )
                if step.stash_excludes is not None:
                    parts.append(_expr_safe_shell_quote(step.stash_excludes))
                command = " ".join(parts)
            elif step.kind == "unstash":
                helper_ref = (
                    (output_dir / "scripts/pipebridge_unstash.py").as_posix()
                    if output_dir is not None
                    else "scripts/pipebridge_unstash.py"
                )
                unstash_mode = getattr(step, "stash_mode", "local")
                parts = [
                    "python3",
                    _expr_safe_shell_quote(helper_ref),
                ]
                if unstash_mode == "archive":
                    parts.append("--archive")
                parts.append(_expr_safe_shell_quote(step.text))
                command = " ".join(parts)
            elif step.script_path is not None:
                script_ref = (
                    (output_dir / step.script_path).as_posix()
                    if output_dir is not None
                    else step.script_path
                )
                parts = [
                    "bash",
                    "--noprofile",
                    "--norc",
                    "-eo",
                    "pipefail",
                    _expr_safe_shell_quote(script_ref),
                ]
                for arg in step.args:
                    parts.append(_expr_safe_shell_quote(arg))
                command = " ".join(parts)
            elif step.kind == "echo":
                command = f"printf '%s\\n' {_expr_safe_shell_quote(step.text)}"
            else:
                command = escape_github_expressions(step.text)
            steps.append(f"        run: {_render_block(command, indent=8)}")

            if step.kind == "stash" and getattr(step, "stash_mode", "local") in ("archive", "both"):
                art_name = step.stash_artifact_name or f"pb-stash-{step.text}"
                up_path = f"{_MULTI_JOB_STASH_ROOT_EXPR}/stash-archive/{step.text}/stash.tar.gz"
                steps.extend(
                    [
                        f"      - name: {_yaml_scalar(escape_github_expressions(f'Upload stash \"{step.text}\"'))}",
                        f"        uses: {UPLOAD_ARTIFACT_REPO}@{UPLOAD_ARTIFACT_SHA}"
                        f" # {UPLOAD_ARTIFACT_VERSION} (pinned to full commit SHA)",
                        "        with:",
                        f"          name: {_yaml_scalar(art_name)}",
                        f"          path: {_yaml_scalar(up_path)}",
                        "          retention-days: 1",
                        "          if-no-files-found: error",
                    ]
                )

    if not pipeline.blocked and any(
        not stage.blocked and any(s.kind in ("stash", "unstash") for s in stage.steps)
        for stage in job.stages
    ):
        steps.extend(
            [
                "      - name: Remove pipebridge stash",
                "        if: always()",
                "        continue-on-error: true",
                "        env:",
                f"          PIPEBRIDGE_STASH_ROOT: {_yaml_scalar(_MULTI_JOB_STASH_ROOT_EXPR)}",
                "        run: python3 -c 'import os, shutil; root=os.environ.get(\"PIPEBRIDGE_STASH_ROOT\") or os.path.join(os.environ[\"RUNNER_TEMP\"], \"pipebridge-stash\"); shutil.rmtree(root, ignore_errors=True)'",
            ]
        )
    return steps


def _render_block(text: str, indent: int) -> str:
    """Render text as a YAML literal block scalar (explicit indent, strip).

    The explicit indentation indicator (2, relative to the ``run:`` key)
    keeps leading whitespace in the command meaningful regardless of the
    content, and strip chomping avoids inventing trailing newlines. Empty
    text becomes an empty string scalar instead.
    """
    if text == "":
        return '""'
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    content_lines = normalized.split("\n")
    while content_lines and content_lines[-1] == "":
        content_lines.pop()
    pad = " " * (indent + 2)
    body = ["|2-"]
    for line in content_lines:
        body.append(pad + line if line else "")
    return "\n".join(body)
