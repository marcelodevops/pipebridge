# Bounded Declarative tools translation

Status: **bounded opt-in implementation**. Unsupported tools remain `PB-TOOLS`.
Slice 1 implements only the standalone [local tool-map loader](../src/pipebridge/toolmap.py)
and [no-tools compatibility baselines](../tests/baselines/tools-slice1/README.md).
Slice 2 adds bounded tools-section parsing and persistent **internal, blocked**
source inventory. Slice 3 adds the standalone [static resolver](../src/pipebridge/toolresolver.py)
for exact mapping and conservative M1 eligibility checks. Slice 4 adds local CLI/map
integration, tools-only reports, retained collision evidence, and a pinned disabled
adapter with fixed verifiers. **Without explicit opt-in, tools conversion exits 2 and every job
has literal `if: false`.** Slice 5 completed bounded hosted-runtime probes in
[PR #74](https://github.com/marcelodevops/pipebridge/pull/74). See the
[enablement review](tools-enablement-review.md) for verified evidence and remaining
product-enablement gates. The opt-in candidate preserves the disabled default and limits enablement to the reviewed scope. The graph inheritance extension repeats the pipeline JDK setup in every hosted job and matrix cell only with an explicit satisfied workspace contract; stage-local declarations and tools/when remain blocked.
Reviewed 2026-12-07 against `origin/main` at
`a938daec5a6e41ab5e23ce3fd5ce15bfc0934a32` (v0.7.0 source).
This design specializes the [remaining blocker roadmap](remaining-blocker-roadmap.md#4-tools-resolve-installation-intent-explicitly).
It does not authorize implementation or assert Jenkins runtime equivalence.
All examples are synthetic. The [fixture manifest](tools-translation/cases.json)
and [example guide](tools-translation/README.md) specify future expectations,
not current passing behavior. No Jenkins installation configuration is fetched.

## 1. Recommendation and evidence boundary

**First milestone (M1): one literal pipeline-level JDK declaration, explicit map,
Temurin JDK, complete patch/build version, hosted Linux x64, existing sequential
single-job pipelines only.** No stage-level tools, overrides, extra tool types,
parallel/matrix tools, self-hosted tools, containers, or guessed installations.
Keep every unsupported case disabled. A map resolves operator intent; it does
not prove the installation exists or matches Jenkins.

This is useful for Java projects already using a checked-in build wrapper or
plain `java`/`javac`. Do not rewrite `mvn` to `./mvnw`, `gradle` to `./gradlew`, or
infer a wrapper/version from source files. A wrapper is a project's existing
behavior; its compatibility with the selected JDK is not established here.

| Candidate | Proposed treatment | Reason |
| --- | --- | --- |
| `jdk 'Corporate Java'` | M1, subject to all gates below | Official setup-java adapter has explicit version/distribution inputs |
| `maven 'Maven Production'` | Later adapter; M1 blocker | setup-java's Maven cache/auth/toolchains do not install a selected Maven version; never rely on the runner's ambient Maven |
| `gradle 'Gradle Production'` | Later adapter; M1 blocker | Official setup-gradle exists but includes caching, init/configuration and post-job behavior requiring a separate audit |
| Stage/branch/matrix tools | Later scope milestone; M1 blocker | Environment scope differs from a setup action's job lifetime |
| Other plugin tool types or scripted `tool(...)` | Blocker | No adapter or dynamic evaluation |

Three scope strategies were considered: job-wide setup for pipeline tools
(recommended M1); separate jobs for stage tools (explicit workspace/runner and
scheduling changes); step-local environment activation/restoration (must account
for every exported variable, PATH entry, uses step and persistent file). The last
two need more evidence. M1 blocks them instead of pretending cleanup is scope.

## 2. Verified facts versus proposals

### Repository facts at the baseline

- [parser.py](../src/pipebridge/parser.py) blocks `tools` at pipeline, stage,
  parallel branch, matrix directive/inner stage and diagnostic boundaries. Bodies
  are opaque; no tool declaration model or tool-map CLI exists.
- [model.py](../src/pipebridge/model.py) `build_job_graph` retains a single job for
  sequential pipelines; contiguous sequential segments are coalesced around
  parallel/matrix nodes. Parallel branches get distinct jobs; matrix inner
  stages execute in the same job per surviving cell. Existing matrix support
  must be preserved.
- [workflow.py](../src/pipebridge/workflow.py) has legacy and graph renderers,
  implicit checkout per job, source stage env on owned steps, credential env on
  bound steps, expanded helper scripts and artifact side steps. Any blocker
  disables all generated jobs. There is no tools setup layer.
- [cli.py](../src/pipebridge/cli.py) loads explicit credential/library/workspace
  files and protects them against output overwrite. [librarymap.py](../src/pipebridge/librarymap.py)
  and [workspace.py](../src/pipebridge/workspace.py) provide strict JSON and
  duplicate-member patterns. [reporting.py](../src/pipebridge/reporting.py) adds
  a timestamp; byte comparisons must freeze that clock and source/output paths.
- [validation.py](../src/pipebridge/validation.py) distinguishes YAML, optional
  actionlint, and runtime not performed. No map may change that honesty contract.

### Official documentation/source verified during this planning pass

- Jenkins supports Declarative `jdk`, `maven`, `gradle` in pipeline/stage `tools`;
  names refer to configured installations. Tools affect PATH; `agent none`
  ignores the directive. These statements do not identify an alias's version
  or controller-specific installation behavior. [J1, J2]
- setup-java exposes version, distribution, package and architecture selection.
  Its adapter exports JAVA_HOME, adds its bin to PATH and exports a
  version/architecture JAVA_HOME variable. GitHub environment-file writes affect
  subsequent steps in a job. Step boundaries do not restore Jenkins scope.
  [A1, A2, G1]
- At the candidate immutable setup-java revision, authentication settings and
  Maven toolchains are configured even for JDK installation. `overwrite-settings:
  false` preserves an existing settings file but still creates a missing one;
  `settings-path` redirects both settings and toolchains at the pinned revision,
  as verified on hosted runners in live run 48187226358. `show-download-progress:
  true` avoids the default Maven progress suppression; `problem-matcher: false`
  avoids added matcher annotations. These are observable extra effects, not
  Jenkins equivalence. [A1, A3, A4]
- That action uses Node 24, with documented self-hosted runner minimum 2.327.1.
  A label does not attest OS, architecture, runner software, network access or
  a clean home/tool cache. Hosted jobs normally receive fresh VMs; self-hosted
  machines can retain files between jobs. [A5, G2, G3]
- Official Gradle setup can select a version, defaults to wrapper-oriented
  behavior, and has caching/configuration effects. Maven installation is not
  provided by setup-java's `cache: maven`. [A1, A6]
- Full commit SHA pins protect action identity; they do not pin mutable runner
  images, vendor metadata, a downloaded JDK's bytes or build dependencies. [G4]

No Jenkins instance or generated tools workflow was executed. Pin verification
was a read-only GitHub ref lookup: `actions/setup-java` tag `v6.0.0` resolved to
commit `dd06d9cba3e5552c54d9f8ea23572deb30010f7c`. Immutable source was inspected;
this is a **candidate**, not an enabled or runtime-certified adapter. Moving
upstream documentation may describe later changes; immutable source governs.

## 3. Proposed input grammar and map

M1 accepts one pipeline `tools { jdk <string> }` with an ordinary single-quoted
or noninterpolated double-quoted literal. Decode with existing Groovy string
rules and retain declaration/name spans. No empty block/name, expressions,
interpolation, variable references, method calls, concatenation, closures,
multiple tools sections or duplicate types. No traversal into opaque code to
find a declaration. Future inventory diagnostics must not enable blocked scopes.

The exact pair `(tool type, decoded installation name)` is the lookup key.
Case-sensitive, no trimming, substring matching, Unicode normalization or
version extraction. Even `jdk '21.0.5+11'` needs an explicit matching entry.
Installation names are opaque labels, not versions. Duplicate declarations are
blocked even if their aliases or mappings are identical; no last-wins policy.
Pipeline/stage shadowing is deferred rather than resolved by a guessed order.

Proposed new option for both commands: `--tool-map <local-json-file>`.
Slice 4 implements this option. Omission retains the tools blocker. No
Jenkins credentials, discovery command or network lookup is involved.

[jdk.json](tools-translation/maps/jdk.json) is the canonical example:

```json
{
  "schema_version": 1,
  "runner_contract": {
    "runs_on": "ubuntu-latest",
    "os": "linux",
    "architecture": "x64",
    "installation": "setup-action-download",
    "acknowledged": true
  },
  "tools": [{
    "type": "jdk",
    "installation": "Corporate Java",
    "adapter": "setup-java-temurin-jdk",
    "version": "21.0.5+11",
    "distribution": "temurin",
    "package": "jdk",
    "architecture": "x64",
    "maven_configuration": "accept-generated-toolchain-and-isolated-settings"
  }]
}
```

The historical version illustrates precision, not present-day support,
availability or a recommended security baseline. The operator chooses it;
Pipebridge must never fill a missing version/vendor/installation strategy.

Proposed strict schema, all shown fields required, no additional keys:

| Field | Bound/validation |
| --- | --- |
| File | Local regular file; UTF-8 JSON object, maximum 64 KiB read with limit + 1; maximum JSON nesting depth 8; bounded decode errors, no tracebacks |
| `schema_version` | Integer 1, excluding boolean |
| `runner_contract` | Exactly the five fields above; M1 enum values shown; `acknowledged` boolean. False is valid structure but a blocker |
| `tools` | Array of 1..32 entries; at most one entry per exact `(type, installation)` pair; M1 can consume only one declaration |
| `type`, `adapter`, `distribution`, `package`, `architecture` | M1 fixed enums `jdk`, `setup-java-temurin-jdk`, `temurin`, `jdk`, `x64`, respectively; reject incompatible pairs |
| `installation` | 1..128 Unicode code points; no control characters, DEL, or `${{`; preserve bytes after JSON/Groovy decoding; compare exactly |
| `version` | At most 32 ASCII chars; M1 full-match `(?:17|21)\.0\.[0-9]{1,3}\+[0-9]{1,3}`; no spaces/newlines, aliases, ranges, wildcards or multiple versions; syntax alone does not prove existence |
| `maven_configuration` | Only the exact enum above; expresses acknowledgement of generated toolchains and isolated authentication settings, not Maven installation |

Reject duplicate JSON members at every depth before dictionary construction,
invalid JSON/types, nonfinite numbers, unrecognized schema versions, unsupported
enums, unexpected fields and oversized input. Catch decoder recursion limits
as malformed map errors; never traverse or execute a value. Validate all entries,
including unused ones. List unused valid entries informationally for tools
inputs; an entirely unused map does not change no-tools output bytes. Malformed
explicit maps fail early even for no-tools inputs, as other explicit inputs do.

No arbitrary `uses`, SHA, YAML, `with`, `env`, `run`, commands, paths, installer
URLs, credentials or secret references are permitted. Adapter enums select
code-owned reviewed templates and pins. The runner contract **asserts** the
existing emitted `runs-on`; it cannot change it. A mismatch blocks rather than
selecting another runner. `ubuntu-latest` is the existing explicit assumption,
not a pinned image. Runtime OS/architecture checks must fail if it drifts outside
Linux x64. Changing runner selection belongs to a separate explicit design.

### Slice 2 internal inventory contract (implemented, not reporting)

`ParseResult.tool_inventory` and `AnalysisResult.tool_inventory` reference the
same `ToolInventory` object. Its source-ordered `sections` and `entries` lists
live outside `Stage.steps`, so clearing a stage, parallel/matrix graph, or whole
pipeline does not erase evidence. No inventory is serialized yet; existing
report fields remain unchanged. Source paths are the supplied path verbatim
(or `None`), not a controller lookup or normalized filesystem identity.

- `ToolSection`: tools-keyword `span`, `source_path`, `scope`, ordered `owners`,
  and `issues`. Empty, duplicate, missing-block and unterminated sections remain
  visible even when there is no declaration to record.
- `ToolDeclaration`: exact identifier spelling `tool_type` (or `None` for an
  unsupported statement), decoded `installation` (or `None` when not a complete
  ordinary literal argument), declaration `span`, opening-quote `name_span`
  where available, `section_span`, `source_path`, `scope`, `owners`, `syntax`,
  `issues`, and invariant `status="blocked"`. All spans are existing one-based
  `Span(line, col)` starts. A dynamic alias or literal prefix of a concatenation
  is never presented as a resolved installation name. Empty literal names are
  retained as `""` with `empty_name`.
- Each `ToolOwner` contains the exact decoded stage `name`, stage-header `span`,
  and scope kind. The full outer-to-inner tuple, plus source path, distinguishes
  repeated names and stages sharing a line. Diagnostic stages need not exist
  in the executable `Stage` model to have a source owner identity.
- Scopes are `pipeline`, `stage`, `parallel-branch`, `matrix-inner`, diagnostic
  `nested-stage`, and direct container `parallel` / `matrix`. A tools directive
  on an enclosing fan-out stage still has scope `stage`; it is not silently
  inherited by branches or cells. No overrides, effective toolsets, job/cell
  assignment or map eligibility are computed.
- `syntax="literal"` means exactly one ordinary single/double string was
  decoded, not that Jenkins accepts or Pipebridge translates the declaration.
  `issues` are internal classification strings: `unsupported_scope`,
  `unsupported_type`, `duplicate_section`, `duplicate_type`, `empty_name`,
  `missing_name`, `interpolation`, `unsupported_argument`, `unsupported_string`,
  and `trailing_tokens`. Section issues additionally include `empty_section`,
  `missing_block` and `unterminated_section`. Later duplicates are flagged and
  **all** records remain blocked; there is no winning declaration.

The existing `Span` model and tool-map field vocabulary are reused. A source
record deliberately does not reuse `ToolEntry`: that record requires a valid
JDK target version/adapter, while this inventory must retain Maven, Gradle,
unknown tool types, malformed arguments and unresolved aliases without inventing
those fields. No tool-map loader is invoked during parsing/analysis.

Extraction runs only at recognized Declarative section boundaries in normal
and bounded diagnostic traversal. Unknown argument closures/lists/calls are
skipped, never interpreted as nested declarations. Script bodies, arbitrary
Groovy, shared-library/postlude bodies, `when` expressions and unrelated
closures remain opaque. Existing diagnostic depth limits still apply; opaque
argument skipping uses iterative delimiter tracking without Groovy evaluation.
Newlines/semicolons separate declarations, and trailing tokens invalidate the
whole argument. Unclosed non-braced arguments can recover at a statement break;
a clearly recognized sibling section can end an unterminated tools block.
Enclosing closing braces are left to their owner. Irrecoverable structures and
lexer failures are not repaired or exposed as a successful partial conversion.

Intentional diagnostic changes for tools inputs: ordinary interpolated aliases
now additionally produce `PB-INTERP` at the interpolation position; an
unterminated tools section produces `PB-SYNTAX` at its header. Direct tools in
parallel/matrix containers now produce `PB-TOOLS` and allow bounded collection
of later stage evidence instead of stopping at a generic unexpected-section
finding. Unsupported argument details otherwise remain internal; no new finding
codes or report fields are introduced. Recoverable tools errors remain blocked
analysis (exit 2); existing lexer/required-structure errors still exit 1. Every
generated job stays disabled. Slice 1 no-tools output baselines are unchanged.

### Slice 3 static resolver contract (implemented, Python API only)

`resolve_tools(analysis, tool_map)` consumes the existing `AnalysisResult` and
already loaded `ToolMap` (or `None`). It does not read source/map files, reparse
Groovy, inspect shell text, modify findings/inventories or run any subprocess,
network request, version probe or installation. Source declarations remain
immutable and `status="blocked"`; separate frozen result records carry mapping
and eligibility evidence. Slice 4 attaches its separate result as `AnalysisResult.tool_resolution` for tools inputs only.

- `ToolResolution.entries` preserves declaration order. Each `ResolvedTool`
  retains the original declaration with spans/qualified owners, the exact
  matched `requested: ToolEntry` or `None`, original array `entry_pointer`,
  primary `status`, all `issues`, and `runtime_verification="not_performed"`.
  Requested version/distribution/package/architecture/adapter and the Maven
  acknowledgement come directly from the validated entry; no aliases are
  normalized and no values are substituted. The M1 version syntax check is
  shared with the loader. Unavailable but structurally valid exact versions
  remain requests, with availability explicitly unverified.
- Statuses distinguish `mapped`, `missing_mapping`, `unsupported_declaration`,
  `unsupported_scope`, `unsupported_runner`, `unacknowledged_contract`, and
  `environment_collision`. They and the associated reason strings are internal
  API classifications, **not new finding codes**. Local declaration/scope or
  missing-map issues precede shared eligibility issues in an entry's primary
  status; the complete issue tuple retains every observed rejection reason.
  A non-null request records an exact lookup even if later eligibility fails.
- Static eligibility requires exactly one valid literal pipeline JDK section
  and declaration, the fixed Temurin/JDK adapter and complete patch/build,
  acknowledged Linux x64 `ubuntu-latest` download contract and accepted Maven
  side effects. The source and graph must use the legacy sequential path with
  one sequential job and no dependencies. A one-job parallel graph, diagnostic
  parallel/matrix source, stage agents/overrides, self-hosted/container/none
  agents and tools/when combinations remain ineligible. A job count alone
  cannot establish eligibility. All mappings, including unused Python-created
  target entries, are checked for the fixed target/acknowledgement contract.
- `collisions` contains only retained environment/credential/axis names and
  provenance, never environment/secret values. Reserved-name matching is
  case-insensitive, including `JAVA_HOME_*`. Pipeline/stage environments,
  retained matrix stages, and every persistent credential variable
  are inspected regardless of clearing/resolution status. Credential records
  retain binding ID, helper/library call chain, source span/path, raw stage
  label and qualified owner path where the existing model can identify it.
  Empty credential owners mean unknown ownership, not pipeline scope.
- `unused_mappings` lists valid unreferenced entries in exact identity order,
  with their original JSON array pointers; it is informational. A literal
  reference counts as referenced even if its contract is unacknowledged or its
  source scope is unsupported. This does not mean it was translated or run.
- The loader now retains the supplied map path, SHA-256 of the bounded **raw
  file bytes**, and pointers before sorting entries. These are internal
  `ToolMap` fields, not extra accepted JSON members. `map_metadata` copies this
  provenance, schema and runner contract without rereading the file. Paths,
  hashes and pointers can be `None` for Python-created maps; no provenance is
  fabricated. Callers must supply the original validated map, not represent
  mutable caller changes as verified file contents.
- `source_sha256` and the ordered `source_blockers` preserve source provenance
  and **all** original blockers, including PB-TOOLS and unrelated credentials,
  helpers, workspace and conditions. A valid tool mapping plus an unrelated
  source blocker may pass tools-only eligibility; it still cannot convert.
  `static_eligible` is only a tools-specific decision, and `conversion_enabled`
  is invariant `False`. Reports and workflow emission remain unchanged.

**Shared-analysis dependency, deliberately not patched in this slice:**
Diagnostic stage traversal currently discards environment variables and does
not expand helper bodies. Some rejected credential headers also discard their
variable names. Their absence is not collision-free evidence. The resolver
returns `incomplete_analysis` when retained stages lack normal closing spans,
library calls/operations are unresolved, credential variables are unknown, or
existing unsupported credential/environment-value findings signal missing
scope evidence. Known collisions are still returned alongside this gate.

For example, a root tools section encountered after normally parsed stages can
have complete retained analysis, while early pipeline tools can trigger
incomplete diagnostic-only stage records. This is an analysis persistence
limitation, not a Jenkins source-order rule; no source rewriting or reordering
is performed or recommended. A later shared slice must retain stage environment
scopes, rejected credential variable provenance and bounded helper analysis
through clearing before those cases can qualify. This slice does not alter
parser.py, workflow.py, stash.py, credentials.py, wheneval.py or when tests to
fill that gap. Opaque source stays opaque and existing blockers stay active.

### Slice 4 CLI, reports and disabled adapter contract

Both `analyze` and `convert` accept `--tool-map`. The strict loader validates every
explicit map before output creation or replacement, even without tools. Convert
protects the map and other explicit local inputs against resolved output aliases.
No-tools workflows, scripts, reports, findings and CLI exits remain byte-identical
with or without a valid unused map; no empty tools report section is added.

`AnalysisResult.tool_resolution` retains a separate static result for tools inputs.
Reports add `tools` with source sections/declarations, exact decoded names and
qualified owners/spans; source/map hashes and original JSON entry pointers;
requested targets, action SHA/tag, issues, collision names/provenance and unused
valid mappings. Acknowledgements are operator assertions. Runtime verification is
`not_performed`, conversion is disabled, and actual download availability is not
inferred. Markdown escapes source values independently of lossless JSON encoding.
Source aliases are never embedded in adapter commands or action expressions.

Tools findings no longer clear executable steps solely because a tools section
was encountered. This permits ordinary bounded stage/environment/helper analysis
regardless of section order, without removing PB-TOOLS or other blockers. Names
are captured separately at recognized environment/header boundaries before stage
clearing; rejected known literal credential headers retain names without becoming
valid credential bindings. Qualified owners distinguish repeated same-line stages.
Diagnostic traversal remains explicitly incomplete and cannot yield an eligible
adapter. Unknown bodies remain opaque. Source blockers and tools eligibility
remain separate; passing static mapping never authorizes conversion.

Eligible M1 drafts add implicit checkout, runner verification, full-SHA setup-java,
JDK verification, then existing explicit checkouts and consumers in source order.
The code-owned verifier is emitted as `scripts/pipebridge_tools.py`; it joins the
same containment, overwrite refusal/force, protected-input and transactional
rollback handling as other generated scripts. Unsupported candidates emit neither
setup nor a plausible replacement. No credential binding is attached to setup or
verifier steps. Paths travel through quoted environment transport; GitHub
expression syntax in an output directory is escaped before YAML emission.

The disabled adapter requests the pinned Temurin catalog spelling (canonical
patch/build followed by literal `.0.LTS` for JDK 21, canonical version for JDK 17). The verifier accepts only the exact
canonical request or that exact catalog spelling, not another build or suffix.
It canonicalizes setup path/JAVA_HOME and requires PATH's actual `java` and `javac`
to resolve inside that same JDK. Java properties must identify exact
`java.runtime.version`, `java.vendor = Eclipse Adoptium`, `os.arch = amd64` and
matching `java.home`. `javac -version` and release `JAVA_VERSION` must match the
patch; release `JAVA_RUNTIME_VERSION` must retain the exact build. Runtime metadata normalization removes one exact trailing `-LTS`;
action-output acceptance is limited to the two exact representations above,
never aliases, whitespace or other suffixes.
Missing metadata or executable/process failure fails closed before consumers.
Fake JDK tests establish verifier behavior only, not real upstream/release behavior.

The reviewed pin exposes the fixed download/signature/cache/settings inputs and
uses exact build comparison for full semver requests. Its Temurin source throws
for unavailable versions, missing required signature URLs and signature failures.
This is static source evidence, not proof of the bundled action's behavior in a
disposable run. Checksum metadata omissions, strict download verification, GPG
failure handling, actual settings/toolchain effects and unavailable-release
behavior still require the Slice 5 runtime evidence and explicit review. A pin
identifies action code, not downloaded archive bytes. No fallback, force or
acknowledgement flag bypasses PB-TOOLS; tools/when remains ineligible.

## 4. Proposed adapter and activation order

The code-owned candidate uses `actions/setup-java` at the verified SHA above,
commented `v6.0.0`. Version/distribution/package/architecture come from the
validated entry, never the installation name. Fixed settings:

- `check-latest: false`, `set-default: true`, `force-download: true`,
  `verify-signature: true`. No tool-cache fallback may silently pick a different
  version/build or bypass the declared verification behavior.
- No dependency `cache` input; `cache-jdk: false`, no GPG key, custom signing key,
  custom repository, credentials, Maven server input, or custom token injection.
- `overwrite-settings: false`, `settings-path` a code-owned unique runner-temp
  directory; `show-download-progress: true`, `problem-matcher: false`.
- Toolchain generation remains disclosed and explicitly accepted by the map.
  Live hosted-runner evidence confirms both files are created under settings-path,
  leaving the default Maven home files unchanged.
  Fresh hosted jobs only in M1; no persistent self-hosted home mutation allowed.

Signature/checksum failure must fail before consumers. Inspected base-installer
code can skip checksum verification when authoritative metadata is absent;
therefore a full-SHA action pin must not be reported as archive digest proof.
The Temurin verification/failure path is an enablement gate: demonstrate that
the selected strict signature policy cannot silently downgrade. If that cannot
be proven at this pin, keep tools blocked and revise the adapter design first.
No conversion-time downloads or runtime probes occur.

Proposed job order: existing implicit checkout; fixed runner-contract check;
JDK setup; fixed runtime version/vendor/package/PATH verification; translated
stage steps. Preserve every explicit checkout in its original relative order.
Report that setup follows the existing implicit checkout and precedes stage
bodies; no claim about complete Jenkins initialization ordering. Checkout is
independent of Java in this subset. No setup reads version files from checkout.

The fixed verifier must use the setup output path with safe argv/environment
transport, validate its shape, verify `java` and `javac` resolve under that JDK,
and compare canonical runtime version including build, Java vendor and
architecture against the requested contract. Any action-output normalization
(e.g. `+` versus action semver output) needs explicit tested normalization;
never strip build metadata or accept a major-only match. It runs before any
user/helper command, has no continue-on-error, and emits actual runtime evidence
only in workflow logs. The offline report records **requested, runtime
unverified**, not "installed". Do not persist synthetic live success in reports.

M1 rejects source env, credential variables (including expanded libraries and
postlude helpers), or matrix axes colliding case-insensitively with `PATH`,
`JAVA_HOME`, any `JAVA_HOME_*`, `HOME`, `MAVEN_ARGS`, `M2_HOME`, `MAVEN_HOME`,
`RUNNER_TEMP` or `RUNNER_TOOL_CACHE`. This conservative list avoids inventing
precedence or redirecting action file writes. No tool secrets on setup/verifier
steps. Arbitrary shell text can change environment files or invoke a different
binary; Pipebridge does not statically prove arbitrary user scripts preserve
the activation, and must disclose that limit.

## 5. Scope and runners

| Execution shape | M1 | Required later behavior/evidence |
| --- | --- | --- |
| Sequential single job, pipeline JDK | Candidate | Setup once; all sequential stages/helpers see selected JDK; workspace stays shared |
| Stage JDK in coalesced job | Block | Never hoist it job-wide or leave PATH/JAVA_HOME changed for later stages |
| Pipeline JDK plus stage override | Block | Verify effective stack, activation and exact restoration including unset-versus-empty |
| Parallel jobs with pipeline JDK | Block tools combination | Repeat setup and verification in each independent branch and every sequential segment job; preserve existing needs/workspace contract |
| Matrix with pipeline JDK | Block tools combination | Setup/verify per surviving cell, not once in a predecessor; inner stages share that cell's environment; preserve excludes, fail-fast and caps |
| Matrix inner-stage tools or axis-selected aliases | Block | Scoped activation and finite coordinate mappings need their own design; no interpolation |
| Self-hosted, labeled branch/matrix agents | Block tools combination | Explicit OS/arch/runner-version/network/writable-cache/home/isolation contract plus runtime checks; labels alone prove none of these |
| Container/custom agent or `agent none` | Block | No silent installation into host/container, ignored-directive activation or invented runner |

**Stage scope alternatives:** A separate job supplies an environment boundary
on a fresh hosted runner, but also changes workspace continuity, scheduling and
failure/skip behavior. It requires an explicit job/workspace contract and
transfers, and must never be introduced solely as an invisible tools fix.
Self-hosted jobs are not guaranteed fresh machines, so job splitting alone does
not contain home-file or tool-cache effects there.

Step-local env could activate a captured tool path only on owned steps, but
setup-java still exports versioned env and writes Maven files. `set-default:
false` alone is insufficient. A later adapter must inventory every side effect,
cover uses steps and action post hooks, preserve PATH ordering, model unset and
empty variables, and verify later unscoped stages after success/failure/skip.
A shell `export` cannot reset the runner's subsequent-step environment. Merely
resetting JAVA_HOME or deleting a file in an always step is not scope proof;
cancellation/runner loss also limits cleanup. No such mechanism is proposed as
safe in M1, even if the stage is last or repeats the pipeline alias.

## 6. Existing feature interactions and coordination

- **Checkout:** Keep implicit checkout and every explicit checkout; no deduping,
  version-file inference or moving setup based on inferred Java usage. Expanded
  scripts remain committed with workflow output. Tool-map input joins protected
  inputs for overwrite/symlink checks and staged rollback.
- **Credentials:** Existing credential mapping, inventory, `--secrets-ready`,
  unsupported forms and blockers remain independent. Ordinary TOKEN bindings
  reach only their owned body steps; never setup, verification or unrelated
  helpers. Do not reuse Jenkins credentials for vendor downloads or Maven auth.
- **Shared libraries/postlude:** Already-supported calls inherit the pipeline
  JDK at the calling step. Keep source/call-chain provenance and all existing
  library/helper blockers; do not parse tools out of library Groovy. Test both
  helper expansion routes and bound credentials, including collisions discovered
  only after expansion. Stash helpers still require bash/python independently.
- **Stash/artifacts:** No hidden job split or tool files in stash/cache. Existing
  artifact/cleanup ordering remains; tools cannot clear workspace blockers.
- **Planned conditions:** Agy owns when implementation, its design/fixtures/tests
  and shared findings. This PR edits none of those. Current `PB-WHEN` remains
  independent. Until integration tests resolve visibility/order, any input
  combining tools and when stays disabled. Agy must decide whether a condition
  may observe tool-owned runtime values and when evaluation occurs. Pipeline
  setup must not be moved behind the first stage condition, and skipped stages
  must not become accidental tool initialization/cleanup gates. Later stage
  tools need evaluator/setup/body ownership across all expanded steps, without
  giving the evaluator bound credentials. Coordinate via this document; do not
  silently change Agy's condition semantics.

## 7. Failures, provenance and offline behavior

Proposed error classification (not new registry entries in this PR):

| Case | Proposed result |
| --- | --- |
| Missing map/alias, unsupported type/scope/runner, duplicate/conflicting declaration, unacknowledged runner contract, env collision | `PB-TOOLS` blocker with reason, declaration span and next action; exit 2, all jobs disabled |
| Interpolated/dynamic alias | Existing interpolation/syntax diagnostics plus tools blocker as appropriate; no evaluation or fallback |
| Invalid/unreadable map, duplicate JSON key/pair, unknown key/schema/adapter, range/version grammar error, size/depth overflow | Input error exit 1 before any replacement; existing outputs preserved |
| Missing declaration argument, unterminated string/block or irrecoverable grammar | Malformed input exit 1; no runnable output or partial replacement; exact line/column |
| Exact-shaped version with no artifact | Offline resolution is runtime-unverified; setup fails at execution, consumers never run; no version/vendor/runner fallback |
| Runtime checksum/signature/network/OS/arch/version/vendor/path mismatch | Fail setup/verifier before consumers, preserving failure; no continue-on-error |
| Valid map resolves tools but another blocker exists | Keep graph-wide disabling and the unrelated finding; no runnable partial success |

Empty/duplicate sections and unsupported argument shapes can be structurally
readable yet ineligible; keep an explicit blocker rather than assigning Jenkins
validity or claiming they execute correctly. Current opaque parser behavior may
classify malformed tools as PB-TOOLS; this is a proposed parser improvement,
not a verified current result.

Proposed append-only tool inventory for tools inputs: declaration source/hash,
line/column, qualified stage path and scope, exact type/alias, map path/hash and
entry JSON pointer, requested version/distribution/package/arch, adapter ID,
code-owned action SHA/tag, target job IDs/cell coordinates, status/reason,
runner/setup acknowledgements and disclosed side effects. Inventory survives
blocked stages and helper expansion, like credential inventory. Deduplicate
findings by source identity without erasing distinct declarations. Markdown
must make unresolved entries and manual next actions visible. Escape names in
reports/YAML/comments; never embed untrusted text as commands/expressions.
Record no secret values, controller metadata or environment contents.

`analyze` reads local source and explicitly supplied maps only, writes nothing;
`convert` emits deterministic workflow/scripts/reports and optionally invokes
existing local actionlint. Neither contacts Jenkins, vendor APIs or GitHub,
installs a tool, executes source, or probes a version. No new network validator
is allowed. Report map validity and static mapping separately from runner,
archive, vendor availability and runtime checks. Missing availability cannot be
honestly diagnosed as a conversion-time blocker without external evidence.
An exact mapping can be a future runnable candidate while availability remains
unverified; this uncertainty and the fail-before-consumers requirement must be
visible. Operator acknowledgement is not runtime validation.

**No-tools compatibility:** With no tools and no new option, preserve workflow,
script and report bytes (with existing timestamp frozen), findings/order,
validation, CLI exits, graph IDs, credentials/libraries and transactional writes.
Do not add empty tools fields or assumptions. A valid but unused map must also
leave those bytes unchanged; a malformed explicitly supplied map remains an
input error. Existing unsupported tools with no map stay blocked.

## 8. Acceptance criteria and bounded implementation sequence

These are future gates, not tests added by this planning PR. Each slice needs
focused tests before its production change; no slice independently clears
PB-TOOLS or enables runnable output.

1. **Capture baseline and strict local map loader.** Freeze time and paths and
   capture byte goldens for existing no-tools sequential, parallel, matrix,
   credentials, library/postlude, stash and blocked cases. Test every map field,
   required/extra keys, booleans-as-integers, duplicate members/pairs, invalid
   UTF-8, 64 KiB boundary, depth overflow, invalid JSON/NaN, expressions and
   command fields. Verify no process/network/tool installation from loader.
2. **Bounded declaration inventory.** Test single/double literals, exact decoded
   aliases (including spaces, Unicode, case and version-looking aliases),
   positions, empty/missing/dynamic arguments, duplicate types/sections,
   recovery, opaque boundaries and blocked-stage inventory survival. No emitter
   support yet; old tools blockers remain. Do not modify when traversal.
3. **Resolution and eligibility.** Test exact mapping without alias guessing,
   required settings/runner acknowledgements, unsupported Maven/Gradle/other
   types, stage scopes/overrides, parallel/matrix/self-hosted/container blockers,
   all env/credential collisions before and after helper expansion, and graph
   disabling for any unresolved case. No fallback for unavailable targets.
4. **Disabled adapter output and static checks.** Emit reviewed full-SHA setup
   and fixed verifiers only behind existing disabled-draft policy. Test exact
   inputs/order, safe strings/argv, checkout preservation, helper caller env,
   credential confinement, cleanup/artifact ownership, map-input protection,
   actionlint, reports/provenance and failure injection/rollback. Use fake tool
   processes and downloads to test mismatch/unavailable/signature failure paths
   without provisioning the developer host. Build wheel/sdist and smoke-test
   fresh installs outside the source directory using the repository CI pattern.
5. **Required disposable runtime evidence, then explicit enablement review.**
   Before runnable M1 output, independently authorized CI probes must verify
   actual java/javac version+build, vendor, architecture, JAVA_HOME and PATH in
   both sequential stages and expanded library/postlude helpers. Check Maven
   settings isolation and accepted toolchain writes, no hidden cache/auth/GPG
   effects, signature failure, unavailable release/network failure and fail-before-
   consumers. Demonstrate same-job workspace continuity and no credential leak.
   Fake verifier tests alone are insufficient. Compare a disposable Jenkins
   fixture only if claiming matching Jenkins runtime semantics. This task does
   not dispatch those probes or create a Jenkins instance. Until evidence exists,
   tools remain blocked even for positive planning fixtures.
6. **Later independent milestones.** Add pipeline JDK replication to existing
   parallel and matrix graphs with per-job/cell evidence and workspace contracts;
   then choose a reviewed stage-scope strategy; then explicit self-hosted and
   Maven/Gradle adapters. Each requires its own fixtures, failure semantics,
   action pins and runtime gates. No blanket tools enablement.

Acceptance is specifically: selected patch/build/vendor without substitution;
all intended pipeline consumers see it; stage-only declarations cannot leak
because they remain disabled; unsupported combinations never run; missing and
malformed inputs fail explicitly; offline conversion never installs/probes;
no-tools bytes stay identical. JSON parse success and actionlint are static
checks and must never be reported as runtime acceptance.

## 9. Decisions still requiring review

- Accept the narrow M1 version families (17/21 with exact patch/build) and
  Temurin-only vendor policy, or defer enablement pending another bounded
  adapter. No automatic vendor substitution.
- Accept setup-java's generated Maven toolchain side effect on fresh hosted
  runners, or require an adapter that avoids it. The map makes the proposed
  acceptance explicit, but this planning PR does not approve runtime equivalence.
- Verify the candidate pin's strict signature/download path and version-output
  normalization. Replace the candidate only through reviewed pin/behavior tests;
  do not track a mutable major tag at runtime.
- Agree inventory serialization/finding reason names with maintainers without
  modifying shared findings or Agy's active tests now. Proposed --tool-map and
  schema are not a released API.
- Joint tools/when evaluation visibility and stage setup order await Agy's
  implementation contract and integration evidence; keep combinations blocked
  until resolved. Choose stage-scope architecture in a later design.
- Network-restricted self-hosted runners need an explicit preinstalled-tool
  contract with fixed verification (or a separate reviewed offline adapter).
  An absolute home path, label or operator assertion alone is insufficient.

## Official references

Consulted 2026-12-07. Immutable action links support the candidate behavior;
product docs are current research, not a permanent compatibility guarantee.

- J1: [Jenkins Declarative tools](https://www.jenkins.io/doc/book/pipeline/syntax/#tools)
- J2: [Jenkins tool step and configured installations](https://www.jenkins.io/doc/pipeline/steps/workflow-basic-steps/#tool-use-a-tool-from-a-predefined-tool-installation)
- A1: [Pinned setup-java inputs/runtime](https://github.com/actions/setup-java/blob/dd06d9cba3e5552c54d9f8ea23572deb30010f7c/action.yml)
- A2: [Pinned JDK environment exports and download verification](https://github.com/actions/setup-java/blob/dd06d9cba3e5552c54d9f8ea23572deb30010f7c/src/distributions/base-installer.ts)
- A3: [Pinned Maven authentication/settings writer](https://github.com/actions/setup-java/blob/dd06d9cba3e5552c54d9f8ea23572deb30010f7c/src/auth.ts)
- A4: [Pinned setup flow/toolchain configuration](https://github.com/actions/setup-java/blob/dd06d9cba3e5552c54d9f8ea23572deb30010f7c/src/setup-java.ts)
- A5: [Official setup-java documentation](https://github.com/actions/setup-java)
- A6: [Official Gradle Actions configuration](https://docs.gradle.org/current/userguide/github-actions.html)
- G1: [GitHub environment files and PATH](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#environment-files)
- G2: [GitHub-hosted runners](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners)
- G3: [Self-hosted runner responsibilities](https://docs.github.com/en/actions/concepts/runners/self-hosted-runners)
- G4: [GitHub action pinning and secure use](https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions)
