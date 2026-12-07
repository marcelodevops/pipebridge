# Migration report

- **Source:** `examples/when-live/when-success/Jenkinsfile` (sha256 `6bcb6820e8a11d1f7b03ef38ce8fabbc8abd75c634bf0dbbfdcb93b1c5b143c4`)
- **Tool:** pipebridge 0.7.0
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
| translated steps | 9 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Prepare | sh | 16 | `echo "TARGET=from_github_env" >> "$GITHUB_ENV"` |
| Prepare | sh | 17 | `echo "prepare_ok" > prepare.txt` |
| SkippedFalse | sh | 28 | `echo "should_not_exist" > skipped_sentinel.txt` |
| ComplexTrue | sh | 2 | `printf '%s\n' "lib:${1}"` |
| ComplexTrue | sh | 69 | `printf '%s\n' "postlude:${1}"` |
| ComplexTrue | sh | 47 | `echo "complex_true" > complex_true.txt` |
| OneTimeAndOverride | sh | 56 | `echo "TARGET=mutated_mid_stage" >> "$GITHUB_ENV"` |
| OneTimeAndOverride | sh | 57 | `echo "one_time_step2_ok" > one_time_step2.txt` |
| AfterSkipped | sh | 62 | `echo "after_skipped_ok" > after_skipped.txt` |

## Libraries

Local library directories were used for static analysis only; pipebridge did not fetch repositories or execute Groovy.

| Library | Local path | Revision (unverified) | Discovered vars | Reached vars |
| --- | --- | --- | --- | --- |
| `when-live-lib` | `when-live-lib` | — | `helperNote` | `helperNote` |

| Call | Status | Source | Call chain |
| --- | --- | --- | --- |
| `helperNote` | resolved | `examples/when-live/when-success/Jenkinsfile:45:17` | `examples/when-live/when-success/Jenkinsfile:helperNote@45:17` |
| `postNote` | resolved | `examples/when-live/when-success/Jenkinsfile:46:17` | `examples/when-live/when-success/Jenkinsfile:postNote@46:17` |

## Conditional stages (`when`)

| Stage | Job | Source line | Execution eligibility | Condition |
| --- | --- | --- | --- | --- |
| SkippedFalse | `migrated-pipeline` | 20 | `eligible` | `allOf(environment(name='RUN_SKIPPED', value='yes'), environment(name='LITERAL_FALSE', value='true'))` |
| ComplexTrue | `migrated-pipeline` | 31 | `eligible` | `allOf(environment(name='EMPTY_VAR', value=''), environment(name='UNSET_VAR', value=''), environment(name='LITERAL_FALSE', value='false'), environment(name='LITERAL_ZERO', value='0'), environment(name='LITERAL_NULL', value='null'), environment(name='lower_case_var', value='ExactCase'), anyOf(environment(name='MISSING', value='nope'), not(environment(name='LOWER_CASE_VAR', value='exactcase'))))` |
| OneTimeAndOverride | `migrated-pipeline` | 50 | `eligible` | `environment(name='TARGET', value='step_override')` |

## Blockers

None.

## Warnings

None.

## Assumptions

### PB-ASSUME-LIBRARY — shared library annotation (line 1, col 1)

- Local directory 'when-live-lib' was used as library 'when-live-lib'. Jenkins library resolution was not run.
- **Next action:** Verify the local directory matches the intended Jenkins library.

### PB-ASSUME-SHELL — shell execution environment (line 2, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-SINGLE-JOB — sequential stages (line 2, col 1)

- All sequential stages are kept in a single GitHub Actions job so filesystem state (the Jenkins executor workspace) is preserved between stages.
- **Next action:** Split into multiple jobs only with explicit needs/ and artifact passing.

### PB-TRIGGER-MANUAL — workflow trigger (line 2, col 1)

- The generated workflow triggers on workflow_dispatch only.
- **Next action:** Add push/pull_request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 3, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 14, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
