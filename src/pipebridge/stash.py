"""Bounded stash/unstash grammar, token parsing, and Python 3 helper templates."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import re
from typing import Callable, Iterable

from .findings import (
    Finding,
    PB_ASSUME_ARTIFACT_STASH,
    PB_LIB_CALL,
    PB_STASH_AMBIGUOUS,
    PB_STASH_MISSING,
)
from .groovystrings import decode_string
from .lexer import COLON, COMMA, IDENT, LPAREN, NEWLINE, RPAREN, STRING_DQ, STRING_SQ
from .model import JobGraph, JobNode, Pipeline, Stage, Step

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_LITERAL_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_WILDCARD_SEG_RE = re.compile(r"^[A-Za-z0-9._*-]+$")
_STRING_LIT_KINDS = (STRING_SQ, STRING_DQ)
_ARTIFACT_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]")


def valid_stash_name(name: str) -> bool:
    return STASH_NAME_RE.fullmatch(name) is not None


def valid_stash_glob(pattern: str) -> bool:
    """Validate the bounded Ant-style glob grammar in §11."""
    if not pattern or "\\" in pattern or pattern.startswith("/") or pattern.endswith("/"):
        return False
    for seg in pattern.split("/"):
        if seg in ("", ".", ".."):
            return False
        if seg in ("*", "**"):
            continue
        if "**" in seg:
            return False
        if _WILDCARD_SEG_RE.fullmatch(seg) is None:
            return False
    return True


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def assign_artifact_names(
    stash_names: Iterable[str],
    *,
    hash_fn: Callable[[bytes], str] | None = None,
) -> dict[str, str]:
    """Assign deterministic, collision-checked GitHub Actions artifact names.

    Starts with a 12-hex-character SHA-256 prefix (``pb-stash-<slug>-<digest[:k]>``).
    If any two distinct stash names produce the same candidate name or digest prefix,
    increments ``k`` in steps of 4 up to 64. If a collision still remains at ``k = 64``
    (e.g. under a forced-collision test stub), appends deterministic ``-2``, ``-3``
    ordinal suffixes in canonical order while keeping names <= 128 characters.
    """
    sorted_names = sorted(set(stash_names))
    if not sorted_names:
        return {}
    digest_fn = hash_fn if hash_fn is not None else _sha256_hex
    slugs = {s: _ARTIFACT_SLUG_RE.sub("_", s)[:48] for s in sorted_names}
    digests = {s: digest_fn(s.encode("utf-8")) for s in sorted_names}

    k = 12
    while k < 64:
        cands = [f"pb-stash-{slugs[s]}-{digests[s][:k]}" for s in sorted_names]
        prefixes = [digests[s][:k] for s in sorted_names]
        if len(set(cands)) == len(sorted_names) and len(set(prefixes)) == len(sorted_names):
            return dict(zip(sorted_names, cands))
        k += 4

    # k == 64 (full digest) with deterministic ordinal fallback if still colliding
    assigned: dict[str, str] = {}
    used: set[str] = set()
    for s in sorted_names:
        base_cand = f"pb-stash-{slugs[s]}-{digests[s][:64]}"[:128]
        if base_cand not in used:
            used.add(base_cand)
            assigned[s] = base_cand
            continue
        counter = 2
        while True:
            suffix = f"-{counter}"
            max_slug = max(1, 128 - len("pb-stash--") - 64 - len(suffix))
            trimmed_slug = slugs[s][:max_slug]
            cand = f"pb-stash-{trimmed_slug}-{digests[s][:64]}{suffix}"
            if cand not in used:
                used.add(cand)
                assigned[s] = cand
                break
            counter += 1
    return assigned


def parse_stash_tokens(tokens, start_pos: int) -> tuple[tuple[str, str, str | None] | None, int, str | None]:
    """Parse ``stash name: '<lit>', includes: '<glob>'[, excludes: '<glob>']``.

    Returns ``((name, includes, excludes), next_pos, error_reason)``.
    """
    n = len(tokens)
    pos = start_pos
    paren = False
    if pos < n and tokens[pos].kind == LPAREN:
        paren = True
        pos += 1

    expected_keys = ("name", "includes", "excludes")
    parsed: dict[str, str] = {}
    key_idx = 0

    while key_idx < 3:
        while pos < n and tokens[pos].kind == NEWLINE:
            pos += 1
        if pos >= n or tokens[pos].kind != IDENT:
            return None, pos, "stash requires named arguments (name:, includes:, optional excludes:)"
        key = tokens[pos].value
        if key != expected_keys[key_idx]:
            return None, pos, f"stash expected '{expected_keys[key_idx]}:' argument"
        pos += 1
        if pos >= n or tokens[pos].kind != COLON:
            return None, pos, f"stash expected ':' after '{key}'"
        pos += 1
        while pos < n and tokens[pos].kind == NEWLINE:
            pos += 1
        if pos >= n or tokens[pos].kind not in _STRING_LIT_KINDS:
            return None, pos, f"stash '{key}' must be a literal single- or double-quoted string"
        tok = tokens[pos]
        dec = decode_string(tok.value, tok.kind, tok.line, tok.col)
        if dec.has_interpolation or dec.value is None:
            return None, pos, f"stash '{key}' must not contain interpolation"
        parsed[key] = dec.value
        pos += 1
        key_idx += 1

        if pos < n and tokens[pos].kind == COMMA:
            if key_idx >= 3:
                return None, pos, "stash accepts only name, includes, and optional excludes"
            pos += 1
            continue
        break

    if paren:
        while pos < n and tokens[pos].kind == NEWLINE:
            pos += 1
        if pos >= n or tokens[pos].kind != RPAREN:
            return None, pos, "stash call is missing closing ')'"
        pos += 1

    if "name" not in parsed or "includes" not in parsed:
        return None, pos, "stash requires both 'name' and 'includes'"
    name = parsed["name"]
    includes = parsed["includes"]
    excludes = parsed.get("excludes")
    if not valid_stash_name(name):
        return None, pos, f"invalid stash name '{name}'"
    if not valid_stash_glob(includes):
        return None, pos, f"invalid stash includes glob '{includes}'"
    if excludes is not None and not valid_stash_glob(excludes):
        return None, pos, f"invalid stash excludes glob '{excludes}'"
    return (name, includes, excludes), pos, None


def parse_unstash_tokens(tokens, start_pos: int) -> tuple[str | None, int, str | None]:
    """Parse ``unstash '<literal>'`` or ``unstash('<literal>')``."""
    n = len(tokens)
    pos = start_pos
    paren = False
    if pos < n and tokens[pos].kind == LPAREN:
        paren = True
        pos += 1
        while pos < n and tokens[pos].kind == NEWLINE:
            pos += 1
    if pos >= n or tokens[pos].kind not in _STRING_LIT_KINDS:
        return None, pos, "unstash requires a literal single- or double-quoted string name"
    tok = tokens[pos]
    dec = decode_string(tok.value, tok.kind, tok.line, tok.col)
    if dec.has_interpolation or dec.value is None:
        return None, pos, "unstash name must not contain interpolation"
    pos += 1
    if paren:
        while pos < n and tokens[pos].kind == NEWLINE:
            pos += 1
        if pos >= n or tokens[pos].kind != RPAREN:
            return None, pos, "unstash call is missing closing ')'"
        pos += 1
    if not valid_stash_name(dec.value):
        return None, pos, f"invalid stash name '{dec.value}'"
    return dec.value, pos, None


def validate_job_stashes(pipeline) -> list[Finding]:
    """Enforce single-job stash uniqueness and unstash-after-stash ordering."""
    if pipeline is None or pipeline.blocked:
        return []
    findings: list[Finding] = []
    seen_stashes: set[str] = set()
    for stage in pipeline.stages:
        if stage.blocked:
            continue
        stage_stashes: set[str] = set()
        for step in stage.steps:
            if step.kind == "stash":
                if step.text in seen_stashes or step.text in stage_stashes:
                    findings.append(
                        Finding(
                            code=PB_LIB_CALL,
                            severity="blocker",
                            construct="stash step",
                            message=f"stash name '{step.text}' is already used in this job.",
                            line=step.span.line,
                            col=step.span.col,
                            suggestion="Use a unique stash name per job.",
                            source_path=step.source_path,
                            call_chain=step.call_chain,
                        )
                    )
                    stage.blocked = True
                    stage.steps.clear()
                    break
                stage_stashes.add(step.text)
            elif step.kind == "unstash":
                if step.text not in seen_stashes and step.text not in stage_stashes:
                    findings.append(
                        Finding(
                            code=PB_LIB_CALL,
                            severity="blocker",
                            construct="unstash step",
                            message=f"unstash '{step.text}' has no earlier stash of that name in this job.",
                            line=step.span.line,
                            col=step.span.col,
                            suggestion="Ensure an unblocked earlier step in this job stashes that name.",
                            source_path=step.source_path,
                            call_chain=step.call_chain,
                        )
                    )
                    stage.blocked = True
                    stage.steps.clear()
                    break
        if not stage.blocked:
            seen_stashes.update(stage_stashes)
    return findings


def _compute_ancestor_map(job_graph: JobGraph) -> dict[str, set[str]]:
    direct: dict[str, list[str]] = {job.id: list(job.needs) for job in job_graph.jobs}
    ancestors: dict[str, set[str]] = {}
    for job in job_graph.jobs:
        visited: set[str] = set()
        stack = list(direct.get(job.id, []))
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            stack.extend(direct.get(cur, []))
        ancestors[job.id] = visited
    return ancestors


def validate_graph_stashes(pipeline: Pipeline | None, job_graph: JobGraph) -> list[Finding]:
    """Validate stash/unstash uniqueness, dominance, and cross-job archive transport."""
    if pipeline is None or pipeline.blocked:
        return []
    if job_graph.is_legacy_sequential:
        findings = validate_job_stashes(pipeline)
        if job_graph.jobs:
            job = job_graph.jobs[0]
            prod: list[str] = []
            cons: list[str] = []
            for stage in job.stages:
                if stage.blocked:
                    continue
                for step in stage.steps:
                    if step.kind == "stash" and step.text not in prod:
                        prod.append(step.text)
                    elif step.kind == "unstash" and step.text not in cons:
                        cons.append(step.text)
            job.stashes_produced = prod
            job.stashes_consumed = cons
        return findings

    findings: list[Finding] = []
    ancestors = _compute_ancestor_map(job_graph)

    # First pass: validate intra-job duplicate stashes and collect surviving producers per job.
    producer_records: dict[str, list[tuple[JobNode, Stage, Step]]] = {}

    for job in job_graph.jobs:
        seen_in_job: set[str] = set()
        for stage in job.stages:
            if stage.blocked:
                continue
            stage_stashes: list[tuple[str, Step]] = []
            stage_stash_names: set[str] = set()
            for step in stage.steps:
                if step.kind == "stash":
                    if step.text in seen_in_job or step.text in stage_stash_names:
                        findings.append(
                            Finding(
                                code=PB_LIB_CALL,
                                severity="blocker",
                                construct="stash step",
                                message=f"stash name '{step.text}' is already used in this job.",
                                line=step.span.line,
                                col=step.span.col,
                                suggestion="Use a unique stash name per job.",
                                source_path=step.source_path,
                                call_chain=step.call_chain,
                            )
                        )
                        stage.blocked = True
                        stage.steps.clear()
                        break
                    stage_stash_names.add(step.text)
                    stage_stashes.append((step.text, step))
            if not stage.blocked:
                for s_name, s_step in stage_stashes:
                    seen_in_job.add(s_name)
                    producer_records.setdefault(s_name, []).append((job, stage, s_step))

    # Second pass: check inter-job duplicate stash names (PB-STASH-AMBIGUOUS).
    ambiguous_names: set[str] = set()
    for s_name, recs in list(producer_records.items()):
        distinct_jobs = {r[0].id for r in recs}
        if len(distinct_jobs) > 1:
            ambiguous_names.add(s_name)
            for dup_job, _dup_stage, dup_step in recs[1:]:
                findings.append(
                    Finding(
                        code=PB_STASH_AMBIGUOUS,
                        severity="blocker",
                        construct="stash step",
                        message=(
                            f"stash name '{s_name}' is produced by multiple jobs "
                            f"('{recs[0][0].id}' and '{dup_job.id}')."
                        ),
                        line=dup_step.span.line,
                        col=dup_step.span.col,
                        suggestion="Use a unique literal stash name across all jobs.",
                        source_path=dup_step.source_path,
                        call_chain=dup_step.call_chain,
                    )
                )
            for p_job, p_stage, _p_step in recs:
                p_stage.blocked = True
                p_stage.steps.clear()
                p_job.blocked = True

    # Rebuild active producers from stages that are still unblocked.
    active_producers: dict[str, tuple[JobNode, Stage, Step]] = {}
    for job in job_graph.jobs:
        for stage in job.stages:
            if stage.blocked:
                continue
            for step in stage.steps:
                if step.kind == "stash" and step.text not in ambiguous_names:
                    active_producers[step.text] = (job, stage, step)

    # Third pass: validate unstash operations (local vs cross-job vs missing).
    # Notice: an earlier consumer stage in the same job being blocked and cleared
    # does NOT invalidate an earlier unblocked producer stage in that job; and a
    # later consumer stage in the same job after a producer stage could block and
    # clear if the consumer is in the SAME stage as the producer!
    # Therefore we iterate until a fixed point if any stage in a producer job gets cleared.
    while True:
        cleared_any_producer_stage = False
        local_consumed_names: set[str] = set()
        cross_job_transfers: list[tuple[str, JobNode, Stage, Step, JobNode, Stage, Step]] = []
        pass_findings: list[Finding] = []

        # Refresh active_producers from currently unblocked stages
        active_producers = {}
        for job in job_graph.jobs:
            for stage in job.stages:
                if stage.blocked:
                    continue
                for step in stage.steps:
                    if step.kind == "stash" and step.text not in ambiguous_names:
                        active_producers[step.text] = (job, stage, step)

        for job in job_graph.jobs:
            seen_local_stashes: set[str] = set()
            for stage in job.stages:
                if stage.blocked:
                    continue
                stage_had_stash = any(s.kind == "stash" for s in stage.steps)
                stage_local_stashes: set[str] = set()
                for step in stage.steps:
                    if step.kind == "stash":
                        stage_local_stashes.add(step.text)
                    elif step.kind == "unstash":
                        u_name = step.text
                        if u_name in seen_local_stashes or u_name in stage_local_stashes:
                            local_consumed_names.add(u_name)
                            continue
                        prod = active_producers.get(u_name)
                        if prod is not None:
                            p_job, p_stage, p_step = prod
                            if (
                                p_job.id != job.id
                                and p_job.id in ancestors.get(job.id, set())
                                and not p_stage.blocked
                            ):
                                cross_job_transfers.append(
                                    (u_name, p_job, p_stage, p_step, job, stage, step)
                                )
                                continue
                        pass_findings.append(
                            Finding(
                                code=PB_STASH_MISSING,
                                severity="blocker",
                                construct="unstash step",
                                message=(
                                    f"unstash '{u_name}' in job '{job.id}' has no dominating "
                                    "unblocked stash producer in this job or an ancestor job."
                                ),
                                line=step.span.line,
                                col=step.span.col,
                                suggestion=(
                                    "Ensure an unblocked earlier step in the same job or a "
                                    "dominating ancestor job stashes that name."
                                ),
                                source_path=step.source_path,
                                call_chain=step.call_chain,
                            )
                        )
                        stage.blocked = True
                        stage.steps.clear()
                        job.blocked = True
                        if stage_had_stash:
                            cleared_any_producer_stage = True
                        break
                if not stage.blocked:
                    seen_local_stashes.update(stage_local_stashes)

        findings.extend(pass_findings)
        if not cleared_any_producer_stage:
            break

    # Fourth pass: record valid cross-job stash transfers, assign collision-checked
    # artifact names, update step modes/artifact names, and emit PB-ASSUME-ARTIFACT-STASH.
    cross_stash_names: set[str] = set()
    for (
        u_name,
        p_job,
        p_stage,
        _p_step,
        c_job,
        c_stage,
        _c_step,
    ) in cross_job_transfers:
        if p_stage.blocked or c_stage.blocked:
            continue
        cross_stash_names.add(u_name)
        if u_name not in p_job.cross_job_stashes_produced:
            p_job.cross_job_stashes_produced.append(u_name)
        if u_name not in c_job.cross_job_stashes_consumed:
            c_job.cross_job_stashes_consumed.append(u_name)

    artifact_map = assign_artifact_names(cross_stash_names)
    job_graph.artifact_names = dict(artifact_map)

    emitted_artifact_assumption: set[str] = set()
    for job in job_graph.jobs:
        for stage in job.stages:
            if stage.blocked:
                continue
            new_steps: list[Step] = []
            for step in stage.steps:
                if step.kind == "stash":
                    s_name = step.text
                    if s_name in cross_stash_names:
                        art_name = artifact_map[s_name]
                        mode = "both" if s_name in local_consumed_names else "archive"
                        step = replace(
                            step,
                            stash_mode=mode,
                            stash_artifact_name=art_name,
                        )
                        if s_name not in emitted_artifact_assumption:
                            emitted_artifact_assumption.add(s_name)
                            findings.append(
                                Finding(
                                    code=PB_ASSUME_ARTIFACT_STASH,
                                    severity="info",
                                    construct="artifact-backed cross-job stash",
                                    message=(
                                        f"Cross-job stash '{s_name}' in job '{job.id}' is packed "
                                        f"into a validated .tar.gz archive and uploaded via "
                                        f"actions/upload-artifact as '{art_name}' with "
                                        "retention-days: 1 (persisting in GitHub Actions artifact "
                                        "storage after the workflow run completes until retention "
                                        "expires, unlike runner-local temporary files)."
                                    ),
                                    line=step.span.line,
                                    col=step.span.col,
                                    suggestion=(
                                        "Review the stashed file patterns to ensure no sensitive "
                                        "files are uploaded to workflow artifacts."
                                    ),
                                    source_path=step.source_path,
                                    call_chain=step.call_chain,
                                )
                            )
                    else:
                        step = replace(step, stash_mode="local", stash_artifact_name=None)
                elif step.kind == "unstash":
                    u_name = step.text
                    prod = active_producers.get(u_name)
                    if prod is not None and prod[0].id != job.id and u_name in artifact_map:
                        step = replace(
                            step,
                            stash_mode="archive",
                            stash_artifact_name=artifact_map[u_name],
                        )
                    else:
                        step = replace(step, stash_mode="local", stash_artifact_name=None)
                new_steps.append(step)
            stage.steps = new_steps

    for job in job_graph.jobs:
        prod_list: list[str] = list(job.cross_job_stashes_produced)
        cons_list: list[str] = list(job.cross_job_stashes_consumed)
        for stage in job.stages:
            if stage.blocked:
                continue
            for step in stage.steps:
                if step.kind == "stash" and step.text not in prod_list:
                    prod_list.append(step.text)
                elif step.kind == "unstash" and step.text not in cons_list:
                    cons_list.append(step.text)
        job.stashes_produced = prod_list
        job.stashes_consumed = cons_list
        if any(s.blocked for s in job.stages):
            job.blocked = True

    return findings


STASH_HELPER_SOURCE = '''\
"""Pipebridge bounded single-job and archive stash helper."""

import fnmatch
import os
import re
import shutil
import stat
import sys
import tarfile
import zlib
from pathlib import Path

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
LITERAL_SEG_RE = re.compile(r"^[A-Za-z0-9._*-]+$")
ARCHIVE_ERRORS = (OSError, tarfile.TarError, EOFError, zlib.error)


def _valid_glob(pattern: str) -> bool:
    if not pattern or "\\\\" in pattern or pattern.startswith("/") or pattern.endswith("/"):
        return False
    for seg in pattern.split("/"):
        if seg in ("", ".", ".."):
            return False
        if seg in ("*", "**"):
            continue
        if "**" in seg:
            return False
        if LITERAL_SEG_RE.fullmatch(seg) is None:
            return False
    return True


def _seg_matches(pat_seg: str, path_seg: str) -> bool:
    if pat_seg == "*":
        return True
    if "*" in pat_seg:
        return fnmatch.fnmatchcase(path_seg, pat_seg)
    return pat_seg == path_seg


def _match_segments(pat_segs: list[str], path_segs: list[str]) -> bool:
    if not pat_segs:
        return not path_segs
    if pat_segs[0] == "**":
        return _match_segments(pat_segs[1:], path_segs) or (
            bool(path_segs) and _match_segments(pat_segs, path_segs[1:])
        )
    if not path_segs:
        return False
    if _seg_matches(pat_segs[0], path_segs[0]):
        return _match_segments(pat_segs[1:], path_segs[1:])
    return False


def _matches(pattern: str, rel_posix: str) -> bool:
    return _match_segments(pattern.split("/"), rel_posix.split("/"))


def _can_descendant_match(pat_segs: list[str], dir_segs: list[str]) -> bool:
    if not dir_segs:
        return bool(pat_segs)
    if not pat_segs:
        return False
    if pat_segs[0] == "**":
        return _can_descendant_match(pat_segs[1:], dir_segs) or _can_descendant_match(
            pat_segs, dir_segs[1:]
        )
    if _seg_matches(pat_segs[0], dir_segs[0]):
        return _can_descendant_match(pat_segs[1:], dir_segs[1:])
    return False


def _all_descendants_match(pat_segs: list[str], dir_segs: list[str]) -> bool:
    if pat_segs == ["**"]:
        return True
    if not pat_segs or not dir_segs:
        return False
    if pat_segs[0] == "**":
        return _all_descendants_match(pat_segs[1:], dir_segs) or _all_descendants_match(
            pat_segs, dir_segs[1:]
        )
    if _seg_matches(pat_segs[0], dir_segs[0]):
        return _all_descendants_match(pat_segs[1:], dir_segs[1:])
    return False


def _symlink_dir_could_match(includes: str, excludes: str | None, rel_posix: str) -> bool:
    dir_segs = rel_posix.split("/")
    inc_segs = includes.split("/")
    if not (_matches(includes, rel_posix) or _can_descendant_match(inc_segs, dir_segs)):
        return False
    if excludes is not None:
        exc_segs = excludes.split("/")
        if _all_descendants_match(exc_segs, dir_segs):
            return False
    return True


def main(argv: list[str]) -> int:
    mode = "local"
    args = list(argv)
    if args and args[0] in ("--archive", "--archive-and-local"):
        mode = "both" if args[0] == "--archive-and-local" else "archive"
        args = args[1:]
    if len(args) not in (2, 3):
        print(
            "pipebridge-stash: usage: pipebridge_stash.py [--archive|--archive-and-local] <name> <includes> [excludes]",
            file=sys.stderr,
        )
        return 2
    name, includes = args[0], args[1]
    excludes = args[2] if len(args) == 3 else None
    if STASH_NAME_RE.fullmatch(name) is None:
        print(f"pipebridge-stash: invalid stash name: {name}", file=sys.stderr)
        return 2
    if not _valid_glob(includes):
        print(f"pipebridge-stash: invalid includes glob: {includes}", file=sys.stderr)
        return 2
    if excludes is not None and not _valid_glob(excludes):
        print(f"pipebridge-stash: invalid excludes glob: {excludes}", file=sys.stderr)
        return 2

    ws_env = os.environ.get("GITHUB_WORKSPACE", "")
    rt_env = os.environ.get("RUNNER_TEMP", "")
    if not ws_env or not rt_env:
        print("pipebridge-stash: GITHUB_WORKSPACE and RUNNER_TEMP must be set", file=sys.stderr)
        return 2

    workspace = Path(ws_env).resolve()
    rt_root = Path(rt_env).resolve()
    custom_root = os.environ.get("PIPEBRIDGE_STASH_ROOT", "")
    if custom_root:
        scoped_root = Path(custom_root).resolve()
        try:
            scoped_root.relative_to(rt_root)
        except ValueError:
            print(f"pipebridge-stash: PIPEBRIDGE_STASH_ROOT escapes RUNNER_TEMP: {scoped_root}", file=sys.stderr)
            return 2
        local_root = scoped_root / "local"
        archive_root = scoped_root / "stash-archive"
    else:
        local_root = rt_root / "pipebridge-stash"
        archive_root = rt_root / "pipebridge-stash-archive"

    local_dest = local_root / name
    archive_dir = archive_root / name

    if mode in ("local", "both"):
        try:
            local_dest.resolve().relative_to(local_root)
        except ValueError:
            print(f"pipebridge-stash: stash destination escapes root: {local_dest}", file=sys.stderr)
            return 2
        if local_dest.exists() or local_dest.is_symlink():
            print(f"pipebridge-stash: stash destination already exists: {name}", file=sys.stderr)
            return 2

    if mode in ("archive", "both"):
        try:
            archive_dir.resolve().relative_to(archive_root)
        except ValueError:
            print(f"pipebridge-stash: stash archive destination escapes root: {archive_dir}", file=sys.stderr)
            return 2
        if archive_dir.exists() or archive_dir.is_symlink():
            print(f"pipebridge-stash: stash archive destination already exists: {name}", file=sys.stderr)
            return 2

    matched: list[tuple[Path, Path, os.stat_result]] = []
    for dirpath, dirnames, filenames in os.walk(workspace, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_dir = Path(dirpath)
        for dname in dirnames:
            cand = cur_dir / dname
            if cand.is_symlink():
                rel = cand.relative_to(workspace).as_posix()
                if _symlink_dir_could_match(includes, excludes, rel):
                    print(f"pipebridge-stash: symlink matched: {rel}", file=sys.stderr)
                    return 2
        for fname in filenames:
            cand = cur_dir / fname
            rel_path = cand.relative_to(workspace)
            rel = rel_path.as_posix()
            if not _matches(includes, rel):
                continue
            if excludes is not None and _matches(excludes, rel):
                continue
            if cand.is_symlink():
                print(f"pipebridge-stash: symlink matched: {rel}", file=sys.stderr)
                return 2
            try:
                cand.resolve().relative_to(workspace)
            except ValueError:
                print(f"pipebridge-stash: path escapes workspace: {rel}", file=sys.stderr)
                return 2
            try:
                st = cand.lstat()
            except OSError as exc:
                print(f"pipebridge-stash: cannot stat {rel}: {exc}", file=sys.stderr)
                return 2
            if not stat.S_ISREG(st.st_mode):
                print(f"pipebridge-stash: unsupported non-regular file: {rel}", file=sys.stderr)
                return 2
            matched.append((cand, rel_path, st))

    if not matched:
        print("pipebridge-stash: no files matched", file=sys.stderr)
        return 1

    matched.sort(key=lambda item: item[1].as_posix())

    if mode in ("local", "both"):
        created_local = False
        try:
            local_dest.mkdir(parents=True, exist_ok=False)
            created_local = True
            for src_file, rel_path, _st in matched:
                target = local_dest / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, target)
        except OSError as exc:
            if created_local:
                shutil.rmtree(local_dest, ignore_errors=True)
            print(f"pipebridge-stash: failed copying files: {exc}", file=sys.stderr)
            return 1

    if mode in ("archive", "both"):
        created_archive = False
        try:
            archive_dir.mkdir(parents=True, exist_ok=False)
            created_archive = True
            archive_path = archive_dir / "stash.tar.gz"
            with tarfile.open(archive_path, "w:gz", format=tarfile.PAX_FORMAT, dereference=False) as tf:
                for src_file, rel_path, src_st in matched:
                    info = tarfile.TarInfo(name=rel_path.as_posix())
                    info.type = tarfile.REGTYPE
                    info.size = src_st.st_size
                    info.mtime = int(src_st.st_mtime)
                    info.mode = stat.S_IMODE(src_st.st_mode) & 0o0777
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    with src_file.open("rb") as fobj:
                        tf.addfile(info, fobj)
        except ARCHIVE_ERRORS as exc:
            if created_archive:
                shutil.rmtree(archive_dir, ignore_errors=True)
            if mode == "both":
                shutil.rmtree(local_dest, ignore_errors=True)
            print(f"pipebridge-stash: failed creating archive for '{name}': {exc}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
'''


UNSTASH_HELPER_SOURCE = '''\
"""Pipebridge bounded single-job and archive unstash helper."""

import os
import re
import shutil
import stat
import sys
import tarfile
import uuid
import zlib
from pathlib import Path

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
ARCHIVE_ERRORS = (OSError, tarfile.TarError, EOFError, zlib.error)


def _validate_dest_path(workspace: Path, rel: Path) -> Path | None:
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        return None
    cur = workspace
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            return None
        if os.path.lexists(cur) and not stat.S_ISDIR(cur.lstat().st_mode):
            return None
        try:
            cur.resolve().relative_to(workspace)
        except ValueError:
            return None
    target = workspace / rel
    if target.is_symlink():
        return None
    if os.path.lexists(target) and not stat.S_ISREG(target.lstat().st_mode):
        return None
    try:
        (target.parent.resolve() / target.name).relative_to(workspace)
    except ValueError:
        return None
    return target


def _valid_member_name(raw_name: str) -> bool:
    if not raw_name or raw_name.startswith("/") or raw_name.endswith("/"):
        return False
    if "\\\\" in raw_name or "\\x00" in raw_name:
        return False
    parts = raw_name.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return False
    return True


def _unstash_archive(workspace: Path, rt_root: Path, unstash_root: Path, name: str) -> int:
    stash_dir = unstash_root / name
    archive_path = stash_dir / "stash.tar.gz"

    if stash_dir.is_symlink():
        print(f"pipebridge-unstash: stash archive directory is a symlink: {name}", file=sys.stderr)
        return 2
    if not stash_dir.exists() or not archive_path.exists():
        if not archive_path.is_symlink():
            print(f"pipebridge-unstash: stash archive not found: {name}", file=sys.stderr)
            return 1
    if archive_path.is_symlink():
        shutil.rmtree(stash_dir, ignore_errors=True)
        print(f"pipebridge-unstash: stash archive is a symlink: {name}", file=sys.stderr)
        return 2

    try:
        stash_dir.resolve().relative_to(rt_root)
        archive_path.resolve().relative_to(unstash_root.resolve())
    except ValueError:
        print(f"pipebridge-unstash: stash archive escapes root: {name}", file=sys.stderr)
        return 2

    def fail_phase1(msg: str) -> int:
        shutil.rmtree(stash_dir, ignore_errors=True)
        print(msg, file=sys.stderr)
        return 2

    try:
        tf = tarfile.open(archive_path, "r:gz")
    except ARCHIVE_ERRORS as exc:
        return fail_phase1(f"pipebridge-unstash: corrupt or unreadable stash archive '{name}': {exc}")

    with tf:
        try:
            members = tf.getmembers()
        except ARCHIVE_ERRORS as exc:
            return fail_phase1(f"pipebridge-unstash: corrupt or unreadable stash archive '{name}': {exc}")

        if not members:
            return fail_phase1(f"pipebridge-unstash: empty stash archive: {name}")

        seen_names: set[str] = set()
        seen_parent_Creation_dirs: set[str] = set()
        plan: list[tuple[tarfile.TarInfo, Path, Path]] = []

        for member in members:
            mname = member.name
            if not _valid_member_name(mname):
                return fail_phase1(f"pipebridge-unstash: invalid archive member path: {mname}")
            if not member.isreg():
                return fail_phase1(f"pipebridge-unstash: unsupported non-regular archive entry: {mname}")
            if mname in seen_names:
                return fail_phase1(f"pipebridge-unstash: duplicate archive member: {mname}")
            seen_names.add(mname)

            parts = mname.split("/")
            for i in range(1, len(parts)):
                prefix = "/".join(parts[:i])
                seen_parent_Creation_dirs.add(prefix)

            rel = Path(*parts)
            dst_file = _validate_dest_path(workspace, rel)
            if dst_file is None:
                return fail_phase1(f"pipebridge-unstash: invalid destination path: {mname}")
            plan.append((member, dst_file, rel))

        # Check intra-archive file vs parent-directory collisions
        collisions = seen_names & seen_parent_Creation_dirs
        if collisions:
            col_name = sorted(collisions)[0]
            return fail_phase1(f"pipebridge-unstash: archive member collides with directory path: {col_name}")

        fault_after_str = os.environ.get("PIPEBRIDGE_TEST_FAULT_AFTER_FILES", "")
        fault_after = int(fault_after_str) if fault_after_str.isdigit() else None

        # Phase 2: controlled per-file streaming into temporary files + atomic os.replace
        for idx, (member, dst_file, rel) in enumerate(plan, start=1):
            temp_path = dst_file.parent / f".pipebridge-unstash-{uuid.uuid4().hex}.tmp"
            try:
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                if dst_file.parent.is_symlink() or dst_file.is_symlink():
                    raise OSError(f"symlink detected at destination {rel}")
                if fault_after is not None and idx > fault_after:
                    with temp_path.open("wb") as out_f:
                        out_f.write(b"partial-uncommitted-bytes")
                    raise OSError("injected mid-restoration fault")
                src_stream = tf.extractfile(member)
                if src_stream is None:
                    raise tarfile.ReadError(f"cannot extract member {member.name}")
                written = 0
                with src_stream:
                    with temp_path.open("wb") as out_f:
                        while True:
                            chunk = src_stream.read(65536)
                            if not chunk:
                                break
                            out_f.write(chunk)
                            written += len(chunk)
                if written != member.size:
                    raise EOFError(f"truncated archive member {member.name} (expected {member.size} bytes, got {written})")
                os.chmod(temp_path, member.mode & 0o0777)
                if dst_file.is_symlink():
                    raise OSError(f"symlink detected at destination {rel}")
                os.replace(temp_path, dst_file)
            except ARCHIVE_ERRORS as exc:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                shutil.rmtree(stash_dir, ignore_errors=True)
                print(
                    f"pipebridge-unstash: failed restoring '{rel.as_posix()}' from stash '{name}': {exc}",
                    file=sys.stderr,
                )
                return 1

    shutil.rmtree(stash_dir, ignore_errors=True)
    return 0


def main(argv: list[str]) -> int:
    archive_mode = False
    args = list(argv)
    if args and args[0] == "--archive":
        archive_mode = True
        args = args[1:]
    if len(args) != 1:
        print("pipebridge-unstash: usage: pipebridge_unstash.py [--archive] <name>", file=sys.stderr)
        return 2
    name = args[0]
    if STASH_NAME_RE.fullmatch(name) is None:
        print(f"pipebridge-unstash: invalid stash name: {name}", file=sys.stderr)
        return 2

    ws_env = os.environ.get("GITHUB_WORKSPACE", "")
    rt_env = os.environ.get("RUNNER_TEMP", "")
    if not ws_env or not rt_env:
        print("pipebridge-unstash: GITHUB_WORKSPACE and RUNNER_TEMP must be set", file=sys.stderr)
        return 2

    workspace = Path(ws_env).resolve()
    rt_root = Path(rt_env).resolve()
    custom_root = os.environ.get("PIPEBRIDGE_STASH_ROOT", "")
    if custom_root:
        scoped_root = Path(custom_root).resolve()
        try:
            scoped_root.relative_to(rt_root)
        except ValueError:
            print(f"pipebridge-unstash: PIPEBRIDGE_STASH_ROOT escapes RUNNER_TEMP: {scoped_root}", file=sys.stderr)
            return 2
        local_root = scoped_root / "local"
        unstash_archive_root = scoped_root / "unstash-archive"
    else:
        local_root = rt_root / "pipebridge-stash"
        unstash_archive_root = rt_root / "pipebridge-unstash-archive"

    if archive_mode:
        return _unstash_archive(workspace, rt_root, unstash_archive_root, name)

    src = local_root / name
    if src.is_symlink():
        print(f"pipebridge-unstash: stash source is a symlink: {name}", file=sys.stderr)
        return 2
    if not src.exists():
        print("pipebridge-unstash: stash not found", file=sys.stderr)
        return 1
    src_resolved = src.resolve()
    try:
        src_resolved.relative_to(local_root)
    except ValueError:
        print(f"pipebridge-unstash: stash source escapes root: {name}", file=sys.stderr)
        return 2
    if not src_resolved.is_dir():
        print("pipebridge-unstash: stash not found", file=sys.stderr)
        return 1

    # Validate ALL source files and destination paths/parents before copying anything.
    copies: list[tuple[Path, Path, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src_resolved, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_dir = Path(dirpath)
        for dname in dirnames:
            dpath = cur_dir / dname
            if dpath.is_symlink():
                print(f"pipebridge-unstash: symlink in stash: {dname}", file=sys.stderr)
                return 2
        for fname in filenames:
            src_file = cur_dir / fname
            if src_file.is_symlink():
                print(f"pipebridge-unstash: symlink in stash: {fname}", file=sys.stderr)
                return 2
            try:
                src_st = src_file.lstat()
            except OSError as exc:
                print(f"pipebridge-unstash: cannot stat stash entry {fname}: {exc}", file=sys.stderr)
                return 2
            if not stat.S_ISREG(src_st.st_mode):
                print(f"pipebridge-unstash: unsupported non-regular file in stash: {fname}", file=sys.stderr)
                return 2
            try:
                src_file.resolve().relative_to(src_resolved)
            except ValueError:
                print(f"pipebridge-unstash: stash file escapes root: {fname}", file=sys.stderr)
                return 2
            rel = src_file.relative_to(src_resolved)
            dst_file = _validate_dest_path(workspace, rel)
            if dst_file is None:
                print(f"pipebridge-unstash: invalid destination path: {rel}", file=sys.stderr)
                return 2
            copies.append((src_file, dst_file, rel))

    for src_file, dst_file, rel in copies:
        try:
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
        except OSError as exc:
            print(f"pipebridge-unstash: failed restoring {rel}: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
'''
