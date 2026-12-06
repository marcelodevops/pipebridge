# Release Verification — pipebridge v0.6.0 (Alpha Prerelease)

Records the publication and independent post-publication verification of
**pipebridge v0.6.0**.

## Release Metadata & CI Evidence

- **Release URL:** <https://github.com/marcelodevops/pipebridge/releases/tag/v0.6.0>
- **Release Title / Type:** `v0.6.0 — alpha` (published GitHub prerelease; `isDraft: false`, `isPrerelease: true`)
- **Tag:** `v0.6.0` (annotated tag resolving to `6c52160e1e2b801e1a1774321997f0f835dac899`)
- **Release-Preparation Merge Commit (PR #46):** `6c52160e1e2b801e1a1774321997f0f835dac899`
- **Post-Merge CI Run:** <https://github.com/marcelodevops/pipebridge/actions/runs/47584131310>
  - `tests (python 3.10)`: `success`
  - `tests (python 3.13)`: `success`
  - `workflow lint and package smoke test`: `success`
  - `validate python-build example`: `success`

## Published Asset Checksums (`SHA256SUMS`)

```text
3796a69d5a9d3a168362b1b59469b6a85de2eabad96ec920aeff1609b217e8aa  pipebridge-0.6.0-py3-none-any.whl
3c761041baa442e528cebb1df7618cf0bedf0b13d7c414dc0f297f1226bb60f5  pipebridge-0.6.0.tar.gz
```

## Pre-Publication Verification (from clean checkout of `6c52160e1e2b801e1a1774321997f0f835dac899`)

- `python -m build` produced `pipebridge-0.6.0-py3-none-any.whl` and
  `pipebridge-0.6.0.tar.gz`; `twine check` passed for both.
- Installed each artifact into separate fresh virtual environments outside the
  checkout with `PYTHONPATH` unset:
  - Confirmed `pipebridge 0.6.0` and site-packages import paths.
  - Passed `scripts/validate-python-build-example.py` (`ALL EXAMPLE VALIDATION STEPS PASSED`).
  - Passed parallel + cross-job stash `convert` (`examples/parallel-matrix/success/build-parallel-package.Jenkinsfile` + `--workspace-contract`) and `actionlint`.
  - Passed `discover-credentials` against a local mock HTTP server covering
    exit `0`/`1`/`2`, JSON `stdout`, all three generated files, overwrite
    refusal/`--force`, and `--secrets-ready` gating on `convert`.

## Post-Publication Verification

- Independently downloaded `pipebridge-0.6.0-py3-none-any.whl`,
  `pipebridge-0.6.0.tar.gz`, and `SHA256SUMS` from the published `v0.6.0`
  release into a clean temporary directory.
- `shasum -a 256 -c SHA256SUMS` reported `OK` for both wheel and sdist.
- Confirmed `v0.6.0^{commit}` resolves to `6c52160e1e2b801e1a1774321997f0f835dac899`
  and `gh release view v0.6.0` reports `isDraft: false, isPrerelease: true`.
- Installed the downloaded wheel and sdist into separate fresh virtual
  environments outside the checkout (`PYTHONPATH` unset) and verified on both:
  - `pipebridge --version` (`pipebridge 0.6.0`) and `scripts/validate-python-build-example.py` (`ALL EXAMPLE VALIDATION STEPS PASSED`).
  - Parallel + cross-job stash `convert` (`examples/parallel-matrix/success/build-parallel-package.Jenkinsfile` + `--workspace-contract`) and `actionlint` (`exit 0`).
  - `discover-credentials` against a local mock HTTP server covering exit `0`/`1`/`2`, JSON `stdout`, all three generated files (`credential-discovery.json`, `credential-discovery.md`, `proposed-credential-map.json`), overwrite refusal/`--force`, and `--secrets-ready` gating on `convert`.
