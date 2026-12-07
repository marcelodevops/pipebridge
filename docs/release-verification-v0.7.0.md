# Release Verification — pipebridge v0.7.0 (Alpha Prerelease)

This document records the pre-publication and post-publication verification of
**pipebridge v0.7.0**.

## Release Metadata

- **Release URL:** <https://github.com/marcelodevops/pipebridge/releases/tag/v0.7.0>
- **Release Title / Type:** `v0.7.0 — alpha` (published GitHub prerelease; `isDraft: false`, `isPrerelease: true`)
- **Tag:** `v0.7.0` (annotated, signed tag resolving to `2848ccd0aa89533bbce007b9356ccb293ab4fa08`)
- **Merge Commit:** [`2848ccd0aa89533bbce007b9356ccb293ab4fa08`](https://github.com/marcelodevops/pipebridge/commit/2848ccd0aa89533bbce007b9356ccb293ab4fa08) (PR [#56](https://github.com/marcelodevops/pipebridge/pull/56), merged `2026-12-06T23:46:17Z`)
- **CI on Tagged Commit:** All 4 required checks passed in [run `47718186075`](https://github.com/marcelodevops/pipebridge/actions/runs/47718186075):
  - `tests (python 3.10)`: `success`
  - `tests (python 3.13)`: `success`
  - `workflow lint and package smoke test`: `success`
  - `validate python-build example`: `success`

## Asset Checksums (`SHA256`)

```text
466d145cf48fcdf59feaa093355fda3d354d32ee2961eab3ab41af3da1226486  pipebridge-0.7.0-py3-none-any.whl
8d5e52fbd206a59f32888226d3163a6a5e83bccd5f2011854e153cb071c17ec7  pipebridge-0.7.0.tar.gz
```

- `SHA256SUMS` asset SHA256 digest: `a8d4fb350c8ec260697afd864819747c47f55a4469df1c225c8f6e15bc6f3769` (190 bytes).

## Pre-Publication Verification (Clean Checkout of `2848ccd0aa89533bbce007b9356ccb293ab4fa08`)

- Confirmed `src/pipebridge/__init__.py` `__version__ == "0.7.0"`.
- Built `pipebridge-0.7.0-py3-none-any.whl` (145,583 bytes) and `pipebridge-0.7.0.tar.gz` (271,338 bytes) via `python -m build`.
- `twine check` passed on both wheel and sdist.
- Installed wheel and sdist into separate fresh virtualenvs outside the checkout with `PYTHONPATH` unset:
  - Confirmed `pipebridge --version` -> `pipebridge 0.7.0` and `import pipebridge` resolved to each venv's `site-packages/pipebridge/__init__.py`.
  - `scripts/validate-python-build-example.py`: passed on both wheel and sdist.
  - `scripts/validate-parallel-matrix-examples.py`: passed on both wheel and sdist.
  - Smoke tests passed on both wheel and sdist:
    - Matrix exclusions, string preservation (`"3.10"`, `"true"`, `"null"`), and `cell_count` / `matrix_cells` report fields (`exit 0`).
    - Missing `--workspace-contract` (`PB-WORKSPACE-TRANSFER`, `exit 2`).
    - Credential setup gating (`PB-CRED-SETUP`, `exit 2` without `--secrets-ready`; `${{ secrets.GH_API_TOKEN }}`, `exit 0` with `--secrets-ready`).
    - Unsupported matrix input (`PB-MATRIX`, `exit 2`).
    - Malformed input (unterminated string lexer error, `exit 1`).
    - `discover-credentials` against a local loopback mock Jenkins server (`exit 0`, `proposed-credential-map.json` generated).

## Post-Publication Verification (Downloaded Release Assets)

- Downloaded `pipebridge-0.7.0-py3-none-any.whl`, `pipebridge-0.7.0.tar.gz`, and `SHA256SUMS` from `v0.7.0` into a fresh temporary directory via `gh release download v0.7.0`.
- `shasum -a 256 -c SHA256SUMS` passed for both archives; digests matched the pre-publication hashes byte-for-byte.
- Confirmed `git rev-parse 'v0.7.0^{commit}'` resolves to `2848ccd0aa89533bbce007b9356ccb293ab4fa08` and `gh release view v0.7.0` reports `isDraft: false`, `isPrerelease: true`.
- Repeated the full fresh-venv validation matrix (`PYTHONPATH` unset) on both downloaded wheel and downloaded sdist:
  - `pipebridge --version` (`pipebridge 0.7.0`), `site-packages` import paths, `validate-python-build-example.py`, `validate-parallel-matrix-examples.py`, and all 6 CLI smoke tests (including local mock-server `discover-credentials`) passed on both downloaded artifacts.
