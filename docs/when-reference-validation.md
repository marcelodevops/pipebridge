# Disposable Jenkins Reference Validation for Bounded `when` Semantics

> **Tested repository SHA:** [`f3fa2af502f37f54b89a3ea410846a2a37ccc1a3`](https://github.com/marcelodevops/pipebridge/commit/f3fa2af502f37f54b89a3ea410846a2a37ccc1a3) (PR [#68](https://github.com/marcelodevops/pipebridge/pull/68) merge commit on `main`)
> **Pipebridge wheel version:** `0.7.0` (built from source at `f3fa2af502f37f54b89a3ea410846a2a37ccc1a3` into an isolated venv outside the checkout with `PYTHONPATH` unset; published `v0.7.0` prerelease does not include `when` support)
> **Scope boundary:** This document records differential reference observations for the bounded `when` subset only; it does **not** claim general Jenkins pipeline equivalence.

---

## 1. Disposable Reference Environment & Cleanup

- **Container image:** `jenkins/jenkins:2.541.3-lts-jdk17` (Podman `6.1.0`, bound strictly to `127.0.0.1` with temporary `JENKINS_HOME` and `0600` ephemeral admin token).
- **Resolved Jenkins controller version:** `2.541.3`
- **Pinned / resolved plugins (`scripts/jenkins-when-live/plugins.txt`):**
  - `workflow-aggregator`: `608.v67378e9d3db_1`
  - `pipeline-model-definition`: `2.2293.v6e7193cec599` (`pipeline-model-api`, `pipeline-model-extensions`: `2.2293.v6e7193cec599`)
  - `pipeline-rest-api`: `2.41`
  - `pipeline-stage-step`: `345.va_96187909426`
  - `workflow-cps`: `4400.v300cf4f6cef5`
  - `workflow-job`: `1571.1585.v21fce07cd04d`
  - `workflow-durable-task-step`: `1479.v56e587f413a_7`
  - `workflow-basic-steps`: `1098.v808b_fd7f8cf4`
- **Reproducible command (opt-in):**

  ```sh
  python3 scripts/jenkins-when-live/run_reference_harness.py --runtime podman
  ```

- **Cleanup outcome:** Confirmed disposable container `pb-jenkins-when-ref-48609` and temporary `JENKINS_HOME` / bootstrap / wheel directories were removed (`podman ps -a --filter name=...` returned empty).

---

## 2. Differential Condition Comparison (Jenkins vs. Pipebridge Evaluator)

| Case ID | Condition / Semantics | Expected | Jenkins (`wfapi` / marker) | Pipebridge (`pipebridge_when.py`) | Match |
|---|---|---|---|---|---|
| `unset_matches_empty` | Unset `UNSET_VAR` vs. `''` | `True` | `SUCCESS` / `True` | `True` | Yes |
| `empty_matches_empty` | Empty `EMPTY_VAR=''` vs. `''` | `True` | `SUCCESS` / `True` | `True` | Yes |
| `unset_not_null_literal` | Unset `UNSET_VAR` vs. `'null'` | `False` | `NOT_EXECUTED` / `False` | `False` | Yes |
| `empty_not_null_literal` | Empty `EMPTY_VAR=''` vs. `'null'` | `False` | `NOT_EXECUTED` / `False` | `False` | Yes |
| `case_insensitive_name_exact_value` | `lower_case_var` matching `LOWER_CASE_VAR='ExactCase'` | `True` | `SUCCESS` / `True` | `True` | Yes |
| `case_sensitive_value_mismatch` | `LOWER_CASE_VAR='ExactCase'` vs. `'exactcase'` | `False` | `NOT_EXECUTED` / `False` | `False` | Yes |
| `literal_scalars` | `'false'`, `'0'`, `'true'`, `'null'` in `allOf` | `True` | `SUCCESS` / `True` | `True` | Yes |
| `combinators_and_implicit_allof` | Implicit top-level conjunction + `anyOf` + `not` | `True` | `SUCCESS` / `True` | `True` | Yes |
| `stage_env_overrides_pipeline_env` | Stage `environment` overriding pipeline `environment` when read by the same stage's `when` | `True` *(design)* | `NOT_EXECUTED` / `False` | `True` | **No (Discrepancy)** |
| `false_sequential_stage_skipped` | False `when` skips only that stage | `False` | `NOT_EXECUTED` / `False` | `False` | Yes |

---

## 3. Scheduling, Isolation, One-Time Evaluation, Parallel & Matrix Observations

Separated from pure condition-comparison checks:

- **False sequential stage isolation:** `SkippedFalseStage` (`NOT_EXECUTED`, marker absent) skipped while `AfterSkippedStage` executed (`MARKER_AFTER_SKIPPED_STAGE` present).
- **One-time evaluation under runtime mutation:** `PrepareRuntimeVar` set `env.RUNTIME_VAR = 'before'`. `OneTimeMutation` (`when { environment name: 'RUNTIME_VAR', value: 'before' }`) mutated `env.RUNTIME_VAR = 'after'` in step 1 and still executed step 2 (`MARKER_ONETIME_STEP2_RAN` present). Subsequent stage `AfterMutationSeesNewValue` (`when { environment name: 'RUNTIME_VAR', value: 'before' }`) saw `'after'` and was skipped (`NOT_EXECUTED`, `MARKER_AFTER_MUTATION_OLD` absent).
  - *Note on Jenkins `pipeline.environment` shadowing:* When `MUTATE_VAR = 'before'` was declared in `pipeline { environment { ... } }`, mutating `env.MUTATE_VAR = 'after'` inside `script {}` did **not** override `pipeline.environment` on the next stage in Jenkins `pipeline-model-definition:2.2293.v6e7193cec599`.
- **Parallel branches:** `BranchSkipped` (`RUN_BRANCH == 'yes'`) was skipped (`MARKER_BRANCH_SKIPPED` absent), `BranchActive` (`RUN_BRANCH == 'no'`) ran (`MARKER_BRANCH_ACTIVE` present), and downstream `AfterFanout` ran (`MARKER_AFTER_FANOUT` present).
- **Matrix inner stages (`TARGET` in `'linux'`, `'mac'`, `'true'`, `'null'`):** `OnlyLinux` (`TARGET == 'linux'`) ran only in the `linux` cell (`True` for `linux`; `False` for `mac`, `true`, `null`), while `AlwaysInner` (`not { SKIP_INNER == '1' }`) ran in all 4 cells.

---

## 4. Documented Discrepancy & Unresolved Equivalence Claim

### Discrepancy: Stage `environment { ... }` visibility inside the same stage's `when`

- **Status:** **Unresolved** (translator code intentionally not modified in this harness PR).
- **Versions:** Jenkins `2.541.3`, `pipeline-model-definition:2.2293.v6e7193cec599` vs. Pipebridge `0.7.0` (`f3fa2af502f37f54b89a3ea410846a2a37ccc1a3`).
- **Minimal reproduction:**

  ```groovy
  pipeline {
      agent any
      environment {
          OVERRIDE_VAR = 'pipeline_val'
      }
      stages {
          stage('StageEnvOverridesPipelineEnv') {
              when { environment name: 'OVERRIDE_VAR', value: 'stage_val' }
              environment {
                  OVERRIDE_VAR = 'stage_val'
              }
              steps {
                  echo 'MARKER_STAGE_OVERRIDE'
              }
          }
      }
  }
  ```

- **Observed vs. Expected:**
  - **Expected by Pipebridge design (`docs/when-translation-design.md` §4.2) & Pipebridge runtime:** `Evaluate when (StageEnvOverridesPipelineEnv)` receives `stage.env` (`OVERRIDE_VAR=stage_val`), so `when` evaluates to **`True`** and the stage runs.
  - **Observed in Jenkins `2.541.3` (`pipeline-model-definition:2.2293.v6e7193cec599`):** `when` is evaluated *before* the stage's `environment { ... }` block takes effect, so Jenkins sees `OVERRIDE_VAR=pipeline_val`, evaluates `when` to **`False`**, and marks `StageEnvOverridesPipelineEnv` as **`NOT_EXECUTED`**.
- **Historical GitHub validation caveat:** Prior GitHub Actions live validation results (`docs/when-live-validation-results.md`, run `47937582754` `ExplicitOverride`) validated the *emitted* Pipebridge workflow behavior under that precedence assumption. No release containing `when` should be published until this discrepancy is resolved in a separate translator fix.

---

## Correction candidate

The translator now excludes same-stage environment from the evaluation step; the reference harness expects the stage to be skipped. The historical table above describes the original run, not validation of the corrected translator. On 2026-12-08 the corrected candidate was tested using the existing disposable Jenkins 2.541.3 image with pinned pipeline-model-definition 2.2293.v6e7193cec599, a freshly installed Pipebridge wheel, and the updated expected environment snapshot. All 10 differential condition cases matched, including the stage-environment regression (Jenkins NOT_EXECUTED, helper false). Sequential isolation, one-time mutation, parallel skip and four matrix-cell observations passed; the container and temporary directory were verified removed. This compares the helper against Jenkins; generated-step regression tests separately exercise emitted workflow behavior. A fresh live GitHub Actions run is still required before release. Runtime writes shadowed by Jenkins pipeline environment remain a separate documented limitation.

## 5. Untested Boundaries

- Conflicting POSIX case-variant environment keys (`DEPLOY` vs. `deploy` with different values) are a Pipebridge target-environment safety policy (`WhenEvaluationError`, exit `1`) and were not reproduced in Jenkins `hudson.EnvVars` (which stores case-insensitive keys).
- Unsupported `when` conditions (`branch`, `tag`, `changeRequest`, `expression`, `beforeAgent`, etc.) and `tools` were not tested in this harness.
