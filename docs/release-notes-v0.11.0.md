# Pipebridge v0.11.0 alpha

The [published alpha prerelease](https://github.com/marcelodevops/pipebridge/releases/tag/v0.11.0) adds the narrow opt-in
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

- **No new live enforcement claim**: this prerelease does not
  claim live GitHub Actions enforcement; it validates offline snapshot
  inputs and generated workflow structure.
- **Historical source-bound sandbox is distinct**: earlier hosted
  validation in `docs/input-approval-hosted-validation.md` is separate
  from this offline emission path.
- **Offline converter vs. runtime**: `pipebridge` itself never requests
  credentials, calls GitHub APIs, or provisions environments, branch
  policies, or reviewers; any runtime GitHub API calls occur only in the
  emitted workflow's inline shell steps when executed on GitHub Actions.

## Try the example

The [inert reproducible example](../examples/approval-workflow-emit/README.md)
uses synthetic valid user-only policy snapshots and a matching source
SHA-256 digest while leaving the original `examples/approval-evidence/`
fixture unchanged.

## Verification

The release tag resolves to `8dee13f36040a8fbb2aa44c4e4dcb44954bc570a`.
[Main CI](https://github.com/marcelodevops/pipebridge/actions/runs/52166736077)
passed on that commit. Fresh wheel and source distribution smoke checks
passed, and both downloaded release assets matched `SHA256SUMS`.
