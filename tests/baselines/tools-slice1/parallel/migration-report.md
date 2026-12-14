# Migration report

- **Source:** `Jenkinsfile` (sha256 `70c2a540e69b7498c345fd53ae8ccf071dac43433650f886a267fee8f04abbde`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-07T00:00:00Z
- **Result:** converted without blockers (review assumptions below)
- **Exit code:** 0

## Summary

| Severity | Count |
| --- | --- |
| blocker | 0 |
| warning | 0 |
| info | 5 |
| translated stages | 4 |
| translated steps | 4 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Prepare | echo | 9 | `Preparing workspace` |
| Verify / Unit Tests | sh | 23 | `printf "%s:%s:%s\n" "$APP_NAME" "$SUITE" "$TEST_TYPE"` |
| Verify / Lint | sh | 31 | `printf "%s:%s:%s\n" "$APP_NAME" "$SUITE" "$TEST_TYPE"` |
| Summary | echo | 38 | `All parallel verification jobs completed` |

## Execution graph (jobs)

| Job ID | Name | Kind | Needs | Runs-on | Blocked |
| --- | --- | --- | --- | --- | --- |
| `prepare` | `Prepare` | `sequential` | — | `ubuntu-latest` | no |
| `verify-unit-tests` | `Verify / Unit Tests` | `parallel-branch` | `prepare` | `ubuntu-latest` | no |
| `verify-lint` | `Verify / Lint` | `parallel-branch` | `prepare` | `ubuntu-latest` | no |
| `summary` | `Summary` | `sequential` | `verify-unit-tests, verify-lint` | `ubuntu-latest` | no |

## Workspace isolation contract

Multi-job workflow generation splits Jenkins execution across isolated GitHub Actions runner workspaces. Save the expected contract below to a JSON file (for example `workspace-contract.json`) and pass `--workspace-contract workspace-contract.json` after verifying that no job relies on undeclared filesystem state from another job:

```json
{
  "schema_version": 1,
  "isolated_jobs_acknowledged": true,
  "jobs": {
    "prepare": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "verify-unit-tests": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "verify-lint": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "summary": {
      "produces_stashes": [],
      "consumes_stashes": []
    }
  }
}
```

## Blockers

None.

## Warnings

None.

## Assumptions

### PB-ASSUME-SHELL — shell execution environment (line 1, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-ASSUME-WORKSPACE-ISOLATION — workspace isolation contract (line 1, col 1)

- The operator acknowledged via --workspace-contract that the 4 generated jobs run in isolated GitHub Actions workspaces and do not rely on unacknowledged filesystem state from other jobs.
- **Next action:** Confirm each job relies only on repository checkout or explicitly declared transfers before enabling the workflow.

### PB-TRIGGER-MANUAL — workflow trigger (line 1, col 1)

- The generated workflow triggers on workflow_dispatch only.
- **Next action:** Add push/pull_request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 2, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 7, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | — not available on PATH (linting skipped) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
