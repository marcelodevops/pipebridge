"""Intermediate pipeline model produced by the parser."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import json
import re
from typing import TYPE_CHECKING, Callable, Literal, Sequence, Union

from .findings import Finding

if TYPE_CHECKING:
    from .inputinventory import InputApproval
    from .librarybody import Operation
    from .parameters import ParameterSection
    from .postactions import PostSection


@dataclass(frozen=True)
class Span:
    line: int
    col: int


@dataclass(frozen=True)
class ToolOwner:
    """A source stage identity; names alone are not unique."""

    name: str
    span: Span
    scope: str


@dataclass(frozen=True)
class ToolDeclaration:
    """Source evidence only, independent of executable steps and target maps."""

    tool_type: str | None
    installation: str | None
    span: Span
    name_span: Span | None
    section_span: Span
    source_path: str | None
    scope: str
    owners: tuple[ToolOwner, ...]
    syntax: Literal["literal", "unsupported"]
    issues: tuple[str, ...] = ()
    status: Literal["blocked"] = "blocked"


@dataclass(frozen=True)
class ToolSection:
    span: Span
    source_path: str | None
    scope: str
    owners: tuple[ToolOwner, ...]
    issues: tuple[str, ...] = ()


@dataclass
class ToolInventory:
    """Persistent source-ordered section/declaration evidence, never resolution."""

    sections: list[ToolSection] = field(default_factory=list)
    entries: list[ToolDeclaration] = field(default_factory=list)
    environment: list[ToolEnvironmentEvidence] = field(default_factory=list)
    credential_owners: dict[str, tuple[ToolOwner, ...]] = field(default_factory=dict)
    incomplete_analysis: bool = False


@dataclass(frozen=True)
class ToolEnvironmentEvidence:
    """Names only, captured at recognized boundaries before executable clearing."""

    name: str
    kind: Literal["environment", "credential"]
    span: Span
    source_path: str | None
    owners: tuple[ToolOwner, ...]
    binding_id: str | None = None
    call_chain: tuple[str, ...] = ()
    stage_name: str | None = None


@dataclass(frozen=True)
class EnvVar:
    name: str
    value: str
    span: Span
    # (offset_in_value, line, col) of literal '$' characters in value.
    dollar_spans: tuple[tuple[int, int, int], ...] = ()


# Inventory statuses. ``pending`` is parser-internal and never emitted.
STATUS_PENDING = "pending"
STATUS_RESOLVED = "resolved"
STATUS_MISSING_MAPPING = "missing_mapping"
STATUS_INVALID_SECRET_NAME = "invalid_secret_name"
STATUS_COLLISION = "collision"
STATUS_UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class Step:
    """A translated shell, echo, checkout, stash, or unstash step."""

    kind: str
    text: str
    span: Span
    # (offset_in_text, line, col) of literal '$' characters in text.
    dollar_spans: tuple[tuple[int, int, int], ...] = ()
    # References into CredentialInventory. Not copies of binding data.
    credential_binding_ids: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    arg_dollar_spans: tuple[tuple[str, tuple[tuple[int, int, int], ...]], ...] = ()
    script_path: str | None = None
    stash_includes: str | None = None
    stash_excludes: str | None = None
    artifact_name: str | None = None
    stash_keep_local: bool = False
    call_chain: tuple[str, ...] = ()
    source_path: str | None = None
    parameter_reference: str | None = None


@dataclass(frozen=True)
class CredentialBinding:
    """One ``withCredentials`` token discovered in a stage steps block.

    Analysis state, not translated workflow content. Clearing a stage's
    steps must not drop this record.
    """

    binding_id: str
    binding_type: str
    credential_id: str | None
    variable: str | None
    secret_name: str | None
    status: str
    reason: str | None
    stage_name: str
    span: Span
    source_path: str | None = None
    call_chain: tuple[str, ...] = ()
    variables: tuple[str, ...] = ()
    mapped_roles: tuple[tuple[str, str, str], ...] = ()


@dataclass
class CredentialInventory:
    """Append-only credential records for one analysis, in source order."""

    entries: list[CredentialBinding] = field(default_factory=list)

    def by_id(self, binding_id: str) -> CredentialBinding | None:
        for entry in self.entries:
            if entry.binding_id == binding_id:
                return entry
        return None

    def append(self, entry: CredentialBinding) -> None:
        self.entries.append(entry)

    def replace(self, binding_id: str, **changes) -> CredentialBinding:
        for index, entry in enumerate(self.entries):
            if entry.binding_id == binding_id:
                updated = replace(entry, **changes)
                self.entries[index] = updated
                return updated
        raise KeyError(binding_id)


@dataclass(frozen=True)
class MatrixAxis:
    """One literal declarative matrix axis and its ordered values."""

    name: str
    values: tuple[str, ...]
    span: Span


@dataclass(frozen=True)
class MatrixExclude:
    """One declarative matrix exclude block (conjunction of axis clauses)."""

    clauses: tuple[tuple[str, tuple[str, ...]], ...]
    span: Span


@dataclass(frozen=True)
class MatrixCell:
    """One surviving matrix coordinate tuple with a deterministic cell ID."""

    cell_id: str
    coordinates: dict[str, str]


@dataclass
class MatrixSpec:
    """Parsed declarative matrix configuration and surviving cells."""

    axes: tuple[MatrixAxis, ...]
    excludes: tuple[MatrixExclude, ...] = ()
    stages: list[Stage] = field(default_factory=list)
    cells: tuple[MatrixCell, ...] = ()
    raw_cell_count: int = 0
    fail_fast: bool = False
    span: Span | None = None


def assign_cell_ids(
    coordinates_list: Sequence[dict[str, str]],
    digest: Callable[[bytes], str] | None = None,
) -> tuple[MatrixCell, ...]:
    """Assign deterministic, collision-checked cell IDs to surviving coordinates.

    Starts with a 12-hex-character SHA-256 prefix (``cell-<hex>``), extends in
    4-hex-character steps up to 64 on prefix collisions, and falls back to
    ``-2``, ``-3``, ... ordinal suffixes if a full 64-character collision occurs.
    """
    if not coordinates_list:
        return ()
    hasher = digest or (lambda data: hashlib.sha256(data).hexdigest())
    digests: list[str] = []
    for coords in coordinates_list:
        canonical = json.dumps(coords, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digests.append(hasher(canonical.encode("utf-8")))

    prefix_len = 12
    while prefix_len < 64:
        prefixes = [h[:prefix_len] for h in digests]
        if len(set(prefixes)) == len(prefixes):
            break
        prefix_len += 4

    used: set[str] = set()
    cells: list[MatrixCell] = []
    for coords, full_digest in zip(coordinates_list, digests):
        base = f"cell-{full_digest[:prefix_len]}"
        candidate = base
        if candidate in used:
            counter = 2
            while f"{base}-{counter}" in used:
                counter += 1
            candidate = f"{base}-{counter}"
        used.add(candidate)
        cells.append(MatrixCell(cell_id=candidate, coordinates=dict(coords)))
    return tuple(cells)


@dataclass(frozen=True)
class WhenEnv:
    """Literal ``when { environment name: '...', value: '...' }`` condition."""

    name: str
    value: str
    span: Span


@dataclass(frozen=True)
class WhenAllOf:
    """Conjunction ``allOf { ... }`` (or implicit top-level ``when``)."""

    conditions: tuple["WhenCondition", ...]
    span: Span


@dataclass(frozen=True)
class WhenAnyOf:
    """Disjunction ``anyOf { ... }``."""

    conditions: tuple["WhenCondition", ...]
    span: Span


@dataclass(frozen=True)
class WhenNot:
    """Negation ``not { ... }`` (exact arity 1)."""

    condition: "WhenCondition"
    span: Span


WhenCondition = Union[WhenEnv, WhenAllOf, WhenAnyOf, WhenNot]


@dataclass
class Stage:
    name: str
    span: Span
    env: list[EnvVar] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    blocked: bool = False
    # (offset_in_name, line, col) of literal '$' characters in the name.
    dollar_spans: tuple[tuple[int, int, int], ...] = ()
    end_line: int | None = None
    end_col: int | None = None
    is_parallel: bool = False
    branches: list[Stage] = field(default_factory=list)
    is_matrix: bool = False
    matrix: MatrixSpec | None = None
    parent_stage_name: str | None = None
    parent_env: list[EnvVar] = field(default_factory=list)
    has_agent_any: bool = False
    agent_span: Span | None = None
    agent_label: str | None = None
    agent_label_span: Span | None = None
    fail_fast: bool | None = None
    when: WhenCondition | None = None


@dataclass
class Pipeline:
    span: Span
    has_agent_any: bool = False
    agent_span: Span | None = None
    # Accepted pipeline-level literal label (unsupported forms stay blocked).
    agent_label: str | None = None
    agent_label_span: Span | None = None
    env: list[EnvVar] = field(default_factory=list)
    stages: list[Stage] = field(default_factory=list)
    blocked: bool = False
    has_parallel: bool = False
    has_matrix: bool = False


@dataclass
class JobNode:
    id: str
    name: str
    kind: Literal["sequential", "parallel-branch", "matrix"]
    needs: list[str] = field(default_factory=list)
    runs_on: str | list[str] = "ubuntu-latest"
    env: list[EnvVar] = field(default_factory=list)
    stages: list[Stage] = field(default_factory=list)
    matrix: MatrixSpec | None = None
    blocked: bool = False
    stashes_produced: list[str] = field(default_factory=list)
    stashes_consumed: list[str] = field(default_factory=list)
    cross_job_stashes_produced: list[str] = field(default_factory=list)
    cross_job_stashes_consumed: list[str] = field(default_factory=list)


@dataclass
class JobGraph:
    jobs: list[JobNode] = field(default_factory=list)
    is_legacy_sequential: bool = True


_JOB_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify_job_id(raw: str) -> str:
    slug = _JOB_SLUG_RE.sub("-", raw.lower()).strip("-")
    if not slug or not slug[0].isalpha():
        slug = f"job-{slug}" if slug else "job"
    return slug[:48].rstrip("-") or "job"


def _allocate_job_id(base_slug: str, used_ids: set[str]) -> str:
    candidate = base_slug
    if candidate not in used_ids:
        used_ids.add(candidate)
        return candidate
    counter = 2
    while True:
        suffix = f"-{counter}"
        max_base = 48 - len(suffix)
        trimmed_base = base_slug[:max_base].rstrip("-") or "job"
        candidate = f"{trimmed_base}{suffix}"
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate
        counter += 1


def find_stage_for_binding(
    pipeline: Pipeline | None,
    entry: CredentialBinding,
) -> Stage | None:
    """Resolve the exact Stage owning ``entry`` using full (line, col) span containment."""
    if pipeline is None:
        return None
    entry_line = entry.span.line
    entry_col = entry.span.col
    if entry.call_chain:
        root = entry.call_chain[0]
        at_idx = root.rfind("@")
        if at_idx != -1:
            loc = root[at_idx + 1 :]
            if ":" in loc:
                line_str, col_str = loc.split(":", 1)
                if line_str.isdigit():
                    entry_line = int(line_str)
                if col_str.isdigit():
                    entry_col = int(col_str)
            elif loc.isdigit():
                entry_line = int(loc)
                entry_col = 0
    entry_pos = (entry_line, entry_col)
    chosen: Stage | None = None
    for stage in pipeline.stages:
        matrix_stages = stage.matrix.stages if stage.matrix is not None else []
        candidates = [stage, *stage.branches, *matrix_stages]
        for cand in candidates:
            qualified = (
                f"{cand.parent_stage_name} / {cand.name}"
                if cand.parent_stage_name is not None
                else cand.name
            )
            if cand.name != entry.stage_name and qualified != entry.stage_name:
                continue
            start_pos = (cand.span.line, cand.span.col)
            if start_pos > entry_pos:
                continue
            if cand.end_line is not None:
                end_pos = (
                    cand.end_line,
                    cand.end_col if cand.end_col is not None else 10**9,
                )
                if entry_pos > end_pos:
                    continue
            if chosen is None or start_pos > (chosen.span.line, chosen.span.col):
                chosen = cand
    return chosen


def _pipeline_runs_on(pipeline: Pipeline | None) -> str | list[str]:
    if pipeline is not None and pipeline.agent_label is not None:
        return ["self-hosted", pipeline.agent_label]
    return "ubuntu-latest"


def _branch_runs_on(branch: Stage, pipeline: Pipeline | None) -> str | list[str]:
    if branch.agent_label is not None:
        return ["self-hosted", branch.agent_label]
    if branch.has_agent_any:
        return "ubuntu-latest"
    return _pipeline_runs_on(pipeline)


def _merge_env_vars(base: list[EnvVar], overlay: list[EnvVar]) -> list[EnvVar]:
    merged: dict[str, EnvVar] = {}
    for item in base:
        merged[item.name] = item
    for item in overlay:
        merged[item.name] = item
    return list(merged.values())


def build_job_graph(pipeline: Pipeline | None) -> JobGraph:
    if pipeline is None:
        return JobGraph(
            jobs=[
                JobNode(
                    id="migrated-pipeline",
                    name="migrated-pipeline",
                    kind="sequential",
                    needs=[],
                    runs_on="ubuntu-latest",
                    env=[],
                    stages=[],
                    blocked=True,
                )
            ],
            is_legacy_sequential=True,
        )

    is_legacy = not (pipeline.has_parallel or pipeline.has_matrix)
    default_runs_on = _pipeline_runs_on(pipeline)
    if is_legacy:
        blocked = pipeline.blocked or any(stage.blocked for stage in pipeline.stages)
        return JobGraph(
            jobs=[
                JobNode(
                    id="migrated-pipeline",
                    name="migrated-pipeline",
                    kind="sequential",
                    needs=[],
                    runs_on=default_runs_on,
                    env=list(pipeline.env),
                    stages=list(pipeline.stages),
                    blocked=blocked,
                )
            ],
            is_legacy_sequential=True,
        )

    jobs: list[JobNode] = []
    used_ids: set[str] = set()
    frontier: list[str] = []
    seq_buffer: list[Stage] = []

    def flush_sequential() -> None:
        nonlocal frontier, seq_buffer
        if not seq_buffer:
            return
        first_name = seq_buffer[0].name
        job_id = _allocate_job_id(slugify_job_id(first_name), used_ids)
        if len(seq_buffer) == 1:
            job_name = first_name
        else:
            job_name = f"{first_name} .. {seq_buffer[-1].name}"
        job_blocked = pipeline.blocked or any(s.blocked for s in seq_buffer)
        node = JobNode(
            id=job_id,
            name=job_name,
            kind="sequential",
            needs=list(frontier),
            runs_on=default_runs_on,
            env=list(pipeline.env),
            stages=list(seq_buffer),
            blocked=job_blocked,
        )
        jobs.append(node)
        frontier = [job_id]
        seq_buffer = []

    for stage in pipeline.stages:
        if stage.is_parallel and stage.branches:
            flush_sequential()
            branch_ids: list[str] = []
            parent_env = _merge_env_vars(pipeline.env, stage.env)
            for branch in stage.branches:
                raw_id = f"{stage.name}-{branch.name}"
                job_id = _allocate_job_id(slugify_job_id(raw_id), used_ids)
                branch_blocked = pipeline.blocked or stage.blocked or branch.blocked
                node = JobNode(
                    id=job_id,
                    name=f"{stage.name} / {branch.name}",
                    kind="parallel-branch",
                    needs=list(frontier),
                    runs_on=_branch_runs_on(branch, pipeline),
                    env=list(parent_env),
                    stages=[branch],
                    blocked=branch_blocked,
                )
                jobs.append(node)
                branch_ids.append(job_id)
            frontier = branch_ids
        elif stage.is_matrix:
            flush_sequential()
            job_id = _allocate_job_id(slugify_job_id(stage.name), used_ids)
            inner_stages = list(stage.matrix.stages) if stage.matrix is not None else []
            matrix_blocked = (
                pipeline.blocked
                or stage.blocked
                or stage.matrix is None
                or any(s.blocked for s in inner_stages)
            )
            node = JobNode(
                id=job_id,
                name=stage.name,
                kind="matrix",
                needs=list(frontier),
                runs_on=_branch_runs_on(stage, pipeline),
                env=_merge_env_vars(pipeline.env, stage.env),
                stages=inner_stages,
                matrix=stage.matrix,
                blocked=matrix_blocked,
            )
            jobs.append(node)
            frontier = [job_id]
        else:
            seq_buffer.append(stage)

    flush_sequential()

    if not jobs:
        job_id = _allocate_job_id("migrated-pipeline", used_ids)
        jobs.append(
            JobNode(
                id=job_id,
                name="migrated-pipeline",
                kind="sequential",
                needs=[],
                runs_on=default_runs_on,
                env=list(pipeline.env),
                stages=[],
                blocked=True,
            )
        )

    return JobGraph(jobs=jobs, is_legacy_sequential=False)


@dataclass
class LoadedLibrary:
    """One explicitly declared and mapped shared library."""

    name: str
    path: str
    revision: str | None
    span: Span
    discovered_vars: list[str] = field(default_factory=list)
    vars: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LibraryCallRecord:
    """One shared-library call encountered in a stage steps block.

    Analysis state, not translated workflow content. Clearing a stage's
    steps must not drop this record.
    """

    name: str
    library: str | None
    status: str  # 'resolved', 'pending', or 'blocked'
    source_path: str | None
    line: int
    col: int
    stage_name: str
    chain: tuple[str, ...] = ()
    operations: tuple["Operation", ...] = ()


@dataclass
class LibraryInventory:
    """Append-only shared-library records and resolved operations."""

    map_supplied: bool = False
    libraries: list[LoadedLibrary] = field(default_factory=list)
    calls: list[LibraryCallRecord] = field(default_factory=list)
    operations: list["Operation"] = field(default_factory=list)

    def by_name(self, name: str) -> LoadedLibrary | None:
        for entry in self.libraries:
            if entry.name == name:
                return entry
        return None


@dataclass
class ParseResult:
    pipeline: Pipeline | None
    findings: list[Finding]
    credential_inventory: CredentialInventory = field(default_factory=CredentialInventory)
    library_inventory: LibraryInventory = field(default_factory=LibraryInventory)
    tool_inventory: ToolInventory = field(default_factory=ToolInventory)
    parameter_sections: list["ParameterSection"] = field(default_factory=list)
    post_sections: list["PostSection"] = field(default_factory=list)
    input_approvals: list["InputApproval"] = field(default_factory=list)

    @property
    def has_blockers(self) -> bool:
        return any(f.is_blocker for f in self.findings)
