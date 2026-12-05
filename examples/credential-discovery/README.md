# Credential Discovery Design Fixtures

Sanitized, synthetic Jenkins REST API fixtures and expected discovery outputs
for [`docs/jenkins-credential-discovery-design.md`](../../docs/jenkins-credential-discovery-design.md).

All URLs, credential IDs, tokens, and descriptions in this directory are
synthetic placeholders. No live Jenkins controller is contacted.

## Layout

- [`sample.Jenkinsfile`](sample.Jenkinsfile): Synthetic pipeline referencing root,
  folder, duplicate, missing/inaccessible, external-provider, and unsupported
  (`usernamePassword`) credentials.
- [`existing-credential-map.json`](existing-credential-map.json): Existing
  operator-supplied `schema_version: 1` credential map preserved during discovery.
- [`fixtures/`](fixtures/): Synthetic Jenkins Credentials API responses covering
  normal, redacted/secret-bearing, external-provider, `403` inaccessible, and
  malformed payloads, plus [`fixtures/live/`](fixtures/live/) sanitized snapshots
  captured from a disposable Jenkins `2.541.3` controller.
- [`docs/jenkins-credential-discovery-live-validation.md`](../../docs/jenkins-credential-discovery-live-validation.md)
  and [`scripts/validate-jenkins-discovery-live.py`](../../scripts/validate-jenkins-discovery-live.py):
  Opt-in live container validation record and reproducible harness (separate from unit tests).
- [`expected/`](expected/): Expected sanitized discovery JSON, Markdown
  provisioning checklist, and reviewable `proposed-credential-map.json`
  reconciled with the Increment 3 reporting contract (`binding_id`,
  `has_provider_limitation`, `required_secrets`, per-context store arrays,
  and `gh secret set` limited to validated `required_secrets`).

## Running `pipebridge discover-credentials`

`pipebridge discover-credentials` provides read-only metadata discovery and
mapping assistance. It never reads or migrates secret values, never provisions
GitHub secrets, and makes no live Jenkins runtime equivalence claim.

1. Configure read-only Jenkins API authentication via environment variables
   (`PIPEBRIDGE_JENKINS_USER` + `PIPEBRIDGE_JENKINS_API_TOKEN`, or
   `JENKINS_USER` + `JENKINS_API_TOKEN`) or an owner-only (`chmod 600`)
   `--jenkins-auth-file`:

   ```bash
   export PIPEBRIDGE_JENKINS_USER="alice"
   export PIPEBRIDGE_JENKINS_API_TOKEN="<api-token>"
   ```

2. Run discovery against your Jenkinsfile and controller context:

   ```bash
   pipebridge discover-credentials examples/credential-discovery/sample.Jenkinsfile \
     --jenkins-url https://jenkins.example.com \
     --jenkins-job team-a/restricted-sub/deploy-app \
     --credential-map examples/credential-discovery/existing-credential-map.json \
     --output ./discovery
   ```

   Exit codes: `0` (complete, clean discovery), `2` (partial/unresolved
   discovery with reviewable artifacts written), `1` (input, auth, TLS,
   redirect, transport, malformed-response, or write/overwrite failure).

3. Review `./discovery/credential-discovery.md` and
   `./discovery/proposed-credential-map.json`, provision secret values manually
   (for example via interactive `gh secret set <NAME>`), and then run offline
   conversion with `--credential-map ./discovery/proposed-credential-map.json --secrets-ready`.
