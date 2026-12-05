# Jenkins Credential Discovery Report

- **Jenkins URL:** `https://jenkins.example.com`
- **Target context:** `team-a/restricted-sub/deploy-app`
- **Lookup coverage:** `incomplete` (`/job/team-a/job/restricted-sub` returned HTTP `403`)
- **Discovery exit code:** `2` (partial discovery / unresolved items)
- **Conversion enabled:** `false` (discovery does not verify secret values or clear `PB-CRED-SETUP`)

## Discovered Credentials

| Credential ID | Jenkins Type | Context / Store / Domain | Discovery | Mapping | Provisioning | Translation | Proposed / Suggested Secret |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `deploy-token` | Secret text | `/` / `system` / `_` | `incomplete_coverage` | `existing_mapped` | `not_verified` | `supported` | `EXISTING_DEPLOY_TOKEN` (existing) |
| `folder-secret` | Secret text | `/job/team-a` / `folder` / `_` | `incomplete_coverage` | `confirmation_required` | `not_verified` | `supported` | `FOLDER_SECRET` (suggested; unconfirmed) |
| `existing-deploy-token` | Secret text | `/` / `system` / `_` | `incomplete_coverage` | `confirmation_required` (collision resolved) | `not_verified` | `supported` | `EXISTING_DEPLOY_TOKEN_2` (suggested; unconfirmed) |
| `shared-api-key` | Secret text | `/job/team-a` and `/` (2 matches) | `ambiguous` | `unresolved` | `not_verified` | `supported` | `-` |
| `vault-kv-token` | Vault Token Credential | `/` / `vault` / `_` | `provider_limited` | `unresolved` | `not_verified` | `supported` | `-` |
| `missing-cred` | - | `/job/team-a/job/restricted-sub` returned HTTP `403` | `inaccessible` | `unresolved` | `not_verified` | `supported` | `-` |
| `docker-hub` | Username with password | `/` / `system` / `_` | `incomplete_coverage` | `unsupported_binding` | `not_verified` | `unsupported` | `-` |

## Action Required Before Conversion

1. **Confirm incomplete-coverage matches and review `proposed-credential-map.json`**:
   - `EXISTING_DEPLOY_TOKEN` was preserved from `existing-credential-map.json`.
   - Because `/job/team-a/job/restricted-sub` returned HTTP `403`, uniqueness is not established for `folder-secret` or `existing-deploy-token`; they were **not** auto-added to `proposed-credential-map.json`. Confirm they are not shadowed in the inaccessible folder before adding `FOLDER_SECRET` and `EXISTING_DEPLOY_TOKEN_2`.
   - Confirm which `shared-api-key` candidate (`/job/team-a` vs `/`) applies and add it explicitly.
   - Verify `vault-kv-token` in your external secret manager (external provider metadata is limited).
   - Resolve access to `/job/team-a/job/restricted-sub` (HTTP `403`) before concluding `missing-cred` is absent.
2. **Unsupported binding checklist**:
   - `docker-hub` (`usernamePassword`, variables `DOCKER_USER`, `DOCKER_PASS`, `Deploy` line 24): Pipebridge currently translates only literal `string(...)` bindings (`PB-CRED`). Migrate this binding manually in GitHub Actions (e.g., separate username/password secrets or OIDC).
3. **Provision secret values in GitHub Actions**:
   - Retrieve values from your **original secret manager**, issue **newly rotated credentials** for GitHub Actions, or configure them **manually** via:
     - `gh secret set EXISTING_DEPLOY_TOKEN`
     - `gh secret set FOLDER_SECRET` (after confirming mapping)
     - `gh secret set EXISTING_DEPLOY_TOKEN_2` (after confirming mapping)
4. **Convert after provisioning**:
   - Re-run `pipebridge convert` with `--credential-map proposed-credential-map.json` and `--secrets-ready` once every required secret exists in GitHub Actions.
