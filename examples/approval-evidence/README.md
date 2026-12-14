# Review a Jenkins approval offline

This example pairs an inert Jenkinsfile with synthetic GitHub API
responses. Run the commands from the repository root with a Pipebridge
build that includes `inspect-approval-environment`.

```sh
pipebridge inspect-approval-environment examples/approval-evidence/environment.json \
  --repository example-org/example-app --environment production \
  --reviewer User:101 --reviewer Team:202 \
  --branch main --branch-policies examples/approval-evidence/branches.json \
  --jenkinsfile examples/approval-evidence/Jenkinsfile --input-line 5
```

The command exits 0. The JSON reports an exact reviewer match, an exact
branch-policy match, the source approval in the Deploy stage, and the
SHA-256 digests of the source and two snapshots. Changing `--branch main`
to `--branch develop` produces an unconfirmed branch match and exit 2.

The evidence is for review. Snapshot origin and freshness, administrator
bypass, and live enforcement remain unchecked. Convert the same
Jenkinsfile to see the disabled draft and approval inventory.

```sh
pipebridge convert examples/approval-evidence/Jenkinsfile --output approval-draft
```

Conversion exits 2 with `PB-INPUT`, and the generated job has
`if: false`. See the [approval migration design](../../docs/input-approval-design.md)
for the evidence required before runtime enablement.
