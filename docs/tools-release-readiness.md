# Tools compatibility and release-readiness review

Baseline: main at `8cb7dd0e3a3c78a26afa0e68d8c9b6820a159c50` (PR #87).
This review is not a release, a new enablement decision, or a claim of
general Jenkins runtime equivalence.

| Scope | Explicit opt-in | Prior live evidence |
| --- | --- | --- |
| Exact Temurin JDK 17/21, sequential | `--enable-tools` | [#76](https://github.com/marcelodevops/pipebridge/pull/76) |
| Pipeline JDK in parallel/matrix | Above plus workspace contract | [#77](https://github.com/marcelodevops/pipebridge/pull/77) |
| One direct stage-local JDK | Above plus `--enable-stage-tools` | [#80](https://github.com/marcelodevops/pipebridge/pull/80) |
| Sequential JDK + Maven 3.9.11 | Above plus `--enable-maven-tools` (no stage opt-in required) | [#84](https://github.com/marcelodevops/pipebridge/pull/84) |
| Sequential JDK + Gradle 8.14.3 | Above plus `--enable-gradle-tools` (no stage opt-in required) | [#87](https://github.com/marcelodevops/pipebridge/pull/87) |

Here "above" means the base `--enable-tools` flag, not cumulative
scope flags. Every tools conversion also requires a valid exact tool map and
the documented runner and isolation acknowledgements.

The [JDK runtime investigation](https://github.com/marcelodevops/pipebridge/actions/runs/48220762351)
verified exact patch/build, workspace continuity and isolated Maven settings.
Unavailable versions, signature failure, and network failure were expected-red
and stopped before consumers. This was probe evidence, not a claim about
arbitrary generated pipelines. Synthetic credentials are not real secret
service proof.

Maven and Gradle have separately reviewed archive integrity/network probes
([#82](https://github.com/marcelodevops/pipebridge/pull/82),
[#85](https://github.com/marcelodevops/pipebridge/pull/85)). The generated
Gradle [runtime run](https://github.com/marcelodevops/pipebridge/actions/runs/48710542505)
verified JDK 17.0.13+11, exact Gradle 8.14.3, a real offline build task and
private Gradle user home; the competing launcher failed at PATH verification,
and both consumers skipped. The overall red is intentional. See #84 for the
analogous generated Maven live evidence.

## Consolidated regression gate

The standard suite retains the pre-tools byte baselines for no-tools workflows,
reports, scripts and CLI outcomes. New tests regenerate Maven and Gradle
workflows and scripts using the actual CLI in disposable workspaces, compare
their bytes with checked-in examples, and exercise those generated scripts
with synthetic archives, shell launchers and simulated network failure.
These assertions cover corrupt digest, unsafe archive members, duplicate files,
missing launchers, unsuccessful download cleanup, executable selection,
home/version mismatch and independent opt-in flag combinations. Synthetic
archives and launchers do not replace the hosted runtime evidence.

## Boundaries

Default output remains disabled for tools declarations. Unsupported maps,
unrelated blockers and unsupported scope combinations stay fail-closed.
Maven/Gradle are not generalized to stage scopes, graph jobs, credentials,
shared libraries, wrapper translation or tools/when combinations.
No build dependency/plugin provenance or arbitrary shell sandbox is promised.
Historical exact pins are compatibility targets, not current-version
recommendations. Each conversion report records runtime verification as
not performed: actual availability and behavior must be verified on the
target runner.

Before publishing a release, require green standard CI, review these
boundaries and evidence, and separately verify versioned distribution artifacts
and release metadata. No release or version bump is included here.
