"""Findings: stable codes, severities, and the registry."""

from __future__ import annotations

from dataclasses import dataclass

SEVERITY_BLOCKER = "blocker"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

# Stable finding codes. Never renumber or rename: they appear in reports
# and JSON consumed by other tooling.
PB_SCRIPT = "PB-SCRIPT"
PB_LIB = "PB-LIB"
PB_LIB_CALL = "PB-LIB-CALL"
PB_LIB_MAP_UNUSED = "PB-LIB-MAP-UNUSED"
PB_CRED = "PB-CRED"
PB_CRED_MAP = "PB-CRED-MAP"
PB_CRED_SETUP = "PB-CRED-SETUP"
PB_CRED_MAP_UNUSED = "PB-CRED-MAP-UNUSED"
PB_ASSUME_CREDENTIALS = "PB-ASSUME-CREDENTIALS"
PB_PARALLEL = "PB-PARALLEL"
PB_PARALLEL_FAILFAST = "PB-PARALLEL-FAILFAST"
PB_MATRIX = "PB-MATRIX"
PB_MATRIX_LIMIT = "PB-MATRIX-LIMIT"
PB_AGENT = "PB-AGENT"
PB_TOOLS = "PB-TOOLS"
PB_WHEN = "PB-WHEN"
PB_PARAM = "PB-PARAM"
PB_TRIGGER = "PB-TRIGGER"
PB_INPUT = "PB-INPUT"
PB_POST = "PB-POST"
PB_INTERP = "PB-INTERP"
PB_ENVVAL = "PB-ENVVAL"
PB_SYNTAX = "PB-SYNTAX"
PB_JENV = "PB-JENV"
PB_GHEXPR = "PB-GHEXPR"
PB_SHELLCHECK = "PB-SHELLCHECK"
PB_ASSUME_RUNNER = "PB-ASSUME-RUNNER"
PB_ASSUME_RUNNER_LABEL = "PB-ASSUME-RUNNER-LABEL"
PB_ASSUME_WORKSPACE_ISOLATION = "PB-ASSUME-WORKSPACE-ISOLATION"
PB_ASSUME_CHECKOUT = "PB-ASSUME-CHECKOUT"
PB_ASSUME_LIBRARY = "PB-ASSUME-LIBRARY"
PB_ASSUME_SHELL = "PB-ASSUME-SHELL"
PB_TRIGGER_MANUAL = "PB-TRIGGER-MANUAL"
PB_SINGLE_JOB = "PB-SINGLE-JOB"
PB_GROOVY_IMPORT = "PB-GROOVY-IMPORT"
PB_GROOVY_PRELUDE = "PB-GROOVY-PRELUDE"
PB_GROOVY_POSTLUDE = "PB-GROOVY-POSTLUDE"
PB_WORKSPACE_TRANSFER = "PB-WORKSPACE-TRANSFER"
PB_WORKSPACE_CONTRACT_UNUSED = "PB-WORKSPACE-CONTRACT-UNUSED"
PB_ASSUME_ARTIFACT_STASH = "PB-ASSUME-ARTIFACT-STASH"
PB_STASH_MISSING = "PB-STASH-MISSING"
PB_STASH_AMBIGUOUS = "PB-STASH-AMBIGUOUS"
PB_STASH_CONDITIONAL = "PB-STASH-CONDITIONAL"

REGISTRY: dict[str, tuple[str, str]] = {
    PB_ASSUME_ARTIFACT_STASH: (SEVERITY_INFO, "Stash transported as a retained GitHub Actions artifact"),
    PB_SCRIPT: (SEVERITY_BLOCKER, "Scripted pipeline syntax or script block"),
    PB_LIB: (SEVERITY_BLOCKER, "Shared library usage"),
    PB_LIB_CALL: (SEVERITY_BLOCKER, "Shared library call or definition error"),
    PB_LIB_MAP_UNUSED: (SEVERITY_INFO, "Library map entry is not declared"),
    PB_CRED: (SEVERITY_BLOCKER, "Credentials or credential bindings"),
    PB_CRED_MAP: (SEVERITY_BLOCKER, "Credential ID has no valid explicit secret mapping"),
    PB_CRED_SETUP: (SEVERITY_BLOCKER, "Mapped secrets have not been acknowledged"),
    PB_CRED_MAP_UNUSED: (SEVERITY_INFO, "Credential map entry is not referenced"),
    PB_ASSUME_CREDENTIALS: (SEVERITY_INFO, "User acknowledged mapped secrets; values were not verified"),
    PB_PARALLEL: (SEVERITY_BLOCKER, "Parallel execution"),
    PB_PARALLEL_FAILFAST: (SEVERITY_BLOCKER, "Parallel fail-fast policy"),
    PB_MATRIX: (SEVERITY_BLOCKER, "Matrix execution"),
    PB_MATRIX_LIMIT: (SEVERITY_BLOCKER, "Matrix expansion exceeds limit or produces zero cells"),
    PB_AGENT: (SEVERITY_BLOCKER, "Unsupported agent declaration"),
    PB_TOOLS: (SEVERITY_BLOCKER, "Tools declaration"),
    PB_WHEN: (SEVERITY_BLOCKER, "Stage conditions (when)"),
    PB_PARAM: (SEVERITY_BLOCKER, "Parameters directive"),
    PB_TRIGGER: (SEVERITY_BLOCKER, "Triggers directive"),
    PB_INPUT: (SEVERITY_BLOCKER, "Input approval gate"),
    PB_POST: (SEVERITY_BLOCKER, "Post actions"),
    PB_INTERP: (SEVERITY_BLOCKER, "Groovy interpolation or dynamic expression"),
    PB_ENVVAL: (SEVERITY_BLOCKER, "Non-literal environment value"),
    PB_SYNTAX: (SEVERITY_BLOCKER, "Unknown or unsupported syntax"),
    PB_JENV: (SEVERITY_WARNING, "Jenkins-specific variable reference in shell text"),
    PB_GHEXPR: (SEVERITY_WARNING, "GitHub expression syntax in source literal"),
    PB_SHELLCHECK: (SEVERITY_WARNING, "shellcheck note about the migrated shell script"),
    PB_ASSUME_RUNNER: (SEVERITY_INFO, "Runner assumed ubuntu-latest"),
    PB_ASSUME_RUNNER_LABEL: (SEVERITY_INFO, "Jenkins agent label mapped to a self-hosted runner label"),
    PB_ASSUME_CHECKOUT: (SEVERITY_INFO, "checkout scm assumed to run in the migrated repository"),
    PB_ASSUME_LIBRARY: (SEVERITY_INFO, "Local directory used as shared library without Jenkins resolution"),
    PB_ASSUME_SHELL: (SEVERITY_INFO, "Shell and execution-environment differences"),
    PB_TRIGGER_MANUAL: (SEVERITY_INFO, "Workflow triggers on workflow_dispatch only"),
    PB_SINGLE_JOB: (SEVERITY_INFO, "Sequential stages kept in one job to preserve workspace state"),
    PB_GROOVY_IMPORT: (SEVERITY_INFO, "Ordinary Groovy import statement before the pipeline block"),
    PB_GROOVY_PRELUDE: (SEVERITY_BLOCKER, "Executable Groovy before the pipeline block"),
    PB_GROOVY_POSTLUDE: (SEVERITY_BLOCKER, "Executable Groovy after the pipeline block"),
    PB_ASSUME_WORKSPACE_ISOLATION: (
        SEVERITY_INFO,
        "Workspace isolation acknowledged via --workspace-contract",
    ),
    PB_WORKSPACE_TRANSFER: (
        SEVERITY_BLOCKER,
        "Multi-job workspace isolation or cross-job transfer blocker",
    ),
    PB_WORKSPACE_CONTRACT_UNUSED: (
        SEVERITY_INFO,
        "Workspace contract entry does not match any generated job",
    ),
    PB_STASH_MISSING: (
        SEVERITY_BLOCKER,
        "Unstash references a missing or non-dominating stash producer",
    ),
    PB_STASH_AMBIGUOUS: (
        SEVERITY_BLOCKER,
        "Duplicate stash name produced across stages or jobs",
    ),
    PB_STASH_CONDITIONAL: (
        SEVERITY_BLOCKER,
        "Unstash depends on a conditional stash producer",
    ),
}

ALL_CODES = frozenset(REGISTRY)


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    construct: str
    message: str
    line: int
    col: int
    suggestion: str
    source_path: str | None = None
    call_chain: tuple[str, ...] = ()

    @property
    def is_blocker(self) -> bool:
        return self.severity == SEVERITY_BLOCKER
