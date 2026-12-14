# Migration report

- **Source:** `Jenkinsfile` (sha256 `2c986ed778bd75556627f6f8623edf2c4a8371e9c545f81ba5f87009f0924ae5`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-07T00:00:00Z
- **Result:** converted **with 2 blocker(s)** — the generated job is DISABLED (`if: false`)
- **Exit code:** 2

## Summary

| Severity | Count |
| --- | --- |
| blocker | 2 |
| warning | 1 |
| info | 6 |
| translated stages | 3 |
| translated steps | 4 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Init | checkout | 9 | `checkout scm` |
| Init | sh | 10 | `terraform init -input=false` |
| Plan | sh | 15 | `terraform plan -out=tfplan` |
| Plan | sh | 16 | `echo "Plan for build $BUILD_NUMBER ready"` |
| Deploy | — | 19 | **not migrated** (contains blockers; placeholder step fails loudly) |

## Input approvals (review only)

- `Deploy` at line 20: parameterless approval

## Blockers

### PB-INPUT — input approval gate (line 20, col 13)

- Stage 'Deploy' waits for interactive approval; no workflow_dispatch equivalent exists.
- **Next action:** Use a GitHub environment with required reviewers and attach the deploy steps to a deployment job.

### PB-INTERP — Groovy interpolated string in echo (line 24, col 39)

- In stage 'Deploy': Groovy would substitute '${BUILD_NUMBER}' at pipeline runtime; pipebridge only translates string forms whose meaning can be preserved.
- **Next action:** Compute the value in a workflow step (e.g. from the github context) and pass it as a shell variable, deliberately chosen by a human.

## Warnings

### PB-JENV — sh command (line 16, col 42)

- Jenkins-specific variable 'BUILD_NUMBER' is referenced in shell text.
- **Next action:** Map it to a GitHub Actions equivalent (e.g. github.run_number) or remove it, deliberately.

## Assumptions

### PB-ASSUME-SHELL — shell execution environment (line 1, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-SINGLE-JOB — sequential stages (line 1, col 1)

- All sequential stages are kept in a single GitHub Actions job so filesystem state (the Jenkins executor workspace) is preserved between stages.
- **Next action:** Split into multiple jobs only with explicit needs/ and artifact passing.

### PB-TRIGGER-MANUAL — workflow trigger (line 1, col 1)

- The generated workflow triggers on workflow_dispatch only.
- **Next action:** Add push/pull_request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 2, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 7, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

### PB-ASSUME-CHECKOUT — checkout scm (line 9, col 17)

- 'checkout scm' is translated to the pinned actions/checkout step; the workflow is assumed to run in the migrated source repository.
- **Next action:** Confirm the workflow's repository matches the Jenkins SCM.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | — not available on PATH (linting skipped) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
