# Declarative Parallel and Matrix Migration Fixtures

> **Status: Increment 1 implemented (execution graph, declarative `parallel`, and `--workspace-contract` gating); Increments 2 and 3 remain planned.**
> - **Implemented in Increment 1**: Multi-job execution graph (`JobGraph`/`JobNode`), declarative `parallel` translation to separate GitHub Actions jobs with deterministic `needs:` edges, branch-level `agent any` and literal `agent { label '<literal>' }`, `failFast false` (default), `PB-PARALLEL-FAILFAST` blockers on `failFast true` and `parallelsAlwaysFailFast()`, `--workspace-contract` validation (`PB-WORKSPACE-TRANSFER`, `PB-ASSUME-WORKSPACE-ISOLATION`, `PB-WORKSPACE-CONTRACT-UNUSED`), same-job local `stash`/`unstash` isolated per job (`PIPEBRIDGE_STASH_ROOT`), and explicit blockers for missing/ambiguous/cross-job stashes (`PB-STASH-MISSING`, `PB-STASH-AMBIGUOUS`, `PB-WORKSPACE-TRANSFER`).
> - **Deferred to Increment 2**: Cross-job `stash`/`unstash` artifact archive transport (`actions/upload-artifact` / `actions/download-artifact`). In Increment 1, cross-job stash transfer is detected and blocked with `PB-WORKSPACE-TRANSFER`.
> - **Deferred to Increment 3**: Declarative `matrix` translation (`PB-MATRIX`).

## Fixture Catalog

### Success Fixtures

1. [`success/parallel-no-transfer.Jenkinsfile`](success/parallel-no-transfer.Jenkinsfile) and [`success/parallel-no-transfer.workspace-contract.json`](success/parallel-no-transfer.workspace-contract.json) (**Increment 1 — runnable today**):
   - **Structure**: Linear `Prepare` stage -> `Verify` `parallel` stage (`failFast false`) with `Unit Tests` and `Lint` branches -> linear `Summary` fan-in stage, with no cross-job file transfers.
   - **Workspace Contract**: Accompanying [`success/parallel-no-transfer.workspace-contract.json`](success/parallel-no-transfer.workspace-contract.json) (`schema_version: 1`) acknowledges isolated runner workspaces (`"isolated_jobs_acknowledged": true`) and declares empty cross-job `produces_stashes` and `consumes_stashes` for all 4 jobs (`prepare`, `verify-unit-tests`, `verify-lint`, `summary`).
   - **Target Lowering**: Converts cleanly at exit `0` (`pipebridge convert examples/parallel-matrix/success/parallel-no-transfer.Jenkinsfile --workspace-contract examples/parallel-matrix/success/parallel-no-transfer.workspace-contract.json --output <dir>`) to 4 enabled GitHub Actions jobs wired with `needs: prepare` on both parallel branches and `needs: [verify-unit-tests, verify-lint]` on `summary`, emitting `PB-ASSUME-WORKSPACE-ISOLATION` and omitting `PB-SINGLE-JOB`.

2. [`success/build-parallel-package.Jenkinsfile`](success/build-parallel-package.Jenkinsfile) and [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json) (**Increment 2 design fixture — blocked in Increment 1**):
   - **Structure**: Linear `Build` stage -> `Verify` `parallel` stage with `Unit Tests` and `Lint` branches -> linear `Package` fan-in stage.
   - **Cross-Job Stash Boundary**: `Build` stashes `dist-bin` and `Unit Tests` / `Package` unstash `dist-bin` across job boundaries. In Increment 1, cross-job stash transfer is detected and blocked with `PB-WORKSPACE-TRANSFER` (exit `2`, all generated jobs disabled with `if: false`) even when [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json) is supplied.

3. [`success/matrix-two-axis.Jenkinsfile`](success/matrix-two-axis.Jenkinsfile) (**Increment 3 design fixture — blocked in Increment 1**):
   - **Structure**: Top-level `Cross-Matrix` stage containing a declarative `matrix` block with two literal string axes (`OS` and `NODE_VERSION`) and one `exclude` block.
   - **Increment 1 Status**: Remains blocked with `PB-MATRIX` (exit `2`, disabled draft).

### Negative Diagnostic Fixtures

All negative fixtures exit with code `2` and disable **every** generated job in `workflow.yml` with `if: false` (never emitting a partially runnable multi-job workflow):

1. [`negative/parallel-failfast.Jenkinsfile`](negative/parallel-failfast.Jenkinsfile) (**Increment 1 — active**):
   - Declares `failFast true` on a heterogeneous `parallel` stage.
   - **Diagnostic**: `PB-PARALLEL-FAILFAST` (blocker); every generated job (`build`, `verify-unit-tests`, `verify-lint`) is disabled with `if: false`.

2. [`negative/missing-artifact.Jenkinsfile`](negative/missing-artifact.Jenkinsfile) (**Increment 1 — active**):
   - Parallel branch `Unit Tests` calls `unstash 'nonexistent-bin'` without any preceding `stash` step in that job or any dominating upstream job in `needs:`.
   - **Diagnostic**: `PB-STASH-MISSING` (blocker); every generated job is disabled with `if: false`.

3. [`negative/ambiguous-stash.Jenkinsfile`](negative/ambiguous-stash.Jenkinsfile) (**Increment 1 — active**):
   - Concurrent parallel branches `Branch A` and `Branch B` both produce `stash name: 'shared-data', includes: 'out/**'`.
   - **Diagnostic**: `PB-STASH-AMBIGUOUS` (blocker); every generated job is disabled with `if: false`.

4. [`negative/unmodeled-workspace-transfer.Jenkinsfile`](negative/unmodeled-workspace-transfer.Jenkinsfile) (**Increment 1 — active**):
   - A multi-job pipeline (`Build` followed by `parallel` branches `Unit Tests` and `Integration Tests`) converted without a matching `--workspace-contract`.
   - Pipebridge never inspects shell command strings to guess file dependencies; it blocks deterministically because multi-job conversion requires an explicit `--workspace-contract` acknowledging isolated runner workspaces.
   - **Diagnostic**: `PB-WORKSPACE-TRANSFER` (blocker); every generated job is disabled with `if: false`.

5. [`negative/matrix-dynamic-groovy.Jenkinsfile`](negative/matrix-dynamic-groovy.Jenkinsfile) (**Increment 1 — active**):
   - A matrix axis definition uses Groovy string interpolation (`"${BUILD_TYPE}-env"`).
   - **Diagnostic**: `PB-MATRIX` and `PB-INTERP` (blockers); generated workflow is disabled with `if: false`.
