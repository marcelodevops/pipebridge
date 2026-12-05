# Release notes — pipebridge v0.6.0 (ALPHA)

> **Status: release preparation, not published.** These notes describe a
> prepared alpha release candidate. No `v0.6.0` tag, GitHub release, or
> release asset exists yet; the published `v0.3.0` release, tag, and assets
> remain the latest published release. Final publication SHA-256 hashes will be
> recorded only after building from the eventual tagged commit.
>
> **Version choice:** The latest published GitHub release is `v0.3.0`.
> Versions `0.4.0` and `0.5.0` were prepared on `main` (PRs #24 and #30) but
> were never tagged or published. `0.6.0` is chosen as the next monotonic
> minor version so it does not collide with or downgrade past existing `0.4.0`
> / `0.5.0` preparation artifacts.

## What v0.6.0 covers

Since the published `v0.3.0` release (including the unpublished `0.4.0` and
`0.5.0` preparations), Pipebridge adds:

1. **Literal `string(...)` credential bindings** ([PR #23](https://github.com/marcelodevops/pipebridge/pull/23), detailed in [`release-notes-v0.4.0.md`](release-notes-v0.4.0.md)):
   - Translates single-entry literal `withCredentials([string(credentialsId: '...', variable: 'NAME')])`
     bindings into step-scoped `secrets.<NAME>` environment variables via an
     explicit, validated `--credential-map` (`schema_version: 1`) and
     `--secrets-ready` acknowledgement (`PB-CRED-MAP`, `PB-CRED-SETUP`,
     `PB-ASSUME-CREDENTIALS`).
2. **Bounded local shared-library translation and single-job `stash`/`unstash`** ([PR #26](https://github.com/marcelodevops/pipebridge/pull/26), [PR #29](https://github.com/marcelodevops/pipebridge/pull/29), detailed in [`release-notes-v0.5.0.md`](release-notes-v0.5.0.md) and [`shared-library-live-validation.md`](shared-library-live-validation.md)):
   - Statically resolves eligible `@Library('name') _` / `@Library('name@rev') _`
     declarations via `--library-map` (`vars/*.groovy`) without repository
     fetching or Groovy execution, emits deterministic `.sh` scripts invoked
     under `bash --noprofile --norc -eo pipefail`, and supports bounded
     single-job `stash` / `unstash` (`pipebridge_stash.py`, `pipebridge_unstash.py`).
3. **Jenkinsfile postlude helpers** ([PR #32](https://github.com/marcelodevops/pipebridge/pull/32), [PR #33](https://github.com/marcelodevops/pipebridge/pull/33)):
   - Static resolution of local `def helper(...)` definitions placed after the
     top-level `pipeline { ... }` block, supporting `sh`, `echo`, bounded
     `withCredentials` `string(...)` bindings, and `stash`/`unstash`.
   - Unreached postlude helpers, non-`def` definitions, and executable
     postlude statements remain `PB-GROOVY-POSTLUDE`.
4. **Execution graph and declarative `parallel`** ([PR #34](https://github.com/marcelodevops/pipebridge/pull/34), [PR #35](https://github.com/marcelodevops/pipebridge/pull/35)):
   - Lowers supported declarative `parallel` branches into separate GitHub
     Actions jobs with deterministic collision-free job IDs, `needs:` edges,
     and contiguous sequential stage coalescing.
   - Accepts omitted `failFast` or literal `failFast false`; blocks
     `failFast true` and pipeline-level `options { parallelsAlwaysFailFast() }`
     with `PB-PARALLEL-FAILFAST`.
   - Requires explicit `--workspace-contract` (`schema_version: 1`) for
     multi-job / parallel graphs (`PB-WORKSPACE-TRANSFER`,
     `PB-ASSUME-WORKSPACE-ISOLATION`).
   - `matrix` execution remains deferred and blocked with `PB-MATRIX`.
5. **Cross-job `stash` / `unstash` via validated artifact archives** ([PR #37](https://github.com/marcelodevops/pipebridge/pull/37)):
   - Resolves single valid producers across the job DAG via dominating
     upstream dependencies (`PB-STASH-MISSING`, `PB-STASH-AMBIGUOUS`).
   - Archives explicitly selected regular files into `.tar.gz` (`PAX_FORMAT`,
     preserving workspace-relative paths and sanitized permission bits),
     uploads/downloads via pinned `actions/upload-artifact` (`v4.6.2`) and
     `actions/download-artifact` (`v4.3.0`) into isolated `RUNNER_TEMP`
     staging, prevalidates every member/destination in Phase 1, and restores
     atomically per file in Phase 2.
   - Discloses 1-day artifact retention (`PB-ASSUME-ARTIFACT-STASH`)
     separately from runner-local cleanup.
6. **Parser resilience** ([PR #39](https://github.com/marcelodevops/pipebridge/pull/39)):
   - Non-literal stage names are reported cleanly as `PB-SYNTAX` instead of
     raising an unhandled exception.
7. **Read-only Jenkins credential discovery** ([PR #40](https://github.com/marcelodevops/pipebridge/pull/40), [PR #41](https://github.com/marcelodevops/pipebridge/pull/41), [PR #42](https://github.com/marcelodevops/pipebridge/pull/42), [PR #43](https://github.com/marcelodevops/pipebridge/pull/43), [PR #44](https://github.com/marcelodevops/pipebridge/pull/44), [PR #45](https://github.com/marcelodevops/pipebridge/pull/45)):
   - Adds `pipebridge discover-credentials <Jenkinsfile>` for read-only
     metadata discovery and mapping assistance (`GET`-only `JenkinsClient`,
     env or `chmod 600` `--jenkins-auth-file`, HTTPS verification by default,
     cross-origin redirect rejection, bounded responses, allowlisted metadata).
   - Walks the explicit job/folder ancestor chain, tracks
     `source_inventory_coverage` and `lookup_coverage` conservatively (`401`,
     `403`, `404`, and external-provider limitations prevent false `found` or
     `not_found`), retains metadata-only ID/variable info for single-entry
     `usernamePassword`, `file`, and `sshUserPrivateKey` bindings while keeping
     translation blocked (`PB-CRED`), and emits reviewable
     `proposed-credential-map.json`, `credential-discovery.json`, and
     `credential-discovery.md`.
   - Never reads, extracts, logs, or transfers secret values; never provisions
     GitHub secrets; never clears `PB-CRED-SETUP` or implies `--secrets-ready`.
   - Ordinary `pipebridge analyze` and `pipebridge convert` remain 100%
     offline.

## Disposable Jenkins live validation

Validated against a disposable, loopback-only Jenkins `2.541.3-lts-jdk17`
container (`--prefix=/jenkins`) with pinned plugins
(`cloudbees-folder:6.1107.v31f8955765c8`, `credentials:1511.v2e3cb_0008ef0`,
`credentials-binding:728.v902a_273b_8947`, `matrix-auth:3.3`,
`plain-credentials:199.v9f8e1f741799`, `ssh-credentials:372.va_250881b_08cd`),
recorded in
[`docs/jenkins-credential-discovery-live-validation.md`](jenkins-credential-discovery-live-validation.md):

- Exercised the installed wheel outside the checkout (`PYTHONPATH` unset) for
  root+folder discovery (`exit 0`), duplicate context/domain IDs, unsupported
  bindings, restricted folder `403`, missing job `404`, verified empty folder,
  invalid token `401`, `45` `GET`-only `/credentials` requests in Winstone
  access logs, and zero auth/secret leakage.
- **Limits:** Tested over loopback HTTP (`--allow-insecure-http`) with
  synthetic credentials only, without an external secret-provider plugin
  (Vault / AWS Secrets Manager) installed; does not validate GitHub secret
  provisioning or claim Jenkins-to-Actions runtime equivalence.

## Bounded limitations & future work

- `matrix`, `when`, `tools`, `parameters`, `triggers`, `input`, `post`, and
  `script { }` blocks remain blocked.
- Non-`string` `withCredentials` forms (`usernamePassword`, `file`,
  `sshUserPrivateKey`) remain blocked (`PB-CRED`) and require manual
  migration.
- `failFast true` on heterogeneous parallel branches remains blocked
  (`PB-PARALLEL-FAILFAST`).
- Shared libraries remain bounded to local `--library-map` `vars/*.groovy`
  directories (no repository fetch or Groovy execution).
