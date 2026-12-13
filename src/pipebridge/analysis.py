"""Migration analysis: assumptions, warnings, and finding assembly."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import re
from pathlib import Path

from .findings import (
    Finding,
    PB_ASSUME_CHECKOUT,
    PB_ASSUME_CREDENTIALS,
    PB_ASSUME_RUNNER,
    PB_ASSUME_RUNNER_LABEL,
    PB_ASSUME_SHELL,
    Finding,
    PB_GHEXPR,
    PB_JENV,
    PB_MATRIX,
    PB_SINGLE_JOB,
    PB_TRIGGER_MANUAL,
    PB_TOOLS,
    SEVERITY_BLOCKER,
)
from .credentials import CredentialMap, MappedUsernamePassword, resolve_credentials, valid_secret_name, _colliding_ids
from .librarymap import LibraryMap
from .model import (
    CredentialInventory,
    JobGraph,
    LibraryInventory,
    Pipeline,
    Span,
    ToolInventory,
    Stage,
    STATUS_PENDING, STATUS_RESOLVED,
    build_job_graph,
)
from .parser import parse
from .stash import validate_graph_stashes
from .workspace import WorkspaceContract, validate_workspace_contract
from .toolmap import ToolMap

# Jenkins-specific environment variables that have no value on GitHub
# Actions runners. Referenced shell variables are preserved as-is but
# reported so a human can map them deliberately.
JENKINS_VARIABLES = (
    "BRANCH_NAME",
    "BUILD_DISPLAY_NAME",
    "BUILD_ID",
    "BUILD_NUMBER",
    "BUILD_TAG",
    "BUILD_URL",
    "CHANGE_AUTHOR",
    "CHANGE_BRANCH",
    "CHANGE_ID",
    "CHANGE_TARGET",
    "CHANGE_TITLE",
    "EXECUTOR_NUMBER",
    "GIT_BRANCH",
    "GIT_COMMIT",
    "GIT_URL",
    "JENKINS_HOME",
    "JENKINS_URL",
    "JOB_BASE_NAME",
    "JOB_NAME",
    "NODE_LABELS",
    "NODE_NAME",
    "TAG_NAME",
    "WORKSPACE",
)

_JENKINS_VAR_RE = re.compile(
    r"\$[({]?(" + "|".join(JENKINS_VARIABLES) + r")\b\}?"
)
_GH_EXPR = "${{"


class AnalysisResult:
    def __init__(
        self,
        findings: list[Finding],
        pipeline: Pipeline | None,
        source_sha256: str,
        credential_inventory: CredentialInventory | None = None,
        credential_map_supplied: bool = False,
        secrets_ready: bool = False,
        library_inventory: LibraryInventory | None = None,
        job_graph: JobGraph | None = None,
        workspace_contract_report: dict | None = None,
        tool_inventory: ToolInventory | None = None,
        parameter_sections=None,
        post_sections=None,
        input_approvals=None,
    ) -> None:
        self.input_approvals = input_approvals if input_approvals is not None else []
        self.post_sections = post_sections if post_sections is not None else []
        self.parameters_enabled = False
        self.stage_post_enabled = False
        self.pipeline_post_enabled = False
        self.parameter_sections = parameter_sections if parameter_sections is not None else []
        self.tool_resolution = None
        self.tools_enabled = False
        self.findings = findings
        self.pipeline = pipeline
        self.source_sha256 = source_sha256
        self.credential_inventory = credential_inventory or CredentialInventory()
        self.credential_map_supplied = credential_map_supplied
        self.secrets_ready = secrets_ready
        self.library_inventory = library_inventory or LibraryInventory()
        self.tool_inventory = tool_inventory if tool_inventory is not None else ToolInventory()
        self.job_graph = job_graph if job_graph is not None else build_job_graph(pipeline)
        self.workspace_contract_report = workspace_contract_report or {
            "required": False,
            "supplied": False,
            "status": "not_required",
            "expected_contract": {
                "schema_version": 1,
                "isolated_jobs_acknowledged": True,
                "jobs": {},
            },
        }

    @property
    def has_blockers(self) -> bool:
        return any(f.is_blocker for f in self.findings)

    @property
    def library_emission_deferred(self) -> bool:
        return any(op.pending for op in self.library_inventory.operations)

    @property
    def conversion_blocked(self) -> bool:
        return self.has_blockers or self.library_emission_deferred

    @property
    def conversion_ready(self) -> bool:
        return not self.conversion_blocked


def _pair_runtime_candidate(parsed, credential_map):
    """Only the reviewed, single direct shell-only sequential binding."""
    from .toolresolver import _reserved
    pipeline = parsed.pipeline
    entries = parsed.credential_inventory.entries
    if (pipeline is None or pipeline.blocked or parsed.has_blockers
            or not pipeline.has_agent_any or pipeline.agent_label is not None
            or pipeline.has_parallel or pipeline.has_matrix
            or parsed.library_inventory.libraries or parsed.library_inventory.calls
            or parsed.tool_inventory.sections or len(entries) != 1):
        return None
    entry = entries[0]
    mapped = credential_map.entries.get(entry.credential_id)
    if (entry.binding_type != "usernamePassword" or entry.status != STATUS_PENDING
            or not isinstance(mapped, MappedUsernamePassword)
            or entry.credential_id in _colliding_ids(credential_map)
            or len(entry.variables) != 2
            or not all(valid_secret_name(n) for n in (mapped.username_secret, mapped.password_secret))):
        return None
    names = {name.casefold() for name in entry.variables}
    reserved = {"ifs", "shellopts", "bashopts", "ps4", "shell", "pwd", "oldpwd",
                "cdpath", "globignore", "home", "user", "logname", "tmpdir",
                "tmp", "temp", "ci", "path", "ssh_auth_sock", "git_ssh_command",
                "gconv_path", "locpath", "lang", "language", "term", "pager", "editor"}
    def unsafe(name):
        folded = name.casefold()
        return (_reserved(name, gradle=True) or folded in reserved or folded.startswith(
            ("bash", "github_", "runner_", "actions_", "git_", "ssh_", "sudo_", "ld_", "dyld_",
             "lc_", "xdg_", "ssl_", "curl_")))
    if len(names) != 2 or any(unsafe(name) for name in names):
        return None
    # For the initial runtime contract, no environment modifications that can
    # influence the shell or verifier; check every stage, even preceding stages.
    env = list(pipeline.env)
    owned = []
    for stage in pipeline.stages:
        if (stage.blocked or stage.when is not None or stage.is_parallel or stage.is_matrix
                or stage.agent_label is not None or stage.has_agent_any):
            return None
        env.extend(stage.env)
        for step in stage.steps:
            if step.kind not in ("sh", "echo") or step.script_path is not None:
                return None
            if step.kind == "sh" and re.search(r"\bGITHUB_(?:ENV|PATH|OUTPUT)\b", step.text, re.I):
                return None
            if step.credential_binding_ids:
                if step.credential_binding_ids != (entry.binding_id,):
                    return None
                owned.append(step)
    if not owned or any(v.name.casefold() in names or unsafe(v.name) for v in env):
        return None
    return entry, mapped


def analyze_source(
    source_text: str,
    credential_map: CredentialMap | None = None,
    secrets_ready: bool = False,
    library_map: LibraryMap | None = None,
    source_path: str | Path | None = None,
    workspace_contract: WorkspaceContract | None = None,
    tool_map: ToolMap | None = None,
    enable_tools: bool = False,
    enable_stage_tools: bool = False,
    enable_maven_tools: bool = False,
    enable_gradle_tools: bool = False,
    enable_username_password: bool = False,
    enable_parameters: bool = False,
    enable_stage_post: bool = False,
    enable_pipeline_post: bool = False,
) -> AnalysisResult:
    """Parse and analyze a Jenkinsfile, producing ordered findings.

    ``credential_map`` contains secret names only. This function never reads
    a secret value.
    """
    sha = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    candidate = None
    if (enable_username_password is True and secrets_ready is True
            and credential_map is not None and credential_map.schema_version == 2
            and library_map is None and tool_map is None and workspace_contract is None):
        parsed = parse(source_text, library_map=library_map, source_path=source_path,
                       allow_username_password=True)
        candidate = _pair_runtime_candidate(parsed, credential_map)
    parameter_candidate = False
    if (enable_parameters is True and not any((enable_username_password, enable_tools,
            enable_stage_tools, enable_maven_tools, enable_gradle_tools, secrets_ready))
            and all(v is None for v in (credential_map, library_map, tool_map, workspace_contract))):
        from .parameters import runtime_eligible
        parsed = parse(source_text, source_path=source_path, allow_parameters=True)
        parameter_candidate = runtime_eligible(parsed)
    post_candidate = False
    graph_post_candidate = False
    has_pipeline_post = False
    if (enable_stage_post is True or enable_pipeline_post is True) and not any((
        enable_username_password, enable_parameters, enable_tools, enable_stage_tools,
        enable_maven_tools, enable_gradle_tools, secrets_ready,
    )) and all(v is None for v in (credential_map, library_map, tool_map)):
        from .postactions import graph_runtime_eligible, runtime_eligible
        parsed = parse(source_text, source_path=source_path,
                       allow_stage_post=enable_stage_post is True,
                       allow_pipeline_post=enable_pipeline_post is True)
        post_candidate = workspace_contract is None and runtime_eligible(parsed)
        has_pipeline_post = any(section.owner is None for section in parsed.post_sections)
        graph_post_candidate = (
            workspace_contract is not None
            and has_pipeline_post == (workspace_contract.finalizer_inputs is not None)
            and graph_runtime_eligible(parsed)
        )
    if candidate is None and not parameter_candidate and not post_candidate and not graph_post_candidate:
        parsed = parse(source_text, library_map=library_map, source_path=source_path)
    findings = list(parsed.findings)
    pipeline = parsed.pipeline
    inventory = parsed.credential_inventory
    library_inventory = parsed.library_inventory
    if candidate is not None:
        entry, mapped = candidate
        # The normal resolver deliberately rejects pending pairs. Resolve only
        # after the entire candidate contract has been validated.
        inventory.replace(entry.binding_id, status=STATUS_RESOLVED, reason=None,
                          mapped_roles=(("username", entry.variables[0], mapped.username_secret),
                                        ("password", entry.variables[1], mapped.password_secret)))
        findings.append(Finding(code=PB_ASSUME_CREDENTIALS, severity="info",
            construct="username/password setup acknowledgement",
            message="Both named secrets were acknowledged; runtime presence is not verified during conversion.",
            line=entry.span.line, col=entry.span.col,
            suggestion="Confirm both named repository secrets before running the workflow."))
    findings.extend(resolve_credentials(inventory, pipeline, credential_map, secrets_ready))
    job_graph = build_job_graph(pipeline)
    findings.extend(validate_graph_stashes(pipeline, job_graph))
    ws_findings, ws_report = validate_workspace_contract(
        job_graph, pipeline, workspace_contract, enable_finalizer=graph_post_candidate and has_pipeline_post
    )
    findings.extend(ws_findings)

    if pipeline is not None:
        findings.extend(_standard_assumptions(pipeline, job_graph))
        findings.extend(_scan_translated(pipeline))

    if (candidate is not None or parameter_candidate or post_candidate or graph_post_candidate) and any(f.is_blocker for f in findings):
        return analyze_source(source_text, credential_map, secrets_ready, library_map, source_path,
                              workspace_contract, tool_map, enable_tools, enable_stage_tools,
                              enable_maven_tools, enable_gradle_tools)
    findings = _dedupe(findings)
    findings.sort(key=lambda f: (f.line, f.col, f.code))
    result = AnalysisResult(
        findings=findings,
        pipeline=pipeline,
        source_sha256=sha,
        credential_inventory=inventory,
        credential_map_supplied=credential_map is not None,
        secrets_ready=secrets_ready,
        library_inventory=library_inventory,
        job_graph=job_graph,
        workspace_contract_report=ws_report,
        tool_inventory=parsed.tool_inventory,
        parameter_sections=parsed.parameter_sections,
        post_sections=parsed.post_sections,
        input_approvals=parsed.input_approvals,
    )

    result.parameters_enabled = parameter_candidate
    if post_candidate or graph_post_candidate:
        result.stage_post_enabled = any(s.owner is not None for s in parsed.post_sections)
        result.pipeline_post_enabled = any(s.owner is None for s in parsed.post_sections)

    if result.tool_inventory.sections or result.tool_inventory.entries:
        from .toolresolver import resolve_tools

        # Static mapping never changes source inventory.
        result.tool_resolution = resolve_tools(result, tool_map, allow_graph=enable_tools is True,
                                               allow_stage=enable_tools is True and enable_stage_tools is True,
                                               allow_maven=enable_tools is True and enable_maven_tools is True,
                                               allow_gradle=enable_tools is True and enable_gradle_tools is True)
        # Only clear exact source-matched tools findings after explicit opt-in,
        # complete static eligibility, and an otherwise runnable job graph.
        # The original source blocker remains in the resolution provenance.
        blockers = [f for f in result.findings if f.is_blocker]
        sections = result.tool_inventory.sections
        matching = (len(blockers) == len(sections) and bool(sections)
                    and all(f.code == PB_TOOLS and f.construct == "tools section" for f in blockers)
                    and {(f.line, f.col) for f in blockers} == {(s.span.line, s.span.col) for s in sections})
        if (enable_tools is True and result.tool_resolution.static_eligible
                and matching
                and pipeline is not None and not pipeline.blocked
                and all(not stage.blocked for stage in pipeline.stages)
                and models_implicit_checkout(pipeline)
                and not result.library_emission_deferred
                and all(not job.blocked and any(stage.steps for stage in job.stages)
                        for job in result.job_graph.jobs)):
            result.findings = [f for f in result.findings if f not in blockers]
            result.tools_enabled = True
            return result
        result.findings = [
            replace(f, message=(
                "Tools execution remains blocked: adapter runtime validation/enablement "
                "is pending. Static mapping and operator acknowledgements do not "
                "verify installation, downloads or runtime behavior."
            ), suggestion="Review tools inventory and remaining runtime enablement gates; keep every job disabled.")
            if f.code == PB_TOOLS else f for f in result.findings
        ]
    return result


def models_implicit_checkout(pipeline: Pipeline) -> bool:
    """True when pipebridge models Jenkins' default SCM checkout.

    Jenkins checks out source from SCM when the agent is allocated, before
    the first stage runs (the 'Default Checkout' behavior, suppressed only
    by ``skipDefaultCheckout`` — an option the MVP keeps blocked, so it is
    never in scope here). The checkout is modeled whenever the pipeline was
    actually translated: not blocked and at least one step translated.
    Explicit ``checkout scm`` steps are preserved as-is and never
    deduplicated against it (a later checkout can change workspace state).
    """
    if pipeline.blocked or not pipeline.stages:
        return False
    return any(
        stage.steps
        or any(branch.steps for branch in stage.branches)
        or (stage.matrix is not None and any(st.steps for st in stage.matrix.stages))
        for stage in pipeline.stages
    )


def _standard_assumptions(pipeline: Pipeline, job_graph: JobGraph | None = None) -> list[Finding]:
    base = pipeline.span
    out = [
        Finding(
            code=PB_ASSUME_SHELL,
            severity="info",
            construct="shell execution environment",
            message=(
                "Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub "
                "Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences "
                "(pipefail, tracing, tool availability) may change behavior."
            ),
            line=base.line,
            col=base.col,
            suggestion="Review each command under 'set -eo pipefail' bash semantics.",
        ),
        Finding(
            code=PB_TRIGGER_MANUAL,
            severity="info",
            construct="workflow trigger",
            message="The generated workflow triggers on workflow_dispatch only.",
            line=base.line,
            col=base.col,
            suggestion="Add push/pull_request/schedule triggers deliberately after review.",
        ),
    ]
    is_legacy = job_graph.is_legacy_sequential if job_graph is not None else not (
        pipeline.has_parallel or pipeline.has_matrix
    )
    if pipeline.stages and is_legacy:
        out.append(
            Finding(
                code=PB_SINGLE_JOB,
                severity="info",
                construct="sequential stages",
                message=(
                    "All sequential stages are kept in a single GitHub Actions job "
                    "so filesystem state (the Jenkins executor workspace) is "
                    "preserved between stages."
                ),
                line=base.line,
                col=base.col,
                suggestion="Split into multiple jobs only with explicit needs/ and artifact passing.",
            )
        )
    if pipeline.has_agent_any:
        span = pipeline.agent_span or base
        out.append(
            Finding(
                code=PB_ASSUME_RUNNER,
                severity="info",
                construct="agent any",
                message=(
                    "'agent any' does not establish the required OS, installed "
                    "tools, or network access; the generated workflow assumes the "
                    "'ubuntu-latest' runner."
                ),
                line=span.line,
                col=span.col,
                suggestion="Verify the runner image provides every tool the commands need.",
            )
        )
    if pipeline.agent_label is not None:
        span = pipeline.agent_label_span or base
        label = pipeline.agent_label
        out.append(
            Finding(
                code=PB_ASSUME_RUNNER_LABEL,
                severity="info",
                construct="agent label",
                message=(
                    f"Jenkins agent label '{label}' was mapped to "
                    f"runs-on: [self-hosted, {label}]. This assumes a "
                    f"self-hosted GitHub Actions runner with label '{label}' "
                    "exists and provides the same OS, installed tools, network "
                    "access, permissions, and workspace behavior as the Jenkins "
                    "agent. Jenkins label expressions, variables, and stage-level "
                    "agents are not mapped."
                ),
                line=span.line,
                col=span.col,
                suggestion=(
                    "Verify a self-hosted runner with this label exists and "
                    "matches the Jenkins agent before enabling the workflow."
                ),
            )
        )
    for stage in pipeline.stages:
        sub_agents: list[tuple[Stage, str]] = [
            (branch, f"Parallel branch '{branch.name}' in stage '{stage.name}'")
            for branch in stage.branches
        ]
        if stage.is_matrix and (stage.has_agent_any or stage.agent_label is not None):
            sub_agents.append((stage, f"Matrix stage '{stage.name}'"))
        for target, desc in sub_agents:
            if target.has_agent_any:
                span = target.agent_span or target.span
                out.append(
                    Finding(
                        code=PB_ASSUME_RUNNER,
                        severity="info",
                        construct="agent any",
                        message=(
                            f"{desc} uses 'agent any', which assumes the 'ubuntu-latest' runner."
                        ),
                        line=span.line,
                        col=span.col,
                        suggestion="Verify the runner image provides every tool the commands need.",
                    )
                )
            if target.agent_label is not None:
                span = target.agent_label_span or target.span
                label = target.agent_label
                out.append(
                    Finding(
                        code=PB_ASSUME_RUNNER_LABEL,
                        severity="info",
                        construct="agent label",
                        message=(
                            f"Jenkins agent label '{label}' on {desc[0].lower()}{desc[1:]} was mapped to "
                            f"runs-on: [self-hosted, {label}]. This assumes a "
                            f"self-hosted GitHub Actions runner with label '{label}' "
                            "exists and provides the required OS, tools, and workspace behavior."
                        ),
                        line=span.line,
                        col=span.col,
                        suggestion=(
                            "Verify a self-hosted runner with this label exists and "
                            "matches the Jenkins agent before enabling the workflow."
                        ),
                    )
                )
    return out


def _iter_stages_for_scan(pipeline: Pipeline) -> list[tuple[Stage, str]]:
    items: list[tuple[Stage, str]] = []
    for stage in pipeline.stages:
        items.append((stage, f"stage '{stage.name}' environment"))
        for branch in stage.branches:
            items.append((branch, f"parallel branch '{branch.name}' environment"))
        if stage.matrix is not None:
            for inner in stage.matrix.stages:
                items.append((inner, f"matrix inner stage '{inner.name}' environment"))
    return items


def _scan_translated(pipeline: Pipeline) -> list[Finding]:
    """Scan translated text for Jenkins variables and GitHub expressions."""
    findings: list[Finding] = []
    if models_implicit_checkout(pipeline):
        first = pipeline.stages[0]
        findings.append(
            Finding(
                code=PB_ASSUME_CHECKOUT,
                severity="info",
                construct="default SCM checkout (implicit)",
                message=(
                    "Jenkins checks out source from SCM before the first stage "
                    "(default checkout). An implicit 'Checkout source (implicit)' "
                    "step was inserted before the first translated step, in "
                    "addition to any explicit 'checkout scm' steps (Jenkins "
                    "performs both; checkouts are not deduplicated). This "
                    "assumes the workflow runs in the migrated source repository."
                ),
                line=first.span.line,
                col=first.span.col,
                suggestion=(
                    "If the Jenkins job did not check out source (e.g. it only "
                    "used artifacts), remove the implicit checkout step."
                ),
            )
        )
    for stage, env_context in _iter_stages_for_scan(pipeline):
        findings.extend(_scan_github_expressions(stage.name, stage.dollar_spans, "stage name"))
        for step in stage.steps:
            if step.kind == "checkout":
                findings.append(
                    Finding(
                        code=PB_ASSUME_CHECKOUT,
                        severity="info",
                        construct="checkout scm",
                        message=(
                            "'checkout scm' is translated to the pinned "
                            "actions/checkout step; the workflow is assumed to run "
                            "in the migrated source repository."
                        ),
                        line=step.span.line,
                        col=step.span.col,
                        suggestion="Confirm the workflow's repository matches the Jenkins SCM.",
                    )
                )
                continue
            label = "sh command" if step.kind == "sh" else "echo message"
            for offset, line, col in step.dollar_spans:
                match = _JENKINS_VAR_RE.match(step.text, offset)
                if match:
                    findings.append(
                        Finding(
                            code=PB_JENV,
                            severity="warning",
                            construct=label,
                            message=(
                                f"Jenkins-specific variable '{match.group(1)}' is "
                                "referenced in shell text."
                            ),
                            line=line,
                            col=col,
                            suggestion=(
                                "Map it to a GitHub Actions equivalent "
                                "(e.g. github.run_number) or remove it, deliberately."
                            ),
                        )
                    )
            findings.extend(
                _scan_github_expressions(step.text, step.dollar_spans, label)
            )
            for arg_text, arg_spans in getattr(step, "arg_dollar_spans", ()):
                findings.extend(
                    _scan_github_expressions(arg_text, arg_spans, label)
                )
        for env_var in stage.env:
            findings.extend(_scan_env_value(env_var, env_context))
    for env_var in pipeline.env:
        findings.extend(_scan_env_value(env_var, "pipeline environment"))
    return findings


def _scan_env_value(env_var, context: str) -> list[Finding]:
    findings: list[Finding] = []
    for offset, line, col in env_var.dollar_spans:
        match = _JENKINS_VAR_RE.match(env_var.value, offset)
        if match:
            findings.append(
                Finding(
                    code=PB_JENV,
                    severity="warning",
                    construct=context,
                    message=(
                        f"Environment variable '{env_var.name}' contains a literal "
                        f"reference to Jenkins variable '{match.group(1)}'; it is "
                        "exported verbatim and will not be expanded."
                    ),
                    line=line,
                    col=col,
                    suggestion="Set the intended value explicitly in the workflow.",
                )
            )
    findings.extend(_scan_github_expressions(env_var.value, env_var.dollar_spans, context))
    return findings


def _scan_github_expressions(text: str, dollar_spans, label: str) -> list[Finding]:
    findings: list[Finding] = []
    for offset, line, col in dollar_spans:
        if text.startswith(_GH_EXPR, offset):
            findings.append(
                Finding(
                    code=PB_GHEXPR,
                    severity="warning",
                    construct=label,
                    message=(
                        "Source text contains GitHub expression syntax '${{ ... }}'. "
                        "It is escaped in the generated workflow so GitHub Actions "
                        "does not evaluate Jenkins source text unintentionally."
                    ),
                    line=line,
                    col=col,
                    suggestion="If the expression is intended, rewrite it against the github context deliberately.",
                )
            )
    return findings


def _dedupe(findings: list[Finding]) -> list[Finding]:
    seen: set[tuple] = set()
    out: list[Finding] = []
    for f in findings:
        key = (f.code, f.line, f.col, f.message, f.source_path, f.call_chain)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out
