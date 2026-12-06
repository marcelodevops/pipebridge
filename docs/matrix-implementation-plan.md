# Declarative Matrix Implementation Plan (Increment 3)

> **Status:** Planning-only specification for Increment 3 of [`docs/parallel-matrix-migration-design.md`](parallel-matrix-migration-design.md).
> **Baseline:** `origin/main` at commit `8074f8c73e4701261412e506816180d5ed93abbd` (`v0.6.0`).
> **Scope:** Bounded implementation plan, design-vs-code reconciliation, slice breakdown, sanitized fixtures, and acceptance test catalog. No translator code is changed in this plan.

---

## 1. Design-vs-Code Reconciliation

Before implementing Increment 3, the merged design in [`docs/parallel-matrix-migration-design.md`](parallel-matrix-migration-design.md) must be reconciled with the current codebase (`v0.6.0`).

| Area | Design Doc (`parallel-matrix-migration-design.md`) | Current Codebase (`origin/main` @ `8074f8c`) | Resolution for Increment 3 |
| --- | --- | --- | --- |
| **Per-cell `PIPEBRIDGE_STASH_ROOT`** | §4.5 item 5 specifies `-${{ strategy.job-index }}` on matrix jobs (`pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}-${{ strategy.job-index }}`). | [`workflow.py`](../src/pipebridge/workflow.py#L252-L254) hardcodes `_MULTI_JOB_STASH_ROOT_EXPR` without `-${{ strategy.job-index }}` and uses it for all multi-job steps (lines 611, 625, 692, 707). | Replace direct use of `_MULTI_JOB_STASH_ROOT_EXPR` with `_stash_root_expr(job: JobNode)`: keep the exact current expression for `job.kind != "matrix"` (byte-identical for sequential/parallel) and append `-${{ strategy.job-index }}` when `job.kind == "matrix"`. |
| **`PB-MATRIX-LIMIT` finding code** | §4.8 specifies `PB-MATRIX-LIMIT` (severity `blocker`) for raw expansion `> 4096` or surviving cells outside `1..256`. | [`findings.py`](../src/pipebridge/findings.py#L24-L68) defines `PB_MATRIX`, `PB_PARALLEL`, `PB_PARALLEL_FAILFAST`, `PB_STASH_MISSING`, `PB_STASH_AMBIGUOUS`, `PB_WORKSPACE_TRANSFER`, `PB_WORKSPACE_CONTRACT_UNUSED`, `PB_ASSUME_WORKSPACE_ISOLATION`, `PB_ASSUME_ARTIFACT_STASH`; `PB_MATRIX_LIMIT` is not yet registered. | Register `PB_MATRIX_LIMIT = "PB-MATRIX-LIMIT"` in `REGISTRY` as `(SEVERITY_BLOCKER, "Matrix expansion exceeds limit or produces zero cells")` in Slice 1. |
| **`JobNode.matrix` & graph lowering** | §4.1 lowers each `matrix` stage to one `JobNode(kind="matrix")` and advances `frontier = [matrix_job.id]`. | [`model.py`](../src/pipebridge/model.py#L147-L152) already defines `kind: Literal["sequential", "parallel-branch", "matrix"]` and `matrix: object \| None = None`, and `build_job_graph()` checks `not (pipeline.has_parallel or pipeline.has_matrix)`, but `build_job_graph()` only branches on `stage.is_parallel` and falls through to `seq_buffer` for `matrix`. | Replace `matrix: object \| None` with typed `MatrixSpec \| None` on `JobNode` (and `Stage`). In `build_job_graph()`, handle `stage.is_matrix and stage.matrix is not None`: flush `seq_buffer`, allocate `job.id`, lower to `JobNode(kind="matrix")`, and set `frontier = [job_id]`. |
| **Workspace contract vs. cell identity** | §4.4 keys `.workspace-contract.json` (`schema_version: 1`) `jobs:` by `job.id`; §4.8 assigns deterministic `cell_id`s per surviving coordinate tuple. | [`workspace.py`](../src/pipebridge/workspace.py#L91-L150) validates `schema_version: 1` `jobs` keys against `_JOB_ID_RE` (`^[a-z][a-z0-9-]{0,47}$`) and builds expected contracts from `job.cross_job_stashes_produced` / `job.cross_job_stashes_consumed`. | Keep `.workspace-contract.json` `schema_version: 1` keyed strictly by `JobNode.id` (unchanged). Record `cell_id`, `coordinates`, and `cell_count` in `report.json` (and `MatrixSpec`), never as `jobs:` keys in `.workspace-contract.json`. |
| **Matrix stash producer blocking** | §4.5 item 3.2 blocks any downstream job outside a matrix that unstashes a stash produced inside the matrix (`PB-STASH-AMBIGUOUS`). | [`stash.py`](../src/pipebridge/stash.py#L206-L305) checks duplicate producers and ancestor reachability (`ancestors[job.id]`), but does not check `producer_job.kind == "matrix"`. | In `validate_graph_stashes()`, if `producer[0].kind == "matrix"` and `producer[0].id != job.id`, emit `PB_STASH_AMBIGUOUS` and block the consuming stage. Same-cell `stash` -> `unstash` remains valid as a local stash; upstream non-matrix `stash` -> matrix `unstash` remains valid as artifact fan-out. |
| **Version & commit references in design doc** | Design doc lines 25, 1444, 1610 reference `3b4aaf0` and `0.5.0` from pre-v0.6.0 drafting. | Current `origin/main` is `v0.6.0` (`8074f8c`). | Treat `v0.6.0` (`8074f8c`) as the authoritative baseline; no functional impact. |

---

## 2. Bounded Matrix Specification

All translator behavior below reuses Pipebridge's existing lexer/parser (`parser.py`), `JobGraph` (`model.py`), `validate_graph_stashes` (`stash.py`), `WorkspaceContract` (`workspace.py`), and YAML renderer (`workflow.py`). No second parser, graph builder, or artifact transport is introduced.

### 2.1 Accepted Declarative Grammar & Literal Constraints

A `stage('...')` may contain `matrix { ... }` as its execution body (mutually exclusive with `steps`, `parallel`, or nested `stages`; combining them emits `PB-SYNTAX` and blocks the stage):

```groovy
stage('Cross-Matrix') {
    agent any                    // optional: any | { label '...' } (never interpolated)
    failFast false               // optional: literal true or false (default false)
    environment { ... }          // optional: literal KEY = 'value' pairs
    matrix {
        axes {
            axis {
                name 'OS'
                values 'ubuntu-latest', 'macos-latest'
            }
        }
        excludes {               // optional
            exclude {
                axis {
                    name 'OS'
                    values 'macos-latest'
                }
            }
        }
        stages {
            stage('Test Cell') {
                environment { ... } // optional
                steps { ... }
            }
        }
    }
}
```

Validation rules:
1. **Required sections**: `matrix { ... }` must contain at least one `axes` block (non-empty `axis` list) and one `stages` block (at least one inner `stage`). `excludes` is optional. Duplicate `axes`, `excludes`, or `stages` sections inside the same `matrix` block are rejected with `PB-SYNTAX`.
2. **Forbidden matrix sub-sections**:
   - `agent`, `when`, `input`, `options`, `tools`, or `post` directly inside `matrix { ... }` -> rejected with `PB-AGENT`, `PB-WHEN`, `PB-INPUT`, `PB-SYNTAX`, `PB-TOOLS`, `PB-POST` respectively.
   - `notValues` inside `axis { ... }` -> rejected with `PB-MATRIX`.
   - `agent`, `parallel`, `matrix`, or `stages` inside an inner `matrix { stages { stage(...) { ... } } }` -> rejected with `PB-AGENT`, `PB-PARALLEL`, `PB-MATRIX`, or `PB-SYNTAX`.
3. **Axis naming**:
   - Must be a literal string matching `^[A-Za-z_][A-Za-z0-9_]{0,63}$`; otherwise `PB-MATRIX` (or `PB-INTERP` + `PB-MATRIX` if interpolated).
   - Must not start with reserved prefixes `GITHUB_` or `RUNNER_` (case-insensitive) and must not equal `PIPEBRIDGE_STASH_ROOT` or start with `PIPEBRIDGE_` (case-insensitive) -> `PB-MATRIX`.
   - Must not collide (case-insensitively) with GitHub Actions `strategy.matrix` reserved keywords: `{"include", "exclude", "matrix", "strategy", "env", "job", "steps", "runner", "needs", "inputs", "secrets", "github"}` -> `PB-MATRIX`.
   - Axis names within the same `matrix` must be unique case-insensitively (`name.casefold()`) -> `PB-MATRIX`.
4. **Axis values**:
   - Must be one or more non-empty literal strings (single-quoted or non-interpolated double-quoted/multiline strings). Interpolated strings emit `PB-INTERP` + `PB-MATRIX`. Non-string literals (booleans, numbers without quotes, lists, expressions) emit `PB-MATRIX`.
   - Values containing `\r` or `\n` are rejected with `PB-MATRIX` (avoiding multi-line YAML/env ambiguity).
   - Duplicate values within the same `axis` (exact string equality) are rejected with `PB-MATRIX`.
5. **`excludes` validation**:
   - Each `exclude { ... }` block must contain one or more `axis { name '<A>'; values ... }` clauses.
   - `<A>` must reference a declared axis in `axes` (exact match) -> otherwise `PB-MATRIX`.
   - An axis `<A>` may appear at most once inside a single `exclude { ... }` block -> otherwise `PB-MATRIX`.
   - Each value in `exclude` must be a literal string declared in `<A>`'s `values` list -> otherwise `PB-MATRIX`.

### 2.2 Surviving Coordinate Calculation & Expansion Caps (`4096` and `1–256`)

1. **Raw Cartesian product cap (`4096`)**:
   - Compute `raw_count = product(len(axis.values) for axis in axes)`.
   - Check `raw_count > 4096` **before** materializing the Cartesian product. If `raw_count > 4096`, emit `PB-MATRIX-LIMIT` (blocker), mark the stage blocked, and do not enumerate tuples.
2. **Exact surviving coordinate calculation**:
   - Enumerate coordinate tuples in declared axis order and declared value order (deterministic).
   - Each `exclude` block matches a tuple `coord` iff for **every** `(axis_name, excluded_vals)` clause in that `exclude` block, `coord[axis_name] in excluded_vals` (conjunction across clauses within an `exclude`, disjunction of values within a clause).
   - A tuple is excluded iff **any** `exclude` block matches it (union across `exclude` blocks).
3. **Surviving cell bounds (`1–256`)**:
   - GitHub Actions enforces a hard maximum of **256 jobs** per `strategy.matrix` in a workflow run ([GitHub Actions limits / `strategy.matrix`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idstrategymatrix)).
   - If `len(surviving_cells) == 0` (all combinations excluded) or `len(surviving_cells) > 256`, emit `PB-MATRIX-LIMIT` (blocker) and mark the stage blocked.
4. **Exact lowering of partial and multi-value exclusions to YAML**:
   - GitHub Actions `strategy.matrix.exclude` accepts partial key mappings (any subset of matrix axes), where each key maps to a **single scalar string** (not a YAML list) ([GitHub Actions — `strategy.matrix.exclude`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idstrategymatrixexclude)).
   - **Partial exclusions**: If a Jenkins `exclude { ... }` block specifies only a subset of declared axes (for example omitting `ARCH` in an `(OS, NODE_VERSION, ARCH)` matrix), the omitted axes remain omitted in the emitted YAML `exclude:` mapping so GitHub Actions excludes all combinations matching the specified keys.
   - **Multi-value exclusions**: If a Jenkins `exclude` block contains one or more `axis` clauses with multiple values (for example `OS: ['macos-latest', 'windows-latest']` and `NODE_VERSION: ['18', '20']`), Pipebridge expands that `exclude` block via Cartesian product across its clause `values` (in declared axis order, then declared clause value order) into flat single-value YAML `exclude:` objects (here, 4 entries: `macos-latest/18`, `macos-latest/20`, `windows-latest/18`, `windows-latest/20`).
   - **Deduplication & ordering**: Lowered YAML `exclude:` entries are deduplicated across `exclude` blocks while preserving first-seen deterministic order. Every value is emitted as a quoted YAML string via `_yaml_scalar(escape_github_expressions(val))`. Because each clause's values are a subset of that axis's declared values and total raw matrix expansion is capped at `4096`, expanded `exclude` entries are strictly bounded.

### 2.3 String-Preserving YAML Output

- Every axis value and exclude value is rendered as a quoted YAML scalar via `_yaml_scalar(escape_github_expressions(val))` (never unquoted).
- Values such as `"3.10"`, `"18"`, `"true"`, `"false"`, `"null"`, `"on"`, `"off"` remain YAML strings in `strategy.matrix.<AXIS>` and `strategy.matrix.exclude[*].<AXIS>`, preventing YAML 1.1/1.2 type coercion (`3.10 -> 3.1`, `true -> True`, `null -> None`).
- Note on `${{ ... }}` in literal axis values: `escape_github_expressions(val)` prevents accidental GitHub expression injection if a literal string happens to contain `${{ ... }}` (consistent with `PB-GHEXPR` warning).

### 2.4 Explicit `strategy.fail-fast` Behavior

- GitHub Actions defaults `jobs.<job_id>.strategy.fail-fast` to `true`, whereas Jenkins Declarative `matrix` defaults `failFast` to `false`.
- Pipebridge **always** emits `fail-fast:` explicitly under `strategy:`:
  - `failFast` omitted or `failFast false` -> `fail-fast: false`.
  - `failFast true` -> `fail-fast: true` (supported for homogeneous `matrix` jobs because GitHub Actions natively cancels sibling matrix cells).
  - Non-boolean or interpolated `failFast <expr>` -> `PB-INTERP` / `PB-SYNTAX` blocker.

### 2.5 Runner Selection Independence

- `runs-on:` for a `matrix` `JobNode` is computed identically to a `parallel-branch` via `_branch_runs_on(stage, pipeline)`:
  1. Enclosing `stage.agent_label` -> `["self-hosted", stage.agent_label]` (`PB-ASSUME-RUNNER-LABEL` info).
  2. Enclosing `stage.has_agent_any` -> `"ubuntu-latest"` (`PB-ASSUME-RUNNER` info).
  3. Otherwise inherit `pipeline` agent (`_pipeline_runs_on(pipeline)`).
- Matrix axis names (`OS`, `PLATFORM`, `RUNNER`) and axis values (`ubuntu-latest`, `macos-latest`) **never** affect `runs-on:`. Pipebridge never emits `runs-on: ${{ matrix.* }}`.
- Any `agent` directive inside an inner stage of `matrix { stages { ... } }` is rejected with `PB-AGENT`.

### 2.6 Environment Precedence & Collision Rules

Ordered precedence from lowest (1) to highest (5):

| Scope | Source | Lowered Location | Escaping |
| --- | --- | --- | --- |
| **1** | `pipeline { environment { ... } }` | `jobs.<job_id>.env:` | `_yaml_scalar(escape_github_expressions(v))` |
| **2** | Enclosing `stage('M') { environment { ... } }` | `jobs.<job_id>.env:` (overrides Scope 1) | `_yaml_scalar(escape_github_expressions(v))` |
| **3** | Matrix axis `A` | `jobs.<job_id>.env:` as `A: ${{ matrix.A }}` | Trusted expression `${{ matrix.A }}` |
| **4** | Inner `matrix { stages { stage(...) { environment { ... } } } }` | `jobs.<job_id>.steps[*].env:` (overrides job `env:`) | `_yaml_scalar(escape_github_expressions(v))` |
| **5** | Step-scoped `withCredentials` bindings | `jobs.<job_id>.steps[*].env:` (`${{ secrets.* }}`) | Secret expression mapping |

Collision & credential binding rules:
- If any matrix axis name `A` (Scope 3) collides case-insensitively (`A.casefold()`) with any variable in Scope 1 (`pipeline.env`), Scope 2 (enclosing `stage.env`), or Scope 4 (any inner matrix `stage.env`), emit `PB-MATRIX` (blocker) so an `environment` entry never silently shadows a matrix coordinate.
- **Credential-variable collisions against matrix axes**: Every `withCredentials` binding `variable` inside any inner matrix stage must also be checked case-insensitively (`var.casefold()`) against all matrix axis names. Any collision emits `PB-MATRIX` (blocker) and blocks the inner stage, preventing step-level secret `env:` (Scope 5) from silently overwriting `${{ matrix.A }}` (and `_credential_env_lines` in `workflow.py` retains a defense-in-depth check).
- **Non-string credential bindings remain blocked**: Inside matrix inner stages (as in sequential and parallel stages), only supported `string(credentialsId: '...', variable: '...')` bindings with valid `--credential-map` and `--secrets-ready` are permitted. All non-string bindings (`usernamePassword`, `file`, `sshUserPrivateKey`, etc.) remain blocked with `PB-CRED` (`severity: blocker`).

### 2.7 Workspace Contract & Matrix Job / Cell Identity

- **Workspace contract (`schema_version: 1`)**:
  - Any pipeline with `has_matrix == True` has `job_graph.is_legacy_sequential == False`, so `--workspace-contract` is required (`PB-WORKSPACE-TRANSFER` blocker if omitted; `PB-ASSUME-WORKSPACE-ISOLATION` info if satisfied).
  - The matrix stage lowers to a single `JobNode(kind="matrix")` with deterministic `job.id` allocated via `slugify_job_id(stage.name)` + `_allocate_job_id()`.
  - `.workspace-contract.json` `jobs:` contains one entry keyed by `job.id` (`produces_stashes: []`, `consumes_stashes: [...]`).
- **Deterministic cell identity (`assign_cell_ids`)**:
  - For each surviving cell, canonicalize its coordinate dict with `json.dumps(coords, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` and compute `sha256` hex digest `H`.
  - Start with prefix length `k = 12`: `cell_id = f"{job.id}-cell-{H[:k]}"` (or `f"cell-{H[:k]}"`; normalized to `cell-<hex>`).
  - If any two distinct surviving cells share the same candidate ID or `H[:k]`, extend `k` in steps of 4 (`12 -> 16 -> ... -> 64`).
  - If a collision still exists at `k = 64` (e.g., forced-collision unit test with stubbed digest), preserve canonical sorted order and append `-2`, `-3`, ...
  - Cell IDs and coordinates are recorded in `report.json` (`jobs[*].matrix_cells`) for auditability.

### 2.8 Stash Fan-Out, Same-Cell Local Stashes, and Blocked Fan-In

- **Upstream -> Matrix fan-out (allowed)**: An unblocked upstream non-matrix ancestor job `J_p` produces `stash 'X'`, and the `matrix` job consumes `unstash 'X'`. `J_p` uploads one validated `.tar.gz` artifact (`pb-stash-<slug>-<hash>`); every surviving cell downloads and restores it via `actions/download-artifact` + `pipebridge_unstash.py --archive`.
- **Same-cell local stash (allowed)**: An inner stage of the `matrix` job executes `stash 'Y'` and a later inner stage of the same `matrix` job executes `unstash 'Y'`, with no consumer outside the matrix. Lowered to local Python copy helpers under that cell's `PIPEBRIDGE_STASH_ROOT`.
- **Matrix -> Downstream fan-in (blocked)**: Any `unstash 'Y'` in a job outside the matrix referencing a `stash 'Y'` produced inside a `matrix` job emits `PB-STASH-AMBIGUOUS` (blocker) and blocks the consuming stage, because multiple cells cannot unambiguously publish a single non-matrix stash name.

### 2.9 Run / Attempt / Job / Cell Temporary-Storage Isolation & Cleanup

- For `job.kind == "matrix"`, `_stash_root_expr(job)` returns:
  `"${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}-${{ strategy.job-index }}"`
- Used in:
  - `actions/download-artifact` `path: <root>/unstash-archive/<name>`
  - `PIPEBRIDGE_STASH_ROOT` on `stash` / `unstash` steps
  - Final `Remove pipebridge stash` step (`if: always()`, `continue-on-error: true`)
- Ensures concurrent or sequential matrix cells sharing a self-hosted runner never read stale or sibling-cell local stashes or archives.

### 2.10 Graph-Wide Disabled Jobs & Byte-Identical Unaffected Outputs

- **Graph-wide disable**: Whenever `blockers` is non-empty anywhere in the pipeline/graph/contract, **every** job in `job_graph.jobs` (sequential, parallel-branch, and matrix) emits literal `if: false` so no partial multi-job workflow can execute.
- **Byte-identical unaffected outputs**: Pipelines with `not pipeline.has_matrix` (both legacy sequential and existing `parallel` multi-job pipelines) traverse unchanged `is_legacy_sequential`, `_stash_root_expr(job)` (no `-${{ strategy.job-index }}`), and `workflow.py` paths, producing byte-identical `workflow.yml` and `scripts/`.

---

## 3. Independently Reviewable Implementation Slices

Each slice below is scoped to a single reviewable PR/commit unit and preserves a passing test suite at every boundary.

### Slice 1: Findings, Typed Matrix Model, and Declarative Matrix Parser
- **Files**: `src/pipebridge/findings.py`, `src/pipebridge/model.py`, `src/pipebridge/parser.py`, `tests/`
- **Changes**:
  - Register `PB_MATRIX_LIMIT = "PB-MATRIX-LIMIT"` in `findings.py`.
  - Add `MatrixAxis`, `MatrixExclude`, `MatrixCell`, `MatrixSpec` dataclasses in `model.py`; replace `JobNode.matrix: object | None` with `MatrixSpec | None`; add `matrix: MatrixSpec | None = None` and `is_matrix: bool = False` on `Stage`.
  - Add `assign_cell_ids(cells, digest=None)` with `12 -> 16 -> ... -> 64` extension + `-2/-3` fallback.
  - Replace the unconditional `PB_MATRIX` rejection in `_parse_stage_body()` with `_parse_matrix_stage()`, validating literal axes, excludes (including partial and multi-value exclude validation), forbidden sections, `failFast` literal, 4096 raw cap, and 1–256 surviving cell bounds.
  - Keep a temporary Slice-1-only `PB-MATRIX` gate in `analysis.py` for valid `matrix` stages ("Matrix workflow lowering pending") until Slice 3 lands, so valid matrix inputs still exit `2` cleanly with disabled jobs while all parser diagnostics are active.
- **Required tests (in Slice 1, before enabling execution)**:
  - Literal axis parsing, deterministic surviving cell order, partial and multi-value `exclude` evaluation, and string preservation (`"3.10"`, `"true"`, `"false"`, `"null"`).
  - Expansion limits: `4097` raw combinations rejected with `PB-MATRIX-LIMIT` before full tuple materialization; `>256` raw pruned to `<=256` surviving succeeds; `257` surviving and `0` surviving rejected with `PB-MATRIX-LIMIT`.
  - Axis/exclude rejection: invalid axis regex, `GITHUB_`/`RUNNER_`/`PIPEBRIDGE_` prefixes, GitHub reserved keywords, case-insensitive duplicate axes, duplicate axis values, interpolated values (`PB-INTERP` + `PB-MATRIX`), `notValues`, unknown/duplicate axis or undeclared value in `exclude`, forbidden matrix sub-sections, and inner-stage `agent` (`PB-AGENT`).
  - `assign_cell_ids()` determinism and forced-collision stub tests (`12 -> 16 -> ... -> 64` and `-2/-3` fallback).
- **Runnable**: All existing sequential & parallel pipelines remain runnable.
- **Blocked**: All `matrix` pipelines remain blocked (parsed and validated, not yet lowered to enabled YAML).

### Slice 2: Job Graph Lowering, Env/Credential Collision Checks, and Stash/Workspace Integration
- **Files**: `src/pipebridge/model.py`, `src/pipebridge/stash.py`, `src/pipebridge/parser.py` (or `analysis.py`), `tests/`
- **Changes**:
  - Wire `stage.is_matrix and stage.matrix is not None` in `build_job_graph()` to emit `JobNode(kind="matrix", matrix=stage.matrix, stages=stage.matrix.stages, runs_on=_branch_runs_on(stage, pipeline), env=_merge_env_vars(pipeline.env, stage.env))` and update `frontier = [job_id]`.
  - Enforce case-insensitive collision checks between matrix axis names and Scope 1 (`pipeline.env`), Scope 2 (`stage.env`), Scope 4 (`inner_stage.env`), and Scope 5 (`withCredentials` `variable:` names) -> `PB-MATRIX`. Keep non-string credential bindings blocked (`PB-CRED`).
  - Update `validate_graph_stashes()` in `stash.py` to block `matrix` -> external `unstash` with `PB-STASH-AMBIGUOUS`, while permitting upstream -> `matrix` artifact fan-out and same-cell local stashes.
  - Verify `workspace.py` `build_expected_contract_dict()` and `validate_workspace_contract()` produce/validate the single `job.id` entry for the matrix job.
- **Required tests (in Slice 2, before enabling execution)**:
  - `JobGraph` lowering: `kind="matrix"`, `needs:` wiring for upstream sequential/parallel -> matrix -> downstream fan-in, `runs_on` independence from `OS`/`PLATFORM` axis names/values, and enclosing stage `agent { label '...' }` mapping.
  - Environment & credential collision tests: case-insensitive collision of axis name with `pipeline.env`, enclosing `stage.env`, inner `stage.env`, and `withCredentials` `string` binding `variable:` -> `PB-MATRIX`; non-string credential bindings (`usernamePassword`, `file`, `sshUserPrivateKey`) inside matrix inner stages remain blocked with `PB-CRED`.
  - Stash & workspace-contract tests: upstream non-matrix `stash` -> matrix `unstash` allowed as cross-job transfer; same-cell local `stash`/`unstash` allowed; matrix `stash` -> downstream `unstash` blocked with `PB-STASH-AMBIGUOUS`; missing `--workspace-contract` emits `PB-WORKSPACE-TRANSFER`; expected contract uses single `job.id` key.
- **Runnable**: Sequential and parallel pipelines; workspace-contract generation for matrix pipelines (`pipebridge convert` produces expected contract structure in report).
- **Blocked**: Matrix workflow execution remains disabled until Slice 3 removes the temporary Slice-1 `PB-MATRIX` gate and emits `strategy.matrix`.

### Slice 3: Workflow YAML Lowering, Per-Cell Isolation, and Execution Gate Removal
- **Files**: `src/pipebridge/workflow.py`, `src/pipebridge/analysis.py` (remove temporary Slice-1 gate only after all Slice 3 tests below are in place), `tests/`
- **Changes**:
  - Render `strategy:` (`fail-fast: true|false`, `matrix:` with string-preserving scalars and expanded/deduplicated `exclude:` for partial and multi-value exclusions) on `job.kind == "matrix"`.
  - Emit `A: ${{ matrix.A }}` in `jobs.<job_id>.env:` after Scope 1/2 `env` vars.
  - Introduce `_stash_root_expr(job: JobNode)` appending `-${{ strategy.job-index }}` when `job.kind == "matrix"` across `PIPEBRIDGE_STASH_ROOT`, `download-artifact` `path:`, and the `always()` cleanup step.
  - Ensure graph-wide `if: false` applies to all jobs (including `matrix`) whenever any blocker exists.
- **Required tests (in Slice 3, required before removing the `PB-MATRIX` gate)**:
  - **YAML lowering & failure-propagation**: `strategy.fail-fast: false` (default & explicit `failFast false`) and `strategy.fail-fast: true` (`failFast true`), non-boolean/interpolated `failFast` blocker, quoted string scalars (`"3.10"`, `"true"`, `"null"`), partial and multi-value `exclude:` expansion & deduplication, `runs-on` independence, 5-tier `env:` precedence, and graph-wide `if: false` on every job when any blocker exists anywhere in the pipeline or workspace contract.
  - **Artifact-isolation & stash execution**: Controlled local execution of emitted `pipebridge_stash.py` / `pipebridge_unstash.py` commands across separate cell temp roots (`-${{ strategy.job-index }}` simulated with distinct `strategy.job-index` values), verifying upstream archive fan-out into matrix cells, same-cell local `stash`/`unstash` isolation between concurrent cells, and `always()` cleanup scoping.
  - **Helper & credential integration**: Supported `string` `withCredentials` bindings (with `--credential-map` and `--secrets-ready`), blocked non-string bindings (`PB-CRED`), credential-variable vs. matrix-axis collision (`PB-MATRIX`), and mapped local shared-library helper calls inside inner matrix stages.
  - **Full `actionlint` & byte-identity**: `actionlint` validation on every generated enabled and disabled matrix workflow in Slice 3, plus byte-identical output checks for existing sequential and `parallel` goldens.
- **Runnable**: Valid declarative `matrix` pipelines (with matching `--workspace-contract`) now convert at exit `0` to `actionlint`-clean GitHub Actions workflows, including `excludes`, `failFast true/false`, upstream artifact fan-out, same-cell local stashes, and supported `string` `withCredentials` / shared-library helper calls inside inner matrix stages.
- **Blocked**: Dynamic/interpolated axes, `notValues`, inner-stage `agent`, nested `parallel`/`matrix`/`stages`, `>4096` raw / `0` or `>256` surviving cells, axis/env/credential collisions, non-string credential bindings, matrix-produced cross-job stashes, and missing workspace contracts.

### Slice 4: Reporting Metadata (`report.json` & `migration-report.md`)
- **Files**: `src/pipebridge/reporting.py`, `tests/`
- **Changes**:
  - Add `matrix_cells` (`cell_id`, `coordinates`) and `cell_count` for `kind == "matrix"` jobs in `report.json`, and summarize matrix dimensions/cell count in `migration-report.md`.
- **Required tests (in Slice 4)**:
  - `report.json` / `migration-report.md` assertions for `matrix_cells`, `cell_id`, and `cell_count` across multi-axis and excluded matrices.
- **Runnable**: Full reporting + matrix conversion support.
- **Blocked**: Same explicit non-goals as Slice 3.

### Slice 5: Fixture Promotion & End-to-End Regression Suite
- **Files**: `examples/parallel-matrix/`, `tests/`
- **Changes**:
  - Promote `examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile` + `matrix-two-axis.workspace-contract.json` and update `examples/parallel-matrix/README.md`.
  - Add any remaining end-to-end negative/success matrix fixtures.
- **Required tests (in Slice 5)**:
  - End-to-end CLI conversion tests for all promoted success and negative matrix fixtures, `actionlint` validation of all fixture outputs, and full regression (`pytest`, `scripts/validate-python-build-example.py`).

---

## 4. Sanitized Fixtures & Acceptance Test Catalog

### 4.1 Fixtures Under `examples/parallel-matrix/`

Added in this planning PR as **currently blocked (`PB-MATRIX`) design fixtures** until Slices 1–3 land:
- `success/matrix-two-axis.Jenkinsfile` (existing): two literal axes + `exclude`, plus companion `success/matrix-two-axis.workspace-contract.json` (planned contract shape).
- `negative/matrix-dynamic-groovy.Jenkinsfile` (existing): interpolated axis value (`PB-MATRIX` + `PB-INTERP`).
- `negative/matrix-empty-excludes.Jenkinsfile` (new): all combinations excluded -> `0` surviving cells (`PB-MATRIX-LIMIT` once Slice 1 lands; `PB-MATRIX` today).
- `negative/matrix-reserved-axis.Jenkinsfile` (new): reserved axis name `GITHUB_TOKEN` / `include` (`PB-MATRIX`).
- `negative/matrix-downstream-stash.Jenkinsfile` (new): `stash` inside `matrix` consumed by a downstream job outside the matrix (`PB-STASH-AMBIGUOUS` once Slice 2 lands; `PB-MATRIX` today).

### 4.2 Acceptance Test Catalog (For Slices 1–5)

1. **Literal axes, exclusions & surviving coordinate order**: Exact cell list and deterministic order; string preservation for `"3.10"`, `"true"`, `"false"`, `"null"`.
2. **Expansion limits**: Raw Cartesian product `4097` fails with `PB-MATRIX-LIMIT` without OOM/hanging; `256` surviving cells (even from `>256` raw via `excludes`, e.g. `<=4096` raw pruned to `256`) succeeds; `257` surviving cells and `0` surviving cells fail with `PB-MATRIX-LIMIT`.
3. **Reserved/invalid/duplicate axes & excludes**: Regex failure, `GITHUB_`/`RUNNER_`/`PIPEBRIDGE_` prefixes, GitHub reserved keywords, case-insensitive duplicate axes, unknown axis in `exclude`, duplicate axis in same `exclude`, undeclared value in `exclude`, `notValues`.
4. **Explicit `strategy.fail-fast`**: Omitted -> `fail-fast: false`; `failFast false` -> `fail-fast: false`; `failFast true` -> `fail-fast: true`; non-boolean `failFast` -> blocker.
5. **Runner independence**: `OS`/`PLATFORM` axes do not change `runs-on`; enclosing stage `agent { label 'linux-gpu' }` -> `['self-hosted', 'linux-gpu']`; inner-stage `agent` -> `PB-AGENT`.
6. **Environment precedence & collision**: 5-tier ordering verified in generated YAML; case-insensitive axis vs Scope 1/2/4 `env` collision emits `PB-MATRIX`.
7. **Stash & workspace contract**: Upstream non-matrix `stash` -> matrix `unstash` works end-to-end (`needs:`, `download-artifact`, `pipebridge_unstash.py --archive`); same-cell local `stash`/`unstash` works; matrix `stash` -> downstream `unstash` emits `PB-STASH-AMBIGUOUS`; missing `--workspace-contract` emits `PB-WORKSPACE-TRANSFER`.
8. **Forced-collision deterministic identities**: Stubbed digest returning identical hashes for `assign_cell_ids` and `assign_artifact_names` verifies `12 -> 16 -> ... -> 64` extension and `-2`/`-3` fallback.
9. **Per-cell temporary storage isolation**: Emitted matrix `PIPEBRIDGE_STASH_ROOT`, `download-artifact` `path:`, and `always()` cleanup all include `-${{ strategy.job-index }}`; non-matrix multi-job workflows remain unchanged.
10. **Graph-wide disable & byte-identity**: Any blocker disables all jobs (`if: false`); existing sequential and parallel golden workflows remain byte-identical.
11. **`actionlint` validation**: Every generated enabled/disabled matrix workflow passes `actionlint`.

---

## 5. Agreed Scope & Explicit Non-Goals

1. **Nested `parallel` / `matrix` deferred**: `matrix` inside `parallel`, `parallel` inside `matrix`, and nested `matrix` inside `matrix` remain deferred beyond Increment 3 and are rejected with `PB-MATRIX` / `PB-PARALLEL` (`severity: blocker`).
2. **`strategy.max-parallel` omitted**: `strategy.max-parallel` is omitted in Increment 3 (matrix concurrency runs unthrottled within GitHub plan limits).
