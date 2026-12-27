# Approval Workflow Emit Example (Inert)

This inert example demonstrates `--emit-approval-workflow` on
`inspect-approval-environment` using synthetic, user-only offline
snapshots. The original `examples/approval-evidence/` fixture is
unchanged.

## Run locally

```sh
SOURCE_SHA256=$(shasum -a 256 Jenkinsfile | awk '{print $1}')

pipebridge inspect-approval-environment environment.json \
  --repository example-org/example-app \
  --environment production \
  --environment-id 456 \
  --require-no-admin-bypass \
  --reviewer User:101 \
  --jenkinsfile Jenkinsfile \
  --input-line 5 \
  --source-sha256 "$SOURCE_SHA256" \
  --branch-policies branches.json \
  --branch main \
  --emit-approval-workflow
```

## Limits

- **No new live enforcement claim**: this example validates offline
  snapshot inputs and workflow emission only.
- **Historical source-bound sandbox is distinct**: earlier hosted
  validation is separate from this offline example.
- **No credentials or automatic provisioning**: no GitHub tokens, API
  calls, or automatic environment/policy provisioning are performed by the
  offline CLI itself.
- **Emitted workflow execution**: when the emitted workflow is executed in
  GitHub Actions, it calls GitHub APIs using `github.token` and requires a
  dedicated credential-free environment.
