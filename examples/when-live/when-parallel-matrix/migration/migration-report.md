# Migration report

- **Source:** `examples/when-live/when-parallel-matrix/Jenkinsfile` (sha256 `840ce80d6c1f43cbd95e0b8b57f9ad8ff40bb3f47ed57ef7cb27c9a43193447b`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-07T22:02:08Z
- **Result:** converted without blockers (review assumptions below)
- **Exit code:** 0

## Summary

| Severity | Count |
| --- | --- |
| blocker | 0 |
| warning | 0 |
| info | 6 |
| translated stages | 5 |
| translated steps | 5 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Seed | sh | 10 | `mkdir -p dist && echo "seed-payload" > dist/seed.txt` |
| Seed | stash | 11 | `seed` |
| Fanout / BranchSkipped | sh | 19 | `echo "branch_skipped_should_not_run" > branch_skipped.txt` |
| Fanout / BranchActive | sh | 25 | `echo "branch_active_ok" > branch_active.txt` |
| MatrixBuild | — | 30 | (no steps) |
| AfterFanout | sh | 57 | `echo "after_fanout_ok" > after_fanout.txt` |

## Execution graph (jobs)

| Job ID | Name | Kind | Needs | Runs-on | Blocked |
| --- | --- | --- | --- | --- | --- |
| `seed` | `Seed` | `sequential` | — | `ubuntu-latest` | no |
| `fanout-branchskipped` | `Fanout / BranchSkipped` | `parallel-branch` | `seed` | `ubuntu-latest` | no |
| `fanout-branchactive` | `Fanout / BranchActive` | `parallel-branch` | `seed` | `ubuntu-latest` | no |
| `matrixbuild` | `MatrixBuild` | `matrix` | `fanout-branchskipped, fanout-branchactive` | `ubuntu-latest` | no |
| `afterfanout` | `AfterFanout` | `sequential` | `matrixbuild` | `ubuntu-latest` | no |

## Workspace isolation contract

Multi-job workflow generation splits Jenkins execution across isolated GitHub Actions runner workspaces. Save the expected contract below to a JSON file (for example `workspace-contract.json`) and pass `--workspace-contract workspace-contract.json` after verifying that no job relies on undeclared filesystem state from another job:

```json
{
  "schema_version": 1,
  "isolated_jobs_acknowledged": true,
  "jobs": {
    "seed": {
      "produces_stashes": [
        "seed"
      ],
      "consumes_stashes": []
    },
    "fanout-branchskipped": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "fanout-branchactive": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "matrixbuild": {
      "produces_stashes": [],
      "consumes_stashes": [
        "seed"
      ]
    },
    "afterfanout": {
      "produces_stashes": [],
      "consumes_stashes": []
    }
  }
}
```

## Matrix strategy

### `matrixbuild` (`MatrixBuild`)

| Property | Value |
| --- | --- |
| Status | enabled (4 cell(s) from 4 raw) |
| Fail-fast (`strategy.fail-fast`) | `false` |
| Surviving cells | `4` (of `4` raw) |
| Axes | `TARGET`: [`linux`, `mac`, `true`, `null`] |
| Exclusions | None |

| Cell ID | Coordinates |
| --- | --- |
| `cell-cbeb20638fc0` | `TARGET`=`linux` |
| `cell-88f3138ad0e5` | `TARGET`=`mac` |
| `cell-a3071ac795ab` | `TARGET`=`true` |
| `cell-352f26a96592` | `TARGET`=`null` |

## Conditional stages (`when`)

| Stage | Job | Source line | Execution eligibility | Condition |
| --- | --- | --- | --- | --- |
| BranchSkipped | `fanout-branchskipped` | 16 | `eligible` | `environment(name='RUN_BRANCH', value='yes')` |
| BranchActive | `fanout-branchactive` | 22 | `eligible` | `environment(name='RUN_BRANCH', value='no')` |
| OnlyLinux | `matrixbuild` | 39 | `eligible` | `environment(name='TARGET', value='linux')` |
| AlwaysInner | `matrixbuild` | 46 | `eligible` | `not(environment(name='SKIP_INNER', value='1'))` |

## Blockers

None.

## Warnings

None.

## Assumptions

### PB-ASSUME-SHELL — shell execution environment (line 1, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-ASSUME-WORKSPACE-ISOLATION — workspace isolation contract (line 1, col 1)

- The operator acknowledged via --workspace-contract that the 5 generated jobs run in isolated GitHub Actions workspaces and do not rely on unacknowledged filesystem state from other jobs.
- **Next action:** Confirm each job relies only on repository checkout or explicitly declared transfers before enabling the workflow.

### PB-TRIGGER-MANUAL — workflow trigger (line 1, col 1)

- The generated workflow triggers on workflow_dispatch only.
- **Next action:** Add push/pull_request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 2, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 8, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

### PB-ASSUME-ARTIFACT-STASH — cross-job stash (line 11, col 17)

- Stash 'seed' is uploaded as artifact 'pb-stash-seed-19b25856e1c1' with one-day retention; runner cleanup does not delete the GitHub artifact.
- **Next action:** Review selected files before running; artifacts can be downloaded by users with repository access.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
