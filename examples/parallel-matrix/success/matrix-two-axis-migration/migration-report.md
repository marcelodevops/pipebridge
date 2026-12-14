# Migration report

- **Source:** `examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile` (sha256 `91b1daeb6ffde14d1d239c5896e43be0672589fb4b7bf33e4361ffb5bff902f5`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-06T23:24:58Z
- **Result:** converted without blockers (review assumptions below)
- **Exit code:** 0

## Summary

| Severity | Count |
| --- | --- |
| blocker | 0 |
| warning | 0 |
| info | 5 |
| translated stages | 1 |
| translated steps | 0 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Cross-Matrix | — | 4 | (no steps) |

## Execution graph (jobs)

| Job ID | Name | Kind | Needs | Runs-on | Blocked |
| --- | --- | --- | --- | --- | --- |
| `cross-matrix` | `Cross-Matrix` | `matrix` | — | `ubuntu-latest` | no |

## Workspace isolation contract

Multi-job workflow generation splits Jenkins execution across isolated GitHub Actions runner workspaces. Save the expected contract below to a JSON file (for example `workspace-contract.json`) and pass `--workspace-contract workspace-contract.json` after verifying that no job relies on undeclared filesystem state from another job:

```json
{
  "schema_version": 1,
  "isolated_jobs_acknowledged": true,
  "jobs": {
    "cross-matrix": {
      "produces_stashes": [],
      "consumes_stashes": []
    }
  }
}
```

## Matrix strategy

### `cross-matrix` (`Cross-Matrix`)

| Property | Value |
| --- | --- |
| Status | enabled (3 cell(s) from 4 raw) |
| Fail-fast (`strategy.fail-fast`) | `false` |
| Surviving cells | `3` (of `4` raw) |
| Axes | `OS`: [`ubuntu-latest`, `macos-latest`]; `NODE_VERSION`: [`18`, `20`] |
| Exclusions | (`OS` in [`macos-latest`] & `NODE_VERSION` in [`18`]) |

| Cell ID | Coordinates |
| --- | --- |
| `cell-57c6d7807bcf` | `OS`=`ubuntu-latest`, `NODE_VERSION`=`18` |
| `cell-b3500a98fbbf` | `OS`=`ubuntu-latest`, `NODE_VERSION`=`20` |
| `cell-b669698b045e` | `OS`=`macos-latest`, `NODE_VERSION`=`20` |

## Blockers

None.

## Warnings

None.

## Assumptions

### PB-ASSUME-SHELL — shell execution environment (line 1, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-ASSUME-WORKSPACE-ISOLATION — workspace isolation contract (line 1, col 1)

- The operator acknowledged via --workspace-contract that the 1 generated jobs run in isolated GitHub Actions workspaces and do not rely on unacknowledged filesystem state from other jobs.
- **Next action:** Confirm each job relies only on repository checkout or explicitly declared transfers before enabling the workflow.

### PB-TRIGGER-MANUAL — workflow trigger (line 1, col 1)

- The generated workflow triggers on workflow_dispatch only.
- **Next action:** Add push/pull_request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 2, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 4, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
