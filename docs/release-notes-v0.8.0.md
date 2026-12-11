# Release notes — pipebridge v0.8.0 (ALPHA)

**Status: release candidate, not published.** The published v0.7.0 remains
available. This candidate does not change earlier releases or tags.

## What's new since v0.7.0

### Bounded stage conditions

Literal environment conditions and recursive allOf/anyOf/not are supported
for sequential stages, parallel branches and matrix inner stages. Conditions
are evaluated once, before the stage's own environment is applied. No
credential secrets are passed to the evaluator. Unsupported conditions and
conditional cross-stage stash dependencies remain blocked.

The corrected [Jenkins reference and GitHub runtime evidence](when-reference-validation.md)
and [post-fix observation results](when-live-validation-results.md) describe
the observed behavior, including intentional evaluator failure and downstream
skips. These are bounded comparisons, not general runtime equivalence.

### Explicit exact tool opt-ins

| Supported scope | Required enablement |
| --- | --- |
| Pipeline Temurin JDK (exact 17/21 patch/build) | --enable-tools |
| Pipeline JDK across graph jobs | --enable-tools and workspace contract |
| One direct stage-local JDK | --enable-tools --enable-stage-tools |
| Sequential pipeline JDK + Maven 3.9.11 | --enable-tools --enable-maven-tools |
| Sequential pipeline JDK + Gradle 8.14.3 | --enable-tools --enable-gradle-tools |

Every case requires a valid exact tool map and applicable runner/isolation
acknowledgements. See [tools compatibility evidence](tools-release-readiness.md)
for the hosted positive and expected-negative runs and detailed limitations.
Maven and Gradle use pinned archive digests and verify selected executable
and environment before consumer steps. Gradle uses private user home.

## Fail-closed boundaries

- Tool declarations remain disabled by default; unsupported combinations
  retain PB-TOOLS and disabled draft jobs.
- No general stage or graph Maven/Gradle, wrapper translation, tools/when,
  arbitrary downloads, alias guessing or automatic dependency migration.
- No general credential or shared-library composition with Maven/Gradle.
- Neither static analysis nor conversion executes the generated workflow.
  Historical tested pins are not production version recommendations.
- Existing matrix, workspace, credential, shared-library and other unsupported
  construct boundaries remain in force.

## Publication gate

Review the candidate PR and its standard CI. Build wheel and source
distribution from the final merged commit, independently install and smoke-test
both, verify digests, and only then publish an alpha prerelease with SHA256SUMS.
Record post-publication verification separately. No tag, release, or upload is
created by this candidate.
