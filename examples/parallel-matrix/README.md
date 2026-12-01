# Declarative Parallel and Matrix Migration Fixtures

> **Status: Increments 1 and 2 implemented (execution graph, declarative `parallel`, `--workspace-contract` gating, and cross-job `stash`/`unstash` through validated `.tar.gz` artifact archives); Increment 3 (`matrix`) remains planned.**
> - **Implemented in Increment 1**: Multi-job execution graph (`JobGraph`/`JobNode`), declarative `parallel` translation to separate GitHub Actions jobs with deterministic `needs:` edges, branch-level `agent any` and literal `agent { label '<literal>' }`, `failFast false` (default), `PB-PARALLEL-FAILFAST` blockers on `failFast true` and `parallelsAlwaysFailFast()`, and `--workspace-contract` validation (`PB-WORKSPACE-TRANSFER`, `PB-ASSUME-WORKSPACE-ISOLATION`, `PB-WORKSPACE-CONTRACT-UNUSED`).
> - **Implemented in Increment 2**: Cross-job `stash`/`unstash` via validated `.tar.gz` archives (`pipebridge_stash.py --archive` / `--archive-and-local` and `pipebridge_unstash.py --archive`) preserving workspace-relative paths and sanitized file modes (`mode & 0o0777`), transported via SHA-pinned `actions/upload-artifact@v4.6.2` (`retention-days: 1`, `PB-ASSUME-ARTIFACT-STASH`) and `actions/download-artifact@v4.3.0` into run/attempt/job-scoped `$PIPEBRIDGE_STASH_ROOT` staging directories, with full Phase 1 archive/destination prevalidation, atomic per-file restoration, collision-checked artifact naming (`assign_artifact_names`), and explicit blockers for missing/non-dominating or ambiguous producers (`PB-STASH-MISSING`, `PB-STASH-AMBIGUOUS`).
> - **Deferred to Increment 3**: Declarative `matrix` translation (`PB-MATRIX`).

## Fixture Catalog

### Success Fixtures

1. [`success/parallel-no-transfer.Jenkinsfile`](success/parallel-no-transfer.Jenkinsfile) and [`success/parallel-no-transfer.workspace-contract.json`](success/parallel-no-transfer.workspace-contract.json) (**Increment 1 — runnable today**):
   - **Structure**: Linear `Prepare` stage -> `Verify` `parallel` stage (`failFast false`) with `Unit Tests` and `Lint` branches -> linear `Summary` fan-in stage, with no cross-job file transfers.
   - **Workspace Contract**: Accompanying [`success/parallel-no-transfer.workspace-contract.json`](success/parallel-no-transfer.workspace-contract.json) (`schema_version: 1`) acknowledges isolated runner workspaces (`"isolated_jobs_acknowledged": true`) and declares empty cross-job `produces_stashes` and `consumes_stashes` for all 4 jobs (`prepare`, `verify-unit-tests`, `verify-lint`, `summary`).
   - **Target Lowering**: Converts cleanly at exit `0` (`pipebridge convert examples/parallel-matrix/success/parallel-no-transfer.Jenkinsfile --workspace-contract examples/parallel-matrix/success/parallel-no-transfer.workspace-contract.json --output <dir>`) to 4 enabled GitHub Actions jobs wired with `needs: prepare` on both parallel branches and `needs: [verify-unit-tests, verify-lint]` on `summary`, emitting `PB-ASSUME-WORKSPACE-ISOLATION` and omitting `PB-SINGLE-JOB`.

2. [`success/build-parallel-package.Jenkinsfile`](success/build-parallel-package.Jenkinsfile) and [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json) (**Increment 2 — runnable today**):
   - **Structure**: Linear `Build` stage -> `Verify` `parallel` stage with `Unit Tests` and `Lint` branches -> linear `Package` fan-in stage.
   - **Validated Archive Artifact Transport**: `Build` creates an executable script `dist/app.bin` (`chmod +x dist/app.bin`) and runs `stash name: 'dist-bin', includes: 'dist/**', excludes: 'dist/*.tmp'`. `Unit Tests` and `Package` run `unstash 'dist-bin'` and verify that `dist/app.bin` is restored at its exact workspace-relative path with executable permissions intact (`test -x dist/app.bin`).
   - **Workspace Contract**: Accompanying [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json) (`schema_version: 1`) acknowledges isolated runner workspaces and declares `produces_stashes: ["dist-bin"]` on `build` and `consumes_stashes: ["dist-bin"]` on `verify-unit-tests` and `package`.
   - **Target Lowering**: Converts cleanly at exit `0` (`pipebridge convert examples/parallel-matrix/success/build-parallel-package.Jenkinsfile --workspace-contract examples/parallel-matrix/success/build-parallel-package.workspace-contract.json --output <dir>`) to 4 enabled GitHub Actions jobs (`build`, `verify-unit-tests`, `verify-lint`, `package`), packing and restoring `dist-bin` through `pipebridge_stash.py --archive` / `pipebridge_unstash.py --archive` and SHA-pinned `actions/upload-artifact@v4.6.2` / `actions/download-artifact@v4.3.0`, and emitting `PB-ASSUME-WORKSPACE-ISOLATION` and `PB-ASSUME-ARTIFACT-STASH`.

3. [`success/matrix-two-axis.Jenkinsfile`](success/matrix-two-axis.Jenkinsfile) (**Increment 3 design fixture — blocked in Increment 2**):
   - **Structure**: Top-level `Cross-Matrix` stage containing a declarative `matrix` block with two literal string axes (`OS` and `NODE_VERSION`) and one `exclude` block.
   - **Increment 2 Status**: Remains blocked with `PB-MATRIX` (exit `2`, disabled draft).

### Negative Diagnostic Fixtures

All negative fixtures exit with code `2` and disable **every** generated job in `workflow.yml` with `if: false` (never emitting a partially runnable multi-job workflow):

1. [`negative/parallel-failfast.Jenkinsfile`](negative/parallel-failfast.Jenkinsfile) (**Active**):
   - Declares `failFast true` on a heterogeneous `parallel` stage.
   - **Diagnostic**: `PB-PARALLEL-FAILFAST` (blocker); every generated job (`build`, `verify-unit-tests`, `verify-lint`) is disabled with `if: false`.

2. [`negative/missing-artifact.Jenkinsfile`](negative/missing-artifact.Jenkinsfile) (**Active**):
   - Parallel branch `Unit Tests` calls `unstash 'nonexistent-bin'` without any preceding `stash` step in that job or any dominating upstream job in `needs:`.
   - **Diagnostic**: `PB-STASH-MISSING` (blocker); every generated job is disabled with `if: false`.

3. [`negative/ambiguous-stash.Jenkinsfile`](negative/ambiguous-stash.Jenkinsfile) (**Active**):
   - Concurrent parallel branches `Branch A` and `Branch B` both produce `stash name: 'shared-data', includes: 'out/**'`.
   - **Diagnostic**: `PB-STASH-AMBIGUOUS` (blocker); every generated job is disabled with `if: false`.

4. [`negative/unmodeled-workspace-transfer.Jenkinsfile`](negative/unmodeled-workspace-transfer.Jenkinsfile) (**Active**):
   - A multi-job pipeline (`Build` followed by `parallel` branches `Unit Tests` and `Integration Tests`) converted without a matching `--workspace-contract`.
   - Pipebridge never inspects shell command strings to guess file dependencies; it blocks deterministically because multi-job conversion requires an explicit `--workspace-contract` acknowledging isolated runner workspaces.
   - **Diagnostic**: `PB-WORKSPACE-TRANSFER` (blocker); every generated job is disabled with `if: false`.

5. [`negative/matrix-dynamic-groovy.Jenkinsfile`](negative/matrix-dynamic-groovy.Jenkinsfile) (**Active**):
   - A matrix axis definition uses Groovy string interpolation (`"${BUILD_TYPE}-env"`).
   - **Diagnostic**: `PB-MATRIX` and `PB-INTERP` (blockers); generated workflow is disabled with `if: false`.
