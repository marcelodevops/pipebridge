# Migration report

- **Source:** `examples/tools-graph-live/Jenkinsfile` (sha256 `e65ed70984f64af361f632d04f4c74f665b0e2c887d24a33e400d9f36a41f779`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-09T22:38:16Z
- **Result:** converted without blockers (review assumptions below)
- **Exit code:** 0

## Summary

| Severity | Count |
| --- | --- |
| blocker | 0 |
| warning | 0 |
| info | 5 |
| translated stages | 5 |
| translated steps | 4 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Prepare | sh | 7 | `java -version; printf "first" &#62; pb-graph-local-marker` |
| Fanout / A | sh | 13 | `test ! -e pb-graph-local-marker &#38;&#38; java -version &#38;&#38; j...` |
| Fanout / B | sh | 16 | `test ! -e pb-graph-local-marker &#38;&#38; java -version &#38;&#38; j...` |
| Cells | — | 20 | (no steps) |
| Finish | sh | 36 | `test ! -e pb-graph-local-marker &#38;&#38; java -version &#38;&#38; j...` |

## Tools

Explicit bounded tools opt-in. Runtime verification: not_performed. Review the generated workflow and commit its verifier before execution.

**Next action:** Review the requested JDK and run the workflow on the acknowledged runner.

### Source sha256

| Field | Value |
| --- | --- |
| source&#95;sha256 | e65ed70984f64af361f632d04f4c74f665b0e2c887d24a33e400d9f36a41f779 |

### Sections

| Field | Value |
| --- | --- |
| sections&#91;0&#93;.span.line | 3 |
| sections&#91;0&#93;.span.col | 5 |
| sections&#91;0&#93;.source&#95;path | examples/tools-graph-live/Jenkinsfile |
| sections&#91;0&#93;.scope | pipeline |
| sections&#91;0&#93;.owners | &#91;&#93; |
| sections&#91;0&#93;.issues | &#91;&#93; |

### Entries

| Field | Value |
| --- | --- |
| entries&#91;0&#93;.declaration.tool&#95;type | jdk |
| entries&#91;0&#93;.declaration.installation | Corporate Java |
| entries&#91;0&#93;.declaration.span.line | 3 |
| entries&#91;0&#93;.declaration.span.col | 13 |
| entries&#91;0&#93;.declaration.name&#95;span.line | 3 |
| entries&#91;0&#93;.declaration.name&#95;span.col | 17 |
| entries&#91;0&#93;.declaration.section&#95;span.line | 3 |
| entries&#91;0&#93;.declaration.section&#95;span.col | 5 |
| entries&#91;0&#93;.declaration.source&#95;path | examples/tools-graph-live/Jenkinsfile |
| entries&#91;0&#93;.declaration.scope | pipeline |
| entries&#91;0&#93;.declaration.owners | &#91;&#93; |
| entries&#91;0&#93;.declaration.syntax | literal |
| entries&#91;0&#93;.declaration.issues | &#91;&#93; |
| entries&#91;0&#93;.declaration.status | blocked |
| entries&#91;0&#93;.requested.tool&#95;type | jdk |
| entries&#91;0&#93;.requested.installation | Corporate Java |
| entries&#91;0&#93;.requested.adapter | setup-java-temurin-jdk |
| entries&#91;0&#93;.requested.version | 21.0.5+11 |
| entries&#91;0&#93;.requested.distribution | temurin |
| entries&#91;0&#93;.requested.package | jdk |
| entries&#91;0&#93;.requested.architecture | x64 |
| entries&#91;0&#93;.requested.maven&#95;configuration | accept-generated-toolchain-and-isolated-settings |
| entries&#91;0&#93;.entry&#95;pointer | /tools/0 |
| entries&#91;0&#93;.status | mapped |
| entries&#91;0&#93;.issues | &#91;&#93; |
| entries&#91;0&#93;.runtime&#95;verification | not&#95;performed |

### Map metadata

| Field | Value |
| --- | --- |
| map&#95;metadata.schema&#95;version | 1 |
| map&#95;metadata.source&#95;path | docs/tools-translation/maps/jdk.json |
| map&#95;metadata.source&#95;sha256 | a6321bc15bbc85567e06a3a29c286caa183eacc16dce2f07dd2bcff9ea44c05b |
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

### Job replication

| Field | Value |
| --- | --- |
| job&#95;replication&#91;0&#93;.job&#95;id | prepare |
| job&#95;replication&#91;0&#93;.kind | sequential |
| job&#95;replication&#91;0&#93;.instances | 1 |
| job&#95;replication&#91;1&#93;.job&#95;id | fanout-a |
| job&#95;replication&#91;1&#93;.kind | parallel-branch |
| job&#95;replication&#91;1&#93;.instances | 1 |
| job&#95;replication&#91;2&#93;.job&#95;id | fanout-b |
| job&#95;replication&#91;2&#93;.kind | parallel-branch |
| job&#95;replication&#91;2&#93;.instances | 1 |
| job&#95;replication&#91;3&#93;.job&#95;id | cells |
| job&#95;replication&#91;3&#93;.kind | matrix |
| job&#95;replication&#91;3&#93;.instances | 2 |
| job&#95;replication&#91;4&#93;.job&#95;id | finish |
| job&#95;replication&#91;4&#93;.kind | sequential |
| job&#95;replication&#91;4&#93;.instances | 1 |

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

## Execution graph (jobs)

| Job ID | Name | Kind | Needs | Runs-on | Blocked |
| --- | --- | --- | --- | --- | --- |
| `prepare` | `Prepare` | `sequential` | — | `ubuntu-latest` | no |
| `fanout-a` | `Fanout / A` | `parallel-branch` | `prepare` | `ubuntu-latest` | no |
| `fanout-b` | `Fanout / B` | `parallel-branch` | `prepare` | `ubuntu-latest` | no |
| `cells` | `Cells` | `matrix` | `fanout-a, fanout-b` | `ubuntu-latest` | no |
| `finish` | `Finish` | `sequential` | `cells` | `ubuntu-latest` | no |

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
    "fanout-a": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "fanout-b": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "cells": {
      "produces_stashes": [],
      "consumes_stashes": []
    },
    "finish": {
      "produces_stashes": [],
      "consumes_stashes": []
    }
  }
}
```

## Matrix strategy

### `cells` (`Cells`)

| Property | Value |
| --- | --- |
| Status | enabled (2 cell(s) from 2 raw) |
| Fail-fast (`strategy.fail-fast`) | `false` |
| Surviving cells | `2` (of `2` raw) |
| Axes | `TARGET`: [`a`, `b`] |
| Exclusions | None |

| Cell ID | Coordinates |
| --- | --- |
| `cell-ecc6178dc2cd` | `TARGET`=`a` |
| `cell-ffee45bcf4f1` | `TARGET`=`b` |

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

- The generated workflow triggers on workflow&#95;dispatch only.
- **Next action:** Add push/pull&#95;request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 2, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 5, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
