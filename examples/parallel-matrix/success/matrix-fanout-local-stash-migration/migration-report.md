# Migration report

- **Source:** `examples/parallel-matrix/success/matrix-fanout-local-stash.Jenkinsfile` (sha256 `976c1b7edb69752a39bacb5fe4c2efa2b1f5eaadb51db67c5a54eba1ead2ac08`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-06T23:24:58Z
- **Result:** converted without blockers (review assumptions below)
- **Exit code:** 0

## Summary

| Severity | Count |
| --- | --- |
| blocker | 0 |
| warning | 0 |
| info | 6 |
| translated stages | 2 |
| translated steps | 2 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Build | sh | 6 | `mkdir -p dist && echo "artifact-payload" > dist/app.txt` |
| Build | stash | 7 | `dist-bin` |
| Cross-Matrix | — | 10 | (no steps) |

## Execution graph (jobs)

| Job ID | Name | Kind | Needs | Runs-on | Blocked |
| --- | --- | --- | --- | --- | --- |
| `build` | `Build` | `sequential` | — | `ubuntu-latest` | no |
| `cross-matrix` | `Cross-Matrix` | `matrix` | `build` | `ubuntu-latest` | no |

## Workspace isolation contract

Multi-job workflow generation splits Jenkins execution across isolated GitHub Actions runner workspaces. Save the expected contract below to a JSON file (for example `workspace-contract.json`) and pass `--workspace-contract workspace-contract.json` after verifying that no job relies on undeclared filesystem state from another job:

```json
{
  "schema_version": 1,
  "isolated_jobs_acknowledged": true,
  "jobs": {
    "build": {
      "produces_stashes": [
        "dist-bin"
      ],
      "consumes_stashes": []
    },
    "cross-matrix": {
      "produces_stashes": [],
      "consumes_stashes": [
        "dist-bin"
      ]
    }
  }
}
```

## Matrix strategy

### `cross-matrix` (`Cross-Matrix`)

| Property | Value |
| --- | --- |
| Status | enabled (5 cell(s) from 6 raw) |
| Fail-fast (`strategy.fail-fast`) | `false` |
| Surviving cells | `5` (of `6` raw) |
| Axes | `PY`: [`3.10`, `true`, `null`]; `OS`: [`ubuntu-latest`, `macos-latest`] |
| Exclusions | (`PY` in [`null`] & `OS` in [`macos-latest`]) |

| Cell ID | Coordinates |
| --- | --- |
| `cell-b125a338b647` | `PY`=`3.10`, `OS`=`ubuntu-latest` |
| `cell-e83f6719f63f` | `PY`=`3.10`, `OS`=`macos-latest` |
| `cell-e4a5be22691e` | `PY`=`true`, `OS`=`ubuntu-latest` |
| `cell-7a8efe0351c6` | `PY`=`true`, `OS`=`macos-latest` |
| `cell-ce0cde1131c2` | `PY`=`null`, `OS`=`ubuntu-latest` |

## Blockers

None.

## Warnings

None.

## Assumptions

### PB-ASSUME-SHELL — shell execution environment (line 1, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-ASSUME-WORKSPACE-ISOLATION — workspace isolation contract (line 1, col 1)

- The operator acknowledged via --workspace-contract that the 2 generated jobs run in isolated GitHub Actions workspaces and do not rely on unacknowledged filesystem state from other jobs.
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

### PB-ASSUME-ARTIFACT-STASH — cross-job stash (line 7, col 17)

- Stash 'dist-bin' is uploaded as artifact 'pb-stash-dist-bin-ad227f20cf42' with one-day retention; runner cleanup does not delete the GitHub artifact.
- **Next action:** Review selected files before running; artifacts can be downloaded by users with repository access.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
