# Pipebridge v0.11.0 alpha (unpublished)

This unpublished release candidate adds the narrow opt-in
`--emit-approval-workflow` flag to `inspect-approval-environment`.

## Opt-in approval workflow emission

When `--emit-approval-workflow` is passed alongside `--branch`,
`--branch-policies`, `--jenkinsfile`, `--input-line`, `--source-sha256`,
`--require-no-admin-bypass`, and user-only `--reviewer User:<id>` checks,
`inspect-approval-environment` emits a two-job (`prepare` and `gated`)
`workflow_dispatch` GitHub Actions workflow if every offline check passes:

- `permissions: { actions: read }`
- `prepare` preflight gated on the exact `github.repository` and literal
  `refs/heads/<branch>`
- `gated` job targeting the named `environment` with `needs: prepare`
- Inline shell steps only (no `uses:` actions), rechecking environment
  settings, verifying approval for `$GITHUB_RUN_ATTEMPT` against the
  expected user IDs, and running the migrated literal `echo`

Default `pipebridge convert` behavior is unchanged and continues to emit
`PB-INPUT` stages disabled (`if: false`).

## Limits

- **No new live enforcement claim**: this release candidate does not
  claim live GitHub Actions enforcement; it validates offline snapshot
  inputs and generated workflow structure.
- **Historical source-bound sandbox is distinct**: earlier hosted
  validation in `docs/input-approval-hosted-validation.md` is separate
  from this offline emission path.
- **No credentials or automatic provisioning**: `pipebridge` never
  requests credentials, calls GitHub APIs, or provisions environments,
  branch policies, or reviewers.

## Try the example

The [inert reproducible example](../examples/approval-workflow-emit/README.md)
uses synthetic valid user-only policy snapshots and a matching source
SHA-256 digest while leaving the original `examples/approval-evidence/`
fixture unchanged.
