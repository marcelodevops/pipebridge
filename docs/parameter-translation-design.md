# Bounded pipeline parameters

Status: static inventory plus bounded explicit opt-in; PB-PARAM and literal disabled jobs remain the default. Hosted acceptance covers the bounded contract and the documented GitHub normalization limitation.
Baseline: main df88f26 (hosted username/password evidence merged).

## Source and target semantics

[Jenkins Declarative Pipeline syntax](https://www.jenkins.io/doc/book/pipeline/syntax/#parameters)
allows the directive once at pipeline level, exposes values through params
and build environment variables, and selects the first choice as its default.
[GitHub workflow dispatch](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onworkflow_dispatchinputs)
supports string, Boolean and choice inputs; the inputs context preserves
Boolean types whereas the event input context exposes strings. The published
GitHub.com input limit is 25, but this initial slice deliberately caps inputs
at 10 for portability and bounded testing. No automatic trigger changes.

## Static inventory (this slice)

One direct pipeline parameters section with parenthesized named arguments:

```groovy
parameters {
    string(name: 'TARGET', defaultValue: 'staging', description: 'Target')
    booleanParam(name: 'DEBUG', defaultValue: false)
    choice(name: 'MODE', choices: ['3.10', '3.13'])
}
```

- Explicit string and Boolean defaults, optional literal description; first
  choice default; non-empty distinct choices in source order.
- ASCII identifier names of at most 64 characters, distinct even after case
  folding. Maximum 10 parameters, 32 choices per declaration, 1024 UTF-8 bytes
  per literal. Reject control characters, interpolation and GitHub expression
  syntax; preserve exact Unicode and spaces, including an empty string.
- No implicit defaults, trim, password, text or plugin-specific types.
  Malformed/unsupported sections are atomic: report a fixed diagnostic without
  retaining their literals or mining opaque bodies. Duplicate sections are
  invalid, even if individually literal.
- Inventory source lines, typed defaults, descriptions and choices in JSON;
  Markdown identifies declarations. This is not a secret scanner: supported
  string defaults are treated as non-secret configuration, and must not
  contain credentials. Unsupported password defaults are never retained.
- No workflow input or parameter consumer is emitted. PB-PARAM remains
  unchanged; all jobs remain disabled. Unrelated pipelines' reports omit the
  new inventory key.

## Explicit standalone conversion

Pass `--enable-parameters` to analyze or convert. The only enabled shape is
one valid direct parameters section on a sequential pipeline with `agent any`,
literal shell/echo steps and no other environment declarations, mappings,
enablement flags, credentials, tools, helpers, graph, conditions or triggers.
Reserved runner, shell, tool and internal environment names are rejected.
This intentionally excludes even non-colliding pipeline/stage environment
declarations until composition has its own runtime evidence.

The workflow exposes typed manual dispatch inputs with explicit defaults.
A first step, before implicit checkout, validates both the typed inputs context
and the original string-valued event context. Exact key sets, Boolean types,
string values, choices, size and control-character constraints must match;
GitHub-hosted evidence showed that an explicitly empty string with an empty
default is omitted from both contexts, as is an unsubmitted empty default.
The guard accepts only this equivalent omission (both contexts absent and
the declaration has an empty string default). One-sided omissions, missing
non-empty defaults and missing Boolean/choice inputs still fail closed.
GitHub also substitutes the non-empty default for an explicitly blank
submission before either context reaches the runner. This cannot be detected
by the guard. The migration report explicitly warns that pipelines requiring
an empty override of a non-empty default are outside this contract; do not
enable the generated workflow for those pipelines.
The guard's diagnostic contains no input values; GitHub itself may log the
step environment. Never use these inputs for secrets.
The consumer receives each input via its step environment, not shell source.
The preflight and checkout do not receive parameter variables. This does not
sandbox arbitrary source shell commands: review how scripts consume their
inputs (including quoting, eval, option injection and workflow commands).
Do not use parameters for secrets. Hosted evidence covers only the bounded contract below.

## Next delivery gates

1. Static inventory and boundary tests (#95, merged).
2. Explicit opt-in manual dispatch input emission, conservative environment
   naming and collision checks; initially sequential hosted literal shell/echo
   only. Safe typed values must be passed using environment variables, never
   spliced into shell text. Boolean true/false conversion needs explicit
   tests; empty string cannot be treated as absent. Reject unmodeled params
   object references, interpolation, dynamic env, graph/when/tools/credentials/
   helpers and automatic triggers until each composition is reviewed.
3. Runtime validation of event and input types, choice membership, limits,
   exact values and failure-before-consumer behavior. GitHub-hosted
   positive and deliberately negative controls, including metacharacters,
   Unicode, scalar-looking strings, false and empty values. Check actual
   step outcomes and no shell injection before claiming runtime coverage.
4. Separate review and release readiness. No new release in this slice.

The completed username/password track is independent: [hosted evidence run
48870486305](https://github.com/marcelodevops/pipebridge/actions/runs/48870486305)
passed the positive exact-value/isolation case and failed both missing-role
cases at preflight, with consumers skipped. Disposable test entries were
removed. See PR #94 for exact evidence and limitations.


## Hosted acceptance evidence (2026-12-11)

The fixture is generated verbatim by `scripts/generate-parameter-live.py`
from `examples/parameter-live/Jenkinsfile`, using the real CLI.
GitHub rejected dispatching the new path before registration on main (404).
For pre-merge evidence, the already registered `when-live-success.yml`
path on isolated evidence branches contained a byte-identical copy of the
generated fixture, with no change to main or to the original workflow in the
PR. The first probe at 13a716e failed all three positive attempts at the guard,
because empty TEXT was omitted by both contexts (runs 48892507802,
48892524755, 48892538506). No consumer ran. Tests reproduce the exact
observed context shape; the corrected guard accepts only equivalent omission
for declared empty string defaults.

Corrected generator commit c4a3c096; evidence ref
`ci/parameter-live-dispatch-evidence-v2` at
`a52728b72493711b380d7abdc4fba6c1eaa1d785`.

| Case | Hosted result |
| --- | --- |
| Explicit empty TEXT, false, choice 3.10, Unicode whitespace | [48892786897](https://github.com/marcelodevops/pipebridge/actions/runs/48892786897) success |
| True, choice literal true, shell metacharacters and Unicode | [48892807626](https://github.com/marcelodevops/pipebridge/actions/runs/48892807626) success; exact hashes and absent injection marker |
| Omit all to use defaults | [48892822976](https://github.com/marcelodevops/pipebridge/actions/runs/48892822976) success |
| 1025-byte input | [48892836540](https://github.com/marcelodevops/pipebridge/actions/runs/48892836540) expected failure at guard; checkout and every consumer skipped |
| Explicit blank PAYLOAD with non-empty default | [48892853053](https://github.com/marcelodevops/pipebridge/actions/runs/48892853053) success with substituted default; platform limitation, not proof of empty override |
| Invalid choice | Dispatch API returned 422 before creating a run |

Checked actual jobs and logs, not just workflow conclusions. The oversized
case printed the fixed guard diagnostic. All positive cases verified exact
consumer values, the empty variable's presence, later consumer and absence
of the harmless injection marker. The normalization case verified that
GitHub's typed and raw contexts already contained the non-empty default.
The tests for mismatched contexts and missing non-empty defaults still
reject those shapes. No composition with other constructs or release is
claimed by this evidence.

## Direct typed parameter references

The explicit standalone opt-in also accepts `echo params.NAME` and
`echo(params.NAME)` for exact-case declared string or choice parameters.
The parser retains a typed reference on the step rather than evaluating
Groovy or inserting runtime text into a shell program. The fixed consumer
reads the value from its existing step environment. It temporarily disables
runner workflow-command processing with a fresh random token while printing
the value, then restores command processing. This prevents a parameter
containing a workflow-command-shaped string from being interpreted as an
annotation, output mutation, or command-control instruction.

No other expression forms are enabled: Boolean-to-string coercion,
interpolation, concatenations, indexed or chained properties, parameter
references in shell program text, helpers, environment definitions and
conditions remain blocked. The original no-opt-in behavior is unchanged.
The existing GitHub blank/default normalization limitation still applies.
Parameters are non-secret configuration and can be logged.

Hosted reference evidence: exact CLI fixture
`examples/parameter-echo-live/Jenkinsfile`, regenerated by
`scripts/generate-parameter-echo-live.py`. Pre-merge the byte-identical
workflow ran under the registered parameter workflow path on isolated
evidence ref `ci/parameter-echo-dispatch-evidence` at
`a80471be89e0583ffb7d8d678e0118952afdc09c` (no replacement on main).

- [48897785795](https://github.com/marcelodevops/pipebridge/actions/runs/48897785795):
  command-shaped string printed literally, shell metacharacters and Unicode
  preserved, exact choice printed, marker absent. Check-run annotations
  contained only the controlled restoration notice, not the injected error.
- [48897800162](https://github.com/marcelodevops/pipebridge/actions/runs/48897800162):
  empty defaults and scalar-looking choice passed; actual steps succeeded.
- [48897813931](https://github.com/marcelodevops/pipebridge/actions/runs/48897813931):
  oversized input failed at preflight; checkout and all consumers skipped.

These tests cover generated direct echo references, not arbitrary user shell
commands or all Groovy expressions.
