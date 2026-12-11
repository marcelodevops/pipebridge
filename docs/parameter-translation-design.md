# Bounded pipeline parameters

Status: static inventory only. PB-PARAM and literal disabled jobs remain.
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

## Next delivery gates

1. Static inventory and boundary tests (this PR).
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
