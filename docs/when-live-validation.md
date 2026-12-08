# Live GitHub Actions Validation Plan for Bounded `when` Support

> **Status:** Prepared for review (not yet dispatched or merged).
> **Tested source SHA:** [`4129d9835084922e9a2b9e6f219bdfef0cd2cb97`](https://github.com/marcelodevops/pipebridge/commit/4129d9835084922e9a2b9e6f219bdfef0cd2cb97) (PR #64 merge commit)
> **Source package version:** `0.7.0` (unreleased source on `main` after `v0.7.0` tag; **the published `v0.7.0` GitHub prerelease artifact does not include `when` translation support**)

This document records the manual-dispatch (`workflow_dispatch`) live validation workflows under `.github/workflows/`, the synthetic fixtures and wheel-generated migration artifacts under [`examples/when-live/`](../examples/when-live/), documented generated-versus-live adjustments, expected outcomes, and dispatch/evidence procedures.

> **Important scope boundary:** These workflows validate GitHub Actions runtime behavior for Pipebridge-generated `when` workflows (`scripts/pipebridge_when.py`, one-time stage evaluation, step gating, `GITHUB_ENV` vs. exclusion of same-stage `env:` from evaluation, parallel/matrix step gating, and `always()` cleanup). They do **not** establish Jenkins runtime equivalence.

---

> The expectations below have been corrected for same-stage environment ordering; a new live Actions run is required. Historical runs remain recorded separately.

## 1. Artifact Generation Commands (Fresh Installed Wheel, `PYTHONPATH` Unset)

The original migration outputs under `examples/when-live/*/migration/` were generated using a freshly built wheel from `4129d9835084922e9a2b9e6f219bdfef0cd2cb97` installed into a clean venv outside the source checkout with `PYTHONPATH` unset:

```sh
pipebridge --version
# pipebridge 0.7.0

env -u PYTHONPATH "$VENV/bin/pipebridge" convert \
  examples/when-live/when-success/Jenkinsfile \
  --library-map examples/when-live/when-success/library-map.json \
  --output examples/when-live/when-success/migration

env -u PYTHONPATH "$VENV/bin/pipebridge" convert \
  examples/when-live/when-parallel-matrix/Jenkinsfile \
  --workspace-contract examples/when-live/when-parallel-matrix/workspace-contract.json \
  --output examples/when-live/when-parallel-matrix/migration

env -u PYTHONPATH "$VENV/bin/pipebridge" convert \
  examples/when-live/when-evaluator-failure/Jenkinsfile \
  --output examples/when-live/when-evaluator-failure/migration
```

---

## 2. Prepared Workflows & Generated-vs-Live Adjustments

All three workflows use `on: workflow_dispatch:`, `permissions: { contents: read, actions: read }` (for Actions Jobs API step-outcome verification in the observer jobs), `timeout-minutes: 10` per job, full commit SHA pins for all actions, synthetic values only, and zero repository secrets or environment dumps.

1. **[`.github/workflows/when-live-success.yml`](../.github/workflows/when-live-success.yml)** (`Live validation - when success and stage isolation`)
   - **Base source**: [`examples/when-live/when-success/Jenkinsfile`](../examples/when-live/when-success/Jenkinsfile) + [`migration/workflow.yml`](../examples/when-live/when-success/migration/workflow.yml), with shared-library helper [`helperNote.groovy`](../examples/when-live/when-success/when-live-lib/vars/helperNote.groovy) and Jenkinsfile postlude helper `postNote`.
   - **Documented adjustments**:
     - `name` set to `Live validation - when success and stage isolation`; `timeout-minutes: 10` added; `permissions` includes `actions: read`.
     - Adds `Verify sentinel files and outputs` at the end of `migrated-pipeline` to assert `pb_when_*` outputs (`false`, `true`, `false`, `true`), presence of `prepare.txt`, `complex_true.txt`, `one_time_no_override.txt` (proving one-time evaluation in `OneTimeNoOverride` without a stage override after `ONE_TIME_VAR=flipped` is written to `$GITHUB_ENV` in step 1), `after_skipped.txt`, and absence of `skipped_sentinel.txt` and `explicit_override.txt`.
     - Adds `observe-when-success` (`needs: migrated-pipeline`, `if: always()`) querying the Actions Jobs API to prove `SkippedFalse` and `ExplicitOverride` actually conclude `skipped` (not merely absent), while `Prepare`, `ComplexTrue` (including library and postlude helper steps), `OneTimeNoOverride` (including step 2 after mid-stage `$GITHUB_ENV` mutation), and `AfterSkipped` concluded `success`.
   - **Expected outcome**: Both `migrated-pipeline` and `observe-when-success` conclude `success`.

2. **[`.github/workflows/when-live-parallel-matrix.yml`](../.github/workflows/when-live-parallel-matrix.yml)** (`Live validation - when parallel and matrix`)
   - **Base source**: [`examples/when-live/when-parallel-matrix/Jenkinsfile`](../examples/when-live/when-parallel-matrix/Jenkinsfile) + [`migration/workflow.yml`](../examples/when-live/when-parallel-matrix/migration/workflow.yml).
   - **Documented adjustments**:
     - `name` set to `Live validation - when parallel and matrix`; `timeout-minutes: 10` per job; `permissions` includes `actions: read`.
     - Adds sentinel checks in `fanout-branchskipped` (`test ! -e branch_skipped.txt`), `fanout-branchactive` (`grep -qx "branch_active_ok" branch_active.txt`), `afterfanout` (`grep -qx "after_fanout_ok" after_fanout.txt`), and `matrixbuild` (verifies `cell_marker.txt`, `linux_only.txt` iff `TARGET == 'linux'`, uploads validation-only `live-when-cell-${{ strategy.job-index }}` marker, and asserts `always()` stash cleanup).
     - All matrix cells run on `ubuntu-latest` regardless of `TARGET` values (`linux`, `mac`, `true`, `null`).
     - Adds `observe-when-parallel-matrix` (`if: always()`) verifying downloaded cell markers (`{"linux": True, "mac": False, "true": False, "null": False}`) and Actions Jobs API conclusions for every branch, matrix cell, inner-stage step, cleanup step, and downstream `AfterFanout`.
   - **Expected outcome**: All jobs (`seed`, `fanout-branchskipped`, `fanout-branchactive`, `matrixbuild` [4 cells], `afterfanout`, and `observe-when-parallel-matrix`) conclude `success`.

3. **[`.github/workflows/when-live-evaluator-failure.yml`](../.github/workflows/when-live-evaluator-failure.yml)** (`Live validation - when evaluator failure`)
   - **Base source**: [`examples/when-live/when-evaluator-failure/Jenkinsfile`](../examples/when-live/when-evaluator-failure/Jenkinsfile) + [`migration/workflow.yml`](../examples/when-live/when-evaluator-failure/migration/workflow.yml).
   - **Documented adjustments**:
     - `name` set to `Live validation - when evaluator failure`; `timeout-minutes: 10` per job; `permissions` includes `actions: read`.
     - Captures `Evaluate when (ConflictStage)`'s `stderr`, `stdout`, and exit code without masking failure (re-exiting with the exact `rc`), then in `if: always()` records `eval-evidence.json` (including `steps.pb_when_conflictstage.outputs.run`) and uploads it as `live-when-failure-evidence`.
     - Adds `Verify always() cleanup removed populated stash root` (`if: always()`) after `Remove pipebridge stash` to prove cleanup ran even after the evaluator failed.
     - Adds `observe-when-failure` (`needs: migrated-pipeline`, `if: always()`) downloading `live-when-failure-evidence` and querying the Actions Jobs API to distinguish the **expected-red** step (`Evaluate when (ConflictStage)` == `failure`, `exit_code == 1`, `"conflicting case-variant environment variables"` naming `CONFLICT_VAR` and `conflict_var`, no leaked synthetic values, and empty `decision_output`) from missing-file/Python/checkout/setup/infrastructure failures (`Checkout source (implicit)`, `PopulateStash`, `PopulateStash (step 2)` == `success`), confirm downstream ordinary steps (`ConflictStage`, `AfterConflict`) were `skipped`, and confirm `always()` cleanup and evidence steps concluded `success`.
   - **Expected-red vs. unexpected failure**:
     - **Expected-red**: `migrated-pipeline` concludes `failure` specifically at `Evaluate when (ConflictStage)`, while `observe-when-failure` concludes `success`.
     - **Unexpected / Inconclusive**: Checkout/setup failure, `Evaluate when (ConflictStage)` not failing, `ConflictStage`/`AfterConflict` not skipped, cleanup failing, or missing/failed Actions Jobs API response (fails `observe-when-failure` with `INCONCLUSIVE:` or assertion error).

---

## 3. Dispatch Prerequisites & Evidence Collection (Future Execution)

No repository secrets are required. After review and merge to `main`, dispatch against the exact merge commit (or verified branch/tag ref):

```sh
gh workflow run when-live-success.yml --ref <verified-ref>
gh workflow run when-live-parallel-matrix.yml --ref <verified-ref>
gh workflow run when-live-evaluator-failure.yml --ref <verified-ref>
```

For every run:
1. Verify `headSha` matches the intended merge commit.
2. Wait for completion and inspect actual job conclusions, step outcomes, and observer job logs (do not rely on artifact absence alone).
