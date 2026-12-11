"""Pure, standalone M1 tool eligibility; never enables a conversion.

Consumes already-loaded mappings and persistent analysis records. No source
reparse, shell inspection, file reads, probes, downloads or finding mutation.
Missing diagnostic-analysis evidence is a gate, not proof of no collision.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .analysis import AnalysisResult
from .findings import (Finding, PB_AGENT, PB_CRED, PB_ENVVAL, PB_MATRIX, PB_MATRIX_LIMIT,
                       PB_PARALLEL, PB_TOOLS, PB_WHEN)
from .model import Pipeline, Span, Stage, ToolDeclaration, ToolOwner, find_stage_for_binding
from .toolmap import (MappedToolEntry, GradleToolEntry, MavenToolEntry, ToolEntry, ToolMap, ToolRunnerContract,
                      valid_jdk_version, valid_gradle_entry, valid_maven_entry, valid_tool_installation)

ToolStatus = Literal[
    "mapped", "missing_mapping", "unsupported_declaration", "unsupported_scope",
    "unsupported_runner", "unacknowledged_contract", "environment_collision",
]
_RESERVED = frozenset({
    "path", "java_home", "home", "maven_args", "m2_home", "maven_home",
    "maven_opts", "maven_skip_rc", "maven_projectbasedir", "maven_config", "maven_base_dir",
    "runner_temp", "runner_tool_cache",
    "java_tool_options", "jdk_java_options", "_java_options", "classpath",
    "bash_env", "env", "gpg_home", "gnupghome", "node_options", "node_path",
    "github_workspace", "github_env", "github_path", "github_output",
    "ssl_cert_file", "ssl_cert_dir", "node_extra_ca_certs",
    "node_tls_reject_unauthorized", "curl_ca_bundle", "requests_ca_bundle",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
})


@dataclass(frozen=True)
class ToolEligibilityIssue:
    status: ToolStatus
    reason: str


@dataclass(frozen=True)
class ToolMapMetadata:
    schema_version: int
    source_path: str | None
    source_sha256: str | None
    runner_contract: ToolRunnerContract


@dataclass(frozen=True)
class ToolEnvironmentCollision:
    name: str
    kind: Literal["environment", "credential", "matrix_axis"]
    span: Span
    source_path: str | None
    owners: tuple[ToolOwner, ...] = ()
    binding_id: str | None = None
    call_chain: tuple[str, ...] = ()
    stage_name: str | None = None


@dataclass(frozen=True)
class UnusedToolMapping:
    requested: MappedToolEntry
    entry_pointer: str | None


@dataclass(frozen=True)
class ResolvedTool:
    declaration: ToolDeclaration
    requested: MappedToolEntry | None
    entry_pointer: str | None
    status: ToolStatus
    issues: tuple[ToolEligibilityIssue, ...]
    runtime_verification: Literal["not_performed"] = "not_performed"


@dataclass(frozen=True)
class ToolResolution:
    entries: tuple[ResolvedTool, ...]
    issues: tuple[ToolEligibilityIssue, ...]
    collisions: tuple[ToolEnvironmentCollision, ...]
    unused_mappings: tuple[UnusedToolMapping, ...]
    map_metadata: ToolMapMetadata | None
    source_sha256: str
    source_blockers: tuple[Finding, ...]
    stage_scoped: bool = False
    maven_scoped: bool = False
    gradle_scoped: bool = False

    @property
    def static_eligible(self) -> bool:
        return (len(self.entries) in ((2,) if (self.maven_scoped or self.gradle_scoped) else (1, 2) if self.stage_scoped else (1,))
                and not self.issues and all(entry.status == "mapped" for entry in self.entries))

    @property
    def conversion_enabled(self) -> Literal[False]:
        return False


def _stage_owners(pipeline: Pipeline | None) -> list[tuple[Stage, tuple[ToolOwner, ...]]]:
    """Visit retained stage scopes without depending on emitted executable steps."""
    if pipeline is None:
        return []
    pending = [(s, (), "stage") for s in reversed(pipeline.stages)]
    seen: set[int] = set()
    result = []
    while pending:
        stage, parents, scope = pending.pop()
        if id(stage) in seen:
            continue
        seen.add(id(stage))
        owners = (*parents, ToolOwner(stage.name, stage.span, scope))
        result.append((stage, owners))
        children = [(s, owners, "parallel-branch") for s in stage.branches]
        if stage.matrix is not None:
            children.extend((s, owners, "matrix-inner") for s in stage.matrix.stages)
        pending.extend(reversed(children))
    return result


def _reserved(name: str, *, gradle: bool = False) -> bool:
    folded = name.casefold()
    return (gradle and folded.startswith(("gradle_", "org_gradle_project_"))) or folded in _RESERVED or folded.startswith(
        ("java_home_", "python", "ld_", "dyld_", "pipebridge_", "pb_scope_")
    )


def _collisions(analysis: AnalysisResult, stages, *, gradle: bool = False) -> tuple[ToolEnvironmentCollision, ...]:
    found = [ToolEnvironmentCollision(
        e.name, e.kind, e.span, e.source_path, e.owners,
        e.binding_id, e.call_chain, e.stage_name,
    ) for e in analysis.tool_inventory.environment if _reserved(e.name, gradle=gradle)]
    source_paths = {s.source_path for s in analysis.tool_inventory.sections}
    source_path = next(iter(source_paths)) if len(source_paths) == 1 else None
    scopes = [(analysis.pipeline.env, ())] if analysis.pipeline is not None else []
    scopes.extend((stage.env, owners) for stage, owners in stages)
    retained_env = {(e.name, e.owners) for e in analysis.tool_inventory.environment
                    if e.kind == "environment"}
    for env, owners in scopes:
        for var in env:
            if _reserved(var.name, gradle=gradle) and (var.name, owners) not in retained_env:
                found.append(ToolEnvironmentCollision(var.name, "environment", var.span, source_path, owners))
    for stage, owners in stages:
        if stage.matrix is not None:
            for axis in stage.matrix.axes:
                if _reserved(axis.name, gradle=gradle):
                    found.append(ToolEnvironmentCollision(axis.name, "matrix_axis", axis.span, source_path, owners))
    owners_by_stage = {id(stage): owners for stage, owners in stages}
    for binding in analysis.credential_inventory.entries:
        stage = find_stage_for_binding(analysis.pipeline, binding)
        owners = analysis.tool_inventory.credential_owners.get(
            binding.binding_id, owners_by_stage.get(id(stage), ()))
        names = (*binding.variables, *((binding.variable,) if binding.variable else ()))
        for name in dict.fromkeys(names):
            if _reserved(name, gradle=gradle):
                found.append(ToolEnvironmentCollision(
                    name, "credential", binding.span, binding.source_path or source_path,
                    owners, binding.binding_id, binding.call_chain, binding.stage_name,
                ))
    return tuple(sorted(set(found), key=lambda c: (
        c.source_path or "", c.span.line, c.span.col, c.kind, c.name,
        tuple((o.span.line, o.span.col, o.name, o.scope) for o in c.owners),
        c.binding_id or "", c.call_chain, c.stage_name or "",
    )))


def resolve_tools(analysis: AnalysisResult, tool_map: ToolMap | None, *, allow_graph: bool = False, allow_stage: bool = False, allow_maven: bool = False, allow_gradle: bool = False) -> ToolResolution:
    """Resolve exact identities against a validated ToolMap, without changing inputs.

    Tools-only static eligibility ignores unrelated source blockers, which are
    returned separately and remain active. A mapped request is runtime-unverified.
    The API deliberately has no path from static eligibility to runnable output.
    """
    inventory = analysis.tool_inventory
    stages = _stage_owners(analysis.pipeline)
    issues: list[ToolEligibilityIssue] = []

    def gate(status: ToolStatus, reason: str) -> None:
        issue = ToolEligibilityIssue(status, reason)
        if issue not in issues:
            issues.append(issue)

    # Keep Python-constructed maps from bypassing the bounded target contract,
    # including through unused entries. Normal callers use load_tool_map().
    invalid_mappings = set()
    mapping_issues = []
    if tool_map is not None:
        for key, entry in sorted(tool_map.entries.items()):
            if isinstance(entry, GradleToolEntry):
                if key != (entry.tool_type, entry.installation) or not valid_gradle_entry(entry):
                    invalid_mappings.add(key)
                    mapping_issues.append(ToolEligibilityIssue("unsupported_declaration", "unsupported_mapping_target"))
                continue
            if isinstance(entry, MavenToolEntry):
                if key != (entry.tool_type, entry.installation) or not valid_maven_entry(entry):
                    invalid_mappings.add(key)
                    mapping_issues.append(ToolEligibilityIssue("unsupported_declaration", "unsupported_mapping_target"))
                continue
            if (key != (entry.tool_type, entry.installation) or entry.tool_type != "jdk"
                    or entry.adapter != "setup-java-temurin-jdk" or entry.distribution != "temurin"
                    or entry.package != "jdk" or entry.architecture != "x64"
                    or not valid_jdk_version(entry.version) or not valid_tool_installation(entry.installation)):
                invalid_mappings.add(key)
                mapping_issues.append(ToolEligibilityIssue("unsupported_declaration", "unsupported_mapping_target"))
            if entry.maven_configuration != "accept-generated-toolchain-and-isolated-settings":
                invalid_mappings.add(key)
                mapping_issues.append(ToolEligibilityIssue("unacknowledged_contract", "maven_side_effects_not_acknowledged"))

    has_tools = bool(inventory.sections or inventory.entries)
    stage_scoped = allow_stage is True and any(s.scope != "pipeline" for s in inventory.sections)
    maven_scoped = allow_maven is True and any(d.tool_type == "maven" for d in inventory.entries)
    gradle_scoped = allow_gradle is True and any(d.tool_type == "gradle" for d in inventory.entries)
    if has_tools:
        for issue in mapping_issues:
            gate(issue.status, issue.reason)
        if maven_scoped or gradle_scoped:
            build_tool = "gradle" if gradle_scoped else "maven"
            if (maven_scoped and gradle_scoped or stage_scoped or len(inventory.sections) != 1 or len(inventory.entries) != 2
                    or {d.tool_type for d in inventory.entries} != {"jdk", build_tool}
                    or any(d.scope != "pipeline" or d.owners for d in inventory.entries)):
                gate("unsupported_scope", f"{build_tool}_requires_pipeline_jdk_and_{build_tool}_pair")
            if (not analysis.job_graph.is_legacy_sequential
                    or analysis.credential_inventory.entries
                    or analysis.library_inventory.calls or analysis.library_inventory.operations
                    or any(not stage.steps or any(step.kind not in ("sh", "echo")
                               or step.script_path is not None or step.credential_binding_ids
                               or (step.kind == "sh" and any(name in step.text for name in ("GITHUB_ENV", "GITHUB_PATH")))
                               for step in stage.steps) for stage, _ in stages)):
                gate("unsupported_scope", f"{build_tool}_requires_sequential_literal_shell_without_credentials_or_libraries")
        elif stage_scoped:
            stage_sections = [s for s in inventory.sections if s.scope == "stage" and len(s.owners) == 1]
            pipeline_sections = [s for s in inventory.sections if s.scope == "pipeline" and not s.owners]
            if (len(stage_sections) != 1 or len(pipeline_sections) > 1
                    or len(inventory.sections) != len(stage_sections) + len(pipeline_sections)
                    or len(inventory.entries) != len(inventory.sections)
                    or any(sum(d.section_span == section.span and d.scope == section.scope and d.owners == section.owners for d in inventory.entries) != 1
                           for section in inventory.sections)
                    or any(sum(owners == section.owners for _, owners in stages) != 1
                           for section in stage_sections)):
                gate("unsupported_scope", "requires_one_direct_stage_tools_section")
            if (not analysis.job_graph.is_legacy_sequential
                    or any(not stage.steps or any(step.kind not in ("sh", "echo")
                               or step.script_path is not None or step.credential_binding_ids
                               or (step.kind == "sh" and any(name in step.text for name in ("GITHUB_ENV", "GITHUB_PATH")))
                               for step in stage.steps)
                           for stage, _ in stages)):
                gate("unsupported_scope", "stage_tools_requires_sequential_literal_shell")
        elif len(inventory.sections) != 1 or len(inventory.entries) != 1:
            gate("unsupported_declaration", "requires_one_section_and_declaration")
        if any(s.issues for s in inventory.sections):
            gate("unsupported_declaration", "invalid_or_duplicate_section")
        if not stage_scoped and any(s.scope != "pipeline" or s.owners for s in inventory.sections):
            gate("unsupported_scope", "pipeline_tools_only")
        pipeline = analysis.pipeline
        graph = analysis.job_graph
        if (pipeline is None or pipeline.has_parallel or pipeline.has_matrix
                or any(s.is_parallel or s.is_matrix or s.branches or s.matrix is not None
                       for s, _ in stages)
                or any(f.code in (PB_PARALLEL, PB_MATRIX, PB_MATRIX_LIMIT) for f in analysis.findings)
                or not graph.is_legacy_sequential or len(graph.jobs) != 1
                or any(j.kind != "sequential" or j.needs for j in graph.jobs)):
            if (stage_scoped or allow_graph is not True or pipeline is None or graph.is_legacy_sequential
                    or analysis.workspace_contract_report.get("status") != "satisfied"
                    or not graph.jobs or any(j.blocked or not j.stages
                            or not any(stage.steps for stage in j.stages)
                            or j.kind not in ("sequential", "parallel-branch", "matrix")
                            or (j.kind == "matrix" and (j.matrix is None or not j.matrix.cells)) for j in graph.jobs)
                    or any(f.code in (PB_PARALLEL, PB_MATRIX, PB_MATRIX_LIMIT)
                           and f.is_blocker for f in analysis.findings)):
                gate("unsupported_scope", "non_legacy_execution")
        if (pipeline is None or not pipeline.has_agent_any or pipeline.agent_label is not None
                or any(s.agent_span is not None or s.agent_label is not None for s, _ in stages)
                or any(f.code == PB_AGENT and f.is_blocker for f in analysis.findings)
                or any(j.runs_on != "ubuntu-latest" for j in graph.jobs)):
            gate("unsupported_runner", "unsupported_source_or_job_runner")
        if tool_map is not None:
            if type(tool_map.schema_version) is not int or tool_map.schema_version != 1:
                gate("unsupported_declaration", "unsupported_mapping_schema")
            if not 1 <= len(tool_map.entries) <= 32:
                gate("unsupported_declaration", "unsupported_mapping_count")
            runner = tool_map.runner_contract
            if (runner.runs_on != "ubuntu-latest" or runner.os != "linux"
                    or runner.architecture != "x64" or runner.installation != "setup-action-download"):
                gate("unsupported_runner", "runner_contract_mismatch")
            if runner.acknowledged is not True:
                gate("unacknowledged_contract", "runner_not_acknowledged")
        if (any(s.when is not None for s, _ in stages)
                or any(f.code == PB_WHEN for f in analysis.findings)):
            gate("unsupported_scope", "tools_when_integration_pending")

    collisions = _collisions(analysis, stages, gradle=gradle_scoped) if has_tools else ()
    if collisions:
        gate("environment_collision", "reserved_environment_name")
    # Retained names prove collisions, never completeness of diagnostic scopes.
    if has_tools and (inventory.incomplete_analysis
                      or any(s.end_line is None for s, _ in stages)
                      or any(c.status != "resolved" for c in analysis.library_inventory.calls)
                      or any(op.pending for op in analysis.library_inventory.operations)
                      or any(not b.variable and not b.variables for b in analysis.credential_inventory.entries)
                      or any(f.code in (PB_CRED, PB_ENVVAL) and f.is_blocker for f in analysis.findings)):
        gate("unsupported_declaration", "incomplete_analysis")

    results = []
    referenced = set()
    for declaration in inventory.entries:
        local = []
        maven_mapping = (declaration.tool_type == "maven" and tool_map is not None
                         and isinstance(tool_map.entries.get((declaration.tool_type, declaration.installation)), MavenToolEntry))
        gradle_mapping = (declaration.tool_type == "gradle" and tool_map is not None
                          and isinstance(tool_map.entries.get((declaration.tool_type, declaration.installation)), GradleToolEntry))
        if gradle_mapping and not gradle_scoped:
            local.append(ToolEligibilityIssue("unsupported_declaration", "gradle_runtime_integration_pending"))
        if maven_mapping and not maven_scoped:
            local.append(ToolEligibilityIssue("unsupported_declaration", "maven_runtime_integration_pending"))
        if (declaration.syntax != "literal" or declaration.installation is None
                or (declaration.tool_type != "jdk" and not (maven_mapping or gradle_mapping))
                or any(i not in ("unsupported_scope", "unsupported_type") for i in declaration.issues)):
            local.append(ToolEligibilityIssue("unsupported_declaration", "invalid_or_unsupported_declaration"))
        if (declaration.scope != "pipeline" or declaration.owners) and not (stage_scoped and declaration.scope == "stage" and len(declaration.owners) == 1):
            local.append(ToolEligibilityIssue("unsupported_scope", "pipeline_tools_only"))
        identity = (declaration.tool_type, declaration.installation)
        requested = None
        pointer = None
        if declaration.syntax == "literal" and declaration.installation is not None:
            if tool_map is not None:
                requested = tool_map.entries.get(identity)
                pointer = tool_map.entry_pointers.get(identity)
                if requested is not None:
                    referenced.add(identity)
            if requested is None:
                local.append(ToolEligibilityIssue("missing_mapping", "exact_identity_not_mapped"))
        combined = tuple(dict.fromkeys((*local, *issues)))
        results.append(ResolvedTool(
            declaration, requested, pointer, combined[0].status if combined else "mapped", combined,
        ))
    all_issues = tuple(dict.fromkeys((*issues, *(i for r in results for i in r.issues))))
    unused = tuple(
        UnusedToolMapping(entry, tool_map.entry_pointers.get(key))
        for key, entry in sorted(tool_map.entries.items())
        if key not in referenced and key not in invalid_mappings
    ) if tool_map is not None else ()
    metadata = ToolMapMetadata(tool_map.schema_version, tool_map.source_path, tool_map.source_sha256,
                               tool_map.runner_contract) if tool_map is not None else None
    return ToolResolution(
        tuple(results), all_issues, collisions, unused, metadata, analysis.source_sha256,
        tuple(f for f in analysis.findings if f.is_blocker), stage_scoped, maven_scoped, gradle_scoped,
    )
