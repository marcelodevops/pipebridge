# Live GitHub Actions Validation Results for Bounded `when` Support

> **Tested commit:** [`9aad3c8cb41dd54120d3943af79417aae8e3aedc`](https://github.com/marcelodevops/pipebridge/commit/9aad3c8cb41dd54120d3943af79417aae8e3aedc) (PR [#66](https://github.com/marcelodevops/pipebridge/pull/66) merge commit on `main`)
> **Pre-dispatch CI:** All 4 required checks passed on `9aad3c8cb41dd54120d3943af79417aae8e3aedc` (`tests (python 3.10)`, `tests (python 3.13)`, `validate python-build example`, `workflow lint and package smoke test`).
> **Artifact notice:** Source support on `main` is newer than the published [`v0.7.0`](https://github.com/marcelodevops/pipebridge/releases/tag/v0.7.0) prerelease; **published `v0.7.0` does not contain `when` support**.
> **Equivalence boundary:** GitHub Actions runtime validation verifies the generated workflows and `scripts/pipebridge_when.py` on GitHub-hosted runners (`ubuntu-latest`); **it does not prove Jenkins runtime equivalence**.

---

## 1. Run Summary

| Workflow | Run ID | `headSha` | Overall Conclusion | Observer Conclusion |
|---|---|---|---|---|
| [`when-live-success.yml`](../.github/workflows/when-live-success.yml) | [`47937582754`](https://github.com/marcelodevops/pipebridge/actions/runs/47937582754) | `9aad3c8cb41dd54120d3943af79417aae8e3aedc` | `success` | `Observe when success step outcomes`: `success` |
| [`when-live-parallel-matrix.yml`](../.github/workflows/when-live-parallel-matrix.yml) | [`47937590616`](https://github.com/marcelodevops/pipebridge/actions/runs/47937590616) | `9aad3c8cb41dd54120d3943af79417aae8e3aedc` | `success` | `Observe parallel and matrix when outcomes`: `success` |
| [`when-live-evaluator-failure.yml`](../.github/workflows/when-live-evaluator-failure.yml) | [`47937598141`](https://github.com/marcelodevops/pipebridge/actions/runs/47937598141) | `9aad3c8cb41dd54120d3943af79417aae8e3aedc` | `failure` *(expected red)* | `Observe evaluator failure outcomes (live probe)`: `success` |

---

## 2. Observed Job & Step Outcomes

### 2.1 `when-live-success.yml` — Run [`47937582754`](https://github.com/marcelodevops/pipebridge/actions/runs/47937582754)

- **`migrated-pipeline` (`147042233055`)**: `completed/success`
  - `Checkout source (implicit)`: `success`
  - `Prepare` / `Prepare (step 2)`: `success` (writes `TARGET=from_github_env` to `$GITHUB_ENV` and `prepare.txt`)
  - `Evaluate when (SkippedFalse)`: `success` (`run=false`) -> `SkippedFalse`: **`skipped`** (`skipped_sentinel.txt` absent)
  - `Evaluate when (ComplexTrue)`: `success` (`run=true`) -> `ComplexTrue` (shared-library helper `helperNote`), `ComplexTrue (step 2)` (postlude helper `postNote`), `ComplexTrue (step 3)`: all `success`
  - `Evaluate when (ExplicitOverride)`: `success` (`run=true`, explicit stage `env: TARGET=step_override` overriding `$GITHUB_ENV`) -> `ExplicitOverride`: `success`
  - `Evaluate when (OneTimeNoOverride)`: `success` (`run=true`, reading `ONE_TIME_VAR=keep` with no stage override) -> `OneTimeNoOverride` (writes `ONE_TIME_VAR=flipped` to `$GITHUB_ENV`) and `OneTimeNoOverride (step 2)` (`one_time_no_override.txt`): both `success`
  - `AfterSkipped`: `success`
  - `Verify sentinel files and outputs`: `success`
- **`Observe when success step outcomes` (`147042344187`)**: `completed/success` — verified every step conclusion above via the Actions Jobs API.

**Verified assertions:** case-sensitive value comparison, scalar-looking strings (`"false"`, `"0"`, `"null"`), unset vs. empty (`""`), case-insensitive env-name lookup (`lower_case_var` vs. `LOWER_CASE_VAR`), `allOf`/`anyOf`/`not`/implicit conjunction, false-stage skipping without blocking subsequent unconditional stages, explicit stage `env:` precedence over `$GITHUB_ENV`, one-time per-stage evaluation without stage override, and shared-library/postlude helper execution.

---

### 2.2 `when-live-parallel-matrix.yml` — Run [`47937590616`](https://github.com/marcelodevops/pipebridge/actions/runs/47937590616)

- **`Seed` (`147042255823`)**: `completed/success` (archives `seed` stash and cleans up via `always()`)
- **`Fanout / BranchActive` (`147042342062`)**: `completed/success` (`Evaluate when (BranchActive)`: `success`, `BranchActive`: `success`, `Verify BranchActive sentinel present`: `success`)
- **`Fanout / BranchSkipped` (`147042342172`)**: `completed/success` (`Evaluate when (BranchSkipped)`: `success`, `BranchSkipped`: **`skipped`**, `Verify BranchSkipped sentinel absent`: `success`)
- **`MatrixBuild` (4 cells on `ubuntu-latest`, no runner OS inference from `TARGET`)**:
  - `MatrixBuild (linux)` (`147042436772`): `completed/success` — `Download stash seed`, `OnlyLinux`, `OnlyLinux (step 2)` (`seed` restored), `Evaluate when (AlwaysInner)`, `AlwaysInner`, `Remove pipebridge stash`, `Verify always() cleanup removed stash root`: all `success`
  - `MatrixBuild (mac)` (`147042436541`), `MatrixBuild (true)` (`147042436567`), `MatrixBuild (null)` (`147042436690`): all `completed/success` — `Download stash seed`, `OnlyLinux`, `OnlyLinux (step 2)`: **`skipped`**; `Evaluate when (AlwaysInner)`, `AlwaysInner`, `Remove pipebridge stash`, `Verify always() cleanup removed stash root`: all `success`
- **`AfterFanout` (`147042545178`)**: `completed/success`
- **`Observe parallel and matrix when outcomes` (`147042684019`)**: `completed/success` — verified cell marker artifacts (`{"linux": true, "mac": false, "true": false, "null": false}`) and Actions Jobs API step conclusions for every branch, matrix cell, and downstream job.

---

### 2.3 `when-live-evaluator-failure.yml` — Run [`47937598141`](https://github.com/marcelodevops/pipebridge/actions/runs/47937598141) *(expected red)*

- **`migrated-pipeline` (`147042283584`)**: `completed/failure`
  - `Checkout source (implicit)`: `success`
  - `PopulateStash` / `PopulateStash (step 2)`: `success`
  - `Evaluate when (ConflictStage)`: **`failure`** (intended failure on conflicting case-variant env names `CONFLICT_VAR` / `conflict_var`)
  - `ConflictStage`: **`skipped`**
  - `AfterConflict`: **`skipped`**
  - `Remove pipebridge stash`: `success`
  - `Verify always() cleanup removed populated stash root`: `success`
  - `Capture evaluator diagnostic evidence` / `Upload evaluator diagnostic evidence`: `success`
- **`Observe evaluator failure outcomes (live probe)` (`147042354334`)**: `completed/success`
  - Verified from `live-when-failure-evidence` (`eval-evidence.json`): `exit_code == 1`, `"conflicting case-variant environment variables"` diagnostic naming `CONFLICT_VAR` and `conflict_var`, absence of `alpha_synthetic` / `beta_synthetic` in `stderr`/`stdout`, and empty `decision_output` (`""`).
  - Verified via Actions Jobs API: setup/stash steps succeeded, only `Evaluate when (ConflictStage)` failed, `ConflictStage` and `AfterConflict` were skipped, and `always()` cleanup removed the populated stash root.

---

## 3. Scope & Limitations

- Live runs exercised synthetic Jenkinsfiles and synthetic non-secret environment variables (`actions: read` used only for observer Jobs API verification; no repository secrets were created or used).
- `when` translation remains bounded to literal `environment` conditions and `allOf`/`anyOf`/`not` composition (depth ≤ 20, ≤ 10,000 AST nodes, ≤ 65,536 serialized AST bytes) on sequential stages, `parallel` branches, and `matrix` inner stages; `branch`, `tag`, `changeRequest`, `expression`, `beforeAgent`/`beforeInput`/`beforeOptions`, enclosing `parallel`/`matrix` `when` (`PB-WHEN`), and cross-stage/cross-job conditional `stash` consumers (`PB-STASH-CONDITIONAL`) remain blocked.
- GitHub Actions runtime validation confirms GitHub runner execution only and does **not** establish Jenkins runtime equivalence.

## 4. Post-fix runtime regression (2026-12-08)

The results above are historical and predate the corrected stage-environment ordering. The following fresh runs were independently inspected on merged main commit [`ec52a556892baf231853e2c77494510e45ad3a00`](https://github.com/marcelodevops/pipebridge/commit/ec52a556892baf231853e2c77494510e45ad3a00), after PRs #71 and #72.

| Scenario | Run | Workflow conclusion | Observer conclusion |
|---|---|---|---|
| Sequential stage isolation | [48171175785](https://github.com/marcelodevops/pipebridge/actions/runs/48171175785) | success | success |
| Parallel and matrix | [48171196623](https://github.com/marcelodevops/pipebridge/actions/runs/48171196623) | success | success |
| Evaluator failure and cleanup | [48171218863](https://github.com/marcelodevops/pipebridge/actions/runs/48171218863) | failure (expected) | success |

The corrected sequential observer and sentinel assertions passed, including exclusion of the same-stage environment from the `when` decision. The parallel/matrix observer passed after all four cells, both fanout branches and downstream execution succeeded. The negative probe failed at `Evaluate when (ConflictStage)` as intended; `ConflictStage` and `AfterConflict` were skipped, stash removal and cleanup verification passed, and the independent observer succeeded.

These results validate the corrected GitHub-hosted runtime scenarios, not full Jenkins equivalence. The separate disposable Jenkins reference comparison is documented in [when-reference-validation.md](when-reference-validation.md). Tools enablement remains gated; these runs provide no JDK runtime evidence.
