# Jenkins Credential Discovery Report

- **Jenkins URL:** `https://jenkins.example.com`
- **Target context:** `team-a/restricted-sub/deploy-app`
- **Discovery exit code:** `2` (partial discovery / unresolved items)
- **Conversion enabled:** `false` (discovery does not verify secret values or clear `PB-CRED-SETUP`)

## Discovered Credentials

| Credential ID | Jenkins Type | Context / Store / Domain | Discovery | Mapping | Provisioning | Translation | Proposed Secret |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `deploy-token` | Secret text | `/` / `system` / `_` | `found` | `existing_mapped` | `not_verified` | `supported` | `EXISTING_DEPLOY_TOKEN` |
| `folder-secret` | Secret text | `/job/team-a` / `folder` / `_` | `found` | `proposed` | `not_verified` | `supported` | `FOLDER_SECRET` |
| `existing-deploy-token` | Secret text | `/` / `system` / `_` | `found` | `proposed` (collision resolved) | `not_verified` | `supported` | `EXISTING_DEPLOY_TOKEN_2` |
| `shared-api-key` | Secret text | `/job/team-a` and `/` (2 matches) | `ambiguous` | `unresolved` | `not_verified` | `supported` | `-` |
| `vault-kv-token` | Vault Token Credential | `/` / `vault` / `_` | `provider_limited` | `unresolved` | `not_verified` | `supported` | `-` |
| `missing-cred` | - | `/job/team-a/job/restricted-sub` returned HTTP `403` | `inaccessible` | `unresolved` | `not_verified` | `supported` | `-` |
| `docker-hub` | Username with password | `/` / `system` / `_` | `found` | `unsupported_binding` | `not_verified` | `unsupported` | `-` |

## Action Required Before Conversion

1. **Review `proposed-credential-map.json`**:
   - `EXISTING_DEPLOY_TOKEN` was preserved from `existing-credential-map.json`.
   - `EXISTING_DEPLOY_TOKEN_2` was disambiguated to avoid colliding with `EXISTING_DEPLOY_TOKEN`.
   - Confirm which `shared-api-key` candidate (`/job/team-a` vs `/`) applies and add it explicitly.
   - Verify `vault-kv-token` in your external secret manager (external provider metadata is limited).
   - Resolve access to `/job/team-a/job/restricted-sub` (HTTP `403`) before concluding `missing-cred` is absent.
2. **Unsupported binding checklist**:
   - `docker-hub` (`usernamePassword`, `Deploy` line 24): Pipebridge currently translates only literal `string(...)` bindings (`PB-CRED`). Migrate this binding manually in GitHub Actions (e.g., separate username/password secrets or OIDC).
3. **Provision secret values in GitHub Actions**:
   - Retrieve values from your **original secret manager**, issue **newly rotated credentials** for GitHub Actions, or configure them **manually** via:
     - `gh secret set EXISTING_DEPLOY_TOKEN`
     - `gh secret set FOLDER_SECRET`
     - `gh secret set EXISTING_DEPLOY_TOKEN_2`
4. **Convert after provisioning**:
   - Re-run `pipebridge convert` with `--credential-map proposed-credential-map.json` and `--secrets-ready` once every required secret exists in GitHub Actions.
