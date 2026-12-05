# Live Disposable Jenkins Credential Discovery Validation

Records live validation of `pipebridge discover-credentials` against an isolated,
disposable Jenkins controller running in a loopback-only container.

## Reference Environment

- **Pipebridge baseline commit:** `c681a9e3c42d4047da3f009e1e482526ec97dcf0` (`origin/main` after PR #44)
- **Container image:** `jenkins/jenkins:2.541.3-lts-jdk17` (via Podman `6.2.1`, bound strictly to `127.0.0.1`)
- **Controller context prefix:** `/jenkins` (`JENKINS_OPTS="--prefix=/jenkins ..."`)
- **Pinned plugins (`scripts/jenkins-live/plugins.txt`):**
  - `cloudbees-folder:6.1107.v31f8955765c8`
  - `credentials:1511.v2e3cb_0008ef0`
  - `credentials-binding:728.v902a_273b_8947`
  - `matrix-auth:3.3`
  - `plain-credentials:199.v9f8e1f741799`
  - `ssh-credentials:372.va_250881b_08cd`
- **Execution mode:** Built wheel installed into a fresh venv outside the checkout with `PYTHONPATH` unset; bootstrap (`scripts/jenkins-live/init.groovy`) kept separate from Pipebridge's `GET`-only client.

## Reproducible Command

```bash
python3 scripts/validate-jenkins-discovery-live.py
```

All container instances, temporary `JENKINS_HOME` directories, and `0600`
bootstrap auth files are cleaned up on exit (including `SIGINT`/`SIGTERM`), and
the harness fails non-zero if container disposal cannot be confirmed.

## Observed Scenarios and Outcomes

| Scenario | Account / Context | Observed HTTP / Status | Exit Code | Outcome |
| --- | --- | --- | --- | --- |
| 1. Root + folder discovery | `admin` on `team-a/deploy-app` | `200` across all ancestors | `0` | `deploy-token` preserved (`EXISTING_DEPLOY_TOKEN`); `folder-secret` -> `FOLDER_SECRET`; `existing-deploy-token` -> `EXISTING_DEPLOY_TOKEN_2`; `conversion_enabled=false` |
| 2. Duplicates, unsupported bindings, missing ID | `admin` on `team-a/deploy-app` | `200` across all ancestors | `2` | `shared-api-key` & `domain-dup-id` -> `ambiguous`; `docker-hub`, `kubeconfig-file`, `ssh-deploy-key` -> `unsupported_binding` with retained variables; `absent-cred` -> `not_found` |
| 3. Restricted folder (`403`) | `discoverer` on `team-a/restricted-sub` | `403` on `/job/team-a/job/restricted-sub/credentials/api/json` | `2` | `lookup_coverage=incomplete`; visible `folder-secret` -> `incomplete_coverage`; `restricted-only-secret` -> `inaccessible` |
| 4. Non-existent job (`404`) | `admin` on `team-a/does-not-exist` | `404` on `/job/team-a/job/does-not-exist/credentials/api/json` | `2` | `lookup_coverage=incomplete` (conservative `404` handling preserved) |
| 5. Verified empty folder | `admin` on `team-a/empty-folder` | `200` with `stores.folder` and empty credentials | `2` | `lookup_coverage=complete`; `absent-in-empty` -> `not_found` |
| 6. Invalid token (`401`) | `admin` with bad token | `401` on root probe | `1` | No artifacts written; token absent from `stderr` |
| 7. Method & secret redaction | All discovery runs | Winstone access log | `0` | Only `GET` requests hit `/credentials*`; zero API tokens or synthetic secret values in outputs |

## Observed API Payload Comparison

Sanitized live JSON snapshots are saved in
[`examples/credential-discovery/fixtures/live/`](../examples/credential-discovery/fixtures/live/):

- With `credentials:1511.v2e3cb_0008ef0`, `/credentials/api/json?tree=stores[displayName,urlName]`
  returns `stores` as a JSON object keyed by store ID (e.g. `{"system": {"_class": ...}}`),
  and `/credentials/store/system/api/json?tree=domains[urlName,name,description]`
  returns `domains` as a JSON object keyed by domain `urlName` (`"_"`, `"prod-deploy"`).
- `src/pipebridge/jenkinsclient.py` already supports both `dict` and `list` shapes for `stores`
  and `domains`, so no client/resolver changes were required.
- `FreeStyleProject` items return `stores: {}` while empty `Folder` items return
  `stores: {"folder": ...}` with empty credentials; both yield verified complete coverage (`200`).

## Limitations

- Tested over loopback HTTP (`--allow-insecure-http`) using synthetic credentials only;
  no external secret provider plugin (Vault / AWS Secrets Manager) was installed in the disposable image.
- Does not validate GitHub secret provisioning or claim Jenkins-to-Actions runtime equivalence.
