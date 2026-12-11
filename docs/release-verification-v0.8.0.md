# Release verification — Pipebridge v0.8.0 alpha

Published December 11, 2026 as a [GitHub alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.8.0).
Signed annotated tag `v0.8.0` resolves to
`025686fe7bad74c6fe52e3eea82d44174892137f` (PR #89 merge).
[Post-merge CI](https://github.com/marcelodevops/pipebridge/actions/runs/48713664984)
passed all four jobs (Python 3.10, Python 3.13, example validation, workflow lint
and package smoke including independent wheel and sdist installs).
Local full regression on the candidate: 1,553 passed.

## Published asset digests

```text
d072fb916e860c162f7f0037546130934e796ddb979c9ef914e4f33fdb801444  pipebridge-0.8.0-py3-none-any.whl
4e80e97357232537d4186664daeccbdce7eb8fa8a665e36722bb6538de15955d  pipebridge-0.8.0.tar.gz
```

SHA256SUMS digest: `f5e2d5c3a26e0f8fe1afaa267442786518dadab564d697c13c97621cfbd1b402`.

Both archives were built from a clean Git archive of the exact merge commit.
Package name, version and Python requirement were verified. Both archives were
installed separately outside the source checkout before publication.

After uploading to a draft, all three assets were downloaded and compared
byte-for-byte with the originals. After publishing, all three were downloaded
again; SHA256SUMS verification and byte comparisons passed. Independent
installations of the downloaded wheel and sdist reported version 0.8.0 from
their respective site-packages directories; installed CLI smoke tests passed
for tools default-disabled, Maven/Gradle explicit opt-in and bounded when.
Local environments reused preinstalled packaging dependencies (system site
packages); the GitHub CI package gate used isolated environments.

This verifies distribution and conversion smoke behavior, not arbitrary
Jenkins runtime equivalence. See [tools evidence](tools-release-readiness.md)
and [when evidence](when-live-validation-results.md).
