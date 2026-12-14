# Migration report

- **Source:** `examples/tools-gradle-opt-in/Jenkinsfile` (sha256 `ab73bfa2f1b66aa410cc7b0d0acca2aca6c71dd516bc7794658a840a559ebdc1`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-11T04:04:40Z
- **Result:** converted without blockers (review assumptions below)
- **Exit code:** 0

## Summary

| Severity | Count |
| --- | --- |
| blocker | 0 |
| warning | 0 |
| info | 5 |
| translated stages | 1 |
| translated steps | 2 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Build | sh | 10 | `gradle --no-daemon --offline -p examples/tools-gradle-opt-in probe` |
| Build | sh | 11 | `gradle --version` |

## Tools

Explicit bounded tools opt-in. Runtime verification: not_performed. Review the generated workflow and commit its verifier before execution.

**Next action:** Review the requested JDK and run the workflow on the acknowledged runner.

### Source sha256

| Field | Value |
| --- | --- |
| source&#95;sha256 | ab73bfa2f1b66aa410cc7b0d0acca2aca6c71dd516bc7794658a840a559ebdc1 |

### Sections

| Field | Value |
| --- | --- |
| sections&#91;0&#93;.span.line | 3 |
| sections&#91;0&#93;.span.col | 5 |
| sections&#91;0&#93;.source&#95;path | examples/tools-gradle-opt-in/Jenkinsfile |
| sections&#91;0&#93;.scope | pipeline |
| sections&#91;0&#93;.owners | &#91;&#93; |
| sections&#91;0&#93;.issues | &#91;&#93; |

### Entries

| Field | Value |
| --- | --- |
| entries&#91;0&#93;.declaration.tool&#95;type | jdk |
| entries&#91;0&#93;.declaration.installation | Corporate Java |
| entries&#91;0&#93;.declaration.span.line | 4 |
| entries&#91;0&#93;.declaration.span.col | 9 |
| entries&#91;0&#93;.declaration.name&#95;span.line | 4 |
| entries&#91;0&#93;.declaration.name&#95;span.col | 13 |
| entries&#91;0&#93;.declaration.section&#95;span.line | 3 |
| entries&#91;0&#93;.declaration.section&#95;span.col | 5 |
| entries&#91;0&#93;.declaration.source&#95;path | examples/tools-gradle-opt-in/Jenkinsfile |
| entries&#91;0&#93;.declaration.scope | pipeline |
| entries&#91;0&#93;.declaration.owners | &#91;&#93; |
| entries&#91;0&#93;.declaration.syntax | literal |
| entries&#91;0&#93;.declaration.issues | &#91;&#93; |
| entries&#91;0&#93;.declaration.status | blocked |
| entries&#91;0&#93;.requested.tool&#95;type | jdk |
| entries&#91;0&#93;.requested.installation | Corporate Java |
| entries&#91;0&#93;.requested.adapter | setup-java-temurin-jdk |
| entries&#91;0&#93;.requested.version | 17.0.13+11 |
| entries&#91;0&#93;.requested.distribution | temurin |
| entries&#91;0&#93;.requested.package | jdk |
| entries&#91;0&#93;.requested.architecture | x64 |
| entries&#91;0&#93;.requested.maven&#95;configuration | accept-generated-toolchain-and-isolated-settings |
| entries&#91;0&#93;.entry&#95;pointer | /tools/0 |
| entries&#91;0&#93;.status | mapped |
| entries&#91;0&#93;.issues | &#91;&#93; |
| entries&#91;0&#93;.runtime&#95;verification | not&#95;performed |
| entries&#91;1&#93;.declaration.tool&#95;type | gradle |
| entries&#91;1&#93;.declaration.installation | Corporate Gradle |
| entries&#91;1&#93;.declaration.span.line | 5 |
| entries&#91;1&#93;.declaration.span.col | 9 |
| entries&#91;1&#93;.declaration.name&#95;span.line | 5 |
| entries&#91;1&#93;.declaration.name&#95;span.col | 16 |
| entries&#91;1&#93;.declaration.section&#95;span.line | 3 |
| entries&#91;1&#93;.declaration.section&#95;span.col | 5 |
| entries&#91;1&#93;.declaration.source&#95;path | examples/tools-gradle-opt-in/Jenkinsfile |
| entries&#91;1&#93;.declaration.scope | pipeline |
| entries&#91;1&#93;.declaration.owners | &#91;&#93; |
| entries&#91;1&#93;.declaration.syntax | literal |
| entries&#91;1&#93;.declaration.issues&#91;0&#93; | unsupported&#95;type |
| entries&#91;1&#93;.declaration.status | blocked |
| entries&#91;1&#93;.requested.tool&#95;type | gradle |
| entries&#91;1&#93;.requested.installation | Corporate Gradle |
| entries&#91;1&#93;.requested.adapter | gradle-pinned-archive |
| entries&#91;1&#93;.requested.version | 8.14.3 |
| entries&#91;1&#93;.requested.distribution | gradle |
| entries&#91;1&#93;.requested.package | binary-zip |
| entries&#91;1&#93;.requested.architecture | x64 |
| entries&#91;1&#93;.requested.integrity | pinned-sha256 |
| entries&#91;1&#93;.entry&#95;pointer | /tools/1 |
| entries&#91;1&#93;.status | mapped |
| entries&#91;1&#93;.issues | &#91;&#93; |
| entries&#91;1&#93;.runtime&#95;verification | not&#95;performed |

### Map metadata

| Field | Value |
| --- | --- |
| map&#95;metadata.schema&#95;version | 1 |
| map&#95;metadata.source&#95;path | examples/tools-gradle-opt-in/tools.json |
| map&#95;metadata.source&#95;sha256 | b962cab801159b9d604323185d978227f0d5b3d4abd662ca806288c62b7793a9 |
| map&#95;metadata.runner&#95;contract.runs&#95;on | ubuntu-latest |
| map&#95;metadata.runner&#95;contract.os | linux |
| map&#95;metadata.runner&#95;contract.architecture | x64 |
| map&#95;metadata.runner&#95;contract.installation | setup-action-download |
| map&#95;metadata.runner&#95;contract.acknowledged | true |

### Action

| Field | Value |
| --- | --- |
| action.uses | actions/setup-java@dd06d9cba3e5552c54d9f8ea23572deb30010f7c |
| action.tag | v6.0.0 |

### Gradle adapter

| Field | Value |
| --- | --- |
| gradle&#95;adapter.version | 8.14.3 |
| gradle&#95;adapter.archive&#95;sha256 | bd71102213493060956ec229d946beee57158dbd89d0e62b91bca0fa2c5f3531 |
| gradle&#95;adapter.conversion&#95;enabled | true |
| gradle&#95;adapter.runtime&#95;verification | not&#95;performed |
| gradle&#95;adapter.integrity | Reviewed distribution pin; not publisher signature verification. |

### Static eligible

| Field | Value |
| --- | --- |
| static&#95;eligible | true |

### Runtime verification

| Field | Value |
| --- | --- |
| runtime&#95;verification | not&#95;performed |

### Conversion enabled

| Field | Value |
| --- | --- |
| conversion&#95;enabled | true |

### Issues

| Field | Value |
| --- | --- |
| issues | &#91;&#93; |

### Collisions

| Field | Value |
| --- | --- |
| collisions | &#91;&#93; |

### Unused mappings

| Field | Value |
| --- | --- |
| unused&#95;mappings | &#91;&#93; |

### Source blockers

| Field | Value |
| --- | --- |
| source&#95;blockers&#91;0&#93;.code | PB-TOOLS |
| source&#95;blockers&#91;0&#93;.line | 3 |
| source&#95;blockers&#91;0&#93;.col | 5 |
| source&#95;blockers&#91;0&#93;.source&#95;path | null |
| source&#95;blockers&#91;0&#93;.call&#95;chain | &#91;&#93; |

### Side effects

| Field | Value |
| --- | --- |
| side&#95;effects.maven&#95;settings | Isolated runner-temp settings; overwrite-settings false preserves existing settings but creates a missing file. |
| side&#95;effects.maven&#95;toolchain | At the reviewed action pin, toolchains.xml is generated under the isolated runner-temp settings-path; default Maven files were unchanged in hosted probes. |
| side&#95;effects.acknowledgement | Each requested maven&#95;configuration acknowledges these effects; runner&#95;contract.acknowledged is an operator assertion, not runtime verification. |
| side&#95;effects.availability | Runner, archive digest, vendor availability and installed version remain runtime unverified; the action pin establishes action identity only. |

## Blockers

None.

## Warnings

None.

## Assumptions

### PB-ASSUME-SHELL — shell execution environment (line 1, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-SINGLE-JOB — sequential stages (line 1, col 1)

- All sequential stages are kept in a single GitHub Actions job so filesystem state (the Jenkins executor workspace) is preserved between stages.
- **Next action:** Split into multiple jobs only with explicit needs/ and artifact passing.

### PB-TRIGGER-MANUAL — workflow trigger (line 1, col 1)

- The generated workflow triggers on workflow&#95;dispatch only.
- **Next action:** Add push/pull&#95;request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 2, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 8, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
