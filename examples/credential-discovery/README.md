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
  malformed payloads.
- [`expected/`](expected/): Expected sanitized discovery JSON, Markdown
  provisioning checklist, and reviewable `proposed-credential-map.json`
  reconciled with the Increment 3 reporting contract (`binding_id`,
  `has_provider_limitation`, `required_secrets`, per-context store arrays,
  and `gh secret set` limited to validated `required_secrets`).
