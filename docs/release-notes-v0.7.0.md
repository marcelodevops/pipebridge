# Release notes — pipebridge v0.7.0 (ALPHA)

> **Status: release preparation (not yet tagged or published).**
> Installation links in [`README.md`](../README.md) continue to point to the
> published [`v0.6.0`](https://github.com/marcelodevops/pipebridge/releases/tag/v0.6.0)
> prerelease until `v0.7.0` is tagged and published.

## What v0.7.0 covers

Since the published `v0.6.0` alpha prerelease, Pipebridge adds **bounded
declarative `matrix` translation** ([PR #49](https://github.com/marcelodevops/pipebridge/pull/49)–[PR #55](https://github.com/marcelodevops/pipebridge/pull/55)):

1. **Literal axes and exclusions (`strategy.matrix`):**
   - Parses `matrix { axes { ... } excludes { ... } stages { ... } }` with
     literal `axis { name '...'; values ... }` and `exclude { axis { name '...'; values ... } }`.
   - Preserves YAML 1.1 / JSON-sensitive values such as `"3.10"`, `"true"`,
     and `"null"` as quoted strings in `strategy.matrix`.
   - Expands partial and multi-value `excludes` deterministically into
     `strategy.matrix.exclude`.
   - Enforces case-insensitive collision checks between matrix axis names and
     `pipeline.env`, enclosing `stage.env`, inner `stage.env`, and
     `withCredentials` `string` binding `variable:` names (`PB-MATRIX`).
   - Keeps runner selection (`runs-on`) independent of matrix axis names/values.
2. **Deterministic expansion limits (`PB-MATRIX-LIMIT`):**
   - Caps raw Cartesian expansion at `4096` combinations and surviving cells
     after exclusions at `1–256` (`0` surviving cells or `> 256` surviving cells
     block conversion with `PB-MATRIX-LIMIT`).
3. **Explicit `failFast` behavior:**
   - Emits explicit `strategy.fail-fast: false` by default, or
     `strategy.fail-fast: true` when literal `failFast true` is declared on the
     matrix stage.
   - Leaves `max-parallel` omitted.
   - `failFast true` on `parallel` stages and `options { parallelsAlwaysFailFast() }`
     remain blocked (`PB-PARALLEL-FAILFAST`).
4. **Workspace contracts, per-cell stash isolation, and upstream artifact fan-out:**
   - Requires explicit `--workspace-contract` (`schema_version: 1`) for any
     pipeline with `matrix` (`PB-WORKSPACE-TRANSFER`,
     `PB-ASSUME-WORKSPACE-ISOLATION`).
   - Isolates `PIPEBRIDGE_STASH_ROOT` per cell with `-${{ strategy.job-index }}`
     and cleans it up in `if: always()`.
   - Supports upstream non-matrix `stash` -> `matrix` `unstash` artifact
     fan-out (with 1-day retention disclosed via `PB-ASSUME-ARTIFACT-STASH`) and
     same-cell local `stash`/`unstash`.
   - Blocks matrix-produced cross-job stash consumers with `PB-STASH-AMBIGUOUS`.
5. **Matrix reporting:**
   - `migration-report.md` and `migration-report.json` record `cell_count` and
     expanded `matrix_cells` for valid matrix jobs, and explicitly note when
     matrix expansion is unavailable due to blockers.

## Live GitHub Actions validation vs. untested cases

Live GitHub Actions runs on PR #54's merge commit
([`85498fc3bfdc31a03c1daadf8e10821d0f0599e2`](https://github.com/marcelodevops/pipebridge/commit/85498fc3bfdc31a03c1daadf8e10821d0f0599e2))
are recorded in [`docs/matrix-live-validation-results.md`](matrix-live-validation-results.md):

- **Verified at GitHub Actions runtime:**
  - `matrix-live-success.yml` ([run `47714472459`](https://github.com/marcelodevops/pipebridge/actions/runs/47714472459)):
    upstream `Build` -> 5 surviving `Cross-Matrix` cells (`('3.10', 'ubuntu-latest')`,
    `('3.10', 'macos-latest')`, `('true', 'ubuntu-latest')`, `('true', 'macos-latest')`,
    `('null', 'ubuntu-latest')`) -> `Verify matrix surviving coordinates`, confirming
    transferred bytes, string-coordinate preservation, same-cell local stash restoration,
    and per-cell `PIPEBRIDGE_STASH_ROOT` cleanup.
  - `matrix-live-failfast-false.yml` ([run `47714475966`](https://github.com/marcelodevops/pipebridge/actions/runs/47714475966)):
    `ok-0` and `ok-2` succeeded with post-probe completion markers, `fail-1` failed at
    its deliberate probe while passing `always()` cleanup, `after-matrix` was skipped,
    and `observe-failfast-false` succeeded via Actions Jobs API verification.
  - `matrix-live-failfast-true.yml` ([run `47714479217`](https://github.com/marcelodevops/pipebridge/actions/runs/47714479217)):
    `fast-fail` failed at its probe, `slow-a` and `slow-b` were cancelled in-flight
    (confirmed via Actions Jobs API job conclusions and step outcomes, with start
    markers as supporting context).
- **Untested / not claimed:**
  - No Jenkins runtime-equivalence is claimed or tested.
  - `OS` axis values (`"ubuntu-latest"`, `"macos-latest"`) in `matrix-live-success.yml`
    were exercised as string matrix coordinates on `ubuntu-latest` runners, not
    across heterogeneous hosted/self-hosted OS runners.
  - Queued-before-start cancellation under `fail-fast: true` was not triggered in run
    `47714479217` (both slow siblings were already in-flight).

## Explicit limitations & blocked constructs

- Dynamic/interpolated axes (`PB-INTERP` / `PB-MATRIX`)
- `notValues` (`PB-MATRIX`)
- Nested `parallel` inside `matrix`, `matrix` inside `parallel`, or nested `matrix` (`PB-MATRIX` / `PB-PARALLEL`)
- Inner-stage `agent` directives (`PB-AGENT`)
- Non-string `withCredentials` bindings (`PB-CRED`)
- Matrix-produced cross-job stash consumers (`PB-STASH-AMBIGUOUS`)
- `max-parallel` (omitted; not emitted)
- All existing v0.6.0 boundaries (`script { }`, `when`, `parameters`, `triggers`, `input`, `post`, `options`, unmapped `@Library`, executable surrounding Groovy, etc.) remain unchanged.
