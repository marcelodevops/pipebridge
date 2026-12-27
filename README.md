# pipebridge

A Python CLI that migrates declarative Jenkins pipelines (`Jenkinsfile`) to GitHub Actions workflows — and tells you the truth about what migrated, what needs human work, and why.

pipebridge translates a deliberately limited, clearly documented subset of Jenkins declarative pipeline syntax and produces an actionable migration report alongside the generated workflow. It **never silently discards unsupported behavior**, never replaces an unsupported step with an `echo` that appears to succeed, and never invents a "migration confidence percentage".

> **Work in progress — alpha software.** Pipebridge is under active development. “Blocked” describes a feature or input form that the current translator cannot yet migrate safely; it is not a declaration that the functionality is impossible to migrate. Coverage is expanding incrementally as implementations are reviewed and verified. Some cases will continue to need explicit configuration, operator decisions, or manual migration. See [What gets migrated](#what-gets-migrated) and [Known limitations](#known-limitations) for current support, and the [remaining blocker roadmap](docs/remaining-blocker-roadmap.md) for proposed approaches. The roadmap is a direction, not a delivery commitment or a guarantee that every Jenkins feature will be supported. Source development may be ahead of the published release. Review generated workflows and migration reports, and test them in your own environment before production use.

## Design principles

- **Parse, don't regex.** A real tokenizer/parser with line and column tracking handles a documented grammar subset; no regex-substitution conversion.
- **No execution.** Jenkinsfiles, Groovy fragments, and extracted shell commands are never executed.
- **Evidence over optimism.** Every assumption, blocker, and warning is reported with a source location and a stable finding code.
- **Honest validation.** Reports distinguish YAML parsing, workflow linting (`actionlint`, when installed), and actual runtime validation. Generated workflows are never claimed to have been executed.
- **Reviewable drafts.** Even when blockers exist, pipebridge generates a disabled, reviewable draft workflow plus reports.

## Installation

Requires Python 3.10+ (CI tests 3.10 and 3.13).

### From a GitHub release wheel

The [v0.8.0 alpha release](https://github.com/marcelodevops/pipebridge/releases/tag/v0.8.0) is the newest published release (prerelease):

```sh
pip install https://github.com/marcelodevops/pipebridge/releases/download/v0.8.0/pipebridge-0.8.0-py3-none-any.whl
# or, for an isolated CLI:
pipx install https://github.com/marcelodevops/pipebridge/releases/download/v0.8.0/pipebridge-0.8.0-py3-none-any.whl
```

The attached `SHA256SUMS` file lets you verify the download. pipebridge is not published to PyPI. Bounded declarative `matrix` support is now available in the published `v0.7.0` alpha prerelease.

The v0.8.0 release adds bounded `when` and explicit tools opt-ins; see
[release notes](docs/release-notes-v0.8.0.md) and
[release verification](docs/release-verification-v0.8.0.md).

### From source

```sh
git clone https://github.com/marcelodevops/pipebridge.git
cd pipebridge
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

Verify:

```sh
pipebridge --version
# pipebridge 0.8.0
```

## CLI

### `pipebridge analyze <jenkinsfile>`

Analyzes a Jenkinsfile and prints supported constructs, assumptions, and blockers. Writes nothing.

```sh
pipebridge analyze Jenkinsfile                 # human-readable text
pipebridge analyze Jenkinsfile --format json   # machine-readable JSON (same data as migration-report.json)
```

### `pipebridge convert <jenkinsfile> --output <dir>`

Generates a migration into the given directory:

```sh
pipebridge convert Jenkinsfile --output ./migration
```

Produces:

| File | Purpose |
| --- | --- |
| `workflow.yml` | The generated GitHub Actions workflow (disabled with `if: false` when blockers exist) |
| `migration-report.md` | Human-readable migration report |
| `migration-report.json` | The same report as structured JSON with stable finding codes |
| `scripts/` | Emitted only when shared-library steps, Jenkinsfile postlude helpers, `stash`/`unstash`, supported `when` conditions, or an explicitly enabled bounded tools adapter are lowered; must be committed alongside `workflow.yml` |

pipebridge **never overwrites existing outputs by default**. Add `--force` to replace previously generated files.

Generation is staged: all artifacts are written to unique temporary files and the previous contents backed up **before** anything is replaced. Temporary and backup paths are registered before the write or copy that creates them, so a failure that leaves partially written bytes on disk is still cleaned up. A handled failure (disk full, permission error) during staging or while committing rolls back — previous files are restored byte-for-byte, newly introduced outputs are removed, and temporary files are cleaned; this is reported as a **complete rollback**. If a restoration itself fails, the rollback is reported as **incomplete**: the backup holding the only surviving copy of the original bytes is **never deleted**, and the error names each affected target and the exact recovery-backup path for manual recovery. This is deliberately **not** a crash-atomic multi-file transaction: a process kill between the individual file replacements can still leave a partial set on disk. Output paths that would overwrite the input Jenkinsfile (including via symlink) are rejected before anything is written.

### Static tools review (`--tool-map`)

The [static Gradle mapping example](examples/tools-gradle-map/) records exact
Gradle 8.14.3 and the reviewed SHA-256 pin. Separate opt-in
(`--enable-tools --enable-gradle-tools`) enables a bounded sequential
pipeline-level JDK/Gradle pair, with private Gradle user home, archive digest
and executable checks before consumers. See the
[generated Gradle example](examples/tools-gradle-opt-in/).
Stage, graph, credentials and shared-library Gradle scopes remain blocked;
wrapper configuration is not translated.

A bounded [static Maven mapping example](examples/tools-maven-map/) also records
exact Apache Maven 3.9.11 and its reviewed SHA-512 pin. A separate opt-in
(`--enable-tools --enable-maven-tools`) enables exactly one pipeline-level
JDK plus Maven pair in a sequential literal-shell pipeline on the acknowledged
hosted Linux x64 runner. The generated script downloads from a fixed Apache
endpoint, verifies the pinned archive and Maven executable, and checks Maven
PATH/home before each consumer. Credentials, shared libraries, stage-local
Maven, graph scopes and tools/when remain blocked. The historical version
is a bounded verified example, not a recommended production release.

Current source supports `--tool-map` on both commands:

```sh
pipebridge analyze Jenkinsfile --tool-map tools.json --format json
pipebridge convert Jenkinsfile --tool-map tools.json --output migration
```

The [strict local map example](docs/tools-translation/maps/jdk.json) maps an exact
Jenkins installation name to a requested Temurin JDK patch/build. Names are never
interpreted as versions. Invalid explicit maps exit 1 before replacing outputs,
even when the Jenkinsfile has no tools. Valid unused maps leave no-tools output
unchanged. Map inputs are protected against output overwrite, including symlinks.

By default tools conversion remains blocked (`PB-TOOLS`), exits 2 and disables
every job with literal `if: false`. Explicit `--enable-tools` opts in only to
the reviewed single pipeline-level exact Temurin JDK 17/21 mapping on a hosted
Linux x64 job with no other blockers:

```sh
pipebridge convert Jenkinsfile --tool-map tools.json --enable-tools --output migration
```

Pipeline-level JDK inheritance also supports parallel and matrix jobs when the
existing exact workspace-isolation contract is supplied. Setup and strict
verification are repeated in each participating job and matrix cell; no runner
filesystem is assumed to be shared. For one direct stage-local JDK in a sequential shell-only pipeline, an additional
explicit opt-in is available:

```sh
pipebridge convert Jenkinsfile --tool-map tools.json --enable-tools --enable-stage-tools --output migration
```

This path wraps all source shell/echo steps in a code-owned launcher and restores
the inherited tool environment in child processes. PATH/JAVA_HOME drift fails
closed. It does not restore global runner exports. Multiple stage overrides,
credential bindings, explicit action consumers, helpers, stage tools with
parallel/matrix, and tools/when remain blocked.

Unsupported or incompletely analyzed candidates remain disabled. Commit emitted
scripts alongside the workflow; script output must be relative and contained
under the working directory. Review the generated output before running it.

Tools reports distinguish exact mapping, operator acknowledgements and requested
runtime targets from runtime verification (not performed). They disclose generated
Maven toolchain writes and isolated settings creation. The pinned action and runtime verifier fail before consumers if installation or
verification fails; tools/when integration remains unsupported. No JDK is downloaded, installed or
probed during analysis/conversion. See the [tools design](docs/tools-translation-design.md) and [current compatibility and runtime evidence](docs/tools-release-readiness.md).

### `pipebridge --version`

Prints the tool version.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Analysis or conversion completed **without** migration blockers |
| `1` | Malformed input (including missing required structure: no `stages` section, no stage, or a stage without a non-empty `steps` section), I/O failure, or internal error |
| `2` | Analysis or conversion completed with migration blockers — **valid** Jenkins that uses constructs outside the supported subset |

Malformed input and valid-but-unsupported input are deliberately distinguished: a pipeline missing its required `stages`/`steps` structure cannot be interpreted at all (exit 1), while a scripted pipeline or a pipeline with an `input` gate is valid Jenkins that pipebridge does not support (exit 2, with a disabled draft).

## What gets migrated

| Jenkins construct | Status | Notes |
| --- | --- | --- |
| One declarative `pipeline { }` block | ✅ Supported | Surrounding Groovy is recognized and classified without evaluation (see rows below): mapped `@Library('name') _` / `@Library('name@rev') _` declarations (via `--library-map`) and reached top-level postlude `def <helper>(...) { ... }` definitions in the supported subset are resolved statically, and ordinary `import` statements are info-level (`PB-GROOVY-IMPORT`), while unreached postlude helpers and executable surrounding Groovy are blocked and never translated; genuinely scripted pipelines are still rejected with `PB-SCRIPT` |
| `agent any` | ⚠️ With assumption | Target runner assumed `ubuntu-latest`; Jenkins `agent any` does **not** establish OS, installed tools, or network access (`PB-ASSUME-RUNNER`). Supported at pipeline level and on `parallel` branch stages |
| Pipeline-level or `parallel`-branch `agent { label '<literal>' }` | ⚠️ With assumption | Mapped to `runs-on: [self-hosted, <label>]` (`PB-ASSUME-RUNNER-LABEL`). This selects a runner label; it does **not** claim the same machine, OS, tools, network, or permissions. Expressions, variables, `self-hosted` in any casing, non-branch stage agents, and every other label shape stay blocked |
| `agent none`, non-branch stage-level agents, parent-stage agents on `parallel`, `node`, `docker`, `dockerfile`, `kubernetes`, label expressions | ❌ Blocked | `PB-AGENT` |
| Sequential `stages` / `stage` / `steps` | ✅ Supported | Kept as sequential steps in **one** job when no `parallel`/`matrix` is present so the filesystem (workspace) state is preserved between stages (`PB-SINGLE-JOB`); contiguous sequential stages before, between, or after `parallel` blocks are coalesced into single jobs |
| Declarative `parallel { stage('<Branch>') { ... }+ }` | ⚠️ With `--workspace-contract` | Lowered to separate top-level GitHub Actions jobs wired with `needs:` edges (`PB-ASSUME-WORKSPACE-ISOLATION` when acknowledged via `--workspace-contract`; `PB-WORKSPACE-TRANSFER` blocker otherwise). Supports branch `agent any`, branch `agent { label '<literal>' }`, branch `environment`, and `failFast false` (or omitted). `failFast true` and `options { parallelsAlwaysFailFast() }` are blocked (`PB-PARALLEL-FAILFAST`); nested `parallel` remains `PB-PARALLEL` |
| `sh` with literal strings, including multiline | ✅ Supported | Emitted as `run:` block scalars; shell variables like `$MY_VAR` are preserved as shell variables |
| `echo` with literal strings | ✅ Supported | Translated to `printf '%s\n' …` to preserve Jenkins `echo` semantics (no shell expansion of the argument) |
| `checkout scm` | ⚠️ With assumption | Becomes `actions/checkout`; assumes the workflow runs in the migrated source repository (`PB-ASSUME-CHECKOUT`) |
| *no* `checkout scm` | ⚠️ With assumption | Jenkins checks out source by default before the first stage; an implicit `Checkout source (implicit)` step is inserted before the first translated step (`PB-ASSUME-CHECKOUT`) |
| `environment` at pipeline level | ✅ Supported | Mapped to job-level `env` |
| `environment` at stage level | ✅ Supported | Mapped to step-level `env` on that stage's steps only — scope is preserved |
| Single-quoted Groovy strings `'…'` | ✅ Supported | Literal; only `\'` and `\\` are escapes |
| Double-quoted Groovy strings `"…"` without interpolation | ✅ Supported | Standard Groovy escapes processed |
| Groovy interpolation `"… ${expr} …"`, `"… $var …"` | ❌ Blocked (except bare library/helper parameters) | `PB-INTERP` — dynamic expressions are blocked, except bare in-scope parameter references (`$param`, `${param}`) in mapped shared-library `vars/*.groovy` and reached Jenkinsfile postlude-helper `sh`/`echo` strings, which are lowered to positional script parameters (`${1}`, `${2}`, …) passed via `argv` |
| Triple-quoted strings `'''…'''`, `"""…"""` | ✅ Supported | Same rules as their single/double counterparts; newlines preserved |
| `script { }` blocks and scripted pipelines | ❌ Blocked | `PB-SCRIPT` |
| Shared libraries (`@Library('name') _`, `@Library('name@rev') _`) with `--library-map` | ⚠️ With assumption | Resolves only explicitly declared, locally mapped libraries (`PB-ASSUME-LIBRARY`); never fetches repositories or executes Groovy. Supports `vars/*.groovy` `def call` / local helpers, `sh`, `echo`, literal/forwarded parameters, bounded `withCredentials`, and bounded local/cross-job `stash`/`unstash`. Without `--library-map`, or for unmapped/ineligible forms, keeps `PB-LIB`. See [`docs/shared-library-migration-design.md`](docs/shared-library-migration-design.md) |
| `stash` / `unstash` (literal names, bounded globs) | ⚠️ Local or cross-job | Same-job transfers retain Python copy helpers. Cross-job transfers use validated archives with pinned artifact actions, exact relative paths, and sanitized executable modes. An acknowledged `--workspace-contract` is required. Missing/non-upstream producers emit `PB-STASH-MISSING`; duplicate producers emit `PB-STASH-AMBIGUOUS`. Upstream non-matrix `stash` -> `matrix` `unstash` fan-out and same-cell local matrix `stash`/`unstash` are supported; matrix-produced cross-job stash consumers (`PB-STASH-AMBIGUOUS`) and `allowEmpty` remain unsupported |
| Literal `withCredentials([string(credentialsId: '…', variable: 'NAME')])` in `steps` | ⚠️ With acknowledgement | One `string` binding whose body is only `sh` / `echo` / `checkout scm`. `NAME` becomes a step `env` key whose value is `${{ secrets.MAPPED }}` from an explicit `--credential-map`. pipebridge never reads secret values. Without `--secrets-ready` the job stays disabled (`PB-CRED-SETUP`). See [`docs/v0.4.0-credential-bindings-design.md`](docs/v0.4.0-credential-bindings-design.md) |
| `credentials()`, other `withCredentials` forms, nested bindings, dynamic IDs | ❌ Blocked | `PB-CRED` — not migrated; unsupported bodies stay opaque |
| Declarative `matrix { axes { ... } excludes { ... } stages { ... } }` | ⚠️ With `--workspace-contract` | Lowered to one `strategy.matrix` job with explicit `strategy.fail-fast` (`false` by default or `true` when `failFast true`), omitted `max-parallel`, quoted string axis names/values, expanded partial/multi-value `exclude:` entries, `4096` raw / `1–256` surviving caps (`PB-MATRIX-LIMIT`), runner selection independent of axis names/values, per-cell `strategy.job-index` temp roots, upstream non-matrix artifact fan-out, same-cell local `stash`/`unstash`, and expanded `matrix_cells` / `cell_count` reporting. Dynamic axes, `notValues`, inner `agent`, nested `parallel`/`matrix`, non-string credential bindings, axis/env/credential collisions, and matrix-produced cross-job stash consumers remain blocked (`PB-MATRIX`, `PB-AGENT`, `PB-CRED`, `PB-STASH-AMBIGUOUS`). See [`docs/matrix-implementation-plan.md`](docs/matrix-implementation-plan.md) and live validation results in [`docs/matrix-live-validation-results.md`](docs/matrix-live-validation-results.md) |
| `failFast true` on `parallel` / `options { parallelsAlwaysFailFast() }` | ❌ Blocked | `PB-PARALLEL-FAILFAST` (`failFast true` is supported on `matrix` stages, not `parallel` stages) |
| `tools` | ⚠️ Opt-in | Exact Temurin JDK with explicit map and enablement; parallel/matrix require a workspace contract. Separate bounded opt-ins for stage JDK, sequential JDK/Maven and JDK/Gradle. Other configurations retain `PB-TOOLS` |
| `when` | ⚠️ Bounded subset | Supports literal `environment name: '…', value: '…'` and recursive `allOf` / `anyOf` / `not` (plus implicit top-level conjunction, depth ≤ 20) on sequential stages, `parallel` branch stages, and `matrix` inner stages. Emits `scripts/pipebridge_when.py`, evaluates once per stage/cell (case-insensitive env-name lookup, case-sensitive value equality, unset matches `''`, conflicting case-variant keys fail closed), gates all owned steps via `steps.<id>.outputs.run == 'true'`, excludes the stage’s own environment from evaluation (applied only to body steps), never passes `withCredentials` secrets to the evaluator, and leaves implicit checkout and `always()` cleanup ungated. `branch`, `tag`, `changeRequest`, `expression`, `equals`, `beforeAgent`/`beforeInput`/`beforeOptions`, enclosing `parallel`/`matrix` `when` (`PB-WHEN`), and cross-stage/cross-job consumers of conditional `stash` producers (`PB-STASH-CONDITIONAL`) remain blocked; see [`docs/when-translation-design.md`](docs/when-translation-design.md) |
| `parameters` | ⚠️ Explicit opt-in | `--enable-parameters`: bounded literal string/Boolean/choice, standalone hosted shell/echo, direct string/choice `echo params.NAME` references, manual dispatch only; preflight checks typed and raw inputs before checkout. Default remains `PB-PARAM`. Hosted acceptance covers the bounded contract; GitHub substitutes non-empty defaults for blank submissions (reported limitation). See [design](docs/parameter-translation-design.md) |
| Declarative stage and pipeline `post` | ⚠️ Opt-in | `--enable-stage-post` and `--enable-pipeline-post` emit bounded literal shell and echo actions for `always`, `failure`, `success`, `unsuccessful`, and `cleanup`. Multi-job workflows require a workspace contract. See [post migration](docs/post-translation-design.md) for supported scopes and file handoffs. |
| `triggers`, `input`, `options` | ❌ Blocked | `PB-TRIGGER`, `PB-INPUT`, `PB-SYNTAX` |
| Unknown or arbitrary Groovy syntax | ❌ Blocked | `PB-SYNTAX` |
| Groovy `import` before the block: `import [static] a.b.Class`, optionally ending `.*` | ⚠️ Recognized, info-level | `PB-GROOVY-IMPORT` — imports execute nothing and are never evaluated; references to imported symbols inside steps stay blocked. `as` aliasing or any other form is blocked (`PB-GROOVY-PRELUDE`) |
| Variable declarations before the block (`def x`, `String x = …`, any initializer) | ❌ Blocked | `PB-GROOVY-PRELUDE` — executable Groovy, never evaluated, never judged harmless (even an unused variable can have a side-effecting initializer); the declarative block is still extracted and listed |
| Annotations before the block other than `@Library` | ❌ Blocked | `PB-GROOVY-PRELUDE` — eligible `@Library('name') _` / `@Library('name@rev') _` declarations mapped via `--library-map` are resolved statically (`PB-ASSUME-LIBRARY`), while unmapped or ineligible `@Library` forms keep `PB-LIB` |
| Top-level postlude `def <helper>(...) { ... }` after the block | ⚠️ Bounded subset | Reached top-level `def <helper>([String] param, ...) { ... }` definitions using only supported `sh`, `echo`, literal/forwarded parameters, bounded `withCredentials`, and bounded local/cross-job `stash`/`unstash` lower to `<output>/scripts/_jenkinsfile/<function>-<n>.sh`. Unreached postlude helpers and any other postlude statements remain `PB-GROOVY-POSTLUDE`; collisions, recursion, depth > 20, or unsupported body statements emit `PB-LIB-CALL`. See [`docs/jenkinsfile-helper-translation-design.md`](docs/jenkinsfile-helper-translation-design.md) |
| Other statements or unreached functions after the block | ❌ Blocked | `PB-GROOVY-POSTLUDE` — executable Groovy, skipped without evaluation; the declarative block is still extracted and listed |

Unsupported blocks are **not traversed**: a `script { }` body, or a `withCredentials` form that is not the accepted literal `string` binding, is never mined for `sh`/`echo` commands as though its enclosing behavior didn't exist. An accepted `string` header is scanned only for supported top-level steps; an unknown or nested body stops that scan and is not mined.

Groovy **surrounding** the pipeline block is never evaluated: only its statement boundaries are recognized (enough to classify it precisely and still parse the pipeline block). Supported `@Library('name') _` / `@Library('name@rev') _` declarations mapped via `--library-map` are resolved statically against local `vars/*.groovy` files (`PB-ASSUME-LIBRARY`), reached top-level postlude `def <helper>(...) { ... }` definitions in the bounded grammar are lowered via the same static resolver, and recognized `import` statements are recorded as info-level findings (`PB-GROOVY-IMPORT`). All other surrounding Groovy (prelude variable declarations, prelude functions, annotations other than `@Library`, unsupported import forms, unreached postlude helpers, and other postlude statements) is never translated and remains a pipeline-level blocker (`PB-GROOVY-PRELUDE` / `PB-GROOVY-POSTLUDE`), so the generated draft remains a disabled skeleton that lists the extracted stages; a draft never appears fully migrated while executable surrounding Groovy is unmodeled.

## Generated workflow behavior

- Trigger: `workflow_dispatch` only (`PB-TRIGGER-MANUAL`).
- Minimal explicit permissions: `contents: read` — widen deliberately if a step proves it needs more.
- Explicit `shell: bash` via `defaults.run`.
- **Implicit source checkout**: Jenkins performs a default SCM checkout before the first stage. The generated workflow models this with a `Checkout source (implicit)` step (pinned `actions/checkout`) before the first translated step. Explicit `checkout scm` steps are **never deduplicated** against it — Jenkins performs both, and a later checkout can change workspace state. The assumption that the workflow runs in the migrated source repository is disclosed in the report (`PB-ASSUME-CHECKOUT`).
- Referenced actions are pinned to **verified full commit SHAs**, with the release version documented in a trailing comment and in the report (e.g. `actions/checkout@<full-sha> # vX.Y.Z`).
- Contiguous sequential stages share a job and filesystem. Parallel branches execute in separate jobs with explicit `needs:` edges; files crossing those boundaries require declared stash/unstash transfers and a workspace contract.
- Stage names are retained in generated step names.
- Literal source text containing GitHub expression syntax (`${{ … }}`) is **neutralized** so Jenkins strings are not unintentionally evaluated by GitHub Actions; each occurrence is reported (`PB-GHEXPR`). Two mechanisms, both verified by tests that execute the generated commands under `bash`:
  - text placed in fields GitHub itself evaluates (step names, env values, unquoted `sh` scripts) uses the documented escaping idiom `${{ '${{' }}`;
  - text that lands inside shell quotes (`echo` messages, placeholder messages) is single-quoted in pieces joined by a shell concatenation that rebuilds the literal `${{` at runtime — the raw script contains **no** `${{` sequence at all, because the idiom corrupts inside shell quotes.
- Recognizable Jenkins-specific variable references in commands (`$BUILD_NUMBER`, `$WORKSPACE`, `$BRANCH_NAME`, …) are preserved as-is but reported as warnings (`PB-JENV`) since they have no value on GitHub Actions runners without a mapping decision.
- Shell/environment differences are documented in the report (`PB-ASSUME-SHELL`): each `sh` step runs in its own shell on both systems, but GitHub Actions `bash` adds `pipefail` and drops Jenkins' `-x` tracing, and the runner image replaces the Jenkins agent's toolset.

### When blockers exist

The workflow is still generated for review, but the job is **disabled with a literal `if: false` condition** plus a generated comment explaining why. A blocked stage becomes a placeholder step that **fails loudly with an explanation** — it is never replaced by a step that appears to succeed.

## Migration reports

Every report contains:

- Source file path and its SHA-256, and the tool version.
- **Translated items** — what was migrated, stage by step.
- **Assumptions** — e.g. `ubuntu-latest` runner, checkout of the migrated repository.
- **Blockers** — what could not be translated and why.
- **Validation results** — YAML parse, `actionlint` (when installed), and an explicit statement that runtime validation was **not** performed.
- **Findings**, each with:

| Field | Example |
| --- | --- |
| Code (stable) | `PB-INTERP` |
| Severity | `blocker`, `warning`, or `info` |
| Source line:column | `24:39` |
| Construct | Groovy interpolated string in `echo` |
| Explanation | Groovy would substitute `${BUILD_NUMBER}` at runtime; pipebridge has no tested translation for dynamic expressions |
| Suggested next action | Replace with a shell variable or a GitHub Actions expression, chosen deliberately by a human |

### Finding codes

| Code | Severity | Meaning |
| --- | --- | --- |
| `PB-SCRIPT` | blocker | Scripted pipeline syntax or `script { }` block |
| `PB-LIB` | blocker | Unsupported or unmapped shared library usage (`@Library` without a matching map entry, ineligible `@Library` form, or pipeline `library` section) |
| `PB-LIB-CALL` | blocker | Shared-library or postlude-helper call/definition error (missing var/`call()`, ambiguity, built-in or library-var collision, duplicate declaration, recursion/depth cap, bad arguments, unsupported body statement, or invalid `stash`/`unstash`) |
| `PB-LIB-MAP-UNUSED` | info | `--library-map` entry not declared by any resolved `@Library` annotation |
| `PB-ASSUME-LIBRARY` | info | Local directory used as a shared library without running Jenkins resolution or fetching/checking `@rev` |
| `PB-CRED` | blocker | Credentials / credential bindings |
| `PB-CRED-MAP` | blocker | Credential ID has no valid explicit secret mapping |
| `PB-CRED-SETUP` | blocker | Mapped secrets have not been acknowledged |
| `PB-CRED-MAP-UNUSED` | info | Credential map entry is not referenced |
| `PB-ASSUME-CREDENTIALS` | info | User acknowledged mapped secrets; values were not verified |
| `PB-PARALLEL` | blocker | Unsupported `parallel` execution (nested `parallel`, empty `parallel`, or empty/duplicate branch names) |
| `PB-PARALLEL-FAILFAST` | blocker | `failFast true` on a `parallel` stage or pipeline-level `options { parallelsAlwaysFailFast() }` |
| `PB-MATRIX` | blocker | Unsupported `matrix` construct, dynamic/invalid/reserved/duplicate axis, invalid exclusion, nested `matrix`, or axis/env/credential collision |
| `PB-MATRIX-LIMIT` | blocker | Matrix raw expansion exceeds `4096` combinations or surviving cells are outside `1–256` |
| `PB-WORKSPACE-TRANSFER` | blocker | Missing, unacknowledged, or mismatched `--workspace-contract` on a parallel/matrix pipeline |
| `PB-ASSUME-WORKSPACE-ISOLATION` | info | Multi-job workspace isolation acknowledged via `--workspace-contract` |
| `PB-WORKSPACE-CONTRACT-UNUSED` | info | `--workspace-contract` job entry does not match any generated job ID |
| `PB-ASSUME-ARTIFACT-STASH` | info | Explicitly selected stash files uploaded as a GitHub artifact with one-day retention; runner cleanup does not delete the artifact |
| `PB-STASH-MISSING` | blocker | `unstash` references a stash with no earlier unblocked producer in the same job or a dominating ancestor job |
| `PB-STASH-AMBIGUOUS` | blocker | Multiple jobs produce the same stash name |
| `PB-STASH-CONDITIONAL` | blocker | Unconditional or later-stage/cross-job `unstash` depends on a `stash` produced inside a conditional (`when`) stage |
| `PB-AGENT` | blocker | Unsupported agent declaration (`agent none`, stage-level agents, node/docker/dockerfile/kubernetes, label expressions, or a label outside the literal grammar) |
| `PB-TOOLS` | blocker | `tools` declaration |
| `PB-WHEN` | blocker | Unsupported, malformed, or over-depth `when` condition, `when` options (`beforeAgent` etc.), or `when` on an enclosing `parallel`/`matrix` stage |
| `PB-PARAM` | blocker | `parameters` |
| `PB-TRIGGER` | blocker | `triggers` |
| `PB-INPUT` | blocker | `input` approval gates |
| `PB-POST` | blocker | Post actions outside an enabled, supported scope |
| `PB-INTERP` | blocker | Groovy interpolation / dynamic expression in a string (outside bare in-scope parameters in mapped shared-library and postlude-helper `sh`/`echo` strings) |
| `PB-ENVVAL` | blocker | Non-literal `environment` value |
| `PB-SYNTAX` | blocker | Unknown or unsupported syntax |
| `PB-JENV` | warning | Jenkins-specific variable reference in shell text |
| `PB-GHEXPR` | warning | GitHub expression syntax in source literal (escaped in output) |
| `PB-SHELLCHECK` | warning | shellcheck note about a faithfully-migrated script (reported against the generated workflow; never fails the conversion) |
| `PB-ASSUME-RUNNER` | info | `agent any` → `ubuntu-latest` assumption |
| `PB-ASSUME-RUNNER-LABEL` | info | Pipeline-level literal agent label mapped to `runs-on: [self-hosted, label]`; not a claim that the runner matches the Jenkins agent |
| `PB-ASSUME-CHECKOUT` | info | Source checkout: implicit default checkout modeled for translated pipelines, and/or explicit `checkout scm` → `actions/checkout` in the migrated repository |
| `PB-ASSUME-SHELL` | info | Shell and execution-environment differences |
| `PB-TRIGGER-MANUAL` | info | Workflow triggers `workflow_dispatch` only |
| `PB-GROOVY-IMPORT` | info | Ordinary Groovy import statement before the pipeline block (limited grammar; never evaluated) |
| `PB-GROOVY-PRELUDE` | blocker | Executable Groovy before the pipeline block (declarations, annotations other than `@Library`, unsupported import forms) |
| `PB-GROOVY-POSTLUDE` | blocker | Executable Groovy after the pipeline block (unreached postlude helper functions, non-`def` functions, or other statements) |
| `PB-SINGLE-JOB` | info | All stages kept in one job to preserve workspace state |

## Literal string credential binding

One supported binding, in a stage `steps` block:

```groovy
pipeline {
    agent any
    stages {
        stage('Publish') {
            steps {
                withCredentials([string(credentialsId: 'npm-token', variable: 'NPM_TOKEN')]) {
                    sh 'npm publish'
                }
            }
        }
    }
}
```

The decoded `variable` must full-match `^[A-Za-z_][A-Za-z0-9_]{0,127}$` and must not start with `GITHUB_` or `RUNNER_` (that check is case-insensitive). The credential ID is matched exactly: non-empty, no leading or trailing whitespace, and no control characters.

Map that ID to a secret name in `credential-map.json`. The original schema 1 file format is:

```json
{"schema_version":1,"credentials":{"npm-token":{"secret":"NPM_TOKEN_GH"}}}
```

For schema 1, `schema_version` must be the integer `1`. `credentials` maps each Jenkins credential ID to an object with exactly one member, `secret`. The secret name must full-match `^[A-Z][A-Z0-9_]{0,99}$` and must not start with `GITHUB_`, `RUNNER_`, or `PIPEBRIDGE_`. pipebridge does not guess either name and never reads a secret value.

Schema 2 additionally accepts explicitly typed entries for static review:

```json
{"schema_version":2,"credentials":{"npm-token":{"type":"string","secret":"NPM_TOKEN_GH"},"registry-login":{"type":"usernamePassword","username_secret":"REGISTRY_USERNAME","password_secret":"REGISTRY_PASSWORD"}}}
```

Schema 2 rejects invalid or duplicate secret names across all roles. String
bindings retain their existing behavior. Username/password mappings remain review-only by default (`PB-CRED`).
The additional `--enable-username-password` flag plus `--secrets-ready`
opts into one bounded sequential pair; a generated preflight fails before
consumers when either secret is empty. Secrets are referenced only in the
preflight and owned steps. Hosted runtime evidence is pending. See the
[design](docs/username-password-binding-design.md).

### Jenkins credential discovery (metadata & mapping assistance)

`pipebridge discover-credentials` is an explicit, opt-in command that queries read-only Jenkins Credentials REST API metadata to propose a reviewable credential map and provisioning checklist (schema 1 by default, preserving schema 2 when supplied). Existing `analyze` and `convert` commands remain 100% offline.

- **Metadata only:** Discovery never reads, extracts, logs, or transfers secret values, never queries `config.xml` or Groovy Script Console, never provisions GitHub secrets, and makes no live Jenkins runtime equivalence claim.
- **Authentication:** Supply credentials via `PIPEBRIDGE_JENKINS_USER` and `PIPEBRIDGE_JENKINS_API_TOKEN` (or `JENKINS_USER` / `JENKINS_API_TOKEN`), or an owner-only (`chmod 600`) `--jenkins-auth-file`. Command-line token flags and embedded `user:token@host` URLs are rejected.

```bash
export PIPEBRIDGE_JENKINS_USER="alice"
export PIPEBRIDGE_JENKINS_API_TOKEN="..."

pipebridge discover-credentials Jenkinsfile \
  --jenkins-url https://jenkins.example.com \
  --jenkins-job team-a/app \
  --output ./discovery
```

- **Exit codes:** `0` for complete, unambiguous discovery across accessible stores; `2` for partial discovery (incomplete coverage, ambiguity, external-provider limitations, missing credentials, or unsupported bindings) with reviewable artifacts written; `1` for invalid inputs, auth/TLS/redirect/transport failures, malformed responses, or write/overwrite errors (with no partial artifacts left behind).
- **Review and provision:** Review `./discovery/credential-discovery.md` and `./discovery/proposed-credential-map.json`, create each required secret manually (e.g., `gh secret set SECRET_NAME`), and then run `pipebridge convert` with `--credential-map ./discovery/proposed-credential-map.json --secrets-ready`. Discovery alone never enables workflows or clears `PB-CRED-SETUP`.

Convert without acknowledging setup:

```sh
pipebridge convert Jenkinsfile --output ./migration --credential-map ./credential-map.json
```

That exits **2**. The job is a disabled review draft (`if: false`, `PB-CRED-SETUP`). The resolved step remains in the draft, with `NPM_TOKEN: ${{ secrets.NPM_TOKEN_GH }}` on that step only. The report lists the secret to create. It does not print a value.

Create the secret yourself. From a clone of the target repository, after `gh auth login`, let `gh` prompt for the value. Do not pass the value on the command line:

```sh
gh secret set NPM_TOKEN_GH
```

Outside that clone, add `--repo <owner>/<repo>` yourself. pipebridge does not guess the repository, invoke `gh`, or create the secret.

After the secret exists, replace the draft. `--secrets-ready` is an unverified acknowledgement that the named secret exists. It does not read, list, or test the value:

```sh
pipebridge convert Jenkinsfile --output ./migration --force \
  --credential-map ./credential-map.json \
  --secrets-ready
```

When the pipeline is otherwise clean, that exits **0** and enables the job. An unsupported credential form stays `PB-CRED` either way.

## Shared libraries, postlude helpers, and stash transfer

To resolve `@Library('name') _` or `@Library('name@rev') _` declarations against local checkouts (without fetching repositories or executing Groovy), supply `--library-map`:

```json
{
  "schema_version": 1,
  "libraries": {
    "build-lib": {
      "path": "build-lib"
    }
  }
}
```

`schema_version` must be `1`. Each key in `libraries` must full-match `^[A-Za-z][A-Za-z0-9_-]{0,63}$`, and `path` must be a relative path (no `.`, `..`, or backslashes) inside the map file's directory containing a `vars/` subdirectory. Undeclared map entries emit `PB-LIB-MAP-UNUSED` (info) and are never loaded.

Analyze or convert with both maps:

```sh
pipebridge analyze examples/shared-library/success/Jenkinsfile --format json \
  --library-map examples/shared-library/success/library-map.json \
  --credential-map examples/shared-library/success/credential-map.json

pipebridge convert examples/shared-library/success/Jenkinsfile \
  --library-map examples/shared-library/success/library-map.json \
  --credential-map examples/shared-library/success/credential-map.json \
  --secrets-ready \
  --output examples/shared-library/success/migration
```

Top-level `def <helper>([String] param, ...) { ... }` functions defined in the Jenkinsfile postlude (after `pipeline { ... }`) are resolved statically with the same grammar and require no `--library-map`:

```sh
pipebridge convert examples/jenkinsfile-helpers/success/Jenkinsfile \
  --output examples/jenkinsfile-helpers/success/migration
```

When library scripts, postlude-helper scripts, or `stash`/`unstash` helpers are emitted:

- `--output` must be a relative path under the working directory with no `..` segments.
- Generated files are placed under `<output>/scripts/<library>/<var>/<function>-<n>.sh`, `<output>/scripts/_jenkinsfile/<function>-<n>.sh`, `<output>/scripts/pipebridge_stash.py`, and `<output>/scripts/pipebridge_unstash.py`.
- **Commit the entire `<output>/scripts/` tree alongside `workflow.yml`**, and do not set `defaults.run.working-directory`: the generated workflow invokes those relative script paths from `$GITHUB_WORKSPACE` after checkout.
- Literal parameter values are passed as shell `argv` (never spliced into `.sh` files), and repeated calls to the same helper reuse the same generated `.sh` file. `sh(param)` runs `bash --noprofile --norc -eo pipefail -c "${1}"`.
- Single-job `stash` / `unstash` stores files under `$RUNNER_TEMP/pipebridge-stash/<name>` and requires `python3` and `bash` on the runner.

### Cross-job stash archives

```sh
pipebridge convert examples/parallel-matrix/success/build-parallel-package.Jenkinsfile \
  --workspace-contract examples/parallel-matrix/success/build-parallel-package.workspace-contract.json \
  --output migration
```

This produces Build → parallel Unit Tests/Lint → Package jobs. Build uploads only the
validated `dist-bin` archive; Unit Tests and Package download it into run/attempt/job-scoped
runner-temp staging and restore `dist/app.bin` through the generated helper. Commit
`migration/scripts/` at that exact repository path alongside the deployed workflow.

The workspace contract is an unverified acknowledgement of job isolation, not proof that
arbitrary shell commands are independent. Review the selected files: GitHub artifacts
remain available to authorized repository users for the configured one-day retention,
including after runner cleanup. `PB-ASSUME-ARTIFACT-STASH` records this difference.

The bounded matcher accepts `*` and `**` as whole path segments, not partial segments
such as `*.tmp`; this example excludes `dist/tmp/**`. Dotfiles are matched unless explicitly
excluded. Archives reject symlinks and non-regular files; mode bits are preserved except
setuid/setgid/sticky bits. Missing/corrupt archives fail nonzero. No remote artifact API or
live workflow is invoked by conversion. Matrix jobs support upstream non-matrix fan-out and
same-cell local stashes with `strategy.job-index` temp isolation; matrix-produced cross-job
stashes remain blocked (`PB-STASH-AMBIGUOUS`). See [`examples/parallel-matrix/README.md`](examples/parallel-matrix/README.md).

## Example migration

**Input — `Jenkinsfile`** (line numbers added for reference):

```groovy
 1  pipeline {
 2      agent any
 3      environment {
 4          TF_IN_AUTOMATION = 'true'
 5      }
 6      stages {
 7          stage('Init') {
 8              steps {
 9                  checkout scm
10                  sh 'terraform init -input=false'
11              }
12          }
13          stage('Plan') {
14              steps {
15                  sh 'terraform plan -out=tfplan'
16                  sh 'echo "Plan for build $BUILD_NUMBER ready"'
17              }
18          }
19          stage('Deploy') {
20              input {
21                  message 'Apply this plan?'
22              }
23              steps {
24                  echo "Deploying build ${BUILD_NUMBER}"
25                  sh 'terraform apply -auto-approve tfplan'
26              }
27          }
28      }
29  }
```

**Generated — `migration/workflow.yml`**:

```yaml
# Generated by pipebridge 0.8.0 — DO NOT EDIT BY HAND.
# Source: Jenkinsfile (sha256: 2c986ed778bd75556627f6f8623edf2c4a8371e9c545f81ba5f87009f0924ae5)
#
# This pipeline had 2 migration blocker(s) (PB-INPUT, PB-INTERP).
# The job below is DISABLED (`if: false`). Read the migration
# report and resolve every blocker before removing the condition.

name: Migrated Jenkins pipeline
on:
  workflow_dispatch:
permissions:
  contents: read
defaults:
  run:
    shell: bash

jobs:
  migrated-pipeline:
    # Disabled by pipebridge: 2 blocker(s) (PB-INPUT, PB-INTERP).
    # This condition is a literal false: the job never runs until a human removes it.
    if: false
    runs-on: ubuntu-latest
    env:
      TF_IN_AUTOMATION: "true"
    steps:
      - name: "Checkout source (implicit)"
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: Init
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1 (pinned to full commit SHA)
      - name: "Init (step 2)"
        run: |2-
          terraform init -input=false
      - name: Plan
        run: |2-
          terraform plan -out=tfplan
      - name: "Plan (step 2)"
        run: |2-
          echo "Plan for build $BUILD_NUMBER ready"
      # Stage "Deploy" (line 19) was NOT migrated: it contains
      # unsupported constructs (PB-INPUT, PB-INTERP). See the migration report.
      - name: "[NOT MIGRATED] Deploy"
        run: |2-
          echo '"Deploy" was not migrated: it contains migration blockers (PB-INPUT, PB-INTERP). Read migration-report.md and fix deliberately before enabling this workflow.' >&2
          exit 1
```

Note the **implicit checkout**: the pipeline's first stage checks out explicitly (`checkout scm`), and Jenkins' default checkout before the first stage is modeled as well — both appear, in that order. Explicit checkouts are never deduplicated, because a later checkout can change workspace state.

Note also that the `input` gate blocks the **whole Deploy stage**: no steps from
`Deploy` are translated, and the stage becomes a loud failure placeholder. Under
bounded diagnostic traversal inside blocked scopes (D2), pipebridge still
inspects the declarative `steps` block inside `Deploy` so the Groovy
interpolation at line 24 (`echo "Deploying build ${BUILD_NUMBER}"`) is reported
in the same pass (`PB-INTERP`) rather than hidden behind `PB-INPUT`.

**Generated — `migration/migration-report.md`** (excerpt):

```markdown
# Migration report

- **Source:** `Jenkinsfile` (sha256 `2c986ed7…9024ae5`)
- **Tool:** pipebridge 0.8.0
- **Generated:** 2026-11-18T17:19:53Z
- **Result:** converted **with 2 blocker(s)** — the generated job is DISABLED (`if: false`)
- **Exit code:** 2

## Summary

| Severity | Count |
| --- | --- |
| blocker | 2 |
| warning | 1 |
| info | 6 |
| translated stages | 3 |
| translated steps | 4 |

## Translated items

| Stage | Step kind | Source line | Detail |
| --- | --- | --- | --- |
| Init | checkout | 9 | `checkout scm` |
| Init | sh | 10 | `terraform init -input=false` |
| Plan | sh | 15 | `terraform plan -out=tfplan` |
| Plan | sh | 16 | `echo "Plan for build $BUILD_NUMBER ready"` |
| Deploy | — | 19 | **not migrated** (contains blockers; placeholder step fails loudly) |

## Blockers

### PB-INPUT — input approval gate (line 20, col 13)

- Stage 'Deploy' waits for interactive approval; no workflow_dispatch equivalent exists.
- **Next action:** Use a GitHub environment with required reviewers and attach the deploy steps to a deployment job.

### PB-INTERP — Groovy interpolated string in echo (line 24, col 39)

- In stage 'Deploy': Groovy would substitute '${BUILD_NUMBER}' at pipeline runtime; pipebridge only translates string forms whose meaning can be preserved.
- **Next action:** Compute the value in a workflow step (e.g. from the github context) and pass it as a shell variable, deliberately chosen by a human.

## Warnings

### PB-JENV — sh command (line 16, col 42)

- Jenkins-specific variable 'BUILD_NUMBER' is referenced in shell text.
- **Next action:** Map it to a GitHub Actions equivalent (e.g. github.run_number) or remove it, deliberately.

## Validation

| Check | Result |
| --- | --- |
| YAML parse | ✅ passes (`yaml.safe_load`) |
| actionlint | ✅ passes (exit 0, 1.7.12) |
| Runtime execution | ⚠️ Not performed: pipebridge does not execute generated workflows. YAML parsing and actionlint are static checks only; validate at runtime by dispatching the workflow manually. |

> pipebridge reports what it verified and nothing more: YAML parsing and
> linting are static checks; runtime behavior was **not** validated.
```

## Known limitations

- The supported subset is deliberately small; anything outside it is reported, never approximated.
- Surrounding Groovy is recognized only within a deliberately limited grammar (ordinary imports, annotations, variable declarations, function definitions) and is **never evaluated**. Supported `@Library('name') _` / `@Library('name@rev') _` prelude declarations mapped via `--library-map` and reached top-level postlude `def <helper>(...) { ... }` definitions in the supported subset are resolved statically, and ordinary imports are recorded as `PB-GROOVY-IMPORT`, whereas executable surrounding Groovy (variable declarations, prelude functions, annotations other than `@Library`, unsupported imports, unreached postlude helpers, and other postlude statements) is never translated and blocks the pipeline (`PB-GROOVY-PRELUDE` / `PB-GROOVY-POSTLUDE`). This is not complete Groovy parsing: an unrecognized statement before the block still classifies the whole file as `PB-SCRIPT`, and multiple or ambiguous `pipeline` occurrences are rejected rather than resolved.
- Findings inside a blocked scope are diagnostics, not translated behavior. pipebridge reports the triggering construct and the declarative siblings it can see, but it does not emit steps or nested stages from that scope, and the draft stays disabled. Opaque bodies (`script`, shared libraries, postlude helpers, agent internals, `when` expressions, `post`, unsupported `withCredentials`, and unknown closures) are boundaries, not traversed code; traversal also stops at nesting depth 20 and reports the truncation. A `withCredentials` seen only through that diagnostic walk is recorded as unsupported and is not translated. See [`docs/d2-nested-diagnostics-design.md`](docs/d2-nested-diagnostics-design.md).
- No Jenkins runtime equivalence is claimed or tested: values computed by surrounding Groovy at Jenkins runtime are not carried into any generated workflow.
- One workflow with `workflow_dispatch` only. Sequential pipelines retain one job; supported declarative `parallel` uses multiple jobs; supported declarative `matrix` uses one `strategy.matrix` job (with omitted `max-parallel`, explicit `strategy.fail-fast`, and `strategy.job-index` temp-root isolation). No push/PR triggers are generated.
- Groovy is supported only as far as literal string forms (plus bare in-scope parameter references `$param` / `${param}` in mapped shared-library `vars/*.groovy` and reached Jenkinsfile postlude-helper `sh`/`echo` strings, which are lowered to positional script parameters passed via `argv`); any other Groovy interpolation or dynamic expression is a blocker (`PB-INTERP`).
- Unsupported parameters, triggers, approvals, and post actions require manual migration. Stage `when` conditions are migrated only in the bounded literal `environment` + `allOf`/`anyOf`/`not` subset (on sequential stages, `parallel` branches, and `matrix` inner stages); `branch`, `tag`, `changeRequest`, `expression`, `beforeAgent`/`beforeInput`/`beforeOptions`, enclosing `parallel`/`matrix` `when` (`PB-WHEN`), and cross-stage/cross-job consumers of conditional `stash` producers (`PB-STASH-CONDITIONAL`) stay blocked. Credential bindings are migrated only in the bounded literal `string` form below; every other credential form stays blocked.
- `echo` becomes `printf '%s\n'` to preserve semantics; output is identical but the command differs.
- The runner assumption (`ubuntu-latest`) is just that — an assumption. Jenkins `agent any` guarantees nothing about OS, tools, or network.
- A pipeline-level literal agent label is carried into `runs-on: [self-hosted, label]`. That is a selector mapping, not runtime equivalence: pipebridge does not claim a matching runner exists, is online, or has the same OS, tools, network, permissions, or workspace behavior. Jenkins label expressions, variables, and custom agents on coalesced sequential stages remain blocked. Supported parallel branch labels are mapped with the same literal-label rules. A label that looks like a GitHub-hosted runner (`ubuntu-latest`) is still emitted as self-hosted; edit `runs-on` deliberately if a hosted runner is intended.
- One literal `withCredentials([string(credentialsId: '…', variable: 'NAME')])` in a stage `steps` block can inject `NAME: ${{ secrets.MAPPED }}` on the bound steps only. The secret name comes only from `--credential-map`. pipebridge does not guess IDs, read secret values, invoke `gh`, or change GitHub configuration. `--secrets-ready` acknowledges that the named secrets exist; it does not verify them. Without that acknowledgement the job stays disabled (`PB-CRED-SETUP`) even when the map resolves. Unsupported credential forms stay `PB-CRED`. This is not Jenkins credential runtime equivalence.
- The implicit checkout models Jenkins' default behavior but cannot verify the migrated repository is the right source; a pipeline that never checked out source (artifact-only jobs) must have the implicit step removed by a human.
- Multi-file output replacement is staged with rollback, but is **not** crash-atomic: a process kill between the individual file renames can leave a partial set on disk. Handled failures (I/O errors) roll back byte-for-byte; if a rollback restoration itself fails, the rollback is incomplete — the original bytes remain in a recovery backup whose path is reported, and a human must restore it.
- `actionlint` runs only when installed locally; the report says so explicitly either way. Its hosted-runner catalog does not include custom self-hosted labels, so that one unknown-label message is suppressed and listed in the report when a labeled `runs-on` list was generated. Other lint failures still reject the conversion. This is not evidence that the runner exists.
- Generated workflows are **never executed** by pipebridge; "passes validation" means YAML parsing and linting only.
- Shared-library migration is strictly static and local: only explicitly declared, `--library-map`-mapped libraries are loaded; repositories are never fetched and Groovy is never executed. Annotated revisions (`@rev`) are recorded as unverified assumptions (`PB-ASSUME-LIBRARY`).
- Local stash/unstash uses Python file copying. Cross-job stash/unstash uses a validated tar.gz of explicitly selected regular files, with pinned upload/download artifact actions and one-day retention. Runner-local cleanup does not delete retained GitHub artifacts. Both modes require `python3` and `bash`. Cross-job restore preserves relative paths and sanitized permission bits, rejects symlinks/special files and unsafe destinations before writes, and replaces each file atomically. A later restore failure keeps files already restored; multi-file runtime restoration is not transactional. Upstream non-matrix `stash` -> `matrix` `unstash` fan-out and same-cell local matrix `stash`/`unstash` are supported; matrix-produced cross-job stash consumers remain blocked (`PB-STASH-AMBIGUOUS`).
- No confidence percentage: pipebridge reports facts, not vibes.

## Later phases (explicitly out of scope for this MVP)

AI-assisted migration advice, bulk repository scanning, and automatic secret migration are future work (read-only Jenkins credential metadata discovery and mapping assistance is opt-in via `discover-credentials`). This increment is intentionally focused on a correct, honest core.

## Shipped example

[`examples/python-build/`](examples/python-build/) is a small declarative pipeline (checkout, then test, then build) that converts with no blockers. Its unmodified pipebridge output is in `examples/python-build/migration/`.

GitHub Actions discovers workflows only in [`.github/workflows/`](.github/workflows/). The live test is [`.github/workflows/python-build-example.yml`](.github/workflows/python-build-example.yml): the generated workflow with `defaults.run.working-directory` set to `examples/python-build`. That adjustment, and why checkout still runs at the repository root, is documented in the example README.

The live workflow has been dispatched for real: a successful run and an intentional-failure run (failure propagation) are recorded with exact commits in [`docs/validation.md`](docs/validation.md). CI repeats the example validation on every change — unittest, example wheel/sdist build, `greet()` smoke test from the wheel, conversion with the installed package, byte-for-byte workflow comparison, structural live-workflow comparison, and field-wise report validation. We have executed the migrated workflow on GitHub Actions; we have **not** compared it against a live Jenkins run, and no runtime equivalence is claimed.

## Changelog and releases

The [v0.11.0 alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.11.0) adds the narrow opt-in `--emit-approval-workflow` flag on `inspect-approval-environment` and an inert reproducible example in [`examples/approval-workflow-emit/`](examples/approval-workflow-emit/README.md). See the [release notes](docs/release-notes-v0.11.0.md).

The [v0.10.0 alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.10.0) adds offline approval review. See the [release notes](docs/release-notes-v0.10.0.md).

The [v0.9.0 alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.9.0) adds Declarative post opt-ins. See the [release notes](docs/release-notes-v0.9.0.md).

Notable changes are documented in [`CHANGELOG.md`](CHANGELOG.md). The **v0.1.0 alpha** release is published at <https://github.com/marcelodevops/pipebridge/releases/tag/v0.1.0>; its release notes are in [`docs/release-notes-v0.1.0.md`](docs/release-notes-v0.1.0.md). The **v0.2.0 alpha** release (a bounded analysis improvement for surrounding Groovy) is published as a prerelease at <https://github.com/marcelodevops/pipebridge/releases/tag/v0.2.0>; its notes are in [`docs/release-notes-v0.2.0.md`](docs/release-notes-v0.2.0.md), and independent verification of the published artifacts is in [`docs/release-verification-v0.2.0.md`](docs/release-verification-v0.2.0.md). The **v0.2.1 alpha** release (diagnostics inside blocked scopes) is published as a prerelease at <https://github.com/marcelodevops/pipebridge/releases/tag/v0.2.1>; its notes are in [`docs/release-notes-v0.2.1.md`](docs/release-notes-v0.2.1.md), and independent verification of the published artifacts is in [`docs/release-verification-v0.2.1.md`](docs/release-verification-v0.2.1.md). The **v0.3.0 alpha** release (pipeline-level literal agent labels) is published as a prerelease at <https://github.com/marcelodevops/pipebridge/releases/tag/v0.3.0>; its notes are in [`docs/release-notes-v0.3.0.md`](docs/release-notes-v0.3.0.md), and independent verification of the published artifacts is in [`docs/release-verification-v0.3.0.md`](docs/release-verification-v0.3.0.md). **v0.4.0** (bounded literal `string` credential bindings) is documented in [`docs/release-notes-v0.4.0.md`](docs/release-notes-v0.4.0.md). **v0.5.0** (bounded local shared-library migration, script emission, library `withCredentials`, and bounded local/cross-job `stash`/`unstash`) is documented in [`docs/release-notes-v0.5.0.md`](docs/release-notes-v0.5.0.md) and [`docs/shared-library-live-validation.md`](docs/shared-library-live-validation.md). **v0.6.0** (Jenkinsfile postlude helpers, declarative `parallel` execution graph, cross-job `stash`/`unstash` archives, and read-only Jenkins credential discovery) is published as a prerelease at <https://github.com/marcelodevops/pipebridge/releases/tag/v0.6.0>; its notes are in [`docs/release-notes-v0.6.0.md`](docs/release-notes-v0.6.0.md), post-publication verification is in [`docs/release-verification-v0.6.0.md`](docs/release-verification-v0.6.0.md), and disposable Jenkins `2.541.3-lts-jdk17` live validation evidence is in [`docs/jenkins-credential-discovery-live-validation.md`](docs/jenkins-credential-discovery-live-validation.md). (`v0.4.0` and `v0.5.0` were unpublished preparation milestones superseded by `v0.6.0`.) **v0.7.0** (declarative `matrix` milestone) is published as a prerelease at <https://github.com/marcelodevops/pipebridge/releases/tag/v0.7.0>; its notes are in [`docs/release-notes-v0.7.0.md`](docs/release-notes-v0.7.0.md), post-publication verification is in [`docs/release-verification-v0.7.0.md`](docs/release-verification-v0.7.0.md), and live GitHub Actions runtime validation evidence is in [`docs/matrix-live-validation-results.md`](docs/matrix-live-validation-results.md).

## Development

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
pytest
```

Tests cover source positions and nested blocks, comments/braces inside strings, all string forms, shell variable preservation, environment scope, shared workspace across sequential stages, unknown syntax, unsupported enclosing blocks, GitHub expression injection through source literals (including executing generated commands under `bash` to verify literal preservation), implicit source checkout, required-structure validation and exit codes, staged writes under injected failures (commit-time rollback including failed restorations that preserve recovery backups, and partial staging/backup writes), and overwrite protection. `actionlint` (optional) is exercised on generated workflows when present, with dedicated tests for absent, failing, and unexecutable states; the suite passes without it (those tests skip honestly).

CI (`.github/workflows/ci.yml`) runs the suite on Python 3.10 (the declared minimum) and 3.13, lints the repository's workflows with a checksum-verified pinned actionlint, builds the package, and smoke-tests the installed CLI outside the source directory — using minimal permissions and full-SHA action pins.

## License

MIT — see [LICENSE](LICENSE).
