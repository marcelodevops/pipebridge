# Declarative Parallel and Matrix Migration Fixtures

> **Status: Increments 1, 2, and Increment 3 Slices 1–3 (bounded declarative `matrix` lowering) implemented; Slice 4 reporting metadata and Slice 5 fixture promotion remain planned.**
> Declarative `parallel` and bounded `matrix` use a job graph with `--workspace-contract` gating.
> Same-job/same-cell `stash`/`unstash` retains local Python copies; cross-job transfers use validated
> archives and pinned artifact actions with per-cell `strategy.job-index` temp isolation. Missing or
> ambiguous producers (including matrix-produced cross-job stashes) remain blockers.

## Fixture Catalog

### Success Fixtures

1. [`success/parallel-no-transfer.Jenkinsfile`](success/parallel-no-transfer.Jenkinsfile) and [`success/parallel-no-transfer.workspace-contract.json`](success/parallel-no-transfer.workspace-contract.json) (**Increment 1 — runnable today**):
   - **Structure**: Linear `Prepare` stage -> `Verify` `parallel` stage (`failFast false`) with `Unit Tests` and `Lint` branches -> linear `Summary` fan-in stage, with no cross-job file transfers.
   - **Workspace Contract**: Accompanying [`success/parallel-no-transfer.workspace-contract.json`](success/parallel-no-transfer.workspace-contract.json) (`schema_version: 1`) acknowledges isolated runner workspaces (`"isolated_jobs_acknowledged": true`) and declares empty cross-job `produces_stashes` and `consumes_stashes` for all 4 jobs (`prepare`, `verify-unit-tests`, `verify-lint`, `summary`).
   - **Target Lowering**: Converts cleanly at exit `0` (`pipebridge convert examples/parallel-matrix/success/parallel-no-transfer.Jenkinsfile --workspace-contract examples/parallel-matrix/success/parallel-no-transfer.workspace-contract.json --output <dir>`) to 4 enabled GitHub Actions jobs wired with `needs: prepare` on both parallel branches and `needs: [verify-unit-tests, verify-lint]` on `summary`, emitting `PB-ASSUME-WORKSPACE-ISOLATION` and omitting `PB-SINGLE-JOB`.

2. [`success/build-parallel-package.Jenkinsfile`](success/build-parallel-package.Jenkinsfile) and [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json) (**Increment 2 — runnable today**):
   - **Structure**: Linear `Build` stage -> `Verify` `parallel` stage with `Unit Tests` and `Lint` branches -> linear `Package` fan-in stage.
   - **Cross-Job Stash Boundary**: `Build` uploads a validated archive for `dist-bin`; `Unit Tests` and `Package` each download and restore it at the exact `dist/app.bin` path. The matching contract enables conversion at exit `0`.
   - **Bounded selection**: `dist/**` includes dotfiles, and `dist/tmp/**` excludes a whole subtree. Partial-segment patterns such as `dist/*.tmp` remain unsupported.
   - **Runner and scripts**: Requires bash, Python 3.10+, and compatible GitHub Actions runners. Commit all generated `<output>/scripts/` files at their generated relative paths. Do not set a different working directory.
   - **Retention**: Archives are retained in GitHub for one day. The final `always()` cleanup removes only this run/attempt/job's local stash root; it does not delete GitHub artifacts or another job's files.
   - **Restore guarantees**: Validate all archive paths/types/destinations before writes. Preserve exact bytes and executable permissions (strip setuid/setgid/sticky). Each file replacement is atomic; later runtime failures retain previously restored files and remove in-progress temporary files. Corrupt archives fail clearly, possibly during initial validation.

   ```sh
   pipebridge convert examples/parallel-matrix/success/build-parallel-package.Jenkinsfile \
     --workspace-contract examples/parallel-matrix/success/build-parallel-package.workspace-contract.json \
     --output migration
   ```

   Validation in tests executes emitted commands in separate workspaces and copies only the archive between them. This is controlled local validation, not a live GitHub Actions or Jenkins equivalence claim.

3. [`success/matrix-two-axis.Jenkinsfile`](success/matrix-two-axis.Jenkinsfile) and [`success/matrix-two-axis.workspace-contract.json`](success/matrix-two-axis.workspace-contract.json) (**Increment 3 Slice 3 — bounded lowering implemented; full fixture promotion in Slice 5**):
   - **Structure**: Top-level `Cross-Matrix` stage containing a declarative `matrix` block with two literal string axes (`OS` and `NODE_VERSION`) and one `exclude` block.
   - **Current Status**: Converts with `--workspace-contract` to a `strategy.matrix` job with explicit `strategy.fail-fast: false`; full reporting metadata (`matrix_cells`) and fixture promotion remain in Slices 4–5.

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

6. [`negative/matrix-empty-excludes.Jenkinsfile`](negative/matrix-empty-excludes.Jenkinsfile) (**Increment 3 design fixture**):
   - Excludes all combinations (`0` surviving cells).
   - **Diagnostic**: `PB-MATRIX` today; `PB-MATRIX-LIMIT` once Increment 3 Slice 1 lands.

7. [`negative/matrix-reserved-axis.Jenkinsfile`](negative/matrix-reserved-axis.Jenkinsfile) (**Increment 3 design fixture**):
   - Uses reserved axis name `GITHUB_TOKEN`.
   - **Diagnostic**: `PB-MATRIX` (blocker); generated workflow is disabled with `if: false`.

8. [`negative/matrix-downstream-stash.Jenkinsfile`](negative/matrix-downstream-stash.Jenkinsfile) (**Increment 3 design fixture**):
   - Produces `stash 'matrix-out'` inside a `matrix` stage and consumes it in a downstream `Package` stage outside the matrix.
   - **Diagnostic**: `PB-MATRIX` today; `PB-STASH-AMBIGUOUS` once Increment 3 Slice 2 lands.
