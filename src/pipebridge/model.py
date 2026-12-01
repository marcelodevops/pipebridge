"""Intermediate pipeline model produced by the parser."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from typing import TYPE_CHECKING, Literal

from .findings import Finding

if TYPE_CHECKING:
    from .librarybody import Operation


@dataclass(frozen=True)
class Span:
    line: int
    col: int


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
    """A translated step. kind is one of 'sh', 'echo', 'checkout'."""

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
    source_path: str | None = None
    call_chain: tuple[str, ...] = ()
    stash_mode: Literal["local", "archive", "both"] = "local"
    stash_artifact_name: str | None = None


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
    is_parallel: bool = False
    branches: list[Stage] = field(default_factory=list)
    parent_stage_name: str | None = None
    parent_env: list[EnvVar] = field(default_factory=list)
    has_agent_any: bool = False
    agent_span: Span | None = None
    agent_label: str | None = None
    agent_label_span: Span | None = None
    fail_fast: bool | None = None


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
    matrix: object | None = None
    blocked: bool = False
    stashes_produced: list[str] = field(default_factory=list)
    stashes_consumed: list[str] = field(default_factory=list)
    cross_job_stashes_produced: list[str] = field(default_factory=list)
    cross_job_stashes_consumed: list[str] = field(default_factory=list)


@dataclass
class JobGraph:
    jobs: list[JobNode] = field(default_factory=list)
    is_legacy_sequential: bool = True
    artifact_names: dict[str, str] = field(default_factory=dict)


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

    @property
    def has_blockers(self) -> bool:
        return any(f.is_blocker for f in self.findings)
