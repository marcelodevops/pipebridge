# Pipebridge v0.10.0 alpha

The [published alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.10.0) adds offline review for Jenkins Declarative stage approvals.
Conversion reports the location of directly inventoried approval directives
and classifies the bounded parameterless shape while keeping the generated
workflow disabled under `PB-INPUT`.

## Inspect saved approval evidence

The `inspect-approval-environment` command checks the repository and
environment named in a saved GitHub.com response, the required reviewer
rule, and self-review prevention. Optional arguments compare the exact
set of expected user and team IDs and check a saved policy for one
literal deployment branch. You can select a Jenkins `input` directive by
line and record its stage, position, and analyzed source digest.

The report includes SHA-256 digests of the exact environment and branch
snapshot bytes. These identify the reviewed inputs. Snapshot authenticity
and freshness, administrator bypass, reviewer access, and live enforcement
remain unverified. The command reads local files and leaves workflow
enablement disabled.

## Try the example

The [offline example](../examples/approval-evidence/README.md) includes an
inert Jenkinsfile and synthetic snapshots. It demonstrates matching evidence,
a deliberate branch mismatch, and the disabled workflow produced by
conversion. The [approval migration design](input-approval-design.md)
documents the scope and remaining runtime acceptance work.

The [distribution smoke checks](https://github.com/marcelodevops/pipebridge/actions/runs/49372813011)
exercise the example using fresh wheel and source distribution installs.

The release tag resolves to `9a87a5bce93b3a56c9335457a39cb293fabb87db`.
[Main CI](https://github.com/marcelodevops/pipebridge/actions/runs/49379328085)
passed on that commit. Fresh local installs from both packages passed,
and both packages downloaded from the release matched `SHA256SUMS`.
