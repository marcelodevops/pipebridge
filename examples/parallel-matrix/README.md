# Declarative Parallel and Matrix Migration Fixtures

> **Status: proposed / planning (not yet implemented).** These synthetic fixtures
> accompany [`docs/parallel-matrix-migration-design.md`](../../docs/parallel-matrix-migration-design.md)
> and illustrate the proposed supported grammar, validated archive artifact transport,
> explicit operator workspace isolation contract, static runner mapping, matrix
> configuration, and negative blocker diagnostics. Current `pipebridge` on `origin/main`
> still reports `parallel` as `PB-PARALLEL` and `matrix` as `PB-MATRIX`.

## Fixture Catalog

### Success Fixtures

1. [`success/build-parallel-package.Jenkinsfile`](success/build-parallel-package.Jenkinsfile) and [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json):
   - **Structure**: Linear `Build` stage -> `Verify` `parallel` stage with `Unit Tests` and `Lint` branches -> linear `Package` fan-in stage.
   - **Validated Archive Artifact Transport**: `Build` creates an executable script `dist/app.bin` (`chmod +x dist/app.bin`) and runs `stash name: 'dist-bin', includes: 'dist/**', excludes: 'dist/*.tmp'`. `Unit Tests` and `Package` run `unstash 'dist-bin'` and verify that `dist/app.bin` is restored at its exact workspace-relative path with executable permissions intact (`test -x dist/app.bin`).
   - **Workspace Contract**: Accompanying [`success/build-parallel-package.workspace-contract.json`](success/build-parallel-package.workspace-contract.json) (`schema_version: 1`, **proposed**) acknowledges that jobs must not rely on another job's filesystem state and declares each job's cross-job `produces_stashes` and `consumes_stashes`.
   - **Target Lowering**: Translates to 4 enabled GitHub Actions jobs (`build`, `verify-unit-tests`, `verify-lint`, `package`) wired with `needs:` edges, packing and restoring `dist-bin` through `pipebridge_stash.py --archive` / `pipebridge_unstash.py --archive` and SHA-pinned `actions/upload-artifact@v4.6.2` / `actions/download-artifact@v4.3.0`.

2. [`success/matrix-two-axis.Jenkinsfile`](success/matrix-two-axis.Jenkinsfile):
   - **Structure**: Top-level `Cross-Matrix` stage containing a declarative `matrix` block with two literal string axes (`OS`: `'ubuntu-latest'`, `'macos-latest'`; `NODE_VERSION`: `'18'`, `'20'`) and one `exclude` block (`OS: 'macos-latest'`, `NODE_VERSION: '18'`), leaving 3 surviving cells.
   - **Static Runner Mapping**: Because the pipeline declares `agent any`, the generated job uses static `runs-on: ubuntu-latest`. Axis names (`OS`) and values (`'ubuntu-latest'`, `'macos-latest'`) never implicitly choose runners; they are exposed strictly as job environment variables (`OS: ${{ matrix.OS }}`, `NODE_VERSION: ${{ matrix.NODE_VERSION }}`).
   - **Target Lowering**: Translates (when supplied with its workspace contract) to a single `cross-matrix` job definition with explicit `strategy.fail-fast: false` and double-quoted YAML string scalars (`"18"`, `"20"`).

### Negative Diagnostic Fixtures

All negative fixtures exit with code `2` and disable **every** generated job in `workflow.yml` with `if: false` (never emitting a partially runnable multi-job workflow):

1. [`negative/parallel-failfast.Jenkinsfile`](negative/parallel-failfast.Jenkinsfile):
   - Declares `failFast true` on a heterogeneous `parallel` stage.
   - **Expected Proposed Diagnostic**: `PB-PARALLEL-FAILFAST` (blocker); every generated job (`build`, `verify-unit-tests`, `verify-lint`) is disabled with `if: false`.

2. [`negative/missing-artifact.Jenkinsfile`](negative/missing-artifact.Jenkinsfile):
   - Parallel branch `Unit Tests` calls `unstash 'nonexistent-bin'` without any preceding `stash` step in that job or any dominating upstream job in `needs:`.
   - **Expected Proposed Diagnostic**: `PB-STASH-MISSING` (blocker); every generated job is disabled with `if: false`.

3. [`negative/ambiguous-stash.Jenkinsfile`](negative/ambiguous-stash.Jenkinsfile):
   - Concurrent parallel branches `Branch A` and `Branch B` both produce `stash name: 'shared-data', includes: 'out/**'`.
   - **Expected Proposed Diagnostic**: `PB-STASH-AMBIGUOUS` (blocker); every generated job is disabled with `if: false`.

4. [`negative/unmodeled-workspace-transfer.Jenkinsfile`](negative/unmodeled-workspace-transfer.Jenkinsfile):
   - A multi-job pipeline (`Build` followed by `parallel` branches `Unit Tests` and `Integration Tests`) converted without a matching `--workspace-contract`.
   - Pipebridge never inspects shell command strings to guess file dependencies; it blocks deterministically because multi-job conversion requires an explicit `--workspace-contract` acknowledging isolated runner workspaces.
   - **Expected Proposed Diagnostic**: `PB-WORKSPACE-TRANSFER` (blocker); every generated job is disabled with `if: false`.

5. [`negative/matrix-dynamic-groovy.Jenkinsfile`](negative/matrix-dynamic-groovy.Jenkinsfile):
   - A matrix axis definition uses Groovy string interpolation (`"${BUILD_TYPE}-env"`).
   - **Expected Diagnostic**: `PB-INTERP` (blocker); generated matrix job is disabled with `if: false`.
