# Design Proposal: Bounded Jenkins `when` Translation (Milestone 1)

> **Status:** Planning-only design proposal (not yet implemented; `when` remains blocked with `PB-WHEN` until implementation slices are reviewed and merged).
> **Baseline:** `origin/main` at [`9712518788ce215d232d95def527982c30e25581`](https://github.com/marcelodevops/pipebridge/commit/9712518788ce215d232d95def527982c30e25581) (`v0.7.0` published prerelease).

---

## 1. Scope & Goals

This document specifies the first bounded translation milestone for Jenkins Declarative Pipeline `when` blocks:

- **In scope (Milestone 1):**
  - Literal `when { environment name: 'NAME', value: 'VALUE' }` (and `environment(name: '...', value: '...')`).
  - Recursive `allOf { ... }`, `anyOf { ... }`, and `not { ... }` boolean composition of supported conditions, plus implicit top-level `allOf` when multiple conditions appear directly inside `when { ... }`.
  - Applicable stage scopes:
    - Sequential stages (`stage('...') { when { ... } ... }`).
    - Parallel branch stages (`parallel { stage('...') { when { ... } ... } }`).
    - Matrix inner stages (`matrix { stages { stage('...') { when { ... } ... } } }`).
- **Explicitly deferred / blocked (`PB-WHEN`):**
  - `branch`, `tag`, `changeRequest`, `buildingTag`, `changelog`, `changeset`, `equals`, `expression`, `triggeredBy`, `isRestartedRun`, and any other condition type.
  - `when` options: `beforeAgent`, `beforeInput`, `beforeOptions`.
  - `when` on an **enclosing** `parallel` or `matrix` stage (`stage('...') { when { ... } parallel { ... } }` or `stage('...') { when { ... } matrix { ... } }`).
  - Non-literal, interpolated (`PB-INTERP`), or malformed `when` blocks.

---

## 2. Verified Reference Semantics

### 2.1 Jenkins Declarative `when` (`jenkins.io/doc/book/pipeline/syntax/#when`)

- **`environment name: 'NAME', value: 'VALUE'`:**
  - Looks up `NAME` in Jenkins `hudson.EnvVars` (`TreeMap<String, String>(String.CASE_INSENSITIVE_ORDER)`), which is **case-insensitive on variable names**.
  - Compares the runtime value against `VALUE` using **exact, case-sensitive string equality**.
  - **Missing (unset) vs. empty (`""`):** In Jenkins `EnvironmentConditionalScript`, an unset variable (`null` in `EnvVars`) is treated as `""` for comparison—so **`value: ''` matches both an unset variable and an explicitly empty `NAME=""`**. Conversely, `value: 'null'` matches **only** the literal 4-character string `"null"`, never an unset variable.
  - Scalar-looking strings (`"false"`, `"0"`, `"null"`, `"true"`) are strictly strings, never coerced to booleans or numbers.
- **Boolean combinators:**
  - `allOf { ... }`: `true` iff all nested conditions evaluate to `true` (1 or more children).
  - `anyOf { ... }`: `true` iff at least one nested condition evaluates to `true` (1 or more children).
  - `not { ... }`: `true` iff its **single** nested condition evaluates to `false` (exact arity 1).
  - Multiple conditions placed directly inside `when { ... }` implicitly form an `allOf`.

### 2.2 GitHub Actions Expressions (`docs.github.com/.../expressions`, `control-jobs-with-conditions`)

- GitHub Actions `==` and `!=` operators are **case-insensitive** on strings (`'Prod' == 'prod'` is `true`) and **loosely typed** (coercing strings like `'0'`, `'false'`, `''` against numbers/booleans/null).
- Furthermore, `${{ env.MISSING }}` evaluates to `null` in expressions and loosely coerces to `''` in comparisons, conflating unset variables with empty strings.
- **Conclusion:** Native GitHub Actions `if:` expressions **cannot** faithfully preserve Jenkins `environment` comparison semantics.

---

## 3. Accepted Grammar, Bounds, Positions & Blockers

### 3.1 Accepted Grammar (EBNF)

```ebnf
when_block     := "when" "{" condition+ "}"
condition      := env_cond | all_of_cond | any_of_cond | not_cond
env_cond       := "environment" "("? "name" ":" string_lit "," "value" ":" string_lit ")"?
                | "environment" "("? "value" ":" string_lit "," "name" ":" string_lit ")"?
all_of_cond    := "allOf" "{" condition+ "}"
any_of_cond    := "anyOf" "{" condition+ "}"
not_cond       := "not" "{" condition "}"
string_lit     := STRING_SQ | STRING_DQ   (* no Groovy interpolation *)
```

- **Single `when` per stage:** A stage may contain at most one `when { ... }` block; a second `when` in the same stage emits `PB-WHEN` at the duplicate `when` `Span(line, col)`.
- **Order of `name:` / `value:`:** Both `name: '...', value: '...'` and `value: '...', name: '...'` are accepted; duplicate keys, missing keys, or extra keys emit `PB-WHEN`.
- **Non-empty variable name:** `name: ''` emits `PB-WHEN` (empty environment variable names are invalid). `value: ''` is valid and matches an explicitly empty variable (`NAME=""`).
- **String decoding:** Uses `groovystrings.decode_string` with exact `Span(line, col)` tracking. Any Groovy interpolation (`${...}` or `$var`) emits `PB-INTERP` at the interpolation span and marks the stage blocked.
- **Nesting depth bound:** Maximum `when` condition AST depth is **`20`** (aligned with D2 `_MAX_DIAG_DEPTH = 20`). Exceeding depth `20` emits `PB-WHEN` at the overflowing node's `Span(line, col)` and stops recursion.
- **Arity rules:**
  - `when {}` (0 conditions), `allOf {}` (0 conditions), `anyOf {}` (0 conditions) -> `PB-WHEN` (`invalid arity`).
  - `not {}` (0 conditions) or `not { c1; c2 }` (>= 2 conditions) -> `PB-WHEN` (`not` requires exactly 1 child condition).
- **Unsupported conditions & directives:**
  - `branch`, `tag`, `changeRequest`, `buildingTag`, `changelog`, `changeset`, `equals`, `expression`, `triggeredBy`, `isRestartedRun`, `beforeAgent`, `beforeInput`, `beforeOptions`, or unknown identifiers inside `when` -> `PB-WHEN` at that token's `Span(line, col)` with an actionable suggestion.
- **Malformed input:** Unterminated `{ ... }`, missing `:`, missing `,`, missing `)` -> `PB-WHEN` (or `PB-SYNTAX` for unclosed string literals / structural errors) with exact `Span(line, col)`, and the stage is marked `blocked = True`.
- **Blocked-scope diagnostic walk (D2):** Inside an already-blocked stage, `_diagnose_stage_section` continues to report `PB-WHEN` once at the `when` boundary without traversing or emitting steps.

---

## 4. Environment Comparison, Visibility & Precedence

### 4.1 Exact Comparison Semantics

- **Case-insensitive name lookup (reconciling `hudson.EnvVars` with Linux `os.environ`):**
  - Collect all keys in `os.environ` matching `k.casefold() == name.casefold()`.
  - **0 matches:** variable is unset (`actual = None`).
  - **1 match:** use its value.
  - **Multiple matches (case variants coexisting on POSIX):**
    - If all matched keys have the **same** value (`len({v for _, v in matches}) == 1`), same-valued aliases safely agree; use that value.
    - If matched keys have **conflicting** values (e.g., `DEPLOY=production` and `deploy=staging`), **fail closed** (exit non-zero without writing `run=true`) with a clear diagnostic on `stderr` listing the conflicting key names (without printing values), requiring human review instead of silently selecting one.
- **Unset vs. empty (`""`) and value equality:**
  - `effective = "" if actual is None else actual`
  - Match: `effective == expected` (exact, case-sensitive UTF-8 string equality).
  - Unset `NAME` -> `actual is None` -> `effective == ""` -> matches `value: ''` (`True`), does **not** match `value: 'null'` (`False`).
  - `NAME=""` -> `actual == ""` -> matches `value: ''` (`True`).
  - `NAME="false"`, `NAME="0"`, `NAME="null"` -> match only the exact literal strings `"false"`, `"0"`, `"null"`.
- Quotes, backslashes, and Unicode in `NAME` or `VALUE` are preserved verbatim via JSON-encoded AST data passed to Python without shell or `${{ ... }}` interpolation.

### 4.2 Environment Visibility & Precedence at Evaluation Time

Precedence on the `Evaluate when (<stage>)` step follows the actual emitted GitHub Actions scope (lowest to highest):

1. **Base workflow / runner environment** (Note: GitHub Actions does **not** expose Jenkins runtime variables such as `BRANCH_NAME`, `CHANGE_ID`, `BUILD_NUMBER`, `GIT_COMMIT`; no GitHub context is assumed to synthesize Jenkins runtime state).
2. **Job-level `env:`** (`pipeline.env`, `parent_env` when emitted at job level, and `matrix.<AXIS>` coordinates on matrix jobs; collision checks in `parser.py` already forbid `pipeline.env`, `parent_env`, and `stage.env` from colliding with matrix axis names).
3. **`$GITHUB_ENV`** (runtime-created or updated values written by earlier stages/steps in the same job, overriding job-level `env:`—including `parent_env` and `matrix.<AXIS>` if written to `$GITHUB_ENV`).
4. **The stage’s own environment is excluded** from `Evaluate when (<stage>)`. It is applied only to the gated body steps. The Jenkins reference harness demonstrated this ordering. Earlier runtime values still follow the emitted GitHub Actions scope; Jenkins pipeline-environment shadowing of runtime writes remains a separate equivalence limitation (see reference validation).

> **Security invariant:** Step-scoped `withCredentials` secret bindings (`${{ secrets.MAPPED }}`) are **never** attached to the `Evaluate when` step's `env:`.

---

## 5. Generated Evaluator & Step-Gating Architecture

### 5.1 Generated Evaluator (`scripts/pipebridge_when.py`)

Because native GitHub Actions `if:` expressions cannot preserve case sensitivity, strict typing, or unset-vs-empty semantics, pipebridge will emit a deterministic, dependency-free Python 3 helper `scripts/pipebridge_when.py` **only when at least one unblocked stage in the workflow uses `when`** (preserving byte-identity for all non-`when` workflows).

- **Invocation (once per stage invocation / matrix cell):**
  ```yaml
  - name: "Evaluate when (Deploy)"
    id: pb_when_deploy
    run: python3 scripts/pipebridge_when.py '<json-ast>'
  ```
  - The JSON AST is passed via `_expr_safe_shell_quote(escape_github_expressions(json_ast))` as a single `argv[1]` argument—never evaluated as shell code and never containing unescaped `${{ ... }}`.
  - `pipebridge_when.py` evaluates the AST against `os.environ` in memory, writes `run=true` or `run=false` to `$GITHUB_OUTPUT`, and **never prints environment variable names or values** to stdout or stderr.
  - Step IDs (`pb_when_<slug>`) are allocated deterministically and collision-checked across the job.

### 5.2 One-Time Evaluation & Full Stage Step Gating

- Every translated step belonging to the conditional stage is gated with:
  ```yaml
  if: steps.<eval_step_id>.outputs.run == 'true'
  ```
- This includes:
  - `sh` and `echo` steps.
  - Explicit `checkout scm` steps inside that stage.
  - Helper-expanded `.sh` steps (shared-library `vars/*.groovy` and Jenkinsfile postlude helpers).
  - `stash` steps (local and `--archive`) **and** their paired `actions/upload-artifact` steps.
  - `unstash` steps (local and `--archive`) **and** their paired `actions/download-artifact` steps.
- **Why once per stage:** Evaluating once before step 1 guarantees that if a stage's own `sh` step mutates `$GITHUB_ENV`, the stage's remaining steps do not flip mid-stage.

---

## 6. Sequential, Parallel, Matrix, Checkout, Cleanup & Credentials

### 6.1 Sequential Stages Sharing a Job

- In a coalesced sequential job (`Stage A` -> `Stage B` -> `Stage C`):
  - If `Stage B`'s `when` evaluates to `false`, `Evaluate when (Stage B)` still exits `0` (writing `run=false`), `Stage B`'s steps are skipped, and `Stage C` **remains eligible** and executes normally.
  - If `Stage A` fails, GitHub Actions' default step condition skips `Evaluate when (Stage B)` and `Stage B`'s steps (since `Evaluate when` does **not** use `if: always()`).

### 6.2 Parallel & Matrix Job Boundaries

- **Parallel branch (`parallel { stage('A') { when { ... } ... } }`):**
  - Evaluated via step-gating inside branch `A`'s job. When `false`, `A`'s steps are skipped and `A`'s job concludes `success`, so downstream `needs:` fan-in jobs still run and `always()` stash cleanup is unaffected.
- **Matrix inner stage (`matrix { stages { stage('Inner') { when { ... } ... } } }`):**
  - Evaluated once per matrix cell, with that cell's `matrix.<AXIS>` coordinates visible in `env:`. When `false` for a cell, that cell's steps are skipped and the cell concludes `success` without triggering `fail-fast` or blocking downstream jobs.
- **Enclosing `parallel` or `matrix` stage with `when`:**
  - `stage('Fanout') { when { ... } parallel { ... } }` and `stage('Matrix') { when { ... } matrix { ... } }` are **blocked explicitly (`PB-WHEN`)** in Milestone 1. Gating an entire fan-out before branch/cell creation requires either a pre-fanout gate job + `needs:` output propagation or job-level `if:` semantics that alter downstream `needs:` skipping behavior.

### 6.3 Checkout, Cleanup & Credentials

- **Implicit checkout:** `"Checkout source (implicit)"` is job-level and **never** gated by a stage's `when`.
- **Stash cleanup (`Remove pipebridge stash`):** Uses `if: always()` and is **never** gated by `when`.
- **Credentials (`withCredentials`):** Secret `env:` bindings stay scoped strictly to the bound steps (never on `Evaluate when`), and `--credential-map` / `--secrets-ready` / `PB-CRED-SETUP` gating apply identically whether `when` is present or not.

---

## 7. Conditional Stash Producers (`PB-STASH-CONDITIONAL`)

A statically reachable `stash 'X'` inside a stage with `when` may be skipped at runtime. Therefore:

- **Same-stage consumer:** `stash 'X'` followed by `unstash 'X'` in the **same** conditional stage is **allowed** (both share the same one-time `when` evaluation).
- **Different-stage or cross-job consumer:** If an `unstash 'X'` in a later stage (same job) or downstream job relies on a `stash 'X'` produced in a stage with `when`, emit **`PB-STASH-CONDITIONAL`** (`severity: blocker`) citing both consumer and producer source locations, and keep the entire generated workflow disabled (`if: false`).

---

## 8. No Silent Drops, Graph-Wide Disable & Byte-Identity

- Any unsupported `when` condition, invalid arity, nesting overflow (`> 20`), `beforeAgent`/`beforeInput`/`beforeOptions`, or enclosing `parallel`/`matrix` `when` emits `PB-WHEN` (`severity: blocker`) and marks the stage blocked.
- Whenever `blockers` is non-empty anywhere in the pipeline, graph, or contract, **every** job in `job_graph.jobs` emits literal `if: false`.
- Workflows and scripts for Jenkinsfiles **without** `when` remain **100% byte-identical** (`pipebridge_when.py` is not emitted when unused).

---

## 9. Acceptance Matrix

Fixtures live in [`tests/fixtures/when/`](../tests/fixtures/when/).

| Category | Fixture / Scenario | Expected Outcome & Assertions |
|---|---|---|
| **Positive — literal & combinators** | `tests/fixtures/when/positive/env-literal-and-combinators.Jenkinsfile` | Exit `0`; `allOf`, `anyOf`, `not`, implicit `allOf`, `"false"`, `"0"`, `"null"`, `""` (both unset and explicit empty), case-insensitive name lookup (`LOWER_CASE_VAR` vs `lower_case_var`), same-valued vs. conflicting case-variant keys (same-valued aliases agree; conflicting values fail closed with diagnostic without printing values), case-sensitive value comparison, quotes, backslashes, Unicode; `pipebridge_when.py` emitted; one-time eval per stage; `actionlint` passes; executing evaluator under `python3` verifies exact semantics. |
| **Positive — sequential isolation & precedence** | `tests/fixtures/when/positive/sequential-stage-isolation.Jenkinsfile` | Exit `0`; false `when` in Stage 2 skips only Stage 2 steps; Stage 3 remains eligible; Stage 1 failure skips Stage 2 & 3; `Checkout source (implicit)` ungated; conflicting values where Stage 1 writes `$GITHUB_ENV` and Stage 3's explicit `stage.env` is excluded from `Evaluate when` and applied only to body steps. |
| **Positive — helpers, credentials & local stash** | `tests/fixtures/when/positive/helpers-creds-stash.Jenkinsfile` | Exit `0` with `--library-map`, `--credential-map`, `--secrets-ready`; helper `.sh` steps, `withCredentials` steps, and same-stage `stash`/`unstash` gated by `steps.<id>.outputs.run == 'true'`; `Evaluate when` has no secret `env:`; `always()` cleanup ungated. |
| **Positive — matrix inner stage** | `tests/fixtures/when/positive/matrix-inner-when.Jenkinsfile` | Exit `0` with `--workspace-contract`; `Evaluate when` runs per cell seeing `matrix.<AXIS>`; false cell skips steps and exits `0` without triggering `fail-fast`; `always()` cleanup runs. |
| **Negative — unsupported conditions** | `tests/fixtures/when/negative/unsupported-conditions.Jenkinsfile` | Exit `2`; `PB-WHEN` blockers with exact `(line, col)` for `branch`, `tag`, `changeRequest`, `expression`, `beforeAgent`; all jobs `if: false`. |
| **Negative — invalid arity & nesting** | `tests/fixtures/when/negative/invalid-arity-and-depth.Jenkinsfile` | Exit `2`; `PB-WHEN` blockers for empty `when {}`, empty `allOf {}`, `not` with 2 children, and depth `> 20`. |
| **Negative — enclosing parallel/matrix** | `tests/fixtures/when/negative/enclosing-parallel-matrix-when.Jenkinsfile` | Exit `2`; `PB-WHEN` blocker for `when` on enclosing `parallel` / `matrix` stage; all jobs `if: false`. |
| **Negative — conditional stash producer** | `tests/fixtures/when/negative/conditional-stash-consumer.Jenkinsfile` | Exit `2`; `PB-STASH-CONDITIONAL` blocker when unconditional downstream/later stage consumes a conditional `stash`; all jobs `if: false`. |
| **Negative — injection & malformed** | `tests/fixtures/when/negative/malformed-and-interp.Jenkinsfile` | `PB-INTERP` for `${...}` in `environment` `name:`/`value:`; `PB-WHEN` / `PB-SYNTAX` for malformed syntax; source literals containing `${{ ... }}` or shell metacharacters are safely escaped and never evaluated as GitHub expressions or shell commands. |
| **Regression — unaffected outputs** | Existing `examples/` + `tests/goldens/` + `tests/baselines/` | Byte-identical `workflow.yml` and no `pipebridge_when.py` emitted when `when` is absent. |

---

## 10. Proposed Implementation Slices

Each slice must pass all existing tests plus its slice-specific tests (and keep `when` blocked until Slice 3 enables emission):

1. **Slice 1 — Parser, AST & Blockers (no enabled emission yet):**
   - Add `WhenCondition` AST dataclasses (`WhenEnv`, `WhenAllOf`, `WhenAnyOf`, `WhenNot`) in `model.py` and `when: WhenCondition | None` on `Stage`.
   - Implement bounded `when` parser in `parser.py` (exact grammar, depth cap `20`, arity checks, `Span` tracking, `PB-WHEN` / `PB-INTERP` diagnostics for unsupported/malformed forms).
   - Keep a temporary `PB-WHEN` gate on parsed `when` blocks until Slice 3 so no unimplemented workflow is enabled prematurely.
   - **Required tests:** parser unit tests for all grammar forms, depth `20` vs `21`, arity errors, duplicate `when`, unsupported conditions, interpolation, malformed syntax, and byte-identity of unaffected workflows.
2. **Slice 2 — Conditional Stash Validation & Reporting:**
   - Add `PB-STASH-CONDITIONAL` in `findings.py` and enforce conservative conditional-producer rules in `stash.py` (`validate_job_stashes` and `validate_graph_stashes`).
   - Update `reporting.py` (if needed) to surface `when` metadata cleanly without altering non-`when` reports.
   - **Required tests:** same-stage conditional `stash`/`unstash` allowed; later-stage and cross-job consumer of conditional producer blocked with `PB-STASH-CONDITIONAL`; unaffected stash tests unchanged.
3. **Slice 3 — Evaluator Helper, Step Gating & End-to-End Integration:**
   - Add `pipebridge_when.py` template and emit it only when unblocked `when` is present.
   - Remove the Slice 1 temporary gate; emit `Evaluate when (<stage>)` once per stage/cell and attach `if: steps.<id>.outputs.run == 'true'` to all stage steps (including helpers, `checkout scm`, and `stash`/`unstash` + artifact upload/download steps).
   - Verify `Checkout source (implicit)` and `always()` cleanup remain ungated, and `withCredentials` secrets are never passed to `Evaluate when`.
   - **Required tests:** end-to-end CLI/workflow/actionlint tests, executing `pipebridge_when.py` against all edge values (`""`, unset, `"false"`, `"0"`, `"null"`, case differences, quotes, backslashes, Unicode, injection payloads), matrix inner-stage `when`, and byte-identity of all existing examples/goldens.

---

## 11. Explicit Assumptions & Resolved Design Decisions

### Assumptions
- Target runners for generated workflows are Linux (`ubuntu-latest`) or case-sensitive POSIX environments; `pipebridge_when.py` bridges Jenkins `hudson.EnvVars` case-insensitive name lookup onto `os.environ` as specified in §4.1.
- `python3` is available on the runner (already assumed by `pipebridge_stash.py` and `pipebridge_unstash.py`).

### Resolved Design Decisions (for Milestone 1)
1. **String literals in `environment`:** Restricted to single- and double-quoted strings (`'...'`, `"..."`) without interpolation (triple-quoted strings deferred, consistent with `stash` / `unstash` and `matrix`).
2. **`parallel` branch `when`:** Use step-gating inside the branch job so a `false` branch condition concludes `success` and preserves downstream `needs:` eligibility.
3. **Cross-stage conditional stash consumption:** Keep cross-stage and cross-job consumption of a conditional `stash` blocked (`PB-STASH-CONDITIONAL`), even when two sequential stages have textually identical `when` conditions.
