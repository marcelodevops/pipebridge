# Jenkins Credential Discovery Report

- **Jenkins URL:** `https://jenkins.example.com`
- **Target context:** `team-a/restricted-sub/deploy-app`
- **Source inventory coverage:** `complete`
- **Lookup coverage:** `incomplete`
- **Provider limitations:** yes
- **Discovery exit code:** `2`
- **Provisioning status:** `not_verified` (discovery never reads or verifies secret values)
- **Conversion enabled:** `false` (discovery never clears `PB-CRED-SETUP` or implies `--secrets-ready`)

## Discovered Credentials

| Credential ID | Binding | Jenkins Type | Context / Store / Domain | Discovery | Mapping | Provisioning | Translation | Proposed / Suggested Secret |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `deploy-token` | `string` | Secret text | / / system / _ | `incomplete_coverage` | `existing_mapped` | `not_verified` | `supported` | `EXISTING_DEPLOY_TOKEN` (existing) |
| `folder-secret` | `string` | Secret text | /job/team-a / folder / _ | `incomplete_coverage` | `confirmation_required` | `not_verified` | `supported` | `FOLDER_SECRET` (suggested; unconfirmed) |
| `existing-deploy-token` | `string` | Secret text | / / system / _ | `incomplete_coverage` | `confirmation_required` | `not_verified` | `supported` | `EXISTING_DEPLOY_TOKEN_2` (suggested; unconfirmed) |
| `shared-api-key` | `string` | Secret text | 2 matches: /job/team-a/folder/_; //system/_ | `ambiguous` | `unresolved` | `not_verified` | `supported` | - |
| `vault-kv-token` | `string` | Vault Token Credential | / / vault / _ | `provider_limited` | `unresolved` | `not_verified` | `supported` | - |
| `missing-cred` | `string` | - | - | `inaccessible` | `unresolved` | `not_verified` | `supported` | - |
| `docker-hub` | `usernamePassword` | Username with password | / / system / _ | `incomplete_coverage` | `unsupported_binding` | `not_verified` | `unsupported` | - |

## Action Required Before Conversion

### Unresolved / Confirmation Required
- `folder-secret` (stage `Deploy` line 9, status `incomplete_coverage` / `confirmation_required`): Lookup coverage is incomplete; confirm no shadowing credential exists in inaccessible contexts.
- `existing-deploy-token` (stage `Deploy` line 12, status `incomplete_coverage` / `confirmation_required`): Lookup coverage is incomplete; confirm no shadowing credential exists in inaccessible contexts.
- `shared-api-key` (stage `Deploy` line 15, status `ambiguous` / `unresolved`): ambiguous
- `vault-kv-token` (stage `Deploy` line 18, status `provider_limited` / `unresolved`): provider_limited
- `missing-cred` (stage `Deploy` line 21, status `inaccessible` / `unresolved`): inaccessible

### Unsupported Binding Checklist
- `docker-hub` (`usernamePassword`, variables: `DOCKER_USER`, `DOCKER_PASS`, stage `Deploy` line 24): Pipebridge translates only literal `string(...)` bindings (`PB-CRED`). Migrate this binding manually in GitHub Actions.

### Provision Secret Values in GitHub Actions

Discovery never reads or transfers secret values. Provision each required secret using one of:
1. **Original secret manager:** Retrieve the authoritative value from your secret manager using the Jenkins ID and context.
2. **Newly issued / rotated credential:** Issue a dedicated credential for GitHub Actions.
3. **Manual GitHub secret setup:** Run interactive `gh secret set <NAME>` (reads value from stdin/prompt; never pass secret values on the command line):

   - `gh secret set EXISTING_DEPLOY_TOKEN`

After reviewing `proposed-credential-map.json` and provisioning all secrets, run `pipebridge convert` with `--credential-map <map.json>` and `--secrets-ready`.
