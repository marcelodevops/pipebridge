"""Workspace isolation contract loading and validation for multi-job pipelines."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .errors import PipebridgeError
from .finalizerfile import valid_filename, valid_source_path
from .findings import (
    Finding,
    PB_ASSUME_WORKSPACE_ISOLATION,
    PB_WORKSPACE_CONTRACT_UNUSED,
    PB_WORKSPACE_TRANSFER,
    SEVERITY_BLOCKER,
    SEVERITY_INFO,
)
from .model import JobGraph, Pipeline, Span

_JOB_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}$")
_STASH_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class WorkspaceContractError(PipebridgeError):
    """The workspace contract file is missing, unreadable, or structurally invalid."""


@dataclass(frozen=True)
class JobStashContract:
    produces_stashes: tuple[str, ...] = ()
    consumes_stashes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FinalizerInput:
    producer_job: str
    source: str
    destination: str


@dataclass(frozen=True)
class WorkspaceContract:
    schema_version: int
    isolated_jobs_acknowledged: bool
    jobs: dict[str, JobStashContract] = field(default_factory=dict)
    finalizer_inputs: tuple[FinalizerInput, ...] | None = None


def load_workspace_contract(path: Path) -> WorkspaceContract:
    """Load and validate a strict versioned workspace contract JSON file."""
    if not path.exists():
        raise WorkspaceContractError(f"workspace contract not found: {path}")
    if not path.is_file():
        raise WorkspaceContractError(f"workspace contract path is not a file: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WorkspaceContractError(f"cannot read workspace contract {path}: {exc}") from exc
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except WorkspaceContractError:
        raise
    except json.JSONDecodeError as exc:
        raise WorkspaceContractError(f"workspace contract is not valid JSON: {exc}") from exc
    return _validate_contract(data)


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    seen: dict[str, object] = {}
    for key, value in pairs:
        if key in seen:
            raise WorkspaceContractError(f"duplicate JSON member '{key}'")
        seen[key] = value
    return seen


def _validate_stash_list(raw: object, field_name: str, job_id: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise WorkspaceContractError(
            f"workspace contract job {job_id!r} field {field_name!r} must be a list"
        )
    seen: set[str] = set()
    items: list[str] = []
    for item in raw:
        if not isinstance(item, str) or _STASH_NAME_RE.fullmatch(item) is None:
            raise WorkspaceContractError(
                f"workspace contract job {job_id!r} field {field_name!r} contains invalid stash name {item!r}"
            )
        if item in seen:
            raise WorkspaceContractError(
                f"workspace contract job {job_id!r} field {field_name!r} repeats stash name {item!r}"
            )
        seen.add(item)
        items.append(item)
    return tuple(items)


def _validate_finalizer_inputs(raw: object) -> tuple[FinalizerInput, ...]:
    if not isinstance(raw, list) or len(raw) > 16:
        raise WorkspaceContractError("finalizer_inputs must be a list of at most 16 entries")
    entries = []
    destinations = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"producer_job", "source", "destination"}:
            raise WorkspaceContractError("finalizer input requires producer_job, source, and destination")
        producer, source, destination = (item[k] for k in ("producer_job", "source", "destination"))
        if not isinstance(producer, str) or _JOB_ID_RE.fullmatch(producer) is None:
            raise WorkspaceContractError("invalid finalizer producer job ID")
        if not valid_source_path(source):
            raise WorkspaceContractError("finalizer source must be a bounded literal relative file path")
        if not valid_filename(destination):
            raise WorkspaceContractError("finalizer destination must be a literal filename")
        if destination in destinations:
            raise WorkspaceContractError("duplicate finalizer destination")
        destinations.add(destination)
        entries.append(FinalizerInput(producer, source, destination))
    return tuple(entries)


def _validate_contract(data: object) -> WorkspaceContract:
    if not isinstance(data, dict):
        raise WorkspaceContractError("workspace contract must be a JSON object")
    version = data.get("schema_version")
    if type(version) is not int or version not in (1, 2):
        raise WorkspaceContractError("workspace contract schema_version must be integer 1 or 2")
    fields = {"schema_version", "isolated_jobs_acknowledged", "jobs"}
    if version == 2:
        fields.add("finalizer_inputs")
    if set(data) != fields:
        raise WorkspaceContractError(
            "workspace contract fields do not match its schema version"
        )
    inputs = _validate_finalizer_inputs(data["finalizer_inputs"]) if version == 2 else None
    ack = data["isolated_jobs_acknowledged"]
    if type(ack) is not bool:
        raise WorkspaceContractError(
            "workspace contract isolated_jobs_acknowledged must be a boolean"
        )
    raw_jobs = data["jobs"]
    if not isinstance(raw_jobs, dict):
        raise WorkspaceContractError("workspace contract jobs must be an object")
    jobs: dict[str, JobStashContract] = {}
    for job_id, spec in raw_jobs.items():
        if not isinstance(job_id, str) or _JOB_ID_RE.fullmatch(job_id) is None:
            raise WorkspaceContractError(
                f"workspace contract key {job_id!r} is not a valid job ID"
            )
        if not isinstance(spec, dict) or set(spec) != {"produces_stashes", "consumes_stashes"}:
            raise WorkspaceContractError(
                f"workspace contract entry {job_id!r} must be an object with exactly 'produces_stashes' and 'consumes_stashes'"
            )
        produces = _validate_stash_list(spec["produces_stashes"], "produces_stashes", job_id)
        consumes = _validate_stash_list(spec["consumes_stashes"], "consumes_stashes", job_id)
        jobs[job_id] = JobStashContract(
            produces_stashes=produces,
            consumes_stashes=consumes,
        )
    return WorkspaceContract(
        schema_version=version,
        isolated_jobs_acknowledged=ack,
        jobs=jobs,
        finalizer_inputs=inputs,
    )


def build_expected_contract_dict(job_graph: JobGraph) -> dict:
    """Build the expected schema_version 1 workspace contract dictionary for a job graph."""
    if job_graph.is_legacy_sequential:
        return {
            "schema_version": 1,
            "isolated_jobs_acknowledged": True,
            "jobs": {},
        }
    jobs_dict: dict[str, dict[str, list[str]]] = {}
    for job in job_graph.jobs:
        jobs_dict[job.id] = {
            "produces_stashes": list(job.cross_job_stashes_produced),
            "consumes_stashes": list(job.cross_job_stashes_consumed),
        }
    return {
        "schema_version": 1,
        "isolated_jobs_acknowledged": True,
        "jobs": jobs_dict,
    }


def validate_workspace_contract(
    job_graph: JobGraph,
    pipeline: Pipeline | None,
    contract: WorkspaceContract | None,
    *,
    enable_finalizer: bool = False,
) -> tuple[list[Finding], dict]:
    """Validate workspace contract requirements against the lowered job graph.

    Returns ``(findings, workspace_contract_report)``.
    """
    if contract is not None and contract.finalizer_inputs is not None:
        findings, report = validate_workspace_contract(
            job_graph, pipeline, replace(contract, schema_version=1, finalizer_inputs=None)
        )
        producers = {job.id for job in job_graph.jobs
                     if job.kind in {"parallel-branch", "sequential"}
                     and all(stage.when is None for stage in job.stages)}
        invalid = sorted({item.producer_job for item in contract.finalizer_inputs} - producers)
        eligible = (report["status"] == "satisfied" and not invalid
                    and any(job.kind in {"parallel-branch", "matrix"} for job in job_graph.jobs))
        report["finalizer"] = {
            "status": ("enabled" if enable_finalizer else "validated_pending_emission")
            if eligible else "mismatch",
            "inputs": [asdict(item) for item in contract.finalizer_inputs],
            "invalid_producers": invalid,
        }
        if eligible and enable_finalizer:
            return findings, report
        span = pipeline.span if pipeline is not None else Span(1, 1)
        findings.append(Finding(
            code=PB_WORKSPACE_TRANSFER,
            severity=SEVERITY_BLOCKER,
            construct="graph finalizer artifact contract",
            message=(
                "The finalizer artifact contract matches the graph. Pipeline post is disabled for this conversion."
                if eligible else "The finalizer artifact contract requires a matching parallel or matrix graph "
                "and each producer must be an unconditional sequential job or parallel branch."
            ),
            line=span.line,
            col=span.col,
            suggestion="Review the finalizer contract and producer IDs in the migration report.",
        ))
        return findings, report

    findings: list[Finding] = []
    span = pipeline.span if pipeline is not None else Span(1, 1)
    required = not job_graph.is_legacy_sequential
    expected = build_expected_contract_dict(job_graph)

    if not required:
        if contract is not None:
            for job_id in contract.jobs:
                findings.append(
                    Finding(
                        code=PB_WORKSPACE_CONTRACT_UNUSED,
                        severity=SEVERITY_INFO,
                        construct="workspace isolation contract",
                        message=(
                            f"Workspace contract entry '{job_id}' does not match any "
                            "generated multi-job ID."
                        ),
                        line=span.line,
                        col=span.col,
                        suggestion="Remove the unused job entry from the workspace contract file.",
                    )
                )
        return findings, {
            "required": False,
            "supplied": contract is not None,
            "status": "not_required",
            "expected_contract": expected,
        }

    generated_by_id = {job.id: job for job in job_graph.jobs}

    if contract is None:
        findings.append(
            Finding(
                code=PB_WORKSPACE_TRANSFER,
                severity=SEVERITY_BLOCKER,
                construct="workspace isolation contract",
                message=(
                    "Multi-job workflow generation splits Jenkins execution across "
                    f"{len(job_graph.jobs)} isolated GitHub Actions jobs, but no "
                    "--workspace-contract was supplied."
                ),
                line=span.line,
                col=span.col,
                suggestion=(
                    "Save the expected workspace contract JSON shown in the report and "
                    "re-run with --workspace-contract PATH."
                ),
            )
        )
        return findings, {
            "required": True,
            "supplied": False,
            "status": "missing",
            "expected_contract": expected,
        }

    for job_id in contract.jobs:
        if job_id not in generated_by_id:
            findings.append(
                Finding(
                    code=PB_WORKSPACE_CONTRACT_UNUSED,
                    severity=SEVERITY_INFO,
                    construct="workspace isolation contract",
                    message=(
                        f"Workspace contract entry '{job_id}' does not match any "
                        "generated job ID."
                    ),
                    line=span.line,
                    col=span.col,
                    suggestion="Remove the unused job entry from the workspace contract file.",
                )
            )

    if not contract.isolated_jobs_acknowledged:
        findings.append(
            Finding(
                code=PB_WORKSPACE_TRANSFER,
                severity=SEVERITY_BLOCKER,
                construct="workspace isolation contract",
                message=(
                    "The supplied --workspace-contract sets isolated_jobs_acknowledged "
                    "to false. Multi-job translation requires explicit acknowledgement "
                    "that isolated jobs do not share a single Jenkins workspace."
                ),
                line=span.line,
                col=span.col,
                suggestion=(
                    "Verify cross-job file transfers and set isolated_jobs_acknowledged "
                    "to true in the workspace contract file."
                ),
            )
        )

    mismatches: list[str] = []
    for job in job_graph.jobs:
        entry = contract.jobs.get(job.id)
        if entry is None:
            mismatches.append(f"missing job entry '{job.id}'")
            continue
        expected_prod = tuple(job.cross_job_stashes_produced)
        expected_cons = tuple(job.cross_job_stashes_consumed)
        if entry.produces_stashes != expected_prod:
            mismatches.append(
                f"job '{job.id}' produces_stashes is {list(entry.produces_stashes)!r} "
                f"(expected {list(expected_prod)!r})"
            )
        if entry.consumes_stashes != expected_cons:
            mismatches.append(
                f"job '{job.id}' consumes_stashes is {list(entry.consumes_stashes)!r} "
                f"(expected {list(expected_cons)!r})"
            )

    if mismatches:
        detail = "; ".join(mismatches)
        findings.append(
            Finding(
                code=PB_WORKSPACE_TRANSFER,
                severity=SEVERITY_BLOCKER,
                construct="workspace isolation contract",
                message=(
                    "The supplied --workspace-contract does not match the generated "
                    f"multi-job graph: {detail}."
                ),
                line=span.line,
                col=span.col,
                suggestion=(
                    "Update the workspace contract file to match the expected_contract "
                    "template in the report."
                ),
            )
        )

    if not contract.isolated_jobs_acknowledged or mismatches:
        status = "unacknowledged" if not contract.isolated_jobs_acknowledged and not mismatches else "mismatch"
        return findings, {
            "required": True,
            "supplied": True,
            "status": status,
            "expected_contract": expected,
        }

    findings.append(
        Finding(
            code=PB_ASSUME_WORKSPACE_ISOLATION,
            severity=SEVERITY_INFO,
            construct="workspace isolation contract",
            message=(
                "The operator acknowledged via --workspace-contract that the "
                f"{len(job_graph.jobs)} generated jobs run in isolated GitHub Actions "
                "workspaces and do not rely on unacknowledged filesystem state from "
                "other jobs."
            ),
            line=span.line,
            col=span.col,
            suggestion=(
                "Confirm each job relies only on repository checkout or explicitly "
                "declared transfers before enabling the workflow."
            ),
        )
    )
    return findings, {
        "required": True,
        "supplied": True,
        "status": "satisfied",
        "expected_contract": expected,
    }
