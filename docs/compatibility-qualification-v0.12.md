# v0.12.0 Compatibility Qualification — Static-Only Comparative Study (v0.1.0 vs v0.11.0)

**Date:** 2026-12-27  
**Branch:** `docs/v0.12-compatibility-qualification` (from `main` at `4cb90c1336ee7533784a6820840e5e89067c2eda`)  
**Method:** Static-only analysis (`pipebridge analyze --format json` and `pipebridge convert --out <dir>`). No Jenkinsfile, generated workflow, or shell step was executed; no external credentials or hosted approvals were used.

> [!IMPORTANT]
> **Synthetic replay vs. original 2026-11-18 study:** This qualification runs exclusively on the seven committed synthetic equivalents in `docs/compatibility-study/synthetic/` (see `docs/compatibility-study.md` for provenance). Original third-party source files were not fetched or redistributed, and original 2026-11-18 scores are **not directly comparable** to this synthetic replay.

## 1. Versions, SHAs, and Reproduction Commands

| Version | Git Tag | Commit SHA | Invocation |
|---|---|---|---|
| `pipebridge 0.1.0` | `v0.1.0` | `4bcf4cc68b1e1cb3a5b49216527771904415cf94` | `PYTHONPATH=<v0.1.0>/src python3 -m pipebridge` |
| `pipebridge 0.11.0` | `v0.11.0` | `8dee13f36040a8fbb2aa44c4e4dcb44954bc570a` | `PYTHONPATH=<v0.11.0>/src python3 -m pipebridge` |

Reproduce from a clean checkout using the tracked script:

```bash
python3 scripts/reproduce_compatibility_study.py
```

## 2. Manual Default Comparison (`v0.1.0` vs `v0.11.0`)

All 7 synthetic fixtures produced valid YAML (`yaml.safe_load` succeeded) in both versions.

| Synthetic Fixture | `v0.1.0` Exit (ana/conv) | `v0.1.0` Blockers | `v0.1.0` Draft Disabled | `v0.11.0` Exit (ana/conv) | `v0.11.0` Blockers | `v0.11.0` Info | `v0.11.0` Jobs / Steps | `v0.11.0` Draft Disabled |
|---|---|---|---|---|---|---|---|---|
| `node-minimal-do400-like.Jenkinsfile` | `2 / 2` | `PB-AGENT: 1` | `True` | **`0 / 0`** | **0** | 5 | 1 / 4 | **`False`** (enabled) |
| `python-app-couchbase-cli-like.Jenkinsfile` | `2 / 2` | `PB-SCRIPT: 1` (wholesale) | `True` | `2 / 2` | `PB-AGENT: 1, PB-INTERP: 1, PB-POST: 1` (3) | 6 | 1 / 1 | `True` |
| `python-gpu-kymatio-like.Jenkinsfile` | `2 / 2` | `PB-AGENT: 1, PB-SYNTAX: 1, PB-POST: 1` (3) | `True` | `2 / 2` | `PB-AGENT: 2, PB-SYNTAX: 1, PB-INTERP: 1, PB-POST: 1` (5) | 3 | 1 / 1 | `True` |
| `java-maven-jetty-like.Jenkinsfile` | `2 / 2` | `PB-AGENT: 1, PB-SYNTAX: 2, PB-POST: 1` (4) | `True` | `2 / 2` | `PB-AGENT: 3, PB-SYNTAX: 5, PB-PARALLEL: 1, PB-WHEN: 2, PB-SCRIPT: 1, PB-POST: 1, PB-GROOVY-POSTLUDE: 3` (16) | 3 | 1 / 1 | `True` |
| `container-k8s-memphis-like.Jenkinsfile` | `2 / 2` | `PB-SCRIPT: 1` (wholesale) | `True` | `2 / 2` | `PB-GROOVY-PRELUDE: 1, PB-ENVVAL: 1, PB-INTERP: 3, PB-SCRIPT: 1, PB-CRED: 1, PB-POST: 1, PB-GROOVY-POSTLUDE: 2` (10) | 4 | 1 / 1 | `True` |
| `node-release-tutanota-like.Jenkinsfile` | `2 / 2` | `PB-SCRIPT: 1` (wholesale) | `True` | `2 / 2` | `PB-GROOVY-PRELUDE: 1, PB-INTERP: 1, PB-ENVVAL: 1, PB-PARAM: 1, PB-AGENT: 1, PB-SCRIPT: 1, PB-WHEN: 1, PB-POST: 1, PB-GROOVY-POSTLUDE: 2` (10) | 4 | 1 / 1 | `True` |
| `infra-deploy-hmrc-like.Jenkinsfile` | `2 / 2` | `PB-SCRIPT: 1` (wholesale) | `True` | `2 / 2` | `PB-GROOVY-PRELUDE: 2, PB-INTERP: 4, PB-ENVVAL: 1, PB-SCRIPT: 1, PB-AGENT: 3, PB-SYNTAX: 4, PB-WHEN: 1, PB-POST: 1` (17) | 4 | 1 / 1 | `True` |

Warning counts were `0` across all 7 fixtures in both `v0.1.0` and `v0.11.0`.

### Key Behavioral Deltas (`v0.1.0` → `v0.11.0`)

1. **Minimal declarative pipeline (`node-minimal-do400-like.Jenkinsfile`)**: Moves from `2/2` (`PB-AGENT`, disabled draft) to `0/0` (0 blockers, 1 job, 4 steps, enabled workflow).
2. **Prelude/postlude defect (D1) resolved for diagnosis**: In `v0.1.0`, all 4 prelude files (`couchbase-cli-like`, `memphis-like`, `tutanota-like`, `hmrc-like`) were rejected wholesale as `PB-SCRIPT: 1` with zero inner structure inspected. In `v0.11.0`, `pipeline { ... }` is parsed and inner blockers are surfaced alongside `PB-GROOVY-PRELUDE` / `PB-GROOVY-POSTLUDE`.
3. **Nested construct enumeration (D2) resolved for diagnosis**: In `v0.1.0`, `java-maven-jetty-like.Jenkinsfile` stopped at 4 blockers. In `v0.11.0`, nested `parallel` (`PB-PARALLEL: 1`), `when` (`PB-WHEN: 2`), per-stage `agent` (`PB-AGENT: 3`), and `script` (`PB-SCRIPT: 1`) are all surfaced (16 blockers total).

## 3. Bounded Opt-Ins Evaluation (`v0.11.0`)

Running `v0.11.0` with `--enable-pipeline-post --enable-stage-post --enable-parameters` on the 7 synthetic fixtures did **not** reduce blocker counts on any fixture (`exit=2` remained `exit=2` on the 6 blocked fixtures; `do400-like` remained `exit=0`). This is expected: the `post` and `parameters` blocks in those 6 fixtures co-occur with other unsupported constructs (e.g., Groovy interpolation, `script {}`, unsupported `agent` or `when` expressions).

Maps that require user-supplied target repository knowledge (`--credential-map`, `--library-map`, `--tool-map`, `--workspace-contract`) were **not** guessed or fabricated.

## 4. Highest-Impact Residual Blockers

Across the 6 blocked synthetic fixtures in `v0.11.0`, the most frequent residual blockers are:

1. **`PB-AGENT` (10 occurrences across 5 fixtures)**: Custom/docker/dockerfile/label agents without a deterministic runner mapping.
2. **`PB-SYNTAX` (10 occurrences across 3 fixtures)**: Unsupported directives/options/triggers.
3. **`PB-INTERP` (10 occurrences across 5 fixtures)**: Groovy string interpolation in shell/env/step arguments.
4. **`PB-POST` (6 occurrences across 6 fixtures)**: `post` blocks outside the bounded sequential subset.
5. **`PB-GROOVY-PRELUDE` / `PB-GROOVY-POSTLUDE` (11 occurrences across 4 fixtures)**: Top-level Groovy variables, imports, and helper `def` functions.
6. **`PB-WHEN` (4 occurrences across 3 fixtures)** and **`PB-SCRIPT` (4 occurrences across 4 fixtures)**.

## 5. Proposed Finite Beta / v1.0 Exit Criteria

- **Beta exit criteria**:
  - Zero parser crashes (exit 1) and 100% valid YAML output across the synthetic qualification corpus.
  - Complete, non-truncated finding enumeration (no D1/D2-style early exits) for all declarative pipelines with Groovy preludes/postludes or nested `parallel`/`matrix`/`when` blocks.
  - Deterministic, documented behavior for all bounded opt-ins (`--enable-pipeline-post`, `--enable-stage-post`, `--enable-parameters`, `--credential-map`, `--library-map`, `--tool-map`) with explicit fail-closed defaults.
- **v1.0 exit criteria**:
  - All Beta criteria met, plus automated CI regression gate running `scripts/reproduce_compatibility_study.py` on every release candidate.
  - Stable, versioned `PB-*` finding code registry and JSON output schema.
  - Explicit support matrix documenting which Jenkins declarative constructs translate automatically, which require bounded opt-ins, and which remain permanently manual.
