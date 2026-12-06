# Live GitHub Actions Validation Plan for Declarative Matrix

> **Status:** Prepared for review (not yet dispatched or merged). Branched from verified `origin/main` (`873e857153dbd825cf225c8730b73c11cc55a994`, PR #53 merge commit).

This document records the manual-dispatch (`workflow_dispatch`) live validation workflows under `.github/workflows/`, their documented adjustments from Pipebridge's generated outputs, expected outcomes, evidence boundaries, and dispatch commands.

> **Important scope boundary:** These workflows validate GitHub Actions runtime behavior for Pipebridge-generated workflows (`strategy.matrix`, `strategy.fail-fast`, `actions/upload-artifact` / `actions/download-artifact` transport, `strategy.job-index` temp-root isolation, and `always()` cleanup). They do **not** establish Jenkins runtime equivalence.

---

## 1. Prepared Workflows & Generated-vs-Live Differences

All three workflows use `on: workflow_dispatch:`, minimal `permissions:` (`contents: read` on `matrix-live-success.yml`, plus `actions: read` on `matrix-live-failfast-false.yml` and `matrix-live-failfast-true.yml` for Actions Jobs API verification), `timeout-minutes: 10` per job, full commit SHA pins for all actions, and zero real credentials or GitHub secrets. Committed outputs under `examples/` remain unmodified.

1. **[`.github/workflows/matrix-live-success.yml`](../.github/workflows/matrix-live-success.yml)** (`Live validation - matrix success`)
   - **Base source**: [`examples/parallel-matrix/success/matrix-fanout-local-stash.Jenkinsfile`](../examples/parallel-matrix/success/matrix-fanout-local-stash.Jenkinsfile) + [`matrix-fanout-local-stash-migration/workflow.yml`](../examples/parallel-matrix/success/matrix-fanout-local-stash-migration/workflow.yml).
   - **Documented adjustments**:
     - `name` set to `Live validation - matrix success`; `timeout-minutes: 10` added per job.
     - Helper script paths point to `examples/parallel-matrix/success/matrix-fanout-local-stash-migration/scripts/`.
     - `cross-matrix` asserts exact transferred bytes (`dist/app.txt`), exact string coordinates (`PY` = `"3.10"`, `"true"`, `"null"`), same-cell `cell-local.txt` restoration, and removal of `${{ runner.temp }}/pipebridge-...-${{ strategy.job-index }}` after `always()` cleanup.
     - Uploads a distinct validation-only artifact (`live-val-cell-${{ strategy.job-index }}`) separate from Pipebridge's `pb-stash-*` artifact transport, verified by downstream `verify-matrix-results` for exact 5 surviving cells (failing if any is missing or unexpected).
   - **Expected outcome**: `success` (`build` -> `cross-matrix` [5 cells] -> `verify-matrix-results`).

2. **[`.github/workflows/matrix-live-failfast-false.yml`](../.github/workflows/matrix-live-failfast-false.yml)** (`Live validation - matrix fail-fast false`)
   - **Base source**: 1x3 `matrix` (`CELL`: `'ok-0'`, `'fail-1'`, `'ok-2'`) with `failFast false` (`strategy.fail-fast: false`) and Pipebridge local stash + `always()` cleanup.
   - **Documented adjustments**:
     - `name` set to `Live validation - matrix fail-fast false`; `timeout-minutes: 10` added per job; `permissions: { contents: read, actions: read }`.
     - Cell `fail-1` exits `1` after creating local stash `cell-tmp`; healthy cells (`ok-0`, `ok-2`) upload validation-only completion markers (`live-ff-false-cell-${{ strategy.job-index }}`) *after* the failure probe (skipped on `fail-1`).
     - Post-cleanup `if: always()` step asserts `PIPEBRIDGE_STASH_ROOT` was removed even in `fail-1`.
     - Ordinary downstream job `after-matrix` (`needs: cross-matrix`) is expected to be `skipped`.
     - `observe-failfast-false` (`if: always()`) asserts `cross-matrix == failure`, `after-matrix == skipped`, healthy completion markers for `['ok-0', 'ok-2']`, and queries the Actions Jobs API to verify each cell's actual conclusion (`ok-0: success`, `ok-2: success`, `fail-1: failure`) as well as `fail-1`'s intended failing step (`Controlled failure probe on fail-1`) and passing `always()` cleanup assertion (`Verify always() cleanup removed populated stash root`).
   - **Expected outcome**: `cross-matrix` fails (on `fail-1` only), `after-matrix` is `skipped`, and `observe-failfast-false` succeeds confirming `ok-0`/`ok-2` completed post-probe, `fail-1` failed in its probe and cleaned up.

3. **[`.github/workflows/matrix-live-failfast-true.yml`](../.github/workflows/matrix-live-failfast-true.yml)** (`Live validation - matrix fail-fast true`)
   - **Base source**: 1x3 `matrix` (`CELL`: `'fast-fail'`, `'slow-a'`, `'slow-b'`) with `failFast true` (`strategy.fail-fast: true`).
   - **Documented adjustments**:
     - `name` set to `Live validation - matrix fail-fast true`; `timeout-minutes: 10` added per job; `permissions: { contents: read, actions: read }`.
     - `fast-fail` exits `1` after 5s; `slow-a` and `slow-b` upload start markers (`live-ff-true-start-*`) immediately, sleep 90s, and upload completion markers (`live-ff-true-done-*`) only if not cancelled.
     - `observe-failfast-true` (`if: always()`) queries the Actions Jobs API for actual per-cell job conclusions and step outcomes to distinguish **queued cancellation** from **in-flight cancellation**, treats downloaded markers as supporting context, and classifies missing/failed evidence retrieval or all-completed slow siblings as `INCONCLUSIVE`.
   - **Expected outcome**: `cross-matrix` fails/cancels; `observe-failfast-true` reports observed queued/in-flight cancellation (or explicitly `INCONCLUSIVE` if evidence retrieval failed or timing prevented cancellation).

---

## 2. Dispatch Commands (After Review & Merge to `main`)

```sh
gh workflow run matrix-live-success.yml --ref main
gh workflow run matrix-live-failfast-false.yml --ref main
gh workflow run matrix-live-failfast-true.yml --ref main
```
