# Migration report

- **Source:** `examples/tools-live/library-credentials/Jenkinsfile` (sha256 `65b78a2c62d9af31139181297e92b8d55129887f8fc579e016daaa57d4d54b4c`)
- **Tool:** pipebridge 0.10.0
- **Generated:** 2026-12-09T03:21:56Z
- **Result:** converted **with 1 blocker(s)** — the generated job is DISABLED (`if: false`)
- **Exit code:** 2

## Summary

| Severity | Count |
| --- | --- |
| blocker | 1 |
| warning | 0 |
| info | 7 |
| translated stages | 2 |
| translated steps | 3 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Build | sh | 2 | `test -z "${PB&#95;SYNTHETIC&#95;TOKEN+x}" &#38;&#38; java -version &#...` |
| Build | sh | 12 | `test -n "$PB&#95;SYNTHETIC&#95;TOKEN" &#38;&#38; java -version` |
| Test | sh | 18 | `test -z "${PB&#95;SYNTHETIC&#95;TOKEN+x}" &#38;&#38; javac -version` |

## Tools

Static mapping only. Runtime verification: not_performed. Conversion remains disabled.

**Next action:** Review declaration and section issues, supply exact mappings, resolve collisions and acknowledge runner/Maven effects. Static eligibility does not enable tools conversion in this slice.

### Source sha256

| Field | Value |
| --- | --- |
| source&#95;sha256 | 65b78a2c62d9af31139181297e92b8d55129887f8fc579e016daaa57d4d54b4c |

### Sections

| Field | Value |
| --- | --- |
| sections&#91;0&#93;.span.line | 4 |
| sections&#91;0&#93;.span.col | 5 |
| sections&#91;0&#93;.source&#95;path | examples/tools-live/library-credentials/Jenkinsfile |
| sections&#91;0&#93;.scope | pipeline |
| sections&#91;0&#93;.owners | &#91;&#93; |
| sections&#91;0&#93;.issues | &#91;&#93; |

### Entries

| Field | Value |
| --- | --- |
| entries&#91;0&#93;.declaration.tool&#95;type | jdk |
| entries&#91;0&#93;.declaration.installation | Corporate Java |
| entries&#91;0&#93;.declaration.span.line | 5 |
| entries&#91;0&#93;.declaration.span.col | 9 |
| entries&#91;0&#93;.declaration.name&#95;span.line | 5 |
| entries&#91;0&#93;.declaration.name&#95;span.col | 13 |
| entries&#91;0&#93;.declaration.section&#95;span.line | 4 |
| entries&#91;0&#93;.declaration.section&#95;span.col | 5 |
| entries&#91;0&#93;.declaration.source&#95;path | examples/tools-live/library-credentials/Jenkinsfile |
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
| conversion&#95;enabled | false |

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
| source&#95;blockers&#91;0&#93;.line | 4 |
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

## Required GitHub Actions secrets

pipebridge never reads, prints, embeds, or invents secret values. It only knows the secret names supplied in the mapping file.

| Credential ID | Bound variable | GitHub secret | Status | Reason |
| --- | --- | --- | --- | --- |
| `demo-token` | `PB&#95;SYNTHETIC&#95;TOKEN` | `PB&#95;SYNTHETIC&#95;TOKEN` | resolved | — |

### Create each secret

GitHub UI:

1. Open the target repository on GitHub.
2. Go to **Settings → Secrets and variables → Actions**.
3. Select **New repository secret**.
4. Enter the name **exactly** as shown above.
5. Enter the value yourself. pipebridge never sees, prints, or stores it.
6. Select **Add secret**.

`gh` CLI, from a clone of the target repository with `gh auth login` already completed:

```sh
gh secret set PB&#95;SYNTHETIC&#95;TOKEN
# gh prompts for the value; do not pass the value on the command line.
```

Outside the clone, add `--repo <owner>/<repo>` yourself. pipebridge does not guess or invent the repository.

After every secret above exists, re-run the same conversion with the same `--credential-map` plus `--secrets-ready`. That flag is an acknowledgement, not a verification: pipebridge still does not read or test the secret.

## Libraries

Local library directories were used for static analysis only; pipebridge did not fetch repositories or execute Groovy.

| Library | Local path | Revision (unverified) | Discovered vars | Reached vars |
| --- | --- | --- | --- | --- |
| `tools-live-lib` | `tools-live-lib` | — | `checkJava` | `checkJava` |

| Call | Status | Source | Call chain |
| --- | --- | --- | --- |
| `checkJava` | resolved | `examples/tools-live/library-credentials/Jenkinsfile:10:17` | `examples/tools-live/library-credentials/Jenkinsfile:checkJava@10:17` |

## Blockers

### PB-TOOLS — tools section (line 4, col 5)

- Tools execution remains blocked: adapter runtime validation/enablement is pending. Static mapping and operator acknowledgements do not verify installation, downloads or runtime behavior.
- **Next action:** Review tools inventory and remaining runtime enablement gates; keep every job disabled.

## Warnings

None.

## Assumptions

### PB-ASSUME-LIBRARY — shared library annotation (line 1, col 1)

- Local directory 'tools-live-lib' was used as library 'tools-live-lib'. Jenkins library resolution was not run.
- **Next action:** Verify the local directory matches the intended Jenkins library.

### PB-ASSUME-SHELL — shell execution environment (line 2, col 1)

- Steps run under 'bash --noprofile --norc -eo pipefail' on GitHub Actions; Jenkins 'sh' uses '/bin/sh -xe'. Shell differences (pipefail, tracing, tool availability) may change behavior.
- **Next action:** Review each command under 'set -eo pipefail' bash semantics.

### PB-SINGLE-JOB — sequential stages (line 2, col 1)

- All sequential stages are kept in a single GitHub Actions job so filesystem state (the Jenkins executor workspace) is preserved between stages.
- **Next action:** Split into multiple jobs only with explicit needs/ and artifact passing.

### PB-TRIGGER-MANUAL — workflow trigger (line 2, col 1)

- The generated workflow triggers on workflow&#95;dispatch only.
- **Next action:** Add push/pull&#95;request/schedule triggers deliberately after review.

### PB-ASSUME-RUNNER — agent any (line 3, col 5)

- 'agent any' does not establish the required OS, installed tools, or network access; the generated workflow assumes the 'ubuntu-latest' runner.
- **Next action:** Verify the runner image provides every tool the commands need.

### PB-ASSUME-CHECKOUT — default SCM checkout (implicit) (line 8, col 9)

- Jenkins checks out source from SCM before the first stage (default checkout). An implicit 'Checkout source (implicit)' step was inserted before the first translated step, in addition to any explicit 'checkout scm' steps (Jenkins performs both; checkouts are not deduplicated). This assumes the workflow runs in the migrated source repository.
- **Next action:** If the Jenkins job did not check out source (e.g. it only used artifacts), remove the implicit checkout step.

### PB-ASSUME-CREDENTIALS — credential setup acknowledgement (line 11, col 17)

- The user acknowledged that every secret named in the credential checklist exists in the target repository. pipebridge did not verify that and never reads secret values.
- **Next action:** Confirm each secret name matches the checklist exactly before enabling the workflow.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and linting are static checks; runtime behavior was **not** validated.
