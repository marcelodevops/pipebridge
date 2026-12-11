# Bounded username/password credential binding

Status: proposed first increment following v0.8.0. No new binding is enabled
by this design. Baseline: main `f192c9d`.

## Source and target contracts

Jenkins' [Credentials Binding documentation](https://www.jenkins.io/doc/pipeline/steps/credentials-binding/)
defines separate username and password environment variables scoped to a
binding body. GitHub's [secret documentation](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)
describes step environment injection and empty-string behavior when a secret
is absent. Neither system's masking is a sandbox for arbitrary build code.

Initial source shape:

```groovy
withCredentials([usernamePassword(credentialsId: 'registry-login',
    usernameVariable: 'REGISTRY_USER', passwordVariable: 'REGISTRY_PASSWORD')]) {
    sh 'test -n "$REGISTRY_USER" && test -n "$REGISTRY_PASSWORD"'
}
```

The example checks presence only and does not authenticate to a registry.
Only a direct sequential stage steps binding with exactly one literal entry
and named literal arguments is in scope. Restrict initially to literal
single-quoted shell and supported literal echo bodies, no action consumers,
nested bindings, shared-library/postlude bindings, graph scopes, when/tools
composition, or dynamic Groovy. Keep each unsupported scope blocked.

## Typed map proposal

Preserve schema 1 without reinterpretation. Introduce an explicitly versioned
schema 2 in a separate implementation slice:

```json
{
  "schema_version": 2,
  "credentials": {
    "legacy-token": {"type": "string", "secret": "LEGACY_TOKEN"},
    "registry-login": {
      "type": "usernamePassword",
      "username_secret": "REGISTRY_USERNAME",
      "password_secret": "REGISTRY_PASSWORD"
    }
  }
}
```

This shape is accepted by the static map loader; username/password remains blocked by default; the reviewed opt-in described below enables only the bounded runtime path. Strict
exact keys, duplicate rejection, exact credential IDs, known types, valid
secret names and non-overlapping case-insensitive names for all roles
(including within one entry). Unknown fields and embedded values are rejected.
A single secret can never satisfy both roles; no implicit colon concatenation,
username guessing, or use of plaintext Actions variables. Type mismatches
and conflicting uses of the same ID fail closed. Discovery must preserve
existing mappings without guessing or coercing types; retain schema 1
behavior for existing callers. Never export credential values.

## Resolution and execution

- Inventory two named roles even when a stage is cleared; do not overload
  the legacy single-variable/single-secret fields or change schema 1 report
  output for existing callers. Carry source span, stage and call provenance.
- Both variable names must satisfy the existing environment grammar, and
  differ case-insensitively. Reject collisions across pipeline/stage env
  and reserved runtime names (including shell startup, executable lookup,
  loader, GitHub/runner/Pipebridge control variables). Use conservative
  explicit allow/deny policy consistent with existing safety boundaries.
- Preserve `--secrets-ready` as an acknowledgement, not verification; add
  an explicit opt-in for this new binding family. In the first runnable
  slice require both secrets non-empty at runtime. GitHub exposes missing
  and empty secrets identically, so Jenkins credentials with empty values
  are unsupported in that slice.
- A generated, code-owned preflight in the same job must fail before the
  first binding consumer when either secret is empty. It must not include
  values in its output, command-line arguments, GitHub outputs, artifacts,
  caches, or reports. Use fixed generic diagnostics. Inject both references
  into only the preflight and the owned shell/echo steps, never the job env,
  checkout, unrelated steps, or anywhere in generated shell text.
- No claims about arbitrary migrated shell behavior, malicious consumers,
  secret masking equivalence, Jenkins controller lookup equivalence or
  credentials on untrusted events. No secret provisioning, external
  credential retrieval or network operations during conversion.

## Delivery slices and gates

1. **Design and baseline (merged):** retain current blocked usernamePassword behavior,
   schema 1 behavior, and diagnostic inventory. Document the role and scope
   contract.
2. **Typed maps and inventory (this slice):** implement strict schema 2, role-aware
   resolution and report/discovery compatibility. The new scope remains
   blocked. Test both map schemas, strict acceptance and rejection,
   collision checks, mixed types, unused mappings and malformed source.
3. **Scoped runtime adapter (this slice):** only after review of the complete static path,
   translate the exact body subset with explicit opt-in and acknowledgement.
   Test positive and disabled output, conversion exit codes, atomic
   persistence, scope, expression escaping, consumer order, preflight
   failure and unrelated blockers. No credentials passed to setup actions.
4. **Hosted runtime evidence:** run a disposable synthetic username/password
   fixture on Actions; verify both values without printing them, confirm
   before/after steps have neither variable, and assert missing-role
   failures stop consumers. Negative runs must fail at the expected step,
   not be suppressed. No actual production secrets. Separately review any
   expanded scopes and release readiness.

The existing `string` path and the v0.8.0 published artifacts remain
unchanged. File, SSH, usernameColonPassword, and multiple/nested bindings
remain separate future contracts.

## Explicit opt-in

Use schema 2, `--secrets-ready` and `--enable-username-password` together.
The initial implementation accepts exactly one direct pair and only a
sequential hosted `agent any` pipeline of literal shell/echo steps; it
rejects graph, tools, when, helper, action and additional binding composition.
Explicit shell references to GITHUB_ENV, GITHUB_PATH or GITHUB_OUTPUT are
blocked. This is conservative static analysis, not a sandbox for arbitrary
shell code. The positive and missing-role controls execute the actual
generated shell preflight locally with synthetic environment values.
Hosted Actions evidence remains a separate gate.
