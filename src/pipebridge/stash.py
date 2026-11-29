"""Bounded stash/unstash grammar, token parsing, and Python 3 helper templates."""

from __future__ import annotations

import re

from .findings import (
    Finding,
    PB_LIB_CALL,
    PB_STASH_AMBIGUOUS,
    PB_STASH_MISSING,
    PB_WORKSPACE_TRANSFER,
)
from .groovystrings import decode_string
from .lexer import COLON, COMMA, IDENT, LPAREN, NEWLINE, RPAREN, STRING_DQ, STRING_SQ
from .model import JobGraph, JobNode, Pipeline, Stage, Step

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_LITERAL_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_STRING_LIT_KINDS = (STRING_SQ, STRING_DQ)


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
        if _LITERAL_SEG_RE.fullmatch(seg) is None:
            return False
    return True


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
    """Validate stash/unstash uniqueness, dominance, and Increment 1 cross-job boundaries."""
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

    # First pass: validate intra-job ordering & intra-job duplicates, and
    # collect surviving producers per job.
    # producer_records[stash_name] -> list of (job, stage, step)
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
            for dup_job, dup_stage, dup_step in recs[1:]:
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
    cross_job_transfers: list[tuple[str, JobNode, Stage, Step, JobNode, Stage, Step]] = []

    for job in job_graph.jobs:
        seen_local_stashes: set[str] = set()
        for stage in job.stages:
            if stage.blocked:
                continue
            stage_local_stashes: set[str] = set()
            for step in stage.steps:
                if step.kind == "stash":
                    stage_local_stashes.add(step.text)
                elif step.kind == "unstash":
                    u_name = step.text
                    if u_name in seen_local_stashes or u_name in stage_local_stashes:
                        # Local same-job unstash!
                        continue
                    prod = active_producers.get(u_name)
                    if prod is not None:
                        p_job, p_stage, p_step = prod
                        if p_job.id != job.id and p_job.id in ancestors.get(job.id, set()) and not p_stage.blocked:
                            cross_job_transfers.append(
                                (u_name, p_job, p_stage, p_step, job, stage, step)
                            )
                            continue
                    findings.append(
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
                        )
                    )
                    stage.blocked = True
                    stage.steps.clear()
                    job.blocked = True
                    break
            if not stage.blocked:
                seen_local_stashes.update(stage_local_stashes)

    # Record stashes produced/consumed per job before clearing cross-job stash stages,
    # and enforce Increment 1's cross-job stash blocker.
    for (
        u_name,
        p_job,
        p_stage,
        _p_step,
        c_job,
        c_stage,
        c_step,
    ) in cross_job_transfers:
        if u_name not in p_job.cross_job_stashes_produced:
            p_job.cross_job_stashes_produced.append(u_name)
        if u_name not in c_job.cross_job_stashes_consumed:
            c_job.cross_job_stashes_consumed.append(u_name)
        findings.append(
            Finding(
                code=PB_WORKSPACE_TRANSFER,
                severity="blocker",
                construct="cross-job stash transfer",
                message=(
                    f"Cross-job stash transfer for '{u_name}' from job '{p_job.id}' "
                    f"to job '{c_job.id}' is not supported in Increment 1 (artifact "
                    "transport is deferred to Increment 2)."
                ),
                line=c_step.span.line,
                col=c_step.span.col,
                suggestion=(
                    "Keep stash/unstash within the same job in Increment 1, or "
                    "migrate cross-job artifact upload/download manually."
                ),
                source_path=c_step.source_path,
            )
        )
        p_stage.blocked = True
        p_stage.steps.clear()
        p_job.blocked = True
        c_stage.blocked = True
        c_stage.steps.clear()
        c_job.blocked = True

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
"""Pipebridge bounded single-job stash helper."""

import os
import re
import shutil
import sys
from pathlib import Path

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
LITERAL_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _valid_glob(pattern: str) -> bool:
    if not pattern or "\\\\" in pattern or pattern.startswith("/") or pattern.endswith("/"):
        return False
    for seg in pattern.split("/"):
        if seg in ("", ".", ".."):
            return False
        if seg in ("*", "**"):
            continue
        if LITERAL_SEG_RE.fullmatch(seg) is None:
            return False
    return True


def _match_segments(pat_segs: list[str], path_segs: list[str]) -> bool:
    if not pat_segs:
        return not path_segs
    if pat_segs[0] == "**":
        return _match_segments(pat_segs[1:], path_segs) or (
            bool(path_segs) and _match_segments(pat_segs, path_segs[1:])
        )
    if not path_segs:
        return False
    if pat_segs[0] == "*" or pat_segs[0] == path_segs[0]:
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
    if pat_segs[0] == "*" or pat_segs[0] == dir_segs[0]:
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
    if pat_segs[0] == "*" or pat_segs[0] == dir_segs[0]:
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
    if len(argv) not in (2, 3):
        print("pipebridge-stash: usage: pipebridge_stash.py <name> <includes> [excludes]", file=sys.stderr)
        return 2
    name, includes = argv[0], argv[1]
    excludes = argv[2] if len(argv) == 3 else None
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
        stash_root = Path(custom_root).resolve()
        try:
            stash_root.relative_to(rt_root)
        except ValueError:
            print(f"pipebridge-stash: PIPEBRIDGE_STASH_ROOT escapes RUNNER_TEMP: {stash_root}", file=sys.stderr)
            return 2
    else:
        stash_root = rt_root / "pipebridge-stash"
    dest = stash_root / name
    try:
        dest.resolve().relative_to(stash_root)
    except ValueError:
        print(f"pipebridge-stash: stash destination escapes root: {dest}", file=sys.stderr)
        return 2
    if dest.exists() or dest.is_symlink():
        print(f"pipebridge-stash: stash destination already exists: {name}", file=sys.stderr)
        return 2

    matched: list[tuple[Path, Path]] = []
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
            if not cand.is_file():
                continue
            matched.append((cand, rel_path))

    if not matched:
        print("pipebridge-stash: no files matched", file=sys.stderr)
        return 1

    created = False
    try:
        dest.mkdir(parents=True, exist_ok=False)
        created = True
        for src_file, rel_path in matched:
            target = dest / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, target)
    except OSError as exc:
        if created:
            shutil.rmtree(dest, ignore_errors=True)
        print(f"pipebridge-stash: failed copying files: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
'''


UNSTASH_HELPER_SOURCE = '''\
"""Pipebridge bounded single-job unstash helper."""

import os
import re
import shutil
import stat
import sys
from pathlib import Path

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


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


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("pipebridge-unstash: usage: pipebridge_unstash.py <name>", file=sys.stderr)
        return 2
    name = argv[0]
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
        stash_root = Path(custom_root).resolve()
        try:
            stash_root.relative_to(rt_root)
        except ValueError:
            print(f"pipebridge-unstash: PIPEBRIDGE_STASH_ROOT escapes RUNNER_TEMP: {stash_root}", file=sys.stderr)
            return 2
    else:
        stash_root = rt_root / "pipebridge-stash"
    src = stash_root / name
    if src.is_symlink():
        print(f"pipebridge-unstash: stash source is a symlink: {name}", file=sys.stderr)
        return 2
    if not src.exists():
        print("pipebridge-unstash: stash not found", file=sys.stderr)
        return 1
    src_resolved = src.resolve()
    try:
        src_resolved.relative_to(stash_root)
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
