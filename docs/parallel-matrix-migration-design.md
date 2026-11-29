# Design — Declarative Parallel and Matrix Migration to GitHub Actions

> **Implementation status:** Increments 1 and 2 are implemented. Matrix (Increment 3) remains deferred. The executable Build/Parallel/Package fixture uses the existing bounded exclusion `dist/tmp/**`; illustrative partial-segment patterns (`dist/*.tmp`) below are not accepted by the bounded matcher. Local helper paths retain their existing layout for compatibility; cross-job archive staging is run/attempt/job scoped. See `examples/parallel-matrix/README.md` for current commands and validation limits.

> **Status: proposed / planning (not yet implemented).** This document specifies the
> architectural design for migrating a bounded subset of Jenkins Declarative Pipeline
> `parallel` and `matrix` stages to GitHub Actions workflows. It is based on
> `origin/main` (`3b4aaf0c444c12f6fefa75fa7b38d8397f173b28`) and establishes the
> execution graph, validated archive artifact transport, explicit operator workspace
> contract, environment scoping, static runner mapping, and matrix configuration across
> three bounded implementation increments. All new CLI flags, JSON schemas, report
> fields, and finding codes introduced by this document are labeled **proposed**.
> Accompanying synthetic fixtures are located under
> [`examples/parallel-matrix/`](../examples/parallel-matrix/).

---

## 1. Problem and Current Behavior

Declarative Jenkinsfiles use `parallel` stages to fan out heterogeneous test, lint, or
deployment branches concurrently, and use `matrix` stages to run homogeneous stage
sequences across multidimensional axis combinations with optional exclusions
([Jenkins Pipeline Syntax — Declarative Parallel and Matrix](https://www.jenkins.io/doc/book/pipeline/syntax/#parallel)).

Today, on `origin/main` (`3b4aaf0`), pipebridge treats every `parallel` or `matrix`
declaration as an immediate stage blocker:

| Area | Current Behavior on `origin/main` (`3b4aaf0`) |
| :--- | :--- |
| `stage('...') { parallel { ... } }` | `_parse_stage_body()` in [`src/pipebridge/parser.py`](../src/pipebridge/parser.py) emits `PB-PARALLEL` (`parallel execution`, severity `blocker`), marks the enclosing stage blocked (`_mark_stage_blocked()`), diagnoses the inner block for syntax and opaque boundaries, and emits a failing `[NOT MIGRATED]` placeholder step in the single disabled job `migrated-pipeline`. |
| `stage('...') { matrix { ... } }` | `_parse_stage_body()` in [`src/pipebridge/parser.py`](../src/pipebridge/parser.py) emits `PB-MATRIX` (`matrix execution`, severity `blocker`), marks the enclosing stage blocked (`_mark_stage_blocked()`), diagnoses axes and inner stages, and emits a failing `[NOT MIGRATED]` placeholder step in the single disabled job `migrated-pipeline`. |
| Pipeline-level and stage-level `options { ... }` | `_parse_pipeline()` and `_parse_stage_body()` in [`src/pipebridge/parser.py`](../src/pipebridge/parser.py) emit `PB-SYNTAX` (`options directive`, severity `blocker`) and mark the pipeline or stage blocked. |
| Single-job `stash` and `unstash` | `validate_job_stashes()` in [`src/pipebridge/stash.py`](../src/pipebridge/stash.py) validates stash uniqueness and ordering within the single `migrated-pipeline` job. Runtime helpers `pipebridge_stash.py` and `pipebridge_unstash.py` copy matched regular files via Python `shutil.copy2` into and out of `$RUNNER_TEMP/pipebridge-stash/<name>/` on the same runner. Cross-job file transfer does not exist. |
| Runner mapping | [`src/pipebridge/parser.py`](../src/pipebridge/parser.py) and [`src/pipebridge/workflow.py`](../src/pipebridge/workflow.py) map pipeline-level `agent any` to `runs-on: ubuntu-latest` (`PB-ASSUME-RUNNER`) and pipeline-level `agent { label '<literal>' }` to `runs-on: [self-hosted, <literal>]` (`PB-ASSUME-RUNNER-LABEL`), preserving `<literal>` verbatim. Stage-level custom agents remain `PB-AGENT` blockers. |
| Environment and credential scoping | `pipeline.env` is emitted at `jobs.migrated-pipeline.env:`. Each `stage.env` is emitted at step level (`steps[*].env:`) alongside step-scoped `withCredentials([string(...)])` secret bindings (`_credential_env_lines()` in [`src/pipebridge/workflow.py`](../src/pipebridge/workflow.py)). |
| Intermediate representation | `Pipeline` in [`src/pipebridge/model.py`](../src/pipebridge/model.py) holds a flat list of `Stage` objects compiled into a single `migrated-pipeline` job by `generate_workflow()` in [`src/pipebridge/workflow.py`](../src/pipebridge/workflow.py). |

### Fundamental Architectural Boundary

In GitHub Actions, steps inside a single job always execute sequentially on one runner
([GitHub Actions — Using jobs in a workflow](https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/using-jobs-in-a-workflow)).
True parallel branch execution requires lowering the pipeline into a **directed acyclic
graph (DAG) of distinct GitHub Actions jobs** linked by `needs:`, or into a job with
`strategy.matrix:`. Crossing a GitHub Actions job boundary introduces three semantic
differences from a single-executor Jenkins pipeline:

1. **Isolated and non-transferable runner workspaces**: Jobs execute in separate runner
   contexts and must not rely on another job's filesystem state. While GitHub-hosted
   runners provision a fresh virtual machine per job, self-hosted runners may reuse a
   persistent workspace directory across jobs or runs. Running `actions/checkout`
   restores tracked Git repository content (and by default runs `git clean -ffdx` inside
   an existing Git working tree), so untracked build outputs and mutated files from
   upstream jobs do not carry over across job boundaries—and reused self-hosted runners
   must also be protected against consuming stale temporary stashes from earlier runs or
   jobs.
2. **Failure cancellation defaults**: Jenkins `parallel` and `matrix` blocks default to
   `failFast false` (let sibling branches/cells finish when one fails). GitHub Actions
   independent DAG jobs also run to completion when a sibling fails, whereas GitHub
   Actions `strategy.matrix` defaults to `fail-fast: true` (immediately cancelling
   in-progress sibling matrix cells). Conversely, GitHub Actions has no declarative
   cross-job `fail-fast` switch across separate heterogeneous jobs.
3. **Artifact metadata loss**: Direct upload via `actions/upload-artifact@v4` normalizes
   file permissions to `0644` and directories to `0755`, stripping POSIX executable bits
   ([`actions/upload-artifact` — Permission Loss](https://github.com/actions/upload-artifact#permission-loss)),
   and direct extraction via `actions/download-artifact@v4` into the workspace would
   bypass Pipebridge's path-containment and symlink prevalidation.

---

## 2. Goals and Non-Goals

### 2.1 Goals

1. **Increment 1 — Execution Graph and Declarative `parallel`**:
   - Compile sequential stage segments, declarative `parallel` branches, and downstream
     fan-in stages into a deterministic DAG of GitHub Actions jobs connected by `needs:`.
   - Preserve sequential ordering before, within, and after parallel branches.
   - Enforce failure-policy honesty: reject `failFast true` on heterogeneous `parallel`
     stages and pipeline-level `options { parallelsAlwaysFailFast() }` as blockers rather
     than silently changing runtime failure semantics.
   - Require an explicit operator workspace isolation contract (`--workspace-contract`,
     **proposed**) whenever a pipeline is lowered into isolated jobs or matrix cells.
   - Preserve step-scoped `stage.env` on coalesced sequential stages and extend static
     `agent any` / `agent { label '<literal>' }` mapping to parallel branch jobs.
2. **Increment 2 — Cross-Job Stash and Unstash via Validated Archives**:
   - Pack explicitly stashed regular files into a validated POSIX tar.gz archive via
     `pipebridge_stash.py --archive`, preserving workspace-relative paths and sanitized
     permission bits (`st_mode & 0o0777`).
   - Transport the single archive file via SHA-pinned `actions/upload-artifact@v4.6.2`
     (`retention-days: 1`) and `actions/download-artifact@v4.3.0` (downloaded into an
     isolated `$RUNNER_TEMP` staging directory, never directly into `$GITHUB_WORKSPACE`).
   - Restore files into `$GITHUB_WORKSPACE` through `pipebridge_unstash.py --archive`
     after full prevalidation of every archive member and destination path.
   - Validate producer/consumer dominance and uniqueness statically across the job DAG.
3. **Increment 3 — Literal Matrix Axes and Exclusions**:
   - Lower declarative `matrix` stages with literal string axes and exclusions into
     GitHub Actions `strategy.matrix:` jobs with explicit `strategy.fail-fast:` policies.
   - Compute actual surviving coordinate combinations $|\mathcal{C}_{\text{surviving}}|$
     under overlapping, partial, and multi-value exclusions, enforcing non-zero surviving
     cells and GitHub Actions' 256-cell limit.
   - Quote all matrix axis values as YAML strings and expose axis coordinates as
     job-level environment variables without ever treating axis names (`OS`, `PLATFORM`)
     or values (`ubuntu-latest`) as implicit runner selectors.
4. **Backward Compatibility and Safety Invariants**:
   - Select the legacy single-job generation path (`migrated-pipeline`) strictly by the
     **absence of `parallel` and `matrix` constructs** in the parsed pipeline, ensuring
     100% byte-identical output for all existing sequential inputs.
   - Disable **every** generated job in the workflow with `if: false` whenever any
     migration blocker exists anywhere in the pipeline. Never emit a partially runnable
     multi-job workflow.

### 2.2 Non-Goals

- Implementing translator code, bumping the package version, tagging, releasing, or
  dispatching live workflows in this planning PR.
- Scripted `parallel` map calls (`parallel a: { ... }, b: { ... }`), nested `parallel`
  inside `parallel`, or nested `matrix` inside `parallel` / `matrix`.
- Dynamic or interpolated matrix axis values, `notValues` axis exclusion clauses, or
  non-string axis value literals.
- Inferring implicit filesystem dependencies by inspecting or regex-matching shell
  command text (`sh '...'`), or automatically archiving the entire workspace between jobs.
- Using GitHub Actions `concurrency:` groups to model parallel stage execution.
- Emulating cross-job `failFast true` across separate heterogeneous jobs via GitHub REST
  API calls or third-party actions.
- Implicitly mapping matrix axes (such as `OS` or `PLATFORM`) or interpolated agent
  labels (`agent { label "${OS}" }`) to `runs-on`.

---

## 3. Accepted Grammar

### 3.1 Declarative `parallel` Stage Grammar

```groovy
stage('Verify') {
    // Optional: only literal `failFast false` is accepted on parallel stages.
    // `failFast true` is a migration blocker (PB-PARALLEL-FAILFAST, proposed).
    failFast false
    environment {
        VERIFY_MODE = 'strict'
    }
    parallel {
        stage('Unit Tests') {
            agent { label 'linux-gpu' }
            environment {
                SUITE = 'unit'
            }
            steps {
                unstash 'dist-bin'
                sh './dist/app.bin --unit'
            }
        }
        stage('Lint') {
            environment {
                SUITE = 'lint'
            }
            steps {
                sh 'flake8 src/'
            }
        }
    }
}
```

```text
parallel-stage   := 'stage' '(' string-literal ')' '{' parallel-section* '}'
parallel-section := ('environment' env-block)
                  | ('failFast' boolean-literal)
                  | ('parallel' '{' branch-stage+ '}')
branch-stage     := 'stage' '(' string-literal ')' '{' branch-section* '}'
branch-section   := ('agent' branch-agent)
                  | ('environment' env-block)
                  | ('steps' steps-block)
branch-agent     := 'any' | ( '{' 'label' (STRING_SQ | STRING_DQ) '}' )
```

**Grammar and Validation Rules**:

1. **Exclusive body kind**: In Jenkins Declarative Pipeline syntax, a `stage` must declare
   exactly one of `steps`, `parallel`, `matrix`, or `stages`
   ([Jenkins Pipeline Syntax — `stage`](https://www.jenkins.io/doc/book/pipeline/syntax/#stage)).
   A stage containing `parallel` alongside `steps`, `matrix`, or `stages` is rejected
   with `PB-SYNTAX`.
2. **Non-empty branches with distinct literal names**: `parallel { ... }` must contain
   at least one child `stage('<literal>') { ... }`. Non-interpolated string literal names
   are required (`PB-INTERP` if interpolated, `PB-SYNTAX` if non-string). Duplicate
   branch stage names within the same `parallel` block are rejected with `PB-PARALLEL`.
3. **Branch sections**: Each branch `stage` must contain a non-empty `steps { ... }`
   block and may optionally declare `agent` (`agent any` or
   `agent { label '<literal>' }`) and `environment { ... }`.
4. **No nested parallel/matrix/stages**: A branch `stage` containing a nested
   `parallel`, `matrix`, or `stages` block is rejected with `PB-PARALLEL`, `PB-MATRIX`,
   or `PB-SYNTAX`.
5. **Enclosing stage sections**: The parent `stage` enclosing `parallel { ... }` may
   optionally contain `environment { ... }` and `failFast false`. An `agent` block on
   the parent stage enclosing `parallel` is rejected with `PB-AGENT` (in Jenkins
   Declarative syntax, agent allocation applies to individual parallel branches or the
   pipeline root, not the logical parent container). Other stage directives (`when`,
   `post`, `tools`, `input`, `options`) on either the parent stage or a branch stage
   retain their existing blocker codes (`PB-WHEN`, `PB-POST`, `PB-TOOLS`, `PB-INPUT`,
   `PB-SYNTAX`).

### 3.2 Declarative `matrix` Stage Grammar

```groovy
stage('Cross-Matrix') {
    failFast false
    environment {
        CI_SUITE = 'matrix'
    }
    matrix {
        axes {
            axis {
                name 'OS'
                values 'ubuntu-latest', 'macos-latest'
            }
            axis {
                name 'PYTHON_VERSION'
                values '3.10', '3.11', '3.12'
            }
        }
        excludes {
            exclude {
                axis {
                    name 'OS'
                    values 'macos-latest'
                }
                axis {
                    name 'PYTHON_VERSION'
                    values '3.10'
                }
            }
        }
        stages {
            stage('Setup') {
                environment {
                    PHASE = 'setup'
                }
                steps {
                    sh 'echo "Preparing ${OS} for Python ${PYTHON_VERSION}"'
                }
            }
            stage('Test') {
                environment {
                    PHASE = 'test'
                }
                steps {
                    sh 'pytest -q'
                }
            }
        }
    }
}
```

```text
matrix-stage     := 'stage' '(' string-literal ')' '{' matrix-outer-sec* '}'
matrix-outer-sec := ('agent' branch-agent)
                  | ('environment' env-block)
                  | ('failFast' boolean-literal)
                  | ('matrix' '{' matrix-body-sec+ '}')
matrix-body-sec  := ('axes' '{' axis-decl+ '}')
                  | ('excludes' '{' exclude-decl+ '}')
                  | ('stages' '{' inner-stage+ '}')
axis-decl        := 'axis' '{' 'name' string-lit ('values' string-lit (',' string-lit)*) '}'
exclude-decl     := 'exclude' '{' axis-decl+ '}'
inner-stage      := 'stage' '(' string-literal ')' '{' inner-stage-sec* '}'
inner-stage-sec  := ('environment' env-block) | ('steps' steps-block)
```

**Grammar and Validation Rules**:

1. **Required sections**: A `matrix { ... }` block must contain exactly one
   `axes { ... }` block (with one or more `axis` declarations) and one `stages { ... }`
   block (with one or more sequential inner `stage` blocks). `excludes { ... }` is
   optional (at most one `excludes` block containing one or more `exclude` blocks).
2. **Forbidden matrix sub-sections**: Matrix-level `agent`, `when`, `input`, `options`,
   `tools`, or `post` inside `matrix { ... }`, or `notValues` inside `axis { ... }`, or
   nested `parallel`/`matrix`/`stages` inside an inner matrix stage, are rejected with
   their respective blocker codes (`PB-AGENT`, `PB-WHEN`, `PB-INPUT`, `PB-SYNTAX`,
   `PB-TOOLS`, `PB-POST`, `PB-MATRIX`, `PB-PARALLEL`).
3. **Inner stage sequential execution**: Inner stages inside `matrix { stages { ... } }`
   execute sequentially within each matrix cell on that cell's runner. Inner stages may
   declare `environment { ... }` and `steps { ... }`, and must have distinct literal
   stage names within the matrix. An `agent` directive on an inner matrix stage is
   rejected with `PB-AGENT`.

### 3.3 `stash` and `unstash` Grammar

The bounded step grammar in [`src/pipebridge/stash.py`](../src/pipebridge/stash.py) is
unchanged:

```groovy
stash name: '<literal>', includes: '<glob>'
stash name: '<literal>', includes: '<glob>', excludes: '<glob>'
unstash '<literal>'
unstash('<literal>')
```

- `name` must match `STASH_NAME_RE` (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`).
- `includes` and optional `excludes` must match `valid_stash_glob()` (segments separated
  by `/`; each segment is `*`, `**`, or matches `^[A-Za-z0-9._-]+$`; no empty segments,
  no `.` or `..`, no leading or trailing `/`, no `\`).
- All arguments must be single- or double-quoted string literals without Groovy
  interpolation.

---

## 4. Required Design Decisions

### 4.1 Execution Graph, Coalescing, Deterministic Job IDs, and Fan-In

**Decision: Contiguous top-level sequential stages are coalesced into single jobs to preserve shared workspace state within sequential segments; `parallel` branches lower to sibling DAG jobs; `matrix` stages lower to single `strategy.matrix` jobs; `needs:` edges enforce strict fan-out and fan-in ordering.**

```mermaid
flowchart TD
    subgraph Job_build["Job: build (coalesced prefix)"]
        S1["stage('Prepare')"] --> S2["stage('Build')"]
    end
    subgraph Job_unit["Job: verify-unit-tests"]
        B1["stage('Unit Tests')"]
    end
    subgraph Job_lint["Job: verify-lint"]
        B2["stage('Lint')"]
    end
    subgraph Job_pkg["Job: package (coalesced suffix)"]
        S3["stage('Package')"] --> S4["stage('Verify Archive')"]
    end
    Job_build -->|"needs: [build]"| Job_unit
    Job_build -->|"needs: [build]"| Job_lint
    Job_unit -->|"needs: [verify-unit-tests, verify-lint]"| Job_pkg
    Job_lint -->|"needs: [verify-unit-tests, verify-lint]"| Job_pkg
```

1. **Stage Partitioning and Coalescing Algorithm**:
   - **Legacy Sequential Path Selector**: If the parsed `Pipeline` contains **zero**
     `parallel` stages and **zero** `matrix` stages (`not pipeline.has_parallel and not pipeline.has_matrix`),
     pipebridge uses the legacy single-job generation path with job ID
     `migrated-pipeline`. This path is selected strictly by the **absence of `parallel`
     and `matrix` constructs**, never by `len(job_graph.jobs) == 1` (since a pipeline
     consisting of a single top-level `matrix` stage has only one job definition in
     `jobs:`, yet represents up to 256 concurrent cell executions and requires matrix
     lowering and workspace contract validation).
   - **Multi-Job Graph Construction** (when at least one `parallel` or `matrix` stage is
     present):
     - Walk top-level stages in source order, maintaining `active_leaves: list[str]`
       (initially `[]`) and an accumulator `current_seq: list[Stage]` (initially `[]`):
     - **Sequential stage**: Append to `current_seq`. Contiguous sequential stages are
       coalesced into a single `JobNode(kind="sequential")` so they execute sequentially
       on the same runner without unnecessary job boundaries.
     - **`parallel` stage**:
       1. If `current_seq` is non-empty, flush `current_seq` as one `JobNode` with
          `needs = list(active_leaves)`, and update `active_leaves = [flushed_job.id]`.
       2. For each branch stage $B_i$ in `parallel` (in source order), create a
          `JobNode(kind="parallel_branch")` with `needs = list(active_leaves)`.
       3. Update `active_leaves = [branch_job_1.id, branch_job_2.id, ...]`.
     - **`matrix` stage**:
       1. If `current_seq` is non-empty, flush `current_seq` as one `JobNode` with
          `needs = list(active_leaves)`, and update `active_leaves = [flushed_job.id]`.
       2. Create a `JobNode(kind="matrix")` containing the matrix's inner sequential
          `stages`, with `needs = list(active_leaves)`.
       3. Update `active_leaves = [matrix_job.id]`.
     - After the loop, if `current_seq` is non-empty, flush it as a trailing
       `JobNode(kind="sequential")` with `needs = list(active_leaves)`.

2. **Deterministic Job ID Slugification and Collision Resolution**:
   - GitHub Actions job IDs must match `^[a-zA-Z_][a-zA-Z0-9_-]*$` and have a maximum
     length of 100 characters
     ([GitHub Actions Workflow Syntax — `jobs.<job_id>`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_id)).
   - Base name derivation:
     - Single sequential stage or `matrix` stage named `<S>`: raw key is `<S>`.
     - Coalesced multi-stage sequential job with first stage `<S_1>`: raw key is `<S_1>`
       (with job display `name:` listing all coalesced stages, or step names carrying
       each stage's name as today).
     - Parallel branch `<B>` inside parent stage `<P>`: raw key is `<P>-<B>`.
   - Slugification function `slugify_job_id(raw: str) -> str`:
     1. Fold ASCII uppercase to lowercase.
     2. Replace every run of characters outside `[a-z0-9_-]` with a single `-`.
     3. Strip leading and trailing `-` characters, and collapse consecutive `--+` into `-`.
     4. If the resulting string is empty, use `"job"`; if its first character is not in
        `[a-z_]`, prepend `"job-"`.
     5. Truncate to at most 80 characters (stripping any trailing `-` exposed by
        truncation) to leave room for collision suffixes.
   - Collision resolution:
     - Track `used_ids: set[str]` in job creation order. Note that GitHub Actions treats
       job IDs case-insensitively; because `slugify_job_id` outputs lowercase only,
       exact string equality is also case-insensitive equality.
     - If `base_id` is not in `used_ids` (and no later job shares the same `base_id`),
       use `base_id`.
     - If two or more jobs produce the same `base_id` (for example, `stage('A-B')` and
       `stage('A B')`), suffix the colliding occurrences after the first with `-2`, `-3`,
       … (skipping any candidate already in `used_ids`).

3. **Fan-In Behavior**:
   - In GitHub Actions, a job with `needs: [verify-unit-tests, verify-lint]` and no
     custom `if:` condition defaults to `if: success()`, meaning it runs if and only if
     every job in `needs:` completed with conclusion `success`
     ([GitHub Actions — `jobs.<job_id>.needs`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idneeds)).
   - For a `matrix` job in `needs: [cross-matrix]`, the downstream job runs only after
     **all surviving cells** of `cross-matrix` succeed.
   - This matches Jenkins Declarative Pipeline's stage progression after a `parallel` or
     `matrix` stage.

---

### 4.2 Separate Jobs vs. `strategy.matrix` vs. Concurrency Groups

**Decision: Heterogeneous `parallel` branches lower to distinct top-level `jobs.<job_id>` entries. Homogeneous `matrix` stages lower to a single `jobs.<job_id>` entry with `strategy.matrix:`. GitHub Actions `concurrency:` groups are never emitted as a substitute for parallel execution.**

| Construct | Lowering Target | Reason |
| :--- | :--- | :--- |
| `stage('P') { parallel { stage('A') {...} stage('B') {...} } }` | Separate top-level jobs (`p-a`, `p-b`) sharing identical upstream `needs:` | Parallel branches are heterogeneous: each branch has its own step list, environment variables, credentials, and optional branch `agent`. |
| `stage('M') { matrix { axes {...} excludes {...} stages {...} } }` | One top-level job (`m`) with `strategy.matrix:` and sequential steps for inner `stages` | Matrix cells are homogeneous: every surviving coordinate tuple runs the same sequence of inner stage steps parameterized by axis environment variables. |
| `strategy.max-parallel` | Omitted (unthrottled within GitHub plan limits) | Jenkins `matrix` does not throttle cell concurrency unless custom options/locks are used (which remain blocked). |
| `concurrency:` | **Never emitted** for `parallel` or `matrix` | GitHub Actions `concurrency:` enforces mutual exclusion (queuing or cancelling *other* workflow runs/jobs sharing a group key) ([GitHub Actions — `concurrency`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#concurrency)). It cannot create parallel execution and would serialize or cancel concurrent work. |

---

### 4.3 Failure Policies: Parallel `failFast`, `parallelsAlwaysFailFast()`, and Matrix `fail-fast`

**Decision: Unsupported `failFast true` on heterogeneous `parallel` branches — as well as pipeline-level `options { parallelsAlwaysFailFast() }` — is a migration blocker (`PB-PARALLEL-FAILFAST`, proposed, severity `blocker`), never a warning. Matrix failure policies are always emitted explicitly (`strategy.fail-fast: false` or `strategy.fail-fast: true`).**

1. **Why Heterogeneous `parallel` Cannot Support `failFast true` Declaratively**:
   - In Jenkins Declarative Pipeline, `stage('Verify') { failFast true; parallel { ... } }`
     or pipeline-level `options { parallelsAlwaysFailFast() }` instructs the Jenkins
     controller to send an immediate thread interrupt (`FlowInterruptedException`) to all
     running sibling branches as soon as any branch fails
     ([Jenkins Pipeline Syntax — `options` / `parallelsAlwaysFailFast`](https://www.jenkins.io/doc/book/pipeline/syntax/#options)).
   - In GitHub Actions, distinct top-level jobs (`jobs.verify-unit-tests` and
     `jobs.verify-lint`) have no declarative `fail-fast` link. If `verify-unit-tests`
     fails, `verify-lint` continues executing to completion while downstream fan-in job
     `package` (`needs: [verify-unit-tests, verify-lint]`) is skipped.
   - Cancelling a running sibling job in GitHub Actions would require granting
     `actions: write` permission and invoking the GitHub REST API
     (`POST /repos/{owner}/{repo}/actions/runs/{run_id}/cancel`), which cancels the
     entire workflow run rather than just the enclosing parallel stage.
   - Because pipebridge never silently alters declared pipeline execution semantics,
     converting `failFast true` on a `parallel` stage into non-cancelling jobs with a
     warning is **prohibited**.

2. **Exact Failure Policy Rules**:

| Jenkins Declaration | Scope | Translation / Finding Behavior |
| :--- | :--- | :--- |
| No `failFast` directive (default) | `parallel` stage | **Supported.** Sibling branch jobs run independently; if one branch fails, siblings run to completion and downstream fan-in jobs (`needs:`) are skipped. |
| `failFast false` | `parallel` stage | **Supported.** Explicit declaration of default Jenkins and GitHub Actions DAG behavior. |
| `failFast true` | `parallel` stage | **Blocker**: `PB-PARALLEL-FAILFAST` (**proposed**, severity `blocker`) at the `failFast` token. Marks the stage blocked; disables **every** job in the generated workflow with `if: false` (exit `2`). |
| `options { parallelsAlwaysFailFast() }` | `pipeline` level | **Blocker**: `PB-PARALLEL-FAILFAST` (**proposed**, severity `blocker`; or existing `PB-SYNTAX` for unsupported `options` directives) at `parallelsAlwaysFailFast`. Marks the pipeline blocked and disables **every** generated job with `if: false` (exit `2`). |
| No `failFast` directive (default) | `matrix` stage | **Supported.** Explicitly emits `strategy.fail-fast: false` to override GitHub Actions' `fail-fast: true` default and match Jenkins' default. |
| `failFast false` | `matrix` stage | **Supported.** Explicitly emits `strategy.fail-fast: false`. |
| `failFast true` | `matrix` stage | **Supported** (when no pipeline-level blockers exist). Explicitly emits `strategy.fail-fast: true`, which GitHub Actions natively enforces across all cells of that `strategy.matrix` job ([GitHub Actions — `strategy.fail-fast`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idstrategyfail-fast)). |
| Non-boolean or interpolated `failFast <expr>` | `parallel` or `matrix` stage | **Blocker**: `PB-INTERP` (if interpolated string) or `PB-SYNTAX` (`failFast requires a boolean literal 'true' or 'false'`). Disables every generated job with `if: false` (exit `2`). |

---

### 4.4 Workspace Isolation and the Explicit Operator Workspace Contract

**Decision: Jobs execute in separate runner contexts and must not rely on another job's filesystem state. Every generated job begins with an implicit `actions/checkout` step, and Pipebridge temporary stash storage is isolated by workflow run, attempt, job, and matrix cell so reused self-hosted runners cannot consume stale stashes. Pipebridge never inspects shell command strings to infer filesystem dependencies and never archives the whole workspace. Instead, any pipeline containing `parallel` or `matrix` requires an explicit operator workspace contract (`--workspace-contract PATH`, proposed) to enable the generated workflow.**

1. **Workspace Behavior at Every Job Boundary (Hosted vs. Self-Hosted Runners)**:
   - When `models_implicit_checkout(pipeline)` is true, every generated job begins with
     the pinned implicit checkout step:
     ```yaml
     - name: Checkout source (implicit)
       uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
     ```
   - **Jobs must not rely on another job's filesystem state**:
     - On **GitHub-hosted runners** (`runs-on: ubuntu-latest`), each job runs on a newly
       provisioned virtual machine.
     - On **self-hosted runners** (`runs-on: [self-hosted, <label>]`), the same physical
       or virtual machine—along with `$GITHUB_WORKSPACE` and `$RUNNER_TEMP`—may be
       reused across jobs and across workflow runs.
     - **Checkout cleanup semantics**: By default (`clean: true`), `actions/checkout`
       executes `git clean -ffdx` and `git reset --hard` inside an existing Git working
       tree before checking out the target commit
       ([`actions/checkout` — Usage (`clean`)](https://github.com/actions/checkout#usage)).
       This deletes untracked build outputs inside `$GITHUB_WORKSPACE` on a reused
       self-hosted runner, while files outside `$GITHUB_WORKSPACE` or in `$RUNNER_TEMP`
       are not cleaned by `actions/checkout`. Conversely, a self-hosted runner is not
       guaranteed to be freshly provisioned before checkout, and two jobs in the same
       workflow may execute on different runners or sequentially on the same runner after
       `actions/checkout` has wiped prior untracked files.
     - Consequently, any untracked files, build directories (`dist/`, `build/`,
       `.venv/`), or in-place modifications to tracked files produced in an earlier job
       must be treated as **absent** in downstream jobs unless explicitly transferred via
       `stash` and `unstash`.
   - Silently tarring and uploading the entire workspace between jobs is prohibited: it
     transfers `.git` metadata, temporary files, and build caches, risks leaking
     ephemeral credentials written to disk by tools, and fails when parallel branches
     produce overlapping workspace paths.

2. **Why Static Analysis Cannot Prove Arbitrary `sh` Independence**:
   - A `sh` step may execute an opaque script (`./scripts/package.sh`), a Makefile
     target (`make test`), or complex shell logic.
   - Recognizing shell substrings (such as `tar`, `dist/`, or `test -f`) is heuristic
     guessing: it produces false positives when a command creates its own files and false
     negatives when an external script reads workspace state without mentioning the path
     inline. **Pipebridge never inspects shell command text to infer cross-job file
     dependencies.**
   - Furthermore, even when a pipeline contains explicit `stash` and `unstash` steps,
     those steps only prove that the *stashed* files are transferred; they do **not**
     prove that subsequent `sh` steps in the consumer job do not also rely on other
     un-stashed workspace mutations from an earlier stage.

3. **Concrete Operator Configuration: `--workspace-contract PATH` (Proposed)**:
   - Just as `--credential-map` + `--secrets-ready` gates secret readiness without
     reading secret values, `--workspace-contract PATH` (**proposed**) gates multi-job
     workspace isolation whenever a pipeline uses `parallel` or `matrix`.
   - **CLI Flags** (accepted on both `pipebridge analyze` and `pipebridge convert`):
     ```text
     --workspace-contract PATH
     ```
   - **JSON Schema (`schema_version: 1`, proposed)**:
     ```json
     {
       "schema_version": 1,
       "isolated_jobs_acknowledged": true,
       "jobs": {
         "build": {
           "produces_stashes": ["dist-bin"],
           "consumes_stashes": []
         },
         "verify-unit-tests": {
           "produces_stashes": [],
           "consumes_stashes": ["dist-bin"]
         },
         "verify-lint": {
           "produces_stashes": [],
           "consumes_stashes": []
         },
         "package": {
           "produces_stashes": [],
           "consumes_stashes": ["dist-bin"]
         }
       }
     }
     ```
   - **Exact Structural Validation Rules** (enforced on load via
     `WorkspaceContractError(PipebridgeError)` -> exit `1`, no artifacts written):
     1. The file must exist, be a regular file, and contain valid UTF-8 JSON with no
        duplicate object keys at any level (`object_pairs_hook=_reject_duplicate_keys`).
     2. Top-level object must have exact keys `{"schema_version", "isolated_jobs_acknowledged", "jobs"}`.
     3. `schema_version` must be the integer `1` (`type(v) is int and v == 1`).
     4. `isolated_jobs_acknowledged` must be a boolean (`type(v) is bool`).
     5. `jobs` must be a JSON object whose keys match valid job IDs
        (`^[a-zA-Z_][a-zA-Z0-9_-]{0,99}$`) and whose values are objects with exact keys
        `{"produces_stashes", "consumes_stashes"}`.
     6. `produces_stashes` and `consumes_stashes` must be lists of strings where every
        element matches `STASH_NAME_RE` (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`) with no
        duplicates within the list.
   - **Enablement Gate and Finding Behavior**:

| Scenario | Finding Code (Proposed) | Severity | Exit Code | Workflow State |
| :--- | :--- | :---: | :---: | :--- |
| Legacy sequential pipeline (no `parallel`, no `matrix`), no `--workspace-contract` | `PB-SINGLE-JOB` (existing) | `info` | `0` (if no other blockers) | Single job `migrated-pipeline` enabled. |
| Pipeline with `parallel` or `matrix`, `--workspace-contract` omitted | `PB-WORKSPACE-TRANSFER` (**proposed**) | `blocker` | `2` | **Every** generated job disabled with `if: false`. Lowered job graph, steps, and copy-ready workspace contract JSON template are emitted in the report for review. |
| `--workspace-contract` supplied with `"isolated_jobs_acknowledged": false` | `PB-WORKSPACE-TRANSFER` (**proposed**) | `blocker` | `2` | **Every** generated job disabled with `if: false`. |
| `--workspace-contract` supplied, but a generated job ID is missing from `jobs`, or its `produces_stashes` / `consumes_stashes` list does not match the job's actual cross-job `stash` / `unstash` names | `PB-WORKSPACE-TRANSFER` (**proposed**) | `blocker` | `2` | **Every** generated job disabled with `if: false`. Finding message names the specific job ID and expected vs. declared stash sets. |
| `--workspace-contract` supplied, `"isolated_jobs_acknowledged": true`, and every generated job matches its exact cross-job `produces_stashes` and `consumes_stashes` | `PB-ASSUME-WORKSPACE-ISOLATION` (**proposed**) | `info` | `0` (if no other blockers) | All generated jobs enabled. |
| `--workspace-contract` contains an entry in `jobs` that does not correspond to any generated job in the pipeline | `PB-WORKSPACE-CONTRACT-UNUSED` (**proposed**) | `info` | Does not block | Reported at info level (analogous to `PB-CRED-MAP-UNUSED` and `PB-LIB-MAP-UNUSED`). |

---

### 4.5 Cross-Job Stash and Unstash via Validated Archives

**Decision: Single-job stashes continue using local Python file copying (`shutil.copy2`) in `$RUNNER_TEMP/pipebridge-stash/<name>/`. Cross-job stashes pack matched regular files into a validated `.tar.gz` archive preserving workspace-relative paths and sanitized file modes (`st_mode & 0o0777`), transfer the single archive file via SHA-pinned `actions/upload-artifact@v4.6.2` and `actions/download-artifact@v4.3.0`, and restore files into `$GITHUB_WORKSPACE` only after full prevalidation.**

1. **Why Direct File Upload via `actions/upload-artifact` Is Not Used**:
   - Official [`actions/upload-artifact` v4 documentation](https://github.com/actions/upload-artifact#permission-loss)
     states: *"File permissions are not maintained during artifact upload. All
     directories will have `755` and all files will have `644`."* Uploading files
     directly would strip `+x` (`0755`) from compiled binaries and shell scripts such as
     `dist/app.bin`.
   - Passing glob strings directly to `actions/upload-artifact` `path:` would evaluate
     globs with `@actions/glob` rather than Pipebridge's bounded Ant-style glob matcher,
     and downloading directly into `$GITHUB_WORKSPACE` with `actions/download-artifact`
     would bypass `pipebridge_unstash.py`'s destination path containment and symlink
     checks.
   - Packing a validated `.tar.gz` archive in `pipebridge_stash.py --archive`, uploading
     that single `.tar.gz` file as an opaque artifact blob, downloading it into an
     isolated directory under `${{ runner.temp }}`, and restoring it via
     `pipebridge_unstash.py --archive` solves both problems: POSIX executable bits survive
     inside the tar headers, and Pipebridge's Python helpers retain 100% control over file
     selection, prevalidation, and restoration.

2. **Verified Action Pins**:
   - Verified against official GitHub repositories via `git ls-remote --tags`:
     - `actions/checkout`: `3d3c42e5aac5ba805825da76410c181273ba90b1` (`# v7.0.1 (pinned to full commit SHA)`) — [https://github.com/actions/checkout](https://github.com/actions/checkout)
     - `actions/upload-artifact`: `ea165f8d65b6e75b540449e92b4886f43607fa02` (`# v4.6.2 (pinned to full commit SHA)`) — [https://github.com/actions/upload-artifact](https://github.com/actions/upload-artifact)
     - `actions/download-artifact`: `d3f86a106a0bac45b974a628896c90dbdf5c8093` (`# v4.3.0 (pinned to full commit SHA)`) — [https://github.com/actions/download-artifact](https://github.com/actions/download-artifact)

3. **Static Producer-Consumer Resolution Across the Job DAG**:
   - A `stash` step with name $S$ in job $J_p$ is classified after job-graph construction:
     - **Intra-job (local) stash**: Every `unstash` of $S$ in the pipeline occurs in the
       same job $J_p$ (after the `stash` step in step source order), and no downstream
       job consumes $S$. Lowered to local Python copy helpers (`pipebridge_stash.py` /
       `pipebridge_unstash.py` in `$RUNNER_TEMP/pipebridge-stash/<S>/`).
     - **Cross-job (artifact) stash**: At least one downstream job $J_c \neq J_p$
       executes `unstash` of $S$ (if $J_p$ itself also unstashes $S$ after stashing it,
       `pipebridge_stash.py --archive` writes both the local copy in
       `$RUNNER_TEMP/pipebridge-stash/<S>/` and the archive in
       `$RUNNER_TEMP/pipebridge-stash-archive/<S>/stash.tar.gz`).
   - **DAG Validation Rules**:
     1. **Unique Producer Name Across the Pipeline (`PB-STASH-AMBIGUOUS`, proposed, severity `blocker`)**:
        - If two distinct jobs $J_1 \neq J_2$ (such as two concurrent `parallel`
          branches, or two sequential jobs) both define `stash name: '<S>'`, or if a
          single job defines `stash name: '<S>'` twice:
          - Intra-job duplicate in a legacy single-job pipeline retains `PB-LIB-CALL`
            (`"stash name '<S>' is already used in this job."`) for backward
            compatibility.
          - Across jobs in a multi-job graph, duplicate producers of `'<S>'` emit
            `PB-STASH-AMBIGUOUS` (**proposed**, severity `blocker`):
            `"stash name '<S>' is produced in multiple jobs ('<J1>', '<J2>'); stash names must be unique across the workflow graph."`
     2. **Matrix Producer Rule (`PB-STASH-AMBIGUOUS`, proposed, severity `blocker`)**:
        - If a `stash name: '<S>'` occurs inside a `matrix` stage and any job outside
          that `matrix` stage executes `unstash '<S>'`, pipebridge emits
          `PB-STASH-AMBIGUOUS` (**proposed**, severity `blocker`):
          `"stash '<S>' is produced inside matrix stage '<M>' across multiple cells and cannot be unambiguously unstashed by downstream job '<J>'."`
        - Same-cell `stash` -> `unstash` within the sequential inner stages of the same
          `matrix` block (with no downstream consumer outside the matrix) is supported as
          an intra-job local stash on each cell's runner.
     3. **Reachability / Dominance Rule (`PB-STASH-MISSING`, proposed, severity `blocker`)**:
        - For every `unstash '<S>'` in job $J_c$:
          - In a legacy single-job pipeline, a missing earlier `stash '<S>'` retains
            `PB-LIB-CALL` (`"unstash '<S>' has no earlier stash of that name in this job."`)
            for backward compatibility.
          - In a multi-job graph, if `'<S>'` is not produced earlier in $J_c$ and is not
            produced by an unblocked upstream ancestor job $J_p$ that strictly precedes
            $J_c$ in the `needs:` transitive closure ($J_p \prec^{+} J_c$), pipebridge
            emits `PB-STASH-MISSING` (**proposed**, severity `blocker`):
            `"unstash '<S>' in job '<Jc>' has no preceding stash step in this job or any upstream dependency job."`
     4. **Cleared Stage Exclusion**:
        - A `stash` inside a stage that was blocked and cleared (`stage.blocked = True`)
          is discarded and does not satisfy any downstream `unstash`.

4. **Deterministic, Collision-Checked Artifact Naming**:
   - Because `STASH_NAME_RE` allows `.`, `_`, and `-` (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`),
     replacing punctuation with underscores alone could cause two distinct stash names
     (such as `app.bin` and `app_bin`) to share the same sanitized prefix.
   - Furthermore, while SHA-256 over the raw UTF-8 stash name bytes is collision-resistant,
     **truncating a hash to a fixed 12-hex-character prefix is not mathematically guaranteed
     to be collision-free**.
   - Therefore, pipebridge assigns artifact names across all cross-job stashes in a
     workflow using a deterministic **prefix-extension and ordinal-disambiguation
     algorithm** (`assign_artifact_names(stash_names: Iterable[str]) -> dict[str, str]`):
     1. Sort distinct stash names $S \in \mathcal{S}$ in canonical UTF-8 code-point order.
     2. For each $S$, compute $\text{slug}(S) = \text{re.sub}(\texttt{r"[\^{}A-Za-z0-9\_-]" }, \texttt{"\_"}, S)[:48]$
        and full 64-hex-character digest
        $H(S) = \text{sha256\_hex}(S\text{.encode("utf-8")})$.
     3. Start with digest prefix length $k = 12$. Form candidate names:
        $$\text{cand}_k(S) = \texttt{"pb-stash-"} \mathbin{\Vert} \text{slug}(S) \mathbin{\Vert} \texttt{"-"} \mathbin{\Vert} H(S)[:k]$$
     4. **Collision Check & Prefix Extension**: If any two distinct stash names
        $S_1 \neq S_2$ in $\mathcal{S}$ produce the same $\text{cand}_k(S)$ (or the same
        digest prefix $H(S_1)[:k] == H(S_2)[:k]$), increment $k$ in steps of 4
        ($12 \to 16 \to 20 \to \dots \to 64$) until all candidates across $\mathcal{S}$
        are mutually distinct.
     5. **Full-Digest Fallback Disambiguation**: If a collision still remains at $k = 64$
        (for example, in a forced-collision regression test where the hash function is
        stubbed to return identical 64-character digests for distinct stash names),
        preserve the first occurrence in canonical order and append a deterministic
        1-based ordinal suffix `-2`, `-3`, … to subsequent colliding candidates (truncating
        $\text{slug}(S)$ if necessary so the final artifact name never exceeds GitHub
        Actions' 128-character limit).
     - Example (no collision at $k = 12$): `S = "dist-bin"` ->
       `sha256("dist-bin")[:12] = "83862666c1a2"` ->
       `pb-stash-dist-bin-83862666c1a2`.

5. **Run- and Job-Scoped Temporary Storage Isolation (Preventing Stale Stashes on Reused Self-Hosted Runners)**:
   - On a persistent self-hosted runner (`runs-on: [self-hosted, <label>]`),
     `$RUNNER_TEMP` (`${{ runner.temp }}`) may persist across workflow runs or concurrent
     jobs if a runner process was forcibly terminated before its cleanup step ran. If two
     runs or two jobs shared a static path like `$RUNNER_TEMP/pipebridge-stash/<name>`, a
     later job could accidentally consume a stale stash or archive left behind by an
     earlier run or another job.
   - **Scoped Temporary Root (`PIPEBRIDGE_STASH_ROOT`)**:
     - For **legacy single-job sequential workflows** (`job_graph.is_legacy_sequential == True`),
       the existing `$RUNNER_TEMP/pipebridge-stash` directory and cleanup one-liner are
       kept unchanged so single-job sequential `workflow.yml` output remains 100%
       byte-identical.
     - For **multi-job and matrix workflows** (`job_graph.is_legacy_sequential == False`),
       every job that uses local or cross-job `stash` / `unstash` defines a run-,
       attempt-, job-, and cell-scoped temporary root under `${{ runner.temp }}`:
       - Non-matrix job:
         `PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}`
       - Matrix job (including [`strategy.job-index`](https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/accessing-contextual-information-about-workflow-runs#strategy-context) so concurrent cells sharing a self-hosted host never collide):
         `PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}-${{ strategy.job-index }}`
     - Inside that scoped root:
       - Intra-job local stashes use `$PIPEBRIDGE_STASH_ROOT/local/<name>/`.
       - Producer archive staging uses `$PIPEBRIDGE_STASH_ROOT/stash-archive/<name>/stash.tar.gz`.
       - Consumer archive download staging uses `$PIPEBRIDGE_STASH_ROOT/unstash-archive/<name>/stash.tar.gz`.
     - If `PIPEBRIDGE_STASH_ROOT` is unset (legacy single-job workflows and existing unit
       tests), `pipebridge_stash.py` and `pipebridge_unstash.py` default to
       `$RUNNER_TEMP/pipebridge-stash` (for local mode) and
       `$RUNNER_TEMP/pipebridge-stash-archive` / `$RUNNER_TEMP/pipebridge-unstash-archive`
       (for direct `--archive` unit test calls).

6. **Generated Step Lowering for Cross-Job Stash and Unstash**:
   - **Producer job** (for `stash name: 'dist-bin', includes: 'dist/**', excludes: 'dist/*.tmp'`):
     ```yaml
     - name: Build (step 2)
       env:
         PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
       run: |2-
         python3 'migration/scripts/pipebridge_stash.py' --archive 'dist-bin' 'dist/**' 'dist/*.tmp'
     - name: Upload stash "dist-bin"
       uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2 (pinned to full commit SHA)
       with:
         name: pb-stash-dist-bin-83862666c1a2
         path: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}/stash-archive/dist-bin/stash.tar.gz
         retention-days: 1
         if-no-files-found: error
     ```
   - **Consumer job** (for `unstash 'dist-bin'`):
     ```yaml
     - name: Download stash "dist-bin"
       uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0 (pinned to full commit SHA)
       with:
         name: pb-stash-dist-bin-83862666c1a2
         path: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}/unstash-archive/dist-bin
     - name: Unit Tests
       env:
         PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
         TEST_TYPE: unit
       run: |2-
         python3 'migration/scripts/pipebridge_unstash.py' --archive 'dist-bin'
     ```

7. **Archive Creation Contract (`pipebridge_stash.py --archive`)**:
   - **File Selection, Glob Semantics, and Hidden Files**:
     - Uses the exact same `_valid_glob()`, `_matches()`, and
       `os.walk(workspace, followlinks=False)` traversal as single-job
       `pipebridge_stash.py` in [`src/pipebridge/stash.py`](../src/pipebridge/stash.py).
     - `LITERAL_SEG_RE` is `^[A-Za-z0-9._-]+$`. Dotfiles and dot-directories (e.g.
       `.env`, `.hidden/config.json`, `.git/config`) are visited by `os.walk` and matched
       by `*` (single segment), `**` (zero or more segments), or explicit dot-prefixed
       literal segments (e.g. `.hidden/**`). Unlike Jenkins' default Ant
       `defaultExcludes`, pipebridge applies **no implicit exclusions** for hidden files
       or `.git`; only the explicit `excludes` glob (if provided) filters matched paths.
   - **Symlinks, Special Files, and Workspace Containment**:
     - During `os.walk(workspace, followlinks=False)`:
       - If a directory entry `cand` is a symlink (`cand.is_symlink()`) and
         `_symlink_dir_could_match(includes, excludes, rel)` is true: print
         `pipebridge-stash: symlink matched: <rel>` to `stderr` and exit `2` without
         creating an archive.
       - For every file entry `cand` matching `includes` and not matching `excludes`:
         - If `cand.is_symlink()`: print `pipebridge-stash: symlink matched: <rel>` to
           `stderr` and exit `2`.
         - Verify `cand.resolve().relative_to(workspace)`; on `ValueError`, print
           `pipebridge-stash: path escapes workspace: <rel>` and exit `2`.
         - Stat via `cand.lstat()`: if `not stat.S_ISREG(st.st_mode)` (e.g., FIFO, named
           socket, device node), print
           `pipebridge-stash: unsupported non-regular file: <rel>` to `stderr` and exit
           `2`.
     - If zero regular files match: print `pipebridge-stash: no files matched` to `stderr`
       and exit `1`.
   - **Archive Packing, Permission Bit Preservation, and Failure Cleanup**:
     - Resolve the staging root (`Path(os.environ["PIPEBRIDGE_STASH_ROOT"]).resolve() / "stash-archive"`
       when `PIPEBRIDGE_STASH_ROOT` is set, else `Path(os.environ["RUNNER_TEMP"]).resolve() / "pipebridge-stash-archive"`),
       verifying that it resolves inside `$RUNNER_TEMP` and that the per-stash destination
       `<staging_root>/<name>` does not already exist (if it exists or is a symlink, exit
       `2` so a stale archive is never silently reused or overwritten).
     - Open `tarfile.open(archive_path, "w:gz", format=tarfile.PAX_FORMAT, dereference=False)`.
     - For each matched `(src_file, rel_path)` in sorted POSIX path order:
       - Construct a `tarfile.TarInfo(name=rel_path.as_posix())`.
       - Set `info.type = tarfile.REGTYPE`, `info.size = src_st.st_size`,
         `info.mtime = int(src_st.st_mtime)`.
       - Set `info.mode = stat.S_IMODE(src_st.st_mode) & 0o0777` (preserving user/group/other
         read, write, and executable `+x` bits while stripping setuid `0o4000`, setgid
         `0o2000`, and sticky `0o1000` bits).
       - Set `info.uid = 0`, `info.gid = 0`, `info.uname = ""`, `info.gname = ""`.
       - Stream the regular file bytes into `tf.addfile(info, f)`.
     - **Archive creation error handling**: Catch
       `ARCHIVE_ERRORS = (OSError, tarfile.TarError, EOFError, zlib.error)` (which
       includes `gzip.BadGzipFile`, `tarfile.CompressionError`, and `tarfile.StreamError`).
       On any exception, remove `<staging_root>/<name>` (`shutil.rmtree(..., ignore_errors=True)`),
       print `pipebridge-stash: failed creating archive for '<name>': <exc>` to `stderr`,
       and exit `1`.

8. **Controlled Prevalidation, Complete Archive Failure Contract, and Restoration (`pipebridge_unstash.py --archive`)**:
   - **Never perform raw archive extraction (`tar -xf` or `TarFile.extractall`) into
     `$GITHUB_WORKSPACE`.**
   - Resolve the unstash staging root (`Path(os.environ["PIPEBRIDGE_STASH_ROOT"]).resolve() / "unstash-archive"`
     when `PIPEBRIDGE_STASH_ROOT` is set, else `Path(os.environ["RUNNER_TEMP"]).resolve() / "pipebridge-unstash-archive"`).
     Verify that `<unstash_root>/<name>` and `<unstash_root>/<name>/stash.tar.gz` exist,
     are not symlinks, and resolve inside `$RUNNER_TEMP`. If missing, print
     `pipebridge-unstash: stash archive not found: <name>` to `stderr` and exit `1`.
   - Define the caught archive/decompression/I/O error tuple:
     ```python
     ARCHIVE_ERRORS = (OSError, tarfile.TarError, EOFError, zlib.error)
     ```
     (In Python's standard library, `gzip.BadGzipFile` inherits from `OSError`, and
     `tarfile.ReadError`, `tarfile.CompressionError`, `tarfile.HeaderError`, and
     `tarfile.StreamError` inherit from `tarfile.TarError`, so `ARCHIVE_ERRORS` covers
     every filesystem I/O failure, corrupt gzip header/CRC/deflate stream, truncated tar
     header, and truncated member payload.)
   - **Phase 1 — Full Prevalidation (Zero Workspace Writes)**:
     - Open `tarfile.open(archive_path, "r:gz")` and call `tf.getmembers()` inside a
       `try ... except ARCHIVE_ERRORS as exc:` block:
       - If opening the archive or reading the tar header table raises any exception in
         `ARCHIVE_ERRORS` (e.g., non-gzip file, corrupt tar header, truncated header block,
         unexpected EOF):
         1. Remove `<unstash_root>/<name>` (`shutil.rmtree(..., ignore_errors=True)`).
         2. Print `pipebridge-unstash: corrupt or unreadable stash archive '<name>': <exc>`
            to `stderr`.
         3. Exit `2`. Because Phase 1 performs zero workspace writes, `$GITHUB_WORKSPACE`
            remains completely untouched.
     - Inspect every `member` in `tf.getmembers()` before creating any directory or
       writing any file in `$GITHUB_WORKSPACE`:
       1. If the archive has zero members, remove `<unstash_root>/<name>`, print
          `pipebridge-unstash: empty stash archive: <name>` to `stderr`, and exit `2`.
       2. **Regular-file enforcement**: If `not member.isreg()` (rejecting `isdir()`,
          `issym()`, `islnk()`, `isfifo()`, `ischr()`, `isblk()`, and unknown tar header
          types), remove `<unstash_root>/<name>`, print
          `pipebridge-unstash: unsupported non-regular archive entry: <member.name>` to
          `stderr`, and exit `2`.
       3. **Member path validation**: Reject `member.name` if it is empty, starts with
          `/`, ends with `/`, contains `\` or `\x00`, or has any `/` segment in
          `("", ".", "..")` (remove `<unstash_root>/<name>` and exit `2`).
       4. **Intra-archive duplicate and file/directory collision checks**:
          - Reject if `member.name` appears more than once in the archive (remove
            `<unstash_root>/<name>` and exit `2`).
          - Reject if any member path `a/b` is also a parent directory prefix of another
            member path `a/b/c` in the archive (remove `<unstash_root>/<name>` and exit
            `2`).
       5. **Workspace destination and ancestor validation (`_validate_dest_path`)**:
          - Walk every parent component of `rel = Path(member.name)` from `workspace`:
            - If `cur.is_symlink()`, reject with exit `2` (prevents writing through a
              symlinked parent directory inside `$GITHUB_WORKSPACE`).
            - If `os.path.lexists(cur)` and `not stat.S_ISDIR(cur.lstat().st_mode)`
              (an existing regular file or special file blocks directory creation),
              reject with exit `2`.
            - If `cur.resolve().relative_to(workspace)` raises `ValueError`, reject with
              exit `2`.
          - For the final target `target = workspace / rel`:
            - If `target.is_symlink()`, reject with exit `2` (never overwrite a symlink
              or follow a terminal symlink).
            - If `os.path.lexists(target)` and `not stat.S_ISREG(target.lstat().st_mode)`
              (e.g. an existing directory or FIFO exists at the file destination path),
              reject with exit `2`.
            - If `(target.parent.resolve() / target.name).relative_to(workspace)` raises
              `ValueError`, reject with exit `2`.
     - If any check in Phase 1 fails, `<unstash_root>/<name>` is removed and
       `pipebridge_unstash.py` exits `2` immediately; **zero bytes and zero directories**
       have been modified in `$GITHUB_WORKSPACE`.
   - **Phase 2 — Controlled Restoration, Destination Collisions, and Mid-Stream Archive/I/O Failure Contract**:
     - **Destination collisions with existing regular files**: If `target` already exists
       in `$GITHUB_WORKSPACE` as a regular non-symlink file, it is overwritten (matching
       Jenkins `unstash` and existing single-job `pipebridge_unstash.py`).
     - For each prevalidated `(member, dst_file, rel)` ($k = 1 \dots N$):
       - Set `temp_path = dst_file.parent / f".pipebridge-unstash-{uuid.uuid4().hex}.tmp"`.
       - Inside `try ... except ARCHIVE_ERRORS as exc:`:
         1. Create parent directories `dst_file.parent.mkdir(parents=True, exist_ok=True)`.
         2. Re-verify `not dst_file.parent.is_symlink()` and `not dst_file.is_symlink()`.
         3. Open `src_stream = tf.extractfile(member)` (if `src_stream is None`, raise
            `tarfile.ReadError(f"cannot extract member {member.name}")`) and stream its
            full decompressed contents in chunks to `temp_path`, verifying that the
            number of bytes written equals `member.size` (if fewer bytes are read before
            EOF, raise `EOFError(f"truncated archive member {member.name}")`).
         4. Apply sanitized file permissions `os.chmod(temp_path, member.mode & 0o0777)`
            (restoring executable bits such as `0o755` while preventing
            setuid/setgid/sticky bits).
         5. Atomically commit the file via `os.replace(temp_path, dst_file)`.
       - **Exact Failure Contract on Phase 2 `ARCHIVE_ERRORS` (Truncated/Corrupt Payload or I/O Error on File $k$)**:
         - A `.tar.gz` archive whose tar headers are intact can pass Phase 1
           `tf.getmembers()` and fail during Phase 2 while decompressing member $k$'s
           data blocks or verifying the gzip CRC32/ISIZE trailer (raising `EOFError`,
           `zlib.error`, `gzip.BadGzipFile`, `tarfile.ReadError`, `tarfile.StreamError`,
           or `OSError`).
         - When any exception in `ARCHIVE_ERRORS` occurs on file $k$:
           1. **Temporary-file and staging cleanup**: `temp_path.unlink(missing_ok=True)`
              is always executed before returning, guaranteeing that **zero
              `.pipebridge-unstash-*.tmp` temporary files remain in
              `$GITHUB_WORKSPACE`**, and `<unstash_root>/<name>` is removed via
              `shutil.rmtree(..., ignore_errors=True)`.
           2. **State of failing file $k$**: Because `os.replace(temp_path, dst_file)` is
              called only after all `member.size` bytes of file $k$ have been
              decompressed into `temp_path` and `chmod` has succeeded, a truncation or
              decompression error on file $k$ **never leaves `dst_file` half-written or
              corrupted** (if `dst_file` did not exist, it remains absent; if `dst_file`
              existed prior to `unstash`, its previous bytes remain intact).
           3. **State of previously restored files $1 \dots k-1$**: Files $1 \dots k-1$
              that were already completely decompressed and committed via `os.replace`
              before file $k$ failed **remain on disk in `$GITHUB_WORKSPACE`** (multi-file
              restoration into a live workspace does not snapshot or roll back
              already-committed files $1 \dots k-1$, matching single-job
              `pipebridge_unstash.py`). Files $k+1 \dots N$ are not processed.
           4. **Clear nonzero diagnostic**: Print
              `pipebridge-unstash: failed restoring '<rel>' from stash '<name>': <exc>`
              to `stderr` and exit `1` immediately, failing the workflow step and job.
     - After all $N$ files in Phase 2 succeed, remove `<unstash_root>/<name>` so a
       subsequent `unstash` in the same job starts from a clean staging directory.

9. **Runner Temp Cleanup vs. GitHub Artifact Retention**:
   - **Runner-local cleanup**: Every multi-job or matrix job that executes any local or
     cross-job `stash` or `unstash` emits the final cleanup step removing that job's
     scoped temporary root (plus any legacy `pipebridge-stash` directory):
     ```yaml
     - name: Remove pipebridge stash
       if: always()
       continue-on-error: true
       env:
         PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
       run: python3 -c 'import os, shutil; shutil.rmtree(os.environ["PIPEBRIDGE_STASH_ROOT"], ignore_errors=True)'
     ```
     (For matrix jobs, `PIPEBRIDGE_STASH_ROOT` includes `-${{ strategy.job-index }}`; for
     legacy single-job sequential workflows, the exact existing cleanup command string in
     [`src/pipebridge/workflow.py`](../src/pipebridge/workflow.py) line 385 is preserved
     verbatim for byte-identity.)
   - **GitHub Artifact Retention**: Unlike Jenkins stashes (which live only in the
     controller's build directory for the duration of the build), artifacts uploaded via
     `actions/upload-artifact` persist in GitHub Actions storage after the workflow run
     completes and are downloadable by anyone with repository `actions: read` access
     until retention expires
     ([GitHub Docs — Storing and sharing data from a workflow](https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/storing-and-sharing-data-from-a-workflow)).
     Pipebridge sets `retention-days: 1` (the minimum supported retention period) and
     emits `PB-ASSUME-ARTIFACT-STASH` (**proposed**, severity `info`) on every cross-job
     `stash` step so operators review what files are stashed.

---

### 4.6 Environment Scope, Precedence, and Secret Injection

**Decision: Coalesced sequential stages (and sequential inner stages inside a `matrix`) retain their `stage.env` on their own step-level `env:` blocks so variables never leak across stages in the same job. Precedence across pipeline, enclosing stage, matrix coordinates, branch/inner stage, and step-scoped credentials is strictly ordered, preserving all collision checks.**

1. **Why Coalesced Stages Must Keep `stage.env` at Step Level**:
   - Suppose sequential stages `Stage A` (`environment { MODE = 'a'; ONLY_A = '1' }`) and
     `Stage B` (`environment { MODE = 'b' }`) are coalesced into a single upstream job
     `stage-a` (or run sequentially as inner stages inside a `matrix` cell).
   - If `stage.env` were lifted to the job-level `env:` block, `MODE = 'b'` would
     overwrite `MODE = 'a'` for `Stage A`'s steps, and `ONLY_A = '1'` would leak into
     `Stage B`'s steps!
   - Therefore, every stage's own `stage.env` is always emitted on the **step-level
     `env:`** of that stage's translated steps, matching existing
     [`src/pipebridge/workflow.py`](../src/pipebridge/workflow.py) lines 312–318.

2. **Environment Scope Hierarchy and Precedence (Lowest to Highest)**:

| Precedence (1 = Lowest, 5 = Highest) | Jenkins Source Scope | Generated GitHub Actions Location | Value Escaping Rule |
| :---: | :--- | :--- | :--- |
| **1 (Lowest)** | `pipeline { environment { K = 'v' } }` | `jobs.<job_id>.env:` on every job | `_yaml_scalar(escape_github_expressions(v))` |
| **2** | Enclosing `parallel` or `matrix` parent `stage('P') { environment { K = 'v' } }` | `jobs.<job_id>.env:` on each child branch job or the matrix job (overrides Scope 1 if `K` is redefined) | `_yaml_scalar(escape_github_expressions(v))` |
| **3** | Matrix axis coordinates `axes { axis { name 'A'; values ... } }` | `jobs.<matrix_job_id>.env:` as `A: ${{ matrix.A }}` | Trusted generated expression `${{ matrix.A }}` (not passed through `escape_github_expressions`) |
| **4** | Coalesced sequential `stage`, parallel branch `stage`, or matrix inner `stage` `environment { K = 'v' }` | `jobs.<job_id>.steps[*].env:` on every step belonging to that stage (GitHub Actions step `env:` overrides job `env:`) | `_yaml_scalar(escape_github_expressions(v))` |
| **5 (Highest)** | Step-scoped `withCredentials([string(credentialsId: '...', variable: 'VAR')])` | `jobs.<job_id>.steps[*].env:` **only** on the steps inside that `withCredentials` block | Trusted generated expression `${{ secrets.MAPPED_NAME }}` |

3. **Collision Rules**:
   - **Intra-block duplicate environment variable**: Defining the same variable name `K`
     more than once inside the same `environment { ... }` block is rejected with
     `PB-SYNTAX` (`Duplicate environment variable '<K>' in environment block`) and marks
     that scope blocked.
   - **Matrix axis vs. `environment` collision**: A matrix axis name `A` (Scope 3) must
     not collide (exact or case-insensitive match) with any environment variable in
     `pipeline.env` (Scope 1), the enclosing matrix stage's `env` (Scope 2), or any inner
     matrix stage's `env` (Scope 4). Any collision is rejected with `PB-MATRIX`
     (`Matrix axis '<A>' collides with environment variable '<K>'`), preventing an
     `environment` block from silently shadowing a matrix axis coordinate.
   - **Credential binding vs. environment/axis collision (`_variable_collides`)**:
     Existing collision checking in [`src/pipebridge/parser.py`](../src/pipebridge/parser.py)
     line 2850 is preserved and extended across all active scopes: if a `withCredentials`
     binding variable `VAR` matches any variable name in Scope 1 (`pipeline.env`),
     Scope 2 (enclosing `parallel`/`matrix` stage `env`), Scope 3 (matrix axis names),
     or Scope 4 (branch/inner/coalesced `stage.env`), pipebridge records the binding with
     `status=STATUS_UNSUPPORTED`, emits `PB-CRED` (`"variable '<VAR>' collides with an environment variable of the same name"`),
     and marks the stage blocked.
   - **Step-Only Secret Injection**: Secrets are **never** emitted at workflow-level or
     job-level `env:`. Even inside a parallel branch job that has only a single step,
     `${{ secrets.<NAME> }}` is emitted exclusively on that step's `env:` block.

---

### 4.7 Runner Mapping and Runner Tool Requirements

**Decision: Static agent mapping is retained and extended to parallel branch jobs and enclosing matrix stages. Literal labels are preserved verbatim (`agent { label 'linux-gpu' }` -> `runs-on: [self-hosted, linux-gpu]`). Matrix axis names (`OS`, `PLATFORM`) and axis values (`ubuntu-latest`, `macos-latest`) never implicitly select runners.**

1. **Exact Literal Label Preservation**:
   - Following [`docs/v0.3.0-agent-label-design.md`](v0.3.0-agent-label-design.md) and
     [`src/pipebridge/parser.py`](../src/pipebridge/parser.py) lines 1552–1640, an
     accepted `agent { label '<literal>' }` block must contain a single non-interpolated
     `STRING_SQ` or `STRING_DQ` literal matching `_LABEL_RE`
     (`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`) and not equal to `self-hosted` in any casing.
   - The decoded label is emitted **verbatim, character-for-character and case-preserved**:
     - `agent { label 'linux-gpu' }` -> `runs-on: [self-hosted, linux-gpu]`
     - `agent { label 'NodeJS' }` -> `runs-on: [self-hosted, NodeJS]`
     - `agent { label '1.2' }` -> `runs-on: [self-hosted, "1.2"]`
   - Pipebridge **never** strips prefixes, splits on hyphens, or rewrites `linux-gpu` to
     `gpu`.

2. **No Implicit Axis-to-Runner Mapping**:
   - Matrix axis names such as `OS`, `PLATFORM`, `RUNNER`, or `IMAGE` — and axis values
     such as `'ubuntu-latest'`, `'macos-latest'`, or `'windows-latest'` — are treated
     strictly as matrix coordinate strings and environment variables.
   - They **never** cause pipebridge to emit `runs-on: ${{ matrix.OS }}` or
     `runs-on: ${{ matrix.PLATFORM }}`.
   - Why? In Jenkins, declaring `axis { name 'OS'; values 'ubuntu-latest', 'macos-latest' }`
     under `agent any` only sets the environment variable `OS` inside each cell; it does
     not select a runner unless an `agent` directive explicitly references `${OS}`.
     Furthermore, an interpolated agent label `agent { label "${OS}" }` in Jenkins
     selects a Jenkins node label, which has no guaranteed 1-to-1 correspondence with
     GitHub-hosted or self-hosted runner labels. Therefore, `agent { label "${OS}" }`
     remains a `PB-INTERP` + `PB-AGENT` blocker, and static `agent` mapping is used for
     all jobs.

3. **Supported `agent` Declarations by Scope**:

| Scope | `agent` Directive | Generated `runs-on` | Findings |
| :--- | :--- | :--- | :--- |
| `pipeline` root | `agent any` | Default `runs-on: ubuntu-latest` for jobs without a branch/matrix override | `PB-ASSUME-RUNNER` (info) |
| `pipeline` root | `agent { label 'linux-gpu' }` | Default `runs-on: [self-hosted, linux-gpu]` for jobs without a branch/matrix override | `PB-ASSUME-RUNNER-LABEL` (info) |
| `pipeline` root | `agent none` or unsupported agent (`docker`, `dockerfile`, `kubernetes`, `node`, expression label) | Skeleton `runs-on: ubuntu-latest` (all jobs disabled `if: false`) | `PB-AGENT` (blocker; plus `PB-INTERP` if interpolated) |
| Coalesced sequential `stage` | `agent any` | Inherits pipeline `runs-on` (existing no-op) | None |
| Coalesced sequential `stage` | `agent { label '...' }` or other custom agent | Stage blocked; all jobs disabled `if: false` | `PB-AGENT` (blocker): sequential stages share one job runner |
| Enclosing `parallel` parent `stage` | Any `agent` directive | Stage blocked; all jobs disabled `if: false` | `PB-AGENT` (blocker): specify `agent` at pipeline level or on individual parallel branches |
| `parallel` branch `stage` | Omitted | Inherits pipeline-level `runs-on` | Covered by pipeline-level runner assumption |
| `parallel` branch `stage` | `agent any` | `runs-on: ubuntu-latest` on that branch job | `PB-ASSUME-RUNNER` (info) at the branch `agent` span |
| `parallel` branch `stage` | `agent { label 'linux-gpu' }` | `runs-on: [self-hosted, linux-gpu]` on that branch job | `PB-ASSUME-RUNNER-LABEL` (info) at the branch `agent` span |
| Enclosing `matrix` parent `stage` | Omitted / `agent any` / `agent { label 'linux-gpu' }` | Inherits pipeline `runs-on`, or sets `runs-on: ubuntu-latest` / `runs-on: [self-hosted, linux-gpu]` on the matrix job | `PB-ASSUME-RUNNER` or `PB-ASSUME-RUNNER-LABEL` (info) when explicitly declared on the stage |
| Inner `stage` inside `matrix { stages { ... } }` | Any `agent` directive (including `agent { label "${OS}" }`) | Stage blocked; all jobs disabled `if: false` | `PB-AGENT` (blocker; plus `PB-INTERP` if interpolated) |

4. **Runner Tool and Environment Requirements**:
   - Every target runner executing a generated job (whether GitHub-hosted `ubuntu-latest`
     or a self-hosted runner matched by `runs-on: [self-hosted, <label>]`) must provide:
     1. **`bash`**: Required by `defaults.run.shell: bash` and explicit
        `bash --noprofile --norc -eo pipefail` invocations for generated shared-library
        and postlude-helper scripts (`<output>/scripts/.../*.sh`).
     2. **`python3`** (Python 3.10+ standard library including `os`, `sys`, `shutil`,
        `stat`, `pathlib`, `re`, `tarfile`, `uuid`): Required whenever any local or
        cross-job `stash` / `unstash` step or stash cleanup step is emitted in that job.
     3. **Git and GitHub Actions Runner Environment**: `$GITHUB_WORKSPACE`,
        `$RUNNER_TEMP` (`${{ runner.temp }}`), and compatibility with
        `actions/checkout@v7.0.1`, `actions/upload-artifact@v4.6.2`, and
        `actions/download-artifact@v4.3.0`.
   - Pipebridge does not probe self-hosted runners; these requirements are recorded via
     `PB-ASSUME-RUNNER`, `PB-ASSUME-RUNNER-LABEL`, and `PB-ASSUME-SHELL`.

---

### 4.8 Matrix Semantics, Surviving Cell Computation, and Cell Identities

**Decision: Matrix axis values must be non-interpolated string literals. Pipebridge computes the exact set of surviving coordinate combinations $\mathcal{C}_{\text{surviving}}$ after applying overlapping, partial, and multi-value exclusions, enforces $1 \le |\mathcal{C}_{\text{surviving}}| \le 256$, and derives deterministic collision-free cell identities using canonical JSON + SHA-256.**

1. **Axis Naming and Environment-Name Restrictions**:
   - Each `axis` inside `axes { ... }` must declare `name '<literal>'` where `<literal>`
     is a non-interpolated single- or double-quoted string matching:
     `^[A-Za-z_][A-Za-z0-9_]{0,63}$`.
   - **Reserved prefix restriction**: Axis names starting with `GITHUB_` or `RUNNER_`
     (compared case-insensitively) are rejected with `PB-MATRIX` (matching
     `valid_variable()` in [`src/pipebridge/credentials.py`](../src/pipebridge/credentials.py)).
   - **Reserved keyword restriction**: Because GitHub Actions `strategy.matrix` reserves
     `include` and `exclude` as configuration keys
     ([GitHub Actions — `strategy.matrix`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idstrategymatrix)),
     and workflow contexts should not be shadowed, any axis name whose case-folded value
     (`name.casefold()`) is in:
     `{"include", "exclude", "matrix", "strategy", "env", "job", "steps", "runner", "needs", "inputs", "secrets", "github"}`
     is rejected with `PB-MATRIX` (`"Matrix axis name '<name>' is reserved and cannot be used as a matrix axis."`).
   - **Duplicate axis names**: Duplicate axis names within `axes { ... }`, compared
     **case-insensitively** (`name.casefold()`), are rejected with `PB-MATRIX`
     (`"Duplicate matrix axis '<name>'."`).

2. **Literal String Axis Values and YAML Quoting**:
   - Every value in `values '<v1>', '<v2>', ...` (both in `axes` and in `excludes`) must
     be a non-interpolated single- or double-quoted string literal (`STRING_SQ` or
     `STRING_DQ`).
   - Interpolated strings (`"${VAR}"`) emit `PB-INTERP` (and block the stage); unquoted
     numbers, unquoted booleans, identifiers, or triple-quoted strings emit `PB-SYNTAX` /
     `PB-MATRIX`.
   - Values must be non-empty (`""` is rejected with `PB-MATRIX`) and must not contain
     control characters (`ord(ch) < 32 or ord(ch) == 127`).
   - **Duplicate values within an axis**: Repeating the same value within a single
     `axis { name '<A>'; values ... }` declaration (e.g. `values '18', '18'`) is rejected
     with `PB-MATRIX` (`"Matrix axis '<A>' contains duplicate value '<val>'."`).
   - **YAML String Quoting**: In generated YAML, every matrix axis value and exclude
     value is serialized as a double-quoted JSON/YAML string scalar
     (`json.dumps(escape_github_expressions(val), ensure_ascii=False)`), ensuring values
     such as `"3.10"`, `"18"`, `"true"`, `"false"`, `"on"`, `"off"`, `"yes"`, `"no"`, and
     `"null"` are always parsed as strings by YAML 1.1 and YAML 1.2 parsers (never floats
     like `3.1`, integers, booleans, or nulls).

3. **Exclusion Semantics (`excludes { exclude { ... } }`)**:
   - Each `exclude { ... }` block specifies one or more `axis { name '<A>'; values '<v1>'[, '<v2>', ...] }` clauses:
     - **Unknown axis**: Referencing an axis `<A>` not declared in `axes { ... }` is
       rejected with `PB-MATRIX` (`"Matrix exclude references unknown axis '<A>'."`).
     - **Duplicate axis in one `exclude`**: Referencing the same axis `<A>` twice inside
       the same `exclude { ... }` block is rejected with `PB-MATRIX`
       (`"Duplicate axis '<A>' in matrix exclude block."`).
     - **Unknown or duplicate value in `exclude`**: Every value listed for axis `<A>` in
       an `exclude` block must exist in axis `<A>`'s declared `values` list (otherwise
       `PB-MATRIX`: `"Matrix exclude for axis '<A>' references undeclared value '<val>'."`),
       and cannot be repeated within the same exclude axis clause (`PB-MATRIX`).
     - **`notValues`**: Rejected with `PB-MATRIX`
       (`"Matrix exclude directive 'notValues' is not supported; list excluded literal values with 'values'."`).
   - **Matching Semantics (Intersection of Clauses, Union of Excludes)**:
     - Let the declared axes in source order be $(A_1, V_1), \dots, (A_k, V_k)$.
     - An `exclude` block $E$ defines a partial or full map from a subset of axes
       $D_E \subseteq \{A_1, \dots, A_k\}$ ($D_E \neq \emptyset$) to non-empty value
       subsets $W_{E, a} \subseteq V_a$ for each $a \in D_E$.
     - A coordinate tuple $c = (c_{A_1}, \dots, c_{A_k}) \in V_1 \times \dots \times V_k$
       matches $E$ iff:
       $$\forall a \in D_E:\quad c_a \in W_{E, a}$$
       - **Partial exclusions**: If $E$ omits an axis $A_j \notin D_E$, $A_j$ is
         unconstrained in $E$ (matches all values in $V_j$).
       - **Multi-value exclusions**: If $|W_{E, a}| > 1$ for one or more axes $a \in D_E$,
         $E$ matches the Cartesian product $\prod_{a \in D_E} W_{E, a}$ across the
         unspecified axes.
       - **Overlapping exclusions**: Multiple `exclude` blocks $E_1, \dots, E_m$ may
         match the same cell $c$; a cell is excluded if it matches **at least one**
         $E_r \in \{E_1, \dots, E_m\}$.
   - **Lowering to GitHub Actions `strategy.matrix.exclude:`**:
     - Each GitHub Actions `strategy.matrix.exclude` list item maps axis names to single
       scalar values (partial mappings are supported natively by GitHub Actions
       `strategy.matrix.exclude`).
     - Therefore, each Jenkins `exclude` block $E$ is lowered by expanding the Cartesian
       product of its specified axis value lists $\prod_{a \in D_E} W_{E, a}$ in axis
       declaration order, deduplicating identical scalar dicts while preserving first-seen
       order:
       ```yaml
       exclude:
         - OS: "macos-latest"
           PYTHON_VERSION: "3.10"
       ```

4. **Bounded Expansion and Surviving Cell Count Computation**:
   - **Step 1 — Raw Cartesian Product Cap**:
     - Compute the raw combination count $N_{\text{raw}} = \prod_{i=1}^{k} |V_i|$.
     - To prevent combinatorial memory exhaustion during static analysis, define
       `MAX_RAW_MATRIX_COMBINATIONS = 4096`. If $N_{\text{raw}} > 4096$, abort expansion
       immediately and emit blocker `PB-MATRIX-LIMIT` (**proposed**, severity `blocker`):
       `"Matrix stage '<stage>' expands to <N_raw> raw combinations, exceeding the static analysis cap of 4096."`
   - **Step 2 — Exact Surviving Cell Filtering**:
     - Generate all tuples $c \in V_1 \times \dots \times V_k$ in lexicographical source
       order and filter out every tuple matching any $E_r$:
       $$\mathcal{C}_{\text{surviving}} = [\, c \in V_1 \times \dots \times V_k \mid \neg \exists r \in \{1 \dots m\},\; \forall a \in D_{E_r},\; c_a \in W_{E_r, a} \,]$$
     - **Never estimate $|\mathcal{C}_{\text{surviving}}|$ by subtracting $m$ (the number
       of `exclude` blocks) from $N_{\text{raw}}$**, because overlapping excludes eliminate
       fewer than $m$ cells, while partial or multi-value excludes eliminate more than $m$
       cells.
   - **Step 3 — Surviving Cell Bounds ($1 \le |\mathcal{C}_{\text{surviving}}| \le 256$)**:
     - **Zero surviving cells**: If $|\mathcal{C}_{\text{surviving}}| == 0$, emit blocker
       `PB-MATRIX` (`"Matrix stage '<stage>' has 0 surviving cells after applying excludes."`).
     - **GitHub Actions 256-cell limit**: GitHub Actions permits at most 256 cells per
       matrix job ([GitHub Actions — `strategy.matrix`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idstrategymatrix)).
       If $|\mathcal{C}_{\text{surviving}}| > 256$, emit blocker `PB-MATRIX-LIMIT`
       (**proposed**, severity `blocker`):
       `"Matrix stage '<stage>' has <len(C_surviving)> surviving cells after applying excludes, exceeding the GitHub Actions limit of 256 jobs per matrix."`

5. **Deterministic, Collision-Checked Cell Identities**:
   - Simple hyphen-joined coordinate strings (such as `f"{c['A']}-{c['B']}"`) are
     **not collision-free**: cell `("a-b", "c")` and cell `("a", "b-c")` both join to
     `"a-b-c"`.
   - For every surviving cell $c = ((A_1, v_1), \dots, (A_k, v_k))$, pipebridge serializes
     the ordered `(axis, value)` pairs as canonical JSON:
     ```python
     canonical = json.dumps([[a, v] for a, v in cell], separators=(",", ":"), ensure_ascii=False)
     full_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
     slug = "-".join(
         f"{a.lower()}_{re.sub(r'[^a-zA-Z0-9]+', '_', v).strip('_')[:16]}"
         for a, v in cell
     )[:48]
     ```
   - While `canonical` is an injective encoding over ordered `(axis, value)` pairs (so
     `[["A","a-b"],["B","c"]]` and `[["A","a"],["B","b-c"]]` are distinct byte strings),
     a truncated 12-hex-character SHA-256 prefix (`full_digest[:12]`) is **not**
     mathematically guaranteed collision-free across arbitrary inputs.
   - Therefore, `assign_cell_ids(surviving_cells)` enforces uniqueness across all
     surviving cells in the matrix using the exact same two-stage collision-resolution
     algorithm as `assign_artifact_names` (§4.5.4):
     1. Start with digest prefix length $k = 12$:
        $\text{cand}_k(c) = \texttt{"cell-"} \mathbin{\Vert} \text{slug}(c) \mathbin{\Vert} \texttt{"-"} \mathbin{\Vert} \text{full\_digest}(c)[:k]$.
     2. **Prefix Extension**: If any two distinct surviving cells produce the same
        $\text{cand}_k(c)$ (or the same digest prefix $\text{full\_digest}(c)[:k]$),
        increase $k$ in steps of 4 ($12 \to 16 \to 20 \to \dots \to 64$) until all cell
        IDs in the matrix are unique.
     3. **Full-Digest Fallback Disambiguation**: If a collision remains at $k = 64$ (for
        example, under a forced-collision test stub that returns identical 64-character
        digests), preserve the first cell in lexicographical declaration order and append
        a deterministic 1-based ordinal suffix `-2`, `-3`, … to subsequent colliding cell
        IDs.

---

### 4.9 Graph-Wide Blockers, Legacy Path Selection, Reporting, and Validation

**Decision: Any migration blocker anywhere in the pipeline disables EVERY generated job with `if: false`. Legacy single-job generation is selected strictly by the absence of `parallel` and `matrix` constructs. Reporting and validation cover multi-job and matrix workflows without weakening existing exit codes (`0`, `1`, `2`).**

1. **Graph-Wide Blocker Invariant (No Runnable Partial Migration)**:
   - Whenever `analysis.conversion_blocked` is true (`len(blockers) > 0` or
     `analysis.library_emission_deferred`), **every** generated job in `jobs:` receives:
     ```yaml
     # Disabled by pipebridge: <N> blocker(s) (<CODES>).
     # This condition is a literal false: the job never runs until a human removes it.
     if: false
     ```
   - Even if a blocker occurs only in the third stage (`Package`) or only in one branch
     of a `parallel` stage (`Verify -> Lint`), `build`, `verify-unit-tests`,
     `verify-lint`, and `package` are **all** disabled with `if: false`.
   - Within the disabled workflow draft:
     - Unblocked stages still emit their translated steps for human review.
     - Blocked stages emit the existing `[NOT MIGRATED] <Stage Name>` placeholder step
       (`echo ... >&2; exit 1`) with root-call-site blocker attribution
       (`_stage_blocker_codes()`).
     - Pipeline-level blockers (`pipeline.blocked == True`) reduce every job in the
       draft to a disabled placeholder skeleton.
   - **Script emission on blocked conversions**:
     - Matching existing behavior in [`src/pipebridge/cli.py`](../src/pipebridge/cli.py)
       and [`docs/shared-library-migration-design.md`](shared-library-migration-design.md)
       §9: when the **only** blocker(s) are readiness/acknowledgement gates
       (`PB-CRED-SETUP` and/or proposed `PB-WORKSPACE-TRANSFER`), lowered steps and their
       referenced `<output>/scripts/...` files remain in the disabled draft for operator
       inspection. When a stage or pipeline is blocked by a source/resolution blocker
       (`PB-LIB-CALL`, `PB-INTERP`, `PB-SCRIPT`, `PB-PARALLEL-FAILFAST`, `PB-MATRIX`,
       `PB-STASH-MISSING`, `PB-STASH-AMBIGUOUS`, etc.), the blocked stage's steps are
       cleared (`stage.steps.clear()`) and no scripts are emitted for cleared stages.

2. **Selecting the Legacy Single-Job Generation Path**:
   - In [`src/pipebridge/model.py`](../src/pipebridge/model.py) (**proposed** additions):
     ```python
     @dataclass(frozen=True)
     class MatrixAxis:
         name: str
         values: tuple[str, ...]
         span: Span

     @dataclass(frozen=True)
     class MatrixExclude:
         axes: tuple[tuple[str, tuple[str, ...]], ...]
         span: Span

     @dataclass(frozen=True)
     class MatrixConfig:
         axes: tuple[MatrixAxis, ...]
         excludes: tuple[MatrixExclude, ...]
         expanded_excludes: tuple[dict[str, str], ...]
         fail_fast: bool
         raw_combinations: int
         surviving_cells: tuple[tuple[tuple[str, str], ...], ...]
         span: Span

     @dataclass
     class JobNode:
         id: str
         name: str
         kind: str  # "sequential" | "parallel_branch" | "matrix"
         needs: list[str]
         runs_on: list[str]
         env: list[EnvVar]
         stages: list[Stage]
         matrix: MatrixConfig | None = None
         blocked: bool = False

     @dataclass
     class JobGraph:
         jobs: list[JobNode]
         is_legacy_sequential: bool = True
     ```
   - `job_graph.is_legacy_sequential` is `True` **if and only if** the pipeline contains
     zero `parallel` constructs and zero `matrix` constructs.
   - When `job_graph.is_legacy_sequential` is `True`:
     - `generate_workflow()` executes the existing single-job code path (`migrated-pipeline`),
       producing **100% byte-identical output** for every existing sequential pipeline.
   - When `job_graph.is_legacy_sequential` is `False` (even if `len(job_graph.jobs) == 1`,
     as in a pipeline containing a single top-level `matrix` stage):
     - `generate_workflow()` uses the multi-job/matrix code path, emits the slugified job
       ID (e.g. `cross-matrix`), emits `strategy:` for matrix jobs, requires
       `--workspace-contract`, and omits `PB-SINGLE-JOB` for separated jobs.

3. **Validation Behavior (`validate_generated_workflow`)**:
   - Before writing any file to disk, [`src/pipebridge/validation.py`](../src/pipebridge/validation.py)
     validates the complete rendered workflow text:
     1. `validate_yaml_text(workflow_text)` verifies `yaml.safe_load(workflow_text)`.
     2. `run_actionlint()` runs `actionlint -no-color -format "{{json .}}"` on a
        temporary file.
        - When `disabled=True` (`analysis.conversion_blocked`), `ignore` includes
          `'constant expression "false" in condition'`, covering `if: false` across all
          jobs in the workflow.
        - When any job in `workflow_text` uses `runs-on: [self-hosted, ...]`, `ignore`
          includes `'label ".+" is unknown'`.
        - `actionlint` statically validates all job IDs, `needs:` DAG edges (including
          cycle and unknown-job checks), `strategy.matrix` axes, `exclude:` mappings,
          `${{ matrix.<AXIS> }}` expressions, and `actions/upload-artifact` /
          `actions/download-artifact` inputs.
        - Any structural `actionlint` error raises `ValidationError` -> CLI exit `1`
          with no files written.

4. **Report Schema Extensions (`migration-report.json` and `migration-report.md`, Proposed)**:
   - Existing top-level keys (`tool`, `generated_at`, `source`, `exit_code`, `summary`,
     `findings`, `blockers`, `assumptions`, `translated`, `credentials`, `libraries`,
     `validation`) and their semantics remain unchanged.
   - Two additive top-level keys (**proposed**) are included:
     - `"jobs"`: list of job objects in workflow emission order:
       ```json
       [
         {
           "id": "cross-matrix",
           "kind": "matrix",
           "needs": [],
           "runs_on": ["ubuntu-latest"],
           "disabled": false,
           "stages": ["Setup", "Test"],
           "matrix": {
             "fail_fast": false,
             "axes": [
               {"name": "OS", "values": ["ubuntu-latest", "macos-latest"]},
               {"name": "NODE_VERSION", "values": ["18", "20"]}
             ],
             "excludes": [
               {"OS": "macos-latest", "NODE_VERSION": "18"}
             ],
             "raw_combinations": 4,
             "surviving_cells": 3,
             "cell_ids": [
               "cell-os_ubuntu_latest-node_version_18-5f8c3e19a1b2",
               "cell-os_ubuntu_latest-node_version_20-9a0d4b21c4e8",
               "cell-os_macos_latest-node_version_20-2c7e1f84d3a9"
             ]
           },
           "stashes_produced": [],
           "stashes_consumed": []
         }
       ]
       ```
     - `"workspace_contract"`: object recording workspace contract status and the
       expected contract template:
       ```json
       {
         "required": true,
         "supplied": true,
         "acknowledged": true,
         "status": "resolved",
         "expected_jobs": {
           "cross-matrix": {
             "produces_stashes": [],
             "consumes_stashes": []
           }
         }
       }
       ```

5. **Summary of Proposed Finding Codes**:

| Code (Proposed) | Severity | Construct | Trigger Condition |
| :--- | :---: | :--- | :--- |
| `PB-PARALLEL-FAILFAST` | `blocker` | `parallel failFast` / `parallelsAlwaysFailFast` | `failFast true` on a heterogeneous `parallel` stage, or pipeline-level `options { parallelsAlwaysFailFast() }`. |
| `PB-WORKSPACE-TRANSFER` | `blocker` | `workspace isolation contract` | Pipeline uses `parallel` or `matrix` (isolated job workspaces), and `--workspace-contract` is omitted, has `isolated_jobs_acknowledged: false`, or does not match every generated job's ID and cross-job `produces_stashes` / `consumes_stashes`. |
| `PB-STASH-MISSING` | `blocker` | `cross-job unstash step` | In a multi-job workflow, `unstash '<name>'` has no earlier `stash '<name>'` in the same job or any dominating upstream job in `needs:`. |
| `PB-STASH-AMBIGUOUS` | `blocker` | `cross-job stash step` | Duplicate `stash '<name>'` across multiple jobs in a multi-job graph, or `stash '<name>'` inside a `matrix` stage consumed by a downstream job outside the matrix. |
| `PB-MATRIX-LIMIT` | `blocker` | `matrix cell expansion limit` | Matrix raw Cartesian product exceeds `4096` combinations or surviving cells after exclusions exceed GitHub Actions' `256`-job limit. |
| `PB-ASSUME-WORKSPACE-ISOLATION` | `info` | `workspace isolation acknowledgement` | Operator supplied a valid `--workspace-contract` acknowledging that jobs must not rely on another job's filesystem state beyond explicit cross-job stash transfers. |
| `PB-WORKSPACE-CONTRACT-UNUSED` | `info` | `workspace contract` | An entry in `--workspace-contract` `jobs` is not a generated job ID in this pipeline. |
| `PB-ASSUME-ARTIFACT-STASH` | `info` | `artifact-backed cross-job stash` | A cross-job `stash` was lowered to a validated `.tar.gz` archive uploaded via `actions/upload-artifact` with `retention-days: 1`. |

---

## 5. Runnable Acceptance Examples

### 5.1 Build -> Parallel Unit/Lint -> Package (Validated Archive Transport & Executable Mode)

Source fixture: [`examples/parallel-matrix/success/build-parallel-package.Jenkinsfile`](../examples/parallel-matrix/success/build-parallel-package.Jenkinsfile)

```groovy
pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && printf "%s\\n" "#!/usr/bin/env bash" "printf binary-payload" > dist/app.bin && chmod +x dist/app.bin'
                stash name: 'dist-bin', includes: 'dist/**', excludes: 'dist/*.tmp'
            }
        }
        stage('Verify') {
            parallel {
                stage('Unit Tests') {
                    environment {
                        TEST_TYPE = 'unit'
                    }
                    steps {
                        unstash 'dist-bin'
                        sh 'test -x dist/app.bin && test "$(./dist/app.bin)" = "binary-payload" && echo "${TEST_TYPE} tests succeeded"'
                    }
                }
                stage('Lint') {
                    environment {
                        TEST_TYPE = 'lint'
                    }
                    steps {
                        sh 'echo "${TEST_TYPE} checks succeeded"'
                    }
                }
            }
        }
        stage('Package') {
            steps {
                unstash 'dist-bin'
                sh 'test -x dist/app.bin && tar -czf dist/app.tar.gz dist/app.bin'
            }
        }
    }
}
```

Operator workspace contract ([`examples/parallel-matrix/success/build-parallel-package.workspace-contract.json`](../examples/parallel-matrix/success/build-parallel-package.workspace-contract.json)):

```json
{
  "schema_version": 1,
  "isolated_jobs_acknowledged": true,
  "jobs": {
    "build": {
      "produces_stashes": ["dist-bin"],
      "consumes_stashes": []
    },
    "verify-unit-tests": {
      "produces_stashes": [],
      "consumes_stashes": ["dist-bin"]
    },
    "verify-lint": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "package": {
      "produces_stashes": [],
      "consumes_stashes": ["dist-bin"]
    }
  }
}
```

When converted from the repository root with:

```sh
pipebridge convert examples/parallel-matrix/success/build-parallel-package.Jenkinsfile \
  --workspace-contract examples/parallel-matrix/success/build-parallel-package.workspace-contract.json \
  --output migration
```

pipebridge writes `migration/workflow.yml`, `migration/migration-report.md`,
`migration/migration-report.json`, `migration/scripts/pipebridge_stash.py`, and
`migration/scripts/pipebridge_unstash.py`. Note that `migration/scripts/...` must be
committed at those exact repository-relative paths when `migration/workflow.yml` is
copied to `.github/workflows/` so each job's `actions/checkout` populates
`migration/scripts/...` inside `$GITHUB_WORKSPACE`.

Generated `migration/workflow.yml`:

```yaml
# Generated by pipebridge 0.5.0 — DO NOT EDIT BY HAND.
# Source: build-parallel-package.Jenkinsfile (sha256: <sha256>)
#
# No migration blockers detected. Review the assumptions in the
# migration report before enabling this workflow.

name: Migrated Jenkins pipeline
on:
  workflow_dispatch:
permissions:
  contents: read
defaults:
  run:
    shell: bash

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source (implicit)
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: Build
        run: |2-
          mkdir -p dist && printf "%s\n" "#!/usr/bin/env bash" "printf binary-payload" > dist/app.bin && chmod +x dist/app.bin
      - name: Build (step 2)
        env:
          PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
        run: |2-
          python3 'migration/scripts/pipebridge_stash.py' --archive 'dist-bin' 'dist/**' 'dist/*.tmp'
      - name: Upload stash "dist-bin"
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2 (pinned to full commit SHA)
        with:
          name: pb-stash-dist-bin-83862666c1a2
          path: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}/stash-archive/dist-bin/stash.tar.gz
          retention-days: 1
          if-no-files-found: error
      - name: Remove pipebridge stash
        if: always()
        continue-on-error: true
        env:
          PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
        run: python3 -c 'import os, shutil; shutil.rmtree(os.environ["PIPEBRIDGE_STASH_ROOT"], ignore_errors=True)'

  verify-unit-tests:
    needs: [build]
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source (implicit)
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: Download stash "dist-bin"
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0 (pinned to full commit SHA)
        with:
          name: pb-stash-dist-bin-83862666c1a2
          path: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}/unstash-archive/dist-bin
      - name: Unit Tests
        env:
          PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
          TEST_TYPE: unit
        run: |2-
          python3 'migration/scripts/pipebridge_unstash.py' --archive 'dist-bin'
      - name: Unit Tests (step 2)
        env:
          TEST_TYPE: unit
        run: |2-
          test -x dist/app.bin && test "$(./dist/app.bin)" = "binary-payload" && echo "${TEST_TYPE} tests succeeded"
      - name: Remove pipebridge stash
        if: always()
        continue-on-error: true
        env:
          PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
        run: python3 -c 'import os, shutil; shutil.rmtree(os.environ["PIPEBRIDGE_STASH_ROOT"], ignore_errors=True)'

  verify-lint:
    needs: [build]
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source (implicit)
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: Lint
        env:
          TEST_TYPE: lint
        run: |2-
          echo "${TEST_TYPE} checks succeeded"

  package:
    needs: [verify-unit-tests, verify-lint]
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source (implicit)
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: Download stash "dist-bin"
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0 (pinned to full commit SHA)
        with:
          name: pb-stash-dist-bin-83862666c1a2
          path: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}/unstash-archive/dist-bin
      - name: Package
        env:
          PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
        run: |2-
          python3 'migration/scripts/pipebridge_unstash.py' --archive 'dist-bin'
      - name: Package (step 2)
        run: |2-
          test -x dist/app.bin && tar -czf dist/app.tar.gz dist/app.bin
      - name: Remove pipebridge stash
        if: always()
        continue-on-error: true
        env:
          PIPEBRIDGE_STASH_ROOT: ${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
        run: python3 -c 'import os, shutil; shutil.rmtree(os.environ["PIPEBRIDGE_STASH_ROOT"], ignore_errors=True)'
```

---

### 5.2 Two-Axis Matrix with Overlapping Exclusions and Static Runner Mapping

Source fixture: [`examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile`](../examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile)

```groovy
pipeline {
    agent any
    stages {
        stage('Cross-Matrix') {
            matrix {
                axes {
                    axis {
                        name 'OS'
                        values 'ubuntu-latest', 'macos-latest'
                    }
                    axis {
                        name 'NODE_VERSION'
                        values '18', '20'
                    }
                }
                excludes {
                    exclude {
                        axis {
                            name 'OS'
                            values 'macos-latest'
                        }
                        axis {
                            name 'NODE_VERSION'
                            values '18'
                        }
                    }
                }
                stages {
                    stage('Test Cell') {
                        steps {
                            sh 'echo "Testing target ${OS} with Node ${NODE_VERSION}"'
                        }
                    }
                }
            }
        }
    }
}
```

Note that although the axis is named `OS` and its values are `'ubuntu-latest'` and
`'macos-latest'`, pipebridge **does not** emit `runs-on: ${{ matrix.OS }}`. The
pipeline declares `agent any`, so `runs-on` is statically `ubuntu-latest`, and `OS` is
exposed solely as `OS: ${{ matrix.OS }}` in `jobs.cross-matrix.env:`.

Generated `migration/workflow.yml`:

```yaml
# Generated by pipebridge 0.5.0 — DO NOT EDIT BY HAND.
# Source: matrix-two-axis.Jenkinsfile (sha256: <sha256>)
#
# No migration blockers detected. Review the assumptions in the
# migration report before enabling this workflow.

name: Migrated Jenkins pipeline
on:
  workflow_dispatch:
permissions:
  contents: read
defaults:
  run:
    shell: bash

jobs:
  cross-matrix:
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        OS: ["ubuntu-latest", "macos-latest"]
        NODE_VERSION: ["18", "20"]
        exclude:
          - OS: "macos-latest"
            NODE_VERSION: "18"
    env:
      OS: ${{ matrix.OS }}
      NODE_VERSION: ${{ matrix.NODE_VERSION }}
    steps:
      - name: Checkout source (implicit)
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: Test Cell
        run: |2-
          echo "Testing target ${OS} with Node ${NODE_VERSION}"
```

---

### 5.3 Branch Failure, Sibling Continuation, and Fan-In Gating

- **Scenario**: In §5.1, suppose `verify-unit-tests` exits non-zero while `verify-lint`
  is running.
- **Sibling Behavior**: Because `verify-unit-tests` and `verify-lint` are independent
  jobs depending only on `needs: [build]`, `verify-lint` is not cancelled and runs to
  completion (`conclusion: success`).
- **Fan-In Gating**: Downstream job `package` declares
  `needs: [verify-unit-tests, verify-lint]`. Because GitHub Actions' default condition
  for a job with `needs:` is `success()`, `package` is skipped (`conclusion: skipped`).
- **Unsupported `failFast true` Blocked**: If the Jenkinsfile instead declares
  `stage('Verify') { failFast true; parallel { ... } }` (as in
  [`examples/parallel-matrix/negative/parallel-failfast.Jenkinsfile`](../examples/parallel-matrix/negative/parallel-failfast.Jenkinsfile))
  or pipeline-level `options { parallelsAlwaysFailFast() }`, pipebridge emits blocker
  `PB-PARALLEL-FAILFAST` (**proposed**), exits `2`, and disables **all** generated jobs
  (`build`, `verify-unit-tests`, `verify-lint`, `package`) with `if: false`.

---

### 5.4 Missing Stash Producer, Ambiguous Stash Producer, and Missing Workspace Contract

1. **Missing Stash Producer**
   ([`examples/parallel-matrix/negative/missing-artifact.Jenkinsfile`](../examples/parallel-matrix/negative/missing-artifact.Jenkinsfile)):
   - `Verify -> Unit Tests` calls `unstash 'nonexistent-bin'`, which is not produced by
     `Build` or any earlier step in `Unit Tests`.
   - Emits blocker `PB-STASH-MISSING` (**proposed**); exits `2`; every job in
     `workflow.yml` has `if: false`.
2. **Ambiguous Stash Producer Across Parallel Branches**
   ([`examples/parallel-matrix/negative/ambiguous-stash.Jenkinsfile`](../examples/parallel-matrix/negative/ambiguous-stash.Jenkinsfile)):
   - Parallel branches `Branch A` and `Branch B` both execute
     `stash name: 'shared-data', includes: 'out/**'`.
   - Emits blocker `PB-STASH-AMBIGUOUS` (**proposed**); exits `2`; every job in
     `workflow.yml` has `if: false`.
3. **Missing or Unacknowledged Workspace Contract**
   ([`examples/parallel-matrix/negative/unmodeled-workspace-transfer.Jenkinsfile`](../examples/parallel-matrix/negative/unmodeled-workspace-transfer.Jenkinsfile)):
   - A multi-job pipeline with `Build` followed by `parallel` branches `Unit Tests` and
     `Integration Tests` is converted without `--workspace-contract` (or with a contract
     whose `produces_stashes` / `consumes_stashes` disagrees with the pipeline).
   - Pipebridge does **not** inspect the shell text `test -f dist/app.bin`; it emits
     blocker `PB-WORKSPACE-TRANSFER` (**proposed**) deterministically because a
     multi-job pipeline requires a valid `--workspace-contract`. Exits `2`; every job in
     `workflow.yml` has `if: false`.

---

### 5.5 Postlude Helpers, Literal Runner Labels, and Step-Scoped Credentials Inside Parallel Branches

This example uses Pipebridge's currently implemented postlude-helper and
`withCredentials([string(...)])` grammar
([`docs/jenkinsfile-helper-translation-design.md`](jenkinsfile-helper-translation-design.md),
[`docs/v0.4.0-credential-bindings-design.md`](v0.4.0-credential-bindings-design.md)):
- Helper arguments passed from stage steps are literal strings (`'staging'`, `'prod'`).
- The helper body uses a literal `string(credentialsId: '...', variable: '...')` binding
  and references the bound secret via shell syntax `\$DEPLOY_TOKEN` while substituting
  the helper formal parameter `${channel}` via positional argv (`${1}`).
- Branch `GPU Smoke` demonstrates exact preservation of a branch-level literal agent
  label `agent { label 'linux-gpu' }` -> `runs-on: [self-hosted, linux-gpu]`.

```groovy
pipeline {
    agent any
    stages {
        stage('Deploy and Verify') {
            parallel {
                stage('Staging Deploy') {
                    steps {
                        publishChannel('staging')
                    }
                }
                stage('GPU Smoke') {
                    agent { label 'linux-gpu' }
                    steps {
                        publishChannel('gpu-smoke')
                    }
                }
            }
        }
    }
}

def publishChannel(String channel) {
    withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
        sh "mkdir -p dist && test -n \"\$DEPLOY_TOKEN\" && printf '%s\\n' \"${channel}\" > \"dist/${channel}.txt\""
    }
}
```

When converted from the repository root with `--output migration`,
`--credential-map credential-map.json` (mapping `"deploy-token"` to
`{"secret": "DEPLOY_TOKEN_GH"}`), `--secrets-ready`, and `--workspace-contract`:

1. **Generated Script Reuse Under `<output>/scripts/`**:
   - Pipebridge writes a single reusable helper script at
     `migration/scripts/_jenkinsfile/publishChannel-1.sh`:
     ```sh
     mkdir -p dist && test -n "$DEPLOY_TOKEN" && printf '%s\n' "${1}" > "dist/${1}.txt"
     ```
   - Neither the literal parameter values (`staging`, `gpu-smoke`) nor any secret value
     appear in `publishChannel-1.sh`.
   - When deploying the workflow to `.github/workflows/`, the operator commits
     `migration/scripts/_jenkinsfile/publishChannel-1.sh` at that exact path in the
     repository so `actions/checkout` makes it available to both branch jobs.
2. **Generated Workflow (`migration/workflow.yml`)**:
   ```yaml
   jobs:
     deploy-and-verify-staging-deploy:
       runs-on: ubuntu-latest
       steps:
         - name: Checkout source (implicit)
           uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
         - name: Staging Deploy
           env:
             DEPLOY_TOKEN: ${{ secrets.DEPLOY_TOKEN_GH }}
           run: |2-
             bash --noprofile --norc -eo pipefail 'migration/scripts/_jenkinsfile/publishChannel-1.sh' 'staging'

     deploy-and-verify-gpu-smoke:
       runs-on: [self-hosted, linux-gpu]
       steps:
         - name: Checkout source (implicit)
           uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
         - name: GPU Smoke
           env:
             DEPLOY_TOKEN: ${{ secrets.DEPLOY_TOKEN_GH }}
           run: |2-
             bash --noprofile --norc -eo pipefail 'migration/scripts/_jenkinsfile/publishChannel-1.sh' 'gpu-smoke'
   ```
   - `DEPLOY_TOKEN` is injected strictly on the step `env:` of the bound step, never at
     job or workflow level.
   - `agent { label 'linux-gpu' }` is preserved verbatim as
     `runs-on: [self-hosted, linux-gpu]`.

---

## 6. Implementation Sequence: Three Bounded Increments

### Increment 1: Execution Graph, Declarative `parallel`, and Workspace Contract
1. **`src/pipebridge/model.py`**:
   - Add `JobNode`, `JobGraph`, and `Pipeline.has_parallel` / `Pipeline.has_matrix`
     flags while keeping existing `Pipeline`, `Stage`, and `Step` fields backward
     compatible.
2. **`src/pipebridge/findings.py`**:
   - Register proposed codes `PB-PARALLEL-FAILFAST`, `PB-WORKSPACE-TRANSFER`,
     `PB-ASSUME-WORKSPACE-ISOLATION`, and `PB-WORKSPACE-CONTRACT-UNUSED`.
3. **`src/pipebridge/workspace.py` (new module) & `src/pipebridge/cli.py`**:
   - Implement `load_workspace_contract(path: Path)` with strict `schema_version: 1`
     validation and duplicate-key rejection (`WorkspaceContractError`, exit `1`).
   - Wire `--workspace-contract PATH` onto `pipebridge analyze` and
     `pipebridge convert`.
4. **`src/pipebridge/parser.py`**:
   - Parse `stage('...') { parallel { stage('...') { ... } } }`, branch-level
     `agent any` / `agent { label '<literal>' }`, branch `environment`, and stage-level
     `failFast false` / `failFast true`.
   - Emit `PB-PARALLEL-FAILFAST` blocker on `failFast true` in `parallel` and on
     pipeline-level `options { parallelsAlwaysFailFast() }`.
   - Maintain visited postlude-helper reachability and credential collision checks across
     enclosing stage and branch scopes.
5. **`src/pipebridge/workflow.py` & `src/pipebridge/reporting.py`**:
   - Keep `generate_workflow()` on the legacy single-job path whenever
     `job_graph.is_legacy_sequential` is `True`.
   - Emit multi-job YAML with deterministic slugified job IDs, `needs:` edges,
     step-scoped `stage.env` on coalesced stages, and graph-wide `if: false` on **every**
     job whenever `analysis.conversion_blocked` is `True`.
   - Add `"jobs"` and `"workspace_contract"` sections to JSON and Markdown reports.

### Increment 2: Cross-Job Stash and Unstash via Validated Archives
1. **`src/pipebridge/findings.py`**:
   - Register proposed codes `PB-STASH-MISSING`, `PB-STASH-AMBIGUOUS`, and
     `PB-ASSUME-ARTIFACT-STASH`.
2. **`src/pipebridge/stash.py`**:
   - Extend `validate_job_stashes()` to `validate_graph_stashes(job_graph)` to classify
     stashes as intra-job (`local`) vs. cross-job (`artifact`), verify unique producer
     names and `needs:` dominance across the DAG, and compute collision-checked artifact
     names via `assign_artifact_names()` (starting at 12-hex-char SHA-256 prefix,
     extending prefix length in steps of 4 on collision up to 64 hex chars, with
     deterministic `-2`, `-3` ordinal fallback).
   - Extend `STASH_HELPER_SOURCE` (`pipebridge_stash.py`) and `UNSTASH_HELPER_SOURCE`
     (`pipebridge_unstash.py`) with `--archive` mode and `PIPEBRIDGE_STASH_ROOT`
     run/attempt/job/cell scoping:
     - Pack only matched regular files with sanitized permission bits
       (`st_mode & 0o0777`, `uid=0`, `gid=0`).
     - Perform full Phase 1 prevalidation of all archive members and workspace
       destination paths before Phase 2 atomic per-file restoration, catching
       `ARCHIVE_ERRORS = (OSError, tarfile.TarError, EOFError, zlib.error)` across both
       phases with guaranteed `.tmp` file and staging cleanup.
3. **`src/pipebridge/workflow.py`**:
   - Emit `PIPEBRIDGE_STASH_ROOT` (`${{ runner.temp }}/pipebridge-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}`
     or with `-${{ strategy.job-index }}` on matrix jobs), `pipebridge_stash.py --archive`,
     and `actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02`
     (`# v4.6.2 (pinned to full commit SHA)`, `retention-days: 1`) for cross-job
     producers.
   - Emit `actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093`
     (`# v4.3.0 (pinned to full commit SHA)`) into the job's scoped
     `unstash-archive/<name>` directory + `pipebridge_unstash.py --archive` for cross-job
     consumers.

### Increment 3: Literal Matrix Axes and Exclusions
1. **`src/pipebridge/model.py` & `src/pipebridge/findings.py`**:
   - Add `MatrixAxis`, `MatrixExclude`, `MatrixConfig`, and register proposed code
     `PB-MATRIX-LIMIT`.
2. **`src/pipebridge/parser.py`**:
   - Parse `matrix { axes { ... } excludes { ... } stages { ... } }` and enclosing stage
     `failFast true` / `failFast false`.
   - Validate axis names (regex, reserved `GITHUB_`/`RUNNER_` prefixes, reserved
     `include`/`exclude`/context names, case-insensitive uniqueness, no collision with
     `environment` or `withCredentials` variables).
   - Validate literal string axis values, unknown/duplicate exclude coordinates, raw
     combination cap (`4096`), exact surviving cell set $\mathcal{C}_{\text{surviving}}$
     ($1 \le |\mathcal{C}_{\text{surviving}}| \le 256$), and collision-checked `cell_id`
     values via `assign_cell_ids()` (with prefix extension and deterministic ordinal
     fallback).
   - Block cross-job consumption of stashes produced inside a `matrix` stage with
     `PB-STASH-AMBIGUOUS` while permitting upstream-to-matrix fan-out and same-cell local
     stash/unstash.
3. **`src/pipebridge/workflow.py` & `src/pipebridge/reporting.py`**:
   - Emit `strategy.fail-fast: false` (or `true` when explicitly configured),
     double-quoted string arrays for `strategy.matrix.<AXIS>`, expanded scalar mappings
     for `strategy.matrix.exclude:`, job-level `<AXIS>: ${{ matrix.<AXIS> }}`
     environment bindings, and step-scoped inner `stage.env`.

---

## 7. Acceptance Criteria and Verification Catalog

The implementation across Increments 1–3 must pass all of the following acceptance tests:

1. **Build -> Parallel Unit/Lint -> Package with Exact Restored Path, Bytes, and Run/Job Temporary Isolation**:
   - Converting [`examples/parallel-matrix/success/build-parallel-package.Jenkinsfile`](../examples/parallel-matrix/success/build-parallel-package.Jenkinsfile)
     with its `--workspace-contract` exits `0`, passes `yaml.safe_load` and
     `actionlint`, and emits four enabled jobs (`build`, `verify-unit-tests`,
     `verify-lint`, `package`) with `needs: [build]` on both branches and
     `needs: [verify-unit-tests, verify-lint]` on `package`.
   - Controlled multi-job execution (transferring only the archive file produced at
     `$PIPEBRIDGE_STASH_ROOT/stash-archive/dist-bin/stash.tar.gz` to the consumer jobs'
     `$PIPEBRIDGE_STASH_ROOT/unstash-archive/dist-bin/stash.tar.gz`) restores
     `dist/app.bin` at the exact relative path `dist/app.bin` with byte-identical
     contents, excludes `dist/*.tmp`, executes `./dist/app.bin` in `verify-unit-tests`,
     and produces `dist/app.tar.gz` in `package`.
   - **Self-hosted runner stale-stash isolation**: Simulating a reused self-hosted runner
     by pre-populating `$RUNNER_TEMP` with a stale stash directory from an earlier run ID
     (`pipebridge-100-1-build`) or different job ID (`pipebridge-200-1-other-job`) proves
     that the current job (`pipebridge-200-1-verify-unit-tests`) never reads or restores
     the stale stash, and its `if: always()` cleanup removes its own scoped
     `PIPEBRIDGE_STASH_ROOT`.
2. **Executable-Mode Preservation, Hidden Files, Archive Prevalidation, and Corrupt/Truncated Archive Handling**:
   - A stashed file with mode `0o755` (`chmod +x dist/app.bin`) is restored with
     executable mode `0o755` (`os.access(restored, os.X_OK) is True`), while setuid /
     setgid / sticky bits (`0o7000`) on a source file are stripped (`mode & 0o0777`).
   - Hidden files and dot-directories (e.g. `dist/.hidden` and `.config/settings.json`)
     are matched by `dist/**` and `.config/*` and restored with exact bytes unless
     matched by `excludes`.
   - Symlinks in the workspace matched by `includes` (or a symlinked directory whose
     descendants could match) cause `pipebridge_stash.py --archive` to exit `2` with no
     archive created.
   - An archive containing a symlink member, a FIFO/device/directory member, a `..` or
     leading-`/` member, duplicate member names, or a member targeting a symlinked parent
     directory or existing directory in `$GITHUB_WORKSPACE` causes
     `pipebridge_unstash.py --archive` to exit `2` during Phase 1 prevalidation with
     **zero files written or modified** in `$GITHUB_WORKSPACE`.
   - **Corrupt / truncated archive in Phase 1 (header failure)**: Passing a non-gzip
     file, a corrupt gzip header, or a `.tar.gz` truncated inside the tar header table to
     `pipebridge_unstash.py --archive` catches `ARCHIVE_ERRORS`, prints
     `pipebridge-unstash: corrupt or unreadable stash archive '<name>': ...` to `stderr`,
     removes the staging directory `<unstash_root>/<name>`, leaves **zero files and zero
     `.pipebridge-unstash-*.tmp` files** in `$GITHUB_WORKSPACE`, and exits `2`.
   - **Corrupt / truncated archive in Phase 2 (mid-stream payload failure)**: Constructing
     a two-file `.tar.gz` archive (`a.txt` followed by `b.txt`) whose tar member headers
     are intact (so Phase 1 `tf.getmembers()` succeeds) but whose compressed payload is
     truncated or corrupted midway through `b.txt` causes `pipebridge_unstash.py --archive`
     to catch `ARCHIVE_ERRORS` (`EOFError` / `zlib.error` / `tarfile.ReadError`), unlink
     the in-progress `.pipebridge-unstash-*.tmp` temporary file, remove
     `<unstash_root>/<name>`, leave `a.txt` intact in `$GITHUB_WORKSPACE`, leave `b.txt`
     unmodified (absent if new, or with its pre-existing bytes intact if overwriting—never
     half-written), print
     `pipebridge-unstash: failed restoring 'b.txt' from stash '<name>': ...` to `stderr`,
     and exit `1`.
3. **Branch Failure, Sibling Continuation, and Fan-In Skipped**:
   - In a controlled DAG execution runner where `verify-unit-tests` exits non-zero (`1`)
     and `verify-lint` exits `0`, `verify-lint` still executes to completion and writes
     its output, while `package` (`needs: [verify-unit-tests, verify-lint]`) is skipped
     and its steps do not execute.
4. **Unsupported Parallel Fail-Fast Keeps Every Job Disabled**:
   - Converting a pipeline with `stage('Verify') { failFast true; parallel { ... } }`
     ([`examples/parallel-matrix/negative/parallel-failfast.Jenkinsfile`](../examples/parallel-matrix/negative/parallel-failfast.Jenkinsfile))
     or pipeline-level `options { parallelsAlwaysFailFast() }` exits `2`, reports
     blocker `PB-PARALLEL-FAILFAST` (**proposed**), and emits `if: false` on **every**
     generated job in `workflow.yml`.
5. **Explicit Workspace Contract Missing vs. Present**:
   - Converting any `parallel` or `matrix` pipeline **without** `--workspace-contract`
     (even when explicit `stash` and `unstash` steps are present) exits `2`, reports
     `PB-WORKSPACE-TRANSFER` (**proposed**), and emits `if: false` on **every** job while
     including the expected contract checklist in the report.
   - Supplying a `--workspace-contract` with a missing job ID or mismatched
     `produces_stashes` / `consumes_stashes` exits `2` with `PB-WORKSPACE-TRANSFER` and
     `if: false` on every job.
   - Supplying a matching `--workspace-contract` with
     `"isolated_jobs_acknowledged": true` resolves `PB-WORKSPACE-TRANSFER`, emits
     `PB-ASSUME-WORKSPACE-ISOLATION` (info), and enables all jobs (exit `0`).
   - Supplying a malformed JSON file or duplicate JSON key in `--workspace-contract`
     exits `1` with no output files written.
6. **Stage-Environment Isolation Within Coalesced Jobs and Precedence**:
   - When two sequential stages `Stage 1` (`environment { ONLY_ONE = '1'; SHARED = 's1' }`)
     and `Stage 2` (`environment { SHARED = 's2' }`) coalesce into a single job before a
     `parallel` stage, `ONLY_ONE` is present only on `Stage 1`'s step `env:` and is unset
     during `Stage 2`'s steps, and `SHARED` evaluates to `'s1'` in `Stage 1` and `'s2'`
     in `Stage 2`.
   - The same isolation holds for sequential inner stages inside `matrix { stages { ... } }`.
   - Collisions between a `withCredentials` variable or matrix axis name and any active
     environment scope emit `PB-CRED` or `PB-MATRIX` (exit `2`, all jobs `if: false`).
7. **Literal Runner-Label Preservation and No Implicit OS-Axis Runner Mapping**:
   - A parallel branch with `agent { label 'linux-gpu' }` emits
     `runs-on: [self-hosted, linux-gpu]` and `PB-ASSUME-RUNNER-LABEL`, and passes
     `validate_generated_workflow` with `_UNKNOWN_SELF_HOSTED_LABEL` recorded in
     `validation.actionlint.ignored_rules`.
   - Converting [`examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile`](../examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile)
     (which has `agent any` and an axis `name 'OS'; values 'ubuntu-latest', 'macos-latest'`)
     emits `runs-on: ubuntu-latest`, **never** `runs-on: ${{ matrix.OS }}`.
   - An interpolated stage/cell agent label `agent { label "${OS}" }` emits `PB-INTERP`
     and `PB-AGENT` (exit `2`, all jobs `if: false`).
8. **Overlapping Exclusions, Collision-Checked Identities, and Forced-Collision Regressions**:
   - A matrix with axes `A: ['1', '2', '3']` and `B: ['x', 'y']` ($3 \times 2 = 6$ raw
     combinations) and two overlapping exclusions (`exclude { A='1' }` removing 2 cells,
     and `exclude { A='1', B='x' }` overlapping with the first) computes exactly
     $|\mathcal{C}_{\text{surviving}}| = 4$ surviving cells (not $6 - 2 = 4$ by
     subtraction; verified with a second case where 3 overlapping single-cell excludes
     cover only 2 distinct cells, yielding $6 - 2 = 4$ surviving cells rather than
     $6 - 3 = 3$).
   - Matrix values `'3.10'`, `'18'`, `'true'`, `'on'`, `'null'` round-trip through
     `yaml.safe_load(workflow_text)` as Python `str` objects.
   - Cell IDs for `("a-b", "c")` and `("a", "b-c")` are distinct, and artifact names for
     stash names `app.bin` and `app_bin` are distinct.
   - **Forced-collision regression**:
     1. When the hash helper is stubbed in tests so two distinct stash names (`app.bin`
        and `app_bin`) or two distinct matrix cells (`("a-b", "c")` and `("a", "b-c")`)
        share an identical first 12 hex characters but diverge at characters 13–16,
        `assign_artifact_names` and `assign_cell_ids` detect the 12-character collision
        and deterministically extend the digest prefix to 16 hex characters, producing
        distinct IDs.
     2. When the hash helper is stubbed to return an identical full 64-character hex
        digest for two distinct inputs, `assign_artifact_names` and `assign_cell_ids`
        deterministically disambiguate the second colliding entry with `-2`, ensuring
        generated artifact names and `cell_id` values never collide.
   - Reserved axis names (`include`, `exclude`, `GITHUB_TOKEN`, `RUNNER_OS`), duplicate
     axes/values, unknown exclude coordinates, zero surviving cells, and $> 256$
     surviving cells each exit `2` with `PB-MATRIX` or `PB-MATRIX-LIMIT` and `if: false`
     on every job.
9. **Helpers and Credentials Inside Parallel Branches Using Supported Syntax**:
   - Converting the pipeline in §5.5 with `--credential-map`, `--secrets-ready`,
     `--workspace-contract`, and relative `--output migration` exits `0`, emits
     `migration/scripts/_jenkinsfile/publishChannel-1.sh` once, invokes it in both
     parallel branch jobs with single-quoted argv (`'staging'` and `'gpu-smoke'`), and
     injects `DEPLOY_TOKEN: ${{ secrets.DEPLOY_TOKEN_GH }}` strictly at the step `env:`
     level.
10. **Existing Sequential Workflows Remain 100% Byte-Identical**:
    - Every existing sequential test baseline and committed example (`examples/python-build`,
      `examples/shared-library/success`, `examples/shared-library/failure`,
      `examples/jenkinsfile-helpers/success`, `tests/baselines/d2/*.workflow.yml`, and
      `tests/goldens/pure-declarative/*.workflow.yml`) produces byte-for-byte identical
      `workflow.yml` output, and all 504 existing tests pass unchanged.

---

## 8. Official Documentation References

1. **Jenkins Declarative Pipeline Syntax (`stage`, `parallel`, `matrix`, `axes`, `excludes`, `failFast`, `options`, `parallelsAlwaysFailFast`, `agent`, `environment`)**:
   - <https://www.jenkins.io/doc/book/pipeline/syntax/>
   - <https://www.jenkins.io/doc/book/pipeline/syntax/#parallel>
   - <https://www.jenkins.io/doc/book/pipeline/syntax/#declarative-matrix>
2. **Jenkins Pipeline Basic Steps (`stash`, `unstash`)**:
   - <https://www.jenkins.io/doc/pipeline/steps/workflow-basic-steps/#stash-stash-some-files-to-be-used-later-in-the-build>
   - <https://www.jenkins.io/doc/pipeline/steps/workflow-basic-steps/#unstash-restore-files-previously-stashed>
3. **GitHub Actions Workflow Syntax (`jobs.<job_id>`, `needs`, `runs-on`, `env`, `strategy.matrix`, `strategy.matrix.exclude`, `strategy.fail-fast`, `concurrency`)**:
   - <https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions>
   - <https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/using-jobs-in-a-workflow>
   - <https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/running-variations-of-jobs-in-a-workflow>
4. **GitHub Actions Artifact Storage and Official Action Repositories**:
   - <https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/storing-and-sharing-data-from-a-workflow>
   - `actions/checkout` (`v7.0.1` -> `3d3c42e5aac5ba805825da76410c181273ba90b1`): <https://github.com/actions/checkout>
   - `actions/upload-artifact` (`v4.6.2` -> `ea165f8d65b6e75b540449e92b4886f43607fa02`, including Permission Loss documentation): <https://github.com/actions/upload-artifact#permission-loss>
   - `actions/download-artifact` (`v4.3.0` -> `d3f86a106a0bac45b974a628896c90dbdf5c8093`): <https://github.com/actions/download-artifact>
