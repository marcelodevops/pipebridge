"""Bounded stash/unstash grammar, token parsing, and Python 3 helper templates."""

from __future__ import annotations

import re
import hashlib
from dataclasses import replace

from .findings import (
    Finding,
    PB_LIB_CALL,
    PB_STASH_AMBIGUOUS,
    PB_STASH_CONDITIONAL,
    PB_STASH_MISSING,
    PB_ASSUME_ARTIFACT_STASH,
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


def _stage_is_stash_eligible(stage: Stage) -> bool:
    """Return True for unblocked stages or stages gated solely by Slice 1 ``when``."""
    return (not stage.blocked) or stage.when_gated_only


def _stage_stash_steps(stage: Stage) -> list[Step]:
    """Return stash/unstash analysis steps without resurrecting cleared executable steps."""
    if not stage.blocked:
        return [s for s in stage.steps if s.kind in ("stash", "unstash")]
    if stage.when_gated_only:
        return list(stage.stash_analysis_steps)
    return []


def _clear_stash_blocked_stage(stage: Stage) -> None:
    stage.blocked = True
    stage.when_gated_only = False
    stage.steps.clear()


def _format_producer_ref(
    prod_stage: Stage, prod_step: Step, prod_job: JobNode | None = None
) -> str:
    loc = f"{prod_step.source_path or 'Jenkinsfile'}:{prod_step.span.line}:{prod_step.span.col}"
    base = (
        f"job '{prod_job.id}' stage '{prod_stage.name}' ({loc})"
        if prod_job is not None
        else f"stage '{prod_stage.name}' ({loc})"
    )
    if prod_step.call_chain:
        return f"{base} [call chain: {' -> '.join(prod_step.call_chain)}]"
    return base


def validate_job_stashes(pipeline, *, check_conditional: bool = False) -> list[Finding]:
    """Enforce single-job stash uniqueness, ordering, and conditional-producer rules."""
    if pipeline is None or pipeline.blocked:
        return []
    findings: list[Finding] = []
    seen_stashes: dict[str, tuple[Stage, Step]] = {}
    for stage in pipeline.stages:
        if not _stage_is_stash_eligible(stage):
            continue
        stage_stashes: dict[str, Step] = {}
        for step in _stage_stash_steps(stage):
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
                    _clear_stash_blocked_stage(stage)
                    break
                stage_stashes[step.text] = step
            elif step.kind == "unstash":
                if step.text in stage_stashes:
                    continue
                if step.text in seen_stashes:
                    prod_stage, prod_step = seen_stashes[step.text]
                    if prod_stage.when is not None:
                        if not check_conditional:
                            continue
                        prod_ref = _format_producer_ref(prod_stage, prod_step)
                        findings.append(
                            Finding(
                                code=PB_STASH_CONDITIONAL,
                                severity="blocker",
                                construct="unstash step",
                                message=(
                                    f"unstash '{step.text}' in stage '{stage.name}' depends on "
                                    f"conditional stash producer in {prod_ref}, which may be skipped by `when`."
                                ),
                                line=step.span.line,
                                col=step.span.col,
                                suggestion="Move stash/unstash into the same conditional stage or produce the stash unconditionally.",
                                source_path=step.source_path,
                                call_chain=step.call_chain,
                            )
                        )
                        _clear_stash_blocked_stage(stage)
                        break
                    continue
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
                _clear_stash_blocked_stage(stage)
                break
        if _stage_is_stash_eligible(stage):
            for sname, sstep in stage_stashes.items():
                seen_stashes[sname] = (stage, sstep)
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
    """Resolve surviving stash producers and lower cross-job artifact references."""
    if pipeline is None or pipeline.blocked:
        return []
    if job_graph.is_legacy_sequential:
        findings = validate_job_stashes(pipeline, check_conditional=True)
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

    def _job_analysis_stages(job: JobNode) -> list[Stage]:
        return job.stages or job.matrix_analysis_stages

    def finding(code, message, stage, step, *, suggestion="Use a unique stash producer that precedes every consumer."):
        findings.append(Finding(
            code=code, severity="blocker", construct=f"{step.kind} step",
            message=message, line=step.span.line, col=step.span.col,
            suggestion=suggestion,
            source_path=step.source_path, call_chain=step.call_chain,
        ))
        _clear_stash_blocked_stage(stage)

    # Gather duplicates before changing stages, so all producer declarations count.
    producers = {}
    for job in job_graph.jobs:
        for stage in _job_analysis_stages(job):
            if _stage_is_stash_eligible(stage):
                for step in _stage_stash_steps(stage):
                    if step.kind == "stash":
                        producers.setdefault(step.text, []).append((job, stage, step))
    for name, records in producers.items():
        if len(records) > 1:
            code = PB_STASH_AMBIGUOUS if len({j.id for j, _, _ in records}) > 1 else PB_LIB_CALL
            for job, stage, step in records:
                finding(code, f"stash name '{name}' has multiple producers.", stage, step)

    # Clearing one stage can remove a producer used by an earlier-inspected consumer.
    # Iterate to a fixed point; no cleared producer can authorize a later restore.
    while True:
        active = {
            step.text: (job, stage, step)
            for job in job_graph.jobs
            for stage in _job_analysis_stages(job)
            if _stage_is_stash_eligible(stage)
            for step in _stage_stash_steps(stage)
            if step.kind == "stash"
        }
        changed = False
        for job in job_graph.jobs:
            earlier: dict[str, tuple[Stage, Step]] = {}
            for stage in _job_analysis_stages(job):
                if not _stage_is_stash_eligible(stage):
                    continue
                in_stage: dict[str, Step] = {}
                for step in _stage_stash_steps(stage):
                    if step.kind == "stash":
                        in_stage[step.text] = step
                    elif step.kind == "unstash":
                        producer = active.get(step.text)
                        if (
                            producer is not None
                            and producer[0].kind == "matrix"
                            and producer[0].id != job.id
                        ):
                            finding(
                                PB_STASH_AMBIGUOUS,
                                f"stash '{step.text}' is produced inside matrix stage '{producer[0].name}' across multiple cells and cannot be unambiguously unstashed by downstream job '{job.id}'.",
                                stage,
                                step,
                            )
                            changed = True
                            break
                        if step.text in in_stage:
                            continue
                        if step.text in earlier:
                            prod_stage, prod_step = earlier[step.text]
                            if prod_stage.when is not None:
                                prod_ref = _format_producer_ref(prod_stage, prod_step, job)
                                finding(
                                    PB_STASH_CONDITIONAL,
                                    f"unstash '{step.text}' in job '{job.id}' stage '{stage.name}' depends on conditional stash producer in {prod_ref}, which may be skipped by `when`.",
                                    stage,
                                    step,
                                    suggestion="Move stash/unstash into the same conditional stage or produce the stash unconditionally.",
                                )
                                changed = True
                                break
                            continue
                        if producer is not None and producer[0].id in ancestors[job.id]:
                            prod_job, prod_stage, prod_step = producer
                            if prod_stage.when is not None:
                                prod_ref = _format_producer_ref(prod_stage, prod_step, prod_job)
                                finding(
                                    PB_STASH_CONDITIONAL,
                                    f"unstash '{step.text}' in job '{job.id}' stage '{stage.name}' depends on conditional stash producer in {prod_ref}, which may be skipped by `when`.",
                                    stage,
                                    step,
                                    suggestion="Move stash/unstash into the same conditional stage or produce the stash unconditionally.",
                                )
                                changed = True
                                break
                            continue
                        finding(
                            PB_STASH_MISSING,
                            f"unstash '{step.text}' in job '{job.id}' has no earlier unblocked producer in this job or an ancestor job.",
                            stage,
                            step,
                        )
                        changed = True
                        break
                if _stage_is_stash_eligible(stage):
                    for sname, sstep in in_stage.items():
                        earlier[sname] = (stage, sstep)
        if not changed:
            break

    transfers = []
    local_consumers = set()
    for job in job_graph.jobs:
        for stage in job.stages:
            if stage.blocked:
                continue
            for step in stage.steps:
                if step.kind == "unstash":
                    producer = active[step.text]
                    if producer[0].id == job.id:
                        local_consumers.add(step.text)
                    else:
                        transfers.append((step.text, producer[0], job))
    transferred_names = {name for name, _, _ in transfers}
    names = assign_artifact_names([name for name in active if name in transferred_names])
    for job in job_graph.jobs:
        job.cross_job_stashes_produced = list(dict.fromkeys(n for n, p, _ in transfers if p.id == job.id))
        job.cross_job_stashes_consumed = list(dict.fromkeys(n for n, _, c in transfers if c.id == job.id))
        for stage in job.stages:
            if stage.blocked:
                continue
            lowered = []
            for step in stage.steps:
                cross = (step.kind == "stash" and step.text in job.cross_job_stashes_produced) or (step.kind == "unstash" and step.text in job.cross_job_stashes_consumed)
                if cross:
                    step = replace(step, artifact_name=names[step.text], stash_keep_local=step.kind == "stash" and step.text in local_consumers)
                    if step.kind == "stash":
                        findings.append(Finding(
                            code=PB_ASSUME_ARTIFACT_STASH, severity="info", construct="cross-job stash",
                            message=f"Stash '{step.text}' is uploaded as artifact '{step.artifact_name}' with one-day retention; runner cleanup does not delete the GitHub artifact.",
                            line=step.span.line, col=step.span.col,
                            suggestion="Review selected files before running; artifacts can be downloaded by users with repository access.",
                            source_path=step.source_path, call_chain=step.call_chain,
                        ))
                lowered.append(step)
            stage.steps = lowered
        job.stashes_produced = list(dict.fromkeys(s.text for st in job.stages if not st.blocked for s in st.steps if s.kind == "stash"))
        job.stashes_consumed = list(dict.fromkeys(s.text for st in job.stages if not st.blocked for s in st.steps if s.kind == "unstash"))
        job.blocked = job.blocked or any(s.blocked for s in job.stages)
    return findings


def assign_artifact_names(names, digest=None):
    """Assign stable names; detect truncated or even forced full-hash collisions."""
    names = list(dict.fromkeys(names))
    digest = digest or (lambda name: hashlib.sha256(name.encode("utf-8")).hexdigest())
    hashes = {name: digest(name) for name in names}
    width = 12
    while width < 64 and len({h[:width] for h in hashes.values()}) != len(names):
        width += 4
    result = {}
    used = set()
    for name in names:
        slug = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:48]
        base = f"pb-stash-{slug}-{hashes[name][:width]}"
        candidate = base
        index = 2
        while candidate in used:
            candidate = f"{base}-{index}"
            index += 1
        used.add(candidate)
        result[name] = candidate
    return result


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
