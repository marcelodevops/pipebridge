# Pipebridge v0.9.0 alpha

The [published alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.9.0) adds opt-in migration for bounded Jenkins Declarative
`post` actions. Conversion defaults to reporting and disabling workflows
with post actions until the applicable opt-in is supplied.

| Scope | Enablement |
| --- | --- |
| Stage post in a standalone sequential pipeline | `--enable-stage-post` |
| Pipeline post in a standalone sequential pipeline | `--enable-pipeline-post` |
| Stage post in sequential stages, parallel branches, or matrix inner stages of a graph | `--enable-stage-post` and workspace contract v1 |
| Pipeline post in a graph | `--enable-pipeline-post` and workspace contract v2 |

Supply both flags when the Jenkinsfile uses both scopes. A graph using
both scopes uses workspace contract v2.

The executable conditions are `always`, `failure`, `success`,
`unsuccessful`, and `cleanup`, with bounded literal shell and echo
commands. Stage post shares the stage workspace and environment. A stage
skipped by `when` skips its post. A failure in post contributes to the
result and remains visible after cleanup. Matrix post requires fail-fast
to be disabled.

A graph finalizer uses a fresh workspace and receives declared files
from unconditional sequential jobs or parallel branches. Missing files
and inconsistent dependency outcomes stop post commands. Handoff uploads
request one-day retention. See the [migration guide](post-translation-design.md)
and [runnable example](../examples/parallel-matrix/README.md#matrix-stage-post-and-pipeline-post)
for the contract and conversion command.

Post on enclosing parallel or matrix stages, historical conditions,
unstable and aborted outcomes, and cancellation parity remain outside
the supported scope. Hosted verification covers bounded cases.

## Verification evidence

- Sequential `when`, stage post, and pipeline cleanup passed in
  [a skipped-stage run](https://github.com/marcelodevops/pipebridge/actions/runs/49037695206)
  and [a deliberate body failure](https://github.com/marcelodevops/pipebridge/actions/runs/49037695239).
- [The matrix example](https://github.com/marcelodevops/pipebridge/actions/runs/49056091691)
  verified cell-local cleanup and pipeline artifact restoration.
- [A missing artifact](https://github.com/marcelodevops/pipebridge/actions/runs/49030121718)
  blocked all finalizer post commands.
- [A failing success command](https://github.com/marcelodevops/pipebridge/actions/runs/49126715744)
  triggered unsuccessful and cleanup while preserving the failure.
- [Distribution smoke checks](https://github.com/marcelodevops/pipebridge/actions/runs/49153010495)
  exercised the default and opt-in paths with installed wheel and source packages.
- The tag resolves to `6fe151d2bb49d789dd91be5660cf25b9831445b3`.
  [Main CI](https://github.com/marcelodevops/pipebridge/actions/runs/49157919176)
  passed on that commit. Both downloaded packages matched the published
  SHA-256 manifest after upload.
