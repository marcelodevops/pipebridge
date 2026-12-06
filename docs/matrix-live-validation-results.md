# Live GitHub Actions Validation Results for Declarative Matrix

> **Tested commit (`main` / PR #54 merge commit):** [`85498fc3bfdc31a03c1daadf8e10821d0f0599e2`](https://github.com/marcelodevops/pipebridge/commit/85498fc3bfdc31a03c1daadf8e10821d0f0599e2) (PR [#54](https://github.com/marcelodevops/pipebridge/pull/54), merged `2026-12-06T23:05:11Z`)
> **Required CI on tested commit:** All 4 checks passed in [run `47714028903`](https://github.com/marcelodevops/pipebridge/actions/runs/47714028903) (`tests (python 3.10)`, `tests (python 3.13)`, `workflow lint and package smoke test`, `validate python-build example`).
> **Dispatch note:** `gh workflow run ... --ref 85498fc3bfdc31a03c1daadf8e10821d0f0599e2` is rejected by GitHub's `workflow_dispatch` API (`HTTP 422: No ref found`), because `workflow_dispatch` requires a branch or tag ref. All three workflows were dispatched with `--ref main` while `refs/heads/main` pointed to `85498fc3bfdc31a03c1daadf8e10821d0f0599e2`, and every run's `headSha` was verified as `85498fc3bfdc31a03c1daadf8e10821d0f0599e2`.

---

## 1. Run Summary

| Workflow | Run ID & URL | `headSha` | Overall Run Color | Validation Verdict |
|---|---|---|---|---|
| `matrix-live-success.yml` | [`47714472459`](https://github.com/marcelodevops/pipebridge/actions/runs/47714472459) | `85498fc3bfdc31a03c1daadf8e10821d0f0599e2` | `success` | **PASS** — all 7 jobs succeeded |
| `matrix-live-failfast-false.yml` | [`47714475966`](https://github.com/marcelodevops/pipebridge/actions/runs/47714475966) | `85498fc3bfdc31a03c1daadf8e10821d0f0599e2` | `failure` *(expected)* | **PASS** — observer succeeded; only `fail-1` failed at deliberate probe |
| `matrix-live-failfast-true.yml` | [`47714479217`](https://github.com/marcelodevops/pipebridge/actions/runs/47714479217) | `85498fc3bfdc31a03c1daadf8e10821d0f0599e2` | `failure` *(expected)* | **PASS** — observer succeeded; in-flight cancellation observed via Actions API |

---

## 2. Per-Job & Critical-Step Outcomes

### 2.1 `matrix-live-success.yml` ([`47714472459`](https://github.com/marcelodevops/pipebridge/actions/runs/47714472459))

- **`Build`** (`146287428956`): `success` — created `dist/app.txt`, archived `dist-bin`, uploaded `pb-stash-dist-bin-83862666c1a2` (270 B), and cleaned up `PIPEBRIDGE_STASH_ROOT`.
- **`Cross-Matrix` (5 surviving cells, all `success`)**:
  - `Cross-Matrix (3.10, ubuntu-latest)` (`146287469952`): `success`
  - `Cross-Matrix (true, ubuntu-latest)` (`146287469975`): `success`
  - `Cross-Matrix (true, macos-latest)` (`146287469979`): `success`
  - `Cross-Matrix (null, ubuntu-latest)` (`146287469992`): `success`
  - `Cross-Matrix (3.10, macos-latest)` (`146287470033`): `success`
  - In every cell: `Download stash dist-bin`, `Prepare Cell`..`Verify Cell (step 3)`, `Assert transferred bytes and string coordinates (live probe)`, `Upload validation-only cell result`, `Remove pipebridge stash`, and `Verify cell-scoped stash cleanup (live probe)` all exited `success`.
- **`Verify matrix surviving coordinates (live probe)`** (`146287543679`): `success`
  - Downloaded all 5 `live-val-cell-0..4` artifacts (205–206 B each).
  - Observer log: `Verified exact 5 surviving string coordinates: [('3.10', 'macos-latest'), ('3.10', 'ubuntu-latest'), ('null', 'ubuntu-latest'), ('true', 'macos-latest'), ('true', 'ubuntu-latest')]`.

### 2.2 `matrix-live-failfast-false.yml` ([`47714475966`](https://github.com/marcelodevops/pipebridge/actions/runs/47714475966))

- **`Cross-Matrix (ok-0)`** (`146287440727`): `success` — completed `Controlled failure probe on fail-1`, uploaded post-probe completion marker `live-ff-false-cell-0` (141 B), and passed `Verify always() cleanup removed populated stash root`.
- **`Cross-Matrix (fail-1)`** (`146287440997`): `failure`
  - Setup steps (`Checkout source (implicit)`, `Create local stash`, `Create local stash (step 2)`): `success`
  - `Controlled failure probe on fail-1`: `failure` (deliberate exit 1)
  - `Record validation-only completion marker` & `Upload validation-only completion marker`: `skipped`
  - `Remove pipebridge stash` & `Verify always() cleanup removed populated stash root` (`if: always()`): `success`
- **`Cross-Matrix (ok-2)`** (`146287441020`): `success` — completed `Controlled failure probe on fail-1`, uploaded post-probe completion marker `live-ff-false-cell-2` (141 B), and passed `Verify always() cleanup removed populated stash root`.
- **`Ordinary downstream job (must be skipped)`** (`146287503347`): `skipped`
- **`Observe fail-fast false outcomes (live probe)`** (`146287501795`): `success`
  - Observer log: `Verified fail-fast: false -> ok-0/ok-2 succeeded post-probe, fail-1 failed in probe with cleanup verified, after-matrix skipped: ['ok-0', 'ok-2']`.

### 2.3 `matrix-live-failfast-true.yml` ([`47714479217`](https://github.com/marcelodevops/pipebridge/actions/runs/47714479217))

- **`Cross-Matrix (fast-fail)`** (`146287451650`): `failure`
  - `Record cell start marker (live probe)` & `Upload start marker`: `success`
  - `Controlled failure or bounded wait`: `failure` (deliberate exit 1 after 5s)
  - `Upload completion marker`: `skipped`
- **`Cross-Matrix (slow-a)`** (`146287451948`): `cancelled`
  - `Record cell start marker (live probe)` & `Upload start marker`: `success`
  - `Controlled failure or bounded wait`: `cancelled`
  - `Upload completion marker`: `skipped`
- **`Cross-Matrix (slow-b)`** (`146287451901`): `cancelled`
  - `Record cell start marker (live probe)` & `Upload start marker`: `success`
  - `Controlled failure or bounded wait`: `cancelled`
  - `Upload completion marker`: `skipped`
- **`Observe fail-fast true cancellation evidence (live probe)`** (`146287583875`): `success`
  - Observer classification (Actions API primary evidence):
    - `cross-matrix result: failure`
    - `queued-cancelled siblings (Actions API): []`
    - `in-flight-cancelled siblings (Actions API): ['slow-a', 'slow-b']`
    - `completed-before-cancellation siblings (Actions API): []`
    - `OUTCOME: CANCELLATION OBSERVED.`
  - Supporting artifact context (`download-markers outcome: success`):
    - `supporting start markers: ['started:fast-fail', 'started:slow-a', 'started:slow-b']` (`live-ff-true-start-0..2`, 149–152 B each)
    - `supporting completion markers: []`

---

## 3. Limits & Scope Boundaries

- **No Jenkins runtime-equivalence claim:** These live runs validate GitHub Actions runtime behavior (`strategy.matrix`, `strategy.fail-fast`, `actions/upload-artifact` / `actions/download-artifact` transport, `strategy.job-index` temp-root isolation, and `always()` cleanup) for Pipebridge-generated workflow structures. They do **not** establish runtime equivalence with Jenkins agents, plugins, or Groovy execution.
- **Simulated runner OS:** In `matrix-live-success.yml`, the `OS` matrix axis (`"ubuntu-latest"`, `"macos-latest"`) is a string matrix coordinate verified on `ubuntu-latest` runners (`runs-on: ubuntu-latest`), not a multi-OS runner execution.
- **Timing sensitivity in `fail-fast: true`:** Both `slow-a` and `slow-b` started before `fast-fail` failed, yielding in-flight cancellation evidence (`['slow-a', 'slow-b']`) rather than queued cancellation (`[]`). Under different runner scheduling, queued cancellation or `INCONCLUSIVE` (if slow siblings finish first) is possible.
